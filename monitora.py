"""Legge la potenza della pompa di calore dallo Shelly ogni 30 secondi (MONITOR_MINUTI minuti),
poi conta le accensioni del compressore.

potenza/AAAA-MM-GG.csv   -> potenza istantanea (una riga per ogni nuovo valore dello Shelly)
accensioni.csv            -> per ogni giorno: accensioni, ore di funzionamento, durata media
accensioni_orarie.csv     -> per ogni ora: accensioni e minuti di funzionamento
"""
import csv
import glob
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SERVER = "https://shelly-45-eu.shelly.cloud"
DEVICE_ID = "244cab4195c7"
ROME = ZoneInfo("Europe/Rome")
CARTELLA = "potenza"
SOGLIA_ON_W = 300          # sopra questa potenza il compressore è acceso (standby ~65 W)
PAUSA_MIN_S = 120          # spegnimenti più brevi di 2 minuti non contano come nuova accensione
MAX_BUCO_S = 15 * 60       # oltre 15 minuti senza dati non si deduce nulla
INTERVALLO_S = 30
DURATA_MAX_S = int(os.environ.get("MONITOR_MINUTI", "55")) * 60
SUFFISSO = ("_r" + os.environ["RUN_ID"]) if os.environ.get("RUN_ID") else ""  # un file per esecuzione: niente conflitti tra registrazioni sovrapposte


def leggi():
    body = urllib.parse.urlencode({"auth_key": os.environ["SHELLY_AUTH_KEY"]}).encode()
    req = urllib.request.Request(SERVER + "/device/all_status", data=body, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        stato = json.load(r)["data"]["devices_status"][DEVICE_ID]
    return stato.get("_updated"), float(stato["emeters"][0]["power"])


def registra():
    os.makedirs(CARTELLA, exist_ok=True)
    inizio = time.time()
    ultimo = None
    while time.time() - inizio < DURATA_MAX_S:
        adesso = datetime.now(timezone.utc)
        try:
            aggiornato, potenza = leggi()
        except Exception as e:  # un errore di rete non deve fermare la registrazione
            print("Shelly: errore", repr(e))
            time.sleep(INTERVALLO_S)
            continue
        if aggiornato != ultimo:
            ultimo = aggiornato
            loc = adesso.astimezone(ROME)
            nome = os.path.join(CARTELLA, loc.strftime("%Y-%m-%d") + SUFFISSO + ".csv")
            nuovo = not os.path.exists(nome)
            with open(nome, "a", newline="") as f:
                w = csv.writer(f)
                if nuovo:
                    w.writerow(["ora_utc", "ora_locale", "potenza_w"])
                w.writerow([adesso.strftime("%Y-%m-%dT%H:%M:%SZ"), loc.strftime("%H:%M:%S"), f"{potenza:.0f}"])
        time.sleep(INTERVALLO_S)


def analizza():
    punti = []
    for nome in sorted(glob.glob(os.path.join(CARTELLA, "*.csv"))):
        with open(nome, newline="") as f:
            for r in csv.DictReader(f):
                t = datetime.strptime(r["ora_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                punti.append((t, float(r["potenza_w"])))
    punti.sort()
    # intervalli di funzionamento (acceso sopra soglia), unendo pause brevi
    cicli = []
    attuale = None
    for (t, p), succ in zip(punti, punti[1:] + [(None, None)]):
        t_succ = succ[0]
        if t_succ is not None and (t_succ - t).total_seconds() > MAX_BUCO_S:
            t_fine_tratto = t
        else:
            t_fine_tratto = t_succ or t
        if p >= SOGLIA_ON_W:
            if attuale and (t - attuale[1]).total_seconds() <= PAUSA_MIN_S:
                attuale[1] = t_fine_tratto
            else:
                if attuale:
                    cicli.append(tuple(attuale))
                attuale = [t, t_fine_tratto]
    if attuale:
        cicli.append(tuple(attuale))

    giorni, ore = {}, {}
    for a, b in cicli:
        loc = a.astimezone(ROME)
        g = giorni.setdefault(loc.strftime("%Y-%m-%d"), {"n": 0, "sec": 0.0, "prima_notte": ""})
        g["n"] += 1
        g["sec"] += (b - a).total_seconds()
        if loc.hour < 7 and not g["prima_notte"]:
            g["prima_notte"] = loc.strftime("%H:%M")
        # accensione contata nell'ora in cui parte; minuti ripartiti sulle ore attraversate
        h0 = ore.setdefault((loc.strftime("%Y-%m-%d"), loc.hour), {"n": 0, "min": 0.0})
        h0["n"] += 1
        t = a
        while t < b:
            fine = min(t.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1), b)
            l2 = t.astimezone(ROME)
            h = ore.setdefault((l2.strftime("%Y-%m-%d"), l2.hour), {"n": 0, "min": 0.0})
            h["min"] += (fine - t).total_seconds() / 60
            t = fine

    with open("accensioni.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["data", "accensioni", "ore_funzionamento", "durata_media_min", "prima_accensione_notte"])
        for d in sorted(giorni):
            g = giorni[d]
            w.writerow([d, g["n"], f"{g['sec'] / 3600:.1f}", f"{g['sec'] / 60 / g['n']:.0f}", g["prima_notte"]])
    with open("accensioni_orarie.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["data", "ora", "accensioni", "minuti_acceso"])
        for (d, h) in sorted(ore):
            w.writerow([d, h, ore[(d, h)]["n"], f"{ore[(d, h)]['min']:.0f}"])
    print(f"Cicli trovati: {len(cicli)}")


if __name__ == "__main__":
    import sys
    if "--solo-analisi" not in sys.argv:
        registra()
    if "--solo-registrazione" not in sys.argv:
        analizza()
