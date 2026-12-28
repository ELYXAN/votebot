"""Regionen von PS4/PS5-Trophäenlisten (EU, NA, JP, Asien).

Sony nennt zu einer Trophäenliste keine Region. Bei Spielen mit mehreren Listen auf
derselben Plattform (Stacks) lässt sie sich aber herausfinden:

1. Die Spielebibliothek eines Zuschauers (``gamelist/v2``) enthält zu jedem Spiel alle
   Spiel-IDs aller Regionen (``concept.titleIds``, z. B. CUSA00207_00, CUSA00900_00 …).
2. Sony ordnet Spiel-IDs einer Trophäenliste zu (``trophyTitles?npTitleIds=``), aber nur
   für Listen, die dieser Zuschauer selbst hat, und höchstens 5 IDs je Anfrage.
3. Der Store eines Landes nennt nur seine eigenen Produkte, und deren Produkt-ID beginnt
   mit der Region: ``EP9000-CUSA00207_00-…`` = Europa, ``UP…`` = Nordamerika, ``JP…`` =
   Japan, ``HP…`` = Asien.

PS3- und Vita-Spiele stehen nicht in der Spielebibliothek; für sie bleibt es bei
„Liste 1/2“. Die Ergebnisse gelten für alle Zuschauer und werden dauerhaft gespeichert
(``psn_regions.json``), jedes Spiel kostet also nur einmal Anfragen.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Callable

from . import igdb, matching, psn

log = logging.getLogger("votebot.psnregion")

GAMELIST = psn.GAMELIST
CATALOG = "https://m.np.playstation.com/api/catalog/v2/titles/{tid}/concepts"
# (Region, Land, Sprache) der Stores, die gefragt werden
STORES = (("EU", "DE", "de"), ("NA", "US", "en"), ("JP", "JP", "ja"), ("Asien", "HK", "en"))
REGION_ORDER = [r for r, _, _ in STORES]
PREFIX = {"EP": "EU", "UP": "NA", "JP": "JP", "HP": "Asien"}
_PRODUCT = re.compile(r"\b([A-Z]{2})\d{4}-([A-Z]{4}\d{5}_00)-")
_BAD_ID = re.compile(r"npTitleId='([A-Z]{4}\d{5}_00)'")

MAP_CHUNK = 5                     # Sony nimmt höchstens 5 Spiel-IDs je Anfrage
LIBRARY_PAGE = 200
LIBRARY_MAX_PAGES = 10            # höchstens 2.000 Spiele je Zuschauer
LIBRARY_DAYS = 30                 # Bibliothek so lange gültig …
LIBRARY_RETRY = 86400             # … außer ein gesuchtes Spiel fehlt: dann nach einem Tag neu
PRIVATE_DAYS = 7                  # Bibliothek verborgen: so lange nicht neu fragen
UNKNOWN_DAYS = 7                  # Region nicht gefunden: so lange nicht neu suchen
MAX_REQUESTS = 30                 # je Durchgang höchstens so viele Anfragen


def bad_title_id(error: str) -> str:
    """Spiel-ID ohne Trophäen aus Sonys Fehlermeldung ("" = keine genannt)."""
    m = _BAD_ID.search(error)
    return m.group(1) if m else ""


def ps4_or_ps5(platform: str | None) -> bool:
    return any(p in ("PS4", "PS5") for p in psn.platforms(platform))


def id_fits(tid: str, platform: str | None) -> bool:
    """CUSA… sind PS4-Spiele, PPSA… PS5-Spiele."""
    plats = psn.platforms(platform)
    return (tid.startswith("CUSA") and "PS4" in plats) or (tid.startswith("PPSA") and "PS5" in plats)


def region_text(regions: list[str]) -> str:
    """["NA", "EU"] -> "EU/NA"."""
    return "/".join(sorted(set(regions), key=lambda r: REGION_ORDER.index(r) if r in REGION_ORDER else 99))


def region_rank(text: str) -> int:
    """Sortierschlüssel: "EU…" vor "NA…" vor "JP…" vor "Asien…", ohne Region zuletzt."""
    first = (text or "").split("/")[0]
    return REGION_ORDER.index(first) if first in REGION_ORDER else len(REGION_ORDER)


class OutOfBudget(Exception):
    """Keine PSN-Anfrage mehr frei: später weitermachen."""


class Regions:
    """Speicher und Ermittlung der Regionen. ``client`` liefert das PSN-Konto für die
    Anfragen, ``may_spend(n)`` sagt, ob noch n Anfragen frei sind."""

    def __init__(self, path: str, client: Callable[[], psn.PSNClient],
                 may_spend: Callable[[int], bool] = lambda n: True) -> None:
        self.path = path
        self.client = client
        self.may_spend = may_spend
        self.lists: dict[str, dict] = {}       # np_id -> {"regions": [...], "at": ts}
        self.libraries: dict[str, dict] = {}   # accountId -> {"at", "private", "games": [[name, tid, [tids]]]}
        self.titles: dict[str, list[str]] = {}  # Spiel-ID -> np_ids (von Sony zugeordnet)
        self.stores: dict[str, dict] = {}      # Spiel-ID -> {"regions": [...]} (aus dem Store)
        self.no_trophies: set[str] = set()     # Spiel-IDs, zu denen Sony keine Trophäen kennt
        self._checked: set[tuple[str, str]] = set()   # (accountId, Spiel-ID) ohne Zuordnung, nur im Speicher
        self._lock = asyncio.Lock()
        self._spent = 0
        self._load()

    # --- Speicher ------------------------------------------------------------
    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.error("PSN-Regionen konnten nicht gelesen werden: %s", e)
            return
        self.lists = dict(data.get("lists") or {})
        self.libraries = dict(data.get("libraries") or {})
        self.titles = dict(data.get("titles") or {})
        self.stores = dict(data.get("stores") or {})
        self.no_trophies = set(data.get("no_trophies") or [])

    def save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"lists": self.lists, "libraries": self.libraries, "titles": self.titles,
                       "stores": self.stores, "no_trophies": sorted(self.no_trophies)}, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def drop_account(self, acc: str) -> None:
        """Zuschauer getrennt: seine Bibliothek vergessen (die Regionen der Listen bleiben)."""
        if self.libraries.pop(acc, None) is not None:
            self.save()

    # --- Abfragen ------------------------------------------------------------
    def region(self, np_id: str) -> str:
        """Bekannte Region einer Liste ("EU", "EU/NA"), sonst ""."""
        return region_text((self.lists.get(np_id) or {}).get("regions") or [])

    def due(self, np_id: str, now: float | None = None) -> bool:
        """Muss die Region dieser Liste (noch) gesucht werden?"""
        rec = self.lists.get(np_id)
        if not rec:
            return True
        return not rec.get("regions") and (now or time.time()) - rec.get("at", 0) > UNKNOWN_DAYS * 86400

    async def _get(self, url: str, params: dict) -> dict:
        if self._spent >= MAX_REQUESTS or not self.may_spend(1):
            raise OutOfBudget()
        self._spent += 1
        return await self.client().get(url, params)

    async def library(self, acc: str, refresh: bool = False) -> list[list]:
        """Spielebibliothek (PS4/PS5): [[Name, Spiel-ID, [alle Spiel-IDs des Spiels]], …]."""
        now = time.time()
        lib = self.libraries.get(acc)
        if lib:
            age = now - lib.get("at", 0)
            if lib.get("private") and age < PRIVATE_DAYS * 86400:
                return []
            if not lib.get("private") and age < (LIBRARY_RETRY if refresh else LIBRARY_DAYS * 86400):
                return lib.get("games") or []
        games: list[list] = []
        try:
            for page in range(LIBRARY_MAX_PAGES):
                body = await self._get(GAMELIST.format(acc=acc), {
                    "categories": "ps4_game,ps5_native_game", "limit": LIBRARY_PAGE, "offset": page * LIBRARY_PAGE})
                for t in body.get("titles") or []:
                    concept = t.get("concept") or {}
                    tid = t.get("titleId") or ""
                    games.append([t.get("name") or concept.get("name") or "", tid,
                                  sorted(set(concept.get("titleIds") or []) | {tid} - {""})])
                if (page + 1) * LIBRARY_PAGE >= int(body.get("totalItemCount") or 0):
                    break
        except psn.PSNPrivateError:
            self.libraries[acc] = {"at": now, "private": True, "games": []}
            log.info("PSN-Regionen: Spielebibliothek von %s ist nicht öffentlich.", acc)
            return []
        self.libraries[acc] = {"at": now, "games": games}
        log.debug("PSN-Regionen: Spielebibliothek von %s geladen (%d Spiele).", acc, len(games))
        return games

    @staticmethod
    def _same(name: str, list_name: str) -> bool:
        from .community import version_base     # spät importieren, community importiert dieses Modul
        a, b = version_base(name), version_base(list_name)
        if a and a == b:
            return True
        if igdb.same_game(name, list_name):
            return True
        # Untertitel in der Bibliothek („Fall Guys: Ultimate Knockout“ zur Liste „Fall Guys“).
        # Großzügig ist hier ungefährlich: Sony bestätigt danach jede Spiel-ID einzeln.
        ka, kb = igdb.list_key(name), igdb.list_key(list_name)
        short, long_ = sorted((ka, kb), key=len)
        return bool(short) and (long_ + " ").startswith(short + " ") and igdb.numbers(ka) == igdb.numbers(kb)

    async def _map(self, acc: str, tids: list[str]) -> None:
        """Spiel-IDs den Trophäenlisten zuordnen, die ``acc`` hat."""
        todo = [t for t in tids if t not in self.titles and (acc, t) not in self._checked
                and t not in self.no_trophies]
        while todo:
            chunk, todo = todo[:MAP_CHUNK], todo[MAP_CHUNK:]
            try:
                body = await self._get(f"{psn.TROPHY_BASE}/users/{acc}/titles/trophyTitles",
                                       {"npTitleIds": ",".join(chunk)})
            except psn.PSNNotFound as e:
                # Eine Spiel-ID ohne Trophäen lässt Sony die ganze Anfrage ablehnen und nennt sie:
                # „Resource not found (npTitleId='CUSA29380_00')“. Aussortieren, Rest neu fragen.
                bad = _BAD_ID.search(str(e))
                if not bad or bad.group(1) not in chunk:
                    raise
                self.no_trophies.add(bad.group(1))
                todo = [t for t in chunk if t != bad.group(1)] + todo
                continue
            for e in body.get("titles") or []:
                nps = [x.get("npCommunicationId") for x in e.get("trophyTitles") or [] if x.get("npCommunicationId")]
                if nps:
                    self.titles[e.get("npTitleId") or ""] = nps
            for t in chunk:
                if t not in self.titles:
                    self._checked.add((acc, t))

    async def _store(self, tid: str) -> None:
        """Regionen aller Spiel-IDs dieses Spiels aus den Stores (EU, NA, JP, Asien)."""
        found: dict[str, set[str]] = {}
        for region, country, lang in STORES:
            try:
                body = await self._get(CATALOG.format(tid=tid), {"country": country, "language": lang, "age": "99"})
            except psn.PSNNotFound:
                continue
            for prefix, t in _PRODUCT.findall(json.dumps(body)):
                if prefix in PREFIX:
                    found.setdefault(t, set()).add(PREFIX[prefix])
            items = body.get("items") or []
            for t in (items[0].get("titleIds") or []) if items else []:
                found.setdefault(t, set())          # Spiel-ID ohne Produkt in diesem Store
        found.setdefault(tid, set())
        for t, regs in found.items():
            old = set((self.stores.get(t) or {}).get("regions") or [])
            self.stores[t] = {"regions": sorted(old | regs)}

    async def resolve(self, wanted: dict[str, dict]) -> int:
        """Regionen für ``wanted`` = {np_id: {"name", "platform", "owners": [accountId, …]}}
        suchen. Gibt die Zahl der neu bestimmten Listen zurück."""
        async with self._lock:
            self._spent = 0
            done = 0
            try:
                for np_id, info in wanted.items():
                    if not self.due(np_id) or not ps4_or_ps5(info.get("platform")):
                        continue
                    regions = await self._resolve_one(np_id, info)
                    self.lists[np_id] = {"regions": regions, "at": time.time()}
                    done += bool(regions)
                    log.info("PSN-Regionen: %s (%s, %s) = %s.", info.get("name"), info.get("platform"), np_id,
                             region_text(regions) or "nicht gefunden")
            except OutOfBudget:
                log.debug("PSN-Regionen: Anfragen für jetzt aufgebraucht, später weiter.")
            except psn.PSNRateLimit:
                pass
            except psn.PSNError as e:
                log.warning("PSN-Regionen: Abfrage fehlgeschlagen: %s", e)
            finally:
                if self._spent:
                    self.save()
            return done

    async def _resolve_one(self, np_id: str, info: dict) -> list[str]:
        platform = info.get("platform")
        for acc in (info.get("owners") or [])[:3]:
            tids = self._candidates(await self.library(acc), info["name"], platform)
            if not tids:                            # Spiel fehlt: Bibliothek evtl. veraltet
                tids = self._candidates(await self.library(acc, refresh=True), info["name"], platform)
            await self._map(acc, tids)
            if any(np_id in self.titles.get(t, []) for t in tids):
                break
        mine = sorted(t for t, nps in self.titles.items() if np_id in nps)
        regions: set[str] = set()
        for t in mine:
            if t not in self.stores:
                await self._store(t)
            regions |= set((self.stores.get(t) or {}).get("regions") or [])
        return sorted(regions, key=REGION_ORDER.index)

    def _candidates(self, games: list[list], name: str, platform: str | None) -> list[str]:
        """Alle Spiel-IDs (passende Plattform) der Bibliothekseinträge zu diesem Spiel."""
        out: set[str] = set()
        for g_name, tid, tids in games:
            if self._same(g_name, name):
                out |= {t for t in tids if id_fits(t, platform)}
        return sorted(out)
