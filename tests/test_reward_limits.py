"""Einlöse-Grenzen für Belohnungen: eigene Zahl pro Stream und/oder pro Zuschauer (leer = unbegrenzt)."""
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
    return {"max_per_stream_setting": {"is_enabled": fields.get("is_max_per_stream_enabled", False),
                                       "max_per_stream": fields.get("max_per_stream", 0)},
            "max_per_user_per_stream_setting": {"is_enabled": fields.get("is_max_per_user_per_stream_enabled", False),
                                                "max_per_user_per_stream": fields.get("max_per_user_per_stream", 0)}}


CFG = {"twitch": {"client_id": "x"}, "broadcaster": {"access_token": "t", "user_id": "1"}}


@pytest.fixture(autouse=True)
def valid_token(monkeypatch):
    async def ok(*a, **k):
        return True
    monkeypatch.setattr(twitch, "ensure_valid_token", ok)


NONE, ONE_STREAM, ONE_USER = {"stream": 0, "user": 0}, {"stream": 1, "user": 0}, {"stream": 0, "user": 1}


def test_limit_fields():
    assert twitch.limit_fields("none") == {"is_max_per_stream_enabled": False,
                                           "is_max_per_user_per_stream_enabled": False}
    assert twitch.limit_fields("stream")["max_per_stream"] == 1
    assert twitch.limit_fields("user_stream")["max_per_user_per_stream"] == 1
    assert twitch.limit_fields({"stream": 20, "user": 3}) == {
        "is_max_per_stream_enabled": True, "max_per_stream": 20,
        "is_max_per_user_per_stream_enabled": True, "max_per_user_per_stream": 3}
    with pytest.raises(ValueError):
        twitch.limit_fields("3x")


def test_normalize_limit():
    assert twitch.normalize_limit(None) == NONE
    assert twitch.normalize_limit("user_stream") == ONE_USER            # alte Einträge
    assert twitch.normalize_limit({"stream": "5", "user": ""}) == {"stream": 5, "user": 0}
    for bad in ({"stream": -1}, {"stream": "viele"}, {"user": 10 ** 9}, {"stream": 2, "user": 5}, 42):
        with pytest.raises(ValueError):
            twitch.normalize_limit(bad)


def test_limit_text():
    assert twitch.limit_text("none") == "beliebig oft"
    assert twitch.limit_text({"stream": 5, "user": 0}) == "höchstens 5× pro Stream (insgesamt)"
    assert twitch.limit_text({"stream": 0, "user": 2}) == "2× pro Zuschauer und Stream"
    assert twitch.limit_text({"stream": 20, "user": 3}) == "höchstens 20× pro Stream, je Zuschauer 3×"


@pytest.mark.parametrize("limit,expected", [("none", NONE), ("stream", ONE_STREAM), ("user_stream", ONE_USER),
                                            ({"stream": 10, "user": 2}, {"stream": 10, "user": 2}),
                                            ({"stream": 0, "user": 4}, {"stream": 0, "user": 4})])
def test_create_sends_limit_and_reads_it_back(limit, expected):
    s = Session()
    reward = run(twitch.create_custom_reward(s, CFG, "Trophy Hour buchen", 5000, limit=limit))
    assert s.posted[0]["is_user_input_required"] is True
    assert {k: v for k, v in s.posted[0].items() if "max" in k} == twitch.limit_fields(limit)
    assert twitch.limit_of(reward) == expected


def test_reused_reward_gets_new_limit():
    old = {"id": "old", "title": "Trophy Hour buchen", **helix_settings({})}
    s = Session(existing=[old])
    reward = run(twitch.create_custom_reward(s, CFG, "trophy hour buchen", 5000, limit={"stream": 3, "user": 0}))
    assert not s.posted and s.patched[0][0] == "old"
    assert s.patched[0][1]["max_per_stream"] == 3
    assert twitch.limit_of(reward) == {"stream": 3, "user": 0}


def test_reused_reward_unchanged_when_limit_matches():
    old = {"id": "old", "title": "Normal Vote", **helix_settings(twitch.limit_fields({"stream": 0, "user": 2}))}
    s = Session(existing=[old])
    run(twitch.create_custom_reward(s, CFG, "Normal Vote", 100, limit={"user": 2}))
    assert not s.patched


def test_foreign_reward_cannot_be_changed():
    class Forbidden(Session):
        def patch(self, url, headers=None, params=None, json=None):
            return Resp(403, {"message": "forbidden"})
    with pytest.raises(twitch.TwitchError, match="nicht von Tally angelegt"):
        run(twitch.update_reward_limit(Forbidden(), CFG, "x", {"stream": 5}))


def test_reward_entry_validates_limit():
    from votebot.web.app import _reward_entry
    assert _reward_entry("id", "T", {"kind": "trophy_hour", "limit": "user_stream"})["limit"] == ONE_USER
    assert _reward_entry("id", "T", {"kind": "vote"})["limit"] == NONE
    assert _reward_entry("id", "T", {"kind": "vote", "limit": {"stream": 7, "user": 1}})["limit"] == {"stream": 7, "user": 1}
    with pytest.raises(ValueError):
        _reward_entry("id", "T", {"kind": "vote", "limit": "nie"})
    with pytest.raises(ValueError, match="Pro Zuschauer"):
        _reward_entry("id", "T", {"kind": "vote", "limit": {"stream": 1, "user": 3}})
