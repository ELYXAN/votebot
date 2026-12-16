"""Google-Sheets-Anbindung. Kapselt Verbindung, Spiele-Cache, Rangberechnung
und Sortierung. Blockierende gspread-Aufrufe laufen über ``asyncio.to_thread``,
damit der Event-Loop nicht blockiert wird.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time

import gspread
from google.oauth2.service_account import Credentials

from . import config as cfg_mod
from .logging_setup import get_logger
from .matching import normalize

# Verbindungsaufbau: Zeitlimit pro Anfrage und Pausen zwischen den Versuchen.
CONNECT_TIMEOUT = 20
CONNECT_RETRY_PAUSES = (2.0, 5.0)
TRANSIENT_STATUS = {429, 500, 502, 503, 504}


def is_transient_error(e: Exception) -> bool:
    """Vorübergehende Störung (Google-Serverfehler, Drosselung, Netz)?"""
    if isinstance(e, gspread.exceptions.APIError):
        return getattr(e, "code", None) in TRANSIENT_STATUS
    import requests  # gspread hängt davon ab
    return isinstance(e, (requests.ConnectionError, requests.Timeout, TimeoutError))


def short_error(e: Exception) -> str:
    if isinstance(e, gspread.exceptions.APIError):
        return f"Fehler {getattr(e, 'code', '?')}"
    return type(e).__name__

def friendly_error(e: Exception, email: str | None = None) -> str:
    """Verständlicher Satz für typische Google-Fehler (statt Python-Text mit Dateipfad)."""
    import requests
    text = str(e)
    if isinstance(e, FileNotFoundError):
        return "Für Google Sheets fehlt der Zugang (Schlüsseldatei). Richte ihn unter Einrichtung → Google Sheet ein."
    if isinstance(e, gspread.exceptions.SpreadsheetNotFound) or (
            isinstance(e, gspread.exceptions.APIError) and getattr(e, "code", None) == 404):
        return "Das Google Sheet wurde nicht gefunden. Prüf den Link unter Einrichtung → Google Sheet."
    if isinstance(e, PermissionError) or (
            isinstance(e, gspread.exceptions.APIError) and getattr(e, "code", None) == 403):
        who = f" mit {email}" if email else " mit der E-Mail des Dienstkontos"
        return f"Tally hat keinen Zugriff auf das Google Sheet. Teile es als Bearbeiter{who}."
    if "expected format" in text or "PEM" in text or "private_key" in text or type(e).__name__ == "MalformedError":
        return ("Die Schlüsseldatei des Google-Dienstkontos ist ungültig. Lade sie unter Einrichtung → Google Sheet "
                "neu hoch (JSON-Schlüssel aus der Google Cloud Console).")
    if is_transient_error(e) or isinstance(e, (requests.ConnectionError, requests.Timeout, TimeoutError, OSError)):
        return "Google Sheets ist gerade nicht erreichbar. Prüf die Internetverbindung, Tally versucht es später erneut."
    return text or type(e).__name__


class GoogleError(Exception):
    """Google-Fehler mit verständlicher Meldung; ``original`` bleibt fürs Log erhalten."""

    def __init__(self, message: str, original: Exception | None = None) -> None:
        super().__init__(message)
        self.original = original


log = get_logger("votebot.sheets")

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
VOTE_COLUMN = "Votes"
GAME_COLUMN = "Game"
# Zusatzspalten für neu aufgenommene Spiele. Erkannt wird die Spalte an ihrer
# Überschrift (Groß-/Kleinschreibung egal); der erste Name wird beim Anlegen genutzt.
SYSTEM_COLUMN = "System"
SYSTEM_HEADERS = ("system", "plattform", "platform", "konsole")
NOTES_COLUMN = "Besonderheiten"
NOTES_HEADERS = ("besonderheiten", "besonderheit", "notizen", "anmerkungen", "hinweise")
# Dauer (z. B. "15h") wird nur eingetragen, wenn es die Spalte schon gibt.
DURATION_HEADERS = ("dauer", "spielzeit", "länge", "laenge", "duration")
# Platz-Spalte: Steht eine Spalte mit einer dieser Überschriften im Blatt, hält
# der Bot dort den aktuellen Platz jedes Spiels (1 = meiste Votes) aktuell. Es
# ist derselbe Platz, den er im Chat nennt. Angelegt wird die Spalte nicht.
# ("positon" ist die Schreibweise im bestehenden Sheet.)
POSITION_HEADERS = ("positon", "position", "platz", "rang", "pos", "#")
# Gelesen wird das ganze Blatt, damit beim Sortieren ganze Zeilen wandern.
TABLE_RANGE = "A1:ZZ"
# Sekunden, die eine gelesene Rangliste fürs Dashboard wiederverwendet wird.
STANDINGS_TTL = 10.0
# Tabellenblatt für gespielte Spiele ("Spiel gespielt" im Dashboard). Gibt es
# ein Blatt mit einem dieser Namen, wird es benutzt (Reihenfolge = Vorrang),
# sonst wird PLAYED_TITLE angelegt.
PLAYED_TITLE = "Gespielt"
PLAYED_TITLES = ("Hall of Fame", "Gespielt")
PLAYED_HEADER = ["Gespielt am", "Platz", "Votes", "Game"]

# Sicherungen des Blatts im Datenordner (backups/). Einmal am Tag automatisch
# vor dem ersten Schreiben, außerdem vor riskanten Aktionen. Die ältesten
# fallen weg, sobald es mehr als BACKUP_KEEP sind.
BACKUP_KEEP = 40
BACKUP_NAME = re.compile(r"^sheet-\d{8}-\d{6}-[a-z]+(?:-[a-z]+)*(?:-\d+)?\.json$")
BACKUP_REASONS = {
    "taeglich": "Tägliche Sicherung",
    "manuell": "Von Hand gesichert",
    "vor-bereinigung": "Vor dem Bereinigen",
    "vor-wiederherstellung": "Vor einer Wiederherstellung",
    "vor-gespielt": "Vor „Spiel gespielt“",
    "vor-zurueckholen": "Vor „Zurückholen“",
}


def backup_dir() -> str:
    return os.path.join(cfg_mod.DATA_DIR, "backups")


def played_archive_path() -> str:
    """Original-Zeilen gespielter Spiele (alle Spalten), damit "Zurückholen"
    auch Spalten wiederherstellt, die das Gespielt-Blatt nicht hat."""
    return os.path.join(cfg_mod.DATA_DIR, "played_rows.json")


def _load_archive() -> dict:
    try:
        with open(played_archive_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_archive(data: dict) -> None:
    path = played_archive_path()
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(path + ".tmp", path)


def is_valid_game_name(name) -> bool:
    """Ein Spielname braucht mindestens einen Buchstaben. Einträge wie "0", "-"
    oder "?" sind Reste/Tippfehler im Blatt und taugen nicht als Vote-Ziel."""
    return any(ch.isalpha() for ch in str(name or ""))


def find_issues(rows) -> list[dict]:
    """Prüft ``[(votes_roh, name), ...]`` aus dem Blatt auf Datenfehler.

    Rückgabe: Liste von ``{"type", "names", "message", "fixable"}``:
    - ``invalid``: Name ohne Buchstaben (z. B. "0"). Mit 0 Votes bereinigbar.
    - ``duplicate``: gleicher Name in mehreren Zeilen (Groß-/Kleinschreibung,
      Satzzeichen egal). Wird nur gemeldet, weil Votes und Zusatzspalten
      zusammengeführt werden müssten.
    - ``votes``: Votes-Zelle ist keine ganze Zahl (zählt als 0)."""
    issues: list[dict] = []
    invalid = [(v, n) for v, n in rows if not is_valid_game_name(n)]
    if invalid:
        empty = [n for v, n in invalid if _as_int(v) == 0]
        issues.append({
            "type": "invalid",
            "names": [n for _, n in invalid],
            "count": len(invalid),
            "fixable": len(empty),
            "message": (f"{len(invalid)} Zeile(n) ohne gültigen Spielnamen: "
                        + ", ".join(f'"{n}"' for _, n in invalid[:5])),
        })
    groups: dict[str, list[str]] = {}
    for _, n in rows:
        if is_valid_game_name(n):
            groups.setdefault(normalize(n), []).append(n)
    for names in groups.values():
        if len(names) > 1:
            issues.append({
                "type": "duplicate",
                "names": names,
                "count": len(names),
                "fixable": 0,
                "message": "Doppelt im Sheet: " + " / ".join(f'"{n}"' for n in names),
            })
    bad_votes = [n for v, n in rows
                 if str(v).strip() and (isinstance(v, bool) or not isinstance(v, int))
                 and not (isinstance(v, float) and v.is_integer())]
    if bad_votes:
        issues.append({
            "type": "votes",
            "names": bad_votes,
            "count": len(bad_votes),
            "fixable": 0,
            "message": ("Votes-Zelle ist keine ganze Zahl (zählt als 0) bei: "
                        + ", ".join(f'"{n}"' for n in bad_votes[:5])),
        })
    return issues


def _as_int(value) -> int:
    try:
        return int(value) if str(value).strip() else 0
    except (ValueError, TypeError):
        return 0


def service_account_email(cfg: dict) -> str | None:
    """Liest die client_email aus der Service-Account-JSON (für 'Sheet teilen')."""
    path = cfg_mod.service_account_path(cfg)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f).get("client_email")
    except Exception:
        return None


def extract_spreadsheet_id(value: str) -> str:
    """Akzeptiert sowohl eine reine ID als auch eine volle Google-Sheets-URL."""
    value = (value or "").strip()
    if "/spreadsheets/d/" in value:
        part = value.split("/spreadsheets/d/", 1)[1]
        return part.split("/", 1)[0]
    return value


class GoogleSheets:
    def __init__(self) -> None:
        self.spreadsheet = None
        self.worksheet = None
        self.games_list: list[str] = []
        self.last_cache_update: float = 0
        self.cache_validity: int = 300
        self._standings: list[dict] | None = None
        self._standings_at: float = 0
        # Ergebnis der letzten Datenprüfung (siehe ``find_issues``).
        self.issues: list[dict] = []
        # Zusatzspalten je Spiel (System, Besonderheiten, ...) für !info.
        self.details: dict[str, dict[str, str]] = {}
        self._header: list = []
        # Bereits gespielte Spiele (Blatt "Gespielt"), für Chat-Hinweise.
        self.played_names: list[str] = []
        # Votes und das Hinzufügen von Spielen lesen das Blatt, rechnen und
        # schreiben es zurück. Die Sperre verhindert, dass sich zwei solche
        # Abläufe überholen und einer die Änderung des anderen überschreibt.
        self._lock = asyncio.Lock()

    @property
    def ready(self) -> bool:
        return self.worksheet is not None

    def _client(self, cfg: dict):
        creds = Credentials.from_service_account_file(
            cfg_mod.service_account_path(cfg), scopes=SCOPES
        )
        return gspread.authorize(creds)

    async def connect(self, cfg: dict) -> None:
        def _do():
            client = self._client(cfg)
            client.http_client.set_timeout(CONNECT_TIMEOUT)
            sid = extract_spreadsheet_id(cfg["sheets"]["spreadsheet_id"])
            ss = client.open_by_key(sid)
            ws = ss.get_worksheet(cfg["sheets"].get("worksheet_index", 0))
            return ss, ws

        # Kurze Störungen bei Google (500/503, Zeitüberschreitung) still wiederholen.
        for attempt, pause in enumerate((*CONNECT_RETRY_PAUSES, None), start=1):
            try:
                self.spreadsheet, self.worksheet = await asyncio.to_thread(_do)
                break
            except Exception as e:  # noqa: BLE001
                if pause is None or not is_transient_error(e):
                    log.debug("Google-Verbindung fehlgeschlagen: %r", e)
                    raise GoogleError(friendly_error(e, service_account_email(cfg)), e) from e
                log.warning("Google Sheets antwortet nicht (%s) - neuer Versuch %d in %.0f s.",
                            short_error(e), attempt + 1, pause)
                await asyncio.sleep(pause)
        await self.ensure_header()
        await self.update_games_cache()
        try:
            await self.list_played()  # für den Hinweis "schon gespielt"
        except Exception as e:  # noqa: BLE001
            log.warning("Blatt '%s' konnte nicht gelesen werden: %s", PLAYED_TITLE, e)
        log.info("Google-Sheets-Verbindung hergestellt.")

    async def ensure_header(self) -> None:
        """Legt bei leerem Blatt die Kopfzeile 'Votes | Game' an."""
        def _do():
            values = self.worksheet.get("A1:B1")
            if not values or not values[0] or not any(values[0]):
                self.worksheet.update(range_name="A1:B1", values=[[VOTE_COLUMN, GAME_COLUMN]])
                return True
            return False

        created = await asyncio.to_thread(_do)
        if created:
            log.info("Leeres Blatt erkannt - Kopfzeile 'Votes | Game' angelegt.")

    async def update_games_cache(self) -> None:
        """Liest das ganze Blatt (ein Aufruf): Spielnamen für das Matching und
        die Zusatzspalten für !info."""
        if self.worksheet is None:
            return
        def _do():
            header, rows, _clean, _used = self._read_table()
            return header, rows

        header, rows = await asyncio.to_thread(_do)
        self._header = list(header)
        self.games_list = [r[1] for r in rows if is_valid_game_name(r[1])]
        self._set_details(rows)
        self.last_cache_update = time.time()
        log.info("Spiele-Cache aktualisiert (%d Spiele).", len(self.games_list))

    def _set_details(self, rows: list[list]) -> None:
        """Zusatzspalten je Spiel merken: Überschrift -> Wert, ohne Platz-Spalte
        und ohne leere Werte bzw. Platzhalter wie "-"."""
        header = self._header
        pos = self._position_col(header) if header else None
        cols = [(i, str(h).strip()) for i, h in enumerate(header)
                if i >= 2 and i != pos and str(h).strip()]
        details = {}
        for r in rows:
            info = {}
            for i, h in cols:
                v = str(r[i]).strip() if i < len(r) else ""
                if v and v not in ("-", "–", "—"):
                    info[h] = v
            details[r[1]] = info
        self.details = details

    async def get_standings(self, fresh: bool = False) -> list[dict]:
        """Liefert [{rank, votes, name}] absteigend nach Votes.

        Der Stand wird kurz zwischengespeichert (``STANDINGS_TTL``) und nach jedem
        verbuchten Vote direkt aktualisiert. So lösen mehrere offene Dashboards
        oder das Neuladen nach einem Vote keinen eigenen Sheets-Abruf aus.
        ``fresh=True`` erzwingt das Lesen aus dem Sheet."""
        if self.worksheet is None:
            return []           # (noch) kein Sheet verbunden
        if (not fresh and self._standings is not None
                and time.time() - self._standings_at < STANDINGS_TTL):
            return [dict(r) for r in self._standings]

        def _do():
            data = self.worksheet.get("A2:B", value_render_option="UNFORMATTED_VALUE")
            rows, raw = [], []
            for r in data:
                if len(r) >= 2 and str(r[1]).strip():
                    name = str(r[1]).strip()
                    rows.append({"votes": _as_int(r[0]), "name": name})
                    raw.append((r[0], name))
            return rows, find_issues(raw)

        rows, self.issues = await asyncio.to_thread(_do)
        rows.sort(key=lambda x: (-x["votes"], x["name"]))
        self._set_standings(rows)
        return [dict(r) for r in self._standings]

    def _set_standings(self, sorted_rows: list[dict]) -> None:
        self._standings = [
            {"votes": g["votes"], "name": g["name"], "rank": i}
            for i, g in enumerate(sorted_rows, start=1)
        ]
        self._standings_at = time.time()

    # --- Blatt lesen/schreiben (laufen bereits im Thread) -------------------
    @staticmethod
    def _position_col(header: list) -> int | None:
        """Index der Platz-Spalte (siehe ``POSITION_HEADERS``) oder ``None``."""
        for i, h in enumerate(header):
            if i >= 2 and str(h).strip().casefold() in POSITION_HEADERS:
                return i
        return None

    def _read_table(self) -> tuple[list, list[list], bool, int]:
        """Liest das ganze Blatt in einem Aufruf.

        Rückgabe: ``(header, rows, clean, used_rows)``. ``rows`` sind die Zeilen
        mit Spielnamen in Blatt-Reihenfolge, jede auf die volle Tabellenbreite
        aufgefüllt, mit Votes als ganze Zahl in Spalte 0 und dem Namen ohne
        Rand-Leerzeichen in Spalte 1. Alle weiteren Spalten (System,
        Besonderheiten, ...) bleiben unverändert an ihrer Zeile hängen.

        ``clean``: Die Spalten Votes/Game (und die Platz-Spalte, falls
        vorhanden) enthalten exakt das, was ein Neuschreiben erzeugen würde
        (lückenlos ab Zeile 2, Votes als ganze Zahl, Namen ohne Rand-Leerzeichen,
        Platz = Zeilennummer in der Liste). Nur dann ist das Schreiben einer
        einzelnen Zelle gleichwertig zum kompletten Neuschreiben.
        ``used_rows``: Anzahl belegter Datenzeilen inkl. Leerzeilen dazwischen."""
        data = self.worksheet.get(TABLE_RANGE, value_render_option="UNFORMATTED_VALUE")
        header = list(data[0]) if data else []
        body = data[1:]
        width = max([2, len(header)] + [len(r) for r in body])
        pos_col = self._position_col(header)
        rows: list[list] = []
        clean = True
        for idx, r in enumerate(body, start=2):
            if len(r) >= 2 and str(r[1]).strip():
                raw_votes, raw_name = r[0], r[1]
                try:
                    votes = int(raw_votes) if str(raw_votes).strip() else 0
                except (ValueError, TypeError):
                    votes = 0
                name = str(raw_name).strip()
                if type(raw_votes) is not int or raw_name != name or idx != len(rows) + 2:
                    clean = False
                if pos_col is not None:
                    pos = r[pos_col] if len(r) > pos_col else ""
                    if type(pos) is not int or pos != len(rows) + 1:
                        clean = False
                rows.append([votes, name] + list(r[2:]) + [""] * (width - len(r)))
        self._header = list(header)
        return header, rows, clean, len(body)

    # --- Sicherungen (laufen im Thread) ------------------------------------
    def _backup(self, header: list, rows: list[list], reason: str) -> str:
        """Speichert Kopfzeile + alle Zeilen (alle Spalten) als JSON."""
        os.makedirs(backup_dir(), exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        name, n = f"sheet-{stamp}-{reason}.json", 1
        while os.path.exists(os.path.join(backup_dir(), name)):  # gleiche Sekunde
            n += 1
            name = f"sheet-{stamp}-{reason}-{n}.json"
        path = os.path.join(backup_dir(), name)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"created": time.time(), "reason": reason,
                       "title": getattr(self.worksheet, "title", ""),
                       "header": list(header), "rows": [list(r) for r in rows]},
                      f, ensure_ascii=False)
        os.replace(path + ".tmp", path)
        old = sorted(n for n in os.listdir(backup_dir()) if BACKUP_NAME.match(n))[:-BACKUP_KEEP]
        for n in old:
            try:
                os.remove(os.path.join(backup_dir(), n))
            except OSError:
                pass
        log.info("Sheet gesichert (%s): %s", BACKUP_REASONS.get(reason, reason), name)
        return name

    def _daily_backup(self, header: list, rows: list[list]) -> None:
        """Einmal am Tag vor dem ersten Schreiben sichern (aus den ohnehin
        gelesenen Daten, also ohne zusätzlichen Sheets-Aufruf)."""
        today = time.strftime("%Y%m%d")
        try:
            existing = os.listdir(backup_dir())
        except OSError:
            existing = []
        if not any(n.startswith(f"sheet-{today}-") for n in existing):
            try:
                self._backup(header, rows, "taeglich")
            except OSError as e:
                log.error("Tägliche Sheet-Sicherung fehlgeschlagen: %s", e)

    def _write_table(self, header: list, sorted_rows: list[list], clear_rows: int = 0) -> None:
        """Schreibt Kopfzeile + sortierte Zeilen ab A1 in voller Breite, sodass
        jede Zeile als Ganzes wandert und die Zusatzspalten bei ihrem Spiel
        bleiben. Die Platz-Spalte (falls vorhanden) wird dabei neu durchgezählt.
        ``clear_rows`` leert zusätzlich so viele Zeilen darunter.

        Hinweis: Geschrieben werden Werte. Stünde in einer Zusatzspalte eine
        Formel, würde sie beim ersten Umsortieren durch ihr Ergebnis ersetzt."""
        width = max([2, len(header)] + [len(r) for r in sorted_rows])
        head = list(header) + [""] * (width - len(header))
        if not str(head[0]).strip():
            head[0] = VOTE_COLUMN
        if not str(head[1]).strip():
            head[1] = GAME_COLUMN
        values = [head]
        values += [list(r) + [""] * (width - len(r)) for r in sorted_rows]
        pos_col = self._position_col(head)
        if pos_col is not None:
            for place, row in enumerate(values[1:], start=1):
                row[pos_col] = place
        values += [[""] * width] * max(clear_rows, 0)
        end = gspread.utils.rowcol_to_a1(len(values), width)
        self.worksheet.update(range_name=f"A1:{end}", values=values)

    @staticmethod
    def _sorted(rows: list[list]) -> list[list]:
        return sorted(rows, key=lambda r: (-r[0], r[1]))

    def _after_write(self, sorted_rows: list[list]) -> None:
        """Spiele-Cache und Rangliste direkt aus dem neu sortierten Stand setzen."""
        self.games_list = [r[1] for r in sorted_rows if is_valid_game_name(r[1])]
        self._set_details(sorted_rows)
        self.last_cache_update = time.time()
        # Nach dem Neuschreiben sind alle Votes ganze Zahlen.
        self.issues = find_issues([(r[0], r[1]) for r in sorted_rows])
        self._set_standings([{"votes": r[0], "name": r[1]} for r in sorted_rows])

    async def register_vote(self, match: str, weight: int) -> dict:
        """Verbucht einen Vote für ``match``: liest Stand, berechnet neuen Rang
        und schreibt das Ergebnis. Gibt Infos für die Chat-Nachricht zurück
        (sendet selbst NICHT).

        Steht ``match`` nicht (mehr) im Blatt, etwa weil es dort gelöscht oder
        umbenannt wurde und der Spiele-Cache veraltet ist, wird nichts
        geschrieben und ``None`` zurückgegeben; ein Vote legt nie eine Zeile an.

        Pro Vote genau zwei Sheets-Aufrufe (Lesen + Schreiben). Ändert der Vote
        die Reihenfolge nicht und ist das Blatt bereits sauber sortiert, wird nur
        die eine Zelle geschrieben; sonst wird das Blatt sortiert neu geschrieben,
        und zwar ganze Zeilen, damit Zusatzspalten bei ihrem Spiel bleiben."""
        def _do():
            header, rows, clean, used_rows = self._read_table()
            self._daily_backup(header, rows)
            hits = [i for i, r in enumerate(rows) if r[1] == match]
            if not hits:
                return None
            current = rows[hits[-1]][0]

            # Alten Rang bestimmen.
            old_rank = next((i for i, r in enumerate(self._sorted(rows), 1) if r[1] == match), 0)

            # Negatives Gewicht = Vote zurücknehmen; nie unter 0 Votes.
            new_votes = max(0, current + weight)
            applied = new_votes - current

            # Neuen Stand lokal simulieren.
            for i in hits:
                rows[i][0] = new_votes

            new_sorted = self._sorted(rows)
            new_rank = next((i for i, r in enumerate(new_sorted, 1) if r[1] == match), 0)

            if (len(hits) == 1 and clean
                    and [r[:2] for r in rows] == [r[:2] for r in new_sorted]):
                # Reihenfolge unverändert: nur die Vote-Zelle schreiben.
                self.worksheet.update_cell(hits[0] + 2, 1, new_votes)
            else:
                # Gesamtes Blatt sortiert zurückschreiben. Enthielt es Leer- oder
                # Restzeilen, werden die übrig bleibenden Zeilen darunter geleert,
                # damit kein veralteter Eintrag stehen bleibt.
                self._write_table(header, new_sorted, clear_rows=used_rows - len(new_sorted))

            return {
                "new_votes": new_votes,
                "added": applied,
                "rank": new_rank,
                "old_rank": old_rank,
                "sorted": new_sorted,
            }

        async with self._lock:
            result = await asyncio.to_thread(_do)
            if result is None:
                await self.update_games_cache()
                return None
            self._after_write(result.pop("sorted"))
        return result

    async def add_games(self, games: list[dict]) -> dict:
        """Nimmt neue Spiele mit 0 Votes in das Blatt auf.

        ``games``: ``[{"name": ..., "system": ..., "notes": ...}]``; ``system``
        (Plattform) und ``notes`` (Besonderheiten) sind optional und landen in
        den Spalten mit der passenden Überschrift (siehe ``SYSTEM_HEADERS`` /
        ``NOTES_HEADERS``). Fehlt eine solche Spalte und ist ein Wert angegeben,
        wird sie rechts angelegt. ``duration`` (z. B. "15h") landet nur in einer
        schon vorhandenen Spalte aus ``DURATION_HEADERS``.

        Gibt ``{"added": [...], "existing": [...]}`` zurück. Ein Spiel gilt als
        vorhanden, wenn sein Name ohne Beachtung von Groß-/Kleinschreibung,
        Apostrophen und Satzzeichen schon im Blatt steht; Namen ohne Buchstaben
        werden übergangen; ``existing`` nennt dann die Schreibweise aus dem Blatt.
        Das Blatt bleibt wie nach einem Vote sortiert (Votes absteigend, dann
        Name), neue Spiele landen also alphabetisch zwischen den 0-Vote-Spielen."""
        wanted = []
        for g in games:
            name = str(g.get("name") or "").strip()
            if is_valid_game_name(name):
                wanted.append((name, str(g.get("system") or "").strip(),
                               str(g.get("notes") or "").strip(), str(g.get("duration") or "").strip()))

        def _do():
            header, rows, _clean, used_rows = self._read_table()
            self._daily_backup(header, rows)
            header = list(header)

            def column(aliases: tuple[str, ...], title: str, needed: bool) -> int | None:
                """Index der Spalte mit einer der Überschriften; legt sie bei Bedarf an."""
                for i, h in enumerate(header):
                    if i >= 2 and str(h).strip().casefold() in aliases:
                        return i
                if not needed:
                    return None
                while len(header) < 2:
                    header.append("")
                header.append(title)
                return len(header) - 1

            known = {normalize(r[1]): r[1] for r in rows}
            added, existing, new_rows = [], [], []
            for name, system, notes, duration in wanted:
                key = normalize(name)
                if key in known:
                    if known[key] not in existing and known[key] not in added:
                        existing.append(known[key])
                    continue
                known[key] = name
                added.append(name)
                new_rows.append((name, system, notes, duration))

            if not added:
                return added, existing, None

            sys_col = column(SYSTEM_HEADERS, SYSTEM_COLUMN, any(r[1] for r in new_rows))
            notes_col = column(NOTES_HEADERS, NOTES_COLUMN, any(r[2] for r in new_rows))
            dur_col = column(DURATION_HEADERS, "", False)
            width = max([2, len(header)] + [len(r) for r in rows])
            rows = [r + [""] * (width - len(r)) for r in rows]
            for name, system, notes, duration in new_rows:
                row = [0, name] + [""] * (width - 2)
                if sys_col is not None:
                    row[sys_col] = system
                if notes_col is not None:
                    row[notes_col] = notes
                if dur_col is not None:
                    row[dur_col] = duration
                rows.append(row)

            # Zeilen anhängen (erweitert bei Bedarf das Blatt), dann alles
            # sortiert zurückschreiben und übrig gebliebene Restzeilen leeren.
            self.worksheet.append_rows([[0, n] for n in added])
            new_sorted = self._sorted(rows)
            self._write_table(header, new_sorted,
                              clear_rows=used_rows + len(added) - len(new_sorted))
            return added, existing, new_sorted

        async with self._lock:
            added, existing, new_sorted = await asyncio.to_thread(_do)
            if new_sorted is not None:
                self._after_write(new_sorted)
        for name in added:
            log.info("Neues Spiel ins Sheet aufgenommen: %s", name)
        return {"added": added, "existing": existing}

    async def cleanup(self) -> dict:
        """Entfernt Zeilen ohne gültigen Spielnamen (siehe ``is_valid_game_name``),
        sofern sie 0 Votes haben. Zeilen mit Votes bleiben stehen, damit keine
        Stimmen verloren gehen; sie werden weiter in ``issues`` gemeldet.
        Das Blatt wird dabei wie nach einem Vote sortiert neu geschrieben.

        Gibt ``{"removed": [Namen]}`` zurück."""
        def _do():
            header, rows, _clean, used_rows = self._read_table()
            keep = [r for r in rows if is_valid_game_name(r[1]) or r[0] != 0]
            if len(keep) != len(rows):
                self._backup(header, rows, "vor-bereinigung")
            removed = [r[1] for r in rows if r not in keep]
            if not removed:
                return removed, None
            new_sorted = self._sorted(keep)
            self._write_table(header, new_sorted, clear_rows=used_rows - len(new_sorted))
            return removed, new_sorted

        async with self._lock:
            removed, new_sorted = await asyncio.to_thread(_do)
            if new_sorted is not None:
                self._after_write(new_sorted)
        if removed:
            log.info("Sheet bereinigt: %d Zeile(n) ohne gültigen Spielnamen entfernt (%s).",
                     len(removed), ", ".join(f'"{n}"' for n in removed))
        return {"removed": removed}

    # --- Gespielte Spiele ------------------------------------------------------
    # Ziel ist ein vorhandenes Blatt "Hall of Fame" bzw. "Gespielt" (sonst wird
    # "Gespielt" angelegt). Die Kopfzeile darf unter einer Titelzeile stehen;
    # Spalten werden über ihre Überschrift erkannt (Emojis egal), z. B.
    # "🎮 Spiel", "📊 Votes", "⏱️ Start am", "🎨 Cover". Nicht erkannte
    # Spalten (Platin am, Playlist, ...) bleiben für den Streamer frei.
    PLAYED_KEYS = {
        "date": ("gespielt am", "start am", "gestartet am", "datum"),
        "game": ("spiel", "game", "titel"),
        "votes": ("votes", "stimmen"),
        "rank": ("platz", "rang"),
        "number": ("nummer", "nr"),
        "platform": ("plattform", "platform", "system", "konsole"),
        "cover": ("cover", "bild"),
        "duration": ("dauer",),
        "difficulty": ("difficulty", "schwierigkeitsgrad", "schwierigkeit"),
        "notes": ("besonderheiten", "notizen", "anmerkungen"),
        "followups": ("folgeprojekte",),
        "guide": ("guide",),
    }

    @classmethod
    def _header_kind(cls, text) -> str | None:
        """Kategorie einer Überschrift: ganze Wörter bzw. ganze Phrasen."""
        norm = " ".join(re.sub(r"[^\w%]+", " ", str(text).lower()).split())
        for kind, keys in cls.PLAYED_KEYS.items():
            for k in keys:
                if norm == k or (" " in k and k in norm) or k in norm.split():
                    return kind
        return None

    def _played_ws(self, create: bool):
        """Blatt für gespielte Spiele: vorhandenes aus PLAYED_TITLES, sonst neu."""
        titles = {ws.title: ws for ws in self.spreadsheet.worksheets()} \
            if hasattr(self.spreadsheet, "worksheets") else {}
        for t in PLAYED_TITLES:
            if t in titles:
                return titles[t]
            try:
                return self.spreadsheet.worksheet(t)
            except gspread.WorksheetNotFound:
                continue
        if not create:
            return None
        return self.spreadsheet.add_worksheet(title=PLAYED_TITLE, rows=200, cols=12)

    def _played_layout(self, values: list[list]) -> tuple[int, dict[str, int], list]:
        """(Index der Kopfzeile, {Kategorie: Spalte}, Kopfzeile). Kopfzeile ist
        die erste der ersten fünf Zeilen mit einer Spiel-Spalte."""
        for i, row in enumerate(values[:5]):
            kinds = {}
            for j, h in enumerate(row):
                k = self._header_kind(h)
                if k and k not in kinds:
                    kinds[k] = j
            if "game" in kinds:
                return i, kinds, list(row)
        return -1, {}, []

    def _data_by_kind(self, header: list, row: list) -> dict[str, object]:
        """Werte einer Datenzeile nach Kategorie (über die Überschriften)."""
        out = {}
        for i, h in enumerate(header):
            if i < 2:
                continue
            k = self._header_kind(h)
            if k and k not in out and i < len(row):
                out[k] = row[i]
        return out

    def _append_played_row(self, header: list, row: list, rank: int) -> str:
        """Trägt ein gespieltes Spiel (Zeile ``row`` mit Kopfzeile ``header`` im
        Aufbau des Vote-Blatts: Votes, Game, Zusatzspalten) ins Blatt für
        gespielte Spiele ein. Läuft im Thread. Rückgabe: Name des Blatts."""
        ws = self._played_ws(create=True)
        values = ws.get_all_values()
        h_idx, cols, played_header = self._played_layout(values)
        if h_idx < 0:
            # Neues/leeres Blatt: Kopfzeile aus Standard + Zusatzspalten der Daten.
            pos = self._position_col(header)
            extra = [str(h) for i, h in enumerate(header) if i >= 2 and i != pos and str(h).strip()]
            played_header = PLAYED_HEADER + extra
            ws.update(range_name="A1", values=[played_header])
            values = [played_header]
            h_idx, cols, played_header = self._played_layout(values)
        data = self._data_by_kind(header, row)
        existing = [r for r in values[h_idx + 1:] if len(r) > cols["game"] and str(r[cols["game"]]).strip()]
        out = [""] * max(len(played_header), max(cols.values()) + 1)
        fill = {"date": time.strftime("%d.%m.%Y"), "game": row[1], "votes": row[0], "rank": rank,
                "number": len(existing) + 1}
        for kind in ("platform", "duration", "difficulty", "notes", "followups", "guide"):
            if kind in data:
                fill[kind] = data[kind]
        if data.get("cover"):
            url = str(data["cover"]).replace('"', "%22")
            fill["cover"] = f'=IMAGE("{url}")'
        for kind, col in cols.items():
            if kind in fill:
                out[col] = fill[kind]
        # Gleich benannte Zusatzspalten (z. B. "System" -> "System") direkt übernehmen.
        by_name = {str(h).strip().casefold(): i for i, h in enumerate(header) if i >= 2}
        for j, h in enumerate(played_header):
            i = by_name.get(str(h).strip().casefold())
            if i is not None and not out[j] and i < len(row):
                out[j] = row[i]
        # Nächste Zeile nach dem letzten Eintrag (nicht append: Titelzeilen/Formate).
        last = h_idx
        for i, r in enumerate(values):
            if i > h_idx and len(r) > cols["game"] and str(r[cols["game"]]).strip():
                last = i
        target = last + 2  # 1-basiert, Zeile darunter
        if target > ws.row_count:
            ws.add_rows(target - ws.row_count + 20)
        ws.update(range_name=f"A{target}", values=[out], value_input_option="USER_ENTERED")
        return ws.title

    async def append_played(self, header: list, row: list, rank: int) -> str:
        """Nur den Eintrag in der Hall of Fame schreiben (Tally-Liste als Quelle)."""
        async with self._lock:
            title = await asyncio.to_thread(self._append_played_row, header, row, rank)
        if row[1] not in self.played_names:
            self.played_names.append(row[1])
        return title

    def _take_played_row(self, game: str) -> dict:
        """Löscht den letzten Eintrag von ``game`` aus dem Blatt für gespielte
        Spiele und liefert seine Werte je Bedeutung (votes, platform, cover, ...).
        Läuft im Thread. Wirft ``ValueError``, wenn es ihn nicht gibt."""
        ws = self._played_ws(create=False)
        if ws is None:
            raise ValueError("Es gibt noch kein Blatt für gespielte Spiele.")
        values = ws.get_all_values()
        formulas = ws.get("A1:ZZ", value_render_option="FORMULA")
        h_idx, cols, _ph = self._played_layout(values)
        if h_idx < 0:
            raise ValueError("Im Blatt für gespielte Spiele fehlt die Spalte „Spiel“.")
        g = cols["game"]
        idx = max((i for i, r in enumerate(values) if i > h_idx and len(r) > g and r[g].strip() == game),
                  default=None)
        if idx is None:
            raise ValueError(f'"{game}" steht nicht im Blatt „{ws.title}“.')
        prow, frow = values[idx], (formulas[idx] if idx < len(formulas) else [])
        out = {}
        for kind, j in cols.items():
            if j < len(prow) and str(prow[j]).strip():
                out[kind] = prow[j]
            if kind == "cover" and j < len(frow):
                m = re.search(r'IMAGE\(\s*"([^"]+)"', str(frow[j]), re.I)
                if m:
                    out["cover"] = m.group(1)
        out["votes"] = self._int(out.get("votes", 0))
        ws.delete_rows(idx + 1)
        return out

    async def take_played(self, game: str) -> dict:
        async with self._lock:
            out = await asyncio.to_thread(self._take_played_row, game)
        self.played_names = [n for n in self.played_names if n != game]
        return out

    async def mark_played(self, game: str) -> dict:
        """Nimmt ``game`` aus der Abstimmung und trägt es ins Blatt für gespielte
        Spiele ein (Datum = heute). Vorher wird gesichert. Wirft ``ValueError``,
        wenn das Spiel nicht im Hauptblatt steht."""
        def _do():
            header, rows, _clean, used_rows = self._read_table()
            idx = next((i for i, r in enumerate(rows) if r[1] == game), None)
            if idx is None:
                raise ValueError(f'"{game}" steht nicht im Sheet.')
            self._backup(header, rows, "vor-gespielt")
            rank = next(i for i, r in enumerate(self._sorted(rows), 1) if r[1] == game)
            row = rows.pop(idx)
            new_sorted = self._sorted(rows)
            archive = _load_archive()
            archive[game] = {"header": [str(h) for h in header], "row": list(row), "at": time.time()}
            _save_archive(archive)

            sheet_title = self._append_played_row(header, row, rank)
            self._write_table(header, new_sorted, clear_rows=used_rows - len(new_sorted))
            leader = new_sorted[0][1] if new_sorted else ""
            return ({"game": game, "votes": row[0], "rank": rank,
                     "new_leader": leader if rank == 1 else "", "sheet": sheet_title}, new_sorted)

        async with self._lock:
            result, new_sorted = await asyncio.to_thread(_do)
            self._after_write(new_sorted)
            if game not in self.played_names:
                self.played_names.append(game)
        log.info("Spiel gespielt: %s (Platz #%d, %d Votes) ins Blatt '%s' eingetragen.",
                 game, result["rank"], result["votes"], result["sheet"])
        return result

    @staticmethod
    def _int(v) -> int:
        try:
            return int(float(str(v).replace(".", "").replace(",", "."))) if str(v).strip() else 0
        except ValueError:
            return 0

    async def list_played(self) -> list[dict]:
        """Gespielte Spiele, zuletzt eingetragene zuerst."""
        def _do():
            ws = self._played_ws(create=False)
            if ws is None:
                return []
            values = ws.get_all_values()
            h_idx, cols, _h = self._played_layout(values)
            if h_idx < 0:
                return []
            g = cols["game"]
            out = []
            for r in values[h_idx + 1:]:
                if len(r) > g and str(r[g]).strip():
                    cell = lambda k: r[cols[k]] if k in cols and cols[k] < len(r) else ""
                    out.append({"game": r[g].strip(), "date": cell("date"),
                                "rank": cell("rank") or cell("number"), "votes": self._int(cell("votes"))})
            return out

        rows = await asyncio.to_thread(_do)
        self.played_names = [r["game"] for r in rows]
        return list(reversed(rows))

    async def restore_played(self, game: str) -> dict:
        """Holt ein gespieltes Spiel mit seinen Votes und Zusatzspalten zurück
        in die Abstimmung (letzter Eintrag dieses Namens)."""
        def _do():
            ws = self._played_ws(create=False)
            if ws is None:
                raise ValueError("Es gibt noch kein Blatt für gespielte Spiele.")
            values = ws.get_all_values()
            formulas = ws.get("A1:ZZ", value_render_option="FORMULA")
            h_idx, cols, played_header = self._played_layout(values)
            if h_idx < 0:
                raise ValueError("Im Blatt für gespielte Spiele fehlt die Spalte „Spiel“.")
            g = cols["game"]
            idx = max((i for i, r in enumerate(values) if i > h_idx and len(r) > g and r[g].strip() == game),
                      default=None)
            if idx is None:
                raise ValueError(f'"{game}" steht nicht im Blatt „{ws.title}“.')
            prow, frow = values[idx], (formulas[idx] if idx < len(formulas) else [])
            header, rows, _clean, used_rows = self._read_table()
            if any(r[1] == game for r in rows):
                raise ValueError(f'"{game}" steht schon wieder in der Abstimmung.')
            self._backup(header, rows, "vor-zurueckholen")
            width = max([2, len(header)] + [len(r) for r in rows])
            new_row = [self._int(prow[cols["votes"]]) if "votes" in cols and cols["votes"] < len(prow) else 0,
                       game] + [""] * (width - 2)
            for i, h in enumerate(header):
                if i < 2:
                    continue
                kind = self._header_kind(h)
                j = cols.get(kind) if kind else None
                if j is None:  # gleich benannte Spalte?
                    j = next((k for k, ph in enumerate(played_header)
                              if str(ph).strip().casefold() == str(h).strip().casefold()), None)
                if j is None or j >= len(prow):
                    continue
                val = prow[j]
                if kind == "cover":  # =IMAGE("url") -> url
                    m = re.search(r'IMAGE\(\s*"([^"]+)"', str(frow[j] if j < len(frow) else ""), re.I)
                    val = m.group(1) if m else val
                elif re.fullmatch(r"-?\d+", str(val).strip()):
                    val = int(str(val).strip())  # Zahlen bleiben Zahlen (z. B. Difficulty)
                new_row[i] = val
            # Gemerkte Original-Zeile: Spalten, die im Gespielt-Blatt fehlen
            # (z. B. Guide), von dort übernehmen. Votes kommen aus dem Blatt.
            archive = _load_archive()
            saved = archive.pop(game, None)
            if saved:
                old = {str(h).strip().casefold(): saved["row"][i]
                       for i, h in enumerate(saved["header"]) if i < len(saved["row"])}
                for i, h in enumerate(header):
                    key = str(h).strip().casefold()
                    if i >= 2 and new_row[i] in ("", None) and old.get(key) not in ("", None):
                        new_row[i] = old[key]
                if "votes" not in cols:
                    new_row[0] = int(saved["row"][0] or 0)
            rows.append(new_row)
            new_sorted = self._sorted(rows)
            self._write_table(header, new_sorted, clear_rows=used_rows - len(new_sorted))
            ws.delete_rows(idx + 1)
            if saved:
                _save_archive(archive)
            rank = next(i for i, r in enumerate(new_sorted, 1) if r[1] == game)
            return {"game": game, "votes": new_row[0], "rank": rank}, new_sorted

        async with self._lock:
            result, new_sorted = await asyncio.to_thread(_do)
            self._after_write(new_sorted)
            self.played_names = [n for n in self.played_names if n != game]
        log.info("Spiel zurückgeholt: %s (%d Votes, Platz #%d).", game, result["votes"], result["rank"])
        return result

    # --- Sicherungen: Liste, jetzt sichern, wiederherstellen ----------------
    @staticmethod
    def list_backups() -> list[dict]:
        """Sicherungen, neueste zuerst, mit Anzahl Spiele und Votes."""
        out = []
        try:
            files = sorted((n for n in os.listdir(backup_dir()) if BACKUP_NAME.match(n)), reverse=True)
        except OSError:
            return out
        for n in files:
            try:
                with open(os.path.join(backup_dir(), n), "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            rows = data.get("rows", [])
            out.append({"name": n, "created": data.get("created", 0), "reason": data.get("reason", ""),
                        "label": BACKUP_REASONS.get(data.get("reason", ""), data.get("reason", "")),
                        "games": len(rows), "votes": sum(int(r[0] or 0) for r in rows if r)})
        return out

    async def backup_now(self) -> str:
        def _do():
            header, rows, _clean, _used = self._read_table()
            return self._backup(header, rows, "manuell")
        async with self._lock:
            return await asyncio.to_thread(_do)

    async def restore_backup(self, name: str) -> dict:
        """Schreibt den Stand einer Sicherung zurück ins Blatt (alle Spalten).
        Der aktuelle Stand wird vorher selbst gesichert."""
        if not BACKUP_NAME.match(name or ""):
            raise ValueError("Unbekannte Sicherung.")
        path = os.path.join(backup_dir(), name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise ValueError("Sicherung nicht lesbar.") from e
        header, saved = data.get("header") or [], data.get("rows") or []
        if not saved:
            raise ValueError("Die Sicherung ist leer.")

        def _do():
            cur_header, cur_rows, _clean, used_rows = self._read_table()
            self._backup(cur_header, cur_rows, "vor-wiederherstellung")
            rows = self._sorted([[int(r[0] or 0), str(r[1])] + list(r[2:]) for r in saved])
            self._write_table(header or cur_header, rows, clear_rows=used_rows - len(rows))
            return rows

        async with self._lock:
            rows = await asyncio.to_thread(_do)
            self._after_write(rows)
        log.info("Sheet aus Sicherung %s wiederhergestellt (%d Spiele).", name, len(rows))
        return {"games": len(rows), "votes": sum(r[0] for r in rows)}

    async def test_connection(self, cfg: dict) -> dict:
        """Prüft Zugriff ohne dauerhaften State. Für den 'Verbindung testen'-Button."""
        try:
            def _do():
                client = self._client(cfg)
                sid = extract_spreadsheet_id(cfg["sheets"]["spreadsheet_id"])
                ss = client.open_by_key(sid)
                ws = ss.get_worksheet(cfg["sheets"].get("worksheet_index", 0))
                names = [str(v).strip() for v in ws.col_values(2)[1:]]
                return ss.title, ws.title, sum(1 for n in names if n)

            title, ws_title, games = await asyncio.to_thread(_do)
            return {"ok": True, "spreadsheet_title": title, "worksheet_title": ws_title, "games": games,
                    "service_account_email": service_account_email(cfg)}
        except Exception as e:
            log.debug("Verbindungstest fehlgeschlagen: %r", e)
            return {"ok": False, "error": friendly_error(e, service_account_email(cfg)),
                    "service_account_email": service_account_email(cfg)}
