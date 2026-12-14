"""Beta: eigene Spieleliste – Quellen einlesen, Spalten erkennen, normalisieren, speichern."""
import io
import json
import os
import zipfile

import pytest

from votebot import gamelist as G


# --- Normalisieren einzelner Werte -------------------------------------------------
@pytest.mark.parametrize("raw,expected", [
    ("PS4/5", ["PS4", "PS5"]), ("PS4/PS5", ["PS4", "PS5"]), ("PlayStation 4 & PS5", ["PS4", "PS5"]),
    ("Vita, PS3", ["PS Vita", "PS3"]), ("ps5", ["PS5"]), ("PSVR2", ["PS VR2"]), ("-", []), ("", []),
    ("PS4 / PS4", ["PS4"]), ("Switch", ["Switch"]),
])
def test_platforms(raw, expected):
    assert G.parse_platforms(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    (12, (12, False)), ("12", (12, False)), (" 7 ", (7, False)), (3.0, (3, False)), ("", (0, False)),
    ("1.234", (1234, True)), ("12,0", (12, True)), ("abc", (0, True)), (-4, (0, True)), ("7 Votes", (7, True)),
])
def test_votes(raw, expected):
    assert G.parse_votes(raw) == expected


def test_hours_and_urls():
    assert G.parse_hours("15h") == 15 and G.parse_hours("ca. 20-25 Std.") == 22.5
    assert G.parse_hours("90 min") == 1.5 and G.parse_hours("-") is None
    assert G.parse_url('=IMAGE("https://img.example/c.jpg")') == "https://img.example/c.jpg"
    assert G.parse_url("kein Link") == ""


# --- Quellen ------------------------------------------------------------------------
def test_text_lines_with_votes_front_and_back():
    rows = G.parse_text("12 Bloodborne\nDark Souls - 7\n3. Elden Ring (4 Votes)\n- Sekiro\nAstro Bot: 2\n\n")
    assert rows[0] == ["Votes", "Game"]
    assert rows[1:] == [[12, "Bloodborne"], [7, "Dark Souls"], [4, "Elden Ring"], ["", "Sekiro"], [2, "Astro Bot"]]


def test_text_copied_from_table_uses_tabs():
    rows = G.parse_text("Votes\tGame\tSystem\n5\tBloodborne\tPS4\n2\tAstro Bot\tPS5")
    assert rows == [["Votes", "Game", "System"], ["5", "Bloodborne", "PS4"], ["2", "Astro Bot", "PS5"]]


def test_text_game_with_number_in_name():
    rows = G.parse_text("5 Persona 5\n0 Final Fantasy 7")
    assert rows[1:] == [[5, "Persona 5"], [0, "Final Fantasy 7"]]


def test_csv_semicolon_cp1252():
    rows = G.parse_csv("Spiel;Votes;Plattform\nKönig;5;PS4\n".encode("cp1252"))
    assert rows == [["Spiel", "Votes", "Plattform"], ["König", "5", "PS4"]]


def _xlsx(rows, sheet="Liste"):
    """Minimale .xlsx mit geteilten Texten und Zahlen."""
    strings, xml_rows = [], []
    for ri, r in enumerate(rows, start=1):
        cells = []
        for ci, v in enumerate(r):
            ref = chr(65 + ci) + str(ri)
            if isinstance(v, (int, float)):
                cells.append(f'<c r="{ref}"><v>{v}</v></c>')
            else:
                strings.append(v)
                cells.append(f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>')
        xml_rows.append(f'<row r="{ri}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rns = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns} {rns}><sheets><sheet name="Info" sheetId="1" r:id="rId1"/>'
                                      f'<sheet name="{sheet}" sheetId="2" r:id="rId2"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Target="worksheets/sheet2.xml"/>'
                   '</Relationships>')
        z.writestr("xl/sharedStrings.xml", f'<sst {ns}>' + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData/></worksheet>')
        z.writestr("xl/worksheets/sheet2.xml", f'<worksheet {ns}><sheetData>{"".join(xml_rows)}</sheetData></worksheet>')
    return buf.getvalue()


def test_xlsx_reads_chosen_sheet():
    data = _xlsx([["Game", "Votes"], ["Bloodborne", 12], ["Astro Bot", 3]])
    rows, sheets = G.parse_file("liste.xlsx", data, "Liste")
    assert sheets == ["Info", "Liste"]
    assert rows == [["Game", "Votes"], ["Bloodborne", 12], ["Astro Bot", 3]]
    assert G.parse_file("liste.xlsx", data)[0] == []          # erstes Blatt ist leer


def test_unsupported_and_broken_files():
    with pytest.raises(ValueError, match="xlsx"):
        G.parse_file("alt.xls", b"\xd0\xcf\x11\xe0")
    with pytest.raises(ValueError, match="Excel"):
        G.parse_file("kaputt.xlsx", b"PK\x03\x04kaputt")


# --- Aufbau erkennen -----------------------------------------------------------------
def test_layout_from_headers_below_title():
    rows = [["Meine Liste"], [], ["Positon", "Votes", "Game", "System", "Besonderheiten", "Gameplay"],
            [1, 12, "Bloodborne", "PS4", "-", "x"]]
    lay = G.guess_layout(rows)
    assert lay == {"header_row": 2, "mapping": ["position", "votes", "name", "platform", "notes", "extra"]}


def test_layout_emoji_headers_and_values():
    rows = [["📣 Vote jetzt!"], ["🏆 Nummer", "🎮 Spiel", "📊 Votes:", "⏱️ Dauer", "💀Difficulty"],
            [1, "Bloodborne", 5, "⏱️ 40h", "3"]]
    lay = G.guess_layout(rows)
    assert lay == {"header_row": 1, "mapping": ["position", "name", "votes", "duration", "difficulty"]}
    g = G.normalize(rows, 1, lay["mapping"])["games"][0]
    assert g["duration"] == "40h" and g["hours"] == 40 and g["difficulty"] == "3"


def test_layout_without_headers_by_content():
    rows = [["Bloodborne", 12, "PS4", "https://img.example/a.png"],
            ["Astro Bot", 3, "PS5", "https://img.example/b.jpg"],
            ["Sekiro", 0, "PS4/5", "https://img.example/c.webp"]]
    lay = G.guess_layout(rows)
    assert lay["header_row"] is None
    assert lay["mapping"] == ["name", "votes", "platform", "cover"]


def test_check_mapping():
    assert G.check_mapping(["votes"]) and "Spielnamen" in G.check_mapping(["votes"])
    assert "mehreren" in G.check_mapping(["name", "votes", "votes"])
    assert G.check_mapping(["name", "extra", "extra", "skip"]) is None


def test_normalize_merges_duplicates_and_reports():
    rows = [["Votes", "Game", "System", "Dauer", "Notiz X"],
            ["12", "Bloodborne", "PS4", "30h", "a"],
            [7, " bloodborne ", "PS4/5", "", "b"],
            ["", "", "", "", "nur Text"],
            ["drei", "Astro Bot", "PS5", "-", ""]]
    res = G.normalize(rows, 0, ["votes", "name", "platform", "duration", "extra"])
    names = [(g["name"], g["votes"], g["platforms"]) for g in res["games"]]
    assert names == [("Bloodborne", 19, ["PS4", "PS5"]), ("Astro Bot", 0, ["PS5"])]
    bb = res["games"][0]
    assert bb["duration"] == "30h" and bb["hours"] == 30 and bb["extra"] == {"Notiz X": "a"}
    assert res["stats"] == {"rows": 4, "games": 2, "skipped": 1, "merged": 1, "votes_fixed": 1,
                            "platforms_fixed": 1, "votes": 19}
    kinds = [i["kind"] for i in res["issues"]]
    assert kinds == ["duplicate", "no_name", "votes"]


# --- Gespeicherte Liste -----------------------------------------------------------------
def test_store_replace_edit_and_snapshots(tmp_path):
    gl = G.GameList(str(tmp_path))
    games = G.normalize([["Game", "Votes"], ["A", 3], ["B", 5]], 0, ["name", "votes"])["games"]
    assert gl.replace(games, {"kind": "text", "label": "Test"}) is None      # vorher leer: nichts zu sichern
    assert [g["name"] for g in gl.overview()["games"]] == ["B", "A"]
    snap = gl.replace(games[:1], {"kind": "text", "label": "Test"})
    assert snap and snap.startswith("games-") and "vor-import" in snap
    assert os.path.isfile(tmp_path / G.SNAP_DIR / snap)

    gid = gl.games[0]["id"]
    g = gl.update_game(gid, {"platforms": "PS4/5", "duration": "12 Std", "votes": "9", "extra": {"X": "1", "Y": ""}})
    assert g["platforms"] == ["PS4", "PS5"] and g["hours"] == 12 and g["votes"] == 9 and g["extra"] == {"X": "1"}
    with pytest.raises(ValueError):
        gl.update_game(gid, {"votes": -1})
    with pytest.raises(ValueError):
        gl.update_game(gid, {"cover": "kein link"})
    with pytest.raises(KeyError):
        gl.update_game("nix", {})

    gl.add_game("C", 1, notes="neu")
    with pytest.raises(ValueError, match="schon"):
        gl.add_game(" c ")
    with pytest.raises(ValueError, match="schon"):
        gl.update_game(gid, {"name": "c"})
    gl.remove_game(gid)
    data = json.loads((tmp_path / G.FILE_NAME).read_text(encoding="utf-8"))
    assert [g["name"] for g in data["games"]] == ["C"] and data["games"][0]["notes"] == "neu"
    assert G.GameList(str(tmp_path)).games[0]["name"] == "C"             # neu geladen


def test_store_survives_broken_file(tmp_path):
    (tmp_path / G.FILE_NAME).write_text("{kaputt", encoding="utf-8")
    assert G.GameList(str(tmp_path)).games == []


def test_ranked_ties_alphabetical():
    out = G.ranked([{"name": "b", "votes": 2}, {"name": "A", "votes": 2}, {"name": "c", "votes": 5}])
    assert [(g["rank"], g["name"]) for g in out] == [(1, "c"), (2, "A"), (3, "b")]


def test_backup_includes_gamelist():
    from votebot import databackup
    assert "games.json" in databackup.DATA_FILES and G.SNAP_DIR in databackup.DATA_DIRS


def test_clear_list_keeps_backup_and_refuses_in_tally_mode(tmp_path):
    import os
    gl = G.GameList(str(tmp_path))
    gl.replace(G.normalize([["Game", "Votes"], ["A", 1], ["B", 2]], 0, ["name", "votes"])["games"], {"kind": "text"})
    gl.data["output"] = {"url": "x"}
    gl.data["vote_mode"] = "tally"
    with pytest.raises(ValueError, match="Im Google Sheet"):
        gl.clear()
    assert len(gl.games) == 2
    gl.data["vote_mode"] = "sheet"
    snap = gl.clear()
    assert gl.games == [] and not gl.data.get("output") and gl.data["source"] is None
    assert snap and "vor-loeschen" in snap and os.path.exists(os.path.join(str(tmp_path), "gamelist_backups", snap))
    assert G.GameList(str(tmp_path)).games == []          # auch auf der Platte leer
