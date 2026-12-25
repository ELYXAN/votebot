"""Zugriff aus dem lokalen Netzwerk (iPad, Handy, zweiter PC), standardmäßig aus.

Das Dashboard selbst hat keine Anmeldung, denn es hört nur auf ``localhost``. Fürs Netzwerk
startet Tally deshalb einen zweiten, eigenen Zugang auf ``LAN_PORT``: ``LanGate`` sitzt dort vor
der App und lässt nur gekoppelte Geräte durch. Der Zugang über ``localhost`` (Dashboard am PC,
OBS-Quellen, Twitch-/YouTube-Anmeldung) läuft nicht darüber und bleibt unverändert.

- **Koppeln:** Der PC zeigt einen sechsstelligen Code (auch als QR-Code). Er gilt einmal,
  ``CODE_TTL`` Sekunden und höchstens ``CODE_TRIES`` Fehlversuche lang. Das Gerät bekommt dafür
  ein zufälliges Cookie; gespeichert wird davon nur der Hash.
- **Nur am PC** (``pc_only``): Zugangsdaten, Datensicherung, Geräte koppeln, Updates, Beenden.
  Felder mit Zugangsdaten in gemischten Einstellungen prüfen die Endpunkte über ``is_remote()``.
- Anfragen von öffentlichen IP-Adressen werden immer abgewiesen (z. B. bei einer versehentlichen
  Portfreigabe im Router).
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import time
from contextvars import ContextVar
from http.cookies import CookieError, SimpleCookie
from typing import Callable
from urllib.parse import urlsplit

import uvicorn

from .logging_setup import get_logger

log = get_logger("votebot.network")

LAN_PORT = 17564
COOKIE = "tally_device"
COOKIE_AGE = 365 * 86400
CODE_TTL = 10 * 60
CODE_TRIES = 5
MAX_DEVICES = 20
SEEN_SAVE = 3600                   # „zuletzt gesehen“ höchstens so oft auf die Platte schreiben
PC_ONLY_TEXT = "Das geht aus Sicherheitsgründen nur direkt am PC, auf dem Tally läuft."
CGNAT = ipaddress.ip_network("100.64.0.0/10")      # Tailscale vergibt Adressen aus diesem Bereich

PAIR_PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "templates", "pair.html")

# Nur am PC. Bei der Datensicherung ist allein die Übersicht (GET /api/databackup) erlaubt.
_PC_ONLY = re.compile(
    r"^(?:/setup"
    r"|/oauth/.*|/api/oauth/.*|/api/youtube/(?:app|oauth/.*)|/api/setup/.*|/api/twitch/app|/api/dev/.*"
    r"|/api/network(?:/.*)?|/api/databackup/.*"
    r"|/api/sheets/upload|/api/discord/webhook"
    r"|/api/psn/link|/api/psn/logins/.*|/api/community/account|/api/community/archive-accounts(?:/.*)?"
    r"|/api/update/install|/api/app/quit)/?$")

_remote: ContextVar[bool] = ContextVar("tally_remote", default=False)


class NetworkError(Exception):
    pass


def is_remote() -> bool:
    """True, wenn die laufende Anfrage von einem Gerät im Netzwerk kommt."""
    return _remote.get()


def pc_only(method: str, path: str) -> bool:
    return bool(_PC_ONLY.match(path)) or (path.rstrip("/") == "/api/youtube" and method == "DELETE")


def lan_client(host: str) -> bool:
    """Nur Adressen aus dem eigenen Netz (privat, Tailscale, der PC selbst)."""
    try:
        ip = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or (ip.version == 4 and ip in CGNAT)


def lan_ip() -> str:
    """Adresse dieses PCs im Heimnetz ("" = kein Netzwerk). ``connect`` bei UDP sendet nichts,
    es wählt nur die Netzwerkkarte aus."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
        except OSError:
            return ""
    return "" if ip.startswith(("127.", "0.")) else ip


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _qr(url: str) -> str:
    try:
        import segno
    except ImportError:            # ohne QR-Code bleiben Adresse und Code zum Abtippen
        return ""
    return segno.make(url, error="m", micro=False).svg_inline(scale=5, border=3, dark="#000", light="#fff")


class _Server(uvicorn.Server):
    """Zweiter Server im selben Prozess: Strg+C und SIGTERM gehören dem Hauptserver."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


class NetworkAccess:
    def __init__(self, cfg: dict, save: Callable[[dict], None], app, port: int = LAN_PORT) -> None:
        self.cfg, self._save, self.port = cfg, save, port
        self.gate = LanGate(app, self)
        self.error = ""
        self._server: _Server | None = None
        self._task: asyncio.Task | None = None
        self._code: dict | None = None
        self._saved_seen: dict[str, float] = {}
        self._lock = asyncio.Lock()

    @property
    def conf(self) -> dict:
        c = self.cfg.setdefault("network", {})
        c.setdefault("enabled", False)
        c.setdefault("devices", [])
        return c

    @property
    def running(self) -> bool:
        return bool(self._task and not self._task.done())

    # --- Ein- und Ausschalten ---------------------------------------------------
    async def start(self) -> None:
        """Zugang öffnen. Wirft ``NetworkError``, wenn der Port nicht frei ist."""
        async with self._lock:
            if self.running:
                return
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if os.name != "nt":        # unter Windows hieße das: Port darf mitbenutzt werden
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("0.0.0.0", self.port))
                sock.setblocking(False)
            except OSError as e:
                sock.close()
                self.error = f"Port {self.port} ist nicht verfügbar ({e.strerror or e})."
                raise NetworkError(self.error) from e
            self._server = _Server(uvicorn.Config(
                self.gate, lifespan="off", log_config=None, access_log=False, proxy_headers=False,
                timeout_graceful_shutdown=2))
            self._task = asyncio.create_task(self._server.serve(sockets=[sock]))
            while not self._server.started and not self._task.done():
                await asyncio.sleep(0.02)
            if self._task.done():
                sock.close()
                self.error = "Der Netzwerkzugriff konnte nicht gestartet werden."
                raise NetworkError(self.error)
            self.error = ""
            log.info("Netzwerkzugriff an: %s", self.url() or f"Port {self.port}")

    async def stop(self) -> None:
        async with self._lock:
            self._code = None
            if not self.running:
                return
            self.gate.close_sockets()
            self._server.should_exit = True
            await asyncio.wait([self._task], timeout=8)
            self._server = self._task = None
            log.info("Netzwerkzugriff aus.")

    async def startup(self) -> None:
        """Beim Start von Tally: nur öffnen, wenn eingeschaltet. Fehler halten Tally nie auf."""
        if not self.conf["enabled"]:
            return
        try:
            await self.start()
        except NetworkError as e:
            log.error("Netzwerkzugriff nicht gestartet: %s", e)

    async def set_enabled(self, on: bool) -> None:
        if on:
            await self.start()
        else:
            await self.stop()
        self.conf["enabled"] = on
        self._save(self.cfg)

    # --- Koppeln ------------------------------------------------------------------
    def url(self) -> str:
        ip = lan_ip()
        return f"http://{ip}:{self.port}" if ip else ""

    def new_code(self) -> dict:
        if not self.running:
            raise NetworkError("Schalte zuerst den Netzwerkzugriff ein.")
        self._code = {"code": f"{secrets.randbelow(10 ** 6):06d}", "until": time.time() + CODE_TTL,
                      "tries": CODE_TRIES}
        return self.pairing()

    def cancel_code(self) -> None:
        self._code = None

    def _active_code(self) -> dict | None:
        if self._code and time.time() >= self._code["until"]:
            self._code = None
        return self._code

    def pairing(self) -> dict | None:
        """Laufende Kopplung fürs Dashboard am PC. Der Code steht hinter dem #, gelangt also
        nicht in Protokolle."""
        c = self._active_code()
        if not c:
            return None
        url = self.url()
        return {"code": c["code"], "expires_in": int(c["until"] - time.time()), "url": url,
                "qr": _qr(f"{url}/pair#{c['code']}") if url else ""}

    def pair(self, code: str, name: str) -> str | None:
        """Code einlösen: Token fürs Cookie, None bei falschem oder abgelaufenem Code."""
        c = self._active_code()
        if not c:
            return None
        if not hmac.compare_digest(c["code"].encode(), code.encode()):
            c["tries"] -= 1
            if c["tries"] <= 0:
                self._code = None
                log.warning("Netzwerkzugriff: zu viele falsche Codes, der Kopplungscode gilt nicht mehr.")
            return None
        self._code = None
        token = secrets.token_urlsafe(32)
        now = time.time()
        name = re.sub(r"[^\w .()\-]", "", name).strip()[:40] or "Gerät"
        dev = {"id": secrets.token_hex(6), "name": name, "hash": _hash(token), "created": now, "seen": now}
        devices = self.conf["devices"]
        devices.append(dev)
        for old in sorted(devices, key=lambda d: d["seen"])[:max(0, len(devices) - MAX_DEVICES)]:
            devices.remove(old)
        self._saved_seen[dev["id"]] = now
        self._save(self.cfg)
        log.info("Netzwerkzugriff: Gerät „%s“ gekoppelt.", name)
        return token

    def device(self, token: str) -> dict | None:
        if not token:
            return None
        h = _hash(token)
        dev = next((d for d in self.conf["devices"] if hmac.compare_digest(d["hash"], h)), None)
        if dev:
            dev["seen"] = time.time()
            if dev["seen"] - self._saved_seen.get(dev["id"], 0.0) >= SEEN_SAVE:
                self._saved_seen[dev["id"]] = dev["seen"]
                self._save(self.cfg)
        return dev

    def remove(self, dev_id: str) -> bool:
        devices = self.conf["devices"]
        dev = next((d for d in devices if d["id"] == dev_id), None)
        if not dev:
            return False
        devices.remove(dev)
        self._save(self.cfg)
        self.gate.close_sockets(dev_id)
        log.info("Netzwerkzugriff: Gerät „%s“ entfernt.", dev["name"])
        return True

    def status(self) -> dict:
        return {"enabled": bool(self.conf["enabled"]), "running": self.running, "error": self.error,
                "url": self.url(), "alt_url": f"http://{socket.gethostname().split('.')[0]}.local:{self.port}",
                "pairing": self.pairing(),
                "devices": [{k: d[k] for k in ("id", "name", "created", "seen")}
                            for d in sorted(self.conf["devices"], key=lambda d: d["seen"], reverse=True)]}


class LanGate:
    """ASGI-Schicht vor der App: Kopplung, Geräteprüfung und Sperren für Geräte im Netzwerk."""

    def __init__(self, app, net: NetworkAccess) -> None:
        self.app, self.net = app, net
        self._sockets: dict[asyncio.Task, str] = {}       # offene WebSockets -> Gerät

    def close_sockets(self, dev_id: str | None = None) -> None:
        for task, dev in list(self._sockets.items()):
            if dev_id is None or dev == dev_id:
                task.cancel()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        known = lan_client((scope.get("client") or ("",))[0])
        dev = self.net.device(_cookie(headers.get("cookie", ""))) if known else None
        if scope["type"] == "websocket":
            return await self._websocket(scope, receive, send, headers, dev)
        method, path = scope["method"], scope["path"]
        if not known:
            return await _json(send, 403, "Kein Zugriff.")
        if method not in ("GET", "HEAD", "OPTIONS") and not _same_origin(headers):
            return await _json(send, 403, "Kein Zugriff.")
        if path == "/pair":
            if method == "POST":
                return await self._pair(receive, send)
            if dev:
                return await _reply(send, 303, b"", "text/plain", [("location", "/")])
        if not dev:
            if method == "GET" and not path.startswith(("/api/", "/static/")):
                return await _page(send, 401)
            return await _json(send, 401, "Dieses Gerät ist nicht mit Tally gekoppelt.", pair=True)
        if pc_only(method, path):
            if path.startswith("/api/"):
                return await _json(send, 403, PC_ONLY_TEXT)
            return await _page(send, 403)
        if method == "GET" and path == "/":        # Cookie bei jedem Öffnen verlängern
            send = _with_cookie(send, _cookie(headers.get("cookie", "")))
        _remote.set(True)
        await self.app(scope, receive, send)

    async def _websocket(self, scope, receive, send, headers: dict, dev: dict | None) -> None:
        if not dev or not _same_origin(headers):
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        _remote.set(True)
        task = asyncio.create_task(self.app(scope, receive, send))
        self._sockets[task] = dev["id"]
        try:
            await asyncio.wait([task])
            if task.cancelled():       # Gerät entfernt oder Netzwerkzugriff aus
                with contextlib.suppress(Exception):
                    await send({"type": "websocket.close", "code": 1008})
            elif task.exception():
                raise task.exception()
        finally:
            task.cancel()
            self._sockets.pop(task, None)

    async def _pair(self, receive, send) -> None:
        body = b""
        while True:
            msg = await receive()
            if msg["type"] != "http.request":
                return
            body += msg.get("body", b"")
            if len(body) > 2000:
                return await _json(send, 413, "Zu viele Daten.")
            if not msg.get("more_body"):
                break
        try:
            data = json.loads(body)
            code, name = re.sub(r"\D", "", str(data["code"])), str(data.get("name") or "")
        except (ValueError, KeyError, TypeError, AttributeError):
            return await _json(send, 400, "Ungültige Anfrage.")
        token = self.net.pair(code, name)
        if not token:
            return await _json(send, 403, "Der Code stimmt nicht oder ist abgelaufen. "
                                          "Erzeuge am PC einen neuen, wenn es weiter nicht klappt.")
        await _reply(send, 200, b'{"ok": true}', "application/json", [("set-cookie", _set_cookie(token))])


# --- HTTP-Helfer ------------------------------------------------------------------

def _cookie(header: str) -> str:
    try:
        jar = SimpleCookie(header)
    except CookieError:
        return ""
    return jar[COOKIE].value if COOKIE in jar else ""


def _set_cookie(token: str) -> str:
    return f"{COOKIE}={token}; Max-Age={COOKIE_AGE}; Path=/; HttpOnly; SameSite=Lax"


def _with_cookie(send, token: str):
    async def wrapped(msg) -> None:
        if msg["type"] == "http.response.start":
            msg = {**msg, "headers": [*msg.get("headers", []), (b"set-cookie", _set_cookie(token).encode())]}
        await send(msg)
    return wrapped


def _same_origin(headers: dict) -> bool:
    """Schutz vor fremden Webseiten: Der Browser nennt die Herkunft, sie muss zur Adresse passen."""
    origin = headers.get("origin")
    if not origin:
        return True
    return urlsplit(origin).netloc.lower() == headers.get("host", "").lower()


async def _reply(send, status: int, body: bytes, ctype: str, extra: list[tuple[str, str]] = ()) -> None:
    headers = [("content-type", ctype), ("content-length", str(len(body))), ("cache-control", "no-store"), *extra]
    await send({"type": "http.response.start", "status": status,
                "headers": [(k.encode(), v.encode()) for k, v in headers]})
    await send({"type": "http.response.body", "body": body})


async def _json(send, status: int, error: str, **more) -> None:
    await _reply(send, status, json.dumps({"error": error, **more}).encode(), "application/json")


async def _page(send, status: int) -> None:
    """Kopplungsseite (401) bzw. der Hinweis „nur am PC“ (403)."""
    with open(PAIR_PAGE, encoding="utf-8") as f:
        html = f.read().replace("{{mode}}", "pair" if status == 401 else "pc")
    await _reply(send, status, html.encode(), "text/html; charset=utf-8")
