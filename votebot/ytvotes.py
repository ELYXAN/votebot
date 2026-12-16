"""YouTube-Votes: Vote-Befehle im YouTube-Chat und Tally-Punkte für Aktivität.

YouTube hat keine Kanalpunkte und verrät nicht, wer zuschaut. Deshalb:

* **Vote-Befehle** (``cfg["yt_votes"]["commands"]``), z. B. ``!vote <Spiel>``:
  je Befehl Votes pro Einsatz, wie oft pro Zuschauer und Stream, Abklingzeit
  und optional Kosten in Tally-Punkten.
* **Tally-Punkte über Aktivitätszeit:** Wer in den letzten ``active_minutes``
  Minuten im Chat geschrieben hat, gilt als anwesend und bekommt alle
  ``tick_minutes`` Minuten ``per_tick`` Punkte. Spammen bringt nichts, wer ab
  und zu etwas schreibt, sammelt über den ganzen Stream.

„Pro Stream“ heißt: pro YouTube-Übertragung (jede hat ihre eigene Live-Chat-ID).
Punkte und Zählerstände stehen in ``yt_points.json`` im Datenordner.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import uuid

from . import config as cfg_mod
from .logging_setup import get_logger

log = get_logger("votebot.ytvotes")

CMD_RE = re.compile(r"^![a-zäöüß0-9_]{2,20}$")
MAX_VOTES = 1000
MAX_COST = 1_000_000
MAX_PER_STREAM = 100
MAX_COOLDOWN = 240
POINTS_COMMANDS = ("!punkte", "!points")
DEFAULT_COMMANDS = [
    {"id": "vote", "command": "!vote", "votes": 1, "per_stream": 1, "cooldown": 0, "cost": 0, "enabled": True},
    {"id": "supervote", "command": "!supervote", "votes": 5, "per_stream": 0, "cooldown": 10, "cost": 500,
     "enabled": False},
]
DEFAULTS = {
    "enabled": False,
    "points_enabled": True,
    "per_tick": 10,          # Punkte je Runde
    "tick_minutes": 5,       # alle wie viele Minuten
    "active_minutes": 10,    # so lange nach der letzten Nachricht gilt man als anwesend
    "points_name": "Punkte",
    "confirm": False,        # gezählte Votes im Chat bestätigen (kostet Kontingent)
}
# Höchstens eine Fehler-Antwort je Zuschauer in dieser Zeit (Kontingent sparen)
ERROR_REPLY_GAP = 60


def settings(cfg: dict) -> dict:
    s = cfg.setdefault("yt_votes", {})
    for k, v in DEFAULTS.items():
        s.setdefault(k, v)
    if not isinstance(s.get("commands"), list):
        s["commands"] = [dict(c) for c in DEFAULT_COMMANDS]
    return s


def _int(v, lo: int, hi: int, what: str) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what}: bitte eine ganze Zahl.") from None
    if not lo <= n <= hi:
        raise ValueError(f"{what}: zwischen {lo:,} und {hi:,}.".replace(",", "."))
    return n


def apply_settings(cfg: dict, payload: dict, reserved: set[str] = frozenset()) -> dict:
    """Übernimmt Einstellungen aus dem Dashboard. ``reserved``: Befehle, die
    Tally schon für anderes nutzt. Wirft ``ValueError``."""
    s = settings(cfg)
    for k in ("enabled", "points_enabled", "confirm"):
        if k in payload:
            s[k] = bool(payload[k])
    for k, lo, hi, what in (("per_tick", 0, 10000, "Punkte je Runde"), ("tick_minutes", 1, 60, "Minuten je Runde"),
                            ("active_minutes", 1, 120, "Minuten aktiv")):
        if k in payload:
            s[k] = _int(payload[k], lo, hi, what)
    if "points_name" in payload:
        s["points_name"] = " ".join(str(payload["points_name"] or "").split())[:20] or "Punkte"
    if "commands" in payload:
        cmds, seen = [], set()
        for c in payload["commands"] or []:
            name = str(c.get("command") or "").strip().lower()
            if not name.startswith("!"):
                name = "!" + name
            if not CMD_RE.match(name):
                raise ValueError(f"„{name}“ geht nicht als Befehl: ! und 2–20 Buchstaben/Ziffern, ohne Leerzeichen.")
            if name in seen:
                raise ValueError(f"{name} steht doppelt in der Liste.")
            if name in reserved or name in POINTS_COMMANDS:
                raise ValueError(f"{name} nutzt Tally schon für etwas anderes.")
            seen.add(name)
            cmds.append({
                "id": str(c.get("id") or uuid.uuid4().hex[:8]), "command": name,
                "votes": _int(c.get("votes", 1), 1, MAX_VOTES, f"{name} Votes"),
                "per_stream": _int(c.get("per_stream", 0), 0, MAX_PER_STREAM, f"{name} pro Stream"),
                "cooldown": _int(c.get("cooldown", 0), 0, MAX_COOLDOWN, f"{name} Abklingzeit"),
                "cost": _int(c.get("cost", 0), 0, MAX_COST, f"{name} Kosten"),
                "enabled": bool(c.get("enabled", True)),
            })
        s["commands"] = cmds
    return s


def fmt(n) -> str:
    return f"{int(n or 0):,}".replace(",", ".")


class YouTubeVotes:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.path.join(cfg_mod.DATA_DIR, "yt_points.json")
        data = self._load()
        # channelId -> {"name", "points", "earned", "spent", "last_seen"}
        self.users: dict[str, dict] = data.get("users", {})
        # Zählerstände der laufenden Übertragung: {"key", "usage": {cid: {cmd_id: [ts, …]}}}
        self.stream: dict = data.get("stream") or {"key": "", "usage": {}}
        self.last_tick = 0.0
        self._last_error_reply: dict[str, float] = {}
        self.version = 0

    def _load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            log.error("YouTube-Punkte konnten nicht gelesen werden: %s", e)
            return {}

    def save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"users": self.users, "stream": self.stream}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        self.version += 1

    # --- Anwesenheit und Punkte ---------------------------------------------------------
    def seen(self, cid: str, name: str, now: float | None = None) -> None:
        """Zuschauer hat geschrieben (nur im Speicher; gespeichert wird beim Punkte-Vergeben)."""
        if not cid:
            return
        u = self.users.setdefault(cid, {"name": name, "points": 0, "earned": 0, "spent": 0, "last_seen": 0})
        u["name"] = name or u.get("name") or "?"
        u["last_seen"] = now or time.time()

    def active(self, cfg: dict, now: float | None = None) -> list[str]:
        now = now or time.time()
        window = settings(cfg)["active_minutes"] * 60
        return [cid for cid, u in self.users.items() if now - float(u.get("last_seen") or 0) <= window]

    def tick(self, cfg: dict, now: float | None = None) -> int:
        """Vergibt Punkte, wenn eine Runde fällig ist. Gibt die Zahl der
        beschenkten Zuschauer zurück (0, wenn noch nicht fällig)."""
        s = settings(cfg)
        now = now or time.time()
        if not s["points_enabled"] or s["per_tick"] <= 0:
            self.last_tick = now
            return 0
        if now - self.last_tick < s["tick_minutes"] * 60:
            return 0
        first = self.last_tick == 0.0
        self.last_tick = now
        if first:
            return 0    # erste Runde beginnt jetzt (sonst gäbe es direkt nach dem Start Punkte)
        who = self.active(cfg, now)
        for cid in who:
            u = self.users[cid]
            u["points"] = int(u.get("points") or 0) + s["per_tick"]
            u["earned"] = int(u.get("earned") or 0) + s["per_tick"]
        if who:
            self.save()
        return len(who)

    def balance(self, cid: str) -> int:
        return int((self.users.get(cid) or {}).get("points") or 0)

    def set_points(self, cid: str, points: int) -> dict:
        u = self.users.get(cid)
        if u is None:
            raise ValueError("Diesen Zuschauer gibt es nicht.")
        u["points"] = _int(points, 0, MAX_COST, "Punkte")
        self.save()
        return u

    def reset_points(self) -> None:
        for u in self.users.values():
            u["points"] = 0
        self.save()

    def leaderboard(self, limit: int = 100) -> list[dict]:
        rows = [{"id": cid, **u} for cid, u in self.users.items()]
        rows.sort(key=lambda r: (-int(r.get("points") or 0), -float(r.get("last_seen") or 0)))
        return rows[:limit]

    # --- Vote-Befehle -------------------------------------------------------------------
    def command(self, cfg: dict, name: str) -> dict | None:
        s = settings(cfg)
        if not s["enabled"]:
            return None
        return next((c for c in s["commands"] if c["enabled"] and c["command"] == name.lower()), None)

    def _usage(self, stream_key: str, cid: str, cmd_id: str) -> list:
        if self.stream.get("key") != stream_key:
            self.stream = {"key": stream_key, "usage": {}}     # neue Übertragung: Zähler auf 0
        return self.stream["usage"].setdefault(cid, {}).setdefault(cmd_id, [])

    def reserve(self, cfg: dict, cmd: dict, cid: str, name: str, stream_key: str,
                now: float | None = None) -> tuple[bool, str]:
        """Prüft Limit, Abklingzeit und Punkte und bucht beides vorläufig ab.
        Ohne ``await`` dazwischen: zwei schnelle Befehle können nicht beide durchrutschen.
        ``(False, Grund)``, wenn es gerade nicht geht."""
        now = now or time.time()
        s = settings(cfg)
        used = self._usage(stream_key, cid, cmd["id"])
        if cmd["per_stream"] and len(used) >= cmd["per_stream"]:
            times = "einmal" if cmd["per_stream"] == 1 else f"{cmd['per_stream']}-mal"
            return False, f"{cmd['command']} geht nur {times} pro Stream, du hast es schon genutzt."
        if cmd["cooldown"] and used and now - used[-1] < cmd["cooldown"] * 60:
            left = max(1, math.ceil((cmd["cooldown"] * 60 - (now - used[-1])) / 60))
            return False, f"{cmd['command']} geht wieder in {left} Min."
        if cmd["cost"]:
            have = self.balance(cid)
            if have < cmd["cost"]:
                return False, (f"{cmd['command']} kostet {fmt(cmd['cost'])} {s['points_name']}, "
                               f"du hast {fmt(have)}. Wer im Chat aktiv ist, sammelt automatisch.")
            u = self.users[cid]
            u["points"] = have - cmd["cost"]
            u["spent"] = int(u.get("spent") or 0) + cmd["cost"]
        else:
            self.users.setdefault(cid, {"name": name, "points": 0, "earned": 0, "spent": 0, "last_seen": now})
        used.append(now)
        self.save()
        return True, ""

    def release(self, cmd_id: str, cost: int, cid: str, stream_key: str, at: float | None = None) -> None:
        """Vote kam nicht zustande oder wurde zurückgenommen: Einsatz und Punkte zurück."""
        if self.stream.get("key") == stream_key:
            used = self.stream["usage"].get(cid, {}).get(cmd_id) or []
            if used:
                if at in used:
                    used.remove(at)
                else:
                    used.pop()
        if cost and cid in self.users:
            u = self.users[cid]
            u["points"] = int(u.get("points") or 0) + int(cost)
            u["spent"] = max(0, int(u.get("spent") or 0) - int(cost))
        self.save()

    def may_reply_error(self, cid: str, now: float | None = None) -> bool:
        now = now or time.time()
        if now - self._last_error_reply.get(cid, 0.0) < ERROR_REPLY_GAP:
            return False
        self._last_error_reply[cid] = now
        return True
