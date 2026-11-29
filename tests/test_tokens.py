"""Token-Erneuerung: abgelehntes Secret, ungültiges Refresh-Token, Prüfung."""
import time

import pytest
from conftest import run

from votebot import config as cfg_mod, twitch


class Resp:
    def __init__(self, status, text):
        self.status, self._t = status, text

    async def text(self):
        return self._t

    async def json(self):
        import json
        return json.loads(self._t)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class Session:
    def __init__(self):
        self.calls, self.token, self.validate, self.helix = [], None, None, None

    def post(self, url, data=None, **k):
        self.calls.append(("post", url))
        return Resp(*self.token(data))

    def get(self, url, **k):
        self.calls.append(("get", url))
        return Resp(*(self.validate() if "validate" in url else self.helix()))


def cfg(secret="old", expired=True):
    exp = "" if expired else cfg_mod.token_expiry_iso(3600)
    return {"twitch": {"client_id": "cid", "client_secret": secret},
            "broadcaster": {"access_token": "AT", "refresh_token": "RT", "token_expiry": exp, "user_id": "1"}}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    twitch.auth_problems.clear()
    twitch._secret_rejected.clear()
    twitch._last_validated.clear()


def test_rejected_secret_no_hammering_then_new_secret():
    s, c = Session(), cfg()
    s.token = lambda d: (403, '{"status":403,"message":"invalid client secret"}')
    assert not run(twitch.ensure_valid_token(s, c, "broadcaster"))
    assert not run(twitch.ensure_valid_token(s, c, "broadcaster"))
    assert len(s.calls) == 1 and "client_secret" in twitch.auth_problems
    assert c["broadcaster"]["refresh_token"] == "RT", "Tokens bleiben erhalten"
    c["twitch"]["client_secret"] = "new"
    s.token = lambda d: (200, '{"access_token":"AT2","refresh_token":"RT2","expires_in":14000}')
    assert run(twitch.ensure_valid_token(s, c, "broadcaster"))
    assert c["broadcaster"]["refresh_token"] == "RT2" and not twitch.auth_problems


def test_invalid_refresh_token_asks_for_relogin():
    s, c = Session(), cfg(secret="new")
    s.token = lambda d: (400, '{"status":400,"message":"Invalid refresh token"}')
    assert not run(twitch.ensure_valid_token(s, c, "broadcaster"))
    assert "broadcaster" in twitch.auth_problems and not c["broadcaster"]["refresh_token"]


def test_revoked_token_detected_by_hourly_validation():
    s, c = Session(), cfg(secret="new", expired=False)
    s.validate = lambda: (401, "{}")
    s.token = lambda d: (200, '{"access_token":"AT3","refresh_token":"RT3","expires_in":14000}')
    assert run(twitch.ensure_valid_token(s, c, "broadcaster")) and c["broadcaster"]["access_token"] == "AT3"
    n = len(s.calls)
    run(twitch.ensure_valid_token(s, c, "broadcaster"))
    assert len(s.calls) == n, "danach eine Stunde keine weitere Prüfung"


def test_helix_401_triggers_refresh():
    s, c = Session(), cfg(secret="new", expired=False)
    twitch._last_validated["broadcaster"] = time.time()
    s.helix = lambda: (401, "{}")
    with pytest.raises(twitch.TwitchError):
        run(twitch.get_redemptions(s, c, "rw"))
    s.token = lambda d: (200, '{"access_token":"AT4","refresh_token":"RT4","expires_in":14000}')
    assert run(twitch.ensure_valid_token(s, c, "broadcaster")) and c["broadcaster"]["access_token"] == "AT4"


def test_redemption_status_requests():
    sent = []

    class S:
        def patch(self, url, headers=None, params=None, json=None):
            sent.append(json)
            return Resp(200, "{}")

    c = {"twitch": {"client_id": "x"}, "broadcaster": {"access_token": "t", "user_id": "1"}}
    run(twitch.cancel_redemption(S(), c, "r", "v"))
    run(twitch.fulfill_redemption(S(), c, "r", "v"))
    assert sent == [{"status": "CANCELED"}, {"status": "FULFILLED"}]


def test_foreign_rewards_are_those_tally_cannot_manage(monkeypatch):
    """Von Hand oder mit einer anderen App angelegte Belohnungen: alle minus verwaltbare."""
    async def fake_get(session, c, only_manageable=True):
        mine = [{"id": "a", "title": "Normaler Vote"}]
        return mine if only_manageable else mine + [{"id": "b", "title": "Super Vote"}, {"id": "c", "title": "Hydrate"}]
    monkeypatch.setattr(twitch, "get_custom_rewards", fake_get)
    assert [r["id"] for r in run(twitch.get_foreign_rewards(None, {}))] == ["b", "c"]


def test_duplicate_title_explains_foreign_reward(monkeypatch):
    async def ok(*a, **k):
        return True

    async def none(*a, **k):
        return []
    monkeypatch.setattr(twitch, "ensure_valid_token", ok)
    monkeypatch.setattr(twitch, "get_custom_rewards", none)

    class S:
        def post(self, url, **k):
            return Resp(400, '{"message":"CREATE_CUSTOM_REWARD_DUPLICATE_REWARD"}')

    c = {"twitch": {"client_id": "x"}, "broadcaster": {"access_token": "t", "user_id": "1"}}
    with pytest.raises(twitch.TwitchError, match="nicht mit Tally angelegt"):
        run(twitch.create_custom_reward(S(), c, "Super Vote", 500))
