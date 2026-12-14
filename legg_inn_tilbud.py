"""Legger inn et tilbud fra teksten selgeren fikk i portalen (og sendte på e-post fordi innsendingen feilet).

Teksten («SALGSTILBUD TIL POKÉNORDIC #REF …») gjøres om til nøyaktig det portalen sender, og sendes til
Apps Script-webappen. Da blir tilbudet lagret i fanene «Tilbud» og «Kort» som en vanlig innsending, med
statusside og endringslogg.

Bruk:
  1. Lim inn teksten fra e-posten i en fil i mappa manuelle-tilbud/ (ignoreres av git), f.eks.
     manuelle-tilbud/6PS3A.txt
  2. Sjekk at alt ble lest riktig (sender ingenting):
       python legg_inn_tilbud.py manuelle-tilbud/6PS3A.txt
  3. Send inn:
       python legg_inn_tilbud.py manuelle-tilbud/6PS3A.txt --send
     Med --uten-kvittering får ikke selgeren «Vi har mottatt tilbudet ditt» på e-post (du får varselet).

Kortene slås opp på TCGplayer-ID i cards.json / cards-jp.json når de finnes lokalt (sett og nummer).
"""
import argparse
import json
import os
import re
import sys
import urllib.request

ROT = os.path.dirname(os.path.abspath(__file__))
MELLOMROM = re.compile(r"[    \t ]+")


def tall(s):
    """«2 035,04» -> 2035.04"""
    return float(MELLOMROM.sub("", s).replace(",", "."))


def submit_url():
    html = open(os.path.join(ROT, "index.html"), encoding="utf-8").read()
    m = re.search(r'submitUrl:\s*"([^"]+)"', html)
    if not m:
        sys.exit("Fant ikke submitUrl i index.html")
    return m.group(1)


def kortdata():
    """tcgId -> (settnavn, nummer) fra de lokale kortfilene, hvis de finnes."""
    ut = {}
    for fil, jp in (("cards.json", False), ("cards-jp.json", True)):
        sti = os.path.join(ROT, fil)
        if not os.path.exists(sti):
            continue
        d = json.load(open(sti, encoding="utf-8"))
        sett = d["sets"]
        for c in d["cards"]:
            ut[int(c[0])] = (sett[c[2]][0] + (" (japansk)" if jp else ""), c[3])
    return ut


def les(tekst):
    linjer = [MELLOMROM.sub(" ", l).rstrip() for l in tekst.replace("\r", "").split("\n")]
    hode = next((l for l in linjer if "SALGSTILBUD TIL POK" in l), None)
    if not hode:
        sys.exit("Fant ikke «SALGSTILBUD TIL POKÉNORDIC #REF» i teksten.")
    ref = re.search(r"#([A-Z0-9]{5})", hode).group(1)
    felt = lambda start: next((l[len(start):].strip() for l in linjer if l.strip().startswith(start)), "")
    navn, _, epost = felt("Selger:").rpartition(" – ")
    adr = re.match(r"(.+), (\d{4}) (.+)$", felt("Adresse:"))
    if not adr:
        sys.exit("Klarte ikke å lese adressen: " + felt("Adresse:"))
    under18 = next((l.strip() for l in linjer if l.strip().startswith("Under 18 år")), "")
    foresatt = re.match(r"Under 18 år\. Foresatt: (.+) – (.+)$", under18) if under18 else None
    ønsker = felt("Ønsker:")
    innbytte = ønsker.startswith("Innbytte")
    kommentar = felt("Kommentar:")
    grunnlag = felt("Grunnlag:")
    dato = re.search(r"Market Price (\d{1,2}\.\d{1,2}\.\d{4})", grunnlag)
    kurs = re.search(r"1 USD = ([\d ,]+) NOK", grunnlag)
    sats = re.search(r"(\d+) % ", ønsker)

    kort, i = [], 0
    rx_bulk = re.compile(r"^(%s-\d+(?:[–-]\d+)?) +([\d ,]+) kg (.+?) \| (.+)$" % ref)
    rx_kort = re.compile(r"^(%s-\d+(?:[–-]\d+)?) +(\d+)× (.+) \| (.+?) \| (.+?) \| (\S+)$" % ref)
    rx_pris = re.compile(r"^\s*\$([\d.,]+) → ([\d ,]+) kr(?: × \d+ = ([\d ,]+) kr)?\s+\[TCGPlayer #(\d+)\]")
    rx_bulkpris = re.compile(r"^\s*([\d ,]+) kr/kg × ([\d ,]+) kg = ([\d ,]+) kr")
    while i < len(linjer):
        l = linjer[i]
        m = rx_bulk.match(l)
        if m:
            p = rx_bulkpris.match(linjer[i + 1])
            if not p:
                sys.exit("Fant ikke prisen for bulk-linja: " + l)
            kg = tall(m.group(2))
            kort.append({"nr": m.group(1), "name": m.group(3), "set": m.group(4), "number": "", "variant": "per kg", "cond": "Bulk",
                         "qty": kg, "usd": None, "each": tall(p.group(1)), "sum": tall(p.group(3)), "tcgId": "",
                         "lo": tall(p.group(3)), "hi": tall(p.group(3))})
            i += 2
            continue
        m = rx_kort.match(l)
        if m:
            p = rx_pris.match(linjer[i + 1]) if i + 1 < len(linjer) else None
            if not p:
                sys.exit("Fant ikke prisen for: " + l + "\n(Kort merket «Usikker» med prisspenn støttes ikke ennå.)")
            qty, each = int(m.group(2)), tall(p.group(2))
            sett_nr = m.group(4)
            sett, _, nummer = sett_nr.rpartition(" ")
            kort.append({"nr": m.group(1), "name": m.group(3), "set": sett or sett_nr, "number": nummer if sett else "",
                         "variant": m.group(5), "cond": m.group(6), "qty": qty, "usd": float(p.group(1).replace(",", "")),
                         "each": each, "sum": tall(p.group(3)) if p.group(3) else round(each * qty, 2),
                         "tcgId": int(p.group(4))})
            kort[-1]["lo"] = kort[-1]["hi"] = kort[-1]["sum"]
            i += 2
            continue
        if re.match(r"^%s-\d+" % ref, l):
            sys.exit("Klarte ikke å lese linja: " + l)
        i += 1

    # Sett og nummer fra kortdataene (sikrere enn å dele teksten), når TCGplayer-ID-en finnes der
    kd = kortdata()
    for k in kort:
        if k["tcgId"] and k["tcgId"] in kd:
            k["set"], k["number"] = kd[k["tcgId"]]

    antall = sum(k["qty"] for k in kort if k["variant"] != "per kg")
    kg = round(sum(k["qty"] for k in kort if k["variant"] == "per kg"), 1)
    total = round(sum(k["sum"] for k in kort), 2)
    oppgitt = re.search(r"(?:Estimert utbetaling|Estimert innbytteverdi): ([\d ,]+) kr", "\n".join(linjer))
    alt = re.search(r"ville gitt ([\d ,]+) kr", "\n".join(linjer))
    payload = {
        "website": "", "ref": ref, "modeName": "Innbytte" if innbytte else "Utbetaling",
        "rate": (int(sats.group(1)) / 100) if sats else (0.83 if innbytte else 0.78),
        "count": antall, "kg": kg, "countText": felt("Antall:"), "total": total,
        "needsApproval": any("venter på bekreftelse før kortene sendes" in l for l in linjer),
        "totalLo": total, "totalHi": total, "altTotal": tall(alt.group(1)) if alt else 0,
        "usdNok": tall(kurs.group(1)) if kurs else 0, "pricesDate": dato.group(1) if dato else "",
        "seller": {"name": navn.strip(), "contact": epost.strip(), "street": adr.group(1), "zip": adr.group(2), "city": adr.group(3),
                   "minor": bool(foresatt), "guardianName": foresatt.group(1) if foresatt else "",
                   "guardianContact": foresatt.group(2) if foresatt else "", "note": kommentar},
        "lines": kort,
    }
    return payload, (tall(oppgitt.group(1)) if oppgitt else None)


def main():
    try:  # Windows-konsollen tåler ikke alle tegn (f.eks. emoji i kommentaren)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fil", help="tekstfil med tilbudet fra e-posten")
    ap.add_argument("--send", action="store_true", help="send til regnearket (uten dette sjekkes bare teksten)")
    ap.add_argument("--uten-kvittering", action="store_true", help="selgeren får ikke «Vi har mottatt tilbudet ditt»")
    a = ap.parse_args()
    payload, oppgitt = les(open(a.fil, encoding="utf-8").read())
    s = payload["seller"]
    print(f"Tilbud #{payload['ref']} fra {s['name']} <{s['contact']}>, {s['street']}, {s['zip']} {s['city']}")
    print(f"  {len(payload['lines'])} linjer, {payload['count']} kort" + (f" + {payload['kg']} kg bulk" if payload["kg"] else "") +
          f", {payload['modeName'].lower()} {payload['total']:.2f} kr" + (f" (teksten sier {oppgitt:.2f} kr)" if oppgitt is not None else ""))
    if payload["needsApproval"]:
        print("  Krever godkjenning før kortene sendes")
    if s["note"]:
        print(f"  Kommentar: {s['note']}")
    if oppgitt is not None and abs(oppgitt - payload["total"]) > 0.05:
        sys.exit(f"Summen stemmer ikke med teksten ({payload['total']:.2f} mot {oppgitt:.2f}). Sjekk at hele e-posten er limt inn.")
    m = re.search(r"Antall: (\d+) kort", payload["countText"])
    if m and int(m.group(1)) != payload["count"]:
        sys.exit(f"Antall kort stemmer ikke med teksten ({payload['count']} mot {m.group(1)}).")
    if not a.send:
        print("Teksten er lest riktig. Kjør med --send for å legge tilbudet inn i regnearket.")
        return
    if a.uten_kvittering:
        payload["stille"] = True
    req = urllib.request.Request(submit_url(), data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "text/plain;charset=utf-8"})
    with urllib.request.urlopen(req, timeout=120) as r:
        svar = r.read().decode("utf-8")
    try:
        d = json.loads(svar)
    except ValueError:
        sys.exit("Uventet svar fra skriptet:\n" + svar[:500])
    if not d.get("ok"):
        sys.exit("Skriptet sa nei: " + str(d.get("error")))
    print(f"Lagt inn: #{d.get('ref')}. Se fanene «Tilbud» og «Kort».")


if __name__ == "__main__":
    main()
