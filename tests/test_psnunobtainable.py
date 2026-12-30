"""!unobtainable: nicht mehr erreichbare Trophäen und angekündigte Abschaltungen (PSNP+)."""
import json
import time

import pytest
from conftest import run

from votebot import psnunobtainable as U

LIST = {"version": 2, "list": {
    "2093": {"title": "Grand Theft Auto V", "platforms": ["PS3"], "trophies": [1] + list(range(34, 60)),
             "note": "Online servers shut down on December 16th, 2021. Bounty system needed."},
    "10": {"title": "MAG", "platforms": ["PS3"], "trophies": [0], "note": "Servers closed January 28th 2014."},
    "11": {"title": "MAG", "platforms": ["PS3"], "region": "JP", "trophies": [0],
           "note": "Servers closed January 28th 2014."},
    "20": {"title": "FIFA 19", "platforms": ["PS4"], "trophies": [1, 10, 18],
           "note": "Online servers shut down on November 6th, 2023."},
    "21": {"title": "FIFA 19", "platforms": ["PS3"], "trophies": [1, 5],
           "note": "Online servers shut down on February 14th, 2023."},
    "30": {"title": "Call of Duty: Black Ops III", "platforms": ["PS3"], "trophies": [1, 14],
           "note": "The game always freezes in the tutorial section."},
}}
SHUTDOWNS = {"version": 1, "list": {
    "18643": {"title": "PGA Tour 2K23", "platforms": ["PS5"], "shutdownTimestamp": (time.time() + 86400 * 90) * 1000},
    "18672": {"title": "PGA Tour 2K23", "platforms": ["PS4"], "shutdownTimestamp": (time.time() + 86400 * 90) * 1000},
    "1": {"title": "Old Game", "platforms": ["PS4"], "shutdownTimestamp": (time.time() - 86400) * 1000},
}}


def write(path, data):
    path.write_text(json.dumps({"etag": "e", "checked_at": time.time(), "fetched_at": time.time(), "data": data}))


def test_reasons_and_dates():
    assert U.note_date("Online servers shut down on December 16th, 2021.") == "16.12.2021"
    assert U.note_date("Servers were shutdown December 8th 2023.") == "08.12.2023"
    assert U.note_date("The servers closed on 25 August 2026") == "25.08.2026"
    assert U.reason("Online servers shut down on December 16th, 2021.") == "Server abgeschaltet am 16.12.2021"
    assert U.reason("The DLC was delisted in 2019") == "nicht mehr im Store"
    assert U.reason("The game always freezes in the tutorial") == "wegen eines Fehlers im Spiel"
    assert U.reason("Requires a special peripheral.").startswith("Hinweis: Requires")


def test_lists_load_and_find(tmp_path):
    write(tmp_path / "u.json", LIST)
    db = U.UnobtainableList(str(tmp_path / "u.json"))
    assert db.ready and not db.due()
    assert [e.id for e in db.find(["Grand Theft Auto V™"])] == ["2093"]
    assert len(db.find(["GTA V", "Grand Theft Auto 5"])) == 1           # römisch = arabisch
    mag = db.find(["MAG"])
    assert all(e.whole for e in mag) and {e.label for e in mag} == {"PS3", "PS3 JP"}
    assert db.find(["Grand Theft Auto IV"]) == []                       # andere Zahl, anderes Spiel
    assert U.UnobtainableList(str(tmp_path / "missing.json")).ready is False


@pytest.fixture
def com(tmp_path):
    from test_community_archive import FakePSN
    from votebot.community import LinkStore, PSNCommunity
    c = PSNCommunity({"psn_community": {"enabled": True, "cooldown": 0}}, FakePSN(),
                     LinkStore(str(tmp_path / "psn_links.json")))
    write(tmp_path / "u.json", LIST)
    write(tmp_path / "s.json", SHUTDOWNS)
    c.unobtainable = U.UnobtainableList(str(tmp_path / "u.json"))
    c.shutdowns = U.ShutdownList(str(tmp_path / "s.json"))

    async def meant(q):
        return None
    c.igdb.meant = meant
    return c


def test_command(com):
    from test_community_archive import ask
    # Ohne Community-Daten: Zahl der Trophäen, Grund auf Deutsch
    assert ask(com, "!unobtainable grand theft auto v") == ("🚫 Grand Theft Auto V – nicht mehr erreichbar · PS3: 27 Trophäen, "
                                               "keine Platin mehr – Server abgeschaltet am 16.12.2021")
    assert ask(com, "!unerreichbar mag") == "🚫 MAG – nicht mehr erreichbar · PS3, PS3 JP: komplett – Server abgeschaltet am 28.01.2014"
    out = ask(com, "!unobtainable fifa 19")             # verschiedene Gründe je Plattform
    assert "PS3: 2 Trophäen, keine Platin mehr (Server abgeschaltet am 14.02.2023)" in out
    assert "PS4: 3 Trophäen, keine Platin mehr (Server abgeschaltet am 06.11.2023)" in out
    assert ask(com, "!unobtainable call of duty black ops 3").endswith("– wegen eines Fehlers im Spiel")
    assert ask(com, "!unobtainable pga tour 2k23").startswith("⚠️ Server-Abschaltung am ")
    assert ask(com, "!unobtainable old game").startswith("⚠️ Old Game: Die Server wurden am ")   # schon abgeschaltet
    assert ask(com, "!unobtainable bloodborne") == "✅ bloodborne: Bei PSNP+ sind keine unerreichbaren Trophäen gemeldet."
    assert "So geht's: !unobtainable <Spiel>" in ask(com, "!unobtainable")


def test_command_uses_community_lists(com):
    """Mit den Listen der Community: Gesamtzahl, andere Plattformen und wer die Platin noch hat."""
    from test_community_archive import ask, build
    ask(com, "!psn link maxpower")
    ask(com, "!psn link lena_95", uid="7", name="Lena")
    build(com)

    def add(acc, np_id, platform, plat):
        com.archive.get(acc).titles.append(
            {"np_id": np_id, "name": "Grand Theft Auto V", "platform": platform, "progress": 100 if plat else 20,
             "earned": {"platinum": int(plat)},
             "defined": {"platinum": 1, "gold": 3, "silver": 8 if platform == "PS3" else 15,
                         "bronze": 47 if platform == "PS3" else 59}})
    add("1001", "NP_GTA3", "PS3", True)
    add("1002", "NP_GTA4", "PS4", True)
    out = ask(com, "!unobtainable grand theft auto v")
    assert out == ("🚫 Grand Theft Auto V – nicht mehr erreichbar · PS3: 27 von 59 Trophäen, keine Platin mehr – "
                   "Server abgeschaltet am 16.12.2021 · PS4: alles erreichbar · Platin auf PS3 noch geholt: Zuschauer")


def test_entries_by_platform_and_region(tmp_path):
    write(tmp_path / "u.json", {"list": {
        "1": {"title": "Borderlands", "platforms": ["PS3"], "region": "JP", "trophies": [1]},
        "2": {"title": "Warface", "platforms": ["PS4"], "region": "NA", "trophies": [1]},
        "3": {"title": "VR Game", "platforms": ["VR"], "trophies": [2]}}})
    db = U.UnobtainableList(str(tmp_path / "u.json"))

    def ids(name, platform, region=""):
        return [e.id for e in U.entries_for(db, [name], platform, region)]
    assert ids("Borderlands", "PS3") == []                 # Region unbekannt: nur Japan zählt nicht
    assert ids("Borderlands", "PS3", "JP") == ["1"]
    assert ids("Warface", "PS4") == ids("Warface", "PS4", "EU/NA") == ["2"]
    assert ids("Warface", "PS4", "EU") == [] == ids("Warface", "PS5")
    assert ids("VR Game", "PS4") == ["3"]


def test_games_in_profile(com):
    """!unobtainablegames: Platins und 100 %, die heute nicht mehr gehen."""
    from test_community_archive import ask
    ask(com, "!psn link maxpower")

    def game(np_id, name, platform, plat, progress):
        return {"np_id": np_id, "name": name, "platform": platform, "progress": progress,
                "earned": {"platinum": int(plat)}, "defined": {"platinum": 1}}
    games = []
    asked = []

    async def titles(acc, fresh=False):
        return games

    async def english(acc, lang=None):
        asked.append(lang)
        return [{"np_id": "N5", "name": "MAG"}]
    com.titles, com.psn.trophy_titles = titles, english
    assert "noch keine Platin" in ask(com, "!unobtainablegames")
    games += [game("N0", "Bloodborne", "PS4", True, 100)]
    assert ask(com, "!unobtainablegames").startswith("✅ MaxPower: Alle Platins")
    games += [game("N1", "Grand Theft Auto V", "PS3", True, 100), game("N2", "Grand Theft Auto V", "PS4", True, 100),
              game("N3", "FIFA 19", "PS4", True, 80),            # Platin ja, 100 % nein
              game("N4", "FIFA 19", "PS3", False, 40),           # nicht geschafft: zählt nicht
              game("N5", "Deutscher Name", "PS3", False, 100)]   # nur über den englischen Namen zu finden
    out = ask(com, "!unobtainableplats")
    assert out == ("🚫 MaxPower hat 2 Platins und 2 Spiele auf 100 %, die heute nicht mehr erreichbar sind: "
                   "Grand Theft Auto V (PS3) · FIFA 19 (PS4) · Deutscher Name (PS3), nur 100 %")
    assert asked == ["en-US"]                              # einmal am Tag, nicht je Aufruf


def test_not_loaded_yet(tmp_path):
    from test_community_archive import FakePSN, ask
    from votebot.community import LinkStore, PSNCommunity
    c = PSNCommunity({"psn_community": {"enabled": True, "cooldown": 0}}, FakePSN(),
                     LinkStore(str(tmp_path / "psn_links.json")))
    c.unobtainable = U.UnobtainableList(str(tmp_path / "u.json"))
    c.unobtainable.failed_at = time.time()               # Server nicht erreichbar, keine Daten
    c.shutdowns = U.ShutdownList(str(tmp_path / "s.json"))
    c.shutdowns.failed_at = time.time()
    assert "gerade nicht erreichbar" in ask(c, "!unobtainable gta 5")


def test_refresh_rejects_wrong_format(tmp_path):
    from test_psnguides import _Resp, _Session
    db = U.UnobtainableList(str(tmp_path / "u.json"),
                            session_factory=lambda: _Session([], [_Resp(200, b'{"version": 2}', '"e"')]))
    assert run(db.refresh()) is False and not db.ready
    db = U.UnobtainableList(str(tmp_path / "u.json"),
                            session_factory=lambda: _Session([], [_Resp(200, json.dumps(LIST).encode(), '"e"')]))
    assert run(db.refresh()) is True and db.ready
    assert U.UnobtainableList(str(tmp_path / "u.json")).find(["MAG"])     # gespeichert
