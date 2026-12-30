"""Descarga NEX-GDDP-CMIP6 v2.0 recortado a Peru desde el THREDDS de NASA. Reanudable, sin alterar valores.

Uso: python descargar_nex_peru.py <carpeta_salida> [--vars pr,tasmax] [--modelos A,B] [--esc historical,ssp126]
                                  [--anios 1950-2100] [--hilos 4] [--max N] [--solo-armar] [--cache carpeta_local]
Los modelos por defecto son los que tienen la variable en historical y los cuatro SSP; --modelos todos toma los 35.

Salida: <salida>/<var>/<esc>/<var>_day_<modelo>_<esc>_<miembro>_<malla>_peru_<a0>-<a1>_v2.0.nc
        <salida>/catalogo.csv, <salida>/_registro.log, <cache> (un .npz por anio, se borra al armar; por defecto <salida>/_cache)
Valores: float32 originales en la unidad de origen, calendario original, compresion zlib sin perdida.
"""
import argparse, csv, datetime as dt, hashlib, html, os, re, shutil, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
import cftime, netCDF4, numpy as np, requests

S3 = "https://nex-gddp-cmip6.s3.us-west-2.amazonaws.com/"
DAP = "https://ds.nccs.nasa.gov/thredds/dodsC/AMES/NEX/GDDP-CMIP6/"
ESC = ["historical", "ssp126", "ssp245", "ssp370", "ssp585"]
I0, I1, J0, J1 = 165, 240, 1114, 1165          # celdas -18.625..0.125 N, -81.375..-68.625 E
LAT = -59.875 + 0.25 * np.arange(I0, I1 + 1)
LON = 0.125 + 0.25 * np.arange(J0, J1 + 1) - 360
VERSION = "v2.0"
FUENTE = os.environ.get("NEX_FUENTE", "")       # "s3" salta THREDDS (para pruebas)
CUENTA = {"s3": 0}
_l, _loc, _nc = threading.Lock(), threading.local(), threading.Lock()   # _nc: netCDF4 no admite hilos


def ses():
    if not hasattr(_loc, "s"):
        _loc.s = requests.Session()
    return _loc.s


def pedir(url, params=None, intentos=2, t=60):
    for k in range(intentos):
        try:
            r = ses().get(url, params=params, timeout=(10, t))
            r.raise_for_status()
            return r.content
        except requests.RequestException:
            _loc.__dict__.pop("s", None)        # conexion nueva en cada reintento
            if k == intentos - 1:
                raise
            time.sleep(min(30, 2 * 2 ** k))


def log(raiz, m):
    m = f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {m}"
    with _l:
        print(m, flush=True)
        with open(os.path.join(raiz, "_registro.log"), "a", encoding="utf-8") as h:
            h.write(m + "\n")


def listar(prefijo, delim=False):
    claves, pref, tok = [], [], None
    while True:
        p = {"list-type": "2", "prefix": prefijo}
        if delim:
            p["delimiter"] = "/"
        if tok:
            p["continuation-token"] = tok
        x = pedir(S3, p, 6).decode()
        claves += re.findall(r"<Key>(.*?)</Key>", x)
        pref += re.findall(r"<CommonPrefixes><Prefix>(.*?)</Prefix>", x)
        m = re.search(r"<NextContinuationToken>(.*?)</Next", x)
        if not m:
            return claves, pref
        tok = html.unescape(m[1])


def inventario(var):
    """{(modelo, esc): {anio: ruta}} con la version VERSION, segun el listado de S3."""
    raiz = "NEX-GDDP-CMIP6/"
    mods = [p[len(raiz):-1] for p in listar(raiz, True)[1]]

    def uno(a):
        m, e = a
        out = {}
        for miembro in listar(f"{raiz}{m}/{e}/", True)[1]:
            for k in listar(f"{miembro}{var}/")[0]:
                g = re.search(r"_(\d{4})_" + re.escape(VERSION) + r"\.nc$", k)
                if g:
                    out[int(g[1])] = k[len(raiz):]
        return a, out
    with ThreadPoolExecutor(12) as ex:
        return {a: o for a, o in ex.map(uno, [(m, e) for m in mods for e in ESC]) if o}


def por_s3(ruta, var, destino):
    """Respaldo: baja el archivo global de S3 y recorta. Mismos valores que THREDDS."""
    tmp = destino + ".s3"
    for k in range(4):
        try:
            with requests.get(S3 + "NEX-GDDP-CMIP6/" + ruta, stream=True, timeout=(10, 60)) as x:
                x.raise_for_status()
                with open(tmp, "wb") as h:
                    for b in x.iter_content(1 << 20):
                        h.write(b)
                if os.path.getsize(tmp) != int(x.headers["Content-Length"]):
                    raise IOError("S3: archivo incompleto")
            break
        except (requests.RequestException, IOError):
            if k == 3:
                raise
            time.sleep(5 * 2 ** k)
    try:
        with _nc, netCDF4.Dataset(tmp) as d:
            d.set_auto_maskandscale(False)
            if d[var].dimensions != ("time", "lat", "lon") or d[var].shape[1:] != (600, 1440):
                raise ValueError("S3: malla inesperada")
            if not (np.allclose(d["lat"][I0:I1 + 1], LAT) and np.allclose(d["lon"][J0:J1 + 1] - 360, LON)):
                raise ValueError("S3: coordenadas inesperadas")
            t = d["time"]
            return t[:].astype("f8"), d[var][:, I0:I1 + 1, J0:J1 + 1].astype("<f4"), t.units, t.calendar
    finally:
        os.remove(tmp)


def bajar(ruta, var, anio, destino):
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    try:
        if FUENTE == "s3":
            raise requests.ConnectionError
        t, v, uni, cal = por_thredds(ruta, var)
    except (requests.RequestException, IOError):
        t, v, uni, cal = por_s3(ruta, var, destino)
        with _l:
            CUENTA["s3"] += 1
    f = cftime.num2date(t, uni, cal)
    if {x.year for x in f} != {anio}:
        raise ValueError(f"fechas fuera de {anio}")
    dias = np.array([[x.year, x.month, x.day] for x in f], "i2")
    tmp = destino + ".tmp"
    with open(tmp, "wb") as h:
        np.savez_compressed(h, v=v, dias=dias, cal=cal, url=DAP + ruta)
    os.replace(tmp, destino)


def por_thredds(ruta, var):
    dds = pedir(DAP + ruta + ".dds").decode()
    n = int(re.search(rf"Float32 {var}\[time = (\d+)\]\[lat = 600\]\[lon = 1440\]", dds)[1])
    das = pedir(DAP + ruta + ".das").decode()
    bt = re.search(r"\btime \{(.*?)\}", das, re.S)[1]
    uni = re.search(r'String units "(.*?)"', bt)[1]
    cal = re.search(r'String calendar "(.*?)"', bt)[1]
    q = f"time[0:1:{n-1}],{var}.{var}[0:1:{n-1}][{I0}:1:{I1}][{J0}:1:{J1}]".replace("[", "%5B").replace("]", "%5D")
    url, forma = DAP + ruta + ".dods?" + q, (n, I1 - I0 + 1, J1 - J0 + 1)
    for k in range(4):                          # el servidor a veces corta la respuesta: se valida el largo
        c = pedir(url)
        i = c.find(b"\nData:\n") + 7
        nt, nv = n * 8, int(np.prod(forma)) * 4
        if i > 6 and len(c) == i + 8 + nt + 8 + nv:
            break
        time.sleep(5)
    else:
        raise IOError("respuesta incompleta")
    cab = c[:i]                                  # el orden de las variables lo decide el servidor
    if cab.index(b"Float64 time[") < cab.index(b"Float32 " + var.encode() + b"["):
        it, iv = i + 8, i + 16 + nt
    else:
        iv, it = i + 8, i + 16 + nv
    if int.from_bytes(c[it - 4:it], "big") != n or int.from_bytes(c[iv - 4:iv], "big") != nv // 4:
        raise IOError("cabecera binaria inesperada")
    t = np.frombuffer(c, ">f8", n, it)
    v = np.frombuffer(c, ">f4", nv // 4, iv).reshape(forma).astype("<f4")
    return t, v, uni, cal


def huella(f):
    h = hashlib.sha256()
    with open(f, "rb") as x:
        for b in iter(lambda: x.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def armar(raiz, var, m, e, rutas, cache):
    anios = sorted(rutas)
    partes = os.path.basename(rutas[anios[0]]).split("_")      # var day modelo esc miembro malla anio version
    malla, miembro = partes[-3], partes[-4]
    f = os.path.join(raiz, var, e, f"{var}_day_{m}_{e}_{miembro}_{malla}_peru_{anios[0]}-{anios[-1]}_{VERSION}.nc")
    os.makedirs(os.path.dirname(f), exist_ok=True)
    loc = os.path.join(os.path.dirname(cache(anios[0])), "armado.nc.tmp")   # se arma en disco local y luego se copia
    Z = [np.load(cache(a)) for a in anios]
    cal = str(Z[0]["cal"])
    uni = "days since 1950-01-01 12:00:00"
    dias = np.concatenate([z["dias"] for z in Z])
    t = cftime.date2num([cftime.datetime(*map(int, d), 12, calendar=cal) for d in dias], uni, cal).astype("i4")
    if np.any(np.diff(t) <= 0):
        raise ValueError(f"{m} {e}: fechas repetidas o desordenadas")
    huecos = int((np.diff(t) - 1).sum())
    with netCDF4.Dataset(loc, "w") as d:
        for k, x in (("time", len(t)), ("lat", len(LAT)), ("lon", len(LON))):
            d.createDimension(k, x)
        w = d.createVariable("time", "i4", ("time",)); w.units, w.calendar, w[:] = uni, cal, t
        w = d.createVariable("lat", "f8", ("lat",)); w.units, w.standard_name, w[:] = "degrees_north", "latitude", LAT
        w = d.createVariable("lon", "f8", ("lon",)); w.units, w.standard_name, w[:] = "degrees_east", "longitude", LON
        w = d.createVariable(var, "f4", ("time", "lat", "lon"), zlib=True, complevel=4, shuffle=True,
                             chunksizes=(min(730, len(t)), 19, 13), fill_value=np.float32(1e20))
        w.units = {"pr": "kg m-2 s-1", "hurs": "%", "huss": "kg kg-1", "rsds": "W m-2", "rlds": "W m-2",
                   "sfcWind": "m s-1"}.get(var, "K")
        w.set_auto_mask(False)
        i = 0
        for z in Z:
            v = z["v"]; w[i:i + len(v)] = v; i += len(v)
        d.setncatts({"Conventions": "CF-1.7", "source_id": m, "experiment_id": e, "variant_label": miembro,
                     "grid_label": malla, "dataset": "NEX-GDDP-CMIP6", "dataset_version": VERSION[1:],
                     "origen": os.path.dirname(str(Z[0]["url"])), "recorte": "Peru, sin remuestreo ni redondeo"})
    with netCDF4.Dataset(loc) as d:                     # relectura: debe ser identica bit a bit
        d.set_auto_mask(False); i = 0
        for z in Z:
            v = z["v"]
            if d[var][i:i + len(v)].tobytes() != v.tobytes():
                raise IOError(f"{f}: la relectura no coincide")
            i += len(v)
    sha = huella(loc)
    shutil.copyfile(loc, f + ".tmp")
    if huella(f + ".tmp") != sha:
        raise IOError(f"{f}: la copia no coincide")
    os.replace(f + ".tmp", f)
    os.remove(loc)
    for z in Z:
        z.close()
    for a in anios:
        os.remove(cache(a))
    c = os.path.join(raiz, "catalogo.csv")
    nuevo = not os.path.exists(c)
    with open(c, "a", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        if nuevo:
            w.writerow("variable modelo escenario miembro malla calendario version anio_ini anio_fin n_anios n_dias dias_faltantes MB archivo sha256".split())
        w.writerow([var, m, e, miembro, malla, cal, VERSION, anios[0], anios[-1], len(anios), len(t), huecos,
                    round(os.path.getsize(f) / 1e6, 1), os.path.relpath(f, raiz).replace("\\", "/"), sha])
    return f


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("salida"); p.add_argument("--vars", default="pr"); p.add_argument("--modelos", default="")
    p.add_argument("--esc", default=",".join(ESC)); p.add_argument("--anios", default="1950-2100")
    p.add_argument("--hilos", type=int, default=4); p.add_argument("--max", type=int, default=0)
    p.add_argument("--solo-armar", action="store_true")
    p.add_argument("--cache", default="")
    a = p.parse_args(); raiz = os.path.abspath(a.salida); os.makedirs(raiz, exist_ok=True)
    y0, y1 = map(int, a.anios.split("-")); fallas = 0
    for var in a.vars.split(","):
        inv = inventario(var); mods = sorted({m for m, _ in inv})
        if a.modelos == "todos":
            pass
        elif a.modelos:
            mods = [m for m in mods if m in a.modelos.split(",")]
        else:
            mods = [m for m in mods if all((m, e) in inv for e in ESC)]
        def cache(m, e, y): return os.path.join(a.cache or os.path.join(raiz, "_cache"), var, e, m, f"{y}.npz")
        grupos = {}
        for m in mods:
            for e in a.esc.split(","):
                r = {y: k for y, k in inv.get((m, e), {}).items() if y0 <= y <= y1}
                d = os.path.join(raiz, var, e)
                hecho = r and os.path.isdir(d) and any(
                    x.startswith(f"{var}_day_{m}_{e}_") and x.endswith(f"_peru_{min(r)}-{max(r)}_{VERSION}.nc") for x in os.listdir(d))
                if r and not hecho:
                    grupos[m, e] = r
        pend = [(m, e, y, k) for (m, e), r in grupos.items() for y, k in sorted(r.items()) if not os.path.exists(cache(m, e, y))]
        falta = {g: sum(1 for t in pend if t[:2] == g) for g in grupos}
        total = len(pend); pend = [] if a.solo_armar else (pend[:a.max] if a.max else pend)
        log(raiz, f"{var}: {len(mods)} modelos, {len(grupos)} series por completar, {total} archivos-anio pendientes")
        def intenta_armar(g):
            nonlocal fallas
            try:
                with _nc:
                    f = armar(raiz, var, *g, grupos[g], lambda y: cache(*g, y))
                log(raiz, "armado " + os.path.basename(f))
            except Exception as x:
                fallas += 1; log(raiz, f"FALLA al armar {g}: {x}")
        for g in [g for g in grupos if falta[g] == 0]:
            intenta_armar(g)
        t0, n = time.time(), 0
        with ThreadPoolExecutor(a.hilos) as ex:
            fut = {ex.submit(bajar, k, var, y, cache(m, e, y)): (m, e, y) for m, e, y, k in pend}
            for f in as_completed(fut):
                m, e, y = fut[f]; n += 1
                try:
                    f.result(); falta[m, e] -= 1
                    if falta[m, e] == 0:
                        intenta_armar((m, e))
                except Exception as x:
                    fallas += 1; log(raiz, f"FALLA {var} {m} {e} {y}: {str(x)[:160]}")
                if n % 50 == 0:
                    s = (time.time() - t0) / n; log(raiz, f"{var}: {n}/{len(pend)}, {s:.2f} s/archivo, faltan {s*(len(pend)-n)/3600:.1f} h")
    log(raiz, f"FIN, fallas: {fallas}, anios por S3: {CUENTA['s3']}")
    sys.exit(3 if fallas else 0)


if __name__ == "__main__":
    main()
