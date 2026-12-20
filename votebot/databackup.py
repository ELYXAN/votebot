"""Datensicherung: alle Tally-Daten als ZIP sichern und wiederherstellen.

Gesichert wird, was sich nicht von selbst wiederherstellt: Einstellungen,
PSN-Verknüpfungen samt Trophäen-Archiv, Geburtstage, Death Counter,
Spielvorschläge, Session-Verlauf, Sheet-Sicherungen usw.

- **Automatisch** in einen Ordner deiner Wahl (am besten in OneDrive, Google
  Drive oder Dropbox, dann liegt die Sicherung auch in der Cloud), z. B. täglich
  und beim Beenden. Tally behält die letzten ``keep`` Sicherungen.
- **Zugangsdaten** (Twitch-Tokens, PSN-Anmeldung, API-Schlüssel, Google-Dienstkonto)
  sind nur auf ausdrücklichen Wunsch dabei. Ohne sie meldest du dich nach einer
  Wiederherstellung einmal neu bei Twitch/PSN an; alles andere ist wieder da.
- **Wiederherstellen** passiert beim nächsten Start (``apply_pending``), nicht im
  laufenden Betrieb: Sonst würden Bot, Tracker & Co. ihren alten Stand aus dem
  Speicher wieder über die zurückgespielten Dateien schreiben. Vorher sichert
  Tally den aktuellen Stand noch einmal (``vor-wiederherstellung``).
"""
from __future__ import annotations

import asyncio
import copy
import io
import json
import os
import shutil
import time
import zipfile
from datetime import datetime
from typing import Callable

from . import __version__
from . import config as cfg_mod
from .logging_setup import get_logger

log = get_logger("votebot.databackup")

FORMAT = 1
PREFIX = "tally-sicherung-"
PENDING = "restore-pending.zip"
RESULT = "restore-result.json"
SAFETY_DIR = "vor-wiederherstellung"
SAFETY_KEEP = 3
MAX_UPLOAD = 512 * 1024 * 1024
CHECK_EVERY = 10 * 60
SHUTDOWN_IF_OLDER = 3600           # beim Beenden sichern, wenn die letzte Sicherung älter ist

# Dateien und Ordner im Datenordner, die in die Sicherung gehören.
DATA_FILES = ("psn_links.json", "birthdays.json", "deaths.json", "suggestions.json", "sessions.json",
              "played_rows.json", "unmatched.json", "trophy_manual.json", "Vote_IDs.csv", "inaccurate_games.csv",
              "games.json", "events.json", "yt_points.json", "psn_regions.json")
DATA_DIRS = ("psn_archive", "backups", "gamelist_backups")
SECRET_FILES = ("service_account.json",)
# Geheime Felder der config.json (zusätzlich zu config.SECRET_PATHS).
TOKEN_PATHS = tuple((acc, f) for acc in ("broadcaster", "chat_bot")
                    for f in ("access_token", "refresh_token", "token_expiry")) + \
    (("psn", "refresh_expires_at"),)

DEFAULTS = {
    "enabled": False,
    "folder": "",
    "interval_hours": 24,
    "keep": 7,
    "secrets": False,
    "on_shutdown": True,
    "last_at": 0,
    "last_file": "",
    "last_error": "",
}


def settings(cfg: dict) -> dict:
    s = cfg.setdefault("data_backup", {})
    for k, v in DEFAULTS.items():
        s.setdefault(k, v)
    return s


def secret_paths() -> tuple:
    return tuple(cfg_mod.SECRET_PATHS) + TOKEN_PATHS


def _get(d: dict, path: tuple):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def _set(d: dict, path: tuple, value) -> None:
    for k in path[:-1]:
        d = d.setdefault(k, {})
    d[path[-1]] = value


def strip_secrets(cfg: dict) -> dict:
    """Kopie der Config ohne Zugangsdaten (Felder bleiben, aber leer)."""
    out = copy.deepcopy(cfg)
    for path in secret_paths():
        value = _get(out, path)
        if value not in (None, "", 0):
            _set(out, path, 0 if isinstance(value, (int, float)) else "")
    return out


def merge_secrets(restored: dict, current: dict) -> dict:
    """Leere Zugangsdaten der Sicherung mit denen der aktuellen Einrichtung füllen."""
    for path in secret_paths():
        if not _get(restored, path) and _get(current, path):
            _set(restored, path, copy.deepcopy(_get(current, path)))
    return restored


def _stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d_%H%M%S")


def _files(data_dir: str, secrets: bool) -> list[tuple[str, str]]:
    """(Pfad auf der Platte, Name im ZIP) aller zu sichernden Dateien."""
    out = []
    for name in DATA_FILES + (SECRET_FILES if secrets else ()):
        path = os.path.join(data_dir, name)
        if os.path.isfile(path):
            out.append((path, name))
    for folder in DATA_DIRS:
        root = os.path.join(data_dir, folder)
        for base, _, names in os.walk(root):
            for n in sorted(names):
                if n.endswith(".tmp"):
                    continue
                path = os.path.join(base, n)
                out.append((path, os.path.relpath(path, data_dir).replace(os.sep, "/")))
    return out


def write_zip(target, cfg: dict, secrets: bool, data_dir: str | None = None, reason: str = "") -> dict:
    """Sicherung schreiben (``target``: Pfad oder Datei-Objekt). Gibt das Manifest zurück."""
    data_dir = data_dir or cfg_mod.DATA_DIR
    files = _files(data_dir, secrets)
    conf = cfg if secrets else strip_secrets(cfg)
    manifest = {"format": FORMAT, "app": "Tally", "version": __version__, "created": time.time(),
                "secrets": bool(secrets), "reason": reason, "files": ["config.json"] + [n for _, n in files]}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
        z.writestr("data/config.json", json.dumps(conf, ensure_ascii=False, indent=2))
        for path, name in files:
            try:
                z.write(path, "data/" + name)
            except OSError as e:          # Datei wurde gerade ersetzt: überspringen statt abbrechen
                log.warning("Datensicherung: %s übersprungen (%s).", name, e)
    return manifest


def create(folder: str, cfg: dict, secrets: bool, keep: int = 0, data_dir: str | None = None,
           reason: str = "") -> str:
    """Sicherung als Datei in ``folder`` anlegen; ältere über ``keep`` löschen."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{PREFIX}{_stamp()}.zip")
    tmp = path + ".tmp"
    write_zip(tmp, cfg, secrets, data_dir, reason)
    os.replace(tmp, path)
    if keep > 0:
        prune(folder, keep)
    return path


def listing(folder: str) -> list[dict]:
    """Sicherungen in einem Ordner, neueste zuerst."""
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for n in names:
        if not (n.startswith(PREFIX) and n.endswith(".zip")):
            continue
        path = os.path.join(folder, n)
        try:
            info = read_manifest(path)
        except ValueError:
            info = {}
        try:
            st = os.stat(path)
        except OSError:
            continue
        out.append({"name": n, "size": st.st_size, "created": info.get("created") or st.st_mtime,
                    "secrets": bool(info.get("secrets")), "version": info.get("version") or "",
                    "valid": bool(info)})
    out.sort(key=lambda b: b["created"], reverse=True)
    return out


def prune(folder: str, keep: int) -> int:
    removed = 0
    for b in listing(folder)[keep:]:
        try:
            os.remove(os.path.join(folder, b["name"]))
            removed += 1
        except OSError:
            pass
    return removed


def read_manifest(source) -> dict:
    """Manifest einer Sicherung prüfen und zurückgeben (``ValueError``, wenn ungültig)."""
    try:
        with zipfile.ZipFile(source) as z:
            m = json.loads(z.read("manifest.json"))
            names = set(z.namelist())
    except (OSError, KeyError, zipfile.BadZipFile, ValueError) as e:
        raise ValueError("Das ist keine Tally-Sicherung.") from e
    if m.get("app") != "Tally" or "data/config.json" not in names:
        raise ValueError("Das ist keine Tally-Sicherung.")
    if int(m.get("format") or 0) > FORMAT:
        raise ValueError("Diese Sicherung stammt aus einer neueren Tally-Version. Bitte Tally zuerst aktualisieren.")
    return m


def stage(source, data_dir: str | None = None) -> dict:
    """Sicherung für den nächsten Start bereitlegen (``source``: Pfad oder Bytes)."""
    data_dir = data_dir or cfg_mod.DATA_DIR
    blob = source if isinstance(source, (bytes, bytearray)) else open(source, "rb").read()
    manifest = read_manifest(io.BytesIO(blob))
    target = os.path.join(data_dir, PENDING)
    with open(target + ".tmp", "wb") as f:
        f.write(blob)
    os.replace(target + ".tmp", target)
    return manifest


def _safe_name(name: str) -> str | None:
    """Pfad im ZIP -> relativer Zielpfad; None bei allem, was aus dem Datenordner hinausführt."""
    if not name.startswith("data/") or name.endswith("/"):
        return None
    rel = name[5:]
    parts = rel.split("/")
    if not rel or rel.startswith("/") or ".." in parts or ":" in rel or "\\" in rel:
        return None
    allowed = rel in ("config.json",) + DATA_FILES + SECRET_FILES or parts[0] in DATA_DIRS
    return rel if allowed else None


def apply_pending(data_dir: str | None = None) -> dict | None:
    """Beim Start: bereitgelegte Sicherung einspielen. Gibt das Ergebnis zurück (oder None)."""
    data_dir = data_dir or cfg_mod.DATA_DIR
    pending = os.path.join(data_dir, PENDING)
    if not os.path.exists(pending):
        return None
    result: dict = {"at": time.time()}
    try:
        manifest = read_manifest(pending)
        current = _read_json(os.path.join(data_dir, "config.json")) or {}
        # Erst den jetzigen Stand sichern - falls die falsche Sicherung erwischt wurde.
        safety = os.path.join(data_dir, SAFETY_DIR)
        create(safety, current, secrets=True, keep=SAFETY_KEEP, data_dir=data_dir, reason="vor-wiederherstellung")
        with zipfile.ZipFile(pending) as z:
            for folder in DATA_DIRS:          # Ordner ganz ersetzen (z. B. Archiv gelöschter Zuschauer)
                if any(n.startswith(f"data/{folder}/") for n in z.namelist()):
                    shutil.rmtree(os.path.join(data_dir, folder), ignore_errors=True)
            for name in z.namelist():
                rel = _safe_name(name)
                if not rel:
                    continue
                target = os.path.join(data_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if rel == "config.json":
                    restored = json.loads(z.read(name))
                    restored = merge_secrets(restored, current)
                    # Die Einstellungen der Datensicherung selbst gehören zu diesem Rechner.
                    if current.get("data_backup"):
                        restored["data_backup"] = current["data_backup"]
                    _write_json(target, restored)
                    continue
                with open(target + ".tmp", "wb") as f:
                    f.write(z.read(name))
                os.replace(target + ".tmp", target)
        result.update(ok=True, created=manifest.get("created"), version=manifest.get("version"),
                      secrets=bool(manifest.get("secrets")))
    except Exception as e:  # noqa: BLE001
        result.update(ok=False, error=str(e))
    finally:
        try:
            os.remove(pending)
        except OSError:
            pass
    _write_json(os.path.join(data_dir, RESULT), result)
    return result


def take_result(data_dir: str | None = None) -> dict | None:
    """Ergebnis der letzten Wiederherstellung einmalig abholen (fürs Dashboard)."""
    path = os.path.join(data_dir or cfg_mod.DATA_DIR, RESULT)
    data = _read_json(path)
    if data is not None:
        try:
            os.remove(path)
        except OSError:
            pass
    return data


def _read_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path: str, data) -> None:
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)
    os.replace(path + ".tmp", path)


def suggestions() -> list[dict]:
    """Ordner von Cloud-Diensten auf diesem Rechner, in die eine Sicherung passt."""
    home = os.path.expanduser("~")
    found: list[tuple[str, str]] = []
    for env, label in (("OneDriveConsumer", "OneDrive"), ("OneDrive", "OneDrive"),
                       ("OneDriveCommercial", "OneDrive (Arbeit)")):
        if os.environ.get(env):
            found.append((label, os.environ[env]))
    for label, path in (("Google Drive", "G:\\Meine Ablage"), ("Google Drive", "G:\\My Drive"),
                        ("Google Drive", os.path.join(home, "Google Drive")),
                        ("Dropbox", os.path.join(home, "Dropbox")),
                        ("Nextcloud", os.path.join(home, "Nextcloud")),
                        ("OneDrive", os.path.join(home, "OneDrive"))):
        found.append((label, path))
    out, seen = [], set()
    for label, path in found:
        key = os.path.normcase(os.path.abspath(path))
        if key in seen or not os.path.isdir(path):
            continue
        seen.add(key)
        out.append({"label": label, "path": os.path.join(path, "Tally-Sicherungen")})
    return out


def check_folder(folder: str) -> str:
    """Ordner anlegen und Schreibrecht prüfen. Gibt den absoluten Pfad zurück."""
    folder = os.path.abspath(os.path.expanduser(folder.strip()))
    data = os.path.abspath(cfg_mod.DATA_DIR)
    if os.path.normcase(folder) == os.path.normcase(data):
        raise ValueError("Bitte einen eigenen Ordner wählen, nicht den Datenordner von Tally selbst.")
    os.makedirs(folder, exist_ok=True)
    probe = os.path.join(folder, ".tally-test")
    with open(probe, "w", encoding="utf-8") as f:
        f.write("ok")
    os.remove(probe)
    return folder


class DataBackup:
    """Automatische Sicherung im Hintergrund."""

    def __init__(self, cfg: dict, save: Callable[[dict], None]) -> None:
        self.cfg = cfg
        self.save = save
        self.busy = False
        self._task: asyncio.Task | None = None
        self.restored = take_result()        # Ergebnis einer Wiederherstellung beim letzten Start
        if self.restored:
            if self.restored.get("ok"):
                log.info("Datensicherung vom %s wiederhergestellt%s.", _when(self.restored.get("created")),
                         "" if self.restored.get("secrets") else " (ohne Zugangsdaten: Twitch/PSN bitte neu anmelden)")
            else:
                log.error("Wiederherstellung fehlgeschlagen: %s", self.restored.get("error"))

    @property
    def conf(self) -> dict:
        return settings(self.cfg)

    def due(self, now: float | None = None) -> bool:
        c = self.conf
        if not (c["enabled"] and c["folder"]):
            return False
        now = time.time() if now is None else now
        return now - float(c["last_at"] or 0) >= max(1, int(c["interval_hours"] or 24)) * 3600

    def run_sync(self, reason: str = "") -> str:
        c = self.conf
        if not c["folder"]:
            raise ValueError("Bitte zuerst einen Ordner für die Sicherungen wählen.")
        try:
            path = create(c["folder"], self.cfg, bool(c["secrets"]), int(c["keep"] or 0), reason=reason)
        except Exception as e:
            c["last_error"] = str(e)
            self.save(self.cfg)
            log.error("Datensicherung fehlgeschlagen: %s", e)
            raise
        c.update(last_at=time.time(), last_file=os.path.basename(path), last_error="")
        self.save(self.cfg)
        log.info("Datensicherung gespeichert: %s (%s).", os.path.basename(path), _size(os.path.getsize(path)))
        return path

    async def run(self, reason: str = "") -> str:
        if self.busy:
            raise ValueError("Es läuft gerade schon eine Sicherung.")
        self.busy = True
        try:
            return await asyncio.to_thread(self.run_sync, reason)
        finally:
            self.busy = False

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY)
            try:
                if self.due():
                    await self.run("automatisch")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass                         # schon geloggt; nächster Versuch beim nächsten Takt

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._loop())
            # Kurz nach dem Start nachholen, wenn eine Sicherung überfällig ist.
            asyncio.get_running_loop().call_later(60, self._soon)

    def _soon(self) -> None:
        if self.due() and not self.busy:
            asyncio.get_running_loop().create_task(self._quiet_run("automatisch"))

    async def _quiet_run(self, reason: str) -> None:
        try:
            await self.run(reason)
        except Exception:  # noqa: BLE001
            pass

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        c = self.conf
        if c["enabled"] and c["folder"] and c["on_shutdown"] and \
                time.time() - float(c["last_at"] or 0) >= SHUTDOWN_IF_OLDER and not self.busy:
            try:
                self.run_sync("beim-beenden")
            except Exception:  # noqa: BLE001
                pass

    def snapshot(self) -> dict:
        c = self.conf
        return {"settings": c, "backups": listing(c["folder"]) if c["folder"] else [],
                "suggestions": suggestions(), "busy": self.busy, "data_dir": cfg_mod.DATA_DIR,
                "data_size": sum(_filesize(p) for p, _ in _files(cfg_mod.DATA_DIR, False)),
                "next_at": (float(c["last_at"] or 0) + int(c["interval_hours"] or 24) * 3600)
                if c["enabled"] and c["folder"] else 0}

    def update_settings(self, payload: dict) -> dict:
        c = self.conf
        if "folder" in payload:
            folder = str(payload.get("folder") or "").strip()
            c["folder"] = check_folder(folder) if folder else ""
        for k in ("enabled", "secrets", "on_shutdown"):
            if k in payload:
                c[k] = bool(payload[k])
        for k, (lo, hi) in {"interval_hours": (1, 24 * 7), "keep": (1, 60)}.items():
            if k in payload:
                try:
                    c[k] = max(lo, min(hi, int(payload[k])))
                except (TypeError, ValueError):
                    pass
        if c["enabled"] and not c["folder"]:
            c["enabled"] = False
            raise ValueError("Bitte zuerst einen Ordner für die Sicherungen wählen.")
        return c


def _filesize(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB".replace(".", ",") if n >= 1024 * 1024 else f"{max(1, n // 1024)} KB"


def _when(ts) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%d.%m.%Y %H:%M")
    except (TypeError, ValueError, OSError):
        return "?"
