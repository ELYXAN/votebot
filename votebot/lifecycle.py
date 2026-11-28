"""Sauberes Beenden von Tally von außen (Symbol im Infobereich, Dashboard).

``run.py`` trägt hier ein, wie der Webserver gestoppt wird; der Windows-
Starter trägt ein, was vor dem Prozessende noch aufzuräumen ist (z. B. das
Symbol im Infobereich entfernen).
"""
from __future__ import annotations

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


def run_exit_hooks() -> None:
    for hook in list(exit_hooks):
        try:
            hook()
        except Exception:  # noqa: BLE001
            pass
