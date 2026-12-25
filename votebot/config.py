"""Konfiguration: Schema, Laden/Speichern, Migration und Status-Helfer.

Die Config wird komplett über das Web-Dashboard verwaltet - der Nutzer muss
diese Datei niemals von Hand bearbeiten. Secrets landen nie im Log und werden
nie unmaskiert ans Frontend gesendet (siehe ``public_state``).
"""
from __future__ import annotations

import copy
import json
import os
import threading
from datetime import datetime, timedelta
from typing import Any

# --- Pfade ---------------------------------------------------------------
# BASE_DIR ist der Programmordner. Alle veränderlichen Dateien liegen im
# DATA_DIR: standardmäßig ebenfalls der Programmordner, bei der installierten
# Windows-Version ein eigener Ordner (%APPDATA%\Tally, gesetzt über die
# Umgebungsvariable TALLY_DATA_DIR). So überleben Einstellungen ein Update.
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.abspath(os.environ.get("TALLY_DATA_DIR") or BASE_DIR)
os.makedirs(DATA_DIR, exist_ok=True)
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
SERVICE_ACCOUNT_FILE = os.path.join(DATA_DIR, "service_account.json")
VOTE_IDS_FILE = os.path.join(DATA_DIR, "Vote_IDs.csv")
INACCURATE_GAMES_FILE = os.path.join(DATA_DIR, "inaccurate_games.csv")  # alt, nur noch gelesen
UNMATCHED_FILE = os.path.join(DATA_DIR, "unmatched.json")
TROPHY_MANUAL_FILE = os.path.join(DATA_DIR, "trophy_manual.json")  # von Hand abgehakte PS3-Trophäen
DEATHS_FILE = os.path.join(DATA_DIR, "deaths.json")  # Death Counter: Zähler, Todesbilder, Session

# Bundle-Datei für die Weitergabe: enthält die Twitch-App-Zugangsdaten des
# Erstellers. Ist sie vorhanden, läuft Votebot im "End-User-Modus" und blendet
# den Twitch-Developer-Console-Schritt aus (die App wird mitgeliefert).
BUNDLE_FILE = os.path.join(DATA_DIR, "app_credentials.json")

SCHEMA_VERSION = 2

# Feste Loopback-URL - muss exakt so in der Twitch-Developer-Konsole als
# OAuth-Redirect-URL eingetragen werden.
WEB_HOST = "localhost"
WEB_PORT = 17563
REDIRECT_URI = f"http://{WEB_HOST}:{WEB_PORT}/oauth/callback"

# Tallys eigene Twitch-App mit Client-Typ „Public“. Damit braucht niemand eine
# eigene App in der Twitch-Entwicklerkonsole. Die Client-ID ist laut Twitch
# öffentlich („can be embedded in a web page's source“), ein Secret gibt es für
# diesen Typ nicht: Die Anmeldung läuft per PKCE. Leer = noch nicht registriert,
# dann bleibt es beim Entwickler-Modus. TALLY_TWITCH_CLIENT_ID überschreibt (Tests).
PUBLIC_TWITCH_CLIENT_ID = ""


def public_client_id() -> str:
    return (os.environ.get("TALLY_TWITCH_CLIENT_ID") or PUBLIC_TWITCH_CLIENT_ID).strip()

# Scopes pro Account-Typ.
# Der Broadcaster kann (im Standardmodus) auch den Chat bedienen, daher braucht
# sein Token zusätzlich die Chat-Schreib-Scopes.
# user:read:chat: Chat lesen für die Chat-Befehle (!top, !rang, !votes).
BROADCASTER_SCOPES = "channel:read:redemptions channel:manage:redemptions user:write:chat user:read:chat user:bot"
CHAT_BOT_SCOPES = "user:write:chat user:read:chat user:bot chat:edit"

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "twitch": {"client_id": "", "client_secret": "", "client_type": ""},
    "redirect_uri": REDIRECT_URI,
    "broadcaster": {
        "login": "",
        "user_id": "",
        "access_token": "",
        "refresh_token": "",
        "token_expiry": "",
        "scopes": BROADCASTER_SCOPES,
        "granted_scopes": [],
    },
    "chat_bot": {
        "use_broadcaster": True,  # Chat über den Broadcaster-Account senden
        "login": "",
        "user_id": "",
        "access_token": "",
        "refresh_token": "",
        "token_expiry": "",
        "scopes": CHAT_BOT_SCOPES,
        "granted_scopes": [],
    },
    # Liste statt fixer Keys -> jederzeit erweiterbar.
    # kind: "vote" (zählt ins Sheet, festes ``weight``), "random" (zählt ins
    # Sheet, Punkte zufällig im Bereich aus ``random_vote``), "advent"
    # (Weihnachtsvote, Punkte je Advent aus ``advent``) oder "ai"
    # (OpenAI-Antwort im Chat), außerdem Trophy Hour und Spielvorschläge.
    "rewards": [],
    "sheets": {
        "service_account_file": "service_account.json",
        "spreadsheet_id": "",
        "worksheet_index": 0,
    },
    "matching": {"min_match_score": 80},
    # Punktebereich für alle Random-Vote-Belohnungen (Grenzen inklusive),
    # im Dashboard unter Einstellungen änderbar.
    # curve: hohe Würfe seltener - flat | light | medium | strong (siehe bot.RANDOM_CURVES)
    "random_vote": {"min": 1, "max": 20, "curve": "medium"},
    # Gelernte Schreibweisen: normalisierte Eingabe -> Spielname im Sheet
    # (im Dashboard unter "Nicht erkannt" per "Zuordnen" angelegt).
    "aliases": {},
    # Findet Tally kein Spiel zur Eingabe, wird die Einlösung storniert und
    # der Zuschauer bekommt seine Kanalpunkte zurück.
    "refund_unmatched": True,
    # Chat-Befehle !top, !rang <Spiel>, !votes, !tally (Chat lesen per EventSub).
    "chat_commands": True,
    # Beim Start und alle paar Stunden auf GitHub nach neuen Versionen sehen.
    "update_check": True,
    # Sparsame Chat-Meldungen bei neuem Spitzenreiter und Votes-Marken.
    "milestones": True,
    "openai": {"api_key": "", "model": "gpt-6-luna"},
    # Anzeigename für manuell über das Dashboard abgegebene Votes.
    "manual_vote_user": "Dashboard",
    # Bot automatisch starten, sobald der Server läuft und das Setup komplett ist.
    "autostart_bot": False,
    # Vote-Einblendungen im OBS-Overlay (/overlay/votes). Farbe und Seltenheit
    # stehen pro Belohnung im Reward-Eintrag unter "alert".
    "vote_alerts": {"enabled": True, "volume": 70, "seconds": 6, "scale": 100, "sound": True},
    # Live-Chat aus Twitch, YouTube und TikTok (Dashboard + OBS-Overlay /overlay/chat).
    "live_chat": {
        "twitch": {"enabled": True, "channel": ""},
        "youtube": {"enabled": False, "channel": "", "api_key": "", "poll_seconds": 10},
        "tiktok": {"enabled": False, "username": ""},
        "overlay": {"max": 8, "fade": 0, "font": 18, "logos": True, "width": 420, "bg": True},
    },
    # Weihnachtsvote (Belohnung vom Typ "advent"): Votes je Adventssonntag,
    # einzeln abschaltbar. auto: Tally blendet die Belohnung am Adventssonntag
    # auf Twitch ein und danach wieder aus (siehe advent.py).
    "advent": {"auto": True, "points": [10, 20, 30, 40], "active": [True, True, True, True],
               "announce": True, "announced": ""},
    # Geburtstags-Vote: nur über das Dashboard (Geburtstage in birthdays.json).
    "birthday": {"points": 55, "window_days": 7, "announce": True, "alert": True},
    # PSN-Zugang für den Trophy-Tracker (NPSSO + Tokens, alles geheim).
    "psn": {"npsso": "", "refresh_token": "", "refresh_expires_at": 0,
            "login_online_id": "", "login_account_id": ""},
    # Trophy-Tracker: gewähltes Spiel, verfolgte PSN-ID, Abfrage-Takt, Overlay.
    "trophy_tracker": {
        "title": None,
        "active": False,
        "track_online_id": "",
        "poll_seconds": 30,
        "overlay": {"layout": "card", "recent": 3, "popup": True, "popup_seconds": 7, "scale": 100},
    },
    # Zugriff aus dem lokalen Netzwerk (network.py): gekoppelte Geräte, nur Hashes der Tokens.
    "network": {"enabled": False, "devices": []},
    # Death Counter: Chat-Befehl, Tastenkürzel, OBS-Overlay und automatische
    # Erkennung per OBS-WebSocket (Zähler und Todesbilder stehen in deaths.json).
    "deaths": {
        "enabled": False,
        "game": "",
        "follow_tracker": True,
        "chat_permission": "mods_vips",
        "merge_seconds": 5,
        "announce_other": False,
        "hotkeys": {"add": "ctrl+shift+f9", "sub": "ctrl+shift+f10"},
        "overlay": {"layout": "card", "label": "Tode", "show_game": True, "show_session": False,
                    "animate": True, "scale": 100},
        "auto": {"enabled": False, "source": "", "threshold": 75, "cooldown": 20, "frames": 2, "fps": 3},
        "obs": {"host": "localhost", "port": 4455, "password": ""},
    },
}

SECRET_PATHS = (
    ("twitch", "client_secret"),
    ("openai", "api_key"),
    ("psn", "npsso"),
    ("psn", "refresh_token"),
    ("psn_helper", "npsso"),
    ("psn_helper", "refresh_token"),
    *[(f"psn_archive{i}", k) for i in range(1, 5) for k in ("npsso", "refresh_token")],
    ("live_chat", "youtube", "api_key"),
    ("youtube", "client_secret"),
    ("youtube", "access_token"),
    ("youtube", "refresh_token"),
    ("deaths", "obs", "password"),
    ("discord", "webhook_url"),   # wer die Adresse kennt, kann in den Kanal schreiben
)

_lock = threading.Lock()


# --- Bundle / Betriebsmodus ---------------------------------------------

def load_bundle() -> dict | None:
    """Lädt die mitgelieferte App-Bundle-Datei (falls vorhanden)."""
    if not os.path.exists(BUNDLE_FILE):
        return None
    try:
        with open(BUNDLE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def app_mode() -> str:
    """'enduser' wenn eine Bundle-Datei mit Twitch-Zugangsdaten mitgeliefert
    wurde, sonst 'developer'."""
    bundle = load_bundle()
    if bundle and bundle.get("twitch", {}).get("client_id"):
        return "enduser"
    if public_client_id():
        return "enduser"
    return "developer"


def is_sheets_bundled() -> bool:
    """True, wenn ein Service-Account mitgeliefert wird (End-User müssen keinen
    eigenen hochladen)."""
    bundle = load_bundle()
    return bool(bundle and bundle.get("sheets_bundled") and os.path.exists(SERVICE_ACCOUNT_FILE))


def write_bundle(client_id: str, client_secret: str, sheets_bundled: bool) -> None:
    data = {
        "twitch": {"client_id": client_id, "client_secret": client_secret},
        "sheets_bundled": bool(sheets_bundled),
    }
    with open(BUNDLE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)


def remove_bundle() -> bool:
    if os.path.exists(BUNDLE_FILE):
        os.remove(BUNDLE_FILE)
        return True
    return False


def read_service_account_email(cfg: dict) -> str | None:
    """client_email aus der Service-Account-JSON (ohne sheets-Modul zu importieren)."""
    path = service_account_path(cfg)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f).get("client_email")
    except Exception:
        return None


def _deep_merge_defaults(cfg: dict, defaults: dict) -> dict:
    """Ergänzt fehlende Default-Keys rekursiv, ohne vorhandene Werte zu überschreiben."""
    for key, value in defaults.items():
        if key not in cfg:
            cfg[key] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(cfg.get(key), dict):
            _deep_merge_defaults(cfg[key], value)
    return cfg


def _migrate_v1(old: dict) -> dict:
    """Übernimmt eine alte (zwei-App-)config.json best-effort ins neue Schema."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)

    old_streamer = old.get("streamer", {}) or {}
    old_bot = old.get("chat_bot", {}) or {}

    # Eine App: client_id/secret vom Streamer übernehmen.
    cfg["twitch"]["client_id"] = old_streamer.get("client_id", "")
    cfg["twitch"]["client_secret"] = old_streamer.get("client_secret", "")

    for field in ("access_token", "refresh_token", "token_expiry"):
        cfg["broadcaster"][field] = old_streamer.get(field, "")
    cfg["broadcaster"]["login"] = old.get("twitch_username", "")
    cfg["broadcaster"]["user_id"] = old.get("broadcaster_id", "")

    # Chat-Bot nur übernehmen, wenn eigene Tokens existierten.
    if old_bot.get("access_token"):
        cfg["chat_bot"]["use_broadcaster"] = False
        for field in ("access_token", "refresh_token", "token_expiry"):
            cfg["chat_bot"][field] = old_bot.get(field, "")
        cfg["chat_bot"]["user_id"] = old_bot.get("user_id", "")

    # Alte fixe Reward-Keys -> Liste.
    old_rewards = old.get("rewards", {}) or {}
    reward_defs = [
        ("normal_vote", "Normaler Vote", "vote", 1),
        ("super_vote", "Super Vote", "vote", old.get("super_vote_weight", 10)),
        ("ultra_vote", "Ultra Vote", "vote", old.get("ultra_vote_weight", 25)),
        ("ai_chat", "AI Chat", "ai", 0),
    ]
    for key, title, kind, weight in reward_defs:
        rid = old_rewards.get(key)
        if rid:
            entry = {"reward_id": rid, "title": title, "kind": kind}
            if kind == "vote":
                entry["weight"] = int(weight) if weight else 1
            cfg["rewards"].append(entry)

    cfg["sheets"]["spreadsheet_id"] = old.get("spreadsheet_id", "")
    cfg["matching"]["min_match_score"] = old.get("min_match_score", 80)
    cfg["openai"]["api_key"] = old.get("openai_api_key", "")
    cfg["openai"]["model"] = old.get("openai_model", "gpt-4o")

    cfg["schema_version"] = SCHEMA_VERSION
    return cfg


def load_config() -> dict:
    """Lädt die Config, migriert alte Versionen und ergänzt fehlende Defaults."""
    if not os.path.exists(CONFIG_FILE):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        save_config(cfg)
        return cfg

    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        loaded = json.load(f)

    # Alte Struktur erkennen (hatte 'streamer' statt 'twitch').
    if "streamer" in loaded or loaded.get("schema_version") is None:
        if "twitch" not in loaded:
            loaded = _migrate_v1(loaded)

    # Random Vote: Früher stand der Bereich an der Belohnung selbst. Einen
    # solchen Bereich als zentrale Einstellung übernehmen.
    if "random_vote" not in loaded:
        old = next((r for r in loaded.get("rewards", [])
                    if r.get("kind") == "random" and r.get("weight_max")), None)
        if old:
            loaded["random_vote"] = {"min": int(old.get("weight_min", 1)),
                                     "max": int(old["weight_max"])}

    cfg = _deep_merge_defaults(loaded, DEFAULT_CONFIG)
    # redirect_uri immer auf aktuellen Wert ziehen (Port könnte sich geändert haben).
    cfg["redirect_uri"] = REDIRECT_URI
    # Scopes sind von der App vorgegeben, nicht vom Nutzer -> immer aktualisieren,
    # damit ein erneuter Login die neuesten Berechtigungen anfordert.
    cfg["broadcaster"]["scopes"] = BROADCASTER_SCOPES
    cfg["chat_bot"]["scopes"] = CHAT_BOT_SCOPES
    _apply_bundle(cfg)
    save_config(cfg)
    return cfg


def _apply_bundle(cfg: dict) -> None:
    """Im End-User-Modus die mitgelieferten Twitch-Zugangsdaten übernehmen.

    Reihenfolge: mitgelieferte Bundle-Datei, sonst Tallys öffentliche App.
    Wer schon eine eigene App mit Secret eingetragen hat, behält sie."""
    bundle = load_bundle()
    tw = (bundle or {}).get("twitch", {})
    if tw.get("client_id"):
        cfg["twitch"]["client_id"] = tw["client_id"]
        if tw.get("client_secret"):
            cfg["twitch"]["client_secret"] = tw["client_secret"]
        cfg["twitch"]["client_type"] = "confidential" if cfg["twitch"].get("client_secret") else "public"
        return
    public = public_client_id()
    if public and not cfg["twitch"].get("client_secret"):
        if cfg["twitch"].get("client_id") not in ("", public):
            # Eigene App ohne Secret (halb eingerichtet): Tallys App übernimmt.
            for acc in ("broadcaster", "chat_bot"):
                for f in ("access_token", "refresh_token", "token_expiry"):
                    cfg.get(acc, {})[f] = ""
        cfg["twitch"]["client_id"] = public
        cfg["twitch"]["client_type"] = "public"
    elif cfg["twitch"].get("client_secret"):
        cfg["twitch"]["client_type"] = "confidential"


def is_public_client(cfg: dict) -> bool:
    """Tallys öffentliche App: kein Secret, Anmeldung per PKCE, Refresh-Tokens
    laufen laut Twitch nach 30 Tagen ab."""
    return cfg.get("twitch", {}).get("client_type") == "public"


def save_config(cfg: dict) -> None:
    """Speichert die Config atomar."""
    with _lock:
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=4, ensure_ascii=False)
        os.replace(tmp, CONFIG_FILE)


# --- Status-Helfer -------------------------------------------------------

def service_account_path(cfg: dict) -> str:
    """Absoluter Pfad zur Service-Account-JSON."""
    name = cfg.get("sheets", {}).get("service_account_file") or "service_account.json"
    if os.path.isabs(name):
        return name
    return os.path.join(DATA_DIR, name)


def is_twitch_app_configured(cfg: dict) -> bool:
    t = cfg.get("twitch", {})
    return bool(t.get("client_id") and (t.get("client_secret") or t.get("client_type") == "public"))


def is_broadcaster_linked(cfg: dict) -> bool:
    b = cfg.get("broadcaster", {})
    return bool(b.get("access_token") and b.get("user_id"))


def is_chat_ready(cfg: dict) -> bool:
    if cfg.get("chat_bot", {}).get("use_broadcaster"):
        return is_broadcaster_linked(cfg)
    return bool(cfg.get("chat_bot", {}).get("access_token"))


def chat_send_account(cfg: dict) -> str:
    return "broadcaster" if cfg.get("chat_bot", {}).get("use_broadcaster") else "chat_bot"


def chat_scope_ok(cfg: dict) -> bool:
    """True, wenn das Konto, das in den Chat schreibt, den Scope 'user:write:chat'
    tatsächlich erteilt bekommen hat."""
    acc = cfg.get(chat_send_account(cfg), {})
    if not acc.get("access_token"):
        return False
    return "user:write:chat" in (acc.get("granted_scopes") or [])


def chat_read_scope_ok(cfg: dict) -> bool:
    """True, wenn das Chat-Konto den Chat lesen darf (für die Chat-Befehle)."""
    acc = cfg.get(chat_send_account(cfg), {})
    return bool(acc.get("access_token")) and "user:read:chat" in (acc.get("granted_scopes") or [])


def is_sheets_configured(cfg: dict) -> bool:
    s = cfg.get("sheets", {})
    return bool(s.get("spreadsheet_id") and os.path.exists(service_account_path(cfg)))


def is_sheets_verified(cfg: dict) -> bool:
    """Eingerichtet und mit dieser ID schon einmal erfolgreich getestet. Ältere
    Einrichtungen ohne Vermerk gelten als geprüft (sie liefen ja schon)."""
    s = cfg.get("sheets", {})
    if not is_sheets_configured(cfg):
        return False
    return s.get("verified_id", s.get("spreadsheet_id")) == s.get("spreadsheet_id")


def is_setup_complete(cfg: dict) -> bool:
    """Das Nötigste fürs Dashboard: Twitch-App und Streamer-Login. Vote-Liste,
    Belohnungen, Chat-Account und AI lassen sich danach im Dashboard einrichten
    (ob der Bot starten kann, prüft ``VoteBot.start_blocker``)."""
    return (is_twitch_app_configured(cfg) and is_broadcaster_linked(cfg)) or is_twitch_skipped(cfg)


def is_twitch_skipped(cfg: dict) -> bool:
    """Twitch bewusst übersprungen („nur Trophäen-Funktionen“): Dashboard ohne Twitch-Login.
    Votes, Chat und Belohnungen gehen dann nicht, Trophy-Tracker und Trophäenliste schon."""
    return bool(cfg.get("twitch_skipped")) and not is_broadcaster_linked(cfg)


def setup_status(cfg: dict) -> dict:
    """Pro-Schritt-Status für den Wizard/Dashboard."""
    return {
        "twitch_app": is_twitch_app_configured(cfg),
        "broadcaster": is_broadcaster_linked(cfg),
        "chat": is_chat_ready(cfg),
        "chat_scope": chat_scope_ok(cfg),
        "chat_read_scope": chat_read_scope_ok(cfg),
        "rewards": len(cfg.get("rewards", [])) > 0,
        "sheets": is_sheets_verified(cfg),
        "sheets_saved": is_sheets_configured(cfg),
        "openai": bool(cfg.get("openai", {}).get("api_key")),
        "complete": is_setup_complete(cfg),
        "twitch_skipped": is_twitch_skipped(cfg),
    }


def public_state(cfg: dict) -> dict:
    """Für das Frontend aufbereiteter Zustand - OHNE Secrets/Tokens.

    Secrets werden nur als Boolean ("gesetzt: ja/nein") offengelegt.
    """
    mode = app_mode()
    sheets_bundled = is_sheets_bundled()
    return {
        "schema_version": cfg.get("schema_version"),
        "redirect_uri": cfg.get("redirect_uri"),
        "mode": mode,
        "bundle": {
            "twitch": mode == "enduser",
            "sheets": sheets_bundled,
        },
        "twitch": {
            "client_id": cfg.get("twitch", {}).get("client_id", ""),
            "client_secret_set": bool(cfg.get("twitch", {}).get("client_secret")),
            "public": is_public_client(cfg),
        },
        "broadcaster": {
            "login": cfg.get("broadcaster", {}).get("login", ""),
            "display_name": cfg.get("broadcaster", {}).get("display_name", "")
                            or cfg.get("broadcaster", {}).get("login", ""),
            "user_id": cfg.get("broadcaster", {}).get("user_id", ""),
            "linked": is_broadcaster_linked(cfg),
        },
        "chat_bot": {
            "use_broadcaster": cfg.get("chat_bot", {}).get("use_broadcaster", True),
            "login": cfg.get("chat_bot", {}).get("login", ""),
            "linked": bool(cfg.get("chat_bot", {}).get("access_token")),
        },
        "rewards": cfg.get("rewards", []),
        "sheets": {
            "spreadsheet_id": cfg.get("sheets", {}).get("spreadsheet_id", ""),
            "worksheet_index": cfg.get("sheets", {}).get("worksheet_index", 0),
            "service_account_set": os.path.exists(service_account_path(cfg)),
            "service_account_email": read_service_account_email(cfg),
            "bundled": sheets_bundled,
        },
        "matching": cfg.get("matching", {}),
        "openai": {
            "model": cfg.get("openai", {}).get("model", "gpt-6-luna"),
            "api_key_set": bool(cfg.get("openai", {}).get("api_key")),
        },
        "manual_vote_user": cfg.get("manual_vote_user", "Dashboard"),
        "autostart_bot": cfg.get("autostart_bot", False),
        "random_vote": cfg.get("random_vote", {"min": 1, "max": 20, "curve": "medium"}),
        "refund_unmatched": cfg.get("refund_unmatched", True),
        "chat_commands": cfg.get("chat_commands", True),
        "update_check": cfg.get("update_check", True),
        "milestones": cfg.get("milestones", True),
        "psn": {
            "linked": bool(cfg.get("psn", {}).get("refresh_token") or cfg.get("psn", {}).get("npsso")),
            "login_online_id": cfg.get("psn", {}).get("login_online_id", ""),
        },
        "status": setup_status(cfg),
    }


# --- Token-Zeit-Helfer (von bot/twitch genutzt) --------------------------

def token_expiry_iso(expires_in: int) -> str:
    return (datetime.now() + timedelta(seconds=int(expires_in or 3600))).isoformat()
