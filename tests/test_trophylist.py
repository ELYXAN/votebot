"""Trophäenliste: Spiele und Trophäen eines Kontos, Zwischenspeicher, unerreichbare Trophäen."""
from conftest import run

from test_tracker import NP_PS3, NP_PS5, make
from votebot.trophylist import TrophyList


class FakeLost:
    """Wie psnunobtainable.UnobtainableList, nur ohne Netz."""

    ready = True

    def __init__(self, entries):
        self.entries = entries

    async def ensure(self):
        pass

    def find(self, names):
        return self.entries


class Entry:
    def __init__(self, platforms, trophies, note=""):
        self.platforms, self.trophies, self.note = platforms, trophies, note

    @property
    def whole(self):
        return 0 in self.trophies

    @property
    def first(self):
        return 1 in self.trophies


def test_titles_with_summary():
    tr, client = make()
    tl = TrophyList(tr)
    out = run(tl.titles())
    assert out["own"] and out["online_id"] == "Streamer"
    assert {t["np_id"] for t in out["titles"]} == {NP_PS5, NP_PS3}
    s = out["summary"]
    assert s["games"] == 2 and s["complete"] == 1


def test_game_rows_cache_and_manual_marks():
    tr, client = make()
    tl = TrophyList(tr)
    client.earned_state[NP_PS5] = {1: {"earned": True, "earnedDateTime": "2026-12-01T10:00:00Z",
                                       "trophyEarnedRate": "80.5"}}
    g = run(tl.game(NP_PS5, "trophy2", "PS5", "A"))
    rows = {r["id"]: r for r in g["trophies"]}
    assert rows[1]["earned"] and rows[1]["rate"] == 80.5
    assert not rows[0]["earned"] and not rows[0]["lost"]
    assert g["summary"]["earned_count"] == 1 and g["summary"]["count"] == 4
    assert g["groups"]["001"] == "Federn-DLC"
    n = len(client.calls)
    run(tl.game(NP_PS5, "trophy2", "PS5", "A"))           # alles aus dem Zwischenspeicher
    assert len(client.calls) == n
    run(tl.game(NP_PS5, "trophy2", "PS5", "A", fresh=True))  # nur der Stand wird neu geholt
    assert len(client.calls) == n + 1 and "/users/" in client.calls[-1]
    # PS3: im Tracker abgehakte Trophäen zählen fürs eigene Konto mit
    tr.manual[NP_PS3] = {"1": "2026-12-02T10:00:00Z"}
    g3 = run(tl.game(NP_PS3, "trophy", "PS3", "B"))
    assert {r["id"]: r["source"] for r in g3["trophies"]}[1] == "manual"


def test_fresh_is_throttled():
    tr, client = make()
    tl = TrophyList(tr)
    run(tl.game(NP_PS5, "trophy2", "PS5", "A", fresh=True))
    try:
        run(tl.game(NP_PS5, "trophy2", "PS5", "A", fresh=True))
    except ValueError as e:
        assert "warten" in str(e)
    else:
        raise AssertionError("zweites Neuladen sofort danach muss gebremst werden")


def test_invalid_id():
    tr, _ = make()
    try:
        run(TrophyList(tr).game("abc"))
    except ValueError:
        pass
    else:
        raise AssertionError


def test_unobtainable_by_platform():
    tr, _ = make()
    lost = FakeLost([Entry(["PS5"], [1, 3], "Servers shut down on January 5th, 2024"),
                     Entry(["PS3"], [0])])
    tl = TrophyList(tr, unobtainable=lost)
    g = run(tl.game(NP_PS5, "trophy2", "PS5", "A"))
    rows = {r["id"]: r["lost"] for r in g["trophies"]}
    # PSNP+ zählt ab 1: Nummer 1 = Trophäe 0 (Platin), Nummer 3 = Trophäe 2
    assert rows == {0: True, 1: False, 2: True, 3: False}
    assert g["unobtainable"]["count"] == 2 and g["unobtainable"]["platin"] and not g["unobtainable"]["whole"]
    assert "05.01.2024" in g["unobtainable"]["reason"]
    g3 = run(tl.game(NP_PS3, "trophy", "PS3", "B"))
    assert g3["unobtainable"]["whole"] and all(r["lost"] for r in g3["trophies"])


class FakeGuides:
    """Wie psnguides.GuideDB, nur ohne Netz."""

    ready = True
    fetched_at = 1.0

    def __init__(self, found):
        self.found, self.asked = found, []

    async def ensure(self):
        pass

    def find(self, names, platforms=None, counts=None):
        self.asked.append((names, platforms))
        return self.found


def _guide(d, runs, hours):
    from votebot.psnguides import Guide
    return Guide("powerpyx/x", {"n": "X Trophy Guide", "r": [d, runs, hours], "d": 1700000000000})


def test_guides_platin_and_100_percent():
    from votebot.psnguides import GameGuides
    tr, _ = make()
    gg = GameGuides("A", [_guide(5, 2, 40), _guide(7, 2, 30)], {"Die Erweiterung": [_guide(8, 1, 15)]})
    db = FakeGuides(gg)
    tl = TrophyList(tr, guides=db)
    out = run(tl.guides_for([{"np_id": NP_PS5, "name": "Die A", "platform": "PS5"}]))[NP_PS5]
    assert out["plat"]["difficulty"] == 6 and out["plat"]["low"] == 5 and out["plat"]["high"] == 7
    assert out["plat"]["hours"] == 35 and out["plat"]["runs"] == 2
    assert out["full"] == {"difficulty": 8, "hours": 50}
    assert db.asked[0][0][:2] == ["Die A", "The A"] and db.asked[0][1] == {"PS5"}   # deutscher Artikel, Plattform
    run(tl.guides_for([{"np_id": NP_PS5, "name": "Die A", "platform": "PS5"}]))
    assert len(db.asked) == 1                                      # gemerkt
    db.fetched_at = 2.0                                            # neue Fassung der Sammlung
    run(tl.guides_for([{"np_id": NP_PS5, "name": "Die A", "platform": "PS5"}]))
    assert len(db.asked) == 2
    g = run(tl.game(NP_PS5, "trophy2", "PS5", "Die A"))
    assert g["guide"]["full"]["hours"] == 50


def test_guides_ignore_dlc_hits_and_missing():
    from votebot.psnguides import GameGuides
    tr, _ = make()
    dlc = GameGuides("A – DLC", [_guide(3, 1, 5)], {}, dlc=True)
    assert run(TrophyList(tr, guides=FakeGuides(dlc)).guides_for([{"np_id": NP_PS5, "name": "A", "platform": "PS5"}])) == {}
    assert run(TrophyList(tr, guides=FakeGuides(None)).guides_for([{"np_id": NP_PS5, "name": "A", "platform": "PS5"}])) == {}
    assert run(TrophyList(tr).guides_for([{"np_id": NP_PS5, "name": "A", "platform": "PS5"}])) == {}


def test_guides_use_english_names(tmp_path):
    """PSN liefert deutsche Namen, die Guides sind englisch: einmal englisch nachfragen, dauerhaft merken."""
    from votebot.psnguides import GameGuides
    tr, client = make()
    db = FakeGuides(GameGuides("A", [_guide(3, 1, 45)], {}))
    path = str(tmp_path / "names.json")
    tl = TrophyList(tr, guides=db, names_file=path)
    out = run(tl.title_guides())
    assert NP_PS5 in out["guides"]
    assert "en-US" in client.langs
    assert db.asked[0][0][0] == "A (en)"                      # englischer Name zuerst
    n = len(client.calls)
    tl2 = TrophyList(tr, guides=FakeGuides(db.found), names_file=path)   # nach Neustart: aus der Datei
    run(tl2.title_guides())
    assert all(lang != "en-US" for lang in client.langs[n:])


def test_names_split_glued_numbers():
    tr, _ = make()
    tl = TrophyList(tr)
    assert "DIRT 5™" in tl._names_for("X", "DIRT5™")
    assert tl._names_for("X", "Dirt 5") == ["Dirt 5"]


def test_names_without_edition_suffix():
    tr, _ = make()
    tl = TrophyList(tr)
    assert "BioShock Infinite" in tl._names_for("X", "BioShock Infinite: The Complete Edition")
    assert "DEATH STRANDING" in tl._names_for("X", "DEATH STRANDING DIRECTOR'S CUT")
    assert "BioShock 2" in tl._names_for("X", "BioShock 2 Remastered")
    for name in ("Chess Royal", "Persona 5 Royal", "Gold Rush", "Ultimate Chicken Horse"):
        assert tl._names_for("X", name) == [name]


def test_guide_values_and_link_per_group():
    """Je Trophäengruppe eigene Werte und Link; deutsche DLC-Namen über die englischen zugeordnet."""
    from votebot.psnguides import GameGuides, Guide

    def guide(key, flags, trophies, r):
        return Guide(key, {"n": "A Trophy Guide", "a": flags, "r": r, "t": trophies, "d": 1700000000000})
    base = [guide("a-trophy-guide-roadmap/", 16, [1, 1, 0, 1], [3, 1, 20]), guide("11", 1, [1, 1, 0, 1], [3, 1, 20])]
    tr, client = make()
    names = client.group_names

    async def group_names(np_id, service, lang=None):
        out = await names(np_id, service, lang)
        return {**out, "001": "A: Feather Hunt"} if lang == "en-US" else out
    client.group_names = group_names
    dlc = GameGuides("A", base, {"Feather Hunt": [guide("22", 1, [0, 0, 1, 0], [6, 2, 5])],
                                 "Other Story": [guide("33", 1, [0, 0, 1, 0], [9, 1, 9])]})
    tl = TrophyList(tr, guides=FakeGuides(dlc))
    groups = run(tl.game(NP_PS5, "trophy2", "PS5", "A"))["guide"]["groups"]
    assert groups["default"]["link"] == {"url": "https://psnprofiles.com/guide/11", "source": "PSNProfiles"}
    assert groups["001"]["difficulty"] == 6 and groups["001"]["link"]["url"].endswith("/guide/22")
    n = len(client.calls)
    run(tl.game(NP_PS5, "trophy2", "PS5", "A"))           # englische Namen gemerkt
    assert len(client.calls) == n
    # Ohne DLC-Guides keine zusätzliche Anfrage und nur das Hauptspiel
    tr, client = make()
    tl = TrophyList(tr, guides=FakeGuides(GameGuides("A", base[:1], {})))
    groups = run(tl.game(NP_PS5, "trophy2", "PS5", "A"))["guide"]["groups"]
    assert list(groups) == ["default"] and groups["default"]["link"]["source"] == "PowerPyx"
    assert "en-US" not in client.langs


def test_english_trophy_texts():
    """Umschalter DE/EN: englische Texte je Spiel einmal holen, die deutschen bleiben unberührt."""
    tr, client = make()
    get = client.get

    async def english_get(url, params=None, lang=None):
        body = await get(url, params, lang)
        if lang == "en-US" and url.endswith("/trophies"):
            return {"trophies": [{**t, "trophyName": f"EN {t['trophyId']}", "trophyDetail": "en"} for t in body["trophies"]]}
        if lang == "en-US" and url.endswith("/trophyGroups"):
            return {"trophyGroups": [{"trophyGroupId": "001", "trophyGroupName": "Feather DLC"}]}
        return body
    client.get = english_get
    tl = TrophyList(tr)
    en = run(tl.english(NP_PS5, "trophy2", "PS5"))
    assert en["trophies"][1] == {"name": "EN 1", "detail": "en"} and en["groups"] == {"001": "Feather DLC"}
    assert client.langs == ["en-US", "en-US"]
    run(tl.english(NP_PS5, "trophy2", "PS5"))                # gemerkt
    assert len(client.calls) == 2
    g = run(tl.game(NP_PS5, "trophy2", "PS5", "A"))
    assert g["trophies"][1]["name"] == "Erste Schritte" and g["groups"]["001"] == "Federn-DLC"
    n = len(client.calls)
    assert run(tl.english(NP_PS3, "trophy", "PS3"))["groups"] == {}
    assert len(client.calls) == n + 1                        # ohne DLC nur eine Anfrage
