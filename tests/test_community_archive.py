"""PSN-Community: Trophäen-Archiv und die Auswertungs-Befehle (!ersteplat, !streak, !seltenheit …)."""
import os
import tempfile
from datetime import datetime, timedelta, timezone

import pytest
from conftest import run

from votebot import community, matching, psn, psnarchive, psnregion
from votebot.community import LinkStore, PSNCommunity, duration, period_start

NOW = datetime.now().replace(microsecond=0)
TODAY = NOW.replace(hour=12, minute=0, second=0)
ACC = {"maxpower": "1001", "lena_95": "1002"}
NAMES = {"1001": "MaxPower", "1002": "Lena_95"}


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def L(y, m, d, h=12, mi=0):
    return datetime(y, m, d, h, mi)


def nostalgia_day():
    try:
        return TODAY.replace(year=NOW.year - 3)
    except ValueError:                       # 29.02.
        return TODAY.replace(year=NOW.year - 4)


# Spiele: np_id -> (Name, Plattform, DLC?, Trophäen [(id, typ, Zeitpunkt|None, Seltenheit)], definiert)
G = {
    "NP_ASTRO": ("Astro Bot", "PS5", False, [
        (0, "platinum", NOW - timedelta(minutes=1), 30.0),
        (1, "bronze", NOW - timedelta(minutes=30), 80.0),
        (2, "gold", TODAY - timedelta(days=1), 40.0),
        (3, "silver", TODAY - timedelta(days=2), 50.0)],
        {"platinum": 1, "gold": 1, "silver": 1, "bronze": 1}),
    "NP_ER": ("Elden Ring", "PS5", False, [
        (0, "platinum", L(2022, 5, 5), 4.2),
        (1, "bronze", L(2019, 3, 1, 10), 60.0),
        (2, "gold", L(2020, 1, 1), 9.5)],
        {"platinum": 1, "gold": 1, "silver": 0, "bronze": 1}),
    "NP_BB": ("Bloodborne", "PS4", False, [
        (0, "platinum", nostalgia_day(), 12.0),
        (1, "bronze", nostalgia_day() - timedelta(hours=5), 70.0)],
        {"platinum": 1, "gold": 0, "silver": 0, "bronze": 1}),
    "NP_GOW": ("God of War", "PS4", True, [
        (1, "bronze", L(2021, 6, 1, 9), 50.0), (2, "bronze", L(2021, 6, 1, 10), 50.0),
        (3, "bronze", L(2021, 6, 1, 11), 50.0), (4, "silver", L(2021, 6, 1, 13), 30.0),
        (5, "gold", L(2021, 6, 1, 20), 20.0)],
        {"platinum": 1, "gold": 2, "silver": 3, "bronze": 10}),   # Hauptspiel 8, DLC 7
    "NP_HK": ("Hollow Knight", "PS4", False, [(1, "bronze", L(2021, 2, 2), 55.0)],
              {"platinum": 1, "gold": 1, "silver": 1, "bronze": 4}),
    "NP_NONE": ("Nie gestartet", "PS5", False, [], {"platinum": 1, "gold": 1, "silver": 1, "bronze": 1}),
}
LENA = {"NP_ER": [(0, "platinum", L(2023, 1, 1), 4.2), (1, "bronze", L(2022, 12, 1), 60.0)],
        "NP_ASTRO": [(1, "bronze", L(2024, 1, 1), 80.0)]}


def title(np_id, rows):
    name, plat, groups, _, defined = G[np_id]
    earned = {t: sum(1 for r in rows if r[1] == t) for t in psn.TYPES}
    last = max((r[2] for r in rows if r[2]), default=None)
    return {"npCommunicationId": np_id, "npServiceName": "trophy2" if plat == "PS5" else "trophy",
            "trophyTitleName": name, "trophyTitlePlatform": plat, "hasTrophyGroups": groups,
            "progress": int(100 * sum(earned.values()) / max(1, sum(defined.values()))),
            "definedTrophies": defined, "earnedTrophies": earned,
            "lastUpdatedDateTime": iso(last) if last else ""}


class FakePSN(psn.PSNClient):
    def __init__(self):
        super().__init__({"psn": {"refresh_token": "x"}}, lambda c: None)
        self.calls = []
        self.games = {"1001": {k: v[3] for k, v in G.items()}, "1002": dict(LENA)}

    async def get(self, url, params=None):
        self.calls.append(url)
        if "/gamelist/v2/users/" in url:                 # Spielebibliothek (Regionen)
            acc = url.split("/users/")[1].split("/")[0]
            games = getattr(self, "library", {}).get(acc, [])
            return {"titles": games, "totalItemCount": len(games)}
        if (params or {}).get("npTitleIds"):              # Spiel-ID -> Trophäenliste, nur eigene Listen
            acc = url.split("/users/")[1].split("/")[0]
            mine = getattr(self, "owned", {}).get(acc, set())
            return {"titles": [{"npTitleId": t, "trophyTitles": [{"npCommunicationId": np}
                                                               for np in [self.tid_np.get(t)] if np in mine]}
                               for t in params["npTitleIds"].split(",")]}
        if "/catalog/v2/titles/" in url:                  # Store: nur Produkte der eigenen Region
            prefix = {"DE": "EP", "US": "UP", "JP": "JP", "HK": "HP"}[params["country"]]
            return {"items": [{"id": 1, "titleIds": list(self.tid_np),
                               "products": [{"id": f"{prefix}1234-{t}-GAME000000000000"}
                                            for t, p in self.tid_store.items() if p == prefix]}]}
        if "/profile2" in url:
            online = url.split("/users/")[1].split("/")[0].lower()
            if online not in ACC:
                raise psn.PSNNotFound("nicht gefunden")
            return {"profile": {"accountId": ACC[online], "onlineId": NAMES[ACC[online]]}}
        acc = url.split("/users/")[1].split("/")[0] if "/users/" in url else ""
        if url.endswith("/trophySummary"):
            plats = sum(1 for rows in self.games[acc].values() for r in rows if r[1] == "platinum")
            return {"trophyLevel": 100 + int(acc[-1]), "progress": 5,
                    "earnedTrophies": {"platinum": plats, "gold": 3, "silver": 2, "bronze": 10 * int(acc[-1])}}
        if url.endswith("/trophyTitles"):
            t = [title(np, rows) for np, rows in self.games[acc].items()]
            return {"trophyTitles": t, "totalItemCount": len(t)}
        np_id = url.split("/npCommunicationIds/")[1].split("/")[0]
        if url.endswith("/trophyGroups") and acc:
            return {"trophyGroups": [
                {"trophyGroupId": "default", "definedTrophies": {"platinum": 1, "gold": 1, "silver": 2, "bronze": 5},
                 "earnedTrophies": {"platinum": 0, "gold": 1, "silver": 1, "bronze": 4}},
                {"trophyGroupId": "001", "definedTrophies": {"gold": 1, "silver": 1, "bronze": 5},
                 "earnedTrophies": {"bronze": 0}}]}
        if url.endswith("/trophyGroups/all/trophies") and acc:
            rows = {r[0]: r for r in self.games[acc].get(np_id, [])}
            ids = range(0, 1 + max([r[0] for r in G[np_id][3]] + [3]))
            return {"trophies": [
                {"trophyId": i, "earned": i in rows,
                 **({"earnedDateTime": iso(rows[i][2]), "trophyType": rows[i][1]} if i in rows else {}),
                 "trophyEarnedRate": str(rows[i][3] if i in rows else 25.0)} for i in ids]}
        if url.endswith("/trophyGroups/all/trophies"):
            return {"trophies": [{"trophyId": i, "trophyType": "platinum" if i == 0 else "bronze",
                                  "trophyName": f"{G[np_id][0]} #{i}", "trophyGroupId": "default" if i < 3 else "001"}
                                 for i in range(0, 6)]}
        raise AssertionError(url)


def ev(uid="42", name="Zuschauer", text=""):
    return {"chatter_user_id": uid, "chatter_user_name": name, "chatter_user_login": name.lower(),
            "message": {"text": text}, "message_id": "m1"}


@pytest.fixture
def com():
    d = tempfile.mkdtemp()
    cfg = {"psn_community": {"enabled": True, "cooldown": 0}}
    c = PSNCommunity(cfg, FakePSN(), LinkStore(os.path.join(d, "psn_links.json")))
    return c


def ask(com, text, uid="42", name="Zuschauer"):
    cmd, _, arg = text.partition(" ")
    return run(com.handle(cmd, arg, ev(uid, name, text)))


def build(com):
    """Archiv im Hintergrund komplett aufbauen (ohne Grenze je 15 Minuten)."""
    com.archive.may_spend = lambda n: True

    async def go():
        while await com.archive.step():
            pass
    run(go())


@pytest.fixture
def linked(com):
    ask(com, "!psn link maxpower")
    ask(com, "!psn link lena_95", uid="7", name="Lena")
    build(com)
    return com


def test_archive_builds_plats_first_and_saves(com):
    ask(com, "!psn link maxpower")
    com.archive.may_spend = lambda n: True
    run(com.archive.step())                     # Spieleliste
    arc = com.archive.get("1001")
    pend = [t["name"] for t in arc.pending()]
    assert pend[:3] == ["Astro Bot", "Bloodborne", "Elden Ring"]     # Platins zuerst, neueste vorne
    assert "Nie gestartet" not in pend
    build(com)
    p = arc.progress()
    assert p["done"] == p["games"] == 5 and p["plats_done"] == 3
    assert arc.games["NP_GOW"]["base"] == [8, 6]                     # nur Hauptspiel
    again = psnarchive.Archive("1001", arc.path)                     # überlebt einen Neustart
    assert len(again.games) == 5
    n = len(com.psn.calls)
    com.archive.get("1001").titles_at = 0       # Spieleliste wieder fällig, aber nichts geändert
    build(com)
    assert len(com.psn.calls) == n + 1          # nur die Spieleliste, kein Spiel neu


def test_archive_reloads_only_changed_games(linked):
    games = linked.psn.games["1001"]
    games["NP_HK"] = games["NP_HK"] + [(2, "bronze", NOW - timedelta(minutes=5), 50.0)]
    linked.archive.get("1001").titles_at = 0
    n = len(linked.psn.calls)
    build(linked)
    new = linked.psn.calls[n:]
    assert len(new) == 2 and "NP_HK" in new[1]


def test_archive_budget():
    client = FakePSN()
    m = psnarchive.ArchiveManager(client, tempfile.mkdtemp())
    m.live = lambda: True                       # im Stream: langsam
    assert m.may_spend(psnarchive.ARCHIVE_MAX)
    m._spent(psnarchive.ARCHIVE_MAX)
    assert not m.may_spend(1)
    m.live = lambda: False                      # offline: schneller
    assert m.may_spend(psnarchive.ARCHIVE_MAX_OFFLINE - psnarchive.ARCHIVE_MAX)
    m._spent(psnarchive.ARCHIVE_MAX_OFFLINE - psnarchive.ARCHIVE_MAX)
    assert not m.may_spend(1)
    assert psnarchive.ARCHIVE_MAX_OFFLINE <= psn.BUDGET_MAX - 60 - psnarchive.KEEP_FREE   # Reserven bleiben frei
    m2 = psnarchive.ArchiveManager(client, tempfile.mkdtemp(), reserve=60)
    import time
    client._sent.extend([time.monotonic()] * (psn.BUDGET_MAX - 60 - psnarchive.KEEP_FREE))
    assert not m2.may_spend(1)                  # Tracker-Reserve + Platz für Chat-Befehle bleiben frei


def test_not_ready_while_loading(com, monkeypatch):
    monkeypatch.setattr(community, "ON_DEMAND", 1)
    ask(com, "!psn link maxpower")
    out = ask(com, "!ersteplat")
    assert "lädt gerade noch" in out and "Platin-Spiele zuerst" in out
    assert "nur für verknüpfte" in ask(com, "!ersteplat Lena_95")   # PSN-ID ohne Verknüpfung


def test_small_gaps_are_loaded_on_demand(com):
    ask(com, "!psn link maxpower")             # Archiv leer, aber nur 3 Platin-Spiele fehlen
    assert "Elden Ring am 05.05.2022" in ask(com, "!ersteplat")


def test_platinum_commands(linked):
    assert "Erste Platin von MaxPower: Elden Ring am 05.05.2022 (4,2 % haben sie)" in ask(linked, "!ersteplat")
    assert "Platin Nr. 2 von MaxPower: Bloodborne" in ask(linked, "!platnummer 2")
    assert "erst 3 Platins" in ask(linked, "!platnummer 4")
    assert "So geht's" in ask(linked, "!platnummer")
    out = ask(linked, "!plats woche")
    assert "diese Woche 1 Platin geholt: Astro Bot" in out
    out = ask(linked, "!plats")
    assert "heute 1" in out and "dieses Jahr 1" in out
    out = ask(linked, "!längsteplat")
    assert "Längste Platin von MaxPower: Elden Ring in 3 Jahren, 2 Monaten (01.03.2019 → 05.05.2022)" in out
    assert "Schnellste Platin von MaxPower: Bloodborne in 5 Std." in ask(linked, "!schnellsteplat")
    assert "noch nie mehr als eine Platin" in ask(linked, "!platrekord")
    out = ask(linked, "!nostalgie")
    assert "Bloodborne" in out and ("vor 3 Jahren" in out or "vor 4 Jahren" in out)
    assert "am 05.05.2022 platiniert" in ask(linked, "!platdatum elden ring")
    assert "noch nicht platiniert" in ask(linked, "!platdatum hollow")
    assert "3 von 5 begonnenen Platin-Spielen = 60,0 %" in ask(linked, "!platquote")


def test_trophy_history_commands(linked):
    assert "Rekordtag von MaxPower: 01.06.2021 mit 5 Trophäen (🥇 1 🥈 1 🥉 3)" in ask(linked, "!rekordtag")
    out = ask(linked, "!streak")
    assert "aktuelle Serie 3 Tage" in out
    out = ask(linked, "!trophäenzeit woche")
    assert "Trophäen geholt" in out and "🏆 1" in out
    assert "dieses Jahr" in ask(linked, "!trophaeenzeit")
    out = ask(linked, "!erstetrophäe")
    assert "„Elden Ring #1“ in Elden Ring am 01.03.2019" in out


def test_title_list_commands(linked):
    out = ask(linked, "!fastfertig")
    assert out.index("God of War (noch 2)") < out.index("Hollow Knight (noch 5)")
    assert "2 begonnene Spiele mit Platin" in ask(linked, "!backlog")
    assert "MaxPower auf PS4: 3 Spiele" in ask(linked, "!plattform ps4")
    out = ask(linked, "!plattform")
    assert "PS5 3 Spiele, 🏆 2" in out and "PS4 3 Spiele, 🏆 1" in out
    out = ask(linked, "!gemeinsam @lena")
    assert "2 Spiele gemeinsam gespielt, 1 davon beide platiniert: Elden Ring" in out


def test_community_wide_commands(linked):
    out = ask(linked, "!hatplat elden")
    assert "Elden Ring (PS5) platiniert: Lena, Zuschauer" in out
    assert "noch niemand" in ask(linked, "!hatplat hollow knight")
    # 100 % zählt alle Trophäen mit (auch DLC): Lena hat die Platin, aber nicht alles
    assert "Elden Ring (PS5) auf 100 %: Zuschauer (1 von 2 Spielern" in ask(linked, "!hat100% elden")
    assert "noch niemand aus der Community auf 100 %" in ask(linked, "!hat100 god of war")
    assert "So geht's: !hat100% <Spiel>" in ask(linked, "!hat100%")


def test_who_has_splits_versions(linked):
    """PS3-Fassung und PS4-Remaster haben eigene Trophäenlisten: getrennt zählen,
    eine Plattform in der Eingabe wählt eine Fassung aus."""
    def add(acc, np_id, name, platform, progress, plat):
        linked.archive.get(acc).titles.append(
            {"np_id": np_id, "name": name, "platform": platform, "progress": progress,
             "earned": {"platinum": int(plat)}, "defined": {"platinum": 1}})
    add("1001", "NP_U3", "Uncharted 3: Drake's Deception™", "PS3", 100, True)
    add("1001", "NP_U3R", "Uncharted 3: Drake's Deception™ Remastered", "PS4", 60, False)
    add("1002", "NP_U3R", "Uncharted 3: Drake's Deception™ Remastered", "PS4", 100, True)
    out = ask(linked, "!hat100% uncharted 3")
    assert out == ("💯 Uncharted 3: Drake's Deception™ auf 100 % · PS3: Zuschauer (1 von 1) "
                   "· PS4 Remastered: Lena (1 von 2)")
    out = ask(linked, "!hatplat uncharted 3 ps4")
    assert out == ("🏆 Uncharted 3: Drake's Deception™ (PS4 Remastered) platiniert: Lena "
                   "(1 von 2 Spielern aus der Community)")
    out = ask(linked, "!hatplat uncharted 3 ps5")
    assert "noch niemand auf PS5 gespielt, nur auf PS3, PS4 Remastered" in out
    assert "2 Zuschauer" in ask(linked, "!community") and "🏆 4 Platins" in ask(linked, "!community")
    out = ask(linked, "!psnrang")
    assert "Platins Platz 1" in out and "Level Platz 2" in out


def test_who_has_splits_stacks(linked):
    """Mehrere Listen auf derselben Plattform (GOTY, Regionen) getrennt zählen: eine andere
    Edition beim Namen, gleichnamige Listen durchgezählt."""
    def add(acc, np_id, name, platform, plat):
        linked.archive.get(acc).titles.append(
            {"np_id": np_id, "name": name, "platform": platform, "progress": 100 if plat else 10,
             "earned": {"platinum": int(plat)}, "defined": {"platinum": 1}})
    add("1001", "NPWR07000_00", "The Witcher 3: Wild Hunt", "PS4", True)
    add("1002", "NPWR09000_00", "The Witcher 3: Wild Hunt – Game of the Year Edition", "PS4", True)
    add("1002", "NPWR22000_00", "The Witcher 3: Wild Hunt – Complete Edition", "PS5", False)
    out = ask(linked, "!hatplat witcher 3")
    assert out == ("🏆 The Witcher 3: Wild Hunt platiniert · PS4: Zuschauer (1 von 1) · "
                   "PS4 Game of the Year Edition: Lena (1 von 1) · PS5: noch niemand (1 gespielt)")
    # Gleichnamige Listen (Regionen): Sony nennt keine Region, also durchzählen
    add("1001", "NPWR05139_00", "Saints Row IV", "PS3", True)
    add("1002", "NPWR04738_00", "Saints Row IV", "PS3", True)
    add("1002", "NPWR05139_00", "Saints Row IV", "PS3", True)
    out = ask(linked, "!hatplat saints row iv")
    assert out == "🏆 Saints Row IV platiniert · PS3 Liste 1: Lena (1 von 1) · PS3 Liste 2: Lena, Zuschauer (2 von 2)"
    assert "Liste" not in ask(linked, "!hatplat witcher 3 ps5")
    # !dauer zählt alle Listen des Spiels mit
    assert "noch niemand aus der Community platiniert" not in ask(linked, "!dauer witcher 3")


def test_stack_regions_from_library_and_store(linked):
    """Gleichnamige PS4-Listen: Region über Spielebibliothek, Zuordnung und Store (EU/NA),
    dauerhaft gespeichert und nur einmal abgefragt."""
    def add(acc, np_id, plat):
        linked.archive.get(acc).titles.append(
            {"np_id": np_id, "name": "The Witcher 3: Wild Hunt", "platform": "PS4", "progress": 100,
             "earned": {"platinum": int(plat)}, "defined": {"platinum": 1}})
    add("1001", "NPWR07000_00", True)
    add("1002", "NPWR07001_00", True)
    concept = {"titleIds": ["CUSA00527_00", "CUSA00654_00", "PPSA03456_00"]}
    fake = linked.psn
    fake.library = {"1001": [{"titleId": "CUSA00527_00", "name": "The Witcher 3: Wild Hunt", "concept": concept}],
                    "1002": [{"titleId": "CUSA00654_00", "name": "The Witcher 3: Wild Hunt – Game of the Year "
                                                                "Edition", "concept": concept}]}
    fake.owned = {"1001": {"NPWR07000_00"}, "1002": {"NPWR07001_00"}}
    fake.tid_np = {"CUSA00527_00": "NPWR07000_00", "CUSA00654_00": "NPWR07001_00", "PPSA03456_00": "NPWR22000_00"}
    fake.tid_store = {"CUSA00527_00": "EP", "CUSA00654_00": "UP", "PPSA03456_00": "EP"}
    n = len(fake.calls)
    out = ask(linked, "!hatplat witcher 3")
    assert out == "🏆 The Witcher 3: Wild Hunt platiniert · PS4 EU: Zuschauer (1 von 1) · PS4 NA: Lena (1 von 1)"
    new = fake.calls[n:]
    assert len(new) == 8 and sum("/catalog/" in c for c in new) == 4   # 2 Bibliotheken, 2 Zuordnungen, 4 Stores
    n = len(fake.calls)
    assert ask(linked, "!hat100% witcher 3").startswith("💯 The Witcher 3: Wild Hunt auf 100 % · PS4 EU: Zuschauer")
    assert len(fake.calls) == n                                         # aus dem Speicher
    # Übersteht einen Neustart
    again = psnregion.Regions(linked.regions.path, lambda: fake)
    assert again.region("NPWR07000_00") == "EU" and again.region("NPWR07001_00") == "NA"
    # Zuschauer getrennt: seine Bibliothek ist weg, die Regionen der Listen bleiben
    ask(linked, "!psn unlink", uid="7", name="Lena")
    again = psnregion.Regions(linked.regions.path, lambda: fake)
    assert "1002" not in again.libraries and again.region("NPWR07001_00") == "NA"


def test_stack_regions_unknown_falls_back_to_numbers(linked):
    """Bibliothek verborgen: weiter „Liste 1/2“, und nicht bei jeder Anfrage neu suchen."""
    for acc, np_id in (("1001", "NPWR10000_00"), ("1002", "NPWR10001_00")):
        linked.archive.get(acc).titles.append(
            {"np_id": np_id, "name": "Stranded Deep", "platform": "PS4", "progress": 100,
             "earned": {"platinum": 1}, "defined": {"platinum": 1}})

    async def private(url, params=None):
        linked.psn.calls.append(url)
        raise psn.PSNPrivateError("privat")
    linked.psn.get = private
    assert "PS4 Liste 1: Zuschauer (1 von 1) · PS4 Liste 2: Lena" in ask(linked, "!hatplat stranded deep")
    n = len(linked.psn.calls)
    ask(linked, "!hatplat stranded deep")
    assert len(linked.psn.calls) == n


def test_stack_labels_mix_region_and_numbers():
    ts = [{"np_id": f"NP{i}", "name": "Fall Guys", "platform": "PS4"} for i in range(4)]
    labels = community.stack_labels(ts, {"NP0": "EU", "NP1": "NA", "NP2": "EU/NA"})
    assert list(labels.values()) == ["PS4 EU", "PS4 EU/NA", "PS4 NA", "PS4 Liste 1"]
    labels = community.stack_labels(ts[:2], {"NP0": "EU", "NP1": "EU"})   # gleiche Region: durchzählen
    assert list(labels.values()) == ["PS4 Liste 1", "PS4 Liste 2"]
    # Englische und deutsche Liste desselben Spiels (echter Fall): kein halber Name als Bezeichnung
    ts = [{"np_id": "NPWR1", "name": "Barbie and Her Sisters Puppy Rescue", "platform": "PS3"},
          {"np_id": "NPWR2", "name": "Barbie Und Ihre Schwestern Die Rettung der Welpen", "platform": "PS3"}]
    assert list(community.stack_labels(ts).values()) == ["PS3 Liste 1", "PS3 Liste 2"]
    ts = [{"np_id": "NPWR1", "name": "The Witcher 3: Wild Hunt", "platform": "PS4"},
          {"np_id": "NPWR2", "name": "The Witcher 3: Wild Hunt – Game of the Year Edition", "platform": "PS4"}]
    assert list(community.stack_labels(ts).values()) == ["PS4", "PS4 Game of the Year Edition"]


def test_who_has_many_stacks_fit_in_chat(linked):
    for i in range(30):
        linked.archive.get("1001").titles.append(
            {"np_id": f"NPWR{20000 + i}_00", "name": "Fall Guys", "platform": "PS4", "progress": 50,
             "earned": {"platinum": int(i == 7)}, "defined": {"platinum": 1}})
    out = ask(linked, "!hatplat fall guys")
    assert len(out) <= community.CHAT_MAX
    assert out == ("🏆 Fall Guys platiniert · PS4 Liste 8: Zuschauer (1 von 1) · noch niemand auf 29 weiteren Listen")


def test_rarity(linked):
    out = ask(linked, "!seltenheit elden ring")
    assert "Elden Ring: Ø-Seltenheit" in out and "Platin 4,2 %" in out
    linked.current_game = lambda: None
    assert "So geht's" in ask(linked, "!seltenheit")
    assert "kennt Tally aus keiner" in ask(linked, "!seltenheit Tetris")
    n = len(linked.psn.calls)
    ask(linked, "!seltenheit elden ring", uid="7", name="Lena")
    assert not [c for c in linked.psn.calls[n:] if "/trophyGroups" in c]   # Seltenheit aus dem Zwischenspeicher


def test_unlink_deletes_archive(linked):
    path = linked.archive.get("1001").path
    assert os.path.exists(path)
    ask(linked, "!psn unlink")
    assert not os.path.exists(path)


def test_helpers():
    assert duration(5 * 3600) == "5 Std."
    assert duration(90) == "1 Min."
    assert duration(400 * 86400) == "13 Monate"
    monday = datetime(2026, 12, 16, 15)
    assert datetime.fromtimestamp(period_start("week", monday)).day == 14
    assert set(community.COMMANDS) == {c for _, cs in community.GROUPS for c in cs}
    assert set(community.HELP) == set(community.COMMANDS)


def test_archive_progress_is_logged(com, caplog):
    import logging
    caplog.set_level(logging.DEBUG, logger="votebot")
    ask(com, "!psn link maxpower")
    build(com)
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO and "PSN-Archiv" in r.getMessage()]
    assert any("Zuschauer (MaxPower): Aufbau startet - 5 Spiele mit Trophäen, davon 3 mit Platin" in m for m in info)
    assert any("alle 3 Platin-Spiele geladen" in m for m in info)
    assert any("Zuschauer (MaxPower) vollständig (5 Spiele)" in m for m in info)
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert any("Elden Ring geladen (3 Trophäen)" in m for m in debug)
    assert psn._short("https://m.np.playstation.com/api/trophy/v1/users/1001/trophyTitles") == "users/1001/trophyTitles"


def test_archive_pause_logged_once(com, caplog):
    import logging
    caplog.set_level(logging.DEBUG, logger="votebot")
    m = com.archive
    m.live = lambda: True
    m._spent(psnarchive.ARCHIVE_MAX)
    assert not m.may_spend(1) and not m.may_spend(1)
    pauses = [r for r in caplog.records if "PSN-Archiv pausiert" in r.getMessage()]
    assert len(pauses) == 1 and "live" in pauses[0].getMessage()


def test_verbose_switch():
    import logging
    from votebot import logging_setup
    logging_setup.set_verbose(True)
    assert logging_setup.is_verbose() and logging.getLogger("votebot.psn").isEnabledFor(logging.DEBUG)
    logging_setup.set_verbose(False)
    assert not logging_setup.is_verbose()


# --- !dauer: Platin-Zeiten der Community ----------------------------------------
def _dauer_setup():
    import os as _os
    import tempfile as _tf
    from votebot.community import LinkStore, PSNCommunity
    from test_community import FakePSN
    d = _tf.mkdtemp()
    c = PSNCommunity({"psn_community": {"enabled": True, "cooldown": 0}}, FakePSN(),
                     LinkStore(_os.path.join(d, "psn_links.json")))
    day = 86400

    def game(np_id, name, plat):
        return {"np_id": np_id, "name": name, "service": "trophy2", "platform": "PS5", "progress": 100 if plat else 40,
                "earned": {"platinum": 1 if plat else 0, "gold": 1, "silver": 0, "bronze": 3},
                "defined": {"platinum": 1, "gold": 2, "silver": 0, "bronze": 5}, "last_updated": "2026-12-01T00:00:00Z"}
    people = [("1", "Max", 12), ("2", "Lena", 40), ("3", "Bernd", 30), ("4", "Nina", None), ("5", "Ole", "wait")]
    for uid, name, days in people:
        acc = "A" + uid
        c.store.link(uid, name, name.lower(), acc, name + "_PSN")
        arc = c.archive.get(acc)
        arc.titles = [game("NP_ER", "Elden Ring", days is not None)]
        if isinstance(days, int):
            arc.games["NP_ER"] = {"t": [(0, "platinum", 1_700_000_000 + days * day, 4.2),
                                        (1, "bronze", 1_700_000_000, 60.0)]}
    return c


def test_dauer_uses_real_community_platinum_spans():
    from conftest import run
    c = _dauer_setup()
    out = run(c.handle("!dauer", "elden ring", {"chatter_user_id": "9", "chatter_user_name": "Gast"}))
    assert out.startswith("⏱️ Elden Ring bis zur Platin")
    assert "im Mittel 30 Tage" in out and "schnellste Max mit 12 Tagen" in out and "längste Lena mit 40 Tagen" in out
    assert "3 Platins ausgewertet" in out and "1 weitere Platin wird noch geladen" in out


def test_dauer_without_game_uses_stream_game_and_handles_empty_cases():
    from conftest import run
    c = _dauer_setup()
    ev = {"chatter_user_id": "9", "chatter_user_name": "Gast"}
    assert "Gerade läuft kein Spiel" in run(c.handle("!dauer", "", ev))
    c.current_game = lambda: {"np_id": "NP_ER", "name": "Elden Ring"}
    assert "im Mittel 30 Tage" in run(c.handle("!dauer", "", ev))
    assert "Niemand aus der Community" in run(c.handle("!dauer", "Tetris Effect", ev))
    for uid in ("2", "3"):
        c.store.unlink(uid)
    one = run(c.handle("!dauer", "elden", ev))
    assert "Max hat die Platin in 12 Tagen geholt" in one


# --- Tempo: Hauptspiel-Stände zuletzt, eigenes Konto, Restzeit ------------------------
def test_base_requests_come_after_all_trophy_times(linked):
    """Die Zusatzanfrage für Spiele mit DLC (nur für !fastfertig) wartet, bis alle
    Zuschauer ihre Trophäen-Zeitpunkte haben."""
    linked.archive.drop("1001")
    linked.archive.drop("1002")
    linked.archive.may_spend = lambda n: True
    seen = []
    for _ in range(40):
        n = len(linked.psn.calls)
        if not run(linked.archive.step()):
            break
        seen += linked.psn.calls[n:]
    groups = [i for i, u in enumerate(seen) if u.endswith("/trophyGroups")]
    games = [i for i, u in enumerate(seen) if u.endswith("/trophyGroups/all/trophies")]
    assert len(groups) == 1 and games and groups[0] > max(games)
    assert linked.archive.get("1001").games["NP_GOW"]["base"] == [8, 6]


def test_own_account_gets_more_archive_requests():
    m = psnarchive.ArchiveManager(FakePSN(), tempfile.mkdtemp())
    m.live = lambda: True
    assert m.limit() == psnarchive.ARCHIVE_MAX
    m.own = lambda: True                        # eigenes Community-Konto: der Tracker fragt dort nicht
    assert m.limit() == psnarchive.OWN_MAX == psnarchive.SYNC_MAX - psnarchive.KEEP_FREE
    m._spent(psnarchive.OWN_MAX - 1)
    assert m.may_spend(1) and not m.may_spend(2)   # Platz für Chat-Befehle bleibt
    assert psnarchive.EXTRA_MAX <= psn.BUDGET_RATE


def test_archive_slows_down_when_sony_throttled_the_account():
    client, extra = FakePSN(), FakePSN()
    m = psnarchive.ArchiveManager(client, tempfile.mkdtemp(), reserve=60)
    assert m.limit() == psnarchive.ARCHIVE_MAX_OFFLINE
    client._throttled(None)
    assert m.limit() == psn.BUDGET_SAFE - 60 - psnarchive.KEEP_FREE
    extra.conf["npsso"] = "x"
    m.extras = lambda: [extra]
    assert m.helpers()[0][1] == psnarchive.EXTRA_MAX
    extra._throttled(None)
    assert m.helpers()[0][1] == psn.BUDGET_SAFE


def test_queue_eta_adds_up_viewers_ahead(com):
    ask(com, "!psn link maxpower")
    ask(com, "!psn link lena_95", uid="7", name="Lena")
    for acc in ("1001", "1002"):                # beide Spielelisten da, noch kein Spiel
        com.archive.get(acc).set_titles(run(com.psn.trophy_titles(acc)))
    com.archive.capacity = lambda: 2            # 2 Anfragen je 15 Min.
    etas = com.archive.queue_etas()
    first, second = sorted(etas, key=etas.get)
    left = {a: len(com.archive.get(a).pending()) for a in etas}
    assert etas[first] == -(-left[first] * 3 // 2) * 5
    assert etas[second] == -(-(left[first] + left[second]) * 3 // 2) * 5
    snap = {l["online_id"]: l["archive"]["eta"] for l in com.snapshot()["links"]}
    assert set(snap.values()) == set(etas.values())


def test_fastfertig_loads_few_base_states_itself(com):
    ask(com, "!psn link maxpower")
    out = ask(com, "!fastfertig")
    assert "God of War (noch 2)" in out and "lädt" not in out


def test_tick_does_not_slow_down_the_allowed_rate():
    m = psnarchive.ArchiveManager(FakePSN(), tempfile.mkdtemp())
    for own, extras in ((False, 0), (True, 0), (True, 2), (True, 4)):
        m.own = lambda own=own: own
        m.linked_extras = lambda n=extras: [FakePSN() for _ in range(n)]
        assert psn.BUDGET_WINDOW / m.tick() >= m.capacity()          # Takt schafft die erlaubte Menge
        assert m.tick() >= psnarchive.MIN_TICK


def test_game_database_decides_which_game(linked):
    """IGDB sagt, welches Spiel gemeint ist: kein ähnlich klingendes mehr, Zweitnamen
    und Jahreszahlen werden verstanden; ohne IGDB sucht Tally wie vorher."""
    def add(acc, np_id, name, platform, plat=True):
        linked.archive.get(acc).titles.append(
            {"np_id": np_id, "name": name, "platform": platform, "progress": 100 if plat else 10,
             "earned": {"platinum": int(plat)}, "defined": {"platinum": 1}})
    add("1001", "NP_U1", "Uncharted: Drake's Fortune™", "PS3")
    add("1001", "NP_SK", "Skyrim", "PS3")
    add("1002", "NP_NFS", "Need for Speed™", "PS4")
    add("1001", "NP_FN4", "Fortnite", "PS4")
    add("1002", "NP_FN5", "FORTNITE™", "PS5")
    answers = {
        "fortnite": [{"name": "Fortnite", "names": ["Fortnite"], "year": 2017, "popularity": 1000}],
        "the elder scrolls v skyrim": [{"name": "The Elder Scrolls V: Skyrim", "year": 2011, "popularity": 2000,
                                        "names": ["The Elder Scrolls V: Skyrim", "Skyrim", "TES5"]}],
        "need for speed": [{"name": "Need for Speed", "names": ["Need for Speed"], "year": 2015, "popularity": 300},
                           {"name": "Need for Speed Heat", "names": ["Need for Speed Heat"], "year": 2019,
                            "popularity": 400}],
        "fortnight": [{"name": "Fortnite", "names": ["Fortnite"], "year": 2017, "popularity": 1000}],
    }

    async def search(q):
        return answers.get(matching.normalize(q), [])
    linked.igdb.search = search
    # Fortnite von zwei Zuschauern, unterschiedlich geschrieben und auf PS4/PS5: beide zählen
    out = ask(linked, "!hatplat fortnite")
    assert "PS4: Zuschauer" in out and "PS5: Lena" in out
    assert "Skyrim (PS3) platiniert: Zuschauer" in ask(linked, "!hatplat The Elder Scrolls V: Skyrim")
    assert "Need for Speed™ (PS4) platiniert: Lena" in ask(linked, "!hatplat need for speed 2015")
    # Gemeintes Spiel nicht in der Liste: kein „Drake's Fortune“ mehr
    linked.archive.get("1001").titles = [t for t in linked.archive.get("1001").titles if "ortnite" not in t["name"].lower()]
    linked.archive.get("1002").titles = [t for t in linked.archive.get("1002").titles if "ORTNITE" not in t["name"]]
    assert ask(linked, "!hatplat fortnight") == "Niemand aus der Community hat Fortnite gespielt."

    # Sony nennt manche Listen „SSX-TROPHÄENSET“ (echter Fall aus dem Chat): das ist trotzdem SSX
    answers["ssx"] = [{"name": "SSX", "names": ["SSX", "SSX: Deadly Descents"], "year": 2012, "popularity": 50}]
    add("1002", "NPWR02503_00", "SSX-TROPHÄENSET", "PS3")
    assert ask(linked, "!hatplat ssx") == "🏆 SSX (PS3) platiniert: Lena (1 von 1 Spieler aus der Community)"
    add("1001", "NPWR02100_00", "SSX", "PS3", plat=False)
    assert ask(linked, "!hatplat ssx") == ("🏆 SSX platiniert · PS3 Liste 1: noch niemand (1 gespielt) · "
                                           "PS3 Liste 2: Lena (1 von 1)")

    # Fälle aus den Stream-Logs: „gta“ meint laut IGDB San Andreas, das hat keiner – GTA V schon;
    # Sony schreibt „Geometry Wars³“ und „Killzone 3 – Mehrspieler“.
    answers["gta"] = [{"name": "Grand Theft Auto: San Andreas", "names": ["Grand Theft Auto: San Andreas", "GTA SA"],
                       "year": 2004, "popularity": 4000},
                      {"name": "Grand Theft Auto V", "names": ["Grand Theft Auto V", "GTA 5"], "year": 2013,
                       "popularity": 6000}]
    add("1002", "NP_GTA5", "Grand Theft Auto V", "PS4")
    add("1001", "NP_GTA4", "GTA IV", "PS3")
    assert ask(linked, "!hatplat gta").startswith("🏆 Grand Theft Auto V (PS4) platiniert: Lena")
    add("1001", "NP_GW3", "Geometry Wars³: Dimensions", "PS4")
    answers["geometry wars 3"] = [{"name": "Geometry Wars 3: Dimensions", "names": ["Geometry Wars 3: Dimensions"],
                                   "year": 2014, "popularity": 30}]
    assert "Geometry Wars³: Dimensions (PS4) platiniert: Zuschauer" in ask(linked, "!hatplat geometry wars 3")
    add("1001", "NP_KZ3", "Killzone 3 – Mehrspieler", "PS3")
    assert "Killzone 3 – Mehrspieler (PS3) platiniert" in ask(linked, "!hatplat Killzone 3 Multiplayer")

    async def down(q):
        return None
    linked.igdb.search = down                    # IGDB nicht erreichbar: alte Suche
    assert "Skyrim (PS3) platiniert" in ask(linked, "!hatplat skyrim")


def test_region_mapping_skips_ids_without_trophies(tmp_path):
    """Sony lehnt die ganze Zuordnung ab, wenn eine Spiel-ID keine Trophäen hat, und nennt sie."""
    calls = []

    class Client:
        async def get(self, url, params=None):
            ids = params["npTitleIds"].split(",")
            calls.append(ids)
            if "CUSA00002_00" in ids:
                raise psn.PSNNotFound("Resource not found (npTitleId='CUSA00002_00')")
            return {"titles": [{"npTitleId": t, "trophyTitles": [{"npCommunicationId": "NPWR1_00"}]} for t in ids]}
    r = psnregion.Regions(str(tmp_path / "r.json"), lambda: Client())
    run(r._map("1", ["CUSA00001_00", "CUSA00002_00", "CUSA00003_00"]))
    assert calls == [["CUSA00001_00", "CUSA00002_00", "CUSA00003_00"], ["CUSA00001_00", "CUSA00003_00"]]
    assert set(r.titles) == {"CUSA00001_00", "CUSA00003_00"} and r.no_trophies == {"CUSA00002_00"}


# --- !recap ---------------------------------------------------------------------

def _many_plats(com, n, year=2024):
    """n Platins im Jahr ``year`` ins fertige Archiv legen, dazu je eine kurz davor und danach."""
    rows = [{"np_id": f"X{i}", "name": f"Langer Spielname Nummer {i}", "platform": "PS5",
             "at": int(L(year, 1 + i % 12, 1 + i % 28).timestamp()), "first": int(L(year, 1 + i % 12, 1 + i % 28, 10).timestamp()),
             "rate": 5.0 + i} for i in range(n)]
    rows += [{**rows[0], "at": int(L(year - 1, 12, 31, 23, 59).timestamp())}, {**rows[0], "at": int(L(year + 1, 1, 1, 0).timestamp())}]
    com.archive.get("1001").plats = lambda: sorted(rows, key=lambda p: p["at"])


def test_recap_short_list_is_complete(linked):
    out = ask(linked, "!recap")
    assert f"Rückblick {NOW.year} von MaxPower: 1 Platin · Spiele: Astro Bot" in out
    assert "2022 von MaxPower: 1 Platin · Spiele: Elden Ring" in ask(linked, "!recap 2022")
    assert "2020 keine Platin" in ask(linked, "!recap 2020")


def test_recap_long_list(linked):
    _many_plats(linked, 200)
    out = ask(linked, "!recap 2024")
    assert "200 Platins" in out and "stärkster Monat: Januar (17)" in out
    assert "seltenste: Langer Spielname Nummer 0 (5,0 %)" in out and "schnellste:" in out
    assert out.endswith("weitere") and len(out) <= community.CHAT_MAX


def test_plats_long_list_ends_cleanly(linked):
    _many_plats(linked, 200, NOW.year)
    assert ask(linked, "!plats jahr").endswith("weitere")
