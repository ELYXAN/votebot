"""Trophy Hour: Warteschlange für den Podcast des Streamers.

Zuschauer buchen eine Folge über eine Kanalpunkte-Belohnung (Eingabe: ihre
PSN-ID). Jede Buchung ist eine Zeile im Blatt „Trophy Hour Liste“:

    Einlöser | PSN ID | Folgennummer | Datum der Folge | zuletzt besprochenes Game

Zeilen ohne Datum bilden die Warteschlange (in der Reihenfolge des Blatts).
Ist eine Folge aufgenommen, trägt der Streamer im Dashboard Datum und die
besprochenen Spiele ein. Die Folgennummer zählt die Buchungen je Zuschauer
(1 = seine erste Folge).

Die Spalten werden an ihren Überschriften erkannt, die Reihenfolge ist egal.
Mehrere besprochene Spiele stehen in einer Zelle, getrennt mit Komma
(ältere Einträge mit " / " werden ebenfalls erkannt).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import re
import time

from . import matching
from .logging_setup import get_logger

log = get_logger("votebot.trophyhour")

SHEET_TITLES = ("Trophy Hour Liste", "Trophy Hour")
NEW_HEADER = ["Einlöser", "PSN ID", "Folgennummer", "Datum der Folge", "zuletzt besprochenes Game"]
# Reihenfolge zählt: "Datum der Folge" enthält auch "Folge".
HEADER_KEYS = (
    ("date", ("datum", "date", "aufgenommen")),
    ("psn", ("psn",)),
    ("games", ("game", "games", "spiel", "spiele", "besprochen")),
    ("number", ("folgennummer", "folge", "nr", "nummer")),
    ("user", ("einlöser", "einloeser", "twitch", "user", "zuschauer", "name")),
)
# Komma (nicht zwischen Ziffern: "Warhammer 40,000"), Semikolon, Zeilenumbruch;
# " / " nur mit Leerzeichen, damit "Fate/Stay Night" ganz bleibt.
GAME_SEP = re.compile(r"\s*(?:,(?!\d)|;|\n)\s*|\s+/\s+")
GAME_JOIN = ", "
PSN_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{2,15}$")
# Plattform-Zusätze, die beim Vergleich von Spielnamen nicht zählen.
_PLATFORM_WORDS = {"ps1", "ps2", "ps3", "ps4", "ps5", "psp", "vita", "psvita", "remastered"}
CACHE_TTL = 10.0
DATE_PATTERN = "dd.mm.yyyy"
_SHEETS_EPOCH = dt.date(1899, 12, 30)


# --- reine Hilfsfunktionen (ohne Sheet, gut testbar) -------------------------
def header_kind(text) -> str | None:
    norm = " ".join(re.sub(r"[^\wäöü]+", " ", str(text).lower()).split())
    words = norm.split()
    for kind, keys in HEADER_KEYS:
        if any(k in words or (len(k) > 4 and k in norm) for k in keys):
            return kind
    return None


def layout(values: list[list]) -> tuple[int, dict[str, int]]:
    """(Index der Kopfzeile, {Kategorie: Spalte}). Kopfzeile = erste der
    ersten fünf Zeilen mit Einlöser- und Datumsspalte; sonst (-1, {})."""
    for i, row in enumerate(values[:5]):
        cols: dict[str, int] = {}
        for j, h in enumerate(row):
            k = header_kind(h)
            if k and k not in cols:
                cols[k] = j
        if "user" in cols and "date" in cols:
            return i, cols
    return -1, {}


def parse_date(value) -> str | None:
    """Datum als ISO-Text (JJJJ-MM-TT) aus Sheets-Seriennummer oder Text."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (_SHEETS_EPOCH + dt.timedelta(days=int(value))).isoformat()
    text = str(value).strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d.%m.%y", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text or None  # unbekanntes Format: trotzdem als "erledigt" werten


def split_games(text) -> list[str]:
    parts = GAME_SEP.split(str(text or "").strip())
    return [p.strip().rstrip("?").strip() for p in parts if p.strip().rstrip("?").strip()]


def game_key(name: str) -> str:
    """Vergleichsschlüssel: Kleinschreibung, ohne Satzzeichen und Plattform."""
    words = [w for w in matching.normalize(name).split() if w not in _PLATFORM_WORDS]
    return " ".join(words)


def _int(value) -> int:
    try:
        return int(float(str(value).replace(",", ".")))
    except (TypeError, ValueError):
        return 0


def parse_entries(values: list[list]) -> tuple[int, dict[str, int], list[dict]]:
    """Alle Buchungen des Blatts. ``row`` ist die Zeilennummer im Sheet (ab 1)."""
    h_idx, cols = layout(values)
    if h_idx < 0:
        return h_idx, cols, []
    cell = lambda r, k: r[cols[k]] if k in cols and cols[k] < len(r) else ""
    out = []
    for i, r in enumerate(values[h_idx + 1:], start=h_idx + 2):
        user = str(cell(r, "user")).strip()
        psn = str(cell(r, "psn")).strip()
        if not user and not psn:
            continue
        raw_games = str(cell(r, "games")).strip()
        out.append({
            "row": i, "user": user, "psn": psn, "number": _int(cell(r, "number")),
            "date": parse_date(cell(r, "date")), "games": split_games(raw_games),
        })
    return h_idx, cols, out


def same_person(entry: dict, user: str = "", psn: str = "") -> bool:
    u, p = user.strip().lower(), psn.strip().lower()
    return bool((u and entry["user"].lower() == u) or (p and entry["psn"].lower() == p))


def next_number(entries: list[dict], user: str, psn: str) -> int:
    """Die wievielte Folge dieser Zuschauer bucht (bisheriges Maximum + 1)."""
    mine = [e["number"] or 1 for e in entries if same_person(e, user, psn)]
    return max(mine, default=0) + 1


def queue_of(entries: list[dict]) -> list[dict]:
    return [e for e in entries if not e["date"]]


def episodes_of(entries: list[dict]) -> list[dict]:
    """Aufgenommene Folgen, neueste zuerst (bei gleichem Datum die untere Zeile)."""
    done = [e for e in entries if e["date"]]
    return sorted(done, key=lambda e: (e["date"], e["row"]), reverse=True)


def discussed_games(entries: list[dict]) -> list[dict]:
    """Besprochene Spiele mit ihren Folgen, zuletzt besprochene zuerst."""
    games: dict[str, dict] = {}
    for e in episodes_of(entries):
        for g in e["games"]:
            key = game_key(g)
            if not key:
                continue
            item = games.setdefault(key, {"name": g, "key": key, "episodes": []})
            item["episodes"].append({"user": e["user"], "psn": e["psn"], "date": e["date"], "row": e["row"]})
    out = list(games.values())
    for item in out:
        item["count"] = len(item["episodes"])
        item["last"] = item["episodes"][0]["date"]
    out.sort(key=lambda g: g["last"] or "", reverse=True)
    return out


def check_games(entries: list[dict], names: list[str]) -> list[dict]:
    """Prüft geplante Spiele: schon besprochen (gleicher Name, Plattform egal)
    oder nur ähnlich (z. B. anderer Teil derselben Reihe)."""
    discussed = discussed_games(entries)
    by_key = {g["key"]: g for g in discussed}
    all_names = [g["name"] for g in discussed]
    result = []
    for name in names:
        key = game_key(name)
        hit = by_key.get(key)
        similar = [] if hit else [
            {"name": n, "last": by_key[game_key(n)]["last"]}
            for n in matching.suggestions(name, all_names, limit=3, min_score=70)
        ]
        result.append({"name": name, "discussed": hit, "similar": similar})
    return result


def valid_psn(text: str) -> str | None:
    """PSN-ID aus der Eingabe, sonst ``None``. Ein führendes @ wird entfernt."""
    t = (text or "").strip().lstrip("@").strip()
    return t if PSN_ID.match(t) else None


# --- Zugriff aufs Sheet ------------------------------------------------------
class TrophyHour:
    """Liest und schreibt das Blatt „Trophy Hour Liste“ über die bestehende
    Sheets-Verbindung (``sheets.spreadsheet``)."""

    def __init__(self, sheets) -> None:
        self.sheets = sheets
        self.version = 0          # zählt hoch bei jeder Änderung (Dashboard lädt neu)
        self._cache: tuple[float, list[list]] | None = None
        self._lock = asyncio.Lock()

    # Blatt finden -------------------------------------------------------------
    def _ws(self):
        ss = self.sheets.spreadsheet
        if ss is None:
            raise RuntimeError("Google Sheet ist nicht verbunden.")
        sheets = ss.worksheets()
        for t in SHEET_TITLES:
            for ws in sheets:
                if ws.title.strip().lower() == t.lower():
                    return ws
        for ws in sheets:
            if "trophy hour" in ws.title.lower():
                return ws
        return None

    def _read(self, ws) -> list[list]:
        return ws.get_all_values(value_render_option="UNFORMATTED_VALUE")

    def _changed(self) -> None:
        self._cache = None
        self.version += 1

    async def _values(self, fresh: bool = False) -> tuple[object, list[list]] | tuple[None, None]:
        def _do():
            ws = self._ws()
            return (ws, self._read(ws)) if ws is not None else (None, None)
        if not fresh and self._cache and time.time() - self._cache[0] < CACHE_TTL:
            return self._cache[1]
        res = await asyncio.to_thread(_do)
        self._cache = (time.time(), res)
        return res

    # Lesen ----------------------------------------------------------------------
    async def overview(self, fresh: bool = False) -> dict:
        ws, values = await self._values(fresh)
        if ws is None:
            return {"available": False, "sheet": SHEET_TITLES[0]}
        h_idx, cols, entries = parse_entries(values)
        if h_idx < 0:
            return {"available": False, "sheet": ws.title,
                    "error": "Überschriften „Einlöser“ und „Datum der Folge“ nicht gefunden."}
        queue = queue_of(entries)
        for pos, e in enumerate(queue, 1):
            e["position"] = pos
        episodes = episodes_of(entries)
        return {
            "available": True, "sheet": ws.title, "version": self.version,
            "queue": queue, "episodes": episodes[:8], "episode_count": len(episodes),
            "last_date": episodes[0]["date"] if episodes else None,
            "games": discussed_games(entries),
        }

    async def entries(self, fresh: bool = False) -> list[dict]:
        ws, values = await self._values(fresh)
        return parse_entries(values)[2] if ws is not None else []

    async def position_of(self, user: str, login: str = "") -> dict:
        """Warteschlangenplätze eines Zuschauers (für ``!th``)."""
        ov = await self.overview()
        if not ov.get("available"):
            return {"available": False}
        names = {n.lower() for n in (user, login) if n}
        mine = [e["position"] for e in ov["queue"] if e["user"].lower() in names]
        return {"available": True, "positions": mine, "queue": len(ov["queue"]), "last_date": ov["last_date"]}

    # Schreiben ------------------------------------------------------------------
    async def create_sheet(self) -> dict:
        """Legt das Blatt „Trophy Hour Liste“ mit Kopfzeile an, falls es noch fehlt.
        Ein vorhandenes Blatt bleibt unangetastet."""
        async with self._lock:
            def _do():
                ws = self._ws()
                if ws is not None:
                    return {"created": False, "sheet": ws.title}
                ws = self.sheets.spreadsheet.add_worksheet(title=SHEET_TITLES[0], rows=200, cols=len(NEW_HEADER))
                ws.update(values=[NEW_HEADER], range_name="A1", raw=True)
                try:
                    ws.format("A1:E1", {"textFormat": {"bold": True}})
                    ws.freeze(rows=1)
                except Exception:  # noqa: BLE001 – nur Optik, das Blatt ist trotzdem nutzbar
                    pass
                return {"created": True, "sheet": ws.title}
            result = await asyncio.to_thread(_do)
            self._changed()
        if result["created"]:
            log.info("Blatt „%s“ für die Trophy Hour angelegt.", result["sheet"])
        return result

    async def book(self, user: str, psn: str) -> dict:
        """Trägt eine Buchung am Ende der Liste ein. Gibt Folgennummer und
        Warteschlangenplatz zurück. Wirft ``LookupError`` ohne Blatt."""
        async with self._lock:
            def _do():
                ws = self._ws()
                if ws is None:
                    raise LookupError(f"Kein Blatt „{SHEET_TITLES[0]}“ in der Mappe.")
                values = self._read(ws)
                h_idx, cols, entries = parse_entries(values)
                if h_idx < 0:
                    raise LookupError("Im Blatt fehlen die Überschriften „Einlöser“ und „Datum der Folge“.")
                number = next_number(entries, user, psn)
                row = len(values) + 1
                if row > ws.row_count:
                    ws.add_rows(50)
                data = [{"range": _a1(row, cols["user"]), "values": [[user]]}]
                if "psn" in cols:
                    data.append({"range": _a1(row, cols["psn"]), "values": [[psn]]})
                if "number" in cols:
                    data.append({"range": _a1(row, cols["number"]), "values": [[number]]})
                ws.batch_update(data, raw=True)
                position = len(queue_of(entries)) + 1
                return {"row": row, "number": number, "position": position}

            result = await asyncio.to_thread(_do)
            self._changed()
        log.info("Trophy Hour gebucht: %s (PSN %s), %d. Folge, Platz %d.",
                 user, psn or "-", result["number"], result["position"])
        return result

    def _verify(self, values, row: int, user: str, psn: str, want_open: bool | None):
        """Prüft, dass in ``row`` noch die erwartete Buchung steht (das Blatt
        kann sich seit dem Laden geändert haben)."""
        h_idx, cols, entries = parse_entries(values)
        e = next((x for x in entries if x["row"] == row), None)
        if e is None or e["user"] != user or e["psn"] != psn:
            raise ValueError("Die Liste hat sich inzwischen geändert. Bitte neu laden und noch einmal versuchen.")
        if want_open is True and e["date"]:
            raise ValueError(f"Die Folge mit {user} ist schon als abgedreht eingetragen.")
        if want_open is False and not e["date"]:
            raise ValueError(f"Die Folge mit {user} steht noch in der Warteschlange.")
        return cols, e

    async def complete(self, row: int, user: str, psn: str, date: str, games: list[str]) -> dict:
        """Markiert eine Buchung als abgedreht: Datum und besprochene Spiele."""
        try:
            day = dt.date.fromisoformat(date)
        except (TypeError, ValueError) as e:
            raise ValueError("Datum fehlt oder ist ungültig.") from e
        games = [g.strip() for g in games if g and g.strip()]
        async with self._lock:
            def _do():
                ws = self._ws()
                values = self._read(ws)
                cols, _e = self._verify(values, row, user, psn, want_open=True)
                data = [{"range": _a1(row, cols["date"]), "values": [[day.isoformat()]]}]
                if "games" in cols:
                    data.append({"range": _a1(row, cols["games"]), "values": [[GAME_JOIN.join(games)]]})
                # USER_ENTERED, damit das Datum ein echtes Datum wird; dazu das
                # Format der übrigen Zeilen (neue Zeilen haben noch keins).
                ws.batch_update(data, raw=False)
                ws.format(_a1(row, cols["date"]), {"numberFormat": {"type": "DATE", "pattern": DATE_PATTERN}})
            await asyncio.to_thread(_do)
            self._changed()
        log.info("Trophy Hour abgedreht: %s am %s%s.", user, day.strftime("%d.%m.%Y"),
                 f" ({GAME_JOIN.join(games)})" if games else "")
        return {"row": row, "date": day.isoformat(), "games": games}

    async def reopen(self, row: int, user: str, psn: str) -> dict:
        """Nimmt „abgedreht“ zurück: Datum und Spiele leeren."""
        async with self._lock:
            def _do():
                ws = self._ws()
                values = self._read(ws)
                cols, e = self._verify(values, row, user, psn, want_open=False)
                data = [{"range": _a1(row, cols["date"]), "values": [[""]]}]
                if "games" in cols:
                    data.append({"range": _a1(row, cols["games"]), "values": [[""]]})
                ws.batch_update(data, raw=True)
                return e
            e = await asyncio.to_thread(_do)
            self._changed()
        log.info("Trophy Hour mit %s zurück in die Warteschlange (war %s: %s).",
                 user, e["date"], GAME_JOIN.join(e["games"]) or "-")
        return {"row": row}

    async def remove(self, row: int, user: str, psn: str) -> dict:
        """Löscht eine offene Buchung (z. B. doppelt eingetragen)."""
        async with self._lock:
            def _do():
                ws = self._ws()
                values = self._read(ws)
                self._verify(values, row, user, psn, want_open=True)
                ws.delete_rows(row)
            await asyncio.to_thread(_do)
            self._changed()
        log.info("Trophy-Hour-Buchung gelöscht: Zeile %d, %s (PSN %s).", row, user, psn or "-")
        return {"row": row}


def _a1(row: int, col: int) -> str:
    """A1-Adresse für Zeile (ab 1) und Spaltenindex (ab 0)."""
    name, n = "", col + 1
    while n:
        n, rem = divmod(n - 1, 26)
        name = chr(65 + rem) + name
    return f"{name}{row}"
