"""Sheet-Logik: Sortieren ganzer Zeilen, Platz-Spalte, Datenprüfung, Bereinigen."""
from conftest import HEADER, FakeWorksheet, run

from votebot.sheets import find_issues, is_valid_game_name


def names(ws):
    return [r[1] for r in ws._trim()[1:]]


def test_vote_rewrites_whole_rows_and_positions(sheets):
    r = run(sheets.register_vote("God of War 3", 100))
    assert r["new_votes"] == 1381 and r["rank"] == 3 and r["old_rank"] == 4
    rows = sheets.worksheet._trim()
    assert names(sheets.worksheet) == ["Assassin´s Creed 2", "GTA : San Andreas", "God of War 3", "Bayonetta", "Uncharted"]
    gow = rows[3]
    assert gow[:4] == [1381, "God of War 3", "PS3", "Platin"], "Zusatzspalten wandern mit ihrer Zeile"
    assert [r[5] for r in rows[1:]] == [1, 2, 3, 4, 5], "Platz-Spalte neu durchgezählt"


def test_vote_without_rank_change_writes_single_cell(sheets):
    sheets.worksheet.writes.clear()
    run(sheets.register_vote("Assassin´s Creed 2", 1))
    assert sheets.worksheet.writes == ["cell2,1"]


def test_vote_for_missing_game_writes_nothing(sheets):
    sheets.worksheet.writes.clear()
    assert run(sheets.register_vote("Bloodborne", 5)) is None
    assert sheets.worksheet.writes == []


def test_negative_vote_never_below_zero(sheets):
    r = run(sheets.register_vote("Uncharted", -5))
    assert r["new_votes"] == 0 and r["added"] == 0


def test_find_issues_and_cleanup():
    from votebot.sheets import GoogleSheets
    s = GoogleSheets()
    s.worksheet = FakeWorksheet([HEADER, [12, "God of War", "PS4", "-", "x", 1], [0, "0", "", "", "", 2],
                                 [0, "0", "PS5", "", "", 3], [3, "?", "", "", "", 4]])
    run(s.get_standings(fresh=True))
    inv = next(i for i in s.issues if i["type"] == "invalid")
    assert inv["count"] == 3 and inv["fixable"] == 2
    assert run(s.cleanup())["removed"] == ["0", "0"]
    assert names(s.worksheet) == ["God of War", "?"], "Zeile mit Votes bleibt stehen"
    assert run(s.cleanup())["removed"] == []


def test_issue_detection_duplicates_and_text_votes():
    iss = find_issues([(1, "Destiny 2"), (0, "destiny 2"), ("abc", "Halo"), (3.0, "X")])
    assert [i["type"] for i in iss] == ["duplicate", "votes"]
    assert iss[1]["names"] == ["Halo"]


def test_valid_game_names():
    assert not is_valid_game_name("0") and not is_valid_game_name(" - ")
    assert is_valid_game_name("2048 Ä") and is_valid_game_name("Ōkami")


def test_add_games_rejects_duplicates_and_invalid(sheets):
    sheets.worksheet.writes.clear()
    r = run(sheets.add_games([{"name": "0"}, {"name": "god of war 3!"}]))
    assert r == {"added": [], "existing": ["God of War 3"]} and not sheets.worksheet.writes
    r = run(sheets.add_games([{"name": "Bloodborne", "system": "PS4", "notes": "Platin"}]))
    assert r["added"] == ["Bloodborne"]
    row = next(x for x in sheets.worksheet._trim() if x[1] == "Bloodborne")
    assert row[0] == 0 and row[2] == "PS4" and row[3] == "Platin"
