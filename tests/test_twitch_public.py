"""Tallys öffentliche Twitch-App: Anmeldung per PKCE ohne Secret."""
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlparse

from conftest import run

from votebot import config as cfg_mod
from votebot import twitch


def _cfg(**tw):
    cfg = json.loads(json.dumps(cfg_mod.DEFAULT_CONFIG))
    cfg["twitch"].update(tw)
    cfg["redirect_uri"] = "http://localhost:17563/oauth/callback"
    cfg["broadcaster"]["scopes"] = "channel:read:redemptions"
    return cfg


def test_public_app_is_used_only_without_own_secret(monkeypatch):
    monkeypatch.setenv("TALLY_TWITCH_CLIENT_ID", "publicid")
    monkeypatch.setattr(cfg_mod, "load_bundle", lambda: None)
    fresh = _cfg()
    cfg_mod._apply_bundle(fresh)
    assert fresh["twitch"]["client_id"] == "publicid" and cfg_mod.is_public_client(fresh)
    assert cfg_mod.is_twitch_app_configured(fresh)
    assert cfg_mod.app_mode() == "enduser"
    own = _cfg(client_id="mine", client_secret="geheim")
    cfg_mod._apply_bundle(own)
    assert own["twitch"]["client_id"] == "mine" and not cfg_mod.is_public_client(own)


def test_without_public_app_stays_developer_mode(monkeypatch):
    monkeypatch.delenv("TALLY_TWITCH_CLIENT_ID", raising=False)
    monkeypatch.setattr(cfg_mod, "PUBLIC_TWITCH_CLIENT_ID", "")
    monkeypatch.setattr(cfg_mod, "load_bundle", lambda: None)
    cfg = _cfg()
    cfg_mod._apply_bundle(cfg)
    assert not cfg_mod.is_twitch_app_configured(cfg) and cfg_mod.app_mode() == "developer"


def test_pkce_challenge_matches_rfc_example():
    # Vergleichswert unabhängig per openssl dgst -sha256 | base64url erzeugt
    v = "dBjftJeZ4CVP-mJ92K9pGQb4a6vJhzWHu7OcCjhbPYs"
    assert twitch.pkce_challenge(v) == "tIuROtWbJEneIuQdoh1j6CxngK4xUdxn4wcOYFcIdzU"
    assert 43 <= len(twitch.new_pkce_verifier()) <= 128


def test_auth_url_carries_challenge():
    url = twitch.build_auth_url(_cfg(client_id="x", client_type="public"), "broadcaster", "st", "v" * 50)
    q = parse_qs(urlparse(url).query)
    want = base64.urlsafe_b64encode(hashlib.sha256(b"v" * 50).digest()).rstrip(b"=").decode()
    assert q["code_challenge"] == [want] and q["code_challenge_method"] == ["S256"]
    assert "code_challenge" not in twitch.build_auth_url(_cfg(client_id="x"), "broadcaster", "st")


class _Resp:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self.body

    async def text(self):
        return json.dumps(self.body)


class _Session:
    def __init__(self, status=200, body=None):
        self.sent = []
        self.status = status
        self.body = body or {"access_token": "a", "refresh_token": "r2", "expires_in": 14000, "scope": []}

    def post(self, url, data=None):
        self.sent.append(data)
        return _Resp(self.status, self.body)


def test_public_exchange_and_refresh_send_no_secret(monkeypatch):
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)

    async def no_info(*a):
        return None
    monkeypatch.setattr(twitch, "get_user_info", no_info)
    cfg = _cfg(client_id="pub", client_type="public")
    s = _Session()
    run(twitch.exchange_code(s, cfg, "broadcaster", "code", "verif"))
    assert s.sent[0]["code_verifier"] == "verif" and "client_secret" not in s.sent[0]
    cfg["broadcaster"]["refresh_token"] = "r2"
    s2 = _Session()
    assert run(twitch.refresh_token(s2, cfg, "broadcaster"))
    assert "client_secret" not in s2.sent[0] and cfg["broadcaster"]["refresh_token"] == "r2"


def test_expired_public_refresh_explains_30_days(monkeypatch):
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    cfg = _cfg(client_id="pub", client_type="public")
    cfg["broadcaster"]["refresh_token"] = "alt"
    s = _Session(400, {"status": 400, "message": "Invalid refresh token"})
    assert not run(twitch.refresh_token(s, cfg, "broadcaster"))
    assert cfg["broadcaster"]["refresh_token"] == ""
    assert "30 Tage" in twitch.auth_problems["broadcaster"]["message"]
    twitch.clear_problem("broadcaster")
