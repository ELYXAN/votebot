"""Trophäenliste: Spiele und Trophäen eines Kontos, Zwischenspeicher, unerreichbare Trophäen."""
from conftest import run

from test_tracker import NP_PS3, NP_PS5, earn, make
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


def test_warnings_in_the_game_list():
    import time
    tr, client = make()
    tl = TrophyList(tr, unobtainable=FakeLost([Entry(["PS3"], [1, 39, 40])]))
    titles = run(tl.titles())["titles"]
    n = len(client.calls)
    w = run(tl.warnings(titles))
    assert set(w) == {NP_PS3}                              # nur die betroffene Plattform
    assert w[NP_PS3] == {"unobtainable": {"reason": "", "whole": False, "count": 3, "platin": True}}
    assert len(client.calls) == n                          # keine Anfrage an PSN

    class Shut:
        platforms, at = ["PS5"], time.time() + 86400

    tl = TrophyList(tr, shutdowns=FakeLost([Shut()]))
    w = run(tl.warnings(titles))
    assert set(w) == {NP_PS5} and w[NP_PS5]["shutdown"]["at"] == Shut.at
    assert run(TrophyList(tr).warnings(titles)) == {}      # ohne Listen


def test_unobtainable_uses_the_english_name():
    tr, _ = make()

    class ByName(FakeLost):
        def find(self, names):
            return self.entries if "The Game" in names else []

    tl = TrophyList(tr, unobtainable=ByName([Entry(["PS5"], [2])]))
    assert not run(tl.lost("Das Spiel", "PS5", NP_PS5))["ids"]
    tl._en[NP_PS5] = "The Game"
    assert run(tl.lost("Das Spiel", "PS5", NP_PS5))["ids"] == {1}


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


def test_search_url_uses_english_names():
    """Suche zu einer fehlenden Trophäe: englische Namen, Texte je Spiel nur einmal holen."""
    from urllib.parse import parse_qs, urlparse
    tr, client = make()
    get = client.get

    async def english_get(url, params=None, lang=None):
        body = await get(url, params, lang)
        if lang == "en-US" and url.endswith("/trophies"):
            return {"trophies": [{**t, "trophyName": f"First & Best {t['trophyId']}"} for t in body["trophies"]]}
        if lang == "en-US" and url.endswith("/trophyGroups"):
            return {"trophyGroups": [{"trophyGroupId": "default", "trophyGroupName": "Great Circle™ Trophies"}]}
        return body
    client.get = english_get
    tl = TrophyList(tr)

    def query(*a, **kw):
        url = urlparse(run(tl.search_url(*a, **kw)))
        assert url.netloc == "www.google.com"
        return parse_qs(url.query)["q"][0]
    assert query(NP_PS5, 1, "trophy2", "PS5", "Großer Kreis", "Erste Schritte") == "Great Circle First & Best 1 trophy"
    n = len(client.calls)
    assert "First & Best 2" in query(NP_PS5, 2, "trophy2", "PS5")
    assert len(client.calls) == n


def test_search_url_falls_back_without_psn():
    from votebot import psn
    tr, client = make()
    client.fail = psn.PSNError("weg")
    url = run(TrophyList(tr).search_url(NP_PS5, 1, "trophy2", "PS5", "Großer Kreis", "Erste Schritte"))
    assert "Kreis+Erste+Schritte+trophy&" in url


# --- Spielzeit ------------------------------------------------------------------

def test_duration_seconds():
    from votebot.psn import duration_seconds
    assert duration_seconds("PT228H56M33S") == 228 * 3600 + 56 * 60 + 33
    assert duration_seconds("PT45M") == 2700 and duration_seconds("P1DT2H") == 26 * 3600
    assert duration_seconds("PT1M2.5S") == 62
    assert duration_seconds("") == duration_seconds(None) == duration_seconds("quatsch") == 0


def _with_library(titles, library, mapping, no_trophies=()):
    """Tracker mit eigener Spieleliste [(NP-ID, Name, Plattform)], Bibliothek [(ID, Name, Dauer)]
    und Sonys Zuordnung {Spiel-ID: [NP-IDs]}. ``asked`` sammelt die Zuordnungs-Anfragen."""
    from votebot import psn
    tr, client = make()
    asked = []

    async def get(url, params=None, lang=None):
        if "/gamelist/v2/" in url:
            return {"titles": [{"titleId": i, "name": n, "playDuration": d} for i, n, d in library],
                    "totalItemCount": len(library)}
        if url.endswith("/titles/trophyTitles"):
            ids = params["npTitleIds"].split(",")
            asked.append(ids)
            for i in ids:
                if i in no_trophies:
                    raise psn.PSNNotFound(f"Resource not found (npTitleId='{i}')")
            return {"titles": [{"npTitleId": i, "trophyTitles": [{"npCommunicationId": n} for n in mapping.get(i, [])]}
                               for i in ids]}
        if url.endswith("/trophyTitles"):
            return {"trophyTitles": [{"npCommunicationId": i, "trophyTitleName": n, "trophyTitlePlatform": p}
                                     for i, n, p in titles], "totalItemCount": len(titles)}
        raise AssertionError(url)
    client.get = get
    return tr, client, asked


def test_playtime_by_unique_name_needs_no_lookup():
    tr, _, asked = _with_library(
        [("NPWR00001_00", "Astro™", "PS5"), ("NPWR00002_00", "Astro", "PS4"), ("NPWR00003_00", "Alt", "PS3")],
        [("PPSA00001_00", "Astro", "PT10H"), ("CUSA00001_00", "Astro", "PT30M"), ("CUSA00009_00", "Alt", "PT5H")], {})
    out = run(TrophyList(tr).playtimes())
    assert {k: v["seconds"] for k, v in out["playtimes"].items()} == {"NPWR00001_00": 36000, "NPWR00002_00": 1800}
    assert not out["more"] and not asked


def test_playtime_asks_sony_and_remembers(tmp_path):
    """Gleichnamige Fassungen, Sammlungen und Apps ohne Trophäen: Zuordnung von Sony, nur einmal."""
    args = ([("NPWR00001_00", "Stack", "PS4"), ("NPWR00002_00", "Stack", "PS4"),
             ("NPWR00003_00", "Teil 1", "PS4"), ("NPWR00004_00", "Teil 2", "PS4")],
            [("CUSA00001_00", "Stack", "PT1H"), ("CUSA00002_00", "Stack", "PT2H"),
             ("CUSA00003_00", "Sammlung", "PT3H"), ("CUSA00004_00", "App", "PT9H")],
            {"CUSA00001_00": ["NPWR00002_00"], "CUSA00002_00": ["NPWR00001_00"],
             "CUSA00003_00": ["NPWR00003_00", "NPWR00004_00"]}, ("CUSA00004_00",))
    file = str(tmp_path / "ids.json")
    tr, _, asked = _with_library(*args)
    out = run(TrophyList(tr, ids_file=file).playtimes())
    play = out["playtimes"]
    assert play["NPWR00001_00"] == {"seconds": 7200, "shared": False}
    assert play["NPWR00002_00"] == {"seconds": 3600, "shared": False}
    assert play["NPWR00003_00"] == play["NPWR00004_00"] == {"seconds": 10800, "shared": True}
    assert not out["more"] and len(asked) == 2
    tr, _, asked = _with_library(*args)                       # nach einem Neustart
    assert run(TrophyList(tr, ids_file=file).playtimes())["playtimes"] == play and not asked


def test_playtime_in_steps():
    n = 40
    tr, _, asked = _with_library(
        [(f"NPWR{i:05d}_00", f"Liste {i}", "PS5") for i in range(n)],
        [(f"PPSA{i:05d}_00", f"Bibliothek {i}", "PT1H") for i in range(n)],
        {f"PPSA{i:05d}_00": [f"NPWR{i:05d}_00"] for i in range(n)})
    tl = TrophyList(tr)
    out = run(tl.playtimes())
    assert out["more"] and len(out["playtimes"]) == 25 and len(asked) == 5
    out = run(tl.playtimes())
    assert not out["more"] and len(out["playtimes"]) == n


def test_playtime_private_library():
    from votebot import psn
    tr, client, _ = _with_library([("NPWR00001_00", "A", "PS5")], [], {})
    get = client.get

    async def private(url, params=None, lang=None):
        if "/gamelist/" in url:
            raise psn.PSNPrivateError("privat")
        return await get(url, params, lang)
    client.get = private
    assert run(TrophyList(tr).playtimes()) == {"playtimes": {}, "more": False}


# --- Live-Ansicht ---------------------------------------------------------------

def _age(tl, seconds):
    for k, (ts, data) in list(tl._earned.items()):
        tl._earned[k] = (ts - seconds, data)


def test_live_shows_new_trophy_with_one_request():
    tr, client = make()
    tl = TrophyList(tr)
    run(tl.game(NP_PS5, "trophy2", "PS5", "A"))
    earn(client, NP_PS5, 1)
    n = len(client.calls)
    g = run(tl.game(NP_PS5, "trophy2", "PS5", "A", live=True))     # gerade erst gefragt
    assert len(client.calls) == n and g["summary"]["earned_count"] == 0
    _age(tl, 30)
    g = run(tl.game(NP_PS5, "trophy2", "PS5", "A", live=True))
    assert len(client.calls) == n + 1 and g["summary"]["earned_count"] == 1


def test_live_is_slower_for_ps3():
    tr, client = make()
    tl = TrophyList(tr)
    run(tl.game(NP_PS3, "trophy", "PS3", "B"))
    n = len(client.calls)
    _age(tl, 30)
    run(tl.game(NP_PS3, "trophy", "PS3", "B", live=True))
    assert len(client.calls) == n
    _age(tl, 90)
    run(tl.game(NP_PS3, "trophy", "PS3", "B", live=True))
    assert len(client.calls) == n + 1


def test_live_uses_the_trackers_state():
    tr, client = make()
    tl = TrophyList(tr)
    run(tl.game(NP_PS5, "trophy2", "PS5", "A"))
    _age(tl, 30)
    earn(client, NP_PS5, 1)
    tr.conf["title"] = {"np_id": NP_PS5, "service": "trophy2", "name": "A", "platform": "PS5"}
    run(tr.sync())
    n = len(client.calls)
    g = run(tl.game(NP_PS5, "trophy2", "PS5", "A", live=True))
    assert len(client.calls) == n and g["summary"]["earned_count"] == 1


def test_live_keeps_a_reserve():
    tr, client = make()
    tl = TrophyList(tr)
    run(tl.game(NP_PS5, "trophy2", "PS5", "A"))
    _age(tl, 30)
    client.spare = lambda n, reserve=0: False
    n = len(client.calls)
    run(tl.game(NP_PS5, "trophy2", "PS5", "A", live=True))
    assert len(client.calls) == n


def test_live_asks_every_second():
    tr, client = make()
    tl = TrophyList(tr)
    run(tl.game(NP_PS5, "trophy2", "PS5", "A"))
    n = len(client.calls)
    _age(tl, 0.5)
    run(tl.game(NP_PS5, "trophy2", "PS5", "A", live=True))
    assert len(client.calls) == n
    _age(tl, 0.5)
    g = run(tl.game(NP_PS5, "trophy2", "PS5", "A", live=True))
    assert len(client.calls) == n + 1 and g["live_next"] == 1 and g["limit_hit"] is None
    assert run(tl.game(NP_PS3, "trophy", "PS3", "B", live=True))["live_next"] == 120


def test_live_every_second_never_reaches_the_limit(monkeypatch):
    """Eine Stunde Live jede Sekunde: keine Bremse, und alles andere kommt weiter dran."""
    from votebot import community, psn, psnarchive, trophylist
    _, client = make()
    now, most = [1000.0], 0
    monkeypatch.setattr(psn.time, "monotonic", lambda: now[0])
    while now[0] < 1000 + 3600:
        assert client.spare(1, trophylist.LIVE_RESERVE) and client.pace(trophylist.LIVE_RESERVE) <= 1
        client._sent.append(now[0])
        most = max(most, client.budget()["used"])
        now[0] += 1
    assert most == client.budget()["max"] == psn.BUDGET_RATE == 900
    assert client.spare(5, trophylist.PLAY_RESERVE)
    assert client.spare(5, community.RESERVE + psnarchive.KEEP_FREE)


def test_live_slows_down_after_sony_throttled(monkeypatch):
    """Nach einer Bremse gilt die kleine Grenze: Die Reserve bleibt frei, ohne lange Lücken."""
    import time
    from votebot import psn
    from votebot.trophylist import LIVE_RESERVE
    _, client = make()
    client.conf["limit_low_until"] = time.time() + psn.SAFE_FOR
    now = [1000.0]
    monkeypatch.setattr(psn.time, "monotonic", lambda: now[0])
    waits, most = [], 0
    while now[0] < 1000 + 3600:
        if client.spare(1, LIVE_RESERVE):
            client._sent.append(now[0])
        most = max(most, client.budget()["used"])
        waits.append(max(1, client.pace(LIVE_RESERVE)))
        now[0] += waits[-1]
    assert most <= psn.BUDGET_SAFE - LIVE_RESERVE
    assert max(waits) < 60


def test_first_throttle_is_remembered():
    import pytest
    from test_tracker import FakeResp, _ready, client_with
    from votebot import psn
    answers = [FakeResp(200, {"ok": True}), FakeResp(429), FakeResp(429)]
    c, _, _ = client_with(lambda *a: answers.pop(0))
    _ready(c)
    run(c.get("https://m.np.playstation.com/api/x"))
    assert c.limit_hit is None and c.limit == psn.BUDGET_MAX
    for _ in range(2):
        with pytest.raises(psn.PSNRateLimit):
            run(c.get("https://m.np.playstation.com/api/x"))
        assert c.limit_hit["used"] == 2 and c.limit == psn.BUDGET_SAFE and c.budget()["paused_for"] > 0
        c._blocked_until = 0
    c.conf["limit_low_until"] = 0
    assert c.limit_hit is None
