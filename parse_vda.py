#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Produce neve-vda.json con l'altezza neve al suolo delle stazioni della Valle d'Aosta.

Fonte primaria: feed Meteo 3R di Arpa Piemonte (che pubblica anche le stazioni VdA),
aggiornato ogni 30 minuti, formato JSON — molto più affidabile del parsing dei PDF.
  https://staticm3r.arpa.piemonte.it/meteo3r_production/misure/misureAnagrafica.json
  https://staticm3r.arpa.piemonte.it/meteo3r_production/misure/misure_VDA_<CODSTAZ>.json

Riserva: se il feed Meteo 3R non è raggiungibile o non dà stazioni con neve,
si ripiega sui bollettini nivometrici PDF del Centro Funzionale VdA.

Uso:
    python3 parse_vda.py             # scrive neve-vda.json
    python3 parse_vda.py --self-test # test interni (Meteo3R + PDF)
"""

import io
import json
import re
import sys
import time
import datetime
import urllib.request

# --------------------------------------------------------------------------
# FONTE PRIMARIA: Meteo 3R
# --------------------------------------------------------------------------
M3R_BASE = "https://staticm3r.arpa.piemonte.it/meteo3r_production/misure/"
M3R_REGISTRY = M3R_BASE + "misureAnagrafica.json"
VDA_NET = "VDA"
UA = {"User-Agent": "meteo-limone/2.0 (+https://github.com/tasso1891/Meteo-Limone)"}


def _get(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _get_json(url, timeout=60):
    return json.loads(_get(url, timeout))


def snow_from_station(data):
    """Altezza neve più recente da un file-stazione Meteo 3R, o None.

    Preferisce DATI_STAT.HS_LAST; in mancanza, l'ultimo valore non nullo di DATI.HS.
    """
    if not isinstance(data, dict):
        return None, None
    stat = data.get("DATI_STAT") or {}
    hs = stat.get("HS_LAST")
    quando = stat.get("HS_LAST_DATA")
    if isinstance(hs, (int, float)):
        return float(hs), quando
    # ripiego: ultimo valore valido nella serie
    dati = data.get("DATI") or {}
    serie = dati.get("HS")
    tempi = dati.get("DATA_ORA")
    if isinstance(serie, list):
        for i in range(len(serie) - 1, -1, -1):
            v = serie[i]
            if isinstance(v, (int, float)):
                t = tempi[i] if isinstance(tempi, list) and i < len(tempi) else None
                return float(v), t
    return None, None


def from_meteo3r():
    """Lista stazioni VdA {nome, quota, lat, lon, neve} dal feed Meteo 3R."""
    reg = _get_json(M3R_REGISTRY)
    if not isinstance(reg, list):
        raise ValueError("anagrafica Meteo3R non è una lista")
    vda = [r for r in reg if isinstance(r, dict) and r.get("IDRETE") == VDA_NET]
    out = []
    for r in vda:
        code = r.get("CODSTAZ")
        lat, lon = r.get("LAT"), r.get("LON")
        if not code or lat is None or lon is None:
            continue
        url = M3R_BASE + "misure_%s_%s.json" % (VDA_NET, code)
        try:
            data = _get_json(url, timeout=30)
        except Exception as e:
            print("VDA %s: %s" % (code, e), file=sys.stderr)
            continue
        neve, quando = snow_from_station(data)
        if neve is None:
            continue  # stazione senza sensore neve / senza dato
        out.append({
            "nome": r.get("DENOMINAZIONE") or code,
            "quota": r.get("QUOTA"),
            "lat": float(lat),
            "lon": float(lon),
            "neve": round(neve, 1),
        })
        time.sleep(0.05)  # gentile col server
    return out


# --------------------------------------------------------------------------
# RISERVA: bollettini nivometrici PDF del Centro Funzionale VdA
# --------------------------------------------------------------------------
ZONE = ["A", "B", "C", "D"]
PDF_URL = "https://cf.regione.vda.it/allegati/bollettini/dettaglio/nivometri_Zona_{}.pdf"

RE_QUOTA = re.compile(r"Quota\s*:?\s*([0-9]{3,4})\s*m", re.I)
RE_COORD = re.compile(r"latitudine\s+([0-9]+\.[0-9]+)\s*;\s*longitudine\s+([0-9]+\.[0-9]+)", re.I)
RE_ROW = re.compile(
    r"^\s*([0-9]{1,2})\s*-\s*([0-9]{1,2}):([0-9]{2})\s+"
    r"(-?[0-9]+(?:\.[0-9]+)?)"
    r"(?:\s+(-?[0-9]+(?:\.[0-9]+)?))?\s*$"
)
RE_NOME = re.compile(r"^[A-ZÀ-Ý][A-Za-zÀ-ÿ'’\.\s]+-\s+[A-ZÀ-Ý][A-Za-zÀ-ÿ'’\.\s0-9]+$")
SKIP = re.compile(
    r"dettaglio|indice|zona|centro funzionale|ultime|giorno|torna|coordinate|"
    r"grafico|tabella|quota|wgs84|s\.l\.m|pagina|ora locale", re.I)


def estrai_testo(pdf_bytes):
    try:
        import pdfplumber
        out = []
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for pg in pdf.pages:
                out.append(pg.extract_text() or "")
        return "\n".join(out)
    except Exception:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(pdf_bytes))
        return "\n".join((p.extract_text() or "") for p in r.pages)


def parse_testo(testo):
    righe = [r.rstrip() for r in testo.splitlines()]
    staz, cur = [], None

    def chiudi(c):
        if c and c.get("neve") is not None and c.get("lat") is not None:
            staz.append(c)

    for s in (r.strip() for r in righe):
        if not s:
            continue
        mrow = RE_ROW.match(s)
        if mrow and cur is not None:
            if mrow.group(5) is not None:
                cur["neve"] = float(mrow.group(5))
            continue
        mq = RE_QUOTA.search(s)
        if mq and cur is not None and cur.get("quota") is None:
            cur["quota"] = int(mq.group(1)); continue
        mc = RE_COORD.search(s)
        if mc and cur is not None and cur.get("lat") is None:
            cur["lat"] = float(mc.group(1)); cur["lon"] = float(mc.group(2)); continue
        if RE_NOME.match(s) and not SKIP.search(s) and len(s) <= 60:
            chiudi(cur)
            cur = {"nome": re.sub(r"\s+", " ", s), "quota": None, "lat": None, "lon": None, "neve": None}
    chiudi(cur)
    return staz


def from_pdf():
    tutte = []
    for z in ZONE:
        try:
            data = _get(PDF_URL.format(z))
            for s in parse_testo(estrai_testo(data)):
                s.pop("_gg", None); s.pop("_hh", None)
                tutte.append(s)
        except Exception as e:
            print("PDF Zona %s: %s" % (z, e), file=sys.stderr)
    return tutte


# --------------------------------------------------------------------------
def main():
    stazioni, fonte = [], None
    try:
        stazioni = from_meteo3r()
        if stazioni:
            fonte = "Meteo 3R (Arpa Piemonte) - stazioni Valle d'Aosta, aggiornato ogni 30 min"
            print("Meteo3R: %d stazioni VdA con neve" % len(stazioni), file=sys.stderr)
    except Exception as e:
        print("Meteo3R non disponibile: %s" % e, file=sys.stderr)

    if not stazioni:
        print("Ripiego sui PDF nivometrici VdA…", file=sys.stderr)
        stazioni = from_pdf()
        if stazioni:
            fonte = "Centro Funzionale Valle d'Aosta - bollettini nivometrici (PDF)"

    # deduplica per nome
    visti = {}
    for s in stazioni:
        visti.setdefault(s["nome"].lower(), s)
    stazioni = sorted(visti.values(), key=lambda x: x["nome"])

    out = {
        "aggiornato": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "fonte": fonte or "nessuna fonte disponibile",
        "stazioni": [
            {"nome": s["nome"], "quota": s.get("quota"),
             "lat": s["lat"], "lon": s["lon"], "neve": s["neve"]}
            for s in stazioni
        ],
    }
    with open("neve-vda.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("Scritte %d stazioni in neve-vda.json" % len(out["stazioni"]), file=sys.stderr)
    return 0 if out["stazioni"] else 1


# --------------------------------------------------------------------------
_M3R_SAMPLE = {
    "ANAGRAFICA": {"CODSTAZ": "X", "DENOMINAZIONE": "La Thuile - Villaret",
                   "LAT": 45.7095, "LON": 6.95609, "QUOTA": 1488.0, "IDRETE": "VDA"},
    "DATI": {"DATA_ORA": ["2026-11-30 18:30", "2026-11-30 19:00"], "HS": [48.0, 47.0]},
    "DATI_STAT": {"HS_LAST": 47.0, "HS_LAST_DATA": "2026-11-30 19:00"},
}
_PDF_SAMPLE = """DETTAGLIO DATI STAZIONI ULTIME ORE
Bionaz - Place Moulin
Quota: 1979 m s.l.m.
Coordinate WGS84: latitudine 45.8997; longitudine 7.49137.
13 - 15:00 0.0 64.0
Torna all'indice
"""


def self_test():
    neve, quando = snow_from_station(_M3R_SAMPLE)
    assert neve == 47.0, neve
    assert quando == "2026-11-30 19:00", quando
    # serie senza DATI_STAT -> ultimo valore valido
    alt = {"DATI": {"DATA_ORA": ["a", "b"], "HS": [50.0, None]}}
    n2, _ = snow_from_station(alt)
    assert n2 == 50.0, n2
    # PDF di riserva
    st = parse_testo(_PDF_SAMPLE)
    assert st and abs(st[0]["neve"] - 64.0) < 1e-6, st
    print("SELF-TEST OK: Meteo3R=%s cm, PDF=%s cm" % (neve, st[0]["neve"]))


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        self_test()
    else:
        sys.exit(main())
