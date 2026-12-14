"""Eigene Spieleliste von Tally (Beta).

Bisher ist das Google Sheet Datenspeicher und Anzeige zugleich. Diese Liste
liegt in Tallys Datenordner (``games.json``) und soll später die Hauptquelle
werden; das Sheet wird dann nur noch daraus befüllt.

Stufe 1 (dieses Modul): Liste aus einem Google Sheet, einer Excel-/CSV-Datei
oder eingefügtem Text übernehmen. Der Ablauf:

1. ``parse_*`` macht aus der Quelle eine rohe Tabelle (Liste von Zeilen).
2. ``guess_layout`` findet die Kopfzeile und ordnet jeder Spalte eine Bedeutung
   zu (``FIELDS``), erst nach Überschrift, sonst nach Inhalt.
3. ``normalize`` baut daraus einheitliche Spiele-Einträge und sammelt Hinweise
   (doppelte Spiele, Votes als Text, ...).
4. ``GameList.replace`` speichert das Ergebnis; vorher wird der alte Stand
   gesichert.

Votes laufen in Stufe 1 weiter nur über das Sheet; die Liste hier wird vom
Stream nicht verändert.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import threading
import time
import uuid
import zipfile
from xml.etree import ElementTree as ET

from . import config as cfg_mod
from .logging_setup import get_logger

log = get_logger("gamelist")

FILE_NAME = "games.json"
SNAP_DIR = "gamelist_backups"
SNAP_KEEP = 30
VERSION = 1
MAX_ROWS = 5000          # mehr Zeilen nimmt der Import nicht an
MAX_COLS = 40
MAX_TEXT = 2_000_000     # Zeichen bei „Text einfügen“
MAX_FILE = 20 * 1024 * 1024

# Bedeutung einer Spalte. Reihenfolge = Anzeige in der Auswahl.
FIELDS = {
    "name": "Spielname",
    "votes": "Votes",
    "platform": "Plattform",
    "duration": "Dauer",
    "notes": "Besonderheiten",
    "difficulty": "Schwierigkeitsgrad",
    "followups": "Folgeprojekte",
    "cover": "Cover",
    "guide": "Guide",
    "position": "Platz (wird neu berechnet)",
    "extra": "Zusatzspalte",
    "skip": "Ignorieren",
}
# Felder, die höchstens eine Spalte haben dürfen.
SINGLE = ("name", "votes", "platform", "duration", "notes", "difficulty", "followups", "cover", "guide", "position")
# Textfelder eines Spiels, die man bearbeiten kann.
TEXT_FIELDS = ("duration", "notes", "difficulty", "followups", "cover", "guide")

HEADER_WORDS = {
    "name": ("game", "games", "spiel", "spiele", "spielname", "name", "titel", "title", "spieltitel"),
    "votes": ("votes", "vote", "stimmen", "punkte", "anzahl", "votes gesamt", "anzahl votes"),
    "platform": ("system", "plattform", "platform", "plattformen", "konsole", "konsolen"),
    "duration": ("dauer", "spielzeit", "länge", "laenge", "duration", "stunden", "zeit", "spieldauer",
                 "platin dauer", "platindauer"),
    "notes": ("besonderheiten", "besonderheit", "notizen", "anmerkungen", "anmerkung", "hinweise", "hinweis",
              "notes", "kommentar", "info"),
    "difficulty": ("schwierigkeitsgrad", "schwierigkeit", "difficulty", "level", "schwierigkeitsstufe"),
    "followups": ("folgeprojekte", "folgeprojekt", "dlc", "dlcs"),
    "cover": ("cover", "bild", "image", "coverbild"),
    "guide": ("guide", "anleitung", "roadmap", "trophy guide", "trophäen guide", "link"),
    "position": ("positon", "position", "platz", "rang", "pos", "#", "nr", "nr.", "nummer"),
}
EMPTY_VALUES = ("", "-", "–", "—", "/", "n/a", "#n/a", "none")


# --- Hilfen -----------------------------------------------------------------
def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s+", " ", str(v)).strip()


def _blank(v) -> bool:
    return _cell(v).casefold() in EMPTY_VALUES


def _key(name: str) -> str:
    return re.sub(r"\s+", " ", str(name or "")).strip().casefold()


def _header_field(text) -> str | None:
    # Emojis und Zeichen davor/danach weg: „🎮 Spiel“, „Votes:“, „💀Difficulty“
    t = re.sub(r"^[^\w#]+|[^\w.#%]+$", "", _cell(text).casefold())
    for field, words in HEADER_WORDS.items():
        if t in words:
            return field
    return None


def parse_votes(v) -> tuple[int, bool]:
    """Votes als ganze Zahl. Zweiter Wert: ``True``, wenn der Wert erst
    umgewandelt werden musste (Text, Komma, Tausenderpunkt ...)."""
    if isinstance(v, bool):
        return 0, True
    if isinstance(v, int):
        return max(v, 0), v < 0
    if isinstance(v, float):
        return max(int(round(v)), 0), not v.is_integer() or v < 0
    s = _cell(v)
    if not s or s in EMPTY_VALUES:
        return 0, False
    t = s.replace(" ", "")
    if re.fullmatch(r"\d+", t):
        return int(t), False
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", t):          # 1.234 / 1,234
        return int(re.sub(r"[.,]", "", t)), True
    m = re.fullmatch(r"(-?\d+)(?:[.,](\d+))?", t)
    if m:
        n = int(m.group(1)) + (1 if m.group(2) and int(m.group(2)[0]) >= 5 else 0)
        return max(n, 0), True
    m = re.search(r"\d+", t)
    return (int(m.group(0)), True) if m else (0, True)


_PLAT_ALIASES = {
    "vita": "PS Vita", "psvita": "PS Vita", "psv": "PS Vita",
    "psvr": "PS VR", "vr": "PS VR", "psvr2": "PS VR2", "vr2": "PS VR2",
    "pc": "PC", "steam": "PC", "switch": "Switch", "xbox": "Xbox", "psp": "PSP",
}


def parse_platforms(v) -> list[str]:
    """„PS4/5“ -> ["PS4", "PS5"], „PlayStation 4 & PS5“ -> ["PS4", "PS5"]."""
    s = _cell(v)
    if _blank(s):
        return []
    s = re.sub(r"(?i)playstation\s*", "PS", s)
    out: list[str] = []
    last_ps = False
    for tok in re.split(r"\s*(?:/|,|;|&|\+|\||\bund\b|\band\b)\s*", s):
        t = tok.strip()
        if not t:
            continue
        compact = re.sub(r"[\s\-_]", "", t).casefold()
        m = re.fullmatch(r"ps(\d)(pro)?", compact)
        if m:
            name, last_ps = f"PS{m.group(1)}", True
        elif re.fullmatch(r"\d", compact) and last_ps:       # „PS4/5“
            name = f"PS{compact}"
        elif compact in _PLAT_ALIASES:
            name, last_ps = _PLAT_ALIASES[compact], compact.startswith("ps")
        else:
            name, last_ps = t, False
        if name not in out:
            out.append(name)
    return out


def parse_hours(v) -> float | None:
    """Erste Zahl aus „15h“, „ca. 20-25 Std.“, „12,5“. Bereiche: Mittelwert."""
    s = _cell(v).replace(",", ".")
    nums = re.findall(r"\d+(?:\.\d+)?", s)
    if not nums:
        return None
    if len(nums) >= 2 and re.search(r"\d\s*[-–]\s*\d", s):
        h = (float(nums[0]) + float(nums[1])) / 2
    else:
        h = float(nums[0])
    if re.search(r"(?i)\bmin", s) and not re.search(r"(?i)\b(h|std|stunde)", s):
        h = h / 60
    return round(h, 1)


_URL = re.compile(r"https?://[^\s\"')]+", re.I)


def parse_url(v) -> str:
    """URL aus einem Wert oder einer Formel wie =IMAGE("…") / =HYPERLINK("…")."""
    m = _URL.search(_cell(v))
    return m.group(0) if m else ""


# --- Quellen -> rohe Tabelle --------------------------------------------------
def _trim(rows: list[list]) -> list[list]:
    """Leere Zeilen am Ende, leere Spalten rechts entfernen, Größe begrenzen."""
    rows = [[_cell(c) if not isinstance(c, (int, float)) or isinstance(c, bool) else c for c in r[:MAX_COLS]]
            for r in rows[:MAX_ROWS + 20]]
    width = 0
    for r in rows:
        for i in range(len(r) - 1, -1, -1):
            if _cell(r[i]):
                width = max(width, i + 1)
                break
    rows = [list(r[:width]) + [""] * (width - len(r[:width])) for r in rows]
    while rows and not any(_cell(c) for c in rows[-1]):
        rows.pop()
    return rows


def parse_csv(data: bytes) -> list[list]:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:20000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
    except csv.Error:
        class dialect(csv.excel):  # noqa: N801
            delimiter = ";" if sample.count(";") > sample.count(",") else ","
    return _trim(list(csv.reader(io.StringIO(text), dialect)))


_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "pr": "http://schemas.openxmlformats.org/package/2006/relationships"}


def _col_index(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def xlsx_sheets(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        return [s.get("name") for s in wb.find("m:sheets", _NS)]


def parse_xlsx(data: bytes, sheet: str | None = None) -> list[list]:
    """Liest ein Tabellenblatt einer .xlsx-Datei (ohne Zusatzpaket)."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        sheets = list(wb.find("m:sheets", _NS))
        chosen = next((s for s in sheets if s.get("name") == sheet), sheets[0])
        rid = chosen.get(f"{{{_NS['r']}}}id")
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = next(r.get("Target") for r in rels if r.get("Id") == rid)
        path = target.lstrip("/") if target.startswith("/") else "xl/" + target
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", _NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
        root = ET.fromstring(z.read(path))
    rows: list[list] = []
    for row in root.iter(f"{{{_NS['m']}}}row"):
        idx = int(row.get("r", len(rows) + 1)) - 1
        if idx >= MAX_ROWS + 20:
            break
        while len(rows) < idx:
            rows.append([])
        cells: list = []
        for c in row.findall("m:c", _NS):
            ci = _col_index(c.get("r")) if c.get("r") else len(cells)
            if ci >= MAX_COLS:
                continue
            t, v = c.get("t"), c.find("m:v", _NS)
            if t == "s" and v is not None:
                val = shared[int(v.text)] if int(v.text) < len(shared) else ""
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(f"{{{_NS['m']}}}t"))
            elif t == "b" and v is not None:
                val = v.text == "1"
            elif v is not None and v.text is not None:
                val = v.text
                if t not in ("str", "e"):
                    try:
                        f = float(val)
                        val = int(f) if f.is_integer() else f
                    except ValueError:
                        pass
            else:
                f = c.find("m:f", _NS)          # Formel ohne gespeichertes Ergebnis
                val = ("=" + f.text) if f is not None and f.text else ""
            while len(cells) < ci:
                cells.append("")
            cells.append(val)
        rows.append(cells)
    return _trim(rows)


def parse_file(name: str, data: bytes, sheet: str | None = None) -> tuple[list[list], list[str]]:
    """Datei nach Endung lesen. Rückgabe: (Tabelle, Blattnamen)."""
    if len(data) > MAX_FILE:
        raise ValueError("Die Datei ist zu groß (höchstens 20 MB).")
    low = (name or "").lower()
    if low.endswith((".xlsx", ".xlsm")) or data[:2] == b"PK":
        try:
            return parse_xlsx(data, sheet), xlsx_sheets(data)
        except (zipfile.BadZipFile, KeyError, ET.ParseError, StopIteration) as e:
            raise ValueError("Die Excel-Datei konnte nicht gelesen werden. Speichere sie als .xlsx oder .csv.") from e
    if low.endswith(".xls") or low.endswith(".ods"):
        raise ValueError("Dieses Format kann Tally nicht lesen. Speichere die Datei als .xlsx oder .csv.")
    return parse_csv(data), []


_VOTES_FIRST = re.compile(r"^\s*(?:#?\d+\s*[.)]\s+)?(\d+)\s*(?:votes?|stimmen)?\s*[-–:|x×]?\s+(.+?)\s*$", re.I)
_VOTES_LAST = re.compile(r"^\s*(?:#?\d+\s*[.)]\s+)?(.+?)\s*(?:[-–:|(]\s*|\s+)(\d+)\s*(?:votes?|stimmen)?\)?\s*$", re.I)
_RANK_ONLY = re.compile(r"^\s*#?\d+\s*[.)]\s+(.+?)\s*$")


def parse_text(text: str) -> list[list]:
    """Eingefügte Liste. Aus einer Tabelle kopiert (Tabs, ; oder |) wird sie
    spaltenweise gelesen, sonst zeilenweise mit Votes vorn oder hinten:
    „12 Bloodborne“, „Bloodborne - 12“, „1. Bloodborne (12 Votes)“."""
    if len(text or "") > MAX_TEXT:
        raise ValueError("Der Text ist zu lang.")
    lines = [l for l in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    lines = [l for l in lines if l.strip()]
    if not lines:
        return []
    for sep in ("\t", ";", "|"):
        if sum(1 for l in lines if sep in l) >= max(1, len(lines) * 0.6):
            return _trim([[c.strip() for c in l.split(sep)] for l in lines])
    rows = []
    for l in lines:
        s = re.sub(r"^\s*[-*•·]\s+", "", l)          # Aufzählungszeichen
        m = _VOTES_FIRST.match(s)
        if m and not re.fullmatch(r"\d+", m.group(2)):
            rows.append([int(m.group(1)), m.group(2)])
            continue
        m = _VOTES_LAST.match(s)
        if m and not re.fullmatch(r"\d+", m.group(1)):
            rows.append([int(m.group(2)), m.group(1)])
            continue
        m = _RANK_ONLY.match(s)
        rows.append(["", (m.group(1) if m else s).strip()])
    if any(isinstance(r[0], int) for r in rows):
        return _trim([["Votes", "Game"]] + rows)
    return _trim([["Votes", "Game"]] + [["", r[1]] for r in rows])


def read_google(cfg: dict, url: str = "", worksheet: str | None = None) -> tuple[list[list], list[str], str]:
    """Liest ein Blatt eines Google Sheets (nur lesen, nie schreiben).
    Ohne ``url`` die in Tally eingerichtete Tabelle. Rückgabe:
    (Tabelle, Blattnamen, Titel der Tabelle). Läuft blockierend (im Thread aufrufen).

    Gelesen wird zweimal: die Werte und die Formeln. Aus den Formeln kommen nur
    Bild- und Link-Adressen (=IMAGE(…), =HYPERLINK(…)), die als Wert leer wären."""
    import gspread
    from google.oauth2.service_account import Credentials

    from .sheets import SCOPES, extract_spreadsheet_id
    sid = extract_spreadsheet_id(url or (cfg.get("sheets") or {}).get("spreadsheet_id", ""))
    if not sid:
        raise ValueError("Kein Google Sheet angegeben.")
    path = cfg_mod.service_account_path(cfg)
    if not path or not os.path.isfile(path):
        raise ValueError("Für Google Sheets fehlt der Zugang (Einrichtung → Google Sheet).")
    client = gspread.authorize(Credentials.from_service_account_file(path, scopes=SCOPES))
    client.http_client.set_timeout(30)
    try:
        ss = client.open_by_key(sid)
    except gspread.exceptions.APIError as e:
        if "403" in str(e) or "PERMISSION" in str(e).upper():
            raise ValueError("Tally hat keinen Zugriff auf diese Tabelle. Gib sie für die Dienstkonto-Adresse "
                             "frei (Einrichtung → Google Sheet).") from e
        raise ValueError(f"Google Sheets: {e}") from e
    except gspread.exceptions.SpreadsheetNotFound as e:
        raise ValueError("Dieses Google Sheet gibt es nicht oder Tally hat keinen Zugriff.") from e
    sheets = ss.worksheets()
    names = [w.title for w in sheets]
    ws = next((w for w in sheets if w.title == worksheet), sheets[0])
    values = ws.get("A1:AN", value_render_option="UNFORMATTED_VALUE")
    formulas = ws.get("A1:AN", value_render_option="FORMULA")
    rows = []
    for i, r in enumerate(values[:MAX_ROWS + 20]):
        fr = formulas[i] if i < len(formulas) else []
        row = list(r)
        for j, f in enumerate(fr):
            if isinstance(f, str) and re.match(r"(?i)=\s*(image|hyperlink)\s*\(", f):
                while len(row) <= j:
                    row.append("")
                row[j] = f
        rows.append(row)
    # Blätter mit Formeln ohne Werte (z. B. eine ARRAYFORMULA-Spiegelung) bleiben so, wie Google sie liefert.
    return _trim(rows), names, f"{ss.title} › {ws.title}"


# --- Aufbau erkennen ---------------------------------------------------------
def _looks_int(v) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    return bool(re.fullmatch(r"\d{1,6}", _cell(v)))


def _content_field(values: list) -> str | None:
    vals = [v for v in values if not _blank(v)]
    if len(vals) < 2:
        return None
    share = lambda pred: sum(1 for v in vals if pred(v)) / len(vals)  # noqa: E731
    if share(lambda v: bool(re.search(r"(?i)\bps\s*\d|playstation|vita|\bpc\b|switch", _cell(v)))) >= .6:
        return "platform"
    if share(lambda v: bool(re.search(r"(?i)https?://\S+\.(png|jpe?g|webp|gif)|=image\(", _cell(v)))) >= .6:
        return "cover"
    if share(lambda v: bool(_URL.search(_cell(v)))) >= .6:
        return "guide"
    if share(lambda v: bool(re.fullmatch(r"(?i)(ca\.?\s*)?\d+([.,]\d+)?\s*([-–]\s*\d+\s*)?(h|std\.?|stunden)", _cell(v)))) >= .6:
        return "duration"
    if share(_looks_int) >= .8:
        return "votes"
    return None


def guess_layout(rows: list[list]) -> dict:
    """Kopfzeile und Spaltenbedeutung raten.
    Rückgabe: ``{"header_row": int | None, "mapping": [feld je Spalte]}``."""
    width = max((len(r) for r in rows), default=0)
    header_row = None
    for i, r in enumerate(rows[:10]):
        hits = [f for f in (_header_field(c) for c in r) if f]
        if len(hits) >= 2 or (hits and hits[0] == "name"):
            header_row = i
            break
    mapping: list[str] = ["skip"] * width
    taken: set[str] = set()
    if header_row is not None:
        for i, c in enumerate(rows[header_row]):
            f = _header_field(c)
            if f and f not in taken:
                mapping[i], taken = f, taken | {f}
            elif _cell(c):
                mapping[i] = "extra"
    body = rows[header_row + 1:] if header_row is not None else rows
    for i in range(width):
        if mapping[i] not in ("skip", "extra"):
            continue
        col = [r[i] if i < len(r) else "" for r in body[:200]]
        f = _content_field(col)
        if f and f not in taken:
            mapping[i], taken = f, taken | {f}
    if "name" not in taken:
        # Spielname: die Textspalte mit den meisten verschiedenen Werten
        best, score = None, 0
        for i in range(width):
            if mapping[i] not in ("skip", "extra"):
                continue
            col = [_cell(r[i]) for r in body[:200] if i < len(r) and not _blank(r[i])]
            texty = [v for v in col if not _looks_int(v)]
            s = len(set(texty)) + (len(texty) * .01)
            if s > score:
                best, score = i, s
        if best is not None:
            mapping[best] = "name"
    if "votes" not in mapping and header_row is None:
        for i in range(width):
            col = [r[i] for r in body[:200] if i < len(r)]
            if mapping[i] in ("skip", "extra") and _content_field(col) == "votes":
                mapping[i] = "votes"
                break
    return {"header_row": header_row, "mapping": mapping}


def check_mapping(mapping: list[str]) -> str | None:
    """Fehlermeldung bei ungültiger Zuordnung, sonst ``None``."""
    for f in mapping:
        if f not in FIELDS:
            return f"Unbekannte Spaltenbedeutung „{f}“."
    if "name" not in mapping:
        return "Wähle die Spalte mit dem Spielnamen aus."
    for f in SINGLE:
        if mapping.count(f) > 1:
            return f"„{FIELDS[f]}“ ist mehreren Spalten zugeordnet. Bitte nur eine wählen."
    return None


# --- Normalisieren -----------------------------------------------------------
def _new_id() -> str:
    return "g" + uuid.uuid4().hex[:10]


def normalize(rows: list[list], header_row: int | None, mapping: list[str]) -> dict:
    """Macht aus der Tabelle einheitliche Spiele. Rückgabe:
    ``{"games": [...], "issues": [...], "stats": {...}}``. Doppelte Spiele
    werden zusammengelegt (Votes addiert)."""
    err = check_mapping(mapping)
    if err:
        raise ValueError(err)
    header = rows[header_row] if header_row is not None else []
    body = rows[header_row + 1:] if header_row is not None else rows
    col = {f: mapping.index(f) for f in SINGLE if f in mapping}
    extras = [(i, _cell(header[i]) if i < len(header) and _cell(header[i]) else f"Spalte {chr(65 + i) if i < 26 else i + 1}")
              for i, f in enumerate(mapping) if f == "extra"]
    get = lambda r, f: r[col[f]] if f in col and col[f] < len(r) else ""  # noqa: E731

    games: list[dict] = []
    by_key: dict[str, dict] = {}
    issues: list[dict] = []
    stats = {"rows": len(body), "games": 0, "skipped": 0, "merged": 0, "votes_fixed": 0, "platforms_fixed": 0,
             "votes": 0}
    now = time.time()
    first_line = (header_row + 2) if header_row is not None else 1
    for n, r in enumerate(body):
        line = first_line + n
        name = _cell(get(r, "name"))
        if _blank(name):
            if any(_cell(c) for c in r):
                stats["skipped"] += 1
                if len(issues) < 200:
                    issues.append({"kind": "no_name", "line": line,
                                   "text": f"Zeile {line}: kein Spielname, übersprungen."})
            continue
        if name.startswith("="):
            stats["skipped"] += 1
            issues.append({"kind": "formula", "line": line, "text": f"Zeile {line}: Formel statt Spielname, übersprungen."})
            continue
        votes, fixed = parse_votes(get(r, "votes")) if "votes" in col else (0, False)
        if fixed:
            stats["votes_fixed"] += 1
            if len(issues) < 200:
                issues.append({"kind": "votes", "line": line,
                               "text": f"Zeile {line} ({name}): Votes „{_cell(get(r, 'votes'))}“ als {votes} übernommen."})
        raw_plat = _cell(get(r, "platform"))
        plats = parse_platforms(raw_plat)
        if raw_plat and "/".join(plats).replace(" ", "") != raw_plat.replace(" ", ""):
            stats["platforms_fixed"] += 1
        duration = re.sub(r"^[^\w(<>~≈]+", "", "" if _blank(get(r, "duration")) else _cell(get(r, "duration")))
        g = {
            "id": _new_id(), "name": name, "votes": votes, "platforms": plats,
            "duration": duration, "hours": parse_hours(duration) if duration else None,
            "notes": "" if _blank(get(r, "notes")) else _cell(get(r, "notes")),
            "difficulty": "" if _blank(get(r, "difficulty")) else _cell(get(r, "difficulty")),
            "followups": "" if _blank(get(r, "followups")) else _cell(get(r, "followups")),
            "cover": parse_url(get(r, "cover")),
            "guide": parse_url(get(r, "guide")) or ("" if _blank(get(r, "guide")) else _cell(get(r, "guide"))),
            "extra": {h: _cell(r[i]) for i, h in extras if i < len(r) and not _blank(r[i])},
            "added": now, "updated": now,
        }
        k = _key(name)
        if k in by_key:
            first = by_key[k]
            first["votes"] += votes
            for f in ("platforms",):
                first[f] = first[f] + [p for p in g[f] if p not in first[f]]
            for f in TEXT_FIELDS:
                if not first[f] and g[f]:
                    first[f] = g[f]
            for h, v in g["extra"].items():
                first["extra"].setdefault(h, v)
            stats["merged"] += 1
            issues.append({"kind": "duplicate", "line": line,
                           "text": f"Zeile {line}: „{name}“ steht doppelt in der Liste. Zusammengelegt, Votes addiert."})
            continue
        by_key[k] = g
        games.append(g)
    games.sort(key=lambda g: (-g["votes"], _key(g["name"])))
    stats["games"] = len(games)
    stats["votes"] = sum(g["votes"] for g in games)
    return {"games": games, "issues": issues, "stats": stats}


# --- Gespeicherte Liste ------------------------------------------------------
def _path(data_dir: str | None = None) -> str:
    return os.path.join(data_dir or cfg_mod.DATA_DIR, FILE_NAME)


def _snap_dir(data_dir: str | None = None) -> str:
    return os.path.join(data_dir or cfg_mod.DATA_DIR, SNAP_DIR)


def ranked(games: list[dict]) -> list[dict]:
    """Spiele absteigend nach Votes mit Platz (gleiche Votes: alphabetisch)."""
    out = sorted(games, key=lambda g: (-int(g.get("votes") or 0), _key(g.get("name"))))
    return [{**g, "rank": i} for i, g in enumerate(out, start=1)]


class GameList:
    """``games.json``: ``{"version", "games": [...], "source": {...}, "updated"}``."""

    def __init__(self, data_dir: str | None = None) -> None:
        self.data_dir = data_dir
        self._lock = threading.Lock()
        self.data = self._load()
        self.rev = 0        # zählt jede gespeicherte Änderung (Abgleich erkennt so Änderungen währenddessen)

    # Laden/Speichern
    def _load(self) -> dict:
        try:
            with open(_path(self.data_dir), encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("games"), list):
                return data
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log.error("Spieleliste (%s) konnte nicht gelesen werden: %s", FILE_NAME, e)
        return {"version": VERSION, "games": [], "source": None, "updated": 0}

    def _save(self) -> None:
        self.rev += 1
        self.data["updated"] = time.time()
        path = _path(self.data_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(path + ".tmp", path)
        self._daily_snapshot()

    def snapshot(self, reason: str) -> str | None:
        """Aktuellen Stand nach ``gamelist_backups/`` kopieren (nur wenn es Spiele gibt)."""
        if not self.data.get("games"):
            return None
        os.makedirs(_snap_dir(self.data_dir), exist_ok=True)
        name = f"games-{time.strftime('%Y%m%d-%H%M%S')}-{reason}.json"
        path = os.path.join(_snap_dir(self.data_dir), name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False)
        names = sorted(n for n in os.listdir(_snap_dir(self.data_dir)) if n.startswith("games-"))
        for old in names[:-SNAP_KEEP]:
            try:
                os.remove(os.path.join(_snap_dir(self.data_dir), old))
            except OSError:
                pass
        return name

    def _daily_snapshot(self) -> None:
        today = time.strftime("%Y%m%d")
        try:
            names = os.listdir(_snap_dir(self.data_dir))
        except OSError:
            names = []
        if not any(n.startswith(f"games-{today}-") for n in names):
            try:
                self.snapshot("taeglich")
            except OSError as e:
                log.error("Tägliche Sicherung der Spieleliste fehlgeschlagen: %s", e)

    # Lesen
    @property
    def games(self) -> list[dict]:
        return self.data["games"]

    def overview(self) -> dict:
        games = ranked(self.games)
        plats: dict[str, int] = {}
        for g in games:
            for p in g.get("platforms") or []:
                plats[p] = plats.get(p, 0) + 1
        return {"games": games, "source": self.data.get("source"), "updated": self.data.get("updated") or 0,
                "total_votes": sum(int(g.get("votes") or 0) for g in games),
                "platforms": sorted(plats.items(), key=lambda kv: -kv[1]),
                "extra_columns": sorted({h for g in games for h in (g.get("extra") or {})})}

    def find(self, game_id: str) -> dict | None:
        return next((g for g in self.games if g.get("id") == game_id), None)

    # Schreiben
    def replace(self, games: list[dict], source: dict) -> str | None:
        """Ganze Liste ersetzen (Import). Vorher wird der alte Stand gesichert."""
        with self._lock:
            snap = self.snapshot("vor-import")
            self.data["games"] = games
            self.data["source"] = {**source, "imported_at": time.time()}
            self._save()
        log.info("Spieleliste übernommen: %d Spiele aus %s.", len(games), source.get("label") or source.get("kind"))
        return snap

    def clear(self) -> str | None:
        """Ganze Liste samt Sheet-Ziel und gemerkten gespielten Spielen verwerfen.
        Vorher wird der Stand nach ``gamelist_backups/`` gesichert."""
        with self._lock:
            if (self.data.get("vote_mode") or "sheet") == "tally":
                raise ValueError("Tally zählt die Votes gerade in dieser Liste. Schalte oben bei „Votes zählen“ "
                                 "zuerst auf „Im Google Sheet“ zurück.")
            snap = self.snapshot("vor-loeschen")
            n = len(self.games)
            self.data = {"version": VERSION, "games": [], "source": None, "updated": 0}
            self._save()
        log.info("Spieleliste gelöscht (%d Spiele, Sicherung: %s).", n, snap or "keine")
        return snap

    def update_game(self, game_id: str, fields: dict) -> dict:
        """Felder eines Spiels ändern. Wirft ``KeyError``/``ValueError``."""
        with self._lock:
            g = self.find(game_id)
            if g is None:
                raise KeyError(game_id)
            if "name" in fields:
                name = _cell(fields["name"])
                if not name:
                    raise ValueError("Der Spielname darf nicht leer sein.")
                if any(_key(o["name"]) == _key(name) and o is not g for o in self.games):
                    raise ValueError(f"„{name}“ steht schon in der Liste.")
                g["name"] = name
            if "votes" in fields:
                try:
                    v = int(fields["votes"])
                except (TypeError, ValueError) as e:
                    raise ValueError("Votes müssen eine ganze Zahl sein.") from e
                if v < 0:
                    raise ValueError("Votes können nicht negativ sein.")
                g["votes"] = v
            if "platforms" in fields:
                raw = fields["platforms"]
                g["platforms"] = parse_platforms(" / ".join(raw) if isinstance(raw, list) else raw)
            for f in TEXT_FIELDS:
                if f in fields:
                    v = _cell(fields[f])
                    if f in ("cover",) and v and not _URL.fullmatch(v):
                        raise ValueError("Das Cover muss eine Bild-Adresse (https://…) sein.")
                    g[f] = v
                    if f == "duration":
                        g["hours"] = parse_hours(v) if v else None
            if isinstance(fields.get("extra"), dict):
                g["extra"] = {_cell(k): _cell(v) for k, v in fields["extra"].items() if _cell(k) and _cell(v)}
            g["updated"] = time.time()
            self._save()
            return dict(g)

    def add_game(self, name: str, votes: int = 0, **fields) -> dict:
        name = _cell(name)
        if not name:
            raise ValueError("Der Spielname darf nicht leer sein.")
        with self._lock:
            if any(_key(o["name"]) == _key(name) for o in self.games):
                raise ValueError(f"„{name}“ steht schon in der Liste.")
            now = time.time()
            g = {"id": _new_id(), "name": name, "votes": max(int(votes or 0), 0), "platforms": [],
                 "duration": "", "hours": None, "notes": "", "difficulty": "", "followups": "",
                 "cover": "", "guide": "", "extra": {}, "added": now, "updated": now}
            self.games.append(g)
            self._save()
        if fields:
            return self.update_game(g["id"], fields)
        return dict(g)

    # Votes (Stufe 3: Tally zählt selbst)
    def vote(self, name: str, weight: int) -> dict | None:
        """Verbucht ``weight`` Votes (negativ = zurücknehmen, nie unter 0) für das
        Spiel mit genau diesem Namen. ``None``, wenn es nicht (mehr) in der Liste
        steht. Rückgabe wie ``GoogleSheets.register_vote``."""
        with self._lock:
            g = next((x for x in self.games if x["name"] == name), None)
            if g is None:
                return None
            old_rank = next(r["rank"] for r in ranked(self.games) if r["id"] == g["id"])
            cur = int(g.get("votes") or 0)
            new = max(0, cur + int(weight))
            g["votes"] = new
            g["updated"] = time.time()
            rank = next(r["rank"] for r in ranked(self.games) if r["id"] == g["id"])
            self._save()
        return {"new_votes": new, "added": new - cur, "rank": rank, "old_rank": old_rank}

    @property
    def played(self) -> list[dict]:
        return self.data.setdefault("played", [])

    def take_played(self, name: str) -> tuple[dict, int, str]:
        """Spiel aus der Abstimmung nehmen und unter ``played`` merken.
        Rückgabe: (Spiel, Platz, neuer Spitzenreiter). Wirft ``ValueError``."""
        with self._lock:
            order = ranked(self.games)
            hit = next((r for r in order if r["name"] == name), None)
            if hit is None:
                raise ValueError(f'"{name}" steht nicht in der Liste.')
            self.snapshot("vor-gespielt")
            g = self.find(hit["id"])
            self.games.remove(g)
            self.played.append({**g, "played_at": time.time(), "played_rank": hit["rank"]})
            self._save()
            rest = ranked(self.games)
        return g, hit["rank"], (rest[0]["name"] if rest else "")

    def restore_played(self, name: str, fallback: dict | None = None) -> dict:
        """Gespieltes Spiel zurück in die Abstimmung. ``fallback``: Werte aus der
        Hall of Fame, falls Tally das Spiel nicht selbst gemerkt hat."""
        with self._lock:
            if any(_key(g["name"]) == _key(name) for g in self.games):
                raise ValueError(f'"{name}" steht schon wieder in der Abstimmung.')
            idx = max((i for i, p in enumerate(self.played) if p["name"] == name), default=None)
            if idx is not None:
                g = {k: v for k, v in self.played.pop(idx).items() if k not in ("played_at", "played_rank")}
            elif fallback is not None:
                now = time.time()
                g = {"id": _new_id(), "name": name, "votes": int(fallback.get("votes") or 0),
                     "platforms": parse_platforms(fallback.get("platform", "")),
                     "duration": _cell(fallback.get("duration", "")), "hours": parse_hours(fallback.get("duration", "")),
                     "notes": _cell(fallback.get("notes", "")), "difficulty": _cell(fallback.get("difficulty", "")),
                     "followups": _cell(fallback.get("followups", "")), "cover": parse_url(fallback.get("cover", "")),
                     "guide": _cell(fallback.get("guide", "")), "extra": {}, "added": now}
            else:
                raise ValueError(f'"{name}" ist nicht als gespielt gemerkt.')
            g["updated"] = time.time()
            self.games.append(g)
            self._save()
            rank = next(r["rank"] for r in ranked(self.games) if r["id"] == g["id"])
        return {"game": name, "votes": int(g.get("votes") or 0), "rank": rank}

    def remove_game(self, game_id: str) -> dict:
        with self._lock:
            g = self.find(game_id)
            if g is None:
                raise KeyError(game_id)
            self.games.remove(g)
            self._save()
            return g
