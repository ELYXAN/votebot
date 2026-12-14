"""Einrichtung: Eingaben werden geprüft statt still ersetzt (Durchsicht, Paket C)."""
import json

from conftest import run

from votebot import config as cfg_mod
from votebot.web import app as appmod


def test_sheet_link_is_validated(monkeypatch):
    monkeypatch.setitem(appmod.state.cfg, "sheets", {"spreadsheet_id": ""})
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    assert run(appmod.sheets_config({"spreadsheet_id": "hallo welt"})).status_code == 400
    assert run(appmod.sheets_config({"spreadsheet_id": ""})).status_code == 400
    ok = run(appmod.sheets_config({"spreadsheet_id": "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012/edit"}))
    assert ok["spreadsheet_id"] == "1AbCdEfGhIjKlMnOpQrStUvWxYz012"
    assert appmod.state.cfg["sheets"]["verified_id"] == ""          # neue ID: noch nicht geprüft


def test_sheet_step_needs_successful_test(monkeypatch, tmp_path):
    sa = tmp_path / "sa.json"
    sa.write_text("{}")
    monkeypatch.setattr(cfg_mod, "service_account_path", lambda cfg: str(sa))
    cfg = {"sheets": {"spreadsheet_id": "abc", "verified_id": ""}}
    assert cfg_mod.is_sheets_configured(cfg) and not cfg_mod.is_sheets_verified(cfg)
    cfg["sheets"]["verified_id"] = "abc"
    assert cfg_mod.is_sheets_verified(cfg)
    # ältere Einrichtungen ohne Vermerk gelten als geprüft (kein Sprung zurück in den Assistenten)
    assert cfg_mod.is_sheets_verified({"sheets": {"spreadsheet_id": "abc"}})


def test_reward_cost_and_weight_must_be_whole_numbers():
    for payload in ({"title": "X", "cost": 0}, {"title": "X", "cost": -50}, {"title": "X", "cost": 12.5},
                    {"title": "X", "cost": 100, "kind": "vote", "weight": 0}):
        r = run(appmod.rewards_create(payload))
        assert r.status_code == 400, payload


def test_service_account_upload_needs_private_key(monkeypatch, tmp_path):
    class F:
        def __init__(self, data):
            self.data = data

        async def read(self):
            return self.data
    monkeypatch.setattr(cfg_mod, "service_account_path", lambda cfg: str(tmp_path / "sa.json"))
    assert run(appmod.sheets_upload(F(b"kein json"))).status_code == 400
    no_key = json.dumps({"type": "service_account", "client_email": "a@b"}).encode()
    assert run(appmod.sheets_upload(F(no_key))).status_code == 400
    good = json.dumps({"type": "service_account", "client_email": "a@b", "token_uri": "https://oauth2",
                       "private_key": "-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n"}).encode()
    assert run(appmod.sheets_upload(F(good)))["ok"]


def test_active_commands_follow_enabled_features():
    groups = {g["title"] for g in run(appmod.commands_active())["groups"]}
    assert "Votes" in groups and "Death Counter" not in groups
