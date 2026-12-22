#!/usr/bin/env python3
"""Votebot-Starter: konfiguriert Logging, startet den Webserver und öffnet den
Browser auf dem Dashboard. Für Endnutzer der einzige Einstiegspunkt."""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser

import uvicorn

from votebot import config as cfg_mod
from votebot import lifecycle, logging_setup


def _open_browser(url: str) -> None:
    time.sleep(1.5)
    try:
        webbrowser.open(url)
    except Exception:
        pass


def _already_running() -> bool:
    """True, wenn auf dem Dashboard-Port schon etwas lauscht (Tally läuft bereits)."""
    try:
        with socket.create_connection((cfg_mod.WEB_HOST, cfg_mod.WEB_PORT), timeout=1):
            return True
    except OSError:
        return False


def wait_for_restart() -> None:
    """Nach einem Neustart aus Tally heraus: warten, bis der alte Prozess den Port frei gibt."""
    if os.environ.pop("TALLY_RESTART_WAIT", None) != "1":
        return
    for _ in range(60):
        if not _already_running():
            return
        time.sleep(0.5)


def main() -> None:
    logging_setup.configure()
    wait_for_restart()
    url = f"http://{cfg_mod.WEB_HOST}:{cfg_mod.WEB_PORT}"

    # Zweiter Start (z. B. Doppelklick auf die Verknüpfung): nur das Dashboard öffnen.
    if _already_running():
        print(f"Tally läuft bereits - öffne {url}")
        if not os.environ.get("VOTEBOT_NO_BROWSER"):
            webbrowser.open(url)
        return

    # Bereitgelegte Wiederherstellung einspielen, bevor irgendetwas Daten lädt.
    from votebot import databackup
    restored = databackup.apply_pending()
    if restored:
        print("  Datensicherung wiederhergestellt." if restored.get("ok")
              else f"  Wiederherstellung fehlgeschlagen: {restored.get('error')}")

    print("=" * 60)
    print("  Tally - Twitch Vote Tracker")
    print(f"  Dashboard: {url}")
    if os.environ.get("TALLY_BACKGROUND") == "1" and sys.platform == "darwin":
        print("  (Läuft im Hintergrund. Beenden über den Knopf oben rechts im Dashboard.)")
    elif os.environ.get("TALLY_BACKGROUND") == "1":
        print("  (Läuft im Hintergrund. Beenden über das Tally-Symbol neben der Uhr.)")
    else:
        print("  (Zum Beenden hier Strg+C drücken.)")
    print("=" * 60)

    # Im Hintergrunddienst (systemd) keinen Browser öffnen.
    if not os.environ.get("VOTEBOT_NO_BROWSER"):
        threading.Thread(target=_open_browser, args=(url,), daemon=True).start()

    server = uvicorn.Server(uvicorn.Config(
        "votebot.web.app:app",
        host=cfg_mod.WEB_HOST,
        port=cfg_mod.WEB_PORT,
        log_level="warning",
    ))

    def stop() -> None:
        server.should_exit = True

    # Beenden von außen (Symbol im Infobereich, Knopf im Dashboard).
    lifecycle.shutdown_hook = stop
    server.run()


if __name__ == "__main__":
    main()
