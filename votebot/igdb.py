"""Spieledatenbank IGDB: welches Spiel meint eine Chat-Eingabe?

Die PSN-Befehle (!hatplat, !hat100%, !dauer …) suchen in den Spielelisten der
Community. Steht das gemeinte Spiel dort nicht, fand die reine Ähnlichkeitssuche
früher ein ähnlich klingendes ("fortnite" -> "Drake's Fortune"). IGDB kennt alle
Spiele mit Zweitnamen ("Skyrim" = "The Elder Scrolls V: Skyrim") und
Erscheinungsjahr ("Need for Speed 2015"); damit lässt sich sagen, welches Spiel
gemeint ist und ob es jemand aus der Community gespielt hat.

IGDB gehört zu Twitch und meldet sich mit Tallys Twitch-App an (Client-ID und
Secret, App-Token per client_credentials). Ohne Secret ist IGDB aus, dann bleibt
alles wie vorher. Antworten werden zwischengespeichert; jeder Fehler führt zur
alten Suche zurück, der Chat wartet höchstens wenige Sekunden.
"""
from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import time

import aiohttp

from . import config as cfg_mod
from . import matching
from .logging_setup import get_logger

log = get_logger("votebot.igdb")

TOKEN_URL = "https://id.twitch.tv/oauth2/token"
GAMES_URL = "https://api.igdb.com/v4/games"
TIMEOUT = aiohttp.ClientTimeout(total=4)
# Plattformen mit Trophäen: PS3, PS4, PS5, Vita
TROPHY_PLATFORMS = (9, 48, 167, 46)
# Hauptspiel, eigenständige Erweiterung, Remake, Remaster, erweiterte Fassung, Port
GAME_TYPES = (0, 4, 8, 9, 10, 11)
CACHE_DAYS = 30
CACHE_EMPTY_DAYS = 7
# Ab dieser Ähnlichkeit gilt ein IGDB-Ergebnis als das gemeinte Spiel
MEANT_MIN = 60.0
_YEAR = re.compile(r"\b(19[89]\d|20[0-4]\d)\b")
# Zusätze in Trophäenlisten-Namen, die IGDB nicht kennt ("Battlefield 4™-Trophäen")
_LIST_NOISE = {"ps3", "ps4", "ps5", "psvita", "vita", "playstation", "edition", "standard", "digital", "deluxe"}
# Wörter für „Trophäenliste“ in Listennamen („SSX-TROPHÄENSET“, „"KNACK 2"-Trophäensatz“, „Aer Trophy Set“)
TROPHY_WORDS = {"trophäen", "trophaeen", "trophies", "trophy", "trophäenset", "trophaeenset", "trophyset",
                "trophäensatz", "trophaeensatz", "trophäensammlung", "trophaeensammlung"}


def drop_trophy_words(words: list[str]) -> list[bool]:
    """Welche (normalisierten) Wörter eines Listennamens bleiben: ohne „Trophäen“, „Trophy Set“,
    „Trophäen für …“ am Anfang. Bliebe nichts übrig („Trophy Set“), bleibt alles."""
    keep = []
    for i, w in enumerate(words):
        prev = words[i - 1] if i else ""
        keep.append(not (w in TROPHY_WORDS
                         or (w == "set" and prev in TROPHY_WORDS)
                         or (i == 1 and prev in TROPHY_WORDS and w in ("für", "fur", "for", "in", "von"))))
    return keep if any(keep) else [True] * len(words)


def strip_trophy_words(words: list[str]) -> list[str]:
    return [w for w, k in zip(words, drop_trophy_words(words)) if k]


def cache_path() -> str:
    return os.path.join(cfg_mod.DATA_DIR, "igdb_cache.json")


def year_of(query: str) -> tuple[str, int | None]:
    """"need for speed 2015" -> ("need for speed", 2015). Ob die Zahl ein
    Erscheinungsjahr ist oder zum Namen gehört ("Battlefield 2042"), klärt ``meant``."""
    m = _YEAR.search(query)
    if not m:
        return query, None
    rest = " ".join((query[:m.start()] + " " + query[m.end():]).split())
    return (rest, int(m.group(1))) if rest else (query, None)


@functools.lru_cache(maxsize=200_000)   # bei großen Communities zehntausende Listennamen
def list_key(name: str) -> str:
    """Vergleichsform eines Spielnamens: klein, ohne ™/Satzzeichen, Zahlen arabisch,
    ohne Zusätze von Trophäenlisten."""
    words = strip_trophy_words(matching._arabic(matching.normalize(name)).split())
    # "PlayStation®3 Edition": die 3 gehört zur Plattform, nicht zum Spielnamen
    return " ".join(w for i, w in enumerate(words)
                    if w not in _LIST_NOISE and not (i and words[i - 1] == "playstation" and w in ("3", "4", "5")))


@functools.lru_cache(maxsize=200_000)
def numbers(name: str) -> frozenset[str]:
    """Wörter mit Ziffern in der Vergleichsform: {"5"} für "Grand Theft Auto V"."""
    return frozenset(w for w in list_key(name).split() if any(c.isdigit() for c in w))


def same_game(a: str, b: str) -> bool:
    """Bezeichnen zwei Namen dasselbe Spiel? Streng: ganzer Name fast gleich,
    nicht nur ein gemeinsamer Anfang ("Need for Speed" ist nicht "Need for Speed Heat")."""
    from rapidfuzz import fuzz
    ka, kb = list_key(a), list_key(b)
    if not ka or not kb:
        return False
    # Zahlen müssen genau stimmen: "GTA V" ist nicht "GTA VI", "Black Ops II" nicht "Black Ops 4"
    if numbers(ka) != numbers(kb):
        return False
    return ka == kb or fuzz.ratio(ka, kb) >= 92


class IGDB:
    def __init__(self, cfg_getter, path: str | None = None, session_factory=None) -> None:
        self._cfg = cfg_getter                       # () -> aktuelle Config
        self.path = path or cache_path()
        self.session_factory = session_factory or (lambda: aiohttp.ClientSession(timeout=TIMEOUT))
        self._token = ""
        self._token_until = 0.0
        self._cache: dict[str, dict] | None = None
        self._lock = asyncio.Lock()
        self._off_until = 0.0                        # nach Fehlern kurz Ruhe geben
        self.last_error = ""

    # --- Zugang ----------------------------------------------------------------
    def _creds(self) -> tuple[str, str]:
        t = (self._cfg() or {}).get("twitch", {})
        return (t.get("client_id") or "").strip(), (t.get("client_secret") or "").strip()

    @property
    def available(self) -> bool:
        cid, secret = self._creds()
        return bool(cid and secret) and time.time() >= self._off_until

    async def _get_token(self, session) -> str:
        if self._token and time.time() < self._token_until - 300:
            return self._token
        cid, secret = self._creds()
        async with session.post(TOKEN_URL, data={"client_id": cid, "client_secret": secret,
                                                 "grant_type": "client_credentials"}) as r:
            body = await r.json(content_type=None)
            if r.status != 200 or not body.get("access_token"):
                raise RuntimeError(f"Token {r.status}: {str(body.get('message') or body)[:120]}")
        self._token = body["access_token"]
        self._token_until = time.time() + float(body.get("expires_in") or 3600)
        return self._token

    # --- Zwischenspeicher -------------------------------------------------------
    def _load(self) -> dict[str, dict]:
        if self._cache is None:
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    self._cache = dict(json.load(f).get("queries") or {})
            except (OSError, ValueError):
                self._cache = {}
        return self._cache

    def _save(self) -> None:
        cache = self._load()
        now = time.time()
        # Abgelaufenes wegwerfen, damit die Datei nicht endlos wächst
        for k in [k for k, v in cache.items() if v.get("until", 0) < now]:
            del cache[k]
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"queries": cache}, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("IGDB-Zwischenspeicher nicht gespeichert: %s", e)

    # --- Suche -----------------------------------------------------------------
    async def search(self, query: str) -> list[dict] | None:
        """PlayStation-Spiele mit Trophäen zur Eingabe:
        ``[{"name", "names", "year", "popularity"}]``; ``None`` wenn IGDB nicht
        erreichbar oder nicht eingerichtet ist (dann sucht Tally wie bisher)."""
        key = matching.normalize(query)
        if not key:
            return []
        hit = self._load().get(key)
        if hit and hit.get("until", 0) > time.time():
            return hit["games"]
        if not self.available:
            return None
        text = key.replace('"', " ")
        body = (f'search "{text}"; fields name,alternative_names.name,first_release_date,total_rating_count; '
                f'where platforms = ({",".join(map(str, TROPHY_PLATFORMS))}) '
                f'& game_type = ({",".join(map(str, GAME_TYPES))}); limit 30;')
        async with self._lock:
            try:
                async with self.session_factory() as session:
                    token = await self._get_token(session)
                    cid, _ = self._creds()
                    headers = {"Client-ID": cid, "Authorization": "Bearer " + token}
                    async with session.post(GAMES_URL, data=body, headers=headers) as r:
                        if r.status == 401:
                            self._token = ""
                        if r.status != 200:
                            raise RuntimeError(f"Suche {r.status}: {(await r.text())[:120]}")
                        raw = await r.json(content_type=None)
            except Exception as e:                    # Netz, Zeitüberschreitung, Zugang
                self.last_error = str(e) or type(e).__name__
                self._off_until = time.time() + 120
                log.warning("IGDB nicht erreichbar (%s) – suche ohne Spieledatenbank.", self.last_error)
                return None
        games = []
        for g in raw if isinstance(raw, list) else []:
            if not g.get("name"):
                continue
            ts = g.get("first_release_date")
            games.append({"name": g["name"],
                          "names": [g["name"]] + [a["name"] for a in g.get("alternative_names") or [] if a.get("name")],
                          "year": time.gmtime(ts).tm_year if ts else None,
                          "popularity": int(g.get("total_rating_count") or 0)})
        days = CACHE_DAYS if games else CACHE_EMPTY_DAYS
        self._load()[key] = {"games": games, "until": time.time() + days * 86400}
        self._save()
        self.last_error = ""
        log.info("IGDB: %d Spiele für „%s“.", len(games), query)
        return games

    async def meant(self, query: str) -> dict | None:
        """Das Spiel, das die Eingabe am wahrscheinlichsten meint, oder ``None``
        (IGDB aus, nichts gefunden oder nichts passt gut genug).

        Eine Jahreszahl wird erst mitgesucht ("Battlefield 2042" heißt so); findet
        das nichts, ist sie das Erscheinungsjahr ("Need for Speed 2015")."""
        text, year = year_of(query)
        games = await self.search(query)
        if year and not games and games is not None:
            games = await self.search(text)
            if games:
                games = [g for g in games if g["year"] == year] or games
        else:
            text, year = query, None
        if not games:
            return None
        q = list_key(text)

        nums = numbers(text)

        def rank(g):
            keys = [list_key(n) for n in g["names"]]
            exact = q in keys
            # Fängt ein Name mit der Eingabe an, ist das Spiel gemeint ("forza" = Forza Horizon,
            # nicht "Star Wars: Il Potere della Forza"); bei mehreren das ohne fremde Zahl
            # ("parappa the rapper" = Remastered, nicht Teil 2).
            prefix = any(k.startswith(q + " ") for k in keys)
            same_nums = any(numbers(n) == nums for n in g["names"])
            sim = max(matching.score(text, n) for n in g["names"])
            return (exact, prefix, prefix and same_nums, round(sim), g["popularity"])
        ranked = sorted(games, key=rank, reverse=True)
        best = ranked[0]
        exact, _, _, sim, _ = rank(best)
        if not (exact or sim >= MEANT_MIN):
            return None
        # Weitere passende Spiele, falls das gemeinte in keiner Liste steht: „gta“ ist laut
        # IGDB San Andreas (PS2), gespielt hat die Community aber GTA V.
        others = [g for g in ranked[1:] if (rank(g)[0] or rank(g)[3] >= MEANT_MIN)
                  and (not nums or any(numbers(n) == nums for n in g["names"]))]
        return {**best, "others": others}
