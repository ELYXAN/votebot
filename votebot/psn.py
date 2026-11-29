"""PlayStation Network: Anmeldung und die Trophäen-Abfragen für den Trophy-Tracker.

Sony bietet keine offizielle Schnittstelle für Trophäen an. Tally nutzt deshalb
dieselben Endpunkte wie die PlayStation-App (wie die Bibliothek PSNAWP):

1. Der Streamer meldet sich im Browser bei PlayStation an, öffnet
   ca.account.sony.com/api/v1/ssocookie und fügt den Seiteninhalt
   (``{"npsso":"…"}``) in Tally ein; ``extract_npsso`` zieht den Token heraus.
   (Ein von Tally gesteuertes Anmeldefenster blockt Sony: „can't connect to the server“.)
2. Tally tauscht ihn gegen einen Autorisierungscode und dann gegen Access- und
   Refresh-Token. Der Access-Token gilt etwa eine Stunde, der Refresh-Token
   rund zwei Monate. Danach braucht es einen neuen NPSSO-Token.

Unterschiede der Plattformen (wichtig für den Tracker):

- PS5-Spiele laufen über den Trophäen-Dienst ``trophy2``, PS3-, PS4- und
  Vita-Spiele über ``trophy``.
- PS4 und PS5 melden neue Trophäen nach Sekunden an PSN. Die PS3 (und Vita)
  lädt Trophäen erst hoch, wenn die Konsole synchronisiert - live sieht man
  dort nichts, deshalb kann der Streamer PS3-Trophäen im Dashboard abhaken.
- Fortschritts-Trophäen (z. B. 73/300) gibt es nur auf der PS5.
- Das gerade gespielte Spiel (Präsenz) meldet PSN nur für PS4/PS5.

Tokens und NPSSO landen nie im Log und gehen nie ans Frontend.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
import uuid
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import aiohttp

from .logging_setup import get_logger

log = get_logger("votebot.psn")

AUTH_BASE = "https://ca.account.sony.com/api/authz/v3/oauth"
TROPHY_BASE = "https://m.np.playstation.com/api/trophy/v1"
PROFILE_LEGACY = "https://us-prof.np.community.playstation.net/userProfile/v1/users"
PROFILE_V2 = "https://m.np.playstation.com/api/userProfile/v2/internal/users"
NPSSO_URL = "https://ca.account.sony.com/api/v1/ssocookie"

CLIENT_ID = "09515159-7237-4370-9b40-3806e67c0891"
SCOPE = "psn:mobile.v2.core psn:clientapp"
REDIRECT = "com.scee.psxandroid.scecompcall://redirect"
# Zweiter Teil der App-Kennung der offiziellen PlayStation-App. Sie steckt in
# jeder Kopie der App, ist öffentlich bekannt (z. B. PSNAWP) und gibt allein
# keinen Zugriff auf ein Konto - dafür braucht es immer den NPSSO des Nutzers.
# Der Anmelde-Header entsteht erst zur Laufzeit (app_auth_header).
APP_TAG = "ucPjka5tntB2KqsP"
TOKEN_UA = "com.sony.snei.np.android.sso.share.oauth.versa.USER_AGENT"
API_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36",
    # Trophäennamen auf Deutsch, wo das Spiel welche mitbringt.
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    "Country": "DE",
}

MIN_GAP = 1.0          # Sekunden zwischen zwei Anfragen an PSN (Sony drosselt sonst)
TIMEOUT = aiohttp.ClientTimeout(total=20)
TYPES = ("platinum", "gold", "silver", "bronze")
LEGACY = {"PS3", "PSVITA"}


class PSNError(Exception):
    """Fehler mit einer Meldung, die so im Dashboard stehen kann."""


class PSNAuthError(PSNError):
    """Anmeldung abgelaufen oder NPSSO ungültig - neuer Token nötig."""


class PSNPrivateError(PSNError):
    """Die Trophäen dieses Nutzers sind nicht öffentlich."""


class PSNNotFound(PSNError):
    pass


def app_auth_header() -> str:
    """Anmeldung der App selbst am Token-Endpunkt (HTTP Basic, client_id:Kennung)."""
    return "Basic " + base64.b64encode(f"{CLIENT_ID}:{APP_TAG}".encode()).decode()


# --- Plattform-Helfer ------------------------------------------------------

def platforms(value: str | None) -> list[str]:
    """``"PS4,PSVITA"`` -> ``["PS4", "PSVITA"]``."""
    return [p.strip().upper() for p in str(value or "").split(",") if p.strip()]


def service_for(platform: str | None) -> str:
    """Trophäen-Dienst einer Plattform: PS5 -> trophy2, alles andere -> trophy."""
    return "trophy2" if "PS5" in platforms(platform) else "trophy"


def is_legacy(platform: str | None) -> bool:
    """True für Plattformen ohne Live-Sync (PS3, Vita). Gemeinsame Listen mit
    PS4 (``"PS4,PSVITA"``) synchronisieren über die PS4 und zählen nicht dazu."""
    p = set(platforms(platform))
    return bool(p) and p <= LEGACY


def platform_label(platform: str | None) -> str:
    return " / ".join("PS Vita" if p == "PSVITA" else p for p in platforms(platform)) or "?"


_NPSSO_RE = re.compile(r"[A-Za-z0-9]{40,128}")


def extract_npsso(text: str | None) -> str:
    """Token aus dem Eingefügten holen: der reine Token oder der ganze Seiteninhalt
    ``{"npsso":"…"}`` (auch mit Leerzeichen/Zeilenumbrüchen drumherum)."""
    text = (text or "").strip()
    if "npsso" in text:
        try:
            value = json.loads(text).get("npsso")
            if isinstance(value, str):
                text = value
        except (ValueError, AttributeError):
            text = text.split("npsso", 1)[1]
    m = _NPSSO_RE.search(text)
    return m.group(0) if m else ""


def counts(d: dict | None) -> dict:
    d = d or {}
    return {t: int(d.get(t) or 0) for t in TYPES}


class PSNClient:
    """Asynchroner PSN-Zugang. ``cfg`` ist die Tally-Config; die Tokens liegen
    unter ``cfg["psn"]`` und werden über ``save`` gespeichert."""

    def __init__(self, cfg: dict, save: Callable[[dict], None]) -> None:
        self.cfg = cfg
        self._save = save
        self._access = ""
        self._access_exp = 0.0
        self._lock = asyncio.Lock()       # Token-Erneuerung nur einmal gleichzeitig
        self._gap = asyncio.Lock()        # Anfragen nacheinander mit MIN_GAP Abstand
        self._last = 0.0
        self._cid = str(uuid.UUID(int=uuid.getnode()))
        self._ids: dict[str, str] = {}    # PSN-ID (klein) -> accountId
        self.session_factory = lambda: aiohttp.ClientSession(timeout=TIMEOUT)

    @property
    def conf(self) -> dict:
        return self.cfg.setdefault("psn", {})

    @property
    def linked(self) -> bool:
        return bool(self.conf.get("refresh_token") or self.conf.get("npsso"))

    # --- Anmeldung ---------------------------------------------------------
    async def link(self, npsso: str) -> dict:
        """NPSSO prüfen, Tokens holen und das eigene Konto ermitteln."""
        raw = (npsso or "").strip()
        if '"error"' in raw and "npsso" not in raw:
            raise PSNAuthError("Die Token-Seite meldet einen Fehler: Du bist dort noch nicht angemeldet. "
                               "Bitte zuerst Schritt 1 (bei PlayStation anmelden), dann die Token-Seite neu laden.")
        npsso = extract_npsso(raw)
        if not npsso:
            raise PSNAuthError("Darin steckt kein Token. Bitte auf der Token-Seite alles markieren (Strg+A), "
                               "kopieren (Strg+C) und hier einfügen.")
        async with self._lock:
            await self._login_npsso(npsso)
        self.conf["npsso"] = npsso
        me = await self.me()
        self.conf["login_online_id"] = me.get("online_id", "")
        self.conf["login_account_id"] = me.get("account_id", "")
        self._save(self.cfg)
        log.info("PSN verbunden (Konto: %s).", me.get("online_id") or "unbekannt")
        return me

    def unlink(self) -> None:
        for k in ("npsso", "refresh_token", "refresh_expires_at", "login_online_id", "login_account_id"):
            self.conf.pop(k, None)
        self._access, self._access_exp = "", 0.0
        self._ids.clear()
        self._save(self.cfg)

    async def _login_npsso(self, npsso: str) -> None:
        params = {
            "access_type": "offline", "cid": self._cid, "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT, "response_type": "code", "scope": SCOPE,
            "service_entity": "urn:service-entity:psn", "smcid": "psapp:signin",
            "device_profile": "mobile", "enable_scheme_error_code": "true", "no_captcha": "true",
        }
        headers = {"Cookie": f"npsso={npsso}", "X-Requested-With": "com.scee.psxandroid"}
        async with self.session_factory() as s:
            async with s.get(f"{AUTH_BASE}/authorize", params=params, headers=headers,
                             allow_redirects=False) as r:
                location = r.headers.get("Location") or r.headers.get("location") or ""
        query = parse_qs(urlparse(location).query)
        code = (query.get("code") or [""])[0]
        if not code:
            raise PSNAuthError("PSN hat die Anmeldung abgelehnt. Bitte unter „PSN-Konto“ neu anmelden.")
        await self._token_request({
            "cid": self._cid, "code": code, "grant_type": "authorization_code",
            "redirect_uri": REDIRECT, "scope": SCOPE, "token_format": "jwt",
        })

    async def _token_request(self, data: dict) -> None:
        headers = {"Authorization": app_auth_header(), "User-Agent": TOKEN_UA,
                   "Content-Type": "application/x-www-form-urlencoded"}
        async with self.session_factory() as s:
            async with s.post(f"{AUTH_BASE}/token", data=data, headers=headers) as r:
                body = await _json(r)
                status = r.status
        if status != 200 or not body.get("access_token"):
            raise PSNAuthError("PSN-Anmeldung abgelaufen. Bitte unter „PSN-Konto“ neu anmelden.")
        now = time.time()
        self._access = body["access_token"]
        self._access_exp = now + int(body.get("expires_in") or 3600) - 60
        if body.get("refresh_token"):
            self.conf["refresh_token"] = body["refresh_token"]
            self.conf["refresh_expires_at"] = now + int(body.get("refresh_token_expires_in") or 5_000_000)
            self._save(self.cfg)

    async def _token(self, force: bool = False) -> str:
        async with self._lock:
            if self._access and not force and time.time() < self._access_exp:
                return self._access
            refresh = self.conf.get("refresh_token")
            if refresh and time.time() < float(self.conf.get("refresh_expires_at") or 0):
                try:
                    await self._token_request({"refresh_token": refresh, "grant_type": "refresh_token",
                                               "scope": SCOPE, "token_format": "jwt"})
                    return self._access
                except PSNAuthError:
                    pass
            npsso = self.conf.get("npsso")
            if not npsso:
                raise PSNAuthError("Noch kein PSN-Konto verbunden.")
            await self._login_npsso(npsso)
            return self._access

    # --- Anfragen ------------------------------------------------------------
    async def get(self, url: str, params: dict | None = None) -> dict:
        for attempt in (1, 2):
            token = await self._token(force=attempt == 2)
            async with self._gap:
                wait = self._last + MIN_GAP - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last = time.monotonic()
                try:
                    async with self.session_factory() as s:
                        async with s.get(url, params=params,
                                         headers={**API_HEADERS, "Authorization": f"Bearer {token}"}) as r:
                            status, body = r.status, await _json(r)
                except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                    raise PSNError(f"PSN nicht erreichbar ({type(e).__name__}).") from e
            if status == 401 and attempt == 1:
                continue
            if status == 401:
                raise PSNAuthError("PSN-Anmeldung abgelaufen. Bitte unter „PSN-Konto“ neu anmelden.")
            if status == 403:
                raise PSNPrivateError("Kein Zugriff: Die Trophäen dieses Nutzers sind nicht öffentlich "
                                      "(Datenschutz-Einstellung „Trophäen“ auf „Jeder“ stellen).")
            if status == 404:
                raise PSNNotFound(_err_text(body) or "Nicht gefunden.")
            if status == 429:
                raise PSNError("PSN bremst gerade (zu viele Anfragen). Tally versucht es gleich wieder.")
            if status >= 400:
                raise PSNError(f"PSN-Fehler {status}: {_err_text(body) or 'unbekannt'}")
            return body
        raise PSNError("PSN-Anfrage fehlgeschlagen.")

    async def _paged(self, url: str, key: str, params: dict | None = None, limit: int = 800) -> list:
        out: list = []
        offset = 0
        while True:
            body = await self.get(url, {**(params or {}), "limit": limit, "offset": offset})
            out.extend(body.get(key) or [])
            nxt = body.get("nextOffset")
            if not nxt or nxt <= offset or len(out) >= int(body.get("totalItemCount") or 0):
                return out
            offset = nxt

    # --- Konten --------------------------------------------------------------
    async def me(self) -> dict:
        """Eigenes Konto (zum NPSSO): accountId und PSN-ID."""
        body = await self.get("https://dms.api.playstation.com/api/v1/devices/accounts/me")
        account_id = str(body.get("accountId") or "")
        online_id = ""
        if account_id:
            try:
                prof = await self.get(f"https://m.np.playstation.com/api/userProfile/v1/internal/users/{account_id}/profiles")
                online_id = prof.get("onlineId") or ""
            except PSNError:
                pass
        return {"account_id": account_id, "online_id": online_id}

    async def account_id(self, online_id: str | None) -> str:
        """accountId zu einer PSN-ID; leer = das eigene Konto (``me``)."""
        online_id = (online_id or "").strip()
        if not online_id or online_id.lower() == (self.conf.get("login_online_id") or "").lower():
            return self.conf.get("login_account_id") or "me"
        key = online_id.lower()
        if key not in self._ids:
            try:
                body = await self.get(f"{PROFILE_LEGACY}/{online_id}/profile2",
                                      {"fields": "accountId,onlineId,currentOnlineId"})
            except PSNNotFound as e:
                raise PSNNotFound(f"Die PSN-ID „{online_id}“ gibt es nicht.") from e
            self._ids[key] = str((body.get("profile") or {}).get("accountId") or "")
            if not self._ids[key]:
                raise PSNNotFound(f"Die PSN-ID „{online_id}“ gibt es nicht.")
        return self._ids[key]

    # --- Trophäen ------------------------------------------------------------
    async def trophy_titles(self, account_id: str) -> list[dict]:
        """Alle Spiele mit Trophäenliste des Nutzers, zuletzt gespielte zuerst."""
        raw = await self._paged(f"{TROPHY_BASE}/users/{account_id}/trophyTitles", "trophyTitles")
        titles = [title_from_api(t) for t in raw]
        titles.sort(key=lambda t: t.get("last_updated") or "", reverse=True)
        return titles

    async def title_definitions(self, np_id: str, service: str) -> tuple[list[dict], dict[str, str]]:
        """Alle Trophäen eines Spiels (Namen, Beschreibung, Typ, Symbol) und die
        Namen der Trophäengruppen (Hauptspiel, DLCs)."""
        body = await self.get(f"{TROPHY_BASE}/npCommunicationIds/{np_id}/trophyGroups/all/trophies",
                              {"npServiceName": service})
        trophies = [{
            "id": int(t.get("trophyId", 0)),
            "name": t.get("trophyName") or "",
            "detail": t.get("trophyDetail") or "",
            "type": (t.get("trophyType") or "bronze").lower(),
            "icon": t.get("trophyIconUrl") or "",
            "hidden": bool(t.get("trophyHidden")),
            "group": t.get("trophyGroupId") or "default",
            "target": _int_or_none(t.get("trophyProgressTargetValue")),
        } for t in body.get("trophies") or []]
        groups: dict[str, str] = {}
        try:
            gbody = await self.get(f"{TROPHY_BASE}/npCommunicationIds/{np_id}/trophyGroups",
                                   {"npServiceName": service})
            for g in gbody.get("trophyGroups") or []:
                groups[g.get("trophyGroupId") or "default"] = g.get("trophyGroupName") or ""
        except PSNError:
            pass
        return trophies, groups

    async def earned(self, account_id: str, np_id: str, service: str) -> dict[int, dict]:
        """Fortschritt des Nutzers je Trophäe: earned, Zeitpunkt, Seltenheit,
        Fortschritt (PS5). Hat der Nutzer das Spiel nie gestartet (oder die PS3
        noch nie synchronisiert), liefert PSN 404 -> leeres Ergebnis."""
        try:
            body = await self.get(
                f"{TROPHY_BASE}/users/{account_id}/npCommunicationIds/{np_id}/trophyGroups/all/trophies",
                {"npServiceName": service})
        except PSNNotFound:
            return {}
        out: dict[int, dict] = {}
        for t in body.get("trophies") or []:
            out[int(t.get("trophyId", 0))] = {
                "earned": bool(t.get("earned")),
                "earned_at": t.get("earnedDateTime") or "",
                "rate": _float_or_none(t.get("trophyEarnedRate")),
                "progress": _int_or_none(t.get("progress")),
            }
        return out

    async def now_playing(self, account_id: str) -> list[dict]:
        """Gerade gespielte Spiele laut PSN-Präsenz (nur PS4/PS5)."""
        body = await self.get(f"{PROFILE_V2}/{account_id}/basicPresences",
                              {"type": "primary", "platforms": "PS4,PS5", "withOwnGameTitleInfo": "true"})
        info = body.get("basicPresence") or body
        games = info.get("gameTitleInfoList") or []
        return [{"title_id": g.get("npTitleId") or "", "name": g.get("titleName") or "",
                 "platform": (g.get("launchPlatform") or g.get("format") or "").upper()} for g in games]

    async def title_for_game(self, account_id: str, title_id: str) -> dict | None:
        """Trophäenliste zu einer Spiel-ID (PPSA…/CUSA…) - nur PS4/PS5."""
        try:
            body = await self.get(f"{TROPHY_BASE}/users/{account_id}/titles/trophyTitles",
                                  {"npTitleIds": f"{title_id},"})
        except PSNNotFound:
            return None
        for entry in body.get("titles") or []:
            for t in entry.get("trophyTitles") or []:
                return title_from_api(t)
        return None


def title_from_api(t: dict) -> dict:
    platform = t.get("trophyTitlePlatform") or ""
    return {
        "np_id": t.get("npCommunicationId") or "",
        "service": t.get("npServiceName") or service_for(platform),
        "name": t.get("trophyTitleName") or "",
        "icon": t.get("trophyTitleIconUrl") or "",
        "platform": platform,
        "progress": int(t.get("progress") or 0),
        "defined": counts(t.get("definedTrophies")),
        "earned": counts(t.get("earnedTrophies")),
        "last_updated": t.get("lastUpdatedDateTime") or "",
    }


async def _json(r: aiohttp.ClientResponse) -> dict:
    try:
        data = await r.json(content_type=None)
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {"items": data}


def _err_text(body: dict) -> str:
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err.get("code") or "")
    return str(err or body.get("error_description") or "")


def _int_or_none(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _float_or_none(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
