"""Death Counter: zählt die Tode des Streamers je Spiel.

Gezählt wird auf vier Wegen:
- Dashboard (Knöpfe +1/−1),
- Tastenkürzel (Windows, systemweit, siehe ``hotkeys``) oder die lokale Adresse,
- Chat-Befehl ``!death`` (nur Mods/VIPs/Streamer, einstellbar),
- automatisch: Tally holt per OBS-WebSocket Standbilder der Capture-Quelle und
  vergleicht einen Ausschnitt mit gespeicherten *Todesbildern* (``vision``).

Meldet mehr als ein Weg denselben Tod (z. B. zwei Mods tippen ``!death`` oder ein
Mod tippt, nachdem die Erkennung schon gezählt hat), zählt nur die erste Meldung
innerhalb von ``merge_seconds``. Knöpfe im Dashboard zählen immer.

Zähler, Todesbilder und die laufende Session liegen in ``deaths.json`` im
Datenordner; die Einstellungen in der config unter ``deaths``.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections import deque

from . import obs as obs_mod
from .logging_setup import get_logger

log = get_logger("votebot.deaths")

SESSION_GAP = 4 * 3600      # so lange ohne Tod → der nächste beginnt eine neue Session
EVENT_KEEP = 60
MAX_TEMPLATES = 6           # Todesbilder je Spiel
NO_GAME = ""                # Zähler ohne Spiel
SOURCES = ("dashboard", "hotkey", "chat", "auto", "remote")
PERMISSIONS = ("mods", "mods_vips", "everyone")

DETECT_WIDTH = 480          # Breite der Standbilder für die Erkennung
SNAPSHOT_WIDTH = 960        # Breite des Standbilds zum Markieren im Dashboard
WATCH_LEASE = 12.0          # Live-Anzeige im Dashboard: so lange nach der letzten Abfrage prüfen
ERROR_BACKOFF = 5.0
REARM_GAP = 0.15            # Wert muss so weit unter die Schwelle fallen, bevor erneut gezählt wird

DEFAULT_OVERLAY = {"layout": "card", "label": "Tode", "show_game": True, "show_session": False,
                   "animate": True, "scale": 100}
DEFAULT_AUTO = {"enabled": False, "source": "", "threshold": 75, "cooldown": 20, "frames": 2, "fps": 3}
DEFAULT_OBS = {"host": obs_mod.DEFAULT_HOST, "port": obs_mod.DEFAULT_PORT, "password": ""}
DEFAULT_HOTKEYS = {"add": "ctrl+shift+f9", "sub": "ctrl+shift+f10"}


def _clamp_int(v, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(float(v))))
    except (TypeError, ValueError):
        return default


def game_label(name: str) -> str:
    return name or "Ohne Spiel"


class DeathCounter:
    def __init__(self, cfg: dict, save, path: str, tracker=None) -> None:
        self.cfg = cfg
        self._save_cfg = save
        self.path = path
        self.tracker = tracker
        self.data = self._load()
        self.events: deque = deque(self.data.get("events") or [], maxlen=EVENT_KEEP)
        self.seq = max((e.get("seq", 0) for e in self.events), default=0)
        self.overlay_seq = self.seq          # zählt auch Test-Einblendungen
        self.overlay_last: dict | None = None
        self._last_add = 0.0                 # Zeit des letzten gezählten Tods (für das Zusammenfassen)
        self.announce = None                 # async fn(text): Meldung im Chat (setzt die Web-App)
        self.detector = DeathDetector(self)

    # --- Einstellungen ------------------------------------------------------
    @property
    def conf(self) -> dict:
        c = self.cfg.setdefault("deaths", {})
        c.setdefault("enabled", False)
        c.setdefault("game", NO_GAME)
        c.setdefault("follow_tracker", True)
        c.setdefault("chat_permission", "mods_vips")
        c.setdefault("merge_seconds", 5)
        c.setdefault("announce_other", False)
        for key, defaults in (("hotkeys", DEFAULT_HOTKEYS), ("overlay", DEFAULT_OVERLAY),
                              ("auto", DEFAULT_AUTO), ("obs", DEFAULT_OBS)):
            sub = c.setdefault(key, dict(defaults))
            for k, v in defaults.items():
                sub.setdefault(k, v)
        return c

    def save_conf(self) -> None:
        self._save_cfg(self.cfg)

    # --- Datei ------------------------------------------------------------------
    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError
        except (OSError, ValueError):
            data = {}
        data.setdefault("games", {})
        data.setdefault("session", {"started": 0, "last": 0, "count": 0})
        return data

    def _store(self) -> None:
        self.data["events"] = list(self.events)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def _game(self, name: str) -> dict:
        g = self.data["games"].setdefault(name, {})
        g.setdefault("count", 0)
        g.setdefault("templates", [])
        return g

    # --- Spiel ------------------------------------------------------------------
    @property
    def game(self) -> str:
        """Aktuelles Spiel: das des Trophy-Trackers (falls gewünscht) oder das gewählte."""
        c = self.conf
        if c.get("follow_tracker") and self.tracker is not None:
            title = getattr(self.tracker, "title", None)
            if title and title.get("name"):
                return title["name"]
        return c.get("game") or NO_GAME

    def select_game(self, name: str | None = None, follow: bool | None = None) -> None:
        c = self.conf
        if follow is not None:
            c["follow_tracker"] = bool(follow)
        if name is not None:
            c["game"] = name.strip()[:200]
            c["follow_tracker"] = False
        self.save_conf()

    # --- Session ------------------------------------------------------------------
    def _session_tick(self, now: float) -> dict:
        s = self.data["session"]
        if not s.get("started") or now - (s.get("last") or 0) > SESSION_GAP:
            s.update(started=now, last=now, count=0, games={})
        s.setdefault("games", {})
        return s

    def new_session(self) -> None:
        self.data["session"] = {"started": time.time(), "last": time.time(), "count": 0, "games": {}}
        self._store()
        log.info("Death Counter: neue Session begonnen.")

    def session_count(self) -> int:
        s = self.data["session"]
        if not s.get("started") or time.time() - (s.get("last") or 0) > SESSION_GAP:
            return 0
        return int(s.get("count") or 0)

    # --- Zählen -----------------------------------------------------------------
    def add(self, delta: int = 1, source: str = "dashboard", user: str = "", score: float | None = None) -> dict:
        """Tod zählen (delta = +1) oder abziehen (−1). Ergebnis mit ``counted`` und
        ``merged`` (schon gezählt, weil gerade eben jemand anderes gemeldet hat)."""
        delta = 1 if delta > 0 else -1
        source = source if source in SOURCES else "dashboard"
        now = time.time()
        name = self.game
        g = self._game(name)
        merge = _clamp_int(self.conf.get("merge_seconds"), 0, 60, 5)
        if delta > 0 and source != "dashboard" and merge and now - self._last_add < merge:
            return {"counted": False, "merged": True, "game": name, "count": g["count"],
                    "session": self.session_count()}
        new = max(0, g["count"] + delta)
        if new == g["count"]:
            return {"counted": False, "merged": False, "game": name, "count": new, "session": self.session_count()}
        g["count"] = new
        g["last_at"] = now
        s = self._session_tick(now) if delta > 0 else self.data["session"]
        if delta > 0:
            s["last"] = now
            self._last_add = now
        s["count"] = max(0, int(s.get("count") or 0) + delta)
        sg = s.setdefault("games", {})
        sg[name] = max(0, int(sg.get(name) or 0) + delta)
        self.seq += 1
        self.overlay_seq += 1
        ev = {"seq": self.seq, "ts": now, "game": name, "delta": delta, "count": new, "source": source,
              "user": (user or "")[:40]}
        if score is not None:
            ev["score"] = round(score, 3)
        self.events.append(ev)
        self.overlay_last = {"seq": self.overlay_seq, "delta": delta, "ts": now}
        self._store()
        word = "Tod" if delta > 0 else "Tod abgezogen"
        log.info("💀 %s (%s%s): %s steht bei %d.", word, source, f", {user}" if user else "",
                 game_label(name), new)
        return {"counted": True, "merged": False, "game": name, "count": new, "session": self.session_count()}

    def set_count(self, name: str, count: int) -> None:
        g = self._game(name)
        g["count"] = max(0, min(999999, int(count)))
        self.overlay_seq += 1
        self.overlay_last = {"seq": self.overlay_seq, "delta": 0, "ts": time.time()}
        self._store()

    def delete_game(self, name: str) -> None:
        if name not in self.data["games"]:
            raise ValueError("Dieses Spiel hat keinen Zähler.")
        del self.data["games"][name]
        self._store()

    def test_overlay(self) -> None:
        """Einblendung im Overlay auslösen, ohne zu zählen."""
        self.overlay_seq += 1
        self.overlay_last = {"seq": self.overlay_seq, "delta": 1, "ts": time.time(), "test": True}

    # --- Todesbilder ------------------------------------------------------------
    def templates(self, name: str | None = None) -> list[dict]:
        g = self.data["games"].get(self.game if name is None else name) or {}
        return g.get("templates") or []

    def add_template(self, template: dict, name: str | None = None) -> dict:
        name = self.game if name is None else name
        g = self._game(name)
        if len(g["templates"]) >= MAX_TEMPLATES:
            raise ValueError(f"Höchstens {MAX_TEMPLATES} Todesbilder je Spiel. Lösch erst eins.")
        entry = {"id": uuid.uuid4().hex[:10], "created": time.time(), **template}
        g["templates"].append(entry)
        self._store()
        log.info("Death Counter: Todesbild für %s gespeichert.", game_label(name))
        self.detector.wake()
        return entry

    def delete_template(self, tid: str) -> None:
        for g in self.data["games"].values():
            before = len(g.get("templates") or [])
            g["templates"] = [t for t in g.get("templates") or [] if t.get("id") != tid]
            if len(g["templates"]) != before:
                self._store()
                return
        raise ValueError("Dieses Todesbild gibt es nicht mehr.")

    # --- Chat ---------------------------------------------------------------------
    def may_count(self, event: dict) -> bool:
        """Darf dieser Chatter per !death zählen?"""
        perm = self.conf.get("chat_permission", "mods_vips")
        if perm == "everyone":
            return True
        badges = {b.get("set_id") for b in event.get("badges") or [] if isinstance(b, dict)}
        if event.get("chatter_user_id") and str(event.get("chatter_user_id")) == str(event.get("broadcaster_user_id")):
            badges.add("broadcaster")
        allowed = {"broadcaster", "moderator", "lead_moderator"}
        if perm == "mods_vips":
            allowed.add("vip")
        return bool(badges & allowed)

    def message(self, result: dict, delta: int = 1) -> str:
        name = result["game"]
        where = f" in {name}" if name else ""
        sess = result.get("session") or 0
        if delta < 0:
            return f"↩️ Ein Tod abgezogen – jetzt {result['count']}{where}."
        extra = f" · diese Session: {sess}" if sess and sess != result["count"] else ""
        return f"💀 Tod Nr. {result['count']}{where}{extra}"

    def summary_text(self) -> str:
        name = self.game
        count = self.data["games"].get(name, {}).get("count", 0)
        total = sum(g.get("count", 0) for g in self.data["games"].values())
        parts = [f"💀 {game_label(name)}: {count} {'Tod' if count == 1 else 'Tode'}"]
        sess = self.session_count()
        if sess:
            parts.append(f"diese Session: {sess}")
        if total != count:
            parts.append(f"alle Spiele zusammen: {total}")
        return " · ".join(parts)

    def notify(self, result: dict, delta: int) -> None:
        """Hotkey/Erkennung: auf Wunsch im Chat melden."""
        if not (result.get("counted") and self.conf.get("announce_other") and self.announce):
            return
        try:
            asyncio.get_running_loop().create_task(self.announce(self.message(result, delta)))
        except RuntimeError:
            pass

    # --- Ansichten ----------------------------------------------------------------
    def games_list(self) -> list[dict]:
        cur = self.game
        rows = [{"name": n, "label": game_label(n), "count": g.get("count", 0), "templates": len(g.get("templates") or []),
                 "last_at": g.get("last_at") or 0, "current": n == cur}
                for n, g in self.data["games"].items()]
        if not any(r["current"] for r in rows):
            rows.append({"name": cur, "label": game_label(cur), "count": 0, "templates": 0, "last_at": 0, "current": True})
        rows.sort(key=lambda r: (not r["current"], -r["last_at"], r["label"].lower()))
        return rows

    def snapshot(self) -> dict:
        c = self.conf
        name = self.game
        tracker_title = (getattr(self.tracker, "title", None) or {}).get("name", "") if self.tracker else ""
        obs_conf = c["obs"]
        return {
            "enabled": bool(c.get("enabled")),
            "game": name,
            "game_label": game_label(name),
            "follow_tracker": bool(c.get("follow_tracker")),
            "tracker_game": tracker_title,
            "count": self.data["games"].get(name, {}).get("count", 0),
            "session": self.session_count(),
            "session_started": self.data["session"].get("started") if self.session_count() else 0,
            "total": sum(g.get("count", 0) for g in self.data["games"].values()),
            "games": self.games_list(),
            "events": list(self.events)[::-1][:30],
            "templates": [{k: t.get(k) for k in ("id", "created", "region", "preview")} for t in self.templates()],
            "settings": {
                "chat_permission": c.get("chat_permission"),
                "merge_seconds": c.get("merge_seconds"),
                "announce_other": bool(c.get("announce_other")),
                "hotkeys": dict(c["hotkeys"]),
                "overlay": dict(c["overlay"]),
                "auto": dict(c["auto"]),
                "obs": {"host": obs_conf.get("host"), "port": obs_conf.get("port"),
                        "password_set": bool(obs_conf.get("password"))},
            },
            "detector": self.detector.state(),
        }

    def overlay(self) -> dict:
        name = self.game
        return {
            "game": name,
            "count": self.data["games"].get(name, {}).get("count", 0),
            "session": self.session_count(),
            "seq": self.overlay_seq,
            "last": self.overlay_last if self.overlay_last and time.time() - self.overlay_last["ts"] < 60 else None,
            "settings": self.conf["overlay"],
        }


class DeathDetector:
    """Hintergrund-Schleife der automatischen Erkennung (per OBS-Standbild)."""

    def __init__(self, counter: DeathCounter) -> None:
        self.counter = counter
        self.obs = obs_mod.OBSClient(lambda: counter.conf["obs"])
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self.watch_until = 0.0
        self.status = "off"          # off | idle | connecting | watching | error
        self.message = ""
        self.score = 0.0
        self.best = ""               # id des am besten passenden Todesbilds
        self.last_frame = 0.0
        self.last_hit = 0.0
        self._streak = 0
        self._armed = True

    @property
    def conf(self) -> dict:
        return self.counter.conf["auto"]

    def wanted(self) -> bool:
        """Läuft die Erkennung? Bei aktivem Zählen, oder solange das Dashboard die Live-Anzeige zeigt."""
        counting = bool(self.counter.conf.get("enabled") and self.conf.get("enabled"))
        return counting or time.time() < self.watch_until

    def counting(self) -> bool:
        return bool(self.counter.conf.get("enabled") and self.conf.get("enabled"))

    def watch(self) -> None:
        """Live-Anzeige im Dashboard offen: ein paar Sekunden lang prüfen (ohne zu zählen)."""
        self.watch_until = time.time() + WATCH_LEASE
        self.start()

    def start(self) -> None:
        if not self.wanted():
            return
        if self._task and not self._task.done():
            self._wake.set()
            return
        try:
            self._task = asyncio.get_running_loop().create_task(self._run())
        except RuntimeError:
            self._task = None

    def wake(self) -> None:
        self._wake.set()
        self.start()

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._task = None
        await self.obs.close()
        self.status, self.message, self.score = "off", "", 0.0

    @property
    def running(self) -> bool:
        return bool(self._task and not self._task.done())

    def state(self) -> dict:
        return {"status": self.status if self.running else "off", "message": self.message,
                "score": round(self.score, 3), "best": self.best, "counting": self.counting(),
                "last_frame": self.last_frame, "last_hit": self.last_hit, "connected": self.obs.connected}

    async def _sleep(self, seconds: float) -> None:
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def evaluate(self, score: float, now: float) -> bool:
        """Treffer-Logik: ``frames`` Bilder in Folge über der Schwelle, danach Pause
        (``cooldown``) und erst wieder scharf, wenn der Wert deutlich gefallen ist."""
        c = self.conf
        threshold = _clamp_int(c.get("threshold"), 40, 99, 75) / 100
        frames = _clamp_int(c.get("frames"), 1, 10, 2)
        cooldown = _clamp_int(c.get("cooldown"), 3, 300, 20)
        if score < threshold - REARM_GAP:
            self._armed = True
        if score >= threshold:
            self._streak += 1
        else:
            self._streak = 0
        if self._armed and self._streak >= frames and now - self.last_hit >= cooldown:
            self._armed = False
            self._streak = 0
            self.last_hit = now
            return True
        return False

    async def _run(self) -> None:
        from . import vision   # Pillow erst laden, wenn die Erkennung wirklich läuft
        try:
            while self.wanted():
                c = self.conf
                interval = 1.0 / _clamp_int(c.get("fps"), 1, 10, 3)
                templates = self.counter.templates()
                source = (c.get("source") or "").strip()
                if not source:
                    self.status, self.message, self.score = "idle", "Noch keine OBS-Quelle gewählt.", 0.0
                    await self._sleep(2)
                    continue
                if not templates:
                    self.status, self.score = "idle", 0.0
                    self.message = f"Für {game_label(self.counter.game)} gibt es noch kein Todesbild."
                    await self._sleep(2)
                    continue
                try:
                    if not self.obs.connected:
                        self.status, self.message = "connecting", "Verbinde mit OBS …"
                    data = await self.obs.screenshot(source, DETECT_WIDTH)
                    img = vision.decode(data)
                    best, best_id = 0.0, ""
                    for t in templates:
                        s = vision.match(img, t)
                        if s > best:
                            best, best_id = s, t.get("id", "")
                    now = time.time()
                    self.score, self.best, self.last_frame = best, best_id, now
                    self.status, self.message = "watching", ""
                    if self.evaluate(best, now) and self.counting():
                        result = self.counter.add(1, "auto", score=best)
                        self.counter.notify(result, 1)
                except obs_mod.OBSError as e:
                    if self.status != "error" or self.message != str(e):
                        log.warning("Tod-Erkennung: %s", e)
                    self.status, self.message, self.score = "error", str(e), 0.0
                    await self.obs.close()
                    await self._sleep(ERROR_BACKOFF)
                    continue
                except Exception as e:  # noqa: BLE001
                    log.exception("Tod-Erkennung: unerwarteter Fehler")
                    self.status, self.message, self.score = "error", f"Unerwarteter Fehler: {e}", 0.0
                    await self._sleep(ERROR_BACKOFF)
                    continue
                await asyncio.sleep(interval)
        finally:
            if not self.wanted():
                self.status, self.score = "off", 0.0
                await self.obs.close()
