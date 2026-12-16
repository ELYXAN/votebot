"""YouTube-Konto: Anmeldung, Kontingent, Antworten auf Chat-Befehle."""
import json
import time
import urllib.parse

import pytest
from conftest import run

from votebot import youtube


CID = "123456789-abcdefghij.apps.googleusercontent.com"


class FakeResp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def json(self, content_type=None):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeSession:
    """Antworten je URL-Ende; ``calls`` zeichnet (Methode, URL, Daten) auf."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def _answer(self, method, url, data):
        self.calls.append((method, url, data))
        for end, ans in self.routes.items():
            if url.endswith(end):
                return FakeResp(*(ans.pop(0) if isinstance(ans, list) else ans))
        raise AssertionError(url)

    def post(self, url, data=None, json=None, **k):
        return self._answer("POST", url, data or json)

    def get(self, url, params=None, **k):
        return self._answer("GET", url, params)


@pytest.fixture
def ycfg(tmp_path, monkeypatch):
    from votebot import config as cfg_mod
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    monkeypatch.setattr(youtube, "quota", youtube.Quota(str(tmp_path / "q.json")))
    monkeypatch.setattr(youtube, "problem", "")
    youtube.SENT.clear()
    cfg = {}
    youtube.set_app(cfg, CID, "GOCSPX-abcdefghijklmnopqrstuv")
    return cfg


def connect(cfg):
    youtube.settings(cfg).update(access_token="tok", refresh_token="ref", expires_at=time.time() + 3600,
                                 channel_id="UC" + "x" * 22, channel_title="Mein Kanal")


# --- App und Anmeldung ----------------------------------------------------------------
def test_set_app_validation():
    cfg = {}
    with pytest.raises(ValueError, match="googleusercontent"):
        youtube.set_app(cfg, "abc", "GOCSPX-abcdefghijklmnopqrstuv")
    with pytest.raises(ValueError, match="Client-Secret"):
        youtube.set_app(cfg, CID, "")
    youtube.set_app(cfg, CID, "GOCSPX-abcdefghijklmnopqrstuv")
    assert youtube.is_configured(cfg) and not youtube.is_connected(cfg)
    connect(cfg)
    youtube.set_app(cfg, CID, "")                       # Secret bleibt, Anmeldung bleibt
    assert youtube.is_connected(cfg)
    youtube.set_app(cfg, "999-zzz.apps.googleusercontent.com", "")   # neue App: neu anmelden
    assert not youtube.is_connected(cfg)


def test_public_hides_secrets(ycfg):
    connect(ycfg)
    pub = json.dumps(youtube.public(ycfg))
    assert "GOCSPX" not in pub and "tok" not in pub and '"ref"' not in pub
    assert youtube.public(ycfg)["connected"]


def test_secrets_are_listed_for_backups():
    from votebot import config as cfg_mod
    for f in ("client_secret", "access_token", "refresh_token"):
        assert ("youtube", f) in cfg_mod.SECRET_PATHS


def test_auth_url(ycfg):
    url = youtube.build_auth_url(ycfg, "st", "v" * 64)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert q["client_id"] == [CID] and q["access_type"] == ["offline"] and q["scope"] == [youtube.SCOPE]
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == [youtube.redirect_uri()]


def test_exchange_code_stores_tokens_and_channel(ycfg):
    s = FakeSession({"/token": (200, {"access_token": "a1", "refresh_token": "r1", "expires_in": 3599,
                                      "scope": youtube.SCOPE}),
                     "/channels": (200, {"items": [{"id": "UC123", "snippet": {"title": "Kanal"}}]})})
    assert run(youtube.exchange_code(s, ycfg, "code", "ver")) == "Kanal"
    st = youtube.settings(ycfg)
    assert st["refresh_token"] == "r1" and st["channel_id"] == "UC123"
    assert s.calls[0][2]["code_verifier"] == "ver"


def test_exchange_code_without_channel_or_scope(ycfg):
    s = FakeSession({"/token": (200, {"access_token": "a", "refresh_token": "r", "scope": youtube.SCOPE}),
                     "/channels": (200, {"items": []})})
    with pytest.raises(RuntimeError, match="keinen YouTube-Kanal"):
        run(youtube.exchange_code(s, ycfg, "c", "v"))
    assert not youtube.is_connected(ycfg)
    s = FakeSession({"/token": (200, {"access_token": "a", "refresh_token": "r", "scope": "openid"})})
    with pytest.raises(RuntimeError, match="Berechtigung"):
        run(youtube.exchange_code(s, ycfg, "c", "v"))


def test_refresh_and_invalid_grant(ycfg):
    connect(ycfg)
    youtube.settings(ycfg)["expires_at"] = 0
    s = FakeSession({"/token": [(200, {"access_token": "neu", "expires_in": 3600}),
                                (400, {"error": "invalid_grant"})]})
    assert run(youtube.access_token(s, ycfg)) == "neu"
    assert run(youtube.access_token(s, ycfg)) == "neu"          # noch gültig: keine Anfrage
    assert len(s.calls) == 1
    youtube.settings(ycfg)["expires_at"] = 0
    assert run(youtube.access_token(s, ycfg)) is None
    assert not youtube.is_connected(ycfg) and "In Produktion" in youtube.problem


# --- Kontingent und Senden ------------------------------------------------------------
def test_quota_rolls_over_and_reserves(tmp_path, monkeypatch):
    q = youtube.Quota(str(tmp_path / "q.json"))
    monkeypatch.setattr(youtube, "_pacific_day", lambda: "2026-12-16")
    q.add(youtube.DAILY_QUOTA - youtube.READ_RESERVE - 50)
    assert q.can_send()
    q.add(1)
    assert not q.can_send()
    assert youtube.Quota(str(tmp_path / "q.json")).state()["used"] == q.used     # überlebt Neustart
    monkeypatch.setattr(youtube, "_pacific_day", lambda: "2026-12-17")
    assert q.state()["used"] == 0 and q.can_send()
    q.exhausted()
    assert q.used == youtube.DAILY_QUOTA


def test_shorten():
    assert youtube.shorten("kurz") == "kurz"
    long = " · ".join(f"Eintrag {i}" for i in range(40))
    out = youtube.shorten(long)
    assert len(out) <= youtube.MAX_MESSAGE and out.endswith("…") and "· …" not in out


def test_send_chat_message(ycfg):
    connect(ycfg)
    s = FakeSession({"/liveChat/messages": (200, {"id": "m"})})
    assert run(youtube.send_chat_message(s, ycfg, "chat1", "Hallo  Welt"))
    assert s.calls[0][2]["snippet"]["textMessageDetails"]["messageText"] == "Hallo Welt"
    assert youtube.quota.used == youtube.COST["insert"] and youtube.is_own_echo("Hallo Welt")
    assert not run(youtube.send_chat_message(s, ycfg, "", "x"))          # kein Livestream
    youtube.quota.add(youtube.DAILY_QUOTA)
    assert not run(youtube.send_chat_message(s, ycfg, "chat1", "x"))     # Kontingent fürs Lesen


def test_send_retries_once_after_401(ycfg):
    connect(ycfg)
    s = FakeSession({"/liveChat/messages": [(401, {"error": {"message": "abgelaufen"}}), (200, {})],
                     "/token": (200, {"access_token": "neu", "expires_in": 3600})})
    assert run(youtube.send_chat_message(s, ycfg, "chat1", "x"))
    assert [c[0] for c in s.calls] == ["POST", "POST", "POST"]


# --- Bot: Befehle aus dem YouTube-Chat ------------------------------------------------
def yt_item(text, name="Zuschauer", cid="UCabc", mod=False, mid="m1"):
    return {"id": mid, "snippet": {"type": "textMessageEvent", "displayMessage": text},
            "authorDetails": {"displayName": name, "channelId": cid, "isChatModerator": mod}}


@pytest.fixture
def ybot(bot, ycfg, monkeypatch):
    bot.cfg["youtube"] = ycfg["youtube"]
    connect(bot.cfg)
    bot.running = True
    sent = []

    async def send(session, cfg, chat_id, text):
        sent.append((chat_id, text))
        return True

    monkeypatch.setattr(youtube, "send_chat_message", send)
    bot.chat_hub = type("Hub", (), {"yt_chat_id": "chat1"})()
    bot.sent = sent
    return bot


def answer(bot, item):
    async def go():
        bot.on_youtube_chat(item)
        import asyncio
        await asyncio.gather(*bot._chat_tasks)
    run(go())


def test_youtube_command_answered(ybot):
    answer(ybot, yt_item("!top"))
    assert len(ybot.sent) == 1
    chat_id, text = ybot.sent[0]
    assert chat_id == "chat1" and text.startswith("@Zuschauer ") and "Assassin" in text


def test_youtube_ignores_echo_psn_and_stopped_bot(ybot):
    youtube.SENT.append((time.time(), "!top"))
    answer(ybot, yt_item("!top", mid="a"))
    youtube.SENT.clear()
    answer(ybot, yt_item("!psn", mid="b"))                 # PSN-Befehle nur auf Twitch
    answer(ybot, yt_item("Hallo zusammen", mid="c"))
    ybot.running = False
    answer(ybot, yt_item("!top", mid="d"))
    ybot.running = True
    youtube.settings(ybot.cfg)["commands"] = False
    answer(ybot, yt_item("!top", mid="e"))
    assert ybot.sent == []


def test_youtube_event_shape_and_badges():
    from votebot.bot import VoteBot
    ev = VoteBot.youtube_event({"id": "x", "snippet": {"displayMessage": "!death"},
                                "authorDetails": {"displayName": "@Mod Name", "channelId": "UC1",
                                                  "isChatModerator": True, "isChatOwner": False}})
    assert ev["chatter_user_id"] == "yt:UC1" and ev["chatter_user_login"] == "mod name"
    assert {"set_id": "moderator"} in ev["badges"] and ev["message"]["text"] == "!death"


# --- Chat mitlesen --------------------------------------------------------------------
def test_hub_passes_only_new_messages_to_bot(ycfg):
    from votebot.livechat import ChatHub
    h = ChatHub({"youtube": ycfg["youtube"]}, lambda c: None)
    got = []
    h.on_youtube = got.append
    h.handle_youtube(yt_item("!top", mid="old"))                   # erster Abruf: alt
    h.handle_youtube(yt_item("!top", mid="new"), fresh=True)
    assert [i["id"] for i in got] == ["new"] and len(h.messages) == 2


def test_hub_hides_own_youtube_echo(ycfg):
    from votebot.livechat import ChatHub
    h = ChatHub({}, lambda c: None)
    youtube.SENT.append((time.time(), "@Fan 🥇 Spiel"))
    assert h.filter_reason("youtube", "Mein Kanal", "@Fan 🥇 Spiel") == "Tally"
    assert h.filter_reason("youtube", "Fan", "hallo") == ""


def test_hub_uses_connected_channel(ycfg):
    from votebot.livechat import ChatHub
    cfg = {"youtube": ycfg["youtube"], "live_chat": {"youtube": {"enabled": True, "channel": "", "api_key": ""}}}
    connect(cfg)
    h = ChatHub(cfg, lambda c: None)
    assert h._yt_channel() == "UC" + "x" * 22


def test_callback_page_escapes_text():
    from votebot.web.app import _callback_html
    body = _callback_html(True, "Kanal <script>x</script>", title="YouTube-Login", back="/#chat").body.decode()
    assert "<script>x" not in body and "&lt;script&gt;" in body
