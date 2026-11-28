"""Vote-Ablauf im Bot: Random Vote, nicht erkannte Spiele, AI-Erstattung, Aliase."""
import collections

import pytest
from conftest import run, vote_data

import votebot.bot as botmod


def test_random_vote_rolls_in_range():
    rolls = collections.Counter(botmod.reward_weight({"kind": "random"}, {"min": 1, "max": 20}) for _ in range(20000))
    assert set(rolls) == set(range(1, 21))
    assert max(rolls.values()) / min(rolls.values()) < 1.3
    assert botmod.reward_weight({"kind": "vote", "weight": 10}) == 10
    assert botmod.reward_weight({"kind": "ai"}) == 0


def test_match_counts_and_fulfills(bot, fake_twitch):
    run(bot._handle_vote(None, vote_data("god of war")))
    assert fake_twitch["calls"] == ["FULFILLED"]
    assert bot.sheets.v["God of War 3"] == 1291
    assert bot.stats["votes_by_game"] == {"God of War 3": 10}
    assert "gevotet" in fake_twitch["chat"][0]


def test_unmatched_is_refunded_with_suggestion(bot, fake_twitch):
    run(bot._handle_vote(None, vote_data("god of war 5")))
    assert fake_twitch["calls"] == ["CANCELED"]
    msg = fake_twitch["chat"][0]
    assert "wurden erstattet" in msg and "God of War 3" in msg
    e = bot.unmatched.entries[-1]
    assert e["refunded"] and e["weight"] == 10


def test_unmatched_without_refund_setting(bot, fake_twitch):
    bot.cfg["refund_unmatched"] = False
    run(bot._handle_vote(None, vote_data("xyzzy")))
    assert fake_twitch["calls"] == ["FULFILLED"] and not bot.unmatched.entries[-1]["refunded"]


def test_manual_unmatched_only_stored(bot, fake_twitch):
    run(bot._handle_vote(None, vote_data("blabla", kind="manual", weight=1)))
    assert not fake_twitch["calls"] and not fake_twitch["chat"] and len(bot.unmatched) == 1


def test_alias_is_used(bot, fake_twitch):
    bot.cfg["aliases"] = {"gta sa": "GTA : San Andreas"}
    run(bot._handle_vote(None, vote_data("GTA SA!")))
    assert bot.sheets.v["GTA : San Andreas"] == 1954


@pytest.mark.parametrize("key,boom", [("", False), ("k", True)])
def test_ai_failure_is_refunded(bot, fake_twitch, monkeypatch, key, boom):
    bot.cfg["openai"]["api_key"] = key

    async def fail(*a):
        raise RuntimeError("down")

    monkeypatch.setattr(botmod.ai, "generate_ai_reply", fail)
    run(bot._handle_ai(None, {}, "Z", "frage", "rai", "v1"))
    assert fake_twitch["calls"] == ["CANCELED"] and "erstattet" in fake_twitch["chat"][0]


def test_ai_answer_is_fulfilled(bot, fake_twitch, monkeypatch):
    bot.cfg["openai"]["api_key"] = "k"

    async def ok(*a):
        return "Berlin"

    monkeypatch.setattr(botmod.ai, "generate_ai_reply", ok)
    run(bot._handle_ai(None, {}, "Z", "frage", "rai", "v1"))
    assert fake_twitch["calls"] == ["FULFILLED"] and "Berlin" in fake_twitch["chat"][0]
