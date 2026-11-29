"""Live-Chat: IRC-Zerlegung, Emotes (Twitch + 7TV inkl. Zero-Width), Moderation, YouTube, Schnittstelle."""
import json

import pytest
from conftest import run

from votebot import livechat
from votebot.livechat import ChatHub, SevenTV, build_parts, parse_irc

SEVENTV = {
    "KEKW": {"url": "https://cdn.7tv.app/emote/A/2x.webp", "zw": False, "w": 28, "h": 28},
    "RainTime": {"url": "https://cdn.7tv.app/emote/B/2x.webp", "zw": True, "w": 32, "h": 32},
}


def hub():
    h = ChatHub({"broadcaster": {"login": "streamer", "user_id": "42"}}, lambda c: None)
    h.seventv.emotes = dict(SEVENTV)
    return h


def test_parse_irc_with_tags_and_trailing():
    tags, prefix, cmd, params = parse_irc(
        "@badges=moderator/1;color=#FF0000;display-name=Lumi;emotes=;id=abc;user-id=7 "
        ":lumi!lumi@lumi.tmi.twitch.tv PRIVMSG #streamer :Hallo Welt\\s:)")
    assert cmd == "PRIVMSG" and params == ["#streamer", "Hallo Welt\\s:)"]
    assert tags["display-name"] == "Lumi" and tags["color"] == "#FF0000" and prefix.startswith("lumi!")
    assert parse_irc(r"@display-name=A\sB :x PRIVMSG #c :hi")[0]["display-name"] == "A B"
    assert parse_irc("PING :tmi.twitch.tv")[2:] == ("PING", ["tmi.twitch.tv"])


def test_build_parts_twitch_and_7tv_emotes():
    text = "Kappa lol KEKW RainTime ok"
    parts = build_parts(text, SEVENTV, [(0, 4, {"name": "Kappa", "url": "https://static-cdn.jtvnw.net/x", "zw": False})])
    kinds = [(p["t"], p.get("name") or p.get("v")) for p in parts]
    assert kinds == [("emote", "Kappa"), ("text", " lol "), ("emote", "KEKW"), ("text", " "),
                     ("emote", "RainTime"), ("text", " ok")]
    assert parts[4]["zw"] is True
    # Nur ganze Wörter und exakte Schreibweise
    assert all(p["t"] == "text" for p in build_parts("kekw KEKWs", SEVENTV))


def test_twitch_privmsg_badges_action_and_ping():
    h = hub()
    h.badges = {"broadcaster/1": {"url": "https://static-cdn.jtvnw.net/badges/v1/b/2", "title": "Broadcaster"},
                "subscriber/0": {"url": "https://static-cdn.jtvnw.net/badges/v1/s0/2", "title": "Subscriber"},
                "subscriber/12": {"url": "https://static-cdn.jtvnw.net/badges/v1/s12/2", "title": "1-Year Subscriber"}}
    assert h.handle_irc("PING :tmi.twitch.tv") == "PONG :tmi.twitch.tv"
    h.handle_irc("@room-id=42 :tmi.twitch.tv ROOMSTATE #streamer", "streamer")
    assert h.status["twitch"]["state"] == "live" and h.twitch_room_id == "42"
    h.handle_irc("@badges=broadcaster/1,subscriber/12,glhf-pledge/1;color=;display-name=Streamer;emotes=25:6-10;id=m1;user-id=42 "
                 ":streamer!s@s PRIVMSG #streamer :Hallo Kappa KEKW")
    h.handle_irc("@badges=;display-name=Fan;id=m2;user-id=9 :fan!f@f PRIVMSG #streamer :\x01ACTION winkt\x01")
    m1, m2 = list(h.messages)
    # Badges als Bilder in Twitch-Reihenfolge; unbekannte Badges ohne Bild fallen weg
    assert [b["title"] for b in m1["badges"]] == ["Broadcaster", "1-Year Subscriber"]
    assert m1["role"] == "" and m1["color"].startswith("#")
    assert [p["t"] for p in m1["parts"]] == ["text", "emote", "text", "emote"]
    assert m1["parts"][1]["url"].endswith("/25/default/dark/2.0")
    assert m2["highlight"] == "action" and m2["text"] == "winkt"


def test_twitch_badge_fallback_to_same_set():
    h = hub()
    h.badges = {"subscriber/0": {"url": "https://static-cdn.jtvnw.net/s0", "title": "Subscriber"}}
    assert h.twitch_badges("subscriber/3024") == [{"url": "https://static-cdn.jtvnw.net/s0", "title": "Subscriber"}]
    assert h.twitch_badges("") == []


def test_twitch_moderation_removes_messages():
    h = hub()
    for i, uid in enumerate(["1", "2", "2", "3"]):
        h.handle_irc(f"@display-name=U{uid};id=m{i};user-id={uid} :u!u@u PRIVMSG #s :text {i}")
    seq = h.seq
    h.handle_irc("@target-msg-id=m0 :tmi.twitch.tv CLEARMSG #s :text 0")
    h.handle_irc("@target-user-id=2 :tmi.twitch.tv CLEARCHAT #s :u2")
    d = h.since(seq)
    assert set(d["removed"]) == {"m0", "m1", "m2"}
    assert [m["id"] for m in h.messages] == ["m3"]
    h.handle_irc(":tmi.twitch.tv CLEARCHAT #s")      # ganzer Chat geleert
    assert not h.messages


def test_since_returns_only_new():
    h = hub()
    h.add("tiktok", "a", "eins")
    seq = h.seq
    h.add("youtube", "b", "zwei KEKW")
    d = h.since(seq)
    assert [m["text"] for m in d["messages"]] == ["zwei KEKW"]
    assert d["messages"][0]["parts"][1]["name"] == "KEKW"     # 7TV auch für YouTube


def test_youtube_items():
    h = hub()
    h.handle_youtube({"id": "y1", "snippet": {"type": "textMessageEvent", "displayMessage": "Hi KEKW"},
                      "authorDetails": {"displayName": "Max", "channelId": "UC1", "isChatModerator": True}})
    h.handle_youtube({"id": "y2", "snippet": {"type": "superChatEvent", "displayMessage": "x",
                                              "superChatDetails": {"amountDisplayString": "5,00 €", "userComment": "Danke!"}},
                      "authorDetails": {"displayName": "Gönner", "channelId": "UC2"}})
    h.handle_youtube({"id": "y3", "snippet": {"type": "pollEvent"}, "authorDetails": {}})
    assert [(m["user"], m["text"], m["highlight"], m["role"]) for m in h.messages] == [
        ("Max", "Hi KEKW", "", "mod"), ("Gönner", "Danke!", "Super Chat 5,00 €", "")]
    h.handle_youtube({"snippet": {"type": "messageDeletedEvent", "messageDeletedDetails": {"deletedMessageId": "y1"}}})
    h.handle_youtube({"snippet": {"type": "userBannedEvent",
                                  "userBannedDetails": {"bannedUserDetails": {"channelId": "UC2"}}}})
    assert not h.messages


@pytest.mark.parametrize("value,expected", [
    ("@deinkanal", ("handle", "@deinkanal")),
    ("https://www.youtube.com/@Lofi.Girl", ("handle", "@Lofi.Girl")),
    ("https://www.youtube.com/watch?v=4t4AQ15yj1M", ("video", "4t4AQ15yj1M")),
    ("https://youtube.com/live/4t4AQ15yj1M?feature=share", ("video", "4t4AQ15yj1M")),
    ("https://www.youtube.com/channel/UCSJ4gkVC6NrvII8umztf0Ow", ("channel", "UCSJ4gkVC6NrvII8umztf0Ow")),
    ("deinkanal", ("handle", "@deinkanal")),
])
def test_youtube_target(value, expected):
    assert ChatHub.yt_target(value) == expected


def test_youtube_find_chat_via_uploads_playlist():
    calls = []

    async def get(path, **params):
        calls.append((path, params))
        if path == "channels":
            return {"items": [{"id": "UCabcdefghijklmnopqrstuv"}]}
        if path == "playlistItems":
            assert params["playlistId"] == "UUabcdefghijklmnopqrstuv"
            return {"items": [{"contentDetails": {"videoId": "old"}}, {"contentDetails": {"videoId": "now"}}]}
        if path == "videos":
            return {"items": [{"id": "old", "liveStreamingDetails": {"activeLiveChatId": "x", "actualEndTime": "t"}},
                              {"id": "now", "liveStreamingDetails": {"activeLiveChatId": "CHAT"}}]}
        raise AssertionError(path)

    assert run(hub()._yt_find_chat(get, "@deinkanal")) == "CHAT"
    assert [c[0] for c in calls] == ["channels", "playlistItems", "videos"]   # keine teure Suche


def test_seventv_parse():
    emotes = SevenTV._parse([{"name": "PETPET", "flags": 1, "data": {"host": {"url": "//cdn.7tv.app/emote/X", "files": [
        {"name": "1x.webp", "format": "WEBP", "width": 32, "height": 30},
        {"name": "2x.webp", "format": "WEBP", "width": 64, "height": 60},
        {"name": "1x.avif", "format": "AVIF"}]}}}])
    assert emotes == {"PETPET": {"url": "https://cdn.7tv.app/emote/X/2x.webp", "zw": True, "w": 32, "h": 30}}


def test_tiktok_without_library_reports_status(monkeypatch):
    import builtins
    real = builtins.__import__

    def fake(name, *a, **k):
        if name.startswith("TikTokLive"):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    h = hub()
    h.settings["tiktok"].update(enabled=True, username="fan")
    monkeypatch.setattr(livechat.asyncio, "sleep", lambda s: _noop())
    run(h._tiktok())
    assert h.status["tiktok"]["state"] == "error" and "nicht installiert" in h.status["tiktok"]["detail"]


async def _noop():
    return None


def test_api_settings_and_overlay(monkeypatch):
    from fastapi.testclient import TestClient
    from votebot import config as cfg_mod
    from votebot.web import app as web

    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    monkeypatch.setattr(web.state.chat, "start", lambda: None)   # keine echten Verbindungen
    client = TestClient(web.app)
    assert client.post("/api/chat/settings", json={"twitch": {"channel": "kein kanal!"}}).status_code == 400
    assert client.post("/api/chat/settings", json={"youtube": {"api_key": "kurz"}}).status_code == 400
    key = "AIzaSy" + "x" * 33
    r = client.post("/api/chat/settings", json={"youtube": {"enabled": True, "channel": "@kanal", "api_key": key},
                                                "tiktok": {"username": "@Fan.Name"}, "overlay": {"max": 99, "font": 5}})
    assert r.status_code == 200
    d = client.get("/api/chat/settings").json()
    assert d["settings"]["youtube"]["api_key_set"] and key not in json.dumps(d)
    assert d["settings"]["tiktok"]["username"] == "Fan.Name"
    assert d["settings"]["overlay"]["max"] == 30 and d["settings"]["overlay"]["font"] == 10
    seq = client.get("/api/overlay/chat").json()["seq"]
    assert client.post("/api/chat/test").status_code == 200
    ov = client.get(f"/api/overlay/chat?after={seq}").json()
    assert {m["platform"] for m in ov["messages"]} == {"twitch", "youtube", "tiktok"}
    assert client.get("/overlay/chat").status_code == 200


# --- Filter ------------------------------------------------------------------------

def test_filters_bots_commands_links_words():
    h = hub()
    f = h.settings["filters"]
    assert h.filter_reason("twitch", "StreamElements", "Danke für den Follow!") == "Bot"
    assert h.filter_reason("youtube", "StreamElements", "hi") == ""          # bekannte Bots nur bei Twitch
    f["bot_names"] = "QuizBot, @ytbot"
    assert h.filter_reason("youtube", "ytbot", "hi") == "Bot"
    assert h.filter_reason("twitch", "Fan", "!votes") == "Befehl"
    assert h.filter_reason("twitch", "Fan", "! nicht wirklich") == ""
    assert h.filter_reason("tiktok", "Fan", "schau www.spam.com") == ""       # Links standardmäßig aus
    f["links"] = True
    assert h.filter_reason("tiktok", "Fan", "schau www.spam.com") == "Link"
    assert h.filter_reason("tiktok", "Fan", "Version 1.5 ist raus") == ""
    f["words"] = "Spoiler, follower kaufen"
    assert h.filter_reason("twitch", "Fan", "kein SPOILER bitte") == "Wortfilter"
    f.update(bots=False, commands=False)
    assert h.filter_reason("twitch", "Nightbot", "!cmd") == ""


def test_tally_echo_is_hidden(monkeypatch):
    import time
    from votebot import twitch
    h = hub()
    monkeypatch.setattr(twitch, "SENT_MESSAGES", livechat.deque([(time.time(), "Lumi hat 5 Votes für Far Cry 3 gegeben!")]))
    assert h.filter_reason("twitch", "streamer", "Lumi hat 5 Votes  für Far Cry 3 gegeben!") == "Tally"
    assert h.filter_reason("twitch", "andererUser", "Lumi hat 5 Votes für Far Cry 3 gegeben!") == ""
    assert h.filter_reason("twitch", "streamer", "Normale Nachricht vom Streamer") == ""
    # eigener Chat-Bot-Account von Tally gilt als Bot
    h.cfg["chat_bot"] = {"use_broadcaster": False, "login": "tallybot"}
    assert h.filter_reason("twitch", "TallyBot", "irgendwas") == "Bot"


def test_hidden_messages_skip_overlay_but_stay_in_dashboard():
    h = hub()
    h.add("twitch", "Nightbot", "Folgt auf Discord!")
    h.add("twitch", "Fan", "Hallo")
    assert [m["hidden"] for m in h.since(0)["messages"]] == ["Bot", ""]
    assert [m["user"] for m in h.since(0, include_hidden=False)["messages"]] == ["Fan"]


def test_api_filters(monkeypatch):
    from fastapi.testclient import TestClient
    from votebot import config as cfg_mod
    from votebot.web import app as web

    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    started = []
    monkeypatch.setattr(web.state.chat, "start", lambda: started.append(1))
    client = TestClient(web.app)
    r = client.post("/api/chat/settings", json={"filters": {"links": True, "bots": False, "words": "a, b"}})
    assert r.status_code == 200 and not started          # Filter brauchen keine Neuverbindung
    f = client.get("/api/chat/settings").json()["settings"]["filters"]
    assert f["links"] and not f["bots"] and f["words"] == "a, b"
    web.state.chat.add("twitch", "Nightbot", "x")
    web.state.chat.add("twitch", "Fan", "siehe www.x.com")
    assert all(not m["hidden"] for m in client.get("/api/overlay/chat").json()["messages"])
