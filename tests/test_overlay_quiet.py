"""Stumm-Knopf: alle OBS-Einblendungen stumm oder pausiert, Einstellungen bleiben."""
import pytest
from conftest import run

from votebot import config as cfg_mod
from votebot.web import app as appmod


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    monkeypatch.setitem(appmod.state.cfg, "overlay_quiet", "off")
    return appmod.state.cfg


def test_normal_leaves_settings(quiet):
    d = run(appmod.overlay_votes_data())
    assert "quiet" not in d and d["settings"] is appmod.state.bot.alerts.settings


def test_mute_only_takes_sound(quiet):
    assert run(appmod.overlay_quiet_set({"mode": "mute"}))["ok"]
    v = run(appmod.overlay_votes_data())
    assert v["quiet"] == "mute" and v["settings"]["sound"] is False and v["settings"].get("enabled", True) is not False
    t = run(appmod.overlay_data())
    assert t["settings"]["platinum_sound"] is False and t["settings"].get("platinum_fx", True) is not False
    assert appmod.state.bot.alerts.settings.get("sound", True) is True       # eigene Einstellung unverändert


def test_pause_hides_everything(quiet):
    run(appmod.overlay_quiet_set({"mode": "pause"}))
    v = run(appmod.overlay_votes_data())
    assert v["settings"]["enabled"] is False and v["settings"]["sound"] is False
    t = run(appmod.overlay_data())
    assert t["quiet"] == "pause" and t["settings"]["popup"] is False and t["settings"]["platinum_fx"] is False
    assert appmod._full_status()["overlay_quiet"] == "pause"
    run(appmod.overlay_quiet_set({"mode": "off"}))
    assert "quiet" not in run(appmod.overlay_votes_data())


def test_unknown_mode_rejected(quiet):
    assert run(appmod.overlay_quiet_set({"mode": "laut"})).status_code == 400
    quiet["overlay_quiet"] = "kaputt"
    assert appmod._overlay_quiet() == "off"


def test_community_platinum_follows_quiet(quiet, monkeypatch):
    monkeypatch.setitem(appmod.state.community.conf, "overlay", {"enabled": True, "sound": True})
    assert "quiet" not in run(appmod.overlay_community_data())
    run(appmod.overlay_quiet_set({"mode": "mute"}))
    s = run(appmod.overlay_community_data())["settings"]
    assert s["enabled"] and not s["sound"]
    run(appmod.overlay_quiet_set({"mode": "pause"}))
    assert not run(appmod.overlay_community_data())["settings"]["enabled"]
    ov = appmod.state.community.conf["overlay"]
    assert ov["enabled"] and ov["sound"]          # gespeicherte Einstellung bleibt
