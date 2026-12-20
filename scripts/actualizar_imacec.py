"""Actualiza datos/imacec.json con las variaciones anuales del Imacec y del
Imacec no minero (calculadas desde los índices), desde la API del Banco Central de Chile (BDE).

Usa los secrets BCCH_BDE_USER y BCCH_BDE_PASS (el workflow los pasa como BCCH_USER y BCCH_PASS). Si un código de serie no está en
datos/series.json, lo busca por el título entre las series mensuales y,
si encuentra exactamente una, lo anota. Si no puede decidir, se detiene sin
tocar los datos y deja en el registro la lista de candidatas.
"""
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request

API = "https://si3.bcentral.cl/SieteRestWS/SieteRestWS.ashx"
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATOS = os.path.join(RAIZ, "datos", "imacec.json")
SERIES = os.path.join(RAIZ, "datos", "series.json")
MESES = 24  # cuántos meses se guardan; la página muestra los últimos 13


def aviso(texto):
    """Escribe en el registro y, dentro de GitHub Actions, como anotación visible."""
    print(texto)
    if os.environ.get("GITHUB_ACTIONS"):
        print("::notice::" + texto.replace("\n", "%0A"))


def llamar(**params):
    usuario = os.environ.get("BCCH_USER", "").strip()
    clave = os.environ.get("BCCH_PASS", "").strip("\r\n")
    if not usuario or not clave:
        sys.exit("Faltan los secrets BCCH_BDE_USER y/o BCCH_BDE_PASS en el repositorio")
    params.update(user=usuario, **{"pass": clave})
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "club-finanzas-datos/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        crudo = r.read()
        estado, tipo = r.status, r.headers.get("Content-Type")
    try:
        texto = crudo.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        texto = crudo.decode("latin-1").strip()
    try:
        d = json.loads(texto)
    except ValueError:
        muestra = texto[:400].replace(usuario, "***").replace(clave, "***")
        sys.exit("La API no devolvió JSON (función %s, HTTP %s, %s, %d bytes): %r"
                 % (params.get("function"), estado, tipo, len(crudo), muestra))
    if d.get("Codigo") != 0:
        sys.exit("Error de la API del Banco Central: %s %s" % (d.get("Codigo"), d.get("Descripcion")))
    return d


def buscar(regla):
    """Busca entre las series mensuales la que cumple la regla de títulos."""
    infos = llamar(function="SearchSeries", frequency="MONTHLY").get("SeriesInfos") or []
    def cumple(s):
        t = (s.get("spanishTitle") or "").lower()
        if not all(p in t for p in regla["debe_tener"]):
            return False
        if any(p in t for p in regla["no_debe_tener"]):
            return False
        return "índice" in t or "indice" in t
    hallados = [s for s in infos if cumple(s)]
    if len(hallados) != 1:
        cand = [s for s in infos if (s.get("seriesId") or "").startswith("F032.IMC.")]
        aviso("No pude elegir una sola serie (%d coincidencias). Candidatas (series F032.IMC):\n" % len(hallados)
              + "\n".join("%s | %s" % (s.get("seriesId"), s.get("spanishTitle")) for s in cand[:120]))
        sys.exit("Completa el código a mano en datos/series.json")
    aviso("Serie elegida: %s | %s" % (hallados[0]["seriesId"], hallados[0]["spanishTitle"]))
    return hallados[0]["seriesId"]


def traer(codigo, desde):
    d = llamar(function="GetSeries", timeseries=codigo, firstdate=desde.isoformat())
    serie = d.get("Series") or {}
    out = {}
    for o in serie.get("Obs") or []:
        if o.get("statusCode") != "OK" or o.get("value") in (None, "", "NaN"):
            continue
        dia, mes, anio = o["indexDateString"].split("-")
        out["%s-%s" % (anio, mes)] = float(o["value"])
    if not out:
        sys.exit("La serie %s no trajo datos" % codigo)
    return out


def var_anual(indice):
    """Variación porcentual contra el mismo mes del año anterior, a un decimal."""
    out = {}
    for m, v in indice.items():
        previo = "%d-%s" % (int(m[:4]) - 1, m[5:])
        if previo in indice and indice[previo]:
            out[m] = round((v / indice[previo] - 1) * 100, 1)
    return out


def main():
    with open(SERIES, encoding="utf-8") as f:
        conf = json.load(f)
    reglas = conf["imacec"]
    cambio_conf = False
    for nombre, regla in reglas.items():
        if not regla["codigo"]:
            regla["codigo"] = buscar(regla)
            cambio_conf = True

    hoy = dt.date.today()
    desde = dt.date(hoy.year - 3, 1, 1)
    total = var_anual(traer(reglas["imacec"]["codigo"], desde))
    nomin = var_anual(traer(reglas["no_minero"]["codigo"], desde))

    meses = sorted(total)[-MESES:]
    ultimo = meses[-1]
    datos = {
        "indicador": "IMACEC",
        "actualizado": hoy.isoformat(),
        "fuente": "Banco Central de Chile, Base de Datos Estadísticos",
        "unidad": "variación anual, %",
        "meses": [{"mes": m, "imacec": total[m], "no_minero": nomin.get(m)} for m in meses],
    }

    previo = None
    if os.path.exists(DATOS):
        with open(DATOS, encoding="utf-8") as f:
            previo = json.load(f)
    if previo and previo.get("meses") == datos["meses"] and not previo.get("nota"):
        aviso("Sin datos nuevos (último mes: %s)." % ultimo)
    else:
        with open(DATOS, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=2)
            f.write("\n")
        aviso("Imacec actualizado hasta %s: %s %%, no minero %s %%" % (ultimo, total[ultimo], nomin.get(ultimo)))

    if cambio_conf:
        with open(SERIES, "w", encoding="utf-8") as f:
            json.dump(conf, f, ensure_ascii=False, indent=2)
            f.write("\n")


if __name__ == "__main__":
    main()
