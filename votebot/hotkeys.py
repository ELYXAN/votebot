"""Systemweite Tastenkürzel (Windows) für den Death Counter.

Unter Windows meldet Tally die Kürzel per ``RegisterHotKey`` an. Sie wirken dann
in jedem Programm, auch wenn OBS oder ein Spiel im Vordergrund ist. Ein eigener
Thread wartet auf die Meldungen (``WM_HOTKEY``) und reicht sie an die
asyncio-Schleife weiter. Auf anderen Systemen gibt es keine Kürzel; dort kann
man stattdessen die lokale Adresse aufrufen (siehe Dashboard).

Schreibweise der Kürzel: ``ctrl+shift+f9``, ``alt+num+``, ``pause`` …
"""
from __future__ import annotations

import asyncio
import sys
import threading

from .logging_setup import get_logger

log = get_logger("votebot.hotkeys")

SUPPORTED = sys.platform == "win32"

MODS = {"ctrl": 0x0002, "alt": 0x0001, "shift": 0x0004, "win": 0x0008}
MOD_NOREPEAT = 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

KEYS: dict[str, int] = {
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
    **{f"F{n}": 0x6F + n for n in range(1, 25)},
    **{f"NUM{d}": 0x60 + d for d in range(10)},
    "NUM*": 0x6A, "NUM+": 0x6B, "NUM-": 0x6D, "NUM.": 0x6E, "NUM/": 0x6F,
    "PAUSE": 0x13, "SCROLLLOCK": 0x91, "INSERT": 0x2D, "DELETE": 0x2E, "HOME": 0x24, "END": 0x23,
    "PAGEUP": 0x21, "PAGEDOWN": 0x22, "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27,
    "SPACE": 0x20, "ENTER": 0x0D,
}


def parse(combo: str) -> tuple[int, int]:
    """``"ctrl+shift+f9"`` → (Modifier-Bits, virtueller Tastencode). Wirft ValueError."""
    text = (combo or "").strip().upper().replace(" ", "")
    if not text:
        raise ValueError("Kein Kürzel.")
    # "num+" endet selbst auf "+": das letzte Plus gehört dann zur Taste.
    parts = text.split("+")
    if text.endswith("+"):
        parts = parts[:-2] + [parts[-2] + "+"]
    *mods, key = parts
    bits = 0
    for m in mods:
        m = {"STRG": "CTRL", "CONTROL": "CTRL", "UMSCHALT": "SHIFT"}.get(m, m)
        if m.lower() not in MODS:
            raise ValueError(f"Unbekannte Zusatztaste: {m}")
        bits |= MODS[m.lower()]
    if key not in KEYS:
        raise ValueError(f"Diese Taste geht nicht als Kürzel: {key}")
    return bits, KEYS[key]


def normalize(combo: str) -> str:
    """Einheitliche Schreibweise (``ctrl+shift+f9``); leer bleibt leer."""
    if not (combo or "").strip():
        return ""
    bits, vk = parse(combo)
    names = [n for n in ("ctrl", "alt", "shift", "win") if bits & MODS[n]]
    key = next(k for k, v in KEYS.items() if v == vk)
    return "+".join(names + [key.lower()])


class HotkeyManager:
    """Hält die angemeldeten Kürzel; ``apply`` ersetzt sie komplett."""

    def __init__(self, on_hotkey) -> None:
        self._on_hotkey = on_hotkey     # wird in der asyncio-Schleife mit dem Namen aufgerufen
        self._thread: threading.Thread | None = None
        self._tid = 0
        self.status: dict[str, str] = {}

    def apply(self, mapping: dict[str, str]) -> dict[str, str]:
        """Meldet die Kürzel an (Name → Kürzel). Status je Name: ok, busy, invalid,
        off (leer) oder unsupported (kein Windows)."""
        self.stop()
        wanted: dict[str, tuple[int, int]] = {}
        status: dict[str, str] = {}
        for name, combo in mapping.items():
            if not (combo or "").strip():
                status[name] = "off"
                continue
            try:
                wanted[name] = parse(combo)
                status[name] = "ok"
            except ValueError:
                status[name] = "invalid"
        if not SUPPORTED:
            self.status = {n: ("unsupported" if s == "ok" else s) for n, s in status.items()}
            return self.status
        if wanted:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            ready = threading.Event()
            result: dict[str, str] = {}
            self._thread = threading.Thread(target=self._run, args=(wanted, loop, result, ready),
                                            name="tally-hotkeys", daemon=True)
            self._thread.start()
            ready.wait(3)
            status.update(result)
        self.status = status
        return status

    def stop(self) -> None:
        if not (SUPPORTED and self._thread and self._thread.is_alive()):
            self._thread = None
            return
        import ctypes
        ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        self._thread.join(2)
        self._thread = None

    def _run(self, wanted: dict, loop, result: dict, ready: threading.Event) -> None:
        import ctypes
        from ctypes import wintypes
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                        wintypes.UINT, wintypes.UINT]
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)   # Nachrichten-Warteschlange anlegen
        self._tid = kernel32.GetCurrentThreadId()
        ids: dict[int, str] = {}
        for i, (name, (bits, vk)) in enumerate(wanted.items(), start=1):
            if user32.RegisterHotKey(None, i, bits | MOD_NOREPEAT, vk):
                ids[i] = name
                result[name] = "ok"
            else:
                result[name] = "busy"
                log.warning("Tastenkürzel für „%s“ ist schon von einem anderen Programm belegt.", name)
        ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in ids and loop:
                    loop.call_soon_threadsafe(self._on_hotkey, ids[msg.wParam])
        finally:
            for i in ids:
                user32.UnregisterHotKey(None, i)
