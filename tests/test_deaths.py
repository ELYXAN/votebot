"""Death Counter: Zählen, Zusammenfassen, Session, Chat-Befehle, Kürzel,
Bildvergleich, Treffer-Logik der Erkennung und die OBS-Anbindung."""
import asyncio
import copy
import json
import random

import pytest
from aiohttp import web as aioweb
from PIL import Image, ImageDraw

from conftest import run

from votebot import config as cfg_mod, deaths as deaths_mod, hotkeys, obs as obs_mod, vision


class FakeTracker:
    def __init__(self, name=None):
        self.title = {"name": name} if name else None


def make_counter(tmp_path, tracker=None, **conf):
    cfg = copy.deepcopy(cfg_mod.DEFAULT_CONFIG)
    cfg["deaths"].update(conf)
    saved = []
    c = deaths_mod.DeathCounter(cfg, lambda c: saved.append(1), str(tmp_path / "deaths.json"), tracker)
    return c


def ev(text, uid="7", name="Viewer1", badges=None, mid="m1"):
    return {"message": {"text": text}, "chatter_user_id": uid, "chatter_user_name": name,
            "chatter_user_login": name.lower(), "message_id": mid, "broadcaster_user_id": "1",
            "badges": [{"set_id": b, "id": "1", "info": ""} for b in badges or []]}


# --- Zählen -------------------------------------------------------------------

def test_count_merge_and_floor(tmp_path):
    c = make_counter(tmp_path, game="Elden Ring")
    r = c.add(1, "hotkey")
    assert r["counted"] and r["count"] == 1 and r["game"] == "Elden Ring"
    r = c.add(1, "chat", user="Mod")
    assert r["merged"] and not r["counted"] and r["count"] == 1, "zweite Meldung innerhalb von 5 s"
    assert c.add(1, "dashboard")["count"] == 2, "Knopf im Dashboard zählt immer"
    c._last_add -= 10
    assert c.add(1, "auto", score=0.91)["count"] == 3
    assert c.add(-1, "chat")["count"] == 2, "Abziehen wird nie zusammengefasst"
    for _ in range(5):
        c.add(-1, "dashboard")
    r = c.add(-1, "dashboard")
    assert r["count"] == 0 and not r["counted"], "nie unter 0"
    assert c.events[2]["score"] == 0.91 and c.events[1]["user"] == ""


def test_persist_and_reload(tmp_path):
    c = make_counter(tmp_path, game="Sekiro")
    c.add(1, "dashboard")
    c.add(1, "dashboard")
    c.set_count("Bloodborne", 41)
    again = make_counter(tmp_path, game="Sekiro")
    assert again.data["games"]["Sekiro"]["count"] == 2
    assert again.data["games"]["Bloodborne"]["count"] == 41
    assert again.seq == 2 and len(again.events) == 2
    again.delete_game("Bloodborne")
    with pytest.raises(ValueError):
        again.delete_game("Bloodborne")


def test_session_gap_and_new_session(tmp_path):
    c = make_counter(tmp_path, game="Lies of P")
    c.add(1, "dashboard")
    c.add(1, "dashboard")
    assert c.session_count() == 2
    c.data["session"]["last"] -= deaths_mod.SESSION_GAP + 5
    assert c.session_count() == 0, "nach 4 h Pause zählt die alte Session nicht mehr"
    c.add(1, "dashboard")
    assert c.session_count() == 1 and c.data["games"]["Lies of P"]["count"] == 3
    c.new_session()
    assert c.session_count() == 0


def test_game_follows_tracker(tmp_path):
    tr = FakeTracker("ELDEN RING")
    c = make_counter(tmp_path, tracker=tr, game="Manuell")
    assert c.game == "ELDEN RING"
    tr.title = None
    assert c.game == "Manuell", "ohne Spiel im Tracker gilt das gewählte"
    tr.title = {"name": "Dark Souls III"}
    c.select_game("Hollow Knight")
    assert c.game == "Hollow Knight" and c.conf["follow_tracker"] is False
    c.select_game(follow=True)
    assert c.game == "Dark Souls III"
    rows = c.games_list()
    assert rows[0]["current"] and rows[0]["name"] == "Dark Souls III"


def test_overlay_and_texts(tmp_path):
    c = make_counter(tmp_path, game="Elden Ring")
    seq = c.overlay()["seq"]
    c.test_overlay()
    o = c.overlay()
    assert o["seq"] == seq + 1 and o["last"]["test"] and o["count"] == 0, "Test zählt nicht"
    r = c.add(1, "dashboard")
    assert c.message(r) == "💀 Tod Nr. 1 in Elden Ring"
    c.set_count("Elden Ring", 24)
    c.data["session"]["count"] = 7
    assert c.message({"game": "Elden Ring", "count": 25, "session": 7}) == "💀 Tod Nr. 25 in Elden Ring · diese Session: 7"
    assert c.message({"game": "", "count": 3, "session": 3}, -1) == "↩️ Ein Tod abgezogen – jetzt 3."
    c.set_count("Sekiro", 100)
    assert c.summary_text() == "💀 Elden Ring: 24 Tode · diese Session: 7 · alle Spiele zusammen: 124"


# --- Chat -----------------------------------------------------------------------

@pytest.fixture
def chat_bot(bot, tmp_path):
    bot.deaths = make_counter(tmp_path, game="Elden Ring", enabled=True)
    return bot


def test_chat_permissions(chat_bot):
    C, d = chat_bot.commands, chat_bot.deaths
    assert run(C.handle(ev("!death", badges=["moderator"]))) == "💀 Tod Nr. 1 in Elden Ring"
    # Zuschauer ohne Recht: nur der Stand, gezählt wird nicht
    assert run(C.handle(ev("!death", uid="30", name="Viewer"))).startswith("💀 Elden Ring: 1 Tod")
    d._last_add -= 10
    assert run(C.handle(ev("!tod", uid="31", badges=["vip"]))).startswith("💀 Tod Nr. 2")
    d.conf["chat_permission"] = "mods"
    d._last_add -= 10
    assert run(C.handle(ev("!death", uid="34", name="Viewer"))) is None, "Stand-Antwort hat eine Kanal-Abklingzeit"
    C._last_channel.clear()
    assert run(C.handle(ev("!death", uid="32", badges=["vip"]))).startswith("💀 Elden Ring: 2 Tode")
    assert run(C.handle(ev("!death", uid="1", name="Streamer"))).startswith("💀 Tod Nr. 3"), "Streamer darf immer"
    d.conf["chat_permission"] = "everyone"
    d._last_add -= 10
    assert run(C.handle(ev("!death", uid="33"))).startswith("💀 Tod Nr. 4")


def test_chat_merge_undo_and_no_cooldown_for_mods(chat_bot):
    C, d = chat_bot.commands, chat_bot.deaths
    assert run(C.handle(ev("!death", uid="40", badges=["moderator"])))
    assert run(C.handle(ev("!death", uid="41", badges=["moderator"]))) is None, "zweiter Mod: schon gezählt"
    assert d.data["games"]["Elden Ring"]["count"] == 1
    d._last_add -= 10
    assert run(C.handle(ev("!death", uid="40", badges=["moderator"]))).startswith("💀 Tod Nr. 2"), \
        "zählende Mods haben keine Abklingzeit"
    assert run(C.handle(ev("!death -1", uid="40", badges=["moderator"]))) == "↩️ Ein Tod abgezogen – jetzt 1 in Elden Ring."
    assert "So geht's" in run(C.handle(ev("!death 5", uid="40", badges=["moderator"])))
    assert run(C.handle(ev("!deaths", uid="50"))).startswith("💀 Elden Ring: 1 Tod")
    assert "!deaths" in run(C.handle(ev("!tally", uid="51")))


def test_chat_repeat_with_invisible_char(chat_bot):
    """Chat-Programme hängen an eine wiederholte Nachricht ein unsichtbares Zeichen an
    (gegen Twitchs Duplikat-Sperre). Das zweite !death muss trotzdem zählen."""
    C, d = chat_bot.commands, chat_bot.deaths
    assert run(C.handle(ev("!death", uid="60", badges=["moderator"]))).startswith("💀 Tod Nr. 1")
    for i, tail in enumerate([" \U000e0000", " \u034f", "\u200b", " \u2800"]):
        d._last_add -= 10
        r = run(C.handle(ev("!death" + tail, uid="60", badges=["moderator"])))
        assert r.startswith(f"💀 Tod Nr. {i + 2}"), (repr(tail), r)
    assert run(C.handle(ev("!death -1\U000e0000", uid="60", badges=["moderator"]))).startswith("↩️")


def test_chat_off_when_disabled(chat_bot):
    chat_bot.deaths.conf["enabled"] = False
    C = chat_bot.commands
    assert run(C.handle(ev("!death", uid="60", badges=["moderator"]))) is None
    assert run(C.handle(ev("!deaths", uid="61"))) is None
    assert "!deaths" not in run(C.handle(ev("!tally", uid="62")))


# --- Tastenkürzel -----------------------------------------------------------------

@pytest.mark.parametrize("combo, norm", [
    ("ctrl+shift+f9", "ctrl+shift+f9"),
    ("Strg + Umschalt + F10", "ctrl+shift+f10"),
    ("num+", "num+"),
    ("alt+num+", "alt+num+"),
    ("shift+ctrl+d", "ctrl+shift+d"),
    ("pause", "pause"),
    ("", ""),
])
def test_hotkey_normalize(combo, norm):
    assert hotkeys.normalize(combo) == norm


def test_hotkey_parse_and_errors():
    assert hotkeys.parse("ctrl+shift+f9") == (0x0002 | 0x0004, 0x78)
    assert hotkeys.parse("num-") == (0, 0x6D)
    for bad in ("ctrl+", "hyper+a", "ctrl+ä", "ctrl+shift"):
        with pytest.raises(ValueError):
            hotkeys.parse(bad)


def test_hotkey_manager_without_windows(monkeypatch):
    monkeypatch.setattr(hotkeys, "SUPPORTED", False)
    m = hotkeys.HotkeyManager(lambda n: None)
    assert m.apply({"add": "ctrl+shift+f9", "sub": "", "x": "kaputt+q"}) == \
        {"add": "unsupported", "sub": "off", "x": "invalid"}


# --- Bildvergleich ------------------------------------------------------------------

def scene(seed, text=True, brightness=1.0, size=(960, 540)):
    """Zufälliges „Spielbild“; mit text=True steht mittig ein roter Schriftzug."""
    rnd = random.Random(seed)
    target, size = size, (960, 540)   # wie OBS: immer gleich zeichnen, dann verkleinern
    img = Image.new("RGB", size)
    d = ImageDraw.Draw(img)
    for _ in range(60):
        x, y = rnd.randrange(size[0]), rnd.randrange(size[1])
        d.rectangle([x, y, x + rnd.randrange(40, 200), y + rnd.randrange(30, 160)],
                    fill=tuple(rnd.randrange(256) for _ in range(3)))
    if text:
        w, h = size
        d.rectangle([w * .25, h * .42, w * .75, h * .58], fill=(8, 6, 6))
        for i, ch_x in enumerate(range(int(w * .28), int(w * .72), 34)):
            d.rectangle([ch_x, h * .45, ch_x + 22 + (i % 3) * 3, h * .55], fill=(200, 30, 30))
    if brightness != 1.0:
        img = img.point(lambda v: int(v * brightness))
    return img.resize(target, Image.LANCZOS) if target != size else img


REGION = {"x": 0.25, "y": 0.42, "w": 0.5, "h": 0.16}


def test_template_matches_same_screen_across_backgrounds_and_resolutions():
    t = vision.make_template(scene(1), REGION)
    assert t["grid"][0] > t["grid"][1] and t["preview"].startswith("data:image/png;base64,")
    assert vision.match(scene(1), t) > 0.99
    # Anderer Hintergrund, kleinere Auflösung (Erkennung läuft mit 480 px): Schriftzug passt trotzdem
    assert vision.match(scene(7, size=(480, 270)), t) > 0.9
    # Einblendung (halb so hell) zählt schon
    assert vision.match(scene(7, brightness=0.45, size=(480, 270)), t) > 0.85
    # Ohne Schriftzug: kein Treffer
    for seed in range(20, 30):
        assert vision.match(scene(seed, text=False, size=(480, 270)), t) < 0.5


def test_uniform_frames_and_flat_regions():
    t = vision.make_template(scene(1), REGION)
    black = Image.new("RGB", (480, 270))
    assert vision.match(black, t) == 0.0, "Schwarzbild ist nie ein Treffer"
    with pytest.raises(ValueError, match="einfarbig"):
        vision.make_template(Image.new("RGB", (960, 540), (40, 40, 40)), REGION)
    with pytest.raises(ValueError, match="zu klein"):
        vision.make_template(scene(1), {"x": .5, "y": .5, "w": .01, "h": .01})


def test_data_url_roundtrip():
    url = vision.encode_png(scene(3, size=(64, 36)))
    img = vision.decode(url)
    assert img.size == (64, 36) and img.mode == "RGB"


# --- Treffer-Logik -------------------------------------------------------------------

def test_detector_needs_streak_cooldown_and_rearm(tmp_path):
    c = make_counter(tmp_path)
    det = c.detector
    det.conf.update(threshold=75, frames=2, cooldown=20)
    t = 1000.0
    assert not det.evaluate(0.9, t), "ein Bild reicht nicht"
    assert det.evaluate(0.92, t + 0.3), "zwei in Folge zählen"
    # Todesbildschirm steht noch: kein zweiter Treffer
    assert not any(det.evaluate(0.95, t + 0.6 + i * 0.3) for i in range(10))
    # Wert fällt, aber Pause läuft noch
    det.evaluate(0.2, t + 5)
    assert not det.evaluate(0.9, t + 6) and not det.evaluate(0.9, t + 6.3)
    # Nach der Pause und nach dem Abfallen wieder scharf
    det.evaluate(0.1, t + 25)
    assert not det.evaluate(0.9, t + 26)
    assert det.evaluate(0.9, t + 26.3)
    # Ohne Abfallen unter die Schwelle bleibt sie entschärft, auch nach der Pause
    assert not det.evaluate(0.8, t + 60) and not det.evaluate(0.8, t + 60.3)


# --- OBS-WebSocket ----------------------------------------------------------------------

def test_obs_auth_matches_protocol_example():
    # Beispiel aus der obs-websocket-Protokollbeschreibung
    assert obs_mod.auth_string("supersecretpassword", "lM1GncleQOaCu9lT1yeUZhFYnqhsLLP1G5lAGo3ixaI=",
                               "+IxH4CnCiqpX1rM9scsNynZzbOe4KhDeYcTNS3PDaeY=") == \
        "1Ct943GAT+6YQUUX47Ia/ncufilbe6+oD6lY+5kaCu4="


async def fake_obs_server(password="geheim", frame=None):
    """Kleiner OBS-WebSocket-Server (Hello/Identify/Requests) zum Testen."""
    salt, challenge = "c2FsdA==", "Y2hhbGxlbmdl"
    seen = []

    async def handler(request):
        ws = aioweb.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"op": 0, "d": {"obsWebSocketVersion": "5.5.0", "rpcVersion": 1,
                                           "authentication": {"salt": salt, "challenge": challenge}}})
        ident = await ws.receive_json()
        if ident["d"].get("authentication") != obs_mod.auth_string(password, salt, challenge):
            await ws.close(code=4009)
            return ws
        await ws.send_json({"op": 2, "d": {"negotiatedRpcVersion": 1}})
        async for msg in ws:
            req = json.loads(msg.data)["d"]
            seen.append(req)
            kind, data = req["requestType"], {}
            ok = True
            if kind == "GetVersion":
                data = {"supportedImageFormats": ["bmp", "jpg", "png"]}
            elif kind == "GetInputList":
                data = {"inputs": [{"inputName": "Mikro", "inputKind": "wasapi_input_capture"},
                                   {"inputName": "Capture Card", "inputKind": "dshow_input"},
                                   {"inputName": "Alerts", "inputKind": "browser_source"}]}
            elif kind == "GetSceneList":
                data = {"scenes": [{"sceneName": "Pause"}, {"sceneName": "Game"}]}
            elif kind == "GetSourceScreenshot":
                if req["requestData"]["sourceName"] != "Capture Card":
                    ok = False
                else:
                    data = {"imageData": vision.encode_png(frame or scene(1, size=(480, 270)))}
            await ws.send_json({"op": 7, "d": {"requestType": kind, "requestId": req["requestId"],
                                               "requestStatus": {"result": ok, "code": 100 if ok else 600,
                                                                 "comment": None if ok else "No source was found"},
                                               "responseData": data}})
        return ws

    app = aioweb.Application()
    app.router.add_get("/", handler)
    runner = aioweb.AppRunner(app)
    await runner.setup()
    site = aioweb.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, port, seen


def test_obs_client_sources_screenshot_and_errors():
    async def go():
        runner, port, seen = await fake_obs_server()
        conf = {"host": "127.0.0.1", "port": port, "password": "geheim"}
        client = obs_mod.OBSClient(lambda: conf)
        try:
            sources = await client.sources()
            assert [s["name"] for s in sources] == ["Capture Card", "Alerts", "Game", "Pause"], "ohne Audio, Capture zuerst"
            img = await client.screenshot("Capture Card", 480)
            assert img.startswith("data:image/png") and seen[-1]["requestData"]["imageFormat"] == "png"
            with pytest.raises(obs_mod.OBSError, match="No source"):
                await client.screenshot("Gibt es nicht", 480)
            await client.close()
            conf["password"] = "falsch"
            with pytest.raises(obs_mod.OBSError, match="Passwort abgelehnt"):
                await client.ensure()
            conf["password"] = ""
            with pytest.raises(obs_mod.OBSError, match="verlangt ein Passwort"):
                await client.ensure()
        finally:
            await client.close()
            await runner.cleanup()
        closed = obs_mod.OBSClient(lambda: {"host": "127.0.0.1", "port": 1})
        with pytest.raises(obs_mod.OBSError, match="nicht erreichbar"):
            await closed.ensure()
    run(go())


def test_detector_counts_from_obs(tmp_path):
    async def go():
        runner, port, _ = await fake_obs_server(password="pw")
        c = make_counter(tmp_path, game="Elden Ring", enabled=True)
        c.conf["obs"].update(host="127.0.0.1", port=port, password="pw")
        c.conf["auto"].update(enabled=True, source="Capture Card", fps=10, frames=2, cooldown=60)
        c.add_template(vision.make_template(scene(1), REGION))
        try:
            c.detector.start()
            for _ in range(60):
                await asyncio.sleep(0.05)
                if c.data["games"]["Elden Ring"]["count"]:
                    break
            st = c.detector.state()
            assert c.data["games"]["Elden Ring"]["count"] == 1, st
            assert st["status"] == "watching" and st["score"] > 0.95
            assert c.events[-1]["source"] == "auto"
            await asyncio.sleep(0.4)
            assert c.data["games"]["Elden Ring"]["count"] == 1, "Bildschirm steht noch: nur einmal gezählt"
        finally:
            await c.detector.stop()
            await runner.cleanup()
    run(go())


# --- Dashboard-Schnittstelle ---------------------------------------------------------------

def test_api_roundtrip(monkeypatch):
    from fastapi.testclient import TestClient
    from votebot.web import app as web

    monkeypatch.setattr(hotkeys, "SUPPORTED", False)
    client = TestClient(web.app)
    assert client.get("/overlay/deaths").status_code == 200
    r = client.post("/api/deaths/game", json={"game": "Elden Ring"})
    assert r.json()["game"] == "Elden Ring"
    assert client.post("/api/deaths/add", json={"delta": 1}).json()["count"] == 1
    assert client.post("/api/deaths/add", json={"source": "remote"}).status_code == 409, "ausgeschaltet"
    r = client.post("/api/deaths/settings", json={"enabled": True, "hotkeys": {"add": "Strg+Umschalt+F7"},
                                                  "obs": {"password": "pw", "port": 4456},
                                                  "overlay": {"layout": "minimal", "label": ""}})
    assert r.status_code == 200 and r.json()["hotkeys"]["add"] == "unsupported"
    snap = client.get("/api/deaths").json()
    s = snap["settings"]
    assert s["hotkeys"]["add"] == "ctrl+shift+f7" and s["obs"]["password_set"] and "password" not in s["obs"]
    assert s["overlay"]["label"] == "Tode" and s["overlay"]["layout"] == "minimal"
    assert client.post("/api/deaths/settings", json={"hotkeys": {"sub": "ctrl+shift+f7"}}).status_code == 400
    assert client.post("/api/deaths/settings", json={"auto": {"threshold": 20}}).status_code == 400
    assert client.post("/api/deaths/settings", json={"obs": {"host": "evil host"}}).status_code == 400
    # Aus der Ferne zählen: wird zusammengefasst (gerade eben schon gezählt)
    web.state.deaths._last_add = 0
    assert client.post("/api/deaths/add", json={"source": "remote"}).json()["merged"] is False
    assert client.post("/api/deaths/add", json={"source": "remote"}).json()["merged"] is True
    assert client.post("/api/deaths/set", json={"count": 41}).status_code == 200
    o = client.get("/api/overlay/deaths").json()
    assert o["count"] == 41 and o["game"] == "Elden Ring"
    assert client.post("/api/deaths/templates", json={"snap_id": "x", "region": REGION}).status_code == 409
    assert client.post("/api/deaths/obs/snapshot", json={}).status_code == 400, "ohne Quelle"
    client.post("/api/deaths/settings", json={"enabled": False})
