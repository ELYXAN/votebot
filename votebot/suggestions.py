"""Spielvorschläge für die Platin Playlist (Kanalpunkte-Belohnungen).

Zwei Belohnungsarten: ``suggest_short`` („Vorschlag Platin Playlist (kurz)“)
und ``suggest_long`` („Vorschlag Platin Playlist“). Der Zuschauer gibt einen
Spielnamen ein. Ablauf:

- Steht das Spiel schon in der Voting-Liste oder wurde es schon gespielt (gleicher
  Name, Plattform-Zusätze und Satzzeichen egal), wird die Einlösung storniert.
- Sonst landet der Vorschlag in der Prüfliste im Dashboard. Die Einlösung bleibt
  bei Twitch offen, damit beim Ablehnen die Punkte erstattet werden können.
- **Aufnehmen** trägt das Spiel mit 0 Votes in die Voting-Liste ein und schließt
  die Einlösung ab, **Ablehnen** storniert sie (Punkte zurück).

Gespeichert wird in ``suggestions.json`` im Datenordner. Zur Übersicht schreibt
Tally jeden Vorschlag zusätzlich ins Blatt „Vorschläge“ (legt es bei Bedarf an).
"""
from __future__ import annotations

import json
import os
import time
import uuid

from . import config as cfg_mod
from .logging_setup import get_logger
from .trophyhour import game_key

log = get_logger("votebot.suggestions")

KINDS = {"suggest_short": "kurz", "suggest_long": "lang"}
SHEET_TITLE = "Vorschläge"
SHEET_HEADER = ["Eingereicht", "Zuschauer", "Spiel", "Art", "Status", "Entschieden"]
STATUS_TEXT = {"open": "offen", "approved": "aufgenommen", "rejected": "abgelehnt"}
MAX_DONE = 200      # entschiedene Vorschläge, die aufgehoben werden
MAX_NAME = 150


def suggestions_path() -> str:
    return os.path.join(cfg_mod.DATA_DIR, "suggestions.json")


def find_same(name: str, names: list[str]) -> str | None:
    """Gleiches Spiel in ``names`` (exakt nach ``game_key``), sonst ``None``."""
    key = game_key(name)
    if not key:
        return None
    return next((n for n in names if game_key(n) == key), None)


class SuggestionStore:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or suggestions_path()
        self.entries: list[dict] = self._load()
        self.version = 0

    def _load(self) -> list[dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return list(json.load(f).get("entries", []))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            log.error("Vorschläge konnten nicht gelesen werden: %s", e)
            return []

    def _save(self) -> None:
        done = [e for e in self.entries if e["status"] != "open"]
        if len(done) > MAX_DONE:
            drop = {e["id"] for e in sorted(done, key=lambda e: e.get("decided_at") or 0)[:len(done) - MAX_DONE]}
            self.entries = [e for e in self.entries if e["id"] not in drop]
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"entries": self.entries}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        self.version += 1

    # Lesen ----------------------------------------------------------------------
    def open(self) -> list[dict]:
        return [e for e in self.entries if e["status"] == "open"]

    def recent(self, limit: int = 8) -> list[dict]:
        done = [e for e in self.entries if e["status"] != "open"]
        return sorted(done, key=lambda e: e.get("decided_at") or 0, reverse=True)[:limit]

    def get(self, sid: str) -> dict | None:
        return next((e for e in self.entries if e["id"] == sid), None)

    def open_same(self, name: str) -> dict | None:
        key = game_key(name)
        return next((e for e in self.open() if game_key(e["input"]) == key), None) if key else None

    # Ändern ---------------------------------------------------------------------
    def add(self, user: str, name: str, kind: str, reward_id: str = "", redemption_id: str = "") -> dict:
        entry = {"id": uuid.uuid4().hex[:12], "user": user, "input": name, "kind": kind,
                 "reward_id": reward_id, "redemption_id": redemption_id, "time": time.time(),
                 "status": "open", "game": "", "decided_at": None, "sheet_row": None, "note": ""}
        self.entries.append(entry)
        self._save()
        return entry

    def decide(self, sid: str, status: str, game: str = "", note: str = "") -> dict:
        e = self.get(sid)
        if e is None:
            raise ValueError("Vorschlag nicht gefunden.")
        if e["status"] != "open":
            raise ValueError(f"Über „{e['input']}“ wurde schon entschieden.")
        e.update(status=status, game=game, note=note, decided_at=time.time())
        self._save()
        return e

    def set_row(self, sid: str, row: int | None) -> None:
        e = self.get(sid)
        if e is not None:
            e["sheet_row"] = row
            self._save()


# --- Blatt „Vorschläge“ (Übersicht für den Streamer) ---------------------------------
def _fmt_time(ts) -> str:
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts)) if ts else ""


def sheet_append(spreadsheet, entry: dict) -> int | None:
    """Hängt einen Vorschlag an das Blatt an (legt es bei Bedarf an). Zeilennummer."""
    try:
        ws = spreadsheet.worksheet(SHEET_TITLE)
    except Exception:  # noqa: BLE001  (gspread.WorksheetNotFound)
        ws = spreadsheet.add_worksheet(title=SHEET_TITLE, rows=200, cols=len(SHEET_HEADER))
        ws.update(range_name="A1", values=[SHEET_HEADER])
    values = ws.get_all_values()
    if not values:
        ws.update(range_name="A1", values=[SHEET_HEADER])
        values = [SHEET_HEADER]
    row = len(values) + 1
    if row > ws.row_count:
        ws.add_rows(50)
    ws.update(range_name=f"A{row}", values=[[
        _fmt_time(entry["time"]), entry["user"], entry["input"], KINDS.get(entry["kind"], ""),
        STATUS_TEXT["open"], ""]])
    return row


def sheet_update_status(spreadsheet, entry: dict) -> None:
    """Trägt die Entscheidung in die Zeile des Vorschlags ein. Steht dort inzwischen
    etwas anderes, wird die Zeile über Zuschauer + Spiel + „offen“ gesucht."""
    ws = spreadsheet.worksheet(SHEET_TITLE)
    values = ws.get_all_values()
    row = entry.get("sheet_row")

    def matches(r: list) -> bool:
        return len(r) >= 5 and r[1] == entry["user"] and r[2] == entry["input"] and r[4] == STATUS_TEXT["open"]

    if not row or row > len(values) or not matches(values[row - 1]):
        row = next((i for i, r in enumerate(values, 1) if matches(r)), None)
    if row is None:
        log.warning("Vorschlag „%s“ steht nicht (mehr) im Blatt „%s“.", entry["input"], SHEET_TITLE)
        return
    status = STATUS_TEXT[entry["status"]]
    if entry["status"] == "approved" and entry.get("game") and entry["game"] != entry["input"]:
        status += f" als „{entry['game']}“"
    ws.update(range_name=f"E{row}", values=[[status, _fmt_time(entry["decided_at"])]])
