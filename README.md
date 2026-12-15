# Logbuch für das Uroma-Handy

Vorlage für Familien, die die Startbildschirm-App „Uroma-Handy“ nutzen. In dieses Verzeichnis lädt das Handy sein
Logbuch hoch (ohne Nachrichtentexte), und die Familien-App liest es von hier.

**Wichtig: Das Verzeichnis muss privat sein.** Im Logbuch steht, wer wann angerufen hat.

## Einmal einrichten

1. Oben auf **„Use this template“** → „Create a new repository“ tippen. Einen Namen geben, zum Beispiel
   `oma-handy-logbuch`, und **Private** wählen.
2. **Schlüssel fürs Handy:** GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens →
   Generate new token. Bei „Repository access“ nur dieses Verzeichnis wählen, bei „Permissions“ **Contents: Read and
   write**. Den Schlüssel am Handy im Familien-Menü unter Sicherheit eintragen, dort auch „Logbuch hochladen nach“
   mit dem Namen dieses Verzeichnisses (zum Beispiel `name/oma-handy-logbuch`).
3. **Schlüssel für jede Person aus der Familie:** genauso, aber einen je Person, mit ihrem Namen. Dazu **Issues:
   Read-only**. Wer nur schauen soll, bekommt bei Contents nur „Read-only“, kann dann aber keine Befehle schicken.
   Geht ein Handy verloren, genau diesen Schlüssel löschen.
4. **Familien-App:** https://jannek-hub1.github.io/uroma-familie/ auf dem iPhone in Safari öffnen, „Teilen“ →
   „Zum Home-Bildschirm“, die App von dort öffnen und den Schlüssel einfügen. Danach unter Einstellungen
   „Für wen ist das Handy?“ ausfüllen.
5. **Mails bei Problemen:** Die stündliche Prüfung (Actions → „Logbuch prüfen“) legt bei Auffälligkeiten ein Issue an,
   GitHub schickt dem Besitzer dieses Verzeichnisses dann eine Mail. Probe: Actions → „Logbuch prüfen“ →
   „Run workflow“ → Haken bei „Nur eine Test-Benachrichtigung schicken“.

## Was hier liegt

- `handy/` – das Logbuch, je Tag eine Datei (legt das Handy selbst an)
- `befehle/handy.txt` – Befehle aus der Familien-App (Status, Neustart …), das Handy holt sie ab
- `wuensche/` – Wünsche und Probleme aus der Familien-App, mit Mail bei jedem neuen Eintrag
- `familie/einstellungen.txt` – Name der Person, „sie“ oder „er“, wer sich kümmert (schreibt die Familien-App)
- `pruefung/pruefen.py` – die stündliche Prüfung, Schwellen stehen oben in der Datei
