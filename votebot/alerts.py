"""Vote-Einblendungen fürs OBS-Overlay (``/overlay/votes``).

Jede Vote-Belohnung (Typ ``vote`` oder ``random``) kann eine eigene Einblendung
haben: Farbe und Seltenheit im Loot-Schema. Die Seltenheit bestimmt Ton und
Animation im Overlay (Häufig = kurzer Ton, Legendär = Fanfare mit Funken).
Beim Random Vote kann die Seltenheit „automatisch“ aus dem Würfelergebnis
folgen: je näher am Höchstwert, desto seltener.

Die Einstellungen pro Belohnung liegen im Reward-Eintrag unter ``alert``,
die allgemeinen unter ``cfg["vote_alerts"]``. Ereignisse hält Tally nur im
Speicher; das Overlay fragt sie regelmäßig ab.
"""
from __future__ import annotations

import re
import time
from collections import deque

RARITIES = ("common", "uncommon", "rare", "epic", "legendary")
RARITY_LABEL = {"common": "Häufig", "uncommon": "Ungewöhnlich", "rare": "Selten",
                "epic": "Episch", "legendary": "Legendär"}
# Loot-Farben als Vorgabe, solange keine eigene Farbe gewählt ist.
RARITY_COLOR = {"common": "#c8ced8", "uncommon": "#3ddc6b", "rare": "#308fff",
                "epic": "#a349ff", "legendary": "#ff8800"}
COUNTED_KINDS = ("vote", "random")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
EVENT_KEEP = 30
EVENT_TTL = 120.0   # so lange holt das Overlay ein Ereignis noch nach

DEFAULT_SETTINGS = {"enabled": True, "volume": 70, "seconds": 6, "scale": 100, "sound": True}


def default_rarity(reward: dict) -> str:
    """Vorgabe nach Art und Gewicht: Random -> automatisch, sonst nach Votes."""
    if reward.get("kind") == "random":
        return "auto"
    w = int(reward.get("weight") or 1)
    return ("common" if w <= 1 else "uncommon" if w <= 4 else "rare" if w <= 9
            else "epic" if w <= 24 else "legendary")


def reward_alert(reward: dict) -> dict:
    """Einstellungen einer Belohnung mit Vorgaben ergänzt."""
    a = dict(reward.get("alert") or {})
    rarity = a.get("rarity") or default_rarity(reward)
    if rarity == "auto" and reward.get("kind") != "random":
        rarity = default_rarity({**reward, "kind": "vote"})
    a["rarity"] = rarity
    a.setdefault("enabled", True)
    a["color"] = a.get("color") if COLOR_RE.match(str(a.get("color") or "")) else ""
    return a


def roll_rarity(base: int, lo: int, hi: int) -> str:
    """Seltenheit eines Würfelergebnisses: Anteil am Bereich in fünf Stufen."""
    if hi <= lo:
        return "rare"
    frac = (base - lo) / (hi - lo)
    if frac >= 0.95:
        return "legendary"
    if frac >= 0.75:
        return "epic"
    if frac >= 0.5:
        return "rare"
    if frac >= 0.25:
        return "uncommon"
    return "common"


def validate(payload: dict, kind: str) -> dict:
    """Formulardaten einer Belohnung prüfen. Wirft ``ValueError``."""
    out: dict = {}
    if "enabled" in payload:
        out["enabled"] = bool(payload["enabled"])
    if "rarity" in payload:
        r = payload["rarity"]
        if r not in RARITIES and not (r == "auto" and kind == "random"):
            raise ValueError("Unbekannte Seltenheit.")
        out["rarity"] = r
    if "color" in payload:
        c = str(payload["color"] or "")
        if c and not COLOR_RE.match(c):
            raise ValueError("Farbe bitte als #RRGGBB angeben.")
        out["color"] = c.lower()
    return out


class VoteAlerts:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.events: deque = deque(maxlen=EVENT_KEEP)
        self.seq = 0

    @property
    def settings(self) -> dict:
        s = self.cfg.setdefault("vote_alerts", {})
        for k, v in DEFAULT_SETTINGS.items():
            s.setdefault(k, v)
        return s

    def _reward(self, reward_id: str | None) -> dict | None:
        return next((r for r in self.cfg.get("rewards", []) if r.get("reward_id") == reward_id), None)

    def push(self, *, reward_id: str | None, user: str, game: str, weight: int, result: dict,
             boost: int = 1, test: bool = False) -> dict | None:
        """Einblendung für einen verbuchten Vote anlegen (``None``, wenn aus)."""
        reward = self._reward(reward_id)
        if not reward or reward.get("kind") not in COUNTED_KINDS or not self.settings.get("enabled"):
            return None
        a = reward_alert(reward)
        if not a["enabled"] and not test:
            return None
        base = max(1, weight // max(1, boost))
        rarity = a["rarity"]
        if rarity == "auto":
            rng = self.cfg.get("random_vote") or {}
            rarity = roll_rarity(base, int(rng.get("min", 1)), int(rng.get("max", 20)))
        self.seq += 1
        event = {
            "seq": self.seq, "ts": time.time(), "test": test,
            "user": str(user), "game": game, "votes": int(weight), "base": base, "boost": int(boost),
            "random": reward.get("kind") == "random",
            "reward": reward.get("title", ""),
            "rarity": rarity, "rarity_label": RARITY_LABEL[rarity],
            "color": a["color"] or RARITY_COLOR[rarity],
            "rank": int(result.get("rank") or 0), "total": int(result.get("new_votes") or 0),
        }
        self.events.append(event)
        return event

    def test(self, reward_id: str, game: str = "Beispielspiel") -> dict:
        """Beispiel-Einblendung (z. B. zum Einrichten in OBS)."""
        reward = self._reward(reward_id)
        if not reward or reward.get("kind") not in COUNTED_KINDS:
            raise ValueError("Diese Belohnung zählt keine Votes.")
        if reward.get("kind") == "random":
            rng = self.cfg.get("random_vote") or {}
            weight = int(rng.get("max", 20))
        else:
            weight = int(reward.get("weight") or 1)
        if not self.settings.get("enabled"):
            raise ValueError("Vote-Einblendungen sind ausgeschaltet.")
        ev = self.push(reward_id=reward_id, user="Testzuschauer", game=game, weight=weight,
                       result={"rank": 1, "new_votes": 1234}, test=True)
        return ev or {}

    def overlay(self) -> dict:
        cutoff = time.time() - EVENT_TTL
        return {"seq": self.seq, "settings": self.settings,
                "events": [e for e in self.events if e["ts"] >= cutoff]}
