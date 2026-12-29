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
import logging
import re
import time
import uuid
from collections import deque
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import aiohttp

from .logging_setup import get_logger

log = get_logger("votebot.psn")

AUTH_BASE = "https://ca.account.sony.com/api/authz/v3/oauth"
TROPHY_BASE = "https://m.np.playstation.com/api/trophy/v1"
GAMELIST = "https://m.np.playstation.com/api/gamelist/v2/users/{acc}/titles"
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
BUDGET_WINDOW = 15 * 60
# Sony nennt kein offizielles Limit; üblich (PSNAWP) sind 300 Anfragen je 15 Minuten. Gemessen am
# 29.12.2026: 900 in 15 Minuten (eine je Sekunde, ein Konto) ohne Bremse. Mehr lässt MIN_GAP nicht zu.
BUDGET_RATE = int(BUDGET_WINDOW / MIN_GAP)
# Rechengröße für die Reserven (``spare``): so weit über BUDGET_RATE, dass die Trophäenliste dauerhaft
# jede Sekunde fragen kann und Chat-Befehle, Tracker und Spielzeiten trotzdem noch drankommen.
BUDGET_MAX = 1100
# Bremst Sony doch (429), gilt für dieses Konto so lange die frühere, vorsichtige Grenze.
BUDGET_SAFE = 250
SAFE_FOR = 24 * 3600
# Meldet PSN trotzdem „zu viele Anfragen“ (429), pausiert Tally alle Anfragen
# - mit jeder weiteren 429 länger (bzw. so lange, wie PSN per Retry-After sagt).
THROTTLE_STEPS = (120, 300, 900)
# Der Refresh-Token hält rund zwei Monate und verlängert sich beim Erneuern des
# Access-Tokens NICHT (Sony gibt keinen länger gültigen zurück). Deshalb meldet
# sich Tally rechtzeitig vorher mit dem gespeicherten NPSSO neu an und bekommt so
# einen frischen Refresh-Token - der Streamer muss nichts tun. Nur wenn das nicht
# klappt (NPSSO ungültig), warnt das Dashboard.
RENEW_BEFORE = 7 * 86400      # so lange vor Ablauf erneuert Tally die Anmeldung
KEEPALIVE_EVERY = 6 * 3600    # so oft prüft Tally, ob eine Erneuerung fällig ist
# Mehrere PSN-Konten (Tracker, Community, Archiv) erneuern versetzt: jedes Konto ein
# paar Tage früher als das vorige. Wurden alle am selben Tag verbunden, laufen sie so
# nach der ersten Erneuerung nicht mehr gleichzeitig ab, und falls Sony eine Erneuerung
# ablehnt, betrifft das nie alle Konten am selben Tag.
RENEW_STAGGER = 2 * 86400
RENEW_MIN_GAP = 86400         # frühestens einen Tag nach der letzten Erneuerung wieder
# Seit Ende 2026 gibt Sony oft nur ~10 Tage pro Anmeldung. Bei so kurzen Laufzeiten richtet sich
# der Zeitpunkt nach der gemeldeten Laufzeit: neu anmelden, wenn noch SHORT_SHARE davon übrig ist,
# je Konto um SHORT_STAGGER der Laufzeit versetzt (10 Tage -> 3,5 / 4 / 4,5 … Tage vor Ablauf).
SHORT_LIFETIME = 30 * 86400
SHORT_SHARE = 0.35
SHORT_STAGGER = 0.05
TIMEOUT = aiohttp.ClientTimeout(total=20)
TYPES = ("platinum", "gold", "silver", "bronze")
LEGACY = {"PS3", "PSVITA"}


class PSNError(Exception):
    """Fehler mit einer Meldung, die so im Dashboard stehen kann."""


class PSNAuthError(PSNError):
    """Anmeldung abgelaufen oder NPSSO ungültig - neuer Token nötig."""


class PSNWrongAccount(PSNError):
    """Beim Erneuern wurde der Token eines anderen Kontos eingefügt."""


class PSNPrivateError(PSNError):
    """Die Trophäen dieses Nutzers sind nicht öffentlich."""


class PSNNotFound(PSNError):
    pass


class PSNRateLimit(PSNError):
    """Tally pausiert PSN-Anfragen (Sicherheitsgrenze oder 429 von PSN)."""

    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message)
        self.retry_after = max(1.0, float(retry_after))


def _wait_text(seconds: float) -> str:
    seconds = int(seconds + 0.999)
    if seconds < 60:
        return f"{seconds} s"
    return f"{(seconds + 59) // 60} Min."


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


def legacy_summary(ts: dict | None) -> dict | None:
    """Trophäen-Übersicht aus dem alten Profil-Endpunkt in der Form von
    ``trophy_summary``. None, wenn sie fehlt oder leer ist: Ein Stand mit Level 0
    und ohne Trophäen kann auch „nicht öffentlich“ heißen, dann fragt Tally
    lieber den neuen Endpunkt (der das sicher meldet)."""
    if not isinstance(ts, dict) or not isinstance(ts.get("earnedTrophies"), dict):
        return None
    earned = counts(ts["earnedTrophies"])
    level = int(ts.get("level") or 0)
    if not level and not sum(earned.values()):
        return None
    return {"level": level, "progress": int(ts.get("progress") or 0), "tier": int(ts.get("tier") or 0),
            "earned": earned}


class PSNClient:
    """Asynchroner PSN-Zugang. ``cfg`` ist die Tally-Config; die Tokens liegen
    unter ``cfg["psn"]`` und werden über ``save`` gespeichert."""

    def __init__(self, cfg: dict, save: Callable[[dict], None], key: str = "psn", stagger: int = 0) -> None:
        self.cfg = cfg
        self._save = save
        self.key = key                    # Platz in der Config: "psn" (Tracker) oder "psn_helper" (Community)
        # Erneuerung so lange vor Ablauf; ``stagger`` (0, 1, 2 …) versetzt die Konten gegeneinander.
        self.stagger = max(0, stagger)
        self.renew_before = RENEW_BEFORE + self.stagger * RENEW_STAGGER
        self._access = ""
        self._access_exp = 0.0
        self._lock = asyncio.Lock()       # Token-Erneuerung nur einmal gleichzeitig
        self._gap = asyncio.Lock()        # Anfragen nacheinander mit MIN_GAP Abstand
        self._last = 0.0
        self._sent: deque[float] = deque()  # Zeitpunkte (monotonic) der letzten Anfragen
        self._blocked_until = 0.0         # monotonic: bis dahin keine Anfragen (nach 429)
        self.renew_error = ""             # automatische Erneuerung fehlgeschlagen (fürs Dashboard)
        self._keepalive: asyncio.Task | None = None
        self._noted = 0.0                 # monotonic: letzte Log-Zeile über viele Anfragen
        self._strikes = 0                 # 429 in Folge -> längere Pause
        self._cid = str(uuid.UUID(int=uuid.getnode()))
        self._ids: dict[str, str] = {}    # PSN-ID (klein) -> accountId
        self.session_factory = lambda: aiohttp.ClientSession(timeout=TIMEOUT)

    @property
    def conf(self) -> dict:
        return self.cfg.setdefault(self.key, {})

    @property
    def limit(self) -> int:
        """Erlaubte Anfragen je BUDGET_WINDOW."""
        if time.time() < float(self.conf.get("limit_low_until") or 0):
            return min(BUDGET_SAFE, BUDGET_MAX)
        return BUDGET_MAX

    @property
    def limit_hit(self) -> dict | None:
        """Letzte Bremse von Sony ({"used", "at"}), solange deshalb die vorsichtige Grenze gilt."""
        return self.conf.get("limit_hit") if self.limit < BUDGET_MAX else None

    @property
    def linked(self) -> bool:
        return bool(self.conf.get("refresh_token") or self.conf.get("npsso"))

    def token_status(self) -> dict:
        """Wie lange die Anmeldung noch hält und ob Tally sie selbst erneuern kann
        (fürs Dashboard). Gewarnt wird nur, wenn die automatische Erneuerung nicht
        möglich war - dann muss der Streamer einmal neu verknüpfen."""
        empty = {"linked": False, "expires_at": None, "days_left": None, "warn": False, "expired": False,
                 "auto_renew": False, "renewed_at": None, "renew_error": ""}
        if not self.linked:
            return empty
        auto = bool(self.conf.get("npsso"))
        exp = self.conf.get("refresh_expires_at")
        out = {**empty, "linked": True, "auto_renew": auto, "renewed_at": self.conf.get("renewed_at"),
               "renew_error": self.renew_error}
        if not exp:
            return out
        left = float(exp) - time.time()
        expired = left <= 0 and not (self._access and time.time() < self._access_exp)
        return {**out, "expires_at": float(exp), "days_left": max(0, int(left // 86400)), "expired": expired,
                "warn": bool(self.renew_error) or (left < RENEW_BEFORE and not auto)}

    def _npsso_info(self) -> str:
        """Alter und Nutzungen des gespeicherten NPSSO (fürs Log, um Sonys Grenze zu finden)."""
        at = float(self.conf.get("npsso_at") or 0)
        age = f"{(time.time() - at) / 86400:.1f} Tage alt" if at else "Alter unbekannt"
        return f"Token {age}, {int(self.conf.get('npsso_uses') or 0)}× wiederverwendet"

    def _npsso_reused(self) -> None:
        self.conf["npsso_uses"] = int(self.conf.get("npsso_uses") or 0) + 1
        self.conf["renewed_at"] = time.time()
        self.renew_error = ""
        self._save(self.cfg)

    def renew_threshold(self) -> float:
        """Restlaufzeit, ab der Tally sich mit dem gespeicherten NPSSO neu anmeldet."""
        life = float(self.conf.get("refresh_lifetime") or 0)
        if life and life < SHORT_LIFETIME:
            return min(self.renew_before, life * (SHORT_SHARE + self.stagger * SHORT_STAGGER))
        return self.renew_before

    async def keep_alive(self) -> str:
        """Anmeldung rechtzeitig vor Ablauf über den NPSSO erneuern.
        Gibt "ok", "renewed", "failed" oder "unlinked" zurück."""
        if not self.linked:
            return "unlinked"
        exp = float(self.conf.get("refresh_expires_at") or 0)
        left = exp - time.time()
        if left > self.renew_threshold():
            return "ok"
        # Früh erneuert (Versatz) und Sony gibt kürzer gültige Anmeldungen: nicht ständig neu
        # anmelden, sondern erst wieder, wenn der normale Abstand vor Ablauf erreicht ist.
        if left > RENEW_BEFORE and time.time() - float(self.conf.get("renewed_at") or 0) < RENEW_MIN_GAP:
            return "ok"
        npsso = self.conf.get("npsso")
        if not npsso:
            self.renew_error = "Kein NPSSO gespeichert, daher keine automatische Erneuerung möglich."
            return "failed"
        try:
            async with self._lock:
                await self._login_npsso(npsso)
        except PSNAuthError:
            self.renew_error = ("Sony hat die automatische Erneuerung abgelehnt (der gespeicherte Token ist "
                                "abgelaufen). Bitte unter Einstellungen → PSN-Anmeldungen einen frischen einfügen.")
            log.warning("PSN-Anmeldung von %s konnte nicht automatisch erneuert werden (%s) - bitte frischen "
                        "Token einfügen.", self.conf.get("login_online_id") or self.key, self._npsso_info())
            return "failed"
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.info("PSN-Anmeldung: Erneuerung gerade nicht möglich (%s), neuer Versuch später.", type(e).__name__)
            return "failed"
        self._npsso_reused()
        until = time.strftime("%d.%m.%Y", time.localtime(float(self.conf.get("refresh_expires_at") or 0)))
        log.info("PSN-Anmeldung von %s automatisch erneuert (gültig bis ca. %s, %s).",
                 self.conf.get("login_online_id") or self.key, until, self._npsso_info())
        return "renewed"

    def start_keepalive(self) -> None:
        if self._keepalive is None or self._keepalive.done():
            try:
                self._keepalive = asyncio.get_running_loop().create_task(self._keepalive_loop(),
                                                                         name="tally-psn-keepalive")
            except RuntimeError:
                self._keepalive = None

    async def stop_keepalive(self) -> None:
        if self._keepalive:
            self._keepalive.cancel()
            try:
                await self._keepalive
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._keepalive = None

    async def _keepalive_loop(self) -> None:
        await asyncio.sleep(60)   # Tally erst in Ruhe starten lassen
        while True:
            try:
                await self.keep_alive()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("PSN-Anmeldung: Fehler bei der automatischen Erneuerung")
            await asyncio.sleep(KEEPALIVE_EVERY)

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
        self.conf.pop("limit_low_until", None)
        if self.conf.get("npsso") != npsso:
            self.conf["npsso_at"] = time.time()      # seit wann dieser Token gespeichert ist
            self.conf["npsso_uses"] = 0              # wie oft Tally sich damit schon neu angemeldet hat
        self.conf["npsso"] = npsso
        self.renew_error = ""
        me = await self.me()
        self.conf["login_online_id"] = me.get("online_id", "")
        self.conf["login_account_id"] = me.get("account_id", "")
        self._save(self.cfg)
        log.info("PSN verbunden (Konto: %s).", me.get("online_id") or "unbekannt")
        return me

    async def renew(self, npsso: str) -> dict:
        """Anmeldung mit einem frisch kopierten NPSSO erneuern. Gehört der Token zu einem
        anderen Konto (leicht passiert bei mehreren Konten hintereinander), bleibt die
        bisherige Anmeldung unangetastet und es gibt einen ``PSNWrongAccount``."""
        tmp = PSNClient({self.key: {}}, lambda c: None, key=self.key)
        tmp.session_factory, tmp._cid = self.session_factory, self._cid
        me = await tmp.link(npsso)
        want = self.conf.get("login_account_id") or ""
        if want and me.get("account_id") != want:
            got, name = me.get("online_id") or "ein anderes Konto", self.conf.get("login_online_id") or "das bisherige"
            raise PSNWrongAccount(
                f"Das ist der Token von {got}, nicht von {name}. Du bist im Browser noch mit dem falschen Konto "
                f"angemeldet: Alle privaten Fenster schließen, neu öffnen und mit {name} anmelden.")
        for k in ("npsso", "npsso_at", "refresh_token", "refresh_expires_at", "refresh_lifetime",
                  "login_online_id", "login_account_id"):
            if tmp.conf.get(k):
                self.conf[k] = tmp.conf[k]
        self.conf["npsso_uses"] = 0
        self.conf["renewed_at"] = time.time()
        self._access, self._access_exp = tmp._access, tmp._access_exp
        self.renew_error = ""
        self._save(self.cfg)
        until = time.strftime("%d.%m.%Y", time.localtime(float(self.conf.get("refresh_expires_at") or 0)))
        log.info("PSN-Anmeldung von %s erneuert (gültig bis ca. %s).", me.get("online_id") or self.key, until)
        return me

    def unlink(self) -> None:
        for k in ("npsso", "npsso_at", "npsso_uses", "refresh_token", "refresh_expires_at", "refresh_lifetime", "login_online_id",
                  "login_account_id", "renewed_at", "limit_hit", "limit_low_until"):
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
        # Wie lange Sony die Anmeldung gelten lässt (nur Laufzeiten, keine Tokens): Grundlage, um
        # zu verstehen, warum manche Konten nach Tagen statt Monaten ablaufen.
        rt = body.get("refresh_token_expires_in")
        if rt and data.get("grant_type") == "authorization_code":
            self.conf["refresh_lifetime"] = int(rt)
            self._save(self.cfg)
        log.log(logging.INFO if data.get("grant_type") == "authorization_code" else logging.DEBUG,
                "PSN-Anmeldung %s (%s): Sony meldet Laufzeit %s.",
                self.conf.get("login_online_id") or self.key,
                "neu angemeldet" if data.get("grant_type") == "authorization_code" else "Token erneuert",
                f"{int(rt) / 86400:.1f} Tage" if rt else "ohne Angabe (Tally nimmt ~58 Tage an)")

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
            try:
                await self._login_npsso(npsso)
            except PSNAuthError:
                log.warning("PSN-Anmeldung von %s abgelaufen, Sony nimmt den gespeicherten Token nicht mehr an (%s).",
                            self.conf.get("login_online_id") or self.key, self._npsso_info())
                raise
            # Anmeldung war abgelaufen, der gespeicherte NPSSO hat aber noch gereicht.
            self._npsso_reused()
            log.info("PSN-Anmeldung von %s war abgelaufen und wurde mit dem gespeicherten Token erneuert (%s).",
                     self.conf.get("login_online_id") or self.key, self._npsso_info())
            return self._access

    # --- Sicherheitsgrenze ----------------------------------------------------
    def _prune(self, now: float) -> None:
        while self._sent and now - self._sent[0] >= BUDGET_WINDOW:
            self._sent.popleft()

    def _check_budget(self) -> None:
        """Wirft PSNRateLimit, statt eine Anfrage über die Grenze zu schicken."""
        now = time.monotonic()
        if now < self._blocked_until:
            left = self._blocked_until - now
            raise PSNRateLimit("PSN hat zu viele Anfragen gemeldet. Tally pausiert zum Schutz deines Kontos "
                               f"alle PSN-Abfragen (noch {_wait_text(left)}).", left)
        self._prune(now)
        if len(self._sent) >= self.limit:
            left = BUDGET_WINDOW - (now - self._sent[0])
            raise PSNRateLimit(f"Sicherheitsgrenze erreicht ({self.limit} PSN-Anfragen in 15 Minuten). "
                               f"Tally fragt zum Schutz deines Kontos erst in {_wait_text(left)} wieder nach.", left)

    def _throttled(self, retry_after: str | None) -> float:
        """Nach einer 429: Pause festlegen (Retry-After von PSN oder gestaffelt)."""
        pause = THROTTLE_STEPS[min(self._strikes, len(THROTTLE_STEPS) - 1)]
        try:
            pause = max(pause, min(3600, int(str(retry_after).strip())))
        except (TypeError, ValueError):
            pass
        self._strikes += 1
        self._blocked_until = time.monotonic() + pause
        self._prune(time.monotonic())
        log.warning("PSN meldet zu viele Anfragen (%d in den letzten 15 Minuten) - Tally pausiert PSN-Abfragen "
                    "für %s.", len(self._sent), _wait_text(pause))
        if not self.limit_hit:             # die erste zählt: Danach fragt Tally ohnehin seltener
            self.conf["limit_hit"] = {"used": len(self._sent), "at": time.time()}
        self.conf["limit_low_until"] = time.time() + SAFE_FOR
        self._save(self.cfg)
        log.warning("PSN-Konto %s: Für 24 Stunden gelten höchstens %d Anfragen in 15 Minuten.",
                    self.conf.get("login_online_id") or self.key, self.limit)
        return pause

    def budget(self) -> dict:
        """Stand der Sicherheitsgrenze fürs Dashboard."""
        now = time.monotonic()
        self._prune(now)
        return {"used": len(self._sent), "max": min(self.limit, BUDGET_RATE), "window": BUDGET_WINDOW,
                "paused_for": max(0, int(self._blocked_until - now + 0.999))}

    # --- Anfragen ------------------------------------------------------------
    async def get(self, url: str, params: dict | None = None, lang: str | None = None) -> dict:
        """GET mit Anmeldung und Schutzgrenze. ``lang`` (z. B. "en-US") fragt Namen in einer
        anderen Sprache an als üblich (Deutsch)."""
        self._check_budget()
        for attempt in (1, 2):
            token = await self._token(force=attempt == 2)
            async with self._gap:
                self._check_budget()
                wait = self._last + MIN_GAP - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last = time.monotonic()
                self._sent.append(self._last)
                if log.isEnabledFor(logging.DEBUG):
                    log.debug("PSN-Anfrage %s (%d/%d in 15 Min.)", _short(url), len(self._sent), self.limit)
                try:
                    async with self.session_factory() as s:
                        async with s.get(url, params=params,
                                         headers={**API_HEADERS, **({"Accept-Language": lang} if lang else {}),
                                                  "Authorization": f"Bearer {token}"}) as r:
                            status, body = r.status, await _json(r)
                            retry_after = r.headers.get("Retry-After")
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
                pause = self._throttled(retry_after)
                raise PSNRateLimit("PSN bremst gerade (zu viele Anfragen). Tally pausiert zum Schutz deines "
                                   f"Kontos alle PSN-Abfragen für {_wait_text(pause)}.", pause)
            if status < 400:
                self._strikes = 0
                if len(self._sent) >= BUDGET_SAFE and self._last - self._noted >= BUDGET_WINDOW:
                    self._noted = self._last
                    log.info("PSN: %d Anfragen in den letzten 15 Minuten, keine Bremse von Sony.", len(self._sent))
            if status >= 500:
                raise PSNError(f"Sonys PSN-Server hatte gerade eine Störung (Fehler {status}). Das liegt nicht an "
                               "Tally; der nächste Versuch klappt meist wieder.")
            if status >= 400:
                raise PSNError(f"PSN-Fehler {status}: {_err_text(body) or 'unbekannt'}")
            return body
        raise PSNError("PSN-Anfrage fehlgeschlagen.")

    async def _paged(self, url: str, key: str, params: dict | None = None, limit: int = 800,
                     lang: str | None = None) -> list:
        out: list = []
        offset = 0
        while True:
            body = await self.get(url, {**(params or {}), "limit": limit, "offset": offset},
                                  **({"lang": lang} if lang else {}))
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

    async def profile(self, online_id: str) -> dict:
        """accountId und PSN-ID in richtiger Schreibweise zu einer PSN-ID. Der alte
        Profil-Endpunkt liefert in derselben Anfrage die Trophäen-Übersicht mit
        (``summary``, Form wie ``trophy_summary``); fehlt sie, ist ``summary`` None."""
        online_id = (online_id or "").strip()
        try:
            body = await self.get(f"{PROFILE_LEGACY}/{online_id}/profile2",
                                  {"fields": "accountId,onlineId,currentOnlineId,avatarUrls,"
                                             "trophySummary(@default,level,progress,earnedTrophies)"})
        except PSNNotFound as e:
            raise PSNNotFound(f"Die PSN-ID „{online_id}“ gibt es nicht.") from e
        prof = body.get("profile") or {}
        avatars = [a.get("avatarUrl") for a in prof.get("avatarUrls") or [] if a.get("avatarUrl")]
        account_id = str(prof.get("accountId") or "")
        if not account_id:
            raise PSNNotFound(f"Die PSN-ID „{online_id}“ gibt es nicht.")
        self._ids[online_id.lower()] = account_id
        return {"account_id": account_id,
                "online_id": prof.get("currentOnlineId") or prof.get("onlineId") or online_id,
                "avatar": avatars[-1] if avatars else "",   # PSN liefert klein -> groß
                "summary": legacy_summary(prof.get("trophySummary"))}

    def spare(self, n: int, reserve: int = 0) -> bool:
        """True, wenn ``n`` weitere Anfragen in die Sicherheitsgrenze passen und
        danach noch ``reserve`` Anfragen (z. B. für den Trophy-Tracker) übrig sind."""
        now = time.monotonic()
        if now < self._blocked_until:
            return False
        self._prune(now)
        return len(self._sent) + n <= self.limit - reserve

    def pace(self, reserve: int = 0) -> float:
        """Mindestabstand (Sekunden) für laufende Abfragen, damit sie bis zum Ende des Zeitfensters
        reichen. 0 = keine Bremse, solange noch über die Hälfte (ohne ``reserve``) frei ist."""
        now = time.monotonic()
        if now < self._blocked_until:
            return self._blocked_until - now
        self._prune(now)
        usable = self.limit - reserve
        left = usable - len(self._sent)
        if left * 2 > usable:
            return 0.0
        if left <= 0:                       # warten, bis genug alte Anfragen aus dem Fenster fallen
            return BUDGET_WINDOW - (now - self._sent[-left])
        return (BUDGET_WINDOW - (now - self._sent[0])) / left

    # --- Trophäen ------------------------------------------------------------
    async def trophy_summary(self, account_id: str) -> dict:
        """Trophäen-Level, Fortschritt zum nächsten Level und Trophäen je Typ."""
        body = await self.get(f"{TROPHY_BASE}/users/{account_id}/trophySummary")
        return {"level": int(body.get("trophyLevel") or 0),
                "progress": int(body.get("progress") or 0),
                "tier": int(body.get("tier") or 0),
                "earned": counts(body.get("earnedTrophies"))}

    async def trophy_titles(self, account_id: str, lang: str | None = None) -> list[dict]:
        """Alle Spiele mit Trophäenliste des Nutzers, zuletzt gespielte zuerst. ``lang="en-US"``
        liefert die englischen Spielnamen (für die Suche in englischen Guide-Sammlungen)."""
        raw = await self._paged(f"{TROPHY_BASE}/users/{account_id}/trophyTitles", "trophyTitles", lang=lang)
        titles = [title_from_api(t) for t in raw]
        titles.sort(key=lambda t: t.get("last_updated") or "", reverse=True)
        return titles

    async def title_definitions(self, np_id: str, service: str,
                                groups: bool = True, lang: str | None = None) -> tuple[list[dict], dict[str, str]]:
        """Alle Trophäen eines Spiels (Namen, Beschreibung, Typ, Symbol) und die
        Namen der Trophäengruppen (Hauptspiel, DLCs; ``groups=False`` spart die
        zweite Anfrage), mit ``lang`` in einer anderen Sprache."""
        body = await self.get(f"{TROPHY_BASE}/npCommunicationIds/{np_id}/trophyGroups/all/trophies",
                              {"npServiceName": service}, **({"lang": lang} if lang else {}))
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
        if not groups:
            return trophies, {}
        try:
            return trophies, await self.group_names(np_id, service, lang)
        except PSNError:
            return trophies, {}

    async def group_names(self, np_id: str, service: str, lang: str | None = None) -> dict[str, str]:
        """Namen der Trophäengruppen (Hauptspiel, DLCs), mit ``lang`` in einer anderen Sprache."""
        body = await self.get(f"{TROPHY_BASE}/npCommunicationIds/{np_id}/trophyGroups",
                              {"npServiceName": service}, **({"lang": lang} if lang else {}))
        return {g.get("trophyGroupId") or "default": g.get("trophyGroupName") or ""
                for g in body.get("trophyGroups") or []}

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
                "type": (t.get("trophyType") or "").lower(),
            }
        return out

    async def earned_groups(self, account_id: str, np_id: str, service: str) -> dict[str, dict]:
        """Stand des Nutzers je Trophäengruppe (``default`` = Hauptspiel, sonst DLCs):
        ``{gruppe: {"defined": {...}, "earned": {...}, "progress": int}}``."""
        try:
            body = await self.get(f"{TROPHY_BASE}/users/{account_id}/npCommunicationIds/{np_id}/trophyGroups",
                                  {"npServiceName": service})
        except PSNNotFound:
            return {}
        out: dict[str, dict] = {}
        for g in body.get("trophyGroups") or []:
            out[g.get("trophyGroupId") or "default"] = {
                "defined": counts(g.get("definedTrophies")), "earned": counts(g.get("earnedTrophies")),
                "progress": int(g.get("progress") or 0)}
        return out

    async def played_games(self, account_id: str) -> list[dict]:
        """Spielebibliothek mit Spielzeit (nur PS4/PS5), 1 Anfrage je 200 Spiele. Spiele ohne Zeit fehlen."""
        raw: list[dict] = []
        for offset in range(0, 2000, 200):
            body = await self.get(GAMELIST.format(acc=account_id), {
                "categories": "ps4_game,ps5_native_game", "limit": 200, "offset": offset})
            raw += body.get("titles") or []
            if offset + 200 >= int(body.get("totalItemCount") or 0):
                break
        games = [{"title_id": t.get("titleId") or "",
                  "name": t.get("name") or (t.get("concept") or {}).get("name") or "",
                  "seconds": duration_seconds(t.get("playDuration"))} for t in raw]
        return [g for g in games if g["title_id"] and g["seconds"]]

    async def lists_for_games(self, account_id: str, title_ids: list[str]) -> dict[str, list[str]]:
        """Trophäenlisten (NP-IDs) zu höchstens 5 Spiel-IDs, soweit das Konto sie hat."""
        body = await self.get(f"{TROPHY_BASE}/users/{account_id}/titles/trophyTitles",
                              {"npTitleIds": ",".join(title_ids)})
        return {e.get("npTitleId") or "": [t["npCommunicationId"] for t in e.get("trophyTitles") or []
                                           if t.get("npCommunicationId")]
                for e in body.get("titles") or []}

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


_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)(?:\.\d+)?S)?)?")


def duration_seconds(value: str | None) -> int:
    """Dauer von PSN in Sekunden: „PT228H56M33S“ -> 824193; unlesbar -> 0."""
    m = _DURATION.fullmatch(value or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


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
        "has_groups": bool(t.get("hasTrophyGroups")),
    }


async def _json(r: aiohttp.ClientResponse) -> dict:
    try:
        data = await r.json(content_type=None)
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {"items": data}


def _short(url: str) -> str:
    """URL fürs Log kürzen: nur der Pfad ab der API-Version."""
    path = url.split("://", 1)[-1].split("/", 1)[-1]
    for marker in ("/v1/", "/v2/", "/v3/"):
        if marker in "/" + path:
            return ("/" + path).split(marker, 1)[1]
    return path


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
