"""Chat-Befehle für Zuschauer.

- ``!top`` / ``!top 5``   Die aktuelle Rangliste (Standard Top 3, höchstens 5)
- ``!rang <Spiel>``      Platz und Votes eines Spiels (auch ``!rank``, ``!platz``)
- ``!votes``             Die eigenen Votes in dieser Session (auch ``!meinevotes``)
- ``!info <Spiel>``      Plattform, Besonderheiten usw. aus dem Sheet + Platz
- ``!th``                Eigener Platz in der Trophy-Hour-Warteschlange (auch ``!trophyhour``)
- ``!trophies``          Trophäen-Stand im aktuellen Spiel (Trophy-Tracker, auch ``!trophäen``)
- ``!death``             Tod zählen (Mods/VIPs/Streamer, auch ``!tod``); ``!death -1`` zieht einen ab
- ``!deaths``            Tode im aktuellen Spiel (Death Counter, auch ``!tode``)
- ``!befehle``           Alle Befehle (auch ``!tally``, ``!hilfe``); ``!befehle <Befehl>`` erklärt einen
- ``!psn``, ``!stats``, ``!plat`` …  PSN-Trophäen der Zuschauer (siehe ``community.py``)

Die Nachrichten kommen per EventSub (``channel.chat.message``) an. Antworten
gehen als Antwort auf die Nachricht des Zuschauers in den Chat. Eine kurze
Abklingzeit je Zuschauer und Befehl verhindert Spam.
"""
from __future__ import annotations

import re
import time

from . import matching
from .logging_setup import get_logger

log = get_logger("votebot.commands")

# Sekunden, die derselbe Zuschauer denselben Befehl nicht erneut auslösen kann.
USER_COOLDOWN = 15.0
# Sekunden zwischen zwei gleichen Antworten im Kanal (z. B. mehrfach !top).
CHANNEL_COOLDOWN = 4.0
TOP_DEFAULT, TOP_MAX = 3, 5
MEDALS = ["🥇", "🥈", "🥉"]
PERSONAL = {"cmd_votes", "cmd_trophy"}
# Unsichtbare Zeichen, die Chat-Programme (7TV, Chatterino, …) an eine wiederholte
# Nachricht hängen, damit Twitch sie nicht als Duplikat verwirft. Sonst würde aus
# dem zweiten „!death“ ein „!death <unsichtbar>“ mit unbekanntem Argument.
_INVISIBLE = re.compile("[\u00ad\u034f\u180e\u200b-\u200f\u2060-\u2064\u2800\ufeff\U000e0000-\U000e007f]")


def fmt(n) -> str:
    """Zahl mit Tausenderpunkt (17.090)."""
    return f"{int(n):,}".replace(",", ".")


class ChatCommands:
    def __init__(self, bot) -> None:
        self.bot = bot
        self._last_user: dict[tuple[str, str], float] = {}
        self._last_channel: dict[str, float] = {}
        self.handlers = {
            "!top": self.cmd_top,
            "!rang": self.cmd_rank, "!rank": self.cmd_rank, "!platz": self.cmd_rank,
            "!votes": self.cmd_votes, "!meinevotes": self.cmd_votes,
            "!info": self.cmd_info,
            "!th": self.cmd_trophy, "!trophyhour": self.cmd_trophy,
            "!trophies": self.cmd_tracker, "!trophäen": self.cmd_tracker, "!trophaeen": self.cmd_tracker,
            "!death": self.cmd_death, "!tod": self.cmd_death, "!died": self.cmd_death,
            "!deaths": self.cmd_deaths, "!tode": self.cmd_deaths, "!deathcount": self.cmd_deaths,
            "!tally": self.cmd_help, "!befehle": self.cmd_help, "!hilfe": self.cmd_help,
        }

    @staticmethod
    def clean(text: str) -> str:
        """Unsichtbare Zeichen raus, Leerraum am Rand weg."""
        return _INVISIBLE.sub("", text or "").strip()

    def parse(self, text: str) -> tuple[str, str] | None:
        """``(befehl, argument)`` für einen bekannten Befehl, sonst ``None``."""
        text = _INVISIBLE.sub("", text or "").strip()
        if not text.startswith("!"):
            return None
        cmd, _, arg = text.partition(" ")
        cmd = cmd.lower()
        known = cmd in self.handlers or bool(self._community() and self._community().command(cmd))
        return (cmd, arg.strip()) if known else None

    def _community(self):
        return getattr(self.bot, "community", None)

    def _cooldown(self, user_id: str, cmd: str, arg: str) -> bool:
        """True, wenn der Befehl gerade gesperrt ist; merkt sich sonst die Zeit."""
        now = time.monotonic()
        handler = self.handlers[cmd].__name__
        ukey = (user_id, handler)
        ckey = handler + "|" + matching.normalize(arg)
        if now - self._last_user.get(ukey, -1e9) < USER_COOLDOWN:
            return True
        # Persönliche Antworten (eigene Votes, eigener Platz) nicht kanalweit sperren.
        if handler not in PERSONAL and now - self._last_channel.get(ckey, -1e9) < CHANNEL_COOLDOWN:
            return True
        self._last_user[ukey] = now
        self._last_channel[ckey] = now
        return False

    async def handle(self, event: dict) -> str | None:
        """Beantwortet eine Chat-Nachricht, falls sie ein Befehl ist. Gibt die
        Antwort zurück (oder ``None``); das Senden übernimmt der Bot."""
        parsed = self.parse((event.get("message") or {}).get("text", ""))
        if not parsed:
            return None
        cmd, arg = parsed
        if cmd not in self.handlers:          # PSN-Community (eigene Abklingzeit)
            log.info("Chat-Befehl %s%s von %s.", cmd, f" {arg}" if arg else "",
                     event.get("chatter_user_name"))
            return await self._community().handle(cmd, arg, event)
        user_id = str(event.get("chatter_user_id") or "")
        # Zählende Mods nicht ausbremsen: doppelte Meldungen fasst der Death Counter selbst zusammen.
        counting = self.handlers[cmd] == self.cmd_death and self._may_count(event)
        if not counting and self._cooldown(user_id, cmd, arg):
            return None
        log.info("Chat-Befehl %s%s von %s.", cmd, f" {arg}" if arg else "",
                 event.get("chatter_user_name"))
        return await self.handlers[cmd](arg, event)

    # --- Befehle -------------------------------------------------------------
    async def cmd_top(self, arg: str, event: dict) -> str:
        try:
            n = max(1, min(TOP_MAX, int(arg))) if arg else TOP_DEFAULT
        except ValueError:
            n = TOP_DEFAULT
        standings = [s for s in await self.bot.sheets.get_standings() if s["votes"] > 0][:n]
        if not standings:
            return "Noch keine Votes im Sheet."
        parts = [f"{MEDALS[i] if i < 3 else f'{i + 1}.'} {s['name']} ({fmt(s['votes'])})"
                 for i, s in enumerate(standings)]
        return f"🏆 Top {len(parts)}: " + " · ".join(parts)

    async def cmd_rank(self, arg: str, event: dict) -> str:
        if not arg:
            return "Welches Spiel? Zum Beispiel: !rang God of War"
        standings = await self.bot.sheets.get_standings()
        game = self.bot._fuzzy_match(arg)
        if not game:
            hint = matching.suggestions(arg, self.bot.sheets.games_list)
            maybe = " Meintest du " + " oder ".join(f"'{g}'" for g in hint) + "?" if hint else ""
            return f"'{arg[:60]}' habe ich nicht in der Liste gefunden.{maybe}"
        row = next((s for s in standings if s["name"] == game), None)
        if not row:
            return f"'{game}' steht gerade nicht in der Rangliste."
        msg = f"{game} steht auf Platz #{row['rank']} mit {fmt(row['votes'])} Votes."
        if row["rank"] > 1:
            ahead = standings[row["rank"] - 2]
            gap = ahead["votes"] - row["votes"]
            msg += f" Bis Platz #{ahead['rank']} fehlen {fmt(gap)} Votes."
        elif len(standings) > 1:
            msg += f" Vorsprung auf Platz #2: {fmt(row['votes'] - standings[1]['votes'])} Votes."
        return msg

    async def cmd_votes(self, arg: str, event: dict) -> str:
        voters = self.bot.stats.get("voters", {})
        name = event.get("chatter_user_name") or ""
        login = (event.get("chatter_user_login") or "").lower()
        mine = voters.get(name) or next(
            (v for k, v in voters.items() if k.lower() in (name.lower(), login)), None)
        if not mine or not mine.get("count"):
            return "Du hast in dieser Session noch nicht gevotet."
        games = sorted(mine["games"].items(), key=lambda kv: -kv[1])
        listed = ", ".join(f"{g} ({fmt(w)})" for g, w in games[:3])
        more = f" und {len(games) - 3} weitere" if len(games) > 3 else ""
        return (f"Du hast in dieser Session {mine['count']}× gevotet, "
                f"zusammen {fmt(mine['weight'])} Punkte: {listed}{more}.")

    async def cmd_info(self, arg: str, event: dict) -> str:
        if not arg:
            return "Zu welchem Spiel? Zum Beispiel: !info Bayonetta"
        sheets = self.bot.sheets
        game = self.bot._fuzzy_match(arg)
        if not game:
            played = matching.best_match(arg, getattr(sheets, "played_names", []) or [],
                                         self.bot.cfg.get("matching", {}).get("min_match_score", 80))
            if played:
                return f"🎮 {played[0]} wurde schon gespielt und steht nicht mehr zur Wahl."
            hint = matching.suggestions(arg, sheets.games_list)
            maybe = " Meintest du " + " oder ".join(f"'{g}'" for g in hint) + "?" if hint else ""
            return f"'{arg[:60]}' habe ich nicht in der Liste gefunden.{maybe}"
        details = getattr(sheets, "details", {}).get(game, {})
        parts = [f"ℹ️ {game}"] + [f"{k}: {v}" for k, v in details.items()]
        row = next((s for s in await sheets.get_standings() if s["name"] == game), None)
        if row:
            parts.append(f"Platz #{row['rank']} mit {fmt(row['votes'])} Votes")
        return " · ".join(parts)[:480]

    def _trophy_enabled(self) -> bool:
        return any(r.get("kind") == "trophy_hour" for r in self.bot.cfg.get("rewards", []))

    async def cmd_trophy(self, arg: str, event: dict) -> str | None:
        if not self._trophy_enabled() or not self.bot.sheets.ready:
            return None
        info = await self.bot.trophy.position_of(event.get("chatter_user_name") or "",
                                                 event.get("chatter_user_login") or "")
        if not info.get("available"):
            return None
        last = info.get("last_date")
        last_txt = f" Letzte Folge: {_de_date(last)}." if last else ""
        pos = info["positions"]
        if pos:
            places = " und ".join(str(p) for p in pos[:3])
            nxt = " Du bist als Nächstes dran!" if pos[0] == 1 else ""
            return f"🎙️ Trophy Hour: Du bist Platz {places} von {info['queue']} in der Warteschlange.{nxt}{last_txt}"
        n = info["queue"]
        queue_txt = "Die Warteschlange ist leer" if not n else f"{n} Buchung{'en' if n != 1 else ''} in der Warteschlange"
        return f"🎙️ Trophy Hour: {queue_txt}. Buchen kannst du über die Kanalpunkte.{last_txt}"

    def _tracker(self):
        return getattr(self.bot, "tracker", None)

    async def cmd_tracker(self, arg: str, event: dict) -> str | None:
        tracker = self._tracker()
        return tracker.chat_summary() if tracker else None

    def _deaths(self):
        d = getattr(self.bot, "deaths", None)
        return d if d is not None and d.conf.get("enabled") else None

    def _may_count(self, event: dict) -> bool:
        d = self._deaths()
        return bool(d and d.may_count(event))

    async def cmd_death(self, arg: str, event: dict) -> str | None:
        d = self._deaths()
        if not d:
            return None
        if not d.may_count(event):
            return d.summary_text()   # Zuschauer ohne Recht: nur den Stand zeigen
        a = arg.strip().lower()
        if a in ("-1", "-", "undo", "zurück", "zurueck"):
            delta = -1
        elif not a or a in ("+1", "+"):
            delta = 1
        else:
            return "So geht's: !death zählt einen Tod, !death -1 zieht einen ab."
        result = d.add(delta, "chat", user=event.get("chatter_user_name") or "")
        if result["merged"]:
            return None            # gerade schon gezählt (z. B. von einem anderen Mod)
        if not result["counted"]:
            return d.summary_text()
        return d.message(result, delta)

    async def cmd_deaths(self, arg: str, event: dict) -> str | None:
        d = self._deaths()
        return d.summary_text() if d else None

    def _help_entries(self, event: dict | None = None) -> list[tuple[str, list[tuple[str, str, str]]]]:
        """Eingeschaltete Befehle nach Bereich: [(Bereich, [(Name, Schreibweise, Erklärung)])]."""
        groups = [("Votes", [
            ("top", "!top", "die aktuelle Rangliste der Spiele (z. B. !top 5)."),
            ("rang", "!rang <Spiel>", "Platz und Votes eines Spiels."),
            ("info", "!info <Spiel>", "Plattform, Besonderheiten und Platz eines Spiels."),
            ("votes", "!votes", "deine Votes in dieser Session.")])]
        if (event or {}).get("platform") == "youtube":
            yt = self._youtube_votes()
            if yt:
                groups[0][1][:0] = yt
        if self._trophy_enabled():
            groups.append(("Trophy Hour", [("th", "!th", "dein Platz in der Trophy-Hour-Warteschlange.")]))
        tracker = self._tracker()
        if tracker and tracker.title:
            groups.append(("Trophäen", [("trophies", "!trophies", "der Trophäen-Stand im Spiel, das gerade läuft.")]))
        d = self._deaths()
        if d:
            groups.append(("Death Counter", [
                ("deaths", "!deaths", "die Tode im aktuellen Spiel."),
                ("death", "!death", "zählt einen Tod (nur " + {"everyone": "alle", "mods_vips": "Mods und VIPs"}
                 .get(d.conf.get("chat_permission"), "Mods") + "), !death -1 zieht einen ab.")]))
        com = self._community()
        if com and com.active_commands():
            from .community import HELP
            groups.append(("PSN", [(c, *HELP[c]) for c in com.active_commands()]))
        return groups

    def _youtube_votes(self) -> list[tuple[str, str, str]]:
        """Vote-Befehle und !punkte für die Hilfe im YouTube-Chat."""
        from . import ytvotes
        conf = ytvotes.settings(self.bot.cfg)
        if not conf["enabled"]:
            return []
        out = []
        for c in conf["commands"]:
            if not c["enabled"]:
                continue
            parts = [f"{c['votes']} {'Vote' if c['votes'] == 1 else 'Votes'} für ein Spiel"]
            if c["cost"]:
                parts.append(f"kostet {fmt(c['cost'])} {conf['points_name']}")
            if c["per_stream"]:
                parts.append("einmal pro Stream" if c["per_stream"] == 1 else f"{c['per_stream']}-mal pro Stream")
            out.append((c["command"].lstrip("!"), f"{c['command']} <Spiel>", ", ".join(parts) + "."))
        if conf["points_enabled"]:
            out.append(("punkte", "!punkte", f"deine {conf['points_name']}. Wer im Chat aktiv ist, sammelt automatisch."))
        return out

    async def cmd_help(self, arg: str, event: dict) -> str:
        groups = self._help_entries(event)
        want = arg.strip().lower().lstrip("!")
        psn_cmds = [usage for t, items in groups if t == "PSN" for _, usage, _ in items]
        if want == "psn" and psn_cmds:
            names = " ".join(u.split(" ")[0] for u in psn_cmds)
            return f"🎮 PSN-Befehle: {names} · Erklärung: !befehle <Befehl>"[:480]
        if want:
            from .community import ALIASES
            if "!" + want in ALIASES and want not in ("rang", "trophäen", "trophaeen"):
                want = ALIASES["!" + want]
            want = {"tally": "befehle", "trophäen": "trophies", "trophaeen": "trophies", "tod": "death",
                    "tode": "deaths", "trophyhour": "th", "rank": "rang", "platz": "rang", "platin": "plat",
                    "platins": "plat", "profil": "stats", "vs": "vergleich", "completion": "fortschritt"}.get(want, want)
            for _, items in groups:
                for name, usage, text in items:
                    if name == want:
                        return f"ℹ️ {usage}: {text}"
            return f"Den Befehl !{want[:30]} kenne ich nicht. Alle Befehle siehst du mit !befehle."
        parts = []
        for title, items in groups:
            if title == "PSN":
                # Über 30 PSN-Befehle passen nicht in eine Nachricht: nur der Einstieg + Verweis.
                first = [u.split(" ")[0] for _, u, _ in items[:4] if not u.startswith("!psn")]
                link = "!psn link " if any(u.startswith("!psn link") for _, u, _ in items) else ""
                more = len(items) - len(first) - (1 if link else 0)
                parts.append(f"PSN: {link}{' '.join(first)}"
                             + (f" + {more} weitere (!befehle psn)" if more > 0 else ""))
                continue
            names = " ".join(usage.split(" ")[0] for _, usage, _ in items)
            parts.append(f"{title}: {names}")
        msg = "📋 Tally-Befehle · " + " · ".join(parts) + " · Erklärung: !befehle <Befehl>"
        return msg[:480]

def _de_date(iso: str) -> str:
    """2026-11-28 -> 28.11.2026 (andere Texte unverändert)."""
    parts = str(iso).split("-")
    return f"{parts[2]}.{parts[1]}.{parts[0]}" if len(parts) == 3 else str(iso)
