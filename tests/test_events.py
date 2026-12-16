"""Event-Warteschlange: Subs, Resubs, Sub-Bomben, Bits und das Zuordnen im Dashboard."""
import pytest
from conftest import run

from votebot import events, twitch


@pytest.fixture
def ev_bot(bot, tmp_path):
    bot.events = events.EventQueue(str(tmp_path / "events.json"))
    bot.cfg.pop("event_votes", None)
    return bot


def notice(kind, mid, user="Fan", uid="42", **data):
    return {"message_id": mid, "notice_type": kind, "chatter_user_name": user, "chatter_user_login": user.lower(),
            "chatter_user_id": uid, "chatter_is_anonymous": False, kind: data}


def push(bot, sub_type, event):
    bot._on_eventsub_notification({"subscription": {"type": sub_type}, "event": event})


# --- Regeln ---------------------------------------------------------------------
def test_defaults_and_apply_settings():
    cfg = {}
    s = events.settings(cfg)
    assert s["sub"]["t1"] == 10 and s["sub"]["prime"] == 10 and s["bits"] == {"on": True, "boost": False,
                                                                              "per": 100, "votes": 1}
    events.apply_settings(cfg, {"sub": {"t1": 12, "on": False}, "bits": {"per": 50}, "ask_text": "  hi  {user} "})
    assert cfg["event_votes"]["sub"]["t1"] == 12 and not cfg["event_votes"]["sub"]["on"]
    assert cfg["event_votes"]["bits"]["per"] == 50 and cfg["event_votes"]["ask_text"] == "hi {user}"
    with pytest.raises(ValueError):
        events.apply_settings(cfg, {"bits": {"per": 0}})
    with pytest.raises(ValueError):
        events.apply_settings(cfg, {"gift": {"t1": "x"}})


def test_ask_message_survives_bad_placeholder():
    cfg = {"event_votes": {"ask_text": "Hallo {wer}"}}
    e = {"kind": "sub", "tier": "t1", "user": "Fan", "votes": 10, "allocations": []}
    assert "@Fan" in events.ask_message(cfg, e)


# --- Erkennen ---------------------------------------------------------------------
def test_sub_prime_and_resub(ev_bot):
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("sub", "m1", sub_tier="1000", is_prime=True))
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("sub", "m2", user="Big", sub_tier="3000", is_prime=False))
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("resub", "m3", sub_tier="2000", cumulative_months=14))
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("sub", "m1", sub_tier="1000", is_prime=True))  # doppelt
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("raid", "m4"))
    got = [(e["kind"], e["tier"], e["votes"]) for e in ev_bot.events.entries]
    assert got == [("sub", "prime", 10), ("sub", "t3", 50), ("resub", "t2", 20)]
    assert events.detail(ev_bot.events.entries[2]) == "Resub · Tier 2 · 14 Monate"


def test_sub_bomb_is_one_event_in_any_order(ev_bot):
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("community_sub_gift", "c1", id="g1", total=5, sub_tier="1000"))
    for i in range(5):
        push(ev_bot, twitch.CHAT_NOTIFICATION, notice("sub_gift", f"s{i}", community_gift_id="g1", sub_tier="1000"))
    # Einzelmeldungen vor der Sammelmeldung
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("sub_gift", "t0", user="B", uid="7", community_gift_id="g2",
                                                  sub_tier="1000"))
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("sub_gift", "t1", user="B", uid="7", community_gift_id="g2",
                                                  sub_tier="1000"))
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("community_sub_gift", "c2", user="B", uid="7", id="g2", total=3,
                                                  sub_tier="1000"))
    # einzelner geschenkter Sub ohne Sub-Bombe
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("sub_gift", "x1", community_gift_id="", sub_tier="2000"))
    got = [(e["count"], e["votes"], bool(e.get("provisional"))) for e in ev_bot.events.entries]
    assert got == [(5, 50, False), (3, 30, False), (1, 20, False)]
    assert events.thanks(ev_bot.events.entries[0]) == "die 5 verschenkten Subs"


def test_anonymous_gift(ev_bot):
    n = notice("community_sub_gift", "c9", id="g9", total=2, sub_tier="1000")
    n["chatter_is_anonymous"] = True
    push(ev_bot, twitch.CHAT_NOTIFICATION, n)
    e = ev_bot.events.entries[0]
    assert e["user"] == "Anonym" and e["user_id"] == ""
    with pytest.raises(ValueError, match="anonym"):
        run(ev_bot.ask_event(e["id"]))


def test_rule_off_and_boost(ev_bot):
    events.apply_settings(ev_bot.cfg, {"resub": {"on": False}, "sub": {"boost": True}})
    ev_bot.event = {"multiplier": 2, "started_at": 0, "ends_at": 9e12}
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("resub", "r1", sub_tier="1000"))
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("sub", "r2", sub_tier="1000"))
    push(ev_bot, twitch.CHAT_NOTIFICATION, notice("community_sub_gift", "r3", id="g", total=1, sub_tier="1000"))
    assert [(e["kind"], e["votes"], e["boost"]) for e in ev_bot.events.entries] == [("sub", 20, 2), ("gift", 10, 1)]


def chat(mid, bits, user="Cheerer", uid="9", text="Cheer"):
    return {"message_id": mid, "chatter_user_name": user, "chatter_user_login": user.lower(),
            "chatter_user_id": uid, "message": {"text": text}, "cheer": {"bits": bits} if bits else None}


def test_bits_merge_carry_and_dedupe(ev_bot):
    push(ev_bot, twitch.CHAT_MESSAGE, chat("b1", 50))            # unter 100: gesammelt
    assert ev_bot.events.entries == []
    push(ev_bot, twitch.CHAT_MESSAGE, chat("b2", 160))           # 210 -> 2 Votes, 10 Rest
    push(ev_bot, twitch.CHAT_MESSAGE, chat("b2", 160))           # doppelt zugestellt
    push(ev_bot, twitch.CHAT_MESSAGE, chat("b3", 90))            # 100 -> zusammengefasst
    assert len(ev_bot.events.entries) == 1
    e = ev_bot.events.entries[0]
    assert e["amount"] == 300 and e["votes"] == 3


def test_bits_from_shared_chat_partner_ignored(ev_bot):
    ev_bot.cfg["broadcaster"]["user_id"] = "100"
    m = chat("p1", 500)
    m["source_broadcaster_user_id"] = "200"
    push(ev_bot, twitch.CHAT_MESSAGE, m)
    assert ev_bot.events.entries == []


def test_chat_message_over_two_connections_answered_once(ev_bot, monkeypatch):
    seen = []
    monkeypatch.setattr(ev_bot, "_on_chat_message", lambda e: seen.append(e["message_id"]))
    push(ev_bot, twitch.CHAT_MESSAGE, chat("d1", 0, text="!top"))
    push(ev_bot, twitch.CHAT_MESSAGE, chat("d1", 0, text="!top"))
    assert seen == ["d1"]


# --- Zuordnen ---------------------------------------------------------------------
def bomb(bot, total=5):
    push(bot, twitch.CHAT_NOTIFICATION, notice("community_sub_gift", f"c{total}", id=f"g{total}", total=total,
                                               sub_tier="1000"))
    return bot.events.entries[-1]


def test_book_split_over_two_games(ev_bot, fake_twitch):
    e = bomb(ev_bot, 5)  # 50 Votes
    res = run(ev_bot.book_event(e["id"], [{"game": "God of War 3", "votes": 15}, {"game": "bayonetta", "votes": 30}]))
    assert res["remaining"] == 5
    assert ev_bot.sheets.v["God of War 3"] == 1296 and ev_bot.sheets.v["Bayonetta"] == 1338
    assert events.status(e) == "partial"
    assert [v["kind"] for v in ev_bot.recent_votes] == ["event", "event"]
    assert ev_bot.stats["votes_by_reward"] == {"Geschenkte Subs": 2}
    assert "Noch offen: 5 Votes" in fake_twitch["chat"][-1] and "@Fan" in fake_twitch["chat"][-1]
    run(ev_bot.book_event(e["id"], [{"game": "Uncharted", "votes": 5}]))
    assert events.status(e) == "done" and e["closed_at"]


def test_book_validation(ev_bot):
    e = bomb(ev_bot, 1)  # 10 Votes
    with pytest.raises(ValueError, match="nur 10"):
        run(ev_bot.book_event(e["id"], [{"game": "Uncharted", "votes": 8}, {"game": "Bayonetta", "votes": 3}]))
    with pytest.raises(ValueError, match="nicht in der Liste"):
        run(ev_bot.book_event(e["id"], [{"game": "Zelda", "votes": 1}]))
    with pytest.raises(ValueError, match="mindestens ein Spiel"):
        run(ev_bot.book_event(e["id"], [{"game": "", "votes": ""}]))
    assert ev_bot.sheets.v["Uncharted"] == 0 and e["allocations"] == []


def test_undo_and_rebook_update_event(ev_bot):
    e = bomb(ev_bot, 1)
    run(ev_bot.book_event(e["id"], [{"game": "Uncharted", "votes": 4}, {"game": "Bayonetta", "votes": 6}]))
    assert events.status(e) == "done"
    v_bay, v_unc = ev_bot.recent_votes[0]["id"], ev_bot.recent_votes[1]["id"]
    run(ev_bot.undo_vote(v_bay))
    assert events.status(e) == "partial" and events.remaining(e) == 6
    run(ev_bot.undo_vote(v_unc, rebook_to="God of War 3"))
    assert e["allocations"][0]["game"] == "God of War 3" and events.remaining(e) == 6


def test_test_event_books_nothing(ev_bot):
    e = ev_bot.events.add_test(ev_bot.cfg)
    before = dict(ev_bot.sheets.v)
    res = run(ev_bot.book_event(e["id"], [{"game": "Uncharted", "votes": 50}]))
    assert res["test"] and ev_bot.sheets.v == before and events.status(e) == "done"


def test_set_votes_dismiss_restore_and_persist(ev_bot, tmp_path):
    e = bomb(ev_bot, 2)
    run(ev_bot.book_event(e["id"], [{"game": "Uncharted", "votes": 5}]))
    with pytest.raises(ValueError, match="schon 5"):
        ev_bot.events.set_votes(e["id"], 3)
    ev_bot.events.set_votes(e["id"], 25)
    assert events.remaining(e) == 20
    ev_bot.events.dismiss(e["id"])
    assert ev_bot.events.open() == []
    ev_bot.events.restore(e["id"])
    again = events.EventQueue(str(tmp_path / "events.json"))
    assert again.get(e["id"])["votes"] == 25 and again.seen("c2")


def test_ask_event_sends_chat_and_marks(ev_bot, fake_twitch):
    e = bomb(ev_bot, 5)
    res = run(ev_bot.ask_event(e["id"]))
    assert "@Fan danke für die 5 verschenkten Subs" in res["message"] and "50 Votes" in res["message"]
    assert fake_twitch["chat"][-1] == res["message"] and e["asked_at"]


def test_status_reports_open_events(ev_bot):
    bomb(ev_bot, 3)
    st = ev_bot.status()
    assert st["events_open"] == 1 and st["events_version"] >= 1


def test_prune_keeps_open(tmp_path):
    q = events.EventQueue(str(tmp_path / "e.json"))
    for i in range(events.KEEP_DONE + 20):
        e = q._new("sub", user=f"u{i}", user_id=str(i), tier="t1", votes=1, boost=1)
        e["dismissed"] = True
        e["closed_at"] = i
    keep = q._new("sub", user="open", user_id="x", tier="t1", votes=1, boost=1)
    q._save()
    assert len(q.entries) == events.KEEP_DONE + 1 and q.get(keep["id"])


def test_status_shows_connecting_without_push(ev_bot):
    ev_bot.events_state = "live"
    ev_bot.push_live = False
    assert ev_bot.status()["events_state"] == "connecting"
    ev_bot.push_live = True
    assert ev_bot.status()["events_state"] == "live"
