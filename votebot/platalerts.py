"""Einblendung fürs OBS-Overlay (``/overlay/community``): Ein Zuschauer aus der
PSN-Community hat gerade eine Platin geholt.

Ergänzt die Chat-Ansage und ist unabhängig davon schaltbar. Die Einstellungen liegen
unter ``cfg["psn_community"]["overlay"]``. Ereignisse hält Tally nur im Speicher; das
Overlay fragt sie regelmäßig ab (wie bei den Vote-Einblendungen, siehe ``alerts.py``).
"""
from __future__ import annotations

import time
from collections import deque
from typing import Callable

from .alerts import EVENT_KEEP, EVENT_TTL

DEFAULTS = {"enabled": False, "sound": True, "volume": 70, "seconds": 8, "scale": 100}
LIMITS = {"volume": (0, 100), "seconds": (3, 20), "scale": (50, 200)}


def update(s: dict, payload: dict) -> None:
    """Formulardaten übernehmen; Zahlen werden auf den erlaubten Bereich begrenzt."""
    for k in ("enabled", "sound"):
        if k in payload:
            s[k] = bool(payload[k])
    for k, (lo, hi) in LIMITS.items():
        if k in payload:
            try:
                s[k] = max(lo, min(hi, int(payload[k])))
            except (TypeError, ValueError):
                pass


class PlatAlerts:
    def __init__(self, settings: Callable[[], dict]) -> None:
        self._settings = settings
        self.events: deque = deque(maxlen=EVENT_KEEP)
        self.seq = 0

    def push(self, *, user: str, games: list[dict], number: int, milestone: bool = False,
             test: bool = False) -> dict | None:
        """``games``: ``{"name", "icon", "rate"}``, neueste Platin zuerst (leer, wenn PSN die
        Spieleliste nicht hergibt). ``None``, wenn die Einblendung aus ist."""
        if not self._settings().get("enabled") and not test:
            return None
        self.seq += 1
        first = games[0] if games else {}
        event = {"seq": self.seq, "ts": time.time(), "test": test, "user": str(user),
                 "game": first.get("name") or "", "icon": first.get("icon") or "", "rate": first.get("rate"),
                 "more": max(0, len(games) - 1), "number": int(number), "milestone": bool(milestone)}
        self.events.append(event)
        return event

    def test(self) -> dict:
        """Beispiel zum Einrichten in OBS, auch bei ausgeschalteter Einblendung."""
        return self.push(user="Testzuschauer", games=[{"name": "Astro Bot", "rate": 12.3}], number=88, test=True)

    def overlay(self) -> dict:
        cutoff = time.time() - EVENT_TTL
        return {"seq": self.seq, "settings": self._settings(),
                "events": [e for e in self.events if e["ts"] >= cutoff]}
