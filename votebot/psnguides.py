"""Schwierigkeit, Durchgänge und Stunden aus Trophäen-Guides, für !platinfo und !100%info.

Quelle ist die Guide-Sammlung des Userscripts PSNP+ (https://psnp-plus.huskycode.dev/,
Datei ``guides-v2.min.json``). Sie fasst Guides von PSNProfiles, PowerPyx, Knoef,
PlayStationTrophies und weiteren zusammen; pro Guide stehen darin Name, Wertung
``r`` = [Schwierigkeit 1–10, Durchgänge, Stunden], Trophäen ``t`` = [Platin, Gold,
Silber, Bronze] und die Spielnummern von PSNProfiles ``g``. DLC-Guides sind eigene
Einträge („Bloodborne - The Old Hunters DLC Trophy Guide“) mit denselben Spielnummern
wie das Hauptspiel.

PSNP+ erzeugt die Datei etwa täglich neu. Tally fragt höchstens einmal am Tag nach
(mit ETag, unverändert = keine 2,5 MB Download) und speichert sie in ``psn_guides.json``.
Ist der Server nicht erreichbar, bleibt die zuletzt geladene Fassung.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import statistics
import time
import unicodedata

import aiohttp

from . import igdb

log = logging.getLogger("votebot.psnguides")

URL = "https://psnp-plus.huskycode.dev/guides-v2.min.json"
SOURCE = "PSNP+ Guide-Sammlung"
CHECK_EVERY = 24 * 3600          # so oft nach einer neuen Fassung fragen
RETRY_AFTER = 3600               # nach einem Fehler frühestens so viel später wieder
FIRST_WAIT = 20.0                # ohne gespeicherte Daten wartet ein Befehl so lange auf den Download
TIMEOUT = aiohttp.ClientTimeout(total=60)
MAX_BYTES = 30 * 1024 * 1024
HEADERS = {"User-Agent": "Tally-Twitch-Bot (PSN community commands)", "Accept": "application/json"}
MAX_RUNS = 10                    # mehr Durchgänge sind meist ein Platzhalter, nicht echt
FUZZY_MIN = 92                   # Ähnlichkeit, ab der ein Guide-Name als gleiches Spiel gilt

# „… Trophy Guide“, „… Trophy Guide & Roadmap“, „… Platinum Walkthrough“ …
_SUFFIX = re.compile(r"[\s\-–—:|]*(?:(?:trophy|trophies|platinum|plat|100\s*%|overall|complete)\s+)?"
                     r"(?:guide|walkthrough)(?:\s*(?:&|and|\+)\s*roadmap)?\s*$", re.I)
# Reine Sammel-Guides („… Collectibles Guide“), nicht Spiele mit dem Wort im Namen.
_COLLECTIBLES = re.compile(r"\bcollect[ia]bles?\s+(?:guide|walkthrough|locations?)\s*$", re.I)
_DLC = re.compile(r"\bDLCs?\b", re.I)


def clean_name(name: str) -> str:
    """„Bloodborne Trophy Guide & Roadmap“ -> „Bloodborne“."""
    out = (name or "").strip()
    for _ in range(2):
        out = _SUFFIX.sub("", out).strip()
    return out


def source_of(key: str) -> str:
    """Quelle eines Guides aus seinem Schlüssel in der Sammlung."""
    if key.isdigit():
        return "PSNProfiles"
    if key.startswith("trophy-tom/"):
        return "Trophy Tom"
    if key.startswith("trophy-guides/"):
        return "Knoef"
    if key.startswith("guides/"):
        return "VideoGameLizard"
    if key.rstrip("/").endswith("/guide"):
        return "PlayStationTrophies"
    return "PowerPyx"


class Guide:
    __slots__ = ("key", "name", "dlc", "games", "difficulty", "runs", "hours", "trophies", "source", "date")

    def __init__(self, key: str, raw: dict) -> None:
        r = list(raw.get("r") or [0, 0, 0]) + [0, 0, 0]
        self.key = key
        self.name = clean_name(raw.get("n") or "")
        self.dlc = bool(_DLC.search(self.name))
        self.games = frozenset(int(g) for g in raw.get("g") or [] if str(g).isdigit())
        self.difficulty = float(r[0] or 0)
        self.runs = float(r[1] or 0)
        self.hours = float(r[2] or 0)
        self.trophies = list(raw.get("t") or [])
        self.source = source_of(key)
        self.date = int(raw.get("d") or 0)


class GameGuides:
    """Alle Guides zu einem Spiel: Hauptspiel und je DLC."""

    def __init__(self, name: str, base: list[Guide], dlcs: dict[str, list[Guide]]) -> None:
        self.name = name
        self.base = base
        self.dlcs = dlcs


def _median(values: list[float]) -> float:
    return statistics.median(values) if values else 0.0


def _num(v: float) -> str:
    return f"{round(v * 2) / 2:g}".replace(".", ",")


def difficulty(guides: list[Guide]) -> float:
    """Mittelwert (Median) der Wertungen, auf halbe Punkte gerundet."""
    return round(_median([g.difficulty for g in guides if g.difficulty]) * 2) / 2


def difficulty_text(guides: list[Guide]) -> str:
    """„7/10“, bei verschiedenen Wertungen „5/10 (Guides 3–7)“."""
    vals = sorted(g.difficulty for g in guides if g.difficulty)
    if not vals:
        return ""
    if vals[0] == vals[-1]:
        return f"{_num(vals[0])}/10"
    return f"{_num(difficulty(guides))}/10 (Guides {_num(vals[0])}–{_num(vals[-1])})"


def hours(guides: list[Guide]) -> float:
    return _median([g.hours for g in guides if g.hours])


def runs(guides: list[Guide]) -> int:
    """Durchgänge laut Guides; Unplausibles (Online-Spiele mit „100“) zählt nicht."""
    return round(_median([g.runs for g in guides if 0 < g.runs <= MAX_RUNS]))


def hardest(guides: list[Guide]) -> float:
    return max((g.difficulty for g in guides), default=0.0)


def hours_text(h: float) -> str:
    if not h:
        return ""
    if h < 1:
        return "unter 1 Std."
    return f"ca. {round(h):g} Std."


class DailyFile:
    """Eine Datei von PSNP+, die höchstens einmal am Tag neu geladen wird (mit ETag) und in
    ``path`` liegt. Unterklassen setzen ``url``, ``label``, ``data_key`` und bauen in
    ``_index`` ihr Verzeichnis; ist der Server nicht erreichbar, bleibt die alte Fassung."""

    url = URL
    label = "Guide-Sammlung"
    data_key = "guides"

    def __init__(self, path: str, session_factory=None) -> None:
        self.path = path
        self.session_factory = session_factory or (lambda: aiohttp.ClientSession(timeout=TIMEOUT, headers=HEADERS))
        self.etag = ""
        self.checked_at = 0.0           # time.time() der letzten Nachfrage
        self.fetched_at = 0.0           # … der zuletzt geladenen Fassung
        self.failed_at = 0.0
        self._raw: dict = {}
        self._task: asyncio.Task | None = None
        self._index({})
        self._load()

    def _index(self, raw: dict) -> None:
        self._raw = raw

    @property
    def ready(self) -> bool:
        return bool(self._raw)

    def _valid(self, raw) -> bool:
        return isinstance(raw, dict) and bool(raw)

    def _count(self) -> int:
        return len(self._raw)

    # --- Speicher ------------------------------------------------------------
    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.error("%s konnte nicht gelesen werden: %s", self.label, e)
            return
        self.etag = data.get("etag") or ""
        self.checked_at = float(data.get("checked_at") or 0)
        self.fetched_at = float(data.get("fetched_at") or 0)
        self._index(data.get(self.data_key) or {})

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"etag": self.etag, "checked_at": self.checked_at, "fetched_at": self.fetched_at,
                       "source": self.url, self.data_key: self._raw}, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    # --- Auffrischen ---------------------------------------------------------
    def due(self, now: float | None = None) -> bool:
        now = now or time.time()
        if self.failed_at and now - self.failed_at < RETRY_AFTER:
            return False
        return now - self.checked_at >= CHECK_EVERY

    async def refresh(self) -> bool:
        """Neue Fassung holen, falls es eine gibt. True = Daten geändert."""
        headers = {"If-None-Match": self.etag} if self.etag and self.ready else {}
        try:
            async with self.session_factory() as s:
                async with s.get(self.url, headers=headers) as r:
                    if r.status == 304:
                        self.checked_at, self.failed_at = time.time(), 0.0
                        self._save()
                        log.debug("%s unverändert.", self.label)
                        return False
                    if r.status != 200:
                        raise RuntimeError(f"HTTP {r.status}")
                    buf = bytearray()                # read(n) liefert nur den ersten Block
                    async for chunk in r.content.iter_chunked(1 << 16):
                        buf += chunk
                        if len(buf) > MAX_BYTES:
                            raise RuntimeError("Datei zu groß")
                    body = bytes(buf)
                    etag = r.headers.get("ETag") or ""
            raw = json.loads(body.decode("utf-8"))
            if not self._valid(raw):
                raise RuntimeError("unerwartetes Format")
        except Exception as e:                      # nie einen Befehl daran scheitern lassen
            self.failed_at = time.time()
            log.warning("%s konnte nicht geladen werden (%s), nutze %s.", self.label, e,
                        "die gespeicherte Fassung" if self.ready else "keine")
            return False
        self._index(raw)
        self.etag, self.checked_at, self.fetched_at, self.failed_at = etag, time.time(), time.time(), 0.0
        self._save()
        log.info("%s geladen: %d Einträge.", self.label, self._count())
        return True

    async def ensure(self) -> None:
        """Vor einem Befehl: ist die Fassung älter als einen Tag, im Hintergrund auffrischen.
        Gibt es noch gar keine Daten, kurz auf den ersten Download warten."""
        if not self.due():
            return
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self.refresh())
        if not self.ready:
            try:
                await asyncio.wait_for(asyncio.shield(self._task), FIRST_WAIT)
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


class GuideDB(DailyFile):
    """Guide-Sammlung: laden, täglich auffrischen, Spiele nachschlagen."""

    def _index(self, raw: dict) -> None:
        base: dict[str, list[Guide]] = {}
        dlc: list[Guide] = []
        for key, entry in raw.items():
            if not isinstance(entry, dict):
                continue
            g = Guide(str(key), entry)
            # Nur bewertete Guides: Sammel- und Begleit-Guides haben keine Wertung. Nicht nach
            # Wörtern filtern – „Online“, „Secret“ oder „Multiplayer“ stehen auch in Spielnamen
            # (The Elder Scrolls Online, Secret of Mana, Killzone 3 Multiplayer).
            if not g.difficulty or not g.name or _COLLECTIBLES.search(entry.get("n") or ""):
                continue
            if g.dlc:
                dlc.append(g)
            else:
                k = igdb.list_key(g.name)
                if k:
                    base.setdefault(k, []).append(g)
        self._raw, self._base, self._dlc, self._keys = raw, base, dlc, list(base)

    @property
    def ready(self) -> bool:
        return bool(self._base)

    def _count(self) -> int:
        return self.status()["guides"]

    def status(self) -> dict:
        return {"guides": sum(len(v) for v in self._base.values()) + len(self._dlc),
                "fetched_at": self.fetched_at, "checked_at": self.checked_at}

    # --- Nachschlagen --------------------------------------------------------
    def find(self, names: list[str]) -> GameGuides | None:
        """Guides zum Spiel mit einem dieser Namen (Sony-Listenname, IGDB-Namen …)."""
        from rapidfuzz import fuzz, process
        cands: list[Guide] = []
        for n in names:
            k = igdb.list_key(n)
            if k in self._base:
                cands = self._base[k]
                break
        if not cands:
            for n in names:
                k = igdb.list_key(n)
                if not k:
                    continue
                hit = process.extractOne(k, self._keys, scorer=fuzz.ratio, score_cutoff=FUZZY_MIN)
                if hit and igdb.numbers(hit[0]) == igdb.numbers(k):
                    cands = self._base[hit[0]]
                    break
        if not cands:
            return None
        # Gleicher Name, verschiedene Spiele (z. B. Neuauflagen): die Gruppe mit den meisten Guides
        groups: dict[frozenset, list[Guide]] = {}
        for g in cands:
            key = next((k for k in groups if k & g.games), g.games)
            groups.setdefault(key, []).append(g)
        base = max(groups.values(), key=lambda gs: (len(gs), max(g.date for g in gs)))
        games = frozenset().union(*(g.games for g in base))
        name = min((g.name for g in base), key=len)
        dlcs: dict[str, list[Guide]] = {}
        names: dict[str, str] = {}                  # Vergleichsform -> Anzeigename
        for d in sorted(self._dlc, key=lambda d: d.date):
            if d.games & games:
                label = self._dlc_name(d.name, name)
                key = _fold(label)
                names.setdefault(key, label)
                dlcs.setdefault(names[key], []).append(d)
        return GameGuides(name, base, dlcs)

    @staticmethod
    def _dlc_name(full: str, game: str) -> str:
        """„Bloodborne - The Old Hunters DLC“ (Spiel „Bloodborne“) -> „The Old Hunters“;
        „Saints Row IV - Enter the Dominatrix DLC“ (Spiel „Saints Row IV: Re-Elected“)
        -> „Enter the Dominatrix“: gemeinsame Wörter am Anfang fallen weg."""
        words = re.findall(r"\S+", _DLC.sub("", full))
        game_words = [_fold(w) for w in re.findall(r"\S+", game)]
        i = 0
        while i < len(words) and i < len(game_words) and _fold(words[i]) == game_words[i] and _fold(words[i]):
            i += 1
        rest = " ".join(words[i:]) if i else " ".join(words)
        rest = re.sub(r"[\[\]()]", "", rest)
        rest = re.sub(r"\s+", " ", rest).strip(" -–—:|&+,")
        if rest.lower().startswith(("dlc", "expansion")) or not rest:
            return "DLC"
        return rest


def _fold(text: str) -> str:
    """Vergleichsform ohne Akzente/Satzzeichen: „Ragnarök:“ == „ragnarok“."""
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", t)
