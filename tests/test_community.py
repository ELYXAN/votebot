"""PSN-Community: Verknüpfen, Chat-Befehle, Zwischenspeicher, Live-Platin, Meilensteine."""
import os
import tempfile

import pytest
from conftest import run

from votebot import community, psn
from votebot.commands import ChatCommands
from votebot.community import (LinkStore, PSNCommunity, RESERVE, crossed, next_step,
                               PLAT_STEPS, PLAT_EVERY, TROPHY_STEPS, TROPHY_EVERY)

ACC = {"maxpower": "1001", "lena_95": "1002", "geheim": "1003"}
NAMES = {"1001": "MaxPower", "1002": "Lena_95", "1003": "Geheim"}
NP_ER, NP_GOW = "NPWR10001_00", "NPWR10002_00"


def title(np_id, name, progress, plat, last, defined=None, earned=None):
    return {"npCommunicationId": np_id, "npServiceName": "trophy2", "trophyTitleName": name,
            "trophyTitlePlatform": "PS5", "progress": progress,
            "definedTrophies": defined or {"platinum": 1, "gold": 10, "silver": 20, "bronze": 30},
            "earnedTrophies": earned or {"platinum": plat, "gold": 5, "silver": 10, "bronze": 20},
            "lastUpdatedDateTime": last}


class FakePSN(psn.PSNClient):
    def __init__(self):
        super().__init__({"psn": {"refresh_token": "x"}}, lambda c: None)
        self.calls = []
        self.summaries = {
            "1001": {"trophyLevel": 412, "progress": 63, "tier": 5,
                     "earnedTrophies": {"platinum": 87, "gold": 512, "silver": 1203, "bronze": 4876}},
            "1002": {"trophyLevel": 300, "progress": 10, "tier": 4,
                     "earnedTrophies": {"platinum": 120, "gold": 400, "silver": 900, "bronze": 3000}},
        }
        self.titles = {
            "1001": [title(NP_GOW, "God of War Ragnarök", 40, 0, "2026-11-01T10:00:00Z"),
                     title(NP_ER, "Elden Ring", 100, 1, "2026-12-02T19:22:11Z")],
            "1002": [title(NP_ER, "Elden Ring", 64, 0, "2026-12-10T10:00:00Z")],
        }

    async def get(self, url, params=None):
        self.calls.append(url)
        if "/profile2" in url:
            online = url.split("/users/")[1].split("/")[0].lower()
            if online not in ACC:
                raise psn.PSNNotFound("nicht gefunden")
            return {"profile": {"accountId": ACC[online], "onlineId": NAMES[ACC[online]]}}
        acc = url.split("/users/")[1].split("/")[0] if "/users/" in url else ""
        if url.endswith("/trophySummary"):
            if acc == "1003":
                raise psn.PSNPrivateError("privat")
            return self.summaries[acc]
        if url.endswith("/trophyTitles"):
            t = self.titles.get(acc, [])
            return {"trophyTitles": t, "totalItemCount": len(t)}
        if url.endswith("/trophyGroups/all/trophies") and acc:
            return {"trophies": [
                {"trophyId": 0, "earned": True, "earnedDateTime": "2026-12-02T19:22:11Z", "trophyEarnedRate": "4.2"},
                {"trophyId": 1, "earned": True, "earnedDateTime": "2026-12-01T18:00:00Z", "trophyEarnedRate": "60.0"},
                {"trophyId": 2, "earned": False}]}
        if url.endswith("/trophyGroups/all/trophies"):
            return {"trophies": [{"trophyId": 0, "trophyType": "platinum", "trophyName": "Elden Lord"},
                                 {"trophyId": 1, "trophyType": "bronze", "trophyName": "Erster Boss"},
                                 {"trophyId": 2, "trophyType": "gold", "trophyName": "Geheim"}]}
        raise AssertionError(url)


def ev(uid="42", name="Zuschauer", text=""):
    return {"chatter_user_id": uid, "chatter_user_name": name, "chatter_user_login": name.lower(),
            "message": {"text": text}, "message_id": "m1"}


@pytest.fixture
def com():
    d = tempfile.mkdtemp()
    cfg = {"psn_community": {"enabled": True, "cooldown": 0}}
    c = PSNCommunity(cfg, FakePSN(), LinkStore(os.path.join(d, "psn_links.json")))
    c.said = []

    async def say(t):
        c.said.append(t)
    c.say = say
    return c


def ask(com, text, uid="42", name="Zuschauer"):
    cmd, _, arg = text.partition(" ")
    return run(com.handle(cmd, arg, ev(uid, name, text)))


def test_link_and_commands_without_name(com):
    assert "Verknüpfe zuerst" in ask(com, "!stats")
    assert "Verknüpft mit MaxPower" in ask(com, "!psn link maxpower")
    # Gespeichert unter der Twitch-ID und überlebt einen Neustart
    assert LinkStore(com.store.path).get("42")["online_id"] == "MaxPower"
    out = ask(com, "!stats")
    assert "MaxPower" in out and "Level 412" in out and "6.678 Trophäen" in out
    assert "2 Spiele" in out and "Ø-Completion 70,0 %" in out and "1× 100 %" in out
    assert "87 Platins" in ask(com, "!psn")


def test_link_rules(com):
    assert "So geht's" in ask(com, "!psn link x")
    assert "gibt es nicht" in ask(com, "!psn link Unbekannt99")
    assert "nicht öffentlich" in ask(com, "!psn link geheim")
    assert com.store.get("42") is None
    ask(com, "!psn link maxpower")
    assert "schon mit Zuschauer verknüpft" in ask(com, "!psn link maxpower", uid="7", name="Andere")
    assert "nicht mehr verknüpft" in ask(com, "!psn unlink")
    assert com.store.get("42") is None


def test_other_users_and_psn_ids(com):
    ask(com, "!psn link lena_95", uid="7", name="Lena")
    assert "Lena_95" in ask(com, "!plat @lena")
    assert "noch kein PSN-Konto" in ask(com, "!plat @niemand")
    assert "MaxPower hat 87 Platins" in ask(com, "!plat MaxPower")   # PSN-ID direkt


def test_plat_progress_recent(com):
    ask(com, "!psn link maxpower")
    out = ask(com, "!plat")
    assert "Zuletzt: Elden Ring am 02.12.2026" in out and "4,2 %" in out
    assert ask(com, "!letzteplats").endswith("Elden Ring")
    com.current_game = lambda: {"np_id": NP_GOW, "name": "God of War Ragnarök"}
    out = ask(com, "!fortschritt")
    assert "God of War Ragnarök: 40 %" in out and "🥇 5/10" in out
    assert "Elden Ring: 100 %" in ask(com, "!fortschritt elden")
    assert "kein Spiel" in ask(com, "!fortschritt Tetris")
    out = ask(com, "!letzte")
    assert out.index("Elden Lord") < out.index("Erster Boss") and "Geheim" not in out


def test_latest_plat_by_date_not_by_activity(com):
    """Ball x Pit wurde früh platiniert und rutscht durch spätere DLC-Trophäen wieder
    nach oben. Die letzte Platin ist trotzdem die mit dem jüngsten Platin-Datum."""
    plat_at = {"NPBALL": "2026-01-05T12:00:00Z", "NPASTRO": "2026-12-08T12:00:00Z",
               "NPELDEN": "2026-10-30T12:00:00Z", "NPOLD": "2025-03-01T12:00:00Z"}
    com.psn.titles["1001"] = [   # wie PSN: nach letzter Aktivität sortiert
        title("NPBALL", "Ball x Pit", 100, 1, "2026-12-12T12:00:00Z"),
        title("NPASTRO", "Astro Bot", 100, 1, "2026-12-08T12:00:00Z"),
        title("NPGOW", "God of War", 40, 0, "2026-11-20T12:00:00Z"),
        title("NPELDEN", "Elden Ring", 100, 1, "2026-11-01T12:00:00Z"),
        title("NPOLD", "Altes Spiel", 100, 1, "2025-03-01T12:00:00Z")]
    real_get = com.psn.get

    async def get(url, params=None):
        if url.endswith("/trophyGroups/all/trophies") and "/users/" in url:
            com.psn.calls.append(url)
            np_id = url.split("/npCommunicationIds/")[1].split("/")[0]
            return {"trophies": [{"trophyId": 0, "earned": True, "earnedDateTime": plat_at[np_id],
                                  "trophyEarnedRate": "3.0"}]}
        return await real_get(url, params)
    com.psn.get = get
    ask(com, "!psn link maxpower")
    assert "Zuletzt: Astro Bot am 08.12.2026" in ask(com, "!plat")
    looked = [u for u in com.psn.calls if "/npCommunicationIds/" in u]
    assert not any("NPELDEN" in u or "NPOLD" in u for u in looked)     # älter: muss nicht nachgeschlagen werden
    assert ask(com, "!letzteplats").endswith("Astro Bot · Elden Ring · Ball x Pit · Altes Spiel")


def test_compare_top_milestone(com):
    ask(com, "!psn link maxpower")
    ask(com, "!psn link lena_95", uid="7", name="Lena")
    out = ask(com, "!vergleich @lena")
    assert "MaxPower vs Lena_95" in out and "Level 412 ✅ : 300" in out and "🏆 87 : 120 ✅" in out
    top = ask(com, "!psntop")
    assert top.index("Lena") < top.index("Zuschauer")
    out = ask(com, "!meilenstein")
    assert "noch 13 Platins bis zur 100." in out and "noch 822 Trophäen bis 7.500" in out


def test_cache_saves_requests(com):
    ask(com, "!psn link maxpower")
    n = len(com.psn.calls)
    ask(com, "!psn")
    ask(com, "!meilenstein")
    assert len(com.psn.calls) == n          # Stand kam aus dem Zwischenspeicher


def test_budget_keeps_reserve(com):
    ask(com, "!psn link maxpower")
    com._cache.clear()
    import time
    com.psn._sent.extend([time.monotonic()] * (psn.BUDGET_MAX - RESERVE))
    assert "Pause" in ask(com, "!stats")


def test_cooldown_and_switches(com):
    com.conf["cooldown"] = 60
    ask(com, "!psn link maxpower")
    assert ask(com, "!stats")                # direkt nach dem Verknüpfen: geht sofort
    assert ask(com, "!plat")                 # anderer Befehl: geht auch
    assert ask(com, "!stats") is None        # derselbe Befehl gleich nochmal: gesperrt


def test_free_commands_only_block_same_input(com, monkeypatch):
    """!hatplat kostet keine PSN-Anfrage: ein anderes Spiel geht nach kurzer Zeit, dasselbe nicht."""
    com.conf["cooldown"] = 60
    clock = [1000.0]
    monkeypatch.setattr(community.time, "monotonic", lambda: clock[0])
    seen = []
    async def fake(arg, event):
        seen.append(arg)
        return "ok"
    com.cmd_hatplat = fake
    assert ask(com, "!hatplat isaac") == "ok"
    assert ask(com, "!hatplat the binding of isaac") is None     # zu schnell hintereinander
    clock[0] += community.FREE_GAP
    assert ask(com, "!hatplat the binding of isaac") == "ok"      # anderes Spiel: geht
    clock[0] += 10
    assert ask(com, "!hatplat  Isaac") is None                    # dieselbe Eingabe: volle Pause
    clock[0] += 60
    assert ask(com, "!hatplat isaac") == "ok"
    assert seen == ["isaac", "the binding of isaac", "isaac"]
    com.conf["commands"]["psntop"] = False
    assert com.command("!psntop") is None
    com.conf["enabled"] = False
    assert com.command("!stats") is None


def test_live_platinum_and_milestones(com):
    com.bot_running = lambda: True
    com.stream_live = lambda: True
    ask(com, "!psn link maxpower")
    com.seen(ev("42", "Zuschauer"))
    # Neue Platin (88) + 7.500. Trophäe
    com.psn.summaries["1001"]["earnedTrophies"].update(platinum=88, bronze=5697)
    com.psn.titles["1001"].insert(0, title("NPWR3", "Astro Bot", 100, 1, "2026-12-13T20:00:00Z"))
    assert run(com.live_round()) == 1
    assert any("Platin in Astro Bot" in s and "Nr. 88" in s for s in com.said)
    assert any("7.500. Trophäe" in s for s in com.said)
    # Ohne Stream keine Ansage
    com.said.clear()
    com.stream_live = lambda: False
    com.psn.summaries["1001"]["earnedTrophies"]["platinum"] = 89
    run(com.summary("1001", fresh=True))
    assert com.said == []


def _new_platinum(com):
    com.bot_running = lambda: True
    com.stream_live = lambda: True
    ask(com, "!psn link maxpower")
    com.seen(ev("42", "Zuschauer"))
    com.said.clear()
    com.psn.summaries["1001"]["earnedTrophies"]["platinum"] = 88
    com.psn.titles["1001"].insert(0, title("NPWR3", "Astro Bot", 100, 1, "2026-12-13T20:00:00Z"))
    run(com.live_round())


def test_platinum_overlay_is_off_by_default(com):
    _new_platinum(com)
    assert com.said and com.plat_alerts.overlay()["events"] == []


def test_platinum_overlay_works_without_chat_message(com):
    com.update_settings({"live_platinum": False, "live_milestones": False, "overlay": {"enabled": True}})
    _new_platinum(com)
    assert com.said == [] and com._live_wanted()
    (e,) = com.plat_alerts.overlay()["events"]
    assert (e["user"], e["game"], e["number"], e["more"], e["test"]) == ("Zuschauer", "Astro Bot", 88, 0, False)


def test_platinum_overlay_settings(com):
    ov = com.update_settings({"overlay": {"volume": 500, "seconds": "x", "scale": 10, "sound": False}})["overlay"]
    assert ov == {"enabled": False, "sound": False, "volume": 100, "seconds": 8, "scale": 50}
    # Vorgaben bleiben unberührt, der Test geht auch bei ausgeschalteter Einblendung
    assert PSNCommunity({}, FakePSN(), com.store).conf["overlay"]["volume"] == 70
    assert com.plat_alerts.test()["test"] and len(com.plat_alerts.overlay()["events"]) == 1


def test_live_only_active_viewers(com):
    com.bot_running = lambda: True
    com.stream_live = lambda: True
    ask(com, "!psn link maxpower")
    assert run(com.live_round()) == 0      # noch nichts geschrieben -> nicht aktiv


def test_milestone_math():
    assert next_step(87, PLAT_STEPS, PLAT_EVERY) == 100
    assert next_step(100, PLAT_STEPS, PLAT_EVERY) == 150
    assert crossed(9, 26, PLAT_STEPS, PLAT_EVERY) == [10, 25]
    assert next_step(12000, TROPHY_STEPS, TROPHY_EVERY) == 15000


class Bot:
    def __init__(self, community):
        self.community = community
        self.cfg = {}


def test_chat_commands_route(com):
    cc = ChatCommands(Bot(com))
    assert cc.parse("!stats") == ("!stats", "")
    run(cc.handle(ev(text="!psn link maxpower")))
    assert "Level 412" in run(cc.handle(ev(text="!stats")))
    com.conf["enabled"] = False
    assert cc.parse("!stats") is None


def test_help_lists_and_explains(com):
    class FullBot(Bot):
        def __init__(self, c):
            super().__init__(c)
            self.cfg = {"rewards": [{"kind": "trophy_hour"}]}
            self.tracker = type("T", (), {"title": {"np_id": "x"}})()
            self.deaths = type("D", (), {"conf": {"enabled": True, "chat_permission": "mods_vips"}})()
    cc = ChatCommands(FullBot(com))
    out = run(cc.handle(ev(text="!befehle")))
    assert out.startswith("📋 Tally-Befehle") and len(out) <= 480
    for part in ("!top", "!th", "!trophies", "!deaths", "!psn link", "!stats", "!befehle psn", "!befehle <Befehl>"):
        assert part in out, part
    psn_list = run(cc.handle(ev(uid="20", text="!befehle psn")))
    for part in ("!psntop", "!trophäenzeit", "!seltenheit", "!psnrang", "!längsteplat"):
        assert part in psn_list, part
    assert len(psn_list) <= 480
    assert "heute|woche" in run(cc.handle(ev(uid="21", text="!befehle trophäenzeit")))
    assert "Platz und Votes" in run(cc.handle(ev(uid="22", text="!befehle rang")))     # !rang bleibt der Vote-Befehl
    assert "!fortschritt [Spiel]" in run(cc.handle(ev(uid="9", text="!befehle fortschritt")))
    assert "Mods und VIPs" in run(cc.handle(ev(uid="10", text="!hilfe !death")))
    assert "kenne ich nicht" in run(cc.handle(ev(uid="11", text="!befehle quatsch")))
    com.conf["commands"]["letzte"] = False
    cc._last_channel.clear()      # gleiche Frage im Kanal ist sonst 4 s gesperrt
    assert "!letzte " not in run(cc.handle(ev(uid="12", text="!befehle psn"))) + " "
    com.conf["enabled"] = False
    cc._last_channel.clear()
    assert "PSN" not in run(cc.handle(ev(uid="13", text="!tally")))
