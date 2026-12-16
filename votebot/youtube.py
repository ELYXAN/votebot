"""YouTube: Anmeldung über das eigene Google-Cloud-Projekt des Streamers,
Tageskontingent und Nachrichten in den Live-Chat.

Lesen kann Tally den YouTube-Chat schon mit einem API-Schlüssel (siehe
``livechat.py``). Zum *Schreiben* (Antworten auf Chat-Befehle) braucht es eine
Anmeldung mit dem YouTube-Konto (OAuth). Jeder Streamer legt dafür in seinem
Google-Cloud-Projekt einen OAuth-Client vom Typ „Desktop-App“ an und trägt
Client-ID und Client-Secret in Tally ein. Vorteil: Jeder hat sein eigenes
Tageskontingent, und Google muss keine gemeinsame App prüfen.

Kontingent: 10.000 Einheiten am Tag (Neustart um Mitternacht pazifischer Zeit).
Chat lesen kostet 5 Einheiten je Abfrage, eine Nachricht schreiben 50. Tally
hält ``READ_RESERVE`` Einheiten fürs Lesen zurück: Lieber keine Antwort mehr
als ein Chat, der mitten im Stream verstummt.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
import urllib.parse
from collections import deque
from datetime import datetime

import aiohttp

from . import config as cfg_mod
from .logging_setup import get_logger

log = get_logger("votebot.youtube")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/youtube/v3"
SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
CALLBACK_PATH = "/oauth/youtube"

DAILY_QUOTA = 10000
READ_RESERVE = 2000
COST = {"list": 5, "insert": 50, "small": 1}
MAX_MESSAGE = 200          # YouTube nimmt höchstens 200 Zeichen je Nachricht

DEFAULTS = {"client_id": "", "client_secret": "", "access_token": "", "refresh_token": "", "expires_at": 0,
            "channel_id": "", "channel_title": "", "commands": True}
CLIENT_ID_RE = re.compile(r"^[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com$")
TIMEOUT = aiohttp.ClientTimeout(total=20)

_refresh_lock = asyncio.Lock()
# Letzter Fehler, den nur der Streamer beheben kann (fürs Dashboard)
problem = ""
# Zuletzt von Tally geschriebene Nachrichten: (Zeit, Text), damit sie im
# Chat-Mitlesen nicht als Befehl gelten und im Overlay ausgeblendet werden können.
SENT: deque = deque(maxlen=50)


def redirect_uri() -> str:
    return f"http://{cfg_mod.WEB_HOST}:{cfg_mod.WEB_PORT}{CALLBACK_PATH}"


def settings(cfg: dict) -> dict:
    s = cfg.setdefault("youtube", {})
    for k, v in DEFAULTS.items():
        s.setdefault(k, v)
    return s


def is_configured(cfg: dict) -> bool:
    s = settings(cfg)
    return bool(s["client_id"] and s["client_secret"])


def is_connected(cfg: dict) -> bool:
    return bool(settings(cfg)["refresh_token"])


def set_app(cfg: dict, client_id: str, client_secret: str) -> None:
    """Client-ID/-Secret des eigenen OAuth-Clients übernehmen. Wirft ``ValueError``."""
    cid = (client_id or "").strip()
    sec = (client_secret or "").strip()
    s = settings(cfg)
    if not CLIENT_ID_RE.match(cid):
        raise ValueError("Die Client-ID endet auf „.apps.googleusercontent.com“. Bitte vollständig kopieren.")
    if sec and not re.fullmatch(r"[A-Za-z0-9_-]{20,60}", sec):
        raise ValueError("Das sieht nicht nach einem Client-Secret aus (meist beginnt es mit „GOCSPX-“).")
    if not sec and not s["client_secret"]:
        raise ValueError("Bitte auch das Client-Secret eintragen.")
    if cid != s["client_id"]:
        # Neue App: alte Anmeldung gilt nicht mehr
        s.update(access_token="", refresh_token="", expires_at=0)
    s["client_id"] = cid
    if sec:
        s["client_secret"] = sec


def public(cfg: dict) -> dict:
    s = settings(cfg)
    return {"client_id": s["client_id"], "client_secret_set": bool(s["client_secret"]),
            "configured": is_configured(cfg), "connected": is_connected(cfg),
            "channel_id": s["channel_id"], "channel_title": s["channel_title"], "commands": bool(s["commands"]),
            "redirect_uri": redirect_uri(), "problem": problem, "quota": quota.state()}


# --- OAuth --------------------------------------------------------------------------
def new_verifier() -> str:
    return secrets.token_urlsafe(64)[:96]


def build_auth_url(cfg: dict, state: str, verifier: str) -> str:
    from .twitch import pkce_challenge
    params = {
        "client_id": settings(cfg)["client_id"], "redirect_uri": redirect_uri(), "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": pkce_challenge(verifier), "code_challenge_method": "S256",
        "include_granted_scopes": "true",
    }
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


def _store_tokens(cfg: dict, body: dict) -> None:
    s = settings(cfg)
    s["access_token"] = body.get("access_token", "")
    if body.get("refresh_token"):
        s["refresh_token"] = body["refresh_token"]
    s["expires_at"] = time.time() + int(body.get("expires_in") or 3600)


async def exchange_code(session: aiohttp.ClientSession, cfg: dict, code: str, verifier: str) -> str:
    """Code gegen Tokens tauschen, eigenen Kanal holen. Gibt den Kanalnamen zurück."""
    global problem
    s = settings(cfg)
    data = {"code": code, "client_id": s["client_id"], "client_secret": s["client_secret"],
            "redirect_uri": redirect_uri(), "grant_type": "authorization_code", "code_verifier": verifier}
    async with session.post(TOKEN_URL, data=data, timeout=TIMEOUT) as r:
        body = await r.json(content_type=None)
        if r.status != 200:
            raise RuntimeError(body.get("error_description") or body.get("error") or f"HTTP {r.status}")
    if SCOPE not in str(body.get("scope", "")).split():
        raise RuntimeError("Die Berechtigung für YouTube wurde nicht erteilt. Bitte beim Anmelden alle Haken setzen.")
    if not body.get("refresh_token"):
        raise RuntimeError("Google hat keinen dauerhaften Zugang geliefert. Bitte Tally unter "
                           "myaccount.google.com/permissions entfernen und erneut anmelden.")
    _store_tokens(cfg, body)
    channel = await _own_channel(session, s["access_token"])
    if not channel:
        s.update(access_token="", refresh_token="", expires_at=0)
        raise RuntimeError("Zu diesem Google-Konto gibt es keinen YouTube-Kanal. "
                           "Bitte beim Anmelden den Kanal (bzw. das Brand-Konto) auswählen, auf dem du streamst.")
    s["channel_id"], s["channel_title"] = channel
    problem = ""
    cfg_mod.save_config(cfg)
    log.info("YouTube-Konto verbunden: %s.", s["channel_title"])
    return s["channel_title"]


async def _own_channel(session: aiohttp.ClientSession, token: str) -> tuple[str, str] | None:
    async with session.get(f"{API}/channels", params={"part": "snippet", "mine": "true"},
                           headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT) as r:
        body = await r.json(content_type=None)
    quota.add(COST["small"])
    items = body.get("items") or []
    if not items:
        return None
    return items[0]["id"], (items[0].get("snippet") or {}).get("title", "")


async def access_token(session: aiohttp.ClientSession, cfg: dict) -> str | None:
    """Gültiges Zugangs-Token (bei Bedarf erneuert) oder ``None``."""
    global problem
    s = settings(cfg)
    if not s["refresh_token"]:
        return None
    if s["access_token"] and time.time() < float(s["expires_at"] or 0) - 120:
        return s["access_token"]
    async with _refresh_lock:
        if s["access_token"] and time.time() < float(s["expires_at"] or 0) - 120:
            return s["access_token"]
        data = {"client_id": s["client_id"], "client_secret": s["client_secret"],
                "refresh_token": s["refresh_token"], "grant_type": "refresh_token"}
        try:
            async with session.post(TOKEN_URL, data=data, timeout=TIMEOUT) as r:
                body = await r.json(content_type=None)
                status = r.status
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.warning("YouTube-Anmeldung konnte nicht erneuert werden: %s", e)
            return None
        if status != 200:
            err = body.get("error", "")
            if err in ("invalid_grant", "unauthorized_client", "invalid_client"):
                problem = ("Die YouTube-Anmeldung ist abgelaufen oder wurde widerrufen. Bitte unter "
                           "Live-Chat → Quellen neu verbinden. Läuft dein Google-Projekt noch im Testmodus, "
                           "endet die Anmeldung nach 7 Tagen: Stelle es auf „In Produktion“.")
                s.update(access_token="", refresh_token="", expires_at=0)
                cfg_mod.save_config(cfg)
                log.warning("YouTube-Anmeldung ungültig (%s) - bitte neu verbinden.", err)
            else:
                log.warning("YouTube-Anmeldung konnte nicht erneuert werden: %s", body.get("error_description") or err)
            return None
        _store_tokens(cfg, body)
        problem = ""
        cfg_mod.save_config(cfg)
        return s["access_token"]


async def disconnect(session: aiohttp.ClientSession, cfg: dict) -> None:
    s = settings(cfg)
    token = s["refresh_token"] or s["access_token"]
    if token:
        try:
            async with session.post(REVOKE_URL, data={"token": token}, timeout=TIMEOUT):
                pass
        except Exception:  # noqa: BLE001
            pass   # Widerruf ist nett, aber nicht nötig
    s.update(access_token="", refresh_token="", expires_at=0, channel_id="", channel_title="")
    cfg_mod.save_config(cfg)
    log.info("YouTube-Konto getrennt.")


# --- Kontingent ---------------------------------------------------------------------
def _pacific_day() -> str:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001  (Windows ohne tzdata)
        return datetime.utcfromtimestamp(time.time() - 8 * 3600).strftime("%Y-%m-%d")


class Quota:
    """Geschätzter Verbrauch heute (YouTube nennt ihn nicht live, Tally zählt mit)."""

    def __init__(self, path: str | None = None) -> None:
        self._path = path
        self.day = ""
        self.used = 0
        self._loaded = False

    @property
    def path(self) -> str:
        return self._path or os.path.join(cfg_mod.DATA_DIR, "youtube_quota.json")

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            self.day, self.used = str(d.get("day", "")), int(d.get("used", 0))
        except (OSError, ValueError):
            pass

    def _roll(self) -> None:
        self._load()
        today = _pacific_day()
        if self.day != today:
            self.day, self.used = today, 0

    def add(self, units: int) -> None:
        self._roll()
        self.used += int(units)
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"day": self.day, "used": self.used}, f)
        except OSError:
            pass

    def exhausted(self) -> None:
        """YouTube meldet „Kontingent aufgebraucht“: Zähler auf voll setzen."""
        self._roll()
        if self.used < DAILY_QUOTA:
            self.add(DAILY_QUOTA - self.used)

    def can_send(self) -> bool:
        self._roll()
        return self.used + COST["insert"] <= DAILY_QUOTA - READ_RESERVE

    def state(self) -> dict:
        self._roll()
        return {"used": self.used, "limit": DAILY_QUOTA, "reserve": READ_RESERVE, "can_send": self.can_send()}


quota = Quota()


# --- Chat schreiben -------------------------------------------------------------------
def shorten(text: str, limit: int = MAX_MESSAGE) -> str:
    """Auf YouTubes Länge kürzen, möglichst an einer Trennstelle."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    for sep in (" · ", " | ", ", ", " "):
        i = cut.rfind(sep)
        if i > limit * 0.6:
            cut = cut[:i]
            break
    return cut.rstrip(" ·|,") + "…"


def is_own_echo(text: str, window: float = 90.0) -> bool:
    norm = " ".join(str(text or "").split())
    cutoff = time.time() - window
    return any(ts >= cutoff and msg == norm for ts, msg in SENT)


async def send_chat_message(session: aiohttp.ClientSession, cfg: dict, chat_id: str, text: str) -> bool:
    """Schreibt in den Live-Chat. ``False`` ohne Anmeldung, ohne laufenden Chat
    oder wenn das Kontingent fürs Schreiben aufgebraucht ist."""
    if not chat_id or not is_connected(cfg):
        return False
    if not quota.can_send():
        log.warning("YouTube: Antwort nicht gesendet, das Tageskontingent wird fürs Mitlesen gebraucht.")
        return False
    msg = shorten(text)
    payload = {"snippet": {"liveChatId": chat_id, "type": "textMessageEvent",
                           "textMessageDetails": {"messageText": msg}}}
    for attempt in (1, 2):
        token = await access_token(session, cfg)
        if not token:
            return False
        async with session.post(f"{API}/liveChat/messages", params={"part": "snippet"}, json=payload,
                                headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT) as r:
            body = await r.json(content_type=None)
            status = r.status
        quota.add(COST["insert"])
        if status == 200:
            SENT.append((time.time(), msg))
            return True
        reason = ((body.get("error") or {}).get("errors") or [{}])[0].get("reason", "")
        if status == 401 and attempt == 1:
            settings(cfg)["expires_at"] = 0     # Token neu holen und noch einmal versuchen
            continue
        if reason in ("quotaExceeded", "dailyLimitExceeded"):
            quota.exhausted()
        log.warning("YouTube-Nachricht nicht gesendet: %s", (body.get("error") or {}).get("message") or status)
        return False
    return False
