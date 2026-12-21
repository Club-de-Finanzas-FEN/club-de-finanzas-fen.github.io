"""Actualiza los archivos de datos/ con series del Banco Central de Chile (API BDE).

Uso:  python scripts/actualizar_datos.py imacec ipc tpm [--completo]

- Primera vez (o con --completo, o con la variable COMPLETO=true): baja toda la
  historia de cada serie listada en datos/series.json y la empalma por tasas.
- Series de tasas diarias (tipo "cambios", como la TPM): guarda solo los días
  en que la tasa cambia; la actualización diaria revisa los últimos 400 días.
- Después: baja solo los últimos meses de la serie principal de cada columna
  y los reemplaza en el archivo, así recoge el dato nuevo y las revisiones
  recientes sin volver a bajar décadas de historia.

Credenciales: variables BCCH_USER y BCCH_PASS (en GitHub, los secrets
BCCH_BDE_USER y BCCH_BDE_PASS).
"""
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request

API = "https://si3.bcentral.cl/SieteRestWS/SieteRestWS.ashx"
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERIES = os.path.join(RAIZ, "datos", "series.json")
MESES_RECIENTES = 36  # ventana de la actualización diaria (incluye 12 meses para la variación anual)


def aviso(texto):
    """Escribe en el registro y, dentro de GitHub Actions, como anotación visible."""
    print(texto)
    if os.environ.get("GITHUB_ACTIONS"):
        print("::notice::" + texto.replace("\n", "%0A"))


class ErrorAPI(Exception):
    pass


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
        raise ErrorAPI("la API no devolvió JSON (HTTP %s, %s, %d bytes): %r" % (estado, tipo, len(crudo), muestra))
    if d.get("Codigo") != 0:
        raise ErrorAPI("%s %s" % (d.get("Codigo"), d.get("Descripcion")))
    return d


def traer(codigo, desde, diario=False):
    """Devuelve {"AAAA-MM": valor} (o {"AAAA-MM-DD": valor} si diario) con las observaciones válidas."""
    d = llamar(function="GetSeries", timeseries=codigo, firstdate=desde.isoformat())
    out = {}
    for o in (d.get("Series") or {}).get("Obs") or []:
        if o.get("statusCode") != "OK" or o.get("value") in (None, "", "NaN"):
            continue
        dia, mes, anio = o["indexDateString"].split("-")
        clave = "%s-%s-%s" % (anio, mes, dia) if diario else "%s-%s" % (anio, mes)
        out[clave] = float(o["value"])
    return out


def var_anual(indice):
    """Variación porcentual contra el mismo mes del año anterior, a un decimal."""
    out = {}
    for m, v in indice.items():
        previo = "%d-%s" % (int(m[:4]) - 1, m[5:])
        if indice.get(previo):
            out[m] = round((v / indice[previo] - 1) * 100, 1)
    return out


def var_mensual(indice):
    """Variación porcentual contra el mes anterior, a un decimal."""
    out = {}
    for m, v in indice.items():
        a, mm = int(m[:4]), int(m[5:7])
        previo = "%d-%02d" % (a - 1, 12) if mm == 1 else "%d-%02d" % (a, mm - 1)
        if indice.get(previo):
            out[m] = round((v / indice[previo] - 1) * 100, 1)
    return out


def directo(tasa):
    """La serie ya viene como tasa publicada (por ejemplo la variación oficial del INE)."""
    return {m: round(v, 1) for m, v in tasa.items()}


MEDIDAS = {"var_anual": var_anual, "var_mensual": var_mensual, "directo": directo}


def buscar(conf, frecuencia="MONTHLY"):
    """Lista las series que calzan con las palabras de 'buscar', para elegir códigos."""
    infos = llamar(function="SearchSeries", frequency=frecuencia).get("SeriesInfos") or []
    pal = [p.lower() for p in conf.get("buscar", [])]
    pref = conf.get("buscar_prefijo", "")
    excl = conf.get("buscar_excluir", [])
    cand = [s for s in infos
            if (s.get("seriesId") or "").startswith(pref)
            and not any(x in (s.get("seriesId") or "") for x in excl)
            and all(p in (s.get("spanishTitle") or "").lower() for p in pal)]
    aviso("Series candidatas para %s (%d):\n" % (conf["indicador"], len(cand))
          + "\n".join("%s | %s" % (s.get("seriesId"), s.get("spanishTitle")) for s in cand[:400]))


def columna(spec, desde, completo):
    """Una columna del archivo, empalmando los códigos por orden de prioridad."""
    if isinstance(spec, list):
        spec = {"codigos": spec}
    codigos, por_defecto = spec["codigos"], spec.get("medida", "var_anual")
    valores, tramos = {}, []
    for i, entrada in enumerate(codigos if completo else codigos[:1]):
        # Cada código puede ser un texto o {"codigo": ..., "medida": ...} si se calcula distinto.
        if isinstance(entrada, dict):
            codigo, medida = entrada["codigo"], MEDIDAS[entrada.get("medida", por_defecto)]
        else:
            codigo, medida = entrada, MEDIDAS[por_defecto]
        try:
            serie = medida(traer(codigo, desde))
        except ErrorAPI as e:
            if i == 0:
                sys.exit("No pude bajar la serie principal %s: %s" % (codigo, e))
            aviso("Salto la serie %s: %s" % (codigo, e))
            continue
        nuevos = sorted(m for m in serie if m not in valores)
        for m in nuevos:
            valores[m] = serie[m]
        if nuevos:
            tramos.append({"codigo": codigo, "desde": nuevos[0], "hasta": nuevos[-1], "meses": len(nuevos)})
    return valores, tramos


DIAS_RECIENTES = 400  # ventana de la actualización diaria de las series de tasas


def guardar(ruta, datos):
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=1)
        f.write("\n")


def actualizar_cambios(conf, ruta, previo, completo):
    """Series diarias que se mueven por decisiones (como la TPM): guarda solo los días en que cambia."""
    hoy = dt.date.today()
    if completo:
        desde = dt.date.fromisoformat(conf["historia_desde"])
    else:
        desde = hoy - dt.timedelta(days=DIAS_RECIENTES)
    try:
        serie = traer(conf["codigo"], desde, diario=True)
    except ErrorAPI as e:
        if conf.get("buscar_prefijo"):
            buscar(conf, "DAILY")
        sys.exit("No pude bajar la serie %s: %s" % (conf["codigo"], e))
    if not serie:
        sys.exit("La serie %s vino vacía" % conf["codigo"])
    nuevos = []
    for fecha in sorted(serie):
        v = round(serie[fecha], 2)
        if not nuevos or nuevos[-1]["valor"] != v:
            nuevos.append({"fecha": fecha, "valor": v})
    ultimo_dia = max(serie)
    if completo:
        cambios = nuevos
    else:
        # Conserva la historia anterior a la ventana y reemplaza la ventana con lo recién bajado.
        corte = nuevos[0]["fecha"]
        cambios = [c for c in previo["cambios"] if c["fecha"] < corte]
        for c in nuevos:
            if not cambios or cambios[-1]["valor"] != c["valor"]:
                cambios.append(c)
    datos = {
        "indicador": conf["indicador"],
        "fuente": conf["fuente"],
        "unidad": conf["unidad"],
        "historia_completa": True,
        "actualizado": hoy.isoformat(),
        "codigo": conf["codigo"],
        "ultimo_dia": ultimo_dia,
        "cambios": cambios,
    }
    if previo and previo.get("cambios") == cambios and previo.get("historia_completa"):
        aviso("%s: sin cambios (vigente %s desde %s)." % (conf["indicador"], cambios[-1]["valor"], cambios[-1]["fecha"]))
        return
    guardar(ruta, datos)
    aviso("%s %s: %d cambios desde %s. Vigente: %s desde %s (dato al %s)" % (
        conf["indicador"], "historia completa" if completo else "actualización", len(cambios),
        cambios[0]["fecha"], cambios[-1]["valor"], cambios[-1]["fecha"], ultimo_dia))


def actualizar(nombre, completo_pedido):
    with open(SERIES, encoding="utf-8") as f:
        conf = json.load(f)[nombre]
    if conf.get("tipo") == "cambios":
        ruta = os.path.join(RAIZ, conf["archivo"])
        previo = None
        if os.path.exists(ruta):
            with open(ruta, encoding="utf-8") as f:
                previo = json.load(f)
        completo = completo_pedido or not (previo and previo.get("historia_completa"))
        return actualizar_cambios(conf, ruta, previo, completo)
    if not all((c if isinstance(c, list) else c["codigos"]) for c in conf["columnas"].values()):
        buscar(conf)
        sys.exit("%s: faltan códigos en datos/series.json (ver candidatas arriba)" % conf["indicador"])
    ruta = os.path.join(RAIZ, conf["archivo"])
    previo = None
    if os.path.exists(ruta):
        with open(ruta, encoding="utf-8") as f:
            previo = json.load(f)
    completo = completo_pedido or not (previo and previo.get("historia_completa"))

    hoy = dt.date.today()
    if completo:
        desde = dt.date.fromisoformat(conf["historia_desde"])
    else:
        ultimo = previo["meses"][-1]["mes"]
        a, m = int(ultimo[:4]), int(ultimo[5:7])
        total = a * 12 + (m - 1) - MESES_RECIENTES
        desde = dt.date(total // 12, total % 12 + 1, 1)

    cols, empalme = {}, {}
    for col, spec in conf["columnas"].items():
        cols[col], empalme[col] = columna(spec, desde, completo)

    principal = next(iter(conf["columnas"]))
    if completo:
        filas = {}
    else:
        filas = {f["mes"]: dict(f) for f in previo["meses"]}
        empalme = previo.get("empalme", {})
    for col, valores in cols.items():
        for mes, v in valores.items():
            filas.setdefault(mes, {"mes": mes})[col] = v
    meses = []
    for mes in sorted(filas):
        if principal not in filas[mes]:
            continue
        fila = {"mes": mes}
        for col in conf["columnas"]:
            fila[col] = filas[mes].get(col)
        meses.append(fila)

    datos = {
        "indicador": conf["indicador"],
        "fuente": conf["fuente"],
        "unidad": conf["unidad"],
        "historia_completa": True,
        "actualizado": hoy.isoformat(),
        "empalme": empalme,
        "meses": meses,
    }
    if previo and previo.get("meses") == meses and previo.get("historia_completa"):
        aviso("%s: sin datos nuevos (último mes %s)." % (conf["indicador"], meses[-1]["mes"]))
        return
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=1)
        f.write("\n")
    u = meses[-1]
    aviso("%s %s: %s desde %s hasta %s (%d meses). Último: %s" % (
        conf["indicador"], "historia completa" if completo else "actualización",
        "bajé" if completo else "revisé", meses[0]["mes"] if completo else desde.isoformat()[:7],
        u["mes"], len(meses), ", ".join("%s %s" % (k, v) for k, v in u.items() if k != "mes")))


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit("Uso: python scripts/actualizar_datos.py <indicador> [--completo]")
    completo = "--completo" in sys.argv or os.environ.get("COMPLETO", "").lower() == "true"
    fallas = []
    for nombre in args:
        try:
            actualizar(nombre, completo)
        except SystemExit as e:
            if e.code in (None, 0):
                continue
            aviso("Falló %s: %s" % (nombre, e.code))
            fallas.append(nombre)
    if fallas:
        sys.exit("Fallaron: %s (los demás se guardaron igual)" % ", ".join(fallas))
