"""Discord: Tally postet über einen Kanal-Webhook in den Discord des Streamers.

Ein Webhook ist eine geheime Adresse, die Discord für genau einen Kanal
erzeugt (Kanal bearbeiten → Integrationen → Webhooks). Wer sie kennt, kann in
diesen Kanal schreiben, mehr nicht. Ein eigener Discord-Bot ist dafür nicht
nötig.

Bisher gibt es eine Nachricht: die Stream-Zusammenfassung (Votes je Spiel,
Top-Aufsteiger, knappstes Rennen). Sie geht auf Knopfdruck raus oder auf
Wunsch automatisch, sobald der Stream vorbei ist.
"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone

import aiohttp

from .logging_setup import get_logger

log = get_logger("votebot.discord")

WEBHOOK_RE = re.compile(r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/webhooks/(\d{5,25})/([\w-]{20,})/?$")
DESC_LIMIT = 4000        # Discord erlaubt 4096 Zeichen in der Embed-Beschreibung
EMBED_COLOR = 0x8B7BFF   # Tally-Violett
TIMEOUT = aiohttp.ClientTimeout(total=15)

SUMMARY_DEFAULTS = {
    "auto": False,          # nach Streamende automatisch posten
    "max_games": 30,        # so viele Spiele unter „Voting-Spitzenreiter“
    "risers": True,         # „Top-Aufsteiger“ zeigen
    "max_risers": 15,
    "race": True,           # „… fehlen nur noch N Votes, um #X zu erreichen!“
    "leaderboard": True,    # Link „Zum Leaderboard“
    "leaderboard_url": "",  # leer = Link zum verbundenen Google Sheet
    "title": "📊 Stream-Zusammenfassung 📊",
}


class DiscordError(Exception):
    pass


def valid_webhook(url: str) -> bool:
    return bool(WEBHOOK_RE.match((url or "").strip()))


def _md(text: str) -> str:
    """Discord-Markdown in Spielnamen entschärfen (z. B. Sternchen, Unterstriche)."""
    return re.sub(r"([\\*_~`|>#\[\]])", r"\\\1", str(text))


def _votes(n: int) -> str:
    return f"+{n} Vote" if n == 1 else f"+{n} Votes"


def _places(n: int) -> str:
    return f"+{n} Platz" if n == 1 else f"+{n} Plätze"


def closest_race(standings: list[dict]) -> dict | None:
    """Das Spiel, dem am wenigsten Votes zum nächsten Platz fehlen.

    Gleichstand wird nach Namen sortiert; zum Überholen braucht es deshalb
    einen Vote mehr als das Spiel davor. Bei gleich knappen Rennen gewinnt
    das weiter oben."""
    best = None
    for prev, cur in zip(standings, standings[1:]):
        need = int(prev["votes"]) - int(cur["votes"]) + 1
        if need < 1:
            continue
        if best is None or need < best["need"]:
            best = {"name": cur["name"], "need": need, "target": prev["rank"]}
    return best


def build_summary(session: dict, standings: list[dict], opts: dict, leaderboard_url: str = "") -> dict:
    """Baut den Discord-Embed für eine Session. ``standings`` ist der aktuelle
    Stand ([{rank, votes, name}]), ``session["start_ranks"]`` der Stand zu
    Beginn der Session (falls bekannt)."""
    o = dict(SUMMARY_DEFAULTS, **(opts or {}))
    ranks = {s["name"]: s["rank"] for s in standings}
    start = session.get("start_ranks") or {}
    by_game = session.get("by_game") or {}

    def label(name: str) -> str:
        r = ranks.get(name)
        return f"#{r} {_md(name)}" if r else _md(name)

    parts: list[str] = []
    top = sorted(((g, int(p)) for g, p in by_game.items() if int(p) > 0), key=lambda kv: (-kv[1], kv[0]))
    if top:
        shown = top[: max(1, int(o["max_games"]))]
        lines = [f"✨ {label(g)}: {_votes(p)}" for g, p in shown]
        if len(top) > len(shown):
            lines.append(f"… und {len(top) - len(shown)} weitere")
        parts.append("**Voting-Spitzenreiter**\n" + "\n".join(lines))
    else:
        parts.append("In diesem Stream gab es keine Votes.")

    if o["risers"] and start:
        risers = []
        for name, r_now in ranks.items():
            r_then = start.get(name)
            if r_then and r_then > r_now:
                risers.append((name, r_then - r_now, r_now))
        risers.sort(key=lambda t: (-t[1], t[2]))
        if risers:
            lines = [f"⬆️ {label(n)}: {_places(d)}" for n, d, _ in risers[: max(1, int(o["max_risers"]))]]
            parts.append("**Top-Aufsteiger**\n" + "\n".join(lines))

    if o["race"]:
        race = closest_race(standings)
        if race:
            need = "1 Vote" if race["need"] == 1 else f"{race['need']} Votes"
            parts.append(f"🚀 **{_md(race['name'])}** fehlen nur noch {need}, um #{race['target']} zu erreichen!")

    if o["leaderboard"] and leaderboard_url:
        parts.append(f"👉 [Zum Leaderboard]({leaderboard_url})")

    desc = "\n\n".join(parts)
    if len(desc) > DESC_LIMIT:
        desc = desc[: DESC_LIMIT - 2].rsplit("\n", 1)[0] + "\n…"
    ended = session.get("ended_at") or session.get("last_vote_at") or time.time()
    votes, voters = int(session.get("votes", 0)), int(session.get("voters", 0))
    return {
        "title": o["title"] or SUMMARY_DEFAULTS["title"],
        "description": desc,
        "color": EMBED_COLOR,
        "footer": {"text": f"{votes} Einlösungen · {voters} Zuschauer · Tally"},
        "timestamp": datetime.fromtimestamp(float(ended), tz=timezone.utc).isoformat(),
    }


class DiscordPoster:
    def __init__(self, cfg: dict, history, standings, save) -> None:
        self.cfg = cfg
        self.history = history
        self.standings = standings        # async () -> [{rank, votes, name}]
        self.save = save
        self.last: dict = {}              # letzter Versand fürs Dashboard
        self.session_factory = lambda: aiohttp.ClientSession(timeout=TIMEOUT)

    @property
    def conf(self) -> dict:
        c = self.cfg.setdefault("discord", {})
        c.setdefault("webhook_url", "")
        c.setdefault("webhook_name", "")
        s = c.setdefault("summary", {})
        for k, v in SUMMARY_DEFAULTS.items():
            s.setdefault(k, v)
        return c

    @property
    def connected(self) -> bool:
        return valid_webhook(self.conf["webhook_url"])

    def leaderboard_url(self) -> str:
        own = (self.conf["summary"].get("leaderboard_url") or "").strip()
        if own:
            return own
        sid = self.cfg.get("sheets", {}).get("spreadsheet_id", "")
        return f"https://docs.google.com/spreadsheets/d/{sid}" if sid else ""

    # --- Webhook ----------------------------------------------------------------
    async def check(self, url: str) -> dict:
        """Fragt Discord nach dem Webhook (ohne etwas zu posten)."""
        url = (url or "").strip()
        if not valid_webhook(url):
            raise DiscordError("Das ist keine Discord-Webhook-Adresse. Sie beginnt mit "
                               "https://discord.com/api/webhooks/…")
        try:
            async with self.session_factory() as s, s.get(url) as r:
                if r.status in (401, 404):
                    raise DiscordError("Discord kennt diesen Webhook nicht (mehr). Wurde er gelöscht? "
                                       "Lege im Kanal einen neuen an und kopiere die Adresse erneut.")
                if r.status != 200:
                    raise DiscordError(f"Discord antwortet gerade nicht wie erwartet ({r.status}).")
                data = await r.json()
        except aiohttp.ClientError as e:
            raise DiscordError(f"Discord ist gerade nicht erreichbar ({e.__class__.__name__}).") from e
        return {"name": data.get("name") or "", "channel_id": data.get("channel_id") or ""}

    async def send(self, payload: dict) -> None:
        url = self.conf["webhook_url"]
        if not valid_webhook(url):
            raise DiscordError("Discord ist nicht verbunden.")
        payload = dict(payload, allowed_mentions={"parse": []})   # niemals @everyone o. Ä. auslösen
        for attempt in range(2):
            try:
                async with self.session_factory() as s, s.post(url, json=payload, params={"wait": "true"}) as r:
                    if r.status in (200, 204):
                        return
                    if r.status == 429 and attempt == 0:
                        body = await r.json(content_type=None)
                        await asyncio.sleep(min(float((body or {}).get("retry_after", 2)), 30))
                        continue
                    text = (await r.text())[:200]
                    if r.status in (401, 404):
                        raise DiscordError("Discord kennt den Webhook nicht mehr. Bitte im Tab Discord neu verbinden.")
                    raise DiscordError(f"Discord hat die Nachricht abgelehnt ({r.status}): {text}")
            except aiohttp.ClientError as e:
                raise DiscordError(f"Discord ist gerade nicht erreichbar ({e.__class__.__name__}).") from e
        raise DiscordError("Discord bremst gerade (zu viele Nachrichten). Bitte gleich noch einmal.")

    # --- Zusammenfassung -------------------------------------------------------
    def _session(self, session_id: str | None) -> dict | None:
        if session_id:
            return self.history.get(session_id)
        return self.history.get(self.history.sessions[-1]["id"]) if self.history.sessions else None

    async def preview(self, session_id: str | None = None) -> dict | None:
        sess = self._session(session_id)
        if sess is None:
            return None
        embed = build_summary(sess, await self.standings(), self.conf["summary"], self.leaderboard_url())
        return {"session_id": sess["id"], "embed": embed, "posted_at": sess.get("discord_posted_at")}

    async def post_summary(self, session_id: str | None = None, auto: bool = False) -> dict:
        sess = self._session(session_id)
        if sess is None:
            raise DiscordError("Es gibt noch keine Session mit Votes.")
        embed = build_summary(sess, await self.standings(), self.conf["summary"], self.leaderboard_url())
        try:
            await self.send({"embeds": [embed]})
        except DiscordError as e:
            self.last = {"at": time.time(), "ok": False, "error": str(e), "auto": auto}
            raise
        self.history.mark(sess["id"], discord_posted_at=time.time())
        self.last = {"at": time.time(), "ok": True, "session_id": sess["id"], "auto": auto}
        log.info("Stream-Zusammenfassung in Discord gepostet (%s).", "automatisch" if auto else "von Hand")
        return self.last

    async def stream_ended(self, live_since: float) -> None:
        """Vom Stream-Wächter nach dem Streamende aufgerufen."""
        if not (self.connected and self.conf["summary"]["auto"]):
            return
        sess = self._session(None)
        if sess is None or sess.get("discord_posted_at"):
            return
        if float(sess.get("last_vote_at") or 0) < (live_since or 0) - 60:
            return   # letzte Session stammt aus einem früheren Stream
        try:
            await self.post_summary(sess["id"], auto=True)
        except DiscordError as e:
            log.warning("Stream-Zusammenfassung konnte nicht in Discord gepostet werden: %s", e)

    def public(self) -> dict:
        c = self.conf
        return {
            "connected": self.connected,
            "webhook_name": c.get("webhook_name", ""),
            "summary": dict(c["summary"]),
            "leaderboard_auto": self.leaderboard_url() if not c["summary"].get("leaderboard_url") else "",
            "last": self.last,
        }

