import io
import os
import re
import json
import zipfile
import requests
import pdfplumber
import pandas as pd
from bs4 import BeautifulSoup
from datetime import datetime, timezone, timedelta
from urllib.parse import quote

PERU_TZ = timezone(timedelta(hours=-5))
AHORA = datetime.now(PERU_TZ)
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
BARRA_OBJ = "PIURA OESTE 220"  # Cambiar a "TALARA 220" si deseas esa barra

MESES_COES = {
    1: "01_ENERO", 2: "02_FEBRERO", 3: "03_MARZO", 4: "04_ABRIL",
    5: "05_MAYO", 6: "06_JUNIO", 7: "07_JULIO", 8: "08_AGOSTO",
    9: "09_SEPTIEMBRE", 10: "10_OCTUBRE", 11: "11_NOVIEMBRE", 12: "12_DICIEMBRE",
}

def cargar_respaldo():
    if os.path.exists("datos.json"):
        with open("datos.json", "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "glp_lista_soles_kg": 3.8468,
        "tc_sunat_venta": 3.496,
        "cmg_real_usd_mwh": 50.85,
        "cmg_24h_usd": [50.85] * 24,
        "barra": BARRA_OBJ,
    }

def obtener_tc_sunat():
    r = requests.get("https://api.apis.net.pe/v1/tipo-cambio-sunat", headers=HEADERS, timeout=15)
    r.raise_for_status()
    return float(r.json()["venta"])

def obtener_glp_talara():
    url = "https://www.petroperu.com.pe/productos/lista-de-precios-en-nuestras-plantas/"
    soup = BeautifulSoup(requests.get(url, headers=HEADERS, timeout=20).text, "html.parser")
    pdf_url = next(a["href"] for a in soup.find_all("a", href=True) if ".pdf" in a["href"].lower())
    if not pdf_url.startswith("http"):
        pdf_url = "https://www.petroperu.com.pe" + pdf_url

    pdf_bytes = requests.get(pdf_url, headers=HEADERS, timeout=25).content
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        texto = pdf.pages[0].extract_text() or ""

    match = re.search(r"TALARA\s+(\d+\.\d{4})", texto)
    if not match:
        raise ValueError("No se halló GLP TALARA en el PDF.")
    return float(match.group(1))

def obtener_cmg_24h_coes():
    mes_str = MESES_COES[AHORA.month]
    dia_str = f"{AHORA.day:02d}"
    rutas = [
        f"Operación/Programa de Operación/Programa Diario/{AHORA.year}/{mes_str}/Día {dia_str}/",
        f"Operación/Programa de Operación/Programa Diario/{AHORA.year}/{mes_str}/Dia {dia_str}/",
    ]
    api_lista = "https://www.coes.org.pe/Portal/browser/vistadatos"
    url_dl = "https://www.coes.org.pe/Portal/browser/download?url="

    for ruta in rutas:
        resp = requests.post(
            api_lista,
            data={"baseDirectory": ruta, "url": ruta, "indicador": "1", "initialLink": ""},
            headers=HEADERS,
            timeout=20,
        )
        if resp.status_code != 200:
            continue
        zips = re.findall(r'([^"\'<>]+?(?:yupana|resultado)[^"\'<>]*?\.zip)', resp.text, flags=re.IGNORECASE)
        if not zips:
            continue

        zip_rel = zips[0].lstrip("/")
        if not zip_rel.lower().startswith("operaci"):
            zip_rel = ruta + os.path.basename(zip_rel)

        zbytes = requests.get(url_dl + quote(zip_rel), headers=HEADERS, timeout=40).content
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            csv_name = next((n for n in zf.namelist() if re.search(r"cmg[-_]?barra.*\.csv$", n, re.IGNORECASE)), None)
            if not csv_name:
                continue
            with zf.open(csv_name) as f:
                df = pd.read_csv(f, sep=None, engine="python")
            fila = df[df.iloc[:, 0].astype(str).str.contains(BARRA_OBJ, case=False, na=False)]
            if fila.empty:
                continue
            vals = pd.to_numeric(fila.iloc[0, 1:], errors="coerce").dropna().values
            if len(vals) >= 48:
                return [round(float((vals[2*i] + vals[2*i+1]) / 2.0), 2) for i in range(24)]
            if len(vals) >= 24:
                return [round(float(vals[i]), 2) for i in range(24)]
    raise RuntimeError("No se encontró CMgBarra.csv del día en el COES.")

def main():
    datos = cargar_respaldo()
    estado = {}

    try:
        datos["tc_sunat_venta"] = obtener_tc_sunat()
        estado["tc"] = "OK"
    except Exception as e:
        estado["tc"] = f"Respaldo ({e})"

    try:
        datos["glp_lista_soles_kg"] = obtener_glp_talara()
        estado["glp"] = "OK"
    except Exception as e:
        estado["glp"] = f"Respaldo ({e})"

    try:
        cmg_24h = obtener_cmg_24h_coes()
        datos["cmg_24h_usd"] = cmg_24h
        # Toma el CMg de la hora actual en Perú como referencia vigente
        hora_idx = max(0, min(23, AHORA.hour))
        datos["cmg_real_usd_mwh"] = cmg_24h[hora_idx]
        estado["coes"] = "OK"
    except Exception as e:
        estado["coes"] = f"Respaldo ({e})"

    datos["barra"] = BARRA_OBJ
    datos["actualizado_peru"] = AHORA.strftime("%d/%m/%Y %H:%M (Hora Perú)")
    datos["estado_fuentes"] = estado

    with open("datos.json", "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)

    print("datos.json generado:", json.dumps(estado, ensure_ascii=False))

if __name__ == "__main__":
    main()
