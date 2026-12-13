"""Datensicherung: ZIP anlegen, Zugangsdaten weglassen, aufräumen, beim Start wiederherstellen."""
import io
import json
import os
import tempfile
import time
import zipfile

import pytest

from votebot import config as cfg_mod
from votebot import databackup as db


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))


def read(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def config(secret="geheim"):
    return {"twitch": {"client_id": "abc", "client_secret": secret},
            "broadcaster": {"login": "streamer", "user_id": "1", "access_token": secret, "refresh_token": secret,
                            "token_expiry": "2027-01-01"},
            "chat_bot": {"access_token": "", "refresh_token": ""},
            "psn": {"npsso": "", "refresh_token": secret, "refresh_expires_at": 123, "login_online_id": "Zweit"},
            "openai": {"api_key": secret}, "live_chat": {"youtube": {"api_key": secret}},
            "deaths": {"obs": {"password": secret}},
            "sheets": {"sheet_id": "SHEET"}, "autostart_bot": True}


@pytest.fixture
def data():
    d = tempfile.mkdtemp()
    write(os.path.join(d, "config.json"), config())
    write(os.path.join(d, "psn_links.json"), {"links": {"42": {"online_id": "MaxPower"}}})
    write(os.path.join(d, "birthdays.json"), {"7": "24.12."})
    write(os.path.join(d, "service_account.json"), {"private_key": "KEY"})
    write(os.path.join(d, "psn_archive", "1001.json"), {"version": 1, "games": {}})
    write(os.path.join(d, "psn_archive", "1001.json.tmp"), "halb")
    write(os.path.join(d, "backups", "sheet-1.json"), {"rows": []})
    write(os.path.join(d, "fremd.txt"), "gehört nicht dazu")
    return d


def names(path):
    with zipfile.ZipFile(path) as z:
        return set(z.namelist())


def test_backup_without_secrets(data):
    out = tempfile.mkdtemp()
    path = db.create(out, read(os.path.join(data, "config.json")), secrets=False, data_dir=data)
    n = names(path)
    assert {"manifest.json", "data/config.json", "data/psn_links.json", "data/birthdays.json",
            "data/psn_archive/1001.json", "data/backups/sheet-1.json"} <= n
    assert "data/service_account.json" not in n and "data/fremd.txt" not in n
    assert "data/psn_archive/1001.json.tmp" not in n
    with zipfile.ZipFile(path) as z:
        conf = json.loads(z.read("data/config.json"))
        raw = z.read("data/config.json").decode()
    assert "geheim" not in raw
    assert conf["twitch"]["client_id"] == "abc" and conf["sheets"]["sheet_id"] == "SHEET"
    assert conf["broadcaster"]["login"] == "streamer" and conf["broadcaster"]["access_token"] == ""
    assert db.read_manifest(path)["secrets"] is False


def test_backup_with_secrets(data):
    path = db.create(tempfile.mkdtemp(), read(os.path.join(data, "config.json")), secrets=True, data_dir=data)
    assert "data/service_account.json" in names(path)
    with zipfile.ZipFile(path) as z:
        assert json.loads(z.read("data/config.json"))["psn"]["refresh_token"] == "geheim"


def test_prune_and_listing(data):
    out = tempfile.mkdtemp()
    for i in range(4):
        p = db.create(out, {}, False, data_dir=data)
        os.rename(p, os.path.join(out, f"{db.PREFIX}2026-12-0{i + 1}_120000.zip"))
        time.sleep(0.01)
    write(os.path.join(out, "anderes.zip"), "x")
    assert db.prune(out, 2) == 2
    left = db.listing(out)
    assert [b["name"] for b in left] == [f"{db.PREFIX}2026-12-04_120000.zip", f"{db.PREFIX}2026-12-03_120000.zip"]
    assert os.path.exists(os.path.join(out, "anderes.zip"))


def test_restore_on_next_start(data):
    cur_cfg = read(os.path.join(data, "config.json"))
    path = db.create(tempfile.mkdtemp(), cur_cfg, secrets=False, data_dir=data)
    # Danach ändert sich alles: Verknüpfung weg, neuer Geburtstag, Archiv eines anderen Zuschauers,
    # neue Anmeldung und eigene Sicherungs-Einstellungen auf diesem Rechner.
    os.remove(os.path.join(data, "psn_links.json"))
    write(os.path.join(data, "birthdays.json"), {"9": "01.01."})
    write(os.path.join(data, "psn_archive", "2002.json"), {})
    new = config("NEU")
    new["autostart_bot"] = False
    new["data_backup"] = {"enabled": True, "folder": "/hier"}
    write(os.path.join(data, "config.json"), new)

    db.stage(path, data_dir=data)
    assert os.path.exists(os.path.join(data, db.PENDING))
    result = db.apply_pending(data_dir=data)
    assert result["ok"] and result["secrets"] is False
    assert not os.path.exists(os.path.join(data, db.PENDING))
    assert read(os.path.join(data, "psn_links.json"))["links"]["42"]["online_id"] == "MaxPower"
    assert read(os.path.join(data, "birthdays.json")) == {"7": "24.12."}
    assert sorted(os.listdir(os.path.join(data, "psn_archive"))) == ["1001.json"]   # Ordner ganz ersetzt
    conf = read(os.path.join(data, "config.json"))
    assert conf["autostart_bot"] is True                       # Einstellungen aus der Sicherung
    assert conf["broadcaster"]["access_token"] == "NEU"        # Anmeldung von jetzt bleibt
    assert conf["data_backup"] == {"enabled": True, "folder": "/hier"}
    # Vorher wurde der Stand von eben gesichert (mit Zugangsdaten)
    safety = db.listing(os.path.join(data, db.SAFETY_DIR))
    assert len(safety) == 1 and safety[0]["secrets"]
    assert db.take_result(data)["ok"] and db.take_result(data) is None


def test_restore_rejects_bad_files(data):
    with pytest.raises(ValueError):
        db.stage(b"kein zip", data_dir=data)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps({"app": "Tally", "format": 99}))
        z.writestr("data/config.json", "{}")
    with pytest.raises(ValueError, match="neueren Tally-Version"):
        db.stage(buf.getvalue(), data_dir=data)
    assert not os.path.exists(os.path.join(data, db.PENDING))


def test_restore_ignores_paths_outside(data):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps({"app": "Tally", "format": 1, "created": 1}))
        z.writestr("data/config.json", json.dumps({"autostart_bot": False}))
        z.writestr("data/../boese.txt", "x")
        z.writestr("data/psn_archive/../../boese2.txt", "x")
        z.writestr("data/run.py", "x")
        z.writestr("data/psn_links.json", json.dumps({"links": {}}))
    db.stage(buf.getvalue(), data_dir=data)
    assert db.apply_pending(data_dir=data)["ok"]
    parent = os.path.dirname(data)
    assert not os.path.exists(os.path.join(parent, "boese.txt")) and not os.path.exists(os.path.join(parent, "boese2.txt"))
    assert not os.path.exists(os.path.join(data, "run.py"))
    assert read(os.path.join(data, "psn_links.json")) == {"links": {}}


def test_scheduler_settings_and_run(tmp_path):
    saved = []
    cfg = {"twitch": {"client_secret": "x"}}
    b = db.DataBackup(cfg, lambda c: saved.append(1))
    assert not b.due()
    with pytest.raises(ValueError, match="Ordner"):
        b.update_settings({"enabled": True})
    with pytest.raises(ValueError, match="Datenordner"):
        b.update_settings({"folder": cfg_mod.DATA_DIR})
    b.update_settings({"folder": str(tmp_path / "Sicherungen"), "enabled": True, "keep": 999, "interval_hours": 0})
    assert b.conf["keep"] == 60 and b.conf["interval_hours"] == 1
    assert b.due()
    path = b.run_sync("test")
    assert os.path.exists(path) and b.conf["last_file"] == os.path.basename(path) and saved
    assert not b.due()
    snap = b.snapshot()
    assert snap["backups"][0]["name"] == os.path.basename(path) and "data_size" in snap


def test_wait_for_restart_returns_without_flag(monkeypatch):
    import run
    monkeypatch.delenv("TALLY_RESTART_WAIT", raising=False)
    t = time.monotonic()
    run.wait_for_restart()
    assert time.monotonic() - t < 0.5
