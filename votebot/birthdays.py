"""Geburtstags-Vote: Zuschauer nennen dem Streamer ihr Geburtsdatum (z. B. per
Flüstern oder Discord), der Streamer trägt es im Dashboard ein. Ab dem
Geburtstag kann er dem Zuschauer im Dashboard einmal pro Jahr einen
Geburtstags-Vote (Vorgabe 55 Votes) für ein Spiel seiner Wahl gutschreiben,
bis ``window_days`` Tage danach (falls am Tag selbst kein Stream ist).

Bewusst keine Kanalpunkte-Belohnung: Die sähen alle Zuschauer, einlösen
dürfte sie aber nur das Geburtstagskind.

Gespeichert wird in ``birthdays.json`` im Datenordner (nur Tag und Monat, kein Jahr).
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import date, timedelta

from . import config as cfg_mod
from .logging_setup import get_logger

log = get_logger("votebot.birthdays")

DEFAULTS = {"points": 55, "window_days": 7, "announce": True, "alert": True}
MAX_POINTS = 1000
MAX_WINDOW = 31
MAX_NAME = 40
UPCOMING_DAYS = 14   # so weit im Voraus gilt ein Geburtstag als „bald“


def birthdays_path() -> str:
    return os.path.join(cfg_mod.DATA_DIR, "birthdays.json")


def settings(cfg: dict) -> dict:
    s = cfg.setdefault("birthday", {})
    for k, v in DEFAULTS.items():
        s.setdefault(k, v)
    return s


def valid_day(day: int, month: int) -> bool:
    """Tag und Monat gültig (29. Februar erlaubt)."""
    try:
        date(2000, int(month), int(day))  # Schaltjahr
        return True
    except (TypeError, ValueError):
        return False


def occurrence(day: int, month: int, year: int) -> date:
    """Geburtstag im Jahr ``year``; der 29. Februar fällt sonst auf den 28."""
    try:
        return date(year, month, day)
    except ValueError:
        return date(year, month, 28)


def clean_name(name: str) -> str:
    name = " ".join(str(name or "").split()).lstrip("@")
    return name[:MAX_NAME]


class BirthdayStore:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or birthdays_path()
        self.people: list[dict] = self._load()
        self.version = 0

    def _load(self) -> list[dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return list(json.load(f).get("people", []))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            log.error("Geburtstage konnten nicht gelesen werden: %s", e)
            return []

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"people": self.people}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        self.version += 1

    # Lesen ----------------------------------------------------------------------
    def get(self, bid: str) -> dict | None:
        return next((p for p in self.people if p["id"] == bid), None)

    def by_name(self, name: str) -> dict | None:
        key = clean_name(name).lower()
        return next((p for p in self.people if p["user"].lower() == key), None)

    @staticmethod
    def window_start(p: dict, today: date, window: int) -> date | None:
        """Geburtstag, dessen Zeitraum (Tag selbst + ``window`` Tage) heute läuft."""
        for year in (today.year, today.year - 1):
            start = occurrence(p["day"], p["month"], year)
            if start <= today <= start + timedelta(days=max(0, window)):
                return start
        return None

    def status(self, p: dict, today: date, window: int) -> dict:
        start = self.window_start(p, today, window)
        nxt = occurrence(p["day"], p["month"], today.year)
        if nxt < today:
            nxt = occurrence(p["day"], p["month"], today.year + 1)
        out = {"id": p["id"], "user": p["user"], "day": p["day"], "month": p["month"],
               "next": nxt.isoformat(), "days": (nxt - today).days, "claim": None}
        if start:
            claim = (p.get("claims") or {}).get(str(start.year))
            out.update(occurrence=start.isoformat(), today=start == today, claim=claim,
                       left=(start + timedelta(days=window) - today).days)
            out["state"] = "claimed" if claim else "due"
        else:
            out["state"] = "soon" if out["days"] <= UPCOMING_DAYS else "later"
        return out

    def overview(self, cfg: dict, today: date | None = None) -> list[dict]:
        today = today or date.today()
        window = int(settings(cfg)["window_days"])
        order = {"due": 0, "claimed": 1, "soon": 2, "later": 3}
        rows = [self.status(p, today, window) for p in self.people]
        return sorted(rows, key=lambda r: (order[r["state"]], r["days"], r["user"].lower()))

    def due(self, cfg: dict, today: date | None = None) -> list[dict]:
        return [r for r in self.overview(cfg, today) if r["state"] == "due"]

    # Ändern ---------------------------------------------------------------------
    def upsert(self, user: str, day: int, month: int) -> dict:
        """Trägt einen Geburtstag ein; gibt es den Namen schon, wird das Datum geändert."""
        name = clean_name(user)
        if not name:
            raise ValueError("Bitte den Twitch-Namen des Zuschauers eingeben.")
        try:
            day, month = int(day), int(month)
        except (TypeError, ValueError) as e:
            raise ValueError("Bitte ein gültiges Datum wählen.") from e
        if not valid_day(day, month):
            raise ValueError("Dieses Datum gibt es nicht.")
        p = self.by_name(name)
        if p:
            p.update(user=name, day=day, month=month)
        else:
            p = {"id": uuid.uuid4().hex[:10], "user": name, "day": day, "month": month,
                 "added": time.time(), "claims": {}}
            self.people.append(p)
        self._save()
        return p

    def remove(self, bid: str) -> bool:
        before = len(self.people)
        self.people = [p for p in self.people if p["id"] != bid]
        if len(self.people) != before:
            self._save()
            return True
        return False

    def claim(self, bid: str, year: int, game: str, points: int, vote_ref: str = "") -> dict:
        p = self.get(bid)
        if p is None:
            raise ValueError("Diesen Geburtstag gibt es nicht mehr.")
        claims = p.setdefault("claims", {})
        claims[str(year)] = {"game": game, "points": int(points), "ts": time.time(), "vote": vote_ref}
        self._save()
        return p

    def release(self, bid: str, year: int) -> bool:
        """Gutschrift zurücknehmen (z. B. wenn der Vote rückgängig gemacht wurde)."""
        p = self.get(bid)
        if p and str(year) in (p.get("claims") or {}):
            del p["claims"][str(year)]
            self._save()
            return True
        return False
