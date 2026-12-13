"""Weihnachtsvote (Advent) und Geburtstags-Vote."""
from datetime import date, datetime

import pytest
from conftest import run, vote_data

from votebot import advent, alerts, birthdays


# --- Advent: Kalender -------------------------------------------------------------
@pytest.mark.parametrize("year,first,fourth", [
    (2026, date(2026, 11, 29), date(2026, 12, 20)),
    (2023, date(2023, 12, 3), date(2023, 12, 24)),   # Heiligabend ist der 4. Advent
    (2025, date(2025, 11, 30), date(2025, 12, 21)),
    (2027, date(2027, 11, 28), date(2027, 12, 19)),
])
def test_advent_sundays(year, first, fourth):
    s = advent.sundays(year)
    assert s[0] == first and s[3] == fourth
    assert all(d.weekday() == 6 for d in s)


def test_stream_day_runs_until_six():
    assert advent.stream_day(datetime(2026, 12, 7, 1, 30)) == date(2026, 12, 6)
    assert advent.stream_day(datetime(2026, 12, 7, 6, 0)) == date(2026, 12, 7)


def test_current_advent():
    assert advent.current_advent(date(2026, 11, 1)) == 1
    assert advent.current_advent(date(2026, 12, 9)) == 2
    assert advent.current_advent(date(2026, 12, 26)) == 4


def test_evaluate_auto_uses_redemption_time():
    cfg = {"advent": {"auto": True, "points": [10, 20, 30, 40], "active": [True, True, False, True]}}
    # 2. Advent 2026 = 06.12., Einlösung 19 Uhr MEZ = 18 Uhr UTC
    ev = advent.evaluate(cfg, "2026-12-06T18:00:00.123456789Z")
    assert ev == {"advent": 2, "points": 20, "open": True, "day": "2026-12-06"}
    # Montagmorgen 2 Uhr gehört noch zum Sonntag
    assert advent.evaluate(cfg, now=datetime(2026, 12, 7, 2, 0))["open"]
    # Mittwoch: nicht freigeschaltet
    assert not advent.evaluate(cfg, now=datetime(2026, 12, 9, 20, 0))["open"]
    # 3. Advent abgeschaltet
    assert not advent.evaluate(cfg, now=datetime(2026, 12, 13, 20, 0))["open"]


def test_evaluate_manual_counts_last_advent():
    cfg = {"advent": {"auto": False, "points": [10, 20, 30, 40]}}
    ev = advent.evaluate(cfg, now=datetime(2026, 12, 16, 20, 0))
    assert ev["open"] and ev["advent"] == 3 and ev["points"] == 30


def test_settings_fill_and_clamp():
    cfg = {"advent": {"points": [5, "x", 99999]}}
    a = advent.settings(cfg)
    assert a["points"] == [5, 1, advent.MAX_POINTS, 40] and a["active"] == [True] * 4


# --- Advent: Bot ------------------------------------------------------------------
def advent_bot(bot):
    bot.cfg["rewards"] = [{"reward_id": "rx", "title": "Weihnachtsvote", "kind": "advent", "limit": "user_stream"}]
    bot.cfg["advent"] = {"auto": True, "points": [10, 20, 30, 40], "active": [True] * 4, "announce": True}
    return bot.cfg["rewards"][0]


def test_advent_vote_counts_advent_points(bot, fake_twitch):
    reward = advent_bot(bot)
    assert bot._enqueue_redemption(reward, {"id": "a1", "user_name": "Elf", "user_input": "bayonetta",
                                            "redeemed_at": "2026-12-20T19:00:00Z"})
    data = bot.queue.get_nowait()
    assert data["weight"] == 40 and data["advent"]["advent"] == 4
    run(bot._handle_vote(None, data))
    assert bot.sheets.v["Bayonetta"] == 1348
    assert fake_twitch["calls"] == ["FULFILLED"]
    assert "🎄 4. Advent" in fake_twitch["chat"][0] and "+40" in fake_twitch["chat"][0]


def test_advent_vote_event_boost(bot, fake_twitch):
    reward = advent_bot(bot)
    bot.event = {"multiplier": 2, "started_at": 0, "ends_at": 9e12}
    bot._enqueue_redemption(reward, {"id": "a2", "user_name": "Elf", "user_input": "bayonetta",
                                     "redeemed_at": "2026-12-06T19:00:00Z"})
    data = bot.queue.get_nowait()
    assert data["weight"] == 40 and data["boost"] == 2


def test_advent_vote_outside_advent_is_refunded(bot, fake_twitch):
    reward = advent_bot(bot)
    bot._enqueue_redemption(reward, {"id": "a3", "user_name": "Elf", "user_input": "bayonetta",
                                     "redeemed_at": "2026-12-09T19:00:00Z"})
    run(bot._handle_vote(None, bot.queue.get_nowait()))
    assert bot.sheets.v["Bayonetta"] == 1308
    assert fake_twitch["calls"] == ["CANCELED"]
    assert "Adventssonntagen" in fake_twitch["chat"][0] and "erstattet" in fake_twitch["chat"][0]


def test_advent_alert(bot, fake_twitch):
    advent_bot(bot)
    data = vote_data("bayonetta", weight=30, kind="advent", title="Weihnachtsvote")
    data.update(reward_id="rx", advent={"advent": 3, "points": 30, "open": True})
    run(bot._handle_vote(None, data))
    ev = bot.alerts.events[-1]
    assert ev["kind"] == "advent" and ev["advent"] == 3 and ev["votes"] == 30 and ev["rarity"] == "epic"


class FakeTwitchRewards:
    def __init__(self, enabled):
        self.enabled = enabled
        self.patches = []

    async def get(self, session, cfg, only_manageable=True):
        return [{"id": "rx", "is_enabled": self.enabled}]

    async def patch(self, session, cfg, rid, fields):
        self.patches.append(fields)
        self.enabled = fields["is_enabled"]
        return {}


def test_advent_sync_toggles_reward(monkeypatch):
    fake = FakeTwitchRewards(enabled=False)
    monkeypatch.setattr(advent.twitch, "get_custom_rewards", fake.get)
    monkeypatch.setattr(advent.twitch, "update_reward", fake.patch)
    monkeypatch.setattr(advent.cfg_mod, "save_config", lambda c: None)
    said = []

    async def say(t):
        said.append(t)

    cfg = {"broadcaster": {"access_token": "t", "user_id": "1"},
           "rewards": [{"reward_id": "rx", "kind": "advent", "limit": "user_stream"}],
           "advent": {"auto": True, "points": [10, 20, 30, 40], "active": [True] * 4, "announce": True}}
    sync = advent.AdventSync(cfg, say=say, bot_running=lambda: True)
    run(sync.sync(datetime(2026, 12, 6, 18, 0)))            # 2. Advent: einblenden + ankündigen
    run(sync.sync(datetime(2026, 12, 6, 19, 0)))            # nichts Neues
    assert fake.patches == [{"is_enabled": True}]
    assert len(said) == 1 and "2. Advent" in said[0] and "20-fach" in said[0] and "einmal pro Zuschauer" in said[0]
    run(sync.sync(datetime(2026, 12, 7, 12, 0)))            # Montag: ausblenden
    assert fake.patches[-1] == {"is_enabled": False}


# --- Geburtstage --------------------------------------------------------------------
@pytest.fixture
def store(tmp_path):
    return birthdays.BirthdayStore(str(tmp_path / "birthdays.json"))


def test_birthday_upsert_and_validation(store):
    p = store.upsert("@Lena_ ", 29, 2)
    assert p["user"] == "Lena_"
    assert store.upsert("lena_", 3, 3)["id"] == p["id"] and len(store.people) == 1
    for bad in [("", 1, 1), ("x", 31, 4), ("x", 0, 1), ("x", "a", 1)]:
        with pytest.raises(ValueError):
            store.upsert(*bad)
    # gespeichert und wieder lesbar
    assert birthdays.BirthdayStore(store.path).people[0]["day"] == 3


def test_birthday_window(store):
    cfg = {"birthday": {"window_days": 7}}
    p = store.upsert("Max", 30, 12)
    st = lambda d: store.status(p, d, 7)  # noqa: E731
    assert st(date(2026, 12, 29))["state"] == "soon"
    assert st(date(2026, 12, 30))["state"] == "due" and st(date(2026, 12, 30))["today"]
    assert st(date(2027, 1, 6))["state"] == "due" and st(date(2027, 1, 6))["occurrence"] == "2026-12-30"
    assert st(date(2027, 1, 7))["state"] == "later"
    assert [r["user"] for r in store.due(cfg, date(2027, 1, 2))] == ["Max"]


def test_feb29_in_normal_year(store):
    p = store.upsert("Leap", 29, 2)
    assert store.status(p, date(2027, 2, 28), 0)["state"] == "due"


def test_give_birthday_once(bot, fake_twitch, tmp_path):
    bot.birthdays = birthdays.BirthdayStore(str(tmp_path / "b.json"))
    p = bot.birthdays.upsert("Geburtstagskind", 2, 12)
    today = date(2026, 12, 4)
    res = run(bot.give_birthday(p["id"], "Uncharted", today=today))
    assert res["points"] == 55 and bot.sheets.v["Uncharted"] == 55
    assert "Alles Gute" in fake_twitch["chat"][0] and "55" in fake_twitch["chat"][0]
    assert bot.recent_votes[0]["kind"] == "birthday" and bot.stats["votes_by_reward"] == {"Geburtstag": 1}
    assert bot.alerts.events[-1]["kind"] == "birthday"
    with pytest.raises(ValueError, match="schon"):
        run(bot.give_birthday(p["id"], "Uncharted", today=today))
    # Rückgängig gibt die Gutschrift wieder frei
    run(bot.undo_vote(bot.recent_votes[0]["id"]))
    assert bot.sheets.v["Uncharted"] == 0
    run(bot.give_birthday(p["id"], "bayonetta", today=today))
    assert bot.sheets.v["Bayonetta"] == 1363


def test_give_birthday_not_due(bot, fake_twitch, tmp_path):
    bot.birthdays = birthdays.BirthdayStore(str(tmp_path / "b.json"))
    p = bot.birthdays.upsert("Später", 24, 12)
    with pytest.raises(ValueError, match="erst am 24.12."):
        run(bot.give_birthday(p["id"], "Uncharted", today=date(2026, 12, 4)))
    bot.birthdays.upsert("Heute", 4, 12)
    with pytest.raises(ValueError, match="nicht in der Liste"):
        run(bot.give_birthday(bot.birthdays.by_name("Heute")["id"], "xyzzy quatsch", today=date(2026, 12, 4)))
    assert not fake_twitch["chat"]


def test_birthday_alert_off_when_alerts_disabled(bot):
    bot.cfg["vote_alerts"]["enabled"] = False
    assert bot.alerts.push_birthday(user="x", game="y", weight=55, result={}) is None
    assert alerts.default_rarity({"kind": "advent"}) == "epic"
