"""Schwierigkeit aus Trophäen-Guides (PSNP+ Guide-Sammlung): Nachschlagen, Befehle, tägliches Auffrischen."""
import json
import time

from conftest import run

from votebot import psnguides as P

RAW = {
    "2603": {"n": "Bloodborne Trophy Guide", "g": [3431], "r": [7, 1, 50], "t": [1, 6, 7, 20], "d": 1, "u": ["A"]},
    "bloodborne/guide/": {"n": "Bloodborne Trophy Guide", "g": [3431], "r": [8, 1, 50], "t": [1, 6, 7, 20], "d": 2,
                          "u": ["B"]},
    "3607": {"n": "Bloodborne - The Old Hunters DLC Trophy Guide", "g": [3431], "r": [9, 1, 15], "t": [0, 1, 1, 4],
             "d": 3, "u": ["A"]},
    "100": {"n": "Elden Ring Trophy Guide & Roadmap", "g": [9000], "r": [6, 1, 80], "t": [1, 5, 10, 26], "d": 4,
            "u": ["C"]},
    "101": {"n": "Elden Ring Collectibles Guide", "g": [9000], "r": [3, 1, 20], "d": 5, "u": ["C"]},
    "102": {"n": "The Elder Scrolls Online Trophy Guide", "g": [11], "r": [9, 1, 600], "d": 5, "u": ["C"]},
    "103": {"n": "Secret of Mana Trophy Guide", "g": [12], "r": [3, 1, 25], "d": 5, "u": ["C"]},
    "104": {"n": "Killzone 3 Multiplayer Trophy Guide", "g": [13], "r": [3, 1, 25], "d": 5, "u": ["C"]},
    "105": {"n": "The Sims 3 Trophy Guide", "g": [14], "r": [3, 1, 30], "d": 5, "u": ["C"]},
    "106": {"n": "The Sims 3: Pets Trophy Guide", "g": [15], "r": [2, 1, 20], "d": 5, "u": ["C"]},
    "200": {"n": "Fall Guys Trophy Guide", "g": [7], "r": [10, 100, 60], "d": 6, "u": ["D"]},
    "300": {"n": "Saints Row IV: Re-Elected Trophy Guide", "g": [50, 51], "r": [3, 1, 43], "d": 7, "u": ["E"]},
    "301": {"n": "Saints Row IV - Enter the Dominatrix DLC Trophy Guide", "g": [51], "r": [2, 1, 3], "d": 8, "u": ["E"]},
    "302": {"n": "Saints Row IV - How the Saints Save Christmas DLC Trophy Guide", "g": [51], "r": [2, 1, 2], "d": 9,
            "u": ["E"]},
}


def make_db(tmp_path, raw=RAW):
    path = tmp_path / "psn_guides.json"
    path.write_text(json.dumps({"etag": "e1", "checked_at": time.time(), "fetched_at": time.time(), "guides": raw}))
    return P.GuideDB(str(path))


def test_find_base_and_dlcs(tmp_path):
    db = make_db(tmp_path)
    gg = db.find(["Bloodborne™"])
    assert gg.name == "Bloodborne" and len(gg.base) == 2
    assert P.difficulty_text(gg.base) == "7,5/10 (Guides 7–8)" and P.hours(gg.base) == 50
    assert list(gg.dlcs) == ["The Old Hunters"] and P.difficulty_text(gg.dlcs["The Old Hunters"]) == "9/10"
    assert [g.source for g in gg.base] == ["PSNProfiles", "PlayStationTrophies"]
    sr = db.find(["Saints Row IV: Re-elected"])
    assert list(sr.dlcs) == ["Enter the Dominatrix", "How the Saints Save Christmas"]
    er = db.find(["ELDEN RING™"])
    assert len(er.base) == 1                       # Sammel-Guide zählt nicht
    assert P.runs(db.find(["Fall Guys"]).base) == 0   # „100 Durchgänge“ ist kein echter Wert
    assert db.find(["Tetris"]) is None
    # Wörter wie „Online“, „Secret“ oder „Multiplayer“ gehören hier zum Spielnamen.
    assert db.find(["The Elder Scrolls® Online"]).name == "The Elder Scrolls Online"
    assert db.find(["Secret of Mana"]) and db.find(["Killzone 3 – Mehrspieler"]).name == "Killzone 3 Multiplayer"
    assert db.find(["Mittelerde: Schatten des Krieges", "Bloodborne"]).name == "Bloodborne"   # nächster Name zählt


def test_commands(tmp_path):
    from test_community_archive import FakePSN, ask
    from votebot.community import LinkStore, PSNCommunity
    cfg = {"psn_community": {"enabled": True, "cooldown": 0}}
    com = PSNCommunity(cfg, FakePSN(), LinkStore(str(tmp_path / "psn_links.json")))
    com.guides = make_db(tmp_path)
    out = ask(com, "!platinfo bloodborne")
    assert out == "🏆 Bloodborne – Platin: Schwierigkeit 7,5/10 (Guides 7–8) · ca. 50 Std. · 1 Durchgang (2 Guides via PSNP+)"
    out = ask(com, "!100%info bloodborne")
    assert out == ("💯 Bloodborne – 100 %: Schwierigkeit bis 9/10 · zusammen ca. 65 Std. · Platin 7,5/10 (Guides 7–8) · "
                   "ca. 50 Std. · The Old Hunters 9/10 · ca. 15 Std. · ⚠️ schwerer als die Platin: The Old Hunters")
    assert "So geht's: !100%info <Spiel>" in ask(com, "!100%info")
    assert ask(com, "!100info elden ring").startswith("💯 Elden Ring – 100 % ist hier die Platin (keine DLC-Guides)")
    assert ask(com, "!schwierigkeit tetris").startswith("Zu „tetris“ kenne ich keinen Trophäen-Guide mit Schwierigkeit.")
    assert "So geht's: !platinfo <Spiel>" in ask(com, "!platinfo")
    com.current_game = lambda: {"name": "Saints Row IV: Re-Elected", "np_id": "NPWR07410_00"}
    assert ask(com, "!platinfo").startswith("🏆 Saints Row IV: Re-Elected – Platin: Schwierigkeit 3/10")
    # Deutscher Listenname: „Die Sims 3“ ist der Guide „The Sims 3“, nicht „The Sims 3: Pets“,
    # auch wenn die Spieledatenbank Pets für passender hält (echter Fall aus dem Stream).
    com.streamer_titles = lambda: [{"np_id": "NP_S3", "name": "Die\xa0Sims™\xa03", "platform": "PS3"}]

    async def meant(q):
        return {"name": "The Sims 3: Pets", "names": ["The Sims 3: Pets"]}
    com.igdb.meant = meant
    assert ask(com, "!platinfo die sims 3").startswith("🏆 The Sims 3 – Platin: Schwierigkeit 3/10")


def test_commands_show_rarity_from_archive(tmp_path):
    from test_community_archive import FakePSN, ask
    from votebot.community import LinkStore, PSNCommunity
    com = PSNCommunity({"psn_community": {"enabled": True, "cooldown": 0}}, FakePSN(),
                       LinkStore(str(tmp_path / "psn_links.json")))
    com.guides = make_db(tmp_path)
    com.store.links = {"1": {"twitch": "Max", "online_id": "Max", "account_id": "1001"}}
    arc = com.archive.get("1001")
    arc.titles = [{"np_id": "NP_BB", "name": "Bloodborne™", "platform": "PS4", "progress": 100, "has_groups": True,
                   "earned": {"platinum": 1}, "defined": {"platinum": 1}, "last_updated": "x"}]
    arc.games = {"NP_BB": {"updated": "x", "t": [[0, "platinum", 1, 6.9], [40, "gold", 2, 6.3], [1, "bronze", 3, 80.0]]}}
    assert "6,9 % aller Spieler haben sie" in ask(com, "!platinfo bloodborne")
    assert ask(com, "!100%info bloodborne").endswith("höchstens 6,3 % haben alles")


class _Resp:
    def __init__(self, status, body=b"", etag=""):
        self.status, self._body, self.headers = status, body, {"ETag": etag}
        self.content = self

    async def iter_chunked(self, n):
        for i in range(0, len(self._body), 7):        # absichtlich kleine Blöcke
            yield self._body[i:i + 7]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, log, answers):
        self.log, self.answers = log, answers

    def get(self, url, headers=None):
        self.log.append(dict(headers or {}))
        return self.answers.pop(0)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def test_refresh_daily_with_etag(tmp_path):
    log, answers = [], [_Resp(200, json.dumps(RAW).encode(), '"e1"'), _Resp(304)]
    db = P.GuideDB(str(tmp_path / "g.json"), session_factory=lambda: _Session(log, answers))
    assert not db.ready and db.due()
    run(db.ensure())                                   # ohne Daten: wartet auf den ersten Download
    assert db.ready and log == [{}]
    assert not db.due()                                # erst morgen wieder
    db.checked_at -= P.CHECK_EVERY + 1
    run(db.refresh())
    assert log[-1] == {"If-None-Match": '"e1"'}        # unverändert: nichts neu geladen
    again = P.GuideDB(str(tmp_path / "g.json"))        # übersteht einen Neustart
    assert again.ready and again.etag == '"e1"' and not again.due()


def test_refresh_failure_keeps_old_data(tmp_path):
    db = make_db(tmp_path)
    db.checked_at = 0
    db.session_factory = lambda: _Session([], [_Resp(500)])
    assert run(db.refresh()) is False
    assert db.ready and not db.due()                   # alte Daten bleiben, eine Stunde Pause


# Echter Fall: Original (2005, PS3/PS4) und Remake (2023, PS4/PS5) heißen beide „Resident Evil 4“.
# Der Separate-Ways-Guide gehört zum Remake; PowerPyx nennt ihn „RE4: Separate Ways“ ohne „DLC“.
OLD, NEW = 1397520000000, 1680000000000          # 2014 / 2023 in ms
RE4 = {
    "534": {"n": "Resident Evil 4 Trophy Guide", "g": [1052, 5223], "r": [4, 2, 25], "d": OLD},
    "4962": {"n": "Resident Evil 4 Trophy Guide", "g": [5223, 1052], "r": [4, 2, 25], "d": OLD + 1},
    "16426": {"n": "Resident Evil 4 Trophy Guide", "g": [21539, 21540], "r": [6, 7, 50], "d": NEW},
    "re4-remake/": {"n": "Resident Evil 4 Remake Trophy Guide", "g": [21539, 21540], "r": [5, 1, 40], "d": NEW},
    "re4/guide/": {"n": "Resident Evil 4 (2023) Trophy Guide", "g": [21539, 21540], "r": [8, 3, 45], "d": NEW},
    "17681": {"n": "Resident Evil 4 - Separate Ways DLC Trophy Guide", "g": [21539, 21540], "r": [6, 3, 12],
              "d": NEW + 5},
    "re4-sw/": {"n": "RE4: Separate Ways Trophy Guide", "g": [21540, 21539], "r": [5, 1, 12], "d": NEW + 6},
    # Fehler in der Quelle: der Guide zum ersten Teil trägt die Spielnummer von Teil 2
    "rdr2": {"n": "Red Dead Redemption 2 Trophy Guide", "g": [8370], "r": [5, 1, 200], "d": NEW},
    "rdr/guide/": {"n": "Red Dead Redemption Trophy Guide", "g": [8370], "r": [6.5, 1, 60], "d": NEW},
}


def test_same_name_picks_version_by_platform(tmp_path):
    db = make_db(tmp_path, RE4)
    old = db.find(["Resident Evil 4"], {"PS3"})
    assert [g.key for g in old.base] == ["534", "4962"] and old.dlcs == {}
    new = db.find(["Resident Evil 4"], {"PS4", "PS5"})
    assert new.name == "Resident Evil 4"
    assert {g.key for g in new.base} == {"16426", "re4-remake/", "re4/guide/"}   # Remake/(2023) zählen mit
    assert list(new.dlcs) == ["Separate Ways"] and {g.key for g in new.dlcs["Separate Ways"]} == {"17681", "re4-sw/"}
    rdr = db.find(["Red Dead Redemption 2"])
    assert [g.key for g in rdr.base] == ["rdr2"]                                  # Teil 1 bleibt draußen


def test_find_dlc_directly(tmp_path):
    db = make_db(tmp_path, RE4)
    for q in ("Resident Evil 4 Separate Ways", "RE4 Separate Ways", "Separate Ways"):
        gg = db.find([q])
        assert gg.dlc and gg.name == "Resident Evil 4 – Separate Ways", q
        assert {g.key for g in gg.base} == {"17681", "re4-sw/"}
    assert db.find(["Bloodborne The Old Hunters"]) is None      # anderes Spiel, nicht in dieser Sammlung
    bb = make_db(tmp_path).find(["Bloodborne The Old Hunters"])
    assert bb.dlc and bb.name == "Bloodborne – The Old Hunters"


def test_dlc_commands(tmp_path):
    from test_community_archive import FakePSN, ask
    from votebot.community import LinkStore, PSNCommunity
    com = PSNCommunity({"psn_community": {"enabled": True, "cooldown": 0}}, FakePSN(),
                       LinkStore(str(tmp_path / "psn_links.json")))
    com.guides = make_db(tmp_path, RE4)
    out = ask(com, "!platinfo resident evil 4 separate ways")
    assert out == "🧩 Resident Evil 4 – Separate Ways (DLC): Schwierigkeit 5,5/10 (Guides 5–6) · ca. 12 Std. · 2 Durchgänge (2 Guides via PSNP+)"
    assert ask(com, "!100%info resident evil 4 separate ways") == out


# Echter Fall: Demon's Souls (PS3, 2009) und das Remake (PS5, 2020) heißen gleich; ein PS3-Guide
# von 2010 trägt in der Quelle die Spielnummer des Remakes.
DS = {
    "ds3": {"n": "Demon's Souls Trophy Guide", "g": [104, 475, 476], "r": [8, 2, 50], "d": OLD},
    "ds-old/guide/": {"n": "Demon's Souls Trophy Guide", "g": [11792], "r": [8, 2, 100], "d": 1269216000000},
    "ds5": {"n": "Demon's Souls Trophy Guide", "g": [11792], "r": [7, 1, 40], "d": NEW},
    "ds5-pp/": {"n": "Demon’s Souls PS5 Trophy Guide", "g": [11792], "r": [7, 2, 50], "d": NEW + 1},
}


def test_same_name_old_and_remake_with_misfiled_guide(tmp_path):
    db = make_db(tmp_path, DS)
    new = db.find(["Demon's Souls"], {"PS3", "PS5"})
    assert new.era == "new" and {g.key for g in new.base} == {"ds5", "ds5-pp/"}       # ohne den Guide von 2010
    old = db.find(["Demon's Souls"], {"PS3"})
    assert old.era == "old" and {g.key for g in old.base} == {"ds3", "ds-old/guide/"}
    assert make_db(tmp_path).find(["Bloodborne"]).era is None                         # nur ein Spiel


def test_platinfo_picks_version_from_query(tmp_path):
    from test_community_archive import FakePSN, ask
    from votebot.community import LinkStore, PSNCommunity
    com = PSNCommunity({"psn_community": {"enabled": True, "cooldown": 0}}, FakePSN(),
                       LinkStore(str(tmp_path / "psn_links.json")))
    com.guides = make_db(tmp_path, DS)
    lists = [{"np_id": "NPWR00245_00", "name": "Demon's Souls", "platform": "PS3"},
             {"np_id": "NPWR20277_00", "name": "Demon's Souls", "platform": "PS5"},
             {"np_id": "NPWR20277_00", "name": "Demon's Souls", "platform": "PS5"}]

    async def names(arg, cmd):
        return ["Demon's Souls"], arg.strip(), list(lists), None
    com._game_names = names
    out = ask(com, "!platinfo Demon's Souls")
    assert out.startswith("🏆 Demon's Souls (PS5) – Platin: Schwierigkeit 7/10")
    assert out.endswith("· PS3-Fassung: !platinfo Demon's Souls PS3")
    assert ask(com, "!platinfo Demon's Souls PS3").startswith("🏆 Demon's Souls (PS3) – Platin: Schwierigkeit 8/10")
    assert ask(com, "!platinfo Demon's Souls Remake").startswith("🏆 Demon's Souls (PS5)")
    assert ask(com, "!100%info Demon's Souls PS5").startswith("💯 Demon's Souls (PS5) – 100 %")


def test_commands_find_guides_without_igdb(tmp_path):
    """Ohne IGDB-Treffer: englischer PSN-Name aus der Trophäenliste und Schreibweisen wie „DIRT5™“
    oder „… The Complete Edition“ führen trotzdem zum Guide."""
    from test_community_archive import FakePSN, ask
    from votebot.community import LinkStore, PSNCommunity
    raw = {
        "1": {"n": "Indiana Jones and the Great Circle Trophy Guide", "g": [1], "r": [3, 1, 45], "d": 1, "u": ["A"]},
        "2": {"n": "Dirt 5 Trophy Guide", "g": [2], "r": [3, 1, 25], "d": 1, "u": ["A"]},
        "3": {"n": "BioShock Infinite Trophy Guide", "g": [3], "r": [6, 2, 20], "d": 1, "u": ["A"]},
        "4": {"n": "LEGO Ninjago Movie: The Video Game Trophy Guide", "g": [4], "r": [2, 1, 18], "d": 1, "u": ["A"]},
    }
    com = PSNCommunity({"psn_community": {"enabled": True, "cooldown": 0}}, FakePSN(),
                       LinkStore(str(tmp_path / "psn_links.json")))
    com.guides = make_db(tmp_path, raw)

    async def meant(q):
        return None
    com.igdb.meant = meant
    games = {"NP_IJ": "Indiana Jones und der Große Kreis", "NP_D5": "DIRT5™",
             "NP_BI": "BioShock Infinite: The Complete Edition", "NP_LN": "The LEGO® NINJAGO® Movie Video Game"}
    com.streamer_titles = lambda: [{"np_id": k, "name": v, "platform": "PS5"} for k, v in games.items()]
    com.english_name = {"NP_IJ": "Indiana Jones and the Great Circle"}.get
    for np_id, name in games.items():
        com.current_game = lambda np_id=np_id, name=name: {"name": name, "np_id": np_id}
        assert ask(com, "!platinfo").startswith("🏆 "), name
    assert "Indiana Jones and the Great Circle" in ask(com, "!platinfo indiana jones und der große kreis")
    assert ask(com, "!platinfo dirt5").startswith("🏆 Dirt 5")


SHORT = {
    "1": {"n": "Grand Theft Auto IV Trophy Guide", "g": [12], "r": [8, 1, 70], "t": [1, 3, 5, 42], "d": 1, "u": ["A"]},
    "2": {"n": "Grand Theft Auto IV - TLAD DLC Trophy Guide", "g": [12], "r": [2, 1, 6], "d": 1, "u": ["A"]},
    "3": {"n": "The Elder Scrolls V: Skyrim Trophy Guide", "g": [1161], "r": [5, 1, 125], "t": [1, 1, 14, 35],
          "d": 1, "u": ["A"]},
    "4": {"n": "Plants vs. Zombies: Garden Warfare Trophy Guide", "g": [2802], "r": [3, 1, 25], "t": [1, 3, 10, 32],
          "d": 1, "u": ["A"]},
    "5": {"n": "Call of Duty: Modern Warfare 3 Trophy Guide", "g": [1154], "r": [7, 1, 35], "t": [1, 1, 12, 37],
          "d": 1, "u": ["A"]},
    "6": {"n": "Call of Duty: Modern Warfare III Trophy Guide", "g": [24463], "r": [6, 1, 60], "t": [1, 5, 5, 29],
          "d": 1, "u": ["A"]},
    "7": {"n": "Call of Duty: Modern Warfare 3 - Modern Warfare 3 - Vertigo DLC Trophy Guide", "g": [1154],
          "r": [4, 2, 2], "d": 1, "u": ["A"]},
}


def counts(p, g, s, b):
    return [{"platinum": p, "gold": g, "silver": s, "bronze": b}]


def test_short_sony_names(tmp_path):
    """Sony kürzt Namen ab („GTA IV“) oder lässt die Serie weg („Skyrim“, „Modern Warfare® 3“)."""
    db = make_db(tmp_path, SHORT)
    gta = db.find(["GTA IV"], {"PS3"}, counts(1, 3, 5, 57))     # Liste mit DLCs: mehr Bronze
    assert gta.name == "Grand Theft Auto IV" and list(gta.dlcs) == ["TLAD"]
    assert db.find(["Skyrim"], {"PS4"}, counts(1, 1, 20, 54)).name == "The Elder Scrolls V: Skyrim"
    assert db.find(["PvZ Garden Warfare"], {"PS4"}).name == "Plants vs. Zombies: Garden Warfare"
    mw3 = db.find(["Modern Warfare® 3"], {"PS3"}, counts(1, 1, 25, 50))
    assert mw3.name == "Call of Duty: Modern Warfare 3" and list(mw3.dlcs) == ["Vertigo"]
    assert db.find(["Modern Warfare® 3"], {"PS5"}, counts(1, 5, 5, 29)).name == "Call of Duty: Modern Warfare III"
    assert db.find(["Modern Warfare® 3"], {"PS3"}) is None                 # ohne Zahlen nicht eindeutig
    assert db.find(["Skyrim"], {"PS4"}, counts(1, 0, 0, 10)) is None       # Zahlen passen nicht
    assert db.find(["GTA"], {"PS3"}) is None


def test_sony_spellings(tmp_path):
    """Unicode-Zahlzeichen, angehängte Trophäen-Wörter, Marken davor, fehlender Untertitel."""
    raw = {
        "1": {"n": "Dark Souls II Trophy Guide", "g": [1], "r": [6, 2, 70], "t": [1, 4, 10, 28], "d": 1, "u": ["A"]},
        "2": {"n": "Silence Trophy Guide", "g": [2], "r": [2, 1, 10], "d": 1, "u": ["A"]},
        "3": {"n": "NHL 20 Trophy Guide", "g": [3], "r": [4, 1, 50], "d": 1, "u": ["A"]},
        "4": {"n": "Sly 2: Band of Thieves Trophy Guide", "g": [4], "r": [3, 1, 15], "t": [1, 2, 9, 22], "d": 1,
              "u": ["A"]},
        "5": {"n": "Batman: The Telltale Series Trophy Guide", "g": [5], "r": [1, 1, 10], "t": [1, 2, 9, 22], "d": 1,
              "u": ["A"]},
        "6": {"n": "Batman: Arkham Knight Trophy Guide", "g": [6], "r": [6, 1, 70], "t": [1, 5, 14, 27], "d": 1,
              "u": ["A"]},
    }
    db = make_db(tmp_path, raw)
    assert db.find(P.name_variants(["DARK SOULS Ⅱ"])).name == "Dark Souls II"
    assert db.find(P.name_variants(["Silence Trophy Pack"])).name == "Silence"
    assert db.find(P.name_variants(["EA SPORTS™ NHL™ 20"])).name == "NHL 20"
    assert db.find(["Sly 2"], {"PS3"}, counts(1, 2, 9, 22)).name == "Sly 2: Band of Thieves"
    assert db.find(["Sly 2"]).name == "Sly 2: Band of Thieves"              # eindeutig
    assert db.find(["Sly 2"], {"PS3"}, counts(1, 2, 9, 30)) is None          # ohne Untertitel nur genau
    assert db.find(["Batman"]) is None                                        # mehrdeutig
    assert db.find(["Batman"], {"PS3"}, counts(1, 2, 9, 22)).name == "Batman: The Telltale Series"


def test_short_name_ambiguous_by_counts(tmp_path):
    """„MONOPOLY®“ ist „New Monopoly“; „Monopoly: Star Wars …“ hat zufällig dieselben Zahlen."""
    raw = {
        "1": {"n": "New Monopoly Trophy Guide", "g": [1], "r": [2, 1, 20], "t": [1, 5, 15, 10], "d": 1, "u": ["A"]},
        "2": {"n": "Monopoly: Star Wars Heroes vs. Villains Trophy Guide", "g": [2], "r": [2, 1, 20],
              "t": [1, 5, 15, 10], "d": 1, "u": ["A"]},
    }
    db = make_db(tmp_path, raw)
    assert db.find(["MONOPOLY®"], {"PS5"}, counts(1, 5, 15, 10)) is None


def test_guide_urls_and_preference():
    def g(key, a, t=(1, 1, 1, 1), d=1):
        return P.Guide(key, {"n": "X Trophy Guide", "a": a, "r": [3, 1, 5], "t": list(t), "d": d})
    assert g("torn-trophy-guide/", 4386).url == "https://knoef.info/torn-trophy-guide/"
    assert g("far-cry-5/guide/", 33064).url == "https://www.playstationtrophies.org/game/far-cry-5/guide/"
    assert g("trophy-tom/mixtape-trophy-guide/", 148000).url == "https://www.trophytom.com/mixtape-trophy-guide/"
    assert g("unbekannt/", 0).url == "" and g('x" onclick="/', 16).url == ""
    pyx, old, new = g("x-roadmap/", 16, d=9), g("1", 1), g("2", 1, (1, 2, 2, 2), d=5)
    assert P.best_link([pyx, old, new])["url"].endswith("/guide/2")
    assert P.best_link([pyx, old, new], [1, 1, 1, 1])["url"].endswith("/guide/1")   # gleiche Trophäenzahlen
    assert P.best_link([pyx])["source"] == "PowerPyx" and P.best_link([g("unbekannt/", 0)]) is None


def test_match_dlc_groups():
    def g(key, t):
        return P.Guide(key, {"n": "Far Cry 5 DLC Trophy Guide", "a": 1, "r": [3, 1, 5], "t": t})
    a, a2, b, c = g("1", [0, 1, 1, 5]), g("2", [1, 2, 10, 38]), g("3", [0, 1, 1, 5]), g("4", [0, 0, 2, 6])
    gg = P.GameGuides("Far Cry 5", [], {"Hours of Darkness": [a], "Hours of Darkness Vietnam": [a2],
                                        "Lost on Mars": [b], "Season 2": [c]})

    def group(names, counts):
        return {"names": names, "counts": counts}
    groups = {"001": group(["Düstere Stunden"], [0, 1, 1, 5]), "002": group(["Far Cry®5: Lost on Mars"], [0, 1, 1, 5]),
              "003": group(["Season 3"], [0, 0, 1, 6])}
    # Zahlen im Namen müssen stimmen; ohne passenden Namen lieber kein Guide
    assert P.match_groups(gg, groups, by_counts=False) == {"002": [b]}
    groups["001"]["names"].append("Hours of Darkness")
    assert P.match_groups(gg, groups) == {"001": [a, a2], "002": [b]}
    # eindeutig gleiche Trophäenzahlen
    groups["003"] = group(["Zweite Staffel"], [0, 0, 2, 6])
    assert P.match_groups(gg, groups)["003"] == [c]
