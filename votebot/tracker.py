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
PRESENCE_EVERY = 300       # Spielwechsel erkennen: so oft die PSN-Präsenz prüfen (Sekunden)
# Offline nicht abfragen: so lange nach Streamende fragt Tally noch weiter (Trophäen,
# die kurz nach dem Stream synchronisieren, kommen so noch an).
OFFLINE_GRACE = 10 * 60
OFFLINE_RECHECK = 60       # so oft schaut die pausierte Schleife, ob der Stream wieder läuft
MANUAL_COOLDOWN = 10       # Sekunden zwischen zwei Klicks auf „Jetzt abfragen“ / „Was spiele ich?“
TYPE_LABEL = {"platinum": "Platin", "gold": "Gold", "silver": "Silber", "bronze": "Bronze"}
TYPE_ORDER = {"platinum": 0, "gold": 1, "silver": 2, "bronze": 3}

DEFAULT_OVERLAY = {"layout": "card", "recent": 3, "popup": True, "popup_seconds": 7, "scale": 100, "transparent": False,
                   # Seltene Trophäen (unter rare_percent % der Spieler) groß hervorheben; 0 = aus.
                   "rare_percent": 5,
                   # Platin-Feier: Vollbild-Quelle /overlay/platinum, Ton dort, Nachricht im Chat.
                   "platinum_fx": True, "platinum_sound": True, "platinum_chat": True}
# Profil-Overlay: Gesamtstand des Streamers (Level, Trophäen je Typ).
PROFILE_EVERY = 300        # so oft holt Tally den Gesamtstand neu (Sekunden), 1 Anfrage
DEFAULT_PROFILE_OVERLAY = {"layout": "card", "avatar": True, "level": True, "total": True, "completion": True,
                           "transparent": False, "scale": 100}
SWITCH_MODES = ("ask", "auto", "off")   # Spielwechsel: nachfragen, selbst umstellen, aus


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
        self._clicks: dict[str, float] = {}  # Knopf -> Zeitpunkt (monotonic) der letzten Abfrage
        # Spielwechsel erkennen (PSN-Präsenz, nur PS4/PS5)
        self.detected: dict | None = None   # anderes Spiel läuft gerade -> Vorschlag im Dashboard
        self.presence_error = ""
        # monotonic der letzten Präsenz-Prüfung; -inf = „nie“ (0.0 hieße auf einem frisch
        # gestarteten Rechner, dessen monotonic-Uhr erst bei ein paar Sekunden steht, „gerade eben“).
        self._presence_at = float("-inf")
        self._dismissed = ""                # np_id, das der Streamer abgelehnt hat
        self._title_ids: dict[str, dict | None] = {}  # Spiel-ID (PPSA…/CUSA…) -> Trophäenliste
        # Wird bei jeder echten neuen Trophäe aufgerufen (z. B. Chat-Nachricht bei Platin).
        self.on_trophy = None               # (event: dict, title: dict) -> None
        # Läuft der Stream gerade? (True/False/None = unbekannt; liefert die Stream-Überwachung)
        self.stream_live = lambda: None
        # Seit wann ist der Stream aus? (Sekunden; None = live oder unbekannt)
        self.stream_offline_for = lambda: None
        self._idle_task: asyncio.Task | None = None
        self._idle_wake = asyncio.Event()
        # Profil-Overlay
        self.profile: dict | None = None    # Gesamtstand (Level, Trophäen) des verfolgten Kontos
        self.profile_seq = 0                # steigt, wenn sich der Stand ändert (fürs Overlay)
        self.profile_error = ""
        self._profile_at = 0.0              # monotonic: letzter Abruf
        self._profile_task: asyncio.Task | None = None
        self._ident: tuple[str, dict] = ("", {})   # (PSN-ID, {online_id, avatar})

    # --- Einstellungen ------------------------------------------------------
    @property
    def conf(self) -> dict:
        c = self.cfg.setdefault("trophy_tracker", {})
        c.setdefault("title", None)
        c.setdefault("active", False)
        c.setdefault("poll_seconds", DEFAULT_POLL)
        c.setdefault("track_online_id", "")
        c.setdefault("auto_switch", "ask")
        c.setdefault("only_live", True)     # offline keine PSN-Anfragen
        c.setdefault("profile_overlay", dict(DEFAULT_PROFILE_OVERLAY))
        for k, v in DEFAULT_PROFILE_OVERLAY.items():
            c["profile_overlay"].setdefault(k, v)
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
            self._event(t, marks[key], manual=True, rate=self.earned.get(trophy_id, {}).get("rate"))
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
        self.detected, self._dismissed = None, ""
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
        self.detected, self._dismissed = None, ""
        self.stop()

    def set_active(self, on: bool) -> None:
        self.conf["active"] = bool(on) and bool(self.title)
        self._save(self.cfg)
        if self.conf["active"]:
            self.start()
        else:
            self.stop()

    # --- Abfragen -----------------------------------------------------------
    def cooldown(self, key: str, seconds: float = MANUAL_COOLDOWN) -> None:
        """Knöpfe im Dashboard bremsen, damit Klick-Serien PSN nicht fluten."""
        now = time.monotonic()
        left = self._clicks.get(key, -1e9) + seconds - now
        if left > 0:
            raise ValueError(f"Bitte kurz warten: erneut möglich in {int(left + 0.999)} s "
                             "(schützt dein PSN-Konto vor zu vielen Anfragen).")
        self._clicks[key] = now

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
                self._event(t, e.get("earned_at") or _now_iso(), rate=e.get("rate"))
        if len(marks) != marks_before:
            # PSN kennt abgehakte Trophäen jetzt selbst: Haken sind erledigt.
            if not marks:
                self.manual.pop(title["np_id"], None)
            self._store_manual()
        self.earned = fresh
        self.last_sync = time.time()
        self.error = ""
        got = sum(1 for e in fresh.values() if e.get("earned"))
        log.debug("Trophy-Tracker: %s abgefragt - %d/%d Trophäen, %s.", title["name"], got, len(self.trophies),
                  f"{len(new)} neu" if new else "nichts Neues")
        for t in new:
            log.info("🏆 Neue Trophäe: %s (%s) – %s", t["name"], TYPE_LABEL.get(t["type"], t["type"]),
                     title["name"])
        if new:
            self.profile_soon(force=True)   # Gesamtstand im Profil-Overlay gleich nachziehen
        return new

    # --- Profil-Overlay ------------------------------------------------------------
    def _profile_stale(self) -> bool:
        if not self.profile:
            return True
        if self.paused_offline():
            return False        # offline: letzten Stand zeigen, keine Anfragen
        return time.monotonic() - self._profile_at >= PROFILE_EVERY

    def profile_soon(self, force: bool = False) -> None:
        """Gesamtstand im Hintergrund holen (wenn veraltet oder ``force``)."""
        if not self.psn.linked or (self._profile_task and not self._profile_task.done()):
            return
        if not force and not self._profile_stale():
            return
        try:
            self._profile_task = asyncio.get_running_loop().create_task(self.refresh_profile())
        except RuntimeError:
            self._profile_task = None

    async def refresh_profile(self) -> dict | None:
        """Gesamtstand des verfolgten Kontos holen: 1 Anfrage, beim ersten Mal (oder
        nach Wechsel der PSN-ID) eine zweite für Name und Profilbild."""
        self._profile_at = time.monotonic()
        try:
            acc = await self.account()
            summary = await self.psn.trophy_summary(acc)
            online = (self.conf.get("track_online_id") or self.psn.conf.get("login_online_id") or "").strip()
            if online and self._ident[0] != online.lower():
                try:
                    prof = await self.psn.profile(online)
                    self._ident = (online.lower(), {"online_id": prof["online_id"], "avatar": prof.get("avatar", "")})
                except psn.PSNError:
                    self._ident = (online.lower(), {"online_id": online, "avatar": ""})
        except psn.PSNError as e:
            self.profile_error = str(e)
            log.debug("Profil-Overlay: Stand nicht abrufbar: %s", e)
            return self.profile
        earned = summary["earned"]
        completion = (self.profile or {}).get("completion")
        if self.conf["profile_overlay"].get("completion", True):
            completion = await self._completion(acc, completion)
        new = {**self._ident[1], "level": summary["level"], "progress": summary["progress"],
               "earned": earned, "total": sum(earned.values()), "completion": completion, "updated": time.time()}
        old = self.profile or {}
        if (old.get("earned"), old.get("level"), old.get("progress"), old.get("completion")) != \
                (earned, new["level"], new["progress"], completion):
            self.profile_seq += 1
        self.profile, self.profile_error = new, ""
        return new

    async def _completion(self, acc: str, fallback: float | None) -> float | None:
        """Ø-Completion über alle Spiele mit Trophäenliste (wie bei PSNProfiles):
        Mittelwert des Fortschritts je Spiel. Kostet 1 Anfrage je 800 Spiele."""
        try:
            titles = await self.psn.trophy_titles(acc)
        except psn.PSNRateLimit:
            raise
        except psn.PSNError:
            return fallback
        if acc == await self.account():
            self._titles = (time.time(), acc, titles)   # „Spiel wählen“ profitiert gleich mit
        return round(sum(t["progress"] for t in titles) / len(titles), 2) if titles else None

    def test_profile(self) -> None:
        """Vorschau: eine Gold-Trophäe mehr (nur im Overlay, bis zum nächsten echten Abruf)."""
        p = self.profile or {"online_id": self.psn.conf.get("login_online_id") or "Streamer", "avatar": "",
                             "level": 1, "progress": 0, "earned": {t: 0 for t in psn.TYPES}, "total": 0,
                             "completion": None}
        earned = {**p["earned"], "gold": p["earned"].get("gold", 0) + 1}
        self.profile = {**p, "earned": earned, "total": sum(earned.values()), "progress": min(99, p["progress"] + 7)}
        self.profile_seq += 1

    def profile_overlay(self) -> dict:
        """Stand fürs Profil-Overlay; stößt bei Bedarf im Hintergrund einen Abruf an."""
        self.profile_soon()
        return {"settings": self.conf["profile_overlay"], "profile": self.profile,
                "seq": self.profile_seq, "linked": self.psn.linked, "error": self.profile_error}

    def _event(self, t: dict, at: str, manual: bool = False, rate: float | None = None, test: bool = False) -> None:
        self.seq += 1
        event = {"seq": self.seq, "np_id": (self.title or {}).get("np_id", ""), "id": t["id"],
                 "name": t["name"], "detail": t["detail"], "type": t["type"], "icon": t["icon"],
                 "rate": rate, "at": at, "manual": manual, "test": test, "ts": time.time()}
        self.events.append(event)
        if not test and self.on_trophy:
            try:
                self.on_trophy(event, self.title or {})
            except Exception:  # noqa: BLE001
                log.exception("Trophy-Tracker: Fehler beim Melden der Trophäe")

    def is_rare(self, rate: float | None) -> bool:
        limit = float(self.conf["overlay"].get("rare_percent") or 0)
        return rate is not None and limit > 0 and rate <= limit

    def test_event(self) -> None:
        """Beispiel-Einblendung fürs Overlay (zählt nicht als erhaltene Trophäe).
        Zeigt eine schon erhaltene Trophäe, damit nichts gespoilert wird."""
        if not self.trophies:
            raise ValueError("Bitte zuerst ein Spiel auswählen.")
        rows = self._rows()
        pick = next((r for r in rows if r["earned"]), None) or next(
            (r for r in sorted(rows, key=lambda r: TYPE_ORDER.get(r["type"], 9)) if not r["hidden"]), rows[0])
        self._event(pick, _now_iso(), manual=True, rate=pick.get("rate"), test=True)

    def test_rare(self) -> None:
        """Beispiel einer seltenen Trophäe (Seltenheit wird nur für den Test gesetzt)."""
        if not self.trophies:
            raise ValueError("Bitte zuerst ein Spiel auswählen.")
        rows = self._rows()
        pick = next((r for r in rows if r["earned"] and r["type"] != "platinum"), None) or next(
            (r for r in rows if not r["hidden"] and r["type"] != "platinum"), rows[0])
        limit = float(self.conf["overlay"].get("rare_percent") or 5)
        self._event(pick, _now_iso(), manual=True, rate=round(min(limit, 5) * 0.42, 1), test=True)

    def test_platinum(self) -> None:
        """Beispiel der Platin-Feier. Verrät nichts: Name/Bild nur, wenn die
        Platin schon erhalten ist, sonst eine neutrale Beispiel-Platin."""
        if not self.title:
            raise ValueError("Bitte zuerst ein Spiel auswählen.")
        plat = next((r for r in self._rows() if r["type"] == "platinum"), None)
        if plat and plat["earned"]:
            t = plat
        else:
            t = {"id": -1, "name": "Beispiel-Platin", "detail": "So sieht die Feier aus, wenn die Platin fällt.",
                 "type": "platinum", "icon": ""}
        self._event(t, _now_iso(), manual=True, rate=(plat or {}).get("rate"), test=True)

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

    def paused_offline(self) -> bool:
        """Offline-Pause: Stream ist (laut Twitch) seit über OFFLINE_GRACE aus.
        Ohne verbundenen Streamer-Account ist der Status unbekannt -> keine Pause."""
        if not self.conf.get("only_live", True) or self.stream_live() is not False:
            return False
        offline = self.stream_offline_for()
        return offline is None or offline >= OFFLINE_GRACE

    async def _run(self) -> None:
        was_paused = False
        while self.title and self.conf.get("active"):
            delay = self.interval()
            if self.paused_offline():
                if not was_paused:
                    log.info("Trophy-Tracker: Stream ist offline - PSN-Abfragen pausiert, bis du wieder live bist.")
                was_paused = True
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=OFFLINE_RECHECK)
                except asyncio.TimeoutError:
                    pass
                continue
            if was_paused:
                log.info("Trophy-Tracker: Stream läuft wieder - PSN-Abfragen laufen weiter.")
                was_paused = False
            try:
                await self.sync()
                if time.monotonic() - self._presence_at >= PRESENCE_EVERY:
                    await self.check_playing()
            except psn.PSNRateLimit as e:
                log.warning("Trophy-Tracker: %s", e)
                delay = max(delay, e.retry_after)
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

    # --- Spielwechsel erkennen ---------------------------------------------------
    async def check_playing(self, allow_auto: bool = True) -> dict | None:
        """Fragt per PSN-Präsenz, welches Spiel gerade läuft (nur PS4/PS5). Läuft
        ein anderes als das gewählte, wird es vorgeschlagen bzw. (Automatik)
        direkt übernommen. Fehler hier stören den Tracker nicht."""
        mode = self.conf.get("auto_switch")
        self._presence_at = time.monotonic()
        if mode not in ("ask", "auto"):
            self.detected = None
            return None
        try:
            acc = await self.account()
            playing = await self.psn.now_playing(acc)
            found = None
            for g in playing:
                tid = g.get("title_id") or ""
                if not tid:
                    continue
                if tid not in self._title_ids:
                    self._title_ids[tid] = await self.psn.title_for_game(acc, tid)
                if self._title_ids[tid]:
                    found = self._title_ids[tid]
                    break
            self.presence_error = ""
        except psn.PSNRateLimit:
            raise
        except psn.PSNError as e:
            self.presence_error = str(e)
            log.debug("Trophy-Tracker: Präsenz nicht lesbar: %s", e)
            return None
        current = (self.title or {}).get("np_id", "")
        log.debug("Trophy-Tracker: Präsenz - %s.", f"spielt {found['name']}" if found else
                  ("spielt " + ", ".join(g["name"] for g in playing if g.get("name")) + " (ohne Trophäenliste)"
                   if playing else "gerade kein Spiel"))
        if not found or found["np_id"] == current:
            self.detected = None
            if found:
                self._dismissed = ""   # wieder beim gewählten Spiel: neue Wechsel wieder melden
            return None
        if found["np_id"] == self._dismissed:
            return None
        if mode == "auto" and allow_auto:
            log.info("Trophy-Tracker: Spielwechsel erkannt, stelle um auf %s.", found["name"])
            self.detected = None
            await self.select(found)
            return found
        if not self.detected or self.detected["np_id"] != found["np_id"]:
            log.info("Trophy-Tracker: Laut PSN läuft gerade %s - im Dashboard übernehmen?", found["name"])
        self.detected = found
        return found

    # Ohne gewähltes Spiel (oder bei pausiertem Tracker) läuft die Schleife oben
    # nicht. Damit Tally das Spiel trotzdem erkennt, schaut diese kleine Schleife
    # nach - aber nur, solange der Stream läuft (keine PSN-Anfragen offline).
    def start_idle(self) -> None:
        if self._idle_task is None or self._idle_task.done():
            try:
                self._idle_task = asyncio.get_running_loop().create_task(self._idle_loop(), name="tally-tracker-idle")
            except RuntimeError:
                self._idle_task = None

    async def stop_idle(self) -> None:
        if self._idle_task:
            self._idle_task.cancel()
            try:
                await self._idle_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._idle_task = None

    def presence_soon(self) -> None:
        """Gleich nachsehen (z. B. wenn der Stream gerade live gegangen ist)."""
        self._presence_at = float("-inf")
        self._idle_wake.set()
        if self.running:
            self._wake.set()

    async def idle_check(self) -> dict | None:
        """Ein Durchlauf der Leerlauf-Erkennung (eigene Methode, damit testbar)."""
        if self.running or not self.psn.linked or self.conf.get("auto_switch") == "off":
            return None
        if self.stream_live() is not True:
            if not self.title:
                self.detected = None   # Stream vorbei: alter Vorschlag ist hinfällig
            return None
        if time.monotonic() - self._presence_at < PRESENCE_EVERY:
            return None
        # Ohne Spiel darf die Automatik direkt übernehmen; ist ein Spiel gewählt,
        # aber der Tracker pausiert, nur vorschlagen.
        return await self.check_playing(allow_auto=not self.title)

    async def _idle_loop(self) -> None:
        while True:
            try:
                await self.idle_check()
            except asyncio.CancelledError:
                raise
            except psn.PSNError as e:
                log.debug("Trophy-Tracker: Spielerkennung im Leerlauf: %s", e)
            except Exception:  # noqa: BLE001
                log.exception("Trophy-Tracker: Fehler bei der Spielerkennung im Leerlauf")
            self._idle_wake.clear()
            try:
                await asyncio.wait_for(self._idle_wake.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass

    async def answer_detected(self, accept: bool) -> None:
        found = self.detected
        if not found:
            raise ValueError("Es wurde kein anderes Spiel erkannt.")
        self.detected = None
        if accept:
            await self.select(found)
        else:
            self._dismissed = found["np_id"]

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
            "only_live": bool(self.conf.get("only_live", True)),
            "paused_offline": bool(self.title and self.conf.get("active") and self.paused_offline()),
            "last_sync": self.last_sync,
            "error": self.error,
            "budget": self.psn.budget(),
            "token": self.psn.token_status(),
            "auto_switch": self.conf.get("auto_switch", "ask"),
            "detected": ({**self.detected, "platform_label": psn.platform_label(self.detected.get("platform"))}
                         if self.detected else None),
            "presence_error": self.presence_error,
            "groups": self.groups,
            "trophies": rows,
            "summary": self._summary(rows),
            "overlay": self.conf["overlay"],
            "profile_overlay": self.conf["profile_overlay"],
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
            "events": [{**{k: e[k] for k in ("seq", "name", "detail", "type", "icon", "rate")},
                        "rare": self.is_rare(e.get("rate")), "test": bool(e.get("test"))}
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
