# 🗳️ Tally

Ein Twitch-Bot, der **Votes über Kanalpunkte** trackt: Zuschauer lösen eine
Belohnung ein und nennen ein Spiel, Tally erkennt den Namen (auch mit Tippfehlern),
trägt den Vote in dein **Google Sheet** ein, sortiert die Rangliste und postet eine
**Chat-Benachrichtigung**. Optional beantwortet ein **AI-Chat** Zuschauerfragen.

Alles wird über ein **lokales Web-Dashboard** eingerichtet und bedient – du musst
keine Konfigurationsdateien von Hand bearbeiten.

---

## 🚀 Schnellstart

### Voraussetzung
- [Python 3.9+](https://www.python.org/downloads/) installiert.

### Starten
- **Linux / macOS:** im Terminal `./start.sh` ausführen
- **Windows:** Doppelklick auf `start.bat`

Beim ersten Start richtet sich Tally selbst ein (virtuelle Umgebung + Pakete) und
öffnet anschließend automatisch das Dashboard unter
**http://localhost:17563**. Ab dann führt dich der Einrichtungs-Assistent Schritt für
Schritt durch alles Weitere.

---

## 🪟 Windows-Installer

Für Windows (64 Bit) gibt es ein Setup, das Python und alle Abhängigkeiten mitbringt.
Auf dem Zielrechner muss nichts weiter installiert sein.

**Download:** [Neueste Version unter Releases](https://github.com/ELYXAN/votebot/releases/latest)
→ `Tally-Setup-<Version>.exe` herunterladen und ausführen.

Selbst bauen (unter Linux, benötigt `nsis`, `curl`, `unzip`):

```bash
./packaging/windows/build.sh      # erzeugt dist/Tally-Setup-<Version>.exe
```

- Installation pro Benutzer nach `%LOCALAPPDATA%\Programs\Tally`, ohne Admin-Rechte.
- Einstellungen und Zugangsdaten liegen getrennt in `%APPDATA%\Tally` und bleiben bei
  Updates erhalten. Die Deinstallation fragt, ob sie gelöscht werden sollen.
- Das Setup enthält **keine** Zugangsdaten. Für eine End-User-Version die Dateien
  `app_credentials.json` (und ggf. `service_account.json`) nach `%APPDATA%\Tally` legen.
- Tally läuft **ohne Konsolenfenster im Hintergrund**. Das Tally-Symbol im Infobereich
  der Taskleiste (neben der Uhr) öffnet per Klick das Dashboard; Rechtsklick →
  „Tally beenden“ beendet es. Alternativ: Dashboard → Einstellungen → „Tally beenden“.
- Das Log steht live im Dashboard und zusätzlich in `%APPDATA%\Tally\tally.log`.
  Fehler beim Start erscheinen als Windows-Meldung.
- **Updates:** Tally prüft beim Start und alle 6 Stunden, ob es auf GitHub eine neuere
  Version gibt, und zeigt dann im Dashboard einen Hinweis. Mit **„Jetzt aktualisieren"**
  lädt Tally das neue Setup, prüft dessen SHA-256-Prüfsumme gegen die Angabe von GitHub,
  installiert es still (`Tally-Setup.exe /S /UPDATE`) und startet danach neu.
  Einstellungen bleiben erhalten. Abschaltbar unter Einstellungen → „Nach Updates suchen".

## 🧪 Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

Die Tests laufen ohne Google Sheet, Twitch und GitHub (alles wird im Speicher
nachgebildet) und nutzen einen eigenen, leeren Datenordner. Auf GitHub laufen sie
bei jedem Push automatisch (`.github/workflows/tests.yml`).

## 🧭 Der Einrichtungs-Assistent

Der Wizard führt dich Schritt für Schritt – jeder wird direkt im Browser erledigt.
(Im **End-User-Modus** entfällt Schritt 1, und Schritt 5 braucht nur das Teilen des Sheets.)

1. **Twitch-App anlegen** – einmalig eine kostenlose App in der
   [Twitch Developer Console](https://dev.twitch.tv/console/apps/create) erstellen.
   Die benötigte *OAuth Redirect URL* zeigt dir der Wizard zum Kopieren an.
2. **Als Streamer anmelden** – ein Klick, Login über Twitch. **Kein Code-Kopieren mehr** –
   die Anmeldung wird automatisch zurückgeleitet.
3. **Chat-Account wählen** – Benachrichtigungen über deinen eigenen Account oder einen
   separaten Bot-Account.
4. **Belohnungen anlegen** – Tally erstellt die Kanalpunkte-Belohnungen (Normaler Vote,
   Super Vote, …) direkt auf deinem Kanal. Namen, Kosten und Vote-Gewicht sind einstellbar.
5. **Google Sheet verbinden** – Service-Account-JSON hochladen, Sheet-Link eintragen,
   Verbindung testen. Fertig.
6. **AI-Chat (optional)** – OpenAI-Key hinterlegen oder überspringen.

> 💡 **Warum legt Tally die Belohnungen selbst an?** Twitch erlaubt es nur, Belohnungen
> über die API als „erledigt" zu markieren, wenn sie von *derselben* App erstellt wurden.
> Deshalb erstellt Tally sie für dich – manuell im Dashboard angelegte Belohnungen
> ließen sich nicht verwalten.

---

## 🎁 Zwei Betriebsmodi: Entwickler vs. End-User

Tally erkennt automatisch zwei Modi:

- **Entwickler-Modus** (bei dir): kein `app_credentials.json` vorhanden → der volle Wizard
  inkl. Twitch-Developer-Console-Schritt wird angezeigt. Dieser Modus ist nur für dich gedacht,
  der die App einmal einrichtet.
- **End-User-Modus** (für Weitergabe): es liegt ein `app_credentials.json` bei → der
  Twitch-Developer-Schritt wird **übersprungen**, weil die Twitch-App schon mitgeliefert wird.
  Wird zusätzlich ein Service-Account mitgeliefert, müssen End-User auch keine Google Cloud
  Console öffnen – sie teilen nur ihr Sheet mit der angezeigten E-Mail.

### Eine Version zum Weitergeben erstellen

1. Richte Tally bei dir im **Entwickler-Modus** vollständig ein (Twitch-App + Google Sheets).
2. Geh im Wizard zum letzten Schritt „Fertig" → **„Version für Weitergabe erstellen"** →
   Haken bei „Service-Account mitliefern" → **app_credentials.json erzeugen**.
3. Gib den Ordner weiter – **mit** `app_credentials.json`, `service_account.json` und `votebot/`,
   aber **ohne** deine persönliche `config.json` (die enthält deine eigenen Logins).

> ⚠️ `app_credentials.json` und `service_account.json` enthalten deine Zugangsdaten.
> Gib sie nur an Leute weiter, denen du vertraust. Alle End-User teilen sich dein
> Twitch-API- und Google-Kontingent (für kleine Runden unkritisch).

Um selbst wieder in den Entwickler-Modus zu wechseln: `app_credentials.json` löschen
(oder im Wizard „Bundle entfernen").

---

## 📊 Dashboard

Links eine Seitenleiste mit Bereichen (auf schmalen Fenstern als Tab-Leiste).
Jeder Bereich hat eine eigene Adresse, z. B. `localhost:17563/#trophy`.

- **Dashboard** – Kennzahlen, Top-Spiele, Meistgevotet und Vote-Verteilung der Session, Voter
- **Votes** – Manueller Vote, Vote-Event (×2/×3), letzte Votes umbuchen/zurücknehmen, nicht erkannte Eingaben zuordnen
- **Spiele** – Spielvorschläge prüfen, Spiel gespielt (Hall of Fame), neues Spiel aufnehmen
- **Trophy Hour** – Warteschlange für den Podcast: Zuschauer buchen eine Folge per
  Kanalpunkte (Eingabe: PSN-ID), im Dashboard wird die Folge abgehakt, mit Datum
  und besprochenen Spielen; Tally warnt, wenn ein Spiel schon besprochen wurde.
  Im Chat zeigt `!th` den eigenen Platz.
- **Verlauf** – alle Stream-Sessions
- **Live-Log** – alle Ereignisse in Echtzeit, Filter für Warnungen und Fehler
- **Einrichtung** – der Assistent für Twitch, Chat, Belohnungen und Google Sheet
- **Einstellungen** – Bot, Chat, Belohnungen (inkl. Einlöse-Grenze), Sheet-Sicherungen, AI, Updates; speichern sich sofort

**Spielvorschläge:** Mit den Belohnungsarten „Vorschlag Platin Playlist (kurz)“
und „Vorschlag Platin Playlist“ schlagen Zuschauer Spiele vor. Steht das Spiel
schon in der Liste oder wurde es schon gespielt, gibt es die Punkte sofort zurück.
Sonst landet der Vorschlag unter *Spiele → Vorschläge*: **Aufnehmen** trägt das
Spiel mit 0 Votes ein, **Ablehnen** erstattet die Kanalpunkte. Alle Vorschläge
stehen zusätzlich im Blatt „Vorschläge“.

Oben rechts startet und stoppt man den Bot; der Ein/Aus-Knopf daneben beendet Tally.

---

## 📄 Google Sheet

- Spalte **A** = Votes (Zahl), Spalte **B** = Spielname
- Bei einem leeren Blatt legt Tally die Kopfzeile selbst an
- Das Sheet muss mit der **E-Mail des Service-Accounts** geteilt werden
  (als *Bearbeiter*). Die E-Mail zeigt dir der Wizard nach dem JSON-Upload an.
- Optional: Blatt **„Trophy Hour Liste“** mit den Spalten `Einlöser | PSN ID |
  Folgennummer | Datum der Folge | zuletzt besprochenes Game` (Reihenfolge egal,
  erkannt an den Überschriften). Zeilen ohne Datum sind die Warteschlange,
  mehrere Spiele stehen mit Komma getrennt in einer Zelle.

So kommst du an die Service-Account-JSON: in der
[Google Cloud Console](https://console.cloud.google.com/) ein Projekt anlegen →
„Google Sheets API" aktivieren → *Dienstkonto* erstellen → *Schlüssel* (JSON) herunterladen.

---

## 🔒 Sicherheit

- Alle Zugangsdaten bleiben **lokal** in `config.json` und `service_account.json`.
- Secrets werden nie im Log ausgegeben und nie unmaskiert an die Oberfläche gesendet.
- Gib diese Dateien **nicht** weiter.

---

## 🛠️ Projektstruktur

```
votebot/
  config.py         Konfiguration, Schema & Migration
  twitch.py         OAuth, Tokens, Rewards, Chat
  sheets.py         Google-Sheets-Anbindung
  ai.py             OpenAI-Chat + Websuche
  bot.py            Kern-Bot (Listener + Verarbeitung)
  trophyhour.py     Trophy-Hour-Warteschlange (Blatt „Trophy Hour Liste“)
  suggestions.py    Spielvorschläge per Kanalpunkte (Prüfliste, Blatt „Vorschläge“)
  logging_setup.py  Live-Log fürs Dashboard
  web/              FastAPI-App, Wizard & Dashboard
run.py              Einstiegspunkt
start.sh / .bat     Komfort-Starter (venv + Install + Start)
```

> Das alte Einzelskript `vote_tracker.py` liegt als Referenz bei und wird nicht mehr
> benötigt – es kann gelöscht werden.

---

## ❓ Fehlerbehebung

- **„Reward anlegen verweigert (403)"** – Kanalpunkte-Belohnungen gibt es nur für
  Twitch-**Affiliates/Partner**.
- **Sheet-Test schlägt fehl** – ist das Sheet mit der Service-Account-E-Mail geteilt und
  die *Google Sheets API* im Projekt aktiviert?
- **Twitch-Login kommt nicht zurück** – ist die *Redirect URL* in der Twitch-App exakt
  `http://localhost:17563/oauth/callback` (ohne abschließenden Schrägstrich)?
- **Chat-Nachrichten kommen nicht an** – der sendende Account braucht den Scope
  `user:write:chat`; ggf. im Wizard neu anmelden.

---

Entwickelt mit ❤️ von **ELYXAN / KUS_SWAT_**
