"""Windows-Starter ohne Konsole (wie pythonw.exe): Log-Datei, Hintergrund-
Kennung, Beenden über das Dashboard. Läuft als eigener Prozess auf Port 17999."""
import json
import os
import subprocess
import sys
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = textwrap.dedent('''
    import json, os, runpy, sys, threading, time, urllib.request
    sys.path.insert(0, ROOT)
    import votebot.config as c
    c.WEB_PORT = 17999
    out = {}
    def quit_later():
        url = "http://localhost:17999"
        for _ in range(100):
            try:
                out["state"] = json.load(urllib.request.urlopen(url + "/api/state", timeout=1)); break
            except Exception:
                time.sleep(0.2)
        req = urllib.request.Request(url + "/api/app/quit", method="POST")
        out["quit"] = json.loads(urllib.request.urlopen(req, timeout=3).read())
    threading.Thread(target=quit_later, daemon=True).start()
    real = sys.__stdout__
    sys.stdout = None; sys.stderr = None
    runpy.run_path(os.path.join(ROOT, "packaging", "windows", "tally_win.py"), run_name="__main__")
    print(json.dumps({"background": out["state"]["background"], "quit": out["quit"]}), file=real)
''')


def test_background_start_and_quit(tmp_path):
    env = dict(os.environ, TALLY_DATA_DIR=str(tmp_path), VOTEBOT_NO_BROWSER="1")
    p = subprocess.run([sys.executable, "-c", f"ROOT={ROOT!r}\n" + SCRIPT], env=env,
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout.strip().splitlines()[-1])
    assert res == {"background": True, "quit": {"ok": True}}
    log = (tmp_path / "tally.log").read_text(encoding="utf-8")
    assert "Läuft im Hintergrund" in log and "Tally wird beendet" in log
