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


def test_session_timeline_counts_votes_per_slot_and_undo(bot):
    from conftest import run, vote_data
    import votebot.bot as botmod
    run(bot._handle_vote(None, vote_data("Bayonetta", weight=10)))
    run(bot._handle_vote(None, vote_data("Bayonetta", weight=25)))
    tl = bot.stats["timeline"]
    assert sum(v[0] for v in tl.values()) == 35 and sum(v[1] for v in tl.values()) == 2
    assert all(int(k) % botmod.TIMELINE_STEP == 0 for k in tl)
    run(bot.undo_vote(bot.recent_votes[0]["id"]))
    tl = bot.stats["timeline"]
    assert sum(v[0] for v in tl.values()) == 10 and sum(v[1] for v in tl.values()) == 1
    assert bot.history.sessions[-1]["timeline"] == {k: list(v) for k, v in tl.items()}
    assert bot.status()["session_started"] == bot.history.sessions[-1]["started_at"]


def test_dashboard_timeline_compares_with_previous_sessions(bot, monkeypatch):
    from conftest import run
    from votebot.web import app as appmod
    h = bot.history
    for day, pts in ((3, 100), (2, 300)):
        t0 = 1_700_000_000 + day * 86400
        h.record({"votes_processed": 2, "votes_by_game": {"A": pts}, "voters": {},
                  "timeline": {str(t0): [pts // 2, 1], str(t0 + 600): [pts // 2, 1]}}, now=t0)
        h.end()
    monkeypatch.setattr(appmod.state, "bot", bot)
    d = run(appmod.dashboard_timeline())
    assert d["live"] is False and d["session"]["points"] == 300
    assert d["session"]["slots"] == [[0, 150, 1], [2, 150, 1]]
    assert d["compare"]["sessions"] == 1 and d["compare"]["slots"] == [[0, 50.0], [1, 0.0], [2, 50.0]]


def _restart(bot, tmp_history_path):
    """Tally beenden und neu starten: neuer Bot-Stand, Verlauf neu geladen."""
    bot.history.end(final=False)
    bot.history = H.SessionHistory(tmp_history_path)
    for k in ("votes_by_game", "votes_by_reward", "voters", "timeline"):
        bot.stats[k] = {}
    bot.stats["votes_processed"] = 0


def test_restart_resumes_running_session(bot):
    run(bot._handle_vote(None, vote_data("god of war", user="Anna", weight=10)))
    run(bot._handle_vote(None, vote_data("bayonetta", user="Ben", weight=5)))
    before = {k: json.loads(json.dumps(bot.stats[k])) for k in ("votes_by_game", "voters", "timeline")}
    sid = bot.history.current_id
    _restart(bot, bot.history.path)
    assert bot.resume_session()
    assert bot.history.current_id == sid and bot.stats["votes_processed"] == 2
    assert {k: bot.stats[k] for k in before} == before
    run(bot._handle_vote(None, vote_data("god of war", user="Anna", weight=10)))
    assert len(bot.history.sessions) == 1, "kein zweiter Eintrag nach dem Neustart"
    assert bot.history.sessions[0]["votes"] == 3 and bot.stats["voters"]["Anna"]["count"] == 2


def test_restart_after_reset_or_long_pause_starts_new_session(bot):
    run(bot._handle_vote(None, vote_data("god of war")))
    bot.reset_session_stats()
    _restart(bot, bot.history.path)
    assert not bot.resume_session(), "per Reset geschlossen"
    run(bot._handle_vote(None, vote_data("god of war")))
    bot.history._current()["last_vote_at"] -= H.SESSION_GAP + 10
    _restart(bot, bot.history.path)
    assert not bot.resume_session(), "zu lange her"
    assert sum("resume_voters" in s for s in bot.history.sessions) <= 1


def test_session_ends_with_stream_and_new_stream_starts_new_session(bot):
    run(bot._handle_vote(None, vote_data("god of war")))
    first = bot.history.current_id
    bot.stream_started(bot.history._current()["last_vote_at"] - 600)
    assert bot.history.current_id == first, "Vote gehört zu diesem Stream"
    bot.stream_ended()
    assert bot.history.current_id is None and bot.stats["votes_processed"] == 0
    run(bot._handle_vote(None, vote_data("god of war")))
    assert bot.history.current_id != first


def test_stream_start_closes_session_from_earlier_stream(bot):
    """Tally lief beim letzten Streamende nicht: der nächste Streamstart trennt."""
    run(bot._handle_vote(None, vote_data("god of war")))
    sid = bot.history.current_id
    bot.stream_started(bot.history._current()["last_vote_at"] + 3600)
    assert bot.history.current_id is None
    assert bot.history.get(sid)["ended_at"]


def test_streamwatch_reports_stream_start_with_twitch_time():
    from votebot import streamwatch

    class T:
        title = None
        def presence_soon(self): pass
    w = streamwatch.StreamWatcher({"stream_auto": {}}, bot=None, tracker=T())
    got = []
    w.on_stream_start = got.append
    run(w.observe(True, now=1000, started_at=400))
    run(w.observe(True, now=1060, started_at=400))
    assert got == [400]
    assert streamwatch._parse_ts("1970-01-01T00:10:00Z") == 600
