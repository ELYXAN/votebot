"""Hinweis auf neue Tally-Versionen.

Fragt die GitHub-Releases des Projekts nach der neuesten Version (Vorab-
versionen zählen nicht) und vergleicht sie mit ``__version__``. Geprüft wird
kurz nach dem Start und danach alle ``CHECK_INTERVAL`` Sekunden. Die Anfrage
geht nur an api.github.com und enthält keine Daten über Nutzer oder Kanal.

Ein-Klick-Update (nur die installierte Windows-Version): Tally lädt das
Setup des neuesten Releases, prüft dessen SHA-256 gegen die Prüfsumme, die
GitHub zum Release-Anhang angibt, startet es still (``/S /UPDATE``) und
beendet sich. Das Setup wartet, bis Tally beendet ist, ersetzt die
Programmdateien und startet Tally wieder. Einstellungen in %APPDATA% bleiben.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import subprocess
import tempfile
import time

import aiohttp

from . import __version__
from .logging_setup import get_logger

log = get_logger("votebot.updates")

# Die Update-Prüfung fragt ohne Anmeldung und braucht deshalb öffentliche Releases. Wird das
# Code-Repo privat, kommen die Releases in ein eigenes öffentliches Repo und REPO zeigt dorthin.
REPO = "ELYXAN/votebot"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{REPO}/releases"
CHECK_INTERVAL = 6 * 3600
FIRST_CHECK_DELAY = 15
SETUP_ASSET = re.compile(r"^Tally-Setup-[\w.\-]+\.exe$")
MAX_SETUP_BYTES = 200 * 1024 * 1024


def install_dir() -> str | None:
    """Programmordner der installierten Windows-Version (von tally_win.py
    gesetzt), sonst ``None``: Linux, Entwicklungsumgebung."""
    path = os.environ.get("TALLY_INSTALL_DIR")
    if os.name != "nt" or not path:
        return None
    if not os.path.isfile(os.path.join(path, "uninstall.exe")):
        return None
    return path


def parse_version(text: str) -> tuple[int, ...]:
    """"v4.2.0" / "Tally4.0.1" / "4.2" -> (4, 2, 0). Unlesbares -> ()."""
    m = re.search(r"(\d+(?:\.\d+)*)", text or "")
    if not m:
        return ()
    parts = [int(p) for p in m.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(latest: str, current: str) -> bool:
    a, b = parse_version(latest), parse_version(current)
    return bool(a) and bool(b) and a > b


class UpdateChecker:
    def __init__(self, current: str = __version__) -> None:
        self.current = current
        self.latest: dict | None = None   # Infos zum neuesten Release
        self.checked_at: float = 0
        self.error: str = ""
        self._etag: str = ""
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        # Ein-Klick-Update: phase "", "download", "verify", "starting", "error"
        self.install = {"phase": "", "progress": 0.0, "error": ""}

    def state(self) -> dict:
        latest = self.latest or {}
        return {
            "current": self.current,
            "latest": latest.get("version", ""),
            "available": bool(latest) and is_newer(latest.get("version", ""), self.current),
            "url": latest.get("url") or RELEASES_URL,
            "name": latest.get("name", ""),
            "notes": latest.get("notes", ""),
            "published": latest.get("published", ""),
            "checked_at": self.checked_at,
            "error": self.error,
            # Ein Klick genügt nur in der installierten Windows-Version und nur,
            # wenn GitHub für das Setup eine Prüfsumme angibt.
            "can_install": bool(install_dir() and latest.get("asset", {}).get("sha256")),
            "install": dict(self.install),
        }

    async def check(self, session: aiohttp.ClientSession | None = None) -> dict:
        """Fragt GitHub nach dem neuesten Release. Fehler werden gemerkt, nicht
        geworfen: Ohne Internet läuft Tally einfach ohne Hinweis weiter."""
        async with self._lock:
            own = session is None
            session = session or aiohttp.ClientSession()
            headers = {"Accept": "application/vnd.github+json", "User-Agent": "Tally-Update-Check"}
            if self._etag:
                headers["If-None-Match"] = self._etag  # unverändert -> zählt nicht gegen das Limit
            try:
                async with session.get(LATEST_URL, headers=headers,
                                       timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    if resp.status == 304:
                        pass
                    elif resp.status == 200:
                        data = await resp.json()
                        self._etag = resp.headers.get("ETag", "")
                        version = ".".join(map(str, parse_version(data.get("tag_name", ""))))
                        self.latest = {
                            "version": version,
                            "name": data.get("name") or f"Tally {version}",
                            "url": data.get("html_url") or RELEASES_URL,
                            "notes": (data.get("body") or "")[:6000],
                            "published": data.get("published_at", ""),
                            "asset": self._setup_asset(data.get("assets") or []),
                        }
                    elif resp.status == 404:
                        self.latest = None  # noch kein Release
                    else:
                        raise RuntimeError(f"GitHub antwortet mit {resp.status}")
                self.error = ""
                self.checked_at = time.time()
                st = self.state()
                if st["available"]:
                    log.info("Neue Version verfügbar: Tally %s (installiert: %s).", st["latest"], self.current)
            except Exception as e:  # noqa: BLE001
                self.error = str(e) or type(e).__name__
                log.warning("Update-Prüfung nicht möglich: %s", self.error)
            finally:
                if own:
                    await session.close()
            return self.state()

    @staticmethod
    def _setup_asset(assets: list[dict]) -> dict:
        """Das Windows-Setup unter den Release-Anhängen, mit Prüfsumme."""
        for a in assets:
            name = a.get("name", "")
            digest = str(a.get("digest") or "")
            url = a.get("browser_download_url", "")
            if SETUP_ASSET.match(name) and url.startswith(f"https://github.com/{REPO}/releases/download/"):
                return {"name": name, "url": url, "size": int(a.get("size") or 0),
                        "sha256": digest[7:].lower() if digest.startswith("sha256:") else ""}
        return {}

    async def download_and_launch(self, on_launched) -> None:
        """Lädt das Setup, prüft die Prüfsumme und startet es still. Danach wird
        ``on_launched`` aufgerufen (beendet Tally). Fortschritt und Fehler
        stehen in ``self.install``; Fehler werden nicht geworfen."""
        target = install_dir()
        asset = (self.latest or {}).get("asset") or {}
        try:
            if not target:
                raise RuntimeError("Ein-Klick-Update gibt es nur in der installierten Windows-Version.")
            if not self.state()["available"]:
                raise RuntimeError("Es gibt keine neuere Version.")
            if not asset.get("sha256"):
                raise RuntimeError("GitHub nennt keine Prüfsumme für das Setup, Update abgebrochen.")
            if asset.get("size", 0) > MAX_SETUP_BYTES:
                raise RuntimeError("Das Setup ist unerwartet groß, Update abgebrochen.")

            folder = os.path.join(tempfile.gettempdir(), "Tally-Update")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, asset["name"])
            self.install = {"phase": "download", "progress": 0.0, "error": ""}
            digest = hashlib.sha256()
            done = 0
            async with aiohttp.ClientSession() as session:
                async with session.get(asset["url"], headers={"User-Agent": "Tally-Update"},
                                       timeout=aiohttp.ClientTimeout(total=600)) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"Download fehlgeschlagen ({resp.status}).")
                    with open(path, "wb") as f:
                        async for chunk in resp.content.iter_chunked(256 * 1024):
                            done += len(chunk)
                            if done > MAX_SETUP_BYTES:
                                raise RuntimeError("Das Setup ist unerwartet groß, Update abgebrochen.")
                            digest.update(chunk)
                            f.write(chunk)
                            if asset.get("size"):
                                self.install["progress"] = min(done / asset["size"], 1.0)

            self.install["phase"] = "verify"
            if digest.hexdigest() != asset["sha256"]:
                os.remove(path)
                raise RuntimeError("Prüfsumme stimmt nicht, die Datei wurde verworfen. Update abgebrochen.")

            self.install["phase"] = "starting"
            log.info("Update auf Tally %s: Setup geprüft, wird gestartet. Tally beendet sich.",
                     self.latest["version"])
            # Still installieren (/S) im Update-Modus: wartet auf das Ende von
            # Tally und startet es danach neu. Den Zielordner kennt das Setup aus
            # der Registry (HKCU\Software\Tally\InstallDir); /D= bleibt weg, weil
            # Windows ihn bei Leerzeichen im Pfad in Anführungszeichen setzen
            # würde, die NSIS dort nicht akzeptiert.
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen([path, "/S", "/UPDATE"], creationflags=flags, close_fds=True, cwd=folder)
            await on_launched()
        except Exception as e:  # noqa: BLE001
            self.install = {"phase": "error", "progress": 0.0, "error": str(e) or type(e).__name__}
            log.error("Update fehlgeschlagen: %s", self.install["error"])

    def start(self, enabled) -> None:
        """Startet die regelmäßige Prüfung im Hintergrund. ``enabled`` ist eine
        Funktion, damit ein Abschalten in den Einstellungen sofort wirkt."""
        if self._task is None:
            self._task = asyncio.create_task(self._loop(enabled), name="tally-update-check")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self, enabled) -> None:
        await asyncio.sleep(FIRST_CHECK_DELAY)
        while True:
            if enabled():
                await self.check()
            await asyncio.sleep(CHECK_INTERVAL)
