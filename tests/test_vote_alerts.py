"""Vote-Einblendungen fürs OBS-Overlay: Seltenheit, Farbe, Bot-Anbindung, Schnittstelle."""
import pytest
from conftest import run, vote_data

from votebot import alerts


def test_default_rarity_by_weight_and_kind():
    assert alerts.default_rarity({"kind": "vote", "weight": 1}) == "common"
    assert alerts.default_rarity({"kind": "vote", "weight": 3}) == "uncommon"
    assert alerts.default_rarity({"kind": "vote", "weight": 5}) == "rare"
    assert alerts.default_rarity({"kind": "vote", "weight": 10}) == "epic"
    assert alerts.default_rarity({"kind": "vote", "weight": 50}) == "legendary"
    assert alerts.default_rarity({"kind": "random"}) == "auto"


@pytest.mark.parametrize("roll,expected", [(1, "common"), (5, "common"), (6, "uncommon"), (11, "rare"),
                                           (16, "epic"), (19, "epic"), (20, "legendary")])
def test_roll_rarity(roll, expected):
    assert alerts.roll_rarity(roll, 1, 20) == expected


def test_validate():
    assert alerts.validate({"rarity": "epic", "color": "#FF0088", "enabled": 0}, "vote") == \
        {"rarity": "epic", "color": "#ff0088", "enabled": False}
    assert alerts.validate({"rarity": "auto"}, "random") == {"rarity": "auto"}
    with pytest.raises(ValueError):
        alerts.validate({"rarity": "auto"}, "vote")
    with pytest.raises(ValueError):
        alerts.validate({"color": "red"}, "vote")
    assert alerts.validate({"color": ""}, "vote") == {"color": ""}


def test_vote_creates_alert_with_rank_and_color(bot):
    bot.cfg["rewards"][0]["alert"] = {"color": "#123456", "rarity": "legendary"}
    run(bot._handle_vote(None, vote_data("god of war", user="Lumi")))
    ev = bot.alerts.overlay()["events"][-1]
    assert ev["user"] == "Lumi" and ev["game"] == "God of War 3" and ev["votes"] == 10
    assert ev["rarity"] == "legendary" and ev["color"] == "#123456"
    assert ev["total"] == 1291 and ev["rank"] >= 1


def test_default_color_follows_rarity(bot):
    run(bot._handle_vote(None, vote_data("god of war")))
    ev = bot.alerts.overlay()["events"][-1]
    assert ev["rarity"] == "epic" and ev["color"] == alerts.RARITY_COLOR["epic"]


def test_no_alert_when_disabled_or_unmatched_or_manual(bot):
    bot.cfg["rewards"][0]["alert"] = {"enabled": False}
    run(bot._handle_vote(None, vote_data("god of war")))
    run(bot._handle_vote(None, vote_data("xyzzy unbekannt")))
    bot.cfg["rewards"][0]["alert"] = {"enabled": True}
    run(bot._handle_vote(None, vote_data("god of war", kind="manual", weight=1)))
    assert bot.alerts.overlay()["events"] == []
    bot.cfg["vote_alerts"]["enabled"] = False
    run(bot._handle_vote(None, vote_data("god of war")))
    assert bot.alerts.overlay()["events"] == []


def test_random_auto_rarity_uses_base_roll_not_event_boost(bot):
    bot.cfg["rewards"] = [{"reward_id": "rv", "title": "Random", "kind": "random"}]
    bot.cfg["random_vote"] = {"min": 1, "max": 20}
    data = vote_data("god of war", weight=40)
    data["boost"] = 2          # Event ×2: gewürfelt wurde 20
    run(bot._handle_vote(None, data))
    ev = bot.alerts.overlay()["events"][-1]
    assert ev["random"] and ev["base"] == 20 and ev["votes"] == 40 and ev["boost"] == 2
    assert ev["rarity"] == "legendary"


def test_test_event_marks_test_and_ignores_reward_switch(bot):
    bot.cfg["rewards"][0]["alert"] = {"enabled": False}
    ev = bot.alerts.test("rv", "Far Cry 3")
    assert ev["test"] and ev["game"] == "Far Cry 3" and ev["user"] == "Testzuschauer"
    with pytest.raises(ValueError):
        bot.alerts.test("gibt-es-nicht")


def test_api_settings_reward_and_overlay(monkeypatch):
    from fastapi.testclient import TestClient
    from votebot import config as cfg_mod
    from votebot.web import app as web

    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    web.state.cfg["rewards"] = [{"reward_id": "r1", "title": "Vote x5", "kind": "vote", "weight": 5},
                                {"reward_id": "r2", "title": "AI", "kind": "ai"}]
    client = TestClient(web.app)
    d = client.get("/api/vote-alerts").json()
    assert [r["reward_id"] for r in d["rewards"]] == ["r1"]          # AI zählt keine Votes
    assert d["rewards"][0]["alert"]["rarity"] == "rare"
    assert client.post("/api/vote-alerts/settings", json={"volume": 500, "seconds": 1}).status_code == 200
    s = client.get("/api/vote-alerts").json()["settings"]
    assert s["volume"] == 100 and s["seconds"] == 3
    r = client.post("/api/rewards/r1/alert", json={"color": "#00ff00", "rarity": "epic"})
    assert r.status_code == 200 and r.json()["alert"]["color"] == "#00ff00"
    assert client.post("/api/rewards/r1/alert", json={"rarity": "auto"}).status_code == 400
    assert client.post("/api/rewards/r2/alert", json={"rarity": "epic"}).status_code == 404
    seq = client.get("/api/overlay/votes").json()["seq"]
    assert client.post("/api/vote-alerts/test", json={"reward_id": "r1"}).status_code == 200
    ov = client.get("/api/overlay/votes").json()
    assert ov["seq"] == seq + 1 and ov["events"][-1]["color"] == "#00ff00"
    page = client.get("/overlay/votes")
    assert page.status_code == 200 and "/static/vote-sounds.js" in page.text


def test_settings_random_curve(monkeypatch):
    from fastapi.testclient import TestClient
    from votebot import config as cfg_mod
    from votebot.web import app as web

    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    client = TestClient(web.app)
    assert client.post("/api/settings", json={"random_curve": "strong"}).status_code == 200
    assert web.state.cfg["random_vote"]["curve"] == "strong"
    # Bereich ändern behält die Verteilung
    assert client.post("/api/settings", json={"random_min": 2, "random_max": 30}).status_code == 200
    assert web.state.cfg["random_vote"] == {"min": 2, "max": 30, "curve": "strong"}
    assert client.post("/api/settings", json={"random_curve": "wild"}).status_code == 400


def test_trophy_hour_booking_shows_alert(bot, fake_twitch, monkeypatch):
    bot.cfg["rewards"].append({"reward_id": "rth", "title": "Trophy Hour buchen", "kind": "trophy_hour"})
    monkeypatch.setattr(type(bot.sheets), "ready", True, raising=False)

    async def book(user, psn):
        return {"row": 9, "number": 2, "position": 4}

    monkeypatch.setattr(bot.trophy, "book", book)
    run(bot._handle_trophy_hour(None, "Lumi", "lumi_ps", "rth", "v1"))
    run(bot._handle_trophy_hour(None, "Lumi", "ungültig!!", "rth", "v2"))   # abgelehnt -> keine Einblendung
    [ev] = bot.alerts.overlay()["events"]
    assert (ev["kind"], ev["user"], ev["psn"], ev["position"], ev["number"], ev["rarity"]) == \
        ("trophy_hour", "Lumi", "lumi_ps", 4, 2, "epic")


def test_test_event_for_booking_and_suggestion(bot):
    bot.cfg["rewards"] += [{"reward_id": "rth", "title": "TH", "kind": "trophy_hour"},
                           {"reward_id": "rs", "title": "Vorschlag", "kind": "suggest_short"},
                           {"reward_id": "rai", "title": "AI", "kind": "ai"}]
    assert bot.alerts.test("rth")["kind"] == "trophy_hour"
    ev = bot.alerts.test("rs")
    assert ev["kind"] == "suggest_short" and ev["list"] == "Platin Playlist (kurz)" and ev["rarity"] == "uncommon"
    with pytest.raises(ValueError):
        bot.alerts.test("rai")
