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
import json
import os
import re
import time
from datetime import datetime
from typing import Awaitable, Callable

from . import config as cfg_mod
from . import matching, psn
from .logging_setup import get_logger

log = get_logger("votebot.community")

COMMANDS = ("psn", "stats", "plat", "letzteplats", "fortschritt", "letzte", "meilenstein", "vergleich", "psntop")
ALIASES = {
    "!psn": "psn", "!stats": "stats", "!psnstats": "stats", "!profil": "stats",
    "!plat": "plat", "!platin": "plat", "!platins": "plat",
    "!letzteplats": "letzteplats", "!letzteplatins": "letzteplats",
    "!fortschritt": "fortschritt", "!completion": "fortschritt",
    "!letzte": "letzte", "!letztetrophäen": "letzte", "!letztetrophaeen": "letzte",
    "!meilenstein": "meilenstein", "!meilensteine": "meilenstein",
    "!vergleich": "vergleich", "!vs": "vergleich",
    "!psntop": "psntop",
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
}
DEFAULTS = {
    "enabled": False,
    "commands": {c: True for c in COMMANDS},
    "cooldown": 20,            # Sekunden, bis derselbe Zuschauer denselben PSN-Befehl wieder nutzen kann
    "live_platinum": True,     # neue Platins aktiver Zuschauer im Chat melden
    "live_milestones": True,   # Meilensteine (Platins, Trophäen, Level) melden
    "live_interval": 10,       # Minuten zwischen zwei Runden
    "active_minutes": 30,      # so lange nach der letzten Chat-Nachricht gilt jemand als aktiv
    "max_users": 25,           # höchstens so viele Zuschauer je Runde
}
RESERVE = 60                   # Anfragen, die immer für den Trophy-Tracker übrig bleiben
TTL_SUMMARY = 5 * 60
TTL_TITLES = 10 * 60
TTL_RECENT = 5 * 60
MAX_MSG = 480
LOOP_TICK = 30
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
    def __init__(self, cfg: dict, client: psn.PSNClient, store: LinkStore | None = None) -> None:
        self.cfg = cfg
        self.psn = client
        self.store = store or LinkStore()
        self.say: Callable[[str], Awaitable[None]] | None = None   # Nachricht in den Chat
        self.stream_live: Callable[[], bool] = lambda: False
        self.bot_running: Callable[[], bool] = lambda: False
        self.current_game: Callable[[], dict | None] = lambda: None  # Spiel des Streamers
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
            key, now = (uid, name), time.monotonic()
            if now - self._last_cmd.get(key, -1e9) < float(self.conf.get("cooldown") or 0):
                log.info("PSN-Befehl %s von %s übersprungen (Pause je Zuschauer).", cmd, event.get("chatter_user_name"))
                return None
            self._last_cmd[key] = now
        try:
            return (await getattr(self, f"cmd_{name}")(arg.strip(), event))[:MAX_MSG]
        except NotLinked as e:
            return str(e)
        except psn.PSNPrivateError:
            return "Die Trophäen dieses Profils sind nicht öffentlich (PlayStation: Datenschutz → Trophäen → „Jeder“)."
        except psn.PSNNotFound as e:
            return str(e)
        except psn.PSNRateLimit:
            return "PSN macht gerade eine kurze Pause. Versuch es in ein paar Minuten nochmal."
        except psn.PSNError as e:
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
        return acc, name, uid

    # --- Zwischenspeicher ----------------------------------------------------
    def _need(self, n: int) -> None:
        if not self.psn.spare(n, RESERVE):
            raise psn.PSNRateLimit("Community-Anteil der Sicherheitsgrenze erreicht.", 60)

    async def _cached(self, key: tuple, ttl: float, cost: int, fetch, fresh: bool = False):
        hit = self._cache.get(key)
        if hit and not fresh and time.monotonic() - hit[0] < ttl:
            return hit[1]
        if key in self._inflight:                 # gleiche Abfrage läuft schon
            return await asyncio.shield(self._inflight[key])
        self._need(cost)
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
        return await self._cached(("titles", acc), TTL_TITLES, 2,
                                  lambda: self.psn.trophy_titles(acc), fresh)

    # --- Befehle -------------------------------------------------------------
    async def cmd_psn(self, arg: str, event: dict) -> str:
        sub, _, rest = arg.partition(" ")
        if sub.lower() in ("link", "verknüpfen", "verknuepfen"):
            return await self._link(rest.strip(), event)
        if sub.lower() in ("unlink", "trennen", "lösen", "loesen"):
            link = self.store.unlink(str(event.get("chatter_user_id") or ""))
            return (f"Dein PSN-Konto {link['online_id']} ist nicht mehr verknüpft." if link
                    else "Du hast kein PSN-Konto verknüpft.")
        acc, name, uid = await self._resolve(arg, event)
        s = await self.summary(acc, uid)
        e = s["earned"]
        return (f"🎮 {name} · Level {fmt(s['level'])} · {fmt(total(e))} Trophäen · "
                f"🏆 {fmt(e['platinum'])} Platins · mehr mit !stats")

    async def _link(self, raw: str, event: dict) -> str:
        name = valid_psn(raw)
        if not name:
            return "So geht's: !psn link DeinPSNName (3–16 Zeichen, so wie auf der PlayStation)."
        uid = str(event.get("chatter_user_id") or "")
        if not uid:
            return "Das hat nicht geklappt."
        self._need(2)
        prof = await self.psn.profile(name)
        other = self.store.by_account(prof["account_id"])
        if other and other[0] != uid:
            return f"Das PSN-Konto {prof['online_id']} ist schon mit {other[1].get('twitch') or 'einem anderen Zuschauer'} verknüpft."
        try:
            s = await self.psn.trophy_summary(prof["account_id"])
        except psn.PSNPrivateError:
            return (f"Die Trophäen von {prof['online_id']} sind nicht öffentlich. Stell sie auf der PlayStation "
                    "unter Datenschutz → Trophäen auf „Jeder“ und versuch es nochmal.")
        stamp = time.monotonic()
        self._cache[("summary", prof["account_id"])] = (stamp, s)
        self._absorbed[prof["account_id"]] = stamp
        self.store.link(uid, event.get("chatter_user_name") or "", (event.get("chatter_user_login") or "").lower(),
                        prof["account_id"], prof["online_id"])
        await self._absorb(uid, s)
        log.info("PSN-Community: %s ist jetzt mit %s verknüpft.", event.get("chatter_user_name"), prof["online_id"])
        return f"✅ Verknüpft mit {prof['online_id']}! Ab jetzt reicht z. B. !stats, !plat oder !fortschritt."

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

    async def cmd_plat(self, arg: str, event: dict) -> str:
        acc, name, uid = await self._resolve(arg, event)
        s = await self.summary(acc, uid)
        n = s["earned"]["platinum"]
        if not n:
            return f"🏆 {name} hat noch keine Platin. Das wird schon!"
        plats = self._plats(await self.titles(acc))
        if not plats:
            return f"🏆 {name} hat {fmt(n)} Platin{'s' if n != 1 else ''}."
        last = plats[0]
        when = ""
        try:
            got = await self._cached(("earned", acc, last["np_id"]), TTL_RECENT, 1,
                                     lambda: self.psn.earned(acc, last["np_id"], last["service"]))
            # Die Platin ist in jeder Trophäenliste die Trophäe Nr. 0.
            if got.get(0, {}).get("earned_at"):
                when = f" am {de_date(got[0]['earned_at'])}"
                rate = got[0].get("rate")
                when += f" ({pct(rate)} haben sie)" if rate is not None else ""
        except psn.PSNError:
            pass
        return f"🏆 {name} hat {fmt(n)} Platin{'s' if n != 1 else ''}. Zuletzt: {last['name']}{when}."

    async def cmd_letzteplats(self, arg: str, event: dict) -> str:
        acc, name, _ = await self._resolve(arg, event)
        plats = self._plats(await self.titles(acc))[:5]
        if not plats:
            return f"🏆 {name} hat noch keine Platin."
        return f"🏆 Letzte Platins von {name}: " + " · ".join(t["name"] for t in plats)

    async def cmd_fortschritt(self, arg: str, event: dict) -> str:
        # Erstes Wort @Zuschauer? Dann dessen Fortschritt, der Rest ist das Spiel.
        who, game = "", arg
        if arg.startswith("@"):
            who, _, game = arg.partition(" ")
        acc, name, _ = await self._resolve(who, event)
        titles = await self.titles(acc)
        game = game.strip()
        if game:
            hit = matching.best_match(game, [t["name"] for t in titles], 70)
            if not hit:
                return f"{name} hat kein Spiel mit „{game[:60]}“ in der Trophäenliste."
            title = next(t for t in titles if t["name"] == hit[0])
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
        if gained > 0 and c.get("live_platinum"):
            games = []
            try:
                games = [t["name"] for t in self._plats(await self.titles(link["account_id"], fresh=True))[:gained]]
            except psn.PSNError:
                pass
            game = " und ".join(games) if games else ""
            nr = new["platinum"]
            marks = crossed(old["platinum"], nr, PLAT_STEPS, PLAT_EVERY) if c.get("live_milestones") else []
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
            if not self.psn.spare(3, RESERVE):    # Platz für eine evtl. nötige Spieleliste lassen
                break
            link = self.store.get(uid)
            if not link:
                continue
            try:
                await self.summary(link["account_id"], uid, fresh=True)
            except psn.PSNRateLimit:
                break
            except psn.PSNError as e:
                log.debug("PSN-Community: %s nicht abfragbar: %s", link.get("online_id"), e)
            done += 1
        self.last_round = time.time()
        self.last_round_info = f"{done} von {len(uids)} aktiven Zuschauern geprüft"
        return done

    def _live_wanted(self) -> bool:
        c = self.conf
        return self._may_announce() and bool(c.get("live_platinum") or c.get("live_milestones"))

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

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    # --- Dashboard -----------------------------------------------------------
    def snapshot(self) -> dict:
        active = set(self.active_uids())
        links = [{"uid": uid, "twitch": l.get("twitch") or "", "online_id": l.get("online_id") or "",
                  "linked_at": l.get("linked_at") or 0, "checked_at": l.get("checked_at") or 0,
                  "stats": l.get("stats"), "active": uid in active}
                 for uid, l in self.store.links.items()]
        links.sort(key=lambda l: (not l["active"], -(l["stats"] or {}).get("platinum", 0), l["twitch"].lower()))
        interval = max(5, int(self.conf.get("live_interval") or 10)) * 60
        return {
            "settings": self.conf,
            "psn_linked": self.psn.linked,
            "links": links,
            "active": len(active),
            "events": self.events,
            "budget": {**self.psn.budget(), "reserve": RESERVE},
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
        for name, on in (payload.get("commands") or {}).items():
            if name in COMMANDS:
                c["commands"][name] = bool(on)
        return c
