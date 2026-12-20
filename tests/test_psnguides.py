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
