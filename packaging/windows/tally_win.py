"""Starter der installierten Windows-Version von Tally.

Legt alle veränderlichen Dateien (Einstellungen, Zugangsdaten, Vote-Listen) in
%APPDATA%\\Tally ab, damit sie Updates und eine Neuinstallation überleben, und
startet dann denselben Einstiegspunkt wie run.py.

Gestartet über pythonw.exe (Verknüpfungen des Setups) läuft Tally ohne
Konsolenfenster im Hintergrund:
- Ausgaben gehen in %APPDATA%\\Tally\\tally.log (das Live-Log steht ohnehin
  im Dashboard),
- ein Symbol im Infobereich der Taskleiste bietet "Dashboard öffnen" und
  "Tally beenden",
- Fehler beim Start erscheinen als Windows-Meldung.
Mit python.exe gestartet verhält sich Tally wie bisher (Konsole mit Log).
"""
import os
import sys
import threading
import traceback
import webbrowser

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

# Programmordner (enthält python\, app\, uninstall.exe): für das Ein-Klick-Update.
INSTALL_DIR = os.path.dirname(APP_DIR)
os.environ["TALLY_INSTALL_DIR"] = INSTALL_DIR

os.environ.setdefault(
    "TALLY_DATA_DIR",
    os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Tally"),
)
DATA_DIR = os.environ["TALLY_DATA_DIR"]
LOG_FILE = os.path.join(DATA_DIR, "tally.log")
LOG_MAX_BYTES = 2 * 1024 * 1024

if "--no-browser" in sys.argv:
    os.environ["VOTEBOT_NO_BROWSER"] = "1"

# Ohne Konsole (pythonw.exe) gibt es kein stdout/stderr.
BACKGROUND = sys.stdout is None or os.path.basename(sys.executable).lower() == "pythonw.exe"


def _redirect_output() -> None:
    """Ausgaben in die Log-Datei schreiben. Ist sie zu groß geworden, wird sie
    beim Start nach tally.log.old verschoben (es bleiben höchstens zwei)."""
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        if os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
            os.replace(LOG_FILE, LOG_FILE + ".old")
    except OSError:
        pass
    stream = open(LOG_FILE, "a", encoding="utf-8", buffering=1, errors="replace")
    sys.stdout = sys.stderr = stream


def _message_box(text: str, title: str = "Tally") -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)  # MB_ICONERROR
    except Exception:  # noqa: BLE001
        pass


def _start_tray(url: str):
    """Symbol im Infobereich. Gibt das Icon zurück oder None, wenn es nicht
    geht (dann bleibt "Tally beenden" im Dashboard)."""
    try:
        import pystray
        from PIL import Image
    except Exception as e:  # noqa: BLE001
        print(f"Symbol im Infobereich nicht verfügbar: {e}")
        return None

    from votebot import lifecycle

    try:
        image = Image.open(os.path.join(INSTALL_DIR, "tally.ico"))
    except Exception:  # noqa: BLE001
        image = Image.new("RGBA", (64, 64), (122, 92, 255, 255))

    def open_dashboard(icon, item=None) -> None:
        webbrowser.open(url)

    def quit_tally(icon, item=None) -> None:
        icon.visible = False
        if not lifecycle.request_shutdown():
            os._exit(0)

    icon = pystray.Icon(
        "Tally", image, "Tally – läuft im Hintergrund",
        menu=pystray.Menu(
            pystray.MenuItem("Dashboard öffnen", open_dashboard, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Tally beenden", quit_tally),
        ),
    )
    try:
        icon.run_detached()
    except Exception as e:  # noqa: BLE001
        print(f"Symbol im Infobereich konnte nicht angezeigt werden: {e}")
        return None
    lifecycle.exit_hooks.append(icon.stop)
    return icon


def main() -> None:
    if BACKGROUND:
        _redirect_output()
        os.environ["TALLY_BACKGROUND"] = "1"
    elif os.name == "nt":
        os.system("title Tally")

    import run
    from votebot import config as cfg_mod

    url = f"http://{cfg_mod.WEB_HOST}:{cfg_mod.WEB_PORT}"
    icon = None
    run.wait_for_restart()     # nach „Wiederherstellen“: alten Prozess ausklingen lassen
    # Läuft Tally schon, öffnet run.main() nur das Dashboard; kein zweites Symbol.
    if BACKGROUND and not run._already_running():
        icon = _start_tray(url)
    try:
        run.main()
    finally:
        if icon is not None:
            try:
                icon.stop()
            except Exception:  # noqa: BLE001
                pass


try:
    main()
except KeyboardInterrupt:
    pass
except Exception:
    traceback.print_exc()
    if BACKGROUND:
        _message_box("Tally konnte nicht gestartet werden.\n\n"
                     f"Details stehen in:\n{LOG_FILE}")
    else:
        print()
        input("Tally konnte nicht gestartet werden. Enter zum Schliessen ...")
