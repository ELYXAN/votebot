# 🗳️ Tally

Tally is a Twitch bot that lets your viewers **vote for the games you play next**,
using channel points. A viewer redeems a reward and names a game. Tally recognises the
name, even with typos, writes the vote into your **Google Sheet**, re-sorts the ranking
and confirms it in chat.

Around the voting it brings a lot of stream tools for PlayStation trophy hunters: a
**trophy tracker** with OBS overlay, **PSN commands** that let viewers look up their own
trophies, a **death counter**, a **combined live chat** for Twitch, YouTube and TikTok, and more.

Everything is set up and controlled in a **local web dashboard**. You never edit config files by hand.

> **Language:** the dashboard, the overlays, the chat commands and all chat replies are in **German**.
> Menu names in this README are translated; German labels that you have to type or look for exactly are
> quoted as they appear, with a translation.

![Tally dashboard during a live session](docs/screenshots/dashboard.webp)

<sub>All screenshots use made-up demo data.</sub>

---

## ✨ Features

| | |
|---|---|
| 🗳️ **Channel point votes** | Normal, Super, Random and custom votes with their own weight. Fuzzy game matching, ambiguity questions ("which Uncharted?"), learned spellings, refunds for unrecognised games. |
| 🎁 **Event votes** | Subs, resubs, gift subs and bits land in a queue. You ask the viewer which game they want and assign the votes, even split across several games. You set the rules (e.g. 10 votes per sub, 1 per 100 bits). |
| ▶️ **YouTube votes** | Vote commands in the YouTube chat and "Tally points" that viewers earn by being active, since YouTube has no channel points. |
| 🔥 **Vote events** | Double or triple votes for a while, announced in chat. Also an Advent vote and birthday votes. |
| 🏆 **Trophy tracker** | Follows your trophies in the game you are streaming, straight from PSN, and shows them in OBS, with a full-screen platinum celebration. |
| 🎮 **PSN community** | Viewers link their PSN account once, then use 30+ chat commands: profile, platinums, streaks, "who in the community has platinumed this game?" and more. |
| 🎙️ **Trophy Hour** | A booking queue for a podcast or talk segment, with a check whether a game was already discussed. |
| 💀 **Death counter** | Per game, via hotkey, chat command, or automatically by recognising the death screen in the OBS game capture. |
| 💬 **Live chat** | Twitch, YouTube and TikTok in one chat with 7TV emotes, filters and an OBS overlay. |
| 🔔 **OBS overlays** | Vote alerts with loot-style rarities and sounds, trophy card, platinum celebration, PSN profile, death counter, chat. A mute/pause switch silences all of them at once. |
| 📣 **Discord** | Posts a stream summary to your Discord, on demand or automatically after the stream. |
| 🛟 **Safety nets** | Daily sheet backups, a full data backup (e.g. into OneDrive), automatic update check with one-click update on Windows. |

### Screenshots

| | |
|---|---|
| ![Votes page](docs/screenshots/votes.webp) **Votes:** event queue, manual votes, vote events, undo and move | ![Trophy tracker](docs/screenshots/trophy-tracker.webp) **Trophy tracker:** current game, all trophies, rarity |
| ![PSN community](docs/screenshots/psn-community.webp) **PSN community:** linked viewers, live announcements, trophy archive | ![Live chat](docs/screenshots/live-chat.webp) **Live chat:** Twitch, YouTube and TikTok together |
| ![Death counter](docs/screenshots/death-counter.webp) **Death counter:** per game, with source of every death | ![Trophy Hour](docs/screenshots/trophy-hour.webp) **Trophy Hour:** booking queue and discussed games |
| ![Light theme](docs/screenshots/dashboard-light.webp) **Light theme:** one click in the header | ![OBS overlays](docs/screenshots/obs-overlays.webp) **OBS overlays:** trophy card, vote alert, death counter, chat |

---

## 🚀 Quick start

- **Windows:** download `Tally-Setup-<version>.exe` from the
  [latest release](https://github.com/ELYXAN/votebot/releases/latest) and run it. No Python needed.
- **Linux / macOS** (needs [Python 3](https://www.python.org/downloads/); tests and the Windows build use 3.13):

  ```bash
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
  .venv/bin/python run.py
  ```

  To run Tally permanently in the background on Linux: `./install-service.sh` (systemd user service).

Tally then opens the dashboard at **http://localhost:17563**, and the setup wizard walks you through the rest.

### Open Tally on an iPad, phone or another PC

*Settings → App & Updates → Local network*: switch on "Im lokalen Netzwerk erreichbar" (reachable in the local network),
click "Gerät koppeln" (pair device) and scan the QR code. The device then opens Tally at `http://<IP of your PC>:17564`.

- Off by default. Only paired devices get in; you can remove them at any time.
- Credentials, data backups, updates, pairing and quitting stay on the PC itself.
- The connection is plain HTTP: use it at home, not in public networks, and never forward the port to the internet.
- If a firewall is active on the PC, allow incoming TCP port 17564 in the private network.
- An icon on the iPad home screen may keep its own sign-in and ask for a code once more.

### What you need

- A Twitch channel with **Affiliate or Partner** status (channel points).
- A **Google Sheet** for the vote list and a Google service account (the wizard explains how to create one).
- Optional: a PSN account (trophy tracker, PSN commands), a YouTube Data API key (YouTube chat),
  OBS 28+ (overlays, automatic death detection), an OpenAI key (AI chat).

---

## 🧭 Setup wizard

1. **Create a Twitch app:** one free app in the
   [Twitch Developer Console](https://dev.twitch.tv/console/apps/create). The wizard shows the
   *OAuth Redirect URL* to copy.
2. **Sign in as the streamer:** one click, login via Twitch, no code copying.
3. **Choose the chat account:** your own account or a separate bot account.
4. **Create the rewards:** Tally creates the channel point rewards on your channel (Normal Vote,
   Super Vote, Random Vote, Trophy Hour, game suggestions …). Names, costs and vote weight are
   adjustable, and you can add your own.
5. **Connect the Google Sheet:** upload the service account JSON (skipped if it is bundled), paste
   the sheet link, test the connection.
6. **AI chat (optional):** add an OpenAI key or skip. Recommended model: `gpt-6-luna`.
7. **Done:** an overview of all extras with shortcuts into the dashboard, plus all chat commands to share.

> 💡 **Why does Tally create the rewards itself?** Twitch only lets an app mark a redemption as
> fulfilled or refund it if that *same* app created the reward. Rewards created directly on Twitch
> can't be managed by Tally, so it shows them separately. Rename or delete old rewards with the
> same name first.

In **end-user mode** (see below) step 1 is skipped, and step 5 only asks you to share your sheet.

---

## 📖 Features in detail

### 🗳️ Votes

- Tally matches the viewer's input **word by word with typo tolerance**: "gta", "god of war" or
  "uncharted" work, "last of us" does not match "Guardians of the Galaxy". Roman numerals count as
  numbers ("hades 2" = "Hades II"), and a number must match ("God of War 2" is not "God of War 3").
- If several games fit equally well, Tally asks in chat which one is meant.
- Unrecognised inputs appear under *Votes → Not recognised*. Assigning one there also **teaches
  Tally that spelling** for next time. Optionally the channel points are refunded straight away.
- Under *Votes → Recent votes* you can **move** a vote to another game or **undo** it.
- **Random Vote:** rolls 1–20 votes (range and curve adjustable).
- **Vote event:** all votes count ×2 or ×3 for a set time, announced in chat.
- **Event queue:** subs, resubs, gift subs and bits arrive via Twitch EventSub. Tally knows how many
  votes they earn (your rules under *Votes → Event rules*), but not for which game. You ask and assign
  them in the queue, optionally split across games.
- **Birthday vote:** enter a viewer's birthday (day and month only), and Tally offers you a
  birthday vote (default 55 votes) once a year, for up to 7 days after the date.
- **Advent vote:** a reward that brings extra votes on the four Advent Sundays (default 10/20/30/40).
  Tally can show and hide it on Twitch automatically.
- **Game suggestions:** viewers suggest games via channel points. If the game is already on the list or
  was already played, they get their points back right away. Otherwise you **accept** (added with 0 votes)
  or **reject** (refund) it under *Games → Suggestions*.
- **Milestones:** Tally announces a new leader, 100/250/500 votes etc. in chat, at most every 10 minutes.

### ▶️ YouTube votes

YouTube has no channel points and doesn't tell who is watching. So Tally offers:

- **Vote commands** in the YouTube chat, e.g. `!vote <game>`: votes per use, how often per stream,
  cooldown and optional cost in Tally points, all configurable.
- **Tally points for activity:** anyone who wrote in chat recently counts as present and earns points
  at regular intervals. Spamming doesn't help. Viewers check their balance with `!punkte`.

Reading the YouTube chat only needs an API key. To **reply** in the YouTube chat, you sign in with your
YouTube account via your own Google Cloud project (OAuth client of type "Desktop app"), so you get your
own daily quota.

### 🏆 Trophy tracker

1. **Link your PSN account** (*Trophy tracker → PSN account*): sign in on playstation.com, open
   `https://ca.account.sony.com/api/v1/ssocookie`, copy everything (Ctrl+A, Ctrl+C) and paste it into Tally.
   Tally extracts the `npsso` token itself. The token is as secret as a password and stays local.
   Tally renews the sign-in automatically and warns you before it expires.
2. **Pick the game** from your trophy list (filter PS5/PS4/PS3/Vita), let Tally **detect the game you are
   playing** (PS4/PS5), or enter a list ID (`NPWR…`). While you are live, Tally follows the game on its own.
3. **Add to OBS:** browser source `http://localhost:17563/overlay/trophies` (480 × 620). Layouts: card, bar,
   or pop-up only. When you earn a trophy, the card flips over, shows it, then counts up.

Tally polls PSN every 30 s (adjustable). **PS3/Vita** consoles only upload trophies when they sync, so you can
tick earned trophies off in the dashboard. After the next sync Tally takes over the real PSN state. In chat,
`!trophies` shows the current progress.

### 🎮 PSN community

Viewers link their PSN account once with `!psn link <PSN name>`. After that they can query their trophies
with more than 30 commands (see [Chat commands](#-chat-commands)). Some highlights:

- `!hatplat <game>` / `!hat100% <game>`: who in the community has platinumed or 100 %-completed a game,
  separately for each version (PS3, PS4, remaster …) and each trophy list (stack). For PS4/PS5 stacks Tally
  finds the region (EU, NA, JP, Asia) from the viewer's game library and the PlayStation Store; PS3/Vita stacks
  and delisted games are numbered ("Liste 1", "Liste 2"). Tally uses the **IGDB game database** to tell what game
  is meant ("skyrim" = "The Elder Scrolls V: Skyrim", "need for speed 2015"), so similar-sounding names don't
  produce wrong answers.
- `!dauer <game>`: how long the community needed for the platinum.
- `!platinfo <game>` / `!100%info <game>`: how hard the platinum and 100 % are. Difficulty (1–10), hours and
  playthroughs come from trophy guides (PSNProfiles, PowerPyx, PlayStationTrophies, Knoef …) as collected by the
  [PSNP+](https://psnp-plus.huskycode.dev/) userscript; Tally checks for a new version once a day. `!100%info` lists
  every DLC separately and warns when a DLC is harder than the platinum. Guide names are English, so English game
  names work best.
- `!unobtainable <game>` (also `!unerreichbar`): which trophies can no longer be earned, per platform and region,
  with the reason (e.g. "Server abgeschaltet am 16.12.2021"), who in the community still got the platinum in time,
  and announced server shutdowns. Data from the community-maintained lists of [PSNP+](https://psnp-plus.huskycode.dev/),
  checked once a day.
- `!unobtainablegames` (also `!unobtainableplats`): how many platinums and 100 % games in your profile can no
  longer be obtained today, and which ones.
- `!streak`, `!rekordtag`, `!nostalgie`, `!platnummer 100`: stats that come from a **trophy archive** Tally
  builds for each linked viewer in the background.
- **Live announcements:** during the stream Tally checks the viewers who are active in chat and announces
  new platinums and milestones. New platinums can also pop up on stream as an OBS alert with a chime
  (**PSN community → Live**, separate switch, off by default).

All lookups go through a PSN account and share its rate limit. Tally leaves headroom for the trophy tracker
and caches answers, so many identical commands cost few requests. For big communities you can add a separate
**community account** and helper accounts that load archives. *Settings → PSN sign-ins* lists all accounts
with their token lifetime.

### 🎙️ Trophy Hour

A queue for a podcast or talk segment: viewers book an episode with channel points (input: their PSN ID).
In the dashboard you mark an episode as recorded, with date and the games discussed. Tally warns you if a game
was already discussed. In chat, `!th` shows a viewer's place in the queue. Data lives in the sheet
"Trophy Hour Liste" (Trophy Hour list; Tally can create it).

### 💀 Death counter

Each game has its own counter. If a game is selected in the trophy tracker, Tally counts there (can be turned off).
A session ends after 4 hours without a death or via "New session". Counting works via:

- **Buttons** in the dashboard (+1 / −1, or edit the number).
- **Hotkeys** (Windows only, system-wide): default `Ctrl+Shift+F9` (+1) and `Ctrl+Shift+F10` (−1). On other
  systems: `POST /api/deaths/add` with `{"source": "remote"}`.
- **Chat:** `!death` counts (streamer and mods, optionally VIPs or everyone), `!death -1` subtracts,
  `!deaths` shows the count. If several people report the same death within 5 s, it counts once.
- **Automatic:** Tally connects to the OBS WebSocket server (built into OBS 28+), grabs a small frame of your game
  capture about 3× per second and compares a region with a saved **death screen** (e.g. "YOU DIED"). Set it up per
  game: die, take a snapshot, draw a frame around the text, save. Works best for games with a fixed death screen
  (souls-likes).

### 💬 Live chat

All chats in one place, with a platform logo in front of each name. 7TV emotes (global and channel set, animated
and zero-width) work for all platforms, Twitch emotes too. Deleted messages, timeouts and bans also disappear
from the overlay.

- **Twitch:** reads the chat without extra sign-in.
- **YouTube:** official YouTube Data API v3 with your own free API key. Tally finds the running stream via handle,
  channel or stream link. Quota: 10,000 units/day, one poll costs 5 (at 10 s about 5 h of streaming).
- **TikTok:** via the unofficial `TikTokLive` library.

**Filters** hide Tally's own messages, known bots (StreamElements, Nightbot, Moobot, Fossabot …), commands, links
and words of your choice.

### 🔔 OBS overlays

Add each one in OBS as a **Browser** source:

| Overlay | URL | Size |
|---|---|---|
| Vote alerts | `http://localhost:17563/overlay/votes` | 520 × 220 |
| Community platinum | `http://localhost:17563/overlay/community` | 520 × 220 |
| Trophy card | `http://localhost:17563/overlay/trophies` | 480 × 620 |
| Platinum celebration | `http://localhost:17563/overlay/platinum` | 1920 × 1080 |
| PSN profile | `http://localhost:17563/overlay/profile` | as needed |
| Death counter | `http://localhost:17563/overlay/deaths` | 520 × 200 |
| Live chat | `http://localhost:17563/overlay/chat` | e.g. 440 × 600 |

For overlays with sound, tick "Control audio via OBS".

**Vote alerts** slide in for every counted vote: viewer, points, game, new rank, event multiplier and dice roll.
Each reward gets a colour and a **rarity** (Common, Uncommon, Rare, Epic, Legendary) that sets sound and animation,
from a short "ping" to a fanfare with sparks. The sounds are generated by the browser itself, no audio files.

The **speaker button** in the dashboard header switches all overlays between *Normal*, *Muted* (alerts without sound)
and *Paused* (nothing at all, except tests from the dashboard), for example during cutscenes.

### 📣 Discord

Tally posts a **stream summary** (votes per game, biggest climber, closest race) into a Discord channel via webhook.
A Discord bot is not needed. It goes out on demand or automatically when the stream ends.

### ⚙️ More

- **Auto start:** Tally can start the bot and the trophy tracker as soon as you go live on Twitch, and stop them after
  the stream.
- **History:** every stream session with votes, top games and top voters.
- **Live log:** all events in real time, with a filter for warnings and errors.
- **Vote list (beta):** Tally's own game list as the data source, imported from a Google Sheet, an Excel/CSV file or
  pasted text, and written back to a sheet (existing layout or a ready-made template).
- **Data backup** (*Settings → Data backup*): all Tally data as a ZIP, automatically into a folder of your choice
  (ideally OneDrive, Google Drive or Dropbox). Credentials are only included if you ask for it.
- **Light and dark theme:** sun/moon switch in the header, remembered by the browser.

---

## 💬 Chat commands

Commands can be turned off under *Settings → Chat*. Tally replies directly to the viewer's message.
`!tally` (also `!befehle`) lists all active commands, and `!befehle <command>` explains one.

| Command | Reply |
|---|---|
| `!top` / `!top 5` | Current ranking (top 3 by default, at most 5) |
| `!rang <game>` | Rank and votes of a game (also `!rank`, `!platz`) |
| `!votes` | Your own votes this session (also `!meinevotes`) |
| `!info <game>` | Platform, notes etc. from the sheet, plus the rank |
| `!th` | Your place in the Trophy Hour queue (also `!trophyhour`) |
| `!trophies` | Trophy progress in the current game (also `!trophäen`) |
| `!death` / `!death -1` | Count or subtract a death (authorised users only, also `!tod`) |
| `!deaths` | Deaths in the current game and session (also `!tode`) |
| `!vote <game>`, `!punkte` | YouTube only: vote commands (configurable) and your Tally points |

<details>
<summary><b>PSN commands</b> (PSN community must be turned on)</summary>

Most commands also take `@viewer` or a PSN ID to look at someone else. Periods are `heute` (today), `woche` (week), `monat` (month) and `jahr` (year).

| Command | Reply |
|---|---|
| `!psn link <PSN name>` | Links your PSN account once; then `!psn` shows a short overview. `!psn unlink` removes the link. |
| `!stats` | Full PSN profile: level, trophies by type, games, average completion, games at 100 % |
| `!plattform [PS3\|PS4\|PS5\|Vita]` | Your stats per platform |
| `!psnrang` | Your places in the community rankings (platinums, trophies, level) |
| `!vergleich @viewer` | Compares your profile with another viewer's |
| `!gemeinsam @viewer` | Games you both played and both platinumed |
| `!plat` | How many platinums you have and the latest one |
| `!letzteplats` | Your last five platinums |
| `!ersteplat` | Your very first platinum with date |
| `!platnummer <no.>` | Which game was your platinum no. X |
| `!platdatum <game>` | The day you platinumed a game |
| `!plats [heute\|woche\|monat\|jahr]` | Your platinums in a period |
| `!recap [year]` | Your platinums of the year with highlights |
| `!platrekord` | The day you earned the most platinums |
| `!nostalgie` | Platinums you earned on today's date in earlier years |
| `!längsteplat` / `!schnellsteplat` | Longest / shortest time from first trophy to platinum |
| `!platquote` | Share of your started platinum games you finished |
| `!letzte` | Your last three trophies with rarity |
| `!trophäenzeit [heute\|woche\|monat\|jahr]` | Your trophies in a period, by type |
| `!erstetrophäe` | Your very first trophy |
| `!rekordtag` | The day you earned the most trophies |
| `!streak` | Current and longest streak of days with at least one trophy |
| `!meilenstein` | What you need for the next platinum, trophy and level milestone |
| `!fortschritt [game]` | Your progress in the stream game or a game of your choice |
| `!fastfertig` | The five games closest to platinum |
| `!backlog` | How many started platinum games are still without platinum |
| `!seltenheit [game]` | Average rarity of a game's trophies |
| `!hatplat <game> [PS3\|PS4\|PS5\|Vita]` | Who in the community platinumed the game, per version |
| `!hat100% <game> [PS3\|PS4\|PS5\|Vita]` | Who in the community completed the game to 100 %, DLC included |
| `!platinfo [game]` | How hard the platinum is: difficulty 1–10, hours and playthroughs from trophy guides |
| `!100%info [game]` | How hard 100 % is: difficulty and hours for the platinum and each DLC separately |
| `!unobtainable [game]` | Trophies that can no longer be earned (server shutdowns …) and announced shutdowns |
| `!unobtainablegames` | How many of your platinums and 100 % games can no longer be obtained today |
| `!dauer [game]` | How long the community needed for the platinum |
| `!psntop` | Ranking of linked viewers by platinums |
| `!community` | Totals across all linked viewers |

</details>

---

## 📄 Google Sheet

- Column **A** = votes (number), column **B** = game name, in the **first** worksheet.
- Further columns (platform, notes, length …) move with the whole row when sorting. Tally keeps a "Platz"
  (rank) or "Position" column up to date.
- On an empty sheet Tally creates the header row itself.
- Share the sheet with the **service account's e-mail** as *Editor*. The wizard shows the address after the upload.
- Optional worksheets:
  - **"Trophy Hour Liste"** with the columns `Einlöser | PSN ID | Folgennummer | Datum der Folge | zuletzt besprochenes Game`
    (redeemer, PSN ID, episode number, episode date, games discussed)
    (order doesn't matter, detected by the headings). Rows without a date form the queue.
  - **"Hall of Fame"** (or "Gespielt", played): "Game played" enters the game here.
  - **"Vorschläge"** (suggestions): overview of game suggestions, created on the first suggestion.
- **Backups:** Tally backs up the vote sheet once a day and before risky actions (restore under *Settings → Google Sheet*).

A nice display sheet that reads the data automatically (without `IMPORTRANGE`) is described in
[docs/sheet-umstellung.md](docs/sheet-umstellung.md) (German).

To get the service account JSON: create a project in the [Google Cloud Console](https://console.cloud.google.com/),
enable the "Google Sheets API", create a *service account*, and download a *key* (JSON).

---

## 🪟 Windows installer

The setup brings Python and all dependencies. Nothing else needs to be installed.

- Installs per user to `%LOCALAPPDATA%\Programs\Tally`, no admin rights needed.
- Settings and data live separately in `%APPDATA%\Tally` and survive updates. Uninstalling asks whether to delete them.
- Tally runs **in the background without a console window**. The Tally icon in the notification area opens the dashboard,
  right-click → "Tally beenden" (quit Tally) closes it. The power button in the dashboard header does the same.
- The log is shown live in the dashboard and written to `%APPDATA%\Tally\tally.log`.
- **Updates:** Tally checks GitHub at start and every 6 hours. **"Jetzt aktualisieren"** (update now) downloads the new setup, verifies
  its SHA-256 checksum against GitHub, installs it silently and restarts. Can be turned off under *Settings → App & Updates*.

Build it yourself (on Linux, needs `nsis`, `curl`, `unzip`):

```bash
./packaging/windows/build.sh      # creates dist/Tally-Setup-<version>.exe
```

---

## 🎁 Developer mode vs. end-user mode

- **Developer mode:** no `app_credentials.json` → the full wizard including the Twitch Developer Console step.
- **End-user mode:** an `app_credentials.json` is present → the Twitch app is bundled and that step is skipped. If a
  service account is bundled too, end users don't need the Google Cloud Console either; they only share their sheet.

To create a version to pass on: set Tally up completely in developer mode, open the last wizard step "Fertig" (done) →
**"Version für Weitergabe erstellen"** (create a version to pass on), tick "Service-Account mitliefern" (bundle service account) and generate `app_credentials.json`. For the Windows
version, put `app_credentials.json` (and `service_account.json`) into `%APPDATA%\Tally`. Never pass on your personal
`config.json`.

> ⚠️ `app_credentials.json` and `service_account.json` contain your credentials. Only share them with people you trust.
> All end users share your Twitch API and Google quota (fine for small groups).

---

## 🔒 Data and privacy

Everything stays **on your computer**, in the data folder (Windows: `%APPDATA%\Tally`, otherwise the program folder):

| File / folder | Contents |
|---|---|
| `config.json`, `service_account.json`, `app_credentials.json` | Settings and **credentials** (Twitch tokens, PSN sign-in, API keys) |
| `psn_links.json`, `psn_archive/` | Linked PSN accounts and their trophy archives |
| `psn_guides.json` | Trophy guide ratings (difficulty, hours) from the PSNP+ guide collection, checked daily |
| `psn_unobtainable.json`, `psn_shutdowns.json` | Unobtainable trophies and announced server shutdowns from PSNP+, checked daily |
| `psn_regions.json` | Regions of PS4/PS5 trophy lists (stacks), with the game libraries used to find them |
| `sessions.json`, `unmatched.json`, `suggestions.json`, `birthdays.json`, `deaths.json` | History, unrecognised inputs, suggestions, birthdays, death counter |
| `backups/`, `gamelist_backups/` | Backups of the sheet and of Tally's own vote list |
| `tally.log` | Log file (Windows) |

Secrets are never written to the log and never sent to the dashboard unmasked. **Never share `config.json`.**
The other files contain viewer names, so think before passing them on.

---

## ❓ Troubleshooting

- **"Reward anlegen verweigert (403)"** (creating reward refused): channel point rewards are only available to Twitch **Affiliates/Partners**.
- **Sheet test fails**: is the sheet shared with the service account e-mail, and is the *Google Sheets API* enabled in the project?
- **Twitch login doesn't come back**: the *Redirect URL* in the Twitch app must be exactly
  `http://localhost:17563/oauth/callback` (no trailing slash).
- **Chat messages don't arrive**: the sending account needs the `user:write:chat` scope. Sign in again in the wizard.
- **Chat commands don't react**: the account needs the `user:read:chat` scope. The dashboard shows a notice; sign in again
  under *Setup* and restart the bot.
- **Covers missing in the sheet**: Google Sheets' `IMAGE()` doesn't show WebP images or anything above about 2 MB. Use a JPG/PNG link.

---

## 🧪 Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

The tests run without Google Sheets, Twitch or GitHub (everything is simulated in memory) and use their own empty
data folder. On GitHub they run on every push (`.github/workflows/tests.yml`).

## 🛠️ Project structure

```
votebot/
  bot.py            Core bot: listeners, processing, events, milestones
  commands.py       Chat commands (!top, !rang, !votes, !info, !th, !trophies, !death, !tally)
  matching.py       Recognising game names (also with typos)
  twitch.py         OAuth, tokens, rewards, chat, EventSub
  sheets.py         Google Sheets connection, backups, Hall of Fame
  votesource.py     Vote list source: Google Sheet or Tally's own list (beta)
  gamelist.py       Tally's own game list (beta): import from sheet, Excel/CSV, text
  gamesync.py       Writing Tally's own list into a sheet (beta)
  events.py         Event votes: subs, gift subs, bits queue
  ytvotes.py        YouTube vote commands and Tally points
  youtube.py        YouTube sign-in (OAuth), quota, sending chat messages
  birthdays.py      Birthday votes
  advent.py         Advent vote on the four Advent Sundays
  trophyhour.py     Trophy Hour queue (sheet "Trophy Hour Liste")
  suggestions.py    Game suggestions via channel points
  network.py        Access from the local network: second port, device pairing, PC-only actions
  psn.py            PlayStation Network: NPSSO sign-in, trophy requests
  tracker.py        Trophy tracker (polling loop, PS3 ticks, overlay data)
  community.py      PSN community: chat commands, links, live announcements
  psnarchive.py     Trophy archive of linked viewers
  psnregion.py      Regions (EU/NA/JP/Asia) of PS4/PS5 trophy list stacks
  psnguides.py      Guide difficulty and hours for !platinfo / !100%info (PSNP+ guide collection)
  psnunobtainable.py Unobtainable trophies and server shutdowns for !unobtainable (PSNP+ lists)
  igdb.py           IGDB game database: which game does a PSN command mean
  platalerts.py     Community platinum alerts for the OBS overlay
  alerts.py         Vote alerts for the OBS overlay (colour, rarity)
  deaths.py         Death counter (per game, session, automatic detection)
  obs.py            Client for the OBS WebSocket server
  vision.py         Image comparison for death detection
  hotkeys.py        System-wide hotkeys (Windows)
  livechat.py       Live chat from Twitch/YouTube/TikTok, 7TV emotes
  discord.py        Stream summary via Discord webhook
  streamwatch.py    Auto start/stop when the stream goes live/offline
  databackup.py     Data backup as ZIP, restore
  unmatched.py      Unrecognised inputs and learned spellings
  history.py        Session history
  updates.py        Update check and one-click update (Windows)
  ai.py             OpenAI chat + web search
  lifecycle.py      Clean shutdown (dashboard, notification area)
  logging_setup.py  Live log for the dashboard
  web/              FastAPI app, setup wizard and dashboard
docs/               Guides and screenshots
packaging/windows/  Windows installer (NSIS) and launcher
tests/              pytest suite
run.py              Entry point
install-service.sh  Linux: set Tally up as a systemd service
```

---

Made with ❤️ by **ELYXAN / KUS_SWAT_**
