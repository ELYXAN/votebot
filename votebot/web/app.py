"""FastAPI-Anwendung: Setup-Wizard, Dashboard, OAuth-Callback und WebSocket-Log.

Keine Secrets verlassen den Server unmaskiert; das Frontend bekommt nur
``config.public_state``.
"""
from __future__ import annotations

import asyncio
import html as html_mod
import os
import re
import secrets
import time
from contextlib import asynccontextmanager

import aiohttp
from fastapi import FastAPI, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from .. import config as cfg_mod
from .. import alerts as alerts_mod
from .. import hotkeys as hotkeys_mod
from .. import advent as advent_mod, birthdays as bday_mod, events as events_mod
from .. import discord as discord_mod
from ..community import PSNCommunity
from .. import databackup, gamelist, gamesync, lifecycle, logging_setup, network, psn, trophyhour, twitch, youtube
from .. import ytvotes as ytvotes_mod
from ..deaths import DeathCounter, PERMISSIONS as DEATH_PERMISSIONS, SNAPSHOT_WIDTH
from ..obs import OBSError
from ..livechat import ChatHub
from ..tracker import SWITCH_MODES, TrophyTracker
from ..trophylist import TrophyList
from ..streamwatch import StreamWatcher
from .. import suggestions as suggest_mod
from ..bot import VoteBot
from ..matching import best_match, normalize, suggestions
from ..sheets import is_valid_game_name
from .. import sheets as sheets_mod
from ..updates import UpdateChecker
from ..logging_setup import get_logger

log = get_logger("votebot.web")

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, "static")
TEMPLATE_DIR = os.path.join(HERE, "templates")


class AppState:
    def __init__(self) -> None:
        self.cfg: dict = cfg_mod.load_config()
        self.bot = VoteBot(self.cfg)
        # pending OAuth: state -> {"account": ..., "ts": ...}
        self.oauth_pending: dict[str, dict] = {}
        self.updates = UpdateChecker()
        self.psn = psn.PSNClient(self.cfg, cfg_mod.save_config)
        self.tracker = TrophyTracker(self.cfg, self.psn, cfg_mod.save_config, cfg_mod.TROPHY_MANUAL_FILE)
        self.bot.tracker = self.tracker  # für den Chat-Befehl !trophies
        self.chat = ChatHub(self.cfg, cfg_mod.save_config)
        self.bot.chat_hub = self.chat               # YouTube: Antworten in den laufenden Chat
        self.chat.on_youtube = self.bot.on_youtube_chat
        self.deaths = DeathCounter(self.cfg, cfg_mod.save_config, cfg_mod.DEATHS_FILE, self.tracker)
        self.deaths.announce = self._announce
        self.bot.deaths = self.deaths    # für !death / !deaths
        self.hotkeys = hotkeys_mod.HotkeyManager(self._on_hotkey)
        self.death_snap: tuple[str, object] | None = None   # (id, Bild) zum Markieren eines Todesbilds
        # Weihnachtsvote: Belohnung am Adventssonntag ein-, danach ausblenden.
        self.advent = advent_mod.AdventSync(self.cfg, say=self._announce, bot_running=lambda: self.bot.running)
        # Auto-Start: Bot und Tracker bei Streamstart an, nach Streamende aus.
        self.streamwatch = StreamWatcher(self.cfg, self.bot, self.tracker)
        # Discord: Stream-Zusammenfassung per Kanal-Webhook.
        self.discord = discord_mod.DiscordPoster(self.cfg, self.bot.history, self._standings_safe,
                                                 cfg_mod.save_config)
        self.streamwatch.on_stream_end = self._stream_ended
        self.streamwatch.on_stream_start = self.bot.stream_started
        self.tracker.on_trophy = self._on_trophy
        self.tracker.stream_live = lambda: self.streamwatch.live
        # Seit diesem Start noch nie live gesehen (z. B. Tally neu gestartet, Stream ist aus):
        # Das Streamende liegt unbekannt weit zurück -> keine 10 Minuten Nachlauf abwarten.
        self.tracker.stream_offline_for = lambda: (
            None if self.streamwatch.live is not False
            else float("inf") if not self.streamwatch.live_started
            else time.time() - self.streamwatch.since)
        # PSN-Community: Zuschauer fragen ihre eigenen Trophäen per Chat ab.
        # Optional eigenes PSN-Konto nur für die Community (cfg["psn_helper"]): entlastet
        # das Konto des Trophy-Trackers und verdoppelt die Anfragen, die zur Verfügung stehen.
        self.psn_helper = psn.PSNClient(self.cfg, cfg_mod.save_config, key="psn_helper", stagger=1)
        # Bis zu vier weitere Konten nur fürs Trophäen-Archiv: laden die Historie schneller.
        self.psn_extras = [psn.PSNClient(self.cfg, cfg_mod.save_config, key=f"psn_archive{i}", stagger=i + 1)
                           for i in range(1, 5)]
        self.community = PSNCommunity(self.cfg, self.psn, helper=self.psn_helper, extras=self.psn_extras)
        # Tab „Trophäenliste“: alle Spiele und Trophäen eines Kontos zum Nachschlagen.
        self.trophylist = TrophyList(self.tracker, self.community.unobtainable, self.community.shutdowns,
                                     self.community.guides,
                                     os.path.join(cfg_mod.DATA_DIR, "trophy_names_en.json"),
                                     os.path.join(cfg_mod.DATA_DIR, "trophy_title_ids.json"))
        self.trophylist.region = self.community.regions.region
        self.community.english_name = self.trophylist.english_name   # Guide-Befehle: englische Namen
        # Datensicherung: alle Tally-Daten regelmäßig als ZIP in einen Ordner (z. B. OneDrive).
        self.databackup = databackup.DataBackup(self.cfg, cfg_mod.save_config)
        # Beta: eigene Spieleliste (games.json), unabhängig vom Google Sheet.
        self.gamelist = gamelist.GameList()
        self.gamelist_imports: dict[str, dict] = {}   # Token -> eingelesene Quelle (bis zum Übernehmen)
        self.gamesync = gamesync.GameSync(self.cfg, self.gamelist, self.bot.sheets)
        self.bot.sheets.gl = self.gamelist                  # Stufe 3: Votes wahlweise in Tallys Liste
        self.bot.sheets.on_change = self.gamesync.changed
        self.community.say = self._announce
        self.community.stream_live = lambda: self.streamwatch.live
        self.community.bot_running = lambda: self.bot.running
        self.community.current_game = lambda: self.tracker.title
        self.community.streamer_titles = lambda: self.tracker._titles[2] or []
        self.community.streamer_account = self.tracker.account
        self.bot.community = self.community

    async def _stream_ended(self, live_since: float) -> None:
        """Streamende: erst die Zusammenfassung posten, dann die Session schließen."""
        try:
            await self.discord.stream_ended(live_since)
        finally:
            self.bot.stream_ended()

    async def _standings_safe(self) -> list[dict]:
        try:
            return await self.bot.sheets.get_standings()
        except Exception as e:  # noqa: BLE001
            log.warning("Rangliste für Discord nicht lesbar: %s", e)
            return []

    def _on_trophy(self, event: dict, title: dict) -> None:
        """Neue Trophäe: bei Platin (wenn gewünscht) im Chat feiern."""
        ov = self.tracker.conf["overlay"]
        if event.get("type") != "platinum" or not ov.get("platinum_chat", True) or not self.bot.running:
            return
        game = title.get("name") or "dem Spiel"
        text = f"🏆 PLATIN! {game} ist zu 100 % geschafft – „{event.get('name') or 'Platin'}“ ist gefallen! GG!"
        asyncio.get_running_loop().create_task(self._announce(text))

    async def _announce(self, text: str) -> None:
        if self.bot.running:
            await self.bot._say(text)

    def _on_hotkey(self, name: str) -> None:
        if not self.deaths.conf.get("enabled"):
            return
        delta = 1 if name == "add" else -1
        result = self.deaths.add(delta, "hotkey")
        self.deaths.notify(result, delta)

    def apply_hotkeys(self) -> dict:
        c = self.deaths.conf
        mapping = dict(c["hotkeys"]) if c.get("enabled") else {k: "" for k in c["hotkeys"]}
        return self.hotkeys.apply(mapping)


state = AppState()


async def _fill_display_name() -> None:
    """Ältere Einrichtungen kennen nur den Login (klein geschrieben). Für die
    Begrüßung im Dashboard einmal den Anzeigenamen von Twitch nachladen."""
    b = state.cfg.get("broadcaster", {})
    if b.get("display_name") or not cfg_mod.is_broadcaster_linked(state.cfg):
        return
    try:
        async with aiohttp.ClientSession() as session:
            if not await twitch.ensure_valid_token(session, state.cfg, "broadcaster"):
                return
            info = await twitch.get_user_info(session, state.cfg, state.cfg["broadcaster"]["access_token"])
        if info and info.get("display_name"):
            state.cfg["broadcaster"]["display_name"] = info["display_name"]
            cfg_mod.save_config(state.cfg)
    except Exception as e:  # noqa: BLE001
        log.debug("Anzeigename nicht nachgeladen: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging_setup.set_loop(asyncio.get_running_loop())
    logging_setup.set_verbose(bool(state.cfg.get("verbose_log")))
    log.info("Tally-Dashboard bereit auf http://%s:%d", cfg_mod.WEB_HOST, cfg_mod.WEB_PORT)
    state.bot.resume_session()  # Neustart mitten im Stream: Session weiterführen
    # Bot automatisch starten, wenn gewünscht und alles eingerichtet ist.
    if state.cfg.get("autostart_bot") and state.bot.start_blocker() is None:
        try:
            await state.bot.start()
            log.info("Bot automatisch gestartet (autostart_bot aktiv).")
        except Exception as e:  # noqa: BLE001
            log.error("Auto-Start des Bots fehlgeschlagen: %s", e)
    state.updates.start(lambda: state.cfg.get("update_check", True))
    state.tracker.start()  # Trophy-Tracker weiterlaufen lassen, falls ein Spiel gewählt ist
    state.chat.start()     # Live-Chat (Twitch/YouTube/TikTok) mitlesen
    state.apply_hotkeys()  # Death Counter: Tastenkürzel (Windows)
    state.deaths.detector.start()
    state.advent.start()
    state.streamwatch.start()
    state.psn.start_keepalive()   # PSN-Anmeldung rechtzeitig selbst erneuern
    state.psn_helper.start_keepalive()
    for c in state.psn_extras:
        c.start_keepalive()
    state.tracker.start_idle()    # Spiel erkennen, auch wenn noch keins gewählt ist
    state.community.start()       # Live-Ansagen der PSN-Community
    state.databackup.start()      # automatische Datensicherung
    state.gamesync.start()        # Beta: Vote-Liste automatisch mit dem Sheet abgleichen (wenn eingeschaltet)
    await net.startup()           # Zugriff aus dem lokalen Netzwerk (wenn eingeschaltet)
    name_task = asyncio.create_task(_fill_display_name())  # noqa: F841 (läuft einmal kurz im Hintergrund)
    yield
    await net.stop()
    await state.gamesync.stop()
    await state.community.stop()
    await state.tracker.stop_idle()
    await state.psn.stop_keepalive()
    await state.psn_helper.stop_keepalive()
    for c in state.psn_extras:
        await c.stop_keepalive()
    await state.streamwatch.stop()
    await state.advent.stop()
    state.hotkeys.stop()
    await state.deaths.detector.stop()
    state.chat.stop()
    state.tracker.stop()
    await state.updates.stop()
    await state.bot.stop()
    state.bot.history.end(final=False)  # abschließen; ein baldiger Neustart setzt sie fort
    await state.databackup.stop()   # zuletzt: sichert beim Beenden, wenn gewünscht


app = FastAPI(title="Tally", lifespan=lifespan)
net = network.NetworkAccess(state.cfg, cfg_mod.save_config, app)


def _page(name: str) -> FileResponse:
    """HTML-Seite (Dashboard, Overlays) mit ``Cache-Control: no-cache``: Browser und
    OBS fragen jedes Mal kurz nach (ETag -> meist 304) und zeigen nach einem Update
    nie eine alte Fassung aus dem Zwischenspeicher."""
    return FileResponse(os.path.join(TEMPLATE_DIR, name), headers={"Cache-Control": "no-cache"})


class _RevalidatedStatic(StaticFiles):
    """Statische Dateien mit ``Cache-Control: no-cache`` ausliefern.

    Ohne diesen Header schätzt der Browser selbst, wie lange er CSS/JS aus dem
    Cache nehmen darf, und zeigt nach einem Update noch Stunden die alte
    Oberfläche. ``no-cache`` heißt: zwischenspeichern erlaubt, aber vor jeder
    Nutzung kurz nachfragen (ETag) - unverändert kostet das nur ein 304.
    """

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/static", _RevalidatedStatic(directory=STATIC_DIR), name="static")


# --- Seiten --------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
async def index():
    if not cfg_mod.is_setup_complete(state.cfg):
        return RedirectResponse("/setup")
    return _page("index.html")


@app.get("/setup", response_class=HTMLResponse)
async def setup_page():
    return _page("setup.html")


@app.get("/overlay/chat", response_class=HTMLResponse)
async def overlay_chat_page():
    """OBS-Browserquelle: gemeinsamer Chat aller Plattformen (transparent)."""
    return _page("overlay-chat.html")


@app.get("/overlay/votes", response_class=HTMLResponse)
async def overlay_votes_page():
    """OBS-Browserquelle: Einblendung bei jedem Vote (transparent, mit Ton)."""
    return _page("overlay-votes.html")


@app.get("/overlay/community", response_class=HTMLResponse)
async def overlay_community_page():
    """OBS-Browserquelle: Zuschauer der PSN-Community hat eine Platin geholt (transparent, mit Ton)."""
    return _page("overlay-community.html")


@app.get("/overlay/deaths", response_class=HTMLResponse)
async def overlay_deaths_page():
    """OBS-Browserquelle: Death Counter (transparent)."""
    return _page("overlay-deaths.html")


@app.get("/overlay/platinum", response_class=HTMLResponse)
async def overlay_platinum_page():
    """OBS-Browserquelle (Vollbild): große Feier, wenn eine Platin fällt (transparent, mit Ton)."""
    return _page("overlay-platinum.html")


@app.get("/overlay/profile", response_class=HTMLResponse)
async def overlay_profile_page():
    """OBS-Browserquelle: Gesamtstand des PSN-Profils (Level, Trophäen je Typ)."""
    return _page("overlay-profile.html")


@app.get("/api/overlay/profile")
async def overlay_profile_data():
    return state.tracker.profile_overlay()


@app.post("/api/tracker/test-profile")
async def tracker_test_profile():
    state.tracker.test_profile()
    return {"ok": True}


@app.get("/overlay/trophies", response_class=HTMLResponse)
async def overlay_page():
    """OBS-Browserquelle mit den Trophäen des aktuellen Spiels (transparent)."""
    return _page("overlay.html")


# --- Zustand -------------------------------------------------------------
@app.get("/api/state")
async def api_state():
    pub = cfg_mod.public_state(state.cfg)
    pub["bot"] = state.bot.status()
    pub["auth_problems"] = twitch.problems_for_ui() + ([{
        "key": "youtube", "message": youtube.problem,
        "action": "Unter Live-Chat → Quellen das YouTube-Konto neu verbinden."}] if youtube.problem else [])
    pub["start_blocker"] = state.bot.start_blocker()
    pub["overlay_quiet"] = _overlay_quiet()
    pub["vote_list_missing"] = state.bot.vote_list_missing()
    pub["psn_token"] = state.psn.token_status()
    pub["psn_logins_due"] = [r for r in _psn_logins() if r["due"] and not r["optional"]]
    pub["stream_auto"] = state.streamwatch.status()
    pub["update"] = state.updates.state()
    # Windows-Version ohne Konsolenfenster: "Tally beenden" im Dashboard zeigen.
    pub["background"] = os.environ.get("TALLY_BACKGROUND") == "1"
    # Unter systemd gestartet (Linux-Dienst)? Dann braucht der Neustart systemctl.
    pub["service"] = lifecycle.under_systemd()
    return pub


# --- Twitch-App ----------------------------------------------------------
@app.post("/api/twitch/app")
async def set_twitch_app(payload: dict):
    client_id = (payload.get("client_id") or "").strip()
    client_secret = (payload.get("client_secret") or "").strip()
    if not client_id:
        return JSONResponse({"error": "client_id erforderlich."}, status_code=400)
    # Leeres Secret = bestehendes behalten (wurde bereits einmal gespeichert).
    if not client_secret and not state.cfg["twitch"].get("client_secret"):
        return JSONResponse({"error": "client_secret erforderlich."}, status_code=400)
    state.cfg["twitch"]["client_id"] = client_id
    if client_secret:
        state.cfg["twitch"]["client_secret"] = client_secret
        twitch.clear_problem("client_secret")  # neues Secret sofort wieder versuchen
    cfg_mod.save_config(state.cfg)
    log.info("Twitch-App gespeichert (Client-ID: %s…).", client_id[:6])
    return {"ok": True, "redirect_uri": state.cfg["redirect_uri"]}


@app.post("/api/setup/skip-twitch")
async def skip_twitch(payload: dict):
    """Ohne Twitch weiter (nur Trophäen-Funktionen) bzw. das wieder zurücknehmen."""
    state.cfg["twitch_skipped"] = bool(payload.get("skip", True))
    cfg_mod.save_config(state.cfg)
    log.info("Einrichtung: Twitch %s.", "übersprungen (nur Trophäen-Funktionen)" if state.cfg["twitch_skipped"]
             else "wieder als Pflichtschritt")
    return {"ok": True, "status": cfg_mod.setup_status(state.cfg)}


# --- Weitergabe / Bundle (nur Entwickler-Modus sinnvoll) ----------------
@app.post("/api/dev/bundle")
async def dev_bundle_create(payload: dict):
    if not cfg_mod.is_twitch_app_configured(state.cfg):
        return JSONResponse({"error": "Bitte zuerst die Twitch-App einrichten."}, status_code=400)
    include_sheets = bool(payload.get("include_sheets", False))
    has_sa = os.path.exists(cfg_mod.service_account_path(state.cfg))
    sheets_bundled = include_sheets and has_sa
    cfg_mod.write_bundle(
        state.cfg["twitch"]["client_id"],
        state.cfg["twitch"]["client_secret"],
        sheets_bundled,
    )
    log.info("Weitergabe-Bundle erstellt (Service-Account mitliefern: %s).", sheets_bundled)
    include = ["app_credentials.json", "run.py", "requirements.txt", "README.md", "votebot/"]
    if sheets_bundled:
        include.append("service_account.json")
    return {
        "ok": True,
        "sheets_bundled": sheets_bundled,
        "sheets_requested": include_sheets,
        "service_account_present": has_sa,
        "include": include,
        "exclude": ["config.json", "Vote_IDs.csv", "inaccurate_games.csv", ".venv/"],
    }


@app.delete("/api/dev/bundle")
async def dev_bundle_delete():
    removed = cfg_mod.remove_bundle()
    return {"ok": True, "removed": removed}


# --- OAuth ---------------------------------------------------------------
@app.get("/api/oauth/start")
async def oauth_start(account: str = "broadcaster"):
    if account not in ("broadcaster", "chat_bot"):
        return JSONResponse({"error": "unbekannter Account"}, status_code=400)
    if not cfg_mod.is_twitch_app_configured(state.cfg):
        return JSONResponse({"error": "Bitte zuerst die Twitch-App eintragen."}, status_code=400)
    st = secrets.token_urlsafe(24)
    # PKCE nur für Tallys öffentliche App (ohne Secret); eigene Apps wie bisher.
    verifier = twitch.new_pkce_verifier() if cfg_mod.is_public_client(state.cfg) else ""
    state.oauth_pending[st] = {"account": account, "ts": time.time(), "verifier": verifier}
    url = twitch.build_auth_url(state.cfg, account, st, verifier)
    return {"url": url}


@app.get("/oauth/callback", response_class=HTMLResponse)
async def oauth_callback(request: Request):
    params = request.query_params
    code = params.get("code")
    st = params.get("state")
    error = params.get("error_description") or params.get("error")

    if error:
        return _callback_html(False, f"Twitch meldete: {error}")
    pending = state.oauth_pending.pop(st, None) if st else None
    if not code or not pending:
        return _callback_html(False, "Ungültiger oder abgelaufener Login-Vorgang.")

    account = pending["account"]
    try:
        async with aiohttp.ClientSession() as session:
            await twitch.exchange_code(session, state.cfg, account, code, pending.get("verifier", ""))
    except Exception as e:  # noqa: BLE001
        log.error("OAuth-Austausch fehlgeschlagen: %s", e)
        return _callback_html(False, f"Login fehlgeschlagen: {e}")

    login = state.cfg[account].get("login", "?")
    return _callback_html(True, f"Account '{login}' verknüpft. Du kannst dieses Fenster schließen.")


# --- YouTube-Konto (eigenes Google-Projekt) ------------------------------------
@app.get("/api/youtube")
async def youtube_state():
    return {**youtube.public(state.cfg), "chat": state.chat.status.get("youtube", {}),
            "chat_enabled": bool(state.chat.settings["youtube"].get("enabled")),
            "live": bool(state.chat.yt_chat_id), "bot_running": state.bot.running}


@app.post("/api/youtube/app")
async def youtube_app(payload: dict):
    try:
        youtube.set_app(state.cfg, payload.get("client_id") or "", payload.get("client_secret") or "")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    cfg_mod.save_config(state.cfg)
    return {"ok": True, **(await youtube_state())}


@app.get("/api/youtube/oauth/start")
async def youtube_oauth_start():
    if not youtube.is_configured(state.cfg):
        return JSONResponse({"error": "Bitte zuerst Client-ID und Client-Secret eintragen."}, status_code=400)
    st = secrets.token_urlsafe(24)
    verifier = youtube.new_verifier()
    state.oauth_pending[st] = {"account": "youtube", "ts": time.time(), "verifier": verifier}
    return {"url": youtube.build_auth_url(state.cfg, st, verifier)}


@app.get(youtube.CALLBACK_PATH, response_class=HTMLResponse)
async def youtube_oauth_callback(request: Request):
    params = request.query_params
    back = dict(title="YouTube-Login", back="/#chat/sources", back_label="Zurück zu Tally")
    error = params.get("error_description") or params.get("error")
    if error:
        msg = "Anmeldung abgebrochen." if error == "access_denied" else f"Google meldete: {error}"
        return _callback_html(False, msg, **back)
    st = params.get("state")
    pending = state.oauth_pending.pop(st, None) if st else None
    if not params.get("code") or not pending or pending.get("account") != "youtube":
        return _callback_html(False, "Ungültiger oder abgelaufener Login-Vorgang.", **back)
    try:
        async with aiohttp.ClientSession() as session:
            title = await youtube.exchange_code(session, state.cfg, params["code"], pending["verifier"])
    except Exception as e:  # noqa: BLE001
        log.error("YouTube-Anmeldung fehlgeschlagen: %s", e)
        return _callback_html(False, f"Anmeldung fehlgeschlagen: {e}", **back)
    # Chat mitlesen einschalten; ohne eigenen Eintrag gilt der verbundene Kanal
    state.chat.settings["youtube"]["enabled"] = True
    cfg_mod.save_config(state.cfg)
    state.chat.start()
    return _callback_html(True, f"YouTube-Kanal „{title}“ verbunden. Du kannst dieses Fenster schließen.", **back)


@app.post("/api/youtube/settings")
async def youtube_settings(payload: dict):
    if "commands" in payload:
        youtube.settings(state.cfg)["commands"] = bool(payload["commands"])
    cfg_mod.save_config(state.cfg)
    return {"ok": True, **(await youtube_state())}


@app.delete("/api/youtube")
async def youtube_disconnect():
    async with aiohttp.ClientSession() as session:
        await youtube.disconnect(session, state.cfg)
    state.chat.start()
    return {"ok": True, **(await youtube_state())}


@app.post("/api/youtube/test")
async def youtube_test():
    """Testnachricht in den laufenden YouTube-Chat (kostet 50 Einheiten)."""
    if not youtube.is_connected(state.cfg):
        return JSONResponse({"error": "Das YouTube-Konto ist nicht verbunden."}, status_code=400)
    if not state.chat.yt_chat_id:
        return JSONResponse({"error": "Tally findet gerade keinen laufenden Livestream mit Chat."}, status_code=400)
    async with aiohttp.ClientSession() as session:
        ok = await youtube.send_chat_message(session, state.cfg, state.chat.yt_chat_id,
                                             "👋 Tally ist mit dem Chat verbunden. Befehle: !top, !rang, !info, !befehle")
    if not ok:
        return JSONResponse({"error": "Die Nachricht ging nicht raus. Details stehen im Live-Log."}, status_code=400)
    return {"ok": True, **(await youtube_state())}


# --- YouTube-Votes und Tally-Punkte ----------------------------------------------
def _yt_reserved_commands() -> set[str]:
    names = set(state.bot.commands.handlers)
    com = getattr(state.bot, "community", None)
    if com is not None:
        from ..community import ALIASES, HELP
        names |= {"!" + c for c in HELP} | set(ALIASES)
    return names


@app.get("/api/ytvotes")
async def ytvotes_state():
    yv = state.bot.ytvotes
    conf = ytvotes_mod.settings(state.cfg)
    return {"settings": conf, "viewers": yv.leaderboard(200), "active": len(yv.active(state.cfg)),
            "live": bool(state.chat.yt_chat_id), "chat_enabled": bool(state.chat.settings["youtube"].get("enabled")),
            "connected": youtube.is_connected(state.cfg), "bot_running": state.bot.running}


@app.post("/api/ytvotes/settings")
async def ytvotes_settings(payload: dict):
    try:
        ytvotes_mod.apply_settings(state.cfg, payload, _yt_reserved_commands())
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    cfg_mod.save_config(state.cfg)
    return {"ok": True, **(await ytvotes_state())}


@app.post("/api/ytvotes/points/{cid}")
async def ytvotes_set_points(cid: str, payload: dict):
    try:
        state.bot.ytvotes.set_points(cid, payload.get("points"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True, **(await ytvotes_state())}


@app.post("/api/ytvotes/points-reset")
async def ytvotes_reset_points():
    state.bot.ytvotes.reset_points()
    return {"ok": True, **(await ytvotes_state())}


# --- Chat-Modus ----------------------------------------------------------
@app.post("/api/chat/mode")
async def set_chat_mode(payload: dict):
    use_broadcaster = bool(payload.get("use_broadcaster", True))
    state.cfg["chat_bot"]["use_broadcaster"] = use_broadcaster
    if use_broadcaster:
        # separaten Bot-Account vergessen
        for f in ("access_token", "refresh_token", "token_expiry", "user_id", "login"):
            state.cfg["chat_bot"][f] = ""
    cfg_mod.save_config(state.cfg)
    return {"ok": True}


# --- Rewards -------------------------------------------------------------
@app.get("/api/rewards/existing")
async def rewards_existing():
    try:
        async with aiohttp.ClientSession() as session:
            rewards = await twitch.get_custom_rewards(session, state.cfg, only_manageable=True)
        return {"ok": True, "rewards": [
            {"id": r["id"], "title": r["title"], "cost": r.get("cost", 0)} for r in rewards
        ]}
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


@app.get("/api/rewards/all")
async def rewards_all():
    """Belohnungs-Zentrale: alle Kanalpunkte-Belohnungen des Kanals, dazu, ob Tally
    sie zählt und ob Tally sie ändern darf (nur selbst angelegte)."""
    try:
        async with aiohttp.ClientSession() as session:
            every = await twitch.get_custom_rewards(session, state.cfg, only_manageable=False)
            mine = {r["id"] for r in await twitch.get_custom_rewards(session, state.cfg, only_manageable=True)}
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    linked = {r["reward_id"]: r for r in state.cfg.get("rewards", []) if r.get("reward_id")}
    rows = []
    for r in every:
        entry = linked.pop(r["id"], None)
        if entry is not None:
            fix = {}
            if bool(entry.get("foreign")) != (r["id"] not in mine):
                fix["foreign"] = r["id"] not in mine      # Herkunft nachtragen (ältere Einträge)
            if entry.get("title") != r["title"]:
                fix["title"] = r["title"]                  # auf Twitch umbenannt
            if fix:
                entry = {**entry, **fix}
                _upsert_reward(entry)
        rows.append({
            "id": r["id"], "title": r["title"], "cost": r.get("cost", 0), "prompt": r.get("prompt", ""),
            "enabled": r.get("is_enabled", True), "paused": r.get("is_paused", False),
            "input": r.get("is_user_input_required", False), "color": r.get("background_color", ""),
            "limit": twitch.limit_of(r), "manageable": r["id"] in mine, "linked": entry,
        })
    rows.sort(key=lambda x: (x["linked"] is None, not x["manageable"], x["cost"]))
    missing = list(linked.values())       # verknüpft, auf Twitch aber gelöscht
    return {"ok": True, "login": state.cfg.get("broadcaster", {}).get("login", ""), "rewards": rows,
            "missing": missing, "push": state.bot.push_live, "running": state.bot.running}


@app.post("/api/rewards/{reward_id}/edit")
async def rewards_edit(reward_id: str, payload: dict):
    """Ändert eine Belohnung: auf Twitch (Name, Kosten, Text, an/aus, Grenze; nur bei
    von Tally angelegten) und in Tally (Typ, Gewicht; nur bei verknüpften)."""
    fields: dict = {}
    if "title" in payload:
        title = " ".join(str(payload["title"] or "").split())
        if not title:
            return JSONResponse({"error": "Der Name darf nicht leer sein."}, status_code=400)
        if len(title) > 45:
            return JSONResponse({"error": "Twitch erlaubt höchstens 45 Zeichen als Namen."}, status_code=400)
        fields["title"] = title
    if "cost" in payload:
        try:
            cost = int(payload["cost"])
        except (TypeError, ValueError):
            cost = 0
        if cost < 1:
            return JSONResponse({"error": "Die Kosten müssen eine ganze Zahl ab 1 sein."}, status_code=400)
        fields["cost"] = cost
    if "prompt" in payload:
        fields["prompt"] = str(payload["prompt"] or "")[:200]
    if "enabled" in payload:
        fields["is_enabled"] = bool(payload["enabled"])
    if "paused" in payload:
        fields["is_paused"] = bool(payload["paused"])
    if payload.get("require_input"):
        fields["is_user_input_required"] = True
    try:
        if "limit" in payload:
            fields.update(twitch.limit_fields(payload["limit"]))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    entry = next((r for r in state.cfg.get("rewards", []) if r.get("reward_id") == reward_id), None)
    new_entry = None
    if entry is not None and ("kind" in payload or "weight" in payload):
        try:
            new_entry = _reward_entry(reward_id, fields.get("title", entry.get("title", "")),
                                      {**entry, **{k: payload[k] for k in ("kind", "weight") if k in payload}})
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
    reward = None
    if fields:
        try:
            async with aiohttp.ClientSession() as session:
                reward = await twitch.update_reward(session, state.cfg, reward_id, fields)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": str(e)}, status_code=400)
    if entry is not None:
        merged = {**entry, **(new_entry or {})}
        if new_entry and new_entry.get("kind") != "vote":
            merged.pop("weight", None)
        if reward:
            merged["title"] = reward.get("title", merged.get("title"))
            merged["limit"] = twitch.limit_of(reward)
        _upsert_reward(merged)
    return {"ok": True}


@app.get("/api/rewards/foreign")
async def rewards_foreign():
    """Belohnungen auf dem Kanal, die nicht mit Tally (dieser Twitch-App) angelegt wurden."""
    try:
        async with aiohttp.ClientSession() as session:
            rewards = await twitch.get_foreign_rewards(session, state.cfg)
        return {"ok": True, "login": state.cfg.get("broadcaster", {}).get("login", ""), "rewards": [
            {"id": r["id"], "title": r["title"], "cost": r.get("cost", 0), "enabled": r.get("is_enabled", True)}
            for r in rewards]}
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


# Random Vote: Standardbereich und Obergrenze der zufälligen Punkte.
RANDOM_DEFAULT_MIN, RANDOM_DEFAULT_MAX = 1, 20
RANDOM_LIMIT = 1000


def _reward_entry(reward_id: str, title: str, payload: dict) -> dict:
    """Baut den gespeicherten Reward-Eintrag aus den Formulardaten.
    Wirft ``ValueError`` mit einer Meldung fürs Dashboard bei ungültigen Werten.
    Der Punktebereich des Random Vote ist keine Eigenschaft der Belohnung,
    sondern die Einstellung ``random_vote`` (siehe ``/api/settings``)."""
    kind = payload.get("kind", "vote")
    if kind not in ("vote", "random", "advent", "ai", "trophy_hour", "suggest_short", "suggest_long"):
        raise ValueError(f"Unbekannter Typ '{kind}'.")
    entry = {"reward_id": reward_id, "title": title, "kind": kind}
    entry["limit"] = twitch.normalize_limit(payload.get("limit"))
    if kind == "vote":
        try:
            try:
                w = payload.get("weight", 1)
                if isinstance(w, float) and not w.is_integer():
                    raise ValueError
                w = int(w)
            except (TypeError, ValueError):
                w = 0
            if w < 1:
                raise ValueError(f"„{title}“: Das Gewicht muss eine ganze Zahl ab 1 sein.")
            entry["weight"] = w
        except (TypeError, ValueError) as e:
            raise ValueError("Gewicht muss eine ganze Zahl sein.") from e
    return entry


def _random_range(lo, hi) -> dict:
    """Prüft den Punktebereich des Random Vote. Wirft ``ValueError``."""
    try:
        lo, hi = int(lo), int(hi)
    except (TypeError, ValueError) as e:
        raise ValueError("Random Vote: Punkte müssen ganze Zahlen sein.") from e
    if not 1 <= lo <= hi <= RANDOM_LIMIT:
        raise ValueError(f"Random Vote: Minimum ab 1, Maximum höchstens {RANDOM_LIMIT}, "
                         "Minimum nicht größer als Maximum.")
    return {"min": lo, "max": hi}


@app.post("/api/rewards/create")
async def rewards_create(payload: dict):
    title = (payload.get("title") or "").strip()
    try:
        cost = payload.get("cost", 100)
        if isinstance(cost, float) and not cost.is_integer():
            raise ValueError
        cost = int(cost)
    except (TypeError, ValueError):
        cost = 0
    if not title:
        return JSONResponse({"error": "Bitte einen Namen für die Belohnung eingeben."}, status_code=400)
    if cost < 1:
        return JSONResponse({"error": f"„{title}“: Die Kosten müssen eine ganze Zahl ab 1 sein."}, status_code=400)
    try:
        _reward_entry("", title, payload)  # Eingaben prüfen, bevor Twitch angefragt wird
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    try:
        async with aiohttp.ClientSession() as session:
            # Vote braucht den Spielnamen, AI braucht die Frage -> immer Eingabe nötig.
            # Weihnachtsvote mit Automatik: nur am Adventssonntag sichtbar anlegen.
            enabled = True
            if payload.get("kind") == advent_mod.KIND and advent_mod.settings(state.cfg)["auto"]:
                enabled = advent_mod.is_open(state.cfg, advent_mod.stream_day())
            reward = await twitch.create_custom_reward(
                session, state.cfg, title, cost, prompt=payload.get("prompt", ""),
                require_input=True, limit=payload.get("limit"), enabled=enabled,
            )
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)

    entry = _reward_entry(reward["id"], reward["title"], {**payload, "limit": twitch.limit_of(reward)})
    _upsert_reward(entry)
    return {"ok": True, "reward": entry}


@app.post("/api/rewards/{reward_id}/limit")
async def rewards_limit(reward_id: str, payload: dict):
    """Ändert nachträglich, wie oft eine Belohnung pro Stream eingelöst werden kann."""
    try:
        limit = twitch.normalize_limit(payload.get("limit"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    entry = next((r for r in state.cfg.get("rewards", []) if r.get("reward_id") == reward_id), None)
    if entry is None:
        return JSONResponse({"error": "Belohnung nicht gefunden."}, status_code=404)
    try:
        async with aiohttp.ClientSession() as session:
            reward = await twitch.update_reward_limit(session, state.cfg, reward_id, limit)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)
    entry["limit"] = twitch.limit_of(reward) if reward else limit
    _upsert_reward(entry)
    return {"ok": True, "reward": entry}


@app.post("/api/rewards/link")
async def rewards_link(payload: dict):
    """Verknüpft eine bestehende Belohnung. Nicht von Tally angelegte zählt Tally
    nur mit (``foreign``): Twitch erlaubt dann weder Abhaken noch Erstatten."""
    rid = payload.get("reward_id")
    if not rid:
        return JSONResponse({"error": "reward_id erforderlich."}, status_code=400)
    try:
        async with aiohttp.ClientSession() as session:
            every = await twitch.get_custom_rewards(session, state.cfg, only_manageable=False)
            mine = {r["id"] for r in await twitch.get_custom_rewards(session, state.cfg, only_manageable=True)}
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)
    reward = next((r for r in every if r["id"] == rid), None)
    if reward is None:
        return JSONResponse({"error": "Diese Belohnung gibt es auf Twitch nicht (mehr)."}, status_code=404)
    try:
        entry = _reward_entry(rid, reward["title"], {**payload, "limit": twitch.limit_of(reward)})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    old = next((r for r in state.cfg.get("rewards", []) if r.get("reward_id") == rid), None)
    entry = {**(old or {}), **entry, "foreign": rid not in mine}
    _upsert_reward(entry)
    return {"ok": True, "reward": entry}


@app.delete("/api/rewards/{reward_id}")
async def rewards_delete(reward_id: str, delete_on_twitch: bool = False):
    state.cfg["rewards"] = [r for r in state.cfg["rewards"] if r.get("reward_id") != reward_id]
    cfg_mod.save_config(state.cfg)
    if delete_on_twitch:
        try:
            async with aiohttp.ClientSession() as session:
                deleted = await twitch.delete_custom_reward(session, state.cfg, reward_id)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": True, "warning": f"Twitch-Löschung fehlgeschlagen: {e}"})
        if not deleted:
            return {"ok": True, "warning": "Twitch hat das Löschen abgelehnt. Belohnungen, die nicht von Tally "
                                           "stammen, lassen sich nur auf Twitch löschen."}
    return {"ok": True}


def _upsert_reward(entry: dict) -> None:
    rewards = state.cfg.setdefault("rewards", [])
    for i, r in enumerate(rewards):
        if r.get("reward_id") == entry["reward_id"]:
            rewards[i] = entry
            break
    else:
        rewards.append(entry)
    cfg_mod.save_config(state.cfg)


# --- Google Sheets -------------------------------------------------------
@app.post("/api/sheets/upload")
async def sheets_upload(file: UploadFile):
    content = await file.read()
    # Validieren, dass es eine Service-Account-JSON ist.
    try:
        import json as _json

        data = _json.loads(content)
    except Exception:
        return JSONResponse({"error": "Die Datei ist keine gültige JSON-Datei."}, status_code=400)
    if not isinstance(data, dict) or data.get("type") != "service_account" or "client_email" not in data:
        return JSONResponse({"error": "Das ist keine Schlüsseldatei eines Dienstkontos. In der Google Cloud Console "
                                      "unter Dienstkonto → Schlüssel → „Schlüssel hinzufügen“ → JSON erzeugen."},
                            status_code=400)
    missing = [k for k in ("private_key", "token_uri") if not data.get(k)]
    if missing or "BEGIN PRIVATE KEY" not in str(data.get("private_key", "")):
        return JSONResponse({"error": "Der Schlüsseldatei fehlt der private Schlüssel. Lade die komplette JSON-Datei "
                                      "hoch, so wie Google sie heruntergeladen hat."}, status_code=400)

    with open(cfg_mod.service_account_path(state.cfg), "wb") as f:
        f.write(content)
    log.info("Service-Account-JSON gespeichert (%s).", data.get("client_email"))
    return {"ok": True, "client_email": data.get("client_email")}


@app.post("/api/sheets/config")
async def sheets_config(payload: dict):
    from ..sheets import extract_spreadsheet_id

    sid = extract_spreadsheet_id(payload.get("spreadsheet_id", ""))
    if not sid:
        return JSONResponse({"error": "Bitte den Link deines Google Sheets einfügen."}, status_code=400)
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", sid):
        return JSONResponse({"error": "Das sieht nicht nach einem Google-Sheet-Link aus. Kopier die Adresse aus der "
                                      "Adresszeile, sie beginnt mit https://docs.google.com/spreadsheets/d/…"},
                            status_code=400)
    if sid != state.cfg["sheets"].get("spreadsheet_id"):
        state.cfg["sheets"]["verified_id"] = ""      # neue ID: erst nach erfolgreichem Test „erledigt“
    state.cfg["sheets"]["spreadsheet_id"] = sid
    if "worksheet_index" in payload:
        state.cfg["sheets"]["worksheet_index"] = int(payload.get("worksheet_index", 0))
    cfg_mod.save_config(state.cfg)
    return {"ok": True, "spreadsheet_id": sid}


@app.get("/api/commands/active")
async def commands_active():
    """Chat-Befehle, auf die Tally gerade antwortet (wie !befehle), nach Bereich."""
    cmds = state.bot.commands
    groups = cmds._help_entries()
    titles = {t for t, _ in groups}
    tracker = getattr(state.bot, "tracker", None)
    if "Trophäen" not in titles and tracker is not None and (state.cfg.get("psn") or {}).get("refresh_token"):
        # !trophies antwortet, sobald ein Spiel läuft: bei verbundenem PSN-Konto mit aufführen
        groups.insert(1, ("Trophäen", [("trophies", "!trophies", "der Trophäen-Stand im Spiel, das gerade läuft.")]))
    return {"groups": [{"title": t, "items": [{"name": n, "usage": u, "text": x} for n, u, x in items]}
                       for t, items in groups],
            "help": "!befehle"}


@app.post("/api/sheets/test")
async def sheets_test():
    result = await state.bot.sheets.test_connection(state.cfg)
    if result.get("ok"):
        state.cfg["sheets"]["verified_id"] = state.cfg["sheets"].get("spreadsheet_id", "")
        cfg_mod.save_config(state.cfg)
    status = 200 if result.get("ok") else 400
    return JSONResponse(result, status_code=status)


@app.get("/api/sheets/standings")
async def sheets_standings(fresh: bool = False):
    try:
        if not state.bot.sheets.ready:
            await state.bot.sheets.connect(state.cfg)
        standings = await state.bot.sheets.get_standings(fresh=fresh)
        return {"ok": True, "standings": standings, "issues": state.bot.sheets.issues}
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


MAX_GAME_NAME = 150
MAX_GAME_SYSTEM = 30
MAX_GAME_NOTES = 200


@app.post("/api/sheets/games")
async def sheets_add_game(payload: dict):
    """Nimmt ein neues Spiel (0 Votes) in die Voting-Liste im Sheet auf,
    optional mit Plattform (``system``) und Besonderheiten (``notes``)."""
    def clean(key: str) -> str:
        return " ".join(str(payload.get(key) or "").split())

    name, system, notes = clean("name"), clean("system"), clean("notes")
    if not name:
        return JSONResponse({"error": "Spielname erforderlich."}, status_code=400)
    if not is_valid_game_name(name):
        return JSONResponse({"error": "Der Spielname muss mindestens einen Buchstaben enthalten."},
                            status_code=400)
    for label, value, limit in (("Spielname", name, MAX_GAME_NAME),
                                ("Plattform", system, MAX_GAME_SYSTEM),
                                ("Besonderheiten", notes, MAX_GAME_NOTES)):
        if len(value) > limit:
            return JSONResponse({"error": f"{label} ist zu lang (max. {limit} Zeichen)."}, status_code=400)
    try:
        if not state.bot.sheets.ready:
            await state.bot.sheets.connect(state.cfg)
        result = await state.bot.sheets.add_games([{"name": name, "system": system, "notes": notes}])
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)
    if not result["added"]:
        return JSONResponse(
            {"error": f'"{result["existing"][0]}" steht schon im Sheet.'}, status_code=409)
    return {"ok": True, "added": result["added"]}


# --- Updates ---------------------------------------------------------------
@app.get("/api/update")
async def update_state():
    return state.updates.state()


@app.post("/api/update/install")
async def update_install():
    """Ein-Klick-Update (installierte Windows-Version): Setup laden, prüfen,
    still starten und Tally beenden. Läuft im Hintergrund; den Fortschritt
    liefert /api/update."""
    upd = state.updates
    if not upd.state()["can_install"]:
        return JSONResponse({"error": "Ein-Klick-Update ist hier nicht möglich. Bitte das Setup von der Release-Seite laden."},
                            status_code=400)
    if upd.install["phase"] in ("download", "verify", "starting"):
        return upd.state()

    async def shutdown() -> None:
        # Bot sauber stoppen, Antwort ans Dashboard noch zustellen, dann beenden
        # (vorher das Symbol im Infobereich entfernen).
        await state.bot.stop()

        def leave() -> None:
            lifecycle.run_exit_hooks()
            os._exit(0)

        asyncio.get_running_loop().call_later(1.5, leave)

    asyncio.create_task(upd.download_and_launch(shutdown))
    await asyncio.sleep(0)
    return upd.state()


# --- Sheet-Sicherungen ------------------------------------------------------
@app.get("/api/backups")
async def backups_list():
    return {"backups": state.bot.sheets.list_backups()}


@app.post("/api/backups")
async def backups_create():
    try:
        if not state.bot.sheets.ready:
            await state.bot.sheets.connect(state.cfg)
        name = await state.bot.sheets.backup_now()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True, "name": name}


@app.post("/api/backups/{name}/restore")
async def backups_restore(name: str):
    try:
        if not state.bot.sheets.ready:
            await state.bot.sheets.connect(state.cfg)
        result = await state.bot.sheets.restore_backup(name)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Sheet-Fehler: {e}"}, status_code=400)
    return {"ok": True, **result}


# --- Spiel gespielt ---------------------------------------------------------
async def _ensure_sheets() -> None:
    if not state.bot.sheets.ready:
        await state.bot.sheets.connect(state.cfg)


@app.get("/api/played")
async def played_list():
    try:
        await _ensure_sheets()
        return {"played": await state.bot.sheets.list_played()}
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)


@app.post("/api/played")
async def played_mark(payload: dict):
    """Markiert ein Spiel als gespielt: raus aus der Abstimmung, ins Blatt
    "Gespielt", auf Wunsch mit Ankündigung im Chat."""
    game = (payload.get("game") or "").strip()
    if not game:
        return JSONResponse({"error": "Spiel fehlt."}, status_code=400)
    try:
        await _ensure_sheets()
        result = await state.bot.mark_played(game, announce=bool(payload.get("announce", True)))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Sheet-Fehler: {e}"}, status_code=400)
    return {"ok": True, **result}


@app.post("/api/played/restore")
async def played_restore(payload: dict):
    game = (payload.get("game") or "").strip()
    try:
        await _ensure_sheets()
        result = await state.bot.restore_played(game, announce=bool(payload.get("announce", False)))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Sheet-Fehler: {e}"}, status_code=400)
    return {"ok": True, **result}


# --- Trophy Hour (Podcast-Warteschlange) ---------------------------------------
def _th_booking(payload: dict) -> tuple[int, str, str]:
    """Zeile + erwarteter Einlöser/PSN aus dem Dashboard (Schutz gegen ein
    inzwischen verändertes Blatt)."""
    try:
        row = int(payload.get("row"))
    except (TypeError, ValueError) as e:
        raise ValueError("Zeile fehlt.") from e
    return row, str(payload.get("user") or ""), str(payload.get("psn") or "")


async def _th_call(fn):
    try:
        await _ensure_sheets()
        return {"ok": True, **(await fn())}
    except (ValueError, LookupError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Sheet-Fehler: {e}"}, status_code=400)


@app.get("/api/trophyhour")
async def trophy_overview(fresh: bool = False):
    return await _th_call(lambda: state.bot.trophy.overview(fresh=fresh))


@app.post("/api/trophyhour/create-sheet")
async def trophy_create_sheet():
    return await _th_call(lambda: state.bot.trophy.create_sheet())


@app.post("/api/trophyhour/book")
async def trophy_book(payload: dict):
    """Buchung von Hand eintragen (z. B. außerhalb der Kanalpunkte vereinbart)."""
    user = (payload.get("user") or "").strip()
    psn = trophyhour.valid_psn(payload.get("psn") or "")
    if not user:
        return JSONResponse({"error": "Einlöser fehlt."}, status_code=400)
    if not psn:
        return JSONResponse({"error": "PSN-ID ungültig (3 bis 16 Zeichen: Buchstaben, Zahlen, - und _)."}, status_code=400)
    return await _th_call(lambda: state.bot.trophy.book(user, psn))


@app.post("/api/trophyhour/complete")
async def trophy_complete(payload: dict):
    try:
        row, user, psn = _th_booking(payload)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    games = payload.get("games") or []
    if isinstance(games, str):
        games = trophyhour.split_games(games)
    return await _th_call(lambda: state.bot.trophy.complete(row, user, psn, payload.get("date") or "", games))


@app.post("/api/trophyhour/reopen")
async def trophy_reopen(payload: dict):
    try:
        row, user, psn = _th_booking(payload)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return await _th_call(lambda: state.bot.trophy.reopen(row, user, psn))


@app.post("/api/trophyhour/remove")
async def trophy_remove(payload: dict):
    try:
        row, user, psn = _th_booking(payload)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return await _th_call(lambda: state.bot.trophy.remove(row, user, psn))


@app.post("/api/trophyhour/check")
async def trophy_check(payload: dict):
    """Wurden diese Spiele schon in einer Folge besprochen?"""
    names = payload.get("games") or []
    if isinstance(names, str):
        names = trophyhour.split_games(names)

    async def _do():
        entries = await state.bot.trophy.entries()
        return {"results": trophyhour.check_games(entries, names[:10])}
    return await _th_call(_do)


# --- Spielvorschläge (Platin Playlist) ------------------------------------------
@app.get("/api/suggestions")
async def suggestions_list():
    bot = state.bot
    games = bot.sheets.games_list
    cutoff = 70

    def view(e: dict) -> dict:
        out = {k: e.get(k) for k in ("id", "user", "input", "kind", "time", "status", "game", "note", "decided_at")}
        out["kind_label"] = suggest_mod.KINDS.get(e["kind"], "")
        if e["status"] == "open":
            hit = best_match(e["input"], games, cutoff) if games else None
            out["similar"] = hit[0] if hit else None
        return out

    return {"open": [view(e) for e in bot.suggestions.open()],
            "recent": [view(e) for e in bot.suggestions.recent()]}


@app.post("/api/suggestions/{sid}/approve")
async def suggestions_approve(sid: str, payload: dict):
    def clean(key: str, limit: int) -> str:
        return " ".join(str(payload.get(key) or "").split())[:limit]

    hours = clean("hours", 5)
    if hours and not hours.isdigit():
        return JSONResponse({"error": "Dauer bitte als ganze Stunden angeben."}, status_code=400)
    try:
        await _ensure_sheets()
        result = await state.bot.approve_suggestion(
            sid, clean("name", MAX_GAME_NAME), system=clean("system", MAX_GAME_SYSTEM),
            duration=f"{int(hours)}h" if hours else "", announce=bool(payload.get("announce", True)))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Sheet-Fehler: {e}"}, status_code=400)
    return {"ok": True, **result}


@app.post("/api/suggestions/{sid}/reject")
async def suggestions_reject(sid: str, payload: dict):
    try:
        result = await state.bot.reject_suggestion(sid, payload.get("note") or "",
                                                   announce=bool(payload.get("announce", True)))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True, **result}


# --- Weihnachtsvote (Advent) -----------------------------------------------------
@app.get("/api/advent")
async def advent_get():
    out = advent_mod.overview(state.cfg)
    rewards = advent_mod.rewards(state.cfg)
    live, error = {}, ""
    if rewards:
        try:
            async with aiohttp.ClientSession() as session:
                live = await state.advent.read_state(session, force=True)
        except Exception as e:  # noqa: BLE001
            error = str(e)
    out["rewards"] = [{"reward_id": r["reward_id"], "title": r.get("title", ""), "limit": r.get("limit") or "none",
                       "enabled": live.get(r["reward_id"])} for r in rewards]
    out["error"] = error or state.advent.error
    return out


@app.post("/api/advent/settings")
async def advent_settings(payload: dict):
    a = advent_mod.settings(state.cfg)
    if "auto" in payload:
        a["auto"] = bool(payload["auto"])
    if "announce" in payload:
        a["announce"] = bool(payload["announce"])
    if isinstance(payload.get("points"), list) and len(payload["points"]) == 4:
        try:
            pts = [int(v) for v in payload["points"]]
        except (TypeError, ValueError):
            return JSONResponse({"error": "Punkte bitte als ganze Zahlen angeben."}, status_code=400)
        if not all(1 <= v <= advent_mod.MAX_POINTS for v in pts):
            return JSONResponse({"error": f"Punkte je Advent zwischen 1 und {advent_mod.MAX_POINTS}."}, status_code=400)
        a["points"] = pts
    if isinstance(payload.get("active"), list) and len(payload["active"]) == 4:
        a["active"] = [bool(v) for v in payload["active"]]
    cfg_mod.save_config(state.cfg)
    try:
        await state.advent.sync()   # Automatik sofort anwenden
    except Exception as e:  # noqa: BLE001
        log.warning("Weihnachtsvote: Abgleich nach dem Speichern fehlgeschlagen: %s", e)
    return {"ok": True, **(await advent_get())}


@app.post("/api/advent/enable")
async def advent_enable(payload: dict):
    """Weihnachtsvote von Hand ein- oder ausblenden (nur ohne Automatik)."""
    if advent_mod.settings(state.cfg)["auto"]:
        return JSONResponse({"error": "Die Automatik ist an: Tally blendet den Weihnachtsvote selbst ein und aus."},
                            status_code=400)
    if not advent_mod.rewards(state.cfg):
        return JSONResponse({"error": "Es ist noch keine Weihnachtsvote-Belohnung angelegt."}, status_code=400)
    enabled = bool(payload.get("enabled"))
    try:
        async with aiohttp.ClientSession() as session:
            await state.advent.set_enabled(session, enabled)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)
    if enabled and payload.get("announce", True):
        a = advent_mod.settings(state.cfg)
        n = advent_mod.current_advent(advent_mod.stream_day())
        if a["announce"]:
            await state._announce(f"🎄 Der Weihnachtsvote ist freigeschaltet: Dein Vote zählt "
                                  f"{a['points'][n - 1]}-fach. Frohe Adventszeit! 🎅")
    return {"ok": True, **(await advent_get())}


# --- Geburtstags-Vote -------------------------------------------------------------
@app.get("/api/birthdays")
async def birthdays_list():
    conf = bday_mod.settings(state.cfg)
    return {"settings": conf, "people": state.bot.birthdays.overview(state.cfg),
            "bot_running": state.bot.running}


@app.post("/api/birthdays")
async def birthdays_add(payload: dict):
    try:
        p = state.bot.birthdays.upsert(payload.get("user") or "", payload.get("day"), payload.get("month"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True, "person": p, **(await birthdays_list())}


@app.delete("/api/birthdays/{bid}")
async def birthdays_delete(bid: str):
    if not state.bot.birthdays.remove(bid):
        return JSONResponse({"error": "Diesen Geburtstag gibt es nicht mehr."}, status_code=404)
    return {"ok": True, **(await birthdays_list())}


@app.post("/api/birthdays/{bid}/give")
async def birthdays_give(bid: str, payload: dict):
    try:
        await _ensure_sheets()
        result = await state.bot.give_birthday(bid, payload.get("game") or "")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Sheet-Fehler: {e}"}, status_code=400)
    return {"ok": True, **result, **(await birthdays_list())}


@app.post("/api/birthdays/settings")
async def birthdays_settings(payload: dict):
    conf = bday_mod.settings(state.cfg)
    try:
        if "points" in payload:
            v = int(payload["points"])
            if not 1 <= v <= bday_mod.MAX_POINTS:
                raise ValueError(f"Geburtstags-Votes zwischen 1 und {bday_mod.MAX_POINTS}.")
            conf["points"] = v
        if "window_days" in payload:
            v = int(payload["window_days"])
            if not 0 <= v <= bday_mod.MAX_WINDOW:
                raise ValueError(f"Zeitraum zwischen 0 und {bday_mod.MAX_WINDOW} Tagen.")
            conf["window_days"] = v
    except (TypeError, ValueError) as e:
        msg = str(e) if "zwischen" in str(e) else "Bitte ganze Zahlen eingeben."
        return JSONResponse({"error": msg}, status_code=400)
    for k in ("announce", "alert"):
        if k in payload:
            conf[k] = bool(payload[k])
    cfg_mod.save_config(state.cfg)
    return {"ok": True, **(await birthdays_list())}


@app.post("/api/birthdays/test-alert")
async def birthdays_test_alert():
    games = state.bot.sheets.games_list if state.bot.sheets.ready else []
    ev = state.bot.alerts.push_birthday(user="Testzuschauer", game=games[0] if games else "Beispielspiel",
                                        weight=int(bday_mod.settings(state.cfg)["points"]),
                                        result={"rank": 1, "new_votes": 1234}, test=True)
    if not ev:
        return JSONResponse({"error": "Einblendungen sind ausgeschaltet (Votes → OBS-Einblendung)."}, status_code=400)
    return {"ok": True}


# --- Vote-Event ---------------------------------------------------------------
@app.post("/api/event/start")
async def event_start(payload: dict):
    try:
        ev = await state.bot.start_event(int(payload.get("multiplier", 2)), int(payload.get("minutes", 30)),
                                         announce=bool(payload.get("announce", True)))
    except (TypeError, ValueError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True, "event": ev}


@app.post("/api/event/stop")
async def event_stop(payload: dict | None = None):
    await state.bot.stop_event(announce=bool((payload or {}).get("announce", True)))
    return {"ok": True}


# --- Votes korrigieren --------------------------------------------------
@app.post("/api/votes/{vote_id}/undo")
async def vote_undo(vote_id: str, payload: dict | None = None):
    """Nimmt einen der letzten Votes zurück oder bucht ihn auf ein anderes
    Spiel um (``{"rebook_to": "Spielname"}``)."""
    rebook_to = ((payload or {}).get("rebook_to") or "").strip() or None
    try:
        if not state.bot.sheets.ready:
            await state.bot.sheets.connect(state.cfg)
        result = await state.bot.undo_vote(vote_id, rebook_to)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Sheet-Fehler: {e}"}, status_code=400)
    return {"ok": True, **result}


# --- Event-Warteschlange (Subs, Bits) ----------------------------------------
@app.get("/api/events")
async def events_list():
    return {"settings": events_mod.settings(state.cfg), **state.bot.events.overview(),
            "state": state.bot.events_state, "bot_running": state.bot.running,
            "need_restart": state.bot.events_need_restart()}


def _event_error(e: Exception) -> JSONResponse:
    if isinstance(e, ValueError):
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"error": f"Fehler: {e}"}, status_code=400)


@app.post("/api/events/{eid}/book")
async def events_book(eid: str, payload: dict):
    try:
        if not state.bot.events.get(eid) or not state.bot.events.get(eid).get("test"):
            await _ensure_sheets()
        result = await state.bot.book_event(eid, payload.get("allocations") or [])
    except Exception as e:  # noqa: BLE001
        return _event_error(e)
    return {"ok": True, **result, **(await events_list())}


@app.post("/api/events/{eid}/ask")
async def events_ask(eid: str):
    try:
        result = await state.bot.ask_event(eid)
    except Exception as e:  # noqa: BLE001
        return _event_error(e)
    return {"ok": True, **result, **(await events_list())}


@app.post("/api/events/{eid}/votes")
async def events_set_votes(eid: str, payload: dict):
    try:
        state.bot.events.set_votes(eid, payload.get("votes"))
    except ValueError as e:
        return _event_error(e)
    return {"ok": True, **(await events_list())}


@app.post("/api/events/{eid}/dismiss")
async def events_dismiss(eid: str):
    try:
        state.bot.events.dismiss(eid)
    except ValueError as e:
        return _event_error(e)
    return {"ok": True, **(await events_list())}


@app.post("/api/events/{eid}/restore")
async def events_restore(eid: str):
    try:
        state.bot.events.restore(eid)
    except ValueError as e:
        return _event_error(e)
    return {"ok": True, **(await events_list())}


@app.post("/api/events/test")
async def events_test():
    state.bot.events.add_test(state.cfg)
    return {"ok": True, **(await events_list())}


@app.post("/api/events/settings")
async def events_settings(payload: dict):
    try:
        events_mod.apply_settings(state.cfg, payload)
    except ValueError as e:
        return _event_error(e)
    cfg_mod.save_config(state.cfg)
    return {"ok": True, **(await events_list())}


# --- Session-Verlauf --------------------------------------------------------
# --- Discord -------------------------------------------------------------
@app.get("/api/discord")
async def discord_get():
    d = state.discord
    out = d.public()
    out["sessions"] = [{"id": s["id"], "started_at": s["started_at"], "votes": s["votes"], "points": s["points"]}
                       for s in state.bot.history.summaries()[:30]]
    return out


@app.post("/api/discord/webhook")
async def discord_webhook(payload: dict):
    url = (payload.get("url") or "").strip()
    conf = state.discord.conf
    if not url:
        conf["webhook_url"], conf["webhook_name"] = "", ""
        cfg_mod.save_config(state.cfg)
        log.info("Discord getrennt.")
        return {"ok": True}
    try:
        info = await state.discord.check(url)
    except discord_mod.DiscordError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    conf["webhook_url"], conf["webhook_name"] = url, info["name"]
    cfg_mod.save_config(state.cfg)
    log.info("Discord verbunden (Webhook „%s“).", info["name"])
    return {"ok": True, "name": info["name"]}


@app.post("/api/discord/settings")
async def discord_settings(payload: dict):
    s = state.discord.conf["summary"]
    for key in ("auto", "risers", "race", "leaderboard"):
        if key in payload:
            s[key] = bool(payload[key])
    for key, lo, hi in (("max_games", 1, 50), ("max_risers", 1, 30)):
        if key in payload:
            try:
                n = int(payload[key])
            except (TypeError, ValueError):
                return JSONResponse({"error": "Bitte eine ganze Zahl eingeben."}, status_code=400)
            if not lo <= n <= hi:
                return JSONResponse({"error": f"Erlaubt sind {lo} bis {hi}."}, status_code=400)
            s[key] = n
    if "leaderboard_url" in payload:
        url = str(payload["leaderboard_url"] or "").strip()
        if url and not re.match(r"^https?://\S+$", url):
            return JSONResponse({"error": "Der Link muss mit https:// beginnen."}, status_code=400)
        s["leaderboard_url"] = url
    if "title" in payload:
        s["title"] = str(payload["title"] or "").strip()[:200] or discord_mod.SUMMARY_DEFAULTS["title"]
    cfg_mod.save_config(state.cfg)
    return {"ok": True, **state.discord.public()}


@app.get("/api/discord/preview")
async def discord_preview(session: str = ""):
    return {"preview": await state.discord.preview(session or None)}


@app.post("/api/discord/test")
async def discord_test():
    try:
        await state.discord.send({"content": "✅ Tally ist mit diesem Kanal verbunden. Hier erscheint die Stream-Zusammenfassung."})
    except discord_mod.DiscordError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True}


@app.post("/api/discord/post")
async def discord_post(payload: dict):
    try:
        return await state.discord.post_summary(payload.get("session") or None)
    except discord_mod.DiscordError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


# --- Dashboard: Sessionverlauf -------------------------------------------
TIMELINE_COMPARE = 5   # so viele frühere Sessions bilden die Vergleichslinie


def _timeline_slots(sess: dict, step: int) -> list[list[int]]:
    """[[Abschnitt seit Session-Beginn, Votes, Einlösungen], ...] aufsteigend."""
    base = int(float(sess.get("started_at") or 0) // step * step)
    out = []
    for key, (points, count) in (sess.get("timeline") or {}).items():
        out.append([max(0, (int(key) - base) // step), int(points), int(count)])
    return sorted(out)


@app.get("/api/dashboard/timeline")
async def dashboard_timeline():
    from ..bot import TIMELINE_STEP as step
    h = state.bot.history
    live = h.current_id is not None
    cur = h.get(h.current_id) if live else (h.get(h.sessions[-1]["id"]) if h.sessions else None)
    if live and cur is not None:
        cur = dict(cur, timeline=state.bot.stats.get("timeline") or cur.get("timeline") or {})
    prev = [x for x in reversed(h.sessions)
            if x.get("timeline") and (cur is None or x["id"] != cur["id"])][:TIMELINE_COMPARE]
    # Vergleich: Ø Votes je Abschnitt über die früheren Sessions, die so lange liefen
    sums: dict[int, list[int]] = {}
    for x in prev:
        slots = _timeline_slots(x, step)
        last = max((i for i, _, _ in slots), default=-1)
        per = {i: p for i, p, _ in slots}
        for i in range(last + 1):
            acc = sums.setdefault(i, [0, 0])
            acc[0] += per.get(i, 0)
            acc[1] += 1
    compare = [[i, round(t / n, 1)] for i, (t, n) in sorted(sums.items())]
    return {
        "step": step,
        "live": live,
        "now": time.time(),
        "session": None if cur is None else {
            "id": cur["id"], "started_at": cur.get("started_at"), "ended_at": cur.get("ended_at"),
            "points": cur.get("points", 0), "votes": cur.get("votes", 0),
            "slots": _timeline_slots(cur, step),
        },
        "compare": {"sessions": len(prev), "slots": compare,
                    "avg_points": round(sum(x.get("points", 0) for x in prev) / len(prev)) if prev else 0},
    }


@app.get("/api/sessions")
async def sessions_list():
    return {"sessions": state.bot.history.summaries()}


@app.get("/api/sessions/{session_id}")
async def session_detail(session_id: str):
    s = state.bot.history.get(session_id)
    if s is None:
        return JSONResponse({"error": "Session nicht gefunden."}, status_code=404)
    return s


@app.delete("/api/sessions/{session_id}")
async def session_delete(session_id: str):
    return {"ok": True, "removed": state.bot.history.delete(session_id)}


@app.post("/api/app/quit")
async def app_quit():
    """Beendet Tally (für die Windows-Version ohne Konsolenfenster)."""
    if not lifecycle.request_shutdown():
        return JSONResponse({"error": "Tally kann hier nicht aus dem Dashboard beendet werden."},
                            status_code=400)
    log.info("Tally wird beendet (aus dem Dashboard).")
    return {"ok": True}


@app.post("/api/update/check")
async def update_check():
    """Sofort prüfen (Knopf "Jetzt prüfen"), auch wenn die automatische
    Prüfung abgeschaltet ist."""
    return await state.updates.check()


# --- Nicht erkannte Eingaben --------------------------------------------
async def _games() -> list[str]:
    sheets = state.bot.sheets
    if not sheets.ready:
        await sheets.connect(state.cfg)
    elif time.time() - sheets.last_cache_update > sheets.cache_validity:
        await sheets.update_games_cache()
    return sheets.games_list


@app.get("/api/unmatched")
async def unmatched_list():
    """Nicht erkannte Eingaben je Schreibweise, mit Vorschlägen, dazu die
    gelernten Schreibweisen (Aliase)."""
    try:
        games = await _games()
    except Exception:  # noqa: BLE001
        games = state.bot.sheets.games_list
    groups = state.bot.unmatched.groups()
    for g in groups:
        g["suggestions"] = suggestions(g["input"], games, limit=3, min_score=45)
    aliases = [{"key": k, "game": v, "missing": v not in games}
               for k, v in sorted(state.cfg.get("aliases", {}).items())]
    return {"groups": groups, "aliases": aliases, "games": sorted(games, key=str.casefold)}


@app.post("/api/unmatched/assign")
async def unmatched_assign(payload: dict):
    """Ordnet eine Schreibweise einem Spiel zu: Tally merkt sie sich für
    künftige Votes. Votes, deren Punkte nicht erstattet wurden, zählen jetzt
    nachträglich für das Spiel."""
    key = normalize(payload.get("key") or "")
    game = (payload.get("game") or "").strip()
    if not key:
        return JSONResponse({"error": "Schreibweise fehlt."}, status_code=400)
    try:
        games = await _games()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)
    if game not in games:
        return JSONResponse({"error": f'"{game}" steht nicht im Sheet.'}, status_code=400)
    taken = state.bot.unmatched.take(key)
    open_weight = sum(int(e.get("weight") or 0) for e in taken if not e.get("refunded"))
    state.cfg.setdefault("aliases", {})[key] = game
    cfg_mod.save_config(state.cfg)
    counted = 0
    if open_weight:
        try:
            result = await state.bot.sheets.register_vote(game, open_weight)
        except Exception as e:  # noqa: BLE001
            state.bot.unmatched.put_back(taken)        # nichts verlieren: später erneut zuordnen
            return JSONResponse({"error": f"Schreibweise gemerkt, Votes nachtragen fehlgeschlagen: {e}"},
                                status_code=400)
        if result:
            counted = open_weight
        else:
            state.bot.unmatched.put_back(taken)
            return JSONResponse({"error": f'Schreibweise gemerkt, aber "{game}" steht nicht mehr in der Liste. '
                                          "Die Votes bleiben unter „Nicht erkannt“."}, status_code=400)
    log.info("Schreibweise '%s' -> '%s' gelernt%s.", key, game,
             f", {counted} Vote(s) nachgetragen" if counted else "")
    return {"ok": True, "counted": counted}


@app.post("/api/unmatched/dismiss")
async def unmatched_dismiss(payload: dict):
    taken = state.bot.unmatched.take(normalize(payload.get("key") or ""))
    return {"ok": True, "removed": len(taken)}


@app.delete("/api/aliases/{key}")
async def alias_delete(key: str):
    aliases = state.cfg.setdefault("aliases", {})
    removed = aliases.pop(key, None) or aliases.pop(normalize(key), None)
    if removed:
        cfg_mod.save_config(state.cfg)
    return {"ok": True, "removed": bool(removed)}


@app.post("/api/sheets/cleanup")
async def sheets_cleanup():
    """Entfernt Zeilen ohne gültigen Spielnamen und ohne Votes aus dem Sheet."""
    try:
        if not state.bot.sheets.ready:
            await state.bot.sheets.connect(state.cfg)
        result = await state.bot.sheets.cleanup()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True, "removed": result["removed"], "issues": state.bot.sheets.issues}


# --- OpenAI / Matching / sonstige Einstellungen --------------------------
@app.post("/api/openai")
async def set_openai(payload: dict):
    if payload.get("api_key") and network.is_remote():
        return _err(network.PC_ONLY_TEXT, 403)
    if "api_key" in payload:
        key = (payload.get("api_key") or "").strip()
        if key:  # leere Eingabe lässt bestehenden Key unangetastet
            state.cfg["openai"]["api_key"] = key
    if payload.get("model"):
        state.cfg["openai"]["model"] = payload["model"].strip()
    cfg_mod.save_config(state.cfg)
    return {"ok": True}


@app.post("/api/settings")
async def set_settings(payload: dict):
    if "random_min" in payload or "random_max" in payload:
        current = state.cfg.get("random_vote", {})
        try:
            rng = _random_range(payload.get("random_min", current.get("min", RANDOM_DEFAULT_MIN)),
                                payload.get("random_max", current.get("max", RANDOM_DEFAULT_MAX)))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        state.cfg["random_vote"] = {**state.cfg.get("random_vote", {}), **rng}
    if "random_curve" in payload:
        from ..bot import RANDOM_CURVES
        if payload["random_curve"] not in RANDOM_CURVES:
            return JSONResponse({"error": "Unbekannte Verteilung für den Random Vote."}, status_code=400)
        state.cfg.setdefault("random_vote", {})["curve"] = payload["random_curve"]
    if "min_match_score" in payload:
        state.cfg["matching"]["min_match_score"] = int(payload["min_match_score"])
    if "manual_vote_user" in payload:
        state.cfg["manual_vote_user"] = (payload["manual_vote_user"] or "Dashboard").strip()
    if "autostart_bot" in payload:
        state.cfg["autostart_bot"] = bool(payload["autostart_bot"])
    if isinstance(payload.get("stream_auto"), dict):
        sa = state.streamwatch.conf
        for key in ("start", "stop"):
            if key in payload["stream_auto"]:
                sa[key] = bool(payload["stream_auto"][key])
    if "refund_unmatched" in payload:
        state.cfg["refund_unmatched"] = bool(payload["refund_unmatched"])
    if "chat_commands" in payload:
        state.cfg["chat_commands"] = bool(payload["chat_commands"])
    if "update_check" in payload:
        state.cfg["update_check"] = bool(payload["update_check"])
    if "milestones" in payload:
        state.cfg["milestones"] = bool(payload["milestones"])
    cfg_mod.save_config(state.cfg)
    return {"ok": True}


# --- Trophy-Tracker (PSN) -------------------------------------------------
def _psn_error(e: Exception) -> JSONResponse:
    if isinstance(e, psn.PSNError):
        return JSONResponse({"error": str(e), "auth": isinstance(e, psn.PSNAuthError)}, status_code=400)
    if isinstance(e, ValueError):
        return JSONResponse({"error": str(e)}, status_code=400)
    log.exception("Trophy-Tracker: unerwarteter Fehler")
    return JSONResponse({"error": f"Unerwarteter Fehler: {e}"}, status_code=500)


@app.get("/api/tracker")
async def tracker_state():
    return state.tracker.snapshot()


@app.post("/api/psn/link")
async def psn_link(payload: dict):
    try:
        me = await state.psn.link(payload.get("npsso") or "")
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    state.tracker.start()
    return {"ok": True, "online_id": me.get("online_id", "")}


@app.delete("/api/psn/link")
async def psn_unlink():
    state.tracker.stop()
    state.psn.unlink()
    log.info("PSN-Verbindung getrennt.")
    return {"ok": True}


# --- PSN-Anmeldungen (Einstellungen → PSN-Anmeldungen) ----------------------------
LOGIN_DUE_DAYS = 3      # ohne automatische Erneuerung: so lange vor Ablauf gilt eine Anmeldung als fällig


def _psn_clients() -> list[tuple]:
    """(Konto, Rolle, wofür, optional) aller PSN-Plätze in Tally."""
    out = [(state.psn, "Trophy-Tracker", "Trophy-Tracker" + ("" if state.psn_helper.linked else
                                                              " und PSN-Community"), False),
           (state.psn_helper, "Community", "Chat-Befehle, Verknüpfen und Trophäen-Archiv", False)]
    out += [(c, f"Archiv {i}", "lädt nur das Trophäen-Archiv mit", True)
            for i, c in enumerate([c for c in state.psn_extras if c.linked], 1)]
    return out


def _psn_logins() -> list[dict]:
    rows = []
    for c, role, what, optional in _psn_clients():
        if not c.linked:
            continue
        t = c.token_status()
        left = t["days_left"]
        # Fällig ist nur, was Tally nicht selbst erneuern kann: Sony gibt oft nur ~10 Tage, Tally meldet
        # sich dann mit dem gespeicherten Token neu an. Handarbeit erst, wenn das scheitert.
        due = bool(t["expired"] or t["renew_error"]
                   or (not t["auto_renew"] and left is not None and left < LOGIN_DUE_DAYS))
        rows.append({"key": c.key, "role": role, "what": what, "optional": optional,
                     "online_id": c.conf.get("login_online_id") or "", "renewed_at": c.conf.get("renewed_at"),
                     "npsso_at": c.conf.get("npsso_at"), "npsso_uses": int(c.conf.get("npsso_uses") or 0),
                     "renew_at": (t["expires_at"] - c.renew_threshold())
                     if t["expires_at"] and t["auto_renew"] else None, **t, "due": due})
    return rows


@app.get("/api/psn/logins")
async def psn_logins():
    return {"logins": _psn_logins(), "due_days": LOGIN_DUE_DAYS,
            "missing": [{"role": r, "where": w} for r, w, ok in (
                ("Trophy-Tracker", "#tracker/account", state.psn.linked),
                ("Community", "#community/viewers", state.psn_helper.linked)) if not ok]}


@app.post("/api/psn/logins/{key}/renew")
async def psn_login_renew(key: str, payload: dict):
    client = next((c for c, *_ in _psn_clients() if c.key == key and c.linked), None)
    if client is None:
        return JSONResponse({"error": "Dieses Konto ist nicht (mehr) verbunden."}, status_code=404)
    try:
        await client.renew(payload.get("npsso") or "")
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    if client is state.psn:
        state.tracker.start()
    return {"ok": True, "logins": _psn_logins()}


# --- PSN-Community ----------------------------------------------------------------
@app.post("/api/community/account")
async def community_account_link(payload: dict):
    """Eigenes PSN-Konto für die Community verbinden (NPSSO wie beim Tracker)."""
    try:
        me = await state.psn_helper.link(payload.get("npsso") or "")
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    if me.get("account_id") in _psn_account_ids(skip=state.psn_helper):
        state.psn_helper.unlink()
        return JSONResponse({"error": "Dieses PSN-Konto ist in Tally schon verbunden (Trophy-Tracker oder Archiv). "
                                      "Für die Community bringt nur ein weiteres Konto etwas, z. B. ein Nebenkonto."},
                            status_code=400)
    log.info("PSN-Community nutzt jetzt das eigene Konto %s.", me.get("online_id") or "?")
    return {"ok": True, "online_id": me.get("online_id", ""), **state.community.snapshot()}


def _psn_account_ids(skip=None) -> set[str]:
    """accountIds aller schon verbundenen PSN-Konten (Tracker, Community, Archiv)."""
    out = set()
    for c in [state.psn, state.psn_helper, *state.psn_extras]:
        if c is not skip and c.linked and c.conf.get("login_account_id"):
            out.add(c.conf["login_account_id"])
    return out


@app.post("/api/community/archive-accounts")
async def community_archive_account_add(payload: dict):
    """Weiteres PSN-Konto nur fürs Trophäen-Archiv verbinden."""
    slot = next((c for c in state.psn_extras if not c.linked), None)
    if slot is None:
        return JSONResponse({"error": f"Es sind schon {len(state.psn_extras)} Zusatzkonten verbunden. "
                                      "Trenne zuerst eins."}, status_code=400)
    try:
        me = await slot.link(payload.get("npsso") or "")
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    if me.get("account_id") in _psn_account_ids(skip=slot):
        slot.unlink()
        return JSONResponse({"error": "Dieses PSN-Konto ist in Tally schon verbunden. Für mehr Tempo braucht es "
                                      "ein weiteres, anderes Konto."}, status_code=400)
    log.info("PSN-Archiv: Zusatzkonto %s verbunden.", me.get("online_id") or "?")
    return {"ok": True, "online_id": me.get("online_id", ""), **state.community.snapshot()}


@app.delete("/api/community/archive-accounts/{key}")
async def community_archive_account_remove(key: str):
    slot = next((c for c in state.psn_extras if c.key == key), None)
    if slot is None:
        return JSONResponse({"error": "Dieses Zusatzkonto gibt es nicht."}, status_code=404)
    name = slot.conf.get("login_online_id") or key
    slot.unlink()
    log.info("PSN-Archiv: Zusatzkonto %s getrennt.", name)
    return {"ok": True, **state.community.snapshot()}


@app.delete("/api/community/account")
async def community_account_unlink():
    state.psn_helper.unlink()
    log.info("PSN-Community: eigenes Konto getrennt, sie nutzt wieder das Konto des Trophy-Trackers.")
    return {"ok": True, **state.community.snapshot()}


@app.get("/api/community")
async def community_state():
    return state.community.snapshot()


@app.post("/api/community/settings")
async def community_settings(payload: dict):
    state.community.update_settings(payload)
    cfg_mod.save_config(state.cfg)
    return state.community.snapshot()


@app.post("/api/community/test-overlay")
async def community_test_overlay():
    """Beispiel-Einblendung im Overlay (zum Einrichten in OBS)."""
    return {"ok": True, "event": state.community.plat_alerts.test()}


@app.post("/api/community/refresh/{uid}")
async def community_refresh(uid: str):
    link = state.community.store.get(uid)
    if not link:
        return JSONResponse({"error": "Diese Verknüpfung gibt es nicht mehr."}, status_code=404)
    try:
        state.community._need(1)
        await state.community.summary(link["account_id"], uid, fresh=True)
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    return state.community.snapshot()


@app.delete("/api/community/links/{uid}")
async def community_unlink(uid: str):
    link = state.community.unlink(uid)
    if link:
        log.info("PSN-Community: Verknüpfung von %s (%s) gelöst.", link.get("twitch"), link.get("online_id"))
    return state.community.snapshot()


@app.post("/api/tracker/settings")
async def tracker_settings(payload: dict):
    conf = state.tracker.conf
    if "track_online_id" in payload:
        online_id = (payload.get("track_online_id") or "").strip()
        if online_id and not trophyhour.PSN_ID.match(online_id):
            return JSONResponse({"error": "Ungültige PSN-ID (3–16 Zeichen: Buchstaben, Ziffern, - und _)."},
                                status_code=400)
        if online_id:
            try:
                await state.psn.account_id(online_id)
            except Exception as e:  # noqa: BLE001
                return _psn_error(e)
        if online_id != conf.get("track_online_id"):
            conf["track_online_id"] = online_id
            state.tracker.profile = None          # Profil-Overlay: neues Konto gleich holen
            state.tracker.profile_soon(force=True)
            state.tracker.loaded_for = ""      # Stand des neuen Nutzers frisch laden
            state.tracker._titles = (0.0, "", [])
    if isinstance(payload.get("profile_overlay"), dict):
        po, new = conf["profile_overlay"], payload["profile_overlay"]
        if new.get("layout") in ("card", "bar", "compact"):
            po["layout"] = new["layout"]
        if new.get("completion") and not po.get("completion"):
            state.tracker.profile_soon(force=True)   # Completion gleich nachholen
        for key in ("avatar", "level", "total", "completion", "transparent"):
            if key in new:
                po[key] = bool(new[key])
        if "scale" in new:
            try:
                po["scale"] = max(50, min(200, int(new["scale"])))
            except (TypeError, ValueError):
                pass
    if "only_live" in payload:
        conf["only_live"] = bool(payload["only_live"])
        state.tracker._wake.set()   # sofort abfragen bzw. pausieren
    if "poll_seconds" in payload:
        try:
            secs = int(payload["poll_seconds"])
        except (TypeError, ValueError):
            return JSONResponse({"error": "Abfrage-Takt muss eine Zahl sein."}, status_code=400)
        conf["poll_seconds"] = max(15, min(600, secs))
    if isinstance(payload.get("overlay"), dict):
        ov, new = conf["overlay"], payload["overlay"]
        if new.get("layout") in ("card", "bar", "popup"):
            ov["layout"] = new["layout"]
        for key, lo, hi in (("recent", 0, 5), ("popup_seconds", 3, 20), ("scale", 50, 200)):
            if key in new:
                try:
                    ov[key] = max(lo, min(hi, int(new[key])))
                except (TypeError, ValueError):
                    pass
        for key in ("popup", "transparent"):
            if key in new:
                ov[key] = bool(new[key])
        if "rare_percent" in new:
            try:
                ov["rare_percent"] = max(0.0, min(50.0, round(float(new["rare_percent"]), 1)))
            except (TypeError, ValueError):
                pass
        for key in ("platinum_fx", "platinum_sound", "platinum_chat"):
            if key in new:
                ov[key] = bool(new[key])
    if payload.get("auto_switch") in SWITCH_MODES:
        conf["auto_switch"] = payload["auto_switch"]
        if conf["auto_switch"] == "off":
            state.tracker.detected = None
    cfg_mod.save_config(state.cfg)
    state.tracker.start()
    return {"ok": True}


@app.get("/api/tracker/titles")
async def tracker_titles(fresh: bool = False):
    try:
        titles = await state.tracker.titles(fresh)
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    return {"titles": titles}


@app.get("/api/trophylist/titles")
async def trophylist_titles(online_id: str = "", fresh: bool = False):
    """Spiele eines Kontos (leer = Konto des Trackers) mit Gesamtstand."""
    if not state.psn.linked:
        return JSONResponse({"error": "Tally ist noch nicht bei PSN angemeldet."}, status_code=400)
    try:
        data = await state.trophylist.titles(online_id, fresh)
        return {**data, "warnings": await state.trophylist.warnings(data["titles"])}
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)


@app.get("/api/trophylist/guides")
async def trophylist_guides(online_id: str = ""):
    """Schwierigkeit und Dauer laut Guides je Spiel (getrennt, weil das Nachschlagen dauert)."""
    if not state.psn.linked:
        return JSONResponse({"error": "Tally ist noch nicht bei PSN angemeldet."}, status_code=400)
    try:
        return await state.trophylist.title_guides(online_id)
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)


@app.get("/api/trophylist/playtime")
async def trophylist_playtime(online_id: str = "", fresh: bool = False):
    """Spielzeit je Spiel laut Sony (getrennt, weil das erste Zuordnen dauern kann)."""
    if not state.psn.linked:
        return JSONResponse({"error": "Tally ist noch nicht bei PSN angemeldet."}, status_code=400)
    try:
        return await state.trophylist.playtimes(online_id, fresh)
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)


@app.get("/api/trophylist/game")
async def trophylist_game(np_id: str, service: str = "", platform: str = "", name: str = "",
                          online_id: str = "", fresh: bool = False, live: bool = False):
    """Alle Trophäen eines Spiels mit dem Stand des Kontos (``live``: laufende Aktualisierung)."""
    if not state.psn.linked:
        return JSONResponse({"error": "Tally ist noch nicht bei PSN angemeldet."}, status_code=400)
    try:
        return await state.trophylist.game(np_id, service, platform, name, online_id, fresh, live)
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)


@app.get("/api/trophylist/english")
async def trophylist_english(np_id: str, service: str = "", platform: str = ""):
    """Englische Texte der Trophäen eines Spiels (Umschalter DE/EN)."""
    if not state.psn.linked:
        return JSONResponse({"error": "Tally ist noch nicht bei PSN angemeldet."}, status_code=400)
    try:
        return await state.trophylist.english(np_id, service, platform)
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)


@app.get("/api/trophylist/search")
async def trophylist_search(np_id: str, id: int, service: str = "", platform: str = "",
                            name: str = "", trophy: str = ""):
    """Leitet zur englischen Google-Suche nach einer Trophäe weiter. Als Weiterleitung statt per
    Skript, damit der neue Tab überall aufgeht (Pop-up-Sperre auf Handy und iPad)."""
    return RedirectResponse(await state.trophylist.search_url(np_id, id, service, platform, name, trophy),
                            status_code=302, headers={"Cache-Control": "no-store"})


@app.get("/api/tracker/now-playing")
async def tracker_now_playing():
    """Gerade gespieltes Spiel per PSN-Präsenz (nur PS4/PS5)."""
    try:
        state.tracker.cooldown("now-playing")
        acc = await state.tracker.account()
        playing = await state.psn.now_playing(acc)
        out = []
        for g in playing:
            title = await state.psn.title_for_game(acc, g["title_id"]) if g["title_id"] else None
            out.append({**g, "title": title})
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    return {"playing": out}


@app.post("/api/tracker/select")
async def tracker_select(payload: dict):
    try:
        await state.tracker.select(payload)
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    return {"ok": True}


@app.post("/api/tracker/clear")
async def tracker_clear():
    state.tracker.clear()
    return {"ok": True}


@app.post("/api/tracker/active")
async def tracker_active(payload: dict):
    if not state.tracker.title:
        return JSONResponse({"error": "Bitte zuerst ein Spiel auswählen."}, status_code=400)
    state.tracker.set_active(bool(payload.get("active")))
    return {"ok": True, "active": state.tracker.conf["active"]}


@app.post("/api/tracker/sync")
async def tracker_sync():
    try:
        state.tracker.cooldown("sync")
        new = await state.tracker.sync()
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    return {"ok": True, "new": len(new)}


@app.post("/api/tracker/mark")
async def tracker_mark(payload: dict):
    try:
        trophy_id = int(payload.get("id"))
    except (TypeError, ValueError):
        return JSONResponse({"error": "Ungültige Trophäe."}, status_code=400)
    try:
        state.tracker.mark(trophy_id, bool(payload.get("on", True)))
    except ValueError as e:
        return _psn_error(e)
    return {"ok": True}


@app.post("/api/tracker/test-popup")
async def tracker_test_popup(kind: str = "normal"):
    """Beispiel-Einblendung im Overlay (zum Einrichten in OBS): normal, rare, platinum."""
    try:
        {"rare": state.tracker.test_rare, "platinum": state.tracker.test_platinum}.get(
            kind, state.tracker.test_event)()
    except ValueError as e:
        return _psn_error(e)
    return {"ok": True}


@app.post("/api/tracker/detected")
async def tracker_detected(payload: dict):
    """Vorschlag „anderes Spiel erkannt“ übernehmen oder ablehnen."""
    try:
        await state.tracker.answer_detected(bool(payload.get("accept")))
    except Exception as e:  # noqa: BLE001
        return _psn_error(e)
    return {"ok": True}


@app.get("/api/overlay/trophies")
async def overlay_data():
    d = state.tracker.overlay()
    q = _overlay_quiet()
    if q != "off":
        quiet = {"platinum_sound": False, **({"popup": False, "platinum_fx": False} if q == "pause" else {})}
        d = {**d, "settings": {**d["settings"], **quiet}, "quiet": q}
    return d


# --- Stumm-Knopf: alle OBS-Einblendungen auf einmal ------------------------------
# "off" = normal, "mute" = Einblendungen ohne Ton, "pause" = gar keine Einblendungen.
# Liegt über den einzelnen Einstellungen (die bleiben unverändert) und greift über
# die Overlay-Schnittstellen sofort in jeder OBS-Quelle. Tests aus dem Dashboard
# zeigt das Overlay auch beim Pausieren, damit man die Quelle prüfen kann.
OVERLAY_QUIET = ("off", "mute", "pause")


def _overlay_quiet() -> str:
    q = state.cfg.get("overlay_quiet", "off")
    return q if q in OVERLAY_QUIET else "off"


@app.post("/api/overlay/quiet")
async def overlay_quiet_set(payload: dict):
    mode = payload.get("mode")
    if mode not in OVERLAY_QUIET:
        return JSONResponse({"error": "Unbekannter Modus."}, status_code=400)
    state.cfg["overlay_quiet"] = mode
    cfg_mod.save_config(state.cfg)
    log.info("OBS-Einblendungen: %s.", {"off": "normal", "mute": "stumm (ohne Ton)", "pause": "pausiert"}[mode])
    return {"ok": True, "mode": mode}


# --- Vote-Einblendungen (OBS) ---------------------------------------------
@app.get("/api/vote-alerts")
async def vote_alerts_state():
    rewards = [{"reward_id": r["reward_id"], "title": r.get("title", ""), "kind": r.get("kind"),
                "weight": r.get("weight", 1), "alert": alerts_mod.reward_alert(r)}
               for r in state.cfg.get("rewards", []) if r.get("kind") in alerts_mod.ALERT_KINDS]
    return {"settings": state.bot.alerts.settings, "rewards": rewards,
            "rarities": [{"key": k, "label": alerts_mod.RARITY_LABEL[k], "color": alerts_mod.RARITY_COLOR[k]}
                         for k in alerts_mod.RARITIES]}


@app.post("/api/vote-alerts/settings")
async def vote_alerts_settings(payload: dict):
    s = state.bot.alerts.settings
    for key in ("enabled", "sound"):
        if key in payload:
            s[key] = bool(payload[key])
    for key, lo, hi in (("volume", 0, 100), ("seconds", 3, 20), ("scale", 50, 200)):
        if key in payload:
            try:
                s[key] = max(lo, min(hi, int(payload[key])))
            except (TypeError, ValueError):
                return JSONResponse({"error": "Bitte eine Zahl eingeben."}, status_code=400)
    cfg_mod.save_config(state.cfg)
    return {"ok": True}


@app.post("/api/rewards/{reward_id}/alert")
async def reward_alert_set(reward_id: str, payload: dict):
    reward = next((r for r in state.cfg.get("rewards", []) if r.get("reward_id") == reward_id), None)
    if not reward or reward.get("kind") not in alerts_mod.ALERT_KINDS:
        return JSONResponse({"error": "Belohnung nicht gefunden oder ohne Einblendung."}, status_code=404)
    try:
        changes = alerts_mod.validate(payload, reward["kind"])
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    reward.setdefault("alert", {}).update(changes)
    cfg_mod.save_config(state.cfg)
    return {"ok": True, "alert": alerts_mod.reward_alert(reward)}


@app.post("/api/vote-alerts/test")
async def vote_alerts_test(payload: dict):
    try:   # echter Spielname fürs Beispiel, wenn das Sheet erreichbar ist
        games = state.bot.sheets.games_list if state.bot.sheets.ready else []
    except Exception:  # noqa: BLE001
        games = []
    try:
        ev = state.bot.alerts.test(payload.get("reward_id") or "", games[0] if games else "Beispielspiel")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True, "event": ev}


@app.get("/api/overlay/votes")
async def overlay_votes_data():
    d = state.bot.alerts.overlay()
    q = _overlay_quiet()
    if q != "off":
        d = {**d, "settings": {**d["settings"], "sound": False, **({"enabled": False} if q == "pause" else {})},
             "quiet": q}
    return d


@app.get("/api/overlay/community")
async def overlay_community_data():
    d = state.community.plat_alerts.overlay()
    q = _overlay_quiet()
    if q != "off":
        d = {**d, "settings": {**d["settings"], "sound": False, **({"enabled": False} if q == "pause" else {})},
             "quiet": q}
    return d


# --- Death Counter --------------------------------------------------------------
def _err(text: str, code: int = 400) -> JSONResponse:
    return JSONResponse({"error": text}, status_code=code)


def _deaths_state() -> dict:
    d = state.deaths.snapshot()
    d["hotkeys"] = {"supported": hotkeys_mod.SUPPORTED, "status": state.hotkeys.status}
    return d


@app.get("/api/deaths")
async def deaths_state(live: bool = False):
    if live:   # Dashboard zeigt die Live-Übereinstimmung: Erkennung kurz mitlaufen lassen
        state.deaths.detector.watch()
    return _deaths_state()


@app.post("/api/deaths/add")
async def deaths_add(payload: dict | None = None):
    payload = payload or {}
    try:
        delta = int(payload.get("delta", 1))
    except (TypeError, ValueError):
        return _err("delta muss 1 oder -1 sein.")
    # "remote": lokale Adresse, z. B. per Tastenkürzel des Betriebssystems (zählt zusammengefasst)
    source = "remote" if payload.get("source") == "remote" else "dashboard"
    if source == "remote" and not state.deaths.conf.get("enabled"):
        return _err("Der Death Counter ist ausgeschaltet.", 409)
    result = state.deaths.add(delta, source)
    if source == "remote":
        state.deaths.notify(result, delta)
    return {"ok": True, **result}


@app.post("/api/deaths/set")
async def deaths_set(payload: dict):
    try:
        count = int(payload.get("count"))
    except (TypeError, ValueError):
        return _err("Bitte eine Zahl eingeben.")
    name = payload.get("game")
    state.deaths.set_count(state.deaths.game if name is None else str(name), count)
    return {"ok": True}


@app.post("/api/deaths/game")
async def deaths_game(payload: dict):
    name = payload.get("game")
    follow = payload.get("follow")
    state.deaths.select_game(None if name is None else str(name),
                             None if follow is None else bool(follow))
    state.deaths.detector.wake()
    return {"ok": True, "game": state.deaths.game}


@app.post("/api/deaths/games/delete")
async def deaths_game_delete(payload: dict):
    try:
        state.deaths.delete_game(str(payload.get("game", "")))
    except ValueError as e:
        return _err(str(e), 404)
    return {"ok": True}


@app.post("/api/deaths/session/new")
async def deaths_new_session():
    state.deaths.new_session()
    return {"ok": True}


@app.post("/api/deaths/test-overlay")
async def deaths_test_overlay():
    state.deaths.test_overlay()
    return {"ok": True}


@app.get("/api/overlay/deaths")
async def overlay_deaths_data():
    return state.deaths.overlay()


def _num(v, lo: int, hi: int) -> int:
    n = int(float(v))
    if not lo <= n <= hi:
        raise ValueError(f"Bitte eine Zahl von {lo} bis {hi}.")
    return n


@app.post("/api/deaths/settings")
async def deaths_settings(payload: dict):
    if "obs" in payload and network.is_remote():      # Adresse und Passwort von OBS
        return _err(network.PC_ONLY_TEXT, 403)
    c = state.deaths.conf
    restart_hotkeys = False
    try:
        if "enabled" in payload:
            c["enabled"] = bool(payload["enabled"])
            restart_hotkeys = True
        if "chat_permission" in payload:
            if payload["chat_permission"] not in DEATH_PERMISSIONS:
                raise ValueError("Unbekannte Einstellung für den Chat-Befehl.")
            c["chat_permission"] = payload["chat_permission"]
        if "merge_seconds" in payload:
            c["merge_seconds"] = _num(payload["merge_seconds"], 0, 60)
        if "announce_other" in payload:
            c["announce_other"] = bool(payload["announce_other"])
        if isinstance(payload.get("hotkeys"), dict):
            hk = {}
            for name in ("add", "sub"):
                if name in payload["hotkeys"]:
                    hk[name] = hotkeys_mod.normalize(str(payload["hotkeys"][name] or ""))
            merged = {**c["hotkeys"], **hk}
            if merged.get("add") and merged.get("add") == merged.get("sub"):
                raise ValueError("+1 und −1 brauchen verschiedene Kürzel.")
            c["hotkeys"].update(hk)
            restart_hotkeys = True
        if isinstance(payload.get("overlay"), dict):
            o, p = c["overlay"], payload["overlay"]
            if "layout" in p:
                if p["layout"] not in ("card", "minimal"):
                    raise ValueError("Unbekannte Darstellung.")
                o["layout"] = p["layout"]
            if "label" in p:
                o["label"] = str(p["label"] or "").strip()[:24] or "Tode"
            for key in ("show_game", "show_session", "animate"):
                if key in p:
                    o[key] = bool(p[key])
            if "scale" in p:
                o["scale"] = _num(p["scale"], 50, 300)
        if isinstance(payload.get("auto"), dict):
            a, p = c["auto"], payload["auto"]
            if "enabled" in p:
                a["enabled"] = bool(p["enabled"])
            if "source" in p:
                a["source"] = str(p["source"] or "").strip()[:200]
            for key, lo, hi in (("threshold", 50, 98), ("cooldown", 3, 300), ("frames", 1, 10), ("fps", 1, 10)):
                if key in p:
                    a[key] = _num(p[key], lo, hi)
        if isinstance(payload.get("obs"), dict):
            o, p = c["obs"], payload["obs"]
            if "host" in p:
                host = str(p["host"] or "").strip() or "localhost"
                if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]{1,253}", host):
                    raise ValueError("Ungültige Adresse.")
                o["host"] = host
            if "port" in p:
                o["port"] = _num(p["port"], 1, 65535)
            if "password" in p:
                o["password"] = str(p["password"] or "")[:200]
    except (TypeError, ValueError) as e:
        return _err(str(e) if str(e) else "Ungültiger Wert.")
    state.deaths.save_conf()
    status = state.apply_hotkeys() if restart_hotkeys else state.hotkeys.status
    state.deaths.detector.wake()
    return {"ok": True, "hotkeys": status}


@app.post("/api/deaths/obs/test")
async def deaths_obs_test():
    obs = state.deaths.detector.obs
    try:
        sources = await obs.sources()
    except OBSError as e:
        return _err(str(e), 502)
    return {"ok": True, "version": obs.version, "sources": sources}


@app.post("/api/deaths/obs/snapshot")
async def deaths_obs_snapshot(payload: dict | None = None):
    from .. import vision
    source = str((payload or {}).get("source") or state.deaths.conf["auto"].get("source") or "").strip()
    if not source:
        return _err("Bitte zuerst die OBS-Quelle mit dem Spielbild wählen.")
    try:
        data = await state.deaths.detector.obs.screenshot(source, SNAPSHOT_WIDTH)
        img = vision.decode(data)
    except OBSError as e:
        return _err(str(e), 502)
    except Exception as e:  # noqa: BLE001
        return _err(f"Das Bild von OBS ließ sich nicht lesen: {e}", 502)
    snap_id = secrets.token_hex(6)
    state.death_snap = (snap_id, img)
    return {"ok": True, "id": snap_id, "image": data, "width": img.width, "height": img.height}


@app.post("/api/deaths/templates")
async def deaths_template_add(payload: dict):
    from .. import vision
    snap = state.death_snap
    if not snap or snap[0] != payload.get("snap_id"):
        return _err("Das Standbild ist nicht mehr da. Bitte neu aufnehmen.", 409)
    try:
        template = vision.make_template(snap[1], payload.get("region") or {})
        entry = state.deaths.add_template(template)
    except ValueError as e:
        return _err(str(e))
    return {"ok": True, "id": entry["id"]}


@app.delete("/api/deaths/templates/{tid}")
async def deaths_template_delete(tid: str):
    try:
        state.deaths.delete_template(tid)
    except ValueError as e:
        return _err(str(e), 404)
    return {"ok": True}


# --- Live-Chat ----------------------------------------------------------------
@app.get("/api/chat")
async def chat_messages(after: int = 0):
    return state.chat.since(after)


@app.get("/api/overlay/chat")
async def overlay_chat_data(after: int = 0):
    return {**state.chat.since(after, limit=50, include_hidden=False), "settings": state.chat.settings["overlay"]}


@app.get("/api/chat/settings")
async def chat_settings_get():
    return {"settings": state.chat.public_settings(), "status": state.chat.status,
            "emotes": len(state.chat.seventv.emotes), "badges": len(state.chat.badges),
            "seventv_error": state.chat.seventv.error}


def _clean_text(v, limit: int = 120) -> str:
    return str(v or "").strip()[:limit]


@app.post("/api/chat/settings")
async def chat_settings_set(payload: dict):
    s = state.chat.settings
    tw, yt, tt, ov = (payload.get(k) for k in ("twitch", "youtube", "tiktok", "overlay"))
    if isinstance(yt, dict) and yt.get("api_key") and network.is_remote():
        return _err(network.PC_ONLY_TEXT, 403)
    if isinstance(tw, dict):
        if "enabled" in tw:
            s["twitch"]["enabled"] = bool(tw["enabled"])
        if "channel" in tw:
            ch = _clean_text(tw["channel"], 40).lstrip("#@").lower()
            if ch and not re.fullmatch(r"[a-z0-9_]{3,25}", ch):
                return JSONResponse({"error": "Ungültiger Twitch-Kanal."}, status_code=400)
            s["twitch"]["channel"] = ch
    if isinstance(yt, dict):
        if "enabled" in yt:
            s["youtube"]["enabled"] = bool(yt["enabled"])
        if "channel" in yt:
            s["youtube"]["channel"] = _clean_text(yt["channel"], 200)
        if yt.get("api_key"):
            key = _clean_text(yt["api_key"], 100)
            if not re.fullmatch(r"[A-Za-z0-9_-]{30,60}", key):
                return JSONResponse({"error": "Das sieht nicht nach einem YouTube-API-Schlüssel aus."}, status_code=400)
            s["youtube"]["api_key"] = key
        if "poll_seconds" in yt:
            try:
                s["youtube"]["poll_seconds"] = max(5, min(60, int(yt["poll_seconds"])))
            except (TypeError, ValueError):
                pass
    if isinstance(tt, dict):
        if "enabled" in tt:
            s["tiktok"]["enabled"] = bool(tt["enabled"])
        if "username" in tt:
            name = _clean_text(tt["username"], 40).lstrip("@")
            if name and not re.fullmatch(r"[A-Za-z0-9._]{2,24}", name):
                return JSONResponse({"error": "Ungültiger TikTok-Name."}, status_code=400)
            s["tiktok"]["username"] = name
    if isinstance(ov, dict):
        for key, lo, hi in (("max", 1, 30), ("fade", 0, 600), ("font", 10, 48), ("width", 200, 1200)):
            if key in ov:
                try:
                    s["overlay"][key] = max(lo, min(hi, int(ov[key])))
                except (TypeError, ValueError):
                    pass
        for key in ("logos", "bg"):
            if key in ov:
                s["overlay"][key] = bool(ov[key])
    fl = payload.get("filters")
    if isinstance(fl, dict):
        for key in ("tally", "bots", "commands", "links"):
            if key in fl:
                s["filters"][key] = bool(fl[key])
        for key in ("bot_names", "words"):
            if key in fl:
                s["filters"][key] = _clean_text(fl[key], 1000)
    cfg_mod.save_config(state.cfg)
    if any(isinstance(x, dict) for x in (tw, yt, tt)):
        state.chat.start()   # Quellen mit den neuen Einstellungen neu verbinden
    return {"ok": True}


@app.post("/api/chat/test")
async def chat_test():
    """Beispielnachrichten aller Plattformen (zum Einrichten des Overlays)."""
    emotes = list(state.chat.seventv.emotes)[:3]
    e = " ".join(emotes)
    samples = [("twitch", "Streamfan", f"Hallo aus dem Twitch-Chat {e}".strip()),
               ("youtube", "YT Zuschauer", "Grüße von YouTube!"),
               ("tiktok", "tiktok.fan", f"Ich schaue auf TikTok zu {emotes[0] if emotes else ''}".strip())]
    for platform, user, text in samples:
        state.chat.add(platform, user, text, msg_id=f"test-{platform}-{time.time()}")
    return {"ok": True}


# --- Bot-Steuerung -------------------------------------------------------
@app.post("/api/bot/start")
async def bot_start():
    blocker = state.bot.start_blocker()
    if blocker:
        return JSONResponse({"error": blocker}, status_code=400)
    try:
        await state.bot.start()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True, "running": state.bot.running}


@app.post("/api/bot/stop")
async def bot_stop():
    await state.bot.stop()
    return {"ok": True, "running": state.bot.running}


@app.post("/api/stats/reset")
async def stats_reset():
    state.bot.reset_session_stats()
    return {"ok": True}


@app.post("/api/vote/manual")
async def vote_manual(payload: dict):
    game = (payload.get("game") or "").strip()
    try:
        count = int(payload.get("count", 1))
    except (TypeError, ValueError):
        count = 0
    if not game:
        return JSONResponse({"error": "Spielname erforderlich."}, status_code=400)
    if not 1 <= count <= 100000:
        return JSONResponse({"error": "Anzahl der Votes muss eine ganze Zahl ab 1 sein."}, status_code=400)
    if not state.bot.running:
        return JSONResponse({"error": "Bot läuft nicht - bitte zuerst starten."}, status_code=400)
    state.bot.enqueue_manual(game, count)
    return {"ok": True}


# --- WebSocket: Live-Log + Status ---------------------------------------
STATUS_IDLE = 2.0        # Sekunden zwischen zwei Status-Meldungen im Leerlauf
STATUS_AFTER_LOG = 0.25  # so kurz nach einer Log-Zeile folgt ein frischer Status


# --- Datensicherung ------------------------------------------------------------
@app.get("/api/databackup")
async def databackup_state():
    snap = state.databackup.snapshot()
    snap["restored"] = state.databackup.restored
    return snap


@app.post("/api/databackup/settings")
async def databackup_settings(payload: dict):
    try:
        state.databackup.update_settings(payload)
    except (OSError, ValueError) as e:
        cfg_mod.save_config(state.cfg)
        msg = str(e) if isinstance(e, ValueError) else f"Ordner nicht nutzbar: {e.strerror or e}"
        return JSONResponse({"error": msg}, status_code=400)
    cfg_mod.save_config(state.cfg)
    return state.databackup.snapshot()


@app.post("/api/databackup/run")
async def databackup_run():
    try:
        await state.databackup.run("manuell")
    except (OSError, ValueError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return state.databackup.snapshot()


@app.get("/api/databackup/download")
async def databackup_download(secrets: int = 0):
    """Sicherung direkt herunterladen (ohne Ordner, z. B. für einen USB-Stick)."""
    import io
    buf = io.BytesIO()
    await asyncio.to_thread(databackup.write_zip, buf, state.cfg, bool(secrets), None, "download")
    name = f"{databackup.PREFIX}{databackup._stamp()}.zip"
    log.info("Datensicherung heruntergeladen (%s Zugangsdaten).", "mit" if secrets else "ohne")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


async def _restore_and_restart(blob: bytes) -> JSONResponse | dict:
    try:
        manifest = databackup.stage(blob)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    how = lifecycle.restart()
    log.info("Sicherung vom %s wird beim Neustart eingespielt. Tally startet neu …",
             databackup._when(manifest.get("created")))
    await state.bot.stop()
    state.bot.history.end()
    asyncio.get_running_loop().call_later(1.0, lifecycle.exit_now, how)
    return {"ok": True, "how": how, "created": manifest.get("created"), "secrets": bool(manifest.get("secrets"))}


@app.post("/api/databackup/restore")
async def databackup_restore(payload: dict):
    """Eine Sicherung aus dem Sicherungsordner wiederherstellen."""
    folder = state.databackup.conf["folder"]
    name = os.path.basename(str(payload.get("name") or ""))
    path = os.path.join(folder, name) if folder and name.startswith(databackup.PREFIX) else ""
    if not path or not os.path.isfile(path):
        return JSONResponse({"error": "Diese Sicherung gibt es nicht (mehr)."}, status_code=404)
    with open(path, "rb") as f:
        blob = f.read()
    return await _restore_and_restart(blob)


@app.post("/api/databackup/upload")
async def databackup_upload(request: Request):
    """Eine hochgeladene Sicherung (ZIP als Request-Body) wiederherstellen."""
    blob = await request.body()
    if not blob:
        return JSONResponse({"error": "Keine Datei erhalten."}, status_code=400)
    if len(blob) > databackup.MAX_UPLOAD:
        return JSONResponse({"error": "Die Datei ist zu groß für eine Tally-Sicherung."}, status_code=400)
    return await _restore_and_restart(blob)


# --- Beta: eigene Spieleliste -------------------------------------------------
GAMELIST_IMPORTS_KEEP = 4


def _gl_source(kind: str, label: str, rows: list[list], sheets: list[str], sheet: str = "", **extra) -> dict:
    """Eingelesene Quelle merken und das Ergebnis der Erkennung zurückgeben."""
    if not rows:
        raise ValueError("In der Quelle steht nichts, das Tally lesen kann.")
    token = secrets.token_hex(8)
    imports = state.gamelist_imports
    while len(imports) >= GAMELIST_IMPORTS_KEEP:
        imports.pop(next(iter(imports)))
    imports[token] = {"kind": kind, "label": label, "rows": rows, "sheets": sheets, "sheet": sheet, **extra}
    layout = gamelist.guess_layout(rows)
    return {"token": token, "kind": kind, "label": label, "sheets": sheets, "sheet": sheet,
            "rows": rows[:60], "total_rows": len(rows), "width": max(len(r) for r in rows),
            "header_row": layout["header_row"], "mapping": layout["mapping"],
            "fields": [[k, v] for k, v in gamelist.FIELDS.items()]}


def _gl_err(e: Exception, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": str(e)}, status_code=status)


@app.get("/api/gamelist")
async def gamelist_get():
    out = state.gamelist.overview()
    out["sheet_configured"] = bool((state.cfg.get("sheets") or {}).get("spreadsheet_id"))
    out["fields"] = [[k, v] for k, v in gamelist.FIELDS.items()]
    out["vote_mode"] = state.bot.sheets.mode
    out["has_output"] = bool(state.gamesync.output)
    out["played_count"] = len(state.gamelist.played)
    return out


@app.post("/api/gamelist/source/google")
async def gamelist_source_google(payload: dict):
    url = (payload.get("url") or "").strip()
    try:
        rows, sheets, label = await asyncio.to_thread(gamelist.read_google, state.cfg, url, payload.get("sheet"))
        sheet = payload.get("sheet") if payload.get("sheet") in sheets else (sheets[0] if sheets else "")
        return _gl_source("google", label, rows, sheets, sheet, url=url)
    except ValueError as e:
        return _gl_err(e)
    except Exception as e:  # noqa: BLE001
        log.warning("Google Sheet für die Spieleliste nicht lesbar: %s", e)
        return _gl_err(ValueError(f"Das Google Sheet konnte nicht gelesen werden: {e}"))


@app.post("/api/gamelist/source/text")
async def gamelist_source_text(payload: dict):
    try:
        return _gl_source("text", "Eingefügter Text", gamelist.parse_text(payload.get("text") or ""), [])
    except ValueError as e:
        return _gl_err(e)


@app.post("/api/gamelist/source/file")
async def gamelist_source_file(request: Request):
    """Datei als Request-Body; ``?name=`` Dateiname, ``?sheet=`` Blatt (Excel).
    Mit ``?token=`` statt Body: anderes Blatt der schon geladenen Datei."""
    q = request.query_params
    try:
        old = state.gamelist_imports.get(q.get("token") or "")
        if old and old.get("kind") == "file":
            name, blob = old["name"], old["blob"]
        else:
            name, blob = q.get("name") or "", await request.body()
        if not blob:
            raise ValueError("Keine Datei erhalten.")
        rows, sheets = await asyncio.to_thread(gamelist.parse_file, name, blob, q.get("sheet"))
        sheet = q.get("sheet") if q.get("sheet") in sheets else (sheets[0] if sheets else "")
        label = name + (f" › {sheet}" if sheet and len(sheets) > 1 else "")
        return _gl_source("file", label, rows, sheets, sheet, name=name, blob=blob)
    except ValueError as e:
        return _gl_err(e)


def _gl_normalize(payload: dict) -> tuple[dict, dict]:
    src = state.gamelist_imports.get(payload.get("token") or "")
    if not src:
        raise LookupError("Die eingelesene Liste ist nicht mehr da. Bitte noch einmal einlesen.")
    rows = src["rows"]
    hr = payload.get("header_row")
    hr = None if hr in (None, "", -1) else int(hr)
    if hr is not None and not 0 <= hr < len(rows):
        raise ValueError("Ungültige Kopfzeile.")
    mapping = list(payload.get("mapping") or [])
    width = max(len(r) for r in rows)
    mapping = (mapping + ["skip"] * width)[:width]
    return src, gamelist.normalize(rows, hr, mapping) | {"header_row": hr, "mapping": mapping}


@app.post("/api/gamelist/preview")
async def gamelist_preview(payload: dict):
    try:
        _src, res = _gl_normalize(payload)
    except LookupError as e:
        return _gl_err(e, 410)
    except ValueError as e:
        return _gl_err(e)
    return {"stats": res["stats"], "issues": res["issues"][:80], "issue_count": len(res["issues"]),
            "sample": gamelist.ranked(res["games"])[:25]}


@app.post("/api/gamelist/import")
async def gamelist_import(payload: dict):
    try:
        src, res = _gl_normalize(payload)
    except LookupError as e:
        return _gl_err(e, 410)
    except ValueError as e:
        return _gl_err(e)
    if not res["games"]:
        return _gl_err(ValueError("Die Liste enthält kein Spiel. Prüfe die Zuordnung der Spalten."))
    source = {"kind": src["kind"], "label": src["label"], "header_row": res["header_row"], "mapping": res["mapping"]}
    if src["kind"] == "google":
        source["url"] = src.get("url") or ""
        source["sheet"] = src.get("sheet") or ""
    snap = await asyncio.to_thread(state.gamelist.replace, res["games"], source)
    state.gamelist_imports.pop(payload.get("token"), None)
    return {"ok": True, "games": len(res["games"]), "snapshot": snap}


@app.post("/api/gamelist/games")
async def gamelist_add(payload: dict):
    try:
        fields = {k: v for k, v in payload.items() if k not in ("name", "votes")}
        g = state.gamelist.add_game(payload.get("name") or "", payload.get("votes") or 0, **fields)
    except ValueError as e:
        return _gl_err(e)
    return {"ok": True, "game": g}


@app.patch("/api/gamelist/games/{game_id}")
async def gamelist_update(game_id: str, payload: dict):
    try:
        g = state.gamelist.update_game(game_id, payload)
    except KeyError:
        return _gl_err(ValueError("Dieses Spiel gibt es nicht mehr."), 404)
    except ValueError as e:
        return _gl_err(e)
    return {"ok": True, "game": g}


@app.delete("/api/gamelist/games/{game_id}")
async def gamelist_delete(game_id: str):
    try:
        g = state.gamelist.remove_game(game_id)
    except KeyError:
        return _gl_err(ValueError("Dieses Spiel gibt es nicht mehr."), 404)
    return {"ok": True, "name": g["name"]}


# --- Beta, Stufe 3: Votes in Tallys eigener Liste zählen ---------------------------
async def _vote_sheet_standings() -> list[dict] | None:
    """Stand im Google Sheet des Vote-Bots (``None`` ohne eingerichtetes Sheet)."""
    if not (state.cfg.get("sheets") or {}).get("spreadsheet_id"):
        return None
    gs = state.bot.sheets.sheets
    if not gs.ready:
        await gs.connect(state.cfg)
    return await gs.get_standings(fresh=True)


def _vote_diff(standings: list[dict]) -> dict:
    """Unterschiede zwischen Vote-Sheet und Tallys Liste (nach Namen)."""
    sheet = {gamelist._key(r["name"]): r for r in standings}
    tally = {gamelist._key(g["name"]): g for g in state.gamelist.games}
    differ = [{"name": t["name"], "sheet_name": sheet[k]["name"], "sheet": sheet[k]["votes"],
               "tally": int(t.get("votes") or 0)}
              for k, t in tally.items() if k in sheet and sheet[k]["votes"] != int(t.get("votes") or 0)]
    return {"differ": differ,
            "only_sheet": [r["name"] for k, r in sheet.items() if k not in tally],
            "only_tally": [t["name"] for k, t in tally.items() if k not in sheet]}


@app.post("/api/gamelist/mode")
async def gamelist_mode(payload: dict):
    """Umschalten, wo Votes gezählt werden. ``dry``: nur berichten, was passiert."""
    mode = payload.get("mode")
    dry = bool(payload.get("dry"))
    vs = state.bot.sheets
    if mode not in ("sheet", "tally"):
        return _gl_err(ValueError("Unbekannter Modus."))
    if dry:
        return await _gamelist_mode(mode, True)
    # Während des Umschaltens wartet jeder neue Vote, bis der Modus feststeht.
    async with vs.switch_lock:
        return await _gamelist_mode(mode, False)


async def _gamelist_mode(mode: str, dry: bool):
    vs = state.bot.sheets
    if mode == vs.mode:
        return {"ok": True, "mode": mode, "unchanged": True}
    if mode == "tally" and not state.gamelist.games:
        return _gl_err(ValueError("Tallys Liste ist noch leer. Übernimm zuerst deine Liste."))
    out = state.gamesync.output
    output_is_vote_sheet = bool(out) and state.gamesync.is_vote_sheet(out)
    try:
        standings = await _vote_sheet_standings()
    except Exception as e:  # noqa: BLE001
        # Ohne den aktuellen Stand des Vote-Sheets würde Tally mit alten Zahlen weiterzählen
        # und sie später ins Sheet schreiben. Lieber warten, bis Google wieder erreichbar ist.
        log.warning("Vote-Sheet zum Umschalten nicht lesbar: %s", e)
        return _gl_err(ValueError("Dein Vote-Sheet ist gerade nicht erreichbar. Ohne seinen aktuellen Stand "
                                  f"schaltet Tally nicht um, damit keine Votes verloren gehen. ({e})"))
    diff = _vote_diff(standings) if standings is not None else None
    report = {"mode": mode, "diff": diff, "has_output": bool(out), "output_is_vote_sheet": output_is_vote_sheet,
              "sheet_configured": standings is not None}
    if dry:
        return {"ok": True, "dry": True, **report}

    state.gamelist.snapshot("vor-umschalten")
    if standings is not None:
        try:
            await vs.sheets.backup_now()
        except Exception as e:  # noqa: BLE001
            log.warning("Vote-Sheet vor dem Umschalten nicht gesichert: %s", e)
    if mode == "tally":
        # Neuester Stand aus dem Vote-Sheet: Votes übernehmen, fehlende Spiele aufnehmen.
        if diff:
            by_name = {gamelist._key(g["name"]): g for g in state.gamelist.games}
            for d in diff["differ"]:
                g = by_name[gamelist._key(d["name"])]
                state.gamelist.update_game(g["id"], {"votes": d["sheet"]})
            for name in diff["only_sheet"]:
                votes = next(r["votes"] for r in standings if r["name"] == name)
                state.gamelist.add_game(name, votes)
        with state.gamelist._lock:
            state.gamelist.data["vote_mode"] = "tally"
            state.gamelist._save()
        log.info("Vote-Liste (Beta): Votes zählt jetzt Tally selbst (%d Spiele).", len(state.gamelist.games))
        if out:
            try:
                await state.gamesync.run()
            except Exception as e:  # noqa: BLE001
                report["sync_error"] = str(e)
    else:
        if output_is_vote_sheet:
            await state.gamesync.run()          # Tallys Votes ins Sheet, solange noch Tally zählt
        elif diff:
            # Vote-Sheet ist nicht das Ziel: Tallys Votes von Hand hinüberbringen
            gs = vs.sheets
            if diff["only_tally"]:
                await gs.add_games([{"name": n} for n in diff["only_tally"]])
            for d in diff["differ"]:
                await gs.register_vote(d["sheet_name"], d["tally"] - d["sheet"])
            for name in diff["only_tally"]:
                v = int(next(g["votes"] for g in state.gamelist.games if g["name"] == name) or 0)
                if v:
                    await gs.register_vote(name, v)
        with state.gamelist._lock:
            state.gamelist.data["vote_mode"] = "sheet"
            state.gamelist._save()
        try:
            await vs.sheets.update_games_cache()
        except Exception:  # noqa: BLE001
            pass
        log.info("Vote-Liste (Beta): Votes zählt wieder das Google Sheet.")
    return {"ok": True, **report}


# --- Beta, Stufe 2: Ausgabe ins Sheet ---------------------------------------------
@app.get("/api/gamelist/output")
async def gamelist_output():
    out = state.gamesync.status()
    out["service_email"] = sheets_mod.service_account_email(state.cfg) or ""
    out["sheet_configured"] = bool((state.cfg.get("sheets") or {}).get("spreadsheet_id"))
    return out


@app.post("/api/gamelist/output/layout")
async def gamelist_output_layout(payload: dict):
    """Bestehendes Blatt als Ziel festlegen (mit der Zuordnung aus der Vorschau).
    Schreibt noch nichts."""
    src = state.gamelist_imports.get(payload.get("token") or "")
    if not src or src.get("kind") != "google":
        return _gl_err(ValueError("Das Blatt ist nicht mehr eingelesen. Bitte noch einmal einlesen."), 410)
    try:
        _src, res = _gl_normalize(payload)
    except ValueError as e:
        return _gl_err(e)
    if res["header_row"] is None:
        return _gl_err(ValueError("Für die Ausgabe braucht das Blatt eine Kopfzeile."))
    url = src.get("url") or (state.cfg.get("sheets") or {}).get("spreadsheet_id", "")
    sheet = src.get("sheet") or (src["sheets"][0] if src["sheets"] else "")
    out = {"url": url, "spreadsheet_id": sheets_mod.extract_spreadsheet_id(url), "sheet": sheet,
           "sheet_index": src["sheets"].index(sheet) if sheet in src["sheets"] else 0,
           "title": src["label"], "mode": "layout", "header_row": res["header_row"], "mapping": res["mapping"],
           "auto": False, "auto_minutes": 15}
    state.gamesync.set_output(out)
    log.info("Vote-Liste (Beta): Ziel-Sheet festgelegt: %s", src["label"])
    return {"ok": True, **state.gamesync.status()}


@app.post("/api/gamelist/output/template")
async def gamelist_output_template(payload: dict):
    url = (payload.get("url") or "").strip()
    if not url:
        return _gl_err(ValueError("Füge den Link zu deinem leeren Google Sheet ein."))
    try:
        out = await asyncio.to_thread(gamesync.setup_template, state.cfg, url)
    except ValueError as e:
        return _gl_err(e)
    except Exception as e:  # noqa: BLE001
        return _gl_err(ValueError(f"Die Vorlage konnte nicht eingerichtet werden: {e}"))
    out.update({"sheet_index": 0, "title": f"{out['title']} › {out['sheet']}", "auto": False, "auto_minutes": 15})
    state.gamesync.set_output(out)
    log.info("Vote-Liste (Beta): Vorlage eingerichtet in „%s“.", out["title"])
    try:
        res = await state.gamesync.run()
    except Exception as e:  # noqa: BLE001
        return {"ok": True, "sync_error": str(e), **state.gamesync.status()}
    return {"ok": True, "result": res, **state.gamesync.status()}


@app.post("/api/gamelist/output/sync")
async def gamelist_output_sync(payload: dict):
    try:
        res = await state.gamesync.run(dry=bool(payload.get("dry")))
    except ValueError as e:
        return _gl_err(e)
    except Exception as e:  # noqa: BLE001
        return _gl_err(ValueError(f"Abgleich fehlgeschlagen: {e}"))
    return {"ok": True, "result": res, **state.gamesync.status()}


@app.post("/api/gamelist/output/settings")
async def gamelist_output_settings(payload: dict):
    out = state.gamesync.output
    if not out:
        return _gl_err(ValueError("Es ist noch kein Ziel-Sheet eingerichtet."))
    if "auto" in payload:
        out["auto"] = bool(payload["auto"])
    if "auto_minutes" in payload:
        m = int(payload.get("auto_minutes") or 15)
        if m not in gamesync.AUTO_MINUTES:
            return _gl_err(ValueError("Ungültiger Abstand."))
        out["auto_minutes"] = m
    state.gamesync.set_output(out)
    return {"ok": True, **state.gamesync.status()}


@app.delete("/api/gamelist")
async def gamelist_clear():
    """Liste löschen. Das Sheet bleibt unverändert, das Ziel wird nur getrennt."""
    if state.gamesync.running:
        return _gl_err(ValueError("Gerade läuft ein Abgleich mit dem Sheet. Versuch es gleich noch einmal."), 409)
    try:
        snap = state.gamelist.clear()
    except ValueError as e:
        return _gl_err(e, 409)
    return {"ok": True, "backup": snap}


@app.delete("/api/gamelist/output")
async def gamelist_output_delete():
    state.gamesync.set_output(None)
    log.info("Vote-Liste (Beta): Ziel-Sheet getrennt.")
    return {"ok": True, **state.gamesync.status()}


# --- Zugriff aus dem lokalen Netzwerk (nur am PC, siehe network.pc_only) -------
@app.get("/api/network")
async def network_status():
    return net.status()


@app.post("/api/network")
async def network_enable(payload: dict):
    try:
        await net.set_enabled(bool(payload.get("enabled")))
    except network.NetworkError as e:
        return _err(str(e))
    return net.status()


@app.post("/api/network/pair")
async def network_pair():
    """Neuen Kopplungscode erzeugen (ein alter verfällt)."""
    try:
        net.new_code()
    except network.NetworkError as e:
        return _err(str(e))
    return net.status()


@app.delete("/api/network/pair")
async def network_pair_cancel():
    net.cancel_code()
    return net.status()


@app.delete("/api/network/devices/{dev_id}")
async def network_device_remove(dev_id: str):
    if not net.remove(dev_id):
        return _err("Dieses Gerät gibt es nicht mehr.", 404)
    return net.status()


@app.get("/api/log/settings")
async def log_settings():
    return {"verbose": logging_setup.is_verbose()}


@app.post("/api/log/settings")
async def log_settings_save(payload: dict):
    on = bool(payload.get("verbose"))
    state.cfg["verbose_log"] = on
    cfg_mod.save_config(state.cfg)
    logging_setup.set_verbose(on)
    log.info("Ausführliches Log %s.", "eingeschaltet" if on else "ausgeschaltet")
    return {"verbose": on}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    queue = logging_setup.subscribe()
    try:
        # Verlauf + initialer Status.
        await ws.send_json({"type": "history", "logs": logging_setup.recent()})
        await ws.send_json({"type": "status", "data": _full_status()})
        # Der Status geht spätestens alle STATUS_IDLE Sekunden raus. Kommt eine
        # Log-Zeile (z. B. ein Vote), wird der nächste Status auf kurz danach
        # vorgezogen, damit Zahlen und Charts nicht hinter dem Log herhinken.
        # Der Termin wird dabei nie nach hinten geschoben: auch bei Dauer-Log
        # kommt der Status regelmäßig durch.
        loop = asyncio.get_running_loop()
        next_status = loop.time() + STATUS_IDLE
        while True:
            try:
                entry = await asyncio.wait_for(
                    queue.get(), timeout=max(0.0, next_status - loop.time()))
                await ws.send_json({"type": "log", "data": entry})
                next_status = min(next_status, loop.time() + STATUS_AFTER_LOG)
            except asyncio.TimeoutError:
                await ws.send_json({"type": "status", "data": _full_status()})
                next_status = loop.time() + STATUS_IDLE
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        logging_setup.unsubscribe(queue)


def _full_status() -> dict:
    pub = cfg_mod.public_state(state.cfg)
    pub["bot"] = state.bot.status()
    pub["auth_problems"] = twitch.problems_for_ui() + ([{
        "key": "youtube", "message": youtube.problem,
        "action": "Unter Live-Chat → Quellen das YouTube-Konto neu verbinden."}] if youtube.problem else [])
    pub["start_blocker"] = state.bot.start_blocker()
    pub["overlay_quiet"] = _overlay_quiet()
    pub["vote_list_missing"] = state.bot.vote_list_missing()
    pub["psn_token"] = state.psn.token_status()
    pub["psn_logins_due"] = [r for r in _psn_logins() if r["due"] and not r["optional"]]
    pub["stream_auto"] = state.streamwatch.status()
    pub["update"] = state.updates.state()
    # Windows-Version ohne Konsolenfenster: "Tally beenden" im Dashboard zeigen.
    pub["background"] = os.environ.get("TALLY_BACKGROUND") == "1"
    # Unter systemd gestartet (Linux-Dienst)? Dann braucht der Neustart systemctl.
    pub["service"] = lifecycle.under_systemd()
    return pub


def _callback_html(ok: bool, message: str, title: str = "Twitch-Login", back: str = "/setup",
                   back_label: str = "Weiter zum Setup") -> HTMLResponse:
    color = "#39d353" if ok else "#f85149"
    icon = "✓" if ok else "✕"
    html = f"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  body {{ margin:0; font-family: system-ui, sans-serif; background:#0d1117; color:#e6edf3;
         display:flex; align-items:center; justify-content:center; height:100vh; }}
  .card {{ text-align:center; padding:2.5rem 3rem; background:#161b22; border:1px solid #30363d;
          border-radius:14px; max-width:420px; }}
  .icon {{ font-size:3rem; color:{color}; }}
  p {{ color:#8b949e; line-height:1.5; }}
  button {{ margin-top:1rem; background:#9147ff; color:#fff; border:0; padding:.6rem 1.2rem;
           border-radius:8px; font-size:1rem; cursor:pointer; }}
</style></head><body>
  <div class="card">
    <div class="icon">{icon}</div>
    <h2>{'Erfolgreich verknüpft' if ok else 'Login fehlgeschlagen'}</h2>
    <p>{html_mod.escape(message)}</p>
    <button onclick="closeOrBack()">{back_label}</button>
  </div>
  <script>
    try {{ if (window.opener) {{ window.opener.postMessage({{votebotOAuth:true, ok:{str(ok).lower()}}}, '*'); }} }} catch (e) {{}}
    function closeOrBack() {{ try {{ window.close(); }} catch(e) {{}} window.location = '{back}'; }}
    setTimeout(() => {{ try {{ if (window.opener) window.close(); }} catch(e) {{}} }}, 1500);
  </script>
</body></html>"""
    return HTMLResponse(html)
