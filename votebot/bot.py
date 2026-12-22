"""Kern-Bot: empfängt Channel-Point-Redemptions, matcht Spielnamen, verbucht
Votes im Sheet, sendet Chat-Benachrichtigungen und beantwortet AI-Rewards.

Neue Einlösungen kommen in Echtzeit über Twitch EventSub (WebSocket-Push).
Die Abfrage der offenen Einlösungen läuft als Sicherheitsnetz weiter: einmal
direkt nach jedem Verbindungsaufbau (holt alles nach, was währenddessen
einging), danach in großen Abständen. Fällt der Push aus, wird wie früher im
Sekundentakt abgefragt. Doppelte Zustellung verhindert ``processed_ids``.

Als start-/stopbare Tasks im laufenden Event-Loop (vom Web-Dashboard gesteuert).
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import time
import uuid
from datetime import date

import aiohttp
from . import advent, ai, alerts, birthdays, config as cfg_mod, events, matching, suggestions, trophyhour, twitch, youtube, ytvotes
from .commands import ChatCommands
from .history import SESSION_GAP, SessionHistory

# Sessionverlauf fürs Dashboard: Votes je Abschnitt von fünf Minuten.
TIMELINE_STEP = 300
from .unmatched import UnmatchedStore
from .logging_setup import get_logger
from .sheets import GoogleSheets, is_valid_game_name as is_valid_name
from .votesource import VoteSource

log = get_logger("votebot.bot")

# Abstand der Sicherheits-Abfrage, solange der Echtzeit-Push steht (Sekunden).
SAFETY_POLL_INTERVAL = 30.0

# Meilenstein-Meldungen im Chat, bewusst sparsam:
# - neuer Spitzenreiter höchstens alle LEADER_COOLDOWN Sekunden,
# - Votes-Marken nur bei MILESTONE_MARKS und danach alle 500,
# - zwischen zwei Meilenstein-Meldungen immer mindestens MILESTONE_COOLDOWN.
MILESTONE_COOLDOWN = 600
LEADER_COOLDOWN = 900
MILESTONE_MARKS = (100, 250, 500)
MILESTONE_STEP = 500

# Vote-Event: erlaubte Multiplikatoren und Dauer (Minuten).
EVENT_MULTIPLIERS = (2, 3)
EVENT_MINUTES = (5, 240)


def crossed_mark(old: int, new: int) -> int | None:
    """Höchste Votes-Marke, die zwischen ``old`` (exklusiv) und ``new``
    (inklusiv) überschritten wurde: 100, 250, 500, 1000, 1500, ..."""
    best = None
    for m in MILESTONE_MARKS:
        if old < m <= new:
            best = m
    step = MILESTONE_STEP
    k = max(old // step + 1, 2)  # ab 1000 alle 500
    while k * step <= new:
        if old < k * step:
            best = k * step
        k += 1
    return best


def load_processed_ids() -> set[str]:
    try:
        with open(cfg_mod.VOTE_IDS_FILE, "r", encoding="utf-8") as f:
            return {line.strip() for line in f if line.strip()}
    except FileNotFoundError:
        return set()


def save_processed_id(vote_id: str) -> None:
    with open(cfg_mod.VOTE_IDS_FILE, "a", encoding="utf-8") as f:
        f.write(f"{vote_id}\n")


# Random Vote: wie stark hohe Würfe seltener sind. Gewicht je Punktzahl k:
# exp(-stärke * (k - min) / (max - min)). "medium" ergibt eine Loot-Verteilung
# (bei 1-20 etwa Häufig 47 %, Ungewöhnlich 28 %, Selten 16 %, Episch 8 %,
# Legendär 1,5 %). Gleiche Werte stehen im Dashboard (RANDOM_CURVES in app.js).
RANDOM_CURVES = {"flat": 0.0, "light": 1.2, "medium": 2.0, "strong": 3.5}
DEFAULT_CURVE = "medium"


def roll_weights(lo: int, hi: int, curve: str | None = DEFAULT_CURVE) -> list[float]:
    """Relative Wahrscheinlichkeit jeder Punktzahl lo..hi (Summe 1)."""
    a = RANDOM_CURVES.get(curve or DEFAULT_CURVE, RANDOM_CURVES[DEFAULT_CURVE])
    span = max(1, hi - lo)
    w = [math.exp(-a * (k - lo) / span) for k in range(lo, hi + 1)]
    total = sum(w)
    return [x / total for x in w]


def reward_weight(reward: dict, random_range: dict | None = None) -> int:
    """Punkte, die eine Einlösung dieser Belohnung bringt. Beim Random Vote
    wird bei jeder Einlösung neu gewürfelt, im Bereich aus der Einstellung
    ``random_vote`` (Grenzen inklusive); hohe Würfe sind je nach ``curve``
    seltener (siehe ``RANDOM_CURVES``)."""
    kind = reward.get("kind", "vote")
    if kind == "random":
        rng = random_range or {}
        lo = max(1, int(rng.get("min", 1)))
        hi = max(lo, int(rng.get("max", 20)))
        return random.choices(range(lo, hi + 1), weights=roll_weights(lo, hi, rng.get("curve")))[0]
    if kind == "vote":
        return max(1, int(reward.get("weight", 1)))
    return 0




class VoteBot:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        # Vote-Liste: Google Sheet oder (Beta) Tallys eigene Liste, siehe votesource.py
        self.sheets = VoteSource(GoogleSheets())
        self.trophy = trophyhour.TrophyHour(self.sheets)
        self.suggestions = suggestions.SuggestionStore()
        self.birthdays = birthdays.BirthdayStore()
        # Subs, Bits usw.: warten auf Zuordnung durch den Streamer (siehe events.py)
        self.events = events.EventQueue()
        # Event-Meldungen von Twitch: "off", "live", "missing_scope" oder "error"
        self.events_state = "off"
        # YouTube: Vote-Befehle und Tally-Punkte für Aktivität (siehe ytvotes.py)
        self.ytvotes = ytvotes.YouTubeVotes()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.processed_ids: set[str] = load_processed_ids()
        self.unmatched = UnmatchedStore()
        self.history = SessionHistory()
        self.commands = ChatCommands(self)
        self.alerts = alerts.VoteAlerts(cfg)   # Einblendungen fürs OBS-Overlay
        # Chat-Befehle: "off" (abgeschaltet), "connecting", "live" oder
        # "missing_scope" (Konto muss neu angemeldet werden).
        self.chat_state = "off"
        self._chat_tasks: set[asyncio.Task] = set()
        # Vote-Event: {"multiplier", "started_at", "ends_at"} oder None
        self.event: dict | None = None
        self._event_task: asyncio.Task | None = None
        self._last_milestone = 0.0
        self._last_leader = 0.0
        self.running = False
        self.starting = False  # Start läuft gerade (Sheets-Verbindung kann dauern)
        self._tasks: list[asyncio.Task] = []
        # True, solange die EventSub-Verbindung steht und abonniert ist.
        self.push_live = False
        # Weckt den Listener sofort für eine Nachhol-Abfrage.
        self._poll_now = asyncio.Event()
        self.recent_votes: list[dict] = []
        self.stats = {
            "votes_processed": 0,
            "ai_answered": 0,
            "started_at": None,
            "votes_by_reward": {},
            "votes_by_game": {},  # Session: Summe der Vote-Gewichte pro Spiel
            "voters": {},         # Session: pro User {count, weight, games:{game:weight}}
            "timeline": {},       # Session: je 5 Minuten (Unix-Zeit des Abschnitts) [Votes, Einlösungen]
        }

    async def _start_ranks(self) -> dict | None:
        """Beginnt mit diesem Vote eine neue Session? Dann den Stand davor merken,
        damit die Stream-Zusammenfassung die Aufsteiger zeigen kann."""
        if not self.history.starting:
            return None
        try:
            return {s["name"]: s["rank"] for s in await self.sheets.get_standings()}
        except Exception as e:  # noqa: BLE001
            log.warning("Stand zu Session-Beginn nicht lesbar (Aufsteiger fehlen dann): %s", e)
            return None

    def resume_session(self) -> bool:
        """Beim Start von Tally: eine kurz zuvor unterbrochene Session mit allen
        Zahlen fortsetzen (Neustart mitten im Stream)."""
        s = self.history.resume()
        if s is None:
            return False
        self.stats["votes_processed"] = int(s.get("votes", 0))
        self.stats["votes_by_game"] = dict(s.get("by_game") or {})
        self.stats["votes_by_reward"] = dict(s.get("by_reward") or {})
        self.stats["voters"] = {u: dict(v, games=dict(v.get("games") or {}))
                                for u, v in (s.get("resume_voters") or {}).items()}
        self.stats["timeline"] = {k: list(v) for k, v in (s.get("timeline") or {}).items()}
        return True

    # --- Session folgt dem Stream (Stream-Wächter) ----------------------------
    def stream_started(self, started_at: float) -> None:
        """Stream ist live: stammt die offene Session aus einem früheren Stream
        (letzter Vote vor diesem Streambeginn), beginnt mit dem nächsten Vote
        eine neue. Greift auch, wenn Tally beim letzten Streamende nicht lief."""
        cur = self.history._current()
        if cur is not None and float(cur.get("last_vote_at") or 0) < started_at - 60:
            log.info("Neuer Stream - die Session vom letzten Stream wird abgeschlossen.")
            self.reset_session_stats()

    def stream_ended(self) -> None:
        """Stream ist vorbei (nach der Wartezeit des Stream-Wächters): Session schließen."""
        if self.history.current_id is not None:
            log.info("Stream beendet - Session abgeschlossen.")
            self.reset_session_stats()

    def reset_session_stats(self) -> None:
        """Setzt die Session-Statistiken zurück (z. B. zu Stream-Beginn). Die
        bisherige Session wird im Verlauf abgeschlossen."""
        self.history.end()
        self.stats["votes_processed"] = 0
        self.stats["ai_answered"] = 0
        self.stats["votes_by_reward"] = {}
        self.stats["votes_by_game"] = {}
        self.stats["voters"] = {}
        self.stats["timeline"] = {}
        self.recent_votes = []
        log.info("Session-Statistiken zurückgesetzt.")

    # --- Lebenszyklus ----------------------------------------------------
    def start_blocker(self) -> str | None:
        """Warum der Bot gerade nicht starten kann, oder None. Eine Vote-Liste ist
        dafür nicht nötig: ohne sie laufen alle anderen Funktionen (Chat-Befehle,
        YouTube, Death Counter …), nur Votes werden erstattet."""
        if not cfg_mod.is_setup_complete(self.cfg):
            return "Bitte zuerst die Einrichtung abschließen (Twitch-Login)."
        if cfg_mod.is_twitch_skipped(self.cfg):
            return ("Twitch ist nicht verbunden: Tally läuft gerade nur mit den Trophäen-Funktionen. "
                    "Für Votes und Chat unter Einrichtung bei Twitch anmelden.")
        return None

    def vote_list_missing(self) -> bool:
        """Weder Google Sheet noch Tallys eigene Liste eingerichtet."""
        return not getattr(self.sheets, "tally", False) and not cfg_mod.is_sheets_verified(self.cfg)

    async def start(self) -> None:
        # Ein zweiter Klick, während der erste Start noch auf Google wartet,
        # darf keinen zweiten Satz Schleifen starten (sonst zählt jeder Vote doppelt).
        if self.running or self.starting:
            return
        self.starting = True
        try:
            log.info("Bot wird gestartet...")
            if self.vote_list_missing():
                log.warning("Keine Vote-Liste eingerichtet: Tally läuft, zählt aber keine Votes. "
                            "Eingelöste Vote-Belohnungen werden erstattet.")
            else:
                try:
                    await self.sheets.connect(self.cfg)
                except Exception as e:  # noqa: BLE001
                    log.error("Google Sheets konnte nicht verbunden werden: %s", e)
                    raise
        finally:
            self.starting = False

        self.running = True
        self.stats["started_at"] = time.time()
        self._tasks = [
            asyncio.create_task(self._listener(), name="votebot-listener"),
            asyncio.create_task(self._eventsub(), name="votebot-eventsub"),
            asyncio.create_task(self._processor(), name="votebot-processor"),
            asyncio.create_task(self._yt_points_loop(), name="votebot-yt-points"),
        ]
        # Schreibt ein eigener Chat-Bot-Account, liest er den Chat über eine
        # eigene Verbindung (sein Token gehört zu einem anderen Nutzer).
        if self._chat_account() == "chat_bot":
            self._tasks.append(asyncio.create_task(self._eventsub_chatbot(), name="votebot-chat"))
        log.info("Bot läuft - überwache Votes für Kanal '%s'.",
                 self.cfg["broadcaster"].get("login", "?"))

    async def stop(self) -> None:
        if not self.running:
            return
        log.info("Bot wird gestoppt...")
        self.running = False
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._tasks = []
        self.push_live = False
        self.chat_state = "off"
        log.info("Bot gestoppt.")

    # --- Manueller Vote (vom Dashboard) ----------------------------------
    def enqueue_manual(self, game: str, count: int) -> None:
        entry = {
            "user_name": self.cfg.get("manual_vote_user", "Dashboard"),
            "user_input": game.strip(),
            "id": f"manual_{int(time.time() * 1000)}",
        }
        self.queue.put_nowait({"entry": entry, "kind": "manual", "weight": count, "reward_id": None})
        log.info("Manueller Vote eingereiht: '%s' (+%d).", game, count)

    # --- Listener --------------------------------------------------------
    def _vote_rewards(self) -> list[dict]:
        return [r for r in self.cfg.get("rewards", []) if r.get("reward_id")]

    def _is_foreign(self, reward_id: str | None) -> bool:
        """Belohnung nicht von Tally angelegt (von Hand oder andere App): Tally zählt
        sie nur mit. Abhaken oder Punkte erstatten erlaubt Twitch dann nicht."""
        return any(r.get("reward_id") == reward_id and r.get("foreign") for r in self.cfg.get("rewards", []))

    async def _listener(self) -> None:
        async with aiohttp.ClientSession() as session:
            while self.running:
                try:
                    if not await twitch.ensure_valid_token(session, self.cfg, "broadcaster"):
                        log.warning("Broadcaster-Token ungültig - warte 60s.")
                        await asyncio.sleep(60)
                        continue

                    # Fremde Belohnungen kann nur der Push liefern (die Abfrage lässt
                    # Twitch nur der App zu, die sie angelegt hat).
                    rewards = [r for r in self._vote_rewards() if not r.get("foreign")]
                    if not rewards:
                        await asyncio.sleep(10)
                        continue

                    # Alle Belohnungen gleichzeitig abfragen statt nacheinander.
                    results = await asyncio.gather(
                        *(twitch.get_redemptions(session, self.cfg, r["reward_id"]) for r in rewards),
                        return_exceptions=True,
                    )
                    found_new = False
                    for reward, redemptions in zip(rewards, results):
                        rid = reward["reward_id"]
                        if isinstance(redemptions, twitch.TwitchError):
                            break  # Token-Problem -> nächster Zyklus
                        if isinstance(redemptions, BaseException):
                            raise redemptions
                        for entry in redemptions:
                            if self._enqueue_redemption(reward, entry):
                                found_new = True

                    if self.push_live:
                        # Push liefert in Echtzeit - nur noch selten nachsehen,
                        # oder sofort, wenn die Verbindung neu aufgebaut wurde.
                        await self._wait_poll(SAFETY_POLL_INTERVAL)
                    else:
                        await self._wait_poll(0.5 if found_new else 2.0)
                except aiohttp.ClientConnectorError as e:
                    log.warning("Verbindungsfehler im Listener: %s - warte 15s.", e)
                    await asyncio.sleep(15)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    log.error("Unerwarteter Fehler im Listener: %s", e)
                    await asyncio.sleep(10)

    def _enqueue_redemption(self, reward: dict, entry: dict) -> bool:
        """Reiht eine Einlösung ein, sofern sie noch nicht gesehen wurde.
        Gemeinsamer Weg für Push und Abfrage (kein await -> keine Dubletten)."""
        vid = entry.get("id")
        if not vid or vid in self.processed_ids:
            return False
        self.processed_ids.add(vid)
        kind = reward.get("kind", "vote")
        xmas = advent.evaluate(self.cfg, entry.get("redeemed_at")) if kind == advent.KIND else None
        base = xmas["points"] if xmas else reward_weight(reward, self.cfg.get("random_vote"))
        boost = self.event_multiplier() if kind in ("vote", "random", advent.KIND) else 1
        weight = base * boost
        self.queue.put_nowait({
            "entry": entry,
            "kind": kind,
            "weight": weight,
            "boost": boost,
            "reward_id": reward["reward_id"],
            "reward_title": reward.get("title", ""),
            **({"advent": xmas} if xmas else {}),
        })
        log.info("Neue Einlösung von %s: '%s' (%s%s%s%s).",
                 entry.get("user_name"), entry.get("user_input", ""),
                 reward.get("title", kind),
                 f", gewürfelt: +{base}" if kind == "random" else "",
                 (f", {xmas['advent']}. Advent: +{base}" if xmas["open"] else ", Weihnachtsvote nicht freigeschaltet")
                 if xmas else "",
                 f", Event ×{boost}" if boost > 1 else "")
        return True

    async def _wait_poll(self, delay: float) -> None:
        """Wartet ``delay`` Sekunden oder bis eine Nachhol-Abfrage angefordert wird."""
        try:
            await asyncio.wait_for(self._poll_now.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        self._poll_now.clear()

    # --- EventSub (Echtzeit-Push) ----------------------------------------
    async def _eventsub(self) -> None:
        """Hält die EventSub-WebSocket-Verbindung und baut sie bei Bedarf neu auf."""
        url = twitch.EVENTSUB_WS_URL
        backoff = 2.0
        async with aiohttp.ClientSession() as session:
            while self.running:
                try:
                    # Kehrt nur zurück, wenn Twitch einen Umzug auf eine neue URL verlangt.
                    url = await self._eventsub_session(session, url)
                    backoff = 2.0
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    if self.push_live:
                        log.warning("Echtzeit-Verbindung zu Twitch unterbrochen (%s) - "
                                    "frage solange im Sekundentakt ab.", str(e) or type(e).__name__)
                    else:
                        log.warning("Echtzeit-Verbindung zu Twitch nicht möglich (%s) - "
                                    "neuer Versuch in %.0fs.", str(e) or type(e).__name__, backoff)
                self.push_live = False
                self._poll_now.set()  # Listener sofort auf schnellen Takt umstellen
                url = twitch.EVENTSUB_WS_URL
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    async def _eventsub_session(self, session: aiohttp.ClientSession, url: str) -> str:
        """Eine WebSocket-Sitzung. Gibt die neue URL zurück, wenn Twitch einen
        Verbindungswechsel anfordert; wirft bei Abbruch oder Zeitüberschreitung."""
        # Bei einem von Twitch angeforderten Wechsel ziehen die Abos automatisch mit.
        subscribed = url != twitch.EVENTSUB_WS_URL
        timeout = 20.0
        ws = await session.ws_connect(url)
        try:
            while True:
                # Twitch sendet mindestens alle ``keepalive_timeout_seconds`` etwas.
                msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
                if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                                aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    raise ConnectionError(f"Verbindung geschlossen (Code {ws.close_code})")
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                data = json.loads(msg.data)
                mtype = data.get("metadata", {}).get("message_type")
                payload = data.get("payload", {})

                if mtype == "session_welcome":
                    ws_session = payload.get("session", {})
                    timeout = float(ws_session.get("keepalive_timeout_seconds") or 10) + 10.0
                    if not subscribed:
                        if not await twitch.ensure_valid_token(session, self.cfg, "broadcaster"):
                            raise twitch.TwitchError("Broadcaster-Token ungültig")
                        await twitch.eventsub_subscribe_redemptions(session, self.cfg, ws_session["id"])
                        subscribed = True
                        if self._chat_account() == "broadcaster":
                            await self._subscribe_chat(session, "broadcaster", ws_session["id"])
                        await self._subscribe_events(session, ws_session["id"])
                    if not self.push_live:
                        log.info("Echtzeit-Verbindung zu Twitch steht - Votes kommen ohne Verzögerung an.")
                    self.push_live = True
                    # Einmal abfragen: holt nach, was vor/während des Aufbaus einging.
                    self._poll_now.set()
                elif mtype == "notification":
                    self._on_eventsub_notification(payload)
                elif mtype == "session_reconnect":
                    return payload.get("session", {}).get("reconnect_url") or twitch.EVENTSUB_WS_URL
                elif mtype == "revocation":
                    reason = payload.get("subscription", {}).get("status", "?")
                    raise ConnectionError(f"Abo von Twitch widerrufen ({reason})")
                # session_keepalive: nichts zu tun, hält nur den Timeout zurück.
        finally:
            # Schließen nie lange blockieren lassen (Gegenstelle antwortet evtl. nicht).
            try:
                await asyncio.wait_for(ws.close(), timeout=3)
            except Exception:  # noqa: BLE001
                pass

    # --- Chat-Befehle --------------------------------------------------------
    def _chat_account(self) -> str:
        return "broadcaster" if self.cfg.get("chat_bot", {}).get("use_broadcaster", True) else "chat_bot"

    async def _subscribe_chat(self, session, account: str, ws_session_id: str) -> None:
        """Abonniert den Chat für die Befehle. Ein Fehler hier stört die Votes
        nicht: Er wird gemeldet, die Einlösungen laufen weiter."""
        if not self.cfg.get("chat_commands", True):
            self.chat_state = "off"
            return
        try:
            await twitch.eventsub_subscribe_chat(session, self.cfg, account, ws_session_id)
        except twitch.MissingScopeError:
            if self.chat_state != "missing_scope":
                log.warning("Chat-Befehle aus: dem Konto fehlt die Berechtigung, den Chat zu lesen. "
                            "Bitte in der Einrichtung neu anmelden.")
            self.chat_state = "missing_scope"
            return
        except Exception as e:  # noqa: BLE001
            log.warning("Chat-Befehle konnten nicht verbunden werden: %s", e)
            self.chat_state = "connecting"
            return
        if self.chat_state != "live":
            log.info("Chat-Befehle aktiv (!top, !rang, !votes, !tally).")
        self.chat_state = "live"

    async def _subscribe_events(self, session, ws_session_id: str) -> None:
        """Abonniert Sub-Meldungen und (für Bits) die Chat-Nachrichten, falls die
        nicht schon für die Befehle über dieses Konto laufen. Ein Fehler stört
        die Votes nicht."""
        rules = events.settings(self.cfg)
        if not any(rules[k]["on"] for k in events.KINDS):
            self.events_state = "off"
            return
        messages = bool(rules["bits"]["on"]) and not (
            self._chat_account() == "broadcaster" and self.chat_state == "live")
        try:
            await twitch.eventsub_subscribe_chat_events(session, self.cfg, ws_session_id, messages=messages)
        except twitch.MissingScopeError:
            if self.events_state != "missing_scope":
                log.warning("Subs und Bits werden nicht erkannt: dem Broadcaster-Konto fehlt die Berechtigung, "
                            "den Chat zu lesen. Bitte in der Einrichtung neu anmelden.")
            self.events_state = "missing_scope"
            return
        except Exception as e:  # noqa: BLE001
            log.warning("Subs und Bits konnten nicht abonniert werden: %s", e)
            self.events_state = "error"
            return
        if self.events_state != "live":
            log.info("Event-Warteschlange aktiv: Subs und Bits landen unter Votes.")
        self.events_state = "live"
        self._events_messages = messages

    def events_need_restart(self) -> bool:
        """Nach geänderten Event-Regeln: Fehlt ein Abo, das erst ein Neustart des Bots holt?"""
        if not self.running:
            return False
        rules = events.settings(self.cfg)
        if not any(rules[k]["on"] for k in events.KINDS):
            return False
        if self.events_state == "off":
            return True
        chat_covers = self._chat_account() == "broadcaster" and self.chat_state == "live"
        return bool(rules["bits"]["on"]) and self.events_state == "live" and not chat_covers \
            and not getattr(self, "_events_messages", False)

    async def _eventsub_chatbot(self) -> None:
        """Eigene EventSub-Verbindung zum Chat-Lesen für einen separaten
        Chat-Bot-Account. Baut sich bei Abbruch neu auf."""
        backoff = 2.0
        async with aiohttp.ClientSession() as session:
            while self.running:
                try:
                    async with session.ws_connect(twitch.EVENTSUB_WS_URL) as ws:
                        timeout = 20.0
                        while True:
                            msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                                                aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                    raise ConnectionError(f"Verbindung geschlossen (Code {ws.close_code})")
                                continue
                            data = json.loads(msg.data)
                            mtype = data.get("metadata", {}).get("message_type")
                            payload = data.get("payload", {})
                            if mtype == "session_welcome":
                                info = payload.get("session", {})
                                timeout = float(info.get("keepalive_timeout_seconds") or 10) + 10.0
                                if not await twitch.ensure_valid_token(session, self.cfg, "chat_bot"):
                                    raise twitch.TwitchError("Chat-Bot-Token ungültig")
                                await self._subscribe_chat(session, "chat_bot", info["id"])
                                backoff = 2.0
                            elif mtype == "notification":
                                self._on_eventsub_notification(payload)
                            elif mtype in ("session_reconnect", "revocation"):
                                raise ConnectionError(mtype)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    if self.chat_state == "live":
                        log.warning("Chat-Verbindung unterbrochen (%s) - verbinde neu.", str(e) or type(e).__name__)
                    if self.chat_state != "missing_scope":
                        self.chat_state = "connecting"
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    def _on_chat_message(self, event: dict) -> None:
        """Chat-Nachricht: nur Befehle beantworten, nie die eigenen Nachrichten."""
        if not self.cfg.get("chat_commands", True):
            return
        community = getattr(self, "community", None)
        if community is not None:
            community.seen(event)    # wer gerade aktiv ist (Live-Platin-Ansagen)
        own = self.cfg.get(self._chat_account(), {}).get("user_id")
        if own and str(event.get("chatter_user_id")) == str(own) and \
                not (event.get("message") or {}).get("text", "").startswith("!"):
            return
        if not self.commands.parse((event.get("message") or {}).get("text", "")):
            return
        task = asyncio.create_task(self._answer_command(event))
        self._chat_tasks.add(task)
        task.add_done_callback(self._chat_tasks.discard)

    def _own_channel(self, event: dict) -> bool:
        """Im geteilten Chat kommen auch Meldungen aus den Partner-Kanälen an."""
        src = event.get("source_broadcaster_user_id")
        return not src or str(src) == str(self.cfg.get("broadcaster", {}).get("user_id") or src)

    def _on_chat_notification(self, event: dict) -> None:
        if not self._own_channel(event):
            return
        try:
            self.events.from_notification(event, self.cfg, self.event_multiplier())
        except Exception as e:  # noqa: BLE001
            log.error("Fehler bei Twitch-Meldung (%s): %s", event.get("notice_type"), e)

    def _on_cheer(self, event: dict) -> None:
        if not self._own_channel(event):
            return
        try:
            self.events.from_cheer(event, self.cfg, self.event_multiplier())
        except Exception as e:  # noqa: BLE001
            log.error("Fehler bei Bits: %s", e)

    # --- YouTube-Chat (Befehle) ----------------------------------------------------
    @staticmethod
    def youtube_event(item: dict) -> dict:
        """YouTube-Nachricht in der Form einer Twitch-Chat-Nachricht, damit die
        Chat-Befehle sie ohne Sonderweg verstehen. Die Zuschauer-ID bekommt ein
        ``yt:`` davor, damit sie nie mit einer Twitch-ID zusammenfällt."""
        sn, au = item.get("snippet") or {}, item.get("authorDetails") or {}
        name = au.get("displayName") or "?"
        badges = []
        if au.get("isChatOwner"):
            badges.append({"set_id": "broadcaster"})
        if au.get("isChatModerator"):
            badges.append({"set_id": "moderator"})
        if au.get("isChatSponsor"):
            badges.append({"set_id": "subscriber"})
        return {"platform": "youtube", "message_id": "yt:" + str(item.get("id") or ""),
                "chatter_user_id": "yt:" + str(au.get("channelId") or ""), "chatter_user_name": name,
                "chatter_user_login": name.lstrip("@").lower(), "badges": badges,
                "message": {"text": sn.get("displayMessage") or ""}}

    def on_youtube_chat(self, item: dict) -> None:
        """Neue Nachricht im YouTube-Chat: Anwesenheit für die Tally-Punkte merken,
        Vote-Befehle zählen und Chat-Befehle beantworten (nur solange der Bot läuft).
        PSN-Befehle gibt es vorerst nur auf Twitch."""
        event = self.youtube_event(item)
        text = event["message"]["text"]
        if youtube.is_own_echo(text):
            return
        au = item.get("authorDetails") or {}
        cid = str(au.get("channelId") or "")
        conf = ytvotes.settings(self.cfg)
        if conf["enabled"] and not au.get("isChatOwner"):
            self.ytvotes.seen(cid, event["chatter_user_name"])
        if not self.running:
            return
        word, _, arg = self.commands.clean(text).partition(" ")
        word = word.lower()
        vote_cmd = self.ytvotes.command(self.cfg, word) if word.startswith("!") else None
        if vote_cmd:
            self._spawn(self._yt_vote(event, cid, vote_cmd, arg.strip()))
            return
        if conf["enabled"] and word in ytvotes.POINTS_COMMANDS:
            have = self.ytvotes.balance(cid)
            self._spawn(self._yt_reply(event, f"du hast {ytvotes.fmt(have)} {conf['points_name']}. "
                                              "Wer im Chat aktiv ist, sammelt automatisch."))
            return
        if not self.cfg.get("chat_commands", True) or not youtube.settings(self.cfg).get("commands", True):
            return
        parsed = self.commands.parse(text)
        if not parsed or parsed[0] not in self.commands.handlers:
            return
        self._spawn(self._answer_youtube(event))

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._chat_tasks.add(task)
        task.add_done_callback(self._chat_tasks.discard)

    def _yt_stream_key(self) -> str:
        hub = getattr(self, "chat_hub", None)
        return getattr(hub, "yt_chat_id", "") or ""

    async def _yt_reply(self, event: dict, text: str) -> bool:
        hub = getattr(self, "chat_hub", None)
        if hub is None or not youtube.is_connected(self.cfg):
            return False
        try:
            async with aiohttp.ClientSession() as session:
                return await youtube.send_chat_message(
                    session, self.cfg, hub.yt_chat_id, f"@{event['chatter_user_name'].lstrip('@')} {text}")
        except Exception as e:  # noqa: BLE001
            log.error("YouTube-Antwort fehlgeschlagen: %s", e)
            return False

    async def _yt_vote(self, event: dict, cid: str, cmd: dict, user_input: str) -> None:
        """``!vote <Spiel>`` aus dem YouTube-Chat: Limits prüfen, Spiel finden, verbuchen."""
        user = event["chatter_user_name"]

        async def fail(msg: str) -> None:
            log.info("YouTube-Vote von %s nicht gezählt: %s", user, msg)
            if self.ytvotes.may_reply_error(cid):
                await self._yt_reply(event, msg)

        if not user_input:
            await fail(f"so geht's: {cmd['command']} <Spiel>, z. B. {cmd['command']} God of War.")
            return
        key = self._yt_stream_key()
        ok, why = self.ytvotes.reserve(self.cfg, cmd, cid, user, key)   # vor dem ersten await
        if not ok:
            await fail(why)
            return
        at = self.ytvotes.stream["usage"][cid][cmd["id"]][-1]
        try:
            booked = await self._yt_book(event, cid, cmd, user_input, key, at)
        except Exception as e:  # noqa: BLE001
            log.error("YouTube-Vote von %s für '%s' fehlgeschlagen: %s", user, user_input, e)
            self.ytvotes.release(cmd["id"], cmd["cost"], cid, key, at)
            await fail("dein Vote konnte gerade nicht gespeichert werden, versuch es gleich noch mal.")
            return
        if booked and ytvotes.settings(self.cfg).get("confirm"):
            game, result, weight = booked
            await self._yt_reply(event, f"✅ +{weight} für '{game}' · jetzt #{result['rank']} "
                                        f"mit {ytvotes.fmt(result['new_votes'])} Votes")

    async def _yt_book(self, event, cid, cmd, user_input, key, at):
        """Verbucht einen reservierten YouTube-Vote. ``None``, wenn das Spiel nicht
        eindeutig ist (Einsatz und Punkte gehen dann zurück)."""
        user = event["chatter_user_name"]
        label = f"YouTube {cmd['command']}"
        if not self.sheets.ready:
            raise RuntimeError("Vote-Liste nicht verbunden")
        if time.time() - self.sheets.last_cache_update > self.sheets.cache_validity:
            await self.sheets.update_games_cache()
        options = self._ambiguous(user_input)
        match = None if options else self._fuzzy_match(user_input)
        if not match:
            self.ytvotes.release(cmd["id"], cmd["cost"], cid, key, at)
            self.unmatched.add(user_input, user, label, int(cmd["votes"]), True)
            shown = user_input if len(user_input) <= 40 else user_input[:37] + "..."
            if options:
                msg = f"'{shown}' passt auf mehrere Spiele: " + " oder ".join(f"'{o}'" for o in options[:3]) + "?"
            else:
                hint = matching.suggestions(user_input, self.sheets.games_list)
                msg = f"'{shown}' habe ich nicht in der Liste gefunden." + (
                    " Meintest du " + " oder ".join(f"'{g}'" for g in hint[:2]) + "?" if hint else "")
            log.info("YouTube-Vote von %s: kein eindeutiges Spiel für '%s'.", user, user_input)
            if self.ytvotes.may_reply_error(cid):
                await self._yt_reply(event, msg + " Dein Vote zählt noch nicht, schreib den Befehl einfach noch mal.")
            return None
        boost = self.event_multiplier()
        weight = int(cmd["votes"]) * boost
        start_ranks = await self._start_ranks()
        result = await self.sheets.register_vote(match, weight)
        if result is None:
            raise RuntimeError(f"'{match}' steht nicht mehr in der Liste")
        if self.history.needs_new_session():
            self.reset_session_stats()
        self._count_vote(user, match, weight, label, +1)
        self._record_vote(user, match, result, weight, label, "youtube")
        self.recent_votes[0]["yt"] = {"cid": cid, "cmd": cmd["id"], "cost": int(cmd["cost"]), "key": key, "at": at}
        self.history.record(self.stats, start_ranks=start_ranks)
        log.info("YouTube-Vote von %s: +%d für '%s'%s.", user, weight, match, f" (Event ×{boost})" if boost > 1 else "")
        self._alert(self.alerts.push_event, user=user, game=match, weight=weight, result=result,
                    label="YouTube", boost=boost, color=alerts.YOUTUBE_COLOR, rarity="rare")
        return match, result, weight

    async def _yt_points_loop(self) -> None:
        """Vergibt die Tally-Punkte für Aktivität, solange ein YouTube-Stream läuft."""
        while self.running:
            try:
                conf = ytvotes.settings(self.cfg)
                if conf["enabled"] and self._yt_stream_key():
                    n = self.ytvotes.tick(self.cfg)
                    if n:
                        log.info("YouTube: %d aktive Zuschauer bekommen je %d %s.", n, conf["per_tick"],
                                 conf["points_name"])
                else:
                    self.ytvotes.last_tick = 0.0   # nächste Runde beginnt, sobald der Stream läuft
            except Exception as e:  # noqa: BLE001
                log.error("Fehler beim Vergeben der YouTube-Punkte: %s", e)
            await asyncio.sleep(20)

    async def _answer_youtube(self, event: dict) -> None:
        try:
            if time.time() - self.sheets.last_cache_update > self.sheets.cache_validity:
                await self.sheets.update_games_cache()
            reply = await self.commands.handle(event)
            hub = getattr(self, "chat_hub", None)
            if reply and hub is not None:
                async with aiohttp.ClientSession() as session:
                    await youtube.send_chat_message(session, self.cfg, hub.yt_chat_id,
                                                    f"@{event['chatter_user_name'].lstrip('@')} {reply}")
        except Exception as e:  # noqa: BLE001
            log.error("Fehler bei YouTube-Befehl: %s", e)

    async def _answer_command(self, event: dict) -> None:
        try:
            if time.time() - self.sheets.last_cache_update > self.sheets.cache_validity:
                await self.sheets.update_games_cache()
            reply = await self.commands.handle(event)
            if reply:
                async with aiohttp.ClientSession() as session:
                    await twitch.send_chat_message(session, self.cfg, reply,
                                                   reply_to=event.get("message_id"))
        except Exception as e:  # noqa: BLE001
            log.error("Fehler bei Chat-Befehl: %s", e)

    def _on_eventsub_notification(self, payload: dict) -> None:
        sub_type = payload.get("subscription", {}).get("type")
        if sub_type == twitch.CHAT_NOTIFICATION:
            self._on_chat_notification(payload.get("event", {}))
            return
        if sub_type == twitch.CHAT_MESSAGE:
            event = payload.get("event", {})
            # Dieselbe Nachricht kann über zwei Verbindungen kommen (Chat-Bot-Konto
            # für die Befehle, Broadcaster für die Bits): nur einmal auswerten.
            if self.events.seen(event.get("message_id")):
                return
            if event.get("cheer"):
                self._on_cheer(event)
            self._on_chat_message(event)
            return
        if sub_type != twitch.REDEMPTION_ADD:
            return
        event = payload.get("event", {})
        # Wie die Abfrage nur offene Einlösungen verarbeiten.
        if str(event.get("status", "")).lower() != "unfulfilled":
            return
        reward_id = event.get("reward", {}).get("id")
        reward = next((r for r in self._vote_rewards() if r["reward_id"] == reward_id), None)
        if not reward:
            return  # Belohnung gehört nicht zu Tally
        self._enqueue_redemption(reward, {
            "id": event.get("id"),
            "user_name": event.get("user_name"),
            "user_login": event.get("user_login"),
            "user_id": event.get("user_id"),
            "user_input": event.get("user_input", ""),
            "redeemed_at": event.get("redeemed_at"),
        })

    # --- Processor -------------------------------------------------------
    async def _processor(self) -> None:
        async with aiohttp.ClientSession() as session:
            while self.running:
                try:
                    data = await self.queue.get()
                except asyncio.CancelledError:
                    raise
                try:
                    await self._handle_vote(session, data)
                except Exception as e:  # noqa: BLE001
                    log.error("Fehler bei Vote-Verarbeitung: %s", e)
                finally:
                    self.queue.task_done()

    async def _handle_vote(self, session: aiohttp.ClientSession, data: dict) -> None:
        entry = data["entry"]
        kind = data["kind"]
        reward_id = data.get("reward_id")
        vote_id = entry.get("id")
        user = entry.get("user_name") or data["entry"].get("user_name")
        user_input = (entry.get("user_input") or "").strip()

        if kind == "ai":
            await self._handle_ai(session, data, user, user_input, reward_id, vote_id)
            return
        if kind == "trophy_hour":
            await self._handle_trophy_hour(session, user, user_input, reward_id, vote_id)
            return
        if kind in suggestions.KINDS:
            await self._handle_suggestion(session, kind, user, user_input, reward_id, vote_id)
            return

        if kind == advent.KIND and not (data.get("advent") or {}).get("open", True):
            await self._advent_closed(session, user, reward_id, vote_id)
            return

        if not self.sheets.ready:
            if self.vote_list_missing():
                await self._no_vote_list(session, data, user)
                return
            log.error("Spieleliste nicht verfügbar - Vote von %s nicht verbucht.", user)
            await self._vote_failed(session, data, user, user_input, "")
            return

        weight = int(data.get("weight", 1))

        # Spiele-Cache ggf. auffrischen.
        if time.time() - self.sheets.last_cache_update > self.sheets.cache_validity:
            await self.sheets.update_games_cache()

        options = self._ambiguous(user_input)
        if options:
            # Mehrere Spiele passen gleich gut: nicht raten, sondern nachfragen.
            await self._handle_unmatched(session, data, user, user_input, weight, options=options)
            return
        match = self._fuzzy_match(user_input)
        if not match:
            await self._handle_unmatched(session, data, user, user_input, weight)
            return

        start_ranks = await self._start_ranks()
        try:
            result = await self.sheets.register_vote(match, weight)
            if result is None:
                # Spiel steht nicht mehr im Blatt (gelöscht/umbenannt, Cache war alt).
                # Der Cache ist jetzt frisch: einmal neu zuordnen statt eine Zeile anzulegen.
                log.warning("'%s' steht nicht mehr im Sheet - ordne '%s' neu zu.", match, user_input)
                match = self._fuzzy_match(user_input)
                result = await self.sheets.register_vote(match, weight) if match else None
        except Exception as e:  # noqa: BLE001
            # Kein automatisches Wiederholen: Hat Google trotz Fehler geschrieben,
            # würde der Vote sonst doppelt zählen.
            log.error("Vote von %s für '%s' konnte nicht gespeichert werden: %s", user, match, e)
            await self._vote_failed(session, data, user, user_input, match)
            return
        if result is None:
            await self._handle_unmatched(session, data, user, user_input, weight)
            return
        # Verbucht: Einlösung sofort dauerhaft merken. Scheitert danach das Abhaken
        # bei Twitch, darf ein Neustart den Vote nicht ein zweites Mal zählen.
        if vote_id and reward_id and kind != "manual":
            save_processed_id(vote_id)

        label = data.get("reward_title") or ("Manuell" if kind == "manual" else "Vote")
        # Lange kein Vote (neuer Streamtag)? Dann beginnt eine neue Session.
        if self.history.needs_new_session():
            log.info("Letzter Vote liegt über %d Stunden zurück - neue Session.", SESSION_GAP // 3600)
            self.reset_session_stats()
        self._count_vote(str(user), match, weight, label, +1)
        self._record_vote(user, match, result, weight, label, kind)
        self.history.record(self.stats, start_ranks=start_ranks)
        xmas = data.get("advent")
        self._alert(self.alerts.push, reward_id=reward_id, user=str(user), game=match, weight=weight,
                    result=result, boost=int(data.get("boost", 1)),
                    advent=int(xmas["advent"]) if xmas else 0)

        # Chat-Nachricht und Abschluss der Einlösung sind unabhängig -> gleichzeitig.
        outcomes = await asyncio.gather(
            self._notify_vote(session, user, match, result, rolled=kind == "random",
                              boost=int(data.get("boost", 1)),
                              tag=f"🎄 {xmas['advent']}. Advent" if xmas else ""),
            self._finish_redemption(session, kind, reward_id, vote_id, remember=False),
            return_exceptions=True,
        )
        for step, outcome in zip(("Chat-Nachricht", "Abschluss der Einlösung"), outcomes):
            if isinstance(outcome, Exception):
                log.error("Fehler bei %s nach verbuchtem Vote: %s", step, outcome)
        milestone = self._milestone_message(match, result)
        if milestone:
            try:
                await twitch.send_chat_message(session, self.cfg, milestone)
            except Exception as e:  # noqa: BLE001
                log.error("Meilenstein-Meldung fehlgeschlagen: %s", e)

    # --- Meilensteine -------------------------------------------------------
    def _milestone_message(self, game: str, result: dict, now: float | None = None) -> str | None:
        """Höchstens eine kurze Meldung, und nur mit Abklingzeit (siehe oben)."""
        if not self.cfg.get("milestones", True):
            return None
        now = now or time.time()
        if now - self._last_milestone < MILESTONE_COOLDOWN:
            return None
        new = int(result.get("new_votes", 0))
        old = new - int(result.get("added", 0))
        msg = None
        if (result.get("rank") == 1 and int(result.get("old_rank") or 0) > 1
                and now - self._last_leader >= LEADER_COOLDOWN):
            msg = f"👑 Neuer Spitzenreiter: {game} mit {new:,} Votes!".replace(",", ".")
            self._last_leader = now
        else:
            mark = crossed_mark(old, new)
            if mark:
                msg = f"🎉 {game} hat die Marke von {mark:,} Votes geknackt!".replace(",", ".")
        if msg:
            self._last_milestone = now
            log.info("Meilenstein: %s", msg)
        return msg

    # --- Vote-Event -----------------------------------------------------------
    def event_multiplier(self) -> int:
        ev = self.event
        return int(ev["multiplier"]) if ev and time.time() < ev["ends_at"] else 1

    async def start_event(self, multiplier: int, minutes: int, announce: bool = True) -> dict:
        """Startet ein Vote-Event: Für ``minutes`` Minuten zählen Votes
        (auch Random Votes) ``multiplier``-fach. Manuelle Votes nicht."""
        if multiplier not in EVENT_MULTIPLIERS:
            raise ValueError("Multiplikator muss ×2 oder ×3 sein.")
        if not EVENT_MINUTES[0] <= minutes <= EVENT_MINUTES[1]:
            raise ValueError(f"Dauer zwischen {EVENT_MINUTES[0]} und {EVENT_MINUTES[1]} Minuten.")
        now = time.time()
        self.event = {"multiplier": multiplier, "started_at": now, "ends_at": now + minutes * 60}
        if self._event_task:
            self._event_task.cancel()
        self._event_task = asyncio.create_task(self._event_timer(), name="tally-event")
        word = {2: "doppelt", 3: "dreifach"}[multiplier]
        log.info("Vote-Event gestartet: ×%d für %d Minuten.", multiplier, minutes)
        if announce:
            await self._say(f"🔥 Vote-Event! Für die nächsten {minutes} Minuten zählt jeder Vote {word} (×{multiplier}). Jetzt voten!")
        return dict(self.event)

    async def stop_event(self, announce: bool = True) -> None:
        if not self.event:
            return
        self.event = None
        task, self._event_task = self._event_task, None
        if task and task is not asyncio.current_task():
            task.cancel()
        log.info("Vote-Event beendet.")
        if announce:
            await self._say("⏱️ Das Vote-Event ist vorbei, Votes zählen wieder normal. Danke fürs Mitmachen!")

    async def _event_timer(self) -> None:
        ev = self.event
        if not ev:
            return
        await asyncio.sleep(max(0.0, ev["ends_at"] - time.time()))
        if self.event is ev:
            await self.stop_event(announce=True)

    async def _say(self, message: str) -> None:
        try:
            async with aiohttp.ClientSession() as session:
                await twitch.send_chat_message(session, self.cfg, message)
        except Exception as e:  # noqa: BLE001
            log.error("Chat-Nachricht fehlgeschlagen: %s", e)

    # --- Spiel gespielt -----------------------------------------------------
    async def mark_played(self, game: str, announce: bool = True) -> dict:
        result = await self.sheets.mark_played(game)
        if announce:
            msg = (f"🎮 {game} wurde gespielt und ist raus aus der Abstimmung "
                   f"(Platz #{result['rank']} mit {result['votes']:,} Votes). Danke fürs Voten!").replace(",", ".")
            if result.get("new_leader"):
                msg += f" Neuer Spitzenreiter: {result['new_leader']}."
            await self._say(msg)
        return result

    async def restore_played(self, game: str, announce: bool = False) -> dict:
        result = await self.sheets.restore_played(game)
        if announce:
            await self._say(f"↩️ {game} ist zurück in der Abstimmung (Platz #{result['rank']}).")
        return result

    async def _handle_unmatched(self, session, data, user, user_input, weight, options: list | None = None) -> None:
        """Kein Spiel gefunden: Einlösung stornieren (Punkte zurück, abschaltbar
        über ``refund_unmatched``), Eingabe für das Dashboard merken und im
        Chat Bescheid geben, mit Vorschlag "Meintest du ...?". ``options``: die
        Eingabe passt auf mehrere Spiele gleich gut (Rückfrage im Chat)."""
        kind, reward_id, vote_id = data["kind"], data.get("reward_id"), data["entry"].get("id")
        redeemed = kind != "manual" and bool(reward_id)
        refund = redeemed and self.cfg.get("refund_unmatched", True)
        done = await self._finish_redemption(session, kind, reward_id, vote_id, cancel=refund)
        refunded = refund and done
        self.unmatched.add(user_input, user if redeemed else "", data.get("reward_title", ""),
                           weight, refunded)
        if options:
            log.info("'%s' passt auf mehrere Spiele (%s)%s - nachgefragt, unter 'Nicht erkannt' gespeichert.",
                     user_input, ", ".join(options), " (Punkte erstattet)" if refunded else "")
        else:
            log.info("Kein passendes Spiel für '%s'%s - unter 'Nicht erkannt' gespeichert.",
                     user_input, " (Punkte erstattet)" if refunded else "")
        if not redeemed:
            return
        shown = user_input if len(user_input) <= 60 else user_input[:57] + "..."
        if options:
            which = " oder ".join(f"'{g}'" for g in options)
            if refunded:
                msg = (f"🤔 @{user} '{shown}' passt auf mehrere Spiele: {which}? Deine Kanalpunkte wurden "
                       "erstattet, löse bitte noch einmal mit dem genauen Namen ein.")
            else:
                msg = f"🤔 @{user} '{shown}' passt auf mehrere Spiele: {which}? Der Streamer ordnet deinen Vote zu."
            try:
                await twitch.send_chat_message(session, self.cfg, msg)
            except Exception as e:  # noqa: BLE001
                log.error("Chat-Rückfrage zu mehrdeutigem Spiel fehlgeschlagen: %s", e)
            return
        hint = matching.suggestions(user_input, self.sheets.games_list)
        maybe = (" Meintest du " + " oder ".join(f"'{g}'" for g in hint) + "?") if hint else ""
        cutoff = self.cfg.get("matching", {}).get("min_match_score", 80)
        played = matching.best_match(user_input, self.sheets.played_names, cutoff) \
            if getattr(self.sheets, "played_names", None) else None
        if played:
            back = " deine Kanalpunkte wurden erstattet." if refunded else ""
            msg = f"🎮 @{user} '{played[0]}' wurde schon gespielt und steht nicht mehr zur Wahl.{back}"
        elif refunded:
            msg = f"🤔 @{user} '{shown}' habe ich nicht in der Liste gefunden, deine Kanalpunkte wurden erstattet.{maybe}"
        else:
            msg = f"🤔 @{user} '{shown}' habe ich nicht in der Liste gefunden, der Streamer schaut sich das an.{maybe}"
        try:
            await twitch.send_chat_message(session, self.cfg, msg)
        except Exception as e:  # noqa: BLE001
            log.error("Chat-Hinweis zu nicht erkanntem Spiel fehlgeschlagen: %s", e)

    def _ambiguous(self, user_input: str) -> list[str]:
        """Spiele, zwischen denen die Eingabe nicht unterscheidet (sonst ``[]``).
        Eine im Dashboard gelernte Schreibweise ist immer eindeutig."""
        games = self.sheets.games_list
        if not games or not user_input:
            return []
        alias = self.cfg.get("aliases", {}).get(matching.normalize(user_input))
        if alias and alias in games:
            return []
        cutoff = self.cfg.get("matching", {}).get("min_match_score", 80)
        return matching.ambiguous(user_input, games, cutoff)

    def _fuzzy_match(self, user_input: str) -> str | None:
        games = self.sheets.games_list
        if not games or not user_input:
            return None
        # Gelernte Schreibweise (im Dashboard zugeordnet) hat Vorrang.
        alias = self.cfg.get("aliases", {}).get(matching.normalize(user_input))
        if alias and alias in games:
            log.info("Match: '%s' (gelernte Schreibweise) für Eingabe '%s'.", alias, user_input)
            return alias
        cutoff = self.cfg.get("matching", {}).get("min_match_score", 80)
        if log.isEnabledFor(logging.DEBUG):
            top = sorted(((matching.score(user_input, g), g) for g in games), reverse=True)[:3]
            log.debug("Kandidaten für '%s': %s (Cutoff %d).", user_input,
                      ", ".join(f"'{g}' {s:.0f}" for s, g in top), cutoff)
        res = matching.best_match(user_input, games, cutoff)
        if not res:
            log.info("Kein ausreichendes Match für '%s' (Cutoff %d).", user_input, cutoff)
            return None
        match, score = res
        log.info("Match: '%s' (Score %.0f) für Eingabe '%s'.", match, score, user_input)
        return match

    async def _notify_vote(self, session, user, game, result, rolled: bool = False, boost: int = 1,
                           tag: str = "") -> None:
        rank = result["rank"]
        old_rank = result["old_rank"]
        new_votes = result["new_votes"]
        added = result["added"]

        if tag and boost > 1:
            points = f"(+{added} {tag} 🔥×{boost})"
        elif tag:
            points = f"(+{added} {tag})"
        elif rolled and boost > 1:
            points = f"(🎲 gewürfelt: +{added // boost} 🔥×{boost} = +{added})"
        elif rolled:
            points = f"(🎲 gewürfelt: +{added})"
        elif boost > 1:
            points = f"(+{added} 🔥×{boost})"
        else:
            points = f"(+{added})"
        parts = [
            f"🗳️ @{user} hat für '{game}' gevotet!",
            points,
            f"➡️ Total: {new_votes} Votes",
        ]
        rank_info = f"🏆 Rang: #{rank}"
        if old_rank > 0 and rank < old_rank:
            rank_info += f" 📈 (hoch von #{old_rank}!)"
        elif old_rank == 0:
            rank_info += " ✨ (Neueinsteiger!)"
        parts.append(rank_info)
        await twitch.send_chat_message(session, self.cfg, " | ".join(parts))

    async def _advent_closed(self, session, user, reward_id, vote_id) -> None:
        """Weihnachtsvote außerhalb eines freigeschalteten Advents: Punkte zurück."""
        refunded = await self._finish_redemption(session, advent.KIND, reward_id, vote_id, cancel=True)
        log.info("Weihnachtsvote von %s außerhalb eines Adventssonntags%s.", user,
                 " - Punkte erstattet" if refunded else "")
        nxt = advent.overview(self.cfg).get("next")
        when = (f" Der nächste ist am {nxt['n']}. Advent ({date.fromisoformat(nxt['date']):%d.%m.})."
                if nxt else "")
        await self._chat(session, f"🎄 @{user} der Weihnachtsvote ist nur an den Adventssonntagen freigeschaltet."
                                  + (" Deine Kanalpunkte wurden erstattet." if refunded else "") + when)

    # --- Event-Warteschlange (Subs, Bits; Zuordnung im Dashboard) -------------------
    async def ask_event(self, eid: str) -> dict:
        """Fragt den Zuschauer im Chat, für welche Spiele er seine Votes möchte."""
        e = self.events.get(eid)
        if e is None:
            raise ValueError("Dieses Event gibt es nicht mehr.")
        if events.status(e) not in ("open", "partial"):
            raise ValueError("Für dieses Event sind keine Votes mehr offen.")
        if not e.get("user_id") and not e.get("test"):
            raise ValueError("Der Zuschauer ist anonym, Tally kann ihn im Chat nicht ansprechen.")
        msg = events.ask_message(self.cfg, e)
        if e.get("test"):
            # Test-Event: nur zeigen, was im Chat stünde
            self.events.mark_asked(eid)
            return {"message": msg, "test": True}
        async with aiohttp.ClientSession() as session:
            if not await twitch.send_chat_message(session, self.cfg, msg):
                raise ValueError("Die Nachricht konnte nicht in den Chat geschickt werden.")
        self.events.mark_asked(eid)
        return {"message": msg}

    async def book_event(self, eid: str, allocations: list) -> dict:
        """Verbucht die Votes eines Events auf ein oder mehrere Spiele
        (``[{"game", "votes"}]``). Wirft ``ValueError`` mit einer Meldung."""
        busy = self.__dict__.setdefault("_event_busy", set())
        if eid in busy:
            raise ValueError("Dieses Event wird gerade schon verbucht.")
        busy.add(eid)
        try:
            return await self._book_event(eid, allocations)
        finally:
            busy.discard(eid)

    def _event_plan(self, e: dict, allocations: list) -> list[tuple[str, int]]:
        plan: dict[str, int] = {}
        for a in allocations or []:
            name = str((a or {}).get("game") or "").strip()
            raw = (a or {}).get("votes")
            if not name and raw in (None, "", 0, "0"):
                continue    # leere Zeile im Formular
            try:
                n = int(raw)
            except (TypeError, ValueError):
                raise ValueError("Bitte für jedes Spiel eine ganze Zahl an Votes eingeben.") from None
            if not name:
                raise ValueError("Bitte für jede Zeile ein Spiel auswählen.")
            if n <= 0:
                raise ValueError(f"Für „{name}“ fehlt die Anzahl der Votes.")
            match = name if name in self.sheets.games_list else self._fuzzy_match(name)
            if not match:
                raise ValueError(f"„{name}“ habe ich nicht in der Liste gefunden.")
            plan[match] = plan.get(match, 0) + n
        if not plan:
            raise ValueError("Bitte mindestens ein Spiel mit Votes angeben.")
        total, left = sum(plan.values()), events.remaining(e)
        if total > left:
            raise ValueError(f"Das sind {events.fmt(total)} Votes, offen sind aber nur {events.fmt(left)}.")
        return list(plan.items())

    async def _book_event(self, eid: str, allocations: list) -> dict:
        e = self.events.get(eid)
        if e is None:
            raise ValueError("Dieses Event gibt es nicht mehr.")
        if events.status(e) not in ("open", "partial"):
            raise ValueError("Für dieses Event sind keine Votes mehr offen.")
        if not self.sheets.ready:
            raise ValueError("Die Vote-Liste ist nicht verbunden.")
        if time.time() - self.sheets.last_cache_update > self.sheets.cache_validity:
            await self.sheets.update_games_cache()
        plan = self._event_plan(e, allocations)
        if e.get("test"):
            for game, n in plan:
                self.events.add_allocation(eid, game, n, None)
            return {"booked": [{"game": g, "votes": n} for g, n in plan], "test": True,
                    "remaining": events.remaining(e)}

        conf = events.settings(self.cfg)
        user = str(e.get("user") or "Anonym")
        label = events.KIND_LABEL.get(e.get("kind"), "Event")
        start_ranks = await self._start_ranks()
        if self.history.needs_new_session():
            self.reset_session_stats()
        booked, failed = [], None
        for game, n in plan:
            try:
                result = await self.sheets.register_vote(game, n)
            except Exception as ex:  # noqa: BLE001
                log.error("Event-Votes für '%s' konnten nicht gespeichert werden: %s", game, ex)
                failed = f"„{game}“ konnte nicht gespeichert werden ({ex})."
                break
            if result is None:
                failed = f"„{game}“ steht nicht mehr in der Liste."
                break
            self._count_vote(user, game, n, label, +1)
            self._record_vote(user, game, result, n, label, "event")
            vote_id = self.recent_votes[0]["id"]
            self.recent_votes[0]["event_id"] = eid
            self.events.add_allocation(eid, game, n, vote_id)
            booked.append({"game": game, "votes": n, "rank": result["rank"], "total": result["new_votes"]})
            if conf.get("alert", True):
                self._alert(self.alerts.push_event, user=user, game=game, weight=n, result=result,
                            label=label, boost=int(e.get("boost") or 1))
        if booked:
            self.history.record(self.stats, start_ranks=start_ranks)
            log.info("Event-Votes von %s (%s) verbucht: %s.", user, events.detail(e),
                     ", ".join(f"+{b['votes']} {b['game']}" for b in booked))
            if conf.get("announce", True):
                await self._say(self._event_message(e, booked))
        if failed:
            done = ", ".join(f"{b['votes']} für {b['game']}" for b in booked)
            raise ValueError((f"Verbucht: {done}. " if done else "") + failed)
        return {"booked": booked, "remaining": events.remaining(e)}

    @staticmethod
    def _event_message(e: dict, booked: list[dict]) -> str:
        parts = [f"{events.fmt(b['votes'])} für '{b['game']}' (#{b['rank']})" for b in booked]
        who = f"@{e['user']}" if e.get("user_id") else str(e.get("user") or "Anonym")
        boost = int(e.get("boost") or 1)
        msg = f"🎉 {who}: " + ", ".join(parts) + f" verbucht. Danke für {events.thanks(e)}!"
        if boost > 1:
            msg += f" 🔥×{boost}"
        left = events.remaining(e)
        if left:
            msg += f" Noch offen: {events.fmt(left)} Votes."
        return msg

    # --- Geburtstags-Vote (nur über das Dashboard) ---------------------------------
    async def give_birthday(self, bid: str, game: str, today=None) -> dict:
        """Schreibt dem Geburtstagskind die Geburtstags-Votes für ``game`` gut
        (einmal pro Geburtstag). Wirft ``ValueError`` mit einer Meldung."""
        busy = self.__dict__.setdefault("_birthday_busy", set())
        if bid in busy:
            raise ValueError("Die Geburtstags-Votes werden gerade schon gutgeschrieben.")
        busy.add(bid)
        try:
            return await self._give_birthday(bid, game, today)
        finally:
            busy.discard(bid)

    async def _give_birthday(self, bid: str, game: str, today=None) -> dict:
        conf = birthdays.settings(self.cfg)
        person = self.birthdays.get(bid)
        if person is None:
            raise ValueError("Diesen Geburtstag gibt es nicht mehr.")
        today = today or date.today()
        st = self.birthdays.status(person, today, int(conf["window_days"]))
        if st["state"] == "claimed":
            raise ValueError(f"{person['user']} hat die Geburtstags-Votes schon bekommen "
                             f"({st['claim']['points']} für „{st['claim']['game']}“).")
        if st["state"] != "due":
            raise ValueError(f"{person['user']} hat erst am {person['day']:02d}.{person['month']:02d}. Geburtstag.")
        if not self.sheets.ready:
            raise ValueError("Das Google Sheet ist nicht verbunden.")
        if time.time() - self.sheets.last_cache_update > self.sheets.cache_validity:
            await self.sheets.update_games_cache()
        game = (game or "").strip()
        match = game if game in self.sheets.games_list else self._fuzzy_match(game)
        if not match:
            raise ValueError(f"„{game}“ habe ich nicht in der Liste gefunden.")
        points = max(1, int(conf["points"]))
        start_ranks = await self._start_ranks()
        result = await self.sheets.register_vote(match, points)
        if result is None:
            raise ValueError(f"„{match}“ steht nicht mehr im Sheet.")
        year = int(st["occurrence"][:4])
        user = person["user"]
        if self.history.needs_new_session():
            self.reset_session_stats()
        self._count_vote(user, match, points, "Geburtstag", +1)
        self._record_vote(user, match, result, points, "Geburtstag", "birthday")
        self.recent_votes[0]["birthday"] = {"id": bid, "year": year}
        self.history.record(self.stats, start_ranks=start_ranks)
        self.birthdays.claim(bid, year, match, points, self.recent_votes[0]["id"])
        log.info("Geburtstags-Votes für %s: +%d auf '%s'.", user, points, match)
        if conf.get("alert", True):
            self._alert(self.alerts.push_birthday, user=user, game=match, weight=points, result=result)
        if conf.get("announce", True):
            msg = (f"🎂 Alles Gute zum Geburtstag, @{user}! 🎉 {points} Geburtstags-Votes für '{match}' "
                   f"| ➡️ Total: {result['new_votes']} Votes | 🏆 Rang: #{result['rank']}")
            if result.get("old_rank", 0) > result["rank"]:
                msg += f" 📈 (hoch von #{result['old_rank']}!)"
            await self._say(msg)
        return {"user": user, "game": match, "points": points, "rank": result["rank"],
                "total": result["new_votes"]}

    async def _handle_ai(self, session, data, user, user_input, reward_id, vote_id) -> None:
        # Ohne Antwort keine Kosten: Fehlt der Key oder scheitert die Anfrage,
        # wird die Einlösung storniert und die Punkte gehen zurück.
        api_key = self.cfg.get("openai", {}).get("api_key")
        if not api_key:
            log.error("AI-Reward empfangen, aber kein OpenAI-Key konfiguriert - Punkte werden erstattet.")
            refunded = await self._finish_redemption(session, "ai", reward_id, vote_id, cancel=True)
            await twitch.send_chat_message(
                session, self.cfg,
                f"🤖 @{user} der AI-Chat ist gerade nicht verfügbar"
                + (", deine Kanalpunkte wurden erstattet." if refunded else "."))
            return
        try:
            model = self.cfg.get("openai", {}).get("model", "gpt-6-luna")
            reply = await ai.generate_ai_reply(api_key, model, user_input)
        except Exception as e:  # noqa: BLE001
            log.error("Fehler bei OpenAI-Anfrage: %s - Punkte werden erstattet.", e)
            refunded = await self._finish_redemption(session, "ai", reward_id, vote_id, cancel=True)
            await twitch.send_chat_message(
                session, self.cfg,
                f"@{user} meine AI-Hirnzellen haben gerade Kurzschluss. 😵"
                + (" Deine Kanalpunkte wurden erstattet." if refunded else ""))
            return
        await self._finish_redemption(session, "ai", reward_id, vote_id)
        await twitch.send_chat_message(session, self.cfg, f"🤖 @{user}: {reply}")
        self.stats["ai_answered"] += 1

    async def _handle_trophy_hour(self, session, user, user_input, reward_id, vote_id) -> None:
        """Bucht eine Trophy-Hour-Folge: Zeile in der Liste, Bestätigung im Chat.
        Ungültige PSN-ID oder fehlende Liste -> Einlösung storniert (Punkte zurück)."""
        psn = trophyhour.valid_psn(user_input)
        problem = None
        if not psn:
            problem = ("bitte gib nur deine PSN-ID ein (3 bis 16 Zeichen: Buchstaben, Zahlen, - und _)")
        elif not self.sheets.ready:
            problem = "die Trophy-Hour-Liste ist gerade nicht erreichbar"
        result = None
        if not problem:
            try:
                result = await self.trophy.book(str(user), psn)
            except Exception as e:  # noqa: BLE001
                log.error("Trophy Hour konnte nicht gebucht werden: %s", e)
                problem = "die Buchung hat nicht geklappt"
        if problem:
            refunded = await self._finish_redemption(session, "trophy_hour", reward_id, vote_id, cancel=True)
            log.info("Trophy-Hour-Buchung von %s abgelehnt ('%s'): %s.", user, user_input, problem)
            msg = f"🎙️ @{user} {problem}." + (" Deine Kanalpunkte wurden erstattet." if refunded else "")
        else:
            await self._finish_redemption(session, "trophy_hour", reward_id, vote_id)
            self._alert(self.alerts.push_booking, reward_id=reward_id, user=str(user), psn=psn,
                        position=result["position"], number=result["number"])
            ahead = result["position"] - 1
            wait = "Du bist als Nächstes dran!" if ahead == 0 else f"Platz {result['position']} in der Warteschlange."
            msg = (f"🎙️ @{user} deine Trophy Hour ist gebucht (PSN: {psn}, deine {result['number']}. Folge). {wait}")
        try:
            await twitch.send_chat_message(session, self.cfg, msg)
        except Exception as e:  # noqa: BLE001
            log.error("Chat-Bestätigung zur Trophy Hour fehlgeschlagen: %s", e)

    @staticmethod
    def _alert(fn, **kwargs) -> None:
        """OBS-Einblendung anlegen; ein Fehler darf nie die eigentliche Aktion kosten."""
        try:
            fn(**kwargs)
        except Exception as e:  # noqa: BLE001
            log.error("Einblendung fehlgeschlagen: %s", e)

    # --- Spielvorschläge (Platin Playlist) ------------------------------------
    async def _handle_suggestion(self, session, kind, user, user_input, reward_id, vote_id) -> None:
        """Neuer Vorschlag: schon vorhanden/gespielt/ungültig -> Punkte zurück,
        sonst in die Prüfliste. Die Einlösung bleibt bis zur Entscheidung offen."""
        name = " ".join(user_input.split())[:suggestions.MAX_NAME]
        same = suggestions.find_same(name, self.sheets.games_list)
        played = suggestions.find_same(name, list(getattr(self.sheets, "played_names", []) or []))
        pending = self.suggestions.open_same(name)
        problem = None
        if not is_valid_name(name):
            problem = "bitte gib den Namen eines Spiels ein"
        elif same:
            rank = await self._rank_of(same)
            problem = f"'{same}' steht schon in der Liste{f' (Platz #{rank})' if rank else ''}, vote einfach dafür"
        elif played:
            problem = f"'{played}' wurde schon gespielt"
        elif pending:
            problem = f"'{pending['input']}' wurde schon vorgeschlagen und wartet auf Freigabe"
        if problem:
            refunded = await self._finish_redemption(session, kind, reward_id, vote_id, cancel=True)
            log.info("Vorschlag '%s' von %s abgelehnt: %s.", name, user, problem)
            await self._chat(session, f"💡 @{user} {problem}." + (" Deine Kanalpunkte wurden erstattet." if refunded else ""))
            return
        entry = self.suggestions.add(str(user), name, kind, reward_id or "", vote_id or "")
        if vote_id:
            save_processed_id(vote_id)  # bleibt bei Twitch offen -> nach Neustart nicht erneut verarbeiten
        log.info("Neuer Vorschlag (%s) von %s: '%s'.", suggestions.KINDS[kind], user, name)
        self._alert(self.alerts.push_suggestion, reward_id=reward_id, user=str(user), game=name)
        await self._suggestion_to_sheet(entry)
        await self._chat(session, f"💡 @{user} danke für deinen Vorschlag '{name}'! Der Streamer schaut ihn sich an.")

    async def _rank_of(self, game: str) -> int | None:
        try:
            return next((s["rank"] for s in await self.sheets.get_standings() if s["name"] == game), None)
        except Exception:  # noqa: BLE001
            return None

    async def _suggestion_to_sheet(self, entry: dict) -> None:
        if getattr(self.sheets, "spreadsheet", None) is None:
            return
        try:
            row = await asyncio.to_thread(suggestions.sheet_append, self.sheets.spreadsheet, entry)
            self.suggestions.set_row(entry["id"], row)
        except Exception as e:  # noqa: BLE001
            log.warning("Vorschlag konnte nicht ins Blatt '%s' geschrieben werden: %s", suggestions.SHEET_TITLE, e)

    async def _suggestion_status_to_sheet(self, entry: dict) -> None:
        if getattr(self.sheets, "spreadsheet", None) is None:
            return
        try:
            await asyncio.to_thread(suggestions.sheet_update_status, self.sheets.spreadsheet, entry)
        except Exception as e:  # noqa: BLE001
            log.warning("Status im Blatt '%s' nicht aktualisiert: %s", suggestions.SHEET_TITLE, e)

    async def approve_suggestion(self, sid: str, name: str, system: str = "", duration: str = "",
                                 announce: bool = True) -> dict:
        """Nimmt einen Vorschlag in die Voting-Liste auf und schließt die Einlösung ab."""
        entry = self.suggestions.get(sid)
        if entry is None or entry["status"] != "open":
            raise ValueError("Der Vorschlag ist nicht mehr offen.")
        name = " ".join((name or entry["input"]).split())[:suggestions.MAX_NAME]
        if not is_valid_name(name):
            raise ValueError("Bitte einen gültigen Spielnamen eingeben.")
        result = await self.sheets.add_games([{"name": name, "system": system, "duration": duration}])
        if not result["added"]:
            existing = (result.get("existing") or [name])[0]
            raise ValueError(f"„{existing}“ steht schon in der Voting-Liste. Vorschlag ablehnen, um die Punkte zu erstatten.")
        async with aiohttp.ClientSession() as session:
            fulfilled = await self._finish_redemption(session, entry["kind"], entry["reward_id"], entry["redemption_id"])
            entry = self.suggestions.decide(sid, "approved", game=name)
            if announce:
                await self._chat(session, f"✅ @{entry['user']} dein Vorschlag '{name}' ist jetzt in der Platin Playlist. "
                                          "Ab sofort kann dafür gevotet werden!")
        await self._suggestion_status_to_sheet(entry)
        log.info("Vorschlag '%s' von %s aufgenommen%s.", name, entry["user"],
                 "" if fulfilled or not entry["redemption_id"] else " (Einlösung bei Twitch nicht mehr offen)")
        return {"game": name, "user": entry["user"], "fulfilled": fulfilled}

    async def reject_suggestion(self, sid: str, note: str = "", announce: bool = True) -> dict:
        """Lehnt einen Vorschlag ab und erstattet die Kanalpunkte."""
        entry = self.suggestions.get(sid)
        if entry is None or entry["status"] != "open":
            raise ValueError("Der Vorschlag ist nicht mehr offen.")
        note = " ".join((note or "").split())[:150]
        async with aiohttp.ClientSession() as session:
            refunded = await self._finish_redemption(session, entry["kind"], entry["reward_id"],
                                                     entry["redemption_id"], cancel=True)
            entry = self.suggestions.decide(sid, "rejected", note=note)
            if announce:
                reason = f" ({note})" if note else ""
                await self._chat(session, f"💡 @{entry['user']} dein Vorschlag '{entry['input']}' wurde nicht aufgenommen{reason}."
                                          + (" Deine Kanalpunkte wurden erstattet." if refunded else ""))
        await self._suggestion_status_to_sheet(entry)
        log.info("Vorschlag '%s' von %s abgelehnt%s.", entry["input"], entry["user"],
                 ", Punkte erstattet" if refunded else "")
        return {"user": entry["user"], "refunded": refunded}

    async def _chat(self, session, message: str) -> None:
        try:
            await twitch.send_chat_message(session, self.cfg, message)
        except Exception as e:  # noqa: BLE001
            log.error("Chat-Nachricht fehlgeschlagen: %s", e)

    async def _finish_redemption(self, session, kind, reward_id, vote_id, cancel: bool = False,
                                 remember: bool = True) -> bool:
        """Schließt eine Einlösung ab: erledigt oder, mit ``cancel``, storniert
        (Twitch erstattet dann die Kanalpunkte). True bei Erfolg. ``remember``:
        ID danach dauerhaft merken (bei Votes passiert das schon beim Verbuchen)."""
        if kind == "manual" or not reward_id:
            return False
        if self._is_foreign(reward_id):
            if remember:
                save_processed_id(vote_id)
            return False
        if not await twitch.ensure_valid_token(session, self.cfg, "broadcaster"):
            return False
        update = twitch.cancel_redemption if cancel else twitch.fulfill_redemption
        if await update(session, self.cfg, reward_id, vote_id):
            if remember:
                save_processed_id(vote_id)
            return True
        log.warning("Einlösung %s konnte bei Twitch nicht %s werden.", vote_id, "storniert" if cancel else "abgehakt")
        return False

    async def _no_vote_list(self, session, data, user) -> None:
        """Noch keine Vote-Liste eingerichtet (z. B. beim Ausprobieren): erstatten
        und ehrlich sagen, warum, statt „versuch es gleich noch mal“."""
        kind, reward_id, vote_id = data["kind"], data.get("reward_id"), data["entry"].get("id")
        log.info("Vote von %s nicht gezählt: keine Vote-Liste eingerichtet.", user)
        if kind == "manual" or not reward_id:
            return
        refunded = await self._finish_redemption(session, kind, reward_id, vote_id, cancel=True)
        back = " Deine Kanalpunkte wurden erstattet." if refunded else ""
        try:
            await twitch.send_chat_message(session, self.cfg, f"ℹ️ @{user} Votes sind hier gerade noch nicht eingerichtet.{back}")
        except Exception as e:  # noqa: BLE001
            log.error("Chat-Hinweis (keine Vote-Liste) fehlgeschlagen: %s", e)

    async def _vote_failed(self, session, data, user, user_input, match: str) -> None:
        """Vote ließ sich nicht speichern (Google-Ausfall, Liste nicht bereit):
        Kanalpunkte erstatten und im Chat Bescheid geben, statt still zu schweigen."""
        kind, reward_id, vote_id = data["kind"], data.get("reward_id"), data["entry"].get("id")
        if kind == "manual" or not reward_id:
            return
        refunded = await self._finish_redemption(session, kind, reward_id, vote_id, cancel=True)
        game = f" für '{match}'" if match else ""
        if refunded:
            msg = (f"⚠️ @{user} dein Vote{game} konnte gerade nicht gespeichert werden, "
                   "deine Kanalpunkte wurden erstattet. Versuch es gleich noch einmal.")
        else:
            msg = f"⚠️ @{user} dein Vote{game} konnte gerade nicht gespeichert werden, der Streamer schaut sich das an."
            self.unmatched.add(user_input, user, data.get("reward_title", ""), int(data.get("weight", 1)), False)
        try:
            await twitch.send_chat_message(session, self.cfg, msg)
        except Exception as e:  # noqa: BLE001
            log.error("Chat-Hinweis zum fehlgeschlagenen Vote fehlgeschlagen: %s", e)

    def _count_vote(self, user: str, game: str, weight: int, label: str, sign: int,
                    at: float | None = None) -> None:
        """Vote in der Session-Statistik zählen (``sign`` +1) oder wieder
        herausnehmen (``sign`` -1, beim Rückgängigmachen). ``at`` = Zeitpunkt
        des Votes (fürs Rückgängigmachen: der Abschnitt, in dem er gezählt wurde)."""
        st = self.stats
        st["votes_processed"] = max(0, st["votes_processed"] + sign)
        tl = st.setdefault("timeline", {})
        slot = str(int((at or time.time()) // TIMELINE_STEP * TIMELINE_STEP))
        cell = tl.setdefault(slot, [0, 0])
        cell[0] += sign * weight
        cell[1] += sign
        if cell[0] <= 0 and cell[1] <= 0:
            tl.pop(slot, None)

        def bump(table: dict, key: str, amount: int) -> None:
            table[key] = table.get(key, 0) + amount
            if table[key] <= 0:
                table.pop(key, None)

        bump(st["votes_by_reward"], label, sign)
        bump(st["votes_by_game"], game, sign * weight)
        voter = st["voters"].setdefault(user, {"count": 0, "weight": 0, "games": {}})
        voter["count"] += sign
        voter["weight"] += sign * weight
        bump(voter["games"], game, sign * weight)
        if voter["count"] <= 0:
            st["voters"].pop(user, None)

    def _record_vote(self, user, game, result, weight, label, kind) -> None:
        self.recent_votes.insert(0, {
            "id": uuid.uuid4().hex[:10],
            "ts": time.time(),
            "time": time.strftime("%H:%M:%S"),
            "user": user,
            "game": game,
            "added": result["added"],
            "weight": weight,
            "reward": label,
            "kind": kind,
            "total": result["new_votes"],
            "rank": result["rank"],
            "undone": False,
            "moved_to": "",
        })
        self.recent_votes = self.recent_votes[:25]

    async def undo_vote(self, vote_id: str, rebook_to: str | None = None) -> dict:
        """Nimmt einen der letzten Votes zurück: Die Punkte werden beim Spiel im
        Sheet wieder abgezogen und aus der Session-Statistik entfernt. Mit
        ``rebook_to`` zählen sie stattdessen für dieses Spiel ("Umbuchen").
        Kanalpunkte werden nicht erstattet (Twitch erlaubt das nur bei noch
        offenen Einlösungen). Wirft ``ValueError`` mit einer Meldung."""
        entry = next((v for v in self.recent_votes if v.get("id") == vote_id), None)
        if entry is None:
            raise ValueError("Diesen Vote gibt es nicht mehr in der Liste.")
        if entry["undone"]:
            raise ValueError("Dieser Vote wurde schon zurückgenommen.")
        if rebook_to is not None and rebook_to not in self.sheets.games_list:
            raise ValueError(f'"{rebook_to}" steht nicht im Sheet.')
        if rebook_to == entry["game"]:
            raise ValueError("Der Vote zählt schon für dieses Spiel.")
        weight = int(entry.get("weight") or entry.get("added") or 0)
        if weight <= 0:
            raise ValueError("Dieser Vote hat keine Punkte.")

        # Vor dem ersten await sperren: Ein Doppelklick oder ein zweites Dashboard
        # darf denselben Vote nicht zweimal abziehen.
        entry["undone"] = True
        try:
            removed = await self.sheets.register_vote(entry["game"], -weight)
        except Exception:
            entry["undone"] = False
            raise
        if removed is None:
            entry["undone"] = False
            raise ValueError(f'"{entry["game"]}" steht nicht mehr im Sheet.')
        self._count_vote(str(entry["user"]), entry["game"], weight, entry["reward"], -1, at=entry.get("ts"))
        yt = entry.get("yt")
        if yt and not rebook_to:
            # Ganz zurückgenommen: Einsatz und Punkte gehen an den Zuschauer zurück.
            self.ytvotes.release(yt["cmd"], yt["cost"], yt["cid"], yt["key"], yt.get("at"))
        eid = entry.get("event_id")
        if eid and not rebook_to:
            # Ganz zurückgenommen: Die Votes sind im Event wieder offen.
            self.events.release(eid, vote_id)
        bday = entry.get("birthday")
        if bday and not rebook_to:
            # Ganz zurückgenommen: Das Geburtstagskind kann die Votes neu bekommen.
            self.birthdays.release(bday["id"], bday["year"])
        result = {"undone": entry["game"], "points": weight, "moved_to": ""}
        if rebook_to:
            added = await self.sheets.register_vote(rebook_to, weight)
            if added is None:
                if eid:
                    self.events.release(eid, vote_id)
                raise ValueError(f'"{rebook_to}" steht nicht mehr im Sheet. Der Vote wurde nur zurückgenommen.')
            if eid:
                self.events.rebook(eid, vote_id, rebook_to)
            entry["moved_to"] = rebook_to
            self._count_vote(str(entry["user"]), rebook_to, weight, entry["reward"], +1, at=entry.get("ts"))
            result.update(moved_to=rebook_to, rank=added["rank"], total=added["new_votes"])
            log.info("Vote von %s umgebucht: %s -> %s (%d Punkte).", entry["user"], entry["game"], rebook_to, weight)
        else:
            log.info("Vote von %s für %s zurückgenommen (%d Punkte).", entry["user"], entry["game"], weight)
        self.history.record(self.stats)
        return result

    # --- Status fürs Dashboard ------------------------------------------
    def status(self) -> dict:
        return {
            "running": self.running,
            "starting": self.starting,
            "push_live": self.push_live,
            "sheets_ready": self.sheets.ready,
            "queue_size": self.queue.qsize(),
            "stats": dict(self.stats),
            "session_started": (self.history.get(self.history.current_id) or {}).get("started_at")
                               if self.history.current_id else None,
            "recent_votes": list(self.recent_votes),
            "games_count": len(self.sheets.games_list),
            "unmatched_count": len(self.unmatched),
            "trophy_version": self.trophy.version,
            "suggestions_open": len(self.suggestions.open()),
            "suggestions_version": self.suggestions.version,
            "birthdays_due": [b["user"] for b in self.birthdays.due(self.cfg)],
            "birthdays_version": self.birthdays.version,
            "chat_state": self.chat_state,
            "events_open": len(self.events.open()),
            "events_version": self.events.version,
            "yt_votes_version": self.ytvotes.version,
            # Ohne Echtzeit-Verbindung kommen keine Subs/Bits an (kein Nachholen möglich)
            "events_state": ("connecting" if self.events_state == "live" and not self.push_live
                             else self.events_state),
            "event": ({"multiplier": self.event["multiplier"], "ends_at": self.event["ends_at"]}
                      if self.event_multiplier() > 1 else None),
        }
