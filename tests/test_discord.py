"""Discord: Stream-Zusammenfassung per Webhook."""
import json

import pytest
from conftest import run, vote_data
from test_stream_features import watcher

from votebot import discord as dc
from votebot.history import SessionHistory

HOOK = "https://discord.com/api/webhooks/123456789012345678/" + "a" * 60


def standings(*rows):
    return [{"rank": i + 1, "name": n, "votes": v} for i, (n, v) in enumerate(rows)]


def test_webhook_address_is_checked():
    assert dc.valid_webhook(HOOK)
    assert dc.valid_webhook(HOOK.replace("discord.com", "discordapp.com"))
    assert not dc.valid_webhook("https://example.com/api/webhooks/1/abc")
    assert not dc.valid_webhook("http://discord.com/api/webhooks/123456789012345678/" + "a" * 60)
    assert not dc.valid_webhook("")


def test_summary_lists_votes_risers_and_closest_race():
    sess = {"by_game": {"Batman": 243, "Persona 5": 91, "Bound": 1}, "votes": 40, "voters": 12,
            "start_ranks": {"Batman": 4, "Persona 5": 2, "Bound": 3, "Outer Wilds": 1},
            "ended_at": 1_700_000_000}
    now = standings(("Batman", 900), ("Persona 5", 500), ("Outer Wilds", 499), ("Bound", 10))
    e = dc.build_summary(sess, now, {}, "https://docs.google.com/spreadsheets/d/x")
    d = e["description"]
    assert "✨ #1 Batman: +243 Votes" in d and "✨ #4 Bound: +1 Vote" in d
    assert d.index("Batman") < d.index("Persona 5") < d.index("Bound")
    assert "⬆️ #1 Batman: +3 Plätze" in d and "Persona 5: +" not in d.split("Top-Aufsteiger")[1].split("🚀")[0]
    assert "🚀 **Outer Wilds** fehlen nur noch 2 Votes, um #2 zu erreichen!" in d
    assert "[Zum Leaderboard](https://docs.google.com/spreadsheets/d/x)" in d
    assert e["footer"]["text"].startswith("40 Einlösungen · 12 Zuschauer")


def test_summary_options_and_limits():
    sess = {"by_game": {f"Spiel {i}": 100 - i for i in range(40)}}
    now = standings(*[(f"Spiel {i}", 1000 - i * 10) for i in range(40)])
    d = dc.build_summary(sess, now, {"max_games": 5, "race": False, "risers": False, "leaderboard": False},
                         "https://x")["description"]
    assert d.count("✨") == 5 and "… und 35 weitere" in d
    assert "🚀" not in d and "Leaderboard" not in d and "Aufsteiger" not in d


def test_markdown_in_game_names_is_escaped():
    d = dc.build_summary({"by_game": {"*Star*_Wars": 3}}, standings(("*Star*_Wars", 3)), {}, "")["description"]
    assert "\\*Star\\*\\_Wars" in d


def test_closest_race_needs_one_more_than_a_tie():
    r = dc.closest_race(standings(("A", 50), ("B", 50), ("C", 40)))
    assert r == {"name": "B", "need": 1, "target": 1}


def test_session_remembers_ranks_before_first_vote(bot):
    run(bot._handle_vote(None, vote_data("Bayonetta", weight=100)))
    sess = bot.history.sessions[-1]
    assert sess["start_ranks"]["Bayonetta"] == 3          # Stand vor dem Vote
    run(bot._handle_vote(None, vote_data("Uncharted", weight=1)))
    assert bot.history.sessions[-1]["start_ranks"]["Uncharted"] == 5   # bleibt der Anfangsstand


class FakeHttp:
    def __init__(self, status=204):
        self.sent, self.status = [], status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def post(self, url, json=None, params=None):
        self.sent.append(json)
        outer = self

        class R:
            status = outer.status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def text(self):
                return "{}"

            async def json(self, content_type=None):
                return {}
        return R()


def poster(tmp_path, auto=True, status=204):
    hist = SessionHistory(str(tmp_path / "s.json"))
    cfg = {"discord": {"webhook_url": HOOK, "summary": {"auto": auto}}, "sheets": {"spreadsheet_id": "sid"}}

    async def st():
        return standings(("Bayonetta", 10))
    p = dc.DiscordPoster(cfg, hist, st, lambda c: None)
    http = FakeHttp(status)
    p.session_factory = lambda: http
    return p, hist, http


def test_stream_end_posts_once(tmp_path):
    p, hist, http = poster(tmp_path)
    hist.record({"votes_processed": 1, "votes_by_game": {"Bayonetta": 10}, "voters": {"a": {"weight": 10}}}, now=1000)
    run(p.stream_ended(900))
    run(p.stream_ended(900))
    assert len(http.sent) == 1
    emb = http.sent[0]["embeds"][0]
    assert "#1 Bayonetta: +10 Votes" in emb["description"]
    assert http.sent[0]["allowed_mentions"] == {"parse": []}
    assert hist.sessions[-1]["discord_posted_at"]


def test_stream_end_skips_old_session_and_auto_off(tmp_path):
    p, hist, http = poster(tmp_path)
    hist.record({"votes_processed": 1, "votes_by_game": {"Bayonetta": 10}, "voters": {}}, now=1000)
    run(p.stream_ended(5000))        # Session stammt aus einem früheren Stream
    p2, hist2, http2 = poster(tmp_path, auto=False)
    run(p2.stream_ended(900))
    assert http.sent == [] and http2.sent == []


def test_rejected_webhook_reports_error(tmp_path):
    p, hist, http = poster(tmp_path, status=404)
    hist.record({"votes_processed": 1, "votes_by_game": {"Bayonetta": 10}, "voters": {}}, now=1000)
    with pytest.raises(dc.DiscordError, match="neu verbinden"):
        run(p.post_summary())
    assert not p.last["ok"] and "discord_posted_at" not in hist.sessions[-1]


def test_watcher_reports_stream_end_after_grace():
    from votebot import streamwatch
    w, bot, tr = watcher(start=False, stop=False)
    calls = []

    async def ended(since):
        calls.append(since)
    w.on_stream_end = ended
    run(w.observe(True, now=100))
    run(w.observe(False, now=200))
    run(w.observe(False, now=200 + streamwatch.STOP_GRACE - 1))
    assert calls == []
    run(w.observe(False, now=200 + streamwatch.STOP_GRACE))
    run(w.observe(False, now=200 + streamwatch.STOP_GRACE + 60))
    assert calls == [100]
    # kurzer Absturz: wieder live vor Ablauf -> kein Streamende
    run(w.observe(True, now=5000)); run(w.observe(False, now=5100)); run(w.observe(True, now=5200))
    run(w.observe(False, now=5300 + streamwatch.STOP_GRACE + 1))
    assert calls == [100]
