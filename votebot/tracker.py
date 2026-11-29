"""Trophy-Tracker: verfolgt die Trophäen des Streamers im aktuell gespielten Spiel.

Der Streamer wählt im Dashboard ein Spiel aus seiner PSN-Trophäenliste. Tally
lädt dann alle Trophäen des Spiels und fragt in festen Abständen bei PSN nach,
welche schon erhalten sind. Neue Trophäen landen als Ereignis im Log und im
OBS-Overlay (``/overlay/trophies``), das sie kurz groß einblendet.

PS3 und PS Vita synchronisieren Trophäen nicht live (siehe ``psn``). Für diese
Spiele kann der Streamer Trophäen im Dashboard von Hand abhaken; sobald die
Konsole synchronisiert und PSN die Trophäe kennt, ersetzt der PSN-Stand den
Haken. Die Haken liegen in ``trophy_manual.json`` im Datenordner.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import time
from collections import deque

from . import psn
from .logging_setup import get_logger

log = get_logger("votebot.tracker")

DEFAULT_POLL = 30          # Sekunden zwischen zwei Abfragen (PS4/PS5)
LEGACY_POLL = 120          # PS3/Vita: ändert sich nur beim Sync, seltener fragen
MIN_POLL, MAX_POLL = 15, 600
ERROR_BACKOFF = 120        # nach einem Fehler so lange warten
AUTH_BACKOFF = 900         # Anmeldung abgelaufen: selten nachfragen, bis neu verbunden
EVENT_KEEP = 50
TITLES_TTL = 60.0
TYPE_LABEL = {"platinum": "Platin", "gold": "Gold", "silver": "Silber", "bronze": "Bronze"}
TYPE_ORDER = {"platinum": 0, "gold": 1, "silver": 2, "bronze": 3}

DEFAULT_OVERLAY = {"layout": "card", "recent": 3, "popup": True, "popup_seconds": 7, "scale": 100}


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TrophyTracker:
    def __init__(self, cfg: dict, client: psn.PSNClient, save, manual_file: str) -> None:
        self.cfg = cfg
        self.psn = client
        self._save = save
        self.manual_file = manual_file
        self.manual: dict[str, dict[str, str]] = self._load_manual()
        self.trophies: list[dict] = []      # Definitionen des gewählten Spiels
        self.groups: dict[str, str] = {}
        self.earned: dict[int, dict] = {}   # PSN-Stand je Trophäe
        self.loaded_for = ""                # np_id, zu dem trophies/earned gehören
        self.events: deque = deque(maxlen=EVENT_KEEP)
        self.seq = 0
        self.last_sync = 0.0
        self.error = ""
        self.syncing = False
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._titles: tuple[float, str, list] = (0.0, "", [])

    # --- Einstellungen ------------------------------------------------------
    @property
    def conf(self) -> dict:
        c = self.cfg.setdefault("trophy_tracker", {})
        c.setdefault("title", None)
        c.setdefault("active", False)
        c.setdefault("poll_seconds", DEFAULT_POLL)
        c.setdefault("track_online_id", "")
        c.setdefault("overlay", dict(DEFAULT_OVERLAY))
        for k, v in DEFAULT_OVERLAY.items():
            c["overlay"].setdefault(k, v)
        return c

    @property
    def title(self) -> dict | None:
        return self.conf.get("title")

    @property
    def legacy(self) -> bool:
        return bool(self.title) and psn.is_legacy(self.title.get("platform"))

    def interval(self) -> int:
        base = int(self.conf.get("poll_seconds") or DEFAULT_POLL)
        base = max(MIN_POLL, min(MAX_POLL, base))
        return max(base, LEGACY_POLL) if self.legacy else base

    # --- Von Hand abgehakt (PS3/Vita) ---------------------------------------
    def _load_manual(self) -> dict:
        try:
            with open(self.manual_file, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _store_manual(self) -> None:
        tmp = self.manual_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.manual, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.manual_file)

    def _manual_for(self) -> dict[str, str]:
        return self.manual.get((self.title or {}).get("np_id", ""), {})

    def mark(self, trophy_id: int, on: bool) -> None:
        """Trophäe von Hand als erhalten markieren (oder den Haken entfernen)."""
        if not self.title:
            raise ValueError("Kein Spiel ausgewählt.")
        t = self._trophy(trophy_id)
        if not t:
            raise ValueError("Diese Trophäe gibt es in dem Spiel nicht.")
        if self.earned.get(trophy_id, {}).get("earned"):
            raise ValueError("Diese Trophäe hat PSN schon als erhalten gemeldet.")
        np_id = self.title["np_id"]
        marks = self.manual.setdefault(np_id, {})
        key = str(trophy_id)
        if on and key not in marks:
            marks[key] = _now_iso()
            self._event(t, marks[key], manual=True)
            log.info("🏆 Trophäe von Hand abgehakt: %s (%s)", t["name"], TYPE_LABEL.get(t["type"], t["type"]))
        elif not on and key in marks:
            del marks[key]
            # Ereignis zurücknehmen, damit das Overlay es nicht mehr zeigt.
            self.events = deque((e for e in self.events if not (e["np_id"] == np_id and e["id"] == trophy_id)),
                                maxlen=EVENT_KEEP)
        if not marks:
            self.manual.pop(np_id, None)
        self._store_manual()

    # --- Spiel wählen ---------------------------------------------------------
    async def account(self) -> str:
        return await self.psn.account_id(self.conf.get("track_online_id"))

    async def titles(self, fresh: bool = False) -> list[dict]:
        acc = await self.account()
        ts, cached_acc, data = self._titles
        if not fresh and cached_acc == acc and time.time() - ts < TITLES_TTL:
            return data
        data = await self.psn.trophy_titles(acc)
        self._titles = (time.time(), acc, data)
        return data

    async def select(self, title: dict) -> None:
        """Spiel übernehmen, Trophäen laden und das Tracking starten."""
        np_id = (title.get("np_id") or "").strip().upper()
        if not np_id.startswith("NPWR") or len(np_id) < 12:
            raise ValueError("Ungültige Trophäenlisten-ID (sie beginnt mit NPWR, z. B. NPWR12345_00).")
        platform = title.get("platform") or "PS4"
        chosen = {
            "np_id": np_id,
            "service": title.get("service") or psn.service_for(platform),
            "name": (title.get("name") or "").strip()[:200],
            "icon": title.get("icon") or "",
            "platform": platform,
        }
        trophies, groups = await self.psn.title_definitions(np_id, chosen["service"])
        if not trophies:
            raise ValueError("PSN liefert für diese Liste keine Trophäen (ID oder Plattform falsch?).")
        if not chosen["name"]:
            chosen["name"] = groups.get("default") or np_id
        self.conf["title"] = chosen
        self.conf["active"] = True
        self._save(self.cfg)
        self.trophies, self.groups = trophies, groups
        self.earned, self.loaded_for = {}, np_id
        self.events.clear()
        self.error = ""
        log.info("Trophy-Tracker: %s (%s) gewählt, %d Trophäen.", chosen["name"],
                 psn.platform_label(platform), len(trophies))
        await self.sync(announce=False)
        self.start()

    def clear(self) -> None:
        self.conf["title"] = None
        self.conf["active"] = False
        self._save(self.cfg)
        self.trophies, self.groups, self.earned, self.loaded_for = [], {}, {}, ""
        self.events.clear()
        self.error = ""
        self.stop()

    def set_active(self, on: bool) -> None:
        self.conf["active"] = bool(on) and bool(self.title)
        self._save(self.cfg)
        if self.conf["active"]:
            self.start()
        else:
            self.stop()

    # --- Abfragen -----------------------------------------------------------
    async def sync(self, announce: bool = True) -> list[dict]:
        """Einmal bei PSN nachfragen. Gibt die neu erhaltenen Trophäen zurück."""
        title = self.title
        if not title:
            return []
        self.syncing = True
        try:
            if self.loaded_for != title["np_id"] or not self.trophies:
                self.trophies, self.groups = await self.psn.title_definitions(title["np_id"], title["service"])
                self.earned, self.loaded_for = {}, title["np_id"]
                announce = False   # erster Stand nach dem Laden: nichts „neu“ melden
            acc = await self.account()
            fresh = await self.psn.earned(acc, title["np_id"], title["service"])
        except psn.PSNError as e:
            self.error = str(e)
            raise
        finally:
            self.syncing = False
        new: list[dict] = []
        before = {i for i, e in self.earned.items() if e.get("earned")}
        marks = self.manual.get(title["np_id"], {})
        marks_before = len(marks)
        for tid, e in fresh.items():
            if not e.get("earned") or tid in before:
                continue
            t = self._trophy(tid)
            if not t:
                continue
            was_marked = marks.pop(str(tid), None) is not None
            if announce and not was_marked:
                new.append(t)
                self._event(t, e.get("earned_at") or _now_iso())
        if len(marks) != marks_before:
            # PSN kennt abgehakte Trophäen jetzt selbst: Haken sind erledigt.
            if not marks:
                self.manual.pop(title["np_id"], None)
            self._store_manual()
        self.earned = fresh
        self.last_sync = time.time()
        self.error = ""
        for t in new:
            log.info("🏆 Neue Trophäe: %s (%s) – %s", t["name"], TYPE_LABEL.get(t["type"], t["type"]),
                     title["name"])
        return new

    def _event(self, t: dict, at: str, manual: bool = False) -> None:
        self.seq += 1
        self.events.append({"seq": self.seq, "np_id": (self.title or {}).get("np_id", ""), "id": t["id"],
                            "name": t["name"], "detail": t["detail"], "type": t["type"], "icon": t["icon"],
                            "at": at, "manual": manual, "ts": time.time()})

    def test_event(self) -> None:
        """Beispiel-Einblendung fürs Overlay (zählt nicht als erhaltene Trophäe).
        Zeigt eine schon erhaltene Trophäe, damit nichts gespoilert wird."""
        if not self.trophies:
            raise ValueError("Bitte zuerst ein Spiel auswählen.")
        rows = self._rows()
        pick = next((r for r in rows if r["earned"]), None) or next(
            (r for r in sorted(rows, key=lambda r: TYPE_ORDER.get(r["type"], 9)) if not r["hidden"]), rows[0])
        self._event(pick, _now_iso(), manual=True)

    def _trophy(self, tid: int) -> dict | None:
        return next((t for t in self.trophies if t["id"] == tid), None)

    # --- Hintergrund-Schleife ------------------------------------------------
    def start(self) -> None:
        if not (self.title and self.conf.get("active")):
            return
        if self._task and not self._task.done():
            self._wake.set()
            return
        try:
            self._task = asyncio.get_running_loop().create_task(self._run())
        except RuntimeError:
            self._task = None

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None

    @property
    def running(self) -> bool:
        return bool(self._task and not self._task.done())

    async def _run(self) -> None:
        while self.title and self.conf.get("active"):
            delay = self.interval()
            try:
                await self.sync()
            except psn.PSNAuthError as e:
                log.warning("Trophy-Tracker: %s", e)
                delay = AUTH_BACKOFF
            except psn.PSNError as e:
                log.warning("Trophy-Tracker: %s", e)
                delay = max(delay, ERROR_BACKOFF)
            except Exception as e:  # noqa: BLE001
                self.error = f"Unerwarteter Fehler: {e}"
                log.exception("Trophy-Tracker: unerwarteter Fehler")
                delay = ERROR_BACKOFF
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    # --- Ansichten -----------------------------------------------------------
    def _rows(self) -> list[dict]:
        marks = self._manual_for()
        rows = []
        for t in self.trophies:
            e = self.earned.get(t["id"], {})
            psn_earned = bool(e.get("earned"))
            manual_at = marks.get(str(t["id"]))
            rows.append({**t,
                         "earned": psn_earned or bool(manual_at),
                         "source": "psn" if psn_earned else ("manual" if manual_at else ""),
                         "earned_at": e.get("earned_at") or manual_at or "",
                         "rate": e.get("rate"),
                         "progress": e.get("progress")})
        return rows

    @staticmethod
    def _summary(rows: list[dict]) -> dict:
        total = {k: 0 for k in TYPE_LABEL}
        got = {k: 0 for k in TYPE_LABEL}
        for r in rows:
            total[r["type"]] = total.get(r["type"], 0) + 1
            if r["earned"]:
                got[r["type"]] = got.get(r["type"], 0) + 1
        n, e = len(rows), sum(1 for r in rows if r["earned"])
        return {"total": total, "earned": got, "count": n, "earned_count": e,
                "percent": round(100 * e / n) if n else 0}

    def snapshot(self) -> dict:
        """Kompletter Stand fürs Dashboard."""
        rows = self._rows() if self.title and self.loaded_for == self.title["np_id"] else []
        title = self.title
        return {
            "linked": self.psn.linked,
            "login_online_id": self.psn.conf.get("login_online_id", ""),
            "track_online_id": self.conf.get("track_online_id", ""),
            "title": ({**title, "legacy": self.legacy, "platform_label": psn.platform_label(title["platform"])}
                      if title else None),
            "active": bool(self.conf.get("active")),
            "running": self.running,
            "syncing": self.syncing,
            "interval": self.interval(),
            "poll_seconds": int(self.conf.get("poll_seconds") or DEFAULT_POLL),
            "last_sync": self.last_sync,
            "error": self.error,
            "groups": self.groups,
            "trophies": rows,
            "summary": self._summary(rows),
            "overlay": self.conf["overlay"],
        }

    def overlay(self) -> dict:
        """Schlanker Stand fürs OBS-Overlay - nur erhaltene Trophäen (keine Spoiler)."""
        title = self.title
        if not title or self.loaded_for != title["np_id"]:
            return {"title": None, "seq": self.seq, "events": [], "settings": self.conf["overlay"]}
        rows = self._rows()
        got = sorted((r for r in rows if r["earned"]), key=lambda r: r["earned_at"], reverse=True)
        cutoff = time.time() - 120
        return {
            "title": {"name": title["name"], "icon": title["icon"],
                      "platform": psn.platform_label(title["platform"])},
            "summary": self._summary(rows),
            "recent": [{"name": r["name"], "type": r["type"], "icon": r["icon"]} for r in got[:5]],
            "seq": self.seq,
            "events": [{k: e[k] for k in ("seq", "name", "detail", "type", "icon")}
                       for e in self.events if e["ts"] >= cutoff],
            "settings": self.conf["overlay"],
        }

    def chat_summary(self) -> str | None:
        """Antwort für den Chat-Befehl !trophies."""
        title = self.title
        if not title or self.loaded_for != title["np_id"]:
            return None
        rows = self._rows()
        s = self._summary(rows)
        parts = [f"🏆 {title['name']} ({psn.platform_label(title['platform'])}): "
                 f"{s['earned_count']}/{s['count']} Trophäen ({s['percent']} %)"]
        if s["total"].get("platinum"):
            parts.append("Platin ✅" if s["earned"]["platinum"] else "Platin noch offen")
        last = max((r for r in rows if r["earned"]), key=lambda r: r["earned_at"], default=None)
        if last:
            parts.append(f"zuletzt: {last['name']} ({TYPE_LABEL.get(last['type'], last['type'])})")
        return " · ".join(parts)[:480]
