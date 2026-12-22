"""Einrichtung ohne Twitch: nur die Trophäen-Funktionen (z. B. für Mac-Nutzer ohne Stream)."""
import pytest
from conftest import run

from votebot import config as cfg_mod
from votebot.web import app as appmod


def test_skip_completes_setup_without_twitch():
    cfg = {"twitch": {}, "broadcaster": {}}
    assert not cfg_mod.is_setup_complete(cfg)
    cfg["twitch_skipped"] = True
    assert cfg_mod.is_setup_complete(cfg) and cfg_mod.setup_status(cfg)["twitch_skipped"]


@pytest.fixture
def skipped(monkeypatch):
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    monkeypatch.setattr(cfg_mod, "is_broadcaster_linked", lambda c: False)
    monkeypatch.setitem(appmod.state.cfg, "twitch_skipped", False)
    return appmod.state.cfg


def test_endpoint_and_bot_start_blocked(skipped):
    out = run(appmod.skip_twitch({"skip": True}))
    assert out["ok"] and out["status"]["complete"] and skipped["twitch_skipped"] is True
    assert "Twitch ist nicht verbunden" in appmod.state.bot.start_blocker()
    run(appmod.skip_twitch({"skip": False}))
    assert skipped["twitch_skipped"] is False
