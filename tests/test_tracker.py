"""Trophy-Tracker: PSN-Anbindung (gefälscht), neue Trophäen, PS3-Haken, Overlay, Chat."""
import json
import os
import tempfile

import pytest
from conftest import run

from votebot import psn
from votebot.tracker import TrophyTracker

NP_PS5 = "NPWR20001_00"
NP_PS3 = "NPWR00301_00"

DEFS = {
    NP_PS5: [
        {"trophyId": 0, "trophyType": "platinum", "trophyName": "Alles erledigt", "trophyDetail": "Alle Trophäen",
         "trophyIconUrl": "https://psnobj.prod.dl.playstation.net/p.png", "trophyGroupId": "default"},
        {"trophyId": 1, "trophyType": "bronze", "trophyName": "Erste Schritte", "trophyDetail": "Kapitel 1",
         "trophyIconUrl": "https://psnobj.prod.dl.playstation.net/1.png", "trophyGroupId": "default"},
        {"trophyId": 2, "trophyType": "gold", "trophyName": "Geheimer Boss", "trophyDetail": "Besiege ihn",
         "trophyHidden": True, "trophyGroupId": "default"},
        {"trophyId": 3, "trophyType": "silver", "trophyName": "Sammler", "trophyDetail": "300 Federn",
         "trophyProgressTargetValue": "300", "trophyGroupId": "001"},
    ],
    NP_PS3: [
        {"trophyId": 0, "trophyType": "bronze", "trophyName": "Retro A", "trophyDetail": "a"},
        {"trophyId": 1, "trophyType": "silver", "trophyName": "Retro B", "trophyDetail": "b"},
    ],
}


class FakePSN(psn.PSNClient):
    """PSN-Client ohne Netz: beantwortet ``get`` aus Tabellen."""

    def __init__(self):
        self.saved = 0
        super().__init__({"psn": {"refresh_token": "x", "login_account_id": "111", "login_online_id": "Streamer"}},
                         lambda c: None)
        self.earned_state = {NP_PS5: {}, NP_PS3: {}}
        self.calls = []
        self.fail = None
        self.level, self.gold, self.prog_b = 120, 10, 35

    async def get(self, url, params=None, lang=None):
        self.calls.append(url)
        self.langs = getattr(self, "langs", []) + [lang]
        if self.fail:
            raise self.fail
        if url.endswith("/trophyGroups/all/trophies") and "/users/" not in url:
            np_id = url.split("/npCommunicationIds/")[1].split("/")[0]
            return {"trophies": DEFS[np_id]}
        if url.endswith("/trophyGroups") and "/users/" not in url:
            return {"trophyGroups": [{"trophyGroupId": "default", "trophyGroupName": "Hauptspiel"},
                                     {"trophyGroupId": "001", "trophyGroupName": "Federn-DLC"}]}
        if url.endswith("/trophySummary"):
            return {"trophyLevel": self.level, "progress": 40,
                    "earnedTrophies": {"platinum": 3, "gold": self.gold, "silver": 20, "bronze": 50}}
        if url.endswith("/trophyTitles") and "/users/" in url:
            t = [{"npCommunicationId": NP_PS5, "trophyTitleName": "A (en)" if lang == "en-US" else "A", "trophyTitlePlatform": "PS5", "progress": 100},
                 {"npCommunicationId": NP_PS3, "trophyTitleName": "B", "trophyTitlePlatform": "PS3", "progress": self.prog_b}]
            return {"trophyTitles": t, "totalItemCount": 2}
        if url.endswith("/profile2"):
            return {"profile": {"accountId": "111", "onlineId": "Streamer",
                                "avatarUrls": [{"size": "s", "avatarUrl": "https://a.playstation.net/s.png"},
                                               {"size": "l", "avatarUrl": "https://a.playstation.net/l.png"}]}}
        if "/users/" in url and url.endswith("/trophyGroups/all/trophies"):
            np_id = url.split("/npCommunicationIds/")[1].split("/")[0]
            state = self.earned_state[np_id]
            if state is None:
                raise psn.PSNNotFound("nie gespielt")
            return {"trophies": [{"trophyId": t["trophyId"], **state.get(t["trophyId"], {"earned": False})}
                                 for t in DEFS[np_id]]}
        raise AssertionError(f"unerwartete URL {url}")


def make(tmp=None):
    tmp = tmp or tempfile.mkdtemp()
    client = FakePSN()
    cfg = client.cfg
    tr = TrophyTracker(cfg, client, lambda c: None, os.path.join(tmp, "trophy_manual.json"))
    return tr, client


def earn(client, np_id, tid, at="2026-11-29T20:00:00Z", **extra):
    client.earned_state[np_id][tid] = {"earned": True, "earnedDateTime": at, "trophyEarnedRate": "12.5", **extra}


# --- Plattformen --------------------------------------------------------------

def test_service_and_legacy():
    assert psn.service_for("PS5") == "trophy2"
    assert psn.service_for("PS4") == "trophy"
    assert psn.service_for("PS3") == "trophy"
    assert psn.is_legacy("PS3") and psn.is_legacy("PSVITA") and psn.is_legacy("PS3,PSVITA")
    assert not psn.is_legacy("PS4") and not psn.is_legacy("PS4,PSVITA") and not psn.is_legacy("")
    assert psn.platform_label("PS4,PSVITA") == "PS4 / PS Vita"


def test_title_from_api_uses_service_name_or_platform():
    t = psn.title_from_api({"npCommunicationId": NP_PS5, "trophyTitlePlatform": "PS5", "trophyTitleName": "X",
                            "definedTrophies": {"bronze": 3, "gold": 1}, "earnedTrophies": {"bronze": 1}})
    assert t["service"] == "trophy2"
    assert t["defined"] == {"platinum": 0, "gold": 1, "silver": 0, "bronze": 3}


# --- Auswahl und Abfrage --------------------------------------------------------

def test_select_loads_trophies_without_announcing_old_ones():
    tr, client = make()
    earn(client, NP_PS5, 1)
    run(tr.select({"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"}))
    tr.stop()
    snap = tr.snapshot()
    assert snap["title"]["service"] == "trophy2" and not snap["title"]["legacy"]
    assert snap["summary"]["earned_count"] == 1 and snap["summary"]["count"] == 4
    assert snap["groups"]["001"] == "Federn-DLC"
    assert not list(tr.events)


def test_sync_reports_new_trophy_once():
    tr, client = make()
    run(tr.select({"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"}))
    tr.stop()
    earn(client, NP_PS5, 3, progress="300")
    new = run(tr.sync())
    assert [t["name"] for t in new] == ["Sammler"]
    assert run(tr.sync()) == []
    ov = tr.overlay()
    assert ov["seq"] == 1 and ov["events"][0]["name"] == "Sammler"
    assert ov["summary"]["earned"]["silver"] == 1


def test_select_rejects_bad_id():
    tr, _ = make()
    with pytest.raises(ValueError):
        run(tr.select({"np_id": "CUSA12345", "platform": "PS4"}))


def test_game_never_started_counts_zero():
    tr, client = make()
    client.earned_state[NP_PS3] = None   # PSN: 404, PS3 nie synchronisiert
    run(tr.select({"np_id": NP_PS3, "platform": "PS3", "name": "Retro"}))
    tr.stop()
    assert tr.snapshot()["summary"]["earned_count"] == 0


def test_error_is_kept_for_dashboard():
    tr, client = make()
    run(tr.select({"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"}))
    tr.stop()
    client.fail = psn.PSNPrivateError("privat")
    with pytest.raises(psn.PSNPrivateError):
        run(tr.sync())
    assert tr.snapshot()["error"] == "privat"


# --- PS3: von Hand abhaken -----------------------------------------------------

def test_ps3_manual_mark_then_psn_sync_takes_over():
    tmp = tempfile.mkdtemp()
    tr, client = make(tmp)
    run(tr.select({"np_id": NP_PS3, "platform": "PS3", "name": "Retro"}))
    tr.stop()
    assert tr.legacy and tr.interval() >= 120
    tr.mark(1, True)
    snap = tr.snapshot()
    row = next(r for r in snap["trophies"] if r["id"] == 1)
    assert row["earned"] and row["source"] == "manual"
    assert tr.overlay()["events"][0]["name"] == "Retro B"
    with open(os.path.join(tmp, "trophy_manual.json"), encoding="utf-8") as f:
        assert json.load(f) == {NP_PS3: {"1": row["earned_at"]}}

    # Konsole synchronisiert: PSN kennt die Trophäe -> kein zweites Ereignis, Haken weg
    earn(client, NP_PS3, 1)
    assert run(tr.sync()) == []
    row = next(r for r in tr.snapshot()["trophies"] if r["id"] == 1)
    assert row["source"] == "psn"
    assert tr.manual == {}
    assert len(tr.overlay()["events"]) == 1


def test_manual_mark_undo_removes_event():
    tr, client = make()
    run(tr.select({"np_id": NP_PS3, "platform": "PS3", "name": "Retro"}))
    tr.stop()
    tr.mark(0, True)
    tr.mark(0, False)
    assert tr.overlay()["events"] == []
    assert tr.snapshot()["summary"]["earned_count"] == 0


def test_cannot_mark_trophy_psn_already_has():
    tr, client = make()
    earn(client, NP_PS3, 0)
    run(tr.select({"np_id": NP_PS3, "platform": "PS3", "name": "Retro"}))
    tr.stop()
    with pytest.raises(ValueError):
        tr.mark(0, True)


def test_manual_marks_survive_restart():
    tmp = tempfile.mkdtemp()
    tr, _ = make(tmp)
    run(tr.select({"np_id": NP_PS3, "platform": "PS3", "name": "Retro"}))
    tr.stop()
    tr.mark(0, True)
    tr2 = TrophyTracker(tr.cfg, FakePSN(), lambda c: None, os.path.join(tmp, "trophy_manual.json"))
    run(tr2.sync(announce=False))
    assert tr2.snapshot()["summary"]["earned_count"] == 1


# --- Overlay und Chat ----------------------------------------------------------

def test_overlay_shows_only_earned_trophies():
    tr, client = make()
    earn(client, NP_PS5, 1)
    run(tr.select({"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"}))
    tr.stop()
    ov = tr.overlay()
    text = json.dumps(ov, ensure_ascii=False)
    assert "Erste Schritte" in text
    assert "Geheimer Boss" not in text and "Sammler" not in text
    assert ov["title"]["platform"] == "PS5"


def test_overlay_without_game():
    tr, _ = make()
    assert tr.overlay()["title"] is None
    assert tr.chat_summary() is None


def test_test_popup_does_not_spoil_hidden():
    tr, client = make()
    run(tr.select({"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"}))
    tr.stop()
    tr.test_event()
    ev = tr.overlay()["events"][-1]
    assert ev["name"] != "Geheimer Boss"
    assert tr.snapshot()["summary"]["earned_count"] == 0   # zählt nicht


def test_chat_summary():
    tr, client = make()
    earn(client, NP_PS5, 1, at="2026-11-29T20:00:00Z")
    earn(client, NP_PS5, 3, at="2026-11-29T21:00:00Z")
    run(tr.select({"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"}))
    tr.stop()
    msg = tr.chat_summary()
    assert "Testspiel (PS5): 2/4 Trophäen (50 %)" in msg
    assert "Platin noch offen" in msg and "zuletzt: Sammler" in msg


# --- PSN-Client: Anmeldung und Fehler ------------------------------------------

class FakeResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status, self._body, self.headers = status, body or {}, headers or {}

    async def json(self, content_type=None):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeSession:
    def __init__(self, script):
        self.script = script

    def _next(self, method, url, kw):
        self.script["log"].append((method, url, kw))
        return self.script["handler"](method, url, kw)

    def get(self, url, **kw):
        return self._next("GET", url, kw)

    def post(self, url, **kw):
        return self._next("POST", url, kw)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def client_with(handler, conf=None):
    saved = []
    c = psn.PSNClient({"psn": dict(conf or {})}, lambda cfg: saved.append(json.dumps(cfg)))
    script = {"handler": handler, "log": []}
    c.session_factory = lambda: FakeSession(script)
    psn.MIN_GAP = 0
    return c, script, saved


def test_link_exchanges_npsso_and_stores_refresh_token():
    def handler(method, url, kw):
        if url.endswith("/authorize"):
            assert kw["headers"]["Cookie"] == "npsso=" + "a" * 64
            return FakeResp(302, headers={"Location": "com.scee.psxandroid.scecompcall://redirect/?code=v3.ABC&cid=1"})
        if url.endswith("/token"):
            assert kw["data"]["code"] == "v3.ABC"
            return FakeResp(200, {"access_token": "acc", "expires_in": 3600, "refresh_token": "ref",
                                  "refresh_token_expires_in": 5184000})
        if "accounts/me" in url:
            return FakeResp(200, {"accountId": "999"})
        if url.endswith("/profiles"):
            return FakeResp(200, {"onlineId": "Streamer_PSN"})
        raise AssertionError(url)

    c, script, saved = client_with(handler)
    me = run(c.link("a" * 64))
    assert me == {"account_id": "999", "online_id": "Streamer_PSN"}
    assert c.conf["refresh_token"] == "ref" and c.conf["login_account_id"] == "999"
    bearer = [kw["headers"]["Authorization"] for m, u, kw in script["log"] if "accounts/me" in u]
    assert bearer == ["Bearer acc"]


def test_link_rejects_expired_npsso():
    def handler(method, url, kw):
        return FakeResp(302, headers={"Location": "com.scee.psxandroid.scecompcall://redirect/?error=login_required&error_code=4165"})

    c, _, _ = client_with(handler)
    with pytest.raises(psn.PSNAuthError):
        run(c.link("b" * 64))
    with pytest.raises(psn.PSNAuthError):
        run(c.link("kurz"))


def test_get_refreshes_once_on_401_and_maps_403():
    import time as _t
    calls = {"api": 0}

    def handler(method, url, kw):
        if url.endswith("/token"):
            assert kw["data"]["grant_type"] == "refresh_token"
            return FakeResp(200, {"access_token": f"acc{calls['api']}", "expires_in": 3600})
        calls["api"] += 1
        if "private" in url:
            return FakeResp(403, {"error": {"message": "forbidden"}})
        return FakeResp(401) if calls["api"] == 1 else FakeResp(200, {"ok": True})

    c, script, _ = client_with(handler, {"refresh_token": "r", "refresh_expires_at": _t.time() + 1000})
    assert run(c.get("https://m.np.playstation.com/api/x")) == {"ok": True}
    assert sum(1 for m, u, kw in script["log"] if u.endswith("/token")) == 2
    with pytest.raises(psn.PSNPrivateError):
        run(c.get("https://m.np.playstation.com/api/private"))


def test_unlink_forgets_tokens():
    c, _, saved = client_with(lambda *a: FakeResp(), {"npsso": "x", "refresh_token": "y", "login_online_id": "z"})
    c.unlink()
    assert not c.linked and "refresh_token" not in c.conf


# --- Dashboard-Schnittstelle -----------------------------------------------------

def test_api_overlay_and_page():
    from fastapi.testclient import TestClient
    from votebot.web import app as web

    client = TestClient(web.app)
    r = client.get("/api/overlay/trophies")
    assert r.status_code == 200 and r.json()["title"] is None
    page = client.get("/overlay/trophies")
    assert page.status_code == 200 and "/api/overlay/trophies" in page.text
    assert client.get("/api/tracker").json()["linked"] is False
    r = client.post("/api/tracker/settings", json={"track_online_id": "x y"})
    assert r.status_code == 400
    r = client.post("/api/tracker/settings", json={"poll_seconds": 5, "overlay": {"layout": "bar", "scale": 999}})
    assert r.status_code == 200
    snap = client.get("/api/tracker").json()
    assert snap["poll_seconds"] == 15 and snap["overlay"]["layout"] == "bar" and snap["overlay"]["scale"] == 200
    assert "npsso" not in json.dumps(web.cfg_mod.public_state(web.state.cfg)["psn"])


@pytest.mark.parametrize("pasted", [
    "T" * 64,
    '{"npsso":"' + "T" * 64 + '"}',
    '  {"npsso": "' + "T" * 64 + '"}\n',
    '"' + "T" * 64 + '"',
    'npsso: ' + "T" * 64,
])
def test_extract_npsso_from_pasted_page(pasted):
    assert psn.extract_npsso(pasted) == "T" * 64


def test_link_explains_error_page():
    c, _, _ = client_with(lambda *a: FakeResp())
    with pytest.raises(psn.PSNAuthError, match="noch nicht angemeldet"):
        run(c.link('{"error":"invalid_grant","error_description":"Invalid login"}'))


def test_token_request_authenticates_app():
    seen = []

    def handler(method, url, kw):
        seen.append(kw["headers"]["Authorization"])
        return FakeResp(200, {"access_token": "acc", "expires_in": 3600})

    c, _, _ = client_with(handler, {"refresh_token": "r", "refresh_expires_at": 9e12})
    run(c._token())
    import base64
    kind, value = seen[0].split(" ", 1)
    assert kind == "Basic"
    assert base64.b64decode(value).decode() == f"{psn.CLIENT_ID}:{psn.APP_TAG}"


# --- Schutz vor zu vielen PSN-Anfragen -----------------------------------------

def _ready(c):
    import time as _t
    c._access, c._access_exp = "acc", _t.time() + 3600
    return c


def test_budget_stops_before_sony_is_asked(monkeypatch):
    monkeypatch.setattr(psn, "BUDGET_MAX", 3)
    c, script, _ = client_with(lambda *a: FakeResp(200, {"ok": True}))
    _ready(c)
    for _ in range(3):
        assert run(c.get("https://m.np.playstation.com/api/x")) == {"ok": True}
    with pytest.raises(psn.PSNRateLimit) as e:
        run(c.get("https://m.np.playstation.com/api/x"))
    assert len(script["log"]) == 3                    # vierte Anfrage ging nie raus
    assert 0 < e.value.retry_after <= psn.BUDGET_WINDOW
    assert c.budget()["used"] == 3 and c.budget()["max"] == 3


def test_budget_frees_up_after_window(monkeypatch):
    monkeypatch.setattr(psn, "BUDGET_MAX", 1)
    c, script, _ = client_with(lambda *a: FakeResp(200, {"ok": True}))
    _ready(c)
    run(c.get("https://m.np.playstation.com/api/x"))
    c._sent[0] -= psn.BUDGET_WINDOW                  # Anfrage liegt 15 Minuten zurück
    assert run(c.get("https://m.np.playstation.com/api/x")) == {"ok": True}


def test_429_pauses_all_requests_and_respects_retry_after():
    calls = {"n": 0}

    def handler(method, url, kw):
        calls["n"] += 1
        return FakeResp(429, headers={"Retry-After": "600"})

    c, script, _ = client_with(handler)
    _ready(c)
    with pytest.raises(psn.PSNRateLimit) as e:
        run(c.get("https://m.np.playstation.com/api/x"))
    assert e.value.retry_after == 600
    with pytest.raises(psn.PSNRateLimit):
        run(c.get("https://m.np.playstation.com/api/andere"))
    assert calls["n"] == 1                            # während der Pause kein Kontakt zu Sony
    assert 590 < c.budget()["paused_for"] <= 600


def test_429_lowers_the_limit_for_a_day(monkeypatch):
    c, _, _ = client_with(lambda *a: FakeResp(429))
    _ready(c)
    assert c.limit == psn.BUDGET_MAX
    with pytest.raises(psn.PSNRateLimit):
        run(c.get("https://m.np.playstation.com/api/x"))
    assert c.limit == psn.BUDGET_SAFE
    c.conf["limit_low_until"] -= psn.SAFE_FOR           # einen Tag später
    assert c.limit == psn.BUDGET_MAX


def test_429_backoff_grows_and_resets_after_success():
    answers = []

    def handler(method, url, kw):
        return answers.pop(0)

    c, _, _ = client_with(handler)
    _ready(c)
    waits = []
    for _ in range(4):
        answers.append(FakeResp(429))
        with pytest.raises(psn.PSNRateLimit) as e:
            run(c.get("https://m.np.playstation.com/api/x"))
        waits.append(e.value.retry_after)
        c._blocked_until = 0                          # Pause „abgelaufen“
    assert waits == [120, 300, 900, 900]
    answers.append(FakeResp(200, {"ok": True}))
    run(c.get("https://m.np.playstation.com/api/x"))
    answers.append(FakeResp(429))
    with pytest.raises(psn.PSNRateLimit) as e:
        run(c.get("https://m.np.playstation.com/api/x"))
    assert e.value.retry_after == 120


def test_rate_limit_is_kept_for_dashboard():
    tr, client = make()
    run(tr.select({"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"}))
    tr.stop()
    client.fail = psn.PSNRateLimit("Sicherheitsgrenze erreicht", 300)
    with pytest.raises(psn.PSNRateLimit):
        run(tr.sync())
    snap = tr.snapshot()
    assert "Sicherheitsgrenze" in snap["error"]
    assert set(snap["budget"]) == {"used", "max", "window", "paused_for"}


def test_buttons_have_cooldown():
    tr, _ = make()
    tr.cooldown("sync")
    with pytest.raises(ValueError, match="kurz warten"):
        tr.cooldown("sync")
    tr.cooldown("now-playing")                        # anderer Knopf zählt getrennt
    tr._clicks["sync"] -= 11
    tr.cooldown("sync")


# --- Offline-Pause ---------------------------------------------------------------

def test_offline_pause_rules():
    tr, _ = make()
    assert not tr.paused_offline()                       # Stream-Status unbekannt -> weiter abfragen
    tr.stream_live = lambda: False
    tr.stream_offline_for = lambda: 5 * 60
    assert not tr.paused_offline()                       # gerade erst offline -> noch 10 Min. weiter
    tr.stream_offline_for = lambda: 11 * 60
    assert tr.paused_offline()
    tr.conf["only_live"] = False
    assert not tr.paused_offline()                       # Schalter aus
    tr.conf["only_live"] = True
    tr.stream_live = lambda: True
    assert not tr.paused_offline()


def test_offline_pause_sends_no_requests(monkeypatch):
    import asyncio
    from votebot import tracker as tmod
    monkeypatch.setattr(tmod, "OFFLINE_RECHECK", 0.02)
    tr, client = make()

    async def go():
        await tr.select({"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"})
        tr.stop()
        tr.stream_live = lambda: False
        tr.stream_offline_for = lambda: 3600
        tr.conf["poll_seconds"] = 15
        n = len(client.calls)
        tr.set_active(True)
        await asyncio.sleep(0.1)
        assert len(client.calls) == n                    # offline: keine einzige Anfrage
        assert tr.snapshot()["paused_offline"]
        tr.stream_live = lambda: True                    # live -> sofort weiter
        tr.presence_soon()
        await asyncio.sleep(0.1)
        assert len(client.calls) > n
        tr.stop()
    run(go())


# --- Profil-Overlay -----------------------------------------------------------------

def test_profile_refresh_and_seq():
    tr, client = make()
    p = run(tr.refresh_profile())
    assert p["online_id"] == "Streamer" and p["avatar"].endswith("/l.png")
    assert p["level"] == 120 and p["total"] == 83 and tr.profile_seq == 1
    assert p["completion"] == 67.5                  # (100 + 35) / 2
    n = len(client.calls)
    run(tr.refresh_profile())                       # gleicher Stand: seq bleibt
    assert tr.profile_seq == 1
    assert len(client.calls) == n + 2               # Stand + Spieleliste; Name/Bild nur beim ersten Mal
    client.prog_b = 36
    run(tr.refresh_profile())                       # nur Completion geändert: Overlay zeichnet neu
    assert tr.profile_seq == 2 and tr.profile["completion"] == 68.0
    tr.conf["profile_overlay"]["completion"] = False
    n = len(client.calls)
    run(tr.refresh_profile())
    assert len(client.calls) == n + 1               # ohne Completion keine Spieleliste
    client.gold = 11
    run(tr.refresh_profile())
    assert tr.profile_seq == 3 and tr.profile["earned"]["gold"] == 11


def test_profile_stale_rules():
    tr, client = make()
    assert tr._profile_stale()                      # noch nichts da
    run(tr.refresh_profile())
    assert not tr._profile_stale()                  # gerade geholt
    tr._profile_at -= 400
    assert tr._profile_stale()
    tr.stream_live = lambda: False
    tr.stream_offline_for = lambda: 3600
    assert not tr._profile_stale()                  # offline: letzten Stand stehen lassen


def test_profile_overlay_fetches_in_background_and_keeps_old_on_error():
    import asyncio
    tr, client = make()

    async def go():
        first = tr.profile_overlay()
        assert first["profile"] is None
        await asyncio.sleep(0.05)
        assert tr.profile_overlay()["profile"]["level"] == 120
        client.fail = psn.PSNError("weg")
        tr._profile_at -= 400
        tr.profile_overlay()
        await asyncio.sleep(0.05)
        d = tr.profile_overlay()
        assert d["profile"]["level"] == 120 and d["error"]
    run(go())


def test_new_trophy_refreshes_profile_and_test_bumps():
    import asyncio
    tr, client = make()

    async def go():
        await tr.select({"np_id": NP_PS5, "platform": "PS5", "name": "Testspiel"})
        tr.stop()
        await tr.refresh_profile()
        seq = tr.profile_seq
        earn(client, NP_PS5, 2)
        client.gold = 11
        await tr.sync()
        await asyncio.sleep(0.05)
        assert tr.profile_seq == seq + 1 and tr.profile["earned"]["gold"] == 11
        tr.test_profile()
        assert tr.profile["earned"]["gold"] == 12 and tr.profile_seq == seq + 2
    run(go())


def test_restart_while_offline_pauses_at_once(monkeypatch):
    """Tally neu gestartet, Stream ist schon aus: keine 10 Minuten Nachlauf abwarten."""
    from votebot.web import app as appmod
    sw, tr = appmod.state.streamwatch, appmod.state.tracker
    monkeypatch.setattr(sw, "live", None)
    monkeypatch.setattr(sw, "live_started", 0.0)
    assert tr.stream_offline_for() is None              # Status noch unbekannt
    monkeypatch.setattr(sw, "live", False)
    monkeypatch.setattr(sw, "since", __import__("time").time())
    assert tr.stream_offline_for() == float("inf")      # seit dem Start nie live gesehen
    monkeypatch.setattr(sw, "live_started", sw.since - 3600)
    assert tr.stream_offline_for() < 5                  # Stream gerade erst zu Ende -> Nachlauf
