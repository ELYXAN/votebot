"""Nicht erkannte Vote-Eingaben.

Findet Tally zu einer Eingabe kein Spiel, landet sie hier. Im Dashboard
lassen sich die Einträge (gruppiert nach Schreibweise) einem Spiel zuordnen,
als neues Spiel aufnehmen oder verwerfen. Gespeichert wird als JSON im
Datenordner; die alte ``inaccurate_games.csv`` wird beim ersten Start einmal
übernommen und selbst nicht verändert.
"""
from __future__ import annotations

import json
import os
import time
import uuid

from . import config as cfg_mod
from .logging_setup import get_logger
from .matching import normalize

log = get_logger("votebot.unmatched")

# Älteste Einträge fallen weg, damit die Datei nicht unbegrenzt wächst.
MAX_ENTRIES = 1000


class UnmatchedStore:
    def __init__(self, path: str | None = None, legacy_path: str | None = None) -> None:
        self.path = path or cfg_mod.UNMATCHED_FILE
        self.legacy_path = legacy_path or cfg_mod.INACCURATE_GAMES_FILE
        self.entries: list[dict] = self._load()

    # --- Laden/Speichern -------------------------------------------------
    def _load(self) -> list[dict]:
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    return list(json.load(f).get("entries", []))
            except (OSError, ValueError) as e:
                log.error("Nicht erkannte Eingaben konnten nicht gelesen werden: %s", e)
                return []
        entries = self._import_legacy()
        if entries:
            self.entries = entries
            self._save()
            log.info("%d ältere nicht erkannte Eingaben übernommen.", len(entries))
        return entries

    def _import_legacy(self) -> list[dict]:
        """Übernimmt ``inaccurate_games.csv`` (Zeilen "Eingabe | Vote-Anzahl: 1").
        Damals wurden die Punkte nie erstattet, also gelten sie als offen."""
        try:
            with open(self.legacy_path, "r", encoding="utf-8") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
        except OSError:
            return []
        out = []
        for ln in lines:
            text = ln.split(" | Vote-Anzahl:")[0].strip()
            if text:
                out.append(self._entry(text, user="", reward="", weight=1, refunded=False, legacy=True))
        return out

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"entries": self.entries}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    @staticmethod
    def _entry(text, user, reward, weight, refunded, legacy=False) -> dict:
        return {"id": uuid.uuid4().hex[:12], "input": text, "user": user or "",
                "reward": reward or "", "weight": int(weight or 0),
                "refunded": bool(refunded), "legacy": legacy, "time": time.time()}

    # --- Ändern ------------------------------------------------------------
    def add(self, text: str, user: str, reward: str, weight: int, refunded: bool) -> dict:
        entry = self._entry(text, user, reward, weight, refunded)
        self.entries.append(entry)
        self.entries = self.entries[-MAX_ENTRIES:]
        self._save()
        return entry

    def put_back(self, entries: list[dict]) -> None:
        """Mit ``take`` entnommene Einträge zurücklegen (Nachtragen fehlgeschlagen)."""
        if entries:
            self.entries = (self.entries + list(entries))[-MAX_ENTRIES:]
            self._save()

    def take(self, key: str) -> list[dict]:
        """Entfernt alle Einträge einer Schreibweise und gibt sie zurück."""
        taken = [e for e in self.entries if normalize(e["input"]) == key]
        if taken:
            self.entries = [e for e in self.entries if normalize(e["input"]) != key]
            self._save()
        return taken

    # --- Lesen ---------------------------------------------------------------
    def groups(self) -> list[dict]:
        """Einträge je Schreibweise, neueste Gruppe zuerst.

        ``open_weight``: Summe der Punkte, die nicht erstattet wurden. Diese
        Votes werden beim Zuordnen nachträglich gezählt."""
        groups: dict[str, dict] = {}
        for e in self.entries:
            key = normalize(e["input"])
            if not key:
                continue
            g = groups.setdefault(key, {"key": key, "input": e["input"], "count": 0,
                                        "open_weight": 0, "refunded": 0, "users": [],
                                        "last": 0.0, "legacy": True})
            g["count"] += 1
            g["input"] = e["input"]  # jüngste Schreibweise anzeigen
            if e.get("refunded"):
                g["refunded"] += 1
            else:
                g["open_weight"] += int(e.get("weight") or 0)
            if e.get("user") and e["user"] not in g["users"]:
                g["users"].append(e["user"])
            g["last"] = max(g["last"], float(e.get("time") or 0))
            g["legacy"] = g["legacy"] and bool(e.get("legacy"))
        return sorted(groups.values(), key=lambda g: -g["last"])

    def __len__(self) -> int:
        return len(self.entries)
