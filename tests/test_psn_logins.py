"""PSN-Anmeldungen erneuern: richtiges Konto übernehmen, falsches ablehnen, Übersicht."""
import time

import pytest
from conftest import run

from votebot import config as cfg_mod
from votebot import psn
from votebot.web import app as appmod

ACCOUNTS = {"tok-main": ("111", "ElLYXAN"), "tok-main-new": ("111", "ElLYXAN"), "tok-other": ("222", "Nebenkonto")}


@pytest.fixture
def fake_link(monkeypatch):
    async def link(self, npsso):
        acc, online = ACCOUNTS[npsso]
        self.conf.update({"npsso": npsso, "refresh_token": "r-" + npsso,
                          "refresh_expires_at": time.time() + 60 * 86400,
                          "login_account_id": acc, "login_online_id": online})
        self._access, self._access_exp = "a-" + npsso, time.time() + 3600
        return {"account_id": acc, "online_id": online}
    monkeypatch.setattr(psn.PSNClient, "link", link)


def client(days_left=3):
    saved = []
    c = psn.PSNClient({"psn": {"npsso": "tok-main", "refresh_token": "r-old", "login_account_id": "111",
                               "login_online_id": "ElLYXAN",
                               "refresh_expires_at": time.time() + days_left * 86400}}, saved.append)
    return c, saved


def test_renew_with_same_account_replaces_tokens(fake_link):
    c, saved = client()
    me = run(c.renew("tok-main-new"))
    assert me["online_id"] == "ElLYXAN"
    assert c.conf["refresh_token"] == "r-tok-main-new" and c.conf["npsso"] == "tok-main-new"
    assert c.token_status()["days_left"] >= 59 and c.conf["renewed_at"] and saved


def test_renew_with_wrong_account_changes_nothing(fake_link):
    c, saved = client()
    before = dict(c.conf)
    with pytest.raises(psn.PSNWrongAccount) as e:
        run(c.renew("tok-other"))
    assert "Nebenkonto" in str(e.value) and "ElLYXAN" in str(e.value)
    assert c.conf == before and not saved


def test_logins_overview_and_renew_endpoint(fake_link, monkeypatch):
    monkeypatch.setattr(cfg_mod, "save_config", lambda c: None)
    st = appmod.state
    monkeypatch.setitem(st.cfg, "psn", {"npsso": "tok-main", "refresh_token": "r", "login_account_id": "111",
                                        "login_online_id": "ElLYXAN", "refresh_expires_at": time.time() + 3 * 86400})
    monkeypatch.setitem(st.cfg, "psn_helper", {})
    for c in st.psn_extras:
        monkeypatch.setitem(st.cfg, c.key, {})
    monkeypatch.setattr(st.tracker, "start", lambda: None)
    rows = appmod._psn_logins()
    assert [r["role"] for r in rows] == ["Trophy-Tracker"] and not rows[0]["due"]   # Tally erneuert selbst
    monkeypatch.setattr(st.psn, "renew_error", "Sony hat abgelehnt")
    assert appmod._psn_logins()[0]["due"]                                          # erst dann Handarbeit
    assert [m["role"] for m in run(appmod.psn_logins())["missing"]] == ["Community"]
    bad = run(appmod.psn_login_renew("psn", {"npsso": "tok-other"}))
    assert bad.status_code == 400
    ok = run(appmod.psn_login_renew("psn", {"npsso": "tok-main-new"}))
    assert ok["ok"] and not ok["logins"][0]["due"]
    assert run(appmod.psn_login_renew("psn_archive1", {"npsso": "x"})).status_code == 404


def test_short_lifetimes_renew_staggered_and_not_daily():
    """Sony gibt ~10 Tage: Tally meldet sich je Konto versetzt nach gut der Hälfte neu an."""
    day = 86400
    th = []
    for stagger in range(6):
        c = psn.PSNClient({"psn": {"refresh_lifetime": 10 * day}}, lambda c: None, stagger=stagger)
        th.append(c.renew_threshold() / day)
    assert th == sorted(th) and 3 <= th[0] and th[-1] <= 6                 # versetzt, nie täglich
    long = psn.PSNClient({"psn": {"refresh_lifetime": 60 * day}}, lambda c: None)
    assert long.renew_threshold() == psn.RENEW_BEFORE                     # lange Laufzeit: wie bisher


def test_npsso_reuse_is_counted_and_reset_by_fresh_token(fake_link, monkeypatch):
    c, _ = client(days_left=1)
    c.conf["npsso_uses"] = 0

    async def login(self, npsso):
        self.conf["refresh_expires_at"] = time.time() + 10 * 86400
    monkeypatch.setattr(psn.PSNClient, "_login_npsso", login)
    assert run(c.keep_alive()) == "renewed" and c.conf["npsso_uses"] == 1
    c.conf["refresh_expires_at"] = time.time() - 1          # abgelaufen: Rückfall beim nächsten Abruf
    c._access = ""
    c.conf.pop("refresh_token")
    run(c._token())
    assert c.conf["npsso_uses"] == 2 and "2× wiederverwendet" in c._npsso_info()
    run(c.renew("tok-main-new"))                            # frischer Token: Zähler von vorn
    assert c.conf["npsso_uses"] == 0
