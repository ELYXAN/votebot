"""Beta, Stufe 2: Abgleich zwischen Tallys Spieleliste und einem Sheet."""
import asyncio

import pytest

from votebot import gamelist as G
from votebot import gamesync as S

MAP = ["votes", "name", "platform", "notes", "extra", "skip"]
HEADER = ["Votes", "Game", "System", "Besonderheiten", "Gameplay", "Eigene Formel"]


def game(name, votes, platforms=(), notes="", extra=None, gid=None):
    return {"id": gid or "id-" + name, "name": name, "votes": votes, "platforms": list(platforms), "duration": "",
            "hours": None, "notes": notes, "difficulty": "", "followups": "", "cover": "", "guide": "",
            "extra": extra or {}}


def sheet(*rows):
    return [HEADER] + [list(r) for r in rows]


def keys():
    return S._keys(MAP, HEADER)


def test_first_sync_takes_sheet_values_only_where_tally_is_empty():
    games = [game("Bloodborne", 10, ["PS4"], notes="Tally-Notiz"), game("Astro Bot", 3)]
    rows = sheet([10, "Bloodborne", "PS4", "Sheet-Notiz", "Soulslike", "x"], [3, "Astro Bot", "PS5", "", "", ""])
    p = S.plan(rows, rows, 0, MAP, games, {}, take_votes=False)
    got = {g["name"]: g for g in p["games"]}
    assert got["Astro Bot"]["platforms"] == ["PS5"]                       # leer in Tally -> aus dem Sheet
    assert got["Bloodborne"]["notes"] == "Tally-Notiz"                    # Tally gewinnt, Hinweis
    assert got["Bloodborne"]["extra"] == {"Gameplay": "Soulslike"}
    assert [c["field"] for c in p["conflicts"]] == ["notes"] and p["conflicts"][0]["first"]


def test_later_sync_takes_sheet_edits_and_reports_conflicts():
    games = [game("Bloodborne", 10, ["PS4"], notes="alt"), game("Astro Bot", 3, ["PS5"], notes="Tally neu")]
    written = S.written_state([game("Bloodborne", 10, ["PS4"], notes="alt"),
                               game("Astro Bot", 3, ["PS5"], notes="vorher")], keys())
    rows = sheet([10, "Bloodborne", "PS4/5", "im Sheet geändert", "", ""], [3, "Astro Bot", "PS5", "Sheet neu", "", ""])
    p = S.plan(rows, rows, 0, MAP, games, written, take_votes=False)
    got = {g["name"]: g for g in p["games"]}
    assert got["Bloodborne"]["platforms"] == ["PS4", "PS5"] and got["Bloodborne"]["notes"] == "im Sheet geändert"
    assert got["Astro Bot"]["notes"] == "Tally neu"                       # beide geändert -> Tally
    assert {c["field"] for c in p["changes"]} == {"platform", "notes"}
    assert p["conflicts"] == [{"name": "Astro Bot", "field": "notes", "sheet": "Sheet neu", "tally": "Tally neu"}]


def test_new_sheet_games_added_missing_ones_readded_deleted_ones_removed():
    games = [game("Bloodborne", 10), game("Nur in Tally", 1)]
    rows = sheet([10, "Bloodborne", "", "", "", ""], [4, "Neu im Sheet", "PS5", "frisch", "", ""],
                 [2, "In Tally gelöscht", "", "", "", ""])
    p = S.plan(rows, rows, 0, MAP, games, {}, take_votes=False,
               written_names=[G._key("Bloodborne"), G._key("In Tally gelöscht")])
    names = [g["name"] for g in p["games"]]
    assert names == ["Bloodborne", "Nur in Tally", "Neu im Sheet"]
    assert p["new_games"][0]["votes"] == 4 and p["new_games"][0]["platforms"] == ["PS5"]
    assert p["readded"] == ["Nur in Tally"] and p["removed"] == ["In Tally gelöscht"]


def test_votes_from_vote_sheet_only():
    games = [game("Bloodborne", 10)]
    rows = sheet([14, "Bloodborne", "", "", "", ""])
    assert S.plan(rows, rows, 0, MAP, games, {}, take_votes=False)["games"][0]["votes"] == 10
    p = S.plan(rows, rows, 0, MAP, games, {}, take_votes=True)
    assert p["games"][0]["votes"] == 14 and p["votes"] == [{"name": "Bloodborne", "from": 10, "to": 14}]


def test_build_rows_sorts_and_carries_unknown_columns():
    games = [game("A", 1, ["PS4", "PS5"], extra={"Gameplay": "x"}), game("B", 5)]
    rows = sheet([1, "A", "", "", "", "=SUM(1;2)"], [5, "B", "", "", "", "frei"])
    formulas = sheet([1, "A", "", "", "", "=SUM(1;2)"], [5, "B", "", "", "", "frei"])
    p = S.plan(rows, formulas, 0, MAP, games, {}, take_votes=False)
    out, fcols = S.build_rows(p["games"], MAP, HEADER, p["sheet_rows"])
    assert out == [[5, "B", "", "", "", "frei"], [1, "A", "PS4/PS5", "", "x", "=SUM(1;2)"]]
    assert fcols == {5}


def test_build_rows_keeps_image_formulas_and_positions():
    mapping = ["position", "cover", "name", "votes"]
    header = ["Platz", "Cover", "Spiel", "Votes"]
    g1 = {**game("A", 2), "cover": "https://img/a.png"}
    g2 = {**game("B", 9), "cover": "https://img/neu.png"}
    rows = [header, [1, "", "A", 2], [2, "", "B", 9]]
    formulas = [header, [1, '=IMAGE("https://img/a.png";4;60;60)', "A", 2], [2, '=IMAGE("https://img/b.png")', "B", 9]]
    p = S.plan(rows, formulas, 0, mapping, [g1, g2], {}, take_votes=False)
    out, fcols = S.build_rows(p["games"], mapping, header, p["sheet_rows"])
    assert out[0] == [1, '=IMAGE("https://img/neu.png")', "B", 9]           # neue Adresse -> neue Formel
    assert out[1] == [2, '=IMAGE("https://img/a.png";4;60;60)', "A", 2]     # gleiche Adresse -> Formel bleibt
    assert fcols == {1}


def test_template_requests_cover_all_columns():
    reqs = S.template_requests(7)
    widths = [r for r in reqs if "updateDimensionProperties" in r
              and r["updateDimensionProperties"]["range"]["dimension"] == "COLUMNS"]
    assert len(widths) == len(S.TEMPLATE_COLUMNS) == len(S.TEMPLATE_WIDTHS)
    assert reqs[0]["updateSheetProperties"]["properties"]["title"] == S.TEMPLATE_SHEET


class FakeWS:
    def __init__(self, rows, title="Daten"):
        self.rows, self.title, self.writes = rows, title, []

    def update(self, range_name, values, value_input_option="RAW"):
        self.writes.append(("update", range_name, values, value_input_option))

    def batch_update(self, data, value_input_option="RAW"):
        self.writes.append(("batch", data, value_input_option))


def test_run_writes_and_remembers_state(tmp_path, monkeypatch):
    gl = G.GameList(str(tmp_path))
    gl.replace([game("Bloodborne", 10, ["PS4"]), game("Astro Bot", 3)], {"kind": "text"})
    ws = FakeWS(sheet([10, "Bloodborne", "PS4", "", "", ""], [3, "Astro Bot", "", "", "", ""],
                      [1, "Alt", "", "", "", ""]))
    monkeypatch.setattr(S, "read_sheet", lambda cfg, url, name: (ws, ws.rows, ws.rows))
    sync = S.GameSync({}, gl)
    sync.set_output({"url": "x", "spreadsheet_id": "x", "sheet": "Daten", "header_row": 0, "mapping": MAP})
    dry = asyncio.run(sync.run(dry=True))
    assert dry["new_games"] == ["Alt"] and not ws.writes
    res = asyncio.run(sync.run())
    assert res["rows"] == 3 and ws.writes[0][1] == "A2:F4"
    out = gl.data["output"]
    assert out["last_sync"] and set(out["written_names"]) == {"bloodborne", "astro bot", "alt"}
    assert [g["name"] for g in gl.games] == ["Bloodborne", "Astro Bot", "Alt"]
    assert any(p.name.startswith("sheet-") for p in (tmp_path / G.SNAP_DIR).iterdir())   # Sicherung vorher
    assert "written" not in sync.status()["output"]


def test_run_without_output_raises(tmp_path):
    with pytest.raises(ValueError):
        asyncio.run(S.GameSync({}, G.GameList(str(tmp_path))).run())


def test_template_always_writes_cover_as_image():
    mapping = [f for f, _h in S.TEMPLATE_COLUMNS]
    header = [h for _f, h in S.TEMPLATE_COLUMNS]
    g = {**game("A", 2), "cover": "https://img/a.png"}
    p = S.plan([header], [header], 0, mapping, [g], {}, take_votes=False)
    out, fcols = S.build_rows(p["games"], mapping, header, p["sheet_rows"], image_cover=True)
    assert out[0][1] == '=IMAGE("https://img/a.png")' and fcols == {1}
    out, fcols = S.build_rows(p["games"], mapping, header, p["sheet_rows"])
    assert out[0][1] == "https://img/a.png" and not fcols


def test_tally_mode_writes_own_votes_even_into_vote_sheet(tmp_path, monkeypatch):
    class VS:
        def __init__(self):
            import asyncio as _a
            self._lock = _a.Lock()
            self.spreadsheet = type("SS", (), {"id": "x"})()
            self.worksheet = type("WS", (), {"title": "Daten"})()

        async def update_games_cache(self):
            pass

    gl = G.GameList(str(tmp_path))
    gl.replace([game("Bloodborne", 20)], {"kind": "text"})
    ws = FakeWS(sheet([5, "Bloodborne", "", "", "", ""]))
    monkeypatch.setattr(S, "read_sheet", lambda cfg, url, name: (ws, ws.rows, ws.rows))
    sync = S.GameSync({}, gl, VS())
    sync.set_output({"url": "x", "spreadsheet_id": "x", "sheet": "Daten", "header_row": 0, "mapping": MAP})
    assert sync.is_vote_sheet()
    assert asyncio.run(sync.run(dry=True))["votes"]            # Sheet-Modus: Votes kommen aus dem Sheet
    gl.data["vote_mode"] = "tally"
    sync.changed()
    assert sync.status()["pending"]
    res = asyncio.run(sync.run())
    assert not res["votes"] and ws.writes[0][2][0][0] == 20    # Tallys 20 Votes stehen im Sheet
    assert not sync.status()["pending"]
