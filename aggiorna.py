"""Legge ogni notte i contatori dello Shelly EM e aggiorna i consumi giornalieri.

letture.csv     -> una riga per ogni lettura dei contatori totali (Wh)
giornaliero.csv -> consumo di ogni giorno (differenza tra due letture) + meteo Bojano
"""
import csv
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SERVER = "https://shelly-45-eu.shelly.cloud"
DEVICE_ID = "244cab4195c7"
ROME = ZoneInfo("Europe/Rome")
LETTURE = "letture.csv"
GIORNALIERO = "giornaliero.csv"
METEO_URL = (
    "https://api.open-meteo.com/v1/forecast?latitude=41.48&longitude=14.47&elevation=488"
    "&daily=temperature_2m_mean,temperature_2m_min,temperature_2m_max"
    "&past_days=14&forecast_days=1&timezone=Europe%2FRome"
)
CAMPI_LETTURE = ["ora_utc", "data_locale", "totale_pdc_wh", "totale_pianoterra_wh"]
CAMPI_GIORNO = ["data", "pdc_kwh", "pianoterra_kwh", "giorni", "t_media", "t_min", "t_max"]


def leggi_shelly():
    key = os.environ["SHELLY_AUTH_KEY"]
    body = urllib.parse.urlencode({"auth_key": key}).encode()
    req = urllib.request.Request(SERVER + "/device/all_status", data=body, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        dati = json.load(r)
    if not dati.get("isok"):
        raise SystemExit("Shelly ha risposto con un errore: " + json.dumps(dati.get("errors")))
    stato = dati["data"]["devices_status"][DEVICE_ID]
    em = stato["emeters"]
    return float(em[0]["total"]), float(em[1]["total"])


def leggi_meteo():
    with urllib.request.urlopen(METEO_URL, timeout=30) as r:
        d = json.load(r)["daily"]
    return {
        t: (d["temperature_2m_mean"][i], d["temperature_2m_min"][i], d["temperature_2m_max"][i])
        for i, t in enumerate(d["time"])
    }


def carica(nome):
    if not os.path.exists(nome):
        return []
    with open(nome, newline="") as f:
        return list(csv.DictReader(f))


def salva(nome, campi, righe):
    with open(nome, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=campi)
        w.writeheader()
        w.writerows(righe)


def main():
    ora = datetime.now(timezone.utc)
    pdc, pt = leggi_shelly()
    letture = carica(LETTURE)
    letture.append({
        "ora_utc": ora.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data_locale": ora.astimezone(ROME).strftime("%Y-%m-%d"),
        "totale_pdc_wh": f"{pdc:.1f}",
        "totale_pianoterra_wh": f"{pt:.1f}",
    })
    salva(LETTURE, CAMPI_LETTURE, letture)

    giorni = carica(GIORNALIERO)
    fatti = {g["data"] for g in giorni}
    meteo = None
    prima_del_giorno = {}
    for l in letture:
        prima_del_giorno.setdefault(l["data_locale"], l)
    serie = [prima_del_giorno[k] for k in sorted(prima_del_giorno)]
    for prima, dopo in zip(serie, serie[1:]):
        inizio = datetime.strptime(prima["data_locale"], "%Y-%m-%d").date()
        fine = datetime.strptime(dopo["data_locale"], "%Y-%m-%d").date()
        n = (fine - inizio).days
        data = inizio.isoformat()
        if n < 1 or data in fatti:
            continue
        ora_prima = datetime.strptime(prima["ora_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if ora_prima.astimezone(ROME).hour >= 4:
            continue  # lettura non fatta vicino alla mezzanotte (es. prova manuale): giorno incompleto
        d_pdc = float(dopo["totale_pdc_wh"]) - float(prima["totale_pdc_wh"])
        d_pt = float(dopo["totale_pianoterra_wh"]) - float(prima["totale_pianoterra_wh"])
        if d_pdc < 0 or d_pt < 0:
            continue  # contatore azzerato: giorno saltato
        if meteo is None:
            meteo = leggi_meteo()
        span = [(inizio + timedelta(days=i)).isoformat() for i in range(n)]
        temp = [meteo[s] for s in span if s in meteo]
        media = lambda k: round(sum(t[k] for t in temp) / len(temp), 1) if temp else ""
        giorni.append({
            "data": data,
            "pdc_kwh": f"{d_pdc / 1000:.3f}",
            "pianoterra_kwh": f"{d_pt / 1000:.3f}",
            "giorni": n,
            "t_media": media(0),
            "t_min": media(1),
            "t_max": media(2),
        })
        fatti.add(data)
    giorni.sort(key=lambda g: g["data"])
    salva(GIORNALIERO, CAMPI_GIORNO, giorni)
    print(f"Lettura salvata: PDC {pdc:.0f} Wh, piano terra {pt:.0f} Wh; giorni calcolati: {len(giorni)}")


if __name__ == "__main__":
    main()
