"""Trophäenliste: alle Spiele und Trophäen eines PSN-Kontos zum Nachschlagen.

Begleiter zum Stream (Tab „Trophäenliste“): Statt sich durch die Trophäensammlung der
PS5 zu klicken, sieht der Streamer hier jedes Spiel seines Kontos mit Fortschritt und
kann pro Spiel nachsehen, welche Trophäen noch fehlen.

Sparsam mit PSN: Die Spieleliste kostet je nach Größe 1–2 Anfragen, ein Spiel beim
ersten Öffnen 3 (Trophäen, DLC-Namen, Stand des Kontos), danach nur noch den Stand.
Die Trophäen eines Spiels ändern sich nie und bleiben im Speicher; den Stand fragt
Tally erst nach ``EARNED_TTL`` Sekunden oder auf Knopfdruck neu ab.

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

Nicht mehr erreichbare Trophäen kommen aus der PSNP+-Liste der Community
(``psnunobtainable``); deren Nummern zählen ab 1 in der Reihenfolge des Spiels, PSN zählt
ab 0 – Nummer n ist also Trophäe n-1.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections import OrderedDict

from . import psn, psnguides
from .logging_setup import get_logger

log = get_logger("votebot.trophylist")

TITLES_TTL = 5 * 60        # Spieleliste fremder Konten so lange merken (eigenes Konto: Tracker-Cache)
EARNED_TTL = 2 * 60        # Stand eines Spiels so lange merken
DEFS_KEEP = 300            # so viele Spiele (Trophäen + DLC-Namen) im Speicher halten
EARNED_KEEP = 60
EN_RETRY = 6 * 3600        # englische Namen fehlen weiter: frühestens dann erneut fragen
TYPES = ("platinum", "gold", "silver", "bronze")
PLATFORM_NAME = {"PSVITA": "Vita"}


class TrophyList:
    def __init__(self, tracker, unobtainable=None, shutdowns=None, guides=None, names_file: str | None = None) -> None:
        self.tracker = tracker
        self.guides = guides
        self.names_file = names_file
        self._en: dict[str, str] = self._load_names()       # NP-ID -> englischer Spielname
        self._en_asked: dict[str, float] = {}                # Konto -> wann zuletzt englisch gefragt
        self._guide_cache: dict[tuple[str, str], tuple] = {}     # (GameGuides, Kurzform) oder (None, None)
        self._en_groups: OrderedDict[str, dict[str, str]] = OrderedDict()   # NP-ID -> englische DLC-Namen
        self._en_trophies: OrderedDict[str, dict[int, dict]] = OrderedDict()   # NP-ID -> englische Trophäentexte
        self._guide_version = 0.0
        self.unobtainable = unobtainable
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

    async def _earned_for(self, acc: str, np_id: str, service: str, fresh: bool) -> tuple[float, dict[int, dict]]:
        key = (acc, np_id)
        ts, data = self._earned.get(key, (0.0, {}))
        if fresh or key not in self._earned or time.time() - ts >= EARNED_TTL:
            data = await self.psn.earned(acc, np_id, service)
            ts = time.time()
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
                   online_id: str = "", fresh: bool = False) -> dict:
        np_id, service = self._list_key(np_id, service, platform)
        if fresh:
            self.tracker.cooldown("list-" + np_id)
        acc = await self._account(online_id)
        trophies, groups = await self._definitions(np_id, service)
        if not trophies:
            raise ValueError("PSN liefert für dieses Spiel keine Trophäen.")
        ts, earned = await self._earned_for(acc, np_id, service, fresh)
        # Von Hand abgehakte PS3-Trophäen des Trackers gelten für das eigene Konto mit.
        marks = self.tracker.manual.get(np_id, {}) if self._own(online_id) else {}
        await self._ensure(self.shutdowns)
        lost = await self.lost(name, platform)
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
                "summary": self.tracker._summary(rows),
                "unobtainable": {"reason": lost["reason"], "whole": lost["whole"], "count": len(lost["ids"]),
                                 "platin": lost["platin"]},
                "shutdown": self.shutdown(name, platform)}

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
        if np_id not in self._en_trophies:
            trophies, _ = await self.psn.title_definitions(np_id, service, groups=False, lang="en-US")
            if not trophies:
                raise ValueError("PSN liefert für dieses Spiel keine Trophäen.")
            self._en_trophies[np_id] = {t["id"]: {"name": t["name"], "detail": t["detail"], "group": t["group"]}
                                        for t in trophies}
            while len(self._en_trophies) > DEFS_KEEP:
                self._en_trophies.popitem(last=False)
        self._en_trophies.move_to_end(np_id)
        texts = self._en_trophies[np_id]
        has_dlc = any(t["group"] != "default" for t in texts.values())
        return {"np_id": np_id, "groups": await self._english_groups(np_id, service) if has_dlc else {},
                "trophies": {i: {"name": t["name"], "detail": t["detail"]} for i, t in texts.items()}}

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

    async def lost(self, name: str, platform: str) -> dict:
        """Nicht mehr erreichbare Trophäen dieses Spiels auf dieser Plattform laut PSNP+."""
        out = {"ids": set(), "whole": False, "reason": "", "platin": False}
        lst = self.unobtainable
        if not lst or not name:
            return out
        await self._ensure(lst)
        if not lst.ready:
            return out
        from . import psnunobtainable
        plats = self._platforms(platform)
        reasons = []
        for e in lst.find([name]):
            mine = set(e.platforms)
            if "VR" in mine:
                mine |= {"PS4", "PS5"}
            if plats and not plats & mine:
                continue
            if e.whole:
                out["whole"] = True
            out["ids"] |= {n - 1 for n in e.trophies if n > 0}
            out["platin"] = out["platin"] or e.first or e.whole
            r = psnunobtainable.reason(e.note)
            if r and r not in reasons:
                reasons.append(r)
        out["reason"] = " · ".join(reasons)
        return out

    def shutdown(self, name: str, platform: str) -> dict | None:
        """Angekündigte Server-Abschaltung (in der Zukunft) für dieses Spiel."""
        lst = self.shutdowns
        if not lst or not name or not lst.ready:
            return None
        plats = self._platforms(platform)
        now = time.time()
        soon = [s for s in lst.find([name]) if s.at > now and (not s.platforms or not plats or plats & set(s.platforms))]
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
