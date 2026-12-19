"""Legge ogni notte i contatori dello Shelly EM e aggiorna i consumi giornalieri.

letture.csv     -> una riga per ogni lettura dei contatori totali (Wh)
giornaliero.csv -> consumo di ogni giorno (differenza tra due letture) + meteo Bojano
"""
import csv
import json
import random
import time
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SERVER = "https://shelly-45-eu.shelly.cloud"
DEVICE_ID = "244cab4195c7"
ROME = ZoneInfo("Europe/Rome")
GROWATT = "https://openapi.growatt.com/v1"
FV = "fv.csv"
FV_ORARIO = "fv_orario.csv"
PDC_ORARIO = "pdc_orario.csv"
COPERTURA = "copertura.csv"
LETTURE = "letture.csv"
GIORNALIERO = "giornaliero.csv"
METEO_URL = (
    "https://api.open-meteo.com/v1/forecast?latitude=41.48&longitude=14.47&elevation=488"
    "&daily=temperature_2m_mean,temperature_2m_min,temperature_2m_max"
    "&past_days=14&forecast_days=1&timezone=Europe%2FRome"
)
CAMPI_LETTURE = ["ora_utc", "data_locale", "totale_pdc_wh", "totale_pianoterra_wh"]
CAMPI_GIORNO = ["data", "pdc_kwh", "pianoterra_kwh", "giorni", "t_media", "t_min", "t_max"]


def leggi_shelly(tentativi=6):
    """Legge i totali dallo Shelly Cloud. Il cloud accetta circa una richiesta al secondo per
    account e le registrazioni della potenza ne fanno già una ogni 30 secondi: se risponde con
    un errore (di solito "troppe richieste") si riprova qualche volta con una pausa."""
    key = os.environ["SHELLY_AUTH_KEY"]
    body = urllib.parse.urlencode({"auth_key": key}).encode()
    ultimo = None
    for n in range(tentativi):
        if n:
            time.sleep(5 + random.random() * 10)
        try:
            req = urllib.request.Request(SERVER + "/device/all_status", data=body, method="POST")
            with urllib.request.urlopen(req, timeout=30) as r:
                dati = json.load(r)
            if not dati.get("isok"):
                ultimo = "errore Shelly " + json.dumps(dati.get("errors"))
                continue
            em = dati["data"]["devices_status"][DEVICE_ID]["emeters"]
            return float(em[0]["total"]), float(em[1]["total"])
        except Exception as e:
            ultimo = repr(e)
    print("Shelly non raggiungibile dopo", tentativi, "tentativi:", ultimo)
    return None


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


def growatt_get(path, params):
    token = os.environ.get("GROWATT_API_TOKEN", "").strip()
    url = GROWATT + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"token": token})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def aggiorna_fv():
    """Produzione fotovoltaica giornaliera degli ultimi 60 giorni (solo i giorni mancanti)."""
    if not os.environ.get("GROWATT_API_TOKEN", "").strip():
        print("Growatt: nessun token, salto il fotovoltaico")
        return
    oggi = datetime.now(ROME).date()
    ieri = (oggi - timedelta(days=1)).isoformat()
    righe = {r["data"]: r for r in carica(FV)}
    fv_ore = carica(FV_ORARIO)
    if ieri in righe and any(r["data"] == ieri for r in fv_ore):
        return  # gia' aggiornato oggi: non interrogo Growatt a ogni ora
    piante = growatt_get("/plant/list", {})
    if piante.get("error_code") not in (0, "0"):
        print("Growatt: errore elenco impianti:", json.dumps(piante)[:500])
        return
    elenco = piante["data"]["plants"]
    if not elenco:
        print("Growatt: nessun impianto trovato")
        return
    plant_id = elenco[0]["plant_id"]
    giorno = oggi - timedelta(days=60)
    while giorno < oggi:
        fine = min(giorno + timedelta(days=6), oggi - timedelta(days=1))
        mancano = any((giorno + timedelta(days=i)).isoformat() not in righe
                      for i in range((fine - giorno).days + 1))
        if mancano:
            r = growatt_get("/plant/energy", {
                "plant_id": plant_id, "start_date": giorno.isoformat(),
                "end_date": fine.isoformat(), "time_unit": "day", "page": 1, "perpage": 100,
            })
            if r.get("error_code") not in (0, "0"):
                print("Growatt: errore energia:", json.dumps(r)[:500])
                return
            for e in r["data"].get("energys", []):
                d = str(e.get("date", ""))[:10]
                if d and d < oggi.isoformat():
                    righe[d] = {"data": d, "fv_kwh": e.get("energy")}
        giorno = fine + timedelta(days=1)
    salva(FV, ["data", "fv_kwh"], [righe[k] for k in sorted(righe)])
    print(f"Growatt: impianto {plant_id}, giorni di produzione salvati: {len(righe)}")
    # curva oraria di produzione di ieri (potenza ogni 5 minuti -> kWh per ora)
    if not any(r["data"] == ieri for r in fv_ore):
        r = growatt_get("/plant/power", {"plant_id": plant_id, "date": ieri})
        if r.get("error_code") not in (0, "0"):
            print("Growatt: errore curva oraria:", json.dumps(r)[:500])
            return
        punti = (r.get("data") or {}).get("powers") or []
        per_ora = {}
        for p in punti:
            t = str(p.get("time", ""))
            w = p.get("power")
            if len(t) < 13 or w is None:
                continue
            per_ora.setdefault(int(t[11:13]), []).append(float(w))
        if not per_ora:
            print("Growatt: curva oraria vuota o in formato inatteso:", json.dumps(r)[:300])
            return
        for ora in range(24):
            valori = per_ora.get(ora, [])
            kwh = sum(valori) / len(valori) / 1000 if valori else 0.0
            fv_ore.append({"data": ieri, "ora": ora, "fv_kwh": f"{kwh:.3f}"})
        fv_ore.sort(key=lambda x: (x["data"], int(x["ora"])))
        salva(FV_ORARIO, ["data", "ora", "fv_kwh"], fv_ore)
        print(f"Growatt: curva oraria di {ieri} salvata")


def calcola_orario(letture):
    """Consumo PDC per ora: l'energia tra due letture consecutive viene distribuita
    sulle ore che l'intervallo attraversa, in proporzione al tempo (intervalli fino a 3 ore)."""
    ore = {}
    for a, b in zip(letture, letture[1:]):
        ta = datetime.strptime(a["ora_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        tb = datetime.strptime(b["ora_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        durata = (tb - ta).total_seconds()
        if durata <= 0 or durata > 6 * 3600:
            continue
        delta = float(b["totale_pdc_wh"]) - float(a["totale_pdc_wh"])
        if delta < 0:
            continue
        t = ta
        while t < tb:
            inizio_ora = t.replace(minute=0, second=0, microsecond=0)
            fine = min(inizio_ora + timedelta(hours=1), tb)
            quota = (fine - t).total_seconds() / durata
            loc = inizio_ora.astimezone(ROME)
            chiave = (loc.strftime("%Y-%m-%d"), loc.hour)
            ore[chiave] = ore.get(chiave, 0.0) + delta * quota / 1000
            t = fine
    righe = [{"data": d, "ora": h, "pdc_kwh": f"{v:.3f}"} for (d, h), v in sorted(ore.items())]
    salva(PDC_ORARIO, ["data", "ora", "pdc_kwh"], righe)


def calcola_copertura():
    """Per ogni giorno con dati orari completi: quanta parte del consumo PDC poteva coprire il fotovoltaico."""
    pdc = {(r["data"], int(r["ora"])): float(r["pdc_kwh"]) for r in carica(PDC_ORARIO)}
    fv = {(r["data"], int(r["ora"])): float(r["fv_kwh"]) for r in carica(FV_ORARIO)}
    righe = []
    for d in sorted({k[0] for k in fv}):
        ore_pdc = [h for h in range(24) if (d, h) in pdc]
        if len(ore_pdc) < 22:
            continue  # troppe ore mancanti: giorno non affidabile
        tot = sum(pdc[(d, h)] for h in ore_pdc)
        coperto = sum(min(pdc[(d, h)], fv.get((d, h), 0.0)) for h in ore_pdc)
        righe.append({
            "data": d,
            "pdc_kwh": f"{tot:.2f}",
            "coperto_kwh": f"{coperto:.2f}",
            "copertura_pct": round(coperto / tot * 100) if tot > 0 else "",
            "ore_misurate": len(ore_pdc),
        })
    salva(COPERTURA, ["data", "pdc_kwh", "coperto_kwh", "copertura_pct", "ore_misurate"], righe)


def main():
    try:
        aggiorna_fv()
    except Exception as e:  # il fotovoltaico non deve bloccare la lettura dello Shelly
        print("Growatt: errore", repr(e))
    ora = datetime.now(timezone.utc)
    lettura = leggi_shelly()
    if lettura is None:
        return  # nessuna lettura in questo giro: si riprova all'ora successiva, senza segnalare errore
    pdc, pt = lettura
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
    calcola_orario(letture)
    calcola_copertura()
    print(f"Lettura salvata: PDC {pdc:.0f} Wh, piano terra {pt:.0f} Wh; giorni calcolati: {len(giorni)}")


if __name__ == "__main__":
    main()
