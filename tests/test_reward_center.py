"""Kurze Einrichtung und Belohnungs-Zentrale: nur der Twitch-Login ist Pflicht,
bestehende (fremde) Belohnungen zählt Tally mit, ohne sie löschen zu müssen."""
import pytest
from conftest import run, vote_data

from votebot import config as cfg_mod, twitch
from votebot.web import app as appmod


# --- Einrichtung ----------------------------------------------------------------------
def test_setup_needs_only_twitch_login():
    cfg = {"twitch": {"client_id": "a", "client_secret": "b"}, "broadcaster": {"access_token": "t", "user_id": "1"}}
    assert cfg_mod.is_setup_complete(cfg)                      # ohne Sheet und ohne Belohnung
    cfg["broadcaster"]["access_token"] = ""
    assert not cfg_mod.is_setup_complete(cfg)


def test_start_without_vote_list_is_allowed(bot, monkeypatch, fake_twitch):
    monkeypatch.setattr(cfg_mod, "is_setup_complete", lambda c: True)
    monkeypatch.setattr(cfg_mod, "is_sheets_verified", lambda c: False)
    assert bot.start_blocker() is None and bot.vote_list_missing()
    bot.sheets.ready = False
    run(bot._handle_vote(None, vote_data("bayonetta")))
    assert fake_twitch["calls"] == ["CANCELED"]                # Punkte zurück
    assert "noch nicht eingerichtet" in fake_twitch["chat"][-1]
    monkeypatch.setattr(cfg_mod, "is_setup_complete", lambda c: False)
    assert "Twitch" in bot.start_blocker()


def test_api_start_reports_blocker(monkeypatch):
    monkeypatch.setattr(appmod.state.bot, "start_blocker", lambda: "Noch keine Vote-Liste verbunden.")
    r = run(appmod.bot_start())
    assert r.status_code == 400 and b"Vote-Liste" in r.body


# --- Fremde Belohnungen nur mitzählen ---------------------------------------------------
@pytest.fixture
def foreign_bot(bot):
    bot.cfg["rewards"] = [{"reward_id": "rv", "title": "Vote", "kind": "vote", "weight": 3, "foreign": True}]
    return bot


def test_foreign_reward_counts_without_touching_redemption(foreign_bot, fake_twitch):
    run(foreign_bot._handle_vote(None, vote_data("bayonetta", weight=3)))
    assert foreign_bot.sheets.v["Bayonetta"] == 1311
    assert fake_twitch["calls"] == []                         # nichts abgehakt (Twitch würde ablehnen)


def test_foreign_reward_unmatched_is_not_refunded(foreign_bot, fake_twitch):
    run(foreign_bot._handle_vote(None, vote_data("zelda breath", weight=3)))
    assert fake_twitch["calls"] == [] and len(foreign_bot.unmatched) == 1
    assert "der Streamer schaut sich das an" in fake_twitch["chat"][-1]


def test_listener_polls_only_own_rewards(foreign_bot):
    foreign_bot.cfg["rewards"].append({"reward_id": "own", "title": "Super", "kind": "vote", "weight": 1})
    assert [r["reward_id"] for r in foreign_bot._vote_rewards()] == ["rv", "own"]   # Push: beide
    assert foreign_bot._is_foreign("rv") and not foreign_bot._is_foreign("own")


# --- Schnittstelle ------------------------------------------------------------------------
TWITCH_REWARDS = [
    {"id": "own", "title": "Super Vote", "cost": 500, "is_enabled": True, "is_user_input_required": True},
    {"id": "hand", "title": "Normaler Vote", "cost": 100, "is_enabled": True, "is_user_input_required": True},
    {"id": "hydrate", "title": "Hydrate", "cost": 50, "is_enabled": False, "is_user_input_required": False},
]


@pytest.fixture
def api(monkeypatch):
    cfg = appmod.state.cfg
    monkeypatch.setitem(cfg, "rewards", [{"reward_id": "own", "title": "Super Vote", "kind": "vote", "weight": 10},
                                         {"reward_id": "gone", "title": "Alt", "kind": "vote", "weight": 1}])
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    patched = []

    async def get(session, cfg, only_manageable=True):
        return [r for r in TWITCH_REWARDS if r["id"] == "own"] if only_manageable else TWITCH_REWARDS

    async def update(session, cfg, rid, fields):
        if rid != "own":
            raise twitch.TwitchError("Diese Belohnung wurde nicht von Tally angelegt")
        patched.append(fields)
        return {**TWITCH_REWARDS[0], **fields}

    monkeypatch.setattr(twitch, "get_custom_rewards", get)
    monkeypatch.setattr(twitch, "update_reward", update)
    return cfg, patched


def test_all_lists_every_reward_with_origin(api):
    d = run(appmod.rewards_all())
    rows = {r["id"]: r for r in d["rewards"]}
    assert rows["own"]["manageable"] and rows["own"]["linked"]["weight"] == 10
    assert not rows["hand"]["manageable"] and rows["hand"]["linked"] is None
    assert [m["reward_id"] for m in d["missing"]] == ["gone"]
    assert [r["id"] for r in d["rewards"]][0] == "own"          # verknüpfte zuerst


def test_link_foreign_reward_marks_it(api):
    cfg, _ = api
    r = run(appmod.rewards_link({"reward_id": "hand", "kind": "vote", "weight": 2}))
    assert r["ok"] and r["reward"]["foreign"] and r["reward"]["title"] == "Normaler Vote"
    assert any(x["reward_id"] == "hand" and x["foreign"] for x in cfg["rewards"])
    assert run(appmod.rewards_link({"reward_id": "nope"})).status_code == 404


def test_edit_changes_twitch_and_tally(api):
    cfg, patched = api
    r = run(appmod.rewards_edit("own", {"cost": 750, "enabled": False, "weight": 25, "limit": {"stream": 3, "user": 0}}))
    assert r["ok"]
    assert patched[-1]["cost"] == 750 and patched[-1]["is_enabled"] is False and patched[-1]["max_per_stream"] == 3
    entry = next(x for x in cfg["rewards"] if x["reward_id"] == "own")
    assert entry["weight"] == 25 and entry["kind"] == "vote"
    assert run(appmod.rewards_edit("own", {"cost": 0})).status_code == 400
    assert run(appmod.rewards_edit("own", {"title": "  "})).status_code == 400


def test_edit_foreign_only_changes_tally_side(api):
    cfg, patched = api
    run(appmod.rewards_link({"reward_id": "hand", "kind": "vote", "weight": 2}))
    assert run(appmod.rewards_edit("hand", {"weight": 5}))["ok"] and patched == []
    assert next(x for x in cfg["rewards"] if x["reward_id"] == "hand")["weight"] == 5
    assert run(appmod.rewards_edit("hand", {"cost": 10})).status_code == 400   # Twitch lehnt ab
