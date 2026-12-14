"""Votes dürfen weder verloren gehen noch doppelt zählen (Befunde der Durchsicht)."""
import asyncio

import pytest
from conftest import run, vote_data

import votebot.bot as botmod
from votebot import gamelist as G, gamesync as S, matching
from votebot.votesource import VoteSource


# --- Doppelte Zählung nach Neustart ----------------------------------------------------
def test_vote_id_is_saved_even_if_twitch_fulfill_fails(bot, fake_twitch, monkeypatch):
    from votebot import twitch
    saved = []
    monkeypatch.setattr(botmod, "save_processed_id", saved.append)

    async def fail(*a, **k):
        return False
    monkeypatch.setattr(twitch, "update_redemption", fail)
    run(bot._handle_vote(None, vote_data("bayonetta", vid="r1")))
    assert bot.sheets.v["Bayonetta"] == 1318 and saved == ["r1"]


# --- Google-Ausfall beim Verbuchen ------------------------------------------------------
def test_failed_vote_is_refunded_and_announced(bot, fake_twitch):
    async def boom(g, w):
        raise RuntimeError("Google weg")
    bot.sheets.register_vote = boom
    run(bot._handle_vote(None, vote_data("bayonetta")))
    assert fake_twitch["calls"] == ["CANCELED"]
    assert "nicht gespeichert" in fake_twitch["chat"][0] and "erstattet" in fake_twitch["chat"][0]


def test_vote_while_list_not_ready_is_refunded(bot, fake_twitch):
    bot.sheets.ready = False
    run(bot._handle_vote(None, vote_data("bayonetta")))
    assert fake_twitch["calls"] == ["CANCELED"] and fake_twitch["chat"]


# --- Doppeltes Umbuchen -----------------------------------------------------------------
def test_double_rebook_counts_once(bot, fake_twitch):
    run(bot._handle_vote(None, vote_data("bayonetta")))
    vid = bot.recent_votes[0]["id"]
    orig = bot.sheets.register_vote

    async def slow(g, w):
        await asyncio.sleep(0.01)
        return await orig(g, w)
    bot.sheets.register_vote = slow

    async def both():
        return await asyncio.gather(bot.undo_vote(vid, "Uncharted"), bot.undo_vote(vid, "Uncharted"),
                                    return_exceptions=True)
    res = run(both())
    assert sum(isinstance(r, ValueError) for r in res) == 1
    assert bot.sheets.v["Bayonetta"] == 1308 and bot.sheets.v["Uncharted"] == 10


# --- Mehrdeutige Eingaben ---------------------------------------------------------------
def test_ambiguous_vote_asks_in_chat_and_refunds(bot, fake_twitch):
    bot.sheets.v.update({"Uncharted 2": 5, "Uncharted 4": 7})
    del bot.sheets.v["Uncharted"]
    run(bot._handle_vote(None, vote_data("uncharted")))
    assert fake_twitch["calls"] == ["CANCELED"]
    msg = fake_twitch["chat"][0]
    assert "mehrere Spiele" in msg and "Uncharted 2" in msg and "Uncharted 4" in msg
    assert bot.sheets.v["Uncharted 2"] == 5 and bot.sheets.v["Uncharted 4"] == 7
    # Eindeutig mit Zahl, und eine gelernte Schreibweise gilt immer
    run(bot._handle_vote(None, vote_data("uncharted 4")))
    assert bot.sheets.v["Uncharted 4"] == 17
    bot.cfg.setdefault("aliases", {})["uncharted"] = "Uncharted 2"
    run(bot._handle_vote(None, vote_data("uncharted")))
    assert bot.sheets.v["Uncharted 2"] == 15


@pytest.mark.parametrize("q,games,exp", [
    ("uncharted", ["Uncharted 2", "Uncharted 4"], ["Uncharted 2", "Uncharted 4"]),
    ("minecraft", ["Minecraft", "Minecraft Dungeons"], []),
    ("last of us 2", ["The Last of Us Part I", "The Last of Us Part II"], []),
    ("bloodborne", ["Bloodborne"], []),
])
def test_ambiguous(q, games, exp):
    assert matching.ambiguous(q, games, 80) == exp


def test_roman_numerals_match_digits():
    assert matching.best_match("hades 2", ["Hades", "Hades II"], 80)[0] == "Hades II"
    assert matching.best_match("final fantasy 7", ["Final Fantasy VII", "Final Fantasy X"], 80)[0] == "Final Fantasy VII"
    assert matching.best_match("ff x", ["Final Fantasy VII", "FF X"], 80)[0] == "FF X"


def test_manual_vote_count_must_be_positive():
    from votebot.web import app as appmod
    r = run(appmod.vote_manual({"game": "Bayonetta", "count": -5}))
    assert r.status_code == 400


# --- Beta: Abgleich darf Votes während des Schreibens nicht überschreiben ---------------
def _sync(tmp_path, monkeypatch, during_write=None):
    gl = G.GameList(str(tmp_path))
    gl.replace([{"id": "a", "name": "Alpha", "votes": 10, "platforms": [], "extra": {}},
                {"id": "b", "name": "Beta", "votes": 5, "platforms": [], "extra": {}}], {"kind": "text"})
    gl.data["vote_mode"] = "tally"
    rows = [["Votes", "Game"], [10, "Alpha"], [5, "Beta"]]

    class WS:
        title = "Daten"
    monkeypatch.setattr(S, "read_sheet", lambda cfg, url, name: (WS(), [list(r) for r in rows],
                                                                 [list(r) for r in rows]))
    writes = []

    def write(ws, hr, out_rows, fcols, old_count, width):
        writes.append([list(r) for r in out_rows])
        if during_write and len(writes) == 1:
            during_write(gl)
        rows[1:] = [list(r[:2]) for r in out_rows]
    monkeypatch.setattr(S, "write_sheet", write)
    sync = S.GameSync({}, gl, None)
    sync.set_output({"url": "x", "spreadsheet_id": "x", "sheet": "Daten", "header_row": 0,
                     "mapping": ["votes", "name"], "last_sync": 1})
    return gl, sync, writes, rows


def test_sync_keeps_vote_that_arrives_during_write(tmp_path, monkeypatch):
    gl, sync, writes, rows = _sync(tmp_path, monkeypatch, during_write=lambda gl: gl.vote("Beta", 100))
    asyncio.run(sync.run())
    assert {g["name"]: g["votes"] for g in gl.games} == {"Alpha": 10, "Beta": 105}
    assert len(writes) == 2 and rows[1] == [105, "Beta"]          # zweiter Durchlauf schreibt den neuen Stand


def test_sync_keeps_game_played_during_write(tmp_path, monkeypatch):
    hook = {}
    gl, sync, writes, rows = _sync(tmp_path, monkeypatch, during_write=lambda gl: hook.get("f", lambda g: 0)(gl))
    asyncio.run(sync.run())                       # erster Abgleich ohne Störung
    writes.clear()
    hook["f"] = lambda gl: gl.take_played("Alpha")
    asyncio.run(sync.run())
    assert [g["name"] for g in gl.games] == ["Beta"] and [r[1] for r in rows[1:]] == ["Beta"]


def test_rename_in_sheet_does_not_double_votes(tmp_path, monkeypatch):
    gl, sync, writes, rows = _sync(tmp_path, monkeypatch)
    asyncio.run(sync.run())                       # merkt, was im Sheet steht
    rows[1] = [10, "Alpha Remastered"]
    asyncio.run(sync.run())
    assert {g["name"]: g["votes"] for g in gl.games} == {"Alpha Remastered": 10, "Beta": 5}
    assert sorted(r[1] for r in rows[1:]) == ["Alpha Remastered", "Beta"]


# --- Beta: Sheet-Modus, gespielt -> nicht wieder einfügen --------------------------------
class GS:
    ready = True
    played_names = []

    async def mark_played(self, game):
        return {"game": game}

    async def restore_played(self, game):
        return {"game": game}


def test_sheet_mode_played_also_leaves_tally_list(tmp_path):
    gl = G.GameList(str(tmp_path))
    gl.replace([{"id": "a", "name": "Alpha", "votes": 10, "platforms": [], "extra": {}}], {"kind": "text"})
    vs = VoteSource(GS(), gl)
    run(vs.mark_played("Alpha"))
    assert gl.games == [] and gl.played[0]["name"] == "Alpha"
    run(vs.restore_played("Alpha"))
    assert [g["name"] for g in gl.games] == ["Alpha"]


# --- Beta: Umschalten wartet auf laufende Votes und umgekehrt ----------------------------
def test_mode_switch_refuses_when_vote_sheet_unreachable(tmp_path, monkeypatch):
    from votebot.web import app as appmod
    st = appmod.state
    gl = G.GameList(str(tmp_path))
    gl.replace([{"id": "a", "name": "Alpha", "votes": 10, "platforms": [], "extra": {}}], {"kind": "text"})

    class Broken(GS):
        ready = False

        async def connect(self, cfg):
            raise RuntimeError("offline")
    vs = VoteSource(Broken(), gl)
    monkeypatch.setattr(st.bot, "sheets", vs)
    monkeypatch.setattr(st, "gamelist", gl)
    monkeypatch.setattr(st.gamesync, "gl", gl)
    monkeypatch.setitem(st.cfg, "sheets", {"spreadsheet_id": "abc"})
    r = run(appmod.gamelist_mode({"mode": "tally", "dry": True}))
    assert r.status_code == 400 and vs.mode == "sheet"
    r = run(appmod.gamelist_mode({"mode": "tally"}))
    assert r.status_code == 400 and vs.mode == "sheet"


def test_votes_wait_for_mode_switch(tmp_path):
    gl = G.GameList(str(tmp_path))
    gl.replace([{"id": "a", "name": "Alpha", "votes": 10, "platforms": [], "extra": {}}], {"kind": "text"})

    class Sheet(GS):
        def __init__(self):
            self.v = []

        async def register_vote(self, g, w):
            self.v.append(w)
            return {"new_votes": 0}
    gs = Sheet()
    vs = VoteSource(gs, gl)

    async def scenario():
        async with vs.switch_lock:
            task = asyncio.create_task(vs.register_vote("Alpha", 5))
            await asyncio.sleep(0.01)
            assert not task.done()                # wartet aufs Umschalten
            gl.data["vote_mode"] = "tally"
        return await task
    res = run(scenario())
    assert res["new_votes"] == 15 and gs.v == []  # nach dem Umschalten in Tallys Liste gezählt
