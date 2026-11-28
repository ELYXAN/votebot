"""Letzte Votes umbuchen/zurücknehmen und Session-Verlauf."""
import json

import pytest
from conftest import run, vote_data

from votebot import history as H


def test_rebook_and_undo(bot):
    run(bot._handle_vote(None, vote_data("god of war", user="Anna", weight=10)))
    run(bot._handle_vote(None, vote_data("gta", user="Ben", weight=5, title="Normal Vote")))
    anna = next(v for v in bot.recent_votes if v["user"] == "Anna")
    r = run(bot.undo_vote(anna["id"], "Bayonetta"))
    assert r["moved_to"] == "Bayonetta"
    assert bot.sheets.v["God of War 3"] == 1281 and bot.sheets.v["Bayonetta"] == 1318
    assert bot.stats["votes_by_game"] == {"GTA : San Andreas": 5, "Bayonetta": 10}
    with pytest.raises(ValueError):
        run(bot.undo_vote(anna["id"]))
    ben = next(v for v in bot.recent_votes if v["user"] == "Ben")
    run(bot.undo_vote(ben["id"]))
    assert bot.sheets.v["GTA : San Andreas"] == 1944 and bot.stats["votes_processed"] == 1
    with pytest.raises(ValueError):
        run(bot.undo_vote(bot.recent_votes[0]["id"], "Gibt es nicht"))


def test_history_records_and_splits(bot):
    run(bot._handle_vote(None, vote_data("god of war", user="Anna", weight=10)))
    saved = json.load(open(bot.history.path))["sessions"]
    assert saved[0]["votes"] == 1 and saved[0]["points"] == 10
    bot.history._current()["last_vote_at"] -= H.SESSION_GAP + 10
    run(bot._handle_vote(None, vote_data("bayonetta", user="Cleo", weight=7)))
    s = bot.history.summaries()
    assert len(s) == 2 and s[0]["live"] and not s[1]["live"] and s[1]["ended_at"]
    assert list(bot.stats["voters"]) == ["Cleo"], "neue Session beginnt neu"
    bot.reset_session_stats()
    assert not any(x["live"] for x in bot.history.summaries())


def test_history_closes_open_sessions_on_load(bot):
    run(bot._handle_vote(None, vote_data("god of war")))
    reloaded = H.SessionHistory(bot.history.path)
    assert all(x.get("ended_at") for x in reloaded.sessions) and reloaded.current_id is None


def test_fully_undone_session_is_dropped(bot):
    run(bot._handle_vote(None, vote_data("god of war")))
    run(bot.undo_vote(bot.recent_votes[0]["id"]))
    assert bot.history.sessions == []
