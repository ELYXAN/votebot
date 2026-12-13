"""Chat-Befehle: !top, !rang, !votes, !tally, Abklingzeit, Antwort als Reply."""
import asyncio

from conftest import run

from votebot import twitch


def ev(text, uid="7", name="Viewer1", mid="m1"):
    return {"message": {"text": text}, "chatter_user_id": uid, "chatter_user_name": name,
            "chatter_user_login": name.lower(), "message_id": mid}


def test_top_and_rank(bot):
    C = bot.commands
    assert run(C.handle(ev("!top"))).startswith("🏆 Top 3: 🥇 Assassin´s Creed 2 (2.053) · 🥈 GTA : San Andreas (1.944)")
    assert "Top 4" in run(C.handle(ev("!top 9", uid="8")))
    assert run(C.handle(ev("!rang god of war", uid="9"))) == \
        "God of War 3 steht auf Platz #4 mit 1.281 Votes. Bis Platz #3 fehlen 27 Votes."
    assert "Meintest du 'God of War 3'" in run(C.handle(ev("!rang god of war 5", uid="10")))


def test_votes_and_help(bot):
    bot.stats["voters"] = {"Viewer1": {"count": 3, "weight": 24, "games": {"God of War 3": 20, "Bayonetta": 4}}}
    assert run(bot.commands.handle(ev("!votes"))) == \
        "Du hast in dieser Session 3× gevotet, zusammen 24 Punkte: God of War 3 (20), Bayonetta (4)."
    assert run(bot.commands.handle(ev("!TALLY", uid="2"))).startswith("📋 Tally-Befehle")
    assert run(bot.commands.handle(ev("hallo !top", uid="3"))) is None


def test_cooldowns(bot):
    C = bot.commands
    assert run(C.handle(ev("!rang bayonetta", uid="20")))
    assert run(C.handle(ev("!rang bayonetta", uid="20"))) is None, "gleicher Zuschauer"
    assert run(C.handle(ev("!rang bayonetta", uid="21"))) is None, "gleiche Frage im Kanal"
    assert run(C.handle(ev("!rang uncharted", uid="21")))


def test_reply_and_switch(bot, fake_twitch, monkeypatch):
    sent = []

    async def chat(session, cfg, m, _retry=True, reply_to=None):
        sent.append((m, reply_to))

    monkeypatch.setattr(twitch, "send_chat_message", chat)

    async def go(text, uid):
        bot._on_eventsub_notification({"subscription": {"type": twitch.CHAT_MESSAGE}, "event": ev(text, uid=uid, mid="abc")})
        await asyncio.sleep(0.05)

    run(go("!top", "30"))
    assert sent and sent[0][1] == "abc"
    bot.cfg["chat_commands"] = False
    sent.clear()
    run(go("!tally", "31"))
    assert not sent


def test_missing_scope_is_reported(bot, monkeypatch):
    async def no_scope(*a, **k):
        raise twitch.MissingScopeError("403")

    monkeypatch.setattr(twitch, "eventsub_subscribe_chat", no_scope)
    run(bot._subscribe_chat(None, "broadcaster", "s1"))
    assert bot.chat_state == "missing_scope"
