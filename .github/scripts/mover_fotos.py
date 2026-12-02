"""Pasa a GitHub (img/catalogo/admin/) las fotos de productos que el dueño subió a Supabase Storage.

Pasos: 1) descarga las fotos usadas por productos  2) commit + push  3) espera a que la web las sirva
4) cambia las rutas en la base de datos  5) borra de Storage solo lo que ya quedó en la web.
Si algo falla antes del paso 4, la base de datos no se toca. Uso: python mover_fotos.py [--dry-run]
"""
import json, os, re, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path
from PIL import Image

URL = os.environ["SUPABASE_URL"].rstrip("/")
KEY = os.environ["SUPABASE_SERVICE_KEY"]
SITE = os.environ.get("SITE_URL", "https://laperchavup.com").rstrip("/")
DRY = "--dry-run" in sys.argv
ROOT = Path(__file__).resolve().parents[2]
PREFIX = f"{URL}/storage/v1/object/public/productos/"
DEST = "img/catalogo/admin/"
H = {"apikey": KEY, "Authorization": f"Bearer {KEY}", "User-Agent": "la-percha-mover-fotos"}


def req(method, path, body=None, extra=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(URL + path, data=data, method=method,
                               headers={**H, "Content-Type": "application/json", **(extra or {})})
    with urllib.request.urlopen(r, timeout=60) as res:
        txt = res.read()
    return json.loads(txt) if txt else None


def sm_name(rel):
    # misma regla que Catalog.imageSm en index.html
    return re.sub(r"(-o)?\.jpg$", "-sm.jpg", rel)


assert sm_name("p_1/abc-o.jpg") == "p_1/abc-sm.jpg" and sm_name("p_1/abc.jpg") == "p_1/abc-sm.jpg"


def get_bytes(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=60) as r:
        return r.read()


# shortcut: una sola página (Supabase devuelve hasta 1000 filas); paginar si pasan de 1000 productos
products = req("GET", "/rest/v1/products?select=id,imagenes")
rels = sorted({i["src"][len(PREFIX):] for p in products for i in (p["imagenes"] or []) if i.get("src", "").startswith(PREFIX)})
for rel in rels:
    assert re.fullmatch(r"[\w./-]+\.jpg", rel) and ".." not in rel, rel
print(f"Fotos en Supabase usadas por productos: {len(rels)}")
if not rels or DRY:
    sys.exit(0)

# 1) Descargar foto + miniatura (la subida nueva ya trae -sm.jpg; si no, se genera)
sm_w = Image.open(next((ROOT / "img" / "catalogo").rglob("*-sm.jpg"))).width
storage_paths = []
for rel in rels:
    out = ROOT / DEST / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(get_bytes(PREFIX + rel))
    storage_paths.append(rel)
    sm_out = ROOT / DEST / sm_name(rel)
    try:
        sm_out.write_bytes(get_bytes(PREFIX + sm_name(rel)))
        storage_paths.append(sm_name(rel))
    except urllib.error.HTTPError:
        im = Image.open(out).convert("RGB")
        im.thumbnail((sm_w, sm_w * 2))
        im.save(sm_out, "JPEG", quality=78, optimize=True)

# 2) Publicar en GitHub
subprocess.run(["git", "add", DEST], cwd=ROOT, check=True)
if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode:
    subprocess.run(["git", "commit", "-q", "-m", f"Pasar {len(rels)} fotos de Supabase a GitHub"], cwd=ROOT, check=True)
    subprocess.run(["git", "push", "-q"], cwd=ROOT, check=True)

# 3) Esperar a que la web las sirva (hasta 15 min); si no, salir sin tocar la base de datos
for _ in range(90):
    try:
        if all(urllib.request.urlopen(urllib.request.Request(f"{SITE}/{DEST}{r}?v={time.time()}", method="HEAD",
               headers={"User-Agent": "la-percha-mover-fotos"}), timeout=30).status == 200 for r in (rels[0], rels[-1])):
            break
    except urllib.error.HTTPError:
        pass
    time.sleep(10)
else:
    sys.exit("La web todavía no sirve las fotos nuevas; no se cambió la base de datos. Se reintenta la próxima semana.")

# 4) Cambiar rutas en la base de datos
moved = 0
for p in products:
    imgs = p["imagenes"] or []
    if any(i.get("src", "").startswith(PREFIX) for i in imgs):
        new = [{**i, "src": DEST + i["src"][len(PREFIX):]} if i.get("src", "").startswith(PREFIX) else i for i in imgs]
        req("PATCH", f"/rest/v1/products?id=eq.{urllib.parse.quote(p['id'])}", {"imagenes": new}, {"Prefer": "return=minimal"})
        moved += 1
for table in ("order_items", "sale_items"):
    for row in req("GET", f"/rest/v1/{table}?select=id,imagen&imagen=like.{urllib.parse.quote(PREFIX)}*"):
        req("PATCH", f"/rest/v1/{table}?id=eq.{row['id']}", {"imagen": DEST + row["imagen"][len(PREFIX):]}, {"Prefer": "return=minimal"})
print(f"Productos actualizados: {moved}")

# 5) Borrar de Storage lo que ya quedó en GitHub
for i in range(0, len(storage_paths), 100):
    req("DELETE", "/storage/v1/object/productos", {"prefixes": storage_paths[i:i + 100]})
print(f"Archivos borrados de Supabase: {len(storage_paths)}")
