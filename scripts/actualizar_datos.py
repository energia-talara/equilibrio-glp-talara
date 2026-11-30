import json
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests

TZ_PERU = ZoneInfo("America/Lima")
ARCHIVO_SALIDA = "datos.json"

HEADERS_BROWSER = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-PE,es;q=0.9,en;q=0.8",
}


def cargar_respaldo():
    base = {
        "glp_lista_soles_kg": 3.8468,
        "tc_sunat_venta": 3.465,
        "cmg_real_usd_mwh": 65.87,
        "cmg_24h_usd": [65.87] * 24,
        "barra": "PIURA OESTE 220",
        "actualizado_peru": "",
        "estado_fuentes": {},
    }
    if os.path.exists(ARCHIVO_SALIDA):
        try:
            with open(ARCHIVO_SALIDA, "r", encoding="utf-8") as f:
                prev = json.load(f)
            base.update(prev)
        except Exception:
            pass
    return base


def obtener_tc(respaldo_tc):
    # 1. API SUNAT (apis.net.pe)
    try:
        r = requests.get(
            "https://api.apis.net.pe/v1/tipo-cambio-sunat",
            headers=HEADERS_BROWSER,
            timeout=15,
        )
        if r.ok:
            data = r.json()
            venta = float(data.get("venta", 0))
            if 2.5 < venta < 5.5:
                return round(venta, 3), "OK"
    except Exception:
        pass

    # 2. Respaldo abierto (open.er-api.com)
    try:
        r = requests.get(
            "https://open.er-api.com/v6/latest/USD",
            headers=HEADERS_BROWSER,
            timeout=15,
        )
        if r.ok:
            pen = float(r.json().get("rates", {}).get("PEN", 0))
            if 2.5 < pen < 5.5:
                return round(pen, 3), "OK (Referencial)"
    except Exception:
        pass

    return respaldo_tc, "Respaldo (sin respuesta TC)"


def extraer_cmg_de_html(html_texto):
    """Busca PIURA OESTE 220 o TALARA 220 en la tabla HTML del COES y devuelve CM Total en S//MWh."""
    filas = re.findall(r"<tr[^>]*>(.*?)</tr>", html_texto, flags=re.IGNORECASE | re.DOTALL)
    for barra_objetivo in ("PIURA OESTE 220", "TALARA 220", "PIURA"):
        for fila in filas:
            if barra_objetivo in fila.upper():
                celdas = re.findall(r"<td[^>]*>(.*?)</td>", fila, flags=re.IGNORECASE | re.DOTALL)
                limpias = [re.sub(r"<[^>]+>", "", c).strip() for c in celdas]
                # La última celda numérica corresponde a CM Total (S//MWh)
                numeros = []
                for c in limpias:
                    c_norm = c.replace(",", "")
                    if re.fullmatch(r"\d+(\.\d+)?", c_norm):
                        numeros.append(float(c_norm))
                if numeros:
                    return numeros[-1], barra_objetivo
    return None, None


def obtener_cmg_tiempo_real(tc_venta, respaldo_usd, respaldo_24h):
    """Consulta Costos Marginales en Tiempo Real del COES para la hora actual o anterior."""
    ahora = datetime.now(TZ_PERU)
    url_index = "https://www.coes.org.pe/Portal/mercadomayorista/costosmarginales/index"
    url_post = "https://www.coes.org.pe/Portal/mercadomayorista/costosmarginales/consultar"

    session = requests.Session()
    session.headers.update(HEADERS_BROWSER)

    try:
        # Inicia sesión para obtener cookies del portal COES
        session.get(url_index, timeout=20)
    except Exception as e:
        return respaldo_usd, respaldo_24h, "PIURA OESTE 220", f"Respaldo (error conexión COES: {e})"

    headers_ajax = {
        "Referer": url_index,
        "Origin": "https://www.coes.org.pe",
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    }

    # Prueba hora actual, -1h y -2h por si el último bloque aún no se publica
    for retroceso in (0, 1, 2):
        dt = ahora - timedelta(hours=retroceso)
        fecha_str = dt.strftime("%d/%m/%Y")
        hora_str = dt.strftime("%H:00")

        payload = {
            "fecha": fecha_str,
            "hora": hora_str,
            "defecto": "0",
            "tipo": "1",
        }
        try:
            r = session.post(url_post, data=payload, headers=headers_ajax, timeout=25)
            if r.ok and len(r.text) > 200:
                cm_soles, barra = extraer_cmg_de_html(r.text)
                if cm_soles is not None and cm_soles > 0:
                    cm_usd = round(cm_soles / tc_venta, 2)
                    curva = list(respaldo_24h) if len(respaldo_24h) == 24 else [cm_usd] * 24
                    curva[dt.hour] = cm_usd
                    estado = f"OK Tiempo Real ({fecha_str} {hora_str} - S/ {cm_soles:.2f}/MWh)"
                    return cm_usd, curva, barra, estado
        except Exception:
            continue

    return (
        respaldo_usd,
        respaldo_24h,
        "PIURA OESTE 220",
        "Respaldo (COES no devolvió tabla Tiempo Real)",
    )


def main():
    datos = cargar_respaldo()
    ahora_str = datetime.now(TZ_PERU).strftime("%d/%m/%Y %H:%M (Hora Perú)")

    tc, estado_tc = obtener_tc(datos["tc_sunat_venta"])
    cmg_usd, cmg_24h, barra, estado_coes = obtener_cmg_tiempo_real(
        tc, datos["cmg_real_usd_mwh"], datos.get("cmg_24h_usd", [])
    )

    datos["tc_sunat_venta"] = tc
    datos["cmg_real_usd_mwh"] = cmg_usd
    datos["cmg_24h_usd"] = cmg_24h
    datos["barra"] = barra
    datos["actualizado_peru"] = ahora_str
    datos["estado_fuentes"] = {
        "tc": estado_tc,
        "glp": "Manual/Lista vigente (Petroperú bloquea descarga automática)",
        "coes": estado_coes,
    }

    with open(ARCHIVO_SALIDA, "w", encoding="utf-8") as f:
        json.dump(datos, f, indent=2, ensure_ascii=False)

    print("Actualización finalizada:", json.dumps(datos["estado_fuentes"], ensure_ascii=False))


if __name__ == "__main__":
    main()
