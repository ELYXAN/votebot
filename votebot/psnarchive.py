"""Trophäen-Archiv der PSN-Community: wann hat ein Zuschauer welche Trophäe geholt?

PSN liefert die Zeitpunkte einzelner Trophäen nur je Spiel (eine Anfrage pro
Spiel). Für Befehle wie ``!ersteplat``, ``!streak`` oder ``!rekordtag`` legt
Tally deshalb für jeden verknüpften Zuschauer ein Archiv an
(``psn_archive/<accountId>.json`` im Datenordner):

- Einmalig wird jedes Spiel mit mindestens einer Trophäe geladen, Platin-Spiele
  zuerst (dann gehen die Platin-Befehle schon, bevor alles da ist).
- Spiele mit DLC und ohne Platin brauchen für ``!fastfertig`` noch den Stand des
  Hauptspiels (eine zweite Anfrage). Den holt Tally erst, wenn alle Zeitpunkte da sind.
- Danach lädt Tally nur Spiele neu, deren „zuletzt aktualisiert“ sich in der
  Spieleliste geändert hat (die Spieleliste kostet eine Anfrage für bis zu 800 Spiele).

Das läuft im Hintergrund: während des Streams höchstens ``ARCHIVE_MAX``
Anfragen je 15 Minuten, offline ``ARCHIVE_MAX_OFFLINE`` - und immer nur, wenn
danach noch die Reserve für Trophy-Tracker und Chat-Befehle frei bleibt. Hat die
Community ein eigenes PSN-Konto, fragt der Tracker dort nichts ab: Dann darf das Archiv
``OWN_MAX`` nutzen, live wie offline.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from collections import deque
from datetime import datetime
from typing import Callable, Iterator

from . import config as cfg_mod
from . import psn
from .logging_setup import get_logger

log = get_logger("votebot.psnarchive")

ARCHIVE_MAX = 250              # Anfragen je psn.BUDGET_WINDOW nur fürs Archiv, während des Streams
ARCHIVE_MAX_OFFLINE = 600      # ... außerhalb des Streams (der Tracker fragt dann nichts ab)
KEEP_FREE = 40                 # zusätzlich zur Tracker-Reserve frei für Chat-Befehle
SYNC_MAX = 800                 # höchstens je Konto, etwas unter dem, was Sony nachweislich zulässt (psn.BUDGET_RATE)
OWN_MAX = SYNC_MAX - KEEP_FREE   # eigenes Community-Konto: alles außer dem Platz für Chat-Befehle
TITLES_EVERY = 6 * 3600        # Spieleliste neu laden (Zuschauer nicht im Chat)
TITLES_EVERY_ACTIVE = 30 * 60  # ... wenn er gerade im Chat schreibt oder Befehle nutzt
RETRY_PRIVATE = 6 * 3600
SAVE_EVERY = 30                # Sekunden zwischen zwei Speichervorgängen beim Aufbau
TICK = 5                       # längste Pause zwischen zwei Schritten
MIN_TICK = 0.2                 # kürzester Abstand (viele Zusatzkonten)
# Zusätzliche PSN-Konten nur fürs Archiv (Einstellung „Konten fürs Archiv“): Jedes hat
# seine eigene Sicherheitsgrenze bei Sony. Sie fragen nichts anderes ab, deshalb dürfen
# sie bis SYNC_MAX gehen.
EXTRA_MAX = SYNC_MAX                # Anfragen je psn.BUDGET_WINDOW und Zusatzkonto
# Offline pausiert der Trophy-Tracker: Hat die Community ihr eigenes Konto, lädt das Konto
# des Trackers dann beim Archiv mit (Platz für Klicks im Dashboard bleibt frei).
TRACKER_OFFLINE_MAX = SYNC_MAX - 50
TRACKER_OFFLINE_FREE = 50
EXTRA_PAUSE = 15 * 60          # nach Fehler (abgelaufene Anmeldung, Bremse von PSN) so lange auslassen
VERSION = 1


def archive_dir() -> str:
    return os.path.join(cfg_mod.DATA_DIR, "psn_archive")


def to_ts(iso: str) -> int | None:
    """PSN-Zeitpunkt (UTC, ISO) -> Unix-Sekunden."""
    if not iso:
        return None
    try:
        return int(datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def plat_capable(t: dict) -> bool:
    return bool(t["defined"].get("platinum"))


def started(t: dict) -> bool:
    return any(t["earned"].get(k) for k in psn.TYPES)


def needs_base(t: dict) -> bool:
    """Für ``!fastfertig``: Bei Spielen mit DLC zählt nur das Hauptspiel zur Platin."""
    return bool(t.get("has_groups")) and plat_capable(t) and not t["earned"].get("platinum")


async def fetch_base(client: psn.PSNClient, acc: str, t: dict) -> list[int] | None:
    """Stand des Hauptspiels (ohne DLC): [Trophäen ohne Platin, davon verdient]."""
    groups = await client.earned_groups(acc, t["np_id"], t["service"])
    base = groups.get("default")
    if not base:
        return None
    return [sum(base["defined"][k] for k in ("gold", "silver", "bronze")),
            sum(base["earned"][k] for k in ("gold", "silver", "bronze"))]


async def fetch_game(client: psn.PSNClient, acc: str, t: dict, with_base: bool = False) -> dict:
    """Eintrag eines Spiels fürs Archiv: alle verdienten Trophäen mit Zeitpunkt
    (mit ``with_base`` auch gleich den Stand des Hauptspiels, falls nötig)."""
    got = await client.earned(acc, t["np_id"], t["service"])
    rows = []
    for tid, g in sorted(got.items()):
        if not g.get("earned"):
            continue
        typ = g.get("type") or ("platinum" if tid == 0 and plat_capable(t) else "")
        rows.append([tid, typ, to_ts(g.get("earned_at") or ""), g.get("rate")])
    rec: dict = {"updated": t.get("last_updated") or "", "t": rows}
    if with_base and needs_base(t):
        base = await fetch_base(client, acc, t)
        if base:
            rec["base"] = base
    return rec


class Archive:
    """Archiv eines PSN-Kontos."""

    def __init__(self, account_id: str, path: str) -> None:
        self.account_id = account_id
        self.path = path
        self.titles: list[dict] = []
        self.titles_at = 0.0
        self.games: dict[str, dict] = {}
        self.error = ""
        self.error_at = 0.0
        self.dirty = False
        self.saved_at = 0.0
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.error("PSN-Archiv %s nicht lesbar, wird neu aufgebaut: %s", self.account_id, e)
            return
        if data.get("version") != VERSION:
            return
        self.titles = list(data.get("titles") or [])
        self.titles_at = float(data.get("titles_at") or 0)
        self.games = dict(data.get("games") or {})

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": VERSION, "account_id": self.account_id, "titles": self.titles,
                       "titles_at": self.titles_at, "games": self.games}, f, ensure_ascii=False,
                      separators=(",", ":"))
        os.replace(tmp, self.path)
        self.dirty = False
        self.saved_at = time.monotonic()

    def save_soon(self) -> None:
        self.dirty = True
        if time.monotonic() - self.saved_at >= SAVE_EVERY or not self.pending():
            self.save()

    # --- Stand ---------------------------------------------------------------
    def set_titles(self, titles: list[dict]) -> None:
        self.titles = titles
        self.titles_at = time.time()
        self.error = ""
        keep = {t["np_id"] for t in titles}
        for np_id in [k for k in self.games if k not in keep]:
            del self.games[np_id]          # Spiel ausgeblendet/gelöscht
        self.save_soon()

    def put(self, t: dict, rec: dict) -> None:
        self.games[t["np_id"]] = rec
        self.save_soon()

    def fresh(self, t: dict) -> bool:
        """Zeitpunkte des Spiels sind auf dem Stand der Spieleliste."""
        rec = self.games.get(t["np_id"])
        return bool(rec) and rec.get("updated") == (t.get("last_updated") or "")

    def base_missing(self, t: dict) -> bool:
        """Spiel ist geladen, aber der Stand des Hauptspiels (für ``!fastfertig``) fehlt noch."""
        return needs_base(t) and self.fresh(t) and "base" not in self.games[t["np_id"]]

    def put_base(self, t: dict, base: list[int] | None) -> None:
        # Ohne Gruppe „default“ (sollte es nicht geben) zählt das ganze Spiel als Hauptspiel.
        self.games[t["np_id"]]["base"] = base or [sum(t["defined"][k] for k in ("gold", "silver", "bronze")),
                                                  sum(t["earned"][k] for k in ("gold", "silver", "bronze"))]
        self.save_soon()

    def pending(self, only: Callable[[dict], bool] | None = None) -> list[dict]:
        """Spiele, die (neu) geladen werden müssen: Platin-Spiele zuerst, sonst die neuesten."""
        out = [t for t in self.titles if started(t) and not self.fresh(t) and (only is None or only(t))]
        out.sort(key=lambda t: t.get("last_updated") or "", reverse=True)
        out.sort(key=lambda t: not t["earned"].get("platinum"))      # stabil: Platins zuerst
        return out

    def pending_base(self) -> list[dict]:
        """Spiele, bei denen nur noch der Stand des Hauptspiels fehlt (je eine Anfrage)."""
        return [t for t in self.titles if self.base_missing(t)]

    def cost_left(self) -> int:
        """Anfragen, bis das Archiv komplett ist (Spiele + Hauptspiel-Stände danach)."""
        pend = self.pending()
        return len(pend) + sum(1 for t in pend if needs_base(t)) + len(self.pending_base())

    def progress(self) -> dict:
        need = [t for t in self.titles if started(t)]
        plats = [t for t in need if t["earned"].get("platinum")]
        return {"games": len(need), "done": sum(1 for t in need if self.fresh(t)),
                "plats": len(plats), "plats_done": sum(1 for t in plats if self.fresh(t)),
                "titles_at": self.titles_at, "error": self.error}

    @property
    def has_titles(self) -> bool:
        return bool(self.titles_at)

    # --- Auswertungen ----------------------------------------------------------
    def title(self, np_id: str) -> dict | None:
        return next((t for t in self.titles if t["np_id"] == np_id), None)

    def plats(self) -> list[dict]:
        """Alle archivierten Platins, älteste zuerst: Spiel, Zeitpunkt, erste Trophäe im Spiel."""
        out = []
        for t in self.titles:
            rec = self.games.get(t["np_id"])
            if not rec or not t["earned"].get("platinum"):
                continue
            plat = next((r for r in rec["t"] if r[1] == "platinum" and r[2]), None)
            if not plat:
                continue
            times = [r[2] for r in rec["t"] if r[2]]
            out.append({"np_id": t["np_id"], "name": t["name"], "platform": t["platform"], "at": plat[2],
                        "first": min(times), "rate": plat[3]})
        out.sort(key=lambda p: p["at"])
        return out

    def trophies(self) -> Iterator[tuple[int, str, str, int]]:
        """(Zeitpunkt, Typ, np_id, Trophäen-ID) aller archivierten Trophäen mit Datum."""
        for np_id, rec in self.games.items():
            for tid, typ, ts, _ in rec["t"]:
                if ts:
                    yield ts, typ, np_id, tid


class ArchiveManager:
    """Hält die Archive aller verknüpften Zuschauer aktuell (im Hintergrund)."""

    def __init__(self, client, folder: str | None = None, reserve=0) -> None:
        # client/reserve dürfen Funktionen sein: Die Community wechselt aufs eigene
        # Community-Konto, sobald eins verbunden ist (dort braucht es keine Tracker-Reserve).
        self._client = client if callable(client) and not isinstance(client, psn.PSNClient) else (lambda: client)
        self._reserve = reserve
        self.folder = folder or archive_dir()
        self.hold: Callable[[], bool] = lambda: False      # Vorrang für anderes (z. B. wartende Verknüpfungen)
        self.extras: Callable[[], list] = lambda: []        # zusätzliche PSN-Konten nur fürs Archiv
        self.idle_tracker: Callable[[], object] = lambda: None   # Tracker-Konto, solange es offline frei ist
        self._idle_helps = False
        self._xsent: dict[str, deque] = {}                  # je Zusatzkonto: Zeitpunkte der Anfragen
        self._xbad: dict[str, float] = {}                   # je Zusatzkonto: bis wann auslassen (monotonic)
        self.xerror: dict[str, str] = {}                    # je Zusatzkonto: letzter Fehler fürs Dashboard
        self.accounts: Callable[[], list[str]] = lambda: []
        self.active: Callable[[], set[str]] = lambda: set()
        self.wanted: Callable[[], bool] = lambda: False
        self.live: Callable[[], bool] = lambda: False      # Stream läuft -> langsamer
        self.own: Callable[[], bool] = lambda: False       # eigenes Community-Konto (ohne Tracker) -> OWN_MAX
        self.label: Callable[[str], str] = lambda acc: acc  # Name fürs Log
        self._waiting = ""                                  # Grund der aktuellen Pause (fürs Log)
        self._open: dict[str, Archive] = {}
        self._sent: deque[float] = deque()
        self._asked: dict[str, float] = {}           # accountId -> letzter Befehl (monotonic)
        self._task: asyncio.Task | None = None
        self.last_info = ""

    @property
    def psn(self) -> psn.PSNClient:
        return self._client()

    @property
    def reserve(self) -> int:
        """Reserve des Trophy-Trackers auf dem benutzten Konto."""
        return self._reserve() if callable(self._reserve) else self._reserve

    def get(self, acc: str) -> Archive:
        if acc not in self._open:
            self._open[acc] = Archive(acc, os.path.join(self.folder, f"{_safe(acc)}.json"))
        return self._open[acc]

    def drop(self, acc: str) -> None:
        arc = self._open.pop(acc, None)
        path = arc.path if arc else os.path.join(self.folder, f"{_safe(acc)}.json")
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("PSN-Archiv %s konnte nicht gelöscht werden: %s", acc, e)

    def asked(self, acc: str) -> None:
        """Ein Befehl hat nach diesem Archiv gefragt: kommt beim Aufbau zuerst dran."""
        self._asked[acc] = time.monotonic()

    def used(self) -> int:
        now = time.monotonic()
        while self._sent and now - self._sent[0] > psn.BUDGET_WINDOW:
            self._sent.popleft()
        return len(self._sent)

    def limit(self) -> int:
        top = OWN_MAX if self.own() else ARCHIVE_MAX if self.live() else ARCHIVE_MAX_OFFLINE
        return max(0, min(top, self.psn.limit - self.reserve - KEEP_FREE))   # weniger, wenn Sony das Konto bremst

    def may_spend(self, n: int) -> bool:
        if self.used() + n > self.limit():
            self._wait(f"Archiv-Grenze erreicht ({self.used()}/{self.limit()} Anfragen in 15 Min., "
                       f"{'live' if self.live() else 'offline'})")
            return False
        if not self.psn.spare(n, self.reserve + KEEP_FREE):
            b = self.psn.budget()
            self._wait("PSN-Schutzpause" if b["paused_for"] else
                       f"Reserve für Tracker und Chat-Befehle ({b['used']}/{b['max']} PSN-Anfragen in 15 Min.)")
            return False
        if self._waiting:
            log.debug("PSN-Archiv: geht weiter.")
            self._waiting = ""
        return True

    def _wait(self, why: str) -> None:
        if self._waiting != why:
            self._waiting = why
            log.debug("PSN-Archiv pausiert: %s. Weiter, sobald wieder Platz ist.", why)

    def eta_minutes(self, requests: int) -> int:
        """Grobe Dauer in Minuten für ``requests`` Anfragen beim aktuellen Tempo."""
        return max(5, -(-requests * 3 // max(1, self.capacity())) * 5)     # auf 5 Minuten aufgerundet

    def eta(self, requests: int) -> str:
        """Grobe Dauer für ``requests`` Anfragen beim aktuellen Tempo."""
        minutes = self.eta_minutes(requests)
        if minutes < 90:
            return f"etwa {minutes} Minuten"
        hours = round(minutes / 60)
        return f"etwa {hours} Stunde{'n' if hours != 1 else ''}"

    def _spent(self, n: int) -> None:
        now = time.monotonic()
        self._sent.extend([now] * n)

    # --- Zusatzkonten ----------------------------------------------------------
    def linked_extras(self) -> list:
        return [c for c in self.extras() if c.linked]

    def extra_used(self, c) -> int:
        q = self._xsent.setdefault(c.key, deque())
        now = time.monotonic()
        while q and now - q[0] > psn.BUDGET_WINDOW:
            q.popleft()
        return len(q)

    def helpers(self) -> list[tuple]:
        """Konten, die neben dem Community-Konto mitladen: (Konto, Grenze, frei zu lassen)."""
        out = [(c, min(EXTRA_MAX, c.limit), 0) for c in self.linked_extras()]
        idle = self.idle_tracker()
        helps = idle is not None and idle is not self.psn and bool(getattr(idle, "linked", False))
        if helps:
            out.append((idle, min(TRACKER_OFFLINE_MAX, idle.limit - TRACKER_OFFLINE_FREE), TRACKER_OFFLINE_FREE))
        if helps != self._idle_helps:
            self._idle_helps = helps
            log.info("PSN-Archiv: Stream ist offline, das Konto des Trophy-Trackers lädt mit." if helps else
                     "PSN-Archiv: Das Konto des Trophy-Trackers lädt nicht mehr mit (Stream läuft).")
        return out

    def _pick(self, n: int):
        """Konto für die nächsten ``n`` Anfragen: das Hilfskonto (Zusatzkonto oder offline das
        Tracker-Konto) mit dem meisten Platz, sonst das Community-Konto, sonst None."""
        now = time.monotonic()
        free = [(c, top) for c, top, keep in self.helpers()
                if self._xbad.get(c.key, 0) <= now and self.extra_used(c) + n <= top and c.spare(n, keep)]
        if not free:
            return self.psn if self.may_spend(n) else None
        # Gleichmäßig verteilen: das Konto, das gemessen an seiner Grenze am wenigsten genutzt hat.
        # Das Community-Konto nur, wenn es ein eigenes ist: Ein mit dem Tracker geteiltes Konto
        # bleibt möglichst frei.
        best, top = min(free, key=lambda ct: self.extra_used(ct[0]) / ct[1])
        if self.own() and self.used() / max(1, self.limit()) < self.extra_used(best) / top \
                and self.may_spend(n):
            return self.psn
        return best

    def _charge(self, client, n: int) -> None:
        if client is self.psn:
            self._spent(n)
        else:
            self._xsent.setdefault(client.key, deque()).extend([time.monotonic()] * n)

    def _extra_failed(self, client, e: Exception) -> None:
        pause = max(EXTRA_PAUSE, getattr(e, "retry_after", 0) or 0)
        self._xbad[client.key] = time.monotonic() + pause
        self.xerror[client.key] = str(e)
        log.warning("PSN-Archiv: Konto %s lädt %d Min. nicht mit (%s).",
                    client.conf.get("login_online_id") or client.key, pause // 60, e)

    def capacity(self) -> int:
        """Anfragen je 15 Minuten, die das Archiv gerade insgesamt nutzen darf."""
        return self.limit() + sum(top for _, top, _ in self.helpers())

    def tick(self) -> float:
        """Abstand zwischen dem Beginn zweier Schritte: so kurz, dass die erlaubten Anfragen
        je 15 Minuten auch wirklich genutzt werden (gleichmäßig verteilt, etwas Luft)."""
        return max(MIN_TICK, min(TICK, psn.BUDGET_WINDOW / max(1, self.capacity()) * 0.9))

    def _order(self) -> list[str]:
        active = self.active()
        return sorted(self.accounts(), key=lambda a: (-self._asked.get(a, 0), a not in active, a))

    def queue_etas(self) -> dict[str, int]:
        """Minuten, bis die Trophäen-Zeitpunkte jedes Zuschauers da sind. Das Archiv arbeitet
        die Zuschauer der Reihe nach ab: Wer weiter hinten steht, wartet auf die davor."""
        out, ahead = {}, 0
        for acc in self._order():
            arc = self.get(acc)
            if not arc.has_titles or arc.error:
                continue
            left = len(arc.pending())
            if left:
                ahead += left
                out[acc] = self.eta_minutes(ahead)
        return out

    def _titles_due(self, arc: Archive, acc: str) -> bool:
        if arc.error and time.time() - arc.error_at < RETRY_PRIVATE:
            return False
        hot = acc in self.active() or time.monotonic() - self._asked.get(acc, -1e9) < 3600
        return time.time() - arc.titles_at >= (TITLES_EVERY_ACTIVE if hot else TITLES_EVERY)

    async def step(self) -> bool:
        """Ein Arbeitsschritt (eine Spieleliste oder ein Spiel). True, wenn etwas geladen wurde."""
        if self.hold():
            self._wait("Verknüpfungen in der Warteschlange haben Vorrang")
            return False
        for acc in self._order():
            arc = self.get(acc)
            if self._titles_due(arc, acc):
                client = self._pick(2)
                if client is None:
                    return False
                first = not arc.has_titles
                try:
                    self._charge(client, 1)
                    arc.set_titles(await client.trophy_titles(acc))
                except psn.PSNPrivateError:
                    arc.error, arc.error_at = "privat", time.time()
                    log.info("PSN-Archiv %s: Trophäen nicht öffentlich, neuer Versuch in %d Std.",
                             self.label(acc), RETRY_PRIVATE // 3600)
                    return True
                except psn.PSNNotFound:
                    arc.error, arc.error_at = "nicht gefunden", time.time()
                    log.info("PSN-Archiv %s: Konto nicht gefunden.", self.label(acc))
                    return True
                except (psn.PSNAuthError, psn.PSNRateLimit) as e:
                    if client is self.psn:
                        raise
                    self._extra_failed(client, e)
                    return False
                self._log_titles(acc, arc, first)
                return True
            pend = arc.pending()
            if pend:
                t = pend[0]
                client = self._pick(1)
                if client is None:
                    return False
                self._charge(client, 1)
                before = arc.progress()
                try:
                    rec = await fetch_game(client, acc, t)
                except (psn.PSNAuthError, psn.PSNRateLimit) as e:
                    if client is self.psn:
                        raise
                    self._extra_failed(client, e)
                    return False
                arc.put(t, rec)
                self._log_game(acc, arc, t, rec, before)
                return True
        # Erst wenn alle Zeitpunkte aller Zuschauer da sind: Hauptspiel-Stände für !fastfertig.
        for acc in self._order():
            arc = self.get(acc)
            todo = arc.pending_base()
            if not todo:
                continue
            t = todo[0]
            client = self._pick(1)
            if client is None:
                return False
            self._charge(client, 1)
            try:
                base = await fetch_base(client, acc, t)
            except (psn.PSNAuthError, psn.PSNRateLimit) as e:
                if client is self.psn:
                    raise
                self._extra_failed(client, e)
                return False
            arc.put_base(t, base)
            log.debug("PSN-Archiv %s: Hauptspiel-Stand von %s geladen (noch %d).", self.label(acc), t["name"],
                      len(todo) - 1)
            return True
        return False

    # --- Log -------------------------------------------------------------------
    def _log_titles(self, acc: str, arc: Archive, first: bool) -> None:
        p, left = arc.progress(), arc.pending()
        name = self.label(acc)
        if first and left:
            log.info("PSN-Archiv %s: Aufbau startet - %d Spiele mit Trophäen, davon %d mit Platin. Dauert %s.",
                     name, p["games"], p["plats"], self.eta(arc.cost_left()))
        elif left:
            log.debug("PSN-Archiv %s: Spieleliste aktualisiert, %d Spiele neu zu laden.", name, len(left))
        else:
            log.debug("PSN-Archiv %s: Spieleliste aktualisiert, nichts Neues.", name)

    def _log_game(self, acc: str, arc: Archive, t: dict, rec: dict, before: dict) -> None:
        p, name = arc.progress(), self.label(acc)
        self.last_info = f"{p['done']} von {p['games']} Spielen ({name})"
        log.debug("PSN-Archiv %s: %s geladen (%d Trophäen) · %d/%d Spiele · Platins %d/%d",
                  name, t["name"], len(rec["t"]), p["done"], p["games"], p["plats_done"], p["plats"])
        if not p["games"]:
            return
        if p["done"] >= p["games"] > before["done"]:
            log.info("PSN-Archiv %s vollständig (%d Spiele).", name, p["games"])
        elif p["plats"] and p["plats_done"] >= p["plats"] > before["plats_done"]:
            log.info("PSN-Archiv %s: alle %d Platin-Spiele geladen, Platin-Befehle sind bereit. "
                     "Noch %d Spiele, %s.", name, p["plats"], p["games"] - p["done"],
                     self.eta(arc.cost_left()))
        elif p["done"] * 4 // p["games"] > before["done"] * 4 // p["games"]:
            log.info("PSN-Archiv %s: %d %% (%d von %d Spielen), noch %s.", name, p["done"] * 100 // p["games"],
                     p["done"], p["games"], self.eta(arc.cost_left()))

    async def _loop(self) -> None:
        began = time.monotonic()
        while True:
            # Antwortzeit von PSN zählt zum Abstand: sonst schafft der Takt bei vielen
            # Zusatzkonten weniger, als erlaubt ist.
            await asyncio.sleep(max(0.05, began + self.tick() - time.monotonic()))
            began = time.monotonic()
            if not self.wanted():
                continue
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except psn.PSNRateLimit:
                pass                         # Schutzpause: psn.spare() hält uns an
            except psn.PSNError as e:
                log.debug("PSN-Archiv: %s", e)
                await asyncio.sleep(60)
            except Exception as e:  # noqa: BLE001
                log.error("PSN-Archiv: Schritt fehlgeschlagen: %s", e)
                await asyncio.sleep(60)

    def flush(self) -> None:
        for arc in self._open.values():
            if arc.dirty:
                arc.save()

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
        self.flush()

    def status(self) -> dict:
        """Gesamtstand fürs Dashboard."""
        total = done = 0
        for acc in self.accounts():
            p = self.get(acc).progress()
            total += p["games"]
            done += p["done"]
        now = time.monotonic()
        extras = [{"key": c.key, "online_id": c.conf.get("login_online_id") or "", "used": self.extra_used(c),
                   "max": min(EXTRA_MAX, c.limit), "paused_for": max(0, int(self._xbad.get(c.key, 0) - now)),
                   "error": self.xerror.get(c.key, "") if self._xbad.get(c.key, 0) > now else ""}
                  for c in self.linked_extras()]
        idle = self.idle_tracker()
        return {"games": total, "done": done, "used": self.used(), "max": self.limit(),
                "tracker_helps": any(c is idle for c, _, _ in self.helpers()),
                "live": bool(self.live()), "own": bool(self.own()), "max_live": ARCHIVE_MAX, "max_offline": ARCHIVE_MAX_OFFLINE,
                "info": self.last_info, "extras": extras, "extra_max": EXTRA_MAX}


def _safe(acc: str) -> str:
    return "".join(c for c in str(acc) if c.isalnum()) or "unbekannt"
