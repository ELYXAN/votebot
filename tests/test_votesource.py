"""Beta, Stufe 3: Votes wahlweise im Google Sheet oder in Tallys eigener Liste."""
import pytest
from conftest import run

from votebot import gamelist as G
from votebot.votesource import VoteSource


class FakeGS:
    """Was VoteSource vom Google Sheet braucht."""

    def __init__(self, ready=True, standings=()):
        self.ready = ready
        self.games_list = ["Sheet-Spiel"]
        self.details = {"Sheet-Spiel": {"System": "PS4"}}
        self.issues = ["x"]
        self.played_names = ["Alt gespielt"]
        self.last_cache_update = 1.0
        self.cache_validity = 300
        self.calls = []
        self.standings = [dict(s) for s in standings]
        self.spreadsheet = "SS"

    async def connect(self, cfg):
        self.calls.append("connect")
        if cfg.get("fail"):
            raise RuntimeError("Google weg")

    async def register_vote(self, match, weight):
        self.calls.append(("vote", match, weight))
        return {"new_votes": 1}

    async def get_standings(self, fresh=False):
        return [dict(s) for s in self.standings]

    async def append_played(self, header, row, rank):
        self.calls.append(("hof", header, row, rank))
        return "Hall of Fame"

    async def take_played(self, game):
        self.calls.append(("take", game))
        if game == "Nur im Sheet gespielt":
            return {"votes": 7, "platform": "PS4/5", "cover": "https://img/x.png"}
        raise ValueError("nicht da")

    async def add_games(self, games):
        self.calls.append(("add", [g["name"] for g in games]))
        return {"added": [g["name"] for g in games], "existing": []}

    async def update_games_cache(self):
        self.calls.append("cache")

    async def backup_now(self):
        self.calls.append("backup")
        return "sheet-x.json"


def make(tmp_path, mode="tally", ready=True):
    gl = G.GameList(str(tmp_path))
    gl.replace(G.normalize([["Game", "Votes", "System"], ["Bloodborne", 10, "PS4/5"], ["Astro Bot", 3, ""]],
                           0, ["name", "votes", "platform"])["games"], {"kind": "text"})
    gl.data["vote_mode"] = mode
    gs = FakeGS(ready=ready)
    vs = VoteSource(gs, gl)
    changes = []
    vs.on_change = lambda: changes.append(1)
    return vs, gs, gl, changes


def test_sheet_mode_passes_everything_through(tmp_path):
    vs, gs, gl, changes = make(tmp_path, mode="sheet")
    assert vs.games_list == ["Sheet-Spiel"] and vs.details == {"Sheet-Spiel": {"System": "PS4"}}
    assert run(vs.register_vote("Sheet-Spiel", 2)) == {"new_votes": 1}
    assert vs.spreadsheet == "SS" and vs.cache_validity == 300 and vs.issues == ["x"]
    vs.cache_validity = 5                       # Setzen geht ans Sheet
    assert gs.cache_validity == 5
    assert not changes


def test_tally_mode_counts_votes_in_list(tmp_path):
    vs, gs, gl, changes = make(tmp_path)
    assert vs.ready and sorted(vs.games_list) == ["Astro Bot", "Bloodborne"]
    res = run(vs.register_vote("Astro Bot", 9))
    assert res == {"new_votes": 12, "added": 9, "rank": 1, "old_rank": 2}
    assert run(vs.register_vote("Astro Bot", -50))["new_votes"] == 0           # nie unter 0
    assert run(vs.register_vote("Gibt es nicht", 1)) is None
    assert [s["name"] for s in run(vs.get_standings())] == ["Bloodborne", "Astro Bot"]
    assert vs.details["Bloodborne"] == {"Plattform": "PS4/PS5"}
    assert vs.issues == [] and len(changes) == 2
    assert not [c for c in gs.calls if isinstance(c, tuple) and c[0] == "vote"]  # Sheet bleibt unberührt


def test_tally_mode_connect_tolerates_google_errors(tmp_path):
    vs, gs, gl, _ = make(tmp_path)
    run(vs.connect({"sheets": {"spreadsheet_id": "x"}, "fail": True}))      # kein Fehler
    run(vs.connect({}))                                                     # ohne Sheet: gar nicht verbinden
    assert gs.calls == ["connect"]
    vs2, gs2, _gl, _ = make(tmp_path / "b", mode="sheet")
    with pytest.raises(RuntimeError):
        run(vs2.connect({"fail": True}))


def test_tally_mode_add_games(tmp_path):
    vs, gs, gl, changes = make(tmp_path)
    res = run(vs.add_games([{"name": "Neu", "system": "PS5", "notes": "kurz"}, {"name": "bloodborne"}]))
    assert res == {"added": ["Neu"], "existing": ["Bloodborne"]}
    neu = next(g for g in gl.games if g["name"] == "Neu")
    assert neu["platforms"] == ["PS5"] and neu["notes"] == "kurz" and neu["votes"] == 0 and changes


def test_tally_mode_played_and_restore(tmp_path):
    vs, gs, gl, changes = make(tmp_path)
    res = run(vs.mark_played("Bloodborne"))
    assert res == {"game": "Bloodborne", "votes": 10, "rank": 1, "new_leader": "Astro Bot", "sheet": "Hall of Fame"}
    hof = next(c for c in gs.calls if isinstance(c, tuple) and c[0] == "hof")
    assert hof[2][:3] == [10, "Bloodborne", "PS4/PS5"] and hof[3] == 1
    assert "Bloodborne" not in vs.games_list and "Bloodborne" in vs.played_names
    back = run(vs.restore_played("Bloodborne"))
    assert back == {"game": "Bloodborne", "votes": 10, "rank": 1}
    assert next(g for g in gl.games if g["name"] == "Bloodborne")["platforms"] == ["PS4", "PS5"]
    # Vor dem Tally-Modus gespielt: Werte aus der Hall of Fame
    back = run(vs.restore_played("Nur im Sheet gespielt"))
    g = next(g for g in gl.games if g["name"] == "Nur im Sheet gespielt")
    assert back["votes"] == 7 and g["platforms"] == ["PS4", "PS5"] and g["cover"] == "https://img/x.png"
    with pytest.raises(ValueError, match="schon wieder"):
        run(vs.restore_played("Astro Bot"))
    with pytest.raises(ValueError):
        run(vs.restore_played("Unbekannt"))


def test_mark_played_without_sheet_still_works(tmp_path):
    vs, gs, gl, _ = make(tmp_path, ready=False)
    assert run(vs.mark_played("Astro Bot"))["sheet"] == ""
    assert not any(isinstance(c, tuple) and c[0] == "hof" for c in gs.calls)


# --- Umschalten über die API ---------------------------------------------------------------
@pytest.fixture
def app_state(tmp_path, monkeypatch):
    from votebot.web import app as appmod
    st = appmod.state
    gl = G.GameList(str(tmp_path))
    gl.replace(G.normalize([["Game", "Votes"], ["Bloodborne", 10], ["Astro Bot", 3], ["Nur Tally", 2]], 0,
                           ["name", "votes"])["games"], {"kind": "text"})
    gs = FakeGS(standings=[{"rank": 1, "votes": 15, "name": "Bloodborne"}, {"rank": 2, "votes": 3, "name": "Astro Bot"},
                           {"rank": 3, "votes": 4, "name": "Nur Sheet"}])
    vs = VoteSource(gs, gl)
    monkeypatch.setattr(st.bot, "sheets", vs)
    monkeypatch.setattr(st, "gamelist", gl)
    monkeypatch.setattr(st.gamesync, "gl", gl)
    monkeypatch.setitem(st.cfg, "sheets", {"spreadsheet_id": "abc"})
    return appmod, gl, gs, vs


def test_switch_to_tally_takes_newer_sheet_votes(app_state):
    appmod, gl, gs, vs = app_state
    dry = run(appmod.gamelist_mode({"mode": "tally", "dry": True}))
    assert dry["diff"]["differ"][0]["name"] == "Bloodborne" and dry["diff"]["only_sheet"] == ["Nur Sheet"]
    assert vs.mode == "sheet"
    run(appmod.gamelist_mode({"mode": "tally"}))
    assert vs.mode == "tally" and "backup" in gs.calls
    votes = {g["name"]: g["votes"] for g in gl.games}
    assert votes == {"Bloodborne": 15, "Astro Bot": 3, "Nur Tally": 2, "Nur Sheet": 4}


def test_switch_back_writes_tally_votes_into_vote_sheet(app_state):
    appmod, gl, gs, vs = app_state
    gl.data["vote_mode"] = "tally"
    run(appmod.gamelist_mode({"mode": "sheet"}))
    assert vs.mode == "sheet"
    assert ("add", ["Nur Tally"]) in gs.calls
    assert ("vote", "Bloodborne", -5) in gs.calls and ("vote", "Nur Tally", 2) in gs.calls


def test_switch_to_tally_needs_games(app_state):
    appmod, gl, gs, vs = app_state
    gl.data["games"] = []
    r = run(appmod.gamelist_mode({"mode": "tally"}))
    assert r.status_code == 400 and vs.mode == "sheet"
