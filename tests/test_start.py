"""Bot-Start: kein Doppelstart, kurze Google-Störungen werden wiederholt."""
import asyncio

import gspread
from votebot.sheets import GoogleError
import pytest
from conftest import run

import votebot.sheets as sheets_mod
from votebot.bot import VoteBot


def api_error(code):
    class Resp:
        status_code = code
        text = ""
        def json(self):
            return {"error": {"code": code, "message": "Internal error encountered.", "status": "INTERNAL"}}
    return gspread.exceptions.APIError(Resp())


@pytest.fixture(autouse=True)
def sheet_configured(monkeypatch):
    """Diese Tests prüfen das Verbinden mit einem eingerichteten Sheet."""
    monkeypatch.setattr(VoteBot, "vote_list_missing", lambda self: False)


def test_second_start_while_connecting_is_ignored(monkeypatch):
    """Klick auf Starten, während der erste Start noch auf Google wartet."""
    bot = VoteBot({"broadcaster": {"login": "x"}})
    calls = 0
    release = None

    async def slow_connect(cfg):
        nonlocal calls
        calls += 1
        await release.wait()

    monkeypatch.setattr(bot.sheets, "connect", slow_connect)
    started = []

    async def fake_task():
        started.append(1)
        await asyncio.sleep(3600)

    for name in ("_listener", "_eventsub", "_processor"):
        monkeypatch.setattr(bot, name, fake_task)

    async def scenario():
        nonlocal release
        release = asyncio.Event()
        first = asyncio.create_task(bot.start())
        await asyncio.sleep(0)
        assert bot.starting and bot.status()["starting"]
        await bot.start()  # zweiter Klick: kehrt sofort zurück
        release.set()
        await first
        await asyncio.sleep(0)
        assert bot.running and not bot.starting
        await bot.stop()

    run(scenario())
    assert calls == 1
    assert len(started) == 3  # genau ein Satz Schleifen


def test_failed_start_clears_starting(monkeypatch):
    bot = VoteBot({"broadcaster": {"login": "x"}})

    async def boom(cfg):
        raise api_error(500)

    monkeypatch.setattr(bot.sheets, "connect", boom)
    with pytest.raises(gspread.exceptions.APIError):
        run(bot.start())
    assert not bot.starting and not bot.running


def _patch_connect(monkeypatch, sheets, errors):
    """Lässt den Verbindungsaufbau erst mit ``errors`` scheitern, dann klappen."""
    attempts = []

    class Client:
        class http_client:
            @staticmethod
            def set_timeout(t):
                pass
        def open_by_key(self, sid):
            attempts.append(sid)
            if len(attempts) <= len(errors):
                raise errors[len(attempts) - 1]
            class SS:
                def get_worksheet(self, i):
                    return "ws"
            return SS()

    monkeypatch.setattr(sheets, "_client", lambda cfg: Client())
    monkeypatch.setattr(sheets_mod, "CONNECT_RETRY_PAUSES", (0, 0))
    async def noop(*a, **k):
        return None
    for name in ("ensure_header", "update_games_cache", "list_played"):
        monkeypatch.setattr(sheets, name, noop)
    return attempts


CFG = {"sheets": {"spreadsheet_id": "abc"}}


def test_connect_retries_google_500(monkeypatch):
    s = VoteBot({}).sheets
    attempts = _patch_connect(monkeypatch, s, [api_error(500), api_error(503)])
    run(s.connect(CFG))
    assert len(attempts) == 3 and s.worksheet == "ws"


def test_connect_gives_up_after_retries(monkeypatch):
    s = VoteBot({}).sheets
    attempts = _patch_connect(monkeypatch, s, [api_error(500)] * 3)
    with pytest.raises(GoogleError, match="nicht erreichbar") as ei:
        run(s.connect(CFG))
    assert isinstance(ei.value.original, gspread.exceptions.APIError)
    assert len(attempts) == 3


def test_connect_does_not_retry_permission_error(monkeypatch):
    s = VoteBot({}).sheets
    attempts = _patch_connect(monkeypatch, s, [api_error(403)])
    with pytest.raises(GoogleError, match="keinen Zugriff"):
        run(s.connect(CFG))
    assert len(attempts) == 1
