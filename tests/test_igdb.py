"""Spieledatenbank IGDB: Jahreszahlen, Namensvergleich, Zwischenspeicher, Ausfall."""
import asyncio
import json

from votebot import igdb


def run(coro):
    return asyncio.run(coro)


def test_year_and_names():
    assert igdb.year_of("need for speed 2015") == ("need for speed", 2015)
    assert igdb.list_key("Battlefield 4™-Trophäen") == "battlefield 4"
    assert igdb.same_game("The Elder Scrolls V: Skyrim", "The Elder Scrolls 5: Skyrim")
    assert igdb.same_game("Fortnite", "FORTNITE™")
    assert igdb.same_game("Minecraft", "Minecraft: PlayStation®3 Edition")
    assert not igdb.same_game("Need for Speed", "Need for Speed™ Heat")
    assert not igdb.same_game("Fortnite", "Uncharted: Drake's Fortune™")
    assert not igdb.same_game("Grand Theft Auto V", "Grand Theft Auto VI")
    assert not igdb.same_game("Call of Duty: Black Ops II", "Call of Duty®: Black Ops 4")
    assert not igdb.same_game("Call of Duty: Black Ops II", "Call of Duty®: Black Ops")
    assert igdb.same_game("Call of Duty: Black Ops II", "Call of Duty®: Black Ops 2")


class FakeResp:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, content_type=None):
        return self.body

    async def text(self):
        return json.dumps(self.body)


class FakeSession:
    def __init__(self, log, games, fail=False):
        self.log, self.games, self.fail = log, games, fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def post(self, url, data=None, headers=None):
        self.log.append((url, data))
        if self.fail:
            raise OSError("kein Netz")
        if url == igdb.TOKEN_URL:
            return FakeResp(200, {"access_token": "tok", "expires_in": 3600})
        # Wie die echte Suche: "need for speed 2015" findet nichts, das Jahr steht in keinem Namen
        return FakeResp(200, [] if "2015" in data else self.games)


GAMES = [
    {"name": "Need for Speed", "first_release_date": 1446768000, "total_rating_count": 300,   # 2015
     "alternative_names": [{"name": "NFS 2015"}]},
    {"name": "Need for Speed: Most Wanted", "first_release_date": 1351641600, "total_rating_count": 900,
     "alternative_names": [{"name": "Need For Speed 2012"}]},
    {"name": "Need for Speed Heat", "first_release_date": 1573171200, "total_rating_count": 400},
]


def make(tmp_path, games=GAMES, fail=False, secret="s"):
    log = []
    cfg = {"twitch": {"client_id": "id", "client_secret": secret}}
    db = igdb.IGDB(lambda: cfg, str(tmp_path / "igdb.json"), lambda: FakeSession(log, games, fail))
    return db, log


def test_meant_game_uses_year_and_exact_name(tmp_path):
    db, log = make(tmp_path)
    assert run(db.meant("need for speed 2015"))["name"] == "Need for Speed"
    assert run(db.meant("need for speed"))["name"] == "Need for Speed"     # genauer Name vor Beliebtheit
    assert 'search "need for speed 2015"' in log[1][1]                    # erst mit Jahreszahl …
    assert 'search "need for speed"' in log[2][1]                         # … dann als Erscheinungsjahr
    n = len(log)
    run(db.meant("Need for Speed"))                                       # aus dem Zwischenspeicher
    assert len(log) == n
    again, log2 = make(tmp_path)                                          # auch nach Neustart
    run(again.meant("need for speed"))
    assert log2 == []


def test_year_that_is_part_of_the_name(tmp_path):
    db, log = make(tmp_path, games=[{"name": "Battlefield 2042", "first_release_date": 1637280000}])
    assert run(db.meant("battlefield 2042"))["name"] == "Battlefield 2042"
    assert len([u for u, _ in log if u == igdb.GAMES_URL]) == 1


def test_without_secret_or_network_falls_back(tmp_path):
    db, log = make(tmp_path, secret="")
    assert run(db.search("fortnite")) is None and log == []
    db, log = make(tmp_path, fail=True)
    assert run(db.search("fortnite")) is None
    assert not db.available                                               # kurze Pause nach Fehlern


def test_meant_prefers_name_start_and_same_numbers(tmp_path):
    """„forza“ ist Forza Horizon, nicht der italienische Name von Force Unleashed;
    „parappa the rapper“ ohne Zahl ist die Remastered-Fassung, nicht Teil 2."""
    games = [{"name": "Star Wars: The Force Unleashed", "total_rating_count": 900,
              "alternative_names": [{"name": "Star Wars: Il Potere della Forza"}]},
             {"name": "Forza Horizon 5", "total_rating_count": 400}]
    db, _ = make(tmp_path, games=games)
    assert run(db.meant("forza"))["name"] == "Forza Horizon 5"
    games = [{"name": "PaRappa the Rapper 2", "total_rating_count": 50},
             {"name": "PaRappa the Rapper Remastered", "total_rating_count": 10}]
    (tmp_path / "b").mkdir()
    db, _ = make(tmp_path / "b", games=games)
    assert run(db.meant("parappa the rapper"))["name"] == "PaRappa the Rapper Remastered"


def test_meant_lists_other_matching_games(tmp_path):
    games = [{"name": "Grand Theft Auto: San Andreas", "total_rating_count": 4000, "alternative_names": [{"name": "GTA SA"}]},
             {"name": "Grand Theft Auto V", "total_rating_count": 6000, "alternative_names": [{"name": "GTA 5"}]},
             {"name": "Tetris", "total_rating_count": 9000}]
    db, _ = make(tmp_path, games=games)
    m = run(db.meant("gta"))
    assert m["name"] == "Grand Theft Auto: San Andreas"
    assert [g["name"] for g in m["others"]] == ["Grand Theft Auto V"]      # Tetris passt nicht
