"""Nicht mehr erreichbare Trophäen und angekündigte Server-Abschaltungen, für !unobtainable.

Quelle ist das Userscript PSNP+ (https://psnp-plus.huskycode.dev/), das die Meldungen der
PSNProfiles-Community sammelt:

- ``list.json``: Spiele mit unerreichbaren Trophäen, je Plattform (und teils Region) ein
  Eintrag mit Titel, Plattformen, Grund (``note``, englisch) und den Trophäen-Nummern von
  PSNProfiles. Nummer 1 ist die erste Trophäe der Liste (bei Spielen mit Platin die
  Platin), ``[0]`` heißt: das ganze Spiel ist nicht mehr erreichbar.
- ``shutdowns.min.json``: angekündigte Server-Abschaltungen mit Datum.

Beide Dateien fragt Tally höchstens einmal am Tag nach (mit ETag) und speichert sie in
``psn_unobtainable.json`` bzw. ``psn_shutdowns.json``.
"""
from __future__ import annotations

import datetime
import re

from . import igdb, psn
from .psnguides import DailyFile, FUZZY_MIN

LIST_URL = "https://psnp-plus.huskycode.dev/list.json"
SHUTDOWNS_URL = "https://psnp-plus.huskycode.dev/shutdowns.min.json"

# PSNP+ schreibt „Vita“ und „VR“, Sony „PSVITA“; VR-Spiele haben PS4- oder PS5-Listen.
PLATFORMS = {"PS3": "PS3", "PS4": "PS4", "PS5": "PS5", "VITA": "Vita", "PSVITA": "Vita", "VR": "VR"}
_MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"), 1)}
_DATE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+((?:19|20)\d\d)\b", re.I)
_DATE_DMY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(_MONTHS) + r"),?\s+((?:19|20)\d\d)\b", re.I)
_SERVER = re.compile(r"server|shut\s*down|shutdown|closed|offline|online (?:features|services|mode)", re.I)
_DELISTED = re.compile(r"delist|no longer (?:available|purchasable|sold)|removed from (?:the )?store", re.I)
_BROKEN = re.compile(r"glitch|bug|broken|freez|crash|patch|unobtainable due to", re.I)


def platform_name(p: str) -> str:
    return PLATFORMS.get((p or "").upper().replace(" ", ""), p)


def note_date(note: str) -> str:
    """Erstes Datum aus einer englischen Notiz als „16.12.2021“, sonst ""."""
    m = _DATE.search(note or "")
    if m:
        month, day, year = _MONTHS[m.group(1).lower()], int(m.group(2)), int(m.group(3))
    else:
        m = _DATE_DMY.search(note or "")
        if not m:
            return ""
        day, month, year = int(m.group(1)), _MONTHS[m.group(2).lower()], int(m.group(3))
    try:
        return datetime.date(year, month, day).strftime("%d.%m.%Y")
    except ValueError:
        return ""


def reason(note: str) -> str:
    """Grund auf Deutsch: „Server abgeschaltet am 16.12.2021“; unbekannte Gründe als Original."""
    note = (note or "").strip()
    if not note:
        return ""
    day = note_date(note)
    if _SERVER.search(note):
        return f"Server abgeschaltet am {day}" if day else "Server abgeschaltet"
    if _DELISTED.search(note):
        return f"nicht mehr im Store seit {day}" if day else "nicht mehr im Store"
    if _BROKEN.search(note):
        return "wegen eines Fehlers im Spiel"
    short = note if len(note) <= 90 else note[:89].rsplit(" ", 1)[0] + "…"
    return f"Hinweis: {short}"


class Entry:
    __slots__ = ("id", "title", "platforms", "region", "trophies", "note")

    def __init__(self, key: str, raw: dict) -> None:
        self.id = key
        self.title = (raw.get("title") or "").strip()
        self.platforms = [platform_name(p) for p in raw.get("platforms") or []]
        self.region = (raw.get("region") or "").strip()
        self.trophies = sorted({int(t) for t in raw.get("trophies") or [] if str(t).lstrip("-").isdigit()})
        self.note = (raw.get("note") or "").strip()

    @property
    def whole(self) -> bool:
        """Das ganze Spiel ist nicht mehr erreichbar."""
        return 0 in self.trophies

    @property
    def first(self) -> bool:
        """Die erste Trophäe der Liste (bei Spielen mit Platin: die Platin) ist betroffen."""
        return 1 in self.trophies

    @property
    def label(self) -> str:
        return "/".join(self.platforms) + (f" {self.region}" if self.region else "")


class Shutdown:
    __slots__ = ("id", "title", "platforms", "at", "note")

    def __init__(self, key: str, raw: dict) -> None:
        self.id = key
        self.title = (raw.get("title") or "").strip()
        self.platforms = [platform_name(p) for p in raw.get("platforms") or []]
        self.at = float(raw.get("shutdownTimestamp") or 0) / 1000
        self.note = (raw.get("note") or "").strip()


def _index_by_name(items) -> dict[str, list]:
    out: dict[str, list] = {}
    for it in items:
        k = igdb.list_key(it.title)
        if k:
            out.setdefault(k, []).append(it)
    return out


def _find(index: dict[str, list], names: list[str]) -> list:
    """Einträge zum ersten Namen, der genau oder sehr ähnlich (gleiche Zahlen) passt."""
    from rapidfuzz import fuzz, process
    keys = [igdb.list_key(n) for n in names]
    for k in keys:
        if k in index:
            return index[k]
    for k in keys:
        if not k:
            continue
        hit = process.extractOne(k, list(index), scorer=fuzz.ratio, score_cutoff=FUZZY_MIN)
        if hit and igdb.numbers(hit[0]) == igdb.numbers(k):
            return index[hit[0]]
    return []


# Kürzel von PSNP+ -> Regionen aus psnregion; alles andere (GER, FR …) gilt immer
REGIONS = {"EU": "EU", "NA": "NA", "JP": "JP", **dict.fromkeys(("AS", "HK", "CN", "KR", "PH", "TW"), "Asien")}


def _in_region(entry, region: str) -> bool:
    mine = REGIONS.get(getattr(entry, "region", ""))
    return not mine or mine in (region.split("/") if region else ("EU", "NA"))


def entries_for(lst, names: list[str], platform: str, region: str = "") -> list[Entry]:
    """Einträge zu einem Spiel, die seine Plattform (wie bei PSN, z. B. „PS4,PSVITA“) und Region
    (``psnregion``: „EU“, „EU/NA“) betreffen. Ist die Region der Trophäenliste unbekannt, zählen
    Einträge nur für Japan oder Asien nicht: Borderlands (PS3) ist nur dort betroffen."""
    plats = {platform_name(p) for p in psn.platforms(platform)}
    out = []
    for e in lst.find(names):
        mine = set(e.platforms)
        if "VR" in mine:
            mine |= {"PS4", "PS5"}
        if (not plats or plats & mine) and _in_region(e, region):
            out.append(e)
    return out


class _VersionedList(DailyFile):
    """Beide Dateien haben die Form {"version": n, "list": {id: Eintrag}}."""

    data_key = "data"
    item = Entry

    def _index(self, raw: dict) -> None:
        items = []
        for key, entry in ((raw or {}).get("list") or {}).items():
            if isinstance(entry, dict):
                it = self.item(str(key), entry)
                if it.title:
                    items.append(it)
        self._raw, self._items, self._by_name = raw, items, _index_by_name(items)

    @property
    def ready(self) -> bool:
        return bool(self._items)

    def _valid(self, raw) -> bool:
        return isinstance(raw, dict) and isinstance(raw.get("list"), dict) and bool(raw["list"])

    def _count(self) -> int:
        return len(self._items)

    def find(self, names: list[str]) -> list:
        return _find(self._by_name, names)


class UnobtainableList(_VersionedList):
    url = LIST_URL
    label = "Liste unerreichbarer Trophäen"
    item = Entry


class ShutdownList(_VersionedList):
    url = SHUTDOWNS_URL
    label = "Liste angekündigter Server-Abschaltungen"
    item = Shutdown
