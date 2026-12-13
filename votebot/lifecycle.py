"""Sauberes Beenden von Tally von außen (Symbol im Infobereich, Dashboard).

``run.py`` trägt hier ein, wie der Webserver gestoppt wird; der Windows-
Starter trägt ein, was vor dem Prozessende noch aufzuräumen ist (z. B. das
Symbol im Infobereich entfernen).
"""
from __future__ import annotations

import os
import subprocess
import sys
from typing import Callable

# Stoppt den Webserver geordnet (Lifespan-Ende -> Bot wird gestoppt).
shutdown_hook: Callable[[], None] | None = None
# Läuft unmittelbar vor einem harten Prozessende (z. B. beim Update).
exit_hooks: list[Callable[[], None]] = []


def request_shutdown() -> bool:
    """Bittet den Webserver, sich zu beenden. False, wenn das nicht geht."""
    if shutdown_hook is None:
        return False
    shutdown_hook()
    return True


def under_systemd() -> bool:
    """True, wenn Tally selbst als systemd-Dienst läuft. ``INVOCATION_ID`` allein
    reicht nicht: Die Variable erben auch Programme aus einem Terminal unter
    systemd. Beim Dienst liegt der Prozess in einer eigenen ``….service``-cgroup
    (aus einem Terminal dagegen in einer ``….scope``)."""
    if not os.environ.get("INVOCATION_ID"):
        return False
    try:
        with open("/proc/self/cgroup", "r", encoding="utf-8") as f:
            paths = [line.strip().split(":", 2)[-1] for line in f if line.strip()]
    except OSError:
        return False
    return any(p.rsplit("/", 1)[-1].endswith(".service") and not p.rsplit("/", 1)[-1].startswith("user@")
               for p in paths)


def restart() -> str:
    """Tally neu starten (z. B. nach einer Wiederherstellung). Gibt zurück, wie:
    ``service`` (systemd startet neu, sobald sich der Prozess mit Fehlercode
    beendet) oder ``spawn`` (neuer Prozess wartet, bis der alte den Port frei gibt).
    Der Aufrufer beendet danach den Prozess mit ``exit_now``."""
    if under_systemd():
        return "service"
    env = dict(os.environ, TALLY_RESTART_WAIT="1", VOTEBOT_NO_BROWSER="1")
    env.pop("TALLY_BACKGROUND", None)          # setzt der Windows-Starter selbst wieder
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    # Absoluter Pfad des Startskripts (run.py / tally_win.py): sys.argv[0] kann relativ
    # sein und passt nicht mehr, wenn sich das Arbeitsverzeichnis inzwischen geändert hat.
    main = getattr(sys.modules.get("__main__"), "__file__", None) or sys.argv[0]
    args = [sys.executable, os.path.abspath(main)] + sys.argv[1:]
    from . import config as cfg_mod
    out = open(os.path.join(cfg_mod.DATA_DIR, "restart.log"), "wb")   # Startfehler sichtbar machen
    subprocess.Popen(args, env=env, cwd=os.getcwd(), close_fds=True,
                     creationflags=flags, start_new_session=os.name != "nt",
                     stdin=subprocess.DEVNULL, stdout=out, stderr=out)
    out.close()
    return "spawn"


def exit_now(how: str) -> None:
    run_exit_hooks()
    os._exit(75 if how == "service" else 0)     # 75: systemd (Restart=on-failure) startet neu


def run_exit_hooks() -> None:
    for hook in list(exit_hooks):
        try:
            hook()
        except Exception:  # noqa: BLE001
            pass
