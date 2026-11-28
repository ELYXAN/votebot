"""Sheet-Sicherungen: täglich einmal, vor riskanten Aktionen, Wiederherstellen."""
import os
import shutil

import pytest
from conftest import run

from votebot import sheets as S


@pytest.fixture(autouse=True)
def clean_backups():
    shutil.rmtree(S.backup_dir(), ignore_errors=True)
    yield
    shutil.rmtree(S.backup_dir(), ignore_errors=True)


def files():
    return sorted(os.listdir(S.backup_dir())) if os.path.isdir(S.backup_dir()) else []


def test_daily_backup_once_before_first_write(sheets):
    run(sheets.register_vote("God of War 3", 5))
    run(sheets.register_vote("Bayonetta", 5))
    run(sheets.add_games([{"name": "Bloodborne"}]))
    assert len(files()) == 1 and files()[0].endswith("-taeglich.json")
    b = sheets.list_backups()[0]
    assert b["games"] == 5 and b["votes"] == 2053 + 1944 + 1308 + 1281, "Stand vor dem ersten Schreiben"


def test_restore_brings_back_all_columns(sheets):
    run(sheets.register_vote("God of War 3", 5))           # tägliche Sicherung
    name = sheets.list_backups()[0]["name"]
    run(sheets.register_vote("Uncharted", 5000))
    r = run(sheets.restore_backup(name))
    assert r["games"] == 5
    rows = sheets.worksheet._trim()
    assert [x[1] for x in rows[1:]] == ["Assassin´s Creed 2", "GTA : San Andreas", "Bayonetta", "God of War 3", "Uncharted"]
    assert rows[3][:4] == [1308, "Bayonetta", "PS4", "Doppelplatin möglich"]
    assert [x[5] for x in rows[1:]] == [1, 2, 3, 4, 5]
    assert any(f.endswith("-vor-wiederherstellung.json") for f in files()), "aktueller Stand vorher gesichert"
    assert sheets.games_list[0] == "Assassin´s Creed 2"


def test_manual_backup_and_bad_names(sheets):
    run(sheets.backup_now())
    assert files()[0].endswith("-manuell.json")
    for bad in ["../config.json", "x.json", ""]:
        with pytest.raises(ValueError):
            run(sheets.restore_backup(bad))


def test_old_backups_are_pruned(sheets, monkeypatch):
    monkeypatch.setattr(S, "BACKUP_KEEP", 3)
    header, rows, _c, _u = sheets._read_table()
    for _ in range(5):
        sheets._backup(header, rows, "manuell")
    assert len(files()) == 3
