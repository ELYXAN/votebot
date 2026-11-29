"""Schlanker Client für den WebSocket-Server von OBS (obs-websocket 5).

OBS bringt den Server seit Version 28 mit (Werkzeuge → WebSocket-Server-
Einstellungen). Tally braucht davon nur wenig: die Quellenliste und Standbilder
einer Quelle (``GetSourceScreenshot``) für die automatische Tod-Erkennung.

Protokoll: OBS schickt ``Hello`` (op 0, ggf. mit Challenge und Salt), Tally
antwortet mit ``Identify`` (op 1), OBS bestätigt mit ``Identified`` (op 2).
Danach gehen Anfragen als op 6 hin und Antworten als op 7 zurück.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import itertools

import aiohttp

from .logging_setup import get_logger

log = get_logger("votebot.obs")

DEFAULT_HOST = "localhost"
DEFAULT_PORT = 4455
CONNECT_TIMEOUT = 5.0
REQUEST_TIMEOUT = 8.0

# Quellen ohne Bild (nur Ton) tauchen in der Auswahl nicht auf.
AUDIO_HINTS = ("audio", "wasapi", "pulse", "alsa", "jack", "coreaudio")
# Typische Quellen für die Capture-Karte zuerst anbieten.
VIDEO_FIRST = ("dshow_input", "av_capture_input", "v4l2_input", "decklink-input", "game_capture",
               "window_capture", "monitor_capture", "screen_capture", "ffmpeg_source")


class OBSError(Exception):
    """OBS nicht erreichbar oder Anfrage abgelehnt (Text ist für den Nutzer)."""


def auth_string(password: str, salt: str, challenge: str) -> str:
    """Antwort auf die Challenge: base64(sha256(base64(sha256(pw + salt)) + challenge))."""
    secret = base64.b64encode(hashlib.sha256((password + salt).encode()).digest()).decode()
    return base64.b64encode(hashlib.sha256((secret + challenge).encode()).digest()).decode()


class OBSClient:
    def __init__(self, conf_getter) -> None:
        """``conf_getter()`` liefert ``{"host", "port", "password"}`` (immer aktuell)."""
        self._conf = conf_getter
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()
        self._target = ("", 0, "")
        self.version = ""
        self.image_formats: list[str] = []

    @property
    def connected(self) -> bool:
        return bool(self._ws and not self._ws.closed)

    def _wanted(self) -> tuple[str, int, str]:
        c = self._conf() or {}
        return ((c.get("host") or DEFAULT_HOST).strip(), int(c.get("port") or DEFAULT_PORT), c.get("password") or "")

    async def ensure(self) -> None:
        """Verbindet, falls nötig (oder neu, wenn sich die Zugangsdaten geändert haben)."""
        async with self._lock:
            target = self._wanted()
            if self.connected and target == self._target:
                return
            await self._close()
            await self._connect(*target)
            self._target = target

    async def _connect(self, host: str, port: int, password: str) -> None:
        self._session = aiohttp.ClientSession()
        url = f"ws://{host}:{port}"
        try:
            self._ws = await self._session.ws_connect(url, timeout=aiohttp.ClientWSTimeout(ws_close=CONNECT_TIMEOUT),
                                                      max_msg_size=64 * 1024 * 1024, heartbeat=20)
            hello = await self._ws.receive_json(timeout=CONNECT_TIMEOUT)
            if hello.get("op") != 0:
                raise OBSError("OBS hat unerwartet geantwortet.")
            d = hello.get("d") or {}
            ident: dict = {"rpcVersion": 1, "eventSubscriptions": 0}
            auth = d.get("authentication")
            if auth:
                if not password:
                    raise OBSError("OBS verlangt ein Passwort. Trage es unter „Verbindung zu OBS“ ein.")
                ident["authentication"] = auth_string(password, auth.get("salt", ""), auth.get("challenge", ""))
            await self._ws.send_json({"op": 1, "d": ident})
            msg = await self._ws.receive(timeout=CONNECT_TIMEOUT)
            if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING):
                code = self._ws.close_code or msg.data
                if code == 4009:
                    raise OBSError("OBS hat das Passwort abgelehnt.")
                raise OBSError(f"OBS hat die Verbindung beendet (Code {code}).")
            if msg.type != aiohttp.WSMsgType.TEXT or msg.json().get("op") != 2:
                raise OBSError("OBS hat die Anmeldung nicht bestätigt.")
            self.version = d.get("obsWebSocketVersion", "")
        except OBSError:
            await self._close()
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as e:
            await self._close()
            raise OBSError(f"OBS ist unter {host}:{port} nicht erreichbar. Läuft OBS, und ist der "
                           "WebSocket-Server eingeschaltet (Werkzeuge → WebSocket-Server-Einstellungen)?") from e
        self._reader = asyncio.get_running_loop().create_task(self._read())
        try:
            info = await self.request("GetVersion")
            self.image_formats = [f.lower() for f in info.get("supportedImageFormats") or []]
            log.info("Mit OBS verbunden (obs-websocket %s).", self.version)
        except OBSError:
            self.image_formats = []

    async def _read(self) -> None:
        ws = self._ws
        try:
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    data = msg.json()
                except ValueError:
                    continue
                if data.get("op") != 7:
                    continue
                d = data.get("d") or {}
                fut = self._pending.pop(d.get("requestId", ""), None)
                if fut and not fut.done():
                    fut.set_result(d)
        except Exception:  # noqa: BLE001 - Verbindung weg: offene Anfragen scheitern unten
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(OBSError("Die Verbindung zu OBS wurde getrennt."))
            self._pending.clear()

    async def request(self, request_type: str, data: dict | None = None, timeout: float = REQUEST_TIMEOUT) -> dict:
        if not self.connected:
            raise OBSError("Nicht mit OBS verbunden.")
        rid = f"tally-{next(self._ids)}"
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._ws.send_json({"op": 6, "d": {"requestType": request_type, "requestId": rid,
                                                     "requestData": data or {}}})
            d = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as e:
            raise OBSError("OBS antwortet nicht.") from e
        except (aiohttp.ClientError, ConnectionResetError) as e:
            raise OBSError("Die Verbindung zu OBS wurde getrennt.") from e
        finally:
            self._pending.pop(rid, None)
        status = d.get("requestStatus") or {}
        if not status.get("result"):
            comment = status.get("comment") or f"Code {status.get('code')}"
            raise OBSError(f"OBS: {comment}")
        return d.get("responseData") or {}

    async def close(self) -> None:
        async with self._lock:
            await self._close()

    async def _close(self) -> None:
        if self._reader and not self._reader.done():
            self._reader.cancel()
        self._reader = None
        if self._ws and not self._ws.closed:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001
                pass
        self._ws = None
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None
        self._target = ("", 0, "")

    # --- Bequeme Anfragen ---------------------------------------------------
    async def sources(self) -> list[dict]:
        """Quellen mit Bild (Eingaben und Szenen) für die Auswahl im Dashboard."""
        await self.ensure()
        inputs = (await self.request("GetInputList")).get("inputs") or []
        scenes = (await self.request("GetSceneList")).get("scenes") or []
        out = []
        for i in inputs:
            kind = (i.get("unversionedInputKind") or i.get("inputKind") or "").lower()
            if any(h in kind for h in AUDIO_HINTS):
                continue
            out.append({"name": i.get("inputName", ""), "kind": kind, "scene": False})
        out.sort(key=lambda s: (0 if s["kind"] in VIDEO_FIRST else 1, s["name"].lower()))
        out += [{"name": s.get("sceneName", ""), "kind": "scene", "scene": True}
                for s in reversed(scenes) if s.get("sceneName")]
        return [s for s in out if s["name"]]

    async def screenshot(self, source: str, width: int) -> str:
        """Standbild einer Quelle als Data-URL (PNG), Höhe passend zum Seitenverhältnis."""
        await self.ensure()
        fmt = "png" if not self.image_formats or "png" in self.image_formats else self.image_formats[0]
        data = await self.request("GetSourceScreenshot", {"sourceName": source, "imageFormat": fmt,
                                                          "imageWidth": int(width)})
        img = data.get("imageData") or ""
        if not img.startswith("data:image/"):
            raise OBSError("OBS hat kein Bild geliefert.")
        return img
