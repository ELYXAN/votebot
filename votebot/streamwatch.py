"""Auto-Start bei Streamstart: startet Bot und Trophy-Tracker, sobald der
Stream auf Twitch live geht, und stoppt sie auf Wunsch nach dem Streamende.

Tally fragt dafür einmal pro Minute bei Twitch nach (``GET /streams``) - sobald
der Streamer-Account verbunden ist, auch ohne Auto-Start: Der Trophy-Tracker
erkennt das gespielte Spiel nur während des Streams (spart PSN-Anfragen). Eine
EventSub-Verbindung ginge schneller, liefe aber nur mit gestartetem Bot - und
genau den soll diese Überwachung ja erst starten.

Reagiert wird nur auf Wechsel (offline -> live, live -> offline). Stoppt der
Streamer den Bot während des Streams von Hand, startet Tally ihn also nicht
gleich wieder. Nach dem Streamende wartet Tally ``STOP_GRACE`` Sekunden, bevor
es stoppt - so übersteht ein kurzer Stream-Absturz mit Neustart alles.
"""
from __future__ import annotations

import asyncio
import time

import aiohttp

from . import config as cfg_mod
from . import twitch
from .logging_setup import get_logger

log = get_logger("votebot.streamwatch")

CHECK_INTERVAL = 60     # Sekunden zwischen zwei Nachfragen bei Twitch
STOP_GRACE = 10 * 60    # so lange offline, bevor nach dem Streamende gestoppt wird
DEFAULTS = {"start": False, "stop": False}


def _parse_ts(value) -> float | None:
    """Twitch-Zeitstempel (``2026-12-14T18:02:11Z``) als Unix-Zeit."""
    if not value:
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class StreamWatcher:
    def __init__(self, cfg: dict, bot, tracker) -> None:
        self.cfg = cfg
        self.bot = bot
        self.tracker = tracker
        self.live: bool | None = None       # None = noch unbekannt
        self.since = 0.0                    # Zeitpunkt des letzten Wechsels
        self.offline_since = 0.0            # Stream aus, Stopp steht aus
        self.last_check = 0.0
        self.last_action = ""               # fürs Dashboard: was zuletzt automatisch passiert ist
        self.live_started = 0.0             # Beginn des laufenden/letzten Streams
        self.ended_pending = False          # Streamende noch nicht gemeldet
        self.on_stream_end = None           # async (live_started) -> None, z. B. Discord-Zusammenfassung
        self.on_stream_start = None         # (started_at) -> None, z. B. neue Vote-Session
        self.error = ""
        self._task: asyncio.Task | None = None
        self.session_factory = aiohttp.ClientSession

    @property
    def conf(self) -> dict:
        c = self.cfg.setdefault("stream_auto", {})
        for k, v in DEFAULTS.items():
            c.setdefault(k, v)
        return c

    @property
    def enabled(self) -> bool:
        return bool(self.conf["start"] or self.conf["stop"])

    def start(self) -> None:
        if self._task is None or self._task.done():
            try:
                self._task = asyncio.get_running_loop().create_task(self._loop(), name="tally-streamwatch")
            except RuntimeError:
                self._task = None

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _loop(self) -> None:
        while True:
            if cfg_mod.is_broadcaster_linked(self.cfg) and cfg_mod.is_twitch_app_configured(self.cfg):
                try:
                    async with self.session_factory() as session:
                        stream = await twitch.get_stream(session, self.cfg)
                    self.error = ""
                    await self.observe(stream is not None,
                                       started_at=_parse_ts((stream or {}).get("started_at")))
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    if str(e) != self.error:
                        log.warning("Auto-Start: Stream-Status nicht abrufbar: %s", e)
                    self.error = str(e)
            else:
                self.live = None   # nach dem Einschalten frisch beobachten
            await asyncio.sleep(CHECK_INTERVAL)

    async def observe(self, live: bool, now: float | None = None, started_at: float | None = None) -> None:
        """Neuen Stream-Status verarbeiten (eigene Methode, damit testbar).
        ``started_at`` = Streambeginn laut Twitch (fehlt er: jetzt)."""
        now = time.time() if now is None else now
        self.last_check = now
        was = self.live
        log.debug("Stream-Status bei Twitch: %s.", "live" if live else "offline")
        if live != was:
            self.live, self.since = live, now
        if live:
            self.offline_since = 0.0
            self.ended_pending = False
            if was is not True:
                self.live_started = started_at or now
                log.info("Stream ist live.")
                if self.on_stream_start:
                    try:
                        self.on_stream_start(self.live_started)
                    except Exception as e:  # noqa: BLE001
                        log.warning("Aktion bei Streamstart fehlgeschlagen: %s", e)
                if self.conf["start"]:
                    await self._go_live()
                self.tracker.presence_soon()   # gleich schauen, welches Spiel läuft
            return
        if was is True:
            log.info("Stream ist offline.")
            self.offline_since = now
            self.ended_pending = True
        if self.offline_since and now - self.offline_since >= STOP_GRACE:
            # Erst nach der Wartezeit: ein kurzer Absturz mit Neustart ist kein Streamende.
            if self.ended_pending:
                self.ended_pending = False
                if self.on_stream_end:
                    try:
                        await self.on_stream_end(self.live_started)
                    except Exception as e:  # noqa: BLE001
                        log.warning("Aktion nach Streamende fehlgeschlagen: %s", e)
            if self.conf["stop"]:
                self.offline_since = 0.0
                await self._go_offline()

    async def _go_live(self) -> None:
        done = []
        if not self.bot.running and cfg_mod.is_setup_complete(self.cfg):
            try:
                await self.bot.start()
                done.append("Bot")
            except Exception as e:  # noqa: BLE001
                log.error("Auto-Start: Bot konnte nicht gestartet werden: %s", e)
        if self.tracker.title and self.tracker.psn.linked and not self.tracker.conf.get("active"):
            self.tracker.set_active(True)
            done.append("Trophy-Tracker")
        if done:
            self.last_action = f"{' und '.join(done)} bei Streamstart gestartet"
            log.info("Auto-Start: %s.", self.last_action)

    async def _go_offline(self) -> None:
        done = []
        if self.bot.running:
            await self.bot.stop()
            done.append("Bot")
        if self.tracker.conf.get("active"):
            self.tracker.set_active(False)
            done.append("Trophy-Tracker")
        if done:
            self.last_action = f"{' und '.join(done)} nach Streamende gestoppt"
            log.info("Auto-Start: %s.", self.last_action)

    def status(self) -> dict:
        stop_in = None
        if self.offline_since and self.conf["stop"]:
            stop_in = max(0, int(self.offline_since + STOP_GRACE - time.time()))
        return {**self.conf, "live": self.live, "since": self.since, "last_check": self.last_check,
                "stop_in": stop_in, "last_action": self.last_action, "error": self.error}
