#!/usr/bin/env python3
"""Prüft das Logbuch des Handys (Uroma-Handy-App) und meldet Auffälligkeiten als GitHub-Issue.

Für jede Familie gleich: Name der Person und Ordner kommen aus familie/einstellungen.txt (schreibt die
Familien-App), erwähnt wird der Besitzer des Verzeichnisses (der bekommt die Mails).

Läuft stündlich als GitHub-Workflow (.github/workflows/pruefen.yml).
GitHub schickt zu jedem neuen Issue und Kommentar eine Mail.

Zwei Arten von Meldungen:
- Ereignisse (Absturz, Fehler, Hilfe-Knopf, …): werden einmal gemeldet, gesammelt
  in einem Issue pro Lauf.
- Zustände (Handy meldet sich nicht, Akku leer, Klingelton leise, lange nicht
  benutzt): bekommen ein eigenes Issue, das sich von selbst schließt, sobald es
  wieder in Ordnung ist.

Nur Python-Standardbibliothek. Lokal ausprobieren ohne etwas anzulegen:
    python3 -I pruefung/pruefen.py --trocken --ordner handy --jetzt 2026-12-05T18:00
"""

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")
LABEL = "logbuch-pruefung"
BENUTZER = "Jannek-hub1"  # wird erwähnt, damit GitHub sicher eine Mail schickt (in main: Besitzer des Verzeichnisses)
NAME, GEN, ORDNER = "Uroma", "Uromas", "handy"  # in main aus familie/einstellungen.txt
HANDY = f"{GEN} Handy"
EINSTELLUNGEN = Path(__file__).resolve().parent.parent / "familie" / "einstellungen.txt"


def person_laden(datei: Path = EINSTELLUNGEN):
    """Name (für die Texte) und Ordner des Logbuchs. Fehlt die Datei: „Oma“, Ordner „handy“."""
    global NAME, GEN, ORDNER, HANDY
    text = datei.read_text("utf-8") if datei.exists() else ""
    feld = lambda f: (re.search(rf"^\s*{f}\s*:[ \t]*(.*?)\s*$", text, re.M | re.I) or [None, ""])[1]
    NAME = re.sub(r"[<>`@]", "", feld("name"))[:40].strip() or "Oma"
    GEN = f"{NAME}’" if re.search(r"(s|ß|x|z|ce)$", NAME, re.I) else f"{NAME}s"
    ordner = feld("ordner")
    ORDNER = ordner if re.fullmatch(r"[\w-]{1,40}", ordner) else "handy"
    HANDY = f"{GEN} Handy"

# --- Schwellen -------------------------------------------------------------
FUNKSTILLE_STUNDEN = 3        # so lange ohne Hochladen → Meldung (normal: max. ~2 Std.)
AKKU_LEER = 15                # % ohne Ladekabel → Meldung
AKKU_WIEDER_OK = 30           # % (oder Ladekabel dran) → Meldung erledigt
KLINGELTON_LEISE = 2          # „x von 7“ oder weniger zählt als leise
KLINGELTON_STUNDEN = 3        # so lange leise/stumm (tagsüber) → Meldung
UNBENUTZT_STUNDEN = 7         # so lange tagsüber nicht benutzt → Meldung
TAG_VON, TAG_BIS = 8, 22      # „tagsüber“
VERPASST_HINTEREINANDER = 3   # so viele verpasste Anrufe ohne Benutzung dazwischen
AKKU_HEISS = 42               # °C
EMPFANG_WEG_MIN = 60          # Minuten ohne Empfang → Meldung
EREIGNIS_FENSTER_STUNDEN = 26 # ältere Ereignisse werden nicht mehr gemeldet
RCS_FENSTER_SEK = 60           # so nah muss die Übernahme an der Messages-Benachrichtigung liegen
RCS_REGEL_AB = datetime(2026, 12, 8, tzinfo=TZ)  # vorher gab es den RCS-Schalter nicht (Tests am 07.12.)

# Fehlerzeilen, die von allein wieder weggehen (Netz kurz weg o. ä.)
HARMLOSE_FEHLER = (
    "Logbuch hochladen",
    "Wetter laden",
    "Wetter: Ort suchen",
    "Update-Prüfung fehlgeschlagen",
    "Album laden fehlgeschlagen",
    "Radio starten",
)


@dataclass
class Eintrag:
    zeit: datetime
    art: str      # "i" oder "F"
    text: str


@dataclass
class Ereignis:
    zeit: datetime
    text: str
    wichtig: bool = False
    schluessel: str = ""   # gleiche Schlüssel werden zusammengefasst
    kurz: str = ""         # für den Issue-Titel

    @property
    def id(self) -> str:
        roh = f"{self.zeit.isoformat()}|{self.schluessel or self.text}"
        return hashlib.sha1(roh.encode()).hexdigest()[:12]


@dataclass
class Zustand:
    name: str          # Schlüssel, z. B. "funkstille"
    aktiv: bool | None # True = Problem, False = in Ordnung, None = unklar (nichts tun)
    titel: str = ""
    text: str = ""
    erledigt_text: str = ""


# --- Logbuch lesen ----------------------------------------------------------

ZEILE = re.compile(r"^(\d\d:\d\d:\d\d)\|([iF])\|(.*)$")


def eintraege_aus(tag: datetime, inhalt: str) -> list[Eintrag]:
    liste = []
    for zeile in inhalt.splitlines():
        m = ZEILE.match(zeile)
        if not m:
            continue
        h, mi, s = map(int, m.group(1).split(":"))
        zeit = datetime(tag.year, tag.month, tag.day, h, mi, s, tzinfo=TZ)
        liste.append(Eintrag(zeit, m.group(2), m.group(3).strip()))
    return liste


def uhr(z: datetime) -> str:
    return z.strftime("%d.%m., %H:%M")


def dauer(td: timedelta) -> str:
    minuten = int(td.total_seconds() // 60)
    if minuten < 90:
        return f"{minuten} Min."
    return f"{minuten / 60:.1f} Std.".replace(".", ",", 1)


# --- Regeln: Ereignisse -----------------------------------------------------

def ist_benutzung(e: Eintrag) -> bool:
    t = e.text
    if t.startswith("Display an"):
        return "(Anruf" not in t  # Display geht beim Klingeln von allein an
    return (t.startswith("Seite:") or "getippt" in t or t.startswith("Tasten gedrückt")
            or t.startswith("Anruf an ") or t.startswith("Anruf verbunden")
            or t.startswith("Lautstärketasten"))


def ereignisse_finden(eintraege: list[Eintrag]) -> list[Ereignis]:
    gefunden: list[Ereignis] = []
    verpasst: list[datetime] = []
    aus_seit: datetime | None = None

    for e in eintraege:
        t = e.text

        if ist_benutzung(e):
            verpasst.clear()
        if t.startswith("Verpasster Anruf"):
            verpasst.append(e.zeit)
            if len(verpasst) == VERPASST_HINTEREINANDER:
                zeiten = ", ".join(z.strftime("%H:%M") for z in verpasst)
                gefunden.append(Ereignis(e.zeit,
                    f"{VERPASST_HINTEREINANDER} verpasste Anrufe hintereinander, ohne dass "
                    f"das Handy dazwischen benutzt wurde ({zeiten} Uhr). "
                    "Vielleicht hört sie das Klingeln nicht – oder einfach mal nachfragen.",
                    wichtig=True, schluessel="verpasst", kurz="mehrere verpasste Anrufe"))

        if e.art == "F":
            if t.startswith("ABSTURZ"):
                kurz = t.split("|")[0].strip()
                gefunden.append(Ereignis(e.zeit, f"App abgestürzt: {kurz}",
                                         wichtig=True, schluessel="absturz:" + kurz[:60], kurz="App abgestürzt"))
            elif not t.startswith(HARMLOSE_FEHLER):
                kurz = t if len(t) <= 160 else t[:157] + "…"
                gefunden.append(Ereignis(e.zeit, f"Fehler: {kurz}",
                                         schluessel="fehler:" + t[:50]))
            continue

        if t.startswith(("Hilfe-Knopf geschoben", "Hilfe benachrichtigt", "Hilfe-SMS")):
            gefunden.append(Ereignis(e.zeit, f"🚨 HILFE-KNOPF: {t}", wichtig=True))
        elif t.startswith("Familien-Menü: 5 Minuten gesperrt"):
            gefunden.append(Ereignis(e.zeit, "Familien-Menü 5 Minuten gesperrt (zu oft falsche PIN).",
                                     wichtig=True, schluessel="pin"))
        elif t.startswith("Familien-Menü: falsche PIN"):
            m = re.search(r"Versuch (\d+)", t)
            if m and int(m.group(1)) >= 3:  # einmal vertippen ist normal
                gefunden.append(Ereignis(e.zeit, t, schluessel="pin"))
        elif t.startswith("Fernwartung per SMS 1 Stunde gesperrt"):
            gefunden.append(Ereignis(e.zeit, "Fernwartung per SMS 1 Stunde gesperrt – jemand hat 5× einen falschen Code geschickt.",
                                     wichtig=True, schluessel="fernwartung-gesperrt", kurz="Fernwartung gesperrt"))
        elif t.startswith("Fernwartungs-SMS von") and "falschem Code" in t:
            gefunden.append(Ereignis(e.zeit, t, schluessel="fernwartung-code", kurz="Fernwartungs-SMS mit falschem Code"))
        elif t.startswith("Fernwartung:") and ("Code gesetzt" in t or "Code gelöscht" in t):
            gefunden.append(Ereignis(e.zeit, t, schluessel="fernwartung-code-geaendert"))
        elif t.startswith("Handy wird ausgeschaltet"):
            aus_seit = e.zeit
        elif t.startswith("App gestartet") and "eingeschaltet" in t:
            if aus_seit is None:
                gefunden.append(Ereignis(e.zeit, "Handy wurde eingeschaltet – vorher war es aus, "
                                                 "ohne ordentlich ausgeschaltet zu werden (Akku leer?)."))
            elif e.zeit - aus_seit >= timedelta(minutes=15):
                gefunden.append(Ereignis(e.zeit, f"Handy war {dauer(e.zeit - aus_seit)} ausgeschaltet "
                                                 f"({aus_seit:%H:%M}–{e.zeit:%H:%M} Uhr)."))
            aus_seit = None  # kurzer Neustart (z. B. für ein Update) ist unauffällig
        elif t.startswith("App gestartet") and "Grund" in t:
            gefunden.append(Ereignis(e.zeit,
                "App wurde unerwartet neu gestartet: " + t.split("–", 1)[-1].split(" · ")[0].strip()[:140],
                schluessel="neustart"))
        elif t.startswith("Android-Update installiert"):
            gefunden.append(Ereignis(e.zeit, t + " (eigentlich sind Android-Updates gesperrt)"))
        elif t.startswith(("Geräteverwaltung aufgehoben", "Einrichtungs-Assistent abgeschlossen",
                           "Rückkehr von Hand")):
            gefunden.append(Ereignis(e.zeit, t, wichtig=True))
        elif t.startswith(("Speicher fast voll", "Akku fast leer", "Standort war aus",
                           "Foto-Nachricht konnte auch nach")):
            gefunden.append(Ereignis(e.zeit, t))
        elif t.startswith("Empfang wieder da"):
            m = re.search(r"etwa (\d+) Min", t)
            if m and int(m.group(1)) >= EMPFANG_WEG_MIN:
                gefunden.append(Ereignis(e.zeit, f"Kein Handy-Empfang für etwa {m.group(1)} Minuten "
                                                 "(jetzt wieder da)."))

        m = re.search(r"Akku (\d+) °C", t)
        if m and int(m.group(1)) >= AKKU_HEISS:
            gefunden.append(Ereignis(e.zeit, f"Akku ist {m.group(1)} °C warm.", schluessel="heiss"))

    gefunden += rcs_nicht_uebernommen(eintraege)
    gefunden.sort(key=lambda ev: ev.zeit)

    # Gleiche Sorte Meldung innerhalb einer Stunde nur einmal (mit Anzahl)
    zusammen: list[Ereignis] = []
    for ev in gefunden:
        if ev.schluessel:
            vorher = next((z for z in reversed(zusammen) if z.schluessel == ev.schluessel
                           and ev.zeit - z.zeit < timedelta(hours=1)), None)
            if vorher and ev.schluessel == "verpasst":
                continue
            if vorher:
                n = int(re.search(r"\((\d+)×\)$", vorher.text).group(1)) + 1 \
                    if re.search(r"\((\d+)×\)$", vorher.text) else 2
                vorher.text = re.sub(r" \(\d+×\)$", "", vorher.text) + f" ({n}×)"
                continue
        zusammen.append(ev)
    return zusammen


# Zeilen, die zeigen, dass die App eine Benachrichtigung von Google Messages verarbeitet hat
RCS_VERARBEITET = ("RCS von ", "RCS-Gruppe von ", "RCS-Foto von ", "RCS an ", "RCS-Test:", "Fernwartung",
                   "RCS-Antwort an ", "Google Messages meldet einen Sendefehler")


def rcs_nicht_uebernommen(eintraege: list[Eintrag]) -> list[Ereignis]:
    """Google Messages meldet eine Nachricht, aber die App übernimmt nichts (seit Version 22, RCS-Schalter).

    Mit RCS stehen Nachrichten und Fotos vom iPhone NUR in der Benachrichtigung von Google Messages. Ändert Google
    deren Aufbau (z. B. nach einem Update von Messages), kämen sie still nicht mehr bei der Person an.
    Wiederholungen derselben Benachrichtigung schreibt die App nicht ins Logbuch – jede Zeile hier ist also
    etwas Neues von Messages.
    """
    fenster = timedelta(seconds=RCS_FENSTER_SEK)
    gefunden = []
    for i, e in enumerate(eintraege):
        if e.zeit < RCS_REGEL_AB or not e.text.startswith("Benachrichtigung von Messages (Nachricht"):
            continue
        nah = []
        for j in range(i - 1, -1, -1):
            if e.zeit - eintraege[j].zeit > fenster:
                break
            nah.append(eintraege[j])
        for j in range(i + 1, len(eintraege)):
            if eintraege[j].zeit - e.zeit > fenster:
                break
            nah.append(eintraege[j])
        if any(x.text.startswith(RCS_VERARBEITET) for x in nah):
            continue
        gefunden.append(Ereignis(e.zeit,
            f"Google Messages hat eine Nachricht gemeldet, aber die App hat nichts davon in {GEN} Chats übernommen "
            "(RCS). Vielleicht hat Google Messages nach einem Update seine Benachrichtigungen geändert – oder es war "
            "eine Meldung wie „Nachricht nicht gesendet“. Bitte im Logbuch um diese Uhrzeit nachsehen.",
            schluessel="rcs-luecke", kurz="RCS-Nachricht nicht übernommen"))
    return gefunden


# --- Regeln: Zustände -------------------------------------------------------

def akku_stand(eintraege):
    for e in reversed(eintraege):
        m = re.match(r"Akku (\d+) %( \(am Ladekabel\))?", e.text)
        if m:
            return e.zeit, int(m.group(1)), bool(m.group(2))
    return None


def zustaende_pruefen(eintraege: list[Eintrag], jetzt: datetime,
                      letztes_hochladen: datetime | None) -> list[Zustand]:
    z: list[Zustand] = []

    # 1. Funkstille
    letztes = letztes_hochladen or (eintraege[-1].zeit if eintraege else None)
    funkstille = letztes is None or jetzt - letztes > timedelta(hours=FUNKSTILLE_STUNDEN)
    z.append(Zustand(
        "funkstille", funkstille,
        titel=f"{HANDY} meldet sich nicht mehr",
        text=(f"Das Handy hat seit **{dauer(jetzt - letztes)}** (zuletzt {uhr(letztes)} Uhr) "
              "nichts mehr hochgeladen. Normal ist spätestens alle 2 Stunden.\n\n"
              "Mögliche Gründe: Akku leer, Handy aus, kein Empfang oder kein Internet."
              if letztes else "Es gibt noch gar keine Logbuch-Einträge."),
        erledigt_text=f"Das Handy meldet sich wieder (zuletzt {uhr(letztes)} Uhr)." if letztes else ""))
    if funkstille:
        return z  # ohne neue Daten lassen sich die anderen Zustände nicht beurteilen

    # 2. Akku
    a = akku_stand(eintraege)
    if a:
        zeit, prozent, laedt = a
        if prozent <= AKKU_LEER and not laedt:
            aktiv = True
        elif laedt or prozent >= AKKU_WIEDER_OK:
            aktiv = False
        else:
            aktiv = None
        z.append(Zustand("akku", aktiv,
            titel=f"{HANDY}: Akku fast leer ({prozent} %)",
            text=f"Akku um {uhr(zeit)} Uhr: **{prozent} %**, nicht am Ladekabel. "
                 f"Vielleicht {NAME} ans Aufladen erinnern.",
            erledigt_text=f"Akku jetzt {prozent} %{' (lädt)' if laedt else ''}."))

    # 3. Klingelton leise oder stumm (tagsüber, über längere Zeit)
    proben = []  # (zeit, leise?)
    for e in eintraege:
        m = re.search(r"Klingelton (stumm|aus|\d+) von 7|Klingelton (stumm|aus)\b", e.text)
        if e.text.startswith("Klingelton stumm gestellt") or e.text.startswith("Geändert: Klingelton stumm") \
                or e.text.startswith("Geändert: Klingelton aus"):
            proben.append((e.zeit, True))
        elif e.text.startswith("Klingelton wieder laut"):
            proben.append((e.zeit, False))
        elif m and e.text.startswith(("Akku ", "Geändert: Klingelton")):
            wert = m.group(1) or m.group(2)
            proben.append((e.zeit, wert in ("stumm", "aus") or int(wert) <= KLINGELTON_LEISE))
    if proben:
        leise_seit = None
        for zeit, leise in proben:
            if leise and leise_seit is None:
                leise_seit = zeit
            elif not leise:
                leise_seit = None
        if leise_seit is None:
            aktiv = False
        elif TAG_VON <= jetzt.hour < TAG_BIS and \
                jetzt - max(leise_seit, jetzt.replace(hour=TAG_VON, minute=0, second=0)) \
                >= timedelta(hours=KLINGELTON_STUNDEN):
            aktiv = True
        else:
            aktiv = None
        z.append(Zustand("klingelton", aktiv,
            titel=f"{HANDY}: Klingelton ist stumm oder sehr leise",
            text=(f"Der Klingelton ist seit {uhr(leise_seit)} Uhr stumm oder auf höchstens "
                  f"{KLINGELTON_LEISE} von 7. {NAME} hört Anrufe dann wahrscheinlich nicht."
                  if leise_seit else ""),
            erledigt_text="Der Klingelton ist wieder laut."))

    # 5. Fernsteuerung (RustDesk) erreichbar? Steht seit Version 16 in der stündlichen Zeile.
    for e in reversed(eintraege):
        m = re.search(r"RustDesk: Akku-Ausnahme (\w+)(?:, Dienst (\w+))?", e.text)
        if m:
            probleme = []
            if m.group(1) == "NEIN":
                probleme.append("RustDesk hat keine Akku-Ausnahme mehr – im Android-Tiefschlaf ist es dann "
                                "nicht erreichbar. Beheben nur per Kabel: `adb shell cmd deviceidle whitelist "
                                "+com.carriez.flutter_hbb` (EINRICHTUNG.md, Abschnitt 6).")
            if m.group(2) == "AUS":
                probleme.append("RustDesks Dienst läuft nicht – Fernsteuerung geht gerade nicht. "
                                "Ein Neustart des Handys startet ihn normalerweise wieder.")
            z.append(Zustand("fernsteuerung", bool(probleme),
                titel=f"{HANDY}: Fernsteuerung (RustDesk) wahrscheinlich nicht erreichbar",
                text=f"Stand {uhr(e.zeit)} Uhr:\n\n" + "\n".join(f"- {p}" for p in probleme),
                erledigt_text="RustDesk hat wieder die Akku-Ausnahme und sein Dienst läuft."))
            break

    # 6. SMS-App, RCS-Schalter und Mitlesen passen zusammen? Steht seit Version 23 in der stündlichen Zeile.
    for e in reversed(eintraege):
        m = re.search(r"SMS-App: ([^,·]+?), RCS (an|aus)(?:, Mitlesen (\w+))?(?: ·|$)", e.text)
        if m:
            sms_app, rcs, mitlesen = m.group(1).strip(), m.group(2), m.group(3)
            probleme = []
            if rcs == "an" and sms_app != "Google Messages":
                probleme.append(f"RCS ist eingeschaltet, aber SMS-App ist „{sms_app}“ statt Google Messages – "
                                f"Fotos und Nachrichten vom iPhone kommen dann nicht bei {NAME} an. Familien-Menü öffnen: "
                                "dort steht „Google Messages ist nicht mehr die SMS-App“ zum Antippen.")
            if rcs == "aus" and sms_app != "Uroma-App":
                probleme.append(f"RCS ist aus, aber SMS-App ist „{sms_app}“ statt der Uroma-App – SMS werden dann "
                                "nicht richtig gespeichert. Familien-Menü > „Als SMS-App festlegen“ oder "
                                "`./befehl.sh smsapp`.")
            if mitlesen == "NEIN":
                probleme.append("Die App darf keine Benachrichtigungen mehr lesen – WhatsApp-, Signal- und "
                                f"RCS-Nachrichten kommen dann nicht bei {NAME} an. Familien-Menü > Nachrichten > "
                                "Zugriff erlauben.")
            z.append(Zustand("nachrichtenweg", bool(probleme),
                titel=f"{HANDY}: Nachrichten kommen evtl. nicht an (SMS-App/RCS/Mitlesen)",
                text=f"Stand {uhr(e.zeit)} Uhr:\n\n" + "\n".join(f"- {p}" for p in probleme),
                erledigt_text=f"SMS-App ({sms_app}), RCS-Schalter und Mitlesen passen wieder zusammen."))
            break

    # 4. Lange nicht benutzt (tagsüber)
    benutzt = [e.zeit for e in eintraege if ist_benutzung(e)]
    tagesbeginn = jetzt.replace(hour=TAG_VON, minute=0, second=0, microsecond=0)
    zuletzt = benutzt[-1] if benutzt else None
    ab = max(zuletzt, tagesbeginn) if zuletzt else tagesbeginn
    if TAG_VON <= jetzt.hour < TAG_BIS:
        aktiv = jetzt - ab >= timedelta(hours=UNBENUTZT_STUNDEN)
    else:
        aktiv = None if not (zuletzt and zuletzt >= tagesbeginn) else False
    if zuletzt and zuletzt >= jetzt - timedelta(hours=1):
        aktiv = False
    z.append(Zustand("unbenutzt", aktiv,
        titel=f"{HANDY} wurde heute lange nicht benutzt",
        text=(f"Seit {dauer(jetzt - ab)} hat niemand das Handy benutzt "
              f"(zuletzt: {uhr(zuletzt) + ' Uhr' if zuletzt else 'unbekannt'}). "
              "Das Handy selbst läuft und meldet sich. Vielleicht ist sie unterwegs – "
              "oder einfach mal anrufen."),
        erledigt_text=f"Das Handy wurde wieder benutzt ({uhr(zuletzt)} Uhr)." if zuletzt else ""))
    return z


# --- GitHub ----------------------------------------------------------------

class GitHub:
    def __init__(self, repo: str, token: str):
        self.repo, self.token = repo, token

    def rufe(self, methode: str, pfad: str, daten=None, roh=False):
        url = pfad if pfad.startswith("https://") else f"https://api.github.com/repos/{self.repo}{pfad}"
        anfrage = urllib.request.Request(url, method=methode,
            data=json.dumps(daten).encode() if daten is not None else None,
            headers={"Authorization": f"Bearer {self.token}",
                     "Accept": "application/vnd.github.raw" if roh else "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28",
                     "User-Agent": "uroma-handy-logbuch-pruefung"})
        try:
            with urllib.request.urlopen(anfrage, timeout=30) as antwort:
                inhalt = antwort.read()
        except urllib.error.HTTPError as f:
            if f.code == 404:
                return None
            if f.code == 422 and methode == "POST" and pfad == "/labels":
                return None  # Label gibt es schon
            raise
        if roh:
            return inhalt.decode("utf-8", "replace")
        return json.loads(inhalt) if inhalt else None

    def logbuch(self, tag: datetime) -> str:
        return self.rufe("GET", f"/contents/{ORDNER}/{tag:%Y-%m-%d}.txt", roh=True) or ""

    def letztes_hochladen(self) -> datetime | None:
        commits = self.rufe("GET", f"/commits?path={ORDNER}&per_page=1")
        if not commits:
            return None
        return datetime.fromisoformat(commits[0]["commit"]["committer"]["date"].replace("Z", "+00:00")).astimezone(TZ)

    def issues(self, seit: datetime) -> list[dict]:
        alle, seite = [], 1
        while True:
            teil = self.rufe("GET", f"/issues?labels={LABEL}&state=all&per_page=100&page={seite}"
                                    f"&since={seit.astimezone(ZoneInfo('UTC')):%Y-%m-%dT%H:%M:%SZ}")
            alle += [i for i in teil or [] if "pull_request" not in i]
            if not teil or len(teil) < 100:
                return alle
            seite += 1

    def kommentare(self, nummer: int) -> list[dict]:
        return self.rufe("GET", f"/issues/{nummer}/comments?per_page=100") or []

    def neues_issue(self, titel: str, text: str) -> int:
        self.rufe("POST", "/labels", {"name": LABEL, "color": "d93f0b",
                                     "description": "Automatische Logbuch-Prüfung"})
        return self.rufe("POST", "/issues", {"title": titel, "body": text, "labels": [LABEL]})["number"]

    def kommentieren(self, nummer: int, text: str):
        self.rufe("POST", f"/issues/{nummer}/comments", {"body": text})

    def schliessen(self, nummer: int):
        self.rufe("PATCH", f"/issues/{nummer}", {"state": "closed", "state_reason": "completed"})


def marken(text: str, art: str) -> set[str]:
    return set(re.findall(rf"<!-- {art}:([\w-]+) -->", text or ""))


# --- Ablauf -----------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trocken", action="store_true", help="nur anzeigen, nichts bei GitHub anlegen")
    ap.add_argument("--ordner", help="Logbuch-Dateien aus diesem Ordner statt von GitHub lesen")
    ap.add_argument("--jetzt", help="so tun, als wäre es diese Uhrzeit (z. B. 2026-12-05T18:00)")
    ap.add_argument("--probe", action="store_true", help="Test-Benachrichtigung schicken")
    args = ap.parse_args()

    jetzt = datetime.fromisoformat(args.jetzt).replace(tzinfo=TZ) if args.jetzt else datetime.now(TZ)
    repo = os.environ.get("REPO", "Jannek-hub1/uroma-handy-logbuch")
    global BENUTZER
    BENUTZER = os.environ.get("BENUTZER") or repo.split("/")[0]
    person_laden()
    token = os.environ.get("GITHUB_TOKEN", "")
    gh = GitHub(repo, token) if token else None
    if not gh and not (args.trocken and args.ordner):
        sys.exit("GITHUB_TOKEN fehlt (oder --trocken --ordner benutzen)")

    if args.probe:
        nr = gh.neues_issue("Test: Logbuch-Prüfung funktioniert",
            f"@{BENUTZER} Das ist eine Test-Nachricht der automatischen Logbuch-Prüfung. "
            "Wenn du diese Mail bekommst, kommen auch echte Meldungen bei dir an.\n\n"
            "Dieses Issue schließt sich gleich von selbst.")
        gh.schliessen(nr)
        print(f"Test-Issue #{nr} angelegt und geschlossen.")
        return

    # Logbuch von gestern und heute
    eintraege: list[Eintrag] = []
    for tag in (jetzt - timedelta(days=1), jetzt):
        if args.ordner:
            datei = Path(args.ordner) / f"{tag:%Y-%m-%d}.txt"
            inhalt = datei.read_text("utf-8") if datei.exists() else ""
        else:
            inhalt = gh.logbuch(tag)
        eintraege += eintraege_aus(tag, inhalt)
    eintraege = [e for e in eintraege if e.zeit <= jetzt]
    eintraege.sort(key=lambda e: e.zeit)

    letztes = None if args.ordner else gh.letztes_hochladen()
    zustaende = zustaende_pruefen(eintraege, jetzt, letztes)
    grenze = jetzt - timedelta(hours=EREIGNIS_FENSTER_STUNDEN)
    ereignisse = [ev for ev in ereignisse_finden(eintraege) if ev.zeit >= grenze]

    # Was wurde schon gemeldet? (Marken in Issues und Kommentaren der letzten Tage)
    gemeldet: set[str] = set()
    offene_zustaende: dict[str, int] = {}
    if gh and not args.ordner:
        for issue in gh.issues(jetzt - timedelta(days=4)):
            texte = [issue.get("body") or ""]
            if issue.get("comments"):
                texte += [k.get("body") or "" for k in gh.kommentare(issue["number"])]
            for t in texte:
                gemeldet |= marken(t, "ereignis")
            if issue["state"] == "open":
                for name in marken(issue.get("body"), "zustand"):
                    offene_zustaende[name] = issue["number"]

    aktionen = []

    # Zustände: Issue auf bzw. zu
    for z in zustaende:
        offen = offene_zustaende.get(z.name)
        if z.aktiv and not offen:
            aktionen.append(("neu", z.titel,
                f"@{BENUTZER} {z.text}\n\n_Dieses Issue schließt sich von selbst, "
                f"sobald es wieder in Ordnung ist._\n<!-- zustand:{z.name} -->"))
        elif z.aktiv is False and offen:
            aktionen.append(("erledigt", offen, f"✅ Wieder in Ordnung: {z.erledigt_text}"))

    # Neue Ereignisse: ein Issue mit allen zusammen
    neu = [ev for ev in ereignisse if ev.id not in gemeldet]
    if neu:
        wichtig = [ev for ev in neu if ev.wichtig]
        erstes = (wichtig or neu)[0]
        haupt = erstes.kurz or erstes.text.split(":")[0].split(" (")[0][:60]
        if any("HILFE-KNOPF" in ev.text for ev in neu):
            titel = f"🚨 {NAME} hat den Hilfe-Knopf benutzt"
        elif len(neu) == 1:
            titel = f"{HANDY}: {haupt} ({uhr(neu[0].zeit)} Uhr)"
        else:
            titel = f"{HANDY}: {len(neu)} Auffälligkeiten (u. a. {haupt})"
        zeilen = "\n".join(f"- **{uhr(ev.zeit)} Uhr** – {ev.text} <!-- ereignis:{ev.id} -->"
                           for ev in neu)
        tage = sorted({ev.zeit.strftime("%Y-%m-%d") for ev in neu})
        links = " · ".join(f"[Logbuch {t[8:10]}.{t[5:7]}.](https://github.com/{repo}/blob/main/{ORDNER}/{t}.txt)"
                           for t in tage)
        aktionen.append(("neu", titel, f"@{BENUTZER} Im Logbuch ist aufgefallen:\n\n{zeilen}\n\n{links}"))

    if not aktionen:
        print(f"{jetzt:%d.%m. %H:%M}: alles unauffällig "
              f"({len(eintraege)} Einträge, zuletzt hochgeladen: {uhr(letztes) if letztes else '–'}).")
        return

    for art, a, b in aktionen:
        if args.trocken:
            print(f"--- {art}: {a}\n{b}\n")
        elif art == "neu":
            print(f"Neues Issue #{gh.neues_issue(a, b)}: {a}")
        else:
            gh.kommentieren(a, b)
            gh.schliessen(a)
            print(f"Issue #{a} erledigt.")


if __name__ == "__main__":
    main()
