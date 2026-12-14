"""Beta, Stufe 2: Tallys eigene Spieleliste in ein Google Sheet ausgeben.

Zwei Arten von Ziel:

* **Bestehendes Layout:** Tally schreibt in ein vorhandenes Blatt (z. B. „Daten“)
  und hält sich an dessen Spalten. Die Zuordnung (Spalte -> Feld) kommt aus
  der Erkennung von ``gamelist.guess_layout`` und ist im Dashboard änderbar.
  Formeln anderer Blätter, die dieses Blatt lesen, bleiben unberührt.
* **Vorlage:** Tally richtet in einer leeren, freigegebenen Tabelle ein fertig
  formatiertes Blatt „Vote-Liste“ ein (``setup_template``).

Der Abgleich (``plan`` + ``GameSync.run``) arbeitet in beide Richtungen:

* Zusatzangaben (Plattform, Dauer, Besonderheiten, ...), die im Sheet geändert
  wurden, übernimmt Tally. Erkannt wird das am Vergleich mit dem Stand, den
  Tally zuletzt geschrieben hat (``written``). Hat sich derselbe Wert auch in
  Tally geändert, gewinnt Tally und es gibt einen Hinweis.
* Spiele, die nur im Sheet stehen, nimmt Tally in seine Liste auf.
* Namen, Reihenfolge und alles andere schreibt Tally ins Sheet zurück. Spalten,
  die Tally nicht kennt („Ignorieren“), wandern mit ihrer Zeile mit.
* Votes: Ist das Ziel das Blatt, in das der Vote-Bot gerade zählt, kommen die
  Votes aus dem Sheet (dort landen die Votes aus dem Chat). Sonst schreibt
  Tally seine eigenen Votes hinein.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time

from . import config as cfg_mod
from . import gamelist as G
from .logging_setup import get_logger

log = get_logger("gamesync")

TEMPLATE_VERSION = 1
TEMPLATE_SHEET = "Vote-Liste"
TEMPLATE_COLUMNS = [("position", "Platz"), ("cover", "Cover"), ("name", "Spiel"), ("platform", "Plattform"),
                    ("votes", "Votes"), ("duration", "Dauer"), ("difficulty", "Schwierigkeit"),
                    ("notes", "Besonderheiten"), ("followups", "Folgeprojekte"), ("guide", "Guide")]
TEMPLATE_WIDTHS = [62, 96, 300, 110, 84, 84, 110, 280, 220, 120]
TEMPLATE_ROWS = 1000
AUTO_MINUTES = (5, 15, 30, 60)
LOOP_TICK = 5             # Sekunden
SYNC_ATTEMPTS = 3         # erneute Durchläufe, wenn sich die Liste während des Schreibens ändert
CHANGE_DELAY = 10         # Sekunden nach der ersten Änderung bis zum Abgleich (Tally-Modus)
# Felder, die Sheet und Tally abgleichen (Votes und Name bestimmt Tally).
DETAIL_FIELDS = ("platform", "duration", "notes", "difficulty", "followups", "cover", "guide")
_FORMULA_URL = re.compile(r"(?i)^=\s*(image|hyperlink)\s*\(")


# --- Werte vergleichbar machen ----------------------------------------------------
def game_value(game: dict, key: str) -> str:
    """Vergleichswert eines Felds in Tallys Liste. ``key``: Feld oder ``x:Überschrift``."""
    if key.startswith("x:"):
        return str((game.get("extra") or {}).get(key[2:], ""))
    if key == "platform":
        return "/".join(game.get("platforms") or [])
    return str(game.get(key) or "")


def sheet_value(key: str, raw) -> str:
    """Vergleichswert einer Zelle (gleiche Normalisierung wie beim Import)."""
    if G._blank(raw):
        return ""
    if key == "platform":
        return "/".join(G.parse_platforms(raw))
    if key == "cover":
        return G.parse_url(raw)
    if key == "guide":
        return G.parse_url(raw) or G._cell(raw)
    if key == "duration":
        return re.sub(r"^[^\w(<>~≈]+", "", G._cell(raw))
    return G._cell(raw)


def _keys(mapping: list[str], header: list) -> list[tuple[int, str]]:
    """(Spalte, Vergleichsschlüssel) für alle abgeglichenen Spalten."""
    out = []
    for i, f in enumerate(mapping):
        if f in DETAIL_FIELDS:
            out.append((i, f))
        elif f == "extra":
            h = G._cell(header[i]) if i < len(header) else ""
            out.append((i, "x:" + (h or f"Spalte {i + 1}")))
    return out


def set_value(game: dict, key: str, value: str) -> None:
    if key.startswith("x:"):
        extra = dict(game.get("extra") or {})
        if value:
            extra[key[2:]] = value
        else:
            extra.pop(key[2:], None)
        game["extra"] = extra
    elif key == "platform":
        game["platforms"] = G.parse_platforms(value)
    else:
        game[key] = value
        if key == "duration":
            game["hours"] = G.parse_hours(value) if value else None


# --- Abgleich planen (ohne Google, gut testbar) -------------------------------------
def _detect_renames(games: list[dict], new_games: list[dict], sheet_rows: dict, gone: set,
                    changes: list, take_votes: bool) -> None:
    """Ein im Sheet umbenanntes Spiel sieht aus wie „neues Spiel“ plus „Spiel fehlt
    im Sheet“. Ohne Erkennung stünde es danach doppelt da, mit doppelten Votes.
    Paare: fehlendes Spiel (stand beim letzten Abgleich im Sheet) und neues Spiel
    mit gleichen Votes; gibt es nur je eines, gilt das Paar auch so."""
    missing = [g for g in games if g not in new_games and G._key(g["name"]) not in sheet_rows
               and G._key(g["name"]) in gone]
    if not missing or not new_games:
        return
    for ng in list(new_games):
        same = [m for m in missing if int(m.get("votes") or 0) == int(ng.get("votes") or 0)]
        if len(same) != 1:
            same = missing if (len(missing) == 1 and len(new_games) == 1) else []
        if len(same) != 1:
            continue
        m = same[0]
        missing.remove(m)
        old = m["name"]
        m["name"] = ng["name"]
        if take_votes:          # Sheet zählt: dessen Votes gelten
            m["votes"] = int(ng.get("votes") or 0)
        for key in ("platforms", "duration", "hours", "notes", "difficulty", "followups", "cover", "guide"):
            if ng.get(key) and not m.get(key):
                m[key] = ng[key]
        m["updated"] = time.time()
        games.remove(ng)
        new_games.remove(ng)
        changes.append({"name": m["name"], "field": "name", "from": old, "to": m["name"]})


def plan(rows: list[list], formulas: list[list], header_row: int, mapping: list[str], games: list[dict],
         written: dict, take_votes: bool, written_names: list[str] | tuple = ()) -> dict:
    """Vergleicht Sheet und Tally und berechnet, was passiert.

    ``rows``/``formulas``: das Blatt (Werte bzw. Formeln), ``header_row``: Index
    der Kopfzeile. ``written``: {game_id: {schlüssel: wert}} vom letzten
    Abgleich, ``written_names``: Namen (``_key``), die damals im Sheet standen.
    Fehlt ein solches Spiel jetzt in Tally, wurde es dort gelöscht und fällt
    auch aus dem Sheet (``removed``). Rückgabe: ``changes`` (aus dem Sheet übernommen), ``conflicts``,
    ``new_games``, ``votes`` (aus dem Sheet übernommene Votes), ``readded``
    (Spiele, die im Sheet fehlten) und ``games`` (neuer Stand in Tally, Kopien)."""
    header = rows[header_row] if 0 <= header_row < len(rows) else []
    keys = _keys(mapping, header)
    name_col = mapping.index("name")
    votes_col = mapping.index("votes") if "votes" in mapping else None
    games = [json.loads(json.dumps(g)) for g in games]
    by_key = {G._key(g["name"]): g for g in games}
    sheet_rows: dict[str, dict] = {}
    new_games, changes, conflicts, votes, removed = [], [], [], [], []
    gone = set(written_names)
    seen: set[str] = set()
    for n, r in enumerate(rows[header_row + 1:], start=header_row + 2):
        name = G._cell(r[name_col]) if name_col < len(r) else ""
        if G._blank(name) or name.startswith("="):
            continue
        k = G._key(name)
        if k in seen:
            continue
        seen.add(k)
        f = formulas[n - 1] if n - 1 < len(formulas) else []
        sheet_rows[k] = {"line": n, "row": r, "formulas": f}
        g = by_key.get(k)
        if g is None and k in gone:
            removed.append(name)
            del sheet_rows[k]
            continue
        if g is None:
            v, _ = G.parse_votes(r[votes_col]) if votes_col is not None and votes_col < len(r) else (0, False)
            ng = {"id": G._new_id(), "name": name, "votes": v, "platforms": [], "duration": "", "hours": None,
                  "notes": "", "difficulty": "", "followups": "", "cover": "", "guide": "", "extra": {},
                  "added": time.time(), "updated": time.time()}
            for i, key in keys:
                raw = (f[i] if i < len(f) and isinstance(f[i], str) and _FORMULA_URL.match(f[i]) else
                       (r[i] if i < len(r) else ""))
                val = sheet_value(key, raw)
                if val:
                    set_value(ng, key, val)
            new_games.append(ng)
            games.append(ng)
            by_key[k] = ng
            continue
        if take_votes and votes_col is not None:
            v, _ = G.parse_votes(r[votes_col]) if votes_col < len(r) else (0, False)
            if v != int(g.get("votes") or 0):
                votes.append({"name": g["name"], "from": int(g.get("votes") or 0), "to": v})
                g["votes"] = v
        last = written.get(g["id"], {})
        for i, key in keys:
            raw = (f[i] if i < len(f) and isinstance(f[i], str) and _FORMULA_URL.match(f[i]) else
                   (r[i] if i < len(r) else ""))
            sv, tv = sheet_value(key, raw), game_value(g, key)
            if sv == tv:
                continue
            if key not in last:
                # Noch nie geschrieben (erster Abgleich): Tally hat die Liste gerade aus
                # einer Quelle übernommen, das Sheet kann aber neuer sein -> Sheet-Wert
                # nur übernehmen, wenn Tally leer ist.
                if not tv and sv:
                    set_value(g, key, sv)
                    changes.append({"name": g["name"], "field": key, "from": tv, "to": sv})
                else:
                    conflicts.append({"name": g["name"], "field": key, "sheet": sv, "tally": tv, "first": True})
                continue
            sheet_changed, tally_changed = sv != last[key], tv != last[key]
            if sheet_changed and not tally_changed:
                set_value(g, key, sv)
                changes.append({"name": g["name"], "field": key, "from": tv, "to": sv})
            elif sheet_changed and tally_changed:
                conflicts.append({"name": g["name"], "field": key, "sheet": sv, "tally": tv})
    _detect_renames(games, new_games, sheet_rows, gone, changes, take_votes)
    readded = [g["name"] for g in games if G._key(g["name"]) not in sheet_rows]
    return {"changes": changes, "conflicts": conflicts, "new_games": new_games, "votes": votes,
            "readded": readded, "removed": removed, "games": games, "sheet_rows": sheet_rows, "keys": keys}


def build_rows(games: list[dict], mapping: list[str], header: list, sheet_rows: dict,
               image_cover: bool = False) -> tuple[list[list], set[int]]:
    """Datenzeilen fürs Sheet in der Spaltenfolge von ``mapping``, sortiert nach
    Votes. Rückgabe: (Zeilen, Spalten mit Formeln). ``image_cover``: Cover immer
    als Bild (=IMAGE), z. B. in der Vorlage. Unbekannte Spalten
    („Ignorieren“) behalten den Inhalt der bisherigen Zeile dieses Spiels."""
    width = len(mapping)
    formula_cols: set[int] = set()
    # Spalten, in denen bisher Bild-/Link-Formeln standen, bleiben Formeln.
    url_formula_cols = {i for i in range(width)
                        if any(i < len(s["formulas"]) and isinstance(s["formulas"][i], str)
                               and _FORMULA_URL.match(s["formulas"][i]) for s in sheet_rows.values())}
    if image_cover and "cover" in mapping:
        url_formula_cols.add(mapping.index("cover"))
    out = []
    for g in G.ranked(games):
        old = sheet_rows.get(G._key(g["name"]))
        row: list = []
        for i, f in enumerate(mapping):
            prev_f = old["formulas"][i] if old and i < len(old["formulas"]) else ""
            prev_v = old["row"][i] if old and i < len(old["row"]) else ""
            if f == "name":
                v = g["name"]
            elif f == "votes":
                v = int(g.get("votes") or 0)
            elif f == "position":
                v = g["rank"]
            elif f == "platform":
                v = "/".join(g.get("platforms") or [])
            elif f == "extra":
                h = G._cell(header[i]) if i < len(header) else ""
                v = (g.get("extra") or {}).get(h or f"Spalte {i + 1}", "")
            elif f in DETAIL_FIELDS:
                v = g.get(f) or ""
                if f in ("cover", "guide") and v and i in url_formula_cols and G._URL.fullmatch(v):
                    # bisherige Formel behalten, wenn sie dieselbe Adresse enthält
                    v = prev_f if isinstance(prev_f, str) and v in prev_f else (
                        f'=IMAGE("{v}")' if f == "cover" else f'=HYPERLINK("{v}")')
            else:   # skip: Inhalt wandert mit der Zeile
                v = prev_f if isinstance(prev_f, str) and prev_f.startswith("=") else prev_v
            if isinstance(v, str) and v.startswith("="):
                formula_cols.add(i)
            row.append(v)
        out.append(row)
    return out, formula_cols


def written_state(games: list[dict], keys: list[tuple[int, str]]) -> dict:
    return {g["id"]: {k: game_value(g, k) for _i, k in keys} for g in games}


# --- Google ---------------------------------------------------------------------------
def _client(cfg: dict):
    import gspread
    from google.oauth2.service_account import Credentials

    from .sheets import SCOPES
    path = cfg_mod.service_account_path(cfg)
    if not path or not os.path.isfile(path):
        raise ValueError("Für Google Sheets fehlt der Zugang (Einrichtung → Google Sheet).")
    client = gspread.authorize(Credentials.from_service_account_file(path, scopes=SCOPES))
    client.http_client.set_timeout(30)
    return client


def _open(cfg: dict, url: str):
    import gspread

    from .sheets import extract_spreadsheet_id
    sid = extract_spreadsheet_id(url)
    if not sid:
        raise ValueError("Kein Google Sheet angegeben.")
    try:
        return _client(cfg).open_by_key(sid)
    except gspread.exceptions.SpreadsheetNotFound as e:
        raise ValueError("Dieses Google Sheet gibt es nicht oder Tally hat keinen Zugriff.") from e
    except gspread.exceptions.APIError as e:
        if "403" in str(e) or "PERMISSION" in str(e).upper():
            raise ValueError("Tally hat keinen Zugriff auf diese Tabelle. Gib sie für die Dienstkonto-Adresse "
                             "als Bearbeiter frei.") from e
        raise ValueError(f"Google Sheets: {e}") from e


def _rgb(hex_color: str) -> dict:
    h = hex_color.lstrip("#")
    return {"red": int(h[0:2], 16) / 255, "green": int(h[2:4], 16) / 255, "blue": int(h[4:6], 16) / 255}


def template_requests(sheet_id: int) -> list[dict]:
    """Formatierung der Vorlage (Sheets-API batchUpdate)."""
    ncol = len(TEMPLATE_COLUMNS)
    rng = lambda r0, r1, c0=0, c1=ncol: {"sheetId": sheet_id, "startRowIndex": r0, "endRowIndex": r1,  # noqa: E731
                                         "startColumnIndex": c0, "endColumnIndex": c1}
    col = {f: i for i, (f, _h) in enumerate(TEMPLATE_COLUMNS)}
    reqs = [
        {"updateSheetProperties": {"properties": {"sheetId": sheet_id, "title": TEMPLATE_SHEET,
                                                  "gridProperties": {"frozenRowCount": 1, "rowCount": TEMPLATE_ROWS,
                                                                     "columnCount": ncol}},
                                   "fields": "title,gridProperties.frozenRowCount,gridProperties.rowCount,gridProperties.columnCount"}},
        {"repeatCell": {"range": rng(0, 1), "cell": {"userEnteredFormat": {
            "backgroundColor": _rgb("#2b2350"), "horizontalAlignment": "CENTER", "verticalAlignment": "MIDDLE",
            "textFormat": {"bold": True, "fontSize": 11, "foregroundColor": _rgb("#ffffff")}}},
            "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,textFormat)"}},
        {"repeatCell": {"range": rng(1, TEMPLATE_ROWS), "cell": {"userEnteredFormat": {
            "verticalAlignment": "MIDDLE", "wrapStrategy": "WRAP", "textFormat": {"fontSize": 10}}},
            "fields": "userEnteredFormat(verticalAlignment,wrapStrategy,textFormat)"}},
        {"updateDimensionProperties": {"range": {"sheetId": sheet_id, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
                                       "properties": {"pixelSize": 36}, "fields": "pixelSize"}},
        {"updateDimensionProperties": {"range": {"sheetId": sheet_id, "dimension": "ROWS", "startIndex": 1,
                                                 "endIndex": TEMPLATE_ROWS},
                                       "properties": {"pixelSize": 64}, "fields": "pixelSize"}},
        {"addBanding": {"bandedRange": {"range": rng(0, TEMPLATE_ROWS), "rowProperties": {
            "headerColor": _rgb("#2b2350"), "firstBandColor": _rgb("#ffffff"), "secondBandColor": _rgb("#f3f1fb")}}}},
    ]
    for i, w in enumerate(TEMPLATE_WIDTHS):
        reqs.append({"updateDimensionProperties": {
            "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
            "properties": {"pixelSize": w}, "fields": "pixelSize"}})
    for f in ("position", "votes", "platform", "duration", "difficulty"):
        reqs.append({"repeatCell": {"range": rng(1, TEMPLATE_ROWS, col[f], col[f] + 1),
                                    "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                                    "fields": "userEnteredFormat.horizontalAlignment"}})
    for f in ("position", "votes", "name"):
        reqs.append({"repeatCell": {"range": rng(1, TEMPLATE_ROWS, col[f], col[f] + 1),
                                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                                    "fields": "userEnteredFormat.textFormat.bold"}})
    # Platz 1–3 in Gold, Silber, Bronze
    for place, color in ((1, "#ffe9a8"), (2, "#e6e8ee"), (3, "#f6d6bd")):
        reqs.append({"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [rng(1, TEMPLATE_ROWS)],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f"=$A2={place}"}]},
                            "format": {"backgroundColor": _rgb(color)}}}}})
    return reqs


def setup_template(cfg: dict, url: str) -> dict:
    """Richtet in einer leeren Tabelle das Blatt „Vote-Liste“ ein. Blockierend.
    Wirft ``ValueError``, wenn die Tabelle schon Inhalte hat (außer einer
    früheren Tally-Vorlage)."""
    ss = _open(cfg, url)
    sheets = ss.worksheets()
    header = [h for _f, h in TEMPLATE_COLUMNS]
    ws = next((w for w in sheets if w.title == TEMPLATE_SHEET), None)
    fresh = ws is None
    if fresh:
        ws = sheets[0]
        first = ws.get("A1:Z20")
        if any(G._cell(c) for r in first for c in r):
            raise ValueError("Die Tabelle ist nicht leer. Lege für die Vorlage ein neues, leeres Google Sheet an "
                             "und gib sie frei. So überschreibt Tally nichts von dir.")
    else:
        got = (ws.get("A1:Z1") or [[]])[0]
        if [G._cell(c) for c in got[:len(header)]] != header:
            raise ValueError(f"Das Blatt „{TEMPLATE_SHEET}“ hat nicht den Aufbau der Tally-Vorlage.")
    ws.update(range_name="A1", values=[header])
    if fresh:
        ss.batch_update({"requests": template_requests(ws.id)})
    return {"url": url, "spreadsheet_id": ss.id, "sheet": TEMPLATE_SHEET, "title": ss.title, "mode": "template",
            "header_row": 0, "mapping": [f for f, _h in TEMPLATE_COLUMNS], "template_version": TEMPLATE_VERSION}


def read_sheet(cfg: dict, url: str, sheet: str) -> tuple[object, list[list], list[list]]:
    """(Arbeitsblatt, Werte, Formeln). Blockierend."""
    ss = _open(cfg, url)
    ws = next((w for w in ss.worksheets() if w.title == sheet), None)
    if ws is None:
        raise ValueError(f"Das Blatt „{sheet}“ gibt es in der Tabelle nicht mehr.")
    values = ws.get("A1:AN", value_render_option="UNFORMATTED_VALUE")
    formulas = ws.get("A1:AN", value_render_option="FORMULA")
    return ws, [list(r) for r in values], [list(r) for r in formulas]


def write_sheet(ws, header_row: int, out_rows: list[list], formula_cols: set[int], old_count: int, width: int) -> None:
    """Datenzeilen ab der Zeile unter der Kopfzeile schreiben, Reste darunter leeren."""
    import gspread
    start = header_row + 2                      # 1-basiert
    block = [list(r) + [""] * (width - len(r)) for r in out_rows]
    block += [[""] * width for _ in range(max(old_count - len(out_rows), 0))]
    if not block:
        return
    end = gspread.utils.rowcol_to_a1(start + len(block) - 1, width)
    raw = [[("" if j in formula_cols else v) for j, v in enumerate(r)] for r in block]
    ws.update(range_name=f"A{start}:{end}", values=raw, value_input_option="RAW")
    if formula_cols:
        data = []
        for j in sorted(formula_cols):
            a = gspread.utils.rowcol_to_a1(start, j + 1)
            b = gspread.utils.rowcol_to_a1(start + len(block) - 1, j + 1)
            data.append({"range": f"{a}:{b}", "values": [[r[j]] for r in block]})
        ws.batch_update(data, value_input_option="USER_ENTERED")


# --- Ablauf ------------------------------------------------------------------------------
class GameSync:
    """Abgleich zwischen ``GameList`` und dem eingestellten Ziel-Sheet.

    Einstellungen liegen in ``games.json`` unter ``output``:
    ``{url, spreadsheet_id, sheet, title, mode, header_row, mapping, auto, auto_minutes,
    template_version, last_sync, last_result, written}``."""

    def __init__(self, cfg: dict, gl: G.GameList, vote_sheets=None) -> None:
        self.cfg = cfg
        self.gl = gl
        self.vote_sheets = vote_sheets          # GoogleSheets des Vote-Bots (oder None)
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self.running = False
        self.error = ""
        self._dirty = 0.0          # Zeitpunkt der letzten Änderung, die noch nicht im Sheet ist

    def changed(self) -> None:
        """Tallys Liste hat sich geändert (Vote, neues Spiel, ...): bald abgleichen."""
        if self.output:
            self._dirty = self._dirty or time.time()

    @property
    def tally_mode(self) -> bool:
        return (self.gl.data.get("vote_mode") or "sheet") == "tally"

    @property
    def output(self) -> dict | None:
        return self.gl.data.get("output")

    def set_output(self, out: dict | None) -> None:
        with self.gl._lock:
            self.gl.data["output"] = out
            self.gl._save()

    def is_vote_sheet(self, out: dict | None = None) -> bool:
        """Zählt der Vote-Bot gerade in genau dieses Blatt?"""
        out = out or self.output or {}
        vs = self.vote_sheets
        ws = getattr(vs, "worksheet", None) if vs else None
        ss = getattr(vs, "spreadsheet", None) if vs else None
        if not ws or not ss:
            from .sheets import extract_spreadsheet_id
            sid = extract_spreadsheet_id((self.cfg.get("sheets") or {}).get("spreadsheet_id", ""))
            return bool(sid) and sid == out.get("spreadsheet_id") and int(
                (self.cfg.get("sheets") or {}).get("worksheet_index", 0)) == out.get("sheet_index", -1)
        return ss.id == out.get("spreadsheet_id") and ws.title == out.get("sheet")

    def status(self) -> dict:
        out = dict(self.output or {})
        out.pop("written", None)
        out.pop("written_names", None)
        return {"output": out or None, "running": self.running, "error": self.error,
                "vote_sheet": bool(out) and self.is_vote_sheet(), "auto_minutes": list(AUTO_MINUTES),
                "tally_mode": self.tally_mode, "pending": bool(self._dirty)}

    async def run(self, dry: bool = False) -> dict:
        """Ein Abgleich. ``dry=True``: nur berechnen, nichts schreiben."""
        out = self.output
        if not out:
            raise ValueError("Es ist noch kein Ziel-Sheet eingerichtet.")
        async with self._lock:
            self.running = True
            try:
                # Votes aus dem Sheet nur, solange der Vote-Bot dort zählt (nicht im Tally-Modus)
                take_votes = self.is_vote_sheet(out) and not self.tally_mode
                started = time.time()
                vote_lock = self.vote_sheets._lock if (take_votes and self.vote_sheets) else None
                for _attempt in range(SYNC_ATTEMPTS):
                    if vote_lock:
                        async with vote_lock:
                            res = await self._run(out, dry, take_votes)
                    else:
                        res = await self._run(out, dry, take_votes)
                    if not res.get("stale"):
                        break
                    out = self.output or out
                else:
                    # Liste ändert sich ständig (Vote-Schub): bald noch einmal versuchen
                    self._dirty = time.time()
                self.error = ""
                if not dry and self._dirty and self._dirty <= started:
                    self._dirty = 0.0
                return res
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
                if not dry:
                    log.warning("Abgleich der Vote-Liste fehlgeschlagen: %s", e)
                raise
            finally:
                self.running = False

    async def _run(self, out: dict, dry: bool, take_votes: bool) -> dict:
        ws, rows, formulas = await asyncio.to_thread(read_sheet, self.cfg, out["url"], out["sheet"])
        hr = int(out.get("header_row") or 0)
        mapping = list(out["mapping"])
        width = max([len(mapping)] + [len(r) for r in rows[hr:hr + 1]])
        mapping = (mapping + ["skip"] * width)[:width]
        header = rows[hr] if hr < len(rows) else []
        rev = self.gl.rev   # Stand, auf dem der Plan beruht (kein await bis zum plan-Aufruf)
        planned = [G._key(g["name"]) for g in self.gl.games]
        p = plan(rows, formulas, hr, mapping, self.gl.games, out.get("written") or {}, take_votes,
                 out.get("written_names") or ())
        out_rows, fcols = build_rows(p["games"], mapping, header, p["sheet_rows"],
                                     image_cover=out.get("mode") == "template")
        old_count = sum(1 for r in rows[hr + 1:]) if len(rows) > hr else 0
        summary = {"changes": p["changes"], "conflicts": p["conflicts"], "votes": p["votes"],
                   "new_games": [g["name"] for g in p["new_games"]], "readded": p["readded"], "removed": p["removed"],
                   "rows": len(out_rows), "take_votes": take_votes, "at": time.time()}
        if dry:
            return summary
        if not out.get("last_sync"):
            self._backup_sheet(out, rows)
        await asyncio.to_thread(write_sheet, ws, hr, out_rows, fcols, old_count, width)
        # Tallys Liste auf den abgeglichenen Stand bringen und merken, was geschrieben wurde.
        # Hat sich die Liste während des Schreibens geändert (Vote, Bearbeitung, gespielt),
        # wäre der Plan veraltet: nichts übernehmen, ``written`` bleibt alt, damit der
        # nächste Durchlauf Sheet- und Tally-Änderungen wieder richtig erkennt.
        with self.gl._lock:
            if self.gl.rev != rev:
                summary["stale"] = True
                # Diese Spiele aus Tally stehen jetzt im Sheet. Verschwinden sie inzwischen
                # aus Tally (gespielt, gelöscht), muss der nächste Durchlauf sie entfernen.
                o = self.gl.data.get("output") or {}
                o["written_names"] = sorted(set(o.get("written_names") or ()) | set(planned))
                self.gl.data["output"] = o
                self.gl._save()
        if summary.get("stale"):
            log.info("Vote-Liste hat sich während des Abgleichs geändert - gleiche erneut ab.")
            return summary
        with self.gl._lock:
            touched = {c["name"] for c in p["changes"]} | {v["name"] for v in p["votes"]}
            for g in p["games"]:
                if g["name"] in touched:
                    g["updated"] = time.time()
            self.gl.data["games"] = p["games"]
            o = self.gl.data.get("output") or {}
            o["written"] = written_state(p["games"], p["keys"])
            o["written_names"] = [G._key(g["name"]) for g in p["games"]]
            o["last_sync"] = time.time()
            o["last_result"] = {k: (len(v) if isinstance(v, list) else v) for k, v in summary.items()}
            self.gl.data["output"] = o
            self.gl._save()
        if take_votes and self.vote_sheets and (p["new_games"] or p["readded"]):
            try:
                await self.vote_sheets.update_games_cache()
            except Exception as e:  # noqa: BLE001
                log.warning("Spiele-Cache nach dem Abgleich nicht aktualisiert: %s", e)
        log.info("Vote-Liste abgeglichen (%s): %d Spiele geschrieben, %d Änderungen aus dem Sheet, %d neue Spiele.",
                 out.get("title") or out["sheet"], len(out_rows), len(p["changes"]), len(p["new_games"]))
        return summary

    def _backup_sheet(self, out: dict, rows: list[list]) -> None:
        """Vor dem ersten Schreiben: Blatt im Datenordner sichern."""
        d = os.path.join(self.gl.data_dir or cfg_mod.DATA_DIR, G.SNAP_DIR)
        os.makedirs(d, exist_ok=True)
        name = f"sheet-{time.strftime('%Y%m%d-%H%M%S')}-vor-erstem-abgleich.json"
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            json.dump({"url": out.get("url"), "sheet": out.get("sheet"), "rows": rows}, f, ensure_ascii=False)
        log.info("Ziel-Sheet vor dem ersten Abgleich gesichert: %s", name)

    # Automatischer Abgleich
    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(LOOP_TICK)
            out = self.output
            if not out or self.running:
                continue
            now = time.time()
            # Tally zählt selbst: Änderungen kurz danach ins Sheet (Votes kommen oft in Schüben)
            due = self.tally_mode and self._dirty and now - self._dirty >= CHANGE_DELAY
            if not due and out.get("auto"):
                due = now - float(out.get("last_sync") or 0) >= int(out.get("auto_minutes") or 15) * 60
            if not due:
                continue
            try:
                await self.run()
            except Exception:  # noqa: BLE001
                pass   # Fehler steht in self.error und im Log
