"""Update-Prüfung und Ein-Klick-Update, gegen einen lokalen Testserver
(kein Zugriff auf GitHub)."""
import functools
import hashlib
import http.server
import json
import os
import threading

import pytest
from conftest import run

from votebot import updates as U


@pytest.fixture
def server(tmp_path):
    """Liefert eine Release-Antwort wie GitHub und ein Fake-Setup aus."""
    payload = os.urandom(200_000)
    (tmp_path / "Tally-Setup-9.9.9.exe").write_bytes(payload)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    handler.log_message = lambda *a: None
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    release = {"tag_name": "v9.9.9", "name": "Tally 9.9.9", "html_url": base + "/rel", "body": "## Neu\n- Dinge",
               "assets": [{"name": "Tally-Setup-9.9.9.exe", "size": len(payload),
                           "browser_download_url": f"https://github.com/{U.REPO}/releases/download/v9.9.9/Tally-Setup-9.9.9.exe",
                           "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}]}
    (tmp_path / "latest.json").write_text(json.dumps(release))
    yield {"base": base, "payload": payload, "release": release}
    httpd.shutdown()


def test_version_parsing():
    assert U.parse_version("v4.1.0") == (4, 1, 0) and U.parse_version("Tally4.0.1") == (4, 0, 1)
    assert U.is_newer("4.10.0", "4.9.3") and not U.is_newer("4.1.0", "4.1.0") and not U.is_newer("", "4.1.0")


def test_check_finds_newer_release(server, monkeypatch):
    monkeypatch.setattr(U, "LATEST_URL", server["base"] + "/latest.json")
    st = run(U.UpdateChecker(current="4.3.0").check())
    assert st["available"] and st["latest"] == "9.9.9" and "Dinge" in st["notes"]
    assert not run(U.UpdateChecker(current="9.9.9").check())["available"]


def test_check_offline_does_not_crash(monkeypatch):
    monkeypatch.setattr(U, "LATEST_URL", "http://127.0.0.1:9/x")
    st = run(U.UpdateChecker(current="4.3.0").check())
    assert st["error"] and not st["available"]


def test_setup_asset_filter():
    good = {"name": "Tally-Setup-4.1.0.exe", "size": 5, "digest": "sha256:ABC",
            "browser_download_url": f"https://github.com/{U.REPO}/releases/download/v4.1.0/Tally-Setup-4.1.0.exe"}
    assert U.UpdateChecker._setup_asset([good])["sha256"] == "abc"
    assert U.UpdateChecker._setup_asset([dict(good, name="evil.exe")]) == {}
    assert U.UpdateChecker._setup_asset([dict(good, browser_download_url="https://evil.example/Tally-Setup-1.exe")]) == {}


def _checker(server, sha):
    c = U.UpdateChecker(current="4.3.0")
    c.latest = {"version": "9.9.9", "url": "x", "notes": "", "published": "",
                "asset": {"name": "Tally-Setup-9.9.9.exe", "url": server["base"] + "/Tally-Setup-9.9.9.exe",
                          "size": len(server["payload"]), "sha256": sha}}
    return c


def test_one_click_update(server, tmp_path, monkeypatch):
    popen, launched = [], []
    monkeypatch.setattr(U.subprocess, "Popen", lambda args, **k: popen.append(args))
    monkeypatch.setattr(U.tempfile, "gettempdir", lambda: str(tmp_path))

    async def on_launched():
        launched.append(1)

    monkeypatch.setattr(U, "install_dir", lambda: None)
    c = _checker(server, hashlib.sha256(server["payload"]).hexdigest())
    assert not c.state()["can_install"]
    run(c.download_and_launch(on_launched))
    assert c.install["phase"] == "error" and not popen, "nur in der Windows-Installation"

    monkeypatch.setattr(U, "install_dir", lambda: str(tmp_path))
    run(c.download_and_launch(on_launched))
    path = str(tmp_path / "Tally-Update" / "Tally-Setup-9.9.9.exe")
    assert popen == [[path, "/S", "/UPDATE"]] and launched

    popen.clear()
    bad = _checker(server, "0" * 64)
    run(bad.download_and_launch(on_launched))
    assert bad.install["phase"] == "error" and "Prüfsumme" in bad.install["error"]
    assert not popen and not os.path.exists(path), "falsche Prüfsumme: verworfen"
