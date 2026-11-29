"""Spielvorschläge für die Platin Playlist (kurz/lang): prüfen, aufnehmen, ablehnen."""
import pytest
from conftest import FakeWorksheet, run

from votebot import suggestions as sg


# --- Gleiches Spiel erkennen -------------------------------------------------------
def test_find_same_is_strict():
    games = ["God of War 3", "Demon's Souls", "Kingdom Hearts 2"]
    assert sg.find_same("demons souls (PS3)", games) == "Demon's Souls"
    assert sg.find_same("GOD OF WAR 3", games) == "God of War 3"
    assert sg.find_same("God of War", games) is None, "anderes Spiel, darf nicht als vorhanden gelten"
    assert sg.find_same("Kingdom Hearts", games) is None
    assert sg.find_same("", games) is None


# --- Bot ---------------------------------------------------------------------------
@pytest.fixture
def sbot(bot, tmp_path):
    bot.suggestions = sg.SuggestionStore(str(tmp_path / "suggestions.json"))
    bot.cfg["rewards"] += [{"reward_id": "rs", "title": "Vorschlag Platin Playlist (kurz)", "kind": "suggest_short"},
                           {"reward_id": "rl", "title": "Vorschlag Platin Playlist", "kind": "suggest_long"}]
    added = []

    async def add_games(games):
        new = [g for g in games if g["name"] not in bot.sheets.v]
        for g in new:
            bot.sheets.v[g["name"]] = 0
            added.append(g)
        return {"added": [g["name"] for g in new],
                "existing": [g["name"] for g in games if g not in new]}

    bot.sheets.add_games = add_games
    bot.sheets.added = added
    bot.sheets.played_names = ["Bloodborne"]
    return bot


def suggest(bot, text, kind="suggest_short", user="Zuschauer1", rid="r1"):
    data = {"entry": {"id": rid, "user_name": user, "user_input": text},
            "kind": kind, "reward_id": "rs" if kind == "suggest_short" else "rl", "reward_title": "Vorschlag"}
    run(bot._handle_vote(None, data))


def test_new_suggestion_waits_for_decision(sbot, fake_twitch):
    suggest(sbot, "  Astro   Bot ")
    [e] = sbot.suggestions.open()
    assert e["input"] == "Astro Bot" and e["kind"] == "suggest_short" and e["redemption_id"] == "r1"
    assert fake_twitch["calls"] == [], "Einlösung bleibt offen, bis entschieden ist"
    assert "danke für deinen Vorschlag 'Astro Bot'" in fake_twitch["chat"][-1]
    assert sbot.stats["votes_processed"] == 0


@pytest.mark.parametrize("text, expect", [
    ("bayonetta", "steht schon in der Liste (Platz #3)"),
    ("Bloodborne", "wurde schon gespielt"),
    ("1234", "Namen eines Spiels"),
])
def test_refund_cases(sbot, fake_twitch, text, expect):
    suggest(sbot, text)
    assert fake_twitch["calls"] == ["CANCELED"]
    assert expect in fake_twitch["chat"][-1] and "erstattet" in fake_twitch["chat"][-1]
    assert not sbot.suggestions.open()


def test_same_game_already_pending_is_refunded(sbot, fake_twitch):
    suggest(sbot, "Astro Bot", rid="r1")
    suggest(sbot, "astro bot", kind="suggest_long", user="Zuschauer2", rid="r2")
    assert fake_twitch["calls"] == ["CANCELED"]
    assert "wartet auf Freigabe" in fake_twitch["chat"][-1]
    assert len(sbot.suggestions.open()) == 1


def test_similar_name_is_not_refunded(sbot, fake_twitch):
    suggest(sbot, "God of War")  # "God of War 3" steht in der Liste, ist aber ein anderes Spiel
    assert fake_twitch["calls"] == [] and len(sbot.suggestions.open()) == 1


def test_approve_adds_game_and_fulfills(sbot, fake_twitch):
    suggest(sbot, "astro bot")
    sid = sbot.suggestions.open()[0]["id"]
    r = run(sbot.approve_suggestion(sid, "Astro Bot", system="PS5", duration="12h"))
    assert r["game"] == "Astro Bot" and r["fulfilled"]
    assert sbot.sheets.added == [{"name": "Astro Bot", "system": "PS5", "duration": "12h"}]
    assert fake_twitch["calls"] == ["FULFILLED"]
    assert "ist jetzt in der Platin Playlist" in fake_twitch["chat"][-1]
    e = sbot.suggestions.recent()[0]
    assert e["status"] == "approved" and e["game"] == "Astro Bot"
    with pytest.raises(ValueError, match="nicht mehr offen"):
        run(sbot.approve_suggestion(sid, "Astro Bot"))


def test_approve_existing_name_keeps_suggestion_open(sbot, fake_twitch):
    suggest(sbot, "Bayo")
    sid = sbot.suggestions.open()[0]["id"]
    with pytest.raises(ValueError, match="steht schon in der Voting-Liste"):
        run(sbot.approve_suggestion(sid, "Bayonetta"))
    assert fake_twitch["calls"] == [] and sbot.suggestions.open()


def test_reject_refunds(sbot, fake_twitch):
    suggest(sbot, "Astro Bot")
    sid = sbot.suggestions.open()[0]["id"]
    r = run(sbot.reject_suggestion(sid, note="kein Platin", announce=True))
    assert r["refunded"] and fake_twitch["calls"] == ["CANCELED"]
    assert "nicht aufgenommen (kein Platin)" in fake_twitch["chat"][-1]
    assert sbot.suggestions.recent()[0]["status"] == "rejected"


def test_store_survives_restart(tmp_path):
    path = str(tmp_path / "s.json")
    s = sg.SuggestionStore(path)
    s.add("A", "Astro Bot", "suggest_long", "rl", "r9")
    assert sg.SuggestionStore(path).open()[0]["redemption_id"] == "r9"


# --- Blatt „Vorschläge“ ----------------------------------------------------------------
class SS:
    def __init__(self):
        self.sheets = {}

    def worksheet(self, title):
        if title not in self.sheets:
            raise LookupError(title)
        return self.sheets[title]

    def add_worksheet(self, title, rows, cols):
        self.sheets[title] = FakeWorksheet([], title)
        return self.sheets[title]


def test_sheet_mirror():
    ss = SS()
    e = {"id": "x", "user": "Zuschauer1", "input": "astro bot", "kind": "suggest_short", "time": 0,
         "status": "open", "game": "", "decided_at": None, "sheet_row": None}
    row = sg.sheet_append(ss, e)
    ws = ss.sheets["Vorschläge"]
    assert row == 2 and ws.get_all_values()[0] == sg.SHEET_HEADER
    assert ws.get_all_values()[1][1:5] == ["Zuschauer1", "astro bot", "kurz", "offen"]
    e.update(sheet_row=5, status="approved", game="Astro Bot", decided_at=1)  # Zeile verrutscht -> Suche
    sg.sheet_update_status(ss, e)
    assert ws.get_all_values()[1][4] == "aufgenommen als „Astro Bot“"


# --- Dauer beim Aufnehmen ---------------------------------------------------------------
def test_duration_only_into_existing_column(sheets):
    run(sheets.add_games([{"name": "Astro Bot", "duration": "12h"}]))
    header = sheets.worksheet.get_all_values()[0]
    assert "Dauer" not in header, "keine neue Spalte anlegen"
    ws = sheets.worksheet
    ws.grid[0].append("Dauer")
    run(sheets.add_games([{"name": "Stray", "duration": "8h"}]))
    rows = ws.get_all_values()
    stray = next(r for r in rows if r[1] == "Stray")
    assert stray[rows[0].index("Dauer")] == "8h"


def test_new_suggestion_shows_alert_refund_does_not(sbot, fake_twitch):
    suggest(sbot, "Astro Bot", kind="suggest_long")
    suggest(sbot, "bayonetta", rid="r2")                    # steht schon in der Liste -> erstattet
    events = sbot.alerts.overlay()["events"]
    assert [(e["kind"], e["game"], e["list"], e["rarity"]) for e in events] == [
        ("suggest_long", "Astro Bot", "Platin Playlist", "rare")]
