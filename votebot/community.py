"""PSN-Community: Zuschauer fragen per Chat-Befehl ihre PlayStation-Trophäen ab.

Ein Zuschauer verknüpft einmal sein PSN-Konto (``!psn link <PSN-Name>``), danach
genügt ``!stats``, ``!plat`` usw. - Tally findet das Profil über die Twitch-ID
(nicht den Namen, der sich ändern kann). Gespeichert wird in
``psn_links.json`` im Datenordner.

Befehle (alle auch mit ``@Zuschauer`` oder einer PSN-ID dahinter):

- ``!psn``            Kurzübersicht (Level, Platins, Trophäen); ``!psn link``/``unlink``
- ``!stats``          Profil komplett: Level, Trophäen je Typ, Spiele, Ø-Completion
- ``!plat``           Anzahl Platins und die letzte Platin mit Datum
- ``!letzteplats``    Die letzten Platins
- ``!fortschritt``    Fortschritt im Spiel des Streamers oder ``!fortschritt <Spiel>``
- ``!letzte``         Die zuletzt verdienten Trophäen
- ``!meilenstein``    Was bis zum nächsten Meilenstein fehlt
- ``!vergleich @x``   Zwei Profile nebeneinander
- ``!psntop``         Rangliste der verknüpften Zuschauer (aus dem Zwischenspeicher)

Live: Während des Streams schaut Tally bei Zuschauern, die gerade im Chat
aktiv sind, regelmäßig in die Trophäen-Übersicht (1 Anfrage je Zuschauer) und
meldet neue Platins und Meilensteine im Chat.

Alle Abfragen laufen über das PSN-Konto, mit dem Tally angemeldet ist, und
teilen sich dessen Sicherheitsgrenze (``psn.BUDGET_MAX``). Die Community lässt
dem Trophy-Tracker immer ``RESERVE`` Anfragen übrig und speichert Antworten
zwischen, damit viele gleiche Befehle nicht viele Anfragen kosten.
"""
from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import time
from datetime import date, datetime, timedelta
from typing import Awaitable, Callable

from . import config as cfg_mod
from . import igdb, matching, platalerts, psn, psnarchive, psnguides, psnregion, psnunobtainable
from .psnarchive import plat_capable, started, to_ts
from .logging_setup import get_logger

log = get_logger("votebot.community")

COMMANDS = ("psn", "stats", "plat", "letzteplats", "fortschritt", "letzte", "meilenstein", "vergleich", "psntop",
            "ersteplat", "hatplat", "hat100", "plats", "trophaeenzeit", "platnummer", "fastfertig", "backlog", "gemeinsam",
            "laengsteplat", "schnellsteplat", "plattform", "rekordtag", "platrekord", "streak", "platquote",
            "nostalgie", "community", "erstetrophaee", "platdatum", "psnrang", "seltenheit", "dauer",
            "platinfo", "info100", "unobtainable", "unobtainablegames", "recap")
ALIASES = {
    "!psn": "psn", "!stats": "stats", "!psnstats": "stats", "!profil": "stats",
    "!plat": "plat", "!platin": "plat", "!platins": "plat",
    "!letzteplats": "letzteplats", "!letzteplatins": "letzteplats",
    "!fortschritt": "fortschritt", "!completion": "fortschritt",
    "!letzte": "letzte", "!letztetrophäen": "letzte", "!letztetrophaeen": "letzte",
    "!meilenstein": "meilenstein", "!meilensteine": "meilenstein",
    "!vergleich": "vergleich", "!vs": "vergleich",
    "!psntop": "psntop",
    "!ersteplat": "ersteplat", "!ersteplatin": "ersteplat",
    "!hatplat": "hatplat", "!werhatplat": "hatplat",
    "!hat100%": "hat100", "!hat100": "hat100", "!werhat100%": "hat100", "!werhat100": "hat100",
    "!plats": "plats",
    "!recap": "recap", "!rückblick": "recap", "!rueckblick": "recap",
    "!trophäenzeit": "trophaeenzeit", "!trophaeenzeit": "trophaeenzeit",
    "!platnummer": "platnummer", "!platnr": "platnummer",
    "!fastfertig": "fastfertig",
    "!backlog": "backlog",
    "!gemeinsam": "gemeinsam",
    "!längsteplat": "laengsteplat", "!laengsteplat": "laengsteplat",
    "!schnellsteplat": "schnellsteplat",
    "!plattform": "plattform", "!platform": "plattform",
    "!rekordtag": "rekordtag",
    "!platrekord": "platrekord",
    "!streak": "streak", "!serie": "streak",
    "!platquote": "platquote",
    "!nostalgie": "nostalgie",
    "!community": "community",
    "!erstetrophäe": "erstetrophaee", "!erstetrophaee": "erstetrophaee",
    "!platdatum": "platdatum",
    "!psnrang": "psnrang", "!psnrank": "psnrang",
    "!dauer": "dauer", "!platdauer": "dauer", "!platzeit": "dauer",
    "!platinfo": "platinfo", "!platschwierigkeit": "platinfo", "!schwierigkeit": "platinfo",
    "!100%info": "info100", "!100info": "info100", "!info100": "info100", "!100schwierigkeit": "info100",
    "!100%schwierigkeit": "info100",
    "!unobtainable": "unobtainable", "!unerreichbar": "unobtainable", "!unobtainables": "unobtainable",
    "!nichterreichbar": "unobtainable",
    "!unobtainablegames": "unobtainablegames", "!unobtainableplats": "unobtainablegames",
    "!unobtainableplatins": "unobtainablegames", "!unerreichbarespiele": "unobtainablegames",
    "!unerreichbareplats": "unobtainablegames",
    "!seltenheit": "seltenheit", "!rarity": "seltenheit", "!rarität": "seltenheit", "!raritaet": "seltenheit",
}
# Erklärungen für !befehle <befehl>: (So schreibt man ihn, was er macht)
HELP = {
    "psn": ("!psn link <PSN-Name>", "verknüpft einmalig dein PSN-Konto, danach reicht !psn für deine Kurzübersicht. "
                                    "!psn unlink löst die Verknüpfung."),
    "stats": ("!stats", "dein ganzes PSN-Profil: Level, Trophäen je Typ, Spiele, Ø-Completion und Spiele auf 100 %."),
    "plat": ("!plat", "wie viele Platins du hast und welche zuletzt dazukam."),
    "letzteplats": ("!letzteplats", "deine letzten fünf Platins."),
    "fortschritt": ("!fortschritt [Spiel]", "dein Fortschritt im Spiel, das gerade im Stream läuft, oder in einem Spiel deiner Wahl."),
    "letzte": ("!letzte", "deine drei zuletzt verdienten Trophäen mit Seltenheit."),
    "meilenstein": ("!meilenstein", "was dir bis zum nächsten Platin-, Trophäen- und Level-Meilenstein fehlt."),
    "vergleich": ("!vergleich @Zuschauer", "vergleicht dein Profil mit dem eines anderen Zuschauers."),
    "psntop": ("!psntop", "die Rangliste der verknüpften Zuschauer nach Platins."),
    "ersteplat": ("!ersteplat", "deine allererste Platin mit Datum."),
    "hatplat": ("!hatplat <Spiel> [PS3|PS4|PS5|Vita]", "wer aus der Community das Spiel platiniert hat, "
                                                       "getrennt nach Fassung (PS3, PS4, Remastered …)."),
    "hat100": ("!hat100% <Spiel> [PS3|PS4|PS5|Vita]", "wer aus der Community das Spiel zu 100 % abgeschlossen hat, "
                                                    "also mit allen DLC-Trophäen. Fassungen werden getrennt gezählt."),
    "plats": ("!plats [heute|woche|monat|jahr]", "deine Platins im Zeitraum, ohne Zeitraum alle vier im Überblick."),
    "recap": ("!recap [Jahr]", "dein Platin-Rückblick: alle Platins dieses Jahres mit stärkstem Monat, seltenster und "
                               "schnellster Platin."),
    "trophaeenzeit": ("!trophäenzeit [heute|woche|monat|jahr]", "deine Trophäen im Zeitraum nach Typ."),
    "platnummer": ("!platnummer <Nr.>", "welches Spiel deine Platin Nr. X war, z. B. !platnummer 100."),
    "fastfertig": ("!fastfertig", "die fünf Spiele, in denen dir am wenigsten Trophäen zur Platin fehlen."),
    "backlog": ("!backlog", "wie viele begonnene Platin-Spiele noch ohne Platin sind."),
    "gemeinsam": ("!gemeinsam @Zuschauer", "Spiele, die ihr beide gespielt und beide platiniert habt."),
    "laengsteplat": ("!längsteplat", "die Platin mit der längsten Zeit zwischen erster Trophäe und Platin."),
    "schnellsteplat": ("!schnellsteplat", "die Platin mit der kürzesten Zeit zwischen erster Trophäe und Platin."),
    "plattform": ("!plattform [PS3|PS4|PS5|Vita]", "deine Statistik je Plattform: Spiele, Platins, Trophäen, Completion."),
    "rekordtag": ("!rekordtag", "der Tag, an dem du die meisten Trophäen geholt hast."),
    "platrekord": ("!platrekord", "der Tag, an dem du die meisten Platins geholt hast."),
    "streak": ("!streak", "deine aktuelle und deine längste Serie von Tagen mit mindestens einer Trophäe."),
    "platquote": ("!platquote", "wie viele deiner begonnenen Platin-Spiele du platiniert hast."),
    "nostalgie": ("!nostalgie", "Platins, die du in früheren Jahren am heutigen Kalendertag geholt hast."),
    "community": ("!community", "die Gesamtstatistik aller verknüpften Zuschauer."),
    "erstetrophaee": ("!erstetrophäe", "deine allererste Trophäe mit Spiel und Datum."),
    "platdatum": ("!platdatum <Spiel>", "an welchem Tag du das Spiel platiniert hast."),
    "psnrang": ("!psnrang", "deine Plätze in den Community-Ranglisten (Platins, Trophäen, Level)."),
    "dauer": ("!dauer [Spiel]", "wie lange die Community bis zur Platin gebraucht hat (ab der ersten Trophäe), "
                                "ohne Spiel für das Stream-Spiel."),
    "platinfo": ("!platinfo [Spiel]", "wie schwer die Platin ist und wie lange sie dauert, laut Trophäen-Guides "
                                      "(Schwierigkeit 1–10, Stunden, Durchgänge), ohne Spiel für das Stream-Spiel."),
    "info100": ("!100%info [Spiel]", "wie schwer 100 % sind, also mit allen DLCs: Schwierigkeit und Stunden für "
                                    "Platin und jede DLC einzeln, laut Trophäen-Guides."),
    "unobtainable": ("!unobtainable [Spiel]", "welche Trophäen eines Spiels nicht mehr erreichbar sind (z. B. weil "
                                              "die Server abgeschaltet wurden) und angekündigte Abschaltungen, laut PSNP+."),
    "unobtainablegames": ("!unobtainablegames", "wie viele deiner Platins und Spiele auf 100 % heute nicht mehr "
                                                "erreichbar sind, laut PSNP+."),
    "seltenheit": ("!seltenheit [Spiel]", "die durchschnittliche Seltenheit der Trophäen eines Spiels, ohne Spiel die des Stream-Spiels."),
}
# Reihenfolge und Bereiche im Dashboard; „cost“: was ein Aufruf an PSN-Anfragen kostet.
GROUPS = (
    ("Profil", ("psn", "stats", "plattform", "psnrang", "vergleich", "gemeinsam")),
    ("Platins", ("plat", "letzteplats", "ersteplat", "platnummer", "platdatum", "plats", "recap", "platrekord",
                 "nostalgie", "laengsteplat", "schnellsteplat", "platquote")),
    ("Trophäen", ("letzte", "trophaeenzeit", "erstetrophaee", "rekordtag", "streak", "meilenstein")),
    ("Spiele", ("fortschritt", "fastfertig", "backlog", "seltenheit", "hatplat", "hat100", "dauer",
                 "platinfo", "info100", "unobtainable", "unobtainablegames")),
    ("Community", ("psntop", "community")),
)
ARCHIVE_CMDS = {"ersteplat", "plats", "recap", "trophaeenzeit", "platnummer", "laengsteplat", "schnellsteplat", "rekordtag",
                "platrekord", "streak", "nostalgie", "erstetrophaee"}
FREE_GAP = 3.0                  # Mindestabstand bei Befehlen ohne PSN-Anfrage mit anderer Eingabe
FREE_CMDS = {"psntop", "community", "hatplat", "hat100", "dauer", "platinfo", "info100", "unobtainable"}
PERIODS = {"heute": "day", "today": "day", "tag": "day", "woche": "week", "week": "week",
           "monat": "month", "month": "month", "jahr": "year", "year": "year"}
PERIOD_LABEL = {"day": "heute", "week": "diese Woche", "month": "diesen Monat", "year": "dieses Jahr"}
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember")
PLATFORM_ARGS = {"ps3": "PS3", "ps4": "PS4", "ps5": "PS5", "vita": "PSVITA", "psvita": "PSVITA"}
DEFAULTS = {
    "enabled": False,
    "commands": {c: True for c in COMMANDS},
    "cooldown": 20,            # Sekunden, bis derselbe Zuschauer denselben PSN-Befehl wieder nutzen kann
    "live_platinum": True,     # neue Platins aktiver Zuschauer im Chat melden
    "live_milestones": True,   # Meilensteine (Platins, Trophäen, Level) melden
    "overlay": platalerts.DEFAULTS,   # neue Platins zusätzlich als OBS-Einblendung zeigen
    "live_interval": 10,       # Minuten zwischen zwei Runden
    "active_minutes": 30,      # so lange nach der letzten Chat-Nachricht gilt jemand als aktiv
    "max_users": 25,           # höchstens so viele Zuschauer je Runde
}
RESERVE = 60                   # Anfragen, die immer für den Trophy-Tracker übrig bleiben
TTL_SUMMARY = 5 * 60
TTL_TITLES = 10 * 60
TTL_RECENT = 5 * 60
TTL_RARITY = 6 * 3600
TTL_DEFS = 24 * 3600
# So viele Trophäenlisten schlägt !plat/!letzteplats höchstens nach, um die
# wirklich neuesten Platins zu finden (siehe ``_latest_plats``).
LATEST_LOOKUPS = 10
ON_DEMAND = 6                  # so viele Spiele lädt ein Befehl selbst nach, sonst „Archiv lädt noch“
MAX_MSG = 480
LOOP_TICK = 30
# Warteschlange fürs Verknüpfen: Ist PSN gerade ausgelastet (eigene Sicherheitsgrenze
# oder Bremse von Sony), wartet !psn link, statt abgelehnt zu werden.
LINK_QUEUE_MAX = 30            # so viele Verknüpfungen warten höchstens
LINK_QUEUE_TTL = 20 * 60       # danach gibt Tally auf und sagt im Chat Bescheid
LINK_TICK = 3                  # Sekunden zwischen zwei Blicken auf die Warteschlange
LINK_BATCH = 5                 # so viele wartende Verknüpfungen auf einmal abarbeiten
# Bestätigungen bündeln: Kommen mehrere Verknüpfungen kurz nacheinander, schreibt Tally
# eine gemeinsame Nachricht statt vieler einzelner (schont den Chat und Twitchs Grenze).
CONFIRM_WINDOW = 4.0
LINKED_HINT = "Ab jetzt reicht z. B. !stats, !plat oder !fortschritt."
PSN_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{2,15}$")
TYPE_ICON = {"platinum": "🏆", "gold": "🥇", "silver": "🥈", "bronze": "🥉"}

# Meilensteine: feste Stufen, danach in festen Schritten weiter.
PLAT_STEPS, PLAT_EVERY = (1, 5, 10, 25, 50, 75, 100), 50
TROPHY_STEPS, TROPHY_EVERY = (100, 250, 500, 1000, 2500, 5000, 7500, 10000), 5000
LEVEL_STEPS, LEVEL_EVERY = (50, 100), 100


def links_path() -> str:
    return os.path.join(cfg_mod.DATA_DIR, "psn_links.json")


def settings(cfg: dict) -> dict:
    s = cfg.setdefault("psn_community", {})
    for k, v in DEFAULTS.items():
        if k == "commands":
            cmds = s.setdefault("commands", {})
            for c in COMMANDS:
                cmds.setdefault(c, True)
        elif k == "overlay":
            ov = s.setdefault("overlay", {})
            for name, value in v.items():
                ov.setdefault(name, value)
        else:
            s.setdefault(k, v)
    return s


def fmt(n) -> str:
    return f"{int(n):,}".replace(",", ".")


def pct(rate: float | None) -> str:
    return "" if rate is None else f"{rate:.1f} %".replace(".", ",")


def de_date(iso: str) -> str:
    """ISO-Zeitpunkt von PSN (UTC) -> lokales Datum 02.12.2026."""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return ""
    return dt.astimezone().strftime("%d.%m.%Y")


def valid_psn(text: str) -> str | None:
    t = (text or "").strip().lstrip("@").strip()
    return t if PSN_ID.match(t) else None


def total(earned: dict) -> int:
    return sum(int(earned.get(t) or 0) for t in psn.TYPES)


def next_step(n: int, steps: tuple, every: int) -> int:
    """Nächster Meilenstein über ``n``."""
    for s in steps:
        if s > n:
            return s
    return (n // every + 1) * every


def crossed(old: int, new: int, steps: tuple, every: int) -> list[int]:
    """Meilensteine, die zwischen ``old`` (ausschließlich) und ``new`` liegen."""
    out, m = [], next_step(old, steps, every)
    while m <= new:
        out.append(m)
        m = next_step(m, steps, every)
    return out


class NotLinked(Exception):
    """Der Zuschauer hat (noch) kein PSN-Konto verknüpft."""


class NotReady(Exception):
    """Das Trophäen-Archiv ist für diese Auswertung noch nicht weit genug."""


def local_day(ts: int) -> date:
    return datetime.fromtimestamp(ts).date()


def de_day(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y")


def period_start(period: str, now: datetime | None = None) -> int:
    """Beginn von heute/dieser Woche (Montag)/diesem Monat/diesem Jahr (lokale Zeit)."""
    now = now or datetime.now()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        day -= timedelta(days=day.weekday())
    elif period == "month":
        day = day.replace(day=1)
    elif period == "year":
        day = day.replace(month=1, day=1)
    return int(day.timestamp())


def duration(sec: float) -> str:
    sec = max(0, int(sec))
    if sec < 3600:
        return f"{max(1, sec // 60)} Min."
    if sec < 48 * 3600:
        h, m = sec // 3600, sec % 3600 // 60
        return f"{h} Std. {m} Min." if m else f"{h} Std."
    days = sec / 86400
    if days < 60:
        return f"{int(days)} Tage"
    months = int(days / 30.44)
    if months < 24:
        return f"{months} Monate"
    y, m = divmod(months, 12)
    return f"{y} Jahre" + (f", {m} Monat{'e' if m != 1 else ''}" if m else "")


def duration_dat(sec: float) -> str:
    """``duration`` nach „in“/„mit“: „in 12 Tagen“, „mit 3 Monaten“."""
    return re.sub(r"\b(Tage|Monate|Jahre)\b", lambda m: m.group(1) + "n", duration(sec))


def plural(n: int, one: str, many: str) -> str:
    return f"{fmt(n)} {one if n == 1 else many}"


def rate_tier(rate: float) -> str:
    return "Ultra selten" if rate <= 5 else "Sehr selten" if rate <= 15 else "Selten" if rate <= 50 else "Häufig"


PLATFORM_NAME = {"PSVITA": "Vita", "PSPC": "PC"}
CHAT_MAX = 480                  # Twitch schneidet bei 500 Zeichen ab; etwas Luft lassen
REGION_WAIT = 8.0               # so lange wartet !hatplat höchstens auf neu gesuchte Regionen


@functools.lru_cache(maxsize=200_000)   # !hatplat rechnet sonst alle Listen der Community neu
def version_base(name: str) -> str:
    """Spielname ohne Fassungs-Zusatz: „Uncharted 3: Drake's Deception™ Remastered“ und
    „Uncharted 3: Drake's Deception™“ ergeben dasselbe. Zahlen bleiben, wenn sie nicht
    hinter „PlayStation“ stehen („Uncharted 4“ bleibt Uncharted 4)."""
    words = igdb.strip_trophy_words(matching.normalize(name).split())
    out = []
    for i, w in enumerate(words):
        if w in ("remastered", "remaster", "ps3", "ps4", "ps5", "psvita", "vita", "playstation"):
            continue
        if w in ("4", "5") and i and words[i - 1] == "playstation":
            continue
        out.append(w)
    # Editions-Zusatz am Ende: „The Witcher 3: Wild Hunt – Game of the Year Edition“ ist
    # dasselbe Spiel wie „The Witcher 3: Wild Hunt“, nur eine eigene Trophäenliste.
    changed = True
    while changed and len(out) > 1:
        changed = False
        for tail in EDITION_TAILS:
            if len(out) > len(tail) and out[-len(tail):] == list(tail):
                del out[-len(tail):]
                changed = True
                break
    return " ".join(out)


# Zusätze, die nur eine Fassung bezeichnen (normalisiert, als Wortfolge am Namensende)
EDITION_TAILS = tuple(tuple(p.split()) for p in (
    "game of the year edition", "game of the year", "goty edition", "goty", "complete edition",
    "definitive edition", "enhanced edition", "ultimate edition", "deluxe edition", "gold edition",
    "standard edition", "directors cut", "edition"))


def _name_words(name: str) -> list[str]:
    """Wörter eines Listennamens in Originalschreibweise, ohne ™/®/Satzzeichen."""
    return re.findall(r"[^\W_]+(?:['’][^\W_]+)*", name or "")


def stack_labels(titles: list[dict], regions: dict[str, str] | None = None) -> dict[str, str]:
    """np_id -> Kurzname jeder Trophäenliste, in Anzeige-Reihenfolge.

    Gibt es auf einer Plattform nur eine Liste, ist das der Plattform-Name („PS4“).
    Mehrere Listen auf derselben Plattform (Game of the Year Edition, Regionen EU/NA/Asien)
    unterscheidet der Teil des Namens, in dem sie sich unterscheiden („PS4 Game of the
    Year Edition“). Heißen sie gleich, entscheidet die Region aus ``regions`` (np_id ->
    „EU“, „EU/NA“, nur PS4/PS5, siehe psnregion), sonst werden sie durchgezählt
    („PS3 Liste 1“). Gezählt wird nach der Listen-ID, das ist ungefähr die Reihenfolge,
    in der Sony die Listen angelegt hat."""
    regions = regions or {}
    uniq: dict[str, dict] = {}
    for t in titles:
        uniq.setdefault(t["np_id"], t)
    by_platform: dict[str, list[dict]] = {}
    for t in uniq.values():
        by_platform.setdefault(version_label(t), []).append(t)
    out: dict[str, str] = {}
    for label in sorted(by_platform, key=version_order):
        # Bekannte Regionen zuerst (EU, NA, JP, Asien), dann die übrigen nach Listen-ID
        ts = sorted(by_platform[label], key=lambda t: (psnregion.region_rank(regions.get(t["np_id"], "")), t["np_id"]))
        if len(ts) == 1:
            out[ts[0]["np_id"]] = label
            continue
        words = []
        for t in ts:                                   # „SSX-TROPHÄENSET“ unterscheidet sich nicht von „SSX“
            ws = _name_words(t.get("name", ""))
            keep = igdb.drop_trophy_words([matching.normalize(w) for w in ws])
            words.append([w for w, k in zip(ws, keep) if k])
        low = [[w.lower() for w in ws] for ws in words]
        k = 0
        while all(len(ws) > k for ws in low) and len({ws[k] for ws in low}) == 1:
            k += 1
        extras = [" ".join(w for w in ws[k:] if w.lower() not in ("remastered", "remaster"))[:32]
                  for ws in words]
        if len({version_base(t.get("name", "")) for t in ts}) > 1:
            # Nicht nur eine andere Edition, sondern ein anderer Name (englische und deutsche
            # Liste: „Barbie and Her Sisters Puppy Rescue“ / „Barbie und ihre Schwestern …“).
            extras = [""] * len(ts)
        same: dict[str, list[int]] = {}
        for i, e in enumerate(extras):
            same.setdefault(e.lower(), []).append(i)
        names = [f"{label} {e}".strip() for e in extras]
        for idxs in same.values():
            if len(idxs) == 1:
                continue
            regs = [regions.get(ts[i]["np_id"], "") for i in idxs]
            n = 0
            for i, r in zip(idxs, regs):
                if r and regs.count(r) == 1:
                    names[i] += f" {r}"
                else:
                    n += 1
                    names[i] += f" Liste {n}"
        for t, name in zip(ts, names):
            out[t["np_id"]] = name
    return out


_TROPHY_TAIL = re.compile(r"[\s\-–—:]*(?:trophäen(?:set|satz|sammlung)?|trophaeen\w*|trophy\s+set|trophies)\s*$", re.I)
_TROPHY_HEAD = re.compile(r"^\s*(?:trophäen|trophies)\s+(?:für|for)\s+", re.I)


def display_name(name: str) -> str:
    """Listenname ohne Trophäen-Zusatz für Antworten: „SSX-TROPHÄENSET“ -> „SSX“,
    „Trophäen für The Elder Scrolls Online“ -> „The Elder Scrolls Online“."""
    out = _TROPHY_HEAD.sub("", _TROPHY_TAIL.sub("", (name or "").strip())).strip()
    return out or (name or "").strip()


def version_label(t: dict) -> str:
    """Kurzname einer Fassung: „PS3“, „PS4 Remastered“, „PS3/Vita“."""
    label = "/".join(PLATFORM_NAME.get(p, p) for p in psn.platforms(t.get("platform")) if p != "PSPC") or "?"
    if "remaster" in matching.normalize(t.get("name", "")):
        label += " Remastered"
    return label


def version_order(label: str) -> tuple:
    return ("Vita" in label and "PS" not in label, label)


def split_word(arg: str, words: dict) -> tuple[str | None, str]:
    """Sucht ein Schlüsselwort (z. B. Zeitraum) im Argument: (Wert, Rest)."""
    found, rest = None, []
    for w in arg.split():
        key = w.lower().strip(".,")
        if found is None and key in words:
            found = words[key]
        else:
            rest.append(w)
    return found, " ".join(rest)


def fit_names(head: str, names: list[str], limit: int = CHAT_MAX) -> str:
    """``head`` plus so viele Namen, wie in eine Chat-Nachricht passen: „A · B … und 180 weitere“."""
    full = head + " · ".join(names)
    if len(full) <= limit:
        return full
    for n in range(len(names) - 1, 0, -1):
        out = f"{head}{' · '.join(names[:n])} … und {fmt(len(names) - n)} weitere"
        if len(out) <= limit:
            return out
    return full[:limit - 1] + "…"


def type_counts(types: list[str]) -> str:
    return " ".join(f"{TYPE_ICON[t]} {fmt(types.count(t))}" for t in psn.TYPES if types.count(t))


# --- Speicher ------------------------------------------------------------------
class LinkStore:
    """Verknüpfungen Twitch-ID -> PSN-Konto, samt letztem Trophäen-Stand."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or links_path()
        self.links: dict[str, dict] = self._load()
        self.version = 0

    def _load(self) -> dict[str, dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return dict(json.load(f).get("links", {}))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            log.error("PSN-Verknüpfungen konnten nicht gelesen werden: %s", e)
            return {}

    def save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"links": self.links}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        self.version += 1

    def get(self, uid: str) -> dict | None:
        return self.links.get(str(uid))

    def by_login(self, name: str) -> tuple[str, dict] | None:
        key = (name or "").strip().lstrip("@").lower()
        for uid, link in self.links.items():
            if key and key in (link.get("login", "").lower(), link.get("twitch", "").lower()):
                return uid, link
        return None

    def by_account(self, account_id: str) -> tuple[str, dict] | None:
        return next(((u, l) for u, l in self.links.items() if l.get("account_id") == account_id), None)

    def link(self, uid: str, twitch: str, login: str, account_id: str, online_id: str) -> dict:
        old = self.links.get(uid) or {}
        same = old.get("account_id") == account_id
        entry = {"twitch": twitch, "login": login, "account_id": account_id, "online_id": online_id,
                 "linked_at": old.get("linked_at") if same else time.time(),
                 "stats": old.get("stats") if same else None,
                 "checked_at": old.get("checked_at") if same else 0}
        self.links[uid] = entry
        self.save()
        return entry

    def unlink(self, uid: str) -> dict | None:
        link = self.links.pop(str(uid), None)
        if link is not None:
            self.save()
        return link


# --- Community -------------------------------------------------------------------
class PSNCommunity:
    def __init__(self, cfg: dict, client: psn.PSNClient, store: LinkStore | None = None,
                 helper: psn.PSNClient | None = None, extras: list[psn.PSNClient] | None = None) -> None:
        self.cfg = cfg
        self.main = client          # Konto des Trophy-Trackers
        self.helper = helper        # eigenes Community-Konto (optional)
        self.extras = list(extras or [])   # zusätzliche Konten nur fürs Archiv (optional)
        self.store = store or LinkStore()
        self.say: Callable[[str], Awaitable[None]] | None = None   # Nachricht in den Chat
        self.plat_alerts = platalerts.PlatAlerts(lambda: self.conf["overlay"])   # OBS-Einblendung
        self.stream_live: Callable[[], bool] = lambda: False
        self.bot_running: Callable[[], bool] = lambda: False
        self.current_game: Callable[[], dict | None] = lambda: None  # Spiel des Streamers
        self.streamer_titles: Callable[[], list[dict]] = lambda: []   # Spieleliste des Streamers (Tracker)
        self.streamer_account: Callable[[], Awaitable[str]] | None = None
        self._bases: dict[tuple, list[int]] = {}   # !fastfertig: nachgeladene Hauptspiel-Stände (ohne Archiv)
        self.archive = psnarchive.ArchiveManager(
            lambda: self.psn, os.path.join(os.path.dirname(self.store.path), "psn_archive"),
            reserve=lambda: self.reserve)
        self.archive.hold = lambda: bool(self.pending_links)
        # Spieledatenbank: welches Spiel meint die Eingabe? (aus ohne Twitch-Secret)
        self.igdb = igdb.IGDB(lambda: self.cfg, os.path.join(os.path.dirname(self.store.path), "igdb_cache.json"))
        # Regionen von Stacks (PS4/PS5): EU, NA, JP, Asien
        self.regions = psnregion.Regions(os.path.join(os.path.dirname(self.store.path), "psn_regions.json"),
                                         lambda: self.psn, lambda n: self.psn.spare(n, self.reserve))
        self._region_task: asyncio.Task | None = None
        # Schwierigkeit/Stunden aus Trophäen-Guides (PSNP+ Guide-Sammlung), täglich aufgefrischt
        self.guides = psnguides.GuideDB(os.path.join(os.path.dirname(self.store.path), "psn_guides.json"))
        # Englischer PSN-Name zu einer NP-ID (setzt die App aus der Trophäenliste), sonst None.
        self.english_name = None
        self.unobtainable = psnunobtainable.UnobtainableList(
            os.path.join(os.path.dirname(self.store.path), "psn_unobtainable.json"))
        self.shutdowns = psnunobtainable.ShutdownList(os.path.join(os.path.dirname(self.store.path), "psn_shutdowns.json"))
        self._region_wanted: dict[str, dict] = {}   # Listen, deren Region als Nächstes gesucht wird
        self.archive.extras = lambda: self.extras
        self._confirms: list[tuple[str, str]] = []     # (Twitch-Name, PSN-ID) zum gebündelten Bestätigen
        self._confirm_task: asyncio.Task | None = None
        self._confirm_last = -1e9                     # monotonic: letzte sofortige Bestätigung
        self.pending_links: dict[str, dict] = {}   # Twitch-ID -> {"raw", "event", "ts"}, in Reihenfolge
        self._link_task: asyncio.Task | None = None
        self.archive.accounts = lambda: [l["account_id"] for l in self.store.links.values()]
        self.archive.active = lambda: {self.store.get(u)["account_id"] for u in self.active_uids()}
        self.archive.wanted = lambda: self.enabled
        self.archive.live = lambda: bool(self.stream_live())
        self.archive.own = lambda: self.own_account
        # Offline (laut Twitch sicher aus) braucht der Tracker sein Konto nicht: Es lädt beim Archiv mit.
        self.archive.idle_tracker = lambda: (
            self.main if self.own_account and self.main.linked and self.stream_live() is False else None)
        self.archive.label = self._label
        self._titles_seen: dict[str, float] = {}
        self._cache: dict[tuple, tuple[float, object]] = {}
        self._inflight: dict[tuple, asyncio.Future] = {}
        self._absorbed: dict[str, float] = {}     # accountId -> Zeitstempel des übernommenen Stands
        self._seen: dict[str, float] = {}         # Twitch-ID -> letzte Chat-Nachricht (monotonic)
        self._last_cmd: dict[tuple[str, str], float] = {}
        self.events: list[dict] = []              # letzte Ansagen fürs Dashboard
        self.last_round = 0.0                     # time.time() der letzten Live-Runde
        self.last_round_info = ""
        self._task: asyncio.Task | None = None

    @property
    def conf(self) -> dict:
        return settings(self.cfg)

    # --- PSN-Konto ---------------------------------------------------------------
    @property
    def psn(self) -> psn.PSNClient:
        """Das Konto für alle Community-Abfragen: das eigene Community-Konto, sobald
        eins verbunden ist, sonst das Konto des Trophy-Trackers."""
        return self.helper if self.helper is not None and self.helper.linked else self.main

    @property
    def own_account(self) -> bool:
        return self.psn is not self.main

    @property
    def reserve(self) -> int:
        """Anfragen, die auf dem benutzten Konto für den Trophy-Tracker frei bleiben."""
        return 0 if self.own_account else RESERVE

    def _label(self, acc: str) -> str:
        found = self.store.by_account(acc)
        if not found:
            return acc
        link = found[1]
        return f"{link.get('twitch') or link['online_id']} ({link['online_id']})" \
            if link.get("twitch") and link["twitch"].lower() != link["online_id"].lower() else link["online_id"]

    @property
    def enabled(self) -> bool:
        return bool(self.conf.get("enabled")) and self.psn.linked

    # --- Chat ----------------------------------------------------------------
    def seen(self, event: dict) -> None:
        """Jede Chat-Nachricht: merkt sich, wer gerade aktiv ist (für Live-Ansagen)
        und hält den Anzeigenamen verknüpfter Zuschauer aktuell."""
        uid = str(event.get("chatter_user_id") or "")
        if not uid:
            return
        self._seen[uid] = time.monotonic()
        link = self.store.get(uid)
        if link:
            name, login = event.get("chatter_user_name") or "", (event.get("chatter_user_login") or "").lower()
            if name and (link.get("twitch") != name or link.get("login") != login):
                link.update(twitch=name, login=login)
                self.store.save()

    def command(self, cmd: str) -> str | None:
        """Interner Name für einen Chat-Befehl, wenn er zur Community gehört und an ist."""
        name = ALIASES.get(cmd)
        if not name or not self.enabled or not self.conf["commands"].get(name, True):
            return None
        return name

    def active_commands(self) -> list[str]:
        """Eingeschaltete Befehle (interne Namen) in fester Reihenfolge."""
        if not self.enabled:
            return []
        return [c for c in COMMANDS if self.conf["commands"].get(c, True)]

    async def handle(self, cmd: str, arg: str, event: dict) -> str | None:
        name = self.command(cmd)
        if not name:
            return None
        uid = str(event.get("chatter_user_id") or "")
        sub = arg.strip().split(" ")[0].lower()
        # Verknüpfen/Lösen sperrt nichts: Direkt danach soll !stats usw. gleich gehen.
        setup = name == "psn" and sub in ("link", "verknüpfen", "verknuepfen", "unlink", "trennen", "lösen", "loesen")
        if not setup:
            # Pause je Zuschauer UND Befehl: !stats direkt nach !plat geht, zweimal !stats nicht.
            # Befehle ohne PSN-Anfrage (!hatplat …) sperren nur dieselbe Eingabe; ein anderes Spiel
            # geht nach FREE_GAP Sekunden („!hatplat isaac“, dann „!hatplat the binding of isaac“).
            now, pause = time.monotonic(), float(self.conf.get("cooldown") or 0)
            keys = [((uid, name), pause)]
            if name in FREE_CMDS:
                keys = [((uid, name, " ".join(arg.lower().split())), pause), ((uid, name), min(pause, FREE_GAP))]
            if any(now - self._last_cmd.get(k, -1e9) < wait for k, wait in keys):
                log.info("PSN-Befehl %s von %s übersprungen (Pause je Zuschauer).", cmd, event.get("chatter_user_name"))
                return None
            for k, _ in keys:
                self._last_cmd[k] = now
        try:
            return (await getattr(self, f"cmd_{name}")(arg.strip(), event))[:MAX_MSG]
        except (NotLinked, NotReady, psn.PSNError) as e:
            return self._error_text(e, cmd)

    @staticmethod
    def _error_text(e: Exception, cmd: str = "") -> str:
        if isinstance(e, (NotLinked, NotReady, psn.PSNNotFound)):
            return str(e)
        if isinstance(e, psn.PSNPrivateError):
            return "Die Trophäen dieses Profils sind nicht öffentlich (PlayStation: Datenschutz → Trophäen → „Jeder“)."
        if isinstance(e, psn.PSNRateLimit):
            return "PSN macht gerade eine kurze Pause. Versuch es in ein paar Minuten nochmal."
        log.warning("PSN-Befehl %s fehlgeschlagen: %s", cmd, e)
        return "PSN ist gerade nicht erreichbar. Versuch es später nochmal."

    def _who(self, arg: str, event: dict) -> tuple[str, str, str | None]:
        """(accountId, PSN-Name, Twitch-ID) zum Argument oder zum Zuschauer selbst."""
        arg = arg.strip()
        if not arg:
            uid = str(event.get("chatter_user_id") or "")
            link = self.store.get(uid)
            if not link:
                raise NotLinked("Verknüpfe zuerst dein PSN-Konto: !psn link DeinPSNName")
            return link["account_id"], link["online_id"], uid
        found = self.store.by_login(arg)
        if found:
            uid, link = found
            return link["account_id"], link["online_id"], uid
        if arg.startswith("@") or not valid_psn(arg):
            raise NotLinked(f"{arg.lstrip('@')} hat noch kein PSN-Konto verknüpft.")
        return "", valid_psn(arg), None      # PSN-ID direkt, accountId folgt in _resolve

    async def _resolve(self, arg: str, event: dict) -> tuple[str, str, str | None]:
        acc, name, uid = self._who(arg, event)
        if not acc:
            prof = await self.psn.profile(name)
            acc, name = prof["account_id"], prof["online_id"]
            if prof.get("summary") and ("summary", acc) not in self._cache:
                self._cache[("summary", acc)] = (time.monotonic(), prof["summary"])   # spart !stats & Co. eine Anfrage
        return acc, name, uid

    # --- Zwischenspeicher ----------------------------------------------------
    def _need(self, n: int) -> None:
        if not self.psn.spare(n, self.reserve):
            raise psn.PSNRateLimit("Community-Anteil der Sicherheitsgrenze erreicht.", 60)

    async def _cached(self, key: tuple, ttl: float, cost: int, fetch, fresh: bool = False):
        hit = self._cache.get(key)
        if hit and not fresh and time.monotonic() - hit[0] < ttl:
            log.debug("PSN-Community: %s aus dem Zwischenspeicher (noch %d s gültig).", self._key_text(key),
                      ttl - (time.monotonic() - hit[0]))
            return hit[1]
        if key in self._inflight:                 # gleiche Abfrage läuft schon
            return await asyncio.shield(self._inflight[key])
        self._need(cost)
        log.debug("PSN-Community: %s wird neu abgefragt (bis zu %d Anfrage%s).", self._key_text(key), cost,
                  "n" if cost != 1 else "")
        fut = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        try:
            value = await fetch()
        except asyncio.CancelledError:
            fut.cancel()
            raise
        except BaseException as e:
            fut.set_exception(e)
            fut.exception()                       # gilt als abgeholt
            raise
        finally:
            self._inflight.pop(key, None)
        fut.set_result(value)
        self._cache[key] = (time.monotonic(), value)
        return value

    def _key_text(self, key: tuple) -> str:
        what = {"summary": "Trophäen-Übersicht", "titles": "Spieleliste", "earned": "Trophäen eines Spiels",
                "recent": "Letzte Trophäen", "defs": "Trophäenliste", "rarity": "Seltenheit"}.get(key[0], key[0])
        who = self._label(key[1]) if key[0] in ("summary", "titles", "earned", "recent") else key[1]
        return f"{what} von {who}" if key[0] in ("summary", "titles", "earned", "recent") else f"{what} {who}"

    async def summary(self, acc: str, uid: str | None = None, fresh: bool = False) -> dict:
        s = await self._cached(("summary", acc), TTL_SUMMARY, 1,
                               lambda: self.psn.trophy_summary(acc), fresh)
        # Nur frisch geholte Stände übernehmen, nicht jeden Treffer aus dem Zwischenspeicher.
        stamp = self._cache[("summary", acc)][0]
        if self._absorbed.get(acc) == stamp:
            return s
        self._absorbed[acc] = stamp
        if uid is None:
            found = self.store.by_account(acc)
            uid = found[0] if found else None
        if uid and self.store.get(uid):
            await self._absorb(uid, s)
        return s

    async def titles(self, acc: str, fresh: bool = False) -> list[dict]:
        value = await self._cached(("titles", acc), TTL_TITLES, 2,
                                   lambda: self.psn.trophy_titles(acc), fresh)
        # Frisch geholte Spieleliste verknüpfter Zuschauer gleich ins Archiv übernehmen.
        stamp = self._cache[("titles", acc)][0]
        if self._titles_seen.get(acc) != stamp and self.store.by_account(acc):
            self._titles_seen[acc] = stamp
            self.archive.get(acc).set_titles(value)
        return value

    async def _arc(self, acc: str, name: str, only=None, what: str = "Trophäen-Historie") -> psnarchive.Archive:
        """Archiv eines verknüpften Zuschauers, mit allen Spielen, die ``only`` auswählt
        (ohne Filter: alle). Wenige fehlende Spiele lädt der Befehl selbst nach."""
        if not self.store.by_account(acc):
            raise NotLinked(f"Diese Auswertung gibt es nur für verknüpfte Zuschauer. {name} kann sich mit "
                            "!psn link verknüpfen.")
        self.archive.asked(acc)
        arc = self.archive.get(acc)
        await self.titles(acc)
        pend = arc.pending(only)
        if pend and len(pend) <= ON_DEMAND:
            log.debug("PSN-Archiv %s: Befehl lädt %d fehlende Spiele selbst nach (%s).", self._label(acc),
                      len(pend), ", ".join(t["name"] for t in pend))
            for t in pend:
                self._need(1)
                arc.put(t, await psnarchive.fetch_game(self.psn, acc, t))
            pend = []
        if pend:
            p = arc.progress()
            when = self.archive.eta(len(arc.pending()))
            log.debug("PSN-Archiv %s: Befehl braucht %d Spiele, die noch fehlen - Antwort „lädt noch“.",
                      self._label(acc), len(pend))
            raise NotReady(f"⏳ Tally lädt gerade noch die {what} von {name} ({fmt(p['done'])} von "
                           f"{fmt(p['games'])} Spielen, Platin-Spiele zuerst). Das läuft im Hintergrund und "
                           f"dauert noch {when}. Versuch es dann nochmal.")
        return arc

    async def _defs(self, np_id: str, service: str) -> dict[int, dict]:
        defs, _ = await self._cached(("defs", np_id), TTL_DEFS, 1,
                                     lambda: self.psn.title_definitions(np_id, service, groups=False))
        return {t["id"]: t for t in defs}

    # --- Befehle -------------------------------------------------------------
    async def cmd_psn(self, arg: str, event: dict) -> str:
        sub, _, rest = arg.partition(" ")
        if sub.lower() in ("link", "verknüpfen", "verknuepfen"):
            return await self._link(rest.strip(), event)
        if sub.lower() in ("unlink", "trennen", "lösen", "loesen"):
            link = self.unlink(str(event.get("chatter_user_id") or ""))
            return (f"Dein PSN-Konto {link['online_id']} ist nicht mehr verknüpft." if link
                    else "Du hast kein PSN-Konto verknüpft.")
        acc, name, uid = await self._resolve(arg, event)
        s = await self.summary(acc, uid)
        e = s["earned"]
        return (f"🎮 {name} · Level {fmt(s['level'])} · {fmt(total(e))} Trophäen · "
                f"🏆 {fmt(e['platinum'])} Platins · mehr mit !stats")

    def unlink(self, uid: str) -> dict | None:
        """Verknüpfung lösen und das Trophäen-Archiv des Kontos löschen."""
        link = self.store.unlink(uid)
        if link and not self.store.by_account(link.get("account_id")):
            self.archive.drop(link.get("account_id"))
            self.regions.drop_account(link.get("account_id"))
        return link

    async def _link(self, raw: str, event: dict, queued: bool = False) -> str:
        """``!psn link Name``. Ist PSN gerade ausgelastet, wartet die Verknüpfung in
        ``pending_links``; ``queued``: Aufruf aus der Warteschlange (wirft dann
        ``PSNRateLimit``, damit sie wartend bleibt)."""
        name = valid_psn(raw)
        if not name:
            return "So geht's: !psn link DeinPSNName (3–16 Zeichen, so wie auf der PlayStation)."
        uid = str(event.get("chatter_user_id") or "")
        if not uid:
            return "Das hat nicht geklappt."
        if not queued and self.pending_links:
            return self._queue_link(uid, raw, event)       # andere warten schon: hinten anstellen
        try:
            self._need(1)
            prof = await self.psn.profile(name)          # bringt die Trophäen-Übersicht meist gleich mit
            other = self.store.by_account(prof["account_id"])
            if other and other[0] != uid:
                return f"Das PSN-Konto {prof['online_id']} ist schon mit {other[1].get('twitch') or 'einem anderen Zuschauer'} verknüpft."
            s = prof.get("summary")
            if s is None:
                self._need(1)
                s = await self.psn.trophy_summary(prof["account_id"])
        except psn.PSNPrivateError:
            return (f"Die Trophäen von {name} sind nicht öffentlich. Stell sie auf der PlayStation "
                    "unter Datenschutz → Trophäen auf „Jeder“ und versuch es nochmal.")
        except psn.PSNRateLimit as e:
            if queued:
                raise
            return self._queue_link(uid, raw, event, e.retry_after)
        old = self.store.get(uid)
        if old and old.get("account_id") != prof["account_id"]:
            self.archive.drop(old["account_id"])
        stamp = time.monotonic()
        self._cache[("summary", prof["account_id"])] = (stamp, s)
        self._absorbed[prof["account_id"]] = stamp
        self.store.link(uid, event.get("chatter_user_name") or "", (event.get("chatter_user_login") or "").lower(),
                        prof["account_id"], prof["online_id"])
        await self._absorb(uid, s)
        log.info("PSN-Community: %s ist jetzt mit %s verknüpft.", event.get("chatter_user_name"), prof["online_id"])
        return self._confirm(event.get("chatter_user_name") or "", prof["online_id"], queued)

    # --- Bestätigungen bündeln -----------------------------------------------------
    def _confirm(self, user: str, online_id: str, queued: bool) -> str:
        """Bestätigung einer Verknüpfung. Die erste nach einer ruhigen Phase geht sofort
        als Antwort raus; weitere kurz danach (und alle aus der Warteschlange) sammelt
        Tally und schreibt sie nach ``CONFIRM_WINDOW`` Sekunden in einer Nachricht."""
        now = time.monotonic()
        if not self.say or (not queued and not self._confirms and now - self._confirm_last >= CONFIRM_WINDOW):
            self._confirm_last = now
            return f"✅ Verknüpft mit {online_id}! {LINKED_HINT}"
        self._confirms.append((user, online_id))
        if self._confirm_task is None or self._confirm_task.done():
            self._confirm_task = asyncio.get_running_loop().create_task(self._confirm_later())
        return ""

    async def _confirm_later(self) -> None:
        await asyncio.sleep(CONFIRM_WINDOW)
        await self.flush_confirms()

    async def flush_confirms(self) -> None:
        items, self._confirms = self._confirms, []
        if not items or not self.say:
            return
        self._confirm_last = time.monotonic()
        if len(items) == 1:
            user, online = items[0]
            await self.say(f"@{user} ✅ Verknüpft mit {online}! {LINKED_HINT}"[:MAX_MSG])
            return
        parts = [f"@{u}" + (f" ({o})" if o.lower() != u.lower() else "") for u, o in items]
        head, tail = "✅ Verknüpft: ", f". {LINKED_HINT}"
        msg = head
        for p in parts:
            if len(msg) + len(p) + 2 + len(tail) > MAX_MSG and msg != head:
                await self.say(msg + tail)
                msg = head
            msg += ("" if msg == head else ", ") + p
        await self.say(msg + tail)

    # --- Warteschlange fürs Verknüpfen -----------------------------------------------
    def _queue_link(self, uid: str, raw: str, event: dict, retry_after: float = 60.0) -> str:
        name = valid_psn(raw) or raw
        if uid in self.pending_links:
            self.pending_links[uid].update(raw=raw, event=event)
        elif len(self.pending_links) >= LINK_QUEUE_MAX:
            return "PSN ist gerade sehr ausgelastet. Versuch es in ein paar Minuten nochmal mit !psn link " + name
        else:
            self.pending_links[uid] = {"raw": raw, "event": event, "ts": time.time()}
            log.info("PSN-Community: Verknüpfung von %s mit %s wartet (Platz %d).",
                     event.get("chatter_user_name"), name, len(self.pending_links))
        pos = list(self.pending_links).index(uid) + 1
        wait = max(retry_after, self.psn.budget().get("paused_for") or 0, 60)
        minutes = max(1, round((wait + pos * 3) / 60))
        return (f"⏳ PSN ist gerade ausgelastet. Ich verknüpfe dich mit {name}, sobald es weitergeht "
                f"(Platz {pos}, ca. {minutes} Min.). Du musst nichts weiter tun.")

    async def link_queue_step(self) -> bool:
        """Arbeitet die nächste wartende Verknüpfung ab. True, wenn eine erledigt wurde."""
        now = time.time()
        for uid, p in list(self.pending_links.items()):
            if now - p["ts"] > LINK_QUEUE_TTL:
                del self.pending_links[uid]
                who = p["event"].get("chatter_user_name") or ""
                log.info("PSN-Community: Verknüpfung von %s aufgegeben (PSN zu lange ausgelastet).", who)
                await self._say_to(who, "das Verknüpfen hat leider nicht geklappt, PSN war zu lange ausgelastet. "
                                        f"Bitte versuch es später nochmal mit !psn link {valid_psn(p['raw']) or ''}".strip())
        done = False
        for _ in range(LINK_BATCH):
            if not self.pending_links or not self.psn.linked:
                break
            if self.psn.budget().get("paused_for") or not self.psn.spare(1, self.reserve):
                break
            uid, p = next(iter(self.pending_links.items()))
            try:
                msg = await self._link(p["raw"], p["event"], queued=True)
            except psn.PSNRateLimit:
                break                          # bleibt vorne in der Schlange
            except (NotLinked, NotReady, psn.PSNError) as e:
                msg = self._error_text(e, "!psn link")
            self.pending_links.pop(uid, None)
            if msg:                            # Erfolg kommt gebündelt (siehe _confirm)
                await self._say_to(p["event"].get("chatter_user_name") or "", msg)
            done = True
        return done

    async def _say_to(self, user: str, msg: str) -> None:
        if self.say and user:
            await self.say(f"@{user} {msg}"[:MAX_MSG])

    async def _link_loop(self) -> None:
        while True:
            await asyncio.sleep(LINK_TICK)
            try:
                await self.link_queue_step()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.error("PSN-Community: Warteschlange fürs Verknüpfen: %s", e)

    # --- Eigenes Community-Konto ---------------------------------------------------------
    def account_state(self) -> dict:
        h = self.helper
        return {"own": self.own_account,
                "helper_linked": bool(h and h.linked),
                "helper_online_id": (h.conf.get("login_online_id") if h else "") or "",
                "helper_token": h.token_status() if h and h.linked else None,
                "helper_budget": h.budget() if h and h.linked else None,
                "extras": [{"key": c.key, "online_id": c.conf.get("login_online_id") or "",
                            "token": c.token_status()} for c in self.extras if c.linked],
                "extra_slots": len(self.extras),
                "main_online_id": self.main.conf.get("login_online_id") or ""}

    def accounts_overview(self) -> list[dict]:
        """Alle PSN-Konten mit ihrem Kontingent (Anfragen in den letzten 15 Minuten)."""
        rows = []

        def row(client, role: str, what: str, reserve: int = 0, paused: int = 0, error: str = "") -> None:
            b = client.budget()
            rows.append({"key": client.key, "online_id": client.conf.get("login_online_id") or "",
                         "role": role, "what": what, "used": b["used"], "max": b["max"], "reserve": reserve,
                         "paused_for": max(b["paused_for"], paused), "error": error})

        if self.main.linked:
            helps = self.own_account and self.archive.idle_tracker() is self.main
            row(self.main, "Trophy-Tracker",
                ("Trophy-Tracker, lädt offline beim Archiv mit" if helps else "Trophy-Tracker")
                if self.own_account else "Trophy-Tracker, Chat-Befehle, Verknüpfen und Archiv",
                reserve=0 if self.own_account else RESERVE)
        if self.own_account:
            row(self.helper, "Community", "Chat-Befehle, Verknüpfen und Archiv")
        xs = {x["key"]: x for x in self.archive.status()["extras"]}
        for i, c in enumerate(self.archive.linked_extras(), 1):
            x = xs.get(c.key, {})
            row(c, f"Archiv {i}", "nur Archiv", paused=x.get("paused_for", 0), error=x.get("error", ""))
        return rows

    async def cmd_stats(self, arg: str, event: dict) -> str:
        acc, name, uid = await self._resolve(arg, event)
        s = await self.summary(acc, uid)
        titles = await self.titles(acc)
        e = s["earned"]
        parts = [f"📊 {name}",
                 f"Level {fmt(s['level'])} ({s['progress']} % zum nächsten)",
                 f"{fmt(total(e))} Trophäen: 🏆 {fmt(e['platinum'])} 🥇 {fmt(e['gold'])} "
                 f"🥈 {fmt(e['silver'])} 🥉 {fmt(e['bronze'])}"]
        if titles:
            avg = sum(t["progress"] for t in titles) / len(titles)
            done = sum(1 for t in titles if t["progress"] >= 100)
            parts += [f"{fmt(len(titles))} Spiele", f"Ø-Completion {avg:.1f} %".replace(".", ","),
                      f"{fmt(done)}× 100 %"]
        return " · ".join(parts)

    def _plats(self, titles: list[dict]) -> list[dict]:
        return [t for t in titles if t["earned"].get("platinum")]

    async def _latest_plats(self, acc: str, n: int, titles: list[dict] | None = None) -> list[dict]:
        """Die ``n`` zuletzt geholten Platins, neueste zuerst: ``{"title", "at", "rate"}``.

        PSN sortiert die Spieleliste nach der letzten Aktivität, nicht nach dem
        Platin-Datum: Wer in einem alten Platin-Spiel später DLC-Trophäen holt,
        schiebt es wieder nach oben. Die Platin eines Spiels kann aber nie nach
        seiner letzten Aktivität liegen. Deshalb die Spiele in dieser Reihenfolge
        durchgehen, das echte Platin-Datum nachschlagen (Archiv, sonst PSN) und
        aufhören, sobald das nächste Spiel zuletzt vor der n-ten gefundenen Platin
        aktiv war: Dann kann keins mehr neuer sein."""
        titles = titles if titles is not None else await self.titles(acc)
        plats = sorted(self._plats(titles), key=lambda t: t.get("last_updated") or "", reverse=True)
        arc = self.archive.get(acc) if self.store.by_account(acc) else None
        found: list[dict] = []
        lookups = 0
        for t in plats:
            active = to_ts(t.get("last_updated") or "")
            if len(found) >= n:
                nth = sorted((f["at"] or 0 for f in found), reverse=True)[n - 1]
                if active is not None and active < nth:
                    break
            at, rate = None, None
            rec = arc.games.get(t["np_id"]) if arc else None
            hit = next((r for r in rec["t"] if r[1] == "platinum" and r[2]), None) if rec else None
            if hit:
                at, rate = hit[2], hit[3]
            elif lookups < LATEST_LOOKUPS:
                lookups += 1
                try:
                    got = await self._cached(("earned", acc, t["np_id"]), TTL_RECENT, 1,
                                             lambda t=t: self.psn.earned(acc, t["np_id"], t["service"]))
                    # Die Platin ist in jeder Trophäenliste die Trophäe Nr. 0.
                    p = got.get(0) or {}
                    at, rate = to_ts(p.get("earned_at") or ""), p.get("rate")
                except psn.PSNError:
                    pass
            else:
                break       # Anfragen sparen: so genau wie bisher möglich
            found.append({"title": t, "at": at if at is not None else active, "rate": rate,
                          "dated": at is not None})
        found.sort(key=lambda f: f["at"] or 0, reverse=True)
        return found[:n]

    async def cmd_plat(self, arg: str, event: dict) -> str:
        acc, name, uid = await self._resolve(arg, event)
        s = await self.summary(acc, uid)
        n = s["earned"]["platinum"]
        if not n:
            return f"🏆 {name} hat noch keine Platin. Das wird schon!"
        latest = await self._latest_plats(acc, 1)
        if not latest:
            return f"🏆 {name} hat {fmt(n)} Platin{'s' if n != 1 else ''}."
        last = latest[0]
        when = f" am {de_day(last['at'])}" if last["dated"] else ""
        when += f" ({pct(last['rate'])} haben sie)" if when and last["rate"] is not None else ""
        return f"🏆 {name} hat {fmt(n)} Platin{'s' if n != 1 else ''}. Zuletzt: {last['title']['name']}{when}."

    async def cmd_letzteplats(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        plats = await self._latest_plats(acc, 5)
        if not plats:
            return f"🏆 {name} hat noch keine Platin."
        return f"🏆 Letzte Platins von {name}: " + " · ".join(p["title"]["name"] for p in plats)

    async def cmd_fortschritt(self, arg: str, event: dict) -> str:
        # Erstes Wort @Zuschauer? Dann dessen Fortschritt, der Rest ist das Spiel.
        who, game = "", arg
        if arg.startswith("@"):
            who, _, game = arg.partition(" ")
        acc, name, _ = await self._resolve(who, event)
        titles = await self.titles(acc)
        game = game.strip()
        if game:
            hits, meant = await self._lookup(game, titles)
            if not hits:
                if meant:
                    return f"{name} hat {meant} nicht in der Trophäenliste."
                return f"{name} hat kein Spiel mit „{game[:60]}“ in der Trophäenliste."
            # Mehrere Fassungen: die, in der man am weitesten ist
            title = max(hits, key=lambda t: t.get("progress") or 0)
        else:
            cur = self.current_game() or {}
            if not cur.get("np_id"):
                return "Gerade läuft kein Spiel im Trophy-Tracker. So geht's: !fortschritt <Spiel>"
            title = next((t for t in titles if t["np_id"] == cur["np_id"]), None)
            if not title:
                return f"{name} hat {cur.get('name') or 'das aktuelle Spiel'} noch nicht gespielt."
        d, e = title["defined"], title["earned"]
        got = " ".join(f"{TYPE_ICON[t]} {e[t]}/{d[t]}" for t in psn.TYPES if d.get(t))
        return f"🎮 {name} in {title['name']}: {title['progress']} % · {got}"

    async def cmd_letzte(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        recent = await self._cached(("recent", acc), TTL_RECENT, 6, lambda: self._recent(acc))
        if not recent:
            return f"{name} hat noch keine Trophäen."
        parts = [f"{TYPE_ICON.get(r['type'], '🏅')} {r['name']} ({r['game']}"
                 + (f", {pct(r['rate'])}" if r["rate"] is not None else "") + ")" for r in recent]
        return f"🕐 Letzte Trophäen von {name}: " + " · ".join(parts)

    async def _recent(self, acc: str, n: int = 3) -> list[dict]:
        """Die ``n`` zuletzt verdienten Trophäen aus den beiden zuletzt gespielten Spielen."""
        out: list[dict] = []
        for title in (await self.titles(acc))[:2]:
            if not total(title["earned"]):
                continue
            got = await self.psn.earned(acc, title["np_id"], title["service"])
            defs, _ = await self.psn.title_definitions(title["np_id"], title["service"], groups=False)
            by_id = {t["id"]: t for t in defs}
            for tid, g in got.items():
                if g["earned"] and g["earned_at"] and tid in by_id:
                    out.append({"name": by_id[tid]["name"], "type": by_id[tid]["type"], "game": title["name"],
                                "rate": g["rate"], "at": g["earned_at"]})
            if len(out) >= n:
                break
        out.sort(key=lambda r: r["at"], reverse=True)
        return out[:n]

    async def cmd_meilenstein(self, arg: str, event: dict) -> str:
        acc, name, uid = await self._resolve(arg, event)
        s = await self.summary(acc, uid)
        plats, tro = s["earned"]["platinum"], total(s["earned"])
        np_, nt = next_step(plats, PLAT_STEPS, PLAT_EVERY), next_step(tro, TROPHY_STEPS, TROPHY_EVERY)
        return (f"🎯 {name}: noch {fmt(np_ - plats)} Platin{'s' if np_ - plats != 1 else ''} bis zur {fmt(np_)}. · "
                f"noch {fmt(nt - tro)} Trophäen bis {fmt(nt)} · Level {fmt(s['level'])} → "
                f"{fmt(s['level'] + 1)} zu {s['progress']} %")

    async def cmd_vergleich(self, arg: str, event: dict) -> str:
        names = arg.split()
        if not names:
            return "So geht's: !vergleich @Zuschauer (oder zwei Namen)."
        a_arg, b_arg = ("", names[0]) if len(names) == 1 else (names[0], names[1])
        a_acc, a_name, a_uid = await self._resolve(a_arg, event)
        b_acc, b_name, b_uid = await self._resolve(b_arg, event)
        if a_acc == b_acc:
            return "Mit sich selbst vergleichen ist ein Unentschieden. 😉"
        a, b = await self.summary(a_acc, a_uid), await self.summary(b_acc, b_uid)

        def row(label: str, x: int, y: int) -> str:
            return f"{label} {fmt(x)}{' ✅' if x > y else ''} : {fmt(y)}{' ✅' if y > x else ''}"
        return (f"⚔️ {a_name} vs {b_name} · " + " · ".join([
            row("Level", a["level"], b["level"]),
            row("🏆", a["earned"]["platinum"], b["earned"]["platinum"]),
            row("Trophäen", total(a["earned"]), total(b["earned"])),
            row("🥇", a["earned"]["gold"], b["earned"]["gold"])]))

    async def cmd_psntop(self, arg: str, event: dict) -> str:
        rows = self.leaderboard()[:5]
        if not rows:
            return "Noch hat niemand sein PSN-Konto verknüpft. Mach den Anfang: !psn link DeinPSNName"
        medals = ["🥇", "🥈", "🥉", "4.", "5."]
        return "🏆 PSN-Top: " + " · ".join(
            f"{medals[i]} {r['twitch'] or r['online_id']} ({fmt(r['stats']['platinum'])} Platins)"
            for i, r in enumerate(rows))

    def leaderboard(self) -> list[dict]:
        rows = [l for l in self.store.links.values() if l.get("stats")]
        return sorted(rows, key=lambda l: (-l["stats"]["platinum"], -l["stats"]["total"], l.get("twitch", "").lower()))

    # --- Erweiterte Auswertungen ---------------------------------------------------
    def _find(self, query: str, titles: list[dict]) -> list[dict]:
        """Alle Einträge (PS4/PS5-Fassungen) zum Spiel, das am besten zu ``query`` passt."""
        names = list(dict.fromkeys(t["name"] for t in titles if t.get("name")))
        hit = matching.best_match(query, names, 70) if query.strip() else None
        return [t for t in titles if t["name"] == hit[0]] if hit else []

    async def _lookup(self, query: str, titles: list[dict]) -> tuple[list[dict], str | None]:
        """Wie ``_find``, aber mit der Spieledatenbank: (Einträge, gemeintes Spiel).

        Ist die Eingabe genau ein Spiel der Liste, reicht die Liste. Sonst sagt IGDB,
        welches Spiel gemeint ist ("skyrim" = "The Elder Scrolls V: Skyrim",
        "need for speed 2015" = "Need for Speed" von 2015), und gesucht wird genau
        das. Steht es in keiner Liste, gibt es keinen Treffer statt eines ähnlich
        klingenden Spiels ("fortnite" ist nicht "Drake's Fortune"); das gemeinte
        Spiel kommt dann für die Antwort mit zurück. Ohne IGDB: wie ``_find``."""
        local = self._find(query, titles)
        text, _ = igdb.year_of(query)
        if local and igdb.list_key(local[0]["name"]) == igdb.list_key(text):
            return local, None
        try:
            meant = await self.igdb.meant(query)
        except Exception as e:                          # nie einen Befehl an IGDB scheitern lassen
            log.warning("IGDB-Abfrage fehlgeschlagen: %s", e)
            meant = None
        if not meant:
            return local, None
        # Jeden Listennamen nur einmal vergleichen: Bei großen Communities stehen dieselben
        # Spiele zigfach in den Listen (29.000 Listen, aber deutlich weniger Namen).
        names = {t.get("name", "") for t in titles}
        same = {n for n in names if any(igdb.same_game(m, n) for m in meant["names"])}
        hits = [t for t in titles if t.get("name", "") in same]
        if not hits:
            # Das gemeinte Spiel hat keiner – vielleicht ein anderes, auf das die Eingabe genauso
            # passt („gta“: San Andreas hat keiner, GTA V schon).
            for other in meant.get("others") or []:
                same = {n for n in names if any(igdb.same_game(m, n) for m in other["names"])}
                if same:
                    log.info("Spielsuche: „%s“ ist laut IGDB %s – hat keiner, nehme %s.",
                             query, meant["name"], other["name"])
                    meant = other
                    hits = [t for t in titles if t.get("name", "") in same]
                    break
        if hits:
            if local and local[0]["np_id"] not in {t["np_id"] for t in hits}:
                log.info("Spielsuche: „%s“ ist laut IGDB %s, nicht %s.", query, meant["name"], local[0]["name"])
            return hits, meant["name"]
        if local:
            from rapidfuzz import fuzz
            # Anders geschrieben (deutscher Listenname, Zusatz) oder ein ganz anderes Spiel?
            lk, nums = igdb.list_key(local[0]["name"]), igdb.numbers(local[0]["name"])
            if any(fuzz.ratio(lk, igdb.list_key(n)) >= 70 and igdb.numbers(n) == nums for n in meant["names"]):
                return local, None
            log.info("Spielsuche: „%s“ ist laut IGDB %s – nicht in der Liste, %s verworfen.",
                     query, meant["name"], local[0]["name"])
        return [], meant["name"]

    def _split_who(self, arg: str) -> tuple[str, str]:
        """``@Zuschauer Rest`` -> (Zuschauer, Rest); sonst ("", arg)."""
        if arg.startswith("@"):
            who, _, rest = arg.partition(" ")
            return who, rest.strip()
        return "", arg.strip()

    async def cmd_ersteplat(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        arc = await self._arc(acc, name, lambda t: bool(t["earned"].get("platinum")), "Platins")
        plats = arc.plats()
        if not plats:
            return f"🏆 {name} hat noch keine Platin."
        p = plats[0]
        rate = f" ({pct(p['rate'])} haben sie)" if p["rate"] is not None else ""
        return f"🏆 Erste Platin von {name}: {p['name']} am {de_day(p['at'])}{rate}."

    async def cmd_hatplat(self, arg: str, event: dict) -> str:
        return await self._who_has(arg, "hatplat", lambda t: bool(t["earned"].get("platinum")))

    async def cmd_hat100(self, arg: str, event: dict) -> str:
        # PSN rechnet den Fortschritt über alle Trophäen-Gruppen, DLCs eingeschlossen.
        return await self._who_has(arg, "hat100%", lambda t: (t.get("progress") or 0) >= 100)

    async def _who_has(self, arg: str, cmd: str, done: Callable[[dict], bool]) -> str:
        """Wer aus der Community das Spiel geschafft hat (Platin oder 100 %), aus den Archiven.
        Fassungen (PS3, PS4, Remastered …) haben eigene Trophäenlisten und werden getrennt
        gezählt; eine Plattform in der Eingabe („uncharted 3 ps3“) wählt eine davon aus."""
        want, query = split_word(arg, PLATFORM_ARGS)
        if not query:                               # „!hatplat ps4“ meint wohl kein Spiel namens PS4
            want, query = None, arg.strip()
        if not query:
            return f"So geht's: !{cmd} <Spiel> [PS3|PS4|PS5|Vita]"
        plat = cmd == "hatplat"
        pool: list[tuple[dict, dict]] = []          # (Verknüpfung, Spiel)
        for link in self.store.links.values():
            pool += [(link, t) for t in self.archive.get(link["account_id"]).titles]
        if not pool:
            return "Tally kennt die Spielelisten der Community noch nicht. Versuch es später nochmal."
        hits, meant = await self._lookup(query, [t for _, t in pool])
        if not hits:
            if meant:
                return f"Niemand aus der Community hat {meant} gespielt."
            return f"Niemand aus der Community hat ein Spiel mit „{query[:60]}“ gespielt."
        if not want and re.search(r"\bremake\b", query, re.I) and not any(
                re.search(r"\bremake\b", t["name"], re.I) for t in hits):
            want = "PS5"                            # „Demon's Souls Remake“: Sony nennt beide gleich
        bases = {version_base(t["name"]) for t in hits}
        group = [(l, t) for l, t in pool if version_base(t["name"]) in bases]
        game = min((t["name"] for _, t in group), key=len)
        game = display_name(game)                   # „SSX“ statt Sonys „SSX-TROPHÄENSET“
        labels = stack_labels([t for _, t in group], await self._stack_regions(group))
        versions: dict[str, list[tuple[dict, dict]]] = {label: [] for label in labels.values()}
        for l, t in group:
            versions[labels[t["np_id"]]].append((l, t))
        icon, verb = ("🏆", "platiniert") if plat else ("💯", "auf 100 % gebracht")
        if want:
            versions = {k: v for k, v in versions.items() if any(want in psn.platforms(t["platform"]) for _, t in v)}
            if not versions:
                return (f"{icon} {game} hat aus der Community noch niemand auf {PLATFORM_NAME.get(want, want)} "
                        f"gespielt, nur auf " + ", ".join(dict.fromkeys(version_label(t) for _, t in sorted(
                            group, key=lambda r: version_order(version_label(r[1]))))) + ".")

        def tally(rows: list[tuple[dict, dict]]) -> tuple[list[str], int]:
            who = sorted({l.get("twitch") or l["online_id"] for l, t in rows if done(t)}, key=str.lower)
            return who, len({l["account_id"] for l, _ in rows})

        if len(versions) == 1:
            label, rows = next(iter(versions.items()))
            who, played = tally(rows)
            if not who:
                return (f"{icon} {game} ({label}) hat noch niemand aus der Community {verb} "
                        f"({plural(played, 'Zuschauer hat', 'Zuschauer haben')} es gespielt).")
            return (f"{icon} {game} ({label}) {'platiniert' if plat else 'auf 100 %'}: " + ", ".join(who)
                    + f" ({fmt(len(who))} von {plural(played, 'Spieler', 'Spielern')} aus der Community)")
        head = f"{icon} {game} {'platiniert' if plat else 'auf 100 %'} · "
        parts, nobody = [], []
        for label, rows in versions.items():            # schon in Anzeige-Reihenfolge
            who, played = tally(rows)
            if who:
                parts.append(f"{label}: " + ", ".join(who) + f" ({fmt(len(who))} von {fmt(played)})")
            else:
                parts.append(f"{label}: noch niemand ({fmt(played)} gespielt)")
                nobody.append(label)
        out = head + " · ".join(parts)
        if len(out) > CHAT_MAX and nobody:
            # Viele Listen (Stacks): die ohne Erfolg nur noch aufzählen
            parts = [p for p in parts if not p.endswith(" gespielt)")]
            rest = ", ".join(nobody) if len(nobody) <= 3 else plural(len(nobody), "weiteren Liste", "weiteren Listen")
            out = head + " · ".join(parts + ["noch niemand auf " + rest])
        if len(out) > CHAT_MAX:
            out = out[:CHAT_MAX - 1].rstrip(" ,·") + "…"
        return out

    async def _stack_regions(self, group: list[tuple[dict, dict]]) -> dict[str, str]:
        """Regionen der Listen in ``group`` (np_id -> „EU“ …). Fehlen welche für PS4/PS5-Listen,
        die sich eine Plattform mit einer anderen Liste teilen, sucht Tally sie (dauerhaft
        gespeichert). Die Antwort wartet darauf höchstens REGION_WAIT Sekunden, der Rest
        läuft im Hintergrund weiter und steht beim nächsten Mal bereit."""
        lists: dict[str, dict] = {}
        for link, t in group:
            e = lists.setdefault(t["np_id"], {"name": t["name"], "platform": t["platform"], "owners": []})
            if link["account_id"] not in e["owners"]:
                e["owners"].append(link["account_id"])
        per_label: dict[str, int] = {}
        for e in lists.values():
            key = version_label(e)
            per_label[key] = per_label.get(key, 0) + 1
        wanted = {np: e for np, e in lists.items()
                  if per_label[version_label(e)] > 1 and psnregion.ps4_or_ps5(e["platform"]) and self.regions.due(np)}
        if wanted:
            self._region_wanted.update(wanted)
            task = self._region_task
            if not task or task.done():
                task = self._region_task = asyncio.create_task(self._region_worker())
            try:
                await asyncio.wait_for(asyncio.shield(task), REGION_WAIT)
            except asyncio.TimeoutError:
                log.info("PSN-Regionen: Suche dauert länger, Antwort ohne Region (läuft im Hintergrund weiter).")
            except Exception as e:                      # nie einen Befehl daran scheitern lassen
                log.warning("PSN-Regionen: Suche fehlgeschlagen: %s", e)
        return {np: r for np in lists if (r := self.regions.region(np))}

    async def _region_worker(self) -> None:
        """Arbeitet die gewünschten Listen nacheinander ab, auch solche, die während einer
        laufenden Suche dazukommen."""
        while self._region_wanted:
            batch = dict(self._region_wanted)
            self._region_wanted.clear()
            await self.regions.resolve(batch)

    # --- Schwierigkeit aus Trophäen-Guides -------------------------------------
    async def _guide_game(self, arg: str, cmd: str) -> tuple[psnguides.GameGuides | None, str, list[dict]]:
        """(Guides, angefragter Name, passende Sony-Listen der Community) zum Spiel aus ``arg``,
        ohne Spiel das Stream-Spiel. Kostet keine PSN-Anfrage."""
        await self.guides.ensure()
        # „Demon's Souls PS3“ / „Demon's Souls Remake“ wählen bei gleichnamigen Spielen die Fassung.
        want, rest = split_word(arg, PLATFORM_ARGS)
        if want and not rest:                       # „!platinfo ps4“ meint kein Spiel namens PS4
            want, rest = None, arg
        names, query, hits, _ = await self._game_names(rest, cmd)
        found = hits
        if hits:    # alle Fassungen gleichen Namens aus der Community, wie bei !hatplat
            bases = {version_base(t["name"]) for t in hits}
            seen = {t["np_id"] for t in hits}
            hits = list(hits)
            for link in self.store.links.values():
                for t in self.archive.get(link["account_id"]).titles:
                    if t["np_id"] not in seen and version_base(t["name"]) in bases:
                        seen.add(t["np_id"])
                        hits.append(t)
        remake = bool(re.search(r"\bremake\b", rest, re.I)) and not any(
            re.search(r"\bremake\b", t["name"], re.I) for t in hits)
        if remake:
            want = "PS5"
        if want:
            hits = [t for t in hits if want in psn.platforms(t.get("platform"))]
        platforms = {p for t in hits for p in psn.platforms(t.get("platform"))} or ({want} if want else set())
        if not want:
            # Ohne Angabe gilt die Fassung, die mehr Leute aus der Community gespielt haben.
            n_new = sum("PS5" in psn.platforms(t.get("platform")) for t in hits)
            n_old = sum(bool(set(psn.platforms(t.get("platform"))) & {"PS3", "PSVITA"})
                        and "PS5" not in psn.platforms(t.get("platform")) for t in hits)
            if n_old > n_new:
                platforms = {"PS3"}
        gg = self.guides.find(self._guide_names(names, hits), platforms,
                              [t["defined"] for t in hits if t.get("defined")] or None)
        if not (gg and gg.era):     # nur ein Spiel dieses Namens: Seltenheit wie bisher
            hits = [t for t in found if want in psn.platforms(t.get("platform"))] if want else found
            hits = hits or found
        if gg and gg.era:
            # Seltenheit und Name nur von der gewählten Fassung, und die andere zum Nachfragen
            def plats(t: dict) -> set[str]:
                return set(psn.platforms(t.get("platform")))
            old_gen = [t for t in hits if plats(t) and plats(t) <= {"PS3", "PSVITA"}]
            if gg.era == "new":
                mine, others = [t for t in hits if "PS5" in plats(t)], old_gen
            else:
                mine = old_gen or [t for t in hits if "PS5" not in plats(t)]
                others = [t for t in hits if "PS5" in plats(t)]
            other = sorted({p for t in others for p in plats(t)})
            hits = mine
            tag = "PS5" if gg.era == "new" else "/".join(PLATFORM_NAME.get(p, p) for p in sorted(
                {p for t in mine for p in psn.platforms(t.get("platform"))})) or "Original"
            gg.name = f"{gg.name} ({tag})"
            if other and not want:
                gg.other = PLATFORM_NAME.get(other[0], other[0])
        return gg, query, hits

    async def _game_names(self, arg: str, cmd: str) -> tuple[list[str], str, list[dict], str | None]:
        """Namen, unter denen das Spiel aus ``arg`` (ohne: das Stream-Spiel) in englischen
        Sammlungen stehen kann: Sony-Listen der Community, IGDB-Namen, die Eingabe.
        Dazu (Namen, Eingabe, Sony-Listen der Community, Name laut IGDB)."""
        query = arg.strip()
        if not query:
            cur = self.current_game() or {}
            query = cur.get("name") or ""
            if not query:
                raise NotReady(f"Gerade läuft kein Spiel im Trophy-Tracker. So geht's: !{cmd} <Spiel>")
        pool = [t for link in self.store.links.values() for t in self.archive.get(link["account_id"]).titles]
        pool += list(self.streamer_titles() or [])
        hits, _ = await self._lookup(query, pool) if pool else ([], None)
        names = []
        for t in hits:
            # Deutsche Listennamen: „Die Sims 3“ heißt bei den Guides „The Sims 3“.
            names += [t["name"], re.sub(r"^(?:die|der|das)\s+", "The ", t["name"], flags=re.I)]
        try:
            meant = await self.igdb.meant(query)
        except Exception as e:                          # nie einen Befehl an IGDB scheitern lassen
            log.warning("IGDB-Abfrage fehlgeschlagen: %s", e)
            meant = None
        names += (meant or {}).get("names") or []
        names.append(query)
        return list(dict.fromkeys(n for n in names if n)), query, hits, (meant or {}).get("name")

    def _rates(self, hits: list[dict]) -> tuple[float | None, float | None]:
        """Aus den Archiven: Seltenheit der Platin und der seltensten Trophäe bei jemandem mit 100 %
        (= höchstens so viele haben alles). None, wenn es keiner aus der Community hat."""
        ids = {t["np_id"] for t in hits}
        plat = rare = None
        for link in self.store.links.values():
            arc = self.archive.get(link["account_id"])
            for t in arc.titles:
                if t["np_id"] not in ids:
                    continue
                rec = arc.games.get(t["np_id"]) or {}
                rows = [r for r in rec.get("t") or [] if r[3] is not None]
                p = next((r[3] for r in rows if r[1] == "platinum"), None)
                if p is not None:
                    plat = p if plat is None else max(plat, p)          # häufigste Fassung zählt
                if (t.get("progress") or 0) >= 100 and rows:
                    low = min(r[3] for r in rows)
                    rare = low if rare is None else max(rare, low)
        return plat, rare

    def _guide_names(self, names: list[str], hits: list[dict]) -> list[str]:
        """Namen für die (englischen) Guides: englische PSN-Namen der passenden Listen (aus der
        Trophäenliste, falls bekannt) zuerst, dann die übrigen Namen, dazu die Schreibweisen aus
        ``psnguides.name_variants`` („DIRT5™“ → „DIRT 5“, ohne „The Complete Edition“ …)."""
        en = [self.english_name(t["np_id"]) for t in hits if t.get("np_id")] if self.english_name else []
        return psnguides.name_variants([n for n in en if n] + names)

    def _guide_missing(self, query: str) -> str:
        if not self.guides.ready:
            if self.guides.failed_at:
                return "Die Guide-Daten sind gerade nicht erreichbar. Versuch es später nochmal."
            return "Die Guide-Daten werden gerade geladen. Versuch es gleich nochmal."
        return (f"Zu „{query[:60]}“ kenne ich keinen Trophäen-Guide mit Schwierigkeit. "
                "Die Guides sind englisch, mit dem englischen Spielnamen klappt es oft.")

    @staticmethod
    def _guide_part(guides: list, runs: bool = True) -> str:
        out = [psnguides.difficulty_text(guides), psnguides.hours_text(psnguides.hours(guides))]
        n = psnguides.runs(guides) if runs else 0
        if n:
            out.append(plural(n, "Durchgang", "Durchgänge"))
        return " · ".join(x for x in out if x)

    def _dlc_guide(self, gg: psnguides.GameGuides) -> str:
        """Antwort, wenn direkt nach einem DLC gefragt wurde (DLCs haben keine eigene Platin)."""
        out = (f"🧩 {gg.name} (DLC): Schwierigkeit {self._guide_part(gg.base)}"
               f" ({plural(len(gg.base), 'Guide', 'Guides')} via PSNP+)")
        return out if len(out) <= CHAT_MAX else out[:CHAT_MAX - 1] + "…"

    async def cmd_platinfo(self, arg: str, event: dict) -> str:
        try:
            gg, query, hits = await self._guide_game(arg, "platinfo")
        except NotReady as e:
            return str(e)
        if not gg:
            return self._guide_missing(query)
        if gg.dlc:
            return self._dlc_guide(gg)
        out = f"🏆 {gg.name} – Platin: Schwierigkeit {self._guide_part(gg.base)}"
        plat, _ = self._rates(hits)
        if plat is not None:
            out += f" · {pct(plat)} aller Spieler haben sie"
        out += f" ({plural(len(gg.base), 'Guide', 'Guides')} via PSNP+)"
        out += self._other_version(gg, query, "platinfo")
        if len(out) > CHAT_MAX:
            out = out[:CHAT_MAX - 1] + "…"
        return out

    @staticmethod
    def _other_version(gg: psnguides.GameGuides, query: str, cmd: str) -> str:
        """Hinweis auf die andere gleichnamige Fassung („· PS3-Fassung: !platinfo Demon's Souls PS3“)."""
        other = gg.other
        if not other or not query:
            return ""
        game = re.sub(r"\s*\bremake\b", "", query, flags=re.I).strip()
        return f" · {other}-Fassung: !{cmd} {game[:40]} {other}"

    async def cmd_info100(self, arg: str, event: dict) -> str:
        try:
            gg, query, hits = await self._guide_game(arg, "100%info")
        except NotReady as e:
            return str(e)
        if not gg:
            return self._guide_missing(query)
        if gg.dlc:
            return self._dlc_guide(gg)
        _, rare = self._rates(hits)
        tail = f" · höchstens {pct(rare)} haben alles" if rare is not None else ""
        tail += self._other_version(gg, query, "100%info")
        if not gg.dlcs:
            if any(t.get("has_groups") for t in hits):
                return (f"💯 {gg.name} – 100 %: Für die DLCs gibt es noch keinen Guide. "
                        f"Platin: {self._guide_part(gg.base)}{tail}")
            return f"💯 {gg.name} – 100 % ist hier die Platin (keine DLC-Guides): {self._guide_part(gg.base)}{tail}"
        total = psnguides.hours(gg.base) + sum(psnguides.hours(v) for v in gg.dlcs.values())
        hardest = max([psnguides.difficulty(gg.base)] + [psnguides.difficulty(v) for v in gg.dlcs.values()])
        head = f"💯 {gg.name} – 100 %: Schwierigkeit bis {psnguides._num(hardest)}/10"
        if total:
            head += f" · zusammen {psnguides.hours_text(total)}"
        parts = [f"Platin {self._guide_part(gg.base, runs=False)}"]
        harder = [k for k, v in gg.dlcs.items() if psnguides.difficulty(v) > psnguides.difficulty(gg.base)]
        for name, guides in gg.dlcs.items():
            parts.append(f"{name} {self._guide_part(guides, runs=False)}")
        note = (" · ⚠️ schwerer als die Platin: " + ", ".join(harder)) if harder else ""
        out = head + " · " + " · ".join(parts) + note + tail
        while len(out) > CHAT_MAX and len(parts) > 2:     # viele DLCs: hinten kürzen
            parts.pop()
            more = len(gg.dlcs) - (len(parts) - 1)
            out = (head + " · " + " · ".join(parts) + f" · +{plural(more, 'weitere DLC', 'weitere DLCs')}"
                   + note + tail)
        if len(out) > CHAT_MAX:
            out = out[:CHAT_MAX - 1] + "…"
        return out

    def _unobtainable_missing(self) -> str:
        if self.unobtainable.failed_at:
            return "Die Liste unerreichbarer Trophäen ist gerade nicht erreichbar. Versuch es später nochmal."
        return "Die Liste unerreichbarer Trophäen wird gerade geladen. Versuch es gleich nochmal."

    async def _english_titles(self, acc: str, titles: list[dict]) -> dict[str, str]:
        """NP-ID -> englischer Spielname (die PSNP+-Listen sind englisch). Kennt Tally nicht alle,
        holt es die Spieleliste einmal am Tag auf Englisch; ohne PSN bleibt es bei den bekannten."""
        known = {t["np_id"]: (self.english_name(t["np_id"]) if self.english_name else "") for t in titles}
        if all(known.values()):
            return known
        try:
            en = await self._cached(("titles_en", acc), TTL_DEFS, 2, lambda: self.psn.trophy_titles(acc, lang="en-US"))
        except psn.PSNError as e:                       # nur Zusatzinfo
            log.info("PSN-Community: englische Spielnamen gerade nicht abrufbar (%s).", e)
            return known
        return {**known, **{t["np_id"]: t["name"] for t in en if t.get("name")}}

    async def cmd_unobtainablegames(self, arg: str, event: dict) -> str:
        """Platins und 100 % im Profil, die man heute nicht mehr holen könnte (PSNP+)."""
        acc, name, _ = await self._resolve(arg, event)
        await self.unobtainable.ensure()
        if not self.unobtainable.ready:
            return self._unobtainable_missing()
        done = [t for t in await self.titles(acc) if t["earned"].get("platinum") or (t.get("progress") or 0) >= 100]
        if not done:
            return f"🚫 {name} hat noch keine Platin und kein Spiel auf 100 %."
        english = await self._english_titles(acc, done)

        def work() -> tuple[int, int, list[str], list[str]]:
            plats = full = 0
            both, only_full = [], []
            for t in done:
                names = [english.get(t["np_id"]), t["name"], re.sub(r"^(?:die|der|das)\s+", "The ", t["name"], flags=re.I)]
                entries = psnunobtainable.entries_for(self.unobtainable, [n for n in names if n], t.get("platform") or "",
                                                      self.regions.region(t["np_id"]))
                entries = [e for e in entries if e.trophies]
                # Ist nur ein DLC betroffen, wäre die Platin noch machbar, 100 % aber nicht mehr.
                plat = bool(t["earned"].get("platinum")) and any(e.whole or e.first for e in entries)
                hundred = (t.get("progress") or 0) >= 100 and bool(entries)
                plats += plat
                full += hundred
                label = f"{display_name(t['name'])} ({version_label(t)})"
                if plat:
                    both.append(label)
                elif hundred:
                    only_full.append(f"{label}, nur 100 %")
            return plats, full, both, only_full
        # Bei Tausenden Spielen dauert der Namensvergleich spürbar: nicht den Bot aufhalten
        plats, full, both, only_full = await asyncio.to_thread(work)
        if not both and not only_full:
            return f"✅ {name}: Alle Platins und Spiele auf 100 % sind laut PSNP+ auch heute noch erreichbar."
        return fit_names(f"🚫 {name} hat {plural(plats, 'Platin', 'Platins')} und {plural(full, 'Spiel', 'Spiele')} auf 100 %, "
                         "die heute nicht mehr erreichbar sind: ", both + only_full)

    async def cmd_unobtainable(self, arg: str, event: dict) -> str:
        """Nicht mehr erreichbare Trophäen und angekündigte Server-Abschaltungen (PSNP+)."""
        await asyncio.gather(self.unobtainable.ensure(), self.shutdowns.ensure())
        try:
            names, query, hits, meant = await self._game_names(arg, "unobtainable")
        except NotReady as e:
            return str(e)
        if not self.unobtainable.ready:
            return self._unobtainable_missing()
        entries = self.unobtainable.find(names)
        now = time.time()
        shut = self.shutdowns.find(names)
        soon = [x for x in shut if x.at > now]
        past = [x for x in shut if 0 < x.at <= now]
        name = (entries[0].title if entries else (soon or past)[0].title if soon or past
                else display_name(hits[0]["name"]) if hits else meant or query)
        warn = ""
        if soon:
            at = min(x.at for x in soon)
            plats = "/".join(dict.fromkeys(p for x in soon for p in x.platforms))
            day = datetime.fromtimestamp(at).strftime("%d.%m.%Y")
            warn = f"⚠️ Server-Abschaltung am {day} angekündigt" + (f" ({plats})" if plats else "")
        if not entries:
            if warn:
                return f"{warn}: {name} – danach sind Online-Trophäen nicht mehr erreichbar. Bisher ist alles erreichbar."
            if past:
                day = datetime.fromtimestamp(max(x.at for x in past)).strftime("%d.%m.%Y")
                return (f"⚠️ {name}: Die Server wurden am {day} abgeschaltet. Welche Trophäen dadurch nicht mehr "
                        "erreichbar sind, ist bei PSNP+ noch nicht eingetragen.")
            return f"✅ {name}: Bei PSNP+ sind keine unerreichbaren Trophäen gemeldet."

        # Trophäenzahl und Platin je Plattform aus den Listen der Community (kostet nichts)
        totals: dict[str, set[int]] = {}
        has_plat: dict[str, bool] = {}
        for t in hits:
            d = t.get("defined") or {}
            for p in psn.platforms(t.get("platform")):
                p = PLATFORM_NAME.get(p, p)
                totals.setdefault(p, set()).add(sum(int(d.get(k) or 0) for k in ("platinum", "gold", "silver", "bronze")))
                has_plat[p] = has_plat.get(p, False) or bool(d.get("platinum"))

        def part(e: psnunobtainable.Entry) -> str:
            if e.whole:
                return "komplett"
            plats = [p for p in e.platforms if p != "VR"] or ["PS4"]
            sums = set().union(*(totals.get(p, set()) for p in plats))
            n = len(e.trophies)
            txt = f"{n} von {next(iter(sums))} Trophäen" if len(sums) == 1 else plural(n, "Trophäe", "Trophäen")
            if e.first and any(has_plat.get(p, True) for p in plats):
                txt += ", keine Platin mehr"
            return txt

        groups: dict[tuple[str, str], list[str]] = {}
        for e in sorted(entries, key=lambda e: (version_order("/".join(e.platforms)), e.region)):
            groups.setdefault((part(e), psnunobtainable.reason(e.note)), []).append(e.label)
        reasons = {r for _, r in groups}
        same = len(reasons) == 1
        parts = [f"{', '.join(dict.fromkeys(labels))}: {txt}" + ("" if same or not r else f" ({r})")
                 for (txt, r), labels in groups.items()]
        out = f"🚫 {name} – nicht mehr erreichbar · " + " · ".join(parts)
        if same and next(iter(reasons)):
            out += f" – {next(iter(reasons))}"
        listed = {p for e in entries for p in e.platforms} | ({"PS4", "PS5"} if any("VR" in e.platforms for e in entries) else set())
        fine = [p for p in ("PS5", "PS4", "PS3", "Vita") if p in totals and p not in listed]
        if fine:                                    # GTA V: nur die PS3-Fassung ist betroffen
            out += f" · {'/'.join(fine)}: alles erreichbar"

        # Wer aus der Community die Platin noch rechtzeitig geholt hat
        lost = {p for e in entries if e.whole or e.first for p in e.platforms}
        ids = {t["np_id"] for t in hits
               if {PLATFORM_NAME.get(p, p) for p in psn.platforms(t.get("platform"))} & (lost | ({"PS4"} if "VR" in lost else set()))}
        got = sorted({link.get("twitch") or "?" for link in self.store.links.values()
                      for t in self.archive.get(link["account_id"]).titles
                      if t["np_id"] in ids and (t.get("earned") or {}).get("platinum")}, key=str.lower)
        if got:
            where = f" auf {'/'.join(p for p in ('PS5', 'PS4', 'PS3', 'Vita', 'VR') if p in lost)}" if fine else ""
            out += f" · Platin{where} noch geholt: {', '.join(got[:5])}" + (f" +{len(got) - 5}" if len(got) > 5 else "")
        if warn:
            out += f" · {warn}"
        if len(out) > CHAT_MAX:
            out = out[:CHAT_MAX - 1] + "…"
        return out

    async def cmd_dauer(self, arg: str, event: dict) -> str:
        """Echte Platin-Zeiten der Community: von der ersten Trophäe bis zur Platin,
        aus den Archiven der verknüpften Zuschauer (kostet keine PSN-Anfrage)."""
        pool: list[tuple[dict, dict]] = []          # (Verknüpfung, Spiel)
        for link in self.store.links.values():
            pool += [(link, t) for t in self.archive.get(link["account_id"]).titles]
        if not pool:
            return "Tally kennt die Spielelisten der Community noch nicht. Versuch es später nochmal."
        if arg.strip():
            hits, meant = await self._lookup(arg, [t for _, t in pool])
            if not hits:
                if meant:
                    return f"Niemand aus der Community hat {meant} gespielt."
                return f"Niemand aus der Community hat ein Spiel mit „{arg[:60]}“ gespielt."
            # Alle Fassungen und Listen des Spiels (GOTY, Regionen), je Zuschauer zählt die kürzeste
            bases = {version_base(t["name"]) for t in hits}
            game = hits[0]["name"]
            game = display_name(game)
            ids = {t["np_id"] for t in hits} | {t["np_id"] for _, t in pool if version_base(t["name"]) in bases}
        else:
            cur = self.current_game() or {}
            if not cur.get("np_id"):
                return "Gerade läuft kein Spiel im Trophy-Tracker. So geht's: !dauer <Spiel>"
            same = [t for _, t in pool if t["np_id"] == cur["np_id"]]
            game = cur.get("name") or (same[0]["name"] if same else "das Stream-Spiel")
            # Auch die andere Fassung (PS4/PS5) desselben Spiels mitzählen
            ids = {cur["np_id"]} | {t["np_id"] for _, t in pool
                                    if same and matching.normalize(t["name"]) == matching.normalize(same[0]["name"])}
        spans: dict[str, tuple[str, float]] = {}    # accountId -> (Name, Sekunden), kürzeste Fassung zählt
        waiting = played = 0
        seen: set[str] = set()
        for link, t in pool:
            if t["np_id"] not in ids:
                continue
            acc = link["account_id"]
            if acc not in seen:
                seen.add(acc)
                played += 1
            if not t["earned"].get("platinum"):
                continue
            p = next((p for p in self.archive.get(acc).plats() if p["np_id"] == t["np_id"]), None)
            if not p:
                waiting += 1                         # Platin bekannt, Zeitpunkte noch nicht geladen
                continue
            sec = p["at"] - p["first"]
            if sec >= 60 and (acc not in spans or sec < spans[acc][1]):
                spans[acc] = (link.get("twitch") or link["online_id"], sec)
        later = f" ({plural(waiting, 'weitere Platin wird', 'weitere Platins werden')} noch geladen)" if waiting else ""
        if not spans:
            if waiting:
                return f"⏱️ {game}: Die Platin-Zeiten der Community werden gerade noch geladen. Versuch es später nochmal."
            return (f"⏱️ {game} hat noch niemand aus der Community platiniert"
                    + (f" ({plural(played, 'Zuschauer spielt', 'Zuschauer spielen')} es)." if played else "."))
        rows = sorted(spans.values(), key=lambda r: r[1])
        if len(rows) == 1:
            who, sec = rows[0]
            return (f"⏱️ {game}: {who} hat die Platin in {duration_dat(sec)} geholt, gemessen ab der ersten Trophäe. "
                    f"Mehr Werte, sobald weitere aus der Community platinieren.{later}")
        secs = [r[1] for r in rows]
        mid = len(secs) // 2
        median = secs[mid] if len(secs) % 2 else (secs[mid - 1] + secs[mid]) / 2
        out = (f"⏱️ {game} bis zur Platin (Community, ab der ersten Trophäe): im Mittel {duration(median)} · "
               f"schnellste {rows[0][0]} mit {duration_dat(rows[0][1])} · längste {rows[-1][0]} mit {duration_dat(rows[-1][1])} · "
               f"{plural(len(rows), 'Platin', 'Platins')} ausgewertet")
        return out + (later or ".")

    async def cmd_plats(self, arg: str, event: dict) -> str:
        period, who = split_word(arg, PERIODS)
        acc, name, _ = await self._resolve(who, event)
        since = period_start(period or "year")
        arc = await self._arc(acc, name, lambda t: bool(t["earned"].get("platinum"))
                              and (to_ts(t.get("last_updated") or "") or 0) >= since, "Platins")
        plats = arc.plats()
        if not period:
            n = {p: sum(1 for x in plats if x["at"] >= period_start(p)) for p in PERIOD_LABEL}
            return (f"🏆 Platins von {name}: heute {fmt(n['day'])} · diese Woche {fmt(n['week'])} · "
                    f"diesen Monat {fmt(n['month'])} · dieses Jahr {fmt(n['year'])}")
        got = [p for p in plats if p["at"] >= since]
        label = PERIOD_LABEL[period]
        if not got:
            return f"🏆 {name} hat {label} noch keine Platin geholt."
        return fit_names(f"🏆 {name} hat {label} {plural(len(got), 'Platin', 'Platins')} geholt: ",
                         [p["name"] for p in reversed(got)])

    async def cmd_recap(self, arg: str, event: dict) -> str:
        """Platin-Rückblick eines Jahres. Passt die Liste nicht in den Chat,
        zeigt er Höhepunkte und die neuesten Spiele."""
        words = arg.split()
        this_year = datetime.now().year
        year = next((int(w) for w in words if re.fullmatch(r"20\d\d", w)), this_year)
        who = " ".join(w for w in words if not re.fullmatch(r"20\d\d", w))
        acc, name, _ = await self._resolve(who, event)
        since, until = datetime(year, 1, 1).timestamp(), datetime(year + 1, 1, 1).timestamp()
        arc = await self._arc(acc, name, lambda t: bool(t["earned"].get("platinum"))
                              and (to_ts(t.get("last_updated") or "") or 0) >= since, "Platins")
        got = [p for p in arc.plats() if since <= p["at"] < until]
        if not got:
            return f"🏆 {name} hat {year} {'noch ' if year == this_year else ''}keine Platin geholt."
        out = f"🏆 Rückblick {year} von {name}: {plural(len(got), 'Platin', 'Platins')}"
        if len(got) >= 3:
            months = [local_day(p["at"]).month for p in got]
            best = max(sorted(set(months)), key=months.count)
            out += f" · stärkster Monat: {MONTHS[best - 1]} ({months.count(best)})"
            rated = [p for p in got if p["rate"] is not None]
            if rated:
                rare = min(rated, key=lambda p: p["rate"])
                out += f" · seltenste: {rare['name'][:60]} ({pct(rare['rate'])})"
            timed = [p for p in got if p["at"] - p["first"] >= 60]
            if timed:
                fast = min(timed, key=lambda p: p["at"] - p["first"])
                out += f" · schnellste: {fast['name'][:60]} ({duration(fast['at'] - fast['first'])})"
        names = [p["name"] for p in reversed(got)]
        full = f"{out} · Spiele: {' · '.join(names)}"
        if len(full) <= CHAT_MAX:
            return full
        return fit_names(f"{out} · Zuletzt: ", names)

    async def cmd_trophaeenzeit(self, arg: str, event: dict) -> str:
        period, who = split_word(arg, PERIODS)
        acc, name, _ = await self._resolve(who, event)
        since = period_start(period or "year")
        arc = await self._arc(acc, name, lambda t: (to_ts(t.get("last_updated") or "") or 0) >= since)
        rows = [(ts, typ) for ts, typ, _, _ in arc.trophies() if ts >= since]
        if not period:
            n = {p: sum(1 for ts, _ in rows if ts >= period_start(p)) for p in PERIOD_LABEL}
            return (f"🏅 Trophäen von {name}: heute {fmt(n['day'])} · diese Woche {fmt(n['week'])} · "
                    f"diesen Monat {fmt(n['month'])} · dieses Jahr {fmt(n['year'])}")
        label = PERIOD_LABEL[period]
        if not rows:
            return f"🏅 {name} hat {label} noch keine Trophäe geholt."
        return f"🏅 {name} hat {label} {plural(len(rows), 'Trophäe', 'Trophäen')} geholt: " \
               + type_counts([typ for _, typ in rows])

    async def cmd_platnummer(self, arg: str, event: dict) -> str:
        nums = [w for w in arg.split() if w.strip(".#").isdigit()]
        if not nums:
            return "So geht's: !platnummer 100 (welches Spiel deine 100. Platin war)."
        nr = int(nums[0].strip(".#"))
        who = " ".join(w for w in arg.split() if w != nums[0])
        acc, name, _ = await self._resolve(who, event)
        arc = await self._arc(acc, name, lambda t: bool(t["earned"].get("platinum")), "Platins")
        plats = arc.plats()
        if nr < 1 or nr > len(plats):
            return f"🏆 {name} hat erst {plural(len(plats), 'Platin', 'Platins')}." if nr > len(plats) \
                else "Die Zählung beginnt bei 1. 😉"
        p = plats[nr - 1]
        return f"🏆 Platin Nr. {fmt(nr)} von {name}: {p['name']} am {de_day(p['at'])}."

    def _missing(self, acc: str, t: dict) -> int | None:
        """Trophäen, die zur Platin fehlen (nur Hauptspiel, ohne die Platin selbst)."""
        if not t.get("has_groups"):
            return sum(t["defined"][k] - t["earned"][k] for k in ("gold", "silver", "bronze"))
        rec = self.archive.get(acc).games.get(t["np_id"]) if self.store.by_account(acc) else None
        if rec and "base" in rec and self.archive.get(acc).fresh(t):
            return rec["base"][0] - rec["base"][1]
        base = self._bases.get((acc, t["np_id"], t.get("last_updated") or ""))
        return base[0] - base[1] if base else None

    async def _load_bases(self, acc: str, titles: list[dict]) -> None:
        """``!fastfertig``: Fehlen nur wenige Hauptspiel-Stände, holt der Befehl sie selbst
        (das Archiv lädt sie sonst erst, wenn alle Trophäen-Zeitpunkte da sind)."""
        todo = [t for t in titles if self._missing(acc, t) is None]
        if not todo or len(todo) > ON_DEMAND:
            return
        arc = self.archive.get(acc) if self.store.by_account(acc) else None
        for t in todo:
            self._need(1)
            base = await psnarchive.fetch_base(self.psn, acc, t)
            if arc and arc.base_missing(t):
                arc.put_base(t, base)
            elif base:
                self._bases[(acc, t["np_id"], t.get("last_updated") or "")] = base

    async def cmd_fastfertig(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        titles = await self.titles(acc)
        open_ = [t for t in titles if plat_capable(t) and started(t) and not t["earned"].get("platinum")]
        await self._load_bases(acc, open_)
        rows, unknown = [], 0
        for t in open_:
            m = self._missing(acc, t)
            if m is None:
                unknown += 1
            elif m > 0:
                rows.append((m, -t["progress"], t["name"]))
        if not rows:
            return f"🎯 {name} hat gerade kein angefangenes Spiel ohne Platin." if not unknown else \
                f"⏳ Tally lädt die Spiele mit DLC von {name} noch. Versuch es später nochmal."
        rows.sort()
        out = f"🎯 Fast fertig bei {name}: " + " · ".join(f"{g} (noch {m})" for m, _, g in rows[:5])
        if unknown:
            out += f" · {plural(unknown, 'Spiel', 'Spiele')} mit DLC lädt Tally noch"
        return out

    async def cmd_backlog(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        titles = await self.titles(acc)
        open_ = [t for t in titles if plat_capable(t) and started(t) and not t["earned"].get("platinum")]
        if not open_:
            return f"📚 {name} hat keinen Backlog: Jedes begonnene Platin-Spiel ist platiniert! 💪"
        best = max(open_, key=lambda t: t["progress"])
        return (f"📚 Backlog von {name}: {plural(len(open_), 'begonnenes Spiel', 'begonnene Spiele')} mit Platin, "
                f"aber noch ohne Platin. Am weitesten: {best['name']} ({best['progress']} %)")

    async def cmd_gemeinsam(self, arg: str, event: dict) -> str:
        names = arg.split()
        if not names:
            return "So geht's: !gemeinsam @Zuschauer"
        a_arg, b_arg = ("", names[0]) if len(names) == 1 else (names[0], names[1])
        a_acc, a_name, _ = await self._resolve(a_arg, event)
        b_acc, b_name, _ = await self._resolve(b_arg, event)
        if a_acc == b_acc:
            return "Mit sich selbst hat man natürlich alles gemeinsam. 😉"
        a, b = await self.titles(a_acc), await self.titles(b_acc)

        def games(titles: list[dict]) -> dict[str, tuple[str, bool]]:
            out: dict[str, tuple[str, bool]] = {}
            for t in titles:
                if started(t):
                    key = matching.normalize(t["name"])
                    out[key] = (t["name"], out.get(key, ("", False))[1] or bool(t["earned"].get("platinum")))
            return out
        ga, gb = games(a), games(b)
        both = [k for k in ga if k in gb]
        plat = [ga[k][0] for k in both if ga[k][1] and gb[k][1]]
        out = f"🤝 {a_name} & {b_name}: {plural(len(both), 'Spiel', 'Spiele')} gemeinsam gespielt"
        if not both:
            return out + "."
        out += f", {fmt(len(plat))} davon beide platiniert"
        return out + (": " + " · ".join(plat[:8]) + (" …" if len(plat) > 8 else "") if plat else ".")

    async def _plat_span(self, arg: str, event: dict, longest: bool) -> str:
        acc, name, _ = await self._resolve(arg, event)
        arc = await self._arc(acc, name, lambda t: bool(t["earned"].get("platinum")), "Platins")
        spans = [p for p in arc.plats() if p["at"] - p["first"] >= 60]
        if not spans:
            return f"🏆 {name} hat noch keine Platin mit messbarer Spielzeit."
        p = (max if longest else min)(spans, key=lambda p: p["at"] - p["first"])
        icon, word = ("⏳", "Längste") if longest else ("⚡", "Schnellste")
        when = f"{de_day(p['first'])} → {de_day(p['at'])}" if longest else f"am {de_day(p['at'])}"
        return f"{icon} {word} Platin von {name}: {p['name']} in {duration_dat(p['at'] - p['first'])} ({when}), " \
               "gemessen ab der ersten Trophäe."

    async def cmd_laengsteplat(self, arg: str, event: dict) -> str:
        return await self._plat_span(arg, event, True)

    async def cmd_schnellsteplat(self, arg: str, event: dict) -> str:
        return await self._plat_span(arg, event, False)

    async def cmd_plattform(self, arg: str, event: dict) -> str:
        plat, who = split_word(arg, PLATFORM_ARGS)
        acc, name, _ = await self._resolve(who, event)
        titles = await self.titles(acc)
        by: dict[str, list[dict]] = {}
        for t in titles:
            for p in psn.platforms(t["platform"]) or ["?"]:
                by.setdefault(p, []).append(t)
        if not plat:
            order = [p for p in ("PS5", "PS4", "PS3", "PSVITA") if p in by]
            if not order:
                return f"🎮 {name} hat noch keine Spiele mit Trophäen."
            return f"🎮 {name} nach Plattform: " + " · ".join(
                f"{psn.platform_label(p)} {plural(len(by[p]), 'Spiel', 'Spiele')}, "
                f"🏆 {fmt(sum(t['earned']['platinum'] for t in by[p]))}" for p in order) \
                + " · Details: !plattform PS5"
        games = by.get(plat, [])
        label = psn.platform_label(plat)
        if not games:
            return f"🎮 {name} hat auf {label} noch keine Spiele mit Trophäen."
        earned = {k: sum(t["earned"][k] for t in games) for k in psn.TYPES}
        avg = sum(t["progress"] for t in games) / len(games)
        done = sum(1 for t in games if t["progress"] >= 100)
        return (f"🎮 {name} auf {label}: {plural(len(games), 'Spiel', 'Spiele')} · {fmt(total(earned))} Trophäen "
                f"(🏆 {fmt(earned['platinum'])} 🥇 {fmt(earned['gold'])} 🥈 {fmt(earned['silver'])} "
                f"🥉 {fmt(earned['bronze'])}) · Ø-Completion {pct(avg)} · {fmt(done)}× 100 %")

    async def cmd_rekordtag(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        arc = await self._arc(acc, name)
        days: dict[date, list[str]] = {}
        for ts, typ, _, _ in arc.trophies():
            days.setdefault(local_day(ts), []).append(typ)
        if not days:
            return f"📅 {name} hat noch keine Trophäen mit Datum."
        day, types = max(days.items(), key=lambda kv: (len(kv[1]), -kv[0].toordinal()))
        return (f"📅 Rekordtag von {name}: {day.strftime('%d.%m.%Y')} mit "
                f"{plural(len(types), 'Trophäe', 'Trophäen')} ({type_counts(types)})")

    async def cmd_platrekord(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        arc = await self._arc(acc, name, lambda t: bool(t["earned"].get("platinum")), "Platins")
        days: dict[date, list[str]] = {}
        for p in arc.plats():
            days.setdefault(local_day(p["at"]), []).append(p["name"])
        if not days:
            return f"🏆 {name} hat noch keine Platin."
        day, games = max(days.items(), key=lambda kv: (len(kv[1]), -kv[0].toordinal()))
        if len(games) == 1:
            return f"🏆 {name} hat noch nie mehr als eine Platin an einem Tag geholt."
        return (f"🏆 Platin-Rekord von {name}: {fmt(len(games))} Platins am {day.strftime('%d.%m.%Y')} "
                f"({' · '.join(games)})")

    async def cmd_streak(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        arc = await self._arc(acc, name)
        days = sorted({local_day(ts) for ts, _, _, _ in arc.trophies()})
        if not days:
            return f"🔥 {name} hat noch keine Trophäen mit Datum."
        best, best_end, run_ = 1, days[0], 1
        for prev, cur in zip(days, days[1:]):
            run_ = run_ + 1 if (cur - prev).days == 1 else 1
            if run_ > best:
                best, best_end = run_, cur
        current, today = 0, date.today()
        if (today - days[-1]).days <= 1:
            current = 1
            for prev, cur in zip(reversed(days[:-1]), reversed(days)):
                if (cur - prev).days != 1:
                    break
                current += 1
        start = best_end - timedelta(days=best - 1)
        span = start.strftime("%d.%m.%Y") if best == 1 else \
            f"{start.strftime('%d.%m.')}–{best_end.strftime('%d.%m.%Y')}"
        return (f"🔥 {name}: aktuelle Serie {plural(current, 'Tag', 'Tage')} · längste Serie "
                f"{plural(best, 'Tag', 'Tage')} ({span})")

    async def cmd_platquote(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        titles = [t for t in await self.titles(acc) if plat_capable(t) and started(t)]
        if not titles:
            return f"📈 {name} hat noch kein Platin-Spiel begonnen."
        done = sum(1 for t in titles if t["earned"].get("platinum"))
        return (f"📈 Platin-Quote von {name}: {fmt(done)} von {plural(len(titles), 'begonnenen Platin-Spiel', 'begonnenen Platin-Spielen')}"
                f" = {pct(done / len(titles) * 100)}")

    async def cmd_nostalgie(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        arc = await self._arc(acc, name, lambda t: bool(t["earned"].get("platinum")), "Platins")
        today = date.today()
        hits = [p for p in arc.plats() if (d := local_day(p["at"])).month == today.month
                and d.day == today.day and d.year < today.year]
        if not hits:
            return f"🕰️ An einem {today.strftime('%d.%m.')} hat {name} noch nie eine Platin geholt."
        parts = [f"{p['name']} ({local_day(p['at']).year}, vor "
                 f"{plural(today.year - local_day(p['at']).year, 'Jahr', 'Jahren')})" for p in reversed(hits)]
        return f"🕰️ An einem {today.strftime('%d.%m.')} holte {name} Platin in: " + " · ".join(parts)

    async def cmd_community(self, arg: str, event: dict) -> str:
        rows = [l for l in self.store.links.values() if l.get("stats")]
        if not rows:
            return "Noch hat niemand sein PSN-Konto verknüpft. Mach den Anfang: !psn link DeinPSNName"
        plats = sum(l["stats"]["platinum"] for l in rows)
        trophies = sum(l["stats"]["total"] for l in rows)
        level = sum(l["stats"]["level"] for l in rows) / len(rows)
        top = self.leaderboard()[0]
        return (f"🌐 PSN-Community: {plural(len(self.store.links), 'Zuschauer', 'Zuschauer')} · 🏆 {fmt(plats)} Platins · "
                f"{fmt(trophies)} Trophäen · Ø-Level {fmt(round(level))} · meiste Platins: "
                f"{top.get('twitch') or top['online_id']} ({fmt(top['stats']['platinum'])})")

    async def cmd_erstetrophaee(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        arc = await self._arc(acc, name)
        first = min(arc.trophies(), default=None)
        if not first:
            return f"🏅 {name} hat noch keine Trophäen mit Datum."
        ts, typ, np_id, tid = first
        t = arc.title(np_id) or {"name": "?", "service": "trophy"}
        trophy = ""
        try:
            d = (await self._defs(np_id, t["service"])).get(tid)
            trophy = f"„{d['name']}“ in " if d and d.get("name") else ""
        except psn.PSNError:
            pass
        return f"{TYPE_ICON.get(typ, '🏅')} Erste Trophäe von {name}: {trophy}{t['name']} am {de_day(ts)}."

    async def cmd_platdatum(self, arg: str, event: dict) -> str:
        who, game = self._split_who(arg)
        if not game:
            return "So geht's: !platdatum <Spiel>"
        acc, name, _ = await self._resolve(who, event)
        hits, meant = await self._lookup(game, await self.titles(acc))
        if not hits:
            if meant:
                return f"{name} hat {meant} nicht in der Trophäenliste."
            return f"{name} hat kein Spiel mit „{game[:60]}“ in der Trophäenliste."
        t = next((h for h in hits if h["earned"].get("platinum")), None)
        if not t:
            return f"🏆 {name} hat {hits[0]['name']} noch nicht platiniert ({max(h['progress'] for h in hits)} %)."
        if self.store.by_account(acc):
            arc = await self._arc(acc, name, lambda x: x["np_id"] == t["np_id"], "Platins")
            p = next((p for p in arc.plats() if p["np_id"] == t["np_id"]), None)
            at, rate = (p["at"], p["rate"]) if p else (None, None)
        else:
            got = await self._cached(("earned", acc, t["np_id"]), TTL_RECENT, 1,
                                     lambda: self.psn.earned(acc, t["np_id"], t["service"]))
            at, rate = to_ts(got.get(0, {}).get("earned_at") or ""), got.get(0, {}).get("rate")
        if not at:
            return f"🏆 {name} hat {t['name']} platiniert, PSN kennt aber kein Datum dazu."
        extra = f" ({pct(rate)} haben sie)" if rate is not None else ""
        return f"🏆 {name} hat {t['name']} am {de_day(at)} platiniert{extra}."

    async def cmd_psnrang(self, arg: str, event: dict) -> str:
        acc, name, uid = await self._resolve(arg, event)
        if not self.store.by_account(acc):
            raise NotLinked(f"{name} ist nicht verknüpft und steht deshalb in keiner Rangliste.")
        await self.summary(acc, uid)
        rows = [l for l in self.store.links.values() if l.get("stats")]
        me = next(l for l in rows if l["account_id"] == acc)

        def place(key) -> int:
            return 1 + sum(1 for l in rows if key(l) > key(me))
        return (f"🏅 {name} in der Community ({plural(len(rows), 'Zuschauer', 'Zuschauer')}): "
                f"Platins Platz {place(lambda l: l['stats']['platinum'])} · "
                f"Trophäen Platz {place(lambda l: l['stats']['total'])} · "
                f"Level Platz {place(lambda l: l['stats']['level'])}")

    async def cmd_seltenheit(self, arg: str, event: dict) -> str:
        game = arg.strip()
        holder, title = "", None
        if not game:
            title = self.current_game()
            if not title or not title.get("np_id"):
                return "Gerade läuft kein Spiel im Trophy-Tracker. So geht's: !seltenheit <Spiel>"
            holder = await self.streamer_account() if self.streamer_account else ""
        else:
            pools: list[tuple[str, list[dict]]] = []
            own = self.store.get(str(event.get("chatter_user_id") or ""))
            if own:
                pools.append((own["account_id"], await self.titles(own["account_id"])))
            if self.streamer_account and self.streamer_titles():
                pools.append(("streamer", self.streamer_titles()))
            pools += [(l["account_id"], self.archive.get(l["account_id"]).titles) for l in self.store.links.values()]
            meant = None
            for acc, titles in pools:
                hits, meant = await self._lookup(game, titles)
                if hits:
                    holder, title = acc, max(hits, key=lambda t: total(t["defined"]))
                    break
            if not title:
                if meant:
                    return f"{meant} kennt Tally aus keiner Trophäenliste der Community."
                return f"Das Spiel „{game[:60]}“ kennt Tally aus keiner Trophäenliste der Community."
            if holder == "streamer":
                holder = await self.streamer_account()
        if not holder:
            return "Dafür ist Tally gerade nicht bei PSN angemeldet."
        np_id, service = title["np_id"], title.get("service") or psn.service_for(title.get("platform"))
        info = await self._cached(("rarity", np_id), TTL_RARITY, 2,
                                  lambda: self._rarity(holder, np_id, service))
        if not info["rates"]:
            return f"💎 Für {title['name']} liefert PSN keine Seltenheiten."
        rates = info["rates"]
        avg = sum(r for _, r, _ in rates) / len(rates)
        base = [r for _, r, g in rates if g == "default"]
        out = f"💎 {title['name']}: Ø-Seltenheit {pct(avg)} ({rate_tier(avg)}) über {plural(len(rates), 'Trophäe', 'Trophäen')}"
        if len(base) < len(rates) and base:
            out += f" · Hauptspiel {pct(sum(base) / len(base))}"
        plat = next((r for n, r, _ in rates if n == "__plat__"), None)
        if plat is not None:
            out += f" · Platin {pct(plat)}"
        rarest = min(rates, key=lambda x: x[1])
        if rarest[0] != "__plat__":
            out += f" · seltenste: „{rarest[0]}“ {pct(rarest[1])}"
        return out

    async def _rarity(self, holder: str, np_id: str, service: str) -> dict:
        """Seltenheit jeder Trophäe (Anteil aller PSN-Spieler des Spiels) mit Name und Gruppe."""
        got = await self.psn.earned(holder, np_id, service)
        defs = {}
        try:
            defs = await self._defs(np_id, service)
        except psn.PSNError:
            pass
        rates = []
        for tid, g in sorted(got.items()):
            if g.get("rate") is None:
                continue
            d = defs.get(tid) or {}
            label = "__plat__" if (d.get("type") or g.get("type")) == "platinum" else (d.get("name") or f"Nr. {tid}")
            rates.append((label, g["rate"], d.get("group") or "default"))
        return {"rates": rates}

    # --- Live: neue Platins und Meilensteine --------------------------------------
    async def _absorb(self, uid: str, s: dict) -> None:
        """Neuen Trophäen-Stand übernehmen und Fortschritte seit dem letzten melden."""
        link = self.store.get(uid)
        if not link:
            return
        new = {"platinum": s["earned"]["platinum"], "total": total(s["earned"]), "level": s["level"],
               "earned": s["earned"], "progress": s["progress"]}
        old = link.get("stats")
        link["stats"], link["checked_at"] = new, time.time()
        self.store.save()
        if not old or not self._may_announce():
            return
        c = self.conf
        who = link.get("twitch") or link["online_id"]
        msgs: list[str] = []
        gained = new["platinum"] - old["platinum"]
        if gained > 0 and (c.get("live_platinum") or c["overlay"].get("enabled")):
            plats: list[dict] = []
            try:
                titles = await self.titles(link["account_id"], fresh=True)
                plats = await self._latest_plats(link["account_id"], gained, titles)
            except psn.PSNError:
                pass
            game = " und ".join(p["title"]["name"] for p in plats)
            nr = new["platinum"]
            marks = crossed(old["platinum"], nr, PLAT_STEPS, PLAT_EVERY) if c.get("live_milestones") else []
            self.plat_alerts.push(
                user=who, number=nr, milestone=bool(marks),
                games=[{"name": p["title"]["name"], "icon": p["title"].get("icon"), "rate": p["rate"]} for p in plats])
            if c.get("live_platinum"):
                extra = f" Das ist Platin Nr. {fmt(nr)}{' – Meilenstein! 🎉' if marks else '!'}"
                msgs.append(f"🏆 @{who} hat gerade Platin{' in ' + game if game else ''} geholt!{extra} GG!")
        if c.get("live_milestones"):
            for m in crossed(old["total"], new["total"], TROPHY_STEPS, TROPHY_EVERY)[-1:]:
                msgs.append(f"🎉 @{who} hat die {fmt(m)}. Trophäe geholt!")
            for m in crossed(old["level"], new["level"], LEVEL_STEPS, LEVEL_EVERY)[-1:]:
                msgs.append(f"⭐ @{who} hat Trophäen-Level {fmt(m)} erreicht!")
        for msg in msgs:
            self.events.insert(0, {"ts": time.time(), "text": msg})
            del self.events[20:]
            log.info("PSN-Community: %s", msg)
            if self.say:
                await self.say(msg)

    def _may_announce(self) -> bool:
        return self.enabled and self.bot_running() and bool(self.stream_live())

    def active_uids(self) -> list[str]:
        window = float(self.conf.get("active_minutes") or 30) * 60
        now = time.monotonic()
        return [u for u, t in self._seen.items() if now - t <= window and self.store.get(u)]

    async def live_round(self) -> int:
        """Eine Runde: aktive verknüpfte Zuschauer prüfen. Gibt die Zahl der Abfragen zurück."""
        c = self.conf
        uids = sorted(self.active_uids(), key=lambda u: self.store.get(u).get("checked_at") or 0)
        uids = uids[:max(1, int(c.get("max_users") or 25))]
        done = 0
        for uid in uids:
            if not self.psn.spare(3, self.reserve):    # Platz für eine evtl. nötige Spieleliste lassen
                break
            link = self.store.get(uid)
            if not link:
                continue
            try:
                s = await self.summary(link["account_id"], uid, fresh=True)
                log.debug("PSN-Community Live: %s geprüft - %d Platins, %d Trophäen, Level %d.",
                          self._label(link["account_id"]), s["earned"]["platinum"], total(s["earned"]), s["level"])
            except psn.PSNRateLimit:
                break
            except psn.PSNError as e:
                log.debug("PSN-Community: %s nicht abfragbar: %s", link.get("online_id"), e)
            done += 1
        self.last_round = time.time()
        self.last_round_info = f"{done} von {len(uids)} aktiven Zuschauern geprüft"
        log.debug("PSN-Community Live-Runde: %s.", self.last_round_info)
        return done

    def _live_wanted(self) -> bool:
        c = self.conf
        return self._may_announce() and bool(
            c.get("live_platinum") or c.get("live_milestones") or c["overlay"].get("enabled"))

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(LOOP_TICK)
            try:
                interval = max(5, int(self.conf.get("live_interval") or 10)) * 60
                if self._live_wanted() and time.time() - self.last_round >= interval:
                    await self.live_round()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.error("PSN-Community: Live-Runde fehlgeschlagen: %s", e)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._loop())
        if self._link_task is None or self._link_task.done():
            self._link_task = asyncio.get_running_loop().create_task(self._link_loop())
        self.archive.start()

    async def stop(self) -> None:
        for name in ("_task", "_link_task", "_region_task"):
            task = getattr(self, name)
            if task:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
                setattr(self, name, None)
        await self.archive.stop()
        await self.guides.stop()
        await self.unobtainable.stop()
        await self.shutdowns.stop()

    # --- Dashboard -----------------------------------------------------------
    def snapshot(self) -> dict:
        active = set(self.active_uids())
        etas = self.archive.queue_etas()
        links = [{"uid": uid, "twitch": l.get("twitch") or "", "online_id": l.get("online_id") or "",
                  "linked_at": l.get("linked_at") or 0, "checked_at": l.get("checked_at") or 0,
                  "stats": l.get("stats"), "active": uid in active,
                  "archive": {**self.archive.get(l["account_id"]).progress(),
                              "eta": etas.get(l["account_id"])}}
                 for uid, l in self.store.links.items()]
        links.sort(key=lambda l: (not l["active"], -(l["stats"] or {}).get("platinum", 0), l["twitch"].lower()))
        interval = max(5, int(self.conf.get("live_interval") or 10)) * 60
        return {
            "settings": self.conf,
            "psn_linked": self.psn.linked,
            "links": links,
            "active": len(active),
            "events": self.events,
            "budget": {**self.psn.budget(), "reserve": self.reserve},
            "account": self.account_state(),
            "accounts": self.accounts_overview(),
            "link_queue": [{"twitch": p["event"].get("chatter_user_name") or "", "psn": valid_psn(p["raw"]) or p["raw"],
                            "since": p["ts"]} for p in self.pending_links.values()],
            "archive": self.archive.status(),
            "catalog": [{"group": g, "commands": [
                {"name": c, "usage": HELP[c][0], "text": HELP[c][1],
                 "cost": "archive" if c in ARCHIVE_CMDS else "free" if c in FREE_CMDS else "psn"} for c in cmds]}
                for g, cmds in GROUPS],
            "live": {"wanted": self._live_wanted(), "stream_live": bool(self.stream_live()),
                     "bot_running": bool(self.bot_running()), "last_round": self.last_round,
                     "info": self.last_round_info,
                     "next_round": (self.last_round + interval) if self.last_round else 0},
            "version": self.store.version,
        }

    def update_settings(self, payload: dict) -> dict:
        c = self.conf
        for k in ("enabled", "live_platinum", "live_milestones"):
            if k in payload:
                c[k] = bool(payload[k])
        limits = {"cooldown": (0, 600), "live_interval": (5, 120), "active_minutes": (5, 240), "max_users": (1, 60)}
        for k, (lo, hi) in limits.items():
            if k in payload:
                try:
                    c[k] = max(lo, min(hi, int(payload[k])))
                except (TypeError, ValueError):
                    pass
        if isinstance(payload.get("overlay"), dict):
            platalerts.update(c["overlay"], payload["overlay"])
        for name, on in (payload.get("commands") or {}).items():
            if name in COMMANDS:
                c["commands"][name] = bool(on)
        return c
