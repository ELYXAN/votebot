"""Starter der Mac-Version von Tally (Tally.app).

Legt alle veränderlichen Dateien (Einstellungen, PSN-Anmeldung, Archiv) in
~/Library/Application Support/Tally ab, damit sie ein Update (neue Tally.app)
überleben, und startet dann denselben Einstiegspunkt wie run.py.

Aus der App gestartet läuft Tally ohne Terminalfenster im Hintergrund:
- Ausgaben gehen in ~/Library/Application Support/Tally/tally.log,
- beendet wird Tally im Dashboard (Knopf oben rechts),
- ein zweiter Doppelklick auf Tally öffnet nur das Dashboard.
Im Terminal gestartet (python3 tally_mac.py) bleibt das Log im Terminal.
"""
import os
import subprocess
import sys
import traceback

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

os.environ.setdefault(
    "TALLY_DATA_DIR",
    os.path.join(os.path.expanduser("~"), "Library", "Application Support", "Tally"),
)
DATA_DIR = os.environ["TALLY_DATA_DIR"]
LOG_FILE = os.path.join(DATA_DIR, "tally.log")
LOG_MAX_BYTES = 2 * 1024 * 1024

if "--no-browser" in sys.argv:
    os.environ["VOTEBOT_NO_BROWSER"] = "1"

# Aus der App (Finder) gestartet gibt es kein Terminal.
BACKGROUND = not (sys.stdout and sys.stdout.isatty())


def _use_bundled_certificates() -> None:
    """Das mitgelieferte Python kennt die Stammzertifikate von macOS nicht: certifi nehmen
    (vor dem ersten Import von aiohttp, das seinen TLS-Kontext beim Import anlegt)."""
    if os.environ.get("SSL_CERT_FILE"):
        return
    try:
        import certifi
    except ImportError:
        return
    os.environ["SSL_CERT_FILE"] = certifi.where()


def _redirect_output() -> None:
    """Ausgaben in die Log-Datei. Ist sie zu groß, wird sie beim Start nach
    tally.log.old verschoben (es bleiben höchstens zwei)."""
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        if os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
            os.replace(LOG_FILE, LOG_FILE + ".old")
    except OSError:
        pass
    stream = open(LOG_FILE, "a", encoding="utf-8", buffering=1, errors="replace")
    sys.stdout = sys.stderr = stream


def _message(text: str) -> None:
    """Fehlermeldung als macOS-Dialog (osascript gibt es auf jedem Mac)."""
    script = f'display dialog {_applescript_text(text)} with title "Tally" buttons {{"OK"}} with icon stop'
    try:
        subprocess.run(["osascript", "-e", script], timeout=120, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001
        pass


def _applescript_text(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def main() -> None:
    _use_bundled_certificates()
    if BACKGROUND:
        _redirect_output()
        os.environ["TALLY_BACKGROUND"] = "1"
    os.makedirs(DATA_DIR, exist_ok=True)
    os.chdir(DATA_DIR)
    import run
    run.main()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
        if BACKGROUND:
            _message("Tally konnte nicht gestartet werden.\n\n"
                     f"Details stehen in:\n{LOG_FILE}")
