"""Weihnachtsvote: eine Kanalpunkte-Belohnung (Typ ``advent``), die an den vier
Adventssonntagen besonders viele Votes bringt.

- Die Punkte stehen je Advent in ``cfg["advent"]["points"]`` (Vorgabe 10/20/30/40),
  jeder Advent lässt sich einzeln abschalten (``active``).
- **Automatisch** (``auto``): Tally blendet die Belohnung auf Twitch am
  Adventssonntag ein und danach wieder aus. Ein Streamtag läuft bis
  ``DAY_START_HOUR`` Uhr morgens, ein Stream über Mitternacht zählt also noch
  zum Sonntag. Einlösungen außerhalb eines freigeschalteten Advents werden
  erstattet (maßgeblich ist der Zeitpunkt der Einlösung, nicht der Verarbeitung).
- **Von Hand**: Der Streamer blendet die Belohnung im Dashboard ein und aus. Sie
  zählt dann die Punkte des letzten (bzw. vor dem 1. Advent: des ersten) Advents.
"""
from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timedelta, timezone

import aiohttp

from . import config as cfg_mod, twitch
from .logging_setup import get_logger

log = get_logger("votebot.advent")

KIND = "advent"
DAY_START_HOUR = 6          # Streamtag beginnt um 6 Uhr morgens
DEFAULT_POINTS = [10, 20, 30, 40]
MAX_POINTS = 1000
SYNC_INTERVAL = 60.0        # Sekunden zwischen zwei Prüfungen
RECHECK_AFTER = 1800.0      # so lange gilt der zuletzt gelesene Twitch-Zustand
PROMPT = "Spielname eingeben. Am Adventssonntag zählt dein Vote mehrfach!"


def settings(cfg: dict) -> dict:
    """Einstellungen mit Vorgaben ergänzt (immer vier Werte je Liste)."""
    a = cfg.setdefault("advent", {})
    pts = list(a.get("points") or [])
    act = list(a.get("active") or [])
    a["points"] = [_clamp_points(pts[i] if i < len(pts) else DEFAULT_POINTS[i]) for i in range(4)]
    a["active"] = [bool(act[i]) if i < len(act) else True for i in range(4)]
    a.setdefault("auto", True)
    a.setdefault("announce", True)
    a.setdefault("announced", "")
    return a


def _clamp_points(v) -> int:
    try:
        return max(1, min(MAX_POINTS, int(v)))
    except (TypeError, ValueError):
        return 1


# --- Kalender ------------------------------------------------------------------
def sundays(year: int) -> list[date]:
    """Die vier Adventssonntage eines Jahres. Der 4. Advent ist der letzte
    Sonntag vor dem 25. Dezember (fällt Heiligabend auf einen Sonntag, ist das
    der 4. Advent)."""
    eve = date(year, 12, 24)
    fourth = eve - timedelta(days=(eve.weekday() - 6) % 7)
    return [fourth - timedelta(weeks=3 - i) for i in range(4)]


def stream_day(now: datetime | None = None) -> date:
    """Kalendertag des Streams: bis ``DAY_START_HOUR`` Uhr zählt noch der Vortag."""
    now = now or datetime.now()
    return (now - timedelta(hours=DAY_START_HOUR)).date()


def advent_of(day: date) -> int | None:
    """1-4, wenn ``day`` ein Adventssonntag ist, sonst ``None``."""
    for i, d in enumerate(sundays(day.year)):
        if d == day:
            return i + 1
    return None


def current_advent(day: date) -> int:
    """Letzter Advent, der an ``day`` schon begonnen hat (vor dem 1. Advent: 1)."""
    n = 1
    for i, d in enumerate(sundays(day.year)):
        if day >= d:
            n = i + 1
    return n


def points_for(cfg: dict, n: int) -> int:
    return settings(cfg)["points"][max(1, min(4, n)) - 1]


def is_open(cfg: dict, day: date) -> bool:
    """Darf der Weihnachtsvote an ``day`` eingelöst werden (Automatik)?"""
    a = settings(cfg)
    n = advent_of(day)
    return bool(n and a["active"][n - 1])


def parse_twitch_time(value) -> datetime | None:
    """Zeitstempel von Twitch (``2026-12-06T18:00:00.123456789Z``) als lokale Zeit."""
    if not value:
        return None
    s = str(value).strip()
    try:
        if s.endswith("Z"):
            s = s[:-1]
        if "." in s:
            head, frac = s.split(".", 1)
            s = f"{head}.{frac[:6]}"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().replace(tzinfo=None)
    except ValueError:
        return None


def evaluate(cfg: dict, redeemed_at=None, now: datetime | None = None) -> dict:
    """Wertet eine Einlösung aus: welcher Advent, wie viele Punkte, ob sie zählt."""
    when = parse_twitch_time(redeemed_at) or now or datetime.now()
    day = stream_day(when)
    a = settings(cfg)
    if a["auto"]:
        n = advent_of(day)
        ok = bool(n and a["active"][n - 1])
        n = n or current_advent(day)
    else:
        n, ok = current_advent(day), True
    return {"advent": n, "points": points_for(cfg, n), "open": ok, "day": day.isoformat()}


def overview(cfg: dict, now: datetime | None = None) -> dict:
    """Alles für den Bereich „Weihnachten“ im Dashboard."""
    a = settings(cfg)
    day = stream_day(now)
    today = advent_of(day)
    items = []
    for i, d in enumerate(sundays(day.year)):
        state = "today" if d == day else "past" if d < day else "upcoming"
        items.append({"n": i + 1, "date": d.isoformat(), "points": a["points"][i], "active": a["active"][i],
                      "state": state, "days": (d - day).days})
    upcoming = next((it for it in items if it["state"] == "upcoming" and it["active"]), None)
    return {"auto": a["auto"], "announce": a["announce"], "advents": items, "today": today,
            "open_now": is_open(cfg, day) if a["auto"] else None,
            "current": current_advent(day), "next": upcoming, "day": day.isoformat()}


def rewards(cfg: dict) -> list[dict]:
    return [r for r in cfg.get("rewards", []) if r.get("kind") == KIND and r.get("reward_id")]


# --- Twitch-Belohnung ein- und ausblenden -------------------------------------------
class AdventSync:
    """Hält die Weihnachtsvote-Belohnung(en) auf Twitch im richtigen Zustand
    (nur im Automatik-Modus) und kündigt den Advent einmal im Chat an."""

    def __init__(self, cfg: dict, say=None, bot_running=lambda: False) -> None:
        self.cfg = cfg
        self.say = say                    # async (text) -> None
        self.bot_running = bot_running
        self.enabled: dict[str, bool] = {}   # reward_id -> zuletzt bekannter Zustand auf Twitch
        self._read_at = 0.0
        self.error = ""
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="tally-advent")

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
            try:
                await self.sync()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("Weihnachtsvote: Abgleich mit Twitch fehlgeschlagen: %s", e)
            await asyncio.sleep(SYNC_INTERVAL)

    async def read_state(self, session: aiohttp.ClientSession, force: bool = False) -> dict[str, bool]:
        """Liest, ob die Belohnungen auf Twitch gerade eingeblendet sind."""
        mine = rewards(self.cfg)
        if not mine or not cfg_mod.is_broadcaster_linked(self.cfg):
            return {}
        if force or time.time() - self._read_at > RECHECK_AFTER or any(r["reward_id"] not in self.enabled for r in mine):
            live = await twitch.get_custom_rewards(session, self.cfg, only_manageable=True)
            by_id = {r["id"]: bool(r.get("is_enabled", True)) for r in live}
            self.enabled = {r["reward_id"]: by_id[r["reward_id"]] for r in mine if r["reward_id"] in by_id}
            self._read_at = time.time()
        return dict(self.enabled)

    async def set_enabled(self, session: aiohttp.ClientSession, enabled: bool) -> int:
        """Blendet alle Weihnachtsvote-Belohnungen ein oder aus. Anzahl der Änderungen."""
        await self.read_state(session)
        changed = 0
        for r in rewards(self.cfg):
            rid = r["reward_id"]
            if self.enabled.get(rid) == enabled:
                continue
            await twitch.update_reward(session, self.cfg, rid, {"is_enabled": bool(enabled)})
            self.enabled[rid] = bool(enabled)
            changed += 1
            log.info("Weihnachtsvote '%s' auf Twitch %s.", r.get("title", rid),
                     "eingeblendet" if enabled else "ausgeblendet")
        return changed

    async def sync(self, now: datetime | None = None) -> None:
        a = settings(self.cfg)
        if not rewards(self.cfg) or not cfg_mod.is_broadcaster_linked(self.cfg):
            return
        day = stream_day(now)
        if a["auto"]:
            async with aiohttp.ClientSession() as session:
                try:
                    await self.set_enabled(session, is_open(self.cfg, day))
                    self.error = ""
                except twitch.TwitchError as e:
                    if str(e) != self.error:
                        log.warning("Weihnachtsvote konnte auf Twitch nicht umgeschaltet werden: %s", e)
                    self.error = str(e)
                    return
        await self.announce(day)

    async def announce(self, day: date) -> None:
        """Einmal pro Advent im Chat ankündigen, sobald der Bot läuft."""
        a = settings(self.cfg)
        if not a["announce"] or not a["auto"] or not self.say or not self.bot_running():
            return
        n = advent_of(day)
        if not n or not a["active"][n - 1] or a.get("announced") == day.isoformat():
            return
        a["announced"] = day.isoformat()
        cfg_mod.save_config(self.cfg)
        try:
            per_user = twitch.normalize_limit(next((r.get("limit") for r in rewards(self.cfg)), None))["user"]
        except ValueError:
            per_user = 0
        once = " (einmal pro Zuschauer)" if per_user == 1 else f" ({per_user}× pro Zuschauer)" if per_user else ""
        await self.say(f"🎄 Heute ist der {n}. Advent! Der Weihnachtsvote ist freigeschaltet: Dein Vote zählt "
                       f"{a['points'][n - 1]}-fach{once}. Frohe Adventszeit! 🎅")
