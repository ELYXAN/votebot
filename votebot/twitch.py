"""Twitch-API: OAuth (eine App), Token-Management, User-Lookup, Rewards-CRUD
und Chat-Nachrichten. Alle Aufrufe nutzen die eine konfigurierte ``client_id``.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any

import aiohttp

from . import config as cfg_mod
from .logging_setup import get_logger

log = get_logger("votebot.twitch")

AUTH_BASE = "https://id.twitch.tv/oauth2/authorize"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"

# Pro Account eine Sperre, damit ein Token nicht doppelt erneuert wird.
_refresh_locks: dict[str, asyncio.Lock] = {}
VALIDATE_URL = "https://id.twitch.tv/oauth2/validate"
HELIX = "https://api.twitch.tv/helix"

# Twitch verlangt, dass Apps ihre Tokens regelmäßig (mindestens stündlich)
# prüfen. Dabei fällt auch ein vorzeitig widerrufenes Token auf.
VALIDATE_INTERVAL = 3600.0
_last_validated: dict[str, float] = {}

# Lehnt Twitch das Client Secret ab, hilft kein Wiederholen im Sekundentakt:
# Mit demselben Secret wird erst nach dieser Pause erneut gefragt. Ein neu
# eingetragenes Secret wird sofort versucht.
SECRET_RETRY_INTERVAL = 300.0
_secret_rejected: dict[str, tuple[str, float]] = {}

# Probleme, die nur der Nutzer lösen kann (fürs Dashboard), je Schlüssel
# ``client_secret`` bzw. Account-Name: {"message", "action", "since"}.
auth_problems: dict[str, dict] = {}


def _set_problem(key: str, message: str, action: str) -> bool:
    """Merkt ein Anmeldeproblem. True, wenn es neu ist (dann laut loggen)."""
    new = key not in auth_problems
    if new:
        auth_problems[key] = {"message": message, "action": action, "since": time.time()}
    return new


def clear_problem(key: str) -> None:
    auth_problems.pop(key, None)
    if key == "client_secret":
        _secret_rejected.clear()


def problems_for_ui() -> list[dict]:
    return [dict(v, key=k) for k, v in auth_problems.items()]


def invalidate_access_token(cfg: dict, account: str) -> None:
    """Twitch hat das Access-Token abgelehnt (401), obwohl es laut Ablaufzeit
    noch gilt (z. B. widerrufen nach Passwortänderung). Als abgelaufen
    markieren, damit der nächste Aufruf es per Refresh-Token erneuert."""
    acc = cfg.get(account, {})
    if acc.get("token_expiry"):
        log.warning("Twitch hat das Token für %s abgelehnt - wird erneuert.", account)
        acc["token_expiry"] = ""
    _last_validated.pop(account, None)


class TwitchError(Exception):
    pass


# --- OAuth ---------------------------------------------------------------

def new_pkce_verifier() -> str:
    """Zufälliger code_verifier (43–128 Zeichen aus A-Z a-z 0-9 - . _ ~)."""
    return secrets.token_urlsafe(48)[:96]


def pkce_challenge(verifier: str) -> str:
    """S256: base64url(SHA-256(verifier)) ohne Padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_auth_url(cfg: dict, account: str, state: str, verifier: str = "") -> str:
    scopes = cfg[account]["scopes"]
    client_id = cfg["twitch"]["client_id"]
    redirect = cfg["redirect_uri"]
    return (
        f"{AUTH_BASE}?response_type=code"
        f"&client_id={client_id}"
        f"&redirect_uri={redirect}"
        f"&scope={scopes.replace(' ', '+')}"
        f"&state={state}"
        f"&force_verify=true"
        + (f"&code_challenge={pkce_challenge(verifier)}&code_challenge_method=S256" if verifier else "")
    )


async def exchange_code(session: aiohttp.ClientSession, cfg: dict, account: str, code: str,
                        verifier: str = "") -> dict:
    """Tauscht einen Authorization-Code gegen Tokens und speichert sie in cfg[account].

    Öffentliche App: kein Secret, stattdessen der PKCE-code_verifier."""
    data = {
        "client_id": cfg["twitch"]["client_id"],
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": cfg["redirect_uri"],
    }
    if cfg_mod.is_public_client(cfg):
        data["code_verifier"] = verifier
    else:
        data["client_secret"] = cfg["twitch"]["client_secret"]
        if verifier:
            data["code_verifier"] = verifier
    async with session.post(TOKEN_URL, data=data) as resp:
        body = await resp.json()
        if resp.status != 200:
            raise TwitchError(f"Token-Austausch fehlgeschlagen ({resp.status}): {body}")

    cfg[account]["access_token"] = body["access_token"]
    cfg[account]["refresh_token"] = body.get("refresh_token", "")
    cfg[account]["token_expiry"] = cfg_mod.token_expiry_iso(body.get("expires_in", 3600))
    # Tatsächlich erteilte Scopes festhalten (für Warnungen bei fehlenden Rechten).
    cfg[account]["granted_scopes"] = body.get("scope", [])

    # User-Info direkt mitziehen (user_id + login).
    info = await get_user_info(session, cfg, body["access_token"])
    if info:
        cfg[account]["user_id"] = info["id"]
        cfg[account]["login"] = info["login"]
        cfg[account]["display_name"] = info.get("display_name") or info["login"]

    cfg_mod.save_config(cfg)
    _last_validated[account] = time.time()
    clear_problem(account)
    clear_problem("client_secret")  # Austausch klappte -> Secret ist gültig
    log.info("Account '%s' erfolgreich verknüpft (%s).", account, cfg[account].get("login", "?"))
    return body


def check_token_validity(cfg: dict, account: str) -> bool:
    acc = cfg.get(account, {})
    if not acc.get("access_token") or not acc.get("token_expiry"):
        return False
    try:
        expiry_str = acc["token_expiry"]
        if expiry_str.endswith("Z"):
            expiry_str = expiry_str[:-1] + "+00:00"
        expiry = datetime.fromisoformat(expiry_str)
        now = datetime.now(expiry.tzinfo)
        return now < (expiry - timedelta(seconds=60))
    except (ValueError, TypeError) as e:
        log.warning("Konnte Token-Ablauf für %s nicht parsen: %s", account, e)
        return False


async def refresh_token(session: aiohttp.ClientSession, cfg: dict, account: str) -> bool:
    rt = cfg.get(account, {}).get("refresh_token")
    if not rt:
        return False
    secret = cfg["twitch"]["client_secret"]
    rejected = _secret_rejected.get(account)
    if rejected and rejected[0] == secret and time.time() - rejected[1] < SECRET_RETRY_INTERVAL:
        return False  # gleiches, bereits abgelehntes Secret: noch nicht erneut fragen
    data = {
        "grant_type": "refresh_token",
        "refresh_token": rt,
        "client_id": cfg["twitch"]["client_id"],
    }
    if not cfg_mod.is_public_client(cfg):
        data["client_secret"] = secret
    try:
        async with session.post(TOKEN_URL, data=data) as resp:
            text = await resp.text()
            if resp.status == 200:
                body = await _json(text)
                cfg[account]["access_token"] = body["access_token"]
                if body.get("refresh_token"):
                    cfg[account]["refresh_token"] = body["refresh_token"]
                cfg[account]["token_expiry"] = cfg_mod.token_expiry_iso(body.get("expires_in", 3600))
                cfg_mod.save_config(cfg)
                _last_validated[account] = time.time()
                clear_problem(account)
                clear_problem("client_secret")
                log.info("Token für %s erneuert.", account)
                return True
            lowered = text.lower()
            if "invalid client" in lowered and not cfg_mod.is_public_client(cfg):
                # "invalid client secret" (403) bzw. "invalid client" (400):
                # Die App-Zugangsdaten stimmen nicht mehr, meist weil in der
                # Twitch-Entwicklerkonsole ein neues Secret erzeugt wurde.
                # Die Tokens bleiben erhalten, ein neues Secret genügt oft.
                _secret_rejected[account] = (secret, time.time())
                what = "Client Secret" if "secret" in lowered else "Client-ID"
                if _set_problem(
                    "client_secret",
                    f"Twitch lehnt das {what} der Twitch-App ab. Wurde in der Twitch-"
                    "Entwicklerkonsole ein neues Secret erzeugt? Dann gilt das alte nicht mehr.",
                    "Einrichtung → Schritt 1 „Twitch-App“: unter dev.twitch.tv/console bei deiner "
                    "App „Neues Secret“ erzeugen und hier eintragen.",
                ):
                    log.error("Twitch lehnt das %s ab (%s) - Token kann nicht erneuert werden. "
                              "Bitte in der Einrichtung ein neues Secret eintragen. "
                              "Nächster Versuch mit diesem Secret in %d Minuten.",
                              what, resp.status, SECRET_RETRY_INTERVAL // 60)
            elif resp.status in (400, 401) and "invalid refresh token" in lowered:
                log.warning("Refresh-Token für %s ungültig - erneute Anmeldung nötig.", account)
                cfg[account]["access_token"] = ""
                cfg[account]["refresh_token"] = ""
                cfg[account]["token_expiry"] = ""
                cfg_mod.save_config(cfg)
                label = "Streamer" if account == "broadcaster" else "Chat-Bot"
                why = (" Bei Tallys Twitch-App passiert das, wenn Tally länger als 30 Tage nicht lief."
                       if cfg_mod.is_public_client(cfg) else "")
                _set_problem(
                    account,
                    f"Die Twitch-Anmeldung ({label}) ist abgelaufen oder wurde widerrufen.{why}",
                    "Einrichtung → Schritt „" + label + "“: Account neu anmelden.",
                )
            else:
                log.error("Token-Refresh für %s fehlgeschlagen (%s): %s", account, resp.status, text)
            return False
    except Exception as e:
        log.error("Ausnahme beim Token-Refresh für %s: %s", account, e)
        return False


async def ensure_valid_token(session: aiohttp.ClientSession, cfg: dict, account: str) -> bool:
    """Stellt ein gültiges Token sicher (prüfen + ggf. refreshen). Kein Browser-Flow.

    Mehrere Tasks (Listener, Chat, Redemption) können gleichzeitig hier ankommen.
    Die Sperre sorgt dafür, dass ein abgelaufenes Token nur einmal erneuert wird."""
    if check_token_validity(cfg, account) and not _validation_due(account):
        return True
    lock = _refresh_locks.setdefault(account, asyncio.Lock())
    async with lock:
        if check_token_validity(cfg, account):  # ein anderer Task war schneller
            if not _validation_due(account):
                return True
            if await _validate(session, cfg, account):
                return True
            invalidate_access_token(cfg, account)
        if cfg.get(account, {}).get("refresh_token"):
            return await refresh_token(session, cfg, account)
    return False


def _validation_due(account: str) -> bool:
    return time.time() - _last_validated.get(account, 0.0) > VALIDATE_INTERVAL


async def _validate(session: aiohttp.ClientSession, cfg: dict, account: str) -> bool:
    """Fragt Twitch, ob das Access-Token noch gilt. Nur ein klares 401 zählt
    als ungültig; bei Netzwerkfehlern wird das Token weiter genutzt."""
    token = cfg.get(account, {}).get("access_token", "")
    try:
        async with session.get(VALIDATE_URL, headers={"Authorization": f"OAuth {token}"}) as resp:
            if resp.status == 401:
                return False
    except Exception as e:  # noqa: BLE001
        log.warning("Token-Prüfung für %s nicht möglich (%s) - versuche es später erneut.", account, e)
    _last_validated[account] = time.time()
    return True


# --- User / Broadcaster --------------------------------------------------

async def get_user_info(session: aiohttp.ClientSession, cfg: dict, access_token: str) -> dict | None:
    headers = {
        "Client-Id": cfg["twitch"]["client_id"],
        "Authorization": f"Bearer {access_token}",
    }
    async with session.get(f"{HELIX}/users", headers=headers) as resp:
        if resp.status != 200:
            log.error("Konnte User-Info nicht laden (%s): %s", resp.status, await resp.text())
            return None
        data = await resp.json()
        users = data.get("data", [])
        return users[0] if users else None


# --- Chat-Senden ---------------------------------------------------------

def _chat_account(cfg: dict) -> str:
    return "broadcaster" if cfg.get("chat_bot", {}).get("use_broadcaster") else "chat_bot"


# Zuletzt von Tally gesendete Chat-Nachrichten (Zeit, Text) - der Live-Chat
# erkennt daran Tallys eigene Meldungen und kann sie ausblenden.
SENT_MESSAGES: deque = deque(maxlen=50)


# --- Takt für Chat-Nachrichten ---------------------------------------------
# Twitch verwirft Nachrichten, die zu schnell kommen (429 „sending messages too
# quickly“): ein Chat-Bot ohne Moderator-Rechte darf etwa 20 Nachrichten in 30
# Sekunden schicken und nicht mehr als ungefähr eine pro Sekunde. Das passiert,
# wenn viele Zuschauer gleichzeitig etwas auslösen (z. B. mehrere !psn link).
# Deshalb gehen alle Nachrichten nacheinander raus, mit Abstand und unter der
# Grenze; was warten muss, wartet, statt verloren zu gehen.
CHAT_WINDOW = 30.0
CHAT_LIMIT = {"broadcaster": 90, "bot": 18}        # je CHAT_WINDOW, mit Luft unter Twitchs Grenze
CHAT_GAP = {"broadcaster": 0.35, "bot": 1.1}       # Sekunden zwischen zwei Nachrichten
CHAT_MAX_WAIT = 120.0      # länger wartende Nachrichten sind veraltet und werden verworfen
CHAT_RETRY_AFTER = 2.0     # nach einer 429 so lange warten und einmal neu senden


class ChatPacer:
    """Gibt Chat-Nachrichten im erlaubten Takt frei (eine nach der anderen)."""

    def __init__(self, clock=time.monotonic, sleep=asyncio.sleep) -> None:
        self.clock, self.sleep = clock, sleep
        self.sent: deque[float] = deque()
        self.waiting = 0
        self._lock: asyncio.Lock | None = None
        self._loop = None

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._loop is not loop:
            self._lock, self._loop = asyncio.Lock(), loop
        return self._lock

    def delay(self, kind: str) -> float:
        """Wie lange die nächste Nachricht noch warten muss."""
        now = self.clock()
        while self.sent and now - self.sent[0] >= CHAT_WINDOW:
            self.sent.popleft()
        wait = 0.0
        if self.sent:
            wait = max(wait, self.sent[-1] + CHAT_GAP[kind] - now)
        if len(self.sent) >= CHAT_LIMIT[kind]:
            wait = max(wait, self.sent[-CHAT_LIMIT[kind]] + CHAT_WINDOW - now)
        return max(0.0, wait)

    async def acquire(self, kind: str) -> float:
        """Wartet auf den nächsten freien Platz und hält ihn (danach ``release``).
        Gibt die gesamte Wartezeit zurück."""
        start = self.clock()
        self.waiting += 1
        try:
            await self._get_lock().acquire()
        finally:
            self.waiting -= 1
        d = self.delay(kind)
        if d > 0:
            if self.waiting:
                log.debug("Chat: Nachricht wartet %.1f s auf Twitchs Takt (%d weitere warten).", d, self.waiting)
            await self.sleep(d)
        return self.clock() - start

    def release(self, sent: bool) -> None:
        if sent:
            self.sent.append(self.clock())
        if self._lock is not None and self._lock.locked():
            self._lock.release()


CHAT_PACER = ChatPacer()


async def send_chat_message(session: aiohttp.ClientSession, cfg: dict, message: str,
                            _retry: bool = True, reply_to: str | None = None) -> bool:
    """Schreibt ``message`` in den Chat; mit ``reply_to`` (Nachrichten-ID) als
    Antwort auf diese Nachricht. Alle Nachrichten laufen durch ``CHAT_PACER``."""
    account = _chat_account(cfg)
    if not await ensure_valid_token(session, cfg, account):
        log.error("Chat-Token (%s) ungültig - Nachricht nicht gesendet.", account)
        return False

    sender_id = cfg[account].get("user_id")
    if not sender_id:
        info = await get_user_info(session, cfg, cfg[account]["access_token"])
        if info:
            sender_id = info["id"]
            cfg[account]["user_id"] = sender_id
            cfg_mod.save_config(cfg)

    if not sender_id:
        log.error("Keine Sender-User-ID für Chat ermittelbar.")
        return False

    kind = "broadcaster" if sender_id == cfg["broadcaster"].get("user_id") else "bot"
    waited = await CHAT_PACER.acquire(kind)
    status, text = 0, ""
    try:
        if waited > CHAT_MAX_WAIT:
            log.warning("Chat: Nachricht nach %d s Wartezeit verworfen (zu viel los): %s", waited, message[:80])
            return False
        status, text = await _post_chat(session, cfg, account, sender_id, message, reply_to)
        if status == 429:
            log.info("Chat: Twitch bremst (zu schnell) - neuer Versuch in %.0f s.", CHAT_RETRY_AFTER)
            await CHAT_PACER.sleep(CHAT_RETRY_AFTER)
            status, text = await _post_chat(session, cfg, account, sender_id, message, reply_to)
    finally:
        CHAT_PACER.release(status != 0)      # jeder Versuch bei Twitch zählt für den Takt

    if status == 200:
        return text == "sent"
    if status == 401 and _retry and "scope" not in text.lower():
        invalidate_access_token(cfg, account)
        return await send_chat_message(session, cfg, message, _retry=False, reply_to=reply_to)
    if "user:write:chat" in text or "Missing scope" in text:
        log.error(
            "Chat-Senden fehlgeschlagen: dem sendenden Account fehlt die Chat-Berechtigung. "
            "Bitte in der Einrichtung den Account unter 'Chat-Benachrichtigungen' NEU anmelden."
        )
    else:
        log.error("Chat-Senden fehlgeschlagen (%s): %s", status, text)
    return False


async def _post_chat(session, cfg, account, sender_id, message, reply_to) -> tuple[int, str]:
    """Ein Sendeversuch. (200, "sent"/"dropped") oder (Status, Fehlertext)."""
    headers = {
        "Authorization": f"Bearer {cfg[account]['access_token']}",
        "Client-Id": cfg["twitch"]["client_id"],
        "Content-Type": "application/json",
    }
    payload = {
        "broadcaster_id": cfg["broadcaster"]["user_id"],
        "sender_id": sender_id,
        "message": message[:500],  # Twitch-Grenze
    }
    if reply_to:
        payload["reply_parent_message_id"] = reply_to
    async with session.post(f"{HELIX}/chat/messages", headers=headers, json=payload) as resp:
        if resp.status == 200:
            body = await resp.json()
            data = body.get("data", [{}])[0]
            if data.get("is_sent"):
                log.info("Chat: %s", message)
                SENT_MESSAGES.append((time.time(), message[:500]))
                return 200, "sent"
            log.warning("Chat-Nachricht abgelehnt: %s", data.get("drop_reason"))
            return 200, "dropped"
        return resp.status, await resp.text()


# --- Channel Point Rewards ----------------------------------------------

async def get_custom_rewards(session: aiohttp.ClientSession, cfg: dict, only_manageable: bool = True) -> list[dict]:
    if not await ensure_valid_token(session, cfg, "broadcaster"):
        raise TwitchError("Broadcaster-Token ungültig.")
    headers = _broadcaster_headers(cfg)
    params = {
        "broadcaster_id": cfg["broadcaster"]["user_id"],
        "only_manageable_rewards": "true" if only_manageable else "false",
    }
    async with session.get(f"{HELIX}/channel_points/custom_rewards", headers=headers, params=params) as resp:
        if resp.status == 401:
            invalidate_access_token(cfg, "broadcaster")
        if resp.status != 200:
            raise TwitchError(f"Rewards laden fehlgeschlagen ({resp.status}): {await resp.text()}")
        return (await resp.json()).get("data", [])


async def get_stream(session: aiohttp.ClientSession, cfg: dict) -> dict | None:
    """Läuft der Stream des Broadcasters gerade? Gibt die Stream-Daten zurück
    (Titel, Kategorie, ``started_at``) oder None, wenn offline."""
    if not await ensure_valid_token(session, cfg, "broadcaster"):
        raise TwitchError("Broadcaster-Token ungültig.")
    params = {"user_id": cfg["broadcaster"]["user_id"], "type": "live"}
    async with session.get(f"{HELIX}/streams", headers=_broadcaster_headers(cfg), params=params) as resp:
        if resp.status == 401:
            invalidate_access_token(cfg, "broadcaster")
        if resp.status != 200:
            raise TwitchError(f"Stream-Status nicht abrufbar ({resp.status}).")
        data = (await resp.json()).get("data") or []
    return data[0] if data else None


async def get_foreign_rewards(session: aiohttp.ClientSession, cfg: dict) -> list[dict]:
    """Belohnungen auf dem Kanal, die Tally nicht verwalten kann: von Hand im
    Twitch-Dashboard oder mit einer anderen Anwendung (andere Client-ID) angelegt.
    Twitch lässt nur die Anwendung, die eine Belohnung angelegt hat, deren
    Einlösungen abhaken oder erstatten."""
    every = await get_custom_rewards(session, cfg, only_manageable=False)
    mine = {r["id"] for r in await get_custom_rewards(session, cfg, only_manageable=True)}
    return [r for r in every if r["id"] not in mine]


# Einlöse-Grenzen für Belohnungen: Wie oft darf sie pro Stream eingelöst werden?
# Gespeichert als {"stream": n, "user": n}; 0 = unbegrenzt. Beides geht zusammen
# (z. B. 20× pro Stream, davon je Zuschauer höchstens 2×), genau wie auf Twitch.
# Ältere Einträge hatten feste Stufen (``LEGACY_LIMITS``) und werden umgerechnet.
LEGACY_LIMITS = {"none": (0, 0), "stream": (1, 0), "user_stream": (0, 1)}
LIMIT_MAX = 100_000
REDEEM_LIMITS = {"none": "beliebig oft", "stream": "1× pro Stream (insgesamt)",
                 "user_stream": "1× pro Zuschauer und Stream"}     # nur noch für alte Einträge


def normalize_limit(limit) -> dict:
    """Grenze in die Form {"stream": n, "user": n} bringen. Wirft ``ValueError``."""
    if limit is None or limit == "":
        return {"stream": 0, "user": 0}
    if isinstance(limit, str):
        if limit not in LEGACY_LIMITS:
            raise ValueError(f"Unbekannte Einlöse-Grenze '{limit}'.")
        st, us = LEGACY_LIMITS[limit]
        return {"stream": st, "user": us}
    if not isinstance(limit, dict):
        raise ValueError("Ungültige Einlöse-Grenze.")
    out = {}
    for key in ("stream", "user"):
        raw = limit.get(key)
        try:
            n = int(raw) if raw not in (None, "") else 0
        except (TypeError, ValueError) as e:
            raise ValueError("Die Einlöse-Grenze muss eine ganze Zahl sein.") from e
        if n < 0 or n > LIMIT_MAX:
            raise ValueError(f"Die Einlöse-Grenze muss zwischen 1 und {LIMIT_MAX:,} liegen "
                             "(leer = unbegrenzt).".replace(",", "."))
        out[key] = n
    if out["stream"] and out["user"] > out["stream"]:
        raise ValueError("Pro Zuschauer kann nicht mehr gehen als pro Stream insgesamt.")
    return out


def limit_text(limit) -> str:
    """Grenze als Text, z. B. „höchstens 5× pro Stream, je Zuschauer 1×“."""
    try:
        lim = normalize_limit(limit)
    except ValueError:
        return "beliebig oft"
    st, us = lim["stream"], lim["user"]
    if st and us:
        return f"höchstens {st}× pro Stream, je Zuschauer {us}×"
    if st:
        return f"höchstens {st}× pro Stream (insgesamt)"
    if us:
        return f"{us}× pro Zuschauer und Stream"
    return "beliebig oft"


def limit_fields(limit) -> dict:
    """Twitch-Felder für eine Grenze. Wirft ``ValueError``."""
    lim = normalize_limit(limit)
    fields = {"is_max_per_stream_enabled": bool(lim["stream"]),
              "is_max_per_user_per_stream_enabled": bool(lim["user"])}
    if lim["stream"]:
        fields["max_per_stream"] = lim["stream"]
    if lim["user"]:
        fields["max_per_user_per_stream"] = lim["user"]
    return fields


def limit_of(reward: dict) -> dict:
    """Grenze einer Twitch-Belohnung (Antwort der Helix-API)."""
    st = reward.get("max_per_stream_setting") or {}
    us = reward.get("max_per_user_per_stream_setting") or {}
    return {"stream": int(st.get("max_per_stream") or 0) if st.get("is_enabled") else 0,
            "user": int(us.get("max_per_user_per_stream") or 0) if us.get("is_enabled") else 0}


async def update_reward(session: aiohttp.ClientSession, cfg: dict, reward_id: str, fields: dict) -> dict:
    """Ändert Felder einer (von Tally angelegten) Belohnung, z. B. ``is_enabled``."""
    if not await ensure_valid_token(session, cfg, "broadcaster"):
        raise TwitchError("Broadcaster-Token ungültig.")
    params = {"broadcaster_id": cfg["broadcaster"]["user_id"], "id": reward_id}
    async with session.patch(f"{HELIX}/channel_points/custom_rewards",
                             headers=_broadcaster_headers(cfg, json=True), params=params, json=fields) as resp:
        text = await resp.text()
        if resp.status == 200:
            return (await _json(text)).get("data", [{}])[0]
        if resp.status == 401:
            invalidate_access_token(cfg, "broadcaster")
        if resp.status == 403:
            raise TwitchError("Diese Belohnung wurde nicht von Tally angelegt und kann nur auf Twitch geändert werden.")
        if resp.status == 404:
            raise TwitchError("Die Belohnung gibt es auf Twitch nicht mehr.")
        raise TwitchError(f"Belohnung ändern fehlgeschlagen ({resp.status}): {text}")


async def update_reward_limit(session: aiohttp.ClientSession, cfg: dict, reward_id: str, limit) -> dict:
    """Ändert die Einlöse-Grenze einer (von Tally angelegten) Belohnung."""
    reward = await update_reward(session, cfg, reward_id, limit_fields(limit))
    log.info("Einlöse-Grenze von Reward %s: %s.", reward_id, limit_text(limit))
    return reward


async def create_custom_reward(
    session: aiohttp.ClientSession,
    cfg: dict,
    title: str,
    cost: int,
    prompt: str = "",
    require_input: bool = True,
    limit=None,
    enabled: bool = True,
) -> dict:
    """Legt einen Reward an. Existiert bereits einer mit gleichem Titel, wird
    dieser zurückgegeben (keine Dublette). ``enabled=False`` legt ihn
    ausgeblendet an (Zuschauer sehen ihn erst nach dem Einblenden)."""
    if not await ensure_valid_token(session, cfg, "broadcaster"):
        raise TwitchError("Broadcaster-Token ungültig.")

    # Dublette vermeiden.
    try:
        existing = await get_custom_rewards(session, cfg, only_manageable=True)
        for r in existing:
            if r.get("title", "").strip().lower() == title.strip().lower():
                log.info("Reward '%s' existiert bereits - wird wiederverwendet.", title)
                if limit_of(r) != normalize_limit(limit):
                    r = await update_reward_limit(session, cfg, r["id"], limit)
                return r
    except TwitchError:
        pass

    headers = _broadcaster_headers(cfg, json=True)
    params = {"broadcaster_id": cfg["broadcaster"]["user_id"]}
    payload = {
        "title": title,
        "cost": int(cost),
        "prompt": prompt,
        "is_user_input_required": require_input,
        "is_enabled": bool(enabled),
        **limit_fields(limit),
    }
    async with session.post(
        f"{HELIX}/channel_points/custom_rewards", headers=headers, params=params, json=payload
    ) as resp:
        text = await resp.text()
        if resp.status in (200, 201):
            reward = (await _json(text)).get("data", [{}])[0]
            log.info("Reward '%s' angelegt (Kosten: %s, %s).", title, cost, limit_text(limit))
            return reward
        if resp.status == 400 and "CREATE_CUSTOM_REWARD_DUPLICATE_REWARD" in text:
            raise TwitchError(
                f"Auf deinem Kanal gibt es schon eine Belohnung „{title}“, die nicht mit Tally angelegt "
                "wurde. Tally kann sie nicht nutzen. Benenne sie auf Twitch um oder lösche sie, "
                "oder wähle hier einen anderen Namen.")
        if resp.status == 403:
            raise TwitchError(
                "Reward anlegen verweigert (403). Channel Points erfordern Affiliate/Partner-Status."
            )
        raise TwitchError(f"Reward anlegen fehlgeschlagen ({resp.status}): {text}")


async def delete_custom_reward(session: aiohttp.ClientSession, cfg: dict, reward_id: str) -> bool:
    if not await ensure_valid_token(session, cfg, "broadcaster"):
        raise TwitchError("Broadcaster-Token ungültig.")
    headers = _broadcaster_headers(cfg)
    params = {"broadcaster_id": cfg["broadcaster"]["user_id"], "id": reward_id}
    async with session.delete(
        f"{HELIX}/channel_points/custom_rewards", headers=headers, params=params
    ) as resp:
        if resp.status in (200, 204):
            return True
        log.warning("Reward löschen fehlgeschlagen (%s): %s", resp.status, await resp.text())
        return False


async def get_redemptions(
    session: aiohttp.ClientSession, cfg: dict, reward_id: str, status: str = "UNFULFILLED"
) -> list[dict]:
    """Offene Einlösungen einer Belohnung. Twitch liefert höchstens 50 auf einmal,
    die ältesten zuerst. Ist die Seite voll (Rückstau, z. B. nach einem Ausfall),
    zusätzlich die 50 neuesten holen, damit neue Votes nicht unsichtbar bleiben."""
    data = await _redemptions_page(session, cfg, reward_id, status, "OLDEST")
    if len(data) >= REDEMPTIONS_PAGE:
        seen = {d.get("id") for d in data}
        data += [d for d in await _redemptions_page(session, cfg, reward_id, status, "NEWEST")
                 if d.get("id") not in seen]
    return data


REDEMPTIONS_PAGE = 50


async def _redemptions_page(session, cfg: dict, reward_id: str, status: str, sort: str) -> list[dict]:
    headers = _broadcaster_headers(cfg)
    params = {
        "broadcaster_id": cfg["broadcaster"]["user_id"],
        "reward_id": reward_id,
        "status": status,
        "sort": sort,
        "first": str(REDEMPTIONS_PAGE),
    }
    async with session.get(
        f"{HELIX}/channel_points/custom_rewards/redemptions", headers=headers, params=params
    ) as resp:
        if resp.status == 200:
            return (await resp.json()).get("data", [])
        if resp.status == 401:
            invalidate_access_token(cfg, "broadcaster")
            raise TwitchError("401")
        if resp.status == 403:
            log.error("Redemptions lesen verweigert (403) für Reward %s - falsche client_id?", reward_id)
            return []
        log.error("Redemptions lesen fehlgeschlagen (%s): %s", resp.status, await resp.text())
        return []


# --- EventSub (Push per WebSocket) ----------------------------------------

EVENTSUB_WS_URL = "wss://eventsub.wss.twitch.tv/ws"
REDEMPTION_ADD = "channel.channel_points_custom_reward_redemption.add"


CHAT_MESSAGE = "channel.chat.message"
# Subs, Resubs, verschenkte Subs usw. als Chat-Meldung (für die Event-Warteschlange)
CHAT_NOTIFICATION = "channel.chat.notification"


class MissingScopeError(TwitchError):
    """Dem Token fehlt die nötige Berechtigung (Account neu anmelden)."""


async def eventsub_subscribe(
    session: aiohttp.ClientSession, cfg: dict, account: str, sub_type: str,
    condition: dict, ws_session_id: str,
) -> None:
    """Abonniert ``sub_type`` für die WebSocket-Sitzung ``ws_session_id`` mit
    dem Token von ``account``. Wirft ``MissingScopeError``, wenn die
    Berechtigung fehlt, sonst ``TwitchError`` bei Fehlschlag."""
    payload = {
        "type": sub_type,
        "version": "1",
        "condition": condition,
        "transport": {"method": "websocket", "session_id": ws_session_id},
    }
    headers = {
        "Client-Id": cfg["twitch"]["client_id"],
        "Authorization": f"Bearer {cfg[account]['access_token']}",
        "Content-Type": "application/json",
    }
    async with session.post(f"{HELIX}/eventsub/subscriptions", headers=headers, json=payload) as resp:
        if resp.status in (200, 202, 409):  # 409 = Abo besteht bereits
            return
        text = await resp.text()
        if resp.status == 401:
            invalidate_access_token(cfg, account)
        if resp.status == 403:
            raise MissingScopeError(f"Berechtigung fehlt ({text})")
        raise TwitchError(f"EventSub-Abo fehlgeschlagen ({resp.status}): {text}")


async def eventsub_subscribe_redemptions(
    session: aiohttp.ClientSession, cfg: dict, ws_session_id: str
) -> None:
    """Abonniert neue Kanalpunkte-Einlösungen des Broadcasters. Ein Abo deckt
    alle Belohnungen ab; gefiltert wird im Bot."""
    await eventsub_subscribe(session, cfg, "broadcaster", REDEMPTION_ADD,
                             {"broadcaster_user_id": cfg["broadcaster"]["user_id"]}, ws_session_id)


async def eventsub_subscribe_chat(
    session: aiohttp.ClientSession, cfg: dict, account: str, ws_session_id: str
) -> None:
    """Abonniert die Chat-Nachrichten im Kanal des Broadcasters, gelesen als
    ``account`` (das Konto, das auch in den Chat schreibt). Braucht dort
    den Scope ``user:read:chat``."""
    await eventsub_subscribe(session, cfg, account, CHAT_MESSAGE, {
        "broadcaster_user_id": cfg["broadcaster"]["user_id"],
        "user_id": cfg[account]["user_id"],
    }, ws_session_id)


async def eventsub_subscribe_chat_events(
    session: aiohttp.ClientSession, cfg: dict, ws_session_id: str, messages: bool = False
) -> None:
    """Für die Event-Warteschlange: Sub-Meldungen im Kanal, gelesen mit dem
    Broadcaster-Konto (Scope ``user:read:chat``). ``messages``: zusätzlich die
    Chat-Nachrichten (für Bits), falls die nicht schon für die Befehle abonniert sind."""
    cond = {"broadcaster_user_id": cfg["broadcaster"]["user_id"],
            "user_id": cfg["broadcaster"]["user_id"]}
    await eventsub_subscribe(session, cfg, "broadcaster", CHAT_NOTIFICATION, cond, ws_session_id)
    if messages:
        await eventsub_subscribe(session, cfg, "broadcaster", CHAT_MESSAGE, cond, ws_session_id)


async def fulfill_redemption(session: aiohttp.ClientSession, cfg: dict,
                             reward_id: str, redemption_id: str) -> bool:
    """Markiert eine Einlösung als erledigt (Punkte bleiben abgezogen)."""
    return await update_redemption(session, cfg, reward_id, redemption_id, "FULFILLED")


async def cancel_redemption(session: aiohttp.ClientSession, cfg: dict,
                            reward_id: str, redemption_id: str) -> bool:
    """Storniert eine Einlösung: Twitch gibt dem Zuschauer die Kanalpunkte zurück."""
    return await update_redemption(session, cfg, reward_id, redemption_id, "CANCELED")


async def update_redemption(
    session: aiohttp.ClientSession, cfg: dict, reward_id: str, redemption_id: str,
    status: str, _retry: bool = True,
) -> bool:
    headers = _broadcaster_headers(cfg, json=True)
    params = {
        "broadcaster_id": cfg["broadcaster"]["user_id"],
        "reward_id": reward_id,
        "id": redemption_id,
    }
    async with session.patch(
        f"{HELIX}/channel_points/custom_rewards/redemptions",
        headers=headers,
        params=params,
        json={"status": status},
    ) as resp:
        text = await resp.text()
        if resp.status == 200:
            log.info("Redemption %s als %s markiert.", redemption_id, status)
            return True
        if resp.status == 400 and "already" in text.lower():
            return True
        if resp.status == 401 and _retry:
            invalidate_access_token(cfg, "broadcaster")
            if await ensure_valid_token(session, cfg, "broadcaster"):
                return await update_redemption(session, cfg, reward_id, redemption_id, status, _retry=False)
        log.error("Redemption %s auf %s setzen fehlgeschlagen (%s): %s",
                  redemption_id, status, resp.status, text)
        return False


# --- intern --------------------------------------------------------------

async def get_chat_badges(session: aiohttp.ClientSession, cfg: dict, broadcaster_id: str | None = None) -> dict:
    """Chat-Badges als ``{"set_id/version": {"url", "title"}}`` - global oder die
    eigenen des Kanals (Abo-, Bits-Badges). Leeres Ergebnis, wenn kein Zugang."""
    if not cfg.get("twitch", {}).get("client_id") or not await ensure_valid_token(session, cfg, "broadcaster"):
        return {}
    url = f"{HELIX}/chat/badges" + ("" if broadcaster_id else "/global")
    params = {"broadcaster_id": broadcaster_id} if broadcaster_id else None
    async with session.get(url, headers=_broadcaster_headers(cfg), params=params) as resp:
        if resp.status != 200:
            return {}
        data = await resp.json(content_type=None)
    out: dict = {}
    for badge_set in data.get("data") or []:
        for v in badge_set.get("versions") or []:
            out[f"{badge_set.get('set_id')}/{v.get('id')}"] = {
                "url": v.get("image_url_2x") or v.get("image_url_1x") or "",
                "title": v.get("title") or badge_set.get("set_id", ""),
            }
    return out


def _broadcaster_headers(cfg: dict, json: bool = False) -> dict:
    h = {
        "Client-Id": cfg["twitch"]["client_id"],
        "Authorization": f"Bearer {cfg['broadcaster']['access_token']}",
    }
    if json:
        h["Content-Type"] = "application/json"
    return h


async def _json(text: str) -> dict:
    import json as _j

    return _j.loads(text) if text else {}
