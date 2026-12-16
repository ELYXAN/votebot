"""Platin-Feier, seltene Trophäen, Spielwechsel, Token-Ablauf und Auto-Start bei Streamstart."""
import time

import pytest
from conftest import run
from test_tracker import NP_PS3, NP_PS5, earn, make

from votebot import psn, streamwatch

PS5_TITLE = {"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"}
PS3_TITLE = {"np_id": NP_PS3, "service": "trophy", "platform": "PS3", "name": "Retro"}


def selected(title=PS5_TITLE):
    tr, client = make()
    tr.start = lambda: None          # keine Hintergrundschleife im Test
    run(tr.select(title))
    return tr, client


# --- Seltene Trophäen ------------------------------------------------------------

def test_rare_trophy_is_flagged_in_overlay():
    tr, client = selected()
    earn(client, NP_PS5, 1, trophyEarnedRate="2.3")
    earn(client, NP_PS5, 3, trophyEarnedRate="40.0")
    run(tr.sync())
    ev = {e["name"]: e for e in tr.overlay()["events"]}
    assert ev["Erste Schritte"]["rare"] is True and ev["Erste Schritte"]["rate"] == 2.3
    assert ev["Sammler"]["rare"] is False


def test_rare_highlight_can_be_switched_off():
    tr, client = selected()
    tr.conf["overlay"]["rare_percent"] = 0
    earn(client, NP_PS5, 1, trophyEarnedRate="0.4")
    run(tr.sync())
    assert tr.overlay()["events"][0]["rare"] is False


def test_rare_test_event_is_rare():
    tr, client = selected()
    tr.test_rare()
    e = tr.overlay()["events"][-1]
    assert e["rare"] and e["type"] != "platinum"


# --- Platin-Feier ------------------------------------------------------------------

def test_new_trophies_reach_callback_but_tests_do_not():
    tr, client = selected()
    seen = []
    tr.on_trophy = lambda e, t: seen.append((e["type"], t["name"]))
    tr.test_event()
    tr.test_platinum()
    assert seen == []
    earn(client, NP_PS5, 0)
    run(tr.sync())
    assert seen == [("platinum", "Testspiel")]


def test_platinum_test_does_not_spoil_unearned_platinum():
    tr, _ = selected()
    tr.test_platinum()
    e = tr.overlay()["events"][-1]
    assert e["type"] == "platinum" and e["name"] == "Beispiel-Platin"


def test_platinum_chat_message_only_when_wanted(monkeypatch):
    from votebot.web import app as web

    said = []

    async def fake_announce(text):
        said.append(text)

    monkeypatch.setattr(web.state, "_announce", fake_announce)
    monkeypatch.setattr(web.state.bot, "running", True)
    ov = web.state.tracker.conf["overlay"]

    async def fire(kind):
        web.state._on_trophy({"type": kind, "name": "Alles erledigt"}, {"name": "Testspiel"})
        await __import__("asyncio").sleep(0)

    run(fire("gold"))
    assert said == []
    run(fire("platinum"))
    assert len(said) == 1 and "PLATIN" in said[0] and "Testspiel" in said[0]
    monkeypatch.setitem(ov, "platinum_chat", False)
    run(fire("platinum"))
    assert len(said) == 1


# --- Spielwechsel erkennen ----------------------------------------------------------

def presence(client, games, titles):
    async def now_playing(acc):
        client.presence_calls = getattr(client, "presence_calls", 0) + 1
        return games

    async def title_for_game(acc, title_id):
        return titles.get(title_id)

    client.now_playing = now_playing
    client.title_for_game = title_for_game


OTHER = {"np_id": NP_PS3, "service": "trophy", "name": "Retro", "icon": "", "platform": "PS3"}


def test_other_game_is_suggested_and_can_be_accepted():
    tr, client = selected()
    presence(client, [{"title_id": "CUSA1", "name": "Retro", "platform": "PS4"}], {"CUSA1": OTHER})
    run(tr.check_playing())
    assert tr.snapshot()["detected"]["name"] == "Retro"
    assert tr.title["np_id"] == NP_PS5                      # nur gefragt, nicht umgestellt
    run(tr.answer_detected(True))
    assert tr.title["np_id"] == NP_PS3 and tr.detected is None


def test_dismissed_game_is_not_suggested_again():
    tr, client = selected()
    presence(client, [{"title_id": "CUSA1", "name": "Retro", "platform": "PS4"}], {"CUSA1": OTHER})
    run(tr.check_playing())
    run(tr.answer_detected(False))
    run(tr.check_playing())
    assert tr.detected is None and tr.title["np_id"] == NP_PS5


def test_auto_mode_switches_directly():
    tr, client = selected()
    tr.conf["auto_switch"] = "auto"
    presence(client, [{"title_id": "CUSA1", "name": "Retro", "platform": "PS4"}], {"CUSA1": OTHER})
    run(tr.check_playing())
    assert tr.title["np_id"] == NP_PS3


def test_same_game_or_off_means_nothing_to_do():
    tr, client = selected()
    same = {**OTHER, "np_id": NP_PS5}
    presence(client, [{"title_id": "PPSA1", "name": "Testspiel", "platform": "PS5"}], {"PPSA1": same})
    run(tr.check_playing())
    assert tr.detected is None
    tr.conf["auto_switch"] = "off"
    presence(client, [{"title_id": "CUSA1", "name": "Retro", "platform": "PS4"}], {"CUSA1": OTHER})
    run(tr.check_playing())
    assert tr.detected is None and getattr(client, "presence_calls", 0) == 1


def test_presence_error_does_not_break_tracker():
    tr, client = selected()

    async def broken(acc):
        raise psn.PSNPrivateError("Kein Zugriff")

    client.now_playing = broken
    assert run(tr.check_playing()) is None
    assert "Kein Zugriff" in tr.snapshot()["presence_error"] and tr.error == ""


# --- Token-Ablauf -------------------------------------------------------------------

def _client(conf, handler=None):
    from test_tracker import FakeResp, client_with
    c, script, saved = client_with(handler or (lambda *a: FakeResp()), conf)
    return c, script, saved


def _login_ok(expires_in=5184000):
    from test_tracker import FakeResp

    def handler(method, url, kw):
        if url.endswith("/authorize"):
            return FakeResp(302, headers={"Location": "com.scee.psxandroid.scecompcall://redirect/?code=v3.NEU"})
        if url.endswith("/token"):
            return FakeResp(200, {"access_token": "acc", "expires_in": 3600, "refresh_token": "neu",
                                  "refresh_token_expires_in": expires_in})
        raise AssertionError(url)
    return handler


def test_no_warning_while_tally_can_renew_itself():
    c, _, _ = _client({"npsso": "n" * 64, "refresh_token": "r", "refresh_expires_at": time.time() + 3 * 86400})
    st = c.token_status()
    assert st["auto_renew"] and not st["warn"] and st["days_left"] in (2, 3)


def test_keep_alive_renews_via_npsso_before_expiry():
    c, script, _ = _client({"npsso": "n" * 64, "refresh_token": "alt",
                            "refresh_expires_at": time.time() + 3 * 86400}, _login_ok())
    assert run(c.keep_alive()) == "renewed"
    assert c.conf["refresh_token"] == "neu"
    assert c.conf["refresh_expires_at"] > time.time() + 50 * 86400
    assert c.conf["renewed_at"] and not c.token_status()["warn"]
    assert run(c.keep_alive()) == "ok"                        # danach erst in ~2 Monaten wieder
    assert sum(1 for m, u, kw in script["log"] if u.endswith("/authorize")) == 1


def test_keep_alive_does_nothing_long_before_expiry():
    c, script, _ = _client({"npsso": "n" * 64, "refresh_token": "r",
                            "refresh_expires_at": time.time() + 40 * 86400}, _login_ok())
    assert run(c.keep_alive()) == "ok" and script["log"] == []


def test_warning_only_when_renewal_fails():
    from test_tracker import FakeResp

    def rejected(method, url, kw):
        return FakeResp(302, headers={"Location": "com.scee.psxandroid.scecompcall://redirect/?error=login_required"})

    c, _, _ = _client({"npsso": "n" * 64, "refresh_token": "r",
                       "refresh_expires_at": time.time() + 3 * 86400}, rejected)
    assert run(c.keep_alive()) == "failed"
    st = c.token_status()
    assert st["warn"] and "PSN-Anmeldungen" in st["renew_error"]


def test_without_npsso_warns_a_week_before():
    c, _, _ = _client({"refresh_token": "r", "refresh_expires_at": time.time() + 30 * 86400})
    assert not c.token_status()["warn"]
    c.conf["refresh_expires_at"] = time.time() + 3 * 86400
    assert c.token_status()["warn"]
    c.conf["refresh_expires_at"] = time.time() - 10
    assert c.token_status()["expired"]


def test_token_status_unlinked():
    c = psn.PSNClient({"psn": {}}, lambda c: None)
    assert c.token_status()["linked"] is False and c.token_status()["warn"] is False


# --- Auto-Start bei Streamstart --------------------------------------------------------

class FakeBot:
    def __init__(self):
        self.running = False
        self.starts = self.stops = 0

    def start_blocker(self):
        return None if streamwatch.cfg_mod.is_setup_complete({}) else "Einrichtung fehlt"

    async def start(self):
        self.running, self.starts = True, self.starts + 1

    async def stop(self):
        self.running, self.stops = False, self.stops + 1


def watcher(start=True, stop=True):
    tr, client = selected()
    tr.set_active(False)
    bot = FakeBot()
    cfg = tr.cfg
    cfg["stream_auto"] = {"start": start, "stop": stop}
    w = streamwatch.StreamWatcher(cfg, bot, tr)
    return w, bot, tr


@pytest.fixture
def setup_done(monkeypatch):
    monkeypatch.setattr(streamwatch.cfg_mod, "is_setup_complete", lambda cfg: True)


def test_stream_start_starts_bot_and_tracker(setup_done):
    w, bot, tr = watcher()
    run(w.observe(False, now=0))
    assert bot.starts == 0
    run(w.observe(True, now=60))
    assert bot.running and tr.conf["active"]
    run(w.observe(True, now=120))
    assert bot.starts == 1                                  # nur beim Wechsel


def test_already_live_when_tally_starts(setup_done):
    w, bot, tr = watcher()
    run(w.observe(True, now=0))
    assert bot.running


def test_manual_stop_during_stream_is_respected(setup_done):
    w, bot, tr = watcher()
    run(w.observe(True, now=0))
    run(bot.stop())
    run(w.observe(True, now=60))
    assert not bot.running


def test_stop_only_after_grace_period(setup_done):
    w, bot, tr = watcher()
    run(w.observe(True, now=0))
    run(w.observe(False, now=100))
    run(w.observe(False, now=100 + streamwatch.STOP_GRACE - 1))
    assert bot.running
    run(w.observe(False, now=100 + streamwatch.STOP_GRACE))
    assert not bot.running and not tr.conf["active"]
    assert "nach Streamende gestoppt" in w.last_action


def test_short_outage_keeps_everything_running(setup_done):
    w, bot, tr = watcher()
    run(w.observe(True, now=0))
    run(w.observe(False, now=100))
    run(w.observe(True, now=200))
    run(w.observe(False, now=300))
    run(w.observe(False, now=300 + streamwatch.STOP_GRACE - 1))
    assert bot.running and bot.starts == 1


def test_only_start_or_only_stop(setup_done):
    w, bot, tr = watcher(start=False, stop=True)
    run(w.observe(True, now=0))
    assert not bot.running
    w2, bot2, tr2 = watcher(start=True, stop=False)
    run(w2.observe(True, now=0))
    tr2.stop()
    run(w2.observe(False, now=10))
    run(w2.observe(False, now=10 + streamwatch.STOP_GRACE * 2))
    assert bot2.running


def test_bot_not_started_without_setup(monkeypatch):
    monkeypatch.setattr(streamwatch.cfg_mod, "is_setup_complete", lambda cfg: False)
    w, bot, tr = watcher()
    run(w.observe(True, now=0))
    assert not bot.running and tr.conf["active"]            # Tracker geht trotzdem


# --- Einstellungen über die Schnittstelle -----------------------------------------------

def test_settings_api_for_new_options():
    from fastapi.testclient import TestClient
    from votebot.web import app as web

    client = TestClient(web.app)
    r = client.post("/api/tracker/settings", json={"auto_switch": "auto", "overlay": {
        "rare_percent": 99, "platinum_fx": False, "platinum_sound": False, "platinum_chat": False}})
    assert r.status_code == 200
    snap = client.get("/api/tracker").json()
    assert snap["auto_switch"] == "auto" and snap["overlay"]["rare_percent"] == 50
    assert snap["overlay"]["platinum_fx"] is False and "token" in snap
    assert client.post("/api/tracker/settings", json={"auto_switch": "quatsch"}).status_code == 200
    assert client.get("/api/tracker").json()["auto_switch"] == "auto"
    r = client.post("/api/settings", json={"stream_auto": {"start": True, "stop": False}})
    assert r.status_code == 200
    st = client.get("/api/state").json()
    assert st["stream_auto"]["start"] is True and st["stream_auto"]["stop"] is False
    assert "psn_token" in st
    page = client.get("/overlay/platinum")
    assert page.status_code == 200 and "/api/overlay/trophies" in page.text
    r = client.post("/api/tracker/detected", json={"accept": True})
    assert r.status_code == 400


# --- Spiel erkennen ohne gewähltes Spiel (nur während des Streams) -----------------------

def idle_tracker(live):
    tr, client = make()
    tr.start = lambda: None
    tr.stream_live = lambda: live
    presence(client, [{"title_id": "CUSA1", "name": "Retro", "platform": "PS4"}], {"CUSA1": OTHER})
    return tr, client


def test_idle_detection_only_while_live():
    tr, client = idle_tracker(False)
    assert run(tr.idle_check()) is None and getattr(client, "presence_calls", 0) == 0
    tr, client = idle_tracker(None)                       # Stream-Status unbekannt: auch nicht fragen
    assert run(tr.idle_check()) is None and getattr(client, "presence_calls", 0) == 0


def test_idle_detection_suggests_game_without_title():
    tr, client = idle_tracker(True)
    run(tr.idle_check())
    snap = tr.snapshot()
    assert snap["title"] is None and snap["detected"]["name"] == "Retro"
    run(tr.idle_check())                                  # nicht öfter als alle 5 Minuten
    assert client.presence_calls == 1
    run(tr.answer_detected(True))
    assert tr.title["np_id"] == NP_PS3


def test_idle_detection_auto_selects_without_title():
    tr, client = idle_tracker(True)
    tr.conf["auto_switch"] = "auto"
    run(tr.idle_check())
    assert tr.title["np_id"] == NP_PS3


def test_idle_detection_only_suggests_when_tracker_paused():
    tr, client = idle_tracker(True)
    run(tr.select(PS5_TITLE))
    tr.set_active(False)
    tr.conf["auto_switch"] = "auto"
    tr._presence_at = float("-inf")
    run(tr.idle_check())
    assert tr.title["np_id"] == NP_PS5 and tr.detected["np_id"] == NP_PS3


def test_idle_suggestion_disappears_after_stream():
    tr, client = idle_tracker(True)
    run(tr.idle_check())
    assert tr.detected
    tr.stream_live = lambda: False
    run(tr.idle_check())
    assert tr.detected is None


def test_stream_going_live_triggers_quick_check(setup_done):
    w, bot, tr = watcher(start=False, stop=False)
    tr._presence_at = time.monotonic()
    run(w.observe(True, now=0))
    assert tr._presence_at == float("-inf")


def test_pages_are_never_served_stale_and_transparent_saves():
    """Dashboard und Overlays mit no-cache, sonst zeigen Vorschau/OBS nach einem
    Update noch die alte Seite (z. B. ohne transparenten Hintergrund)."""
    from fastapi.testclient import TestClient
    from votebot.web import app as web

    client = TestClient(web.app)
    for path in ("/overlay/trophies", "/overlay/profile", "/overlay/votes", "/overlay/deaths",
                 "/overlay/chat", "/overlay/platinum"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers.get("cache-control") == "no-cache", path
    client.post("/api/tracker/settings", json={"overlay": {"transparent": True},
                                               "profile_overlay": {"transparent": True, "layout": "compact"}})
    assert client.get("/api/overlay/trophies").json()["settings"]["transparent"] is True
    prof = client.get("/api/overlay/profile").json()["settings"]
    assert prof["transparent"] is True and prof["layout"] == "compact"


def test_idle_detection_right_after_boot(monkeypatch):
    """Frisch gestarteter Rechner: monotonic steht erst bei wenigen Sekunden.
    Die erste Erkennung darf trotzdem nicht übersprungen werden."""
    from votebot import tracker as tmod
    monkeypatch.setattr(tmod.time, "monotonic", lambda: 5.0)
    tr, client = idle_tracker(True)
    run(tr.idle_check())
    assert tr.detected and tr.detected["name"] == "Retro"


def test_accounts_renew_staggered():
    """Mehrere Konten mit gleichem Ablauf: jedes erneuert ein paar Tage früher als das vorige."""
    conf = {"npsso": "n" * 64, "refresh_token": "alt", "refresh_expires_at": time.time() + 10 * 86400}
    main, s_main, _ = _client(conf, _login_ok())
    helper, s_help, _ = _client(conf, _login_ok())
    helper.renew_before = psn.RENEW_BEFORE + 2 * psn.RENEW_STAGGER     # wie stagger=2
    assert run(main.keep_alive()) == "ok" and not s_main["log"]          # 10 Tage: Tracker noch nicht dran
    assert run(helper.keep_alive()) == "renewed"                        # Zusatzkonto schon (ab 11 Tagen)
    assert psn.PSNClient({}, lambda c: None, stagger=3).renew_before == psn.RENEW_BEFORE + 3 * psn.RENEW_STAGGER


def test_staggered_renewal_does_not_loop_with_short_lived_tokens():
    # Sony gibt nur 10 Tage: früh erneuern, aber danach nicht alle 6 Stunden wieder
    c, script, _ = _client({"npsso": "n" * 64, "refresh_token": "alt",
                            "refresh_expires_at": time.time() + 12 * 86400}, _login_ok(expires_in=10 * 86400))
    c.renew_before = psn.RENEW_BEFORE + 5 * psn.RENEW_STAGGER
    assert run(c.keep_alive()) == "renewed"
    assert run(c.keep_alive()) == "ok"
    assert sum(1 for m, u, kw in script["log"] if u.endswith("/authorize")) == 1
