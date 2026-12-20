# 🗳️ Tally

Ein Twitch-Bot, der **Votes über Kanalpunkte** trackt: Zuschauer lösen eine
Belohnung ein und nennen ein Spiel, Tally erkennt den Namen (auch mit Tippfehlern),
trägt den Vote in dein **Google Sheet** ein, sortiert die Rangliste und postet eine
**Chat-Benachrichtigung**. Optional beantwortet ein **AI-Chat** Zuschauerfragen.

Alles wird über ein **lokales Web-Dashboard** eingerichtet und bedient – du musst
keine Konfigurationsdateien von Hand bearbeiten.

---

## 🚀 Schnellstart

- **Windows:** das Setup aus den [Releases](https://github.com/ELYXAN/votebot/releases/latest)
  herunterladen und ausführen (siehe unten). Python ist nicht nötig.
- **Linux / macOS** (benötigt [Python 3.9+](https://www.python.org/downloads/)):

  ```bash
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
  .venv/bin/python run.py
  ```

  Als dauerhafter Hintergrund-Dienst unter Linux: `./install-service.sh` (systemd).

Tally öffnet danach automatisch das Dashboard unter **http://localhost:17563**. Ab dann
führt dich der Einrichtungs-Assistent Schritt für Schritt durch alles Weitere.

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
  „Tally beenden“ beendet es. Alternativ: der Ein/Aus-Knopf oben rechts im Dashboard.
- Das Log steht live im Dashboard und zusätzlich in `%APPDATA%\Tally\tally.log`.
  Fehler beim Start erscheinen als Windows-Meldung.
- **Updates:** Tally prüft beim Start und alle 6 Stunden, ob es auf GitHub eine neuere
  Version gibt, und zeigt dann im Dashboard einen Hinweis. Mit **„Jetzt aktualisieren"**
  lädt Tally das neue Setup, prüft dessen SHA-256-Prüfsumme gegen die Angabe von GitHub,
  installiert es still (`Tally-Setup.exe /S /UPDATE`) und startet danach neu.
  Einstellungen bleiben erhalten. Abschaltbar unter Einstellungen → App & Updates.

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
   Super Vote, Random Vote, Trophy Hour, Vorschläge …) direkt auf deinem Kanal. Namen,
   Kosten und Vote-Gewicht sind einstellbar; eigene Belohnungen lassen sich frei anlegen.
5. **Google Sheet verbinden** – Service-Account-JSON hochladen (entfällt, wenn er
   mitgeliefert ist), Sheet-Link eintragen, Verbindung testen. Für die Trophy Hour legt
   Tally auf Wunsch das Blatt „Trophy Hour Liste“ an.
6. **AI-Chat (optional)** – OpenAI-Key hinterlegen oder überspringen. Empfohlenes Modell:
   `gpt-6-luna` (`gpt-4o` schaltet OpenAI am 14.01.2027 ab).
7. **Fertig** – Übersicht mit Status aller Extras (Vote-Einblendung, Trophy Hour,
   Trophy-Tracker, Death Counter, Live-Chat) und Sprungknöpfen ins Dashboard, dazu alle
   Chat-Befehle zum Weitergeben.

> 💡 **Warum legt Tally die Belohnungen selbst an?** Twitch erlaubt es nur, Belohnungen
> über die API als „erledigt" zu markieren, wenn sie von *derselben* App erstellt wurden.
> Deshalb erstellt Tally sie für dich – direkt auf Twitch angelegte Belohnungen
> ließen sich nicht verwalten (z. B. keine Punkte-Erstattung). Tally zeigt solche
> Belohnungen im Assistenten und unter *Votes → Belohnungen* an; gleichnamige alte vorher
> auf Twitch umbenennen oder löschen.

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
- **Votes** – Manueller Vote, Vote-Event (×2/×3), letzte Votes umbuchen/zurücknehmen, nicht erkannte Eingaben zuordnen,
  OBS-Einblendung für Votes (siehe unten), neue Kanalpunkte-Belohnungen anlegen
- **Spiele** – Spielvorschläge prüfen, Spiel gespielt (Hall of Fame), neues Spiel aufnehmen
- **Trophy Hour** – Warteschlange für den Podcast: Zuschauer buchen eine Folge per
  Kanalpunkte (Eingabe: PSN-ID), im Dashboard wird die Folge abgehakt, mit Datum
  und besprochenen Spielen; Tally warnt, wenn ein Spiel schon besprochen wurde.
  Im Chat zeigt `!th` den eigenen Platz.
- **Trophy-Tracker** – verfolgt die Trophäen des Streamers im gerade gespielten Spiel
  über PSN und blendet sie per OBS-Browserquelle ein (siehe unten)
- **Death Counter** – zählt die Tode je Spiel per Tastenkürzel, Chat-Befehl oder
  automatisch über das Spielbild in OBS, mit OBS-Overlay (siehe unten)
- **Live-Chat** – Twitch, YouTube und TikTok in einem Chat mit Plattform-Logos und
  7TV-Emotes, dazu ein OBS-Overlay (siehe unten)
- **Verlauf** – alle Stream-Sessions
- **Live-Log** – alle Ereignisse in Echtzeit, Filter für Warnungen und Fehler
- **Einrichtung** – der Assistent für Twitch, Chat, Belohnungen und Google Sheet
- **Einstellungen** – Bot, Chat, Belohnungen (inkl. Einlöse-Grenze), Sheet-Sicherungen, AI, Updates; speichern sich sofort

Oben rechts schaltet ein Schalter (Sonne/Mond) zwischen hellem und dunklem Design um;
die Wahl merkt sich der Browser. Die OBS-Overlays bleiben davon unberührt.

**Spielvorschläge:** Mit den Belohnungsarten „Vorschlag Platin Playlist (kurz)“
und „Vorschlag Platin Playlist“ schlagen Zuschauer Spiele vor. Steht das Spiel
schon in der Liste oder wurde es schon gespielt, gibt es die Punkte sofort zurück.
Sonst landet der Vorschlag unter *Spiele → Vorschläge*: **Aufnehmen** trägt das
Spiel mit 0 Votes ein, **Ablehnen** erstattet die Kanalpunkte. Alle Vorschläge
stehen zusätzlich im Blatt „Vorschläge“.

Oben rechts startet und stoppt man den Bot; der Ein/Aus-Knopf daneben beendet Tally.

### 💬 Live-Chat (Twitch, YouTube, TikTok)

Unter *Live-Chat* laufen alle Chats zusammen; das Logo vor dem Namen zeigt die
Plattform. 7TV-Emotes (global und Kanal-Set, auch Zero-Width und animiert) gelten für
alle Plattformen, Twitch-Emotes zusätzlich. Gelöschte Nachrichten, Timeouts und Banns
verschwinden auch im Overlay.

- **Twitch:** liest den Chat ohne Anmeldung mit (Standard: der verbundene Kanal).
- **YouTube:** offizielle YouTube Data API v3 mit eigenem, kostenlosem API-Schlüssel;
  Tally findet den laufenden Livestream über Handle, Kanal oder Stream-Link.
  Kontingent: 10.000 Einheiten/Tag, eine Abfrage kostet 5 (bei 10 s ca. 5 h Stream).
- **TikTok:** über die Bibliothek `TikTokLive` (inoffiziell, Signier-Dienst Euler Stream;
  steht in `requirements.txt` und ist in der Windows-Version enthalten).

**Filter** (*Live-Chat → Filter*): Tallys eigene Meldungen, bekannte Bots (StreamElements,
Nightbot, Moobot, Fossabot, …) und eigene Bot-Namen, Befehle (`!…`), Links und ein
Wortfilter lassen sich ausblenden. Ausgeblendetes fehlt im Overlay und steht im
Dashboard blass mit Grund.

OBS: Browserquelle `http://localhost:17563/overlay/chat` (z. B. 440 × 600) unter die
Facecam. Einstellbar: Anzahl Nachrichten, Ausblenden nach x Sekunden, Schriftgröße,
Breite, Logos, Hintergrund.

### 🔔 Vote-Einblendung (OBS)

Unter *Votes → OBS-Einblendung*: Browserquelle `http://localhost:17563/overlay/votes`
(520 × 220, „Audio über OBS steuern“ anhaken). Bei jedem verbuchten Vote fährt eine
Einblendung ins Bild: Zuschauer, Punkte, Spiel, neuer Platz, ggf. Event-Faktor und
Würfelergebnis. Pro Vote-Belohnung wählbar:

- **Farbe** (frei, sonst die Farbe der Seltenheit)
- **Seltenheit** im Loot-Schema – Häufig, Ungewöhnlich, Selten, Episch, Legendär –
  bestimmt Ton und Animation (vom kurzen „Pling“ bis zur Fanfare mit Funken und
  umlaufendem Leuchtrand). Random Vote: auf Wunsch „nach Würfelergebnis“.

Die Töne erzeugt der Browser selbst (Web Audio), es gibt keine Audiodateien.
Allgemein einstellbar: an/aus, Ton, Lautstärke, Anzeigedauer, Größe; „Test“ je Belohnung.

### 🏆 Trophy-Tracker

1. **PSN-Konto verknüpfen** (*Trophy-Tracker → PSN-Konto*), drei Schritte: auf
   playstation.com anmelden, die Token-Seite (`https://ca.account.sony.com/api/v1/ssocookie`)
   öffnen, alles kopieren (Strg+A, Strg+C) und in Tally einfügen – Tally zieht den
   `npsso`-Token selbst heraus und verbindet sofort. Der Token ist so geheim wie ein
   Passwort, bleibt nur lokal in `config.json` und hält etwa zwei Monate. Optional eine
   andere PSN-ID verfolgen (deren Trophäen müssen öffentlich sein).
2. **Spiel wählen**: aus der eigenen Trophäenliste (Filter PS5/PS4/PS3/Vita), per
   „Gespieltes Spiel erkennen“ (nur PS4/PS5) oder per Listen-ID (`NPWR…`).
3. **OBS**: Quelle *Browser* mit `http://localhost:17563/overlay/trophies`
   (480 × 620). Darstellung Karte, Leiste oder nur Einblendung. Bei einer neuen Trophäe
   dreht sich die Karte (bzw. Leiste) um und zeigt sie, beim Zurückdrehen zählt sie hoch
   und die Trophäe gleitet in „Zuletzt erhalten“ – nichts wird überdeckt. Per Adresse überschreibbar: `?layout=bar&recent=0&scale=120`.

Tally fragt PSN alle 30 s (einstellbar). **PS3/Vita:** Die Konsole lädt Trophäen erst
beim Synchronisieren hoch, deshalb lassen sich erhaltene Trophäen im Dashboard
abhaken; nach dem nächsten Sync übernimmt Tally den echten PSN-Stand. PS5-Spiele
laufen über den Dienst `trophy2`, PS3/PS4 über `trophy`; Fortschritts-Trophäen
(z. B. 73/300) gibt es nur auf der PS5. Im Chat zeigt `!trophies` den Stand.

### 💀 Death Counter

Einschalten oben rechts im Bereich *Death Counter*. Jedes Spiel hat einen eigenen
Zähler; ist im Trophy-Tracker ein Spiel gewählt, zählt Tally dort (abschaltbar). Eine
Session endet nach 4 Stunden ohne Tod oder per „Neue Session“. Gezählt wird über:

- **Knöpfe** im Dashboard (+1 / −1, Zähler von Hand ändern).
- **Tastenkürzel** (nur Windows, systemweit): Standard `Strg+Umschalt+F9` (+1) und
  `Strg+Umschalt+F10` (−1), unter *Kürzel & Chat* änderbar. Auf anderen Systemen per
  `POST /api/deaths/add` mit `{"source": "remote"}`.
- **Chat:** `!death` (auch `!tod`) zählt – je nach Einstellung nur Streamer und Mods,
  zusätzlich VIPs, oder alle; `!death -1` zieht ab, `!deaths` zeigt den Stand für alle.
  Melden mehrere denselben Tod innerhalb von 5 s (einstellbar), zählt nur die erste Meldung.
- **Automatisch** (*Death Counter → Automatisch*): Tally verbindet sich mit dem
  WebSocket-Server von OBS (ab OBS 28 eingebaut: *Werkzeuge → WebSocket-Server-Einstellungen*),
  holt ca. 3× pro Sekunde ein kleines Standbild der Capture-Quelle und vergleicht einen
  Ausschnitt mit einem gespeicherten **Todesbild** (z. B. „YOU DIED“). Einrichten je Spiel:
  im Spiel sterben, „Standbild aufnehmen“, Rahmen um den Schriftzug ziehen, speichern.
  Der Vergleich (normierte Kreuzkorrelation) ist unabhängig von Helligkeit und Auflösung;
  Schwelle und Pause nach einem Tod sind einstellbar, die Live-Anzeige zeigt den aktuellen
  Wert. Gedacht für Spiele mit festem Todesbildschirm (Souls-likes).

OBS: Browserquelle `http://localhost:17563/overlay/deaths` (520 × 200). Darstellung Karte
oder schlicht, Beschriftung, Spiel, Session-Zähler, Größe; bei jedem Tod wackelt der
Totenkopf, die Zahl rollt hoch und ein „+1“ steigt auf. Zähler und Todesbilder liegen in
`deaths.json` im Datenordner.

---

## 💬 Chat-Befehle

Abschaltbar unter Einstellungen → Chat. Tally antwortet direkt auf die Nachricht des Zuschauers.

| Befehl | Antwort |
|---|---|
| `!top` / `!top 5` | Die aktuelle Rangliste (Standard Top 3, höchstens 5) |
| `!rang <Spiel>` | Platz und Votes eines Spiels (auch `!rank`, `!platz`) |
| `!votes` | Die eigenen Votes in dieser Session (auch `!meinevotes`) |
| `!info <Spiel>` | Plattform, Besonderheiten usw. aus dem Sheet und der Platz |
| `!th` | Eigener Platz in der Trophy-Hour-Warteschlange (auch `!trophyhour`) |
| `!trophies` | Trophäen-Stand im aktuellen Spiel (Trophy-Tracker, auch `!trophäen`) |
| `!death` / `!death -1` | Tod zählen bzw. abziehen (Death Counter, nur Berechtigte, auch `!tod`) |
| `!deaths` | Tode im aktuellen Spiel und in dieser Session (auch `!tode`) |
| `!tally` | Übersicht der Befehle (auch `!befehle`) |

Dazu meldet Tally auf Wunsch **Meilensteine** (neuer Spitzenreiter, 100/250/500 Votes …),
höchstens alle 10 Minuten.

---

## 📄 Google Sheet

- Spalte **A** = Votes (Zahl), Spalte **B** = Spielname, im **ersten** Tabellenblatt
- Weitere Spalten (Plattform, Besonderheiten, Dauer …) wandern beim Sortieren mit
  der ganzen Zeile mit. Eine Spalte „Platz“ (bzw. „Position“) hält Tally aktuell.
- Bei einem leeren Blatt legt Tally die Kopfzeile selbst an
- Das Sheet muss mit der **E-Mail des Service-Accounts** geteilt werden
  (als *Bearbeiter*). Die E-Mail zeigt dir der Wizard nach dem JSON-Upload an.
- Optional: Blatt **„Trophy Hour Liste“** mit den Spalten `Einlöser | PSN ID |
  Folgennummer | Datum der Folge | zuletzt besprochenes Game` (Reihenfolge egal,
  erkannt an den Überschriften). Zeilen ohne Datum sind die Warteschlange,
  mehrere Spiele stehen mit Komma getrennt in einer Zelle.
- **„Hall of Fame“** (oder „Gespielt“): Hier trägt „Spiel gespielt“ das Spiel ein;
  gibt es keins, legt Tally „Gespielt“ an.
- **„Vorschläge“**: Übersicht der Spielvorschläge, legt Tally beim ersten Vorschlag an.
- **Sicherungen:** Tally sichert das Voting-Blatt einmal am Tag und vor riskanten
  Aktionen in den Ordner `backups/` (wiederherstellbar unter Einstellungen → Google Sheet).

Ein schönes Anzeige-Blatt, das automatisch aus den Daten liest (ohne `IMPORTRANGE`),
beschreibt [docs/sheet-umstellung.md](docs/sheet-umstellung.md).

So kommst du an die Service-Account-JSON: in der
[Google Cloud Console](https://console.cloud.google.com/) ein Projekt anlegen →
„Google Sheets API" aktivieren → *Dienstkonto* erstellen → *Schlüssel* (JSON) herunterladen.

---

## 🔒 Sicherheit

- Alle Zugangsdaten bleiben **lokal** in `config.json` und `service_account.json`.
- Secrets werden nie im Log ausgegeben und nie unmaskiert an die Oberfläche gesendet.
- Verlauf, nicht erkannte Eingaben und Vorschläge (`sessions.json`, `unmatched.json`,
  `suggestions.json`) enthalten Zuschauernamen und bleiben ebenfalls lokal.
- Gib diese Dateien **nicht** weiter.

---

## 🛠️ Projektstruktur

```
votebot/
  config.py         Konfiguration, Schema & Migration
  twitch.py         OAuth, Tokens, Rewards, Chat, EventSub
  sheets.py         Google-Sheets-Anbindung, Sicherungen, Hall of Fame
  matching.py       Spielnamen erkennen (auch mit Tippfehlern)
  bot.py            Kern-Bot (Listener + Verarbeitung, Events, Meilensteine)
  commands.py       Chat-Befehle (!top, !rang, !votes, !info, !th, !trophies, !death, !tally)
  trophyhour.py     Trophy-Hour-Warteschlange (Blatt „Trophy Hour Liste“)
  suggestions.py    Spielvorschläge per Kanalpunkte (Prüfliste, Blatt „Vorschläge“)
  psn.py            PlayStation Network: NPSSO-Anmeldung, Trophäen-Abfragen
  igdb.py           Spieledatenbank IGDB: welches Spiel meint eine PSN-Befehl-Eingabe
  tracker.py        Trophy-Tracker (Abfrage-Schleife, PS3-Haken, Overlay-Daten)
  alerts.py         Vote-Einblendungen fürs OBS-Overlay (Farbe, Seltenheit)
  deaths.py         Death Counter (Zähler je Spiel, Session, automatische Erkennung)
  obs.py            Client für den OBS-WebSocket-Server (Quellen, Standbilder)
  vision.py         Bildvergleich für die Tod-Erkennung (Todesbilder)
  hotkeys.py        Systemweite Tastenkürzel (Windows)
  livechat.py       Live-Chat aus Twitch/YouTube/TikTok, 7TV-Emotes
  unmatched.py      Nicht erkannte Eingaben und gelernte Schreibweisen
  history.py        Session-Verlauf
  updates.py        Update-Prüfung und Ein-Klick-Update (Windows)
  ai.py             OpenAI-Chat + Websuche
  lifecycle.py      Sauberes Beenden (Dashboard, Infobereich)
  logging_setup.py  Live-Log fürs Dashboard
  web/              FastAPI-App, Einrichtung & Dashboard
docs/               Anleitungen (z. B. Sheet-Umstellung)
packaging/windows/  Windows-Installer (NSIS) und Starter
tests/              pytest-Suite
run.py              Einstiegspunkt
install-service.sh  Linux: Tally als systemd-Dienst einrichten
```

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
- **Chat-Befehle reagieren nicht** – zum Mitlesen braucht der Account den Scope
  `user:read:chat`. Das Dashboard zeigt dann einen Hinweis; einmal unter Einrichtung neu
  anmelden und den Bot neu starten.
- **Covers im Sheet fehlen** – Google Sheets zeigt per `IMAGE()` keine WebP-Bilder und
  nichts über etwa 2 MB an; dann einen JPG/PNG-Link verwenden.

---

Entwickelt mit ❤️ von **ELYXAN / KUS_SWAT_**
