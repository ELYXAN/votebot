"""Einlöse-Grenzen für Belohnungen: beliebig oft, 1× pro Stream, 1× pro Zuschauer."""
import json

import pytest
from conftest import run

from votebot import twitch


class Resp:
    def __init__(self, status, body):
        self.status, self._t = status, json.dumps(body)

    async def text(self):
        return self._t

    async def json(self):
        return json.loads(self._t)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class Session:
    """Merkt sich angelegte/geänderte Belohnungen wie die Helix-API."""

    def __init__(self, existing=()):
        self.existing = list(existing)
        self.posted, self.patched = [], []

    def get(self, url, headers=None, params=None):
        return Resp(200, {"data": self.existing})

    def post(self, url, headers=None, params=None, json=None):
        self.posted.append(json)
        return Resp(200, {"data": [{"id": "new", "title": json["title"], **helix_settings(json)}]})

    def patch(self, url, headers=None, params=None, json=None):
        self.patched.append((params["id"], json))
        return Resp(200, {"data": [{"id": params["id"], **helix_settings(json)}]})


def helix_settings(fields):
    return {"max_per_stream_setting": {"is_enabled": fields.get("is_max_per_stream_enabled", False)},
            "max_per_user_per_stream_setting": {"is_enabled": fields.get("is_max_per_user_per_stream_enabled", False)}}


CFG = {"twitch": {"client_id": "x"}, "broadcaster": {"access_token": "t", "user_id": "1"}}


@pytest.fixture(autouse=True)
def valid_token(monkeypatch):
    async def ok(*a, **k):
        return True
    monkeypatch.setattr(twitch, "ensure_valid_token", ok)


def test_limit_fields():
    assert twitch.limit_fields("none") == {"is_max_per_stream_enabled": False,
                                           "is_max_per_user_per_stream_enabled": False}
    assert twitch.limit_fields("stream")["max_per_stream"] == 1
    assert twitch.limit_fields("user_stream")["max_per_user_per_stream"] == 1
    with pytest.raises(ValueError):
        twitch.limit_fields("3x")


@pytest.mark.parametrize("limit", ["none", "stream", "user_stream"])
def test_create_sends_limit_and_reads_it_back(limit):
    s = Session()
    reward = run(twitch.create_custom_reward(s, CFG, "Trophy Hour buchen", 5000, limit=limit))
    assert s.posted[0]["is_user_input_required"] is True
    assert {k: v for k, v in s.posted[0].items() if "max" in k} == twitch.limit_fields(limit)
    assert twitch.limit_of(reward) == limit


def test_reused_reward_gets_new_limit():
    old = {"id": "old", "title": "Trophy Hour buchen", **helix_settings({})}
    s = Session(existing=[old])
    reward = run(twitch.create_custom_reward(s, CFG, "trophy hour buchen", 5000, limit="stream"))
    assert not s.posted and s.patched[0][0] == "old"
    assert twitch.limit_of(reward) == "stream"


def test_reused_reward_unchanged_when_limit_matches():
    old = {"id": "old", "title": "Normal Vote", **helix_settings({})}
    s = Session(existing=[old])
    run(twitch.create_custom_reward(s, CFG, "Normal Vote", 100))
    assert not s.patched


def test_foreign_reward_cannot_be_changed():
    class Forbidden(Session):
        def patch(self, url, headers=None, params=None, json=None):
            return Resp(403, {"message": "forbidden"})
    with pytest.raises(twitch.TwitchError, match="nicht von Tally angelegt"):
        run(twitch.update_reward_limit(Forbidden(), CFG, "x", "stream"))


def test_reward_entry_validates_limit():
    from votebot.web.app import _reward_entry
    assert _reward_entry("id", "T", {"kind": "trophy_hour", "limit": "user_stream"})["limit"] == "user_stream"
    assert _reward_entry("id", "T", {"kind": "vote"})["limit"] == "none"
    with pytest.raises(ValueError):
        _reward_entry("id", "T", {"kind": "vote", "limit": "nie"})
