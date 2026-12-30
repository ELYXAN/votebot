"""Trophäenliste: alle Spiele und Trophäen eines PSN-Kontos zum Nachschlagen.

Begleiter zum Stream (Tab „Trophäenliste“): Statt sich durch die Trophäensammlung der
PS5 zu klicken, sieht der Streamer hier jedes Spiel seines Kontos mit Fortschritt und
kann pro Spiel nachsehen, welche Trophäen noch fehlen.

Sparsam mit PSN: Die Spieleliste kostet je nach Größe 1–2 Anfragen, ein Spiel beim
ersten Öffnen 3 (Trophäen, DLC-Namen, Stand des Kontos), danach nur noch den Stand.
Die Trophäen eines Spiels ändern sich nie und bleiben im Speicher; den Stand fragt
Tally erst nach ``EARNED_TTL`` Sekunden oder auf Knopfdruck neu ab.

Live (``live``): Solange die Seite eines Spiels sichtbar ist, fragt das Dashboard jede Sekunde nach
(``LIVE_EVERY``, PS3/Vita alle 2 Minuten). Das kostet je 1 Anfrage, und keine, wenn der Trophy-Tracker
dasselbe Spiel gerade selbst abgefragt hat oder ein zweites Gerät dieselbe Seite offen hat. Hat Sony
das Konto gebremst, gilt eine kleinere Grenze: Dann streckt Tally den Abstand (``psn.pace``) und lässt
``LIVE_RESERVE`` Anfragen für alles andere frei. ``live_next`` nennt den nächsten Abstand.

Schwierigkeit, Stunden und Durchgänge für Platin und 100 % kommen aus der Guide-Sammlung
von PSNP+ (``psnguides``, wie bei !platinfo und !100%info). Das Nachschlagen dauert bei großen
Listen einige Sekunden; die Spieleliste holt die Werte deshalb getrennt (``guides``) und Tally
merkt sich jedes Ergebnis, bis eine neue Fassung der Sammlung kommt. Die Guides sind englisch,
PSN liefert die Spielnamen aber deutsch („Indiana Jones und der Große Kreis“). Für die Suche
holt Tally die Spieleliste deshalb einmal zusätzlich auf Englisch und merkt sich die englischen
Namen dauerhaft (``trophy_names_en.json``); neue Anfragen gibt es nur für neue Spiele.
Auf der Seite eines Spiels stehen die Werte je Trophäengruppe (Hauptspiel, DLCs) samt Link zum
Guide. Lassen sich die deutschen DLC-Namen keinem Guide zuordnen, kostet das beim ersten Öffnen
eine weitere Anfrage für die englischen.

Trophäen lassen sich auf der Seite eines Spiels auf Englisch umschalten (``english``): die
offiziellen Texte von PSN, 1–2 Anfragen beim ersten Umschalten je Spiel, danach gemerkt.
Dieselben Texte nutzt die Google-Suche zu einer fehlenden Trophäe (``search_url``): Auf Englisch
finden sich deutlich mehr Videos und Guides.

Die Spielzeit (``playtimes``) zählt Sony je Spiel-ID (CUSA…/PPSA…) in der Spielebibliothek, nur für
PS4 und PS5. Eindeutige Namen ordnet Tally selbst der Trophäenliste zu, den Rest fragt es bei Sony
nach (5 Spiele je Anfrage) und merkt sich die Zuordnung dauerhaft (``trophy_title_ids.json``).

Nicht mehr erreichbare Trophäen kommen aus der PSNP+-Liste der Community
(``psnunobtainable``); deren Nummern zählen ab 1 in der Reihenfolge des Spiels, PSN zählt
ab 0 – Nummer n ist also Trophäe n-1. Die Spieleliste markiert betroffene Spiele schon in der
Übersicht (``warnings``); das kostet keine Anfrage an PSN.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections import OrderedDict
from urllib.parse import urlencode

from . import matching, psn, psnguides, psnregion
from .community import display_name
from .logging_setup import get_logger

log = get_logger("votebot.trophylist")

TITLES_TTL = 5 * 60        # Spieleliste fremder Konten so lange merken (eigenes Konto: Tracker-Cache)
EARNED_TTL = 2 * 60        # Stand eines Spiels so lange merken
LIVE_EVERY = 1             # Live-Ansicht: Takt in Sekunden
LIVE_LEGACY = 120          # PS3/Vita: ändert sich nur beim Sync der Konsole
LIVE_SLACK = 0.85          # Stand gilt schon knapp vor Ablauf des Takts als alt (Laufzeit der Abfrage)
LIVE_RESERVE = 80          # so viele PSN-Anfragen lässt die Live-Ansicht für alles andere frei
DEFS_KEEP = 300            # so viele Spiele (Trophäen + DLC-Namen) im Speicher halten
EARNED_KEEP = 60
PLAY_TTL = 5 * 60          # Spielzeiten so lange merken
PLAY_STEP = 5              # Anfragen für die Zuordnung je Aufruf, danach zeigt das Dashboard den Zwischenstand
PLAY_RESERVE = 120         # so viele PSN-Anfragen bleiben dabei für Tracker und Trophäen frei
EN_RETRY = 6 * 3600        # englische Namen fehlen weiter: frühestens dann erneut fragen
TYPES = ("platinum", "gold", "silver", "bronze")
PLATFORM_NAME = {"PSVITA": "Vita"}


class TrophyList:
    def __init__(self, tracker, unobtainable=None, shutdowns=None, guides=None, names_file: str | None = None,
                 ids_file: str | None = None) -> None:
        self.tracker = tracker
        self.guides = guides
        self.names_file = names_file
        self.ids_file = ids_file
        self._title_ids: dict[str, list[str]] = self._load_title_ids()   # Spiel-ID -> NP-IDs ([] = ohne Trophäen)
        self._no_list: dict[tuple[str, str], float] = {}     # (Konto, Spiel-ID) ohne Liste -> wann gefragt
        self._library: dict[str, tuple[float, list[dict]]] = {}
        self._play_lock = asyncio.Lock()
        self._en: dict[str, str] = self._load_names()       # NP-ID -> englischer Spielname
        self._en_asked: dict[str, float] = {}                # Konto -> wann zuletzt englisch gefragt
        self._guide_cache: dict[tuple[str, str], tuple] = {}     # (GameGuides, Kurzform) oder (None, None)
        self._en_groups: OrderedDict[str, dict[str, str]] = OrderedDict()   # NP-ID -> englische DLC-Namen
        self._en_trophies: OrderedDict[str, dict[int, dict]] = OrderedDict()   # NP-ID -> englische Trophäentexte
        self._guide_version = 0.0
        self.unobtainable = unobtainable
        self.region = lambda np_id: ""      # bekannte Region einer Liste (setzt die App), "" = unbekannt
        self.shutdowns = shutdowns
        self._titles: dict[str, tuple[float, list[dict]]] = {}
        self._defs: OrderedDict[str, tuple[list[dict], dict[str, str]]] = OrderedDict()
        self._earned: OrderedDict[tuple[str, str], tuple[float, dict[int, dict]]] = OrderedDict()

    @property
    def psn(self) -> psn.PSNClient:
        return self.tracker.psn

    def _own(self, online_id: str) -> bool:
        online_id = (online_id or "").strip().lower()
        return not online_id or online_id == (self.tracker.conf.get("track_online_id") or "").strip().lower() \
            or (not self.tracker.conf.get("track_online_id")
                and online_id == (self.psn.conf.get("login_online_id") or "").lower())

    def default_online_id(self) -> str:
        return (self.tracker.conf.get("track_online_id") or self.psn.conf.get("login_online_id") or "").strip()

    async def _account(self, online_id: str) -> str:
        if self._own(online_id):
            return await self.tracker.account()
        return await self.psn.account_id(online_id)

    # --- Spieleliste ----------------------------------------------------------
    async def titles(self, online_id: str = "", fresh: bool = False) -> dict:
        online_id = (online_id or "").strip()[:16]
        if fresh:
            self.tracker.cooldown("list-titles")
        if self._own(online_id):
            titles = await self.tracker.titles(fresh)
            shown = self.default_online_id()
        else:
            acc = await self.psn.account_id(online_id)
            ts, data = self._titles.get(acc, (0.0, []))
            if fresh or time.time() - ts >= TITLES_TTL:
                data = await self.psn.trophy_titles(acc)
                self._titles[acc] = (time.time(), data)
            titles, shown = data, online_id
        return {"online_id": shown, "own": self._own(online_id), "titles": titles,
                "summary": self.summary(titles)}

    async def warnings(self, titles: list[dict]) -> dict[str, dict]:
        """Je NP-ID, was in der Spieleliste markiert wird: nicht mehr erreichbare Trophäen
        (``unobtainable``) und angekündigte Server-Abschaltung (``shutdown``)."""
        await asyncio.gather(self._ensure(self.unobtainable), self._ensure(self.shutdowns))

        def work() -> dict[str, dict]:
            out = {}
            for t in titles:
                name, platform, np_id = t.get("name") or "", t.get("platform") or "", t["np_id"]
                lost, shut = self._lost(name, platform, np_id), self.shutdown(name, platform, np_id)
                rec = {}
                if lost["whole"] or lost["ids"]:
                    rec["unobtainable"] = self._lost_info(lost)
                if shut:
                    rec["shutdown"] = shut
                if rec:
                    out[np_id] = rec
            return out
        return await asyncio.to_thread(work)

    @staticmethod
    def summary(titles: list[dict]) -> dict:
        """Gesamtstand über alle Spiele: Trophäen je Typ, offene, Platins, fertige Spiele."""
        earned = {k: sum(int((t.get("earned") or {}).get(k) or 0) for t in titles) for k in TYPES}
        defined = {k: sum(int((t.get("defined") or {}).get(k) or 0) for t in titles) for k in TYPES}
        n_earned, n_defined = sum(earned.values()), sum(defined.values())
        return {"games": len(titles), "earned": earned, "defined": defined,
                "earned_count": n_earned, "count": n_defined, "open": n_defined - n_earned,
                "complete": sum(1 for t in titles if int(t.get("progress") or 0) >= 100),
                "started": sum(1 for t in titles if sum((t.get("earned") or {}).values() or [0]))}

    # --- Spielzeit --------------------------------------------------------------
    def _load_title_ids(self) -> dict[str, list[str]]:
        if not self.ids_file:
            return {}
        try:
            with open(self.ids_file, encoding="utf-8") as f:
                data = json.load(f)
            return {str(k): [str(x) for x in v] for k, v in data.items() if isinstance(v, list)}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, AttributeError) as e:
            log.warning("Zuordnung der Spielzeiten nicht lesbar (%s), lade sie neu.", e)
            return {}

    def _save_title_ids(self) -> None:
        if not self.ids_file:
            return
        tmp = self.ids_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._title_ids, f)
        os.replace(tmp, self.ids_file)

    async def playtimes(self, online_id: str = "", fresh: bool = False) -> dict:
        """Spielzeit je NP-ID: ``{"seconds", "shared"}``; ``shared`` = Sammlung mit mehreren
        Trophäenlisten, für die Sony nur eine gemeinsame Zeit zählt. ``more``: Es sind noch Spiele
        zuzuordnen, der nächste Aufruf macht weiter."""
        if fresh:
            self.tracker.cooldown("list-playtime")
        titles = (await self.titles(online_id))["titles"]
        acc = await self._account(online_id)
        async with self._play_lock:
            ts, games = self._library.get(acc, (0.0, []))
            if fresh or time.time() - ts >= PLAY_TTL:
                try:
                    games = await self.psn.played_games(acc)
                except psn.PSNPrivateError:
                    log.info("Trophäenliste: Spielzeiten dieses Kontos sind nicht öffentlich.")
                    games = []
                self._library[acc] = (time.time(), games)
            found, todo = self._assign(acc, titles, games)
            more = False
            if todo:
                more = await self._ask_title_ids(acc, todo)
                found, todo = self._assign(acc, titles, games)
        own = {t["np_id"] for t in titles}
        out: dict[str, dict] = {}
        for g in games:
            nps = [n for n in found.get(g["title_id"], []) if n in own]
            for np_id in nps:
                rec = out.setdefault(np_id, {"seconds": 0, "shared": False})
                rec["seconds"] += g["seconds"]
                rec["shared"] = rec["shared"] or len(nps) > 1
        return {"playtimes": out, "more": more and bool(todo)}

    def _assign(self, acc: str, titles: list[dict], games: list[dict]) -> tuple[dict[str, list[str]], list[str]]:
        """Spiel-IDs den Trophäenlisten zuordnen: (Zuordnung, IDs, nach denen Sony gefragt werden muss)."""
        def key(name: str) -> str:
            return matching.normalize(display_name(name))

        found = {g["title_id"]: self._title_ids[g["title_id"]] for g in games if g["title_id"] in self._title_ids}
        for plat, prefix in (("PS4", "CUSA"), ("PS5", "PPSA")):
            lists: dict[str, list[str]] = {}
            for t in titles:
                if plat in psn.platforms(t.get("platform")):
                    lists.setdefault(key(t.get("name") or ""), []).append(t["np_id"])
            same: dict[str, list[str]] = {}
            for g in games:
                if g["title_id"].startswith(prefix):
                    same.setdefault(key(g["name"]), []).append(g["title_id"])
            for name, tids in same.items():      # nur 1:1, sonst (EU- und US-Fassung …) entscheidet Sony
                if name and len(tids) == 1 and len(lists.get(name) or []) == 1:
                    found.setdefault(tids[0], lists[name])
        done = {n for nps in found.values() for n in nps}
        missing = [t.get("platform") for t in titles if t["np_id"] not in done]
        now = time.time()
        todo = [g["title_id"] for g in games if g["title_id"] not in found
                and any(psnregion.id_fits(g["title_id"], p) for p in missing)
                and now - self._no_list.get((acc, g["title_id"]), 0.0) >= EN_RETRY]
        return found, todo

    async def _ask_title_ids(self, acc: str, todo: list[str]) -> bool:
        """Bis zu PLAY_STEP Anfragen an Sony. False = vorerst nicht weiterfragen."""
        try:
            for _ in range(PLAY_STEP):
                if not todo:
                    break
                if not self.psn.spare(1, PLAY_RESERVE):
                    return False
                chunk = todo[:psnregion.MAP_CHUNK]
                try:
                    got = await self.psn.lists_for_games(acc, chunk)
                except psn.PSNNotFound as e:
                    # Eine Spiel-ID ohne Trophäen lässt Sony die ganze Anfrage ablehnen und nennt sie.
                    bad = psnregion.bad_title_id(str(e))
                    if bad not in chunk:
                        raise
                    self._title_ids[bad] = []
                    todo = [t for t in todo if t != bad]
                    continue
                for tid in chunk:
                    if got.get(tid):
                        self._title_ids[tid] = got[tid]
                    else:
                        self._no_list[(acc, tid)] = time.time()
                todo = todo[len(chunk):]
            return True
        except psn.PSNError as e:         # nur Zusatzinfo: beim nächsten Öffnen erneut
            log.info("Trophäenliste: Spielzeiten gerade nicht vollständig zuzuordnen (%s).", e)
            return False
        finally:
            self._save_title_ids()

    # --- Ein Spiel ------------------------------------------------------------
    async def _definitions(self, np_id: str, service: str) -> tuple[list[dict], dict[str, str]]:
        if np_id in self._defs:
            self._defs.move_to_end(np_id)
            return self._defs[np_id]
        if self.tracker.loaded_for == np_id and self.tracker.trophies:   # Tracker hat sie schon
            data = (self.tracker.trophies, self.tracker.groups)
        else:
            data = await self.psn.title_definitions(np_id, service)
        if data[0]:
            self._defs[np_id] = data
            while len(self._defs) > DEFS_KEEP:
                self._defs.popitem(last=False)
        return data

    async def _earned_for(self, acc: str, np_id: str, service: str, fresh: bool,
                          ttl: float = EARNED_TTL, reserve: int = 0,
                          own: bool = False) -> tuple[float, dict[int, dict]]:
        key = (acc, np_id)
        tr = self.tracker
        if own and tr.loaded_for == np_id and tr.earned and tr.last_sync > self._earned.get(key, (0.0, {}))[0]:
            self._earned[key] = (tr.last_sync, tr.earned)      # der Tracker hat schon einen neueren Stand
        ts, data = self._earned.get(key, (0.0, {}))
        stale = time.time() - ts >= ttl and (not reserve or self.psn.spare(1, reserve))
        if fresh or key not in self._earned or stale:
            ts = time.time()          # Beginn der Abfrage, sonst zählte ihre Laufzeit beim Live-Takt mit
            data = await self.psn.earned(acc, np_id, service)
            self._earned[key] = (ts, data)
            while len(self._earned) > EARNED_KEEP:
                self._earned.popitem(last=False)
        else:
            self._earned.move_to_end(key)
        return ts, data

    @staticmethod
    def _list_key(np_id: str, service: str, platform: str) -> tuple[str, str]:
        """Geprüfte NP-ID und der dazugehörige PSN-Dienst."""
        np_id = (np_id or "").strip().upper()
        if not np_id.startswith("NPWR") or len(np_id) < 12:
            raise ValueError("Ungültige Trophäenlisten-ID.")
        return np_id, service if service in ("trophy", "trophy2") else psn.service_for(platform)

    async def game(self, np_id: str, service: str = "", platform: str = "", name: str = "",
                   online_id: str = "", fresh: bool = False, live: bool = False) -> dict:
        np_id, service = self._list_key(np_id, service, platform)
        if fresh:
            self.tracker.cooldown("list-" + np_id)
        acc = await self._account(online_id)
        trophies, groups = await self._definitions(np_id, service)
        if not trophies:
            raise ValueError("PSN liefert für dieses Spiel keine Trophäen.")
        every = LIVE_LEGACY if psn.is_legacy(platform) else LIVE_EVERY
        ttl = max(every, self.psn.pace(LIVE_RESERVE)) * LIVE_SLACK if live else EARNED_TTL
        ts, earned = await self._earned_for(acc, np_id, service, fresh, ttl, LIVE_RESERVE if live else 0,
                                            self._own(online_id))
        # Von Hand abgehakte PS3-Trophäen des Trackers gelten für das eigene Konto mit.
        marks = self.tracker.manual.get(np_id, {}) if self._own(online_id) else {}
        await self._ensure(self.shutdowns)
        lost = await self.lost(name, platform, np_id)
        rows = []
        for t in trophies:
            e = earned.get(t["id"], {})
            got = bool(e.get("earned"))
            manual_at = marks.get(str(t["id"]))
            rows.append({**t, "earned": got or bool(manual_at),
                         "source": "psn" if got else ("manual" if manual_at else ""),
                         "earned_at": e.get("earned_at") or manual_at or "",
                         "rate": e.get("rate"), "progress": e.get("progress"),
                         "lost": t["id"] in lost["ids"] or lost["whole"]})
        guide = None
        if name and await self._guides_ready():
            counts: dict[str, int] = {}
            for t in trophies:
                counts[t.get("type") or ""] = counts.get(t.get("type") or "", 0) + 1
            gg, info = await asyncio.to_thread(self._guide_entry, name, platform, np_id, counts)
            if info:
                guide = {**info, "groups": await self._guide_groups(gg, np_id, service, name, trophies, groups)}
        return {"np_id": np_id, "groups": groups, "trophies": rows, "loaded_at": ts, "guide": guide,
                "live_next": round(max(every, self.psn.pace(LIVE_RESERVE)), 1),
                "limit_hit": self.psn.limit_hit,
                "summary": self.tracker._summary(rows),
                "unobtainable": self._lost_info(lost),
                "shutdown": self.shutdown(name, platform, np_id)}

    @staticmethod
    async def _ensure(lst) -> None:
        """PSNP+-Liste laden, falls fällig. Nur Zusatzinfo: Fehler blockieren nie das Spiel."""
        if not lst:
            return
        try:
            await lst.ensure()
        except Exception:  # noqa: BLE001
            log.debug("Trophäenliste: %s nicht geladen.", getattr(lst, "label", "PSNP+-Liste"), exc_info=True)

    # --- Englische Spielnamen ---------------------------------------------------
    def _load_names(self) -> dict[str, str]:
        if not self.names_file:
            return {}
        try:
            with open(self.names_file, encoding="utf-8") as f:
                data = json.load(f)
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            log.warning("Englische Spielnamen nicht lesbar (%s), lade sie neu.", e)
            return {}

    def _save_names(self) -> None:
        if not self.names_file:
            return
        tmp = self.names_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._en, f, ensure_ascii=False)
        os.replace(tmp, self.names_file)

    async def _english_names(self, online_id: str, titles: list[dict]) -> None:
        """Fehlen englische Namen, die Spieleliste einmal auf Englisch holen (1–2 Anfragen).
        Höchstens alle EN_RETRY Sekunden je Konto, damit Spiele ohne englischen Namen
        nicht bei jedem Öffnen nachfragen lassen."""
        missing = [t["np_id"] for t in titles if t["np_id"] not in self._en]
        if not missing:
            return
        acc = await self._account(online_id)
        if time.time() - self._en_asked.get(acc, 0.0) < EN_RETRY:
            return
        self._en_asked[acc] = time.time()
        try:
            en = await self.psn.trophy_titles(acc, lang="en-US")
        except psn.PSNError as e:
            log.info("Trophäenliste: englische Spielnamen gerade nicht abrufbar (%s).", e)
            return
        for t in en:
            if t.get("np_id") and t.get("name"):
                self._en[t["np_id"]] = t["name"]
        for np_id in missing:          # auch ohne Treffer merken: nicht erneut fragen
            self._en.setdefault(np_id, "")
        self._save_names()
        log.debug("Trophäenliste: %d englische Spielnamen geladen.", len(en))

    def english_name(self, np_id: str) -> str:
        """Englischer PSN-Name einer Trophäenliste ("" = unbekannt), auch für die Chat-Befehle."""
        return self._en.get(np_id) or ""

    def _names_for(self, np_id: str, name: str) -> list[str]:
        en = self.english_name(np_id)
        return psnguides.name_variants([en, name] if en and en != name else [name])

    # --- Guides (Schwierigkeit, Dauer) ------------------------------------------
    def _guide_lookup(self, name: str, platform: str, np_id: str = "", counts: dict | None = None) -> dict | None:
        return self._guide_entry(name, platform, np_id, counts)[1]

    def _guide_entry(self, name: str, platform: str, np_id: str, counts: dict | None) -> tuple:
        """Guides eines Spiels und ihre Kurzform (läuft im Hintergrund-Thread, Ergebnis gemerkt).
        ``counts``: Trophäen je Art der Liste, sichert Kurznamen wie „GTA IV“ ab."""
        names = self._names_for(np_id, name)
        key = (names[0], platform)
        if key in self._guide_cache:
            return self._guide_cache[key]
        gg = self.guides.find(names, set(psn.platforms(platform)) or None, [counts] if counts else None)
        found = (gg, guide_info(gg)) if gg and not gg.dlc and gg.base else (None, None)
        self._guide_cache[key] = found
        return found

    async def _guide_groups(self, gg, np_id: str, service: str, name: str, trophies: list[dict],
                            names: dict[str, str]) -> dict[str, dict]:
        """Guide-Werte und Link je Trophäengruppe: "default" = Hauptspiel, sonst DLC."""
        counts: dict[str, list[int]] = {}
        for t in trophies:
            c = counts.setdefault(t.get("group") or "default", [0, 0, 0, 0])
            if t.get("type") in TYPES:
                c[TYPES.index(t["type"])] += 1
        out = {"default": {**_part(gg.base), "link": psnguides.best_link(gg.base, counts.get("default"))}}
        dlcs = {gid: {"names": [names.get(gid) or ""], "counts": c} for gid, c in counts.items() if gid != "default"}
        if not dlcs or not gg.dlcs:
            return out
        games = [name, self.english_name(np_id)]
        found = psnguides.match_groups(gg, dlcs, games, by_counts=False)
        matched = {id(g) for gs in found.values() for g in gs}
        if len(found) < len(dlcs) and any(id(g) not in matched for gs in gg.dlcs.values() for g in gs):
            en = await self._english_groups(np_id, service)
            for gid, d in dlcs.items():
                d["names"].append(en.get(gid) or "")
            found = psnguides.match_groups(gg, dlcs, games)
        for gid, gs in found.items():
            out[gid] = {**_part(gs), "link": psnguides.best_link(gs, dlcs[gid]["counts"])}
        return out

    async def _english_groups(self, np_id: str, service: str) -> dict[str, str]:
        if np_id not in self._en_groups:
            try:
                self._en_groups[np_id] = await self.psn.group_names(np_id, service, lang="en-US")
            except psn.PSNError as e:       # nur Zusatzinfo: beim nächsten Öffnen erneut
                log.info("Trophäenliste: englische DLC-Namen gerade nicht abrufbar (%s).", e)
                return {}
            while len(self._en_groups) > DEFS_KEEP:
                self._en_groups.popitem(last=False)
        return self._en_groups[np_id]

    async def english(self, np_id: str, service: str = "", platform: str = "") -> dict:
        """Offizielle englische Namen und Beschreibungen der Trophäen und die DLC-Namen."""
        np_id, service = self._list_key(np_id, service, platform)
        texts = await self._english_texts(np_id, service)
        has_dlc = any(t["group"] != "default" for t in texts.values())
        return {"np_id": np_id, "groups": await self._english_groups(np_id, service) if has_dlc else {},
                "trophies": {i: {"name": t["name"], "detail": t["detail"]} for i, t in texts.items()}}

    async def _english_texts(self, np_id: str, service: str) -> dict[int, dict]:
        if np_id not in self._en_trophies:
            trophies, _ = await self.psn.title_definitions(np_id, service, groups=False, lang="en-US")
            if not trophies:
                raise ValueError("PSN liefert für dieses Spiel keine Trophäen.")
            self._en_trophies[np_id] = {t["id"]: {"name": t["name"], "detail": t["detail"], "group": t["group"]}
                                        for t in trophies}
            while len(self._en_trophies) > DEFS_KEEP:
                self._en_trophies.popitem(last=False)
        self._en_trophies.move_to_end(np_id)
        return self._en_trophies[np_id]

    async def search_url(self, np_id: str, trophy_id: int, service: str = "", platform: str = "",
                         name: str = "", trophy: str = "") -> str:
        """Google-Suche zu einer Trophäe mit den englischen Namen von Spiel und Trophäe. Kennt PSN
        sie nicht oder ist nicht erreichbar, bleibt es bei ``name`` und ``trophy`` (Anzeigesprache)."""
        game = self.english_name(np_id)
        try:
            np_id, service = self._list_key(np_id, service, platform)
            texts = await self._english_texts(np_id, service)
            trophy = (texts.get(trophy_id) or {}).get("name") or trophy
            if not game:           # Spieleliste noch nie auf Englisch geholt
                game = (await self._english_groups(np_id, service)).get("default") or ""
        except (psn.PSNError, ValueError) as e:
            log.info("Trophäenliste: englischer Name für die Suche gerade nicht abrufbar (%s).", e)
        words = f"{display_name(game or name)} {trophy} trophy"
        words = " ".join(re.sub(r"[™®©]", " ", words).split())
        return "https://www.google.com/search?" + urlencode({"q": words, "hl": "en"})

    async def _guides_ready(self) -> bool:
        if not self.guides:
            return False
        await self._ensure(self.guides)
        if not self.guides.ready:
            return False
        if self.guides.fetched_at != self._guide_version:   # neue Fassung: neu nachschlagen
            self._guide_cache.clear()
            self._guide_version = self.guides.fetched_at
        return True

    async def guides_for(self, titles: list[dict]) -> dict[str, dict]:
        """Guide-Werte je NP-ID für eine Spieleliste."""
        if not await self._guides_ready():
            return {}

        def work() -> dict[str, dict]:
            out = {}
            for t in titles:
                info = self._guide_lookup(t.get("name") or "", t.get("platform") or "", t["np_id"],
                                          t.get("defined"))
                if info:
                    out[t["np_id"]] = info
            return out
        return await asyncio.to_thread(work)

    async def title_guides(self, online_id: str = "") -> dict:
        data = await self.titles(online_id)
        ready = await self._guides_ready()
        if ready:
            await self._english_names(online_id, data["titles"])
        return {"guides": await self.guides_for(data["titles"]) if ready else {}, "ready": ready}

    def _platforms(self, platform: str) -> set[str]:
        return {PLATFORM_NAME.get(p, p) for p in psn.platforms(platform)}

    def _plus_names(self, np_id: str, name: str) -> list[str]:
        """Namen für die PSNP+-Listen: Die sind englisch, PSN nennt manche Spiele deutsch."""
        return list(dict.fromkeys(n for n in (self.english_name(np_id), name) if n))

    @staticmethod
    def _lost_info(lost: dict) -> dict:
        return {"reason": lost["reason"], "whole": lost["whole"], "count": len(lost["ids"]), "platin": lost["platin"]}

    async def lost(self, name: str, platform: str, np_id: str = "") -> dict:
        """Nicht mehr erreichbare Trophäen dieses Spiels auf dieser Plattform laut PSNP+."""
        await self._ensure(self.unobtainable)
        return self._lost(name, platform, np_id)

    def _lost(self, name: str, platform: str, np_id: str = "") -> dict:
        out = {"ids": set(), "whole": False, "reason": "", "platin": False}
        lst = self.unobtainable
        if not lst or not name or not lst.ready:
            return out
        from . import psnunobtainable
        reasons = []
        for e in psnunobtainable.entries_for(lst, self._plus_names(np_id, name), platform, self.region(np_id)):
            if e.whole:
                out["whole"] = True
            out["ids"] |= {n - 1 for n in e.trophies if n > 0}
            out["platin"] = out["platin"] or e.first or e.whole
            r = psnunobtainable.reason(e.note)
            if r and r not in reasons:
                reasons.append(r)
        out["reason"] = " · ".join(reasons)
        return out

    def shutdown(self, name: str, platform: str, np_id: str = "") -> dict | None:
        """Angekündigte Server-Abschaltung (in der Zukunft) für dieses Spiel."""
        lst = self.shutdowns
        if not lst or not name or not lst.ready:
            return None
        plats = self._platforms(platform)
        now = time.time()
        soon = [s for s in lst.find(self._plus_names(np_id, name))
                if s.at > now and (not s.platforms or not plats or plats & set(s.platforms))]
        if not soon:
            return None
        return {"at": min(s.at for s in soon)}


def _part(guides: list) -> dict:
    vals = sorted(g.difficulty for g in guides if g.difficulty)
    return {"difficulty": psnguides.difficulty(guides), "low": vals[0] if vals else 0, "high": vals[-1] if vals else 0,
            "hours": round(psnguides.hours(guides), 1), "runs": psnguides.runs(guides), "count": len(guides)}


def guide_info(gg) -> dict:
    """Kurzform fürs Dashboard: Platin (Hauptspiel), 100 % (mit allen DLC-Guides) und je DLC."""
    plat = _part(gg.base)
    dlcs = [{"name": k, **_part(v)} for k, v in gg.dlcs.items()]
    full = None
    if dlcs:
        full = {"difficulty": max([plat["difficulty"]] + [d["difficulty"] for d in dlcs]),
                "hours": round(plat["hours"] + sum(d["hours"] for d in dlcs), 1)}
    return {"name": gg.name, "plat": plat, "full": full, "dlcs": dlcs}
