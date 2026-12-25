"""Zugriff aus dem lokalen Netzwerk: Kopplung, Sperren, eigener Port, localhost unverändert."""
import asyncio
import json
import socket
import time

import aiohttp
import pytest
from conftest import run
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from votebot import network
from votebot.web import app as web

HOST = "http://192.168.1.10:17564"
WS = "ws://192.168.1.10:17564/ws"


@pytest.fixture
def net(monkeypatch):
    saved = []
    n = network.NetworkAccess({}, lambda c: saved.append(json.dumps(c)), web.app)
    n.saved = saved
    monkeypatch.setattr(network.NetworkAccess, "running", property(lambda self: True))
    monkeypatch.setattr(network, "lan_ip", lambda: "192.168.1.10")
    return n


def client(net, ip="192.168.1.20"):
    return TestClient(net.gate, base_url=HOST, client=(ip, 5000), follow_redirects=False)


def paired(net):
    c = client(net)
    r = c.post("/pair", json={"code": net.new_code()["code"], "name": "iPad (Safari)"})
    assert r.status_code == 200
    return c


def test_nothing_without_pairing(net):
    c = client(net)
    page = c.get("/")
    assert page.status_code == 401 and "Mit Tally koppeln" in page.text
    for path in ("/api/state", "/api/databackup/download?secrets=1", "/static/app.js"):
        assert c.get(path).status_code == 401, path
    assert c.post("/api/bot/start").status_code == 401
    assert c.get("/overlay/trophies").status_code == 401
    c.cookies.set(network.COOKIE, "falsch")
    assert c.get("/api/state").status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(WS):
            pass


def test_pairing_once_and_only_hash_saved(net):
    code = net.new_code()["code"]
    c = client(net)
    r = c.post("/pair", json={"code": f"{code[:3]} {code[3:]}", "name": "iPad <b>"})
    assert r.status_code == 200 and "HttpOnly" in r.headers["set-cookie"] and "SameSite=Lax" in r.headers["set-cookie"]
    assert c.get("/api/state").status_code == 200
    assert "Max-Age" in c.get("/").headers.get("set-cookie", "")
    with c.websocket_connect(WS) as ws:
        assert ws.receive_json()["type"] == "history"
    token = c.cookies[network.COOKIE]
    assert token not in net.saved[-1] and net.conf["devices"][0]["name"] == "iPad b"
    assert "hash" not in net.status()["devices"][0]
    assert client(net).post("/pair", json={"code": code}).status_code == 403     # Code gilt nur einmal


def test_wrong_and_expired_codes(net, monkeypatch):
    code = net.new_code()["code"]
    wrong = "000000" if code != "000000" else "111111"
    c = client(net)
    for _ in range(network.CODE_TRIES):
        assert c.post("/pair", json={"code": wrong}).status_code == 403
    assert c.post("/pair", json={"code": code}).status_code == 403               # verbraucht
    code = net.new_code()["code"]
    now = time.time()
    monkeypatch.setattr(network.time, "time", lambda: now + network.CODE_TTL + 1)
    assert c.post("/pair", json={"code": code}).status_code == 403
    assert net.pairing() is None
    for bad in (b"", b"[]", b"{}", b'"x"'):
        assert c.post("/pair", content=bad).status_code == 400


def test_pc_only_for_paired_devices(net):
    c = paired(net)
    for method, path in [
        ("GET", "/api/databackup/download?secrets=1"), ("GET", "/api/databackup/download/"), ("POST", "/api/databackup/restore"),
        ("POST", "/api/databackup/upload"), ("POST", "/api/databackup/settings"), ("GET", "/api/network"),
        ("POST", "/api/network/pair"), ("POST", "/api/twitch/app"), ("GET", "/api/oauth/start"), ("GET", "/oauth/callback"),
        ("POST", "/api/psn/link"), ("DELETE", "/api/psn/link"), ("POST", "/api/psn/logins/psn/renew"),
        ("POST", "/api/community/account"), ("DELETE", "/api/community/archive-accounts/x"), ("DELETE", "/api/youtube"),
        ("POST", "/api/youtube/app"), ("POST", "/api/sheets/upload"), ("POST", "/api/discord/webhook"),
        ("POST", "/api/dev/bundle"), ("POST", "/api/update/install"), ("POST", "/api/app/quit"), ("GET", "/setup"),
    ]:
        assert c.request(method, path).status_code == 403, (method, path)
    assert c.post("/api/openai", json={"api_key": "x"}).status_code == 403
    assert c.post("/api/deaths/settings", json={"obs": {"host": "evil"}}).status_code == 403
    assert c.post("/api/chat/settings", json={"youtube": {"api_key": "x"}}).status_code == 403
    assert c.post("/api/deaths/settings", json={"overlay": {"scale": 100}}).status_code == 200


def test_pc_only_covers_real_routes():
    """Jede Route, deren Name nach Zugangsdaten klingt, ist gesperrt oder hier bewusst erlaubt."""
    allowed = {("GET", "/api/databackup"), ("GET", "/api/psn/logins"),   # nur Übersichten
               ("POST", "/api/openai")}                                    # Schlüssel prüft der Endpunkt
    words = ("oauth", "databackup", "webhook", "upload", "psn/link", "account", "logins", "openai", "network", "quit", "dev/")
    for route in web.app.routes:
        for method in getattr(route, "methods", None) or ():
            if any(w in route.path for w in words) and (method, route.path) not in allowed and method != "HEAD" \
                    and route.path != "/docs/oauth2-redirect":
                assert network.pc_only(method, route.path), (method, route.path)


def test_foreign_origin_and_public_ip(net):
    c = paired(net)
    assert c.post("/api/log/settings", json={"verbose": False}, headers={"origin": "http://evil.example"}).status_code == 403
    assert c.post("/api/log/settings", json={"verbose": False}, headers={"origin": HOST}).status_code == 200
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(WS, headers={"origin": "http://evil.example"}):
            pass
    out = client(net, "8.8.8.8")
    out.cookies = c.cookies
    assert out.get("/api/state").status_code == 403
    assert network.lan_client("100.101.1.1") and not network.lan_client("unbekannt")


def test_removed_device_is_locked_out(net):
    c = paired(net)
    assert net.remove(net.conf["devices"][0]["id"]) and not net.remove("x")
    assert c.get("/api/state").status_code == 401


def test_localhost_needs_no_pairing():
    c = TestClient(web.app)
    assert c.get("/api/state").status_code == 200
    assert c.get("/api/network").json()["enabled"] is False
    assert c.post("/api/network/pair").status_code == 400              # erst einschalten


def test_real_server_on_and_off():
    """Echter zweiter Server: an, WebSocket beim Entfernen getrennt, aus, wieder an, belegter Port."""
    async def go():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        net = network.NetworkAccess({}, lambda c: None, web.app, port)
        base = f"http://127.0.0.1:{port}"
        await net.set_enabled(True)
        assert net.running and net.conf["enabled"]
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
            async with s.post(base + "/pair", json={"code": net.new_code()["code"], "name": "x"}) as r:
                assert r.status == 200
            async with s.ws_connect(base + "/ws") as ws:
                await ws.receive_json()
                net.remove(net.conf["devices"][0]["id"])
                while (await asyncio.wait_for(ws.receive(), 5)).type == aiohttp.WSMsgType.TEXT:
                    pass
                assert ws.closed
        other = network.NetworkAccess({}, lambda c: None, web.app, port)
        with pytest.raises(network.NetworkError):
            await other.set_enabled(True)
        assert not other.conf["enabled"]
        await net.set_enabled(False)
        assert not net.running
        await net.set_enabled(True)
        await net.stop()
    run(go())
