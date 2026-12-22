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

from . import igdb, matching

log = logging.getLogger("votebot.psnguides")

URL = "https://psnp-plus.huskycode.dev/guides-v2.min.json"
SOURCE = "PSNP+ Guide-Sammlung"
CHECK_EVERY = 24 * 3600          # so oft nach einer neuen Fassung fragen
RETRY_AFTER = 3600               # nach einem Fehler frühestens so viel später wieder
FIRST_WAIT = 20.0                # ohne gespeicherte Daten wartet ein Befehl so lange auf den Download
TIMEOUT = aiohttp.ClientTimeout(total=60)
MAX_BYTES = 30 * 1024 * 1024
HEADERS = {"User-Agent": "Tally-Twitch-Bot (PSN community commands)", "Accept": "application/json"}
PS5_ERA = 1604188800000           # 01.11.2020 in ms: Guides davor können nicht zu einer PS5-Fassung gehören
MAX_RUNS = 10                    # mehr Durchgänge sind meist ein Platzhalter, nicht echt
FUZZY_MIN = 92                   # Ähnlichkeit, ab der ein Guide-Name als gleiches Spiel gilt

# „… Trophy Guide“, „… Trophy Guide & Roadmap“, „… Platinum Walkthrough“ …
_SUFFIX = re.compile(r"[\s\-–—:|]*(?:(?:trophy|trophies|platinum|plat|100\s*%|overall|complete)\s+)?"
                     r"(?:guide|walkthrough)(?:\s*(?:&|and|\+)\s*roadmap)?\s*$", re.I)
# Reine Sammel-Guides („… Collectibles Guide“), nicht Spiele mit dem Wort im Namen.
_COLLECTIBLES = re.compile(r"\bcollect[ia]bles?\s+(?:guide|walkthrough|locations?)\s*$", re.I)
_DLC = re.compile(r"\bDLCs?\b", re.I)
# Namenszusätze, die keinen DLC bezeichnen (Neuauflage, Spielmodus …)
_NOT_DLC = {"remastered", "remake", "thegame", "newgame", "definitiveedition", "completeedition",
            "gameoftheyearedition", "goty", "directorscut", "deluxeedition", "ultimateedition"}


# Zusätze von Neuauflagen mit derselben Trophäenliste wie das Grundspiel (nicht „Remake“:
# das ist meist ein anderes Spiel mit eigener Liste)
EDITION = re.compile(
    r"[\s:–-]*(?:\(|\b)(?:the\s+)?(?:"
    # dürfen allein stehen („… Complete“, „… Director's Cut“)
    r"(?:complete|definitive|ultimate|enhanced|game\s+of\s+the\s+year|goty)(?:\s+edition)?|director'?s\s+cut|"
    # nur mit „Edition“ („Chess Royal“ ist ein eigenes Spiel)
    r"(?:gold|special|collector'?s|deluxe|premium|anniversary|extended)\s+edition"
    r")\)?\s*$|[\s:–-]+(?:remastered|hd(?:\s+remaster)?)\s*$", re.I)


_TROPHY_TAIL = re.compile(r"[\s:–-]*\b(?:troph(?:y|ies|ys)|trophäen)(?:[\s-]*(?:set|pack|satz|sammlung))?\s*$", re.I)
_BRAND = re.compile(r"^\s*(?:EA\s+SPORTS|Disney\s*[•·/]\s*Pixar|Disney)\W*\s+", re.I)


def name_variants(names: list[str]) -> list[str]:
    """Namen plus Schreibweisen, unter denen die (englischen) Guides ein Spiel führen können:
    deutscher Artikel → „The“, Zahl am Wort abgetrennt („DIRT5™“ → „DIRT 5“), ohne
    Ausgaben-Zusatz („… The Complete Edition“, „… Remastered“) und ohne „The“ (steht in
    Guides oft an anderer Stelle). Die Originale bleiben vorn."""
    out = [n for n in names if n]
    out += [re.sub(r"^(?:die|der|das)\s+", "The ", n, flags=re.I) for n in out]
    out += [re.sub(r"(?<=[A-Za-z])(?=\d)", " ", n) for n in out]
    out += [EDITION.sub("", n).strip(" :-–") for n in out]
    # „Silence Trophy Pack“, „Pacific Wings Trophys“; „EA SPORTS™ NHL™ 20“, „Disney•Pixar Toy Story 3“
    out += [_TROPHY_TAIL.sub("", n).strip(" :-–") for n in out]
    out += [_BRAND.sub("", n).strip(" :-–") for n in out]
    # „The LEGO NINJAGO Movie Video Game“ heißt bei den Guides „LEGO Ninjago Movie: The Video Game“
    out += [re.sub(r"\s+", " ", re.sub(r"\bthe\b", "", n, flags=re.I)).strip(" :-–") for n in out]
    return list(dict.fromkeys(n for n in out if n))


def clean_name(name: str) -> str:
    """„Bloodborne Trophy Guide & Roadmap“ -> „Bloodborne“."""
    out = (name or "").strip()
    for _ in range(2):
        out = _SUFFIX.sub("", out).strip()
    return out


# Quelle laut Kennzeichen ``a`` der Sammlung (Bitfeld) -> (Name, Adresse des Guides). Die
# Reihenfolge ist zugleich die Vorliebe für den Guide-Knopf der Trophäenliste.
SITES = (
    (1, "PSNProfiles", "https://psnprofiles.com/guide/{}"),
    (16, "PowerPyx", "https://www.powerpyx.com/{}"),
    (2, "Knoef", "https://knoef.info/{}"),
    (8, "PlayStationTrophies", "https://www.playstationtrophies.org/game/{}"),
    (4, "PlatGet", "https://platget.com/{}"),
)
_KEY_OK = re.compile(r"[\w./%+~-]+")


def site_of(key: str, flags: int) -> tuple[str, str, int]:
    """(Quelle, Adresse, Rang) eines Guides; Adresse "" = unbekannt."""
    if _KEY_OK.fullmatch(key):
        for rank, (bit, name, url) in enumerate(SITES):
            if flags & bit:
                return name, url.format(key), rank
        if key.startswith("trophy-tom/"):
            return "Trophy Tom", "https://www.trophytom.com/" + key.removeprefix("trophy-tom/"), len(SITES)
        if key.isdigit():
            return SITES[0][1], SITES[0][2].format(key), 0
    return source_of(key), "", 99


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
    __slots__ = ("key", "name", "dlc", "games", "difficulty", "runs", "hours", "trophies", "source", "date",
                 "url", "rank")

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
        self.source, self.url, self.rank = site_of(key, int(raw.get("a") or 0))
        self.date = int(raw.get("d") or 0)


class GameGuides:
    """Alle Guides zu einem Spiel: Hauptspiel und je DLC. Bei ``dlc`` wurde direkt nach einem
    DLC gefragt: ``base`` sind dann dessen Guides, ``name`` ist „Spiel – DLC“."""

    def __init__(self, name: str, base: list[Guide], dlcs: dict[str, list[Guide]], dlc: bool = False,
                 era: str | None = None) -> None:
        self.name = name
        self.base = base
        self.dlcs = dlcs
        self.dlc = dlc
        # Gibt es zwei gleichnamige Spiele (PS3-Original und PS5-Remake), sagt ``era``, welches
        # gewählt wurde: "new" (PS5-Zeit) oder "old"; sonst None.
        self.era = era
        self.other: str | None = None       # Plattform der anderen Fassung, zum Nachfragen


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


def best_link(guides: list[Guide], counts: list[int] | None = None) -> dict | None:
    """Guide zum Öffnen: PSNProfiles vor PowerPyx vor den übrigen; gibt es dort mehrere, der mit
    denselben Trophäenzahlen (``counts``), dann der neueste."""
    found = [g for g in guides if g.url]
    if not found:
        return None
    g = min(found, key=lambda g: (g.rank, not counts or _counts(g) != counts, -g.date))
    return {"url": g.url, "source": g.source}


def _counts(g: Guide) -> list[int]:
    return [int(x or 0) for x in g.trophies]


def match_groups(gg: "GameGuides", groups: dict[str, dict], game_names: list[str] = (),
                 by_counts: bool = True) -> dict[str, list[Guide]]:
    """Trophäengruppen einer Sony-Liste (nur DLCs: ID -> {"names": [...], "counts": [P, G, S, B]})
    den DLC-Guides zuordnen. Zuerst über den Namen; mit ``by_counts`` bekommen übrige Gruppen
    einen übrigen Guide mit denselben Trophäenzahlen, wenn das auf beiden Seiten eindeutig ist
    (deutscher Gruppenname ohne englischen). Im Zweifel bleibt eine Gruppe ohne Guide."""
    out: dict[str, list[Guide]] = {}
    games = [n for n in dict.fromkeys([gg.name, *game_names]) if n]
    prefixes = [k + " " for k in map(igdb.list_key, games) if k]

    def name_forms(name: str) -> set[str]:      # mit und ohne Spielnamen davor („Bloodborne: The Old Hunters“)
        k = igdb.list_key(name)
        return {f for f in [k] + [igdb.list_key(GuideDB._dlc_name(name, game)) for game in games]
                + [k.removeprefix(p) for p in prefixes] if f}
    forms = {gid: set().union(*(name_forms(n) for n in g["names"] if n)) for gid, g in groups.items()}
    left = []
    for label, guides in gg.dlcs.items():
        k = igdb.list_key(label)
        scores = {gid: s for gid, ks in forms.items()
                  if (s := max((_label_score(k, x) for x in ks), default=0))}
        # Nur ein Teil des Namens passt: nicht, wenn die Trophäenzahlen dagegen sprechen
        scores = {gid: s for gid, s in scores.items() if s > 80 or not any(
            c[0] == 0 and sum(c) and c != groups[gid]["counts"] for c in map(_counts, guides) if len(c) == 4)}
        top = [gid for gid, s in scores.items() if s == max(scores.values())]
        if len(top) == 1:
            out.setdefault(top[0], []).extend(guides)
        else:
            left.append((label, guides))
    if not by_counts:
        return out
    if len(groups) == 1 and not out and len(gg.dlcs) == 1 and left and left[0][0] == "DLC":
        return {next(iter(groups)): list(left[0][1])}      # Guide heißt nur „… DLC“, es gibt nur einen
    free = [gid for gid in groups if gid not in out]
    for label, guides in left:
        have = [c for c in map(_counts, guides) if len(c) == 4 and c[0] == 0 and sum(c) >= 3]
        hit = [gid for gid in free if groups[gid]["counts"] in have]
        rivals = [lb for lb, gs in left if hit and any(_counts(g) == groups[hit[0]]["counts"] for g in gs)]
        if len(hit) == 1 and len(rivals) == 1:
            out[hit[0]] = list(guides)
    return out


def _label_score(a: str, b: str) -> float:
    """Wie gut passen zwei DLC-Namen (Vergleichsform)? 0 = gar nicht, 80 = einer steckt ganz im
    anderen („Hours of Darkness“ / „Hours of Darkness Vietnam“), 100 = gleich."""
    from rapidfuzz import fuzz
    if not a or not b or igdb.numbers(a) != igdb.numbers(b):
        return 0
    if a == b:
        return 100
    ratio = fuzz.ratio(a, b)
    if ratio >= 88:
        return ratio
    short, long = sorted((set(a.split()), set(b.split())), key=len)
    return 80 if len(short) >= 2 and short <= long else 0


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
        by_game: dict[int, set[str]] = {}         # Spielnummer -> Namen der Hauptspiel-Guides
        for gs in base.values():
            for g in gs:
                for n in g.games:
                    by_game.setdefault(n, set()).add(g.name)
        # DLC-Guides ohne das Wort „DLC“ („RE4: Separate Ways“): Endet der Name auf einen
        # bekannten DLC desselben Spiels, ist es einer.
        labels: dict[int, set[str]] = {}
        for d in dlc:
            names = set().union(*(by_game.get(n, set()) for n in d.games)) if d.games else set()
            if names:
                lab = _fold(self._dlc_name(d.name, min(names, key=len)))
                if len(lab) >= 6 and lab not in _NOT_DLC:
                    for n in d.games:
                        labels.setdefault(n, set()).add(lab)
        for k in list(base):
            keep = []
            for g in base[k]:
                own = set().union(*(labels.get(n, set()) for n in g.games)) if g.games else set()
                folded = _fold(g.name)
                if any(folded.endswith(lab) and folded != lab for lab in own) \
                        and not any(folded.endswith(x) for x in _NOT_DLC):
                    g.dlc = True
                    dlc.append(g)
                else:
                    keep.append(g)
            if keep:
                base[k] = keep
            else:
                del base[k]
        by_game, self._by_ids = {}, {}             # Spielnummer -> Namen / Hauptspiel-Guides
        for gs in base.values():
            for g in gs:
                for n in g.games:
                    by_game.setdefault(n, set()).add(g.name)
                    self._by_ids.setdefault(n, []).append(g)
        self._raw, self._base, self._dlc, self._keys, self._by_game = raw, base, dlc, list(base), by_game
        # Kurznamen der Sony-Listen: „Skyrim“, „Modern Warfare® 3“ (Serie weggelassen) und
        # „GTA IV“, „PvZ Garden Warfare“ (Serie abgekürzt) -> Vergleichsformen der Guide-Namen
        self._short: dict[str, set[str]] = {}
        # „Sly 2“, „Brothers“: Sony-Name ohne Untertitel („Sly 2: Band of Thieves“)
        self._prefix: dict[str, set[str]] = {}
        self._by_counts: dict[tuple, set[str]] = {}     # Trophäenzahlen -> Vergleichsformen
        for k, gs in base.items():
            for g in gs:
                parts = re.split(r":\s+|\s+[-–—]\s+", g.name, maxsplit=1)
                if len(parts) == 2 and (sub := igdb.list_key(parts[1])) and sub != k:
                    self._short.setdefault(sub, set()).add(k)
                if len(g.trophies) == 4:
                    self._by_counts.setdefault(tuple(int(x or 0) for x in g.trophies), set()).add(k)
                if len(parts) == 2 and (pre := igdb.list_key(parts[0])) and pre != k:
                    self._prefix.setdefault(pre, set()).add(k)
            words = k.split()
            for j in range(2, min(len(words), 6) + 1):
                if not all(w.isalpha() for w in words[:j]):
                    break
                short = " ".join(["".join(w[0] for w in words[:j])] + words[j:])
                self._short.setdefault(short, set()).add(k)

    @property
    def ready(self) -> bool:
        return bool(self._base)

    def _count(self) -> int:
        return self.status()["guides"]

    def status(self) -> dict:
        return {"guides": sum(len(v) for v in self._base.values()) + len(self._dlc),
                "fetched_at": self.fetched_at, "checked_at": self.checked_at}

    # --- Nachschlagen --------------------------------------------------------
    def find(self, names: list[str], platforms: set[str] | None = None,
             counts: list[dict] | None = None) -> GameGuides | None:
        """Guides zum Spiel mit einem dieser Namen (Sony-Listenname, IGDB-Namen …), sonst zum DLC
        mit einem dieser Namen. ``platforms`` (PS3, PS4, PS5 …) der passenden Sony-Listen entscheidet,
        wenn zwei Spiele gleich heißen (Original und Remake). ``counts`` (Trophäen je Art der
        Sony-Listen) sichern Kurznamen ab („GTA IV“ = „Grand Theft Auto IV“)."""
        return self._find_game(names, platforms, counts) or self._find_dlc(names)

    def _find_game(self, names: list[str], platforms: set[str] | None,
                   counts: list[dict] | None = None) -> GameGuides | None:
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
            cands = self._find_short(names, counts)
        if not cands:
            return None
        # Gleicher Name, verschiedene Spiele (z. B. Neuauflagen): die Gruppe mit den meisten Guides
        groups: dict[frozenset, list[Guide]] = {}
        for g in cands:
            key = next((k for k in groups if k & g.games), g.games)
            groups.setdefault(key, []).append(g)
        options, era = list(groups.values()), None
        new = [gs for gs in options if max(g.date for g in gs) >= PS5_ERA]
        old = [gs for gs in options if max(g.date for g in gs) < PS5_ERA]
        if new and old:
            # Zwei gleichnamige Spiele aus verschiedenen Zeiten (Original und Remake): Gibt es das
            # Spiel in der Community auf PS5, ist die neue Fassung gemeint, nur auf PS3/Vita die alte.
            if platforms and platforms <= {"PS3", "PSVITA"}:
                options, era = old, "old"
            else:
                options, era = new, "new"
        base = max(options, key=lambda gs: (len(gs), max(g.date for g in gs)))
        if era == "new":
            # Guides von vor der PS5 können nicht zum Remake gehören, auch wenn die Quelle ihnen
            # dessen Spielnummer gibt (bei Demon's Souls ein PS3-Guide von 2010).
            base = [g for g in base if g.date >= PS5_ERA] or base
        games = frozenset().union(*(g.games for g in base))
        name = min((g.name for g in base), key=len)
        if era == "old":
            base = base + [g for gs in new for g in gs if g.date < PS5_ERA]
        # Dasselbe Spiel unter anderem Namen („Resident Evil 4 Remake“, „… (2023)“) zählt mit,
        # Sammlungen mit weiteren Spielen nicht.
        # Nur, wenn sich die Namen bloß durch Zusätze unterscheiden: Die Spielnummern der Quelle
        # sind nicht immer richtig (dort hat z. B. „Red Dead Redemption“ die Nummer von Teil 2).
        seen = {id(g) for g in base}
        own = igdb.list_key(name)
        extra = [g for n in games for g in self._by_ids.get(n, [])
                 if g.games and g.games <= games and id(g) not in seen and not seen.add(id(g))
                 and _same_game(own, igdb.list_key(g.name))
                 and (era is None or (g.date >= PS5_ERA) == (era == "new"))]
        base = base + extra
        dlcs = self._dlcs_of(games, name)
        if era == "new":
            dlcs = {k: v2 for k, v in dlcs.items() if (v2 := [d for d in v if d.date >= PS5_ERA])}
        return GameGuides(name, base, dlcs, era=era)

    def _find_short(self, names: list[str], counts: list[dict] | None) -> list[Guide]:
        """Hauptspiel-Guides zu einem Kurznamen („Skyrim“, „GTA IV“). Passen die Trophäen der
        Sony-Liste nicht (Platin gleich, sonst nicht weniger als laut Guide: die Liste kann DLCs
        enthalten), ist es ein anderes Spiel. Ohne Trophäenzahlen nur, wenn es eindeutig ist."""
        for index, exact in ((self._short, False), (self._prefix, True)):
            for n in names:
                q = igdb.list_key(n)
                keys = index.get(q, set()) - {q}
                if not keys:
                    continue
                gs = [g for k in sorted(keys) for g in self._base[k]]
                if counts:
                    # Ohne Untertitel ist der Name kurz und oft mehrdeutig („Batman“): nur bei genau
                    # denselben Trophäenzahlen (Liste ohne DLCs) und wenn kein anderes Spiel mit
                    # diesen Zahlen den Namen auch enthält („MONOPOLY®“: „New Monopoly“ und
                    # „Monopoly: Star Wars …“ haben dieselben)
                    gs = [g for g in gs if _fits(g.trophies, counts, exact)]
                    if exact and gs and self._ambiguous(q, gs, counts):
                        gs = []
                elif len({frozenset(g.games) for g in gs}) > 1:
                    gs = []
                if gs:
                    return gs
        return []

    def _ambiguous(self, q: str, found: list[Guide], counts: list[dict]) -> bool:
        """Gibt es ein anderes Spiel (andere Spielnummer) mit diesen Trophäenzahlen, dessen
        Guide-Name alle Wörter von ``q`` enthält?"""
        words, games = set(q.split()), frozenset().union(*(g.games for g in found))
        for c in counts:
            have = tuple(int(c.get(k) or 0) for k in ("platinum", "gold", "silver", "bronze"))
            for k in self._by_counts.get(have, set()):
                if words <= set(k.split()) and any(
                        g.games and not g.games & games and [int(x or 0) for x in g.trophies] == list(have)
                        for g in self._base[k]):
                    return True
        return False

    def _dlcs_of(self, games: frozenset, name: str) -> dict[str, list[Guide]]:
        dlcs: dict[str, list[Guide]] = {}
        labels: dict[str, str] = {}                 # Vergleichsform -> Anzeigename
        for d in sorted(self._dlc, key=lambda d: d.date):
            if d.games & games:
                label = self._dlc_name(d.name, name)
                key = _fold(label)
                labels.setdefault(key, label)
                dlcs.setdefault(labels[key], []).append(d)
        return dlcs

    def _find_dlc(self, names: list[str]) -> GameGuides | None:
        """Direkt nach einem DLC gefragt („Resident Evil 4 Separate Ways“): DLC-Guides, deren Name
        (ohne „DLC“) passt, oder deren DLC-Name allein passt („Separate Ways“)."""
        from rapidfuzz import fuzz
        keys = [k for k in (igdb.list_key(n) for n in names) if k]
        if not keys or not self._dlc:
            return None
        best, score = None, 0.0
        for d in self._dlc:
            full = igdb.list_key(_DLC.sub(" ", d.name))
            for k in keys:
                sc = fuzz.ratio(k, full)
                if sc >= FUZZY_MIN and igdb.numbers(k) == igdb.numbers(full) and sc > score:
                    best, score = d, sc
        if best is None:
            # nur der DLC-Name, und er gehört eindeutig zu einem Spiel
            found = []
            for d in self._dlc:
                game = self._base_name(d)
                if game and _fold(self._dlc_name(d.name, game)) in {_fold(n) for n in names}:
                    found.append(d)
            if not found or len({frozenset(d.games) for d in found}) > 1:
                return None
            best = found[0]
        game = self._base_name(best)
        if not game:
            return None
        label = self._dlc_name(best.name, game)
        guides = self._dlcs_of(best.games, game).get(label) or [best]
        return GameGuides(f"{game} – {label}", guides, {}, dlc=True)

    def _base_name(self, dlc: Guide) -> str | None:
        """Name des Hauptspiels zu einem DLC-Guide: der längste Hauptspiel-Name mit denselben
        Spielnummern, mit dem der DLC-Name beginnt; sonst der kürzeste."""
        names = set().union(*(self._by_game.get(n, set()) for n in dlc.games)) if dlc.games else set()
        if not names:
            return None
        full = _fold(dlc.name)
        prefix = [n for n in names if _fold(n) and full.startswith(_fold(n))]
        return max(prefix, key=len) if prefix else min(names, key=len)

    @staticmethod
    def _dlc_name(full: str, game: str) -> str:
        """„Bloodborne - The Old Hunters DLC“ (Spiel „Bloodborne“) -> „The Old Hunters“;
        „Saints Row IV - Enter the Dominatrix DLC“ (Spiel „Saints Row IV: Re-Elected“)
        -> „Enter the Dominatrix“: gemeinsame Wörter am Anfang fallen weg."""
        def fold(w: str) -> str:          # „IV“ == „4“ („Grand Theft Auto IV - TLAD“)
            return _fold(matching._arabic(_fold(w)))
        words = re.findall(r"\S+", _DLC.sub("", full))
        game_words = [fold(w) for w in re.findall(r"\S+", game)]
        i = 0
        while i < len(words) and i < len(game_words) and fold(words[i]) == game_words[i] and fold(words[i]):
            i += 1
        rest = " ".join(words[i:]) if i else " ".join(words)
        # „Call of Duty: Modern Warfare 3 - Modern Warfare 3 - Vertigo DLC“: Spielname doppelt
        sub = re.split(r":\s+", game, maxsplit=1)[-1]
        if i and sub != game:
            rest = re.sub(r"^[\s\-–—:|]*" + re.escape(sub) + r"(?=[\s\-–—:|])", "", rest, flags=re.I)
        if not i and re.search(r"\S(?::| [-–—|]) ", rest):   # „RE4: Separate Ways“ zum Spiel „Resident Evil 4“
            rest = re.split(r"(?<=\S)(?::| [-–—|]) ", rest, maxsplit=1)[1]
        if i:   # „Resident Evil 4 Remake: Separate Ways“ zum Spiel „Resident Evil 4“
            rest = re.sub(r"^[\s\-–—:|]*(?:remake|remastered|\(?\d{4}\)?)(?=[\s\-–—:|]|$)", "", rest, flags=re.I)
        rest = re.sub(r"[\[\]()]", "", rest)
        rest = re.sub(r"\s+", " ", rest).strip(" -–—:|&+,")
        if rest.lower().startswith(("dlc", "expansion")) or not rest:
            return "DLC"
        return rest


# Wörter, in denen sich Namen desselben Spiels unterscheiden dürfen
_EDITION_WORDS = {"remake", "remastered", "remaster", "hd", "edition", "definitive", "complete", "special",
                  "anniversary", "goty", "game", "of", "the", "year", "ultimate", "deluxe", "directors", "cut",
                  "enhanced", "version", "ps4", "ps5"}


def _same_game(a: str, b: str) -> bool:
    """„resident evil 4“ und „resident evil 4 remake“ / „resident evil 4 2023“: ja;
    „red dead redemption 2“ und „red dead redemption“: nein."""
    if not a or not b:
        return False
    wa, wb = set(a.split()), set(b.split())
    diff = wa ^ wb
    return all(w in _EDITION_WORDS or re.fullmatch(r"(19|20)\d\d", w) for w in diff)


def _fits(trophies: list, counts: list[dict], exact: bool = False) -> bool:
    """Passt eine Guide-Trophäenzahl [Platin, Gold, Silber, Bronze] zu einer der Sony-Listen?
    Die Liste darf mehr haben (DLCs), mit ``exact`` nicht."""
    if len(trophies) != 4:
        return False
    for c in counts:
        have = [int(c.get(k) or 0) for k in ("platinum", "gold", "silver", "bronze")]
        if exact and have == [int(t or 0) for t in trophies]:
            return True
        if not exact and have[0] == trophies[0] and all(int(t or 0) <= h for t, h in zip(trophies, have)):
            return True
    return False


def _fold(text: str) -> str:
    """Vergleichsform ohne Akzente/Satzzeichen: „Ragnarök:“ == „ragnarok“."""
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", t)
