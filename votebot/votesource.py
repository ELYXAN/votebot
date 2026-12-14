"""Beta, Stufe 3: Woher kommt die Vote-Liste – Google Sheet oder Tallys eigene Liste?

``VoteSource`` steht im Bot an der Stelle von ``GoogleSheets`` (``bot.sheets``).
Alles, was die Abstimmung betrifft (Spieleliste fürs Matching, Votes verbuchen,
Rangliste, ``!info``, neue Spiele, „Spiel gespielt“), geht je nach Modus an

* ``"sheet"`` (Standard): das Google Sheet wie bisher, oder
* ``"tally"``: Tallys eigene Liste (``GameList``). Das Sheet ist dann nur noch
  Anzeige und wird über ``GameSync`` kurz nach jeder Änderung nachgezogen.

Alles andere (Trophy Hour, Vorschläge, Sicherungen des Sheets, ``spreadsheet``)
reicht ``VoteSource`` unverändert an ``GoogleSheets`` weiter.
"""
from __future__ import annotations

import asyncio
import time

from . import gamelist as G
from .logging_setup import get_logger

log = get_logger("votesource")

MODES = ("sheet", "tally")
# Überschriften, unter denen !info die Angaben aus Tallys Liste zeigt.
INFO_LABELS = (("platform", "Plattform"), ("duration", "Dauer"), ("difficulty", "Schwierigkeitsgrad"),
               ("notes", "Besonderheiten"), ("followups", "Folgeprojekte"))


def as_sheet_row(g: dict) -> tuple[list, list]:
    """(Kopfzeile, Zeile) im Aufbau eines Vote-Blatts für die Hall of Fame."""
    header = ["Votes", "Game", "Plattform", "Dauer", "Schwierigkeitsgrad", "Besonderheiten", "Folgeprojekte",
              "Cover", "Guide"]
    row = [int(g.get("votes") or 0), g["name"], "/".join(g.get("platforms") or []), g.get("duration") or "",
           g.get("difficulty") or "", g.get("notes") or "", g.get("followups") or "", g.get("cover") or "",
           g.get("guide") or ""]
    for h, v in (g.get("extra") or {}).items():
        header.append(h)
        row.append(v)
    return header, row


class VoteSource:
    _OWN = {"sheets", "gl", "on_change", "_mode_override", "switch_lock"}

    def __init__(self, sheets, gl: G.GameList | None = None) -> None:
        object.__setattr__(self, "sheets", sheets)
        object.__setattr__(self, "gl", gl)
        object.__setattr__(self, "on_change", None)       # z. B. GameSync.changed
        object.__setattr__(self, "_mode_override", None)
        # Schreibende Vote-Aufrufe und das Umschalten des Modus schließen sich aus:
        # sonst landet ein Vote, der während des Umschaltens kommt, auf der falschen Seite.
        object.__setattr__(self, "switch_lock", asyncio.Lock())

    # Alles Unbekannte ans Google Sheet weiterreichen
    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "sheets"), name)

    def __setattr__(self, name, value):
        if name in VoteSource._OWN:
            object.__setattr__(self, name, value)
        else:
            setattr(self.sheets, name, value)

    def __delattr__(self, name):
        if name in VoteSource._OWN:
            object.__delattr__(self, name)
        else:
            delattr(self.sheets, name)

    # --- Modus -------------------------------------------------------------------
    @property
    def mode(self) -> str:
        if self.gl is None:
            return "sheet"
        m = self.gl.data.get("vote_mode") or "sheet"
        return m if m in MODES else "sheet"

    @property
    def tally(self) -> bool:
        return self.mode == "tally" and self.gl is not None

    def _changed(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception as e:  # noqa: BLE001
                log.warning("Abgleich nach Änderung nicht angestoßen: %s", e)

    # --- Sheet-Modus: Tallys Liste mitführen ---------------------------------------
    # Zählt das Sheet, entfernt der Bot Spiele dort direkt (gespielt, Aufräumen). Steht
    # das Spiel auch in Tallys Liste, muss es dort ebenso verschwinden, sonst schreibt
    # der nächste Abgleich es als „fehlt im Sheet“ wieder hinein.
    def _mirror_played(self, game: str) -> None:
        if self.gl is None or not any(g["name"] == game for g in self.gl.games):
            return
        try:
            self.gl.take_played(game)
        except ValueError:
            pass

    def _mirror_restored(self, game: str) -> None:
        if self.gl is None or not any(p["name"] == game for p in self.gl.played):
            return
        try:
            self.gl.restore_played(game)
        except ValueError:
            pass

    def _mirror_removed(self, names: list[str]) -> None:
        if self.gl is None:
            return
        for name in names:
            g = next((x for x in self.gl.games if x["name"] == name), None)
            if g is not None:
                try:
                    self.gl.remove_game(g["id"])
                except (KeyError, ValueError):
                    pass

    # --- Verbindung --------------------------------------------------------------
    async def connect(self, cfg: dict) -> None:
        if not self.tally:
            return await self.sheets.connect(cfg)
        # Mit eigener Liste ist das Sheet nur noch für Trophy Hour, Vorschläge und
        # Hall of Fame nötig: ein Fehler hält den Bot nicht auf.
        if not (cfg.get("sheets") or {}).get("spreadsheet_id"):
            return None
        try:
            await self.sheets.connect(cfg)
        except Exception as e:  # noqa: BLE001
            log.warning("Google Sheets nicht erreichbar (%s). Votes zählt Tally trotzdem in seiner eigenen Liste.", e)
        return None

    @property
    def ready(self) -> bool:
        return bool(self.gl.games) if self.tally else self.sheets.ready

    # --- Spieleliste -------------------------------------------------------------
    @property
    def games_list(self) -> list[str]:
        if self.tally:
            return [g["name"] for g in self.gl.games if G._cell(g.get("name"))]
        return self.sheets.games_list

    @property
    def last_cache_update(self) -> float:
        return time.time() if self.tally else self.sheets.last_cache_update

    @property
    def details(self) -> dict:
        if not self.tally:
            return self.sheets.details
        out = {}
        for g in self.gl.games:
            info = {}
            for key, label in INFO_LABELS:
                v = "/".join(g.get("platforms") or []) if key == "platform" else (g.get(key) or "")
                if v:
                    info[label] = v
            info.update({k: v for k, v in (g.get("extra") or {}).items() if v})
            out[g["name"]] = info
        return out

    @property
    def issues(self) -> list:
        return [] if self.tally else self.sheets.issues

    @property
    def played_names(self) -> list[str]:
        names = list(getattr(self.sheets, "played_names", []) or [])
        if self.gl is not None:
            names += [p["name"] for p in self.gl.played if p["name"] not in names]
        return names

    async def update_games_cache(self) -> None:
        if not self.tally:
            await self.sheets.update_games_cache()

    async def get_standings(self, fresh: bool = False) -> list[dict]:
        if not self.tally:
            return await self.sheets.get_standings(fresh=fresh)
        return [{"rank": g["rank"], "votes": int(g.get("votes") or 0), "name": g["name"]}
                for g in G.ranked(self.gl.games)]

    # --- Schreiben -----------------------------------------------------------------
    async def _register_vote(self, match: str, weight: int) -> dict | None:
        if not self.tally:
            return await self.sheets.register_vote(match, weight)
        res = self.gl.vote(match, weight)
        if res is not None:
            self._changed()
        return res

    async def _add_games(self, games: list[dict]) -> dict:
        if not self.tally:
            return await self.sheets.add_games(games)
        from .matching import normalize
        known = {normalize(g["name"]): g["name"] for g in self.gl.games}
        added, existing = [], []
        for item in games:
            name = G._cell(item.get("name"))
            if not name:
                continue
            k = normalize(name)
            if k in known:
                if known[k] not in existing:
                    existing.append(known[k])
                continue
            fields = {}
            if item.get("system"):
                fields["platforms"] = item["system"]
            for src, dst in (("notes", "notes"), ("duration", "duration")):
                if item.get(src):
                    fields[dst] = item[src]
            self.gl.add_game(name, 0, **fields)
            known[k] = name
            added.append(name)
            log.info("Neues Spiel in Tallys Liste aufgenommen: %s", name)
        if added:
            self._changed()
        return {"added": added, "existing": existing}

    async def _cleanup(self) -> dict:
        if not self.tally:
            res = await self.sheets.cleanup()
            self._mirror_removed(res.get("removed") or [])
            return res
        return {"removed": []}

    async def _mark_played(self, game: str) -> dict:
        if not self.tally:
            res = await self.sheets.mark_played(game)
            self._mirror_played(game)
            return res
        g, rank, leader = self.gl.take_played(game)
        sheet = ""
        if self.sheets.ready:
            header, row = as_sheet_row(g)
            try:
                sheet = await self.sheets.append_played(header, row, rank)
            except Exception as e:  # noqa: BLE001
                log.warning("Hall of Fame nicht eingetragen (%s). Das Spiel ist trotzdem aus der Abstimmung.", e)
        self._changed()
        log.info("Spiel gespielt: %s (Platz #%d, %d Votes) aus Tallys Liste genommen.", game, rank, g.get("votes") or 0)
        return {"game": game, "votes": int(g.get("votes") or 0), "rank": rank,
                "new_leader": leader if rank == 1 else "", "sheet": sheet}

    async def _restore_played(self, game: str) -> dict:
        if not self.tally:
            res = await self.sheets.restore_played(game)
            self._mirror_restored(game)
            return res
        if any(G._key(g["name"]) == G._key(game) for g in self.gl.games):
            raise ValueError(f'"{game}" steht schon wieder in der Abstimmung.')
        fallback = None
        if self.sheets.ready:
            try:
                fallback = await self.sheets.take_played(game)
            except ValueError:
                fallback = None
            except Exception as e:  # noqa: BLE001
                log.warning("Eintrag in der Hall of Fame nicht entfernt: %s", e)
        res = self.gl.restore_played(game, fallback)
        self._changed()
        return res

    async def register_vote(self, match: str, weight: int) -> dict | None:
        async with self.switch_lock:
            return await self._register_vote(match, weight)

    async def add_games(self, games: list[dict]) -> dict:
        async with self.switch_lock:
            return await self._add_games(games)

    async def cleanup(self) -> dict:
        async with self.switch_lock:
            return await self._cleanup()

    async def mark_played(self, game: str) -> dict:
        async with self.switch_lock:
            return await self._mark_played(game)

    async def restore_played(self, game: str) -> dict:
        async with self.switch_lock:
            return await self._restore_played(game)
