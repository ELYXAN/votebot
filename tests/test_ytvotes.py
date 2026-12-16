"""YouTube-Votes: Vote-Befehle mit Limits und Tally-Punkte über Aktivitätszeit."""
import asyncio
import time

import pytest
from conftest import run

from votebot import youtube, ytvotes


# --- Einstellungen ------------------------------------------------------------------
def test_defaults_and_validation():
    cfg = {}
    s = ytvotes.settings(cfg)
    assert not s["enabled"] and s["per_tick"] == 10 and s["tick_minutes"] == 5 and s["active_minutes"] == 10
    assert [c["command"] for c in s["commands"]] == ["!vote", "!supervote"]
    ytvotes.apply_settings(cfg, {"enabled": True, "commands": [
        {"command": "Wunsch", "votes": 2, "per_stream": 3, "cooldown": 5, "cost": 0}]})
    assert cfg["yt_votes"]["commands"][0]["command"] == "!wunsch"
    for bad in ({"command": "!a b"}, {"command": "!top"}, {"command": "!punkte"}):
        with pytest.raises(ValueError):
            ytvotes.apply_settings(cfg, {"commands": [bad]}, reserved={"!top"})
    with pytest.raises(ValueError, match="doppelt"):
        ytvotes.apply_settings(cfg, {"commands": [{"command": "!v"*1 + "x"}, {"command": "!vx"}]})
    with pytest.raises(ValueError):
        ytvotes.apply_settings(cfg, {"tick_minutes": 0})


# --- Punkte -------------------------------------------------------------------------
def test_points_for_activity_only():
    cfg = {"yt_votes": {"enabled": True}}
    y = ytvotes.YouTubeVotes("/dev/null/x.json")
    y.save = lambda: None
    t0 = 1_000_000.0
    assert y.tick(cfg, t0) == 0                       # erste Runde beginnt jetzt
    y.seen("UC1", "Anna", t0 + 60)
    y.seen("UC2", "Ben", t0 - 3600)                  # lange nichts geschrieben
    assert y.tick(cfg, t0 + 120) == 0                 # noch keine 5 Minuten um
    assert y.tick(cfg, t0 + 300) == 1
    assert y.balance("UC1") == 10 and y.balance("UC2") == 0
    # Anna schreibt nichts mehr: nach 10 Minuten ist Schluss
    assert y.tick(cfg, t0 + 600) == 1 and y.balance("UC1") == 20
    assert y.tick(cfg, t0 + 900) == 0 and y.balance("UC1") == 20
    assert [r["name"] for r in y.leaderboard()] == ["Anna", "Ben"]


# --- Limits -------------------------------------------------------------------------
def make(tmp_path):
    cfg = {"yt_votes": {"enabled": True}}
    return cfg, ytvotes.YouTubeVotes(str(tmp_path / "p.json"))


def test_per_stream_limit_resets_with_new_stream(tmp_path):
    cfg, y = make(tmp_path)
    cmd = y.command(cfg, "!vote")
    assert y.reserve(cfg, cmd, "UC1", "Anna", "chatA")[0]
    ok, why = y.reserve(cfg, cmd, "UC1", "Anna", "chatA")
    assert not ok and "einmal pro Stream" in why
    assert y.reserve(cfg, cmd, "UC2", "Ben", "chatA")[0]        # andere Person
    assert y.reserve(cfg, cmd, "UC1", "Anna", "chatB")[0]       # neuer Stream


def test_cost_cooldown_and_release(tmp_path):
    cfg, y = make(tmp_path)
    ytvotes.apply_settings(cfg, {"commands": [
        {"id": "s", "command": "!supervote", "votes": 5, "per_stream": 0, "cooldown": 10, "cost": 500}]})
    cmd = y.command(cfg, "!supervote")
    y.seen("UC1", "Anna")
    ok, why = y.reserve(cfg, cmd, "UC1", "Anna", "k", now=1000)
    assert not ok and "kostet 500 Punkte, du hast 0" in why
    y.users["UC1"]["points"] = 1200
    assert y.reserve(cfg, cmd, "UC1", "Anna", "k", now=1000)[0] and y.balance("UC1") == 700
    ok, why = y.reserve(cfg, cmd, "UC1", "Anna", "k", now=1000 + 120)
    assert not ok and "in 8 Min." in why
    y.release("s", 500, "UC1", "k", 1000)                         # Spiel nicht gefunden
    assert y.balance("UC1") == 1200 and y.stream["usage"]["UC1"]["s"] == []
    again = ytvotes.YouTubeVotes(str(tmp_path / "p.json"))         # gespeichert
    assert again.balance("UC1") == 1200


def test_disabled_commands_not_found():
    cfg = {"yt_votes": {"enabled": False}}
    y = ytvotes.YouTubeVotes("/dev/null/x")
    assert y.command(cfg, "!vote") is None
    cfg["yt_votes"]["enabled"] = True
    assert y.command(cfg, "!supervote") is None                    # standardmäßig aus
    assert y.command(cfg, "!VOTE")["id"] == "vote"


# --- Bot ------------------------------------------------------------------------------
def item(text, name="Anna", cid="UC1", owner=False, mid=None):
    return {"id": mid or str(time.time()), "snippet": {"type": "textMessageEvent", "displayMessage": text},
            "authorDetails": {"displayName": name, "channelId": cid, "isChatOwner": owner}}


@pytest.fixture
def ybot(bot, tmp_path, monkeypatch):
    bot.ytvotes = ytvotes.YouTubeVotes(str(tmp_path / "p.json"))
    bot.cfg["yt_votes"] = {"enabled": True}
    bot.cfg["youtube"] = {"client_id": "x", "client_secret": "y", "refresh_token": "r", "commands": True}
    bot.running = True
    bot.chat_hub = type("Hub", (), {"yt_chat_id": "chat1"})()
    sent = []

    async def send(session, cfg, chat_id, text):
        sent.append(text)
        return True

    monkeypatch.setattr(youtube, "send_chat_message", send)
    youtube.SENT.clear()
    bot.sent = sent
    return bot


def say(bot, it):
    async def go():
        bot.on_youtube_chat(it)
        await asyncio.gather(*bot._chat_tasks)
    run(go())


def test_vote_counts_once_per_stream(ybot):
    say(ybot, item("!vote bayonetta"))
    assert ybot.sheets.v["Bayonetta"] == 1309
    v = ybot.recent_votes[0]
    assert v["kind"] == "youtube" and v["reward"] == "YouTube !vote" and v["user"] == "Anna"
    say(ybot, item("!vote uncharted"))
    assert ybot.sheets.v["Uncharted"] == 0
    assert "einmal pro Stream" in ybot.sent[-1] and ybot.sent[-1].startswith("@Anna ")
    say(ybot, item("!vote uncharted"))                       # Fehler nur einmal pro Minute beantworten
    assert len(ybot.sent) == 1


def test_vote_unmatched_gives_try_back(ybot):
    say(ybot, item("!vote zelda breath"))
    assert "nicht in der Liste" in ybot.sent[-1] and len(ybot.unmatched) == 1
    ybot.ytvotes._last_error_reply.clear()
    say(ybot, item("!vote god of war"))                      # Einsatz kam zurück
    assert ybot.sheets.v["God of War 3"] == 1282


def test_vote_event_boost_and_confirm(ybot):
    ybot.event = {"multiplier": 2, "started_at": 0, "ends_at": 9e12}
    ybot.cfg["yt_votes"]["confirm"] = True
    say(ybot, item("!vote bayonetta"))
    assert ybot.sheets.v["Bayonetta"] == 1310 and "✅ +2 für 'Bayonetta'" in ybot.sent[-1]


def test_undo_refunds_usage_and_points(ybot):
    ytvotes.apply_settings(ybot.cfg, {"commands": [
        {"id": "s", "command": "!supervote", "votes": 5, "per_stream": 1, "cooldown": 0, "cost": 100}]})
    ybot.ytvotes.seen("UC1", "Anna")
    ybot.ytvotes.users["UC1"]["points"] = 150
    say(ybot, item("!supervote bayonetta"))
    assert ybot.sheets.v["Bayonetta"] == 1313 and ybot.ytvotes.balance("UC1") == 50
    run(ybot.undo_vote(ybot.recent_votes[0]["id"]))
    assert ybot.sheets.v["Bayonetta"] == 1308 and ybot.ytvotes.balance("UC1") == 150
    say(ybot, item("!supervote uncharted"))                  # Einsatz wieder frei
    assert ybot.sheets.v["Uncharted"] == 5


def test_points_command_and_presence(ybot):
    say(ybot, item("hallo", name="Ben", cid="UC2"))
    say(ybot, item("hi", name="Streamer", cid="UCme", owner=True))
    assert "UC2" in ybot.ytvotes.users and "UCme" not in ybot.ytvotes.users
    ybot.ytvotes.users["UC2"]["points"] = 40
    say(ybot, item("!punkte", name="Ben", cid="UC2"))
    assert ybot.sent[-1] == "@Ben du hast 40 Punkte. Wer im Chat aktiv ist, sammelt automatisch."


def test_votes_work_without_youtube_login(ybot):
    """Nur mitlesen (API-Schlüssel): Votes zählen trotzdem, nur Antworten gehen nicht."""
    ybot.cfg["youtube"]["refresh_token"] = ""
    say(ybot, item("!vote bayonetta"))
    assert ybot.sheets.v["Bayonetta"] == 1309 and ybot.sent == []


def test_nothing_when_disabled_or_stopped(ybot):
    ybot.cfg["yt_votes"]["enabled"] = False
    say(ybot, item("!vote bayonetta", mid="a"))
    ybot.cfg["yt_votes"]["enabled"] = True
    ybot.running = False
    say(ybot, item("!vote bayonetta", mid="b"))
    assert ybot.sheets.v["Bayonetta"] == 1308


def test_help_lists_youtube_commands(ybot):
    say(ybot, item("!befehle"))
    assert "!vote" in ybot.sent[-1] and "!punkte" in ybot.sent[-1]


def test_points_loop_ticks_only_when_live(ybot, monkeypatch):
    ybot.ytvotes.seen("UC1", "Anna")
    ybot.ytvotes.last_tick = time.time() - 3600
    calls = []

    async def fake_sleep(s):
        calls.append(s)
        ybot.running = False

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    run(ybot._yt_points_loop())
    assert ybot.ytvotes.balance("UC1") == 10
    ybot.running = True
    ybot.chat_hub.yt_chat_id = ""
    run(ybot._yt_points_loop())
    assert ybot.ytvotes.last_tick == 0.0
