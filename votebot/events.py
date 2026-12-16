"""Event-Votes: Subs, Resubs, verschenkte Subs und Bits landen in einer Warteschlange.

Für solche Events belohnt der Streamer die Zuschauer mit Votes. Welches Spiel
die Votes bekommen soll, weiß Tally nicht: Der Streamer fragt nach und ordnet
die Votes im Dashboard (Votes → Warteschlange) zu, auf Wunsch auf mehrere
Spiele verteilt (z. B. 15 für God of War, 50 für Horizon).

Wie viele Votes ein Event bringt, legt der Streamer unter Votes → Event-Regeln
fest (``cfg["event_votes"]``). Die Meldungen kommen von Twitch über EventSub:

* ``channel.chat.notification``: Sub, Resub, verschenkte Subs (eine Sub-Bombe
  kommt als Sammelmeldung ``community_sub_gift`` plus je Sub eine Meldung
  ``sub_gift`` mit derselben ``community_gift_id``; Tally macht daraus ein Event),
* ``channel.chat.message`` mit ``cheer``: Bits.

Gespeichert wird in ``events.json`` im Datenordner, offene Events überstehen
also einen Neustart.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from collections import deque

from . import config as cfg_mod
from .logging_setup import get_logger

log = get_logger("votebot.events")

TIERS = {"1000": "t1", "2000": "t2", "3000": "t3"}
TIER_LABEL = {"t1": "Tier 1", "t2": "Tier 2", "t3": "Tier 3", "prime": "Prime"}
KINDS = ("sub", "resub", "gift", "bits")
# Bezeichnung in „Letzte Votes“ und in der Session-Statistik
KIND_LABEL = {"sub": "Sub", "resub": "Resub", "gift": "Geschenkte Subs", "bits": "Bits"}

DEFAULT_ASK = ("@{user} danke für {thanks}! Dafür bekommst du {votes} Votes. "
               "Schreib in den Chat, für welche Spiele, du kannst sie auch aufteilen.")
DEFAULTS = {
    "sub": {"on": True, "boost": False, "t1": 10, "t2": 20, "t3": 50, "prime": 10},
    "resub": {"on": True, "boost": False, "t1": 10, "t2": 20, "t3": 50, "prime": 10},
    "gift": {"on": True, "boost": False, "t1": 10, "t2": 20, "t3": 50},
    "bits": {"on": True, "boost": False, "per": 100, "votes": 1},
    "ask_text": DEFAULT_ASK,
    "announce": True,    # nach dem Zuordnen Danke im Chat
    "alert": True,       # Einblendung im OBS-Overlay
}
MAX_VOTES = 100000
MAX_BITS_PER = 100000
MAX_ASK = 300
# Mehrere Cheers desselben Zuschauers kurz hintereinander werden ein Event,
# solange noch nichts davon zugeordnet ist.
BITS_MERGE_SECONDS = 180
# Bits unter der Grenze von „Votes je X Bits“ werden so lange pro Zuschauer gesammelt.
BITS_CARRY_SECONDS = 1800
# Erledigte/verworfene Events, die aufgehoben werden (für „Erledigt“ und Rückgängig)
KEEP_DONE = 200


def settings(cfg: dict) -> dict:
    """Regeln mit Voreinstellungen aufgefüllt (ändert ``cfg`` mit)."""
    s = cfg.setdefault("event_votes", {})
    for k, v in DEFAULTS.items():
        if isinstance(v, dict):
            cur = s.get(k) if isinstance(s.get(k), dict) else {}
            s[k] = {**v, **cur}
        else:
            s.setdefault(k, v)
    return s


def apply_settings(cfg: dict, payload: dict) -> dict:
    """Übernimmt geänderte Regeln aus dem Dashboard. Wirft ``ValueError``."""
    s = settings(cfg)
    for kind in KINDS:
        part = payload.get(kind)
        if not isinstance(part, dict):
            continue
        rule = s[kind]
        for flag in ("on", "boost"):
            if flag in part:
                rule[flag] = bool(part[flag])
        for key in rule:
            if key in ("on", "boost") or key not in part:
                continue
            try:
                v = int(part[key])
            except (TypeError, ValueError):
                raise ValueError("Bitte ganze Zahlen eingeben.") from None
            lo, hi = (1, MAX_BITS_PER) if (kind, key) == ("bits", "per") else (0, MAX_VOTES)
            if not lo <= v <= hi:
                raise ValueError(f"Werte zwischen {lo} und {hi:,}.".replace(",", "."))
            rule[key] = v
    if "ask_text" in payload:
        text = " ".join(str(payload["ask_text"] or "").split())[:MAX_ASK]
        s["ask_text"] = text or DEFAULT_ASK
    for k in ("announce", "alert"):
        if k in payload:
            s[k] = bool(payload[k])
    return s


def thanks(e: dict) -> str:
    """Wofür bedankt wird, passend für „danke für …“."""
    kind, tier = e.get("kind"), e.get("tier")
    if kind == "bits":
        return f"die {fmt(e.get('amount'))} Bits"
    if kind == "gift":
        n = int(e.get("count") or 1)
        return "den verschenkten Sub" if n == 1 else f"die {n} verschenkten Subs"
    word = "Prime-Sub" if tier == "prime" else "Sub"
    if kind == "resub":
        months = int(e.get("count") or 0)
        return f"deinen Resub" + (f" ({months} Monate)" if months > 1 else "")
    return f"deinen {word}"


def fmt(n) -> str:
    return f"{int(n or 0):,}".replace(",", ".")


def detail(e: dict) -> str:
    """Kurzbeschreibung fürs Dashboard, z. B. „5 Subs verschenkt · Tier 1“."""
    kind, tier = e.get("kind"), e.get("tier")
    if kind == "bits":
        return f"{fmt(e.get('amount'))} Bits"
    if kind == "gift":
        n = int(e.get("count") or 1)
        return f"{n} {'Sub' if n == 1 else 'Subs'} verschenkt · {TIER_LABEL.get(tier, '')}"
    if kind == "resub":
        months = int(e.get("count") or 0)
        return ("Prime-Resub" if tier == "prime" else f"Resub · {TIER_LABEL.get(tier, '')}") + \
            (f" · {months} Monate" if months > 1 else "")
    return "Prime-Sub" if tier == "prime" else f"Sub · {TIER_LABEL.get(tier, '')}"


def ask_message(cfg: dict, e: dict) -> str:
    text = settings(cfg)["ask_text"] or DEFAULT_ASK
    values = {"user": e.get("user") or "", "thanks": thanks(e), "votes": fmt(remaining(e)),
              "detail": detail(e)}
    try:
        return text.format(**values)
    except (KeyError, IndexError, ValueError):
        # Eigener Text mit unbekanntem Platzhalter: lieber die Vorgabe als gar nichts
        return DEFAULT_ASK.format(**values)


def allocated(e: dict) -> int:
    return sum(int(a.get("votes") or 0) for a in e.get("allocations") or [])


def remaining(e: dict) -> int:
    return max(0, int(e.get("votes") or 0) - allocated(e))


def status(e: dict) -> str:
    """open | partial | done | dismissed"""
    if e.get("dismissed"):
        return "dismissed"
    if remaining(e) <= 0 and int(e.get("votes") or 0) > 0:
        return "done"
    return "partial" if e.get("allocations") else "open"


def tier_of(raw, prime: bool = False) -> str:
    if prime:
        return "prime"
    return TIERS.get(str(raw or "1000"), "t1")


class EventQueue:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.path.join(cfg_mod.DATA_DIR, "events.json")
        self.entries: list[dict] = self._load()
        self.version = 0
        # Bereits gesehene Twitch-Meldungen (EventSub kann doppelt zustellen,
        # und Chat-Nachrichten kommen evtl. über zwei Verbindungen).
        self._seen: deque[str] = deque(maxlen=2000)
        self._seen_set: set[str] = set()
        for e in self.entries:
            for mid in e.get("msg_ids") or []:
                self._remember(mid)
        # Bits unter der Schwelle, je Zuschauer: (Bits, Zeitpunkt)
        self._bits_carry: dict[str, tuple[int, float]] = {}

    # --- Laden/Speichern -------------------------------------------------------
    def _load(self) -> list[dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return list(json.load(f).get("events", []))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            log.error("Event-Warteschlange konnte nicht gelesen werden: %s", e)
            return []

    def _save(self) -> None:
        self._prune()
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"events": self.entries}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        self.version += 1

    def _prune(self) -> None:
        finished = [e for e in self.entries if status(e) in ("done", "dismissed")]
        if len(finished) <= KEEP_DONE:
            return
        finished.sort(key=lambda e: e.get("closed_at") or e.get("ts") or 0)
        drop = {e["id"] for e in finished[:len(finished) - KEEP_DONE]}
        self.entries = [e for e in self.entries if e["id"] not in drop]

    def _remember(self, mid: str) -> None:
        if len(self._seen) == self._seen.maxlen:
            self._seen_set.discard(self._seen[0])
        self._seen.append(mid)
        self._seen_set.add(mid)

    def seen(self, mid: str | None) -> bool:
        """True, wenn die Meldung schon verarbeitet wurde; merkt sie sich sonst."""
        if not mid:
            return False
        if mid in self._seen_set:
            return True
        self._remember(mid)
        return False

    # --- Lesen -----------------------------------------------------------------
    def get(self, eid: str) -> dict | None:
        return next((e for e in self.entries if e["id"] == eid), None)

    def open(self) -> list[dict]:
        return [e for e in self.entries if status(e) in ("open", "partial")]

    def overview(self, done_limit: int = 15) -> dict:
        """Offene (neueste zuerst) und zuletzt erledigte Events fürs Dashboard."""
        def view(e):
            return {**{k: v for k, v in e.items() if k != "msg_ids"}, "status": status(e),
                    "remaining": remaining(e), "allocated": allocated(e), "detail": detail(e),
                    "label": KIND_LABEL.get(e.get("kind"), "Event")}
        opened = sorted(self.open(), key=lambda e: -(e.get("ts") or 0))
        finished = [e for e in self.entries if status(e) in ("done", "dismissed")]
        finished.sort(key=lambda e: -(e.get("closed_at") or e.get("ts") or 0))
        return {"open": [view(e) for e in opened], "done": [view(e) for e in finished[:done_limit]],
                "done_total": len(finished)}

    # --- Neue Events -----------------------------------------------------------
    def _new(self, kind: str, *, user: str, user_id: str, tier: str, votes: int, boost: int,
             count: int = 0, amount: int = 0, platform: str = "twitch", msg_id: str = "",
             group: str = "", test: bool = False) -> dict:
        e = {"id": uuid.uuid4().hex[:12], "platform": platform, "kind": kind,
             "user": user or "Anonym", "user_id": str(user_id or ""), "ts": time.time(),
             "tier": tier, "count": int(count or 0), "amount": int(amount or 0),
             "base": int(votes), "boost": int(boost), "votes": int(votes) * int(boost),
             "allocations": [], "dismissed": False, "asked_at": None, "closed_at": None,
             "group": group, "msg_ids": [msg_id] if msg_id else []}
        if test:
            e["test"] = True
        self.entries.append(e)
        return e

    def add_test(self, cfg: dict) -> dict:
        """Beispiel-Event zum Ausprobieren: wird beim Zuordnen nicht verbucht."""
        rules = settings(cfg)
        e = self._new("gift", user="Testzuschauer", user_id="", tier="t1", count=5,
                      votes=5 * int(rules["gift"]["t1"]), boost=1, test=True)
        self._save()
        return e

    def from_notification(self, ev: dict, cfg: dict, multiplier: int = 1) -> dict | None:
        """Wertet eine ``channel.chat.notification`` aus. Gibt das neue oder
        geänderte Event zurück, sonst ``None`` (andere Meldung, Regel aus, doppelt)."""
        mid = ev.get("message_id")
        if self.seen(mid):
            return None
        notice = ev.get("notice_type") or ""
        rules = settings(cfg)
        anon = bool(ev.get("chatter_is_anonymous"))
        user = "Anonym" if anon else (ev.get("chatter_user_name") or ev.get("chatter_user_login") or "")
        uid = "" if anon else str(ev.get("chatter_user_id") or "")

        def boost(rule) -> int:
            return max(1, int(multiplier)) if rule.get("boost") else 1

        if notice == "sub":
            d = ev.get("sub") or {}
            rule = rules["sub"]
            tier = tier_of(d.get("sub_tier"), bool(d.get("is_prime")))
            if not rule["on"] or int(rule.get(tier, 0)) <= 0:
                return None
            e = self._new("sub", user=user, user_id=uid, tier=tier, votes=int(rule[tier]),
                          boost=boost(rule), count=int(d.get("duration_months") or 1), msg_id=mid)
        elif notice == "resub":
            d = ev.get("resub") or {}
            rule = rules["resub"]
            tier = tier_of(d.get("sub_tier"), bool(d.get("is_prime")))
            if not rule["on"] or int(rule.get(tier, 0)) <= 0:
                return None
            e = self._new("resub", user=user, user_id=uid, tier=tier, votes=int(rule[tier]),
                          boost=boost(rule), count=int(d.get("cumulative_months") or 0), msg_id=mid)
        elif notice in ("community_sub_gift", "sub_gift"):
            e = self._gift(notice, ev, rules["gift"], user, uid, mid, boost(rules["gift"]))
            if e is None:
                return None
        else:
            return None   # Raids, Ankündigungen, Meldungen aus geteiltem Chat usw.
        self._save()
        log.info("Neues Event: %s von %s (%d Votes).", detail(e), e["user"], e["votes"])
        return e

    def _gift(self, notice, ev, rule, user, uid, mid, boost) -> dict | None:
        if notice == "community_sub_gift":
            d = ev.get("community_sub_gift") or {}
            group, total = str(d.get("id") or ""), max(1, int(d.get("total") or 1))
        else:
            d = ev.get("sub_gift") or {}
            group, total = str(d.get("community_gift_id") or ""), 1
        tier = tier_of(d.get("sub_tier"))
        per = int(rule.get(tier, 0))
        if not rule["on"] or per <= 0:
            return None
        existing = next((e for e in self.entries if group and e.get("group") == group), None)
        if existing is not None:
            if mid:
                existing["msg_ids"].append(mid)
            if notice == "sub_gift":
                if not existing.get("provisional"):
                    return None     # gehört zur Sub-Bombe, die schon gezählt ist
                existing["count"] += 1
            else:
                # Sammelmeldung kam nach einzelnen Meldungen: jetzt steht die Anzahl fest
                existing["count"] = total
                existing.pop("provisional", None)
            existing["base"] = existing["count"] * per
            existing["votes"] = max(existing["base"] * existing["boost"], allocated(existing))
            return existing
        e = self._new("gift", user=user, user_id=uid, tier=tier, count=total, votes=total * per,
                      boost=boost, msg_id=mid, group=group)
        if notice == "sub_gift" and group:
            # Einzelmeldung einer Sub-Bombe vor der Sammelmeldung: vorläufig mitzählen
            e["provisional"] = True
        return e

    def from_cheer(self, ev: dict, cfg: dict, multiplier: int = 1) -> dict | None:
        """Chat-Nachricht mit Bits. Die Chat-Nachricht selbst wurde schon über
        ``seen`` als neu erkannt (gemeinsam mit den Chat-Befehlen)."""
        bits = int((ev.get("cheer") or {}).get("bits") or 0)
        rule = settings(cfg)["bits"]
        if bits <= 0 or not rule["on"] or int(rule["votes"]) <= 0:
            return None
        user = ev.get("chatter_user_name") or ev.get("chatter_user_login") or "Anonym"
        uid = str(ev.get("chatter_user_id") or "")
        key = uid or user.lower()
        now = time.time()
        carry, at = self._bits_carry.pop(key, (0, 0.0))
        total = bits + (carry if now - at <= BITS_CARRY_SECONDS else 0)
        per = max(1, int(rule["per"]))
        units, rest = divmod(total, per)
        if rest:
            self._bits_carry[key] = (rest, now)
        if units <= 0:
            log.info("%s hat %d Bits gecheert (noch unter %d, wird gesammelt).", user, bits, per)
            return None
        counted = units * per
        boost = max(1, int(multiplier)) if rule.get("boost") else 1
        mid = ev.get("message_id") or ""
        merge = next((e for e in reversed(self.entries)
                      if e.get("kind") == "bits" and (e.get("user_id") or e.get("user", "").lower()) == key
                      and status(e) == "open" and not e.get("edited") and e.get("boost") == boost
                      and now - (e.get("ts") or 0) <= BITS_MERGE_SECONDS), None)
        if merge is not None:
            merge["amount"] += counted
            merge["base"] += units * int(rule["votes"])
            merge["votes"] = merge["base"] * boost
            if mid:
                merge["msg_ids"].append(mid)
            e = merge
        else:
            e = self._new("bits", user=user, user_id=uid, tier="", amount=counted,
                          votes=units * int(rule["votes"]), boost=boost, msg_id=mid)
        self._save()
        log.info("Neues Event: %s von %s (%d Votes).", detail(e), e["user"], e["votes"])
        return e

    # --- Ändern ----------------------------------------------------------------
    def _open_or_raise(self, eid: str) -> dict:
        e = self.get(eid)
        if e is None:
            raise ValueError("Dieses Event gibt es nicht mehr.")
        return e

    def set_votes(self, eid: str, votes) -> dict:
        e = self._open_or_raise(eid)
        try:
            votes = int(votes)
        except (TypeError, ValueError):
            raise ValueError("Bitte eine ganze Zahl eingeben.") from None
        if not 1 <= votes <= MAX_VOTES:
            raise ValueError(f"Votes zwischen 1 und {fmt(MAX_VOTES)}.")
        if votes < allocated(e):
            raise ValueError(f"Es sind schon {fmt(allocated(e))} Votes zugeordnet. "
                             "Nimm erst Zuordnungen unter „Letzte Votes“ zurück.")
        e["votes"] = votes
        e["edited"] = True
        e["closed_at"] = time.time() if status(e) == "done" else None
        self._save()
        return e

    def dismiss(self, eid: str) -> dict:
        e = self._open_or_raise(eid)
        e["dismissed"] = True
        e["closed_at"] = time.time()
        self._save()
        return e

    def restore(self, eid: str) -> dict:
        e = self._open_or_raise(eid)
        e["dismissed"] = False
        e["closed_at"] = time.time() if status(e) == "done" else None
        self._save()
        return e

    def mark_asked(self, eid: str) -> dict:
        e = self._open_or_raise(eid)
        e["asked_at"] = time.time()
        self._save()
        return e

    def add_allocation(self, eid: str, game: str, votes: int, vote_id: str | None) -> None:
        e = self._open_or_raise(eid)
        e["allocations"].append({"game": game, "votes": int(votes), "vote_id": vote_id, "at": time.time()})
        if status(e) == "done":
            e["closed_at"] = time.time()
        self._save()

    def release(self, eid: str, vote_id: str) -> bool:
        """Ein Vote aus diesem Event wurde zurückgenommen: Die Votes sind wieder offen."""
        e = self.get(eid)
        if e is None:
            return False
        before = len(e["allocations"])
        e["allocations"] = [a for a in e["allocations"] if a.get("vote_id") != vote_id]
        if len(e["allocations"]) == before:
            return False
        e["dismissed"] = False
        e["closed_at"] = None
        self._save()
        return True

    def rebook(self, eid: str, vote_id: str, game: str) -> None:
        e = self.get(eid)
        if e is None:
            return
        for a in e["allocations"]:
            if a.get("vote_id") == vote_id:
                a["game"] = game
        self._save()
