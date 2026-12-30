"""Baja un modelo a la vez, lo publica en el Release <var>-v2.0, comprueba la huella y borra la copia local.
Reanudable: omite las series ya publicadas. Uso: python publicar.py <var> <escenario> <modelo|todos> [hilos]"""
import csv, glob, json, os, subprocess, sys, time
import descargar_nex_peru as D

var, esc, modelo, hilos = sys.argv[1], sys.argv[2], sys.argv[3], (sys.argv[4:] or ["6"])[0]
REPO, TAG, SAL = os.environ["GITHUB_REPOSITORY"], f"{var}-{D.VERSION}", "salida"
CAT = f"catalogo_{var}_{esc}.csv"


def gh(*a, ok=False):
    r = subprocess.run(["gh", *a], capture_output=True, text=True)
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
for m in mods:
    pre, cat = f"{var}_day_{m}_{esc}_", catalogadas()
    if any(k.startswith(pre) and k in cat for k in pub):
        print("ya publicado:", m, flush=True); continue
    try:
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
        os.replace(f"{SAL}/catalogo.csv", CAT); gh("release", "upload", TAG, CAT, "-R", REPO, "--clobber"); os.replace(CAT, f"{SAL}/catalogo.csv")
        os.remove(f); seguidas = 0; print("publicado:", os.path.basename(f), flush=True)
    except Exception as x:
        fallas.append(m); seguidas += 1; print(f"::error::{var} {esc} {m}: {x}", flush=True)
        if seguidas == 3:                       # servidor caido: no gastar minutos
            print("::error::tres modelos seguidos fallaron; se detiene", flush=True); break
sys.exit(f"fallaron: {fallas}" if fallas else 0)
