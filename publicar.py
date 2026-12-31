"""Baja un modelo a la vez, lo publica en el Release <var>-v2.0, comprueba la huella y borra la copia local.
Reanudable: omite las series ya publicadas. Uso: python publicar.py <var> <escenario> <modelo|todos> [hilos]"""
import csv, glob, json, os, shutil, subprocess, sys, time
import netCDF4
import descargar_nex_peru as D

var, esc, modelo, hilos = sys.argv[1], sys.argv[2], sys.argv[3], (sys.argv[4:] or ["6"])[0]
REPO, TAG, SAL = os.environ["GITHUB_REPOSITORY"], f"{var}-{D.VERSION}", "salida"
CAT = f"catalogo_{var}_{esc}.csv"


def gh(*a, ok=False):
    for k in range(1 if ok else 4):             # GitHub a veces responde HTTP 500
        if k:
            time.sleep(10 * k)
        r = subprocess.run(["gh", *a], capture_output=True, text=True)
        if r.returncode == 0:
            break
    if r.returncode and not ok:
        raise RuntimeError(r.stderr.strip())
    return r


def activos():
    rid = json.loads(gh("api", f"repos/{REPO}/releases/tags/{TAG}").stdout)["id"]
    x = gh("api", "--paginate", f"repos/{REPO}/releases/{rid}/assets?per_page=100", "--jq", ".[]|[.name,.state,.digest]|@tsv").stdout
    return {f[0]: f[2] for f in (l.split("\t") for l in x.splitlines()) if f[1] == "uploaded"}


if gh("release", "view", TAG, "-R", REPO, ok=True).returncode:
    gh("release", "create", TAG, "-R", REPO, "--title", f"{var} · NEX-GDDP-CMIP6 v2.0 · Perú",
       "--notes", "Datos diarios de NASA NEX-GDDP-CMIP6 v2.0, recorte Perú, valores originales sin remuestreo.")
inv = D.inventario(var)
mods = [m for m in sorted({m for m, _ in inv}) if all((m, e) in inv for e in D.ESC)]
if modelo != "todos":
    if modelo not in mods:
        sys.exit(f"{modelo} no tiene {var} en los cinco experimentos")
    mods = [modelo]
os.makedirs(SAL, exist_ok=True)
pub, fallas, seguidas = activos(), [], 0
if CAT in pub:
    gh("release", "download", TAG, "-R", REPO, "-p", CAT, "-O", f"{SAL}/catalogo.csv", "--clobber")
def catalogadas():
    c = f"{SAL}/catalogo.csv"
    return {os.path.basename(r["archivo"]) for r in csv.DictReader(open(c, encoding="utf-8"))} if os.path.exists(c) else set()
def subir_catalogo():
    shutil.copyfile(f"{SAL}/catalogo.csv", CAT)
    gh("release", "upload", TAG, CAT, "-R", REPO, "--clobber")


def reponer(k, m):
    """La serie esta publicada pero falta en el catalogo: se lee del Release y se escribe su fila."""
    f = f"{SAL}/{k}"
    gh("release", "download", TAG, "-R", REPO, "-p", k, "-O", f, "--clobber")
    sha = D.huella(f)
    if pub[k] != "sha256:" + sha:
        raise RuntimeError("la huella publicada no coincide")
    with netCDF4.Dataset(f) as d:
        t = d["time"][:]
        if d[var].shape != (len(t), len(D.LAT), len(D.LON)) or d.source_id != m or d.experiment_id != esc:
            raise RuntimeError("contenido inesperado")
        a0, a1 = map(int, k.split("_")[-2].split("-"))
        fila = [var, m, esc, d.variant_label, d.grid_label, d["time"].calendar, D.VERSION, a0, a1, a1 - a0 + 1, len(t),
                int((t[1:] - t[:-1] - 1).sum()), round(os.path.getsize(f) / 1e6, 1), f"{var}/{esc}/{k}", sha]
    c = f"{SAL}/catalogo.csv"
    nuevo = not os.path.exists(c)
    with open(c, "a", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        if nuevo:
            w.writerow("variable modelo escenario miembro malla calendario version anio_ini anio_fin n_anios n_dias dias_faltantes MB archivo sha256".split())
        w.writerow(fila)
    os.remove(f); subir_catalogo()


for m in mods:
    pre, cat = f"{var}_day_{m}_{esc}_", catalogadas()
    if any(k.startswith(pre) and k in cat for k in pub):
        print("ya publicado:", m, flush=True); continue
    try:
        hay = [k for k in pub if k.startswith(pre)]
        if hay:
            reponer(hay[0], m); print("catalogo repuesto:", m, flush=True); continue
        for k in range(4):                      # cada vuelta pide solo los anios que faltan
            if k:
                time.sleep(20 * k)
            r = subprocess.run([sys.executable, "descargar_nex_peru.py", SAL, "--vars", var, "--esc", esc, "--modelos", m, "--hilos", hilos])
            if r.returncode == 0:
                break
        f, = glob.glob(f"{SAL}/{var}/{esc}/{pre}*.nc")
        gh("release", "upload", TAG, f, "-R", REPO, "--clobber")
        if activos().get(os.path.basename(f)) != "sha256:" + D.huella(f):
            raise RuntimeError("la huella publicada no coincide")
        subir_catalogo()
        os.remove(f); seguidas = 0; print("publicado:", os.path.basename(f), flush=True)
    except Exception as x:
        fallas.append(m); seguidas += 1; print(f"::error::{var} {esc} {m}: {x}", flush=True)
        if seguidas == 3:                       # servidor caido: no gastar minutos
            print("::error::tres modelos seguidos fallaron; se detiene", flush=True); break
sys.exit(f"fallaron: {fallas}" if fallas else 0)
