"""Gemeinsame Test-Hilfen für Tally.

Die Tests sprechen nie mit dem echten Google Sheet, Twitch oder GitHub:
- ``FakeWorksheet`` bildet die benutzten gspread-Aufrufe im Speicher nach,
- ``FakeSheets`` ersetzt die Sheets-Anbindung des Bots,
- ``fake_twitch`` fängt alle Twitch-Aufrufe ab und zeichnet sie auf.
Vor dem ersten Import von ``votebot`` zeigt TALLY_DATA_DIR auf einen leeren
Ordner, damit keine echte config.json gelesen oder geschrieben wird.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["TALLY_DATA_DIR"] = tempfile.mkdtemp(prefix="tally-test-")
os.environ["VOTEBOT_NO_BROWSER"] = "1"

from votebot import config as cfg_mod  # noqa: E402

assert cfg_mod.DATA_DIR == os.environ["TALLY_DATA_DIR"], "Tests dürfen nie den echten Datenordner nutzen"


def run(coro):
    return asyncio.run(coro)


class FakeWorksheet:
    """Ein Tabellenblatt im Speicher (nur was sheets.py benutzt)."""

    def __init__(self, grid, title="Tabellenblatt1"):
        self.grid = [list(r) for r in grid]
        self.title = title
        self.writes: list[str] = []

    def _trim(self):
        rows = [list(r) for r in self.grid]
        for r in rows:
            while r and r[-1] == "":
                r.pop()
        while rows and not rows[-1]:
            rows.pop()
        return rows

    def get(self, rng, value_render_option=None):
        rows = self._trim()
        if rng == "B2:B":
            return [[str(r[1])] if len(r) > 1 and r[1] != "" else [] for r in rows[1:]]
        if rng == "A1:B1":
            return [rows[0][:2]] if rows else [[]]
        if rng == "A2:B":
            return [r[:2] for r in rows[1:]]
        return rows

    def get_all_values(self):
        return [[str(c) for c in r] for r in self._trim()]

    @property
    def row_count(self):
        return max(len(self.grid), 1000)

    def add_rows(self, n):
        pass

    def update(self, range_name, values, value_input_option=None):
        """Schreibt ab der Startzelle von ``range_name`` (z. B. "A5" oder "A1:F9")."""
        import gspread
        self.writes.append(range_name)
        r0, c0 = gspread.utils.a1_to_rowcol(range_name.split(":")[0])
        for i, row in enumerate(values):
            while len(self.grid) <= r0 - 1 + i:
                self.grid.append([])
            g = self.grid[r0 - 1 + i]
            while len(g) < c0 - 1 + len(row):
                g.append("")
            g[c0 - 1: c0 - 1 + len(row)] = row

    def update_cell(self, r, c, v):
        self.writes.append(f"cell{r},{c}")
        self.grid[r - 1][c - 1] = v

    def append_rows(self, rows, **k):
        self.writes.append("append")
        trimmed = self._trim()
        self.grid = trimmed + [list(r) for r in rows]

    def append_row(self, row, **k):
        self.append_rows([row])

    def delete_rows(self, index):
        self.writes.append(f"delete{index}")
        del self.grid[index - 1]


class FakeSpreadsheet:
    """Mappe mit mehreren Blättern (für "Gespielt")."""

    def __init__(self, main: FakeWorksheet):
        self.sheets = [main]

    def worksheets(self):
        return list(self.sheets)

    def worksheet(self, title):
        for ws in self.sheets:
            if ws.title == title:
                return ws
        import gspread
        raise gspread.WorksheetNotFound(title)

    def add_worksheet(self, title, rows=100, cols=10):
        ws = FakeWorksheet([], title=title)
        self.sheets.append(ws)
        return ws


HEADER = ["Votes", "Game", "System", "Besonderheiten", "Gameplay", "Positon"]


def sample_grid():
    return [HEADER,
            [2053, "Assassin´s Creed 2", "PS3", "-", "", 1],
            [1944, "GTA : San Andreas", "PS2", "", "", 2],
            [1308, "Bayonetta", "PS4", "Doppelplatin möglich", "x", 3],
            [1281, "God of War 3", "PS3", "Platin", "", 4],
            [0, "Uncharted", "PS4", "", "", 5]]


@pytest.fixture
def sheets():
    """Echte GoogleSheets-Logik auf einem Blatt im Speicher."""
    from votebot.sheets import GoogleSheets
    s = GoogleSheets()
    s.worksheet = FakeWorksheet(sample_grid())
    s.spreadsheet = FakeSpreadsheet(s.worksheet)
    return s


class FakeSheets:
    """Ersatz für die Sheets-Anbindung im Bot: Votes je Spiel im Speicher."""

    ready = True
    last_cache_update = 1e12
    cache_validity = 300

    def __init__(self, votes=None):
        self.v = dict(votes or {"Assassin´s Creed 2": 2053, "GTA : San Andreas": 1944,
                                "Bayonetta": 1308, "God of War 3": 1281, "Uncharted": 0})
        self.details = {}
        self.played_list = []

    @property
    def games_list(self):
        return list(self.v)

    async def update_games_cache(self):
        pass

    def _rank(self, g):
        return sorted(self.v, key=lambda k: (-self.v[k], k)).index(g) + 1

    async def register_vote(self, g, w):
        if g not in self.v:
            return None
        old_rank, cur = self._rank(g), self.v[g]
        self.v[g] = max(0, cur + w)
        return {"new_votes": self.v[g], "added": self.v[g] - cur, "rank": self._rank(g), "old_rank": old_rank}

    async def get_standings(self, fresh=False):
        order = sorted(self.v, key=lambda k: (-self.v[k], k))
        return [{"rank": i + 1, "name": n, "votes": self.v[n]} for i, n in enumerate(order)]


@pytest.fixture
def fake_twitch(monkeypatch):
    """Fängt Twitch-Aufrufe ab. ``calls`` sammelt Status-Updates, ``chat`` Nachrichten."""
    from votebot import twitch
    import votebot.bot as botmod

    rec = {"calls": [], "chat": []}

    async def update(session, cfg, rid, vid, status, _retry=True):
        rec["calls"].append(status)
        return True

    async def valid(*a, **k):
        return True

    async def chat(session, cfg, m, _retry=True, reply_to=None):
        rec["chat"].append(m)
        return True

    monkeypatch.setattr(twitch, "update_redemption", update)
    monkeypatch.setattr(twitch, "ensure_valid_token", valid)
    monkeypatch.setattr(twitch, "send_chat_message", chat)
    monkeypatch.setattr(botmod, "save_processed_id", lambda v: None)
    return rec


@pytest.fixture
def bot(tmp_path, monkeypatch, fake_twitch):
    """Ein VoteBot mit FakeSheets und eigenem Datenordner für Verlauf/Listen."""
    import votebot.bot as botmod
    from votebot.history import SessionHistory
    from votebot.unmatched import UnmatchedStore

    cfg = cfg_mod.load_config()
    cfg["rewards"] = [{"reward_id": "rv", "title": "Super Vote", "kind": "vote", "weight": 10}]
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    b = botmod.VoteBot(cfg)
    b.sheets = FakeSheets()
    b.unmatched = UnmatchedStore(str(tmp_path / "unmatched.json"), str(tmp_path / "none.csv"))
    b.history = SessionHistory(str(tmp_path / "sessions.json"))
    return b


def vote_data(text, user="Zuschauer", weight=10, kind="vote", title="Super Vote", vid=None):
    import uuid
    return {"entry": {"id": vid or uuid.uuid4().hex, "user_name": user, "user_input": text},
            "kind": kind, "weight": weight, "reward_id": None if kind == "manual" else "rv",
            "reward_title": title}
