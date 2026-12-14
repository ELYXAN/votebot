"""Session-Verlauf: jede Stream-Session mit Votes, Votern und Spielen.

Eine Session entspricht der Session-Statistik im Dashboard. Sie beginnt mit
dem ersten Vote und endet mit dem Stream: Ist der Streamer-Account verbunden,
schließt Tally sie nach dem Streamende (bzw. beim nächsten Streamstart, falls
Tally beim Ende nicht lief). Außerdem bei "Reset" und als Rückfall, wenn
``SESSION_GAP`` Sekunden lang kein Vote kam. Ein Neustart von Tally mitten im
Stream setzt die Session fort (``resume``). Gespeichert wird nach jedem Vote, damit auch
ein Absturz nichts verliert. Sessions ohne Votes werden nicht gespeichert.
"""
from __future__ import annotations

import json
import os
import time
import uuid

from . import config as cfg_mod
from .logging_setup import get_logger

log = get_logger("votebot.history")

# Ohne Vote so lange -> der nächste Vote beginnt eine neue Session.
SESSION_GAP = 4 * 3600
MAX_SESSIONS = 500
TOP_VOTERS = 10


class SessionHistory:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.path.join(cfg_mod.DATA_DIR, "sessions.json")
        self.sessions: list[dict] = self._load()
        self.current_id: str | None = None

    # --- Laden/Speichern -------------------------------------------------
    def _load(self) -> list[dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                sessions = list(json.load(f).get("sessions", []))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            log.error("Session-Verlauf konnte nicht gelesen werden: %s", e)
            return []
        # Nach einem Absturz offen gebliebene Sessions mit dem letzten Vote schließen.
        for s in sessions:
            if not s.get("ended_at"):
                s["ended_at"] = s.get("last_vote_at") or s.get("started_at")
        return sessions

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"sessions": self.sessions}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    # --- Ablauf ----------------------------------------------------------------
    def _current(self) -> dict | None:
        return next((s for s in self.sessions if s["id"] == self.current_id), None)

    def needs_new_session(self, now: float | None = None) -> bool:
        """True, wenn die laufende Session seit ``SESSION_GAP`` keinen Vote hatte."""
        cur = self._current()
        now = now or time.time()
        return bool(cur) and now - float(cur.get("last_vote_at") or 0) > SESSION_GAP

    @property
    def starting(self) -> bool:
        """True, wenn der nächste Vote eine neue Session beginnt."""
        return self.current_id is None or self.needs_new_session()

    def record(self, stats: dict, now: float | None = None, start_ranks: dict | None = None) -> None:
        """Übernimmt den aktuellen Stand der Session-Statistik (nach jedem Vote
        oder jeder Korrektur). ``start_ranks`` = Plätze vor dem ersten Vote
        (für „Top-Aufsteiger“), nur beim Anlegen einer Session."""
        now = now or time.time()
        if not stats.get("votes_processed") and self.current_id is None:
            return
        cur = self._current()
        if cur is None:
            cur = {"id": uuid.uuid4().hex[:10], "started_at": now, "ended_at": None}
            if start_ranks:
                cur["start_ranks"] = dict(start_ranks)
            for old in self.sessions:
                old.pop("resume_voters", None)
            self.sessions.append(cur)
            self.sessions = self.sessions[-MAX_SESSIONS:]
            self.current_id = cur["id"]
        voters = stats.get("voters", {})
        top = sorted(voters.items(), key=lambda kv: -kv[1].get("weight", 0))[:TOP_VOTERS]
        cur.update({
            "last_vote_at": now,
            "votes": int(stats.get("votes_processed", 0)),
            "points": int(sum(stats.get("votes_by_game", {}).values())),
            "voters": len(voters),
            "by_game": dict(stats.get("votes_by_game", {})),
            "by_reward": dict(stats.get("votes_by_reward", {})),
            "timeline": {k: list(v) for k, v in (stats.get("timeline") or {}).items()},
            # Vollständige Voter-Statistik, damit ein Neustart die Session fortsetzen
            # kann. Nur die laufende Session trägt sie (beim Schließen entfernt).
            "resume_voters": {u: dict(v, games=dict(v.get("games") or {})) for u, v in voters.items()},
            "top_voters": [{"user": u, "count": v.get("count", 0), "weight": v.get("weight", 0)}
                           for u, v in top],
        })
        if not cur["votes"] and not cur["points"]:
            # Alles rückgängig gemacht: leere Session nicht aufheben.
            self.sessions = [s for s in self.sessions if s["id"] != cur["id"]]
            self.current_id = None
        self._save()

    def end(self, now: float | None = None, final: bool = True) -> None:
        """Schließt die laufende Session. ``final=False`` (Tally wird beendet):
        ein Neustart innerhalb von ``SESSION_GAP`` darf sie fortsetzen."""
        cur = self._current()
        if cur is not None:
            cur["ended_at"] = cur.get("last_vote_at") or now or time.time()
            if final:
                cur["closed"] = True
                cur.pop("resume_voters", None)
            self._save()
            log.info("Session beendet: %d Votes, %d Voter.", cur.get("votes", 0), cur.get("voters", 0))
        self.current_id = None

    def resume(self, now: float | None = None) -> dict | None:
        """Nach dem Start von Tally: die letzte Session wieder öffnen, wenn sie
        nicht per Reset geschlossen wurde und ihr letzter Vote weniger als
        ``SESSION_GAP`` zurückliegt (Neustart mitten im Stream)."""
        now = now or time.time()
        last = self.sessions[-1] if self.sessions else None
        if (last is None or last.get("closed") or "resume_voters" not in last
                or now - float(last.get("last_vote_at") or 0) > SESSION_GAP):
            return None
        last["ended_at"] = None
        self.current_id = last["id"]
        log.info("Session fortgesetzt (Neustart): %d Votes, %d Voter.", last.get("votes", 0), last.get("voters", 0))
        return last

    # --- Lesen/Löschen ------------------------------------------------------
    def summaries(self) -> list[dict]:
        """Alle Sessions ohne Details, neueste zuerst."""
        out = []
        for s in reversed(self.sessions):
            by_game = s.get("by_game") or {}
            top = max(by_game.items(), key=lambda kv: kv[1]) if by_game else None
            out.append({
                "id": s["id"], "started_at": s.get("started_at"),
                "ended_at": s.get("ended_at") or s.get("last_vote_at"),
                "live": s["id"] == self.current_id,
                "votes": s.get("votes", 0), "points": s.get("points", 0), "voters": s.get("voters", 0),
                "top_game": top[0] if top else "", "top_points": top[1] if top else 0,
            })
        return out

    def get(self, session_id: str) -> dict | None:
        s = next((s for s in self.sessions if s["id"] == session_id), None)
        if s is None:
            return None
        return dict(s, live=s["id"] == self.current_id)

    def mark(self, session_id: str, **fields) -> None:
        """Zusatzangaben an einer Session speichern (z. B. wann sie in Discord gepostet wurde)."""
        s = next((s for s in self.sessions if s["id"] == session_id), None)
        if s is not None:
            s.update(fields)
            self._save()

    def delete(self, session_id: str) -> bool:
        before = len(self.sessions)
        self.sessions = [s for s in self.sessions if s["id"] != session_id]
        if self.current_id == session_id:
            self.current_id = None
        if len(self.sessions) != before:
            self._save()
            return True
        return False
