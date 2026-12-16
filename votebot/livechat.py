"""Live-Chat: Twitch, YouTube und TikTok in einem Chat (Dashboard + OBS-Overlay).

Quellen
-------
- **Twitch**: anonymes Lesen per IRC über WebSocket (``justinfan``-Login, von
  Twitch offiziell für Nur-Lesen vorgesehen). Kein Token nötig; liefert Farbe,
  Twitch-Emotes und Moderation (gelöschte Nachrichten, Timeouts, Bans).
- **YouTube**: offizielle YouTube Data API v3 mit eigenem API-Schlüssel des
  Streamers (kostenlos, Tageskontingent 10.000 Einheiten; eine Abfrage kostet 5).
- **TikTok**: über die Bibliothek ``TikTokLive`` (inoffiziell, nutzt den
  Signier-Dienst Euler Stream). Optional - ist sie nicht installiert, meldet
  Tally das im Dashboard.

7TV
---
Globale 7TV-Emotes und das Emote-Set des Kanals (über die Twitch-ID) werden
geladen und alle 10 Minuten aufgefrischt. Sie gelten für Nachrichten aller
Plattformen. Zero-Width-Emotes legt das Frontend über das vorige Emote.

Nachrichten bestehen aus ``parts`` (Text oder Emote); Dashboard und Overlay
holen neue Nachrichten und Löschungen per ``since(seq)``.
"""
from __future__ import annotations

import asyncio
import hashlib
import random
import re
import time
from collections import deque
from typing import Any, Callable

import aiohttp

from . import youtube as youtube_api
from .logging_setup import get_logger

log = get_logger("votebot.livechat")

PLATFORMS = ("twitch", "youtube", "tiktok")
KEEP = 300
SEVENTV_API = "https://7tv.io/v3"
SEVENTV_REFRESH = 600
TWITCH_IRC = "wss://irc-ws.chat.twitch.tv:443"
TWITCH_EMOTE = "https://static-cdn.jtvnw.net/emoticons/v2/{id}/default/dark/2.0"
YT_API = "https://www.googleapis.com/youtube/v3"
YT_MIN_POLL = 5
YT_OFFLINE_CHECK = 90
TIMEOUT = aiohttp.ClientTimeout(total=20)
NAME_COLORS = ["#ff7a7a", "#ffb35c", "#ffe066", "#7be07b", "#5ce1e6", "#6fa8ff", "#b48cff", "#ff8ad8",
               "#9ef0c8", "#ffd1a6"]

DEFAULT_SETTINGS: dict = {
    "twitch": {"enabled": True, "channel": ""},
    "youtube": {"enabled": False, "channel": "", "api_key": "", "poll_seconds": 10},
    "tiktok": {"enabled": False, "username": ""},
    "overlay": {"max": 8, "fade": 0, "font": 18, "logos": True, "width": 420, "bg": True},
    # Ausgeblendete Nachrichten fehlen im Overlay; im Dashboard stehen sie blass mit Grund.
    "filters": {"tally": True, "bots": True, "bot_names": "", "commands": True, "links": False, "words": ""},
}

# Bekannte Chat-Bots (Twitch-Namen, klein). Eigene Ergänzungen in filters.bot_names.
KNOWN_BOTS = frozenset({
    "streamelements", "nightbot", "moobot", "fossabot", "streamlabs", "wizebot", "botisimo", "deepbot",
    "phantombot", "coebot", "sery_bot", "soundalerts", "kofistreambot", "streamstickers", "pokemoncommunitygame",
    "commanderroot", "blerp", "own3d", "botrixoficial", "tangiabot", "creatisbot", "lumiastream",
    "frostytoolsdotcom", "songlistbot", "streamcaptainbot", "stay_hydrated_bot", "ankhbot", "vivbot",
    "playwithviewersbot", "sumbot", "buttsbot", "drapsnatt", "streamholics", "streamjar", "pretzelrocks",
    "nightbotpro", "mixitupapp", "restreambot", "restream_bot", "jeetbot", "supibot", "kikettebot", "botrix",
})
LINK_RE = re.compile(r"(https?://|www\.)\S+|\b[\w-]+\.(com|de|net|org|tv|gg|io|ly|me|co|at|ch|eu|xyz|link)(/\S*)?\b", re.I)
TALLY_ECHO_SECONDS = 60


def name_color(name: str) -> str:
    """Feste Farbe je Name (für Plattformen ohne eigene Namensfarbe)."""
    h = int(hashlib.md5((name or "?").lower().encode()).hexdigest()[:6], 16)
    return NAME_COLORS[h % len(NAME_COLORS)]


# --- 7TV -----------------------------------------------------------------------

class SevenTV:
    def __init__(self) -> None:
        self.emotes: dict[str, dict] = {}   # Name -> {url, zw, w, h}
        self.loaded_for = None
        self.loaded_at = 0.0
        self.error = ""

    @staticmethod
    def _parse(emotes: list) -> dict[str, dict]:
        out = {}
        for e in emotes or []:
            data = e.get("data") or {}
            host = data.get("host") or {}
            files = [f for f in host.get("files") or [] if f.get("format") == "WEBP"]
            base = host.get("url") or ""
            if not base or not e.get("name"):
                continue
            f2 = next((f for f in files if f.get("name") == "2x.webp"), files[0] if files else None)
            f1 = next((f for f in files if f.get("name") == "1x.webp"), f2)
            out[e["name"]] = {
                "url": ("https:" + base if base.startswith("//") else base) + "/" + (f2 or {}).get("name", "2x.webp"),
                "zw": bool(int(e.get("flags") or 0) & 1),
                "w": int((f1 or {}).get("width") or 28), "h": int((f1 or {}).get("height") or 28),
            }
        return out

    async def load(self, twitch_id: str | None) -> None:
        emotes: dict[str, dict] = {}
        try:
            async with aiohttp.ClientSession(timeout=TIMEOUT) as s:
                async with s.get(f"{SEVENTV_API}/emote-sets/global") as r:
                    if r.status == 200:
                        emotes.update(self._parse((await r.json(content_type=None)).get("emotes")))
                if twitch_id:
                    async with s.get(f"{SEVENTV_API}/users/twitch/{twitch_id}") as r:
                        if r.status == 200:
                            body = await r.json(content_type=None)
                            emotes.update(self._parse(((body or {}).get("emote_set") or {}).get("emotes")))
            self.error = ""
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            self.error = f"7TV nicht erreichbar ({type(e).__name__})"
            if self.emotes:
                return   # alten Stand behalten
        self.emotes, self.loaded_for, self.loaded_at = emotes, twitch_id, time.time()
        log.info("7TV: %d Emotes geladen.", len(emotes))


def build_parts(text: str, seventv: dict[str, dict], native: list[tuple[int, int, dict]] | None = None) -> list[dict]:
    """Nachricht in Text- und Emote-Teile zerlegen.

    ``native`` sind Emotes der Plattform als (start, ende inkl., emote) - Positionen
    in Zeichen (wie bei Twitch). Danach werden 7TV-Namen in den Textstücken ersetzt
    (nur ganze Wörter, Groß-/Kleinschreibung zählt)."""
    chunks: list[dict] = []
    pos = 0
    for start, end, emote in sorted(native or [], key=lambda x: x[0]):
        if start < pos or start >= len(text):
            continue
        if start > pos:
            chunks.append({"t": "text", "v": text[pos:start]})
        chunks.append({"t": "emote", **emote})
        pos = end + 1
    if pos < len(text):
        chunks.append({"t": "text", "v": text[pos:]})

    parts: list[dict] = []
    for c in chunks:
        if c["t"] != "text" or not seventv:
            parts.append(c)
            continue
        for tok in re.split(r"(\s+)", c["v"]):
            if not tok:
                continue
            e = seventv.get(tok)
            if e:
                parts.append({"t": "emote", "name": tok, **e, "src": "7tv"})
            elif parts and parts[-1]["t"] == "text":
                parts[-1]["v"] += tok
            else:
                parts.append({"t": "text", "v": tok})
    return parts


# --- Sammelstelle ----------------------------------------------------------------

class ChatHub:
    def __init__(self, cfg: dict, save: Callable[[dict], None]) -> None:
        self.cfg = cfg
        self._save = save
        self.messages: deque = deque(maxlen=KEEP)
        self.removed: deque = deque(maxlen=KEEP)   # (seq, msg_id)
        self.seq = 0
        self.status: dict[str, dict] = {p: {"state": "off", "detail": ""} for p in PLATFORMS}
        self.seventv = SevenTV()
        self._tasks: dict[str, asyncio.Task] = {}
        self._emote_task: asyncio.Task | None = None
        self.twitch_room_id = ""
        self.yt_chat_id = ""          # Live-Chat-ID des laufenden YouTube-Streams ("" = offline)
        # Neue YouTube-Nachricht an den Bot (Chat-Befehle): fn(item)
        self.on_youtube: Callable[[dict], None] | None = None
        self.badges: dict[str, dict] = {}   # Twitch: "set/version" -> {url, title}

    @property
    def settings(self) -> dict:
        s = self.cfg.setdefault("live_chat", {})
        for k, v in DEFAULT_SETTINGS.items():
            s.setdefault(k, {})
            for kk, vv in v.items():
                s[k].setdefault(kk, vv)
        return s

    def filter_reason(self, platform: str, user: str, text: str) -> str:
        """Grund, warum eine Nachricht ausgeblendet wird ("" = anzeigen)."""
        f = self.settings["filters"]
        name = (user or "").strip().lstrip("@").lower()
        body = (text or "").strip()
        if f.get("tally") and platform == "twitch" and self._from_tally(name, body):
            return "Tally"
        if f.get("tally") and platform == "youtube" and youtube_api.is_own_echo(body):
            return "Tally"
        if f.get("bots"):
            own = {n.strip().lstrip("@").lower() for n in re.split(r"[,;\s]+", f.get("bot_names") or "") if n.strip()}
            chat_bot = self.cfg.get("chat_bot", {})
            if not chat_bot.get("use_broadcaster", True) and chat_bot.get("login"):
                own.add(chat_bot["login"].lower())        # Tallys eigener Chat-Bot
            if name in own or (platform == "twitch" and name in KNOWN_BOTS):
                return "Bot"
        if f.get("commands") and body.startswith("!") and len(body) > 1 and not body[1].isspace():
            return "Befehl"
        if f.get("links") and LINK_RE.search(body):
            return "Link"
        words = [w.strip().lower() for w in re.split(r"[,;\n]+", f.get("words") or "") if w.strip()]
        if words and any(w in body.lower() for w in words):
            return "Wortfilter"
        return ""

    def _from_tally(self, name: str, body: str) -> bool:
        """Kam die Nachricht gerade erst von Tally selbst (Vote-Bestätigung, Antwort)?"""
        from . import twitch as twitch_api
        cutoff = time.time() - TALLY_ECHO_SECONDS
        sender = self.cfg.get("chat_bot", {}).get("login") if not self.cfg.get("chat_bot", {}).get(
            "use_broadcaster", True) else self.cfg.get("broadcaster", {}).get("login")
        if sender and name != sender.lower():
            return False
        norm = " ".join(body.split())
        return any(ts >= cutoff and " ".join(msg.split()) == norm for ts, msg in twitch_api.SENT_MESSAGES)

    def public_settings(self) -> dict:
        s = {k: dict(v) for k, v in self.settings.items()}
        s["youtube"]["api_key_set"] = bool(s["youtube"].pop("api_key", ""))
        s["twitch"]["default_channel"] = self.cfg.get("broadcaster", {}).get("login", "")
        return s

    def set_status(self, platform: str, state: str, detail: str = "") -> None:
        old = self.status.get(platform, {})
        if old.get("state") != state or old.get("detail") != detail:
            self.status[platform] = {"state": state, "detail": detail, "since": time.time()}
            if state in ("live", "error"):
                (log.info if state == "live" else log.warning)("Live-Chat %s: %s%s", platform,
                                                               state, f" ({detail})" if detail else "")

    # --- Nachrichten ---
    def add(self, platform: str, user: str, text: str, *, color: str = "", msg_id: str = "", user_id: str = "",
            native: list | None = None, highlight: str = "", role: str = "",
            badges: list | None = None) -> dict:
        self.seq += 1
        msg = {
            "seq": self.seq, "id": msg_id or f"{platform}-{self.seq}", "platform": platform, "ts": time.time(),
            "user": user or "?", "user_id": user_id, "color": color or name_color(user), "role": role,
            "badges": badges or [],
            "text": text, "parts": build_parts(text, self.seventv.emotes, native), "highlight": highlight,
            "hidden": self.filter_reason(platform, user, text),
        }
        self.messages.append(msg)
        return msg

    def delete(self, platform: str, msg_id: str | None = None, user_id: str | None = None) -> int:
        """Nachrichten entfernen (Moderation). Ohne id/user_id: alles der Plattform."""
        gone = [m for m in self.messages if m["platform"] == platform and (
            (msg_id and m["id"] == msg_id) or (user_id and m["user_id"] == user_id) or (not msg_id and not user_id))]
        for m in gone:
            self.messages.remove(m)
            self.seq += 1
            self.removed.append((self.seq, m["id"]))
        return len(gone)

    def since(self, after: int = 0, limit: int = 100, include_hidden: bool = True) -> dict:
        msgs = [m for m in self.messages if m["seq"] > after and (include_hidden or not m.get("hidden"))][-limit:]
        return {"seq": self.seq, "messages": msgs, "removed": [i for s, i in self.removed if s > after],
                "status": self.status, "emotes": len(self.seventv.emotes)}

    # --- Quellen starten/stoppen ---
    def start(self) -> None:
        self.stop()
        s = self.settings
        loop = asyncio.get_running_loop()
        self._emote_task = loop.create_task(self._emote_loop())
        for p in PLATFORMS:
            conf = s[p]
            ready = conf.get("enabled") and {
                "twitch": lambda: bool(conf.get("channel") or self.cfg.get("broadcaster", {}).get("login")),
                "youtube": lambda: bool((conf.get("api_key") or youtube_api.is_connected(self.cfg))
                                        and self._yt_channel()),
                "tiktok": lambda: bool(conf.get("username")),
            }[p]()
            if not ready:
                self.set_status(p, "off", "" if not conf.get("enabled") else "nicht eingerichtet")
                continue
            runner = {"twitch": self._twitch, "youtube": self._youtube, "tiktok": self._tiktok}[p]
            self._tasks[p] = loop.create_task(self._guard(p, runner))

    def stop(self) -> None:
        for t in list(self._tasks.values()) + ([self._emote_task] if self._emote_task else []):
            t.cancel()
        self._tasks.clear()
        self._emote_task = None
        self.yt_chat_id = ""
        for p in PLATFORMS:
            if self.status[p]["state"] != "off":
                self.set_status(p, "off")

    async def _guard(self, platform: str, runner) -> None:
        """Quelle am Laufen halten: nach Fehlern mit wachsender Pause neu verbinden."""
        delay = 3
        while True:
            try:
                self.set_status(platform, "connecting")
                await runner()
                delay = 3
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.set_status(platform, "error", str(e)[:200] or type(e).__name__)
                delay = min(120, delay * 2)
            await asyncio.sleep(delay + random.random())

    async def _emote_loop(self) -> None:
        while True:
            twitch_id = self.twitch_room_id or self.cfg.get("broadcaster", {}).get("user_id") or None
            await self.seventv.load(twitch_id)
            await self._load_badges(twitch_id)
            for _ in range(SEVENTV_REFRESH):
                await asyncio.sleep(1)
                # Raum-ID kam erst nach dem Laden (anderer Kanal): sofort neu laden
                if self.twitch_room_id and self.twitch_room_id != self.seventv.loaded_for:
                    break

    async def _load_badges(self, twitch_id: str | None) -> None:
        """Twitch-Badges (global + Kanal) über die Helix-API mit dem Broadcaster-Zugang."""
        from . import twitch as twitch_api
        try:
            async with aiohttp.ClientSession(timeout=TIMEOUT) as s:
                badges = await twitch_api.get_chat_badges(s, self.cfg)
                if twitch_id:
                    badges.update(await twitch_api.get_chat_badges(s, self.cfg, twitch_id))
        except Exception as e:  # noqa: BLE001 - Badges sind Beiwerk
            log.warning("Twitch-Badges nicht geladen: %s", e)
            return
        if badges:
            self.badges = badges

    def twitch_badges(self, tag: str) -> list[dict]:
        """Badges aus dem IRC-Tag ``badges=broadcaster/1,subscriber/12`` als Bilder."""
        out = []
        for item in filter(None, (tag or "").split(",")):
            badge = self.badges.get(item)
            if not badge:   # unbekannte Version (z. B. neue Abo-Stufe): irgendeine aus dem Set
                prefix = item.split("/")[0] + "/"
                badge = next((v for k, v in self.badges.items() if k.startswith(prefix)), None)
            if badge and badge.get("url"):
                out.append({"url": badge["url"], "title": badge["title"]})
        return out

    # --- Twitch (IRC, anonym) ---
    async def _twitch(self) -> None:
        channel = (self.settings["twitch"].get("channel") or self.cfg.get("broadcaster", {}).get("login", "")).lower().lstrip("#")
        nick = f"justinfan{random.randint(10000, 99999)}"
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(TWITCH_IRC, heartbeat=60) as ws:
                await ws.send_str("CAP REQ :twitch.tv/tags twitch.tv/commands")
                await ws.send_str("PASS SCHMOOPIIE")
                await ws.send_str(f"NICK {nick}")
                await ws.send_str(f"JOIN #{channel}")
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        break
                    for line in msg.data.split("\r\n"):
                        if line:
                            reply = self.handle_irc(line, channel)
                            if reply:
                                await ws.send_str(reply)
        raise ConnectionError("Verbindung zu Twitch getrennt")

    def handle_irc(self, line: str, channel: str = "") -> str | None:
        tags, prefix, command, params = parse_irc(line)
        if command == "PING":
            return "PONG :" + (params[-1] if params else "tmi.twitch.tv")
        if command == "ROOMSTATE":
            self.twitch_room_id = tags.get("room-id", self.twitch_room_id)
            self.set_status("twitch", "live", f"#{channel}" if channel else "")
        elif command == "PRIVMSG" and len(params) >= 2:
            text = params[1]
            action = text.startswith("\x01ACTION ") and text.endswith("\x01")
            if action:
                text = text[8:-1]
            user = tags.get("display-name") or prefix.split("!")[0]
            native = []
            for spec in filter(None, (tags.get("emotes") or "").split("/")):
                eid, _, ranges = spec.partition(":")
                for rg in ranges.split(","):
                    a, _, b = rg.partition("-")
                    if a.isdigit() and b.isdigit():
                        native.append((int(a), int(b), {"name": text[int(a):int(b) + 1],
                                                        "url": TWITCH_EMOTE.format(id=eid), "zw": False, "src": "twitch"}))
            self.add("twitch", user, text, color=tags.get("color", ""), msg_id=tags.get("id", ""),
                     user_id=tags.get("user-id", ""), native=native,
                     badges=self.twitch_badges(tags.get("badges") or ""),
                     highlight="action" if action else "")
        elif command == "CLEARMSG":
            self.delete("twitch", msg_id=tags.get("target-msg-id"))
        elif command == "CLEARCHAT":
            self.delete("twitch", user_id=tags.get("target-user-id") or None)
        elif command == "RECONNECT":
            raise ConnectionError("Twitch bittet um Neuverbindung")
        return None

    # --- YouTube (offizielle Data API v3) ---
    def _yt_channel(self) -> str:
        """Kanal aus den Einstellungen, sonst der verbundene eigene Kanal."""
        return (self.settings["youtube"].get("channel") or "").strip() or \
            youtube_api.settings(self.cfg).get("channel_id", "")

    async def _youtube(self) -> None:
        conf = self.settings["youtube"]
        key = conf["api_key"]
        self.yt_chat_id = ""
        async with aiohttp.ClientSession(timeout=TIMEOUT) as s:
            async def get(path: str, **params) -> dict:
                # Mit verbundenem Konto über dessen Anmeldung, sonst mit API-Schlüssel
                headers, query = {}, dict(params)
                token = await youtube_api.access_token(s, self.cfg) if youtube_api.is_connected(self.cfg) else None
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                elif key:
                    query["key"] = key
                else:
                    raise RuntimeError("YouTube-Anmeldung abgelaufen und kein API-Schlüssel eingetragen")
                youtube_api.quota.add(youtube_api.COST["list"] if path == "liveChat/messages"
                                      else youtube_api.COST["small"])
                async with s.get(f"{YT_API}/{path}", params=query, headers=headers) as r:
                    body = await r.json(content_type=None)
                    if r.status != 200:
                        reason = ((body.get("error") or {}).get("errors") or [{}])[0].get("reason", "")
                        msg = (body.get("error") or {}).get("message") or f"HTTP {r.status}"
                        if reason in ("quotaExceeded", "dailyLimitExceeded"):
                            youtube_api.quota.exhausted()
                            raise RuntimeError("YouTube-Tageskontingent aufgebraucht (setzt sich um 9 Uhr zurück)")
                        if reason in ("keyInvalid", "badRequest") and "key" in msg.lower():
                            raise RuntimeError("YouTube-API-Schlüssel ungültig")
                        raise RuntimeError(f"YouTube: {msg}")
                    return body

            chat_id = ""
            while not chat_id:
                chat_id = await self._yt_find_chat(get, self._yt_channel())
                if not chat_id:
                    self.set_status("youtube", "offline", "kein Livestream")
                    await asyncio.sleep(YT_OFFLINE_CHECK)
            self.set_status("youtube", "live")
            self.yt_chat_id = chat_id
            token, first = None, True
            while True:
                params = {"liveChatId": chat_id, "part": "snippet,authorDetails", "maxResults": 200}
                if token:
                    params["pageToken"] = token
                body = await get("liveChat/messages", **params)
                if body.get("offlineAt"):
                    self.yt_chat_id = ""
                    self.set_status("youtube", "offline", "Livestream beendet")
                    return
                items = body.get("items") or []
                # Beim ersten Abruf nur die letzten 20 zeigen, und alte Befehle nicht beantworten
                for item in items[-20:] if first else items:
                    self.handle_youtube(item, fresh=not first)
                first = False
                token = body.get("nextPageToken")
                wait = max(int(body.get("pollingIntervalMillis") or 0) / 1000,
                           max(YT_MIN_POLL, int(conf.get("poll_seconds") or 10)))
                await asyncio.sleep(wait)

    @staticmethod
    def yt_target(channel: str) -> tuple[str, str]:
        """Eingabe deuten: ('video', ID) | ('channel', UC…) | ('handle', @name)."""
        c = (channel or "").strip()
        m = re.search(r"(?:v=|youtu\.be/|/live/)([A-Za-z0-9_-]{11})", c)
        if m:
            return "video", m.group(1)
        m = re.search(r"(UC[A-Za-z0-9_-]{22})", c)
        if m:
            return "channel", m.group(1)
        m = re.search(r"@([A-Za-z0-9._-]{3,30})", c)
        if m:
            return "handle", "@" + m.group(1)
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", c):
            return "video", c
        return "handle", "@" + c.lstrip("@")

    async def _yt_find_chat(self, get, channel: str) -> str:
        """Live-Chat-ID des laufenden Streams (sparsam: ca. 2-3 Einheiten je Suche)."""
        kind, value = self.yt_target(channel)
        video_ids: list[str] = []
        if kind == "video":
            video_ids = [value]
        else:
            if kind == "handle":
                body = await get("channels", part="id", forHandle=value)
                items = body.get("items") or []
                if not items:
                    raise RuntimeError(f"YouTube-Kanal {value} nicht gefunden")
                value = items[0]["id"]
            uploads = "UU" + value[2:]
            body = await get("playlistItems", part="contentDetails", playlistId=uploads, maxResults=5)
            video_ids = [i["contentDetails"]["videoId"] for i in body.get("items") or []]
        if not video_ids:
            return ""
        body = await get("videos", part="liveStreamingDetails", id=",".join(video_ids))
        for v in body.get("items") or []:
            d = v.get("liveStreamingDetails") or {}
            if d.get("activeLiveChatId") and not d.get("actualEndTime"):
                return d["activeLiveChatId"]
        return ""

    def handle_youtube(self, item: dict, fresh: bool = False) -> None:
        sn, au = item.get("snippet") or {}, item.get("authorDetails") or {}
        t = sn.get("type")
        if t == "messageDeletedEvent":
            self.delete("youtube", msg_id=(sn.get("messageDeletedDetails") or {}).get("deletedMessageId"))
            return
        if t == "userBannedEvent":
            self.delete("youtube", user_id=((sn.get("userBannedDetails") or {}).get("bannedUserDetails") or {}).get("channelId"))
            return
        text = sn.get("displayMessage") or ""
        highlight = ""
        if t in ("superChatEvent", "superStickerEvent"):
            details = sn.get("superChatDetails") or sn.get("superStickerDetails") or {}
            highlight = f"Super Chat {details.get('amountDisplayString', '')}".strip()
            text = details.get("userComment") or text
        elif t == "newSponsorEvent":
            highlight = "Neues Mitglied"
        elif t not in ("textMessageEvent", None):
            return
        role = ("owner" if au.get("isChatOwner") else "mod" if au.get("isChatModerator")
                else "sub" if au.get("isChatSponsor") else "")
        self.add("youtube", au.get("displayName") or "?", text, msg_id=item.get("id", ""),
                 user_id=au.get("channelId", ""), highlight=highlight, role=role)
        if fresh and t == "textMessageEvent" and self.on_youtube:
            try:
                self.on_youtube(item)
            except Exception as e:  # noqa: BLE001
                log.error("YouTube-Nachricht konnte nicht ausgewertet werden: %s", e)

    # --- TikTok (optional, TikTokLive) ---
    async def _tiktok(self) -> None:
        try:
            from TikTokLive import TikTokLiveClient
            from TikTokLive.client.errors import UserOfflineError
            from TikTokLive.events import CommentEvent, ConnectEvent, DisconnectEvent
        except ImportError:
            self.set_status("tiktok", "error", "TikTok-Unterstützung ist nicht installiert (Paket TikTokLive)")
            await asyncio.sleep(3600)
            return
        username = self.settings["tiktok"]["username"].strip().lstrip("@")
        client = TikTokLiveClient(unique_id=f"@{username}")

        @client.on(ConnectEvent)
        async def _connected(_e) -> None:
            self.set_status("tiktok", "live", f"@{username}")

        @client.on(CommentEvent)
        async def _comment(e) -> None:
            user = getattr(e, "user", None)
            name = getattr(user, "nickname", "") or getattr(user, "unique_id", "") or "?"
            self.add("tiktok", name, getattr(e, "comment", None) or getattr(e, "content", "") or "",
                     user_id=str(getattr(user, "id", "") or ""))

        @client.on(DisconnectEvent)
        async def _disconnected(_e) -> None:
            self.set_status("tiktok", "connecting", "Verbindung getrennt")

        try:
            await client.connect()
        except UserOfflineError:
            self.set_status("tiktok", "offline", "nicht live")
            await asyncio.sleep(60)
        finally:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass


def parse_irc(line: str) -> tuple[dict, str, str, list[str]]:
    """IRC-Zeile mit Twitch-Tags zerlegen: (tags, prefix, befehl, parameter)."""
    tags: dict[str, str] = {}
    if line.startswith("@"):
        raw, _, line = line[1:].partition(" ")
        for kv in raw.split(";"):
            k, _, v = kv.partition("=")
            tags[k] = (v.replace("\\s", " ").replace("\\:", ";").replace("\\\\", "\\")
                       .replace("\\r", "\r").replace("\\n", "\n"))
    prefix = ""
    if line.startswith(":"):
        prefix, _, line = line[1:].partition(" ")
    trailing = None
    if " :" in line:
        line, _, trailing = line.partition(" :")
    parts = line.split()
    command = parts[0] if parts else ""
    params = parts[1:] + ([trailing] if trailing is not None else [])
    return tags, prefix, command, params
