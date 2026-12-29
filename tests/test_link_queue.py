"""Viel los im Chat: Takt für Chat-Nachrichten, Warteschlange fürs Verknüpfen,
eigenes PSN-Konto für die Community."""
import asyncio
import os
import tempfile
import time

from conftest import run
from test_community import FakePSN, ev

from votebot import psn, psnarchive, twitch
from votebot.community import LINK_QUEUE_TTL, RESERVE, LinkStore, PSNCommunity


def make(helper=None):
    d = tempfile.mkdtemp()
    c = PSNCommunity({"psn_community": {"enabled": True, "cooldown": 0}}, FakePSN(),
                     LinkStore(os.path.join(d, "psn_links.json")), helper=helper)
    c.said = []

    async def say(t):
        c.said.append(t)
    c.say = say
    return c


def link(c, name, uid, who):
    return run(c.handle("!psn", f"link {name}", ev(uid, who, f"!psn link {name}")))


def full(client):
    client._sent.extend([time.monotonic()] * psn.BUDGET_MAX)


# --- Warteschlange fürs Verknüpfen ------------------------------------------
def test_link_waits_instead_of_failing_and_finishes_later():
    c = make()
    full(c.psn)
    out = link(c, "maxpower", "42", "Max")
    assert out.startswith("⏳") and "Platz 1" in out and "MaxPower" in out.replace("maxpower", "MaxPower")
    assert c.store.get("42") is None and "42" in c.pending_links
    # Wer danach kommt, stellt sich hinten an, auch wenn kurz Platz wäre
    c.psn._sent.clear()
    assert "Platz 2" in link(c, "lena_95", "7", "Lena")
    assert c.archive.hold()                       # Archiv wartet, solange jemand ansteht
    assert run(c.link_queue_step())               # arbeitet mehrere auf einmal ab
    assert c.store.get("42")["online_id"] == "MaxPower" and c.store.get("7")["online_id"] == "Lena_95"
    assert not c.said                             # Bestätigung kommt gebündelt
    run(c.flush_confirms())
    assert c.said == ["✅ Verknüpft: @Max (MaxPower), @Lena (Lena_95). Ab jetzt reicht z. B. !stats, !plat oder !fortschritt."]
    assert not c.pending_links and not c.archive.hold()
    assert not run(c.link_queue_step())


def test_queue_waits_while_psn_is_busy_and_keeps_order():
    c = make()
    full(c.psn)
    link(c, "maxpower", "42", "Max")
    assert not run(c.link_queue_step()) and "42" in c.pending_links and not c.said
    # Derselbe Zuschauer nochmal: kein zweiter Platz, nur der neue Name
    assert "Platz 1" in link(c, "lena_95", "42", "Max")
    assert len(c.pending_links) == 1 and c.pending_links["42"]["raw"] == "lena_95"


def test_queued_errors_are_reported_and_old_entries_expire():
    c = make()
    full(c.psn)
    link(c, "geheim", "1", "Geheim")
    link(c, "maxpower", "2", "Max")
    c.pending_links["2"]["ts"] -= LINK_QUEUE_TTL + 1
    c.psn._sent.clear()
    assert run(c.link_queue_step())
    assert any(s.startswith("@Max ") and "PSN war zu lange ausgelastet" in s for s in c.said)
    assert any(s.startswith("@Geheim ") and "nicht öffentlich" in s for s in c.said)
    assert not c.pending_links and c.store.get("2") is None


def test_queue_shows_in_snapshot():
    c = make()
    full(c.psn)
    link(c, "maxpower", "42", "Max")
    q = c.snapshot()["link_queue"]
    assert q == [{"twitch": "Max", "psn": "maxpower", "since": q[0]["since"]}]


def test_archive_pauses_while_links_wait():
    c = make()
    c.store.link("9", "Nina", "nina", "1001", "MaxPower")
    c.pending_links["x"] = {"raw": "lena_95", "event": ev("x", "X"), "ts": time.time()}
    assert run(c.archive.step()) is False
    c.pending_links.clear()
    assert run(c.archive.step()) is True


# --- Eigenes Community-Konto ---------------------------------------------------
def test_community_uses_own_account_without_tracker_reserve():
    helper = FakePSN()
    helper.cfg = {"psn_helper": {}}
    helper.key = "psn_helper"
    c = make(helper)
    assert c.psn is c.main and c.reserve == RESERVE and not c.own_account
    helper.conf["refresh_token"] = "y"
    assert c.psn is helper and c.reserve == 0 and c.own_account
    assert c.archive.psn is helper and c.archive.reserve == 0
    link(c, "maxpower", "42", "Max")
    assert helper.calls and not c.main.calls          # Tracker-Konto bleibt unberührt
    full(c.main)                                      # Tracker-Konto voll: Community läuft weiter
    c._confirm_last = -1e9
    assert "Verknüpft" in link(c, "lena_95", "7", "Lena")
    acc = c.snapshot()["account"]
    assert acc["own"] and acc["helper_linked"]


def test_helper_client_keeps_its_own_config_slot():
    cfg = {"psn": {"refresh_token": "main"}}
    main = psn.PSNClient(cfg, lambda c: None)
    helper = psn.PSNClient(cfg, lambda c: None, key="psn_helper")
    assert main.linked and not helper.linked
    helper.conf["npsso"] = "z"
    helper.unlink()
    assert cfg["psn"] == {"refresh_token": "main"} and cfg["psn_helper"] == {}


def test_helper_tokens_count_as_secrets():
    from votebot import config as cfg_mod
    assert ("psn_helper", "npsso") in cfg_mod.SECRET_PATHS
    assert ("psn_helper", "refresh_token") in cfg_mod.SECRET_PATHS


def test_archive_manager_still_accepts_plain_client():
    m = psnarchive.ArchiveManager(FakePSN(), tempfile.mkdtemp(), reserve=60)
    assert isinstance(m.psn, FakePSN) and m.reserve == 60


# --- Takt für Chat-Nachrichten --------------------------------------------------
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.t += s


def test_chat_pacer_spaces_messages_and_respects_window():
    clk = Clock()
    p = twitch.ChatPacer(clock=clk, sleep=clk.sleep)

    async def burst(n, kind):
        for _ in range(n):
            await p.acquire(kind)
            p.release(True)
    run(burst(3, "bot"))
    assert abs(clk.t - 1000 - twitch.CHAT_GAP["bot"] * 2) < 1e-9
    # Nach CHAT_LIMIT Nachrichten wartet die nächste, bis das Fenster wieder Platz hat
    clk.t, p.sent = 2000.0, type(p.sent)()
    run(burst(twitch.CHAT_LIMIT["bot"] + 1, "bot"))
    assert clk.t >= 2000 + twitch.CHAT_WINDOW
    in_window = [x for x in p.sent if clk.t - x < twitch.CHAT_WINDOW]
    assert len(in_window) <= twitch.CHAT_LIMIT["bot"]


def test_chat_pacer_serializes_parallel_senders():
    clk = Clock()
    p = twitch.ChatPacer(clock=clk, sleep=clk.sleep)
    order = []

    async def one(i):
        await p.acquire("broadcaster")
        order.append((i, clk.t))
        await asyncio.sleep(0)
        p.release(True)

    async def main():
        await asyncio.gather(*(one(i) for i in range(5)))
    run(main())
    times = [t for _, t in order]
    assert [i for i, _ in order] == list(range(5))
    assert all(b - a >= twitch.CHAT_GAP["broadcaster"] - 1e-9 for a, b in zip(times, times[1:]))


def test_send_chat_message_retries_once_on_429(monkeypatch):
    clk = Clock()
    monkeypatch.setattr(twitch, "CHAT_PACER", twitch.ChatPacer(clock=clk, sleep=clk.sleep))

    async def ok(*a, **k):
        return True
    monkeypatch.setattr(twitch, "ensure_valid_token", ok)
    answers = [(429, '{"message":"too quickly"}'), (200, "sent")]
    calls = []

    async def post(*a):
        calls.append(a)
        return answers.pop(0)
    monkeypatch.setattr(twitch, "_post_chat", post)
    cfg = {"broadcaster": {"user_id": "1", "access_token": "t"}, "twitch": {"client_id": "c"},
           "chat_bot": {"use_broadcaster": True}}
    assert run(twitch.send_chat_message(None, cfg, "Hallo")) is True
    assert len(calls) == 2 and clk.t - 1000 >= twitch.CHAT_RETRY_AFTER


# --- Verknüpfen mit einer Anfrage -------------------------------------------------
class LegacyPSN(FakePSN):
    """Alter Profil-Endpunkt liefert die Trophäen-Übersicht mit (wie bei PSN)."""
    LEGACY = {"1001": {"level": 412, "progress": 63,
                       "earnedTrophies": {"platinum": 87, "gold": 512, "silver": 1203, "bronze": 4876}},
              "1003": {"level": 0, "progress": 0, "earnedTrophies": {}}}      # privat: leer

    async def get(self, url, params=None):
        body = await super().get(url, params)
        if "/profile2" in url:
            assert "trophySummary" in (params or {}).get("fields", "")
            acc = body["profile"]["accountId"]
            if acc in self.LEGACY:
                body["profile"]["trophySummary"] = self.LEGACY[acc]
        return body


def make_legacy():
    c = make()
    c.main = LegacyPSN()
    return c


def test_link_needs_only_one_request_with_legacy_summary():
    c = make_legacy()
    assert "Verknüpft mit MaxPower" in link(c, "maxpower", "42", "Max")
    assert len(c.psn.calls) == 1 and "/profile2" in c.psn.calls[0]
    assert c.store.get("42")["stats"]["platinum"] == 87
    # !psn danach kommt aus dem Zwischenspeicher
    assert "87 Platins" in run(c.handle("!psn", "", ev("42", "Max", "!psn")))
    assert len(c.psn.calls) == 1


def test_link_falls_back_when_summary_missing_or_empty():
    c = make_legacy()
    assert "Verknüpft mit Lena_95" in link(c, "lena_95", "7", "Lena")       # keine Übersicht mitgeliefert
    assert len(c.psn.calls) == 2 and c.psn.calls[1].endswith("/trophySummary")
    # Leere Übersicht (Level 0, keine Trophäen) ist verdächtig: neuer Endpunkt meldet „privat“
    assert "nicht öffentlich" in link(c, "geheim", "8", "Geheim")
    assert c.store.get("8") is None


def test_link_needs_only_one_free_request():
    c = make_legacy()
    c.psn._sent.extend([time.monotonic()] * (psn.BUDGET_MAX - RESERVE - 1))
    assert "Verknüpft" in link(c, "maxpower", "42", "Max")


def test_lookup_by_psn_id_seeds_summary_cache():
    c = make_legacy()
    out = run(c.handle("!psn", "maxpower", ev("9", "Gast", "!psn maxpower")))
    assert "87 Platins" in out and len(c.psn.calls) == 1


def test_legacy_summary_parsing():
    assert psn.legacy_summary(None) is None
    assert psn.legacy_summary({"level": 0, "earnedTrophies": {}}) is None
    assert psn.legacy_summary({"level": 5, "progress": 20, "earnedTrophies": {"gold": "2"}}) == \
        {"level": 5, "progress": 20, "tier": 0, "earned": {"platinum": 0, "gold": 2, "silver": 0, "bronze": 0}}


# --- Bestätigungen bündeln --------------------------------------------------------
def test_first_confirmation_is_instant_then_bundled():
    c = make()
    assert link(c, "maxpower", "1", "Max").startswith("✅ Verknüpft mit MaxPower")   # sofort, als Antwort
    assert link(c, "lena_95", "2", "lena_95") == ""                                  # kurz danach: gesammelt
    run(c.flush_confirms())
    assert c.said == ["@lena_95 ✅ Verknüpft mit Lena_95! Ab jetzt reicht z. B. !stats, !plat oder !fortschritt."]


def test_bundle_splits_long_lists():
    c = make()
    c._confirms = [(f"Zuschauer_mit_langem_Namen{i}", f"PSN_Name_{i}") for i in range(20)]
    run(c.flush_confirms())
    assert len(c.said) > 1 and all(len(m) <= 480 for m in c.said)
    assert sum(m.count("@") for m in c.said) == 20


# --- Zusatzkonten fürs Archiv -------------------------------------------------------
def extra(key, linked=True):
    x = FakePSN()
    x.cfg, x.key = {key: {"refresh_token": "e"} if linked else {}}, key
    return x


def test_archive_spreads_over_extra_accounts():
    x1, x2 = extra("psn_archive1"), extra("psn_archive2")
    c = make()
    c.extras = [x1, x2, extra("psn_archive3", linked=False)]
    c.store.link("9", "Max", "max", "1001", "MaxPower")
    for _ in range(3):
        assert run(c.archive.step())
    assert x1.calls and x2.calls and not c.main.calls         # gemeinsames Konto bleibt frei
    assert c.archive.capacity() == c.archive.limit() + 2 * psnarchive.EXTRA_MAX
    st = c.archive.status()
    assert [e["key"] for e in st["extras"]] == ["psn_archive1", "psn_archive2"]


def test_failing_extra_account_is_skipped():
    x1 = extra("psn_archive1")

    async def broken(*a, **k):
        raise psn.PSNAuthError("abgelaufen")
    x1.get = broken
    c = make()
    c.extras = [x1]
    c.store.link("9", "Max", "max", "1001", "MaxPower")
    assert run(c.archive.step()) is False
    assert c.archive.status()["extras"][0]["error"] == "abgelaufen"
    assert run(c.archive.step()) is True and c.main.calls     # weiter über das gemeinsame Konto


def test_full_extra_falls_back_to_shared_account():
    x1 = extra("psn_archive1")
    c = make()
    c.extras = [x1]
    c.archive._xsent["psn_archive1"] = __import__("collections").deque([time.monotonic()] * psnarchive.EXTRA_MAX)
    c.store.link("9", "Max", "max", "1001", "MaxPower")
    assert run(c.archive.step()) and c.main.calls and not x1.calls


def test_accounts_overview_lists_every_account():
    c = make()
    rows = c.accounts_overview()
    assert [r["role"] for r in rows] == ["Trophy-Tracker"] and rows[0]["reserve"] == RESERVE
    helper = FakePSN()
    helper.cfg, helper.key = {"psn_helper": {"refresh_token": "y"}}, "psn_helper"
    c = make(helper)
    c.extras = [extra("psn_archive1"), extra("psn_archive2", linked=False)]
    rows = c.accounts_overview()
    assert [r["role"] for r in rows] == ["Trophy-Tracker", "Community", "Archiv 1"]
    assert all(r["reserve"] == 0 and r["max"] == psn.BUDGET_RATE for r in rows)
    assert "accounts" in c.snapshot()


def test_tracker_account_helps_archive_only_while_offline():
    helper = FakePSN()
    helper.cfg, helper.key = {"psn_helper": {"refresh_token": "y"}}, "psn_helper"
    c = make(helper)
    c.store.link("9", "Max", "max", "1001", "MaxPower")
    for live, helps in ((True, False), (None, False), (False, True)):   # live / unbekannt / sicher offline
        c.stream_live = lambda live=live: live
        assert (c.archive.idle_tracker() is c.main) is helps
    assert c.archive.capacity() == psnarchive.OWN_MAX + psnarchive.TRACKER_OFFLINE_MAX
    c.archive._xsent["psn_helper"] = __import__("collections").deque()
    for _ in range(3):
        assert run(c.archive.step())
    assert c.main.calls                                       # Tracker-Konto lädt mit
    c.main._sent.extend([time.monotonic()] * (psn.BUDGET_MAX - psnarchive.TRACKER_OFFLINE_FREE))
    assert c.archive._pick(1) is helper                       # Platz fürs Dashboard bleibt frei
    c.stream_live = lambda: True
    assert c.archive.capacity() == psnarchive.OWN_MAX         # live: Konto gehört wieder dem Tracker


def test_no_tracker_help_without_own_community_account():
    c = make()
    c.stream_live = lambda: False
    assert c.archive.idle_tracker() is None


def test_own_community_account_shares_archive_load_evenly():
    helper = FakePSN()
    helper.cfg, helper.key = {"psn_helper": {"refresh_token": "y"}}, "psn_helper"
    c = make(helper)
    c.stream_live = lambda: False                             # Tracker-Konto hilft mit
    picks = []
    for _ in range(10):
        k = c.archive._pick(1)
        c.archive._charge(k, 1)
        picks.append(k)
    assert picks.count(helper) >= 4 and picks.count(c.main) >= 4
