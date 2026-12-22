// Dashboard-Logik: WebSocket-Log/Status, Bot-Steuerung, Rewards, Votes, Einstellungen.

let ws = null;
let running = false;
let _toggleBusy = false;  // Start/Stopp-Anfrage läuft gerade

function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "history") { appendLogs(msg.logs); }
    else if (msg.type === "log") { appendLogs([msg.data]); noteLogLevel(msg.data); }
    else if (msg.type === "status") { applyStatus(msg.data); }
  };
  ws.onclose = () => { setTimeout(connectWS, 2000); };
}

// Fügt Log-Zeilen in einem Rutsch ein: Scrollposition einmal messen, alle
// Zeilen gemeinsam einhängen, einmal scrollen. So kostet auch der Verlauf
// beim Laden (bis zu 500 Zeilen) nur eine Layout-Berechnung.
function appendLogs(entries) {
  if (!entries || !entries.length) return;
  const box = $("log");
  const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  const frag = document.createDocumentFragment();
  for (const entry of entries) {
    const line = document.createElement("div");
    line.className = "line " + entry.level;
    line.innerHTML = `<span class="t">${esc(entry.time)}</span><span class="lvl">${esc(entry.level)}</span><span class="m">${esc(entry.message)}</span>`;
    frag.appendChild(line);
  }
  box.appendChild(frag);
  while (box.childElementCount > 600) box.removeChild(box.firstChild);
  if (atBottom) box.scrollTop = box.scrollHeight;
}

function clearLog() { $("log").innerHTML = ""; }

// Ausführliches Log (DEBUG-Zeilen) ein-/ausschalten; der Server merkt es sich.
(async () => {
  try { $("log-verbose").checked = !!(await api("/api/log/settings")).verbose; } catch (e) { /* egal */ }
})();
$("log-verbose").addEventListener("change", async (ev) => {
  try {
    const r = await api("/api/log/settings", "POST", { verbose: ev.target.checked });
    ev.target.checked = !!r.verbose;
    toast(r.verbose ? "Ausführliches Log eingeschaltet." : "Ausführliches Log ausgeschaltet.");
  } catch (e) { ev.target.checked = !ev.target.checked; showAlert(e.message); }
});

// Neue Warnungen/Fehler, während der Log-Bereich nicht offen ist -> Zahl am Menüpunkt.
let _logAlerts = 0;
function noteLogLevel(entry) {
  if (!entry || !["WARNING", "ERROR"].includes(entry.level)) return;
  if (!$("sidenav").querySelector('a[data-view="log"].active')) setBadge("nav-log", ++_logAlerts);
}
$("log-filter").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-filter]");
  if (!b) return;
  $("log-filter").querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
  $("log").classList.toggle("only-warn", b.dataset.filter === "warn");
  $("log").scrollTop = $("log").scrollHeight;
});

// Der Server schickt alle 2 Sekunden den kompletten Status. Damit der Browser
// nicht jedes Mal alle Widgets neu aufbaut und neu zeichnet, wird jedes Widget
// nur angefasst, wenn sich seine Daten geändert haben.
const _lastData = {};
function changed(key, data) {
  const sig = JSON.stringify(data);
  if (_lastData[key] === sig) return false;
  _lastData[key] = sig;
  return true;
}
// Start/Stopp-Knopf: Beschriftung nur bei echtem Wechsel tauschen, damit der
// drehende Kringel beim Status-Takt (alle 2 s) nicht neu ansetzt.
const TOGGLE_LABEL = {
  running: "Stoppen",
  starting: '<span class="spinner" aria-hidden="true"></span> Startet …',
  stopped: "Starten",
};
function setToggleLabel(state) {
  const btn = $("btn-toggle");
  if (btn.dataset.state === state) return;
  btn.dataset.state = state;
  btn.innerHTML = TOGGLE_LABEL[state];
  btn.setAttribute("aria-busy", state === "starting" ? "true" : "false");
}

function setText(id, value) {
  const el = $(id), text = window.tr ? tr(String(value)) : String(value);   // tr: Übersetzung (i18n.js)
  if (el.textContent !== text) el.textContent = text;
}

// --- Kennzahlen-Kacheln oben ---
// Speisen sich aus zwei Quellen: dem Status (Session) und der Rangliste aus
// dem Sheet (Gesamtwerte). Beide rufen renderKpis() auf, sobald sie Neues haben.
const _kpi = { status: null, standings: null, sessionSeen: false };
const fmtNum = (n) => Number(n || 0).toLocaleString("de-DE");
// Kennzahlen zählen weich zum neuen Wert hoch (countTo in charts.js)
function setKpi(id, value) { countTo($(id), value); }
const HERO_NUMS = ["st-votes", "st-redeems", "st-voters", "st-total", "st-games"];
// Beim Öffnen des Dashboards: Zahlen hochzählen und alle Diagramme neu aufbauen
function replayDashboard() {
  HERO_NUMS.forEach(id => { const el = $(id); const v = el._countVal || 0; el._countVal = 0; countTo(el, v); });
  replayCharts(document.querySelector('.view[data-view="dashboard"]'));
}

function renderKpis() {
  const bot = (_kpi.status && _kpi.status.bot) || {};
  const st = bot.stats || {};

  // Votes · Session: gewichtete Votes (ein Super Vote zählt mit seinem Gewicht),
  // also dieselbe Einheit wie im Sheet.
  const sessionVotes = Object.values(st.votes_by_game || {}).reduce((a, b) => a + b, 0);
  setKpi("st-votes", sessionVotes);

  const voters = Object.entries(st.voters || {});
  setKpi("st-voters", voters.length);

  const standings = _kpi.standings;
  if (standings) {
    const voted = standings.filter(g => Number(g.votes) > 0);
    setKpi("st-total", voted.reduce((a, g) => a + Number(g.votes), 0));
    setKpi("st-games", standings.length);
    $("dash-empty").classList.toggle("hidden", standings.length > 0 || !!_kpi.noList);
  } else {
    setKpi("st-games", bot.games_count || 0);
  }
  setKpi("st-redeems", st.votes_processed || 0);
  renderHeroState();
  renderGreeting();
}

// --- Begrüßung oben im Dashboard -------------------------------------------
// Wechselt bei jedem Öffnen ein wenig: passend zur Tageszeit, zum Wochentag und
// dazu, ob gerade gestreamt wird. {n} = Anzeigename des Streamers.
// Bewusst ganze Sätze: Die zweite Zeile soll immer länger sein als der Name darüber.
const GREETINGS = {
  morning: [
    "Guten Morgen! Schön, dass du schon so früh vorbeischaust.",
    "Früh dran heute – der Kaffee ist hoffentlich schon fertig.",
    "Moin! Ein guter Moment, um alles für den nächsten Stream vorzubereiten.",
    "Guten Morgen! Mal schauen, was sich seit dem letzten Stream getan hat.",
  ],
  day: [
    "Hallo! Schön, dich zu sehen – hier ist dein aktueller Überblick.",
    "Schönen Nachmittag! Zeit, schon mal einen Blick auf die Votes zu werfen.",
    "Na, was steht heute an? Die Rangliste wartet schon auf dich.",
    "Hey! Alles bereit für später, oder gibt’s noch etwas vorzubereiten?",
  ],
  evening: [
    "Guten Abend! Perfekte Zeit für einen Stream voller Votes.",
    "Bereit für den Stream? Der Chat ist bestimmt schon gespannt.",
    "Schönen Abend! Mal sehen, welches Spiel heute die meisten Votes holt.",
    "Der Abend gehört dir – Zeit für ein paar richtig gute Votes.",
  ],
  night: [
    "Noch wach? Dann lass uns schauen, was die Votes heute gemacht haben.",
    "Späte Runde heute? Die Nachtschicht hat oft die treuesten Zuschauer.",
    "Nachtschicht! Ein letzter Blick auf die Rangliste vor dem Schlafen?",
    "Noch eine Runde vor dem Schlafengehen? Tally ist jedenfalls noch wach.",
  ],
  any: [
    "Willkommen zurück! Hier ist alles, was seit dem letzten Mal passiert ist.",
    "Schön, dich zu sehen – lass uns schauen, wie die Votes stehen.",
    "Los geht’s! Deine Community hat bestimmt schon fleißig gevotet.",
    "Was zocken wir als Nächstes? Die Rangliste hat da so eine Idee.",
    "Alles bereit – Tally zählt mit, sobald die ersten Votes reinkommen.",
    "Auf geht’s! Mal sehen, welches Spiel sich heute nach oben kämpft.",
  ],
  live: [
    "Viel Spaß beim Stream! Tally zählt jeden Vote live für dich mit.",
    "Du bist live – der Chat wartet schon auf die ersten Votes.",
    "Gute Votes heute! Behalte hier im Blick, wer gerade aufholt.",
    "Lass die Votes rollen! Jede Einlösung erscheint hier sofort.",
  ],
  friday: ["Schönen Freitag! Der perfekte Abend für einen langen Stream."],
  weekend: ["Schönes Wochenende! Endlich Zeit für eine ausgiebige Session."],
};
let _greetPick = null;
function pickGreeting(live) {
  const now = new Date(), h = now.getHours(), wd = now.getDay();
  const part = h >= 5 && h < 11 ? "morning" : h >= 11 && h < 17 ? "day" : h >= 17 && h < 23 ? "evening" : "night";
  let pool = live ? [...GREETINGS.live, ...GREETINGS.live, ...GREETINGS.any]
    : [...GREETINGS[part], ...GREETINGS[part], ...GREETINGS.any];
  if (!live && wd === 5) pool = pool.concat(GREETINGS.friday);
  if (!live && (wd === 6 || wd === 0)) pool = pool.concat(GREETINGS.weekend);
  // nicht zweimal hintereinander dieselbe
  let last = "";
  try { last = localStorage.getItem("tally-greet") || ""; } catch (e) { /* egal */ }
  const choices = pool.filter(g => g !== last);
  const g = choices[Math.floor(Math.random() * choices.length)] || pool[0];
  try { localStorage.setItem("tally-greet", g); } catch (e) { /* egal */ }
  return g;
}
// Kopf des Dashboards: Streamer-Name (groß, kursiv, Verlauf) mit Live-Anzeige,
// darunter die wechselnde Begrüßung.
function renderGreeting(fresh = false) {
  const s = _kpi.status;
  if (!s) return;
  const sa = s.stream_auto || {};
  const live = sa.live === true;
  if (fresh || !_greetPick || _greetPick.live !== live) _greetPick = { live, text: pickGreeting(live) };
  setText("dash-greet", _greetPick.text);
  const name = (s.broadcaster && (s.broadcaster.display_name || s.broadcaster.login)) || "";
  setText("dash-name", name);
  $("dash-name").classList.toggle("hidden", !name);
  // Live-Anzeige: Twitch wird jede Minute gefragt (auch ohne Auto-Start)
  const b = $("dash-live");
  const known = sa.live === true || sa.live === false;
  b.classList.toggle("hidden", !known && !sa.error);
  let cls = "live-badge", txt = "", tip = "";
  if (live) {
    const min = sa.since ? Math.max(0, Math.round((Date.now() / 1000 - sa.since) / 60)) : null;
    cls += " on";
    txt = "Live" + (min == null ? "" : ` · seit ${min < 60 ? `${min} Min.` : `${Math.floor(min / 60)}:${String(min % 60).padStart(2, "0")} Std.`}`);
    tip = "Dein Stream ist gerade live auf Twitch.";
  } else if (sa.live === false) {
    txt = "Offline"; tip = "Dein Stream ist gerade nicht live.";
  } else if (sa.error) {
    cls += " warn"; txt = "Status unbekannt"; tip = `Twitch nicht erreichbar: ${sa.error}`;
  }
  b.className = cls + (b.classList.contains("hidden") ? " hidden" : "");
  b.title = tip;
  // Sendesignal: Punkt in der Mitte, links und rechts je zwei Funkbögen
  const sig = `<svg class="lb-sig" viewBox="0 0 32 20" aria-hidden="true">
    <path class="w2" d="M6 3.5a9.5 9.5 0 0 0 0 13"/><path class="w1" d="M10 6.5a5 5 0 0 0 0 7"/>
    <circle class="core" cx="16" cy="10" r="3.2"/>
    <path class="w1" d="M22 6.5a5 5 0 0 1 0 7"/><path class="w2" d="M26 3.5a9.5 9.5 0 0 1 0 13"/></svg>`;
  const [main, rest] = txt.split(" · ");
  const html = `${sig}<b>${esc(main)}</b>${rest ? `<span class="lb-time">${esc(rest)}</span>` : ""}`;
  if (b.dataset.html !== html) { b.innerHTML = html; b.dataset.html = html; }
}

// Kopfzeile der Hero-Kachel: läuft gerade eine Session, und seit wann?
let _tlData = null;
function renderHeroState() {
  const bot = (_kpi.status && _kpi.status.bot) || {};
  const since = bot.session_started;
  const live = !!since;
  const hero = $("dash-hero");
  hero.classList.toggle("is-live", live && !!bot.running);
  let txt = "Keine laufende Session";
  if (live) {
    const min = Math.max(0, Math.round((Date.now() / 1000 - since) / 60));
    txt = `${bot.running ? "Live · " : ""}Session seit ${min < 60 ? `${min} Min.` : `${Math.floor(min / 60)} Std. ${String(min % 60).padStart(2, "0")} Min.`}`;
  } else if (_tlData && _tlData.session) {
    const d = new Date(_tlData.session.started_at * 1000);
    txt = `Letzte Session · ${d.toLocaleDateString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit" })}`;
  }
  setText("hero-state-txt", txt);
}

function applyStatus(s) {
  const bot = s.bot || {};
  running = bot.running;
  if (changed("pill", [running, bot.push_live])) {
    const pill = $("bot-pill");
    pill.className = "pill " + (running ? "run" : "stop");
    // "Echtzeit" = Votes kommen per Twitch-Push, "Abfrage" = Rückfall auf Sekundentakt.
    const mode = !running ? "Gestoppt" : (bot.push_live ? "Aktiv · Echtzeit" : "Aktiv · Abfrage");
    pill.title = !running ? "" : (bot.push_live
      ? "Votes kommen in Echtzeit über Twitch EventSub an."
      : "Echtzeit-Verbindung steht gerade nicht. Votes werden alle 2 Sekunden abgefragt.");
    pill.innerHTML = `<span class="dot ${running ? "ok" : "off"}"></span> ${mode}`;
  }
  const starting = !running && bot.starting;
  setToggleLabel(running ? "running" : starting ? "starting" : "stopped");
  if (!_toggleBusy) $("btn-toggle").disabled = !!starting;
  setText("channel-label", s.broadcaster.login || "");
  $("channel-label").title = s.broadcaster.login ? "Twitch-Kanal" : "";
  $("channel-label").classList.toggle("hidden", !s.broadcaster.login);

  if (s.update && changed("update", s.update)) renderUpdate(s.update);
  if (s.update) setText("app-version", "v" + s.update.current);
  _runMode = { background: !!s.background, service: !!s.service, mac: !!s.mac };

  // Vote-Event: Anzeige im Widget und Countdown in der Kopfzeile.
  _event = bot.event || null;
  renderEvent();

  // Letzte Votes und Session-Verlauf nachziehen, wenn sich etwas tut.
  if (changed("recent", bot.recent_votes)) { renderRecent(bot.recent_votes || []); renderDashRecent(bot.recent_votes || []); }
  const stx = bot.stats || {};
  if (changed("his-trigger", [stx.votes_processed, Object.values(stx.votes_by_game || {}).reduce((a, b) => a + b, 0)])) loadSessions();

  // Neue nicht erkannte Eingabe -> Liste nachladen.
  if (changed("unm-count", bot.unmatched_count)) loadUnmatched();
  setBadge("nav-games", bot.suggestions_open);
  if (changed("th-version", bot.trophy_version)) loadTrophy();
  if (changed("sug-version", bot.suggestions_version)) loadSuggestions();
  birthdaysChanged(bot.birthdays_due || [], bot.birthdays_version);
  eventsChanged(bot.events_open || 0, bot.events_version, bot.events_state, !!running);
  ytVotesChanged(bot.yt_votes_version);

  const st = bot.stats || {};
  _kpi.status = s;
  renderKpis();

  const byReward = st.votes_by_reward || {};
  if (changed("donut", byReward)) renderRewardDonut($("chart-rewards"), byReward);

  const byGame = st.votes_by_game || {};
  const voters = st.voters || {};
  if (changed("session", [byGame, Object.keys(voters).length])) {
    // Ein neuer Vote ändert auch die Gesamt-Rangliste. Der Server hat sie
    // schon aktualisiert, der Abruf löst also keinen Sheets-Zugriff aus.
    if (_kpi.sessionSeen) loadStandings();
    _kpi.sessionSeen = true;
    loadTimeline();
    renderSessionTop($("chart-session"), byGame);
    const sesGames = Object.keys(byGame).length;
    renderFoot($("foot-session"), sesGames ? [
      [Object.values(byGame).reduce((a, b) => a + b, 0), "Votes"],
      [sesGames, "Spiele"],
      [Object.keys(voters).length, "Voter"],
    ] : []);
  }
  if (changed("voters", voters)) {
    renderVoters($("voters"), voters);
  }
  const rewards = s.rewards || [];
  if (changed("rewards", rewards)) renderRewards(rewards);
  renderSetupTodo(!!s.vote_list_missing, rewards.length);
  renderQuiet(s.overlay_quiet || "off");

  // Warnung, wenn der Chat-Account keine Schreib-Berechtigung hat.
  // Anmeldeprobleme, die nur der Nutzer lösen kann (z. B. abgelehntes Client Secret).
  const problems = s.auth_problems || [];
  if (changed("auth", problems.map(p => p.key + p.message))) {
    $("auth-warn").classList.toggle("hidden", !problems.length);
    $("auth-warn-list").innerHTML = problems.map(p =>
      `<li>${esc(p.message)}<br><span class="banner-action">${esc(p.action)}</span></li>`).join("");
  }
  // Chat-Befehle: Status neben dem Schalter, Hinweis bei fehlender Berechtigung.
  const cmdOn = s.chat_commands !== false;
  const cmdState = (s.bot || {}).chat_state;
  $("cmd-warn").classList.toggle("hidden",
    !cmdOn || !(s.status && s.status.chat) || (s.status.chat_read_scope && cmdState !== "missing_scope"));
  setText("cmd-state", !cmdOn ? "" : ({ live: "· aktiv", connecting: "· verbindet…", missing_scope: "· Berechtigung fehlt" }[cmdState] || ""));
  // PSN-Anmeldung (Tracker oder Community) läuft bald ab: unter Einstellungen → PSN-Anmeldungen erneuern.
  const due = s.psn_logins_due || [];
  $("psn-token-warn").classList.toggle("hidden", !due.length);
  if (due.length) {
    const who = r => `${r.online_id || r.role} (${r.role})`;
    const when = r => r.expired ? "ist abgelaufen" : r.days_left === 0 ? "läuft heute ab"
      : r.days_left === 1 ? "läuft morgen ab" : `läuft in ${r.days_left} Tagen ab`;
    setText("psn-token-txt", due.length === 1
      ? `Die PSN-Anmeldung von ${who(due[0])} ${when(due[0])}. Einmal erneuern dauert etwa eine halbe Minute.`
      : `${due.length} PSN-Anmeldungen laufen bald ab: ${due.map(r => `${who(r)} ${when(r)}`).join(", ")}.`);
  }
  // Auto-Start bei Streamstart: Status unter dem Schalter
  const sa = s.stream_auto || {};
  setText("set-stream-status", !(sa.start || sa.stop) ? ""
    : sa.error ? ` Twitch nicht erreichbar: ${sa.error}`
    : sa.stop_in != null ? ` Stream ist offline – Tally stoppt in ${Math.ceil(sa.stop_in / 60)} Min.`
    : sa.live === true ? " Gerade: live." : sa.live === false ? " Gerade: offline." : "");
  const needsReauth = s.status && s.status.chat && !s.status.chat_scope;
  $("scope-warn").classList.toggle("hidden", !needsReauth);

  // Einstellungen vorbefüllen (nur initial, nicht bei jedem Tick überschreiben).
  if (!window._settingsInit) {
    _prefilling = true;
    $("set-score").value = (s.matching && s.matching.min_match_score) || 80;
    $("set-manual-user").value = s.manual_vote_user || "Dashboard";
    $("set-autostart").checked = !!s.autostart_bot;
    $("set-stream-start").checked = !!sa.start;
    $("set-stream-stop").checked = !!sa.stop;
    $("set-refund").checked = s.refund_unmatched !== false;
    $("set-commands").checked = s.chat_commands !== false;
    $("set-update").checked = s.update_check !== false;
    $("set-milestones").checked = s.milestones !== false;
    const rv = s.random_vote || {};
    for (const [id, val] of [["set-random-min", rv.min || 1], ["set-random-max", rv.max || 20],
                             ["set-random-curve", rv.curve || "medium"]]) {
      $(id).value = val;
      $(id).dispatchEvent(new Event("change"));  // Plus/Minus-Knöpfe bzw. Auswahl nachziehen
    }
    renderRandomOdds();
    $("set-model").value = (s.openai && s.openai.model) || "gpt-6-luna";
    $("key-set-label").textContent = s.openai && s.openai.api_key_set ? "(gesetzt)" : "(nicht gesetzt)";
    window._settingsInit = true;
    _prefilling = false;
  }
}

async function toggleBot() {
  const btn = $("btn-toggle");
  btn.disabled = true;
  _toggleBusy = true;
  if (!running) setToggleLabel("starting");
  try {
    await api(running ? "/api/bot/stop" : "/api/bot/start", "POST");
  } catch (e) { showAlert(e.message, running ? "Bot konnte nicht gestoppt werden" : "Bot konnte nicht starten"); }
  _toggleBusy = false;
  btn.disabled = false;
}

// --- Sessionverlauf (Liniendiagramm) ---
let _tlBusy = false;
async function loadTimeline() {
  if (_tlBusy) return;
  _tlBusy = true;
  try {
    const d = await api("/api/dashboard/timeline");
    renderLineChart($("chart-line"), d);
    renderLineLegend(d);
  } catch (e) { /* Verlauf ist Zusatz */ }
  _tlBusy = false;
}
// Läuft eine Session, wächst die Zeitachse auch ohne neue Votes weiter.
setInterval(() => { if (!document.hidden && !$("chart-line").closest(".view").hidden) loadTimeline(); }, 60000);

function renderLineLegend(d) {
  _tlData = d;
  const s = d.session, c = d.compare;
  const step = Math.round(d.step / 60);
  setText("line-sub", `Votes je ${step} Minuten`);
  const badge = $("hero-cmp");
  // Vergleich nur, solange die laufende Session gemeint ist (sonst passt die große Zahl nicht dazu)
  if (s && d.live && c.sessions && c.avg_points) {
    const pct = Math.round((s.points - c.avg_points) / c.avg_points * 100);
    badge.className = `lg-badge ${pct >= 0 ? "up" : "down"}`;
    badge.textContent = `${pct >= 0 ? "+" : "−"}${Math.abs(pct)} %`;
    badge.title = `Im Vergleich zum Durchschnitt der letzten ${c.sessions === 1 ? "Session" : `${c.sessions} Sessions`} (${fmtNum(c.avg_points)} Votes)`;
  } else badge.className = "lg-badge hidden";
  $("line-legend").innerHTML = !s ? "" :
    `<span class="lg-item"><span class="lg-key own"></span>${d.live ? "Diese Session" : "Letzte Session"}</span>`
    + (c.sessions ? `<span class="lg-item"><span class="lg-key cmp"></span>Ø ${c.sessions === 1 ? "letzte Session" : `letzte ${c.sessions} Sessions`}</span>` : "");
  renderHeroState();
}

// --- Letzte Votes (kompakt fürs Dashboard) ---
function renderDashRecent(votes) {
  const list = votes.filter(v => !v.undone).slice(0, 8);
  const el = $("dash-recent");
  el.dataset.chart = "recent";
  el._redraw = () => renderDashRecent(votes);
  const intro = _intro(el);
  // Neuer Vote oben: die Zeile gleitet herein und leuchtet kurz auf
  const fresh = !intro && list.length && el._topId && list[0].id !== el._topId;
  el._topId = list.length ? list[0].id : null;
  if (!list.length) { el.innerHTML = emptyArt("table", "Noch keine Votes in dieser Session.", "Jede Einlösung erscheint hier sofort mit Uhrzeit."); return; }
  el.classList.toggle("intro", intro);
  el.innerHTML = list.map((v, i) => {
    const w = Number(v.weight || v.added || 0);
    const tier = w >= 25 ? "hi" : w >= 10 ? "mid" : "lo";
    return `<div class="dr-row${fresh && i === 0 ? " fresh" : ""}" style="--i:${i}"><span class="dr-time">${esc(String(v.time || "").slice(0, 5))}</span>
      <span class="dr-text"><b>${esc(v.user)}</b> <span class="dr-for">für</span> ${esc(v.game)}</span>
      <span class="dr-pts ${tier}">+${fmtNum(w)}</span></div>`;
  }).join("");
}

// --- Top-Spiele-Chart (Gesamt, aus dem Sheet) ---
// fresh=true liest direkt aus dem Sheet (Aktualisieren-Knopf), sonst darf der
// Server einen wenige Sekunden alten Stand liefern.
async function loadStandings(fresh = false) {
  try {
    const { standings, issues } = await api("/api/sheets/standings" + (fresh ? "?fresh=1" : ""));
    renderIssues(issues);
    _kpi.standings = standings || [];
    fillPlayedSelect();
    renderKpis();
    if (!changed("standings", standings)) return;  // unverändert -> nichts neu zeichnen
    renderTopGames($("chart-top"), standings);
    const voted = (standings || []).filter(s => Number(s.votes) > 0);
    renderFoot($("foot-top"), voted.length ? [
      [voted.reduce((a, s) => a + Number(s.votes), 0), "Votes gesamt"],
      [voted.length, "Spiele mit Votes"],
    ] : []);
    renderQuickPicks(voted.slice(0, 6));
  } catch (e) {
    delete _lastData.standings;  // nach einem Fehler beim nächsten Erfolg wieder zeichnen
    renderFoot($("foot-top"), []);
    $("chart-top").classList.remove("bars");
    $("chart-top").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

// --- Datenprüfung des Sheets ---
// Zeigt Auffälligkeiten (Namen ohne Buchstaben, Dubletten, Votes als Text).
// Bereinigen entfernt nur Zeilen ohne gültigen Namen UND ohne Votes.
function renderIssues(issues) {
  issues = issues || [];
  $("sheet-issues").classList.toggle("hidden", !issues.length);
  $("sheet-issues-list").innerHTML = issues.map(i => `<li>${esc(i.message)}</li>`).join("");
  const fixable = issues.reduce((a, i) => a + (i.fixable || 0), 0);
  const btn = $("btn-cleanup");
  btn.classList.toggle("hidden", !fixable);
  btn.textContent = `${fixable} leere Zeile${fixable === 1 ? "" : "n"} entfernen`;
}

async function cleanupSheet() {
  const btn = $("btn-cleanup");
  if (!await askConfirm({ title: "Sheet bereinigen?",
    text: "Zeilen ohne gültigen Spielnamen und ohne Votes werden aus dem Google Sheet entfernt.\n\nZeilen mit Votes bleiben stehen.",
    ok: "Bereinigen" })) return;
  btn.disabled = true;
  try {
    const res = await api("/api/sheets/cleanup", "POST");
    renderIssues(res.issues);
    loadStandings();
  } catch (e) { showAlert(e.message, "Bereinigen fehlgeschlagen"); }
  btn.disabled = false;
}

async function resetStats() {
  if (!await askConfirm({ title: "Session zurücksetzen?",
    text: "Session-Votes, Verteilung und Zähler beginnen wieder bei null. Die Votes im Sheet bleiben unverändert.",
    ok: "Zurücksetzen", danger: true })) return;
  try { await api("/api/stats/reset", "POST"); } catch (e) { showAlert(e.message, "Zurücksetzen fehlgeschlagen"); }
}

// --- Manueller Vote ---
// Schnellauswahl: Klick auf ein Top-Spiel trägt den Namen ins Feld ein.
function renderQuickPicks(games) {
  const wrap = $("mv-quick");
  wrap.innerHTML = games.length ? games.map(g => `
    <button type="button" class="qp" data-name="${esc(g.name)}" title="${esc(g.name)} in das Feld übernehmen">
      <span class="qp-rank">${esc(g.rank)}</span><span class="qp-name">${esc(g.name)}</span><span class="qp-votes">${fmtNum(g.votes)}</span>
    </button>`).join("") : '<div class="empty">Noch keine Spiele mit Votes.</div>';
}
$("mv-quick").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-name]");
  if (!b) return;
  $("mv-game").value = b.dataset.name;
  $("mv-game").focus();
});

async function manualVote() {
  const game = $("mv-game").value.trim();
  const count = Number($("mv-count").value) || 1;
  if (!game) return showMsg("msg-mv", "Spielname fehlt.", "err");
  try {
    await api("/api/vote/manual", "POST", { game, count });
    showMsg("msg-mv", `Vote für "${game}" (+${count}) eingereiht.`, "ok");
    $("mv-game").value = "";
    setTimeout(loadStandings, 2500); // nach Verarbeitung Ranking aktualisieren
  } catch (e) { showMsg("msg-mv", e.message, "err"); }
}

// --- Neues Spiel ins Sheet aufnehmen ---
async function addGame() {
  const input = $("ng-name"), btn = $("btn-add-game");
  const name = input.value.trim();
  if (!name) return showMsg("msg-ng", "Spielname fehlt.", "err");
  btn.disabled = true;
  showMsg("msg-ng", "Wird eingetragen…", "info");
  try {
    const system = $("ng-system"), notes = $("ng-notes");
    const res = await api("/api/sheets/games", "POST", { name, system: system.value, notes: notes.value.trim() });
    showMsg("msg-ng", `"${res.added[0]}" wurde ins Sheet aufgenommen.`, "ok");
    // Kam der Name aus "Nicht erkannt": Schreibweise gleich dem neuen Spiel zuordnen.
    if (_pendingUnmatched) {
      const key = _pendingUnmatched;
      _pendingUnmatched = null;
      await assignUnmatched(key, res.added[0]);
    }
    input.value = "";
    notes.value = "";
    system.value = "";
    system.dispatchEvent(new Event("change"));  // Anzeige des Auswahlfelds nachziehen
    loadStandings();  // Rangliste und Kennzahlen nachziehen
  } catch (e) { showMsg("msg-ng", e.message, "err"); }
  btn.disabled = false;
  input.focus();
}

// --- Letzte Votes: Umbuchen / Rückgängig ---
function gameNames() {
  return (_kpi.standings || []).map(s => s.name).sort((a, b) => a.localeCompare(b, "de"));
}

function renderRecent(votes) {
  const active = votes.filter(v => !v.undone).length;
  setText("rec-count", votes.length ? String(active) : "");
  const list = $("rec-list");
  if (!votes.length) { list.innerHTML = '<div class="empty">Noch keine Votes in dieser Session.</div>'; return; }
  list.innerHTML = votes.map(v => {
    const state = v.undone
      ? (v.moved_to ? `<span class="tag refund">→ ${esc(v.moved_to)}</span>` : '<span class="tag">rückgängig</span>')
      : `<span class="rec-actions">
           <button class="small secondary" data-act="move">Umbuchen</button>
           <button class="small ghost" data-act="undo">Rückgängig</button>
         </span>`;
    return `<div class="rec-item${v.undone ? " undone" : ""}" data-id="${esc(v.id || "")}">
      <span class="rec-time">${esc(v.time)}</span>
      <span class="rec-main"><b>${esc(v.user)}</b> → <span class="rec-game" title="${esc(v.game)}">${esc(v.game)}</span></span>
      <span class="rec-pts">+${v.weight ?? v.added}</span>
      <span class="rec-rew">${esc(v.reward || "")}</span>
      ${state}
    </div>`;
  }).join("");
}

$("rec-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const item = btn.closest(".rec-item"), id = item.dataset.id;
  const game = item.querySelector(".rec-game").title;
  if (btn.dataset.act === "undo") {
    if (!await askConfirm({ title: "Vote zurücknehmen?",
      text: `Die Punkte für „${game}“ werden im Sheet wieder abgezogen. Die Kanalpunkte bekommt der Zuschauer nicht zurück.`,
      ok: "Zurücknehmen", danger: true })) return;
    await undoVote(id, null);
  } else if (btn.dataset.act === "move") {
    // Auswahl einblenden: Spiel wählen, dann bestätigen.
    const opts = gameNames().filter(n => n !== game).map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
    item.querySelector(".rec-actions").outerHTML = `<span class="rec-move">
        <span class="unm-select"><select aria-label="Neues Spiel">${opts}</select></span>
        <button class="small" data-act="move-ok">Umbuchen</button>
        <button class="small ghost" data-act="move-cancel">Abbrechen</button></span>`;
  } else if (btn.dataset.act === "move-ok") {
    if (btn.disabled) return;
    item.querySelectorAll("button").forEach(b => (b.disabled = true));
    await undoVote(id, item.querySelector("select").value);
    item.querySelectorAll("button").forEach(b => (b.disabled = false));
  } else if (btn.dataset.act === "move-cancel") {
    delete _lastData.recent;
    renderRecent((_kpi.status && _kpi.status.bot && _kpi.status.bot.recent_votes) || []);
  }
});

async function undoVote(id, rebookTo) {
  try {
    const res = await api(`/api/votes/${encodeURIComponent(id)}/undo`, "POST", rebookTo ? { rebook_to: rebookTo } : {});
    showMsg("msg-rec", res.moved_to
      ? `${res.points} Punkte von "${res.undone}" auf "${res.moved_to}" umgebucht (jetzt Platz #${res.rank}).`
      : `${res.points} Punkte bei "${res.undone}" zurückgenommen.`, "ok");
    loadStandings(true);
  } catch (e) { showMsg("msg-rec", e.message, "err"); }
}

// --- Vote-Event ---
let _event = null;
function renderEvent() {
  const ev = _event, left = ev ? Math.max(0, ev.ends_at - Date.now() / 1000) : 0;
  const live = !!ev && left > 0;
  $("event-idle").classList.toggle("hidden", live);
  $("event-live").classList.toggle("hidden", !live);
  $("event-pill").classList.toggle("hidden", !live);
  if (!live) return;
  const mm = Math.floor(left / 60), ss = String(Math.floor(left % 60)).padStart(2, "0");
  setText("ev-left", `${mm}:${ss}`);
  setText("ev-mult-live", `×${ev.multiplier}`);
  setText("event-pill", `🔥 ×${ev.multiplier} · ${mm}:${ss}`);
}
setInterval(renderEvent, 1000);

async function startEvent() {
  try {
    const r = await api("/api/event/start", "POST", { multiplier: Number($("ev-mult").value), minutes: Number($("ev-min").value) });
    _event = r.event; renderEvent();
    showMsg("msg-ev", "Event läuft und wurde im Chat angekündigt.", "ok");
  } catch (e) { showMsg("msg-ev", e.message, "err"); }
}

async function stopEvent() {
  if (!await askConfirm({ title: "Vote-Event beenden?", text: "Ab sofort zählen Votes wieder einfach. Das Ende wird im Chat angekündigt.", ok: "Event beenden", danger: true })) return;
  try { await api("/api/event/stop", "POST", {}); _event = null; renderEvent(); showMsg("msg-ev", "Event beendet.", "ok"); }
  catch (e) { showMsg("msg-ev", e.message, "err"); }
}

// --- Spiel gespielt ---
function fillPlayedSelect() {
  const sel = $("pl-game"), cur = sel.value;
  const st = _kpi.standings || [];
  const sig = st.map(s => s.name).join("|");
  if (sel.dataset.sig === sig) return;
  sel.dataset.sig = sig;
  sel.innerHTML = st.length
    ? st.map(s => `<option value="${esc(s.name)}">#${s.rank} · ${esc(s.name)}</option>`).join("")
    : '<option value="">Keine Spiele geladen</option>';
  if (cur && st.some(s => s.name === cur)) sel.value = cur;
  sel.dispatchEvent(new Event("change"));
}

async function loadPlayed() {
  try {
    const { played } = await api("/api/played");
    $("pl-list").innerHTML = (played || []).length ? `<h3 class="sec-title">Zuletzt gespielt</h3><div class="surface">` + played.slice(0, 8).map(p => `
      <div class="pl-item" data-game="${esc(p.game)}">
        <span class="pl-main"><b>${esc(p.game)}</b>${(() => { const info = [p.date, p.rank ? `Platz #${p.rank}` : "", p.votes ? `${fmtNum(p.votes)} Votes` : ""].filter(Boolean).join(" · "); return info ? `<small>${esc(info)}</small>` : ""; })()}</span>
        <button class="small ghost" data-act="restore" title="Mit seinen Votes zurück in die Abstimmung">Zurückholen</button>
      </div>`).join("") + "</div>" : "";
  } catch (e) { $("pl-list").innerHTML = ""; }
}

async function markPlayed() {
  const game = $("pl-game").value;
  if (!game) return;
  if (!await askConfirm({ title: `„${game}“ als gespielt markieren?`,
    text: "Das Spiel verschwindet aus der Abstimmung und wird in die Hall of Fame eingetragen. Zurückholen ist jederzeit möglich.",
    ok: "Als gespielt markieren" })) return;
  const btn = $("btn-played");
  btn.disabled = true;
  try {
    const r = await api("/api/played", "POST", { game, announce: $("pl-announce").checked });
    showMsg("msg-pl", `"${r.game}" ist raus (war Platz #${r.rank} mit ${fmtNum(r.votes)} Votes).` + (r.new_leader ? ` Neuer Spitzenreiter: ${r.new_leader}.` : ""), "ok");
    loadStandings(true); loadPlayed(); loadBackups();
  } catch (e) { showMsg("msg-pl", e.message, "err"); }
  btn.disabled = false;
}

$("pl-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act=restore]");
  if (!btn) return;
  const game = btn.closest(".pl-item").dataset.game;
  if (!await askConfirm({ title: "Zurück in die Abstimmung?", text: `„${game}“ kommt mit seinen Votes zurück in die Voting-Liste.`, ok: "Zurückholen" })) return;
  try {
    const r = await api("/api/played/restore", "POST", { game });
    showMsg("msg-pl", `"${r.game}" ist zurück (Platz #${r.rank}).`, "ok");
    loadStandings(true); loadPlayed(); loadBackups();
  } catch (e) { showMsg("msg-pl", e.message, "err"); }
});

// --- Sheet-Sicherungen ---
async function loadBackups() {
  try {
    const { backups } = await api("/api/backups");
    _backups = backups || [];
    const list = _bkAll ? _backups : _backups.slice(0, BK_SHORT);
    $("bk-list").innerHTML = list.length ? list.map(b => {
      const d = new Date(b.created * 1000);
      const when = d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" }) + " " +
        d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
      return `<div class="bk-item" data-name="${esc(b.name)}">
        <span class="bk-main"><b>${esc(when)}</b><small>${esc(b.label)} · ${fmtNum(b.games)} Spiele · ${fmtNum(b.votes)} Votes</small></span>
        <button class="small ghost" data-act="restore">Wiederherstellen</button>
      </div>`;
    }).join("") + (_backups.length > BK_SHORT
      ? `<button type="button" class="li-more" data-act="more">${_bkAll ? "Weniger anzeigen" : `Alle ${_backups.length} Sicherungen anzeigen`}</button>` : "")
      : '<p class="muted" style="font-size:.84rem">Noch keine Sicherung. Die erste entsteht beim ersten Vote des Tages.</p>';
  } catch (e) { $("bk-list").innerHTML = ""; }
}
const BK_SHORT = 5;
let _backups = [], _bkAll = false;

$("bk-list").addEventListener("click", async (ev) => {
  if (ev.target.closest("button[data-act=more]")) { _bkAll = !_bkAll; return loadBackups(); }
  const btn = ev.target.closest("button[data-act=restore]");
  if (!btn) return;
  const item = btn.closest(".bk-item"), when = item.querySelector("b").textContent;
  if (!await askConfirm({ title: `Sheet auf den Stand vom ${when} zurücksetzen?`,
    text: "Alle Votes und Spiele seitdem gehen verloren.\n\nDer aktuelle Stand wird vorher gesichert, du kannst also zurück.",
    ok: "Wiederherstellen", danger: true })) return;
  btn.disabled = true;
  try {
    const r = await api(`/api/backups/${encodeURIComponent(item.dataset.name)}/restore`, "POST");
    showMsg("msg-bk", `Wiederhergestellt: ${fmtNum(r.games)} Spiele, ${fmtNum(r.votes)} Votes.`, "ok");
    loadStandings(true); loadBackups();
  } catch (e) { showMsg("msg-bk", e.message, "err"); }
  btn.disabled = false;
});

async function backupNow() {
  const btn = $("btn-backup");
  btn.disabled = true;
  try { await api("/api/backups", "POST"); showMsg("msg-bk", "Sheet gesichert.", "ok"); loadBackups(); }
  catch (e) { showMsg("msg-bk", e.message, "err"); }
  btn.disabled = false;
}

// --- Session-Verlauf ---
let _sessions = [], _openSession = null;
async function loadSessions() {
  try {
    const data = await api("/api/sessions");
    _sessions = data.sessions || [];
    renderSessions();
  } catch (e) { /* Verlauf ist Zusatz, Fehler nicht aufdrängen */ }
}

function fmtDuration(a, b) {
  const min = Math.max(0, Math.round(((b || a) - a) / 60));
  return min < 60 ? `${min} Min.` : `${Math.floor(min / 60)} Std. ${String(min % 60).padStart(2, "0")} Min.`;
}

// Zeitraum im Verlauf: 30 Tage, 3 Monate, 12 Monate oder alles (bleibt gespeichert)
const HIS_RANGES = { 30: "in den letzten 30 Tagen", 90: "in den letzten 3 Monaten", 365: "in den letzten 12 Monaten", all: "insgesamt" };
const HIS_SHORT = 12;
let _hisRange = (() => { try { return localStorage.getItem("tally-his-range") || "90"; } catch (e) { return "90"; } })();
if (!(_hisRange in HIS_RANGES)) _hisRange = "90";
let _hisAll = false;
$("his-range").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-r]");
  if (!b || b.dataset.r === _hisRange) return;
  _hisRange = b.dataset.r;
  _hisAll = false;
  try { localStorage.setItem("tally-his-range", _hisRange); } catch (e) { /* egal */ }
  renderSessions();
});
$("btn-his-more").addEventListener("click", () => { _hisAll = !_hisAll; renderSessions(); });

function sessionsInRange() {
  if (_hisRange === "all") return _sessions;
  const from = Date.now() / 1000 - Number(_hisRange) * 86400;
  // Die laufende Session gehört immer dazu
  return _sessions.filter(x => x.live || (x.started_at || 0) >= from);
}

function renderSessions() {
  $("his-range").querySelectorAll("button").forEach(b => b.classList.toggle("active", b.dataset.r === _hisRange));
  const s = sessionsInRange();
  const range = HIS_RANGES[_hisRange];
  if (s.length) {
    const avg = Math.round(s.reduce((a, x) => a + x.points, 0) / s.length);
    const sum = s.reduce((a, x) => a + x.points, 0);
    $("his-sub").innerHTML = `<b>${fmtNum(s.length)}</b> Session${s.length === 1 ? "" : "s"} ${esc(range)} · <b>${fmtNum(sum)}</b> Votes · Ø <b>${fmtNum(avg)}</b> je Session`;
  } else {
    $("his-sub").textContent = _sessions.length ? `Keine Sessions ${range}.` : "";
  }
  renderSessionChart($("his-chart"), s, (id) => toggleSession(id), _sessions.length && !s.length
    ? ["Keine Sessions in diesem Zeitraum.", "Wähle oben einen längeren Zeitraum."] : null);
  // Ohne Sessions zeigt das Diagramm schon den leeren Zustand: Liste samt Überschrift ausblenden
  $("his-list-title").classList.toggle("hidden", !s.length);
  $("his-list-wrap").classList.toggle("hidden", !s.length);
  const more = s.length > HIS_SHORT;
  $("his-more").classList.toggle("hidden", !more);
  if (more) setText("btn-his-more", _hisAll ? "Weniger anzeigen" : `Alle ${fmtNum(s.length)} Sessions anzeigen`);
  $("his-list").innerHTML = (_hisAll ? s : s.slice(0, HIS_SHORT)).map(x => {
    const d = new Date(x.started_at * 1000);
    const date = d.toLocaleDateString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" });
    const t0 = d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
    const t1 = new Date((x.ended_at || x.started_at) * 1000).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
    return `<div class="his-item${_openSession === x.id ? " open" : ""}" data-id="${esc(x.id)}">
      <button type="button" class="his-row" data-act="open" aria-expanded="${_openSession === x.id}">
        <span class="his-date">${esc(date)}${x.live ? ' <span class="tag refund">Aktiv</span>' : ""}<small>${t0}–${t1} · ${fmtDuration(x.started_at, x.ended_at)}</small></span>
        <span class="his-num"><b>${fmtNum(x.points)}</b><small>Votes</small></span>
        <span class="his-num"><b>${fmtNum(x.voters)}</b><small>Voter</small></span>
        <span class="his-top">${x.top_game ? rankMark(1) + `<span>${esc(x.top_game)}</span>` : ""}</span>
      </button>
      <div class="his-detail" id="his-d-${esc(x.id)}"></div>
    </div>`;
  }).join("");
  if (_openSession) toggleSession(_openSession, true);
}

$("his-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-act]");
  if (!btn) return;
  const id = btn.closest(".his-item").dataset.id;
  if (btn.dataset.act === "open") toggleSession(id);
  else if (btn.dataset.act === "delete") {
    if (!await askConfirm({ title: "Session löschen?", text: "Die Session verschwindet aus dem Verlauf. Die Votes im Sheet bleiben unverändert.", ok: "Löschen", danger: true })) return;
    await api(`/api/sessions/${encodeURIComponent(id)}`, "DELETE");
    if (_openSession === id) _openSession = null;
    loadSessions();
  }
});

async function toggleSession(id, keep = false) {
  const box = document.getElementById("his-d-" + id);
  if (!box) return;
  if (_openSession === id && !keep) {
    _openSession = null;
    box.closest(".his-item").classList.remove("open");
    box.innerHTML = "";
    return;
  }
  document.querySelectorAll(".his-item.open").forEach(n => { if (n.dataset.id !== id) { n.classList.remove("open"); n.querySelector(".his-detail").innerHTML = ""; } });
  _openSession = id;
  box.closest(".his-item").classList.add("open");
  try {
    const s = await api(`/api/sessions/${encodeURIComponent(id)}`);
    const games = Object.entries(s.by_game || {}).sort((a, b) => b[1] - a[1]).slice(0, 5);
    const rewards = Object.entries(s.by_reward || {}).sort((a, b) => b[1] - a[1]);
    box.innerHTML = `<div class="his-cols">
        <div><h4>Top-Spiele</h4>${games.map(([g, p], i) => `<div class="his-line">${rankMark(i + 1)}<span class="hl-n">${esc(g)}</span><b>${fmtNum(p)}</b></div>`).join("") || '<p class="muted">–</p>'}</div>
        <div><h4>Top-Voter</h4>${(s.top_voters || []).slice(0, 5).map((v, i) => `<div class="his-line">${rankMark(i + 1)}<span class="hl-n">${esc(v.user)}</span><b>${fmtNum(v.weight)}</b></div>`).join("") || '<p class="muted">–</p>'}</div>
        <div><h4>Belohnungen</h4>${rewards.map(([r, n]) => `<div class="his-line"><span class="hl-n">${esc(r)}</span><b>${fmtNum(n)}×</b></div>`).join("") || '<p class="muted">–</p>'}</div>
      </div>
      <div class="row"><button class="small ghost" data-act="delete">Session löschen</button></div>`;
  } catch (e) { box.innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}

// --- Updates ---
// Hinweis auf eine neuere Version. "Später" blendet ihn bis zur nächsten
// Version aus (im Browser gespeichert).
let _update = null;
function renderUpdate(u) {
  _update = u;
  const checked = u.checked_at ? " · zuletzt geprüft " + fmtTime(u.checked_at) : "";
  setText("upd-info", `installiert: ${u.current}` + (u.available ? ` · neu: ${u.latest}` : "") + checked
    + (u.error ? " · Prüfung nicht möglich" : ""));
  const dismissed = localStorage.getItem("tally-update-dismissed") === u.latest;
  $("update-banner").classList.toggle("hidden", !u.available || dismissed);
  $("nav-settings").classList.toggle("hidden", !u.available);
  if (!u.available) return;
  setText("upd-title", `Tally ${u.latest} ist verfügbar`);
  const inst = u.install || {};
  const busy = ["download", "verify", "starting"].includes(inst.phase);
  setText("upd-sub", inst.phase === "download" ? `· wird geladen … ${Math.round((inst.progress || 0) * 100)} %`
    : inst.phase === "verify" ? "· Prüfsumme wird geprüft …"
    : inst.phase === "starting" ? "· Setup startet …"
    : inst.phase === "error" ? `· Update fehlgeschlagen: ${inst.error}`
    : `· du nutzt ${u.current}`);
  $("upd-install").classList.toggle("hidden", !u.can_install);
  $("upd-install").disabled = busy;
  $("upd-link").href = u.url;
  $("upd-notes").innerHTML = renderNotes(u.notes);
  $("upd-toggle").classList.toggle("hidden", !u.notes);
}

// Release-Notes (Markdown) stark vereinfacht und sicher anzeigen:
// Überschriften, Listenpunkte, **fett**, *kursiv* und `Code`, alles andere als Text.
function renderNotes(md) {
  const inline = (t) => esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>").replace(/(^|[^*])\*([^*\s][^*]*)\*(?!\*)/g, "$1<i>$2</i>");
  let html = "", inList = false;
  for (const raw of String(md || "").split(/\r?\n/)) {
    const line = raw.trim();
    const item = line.match(/^[-*]\s+(.*)$/) || line.match(/^\d+\.\s+(.*)$/);
    if (item) { if (!inList) { html += "<ul>"; inList = true; } html += `<li>${inline(item[1])}</li>`; continue; }
    if (inList) { html += "</ul>"; inList = false; }
    const h = line.match(/^#{1,6}\s+(.*)$/);
    if (h) html += `<h4>${inline(h[1])}</h4>`;
    else if (line) html += `<p>${inline(line)}</p>`;
  }
  return html + (inList ? "</ul>" : "");
}

// --- Ein-Klick-Update (installierte Windows-Version) ---
// Tally lädt das Setup, prüft die Prüfsumme, startet es still und beendet sich.
// Das Setup startet Tally danach neu; die Seite lädt dann von selbst neu.
let _updatingFrom = null;
async function installUpdate() {
  if (!_update) return;
  if (!await askConfirm({ title: `Tally ${_update.latest} jetzt installieren?`,
    text: "Tally lädt das Setup von GitHub, prüft es und startet danach neu. Das dauert etwa eine Minute.\n\n"
      + "Der Bot wird dabei gestoppt, die Session-Statistik beginnt neu. Einstellungen bleiben erhalten.",
    ok: "Jetzt aktualisieren" })) return;
  try {
    _updatingFrom = _update.current;
    renderUpdate(await api("/api/update/install", "POST"));
    pollUpdate();
  } catch (e) { _updatingFrom = null; showAlert(e.message, "Update fehlgeschlagen"); }
}

async function pollUpdate() {
  let u;
  try { u = await api("/api/update"); }
  catch (e) {
    // Tally ist gerade weg (Setup läuft) -> warten und erneut fragen.
    showUpdateOverlay("Das Setup ersetzt die Programmdateien …");
    return setTimeout(pollUpdate, 2000);
  }
  if (_updatingFrom && u.current !== _updatingFrom) {
    showUpdateOverlay(`Fertig: Tally ${u.current} läuft. Seite wird neu geladen …`);
    return setTimeout(() => location.reload(), 800);
  }
  renderUpdate(u);
  const phase = (u.install || {}).phase;
  if (phase === "error") { _updatingFrom = null; return; }
  if (phase === "starting") showUpdateOverlay("Tally beendet sich, das Setup übernimmt …");
  setTimeout(pollUpdate, phase === "download" || phase === "verify" ? 700 : 2000);
}

// --- Tally beenden (Windows-Version ohne Konsolenfenster) ---
// Wie Tally wieder gestartet wird, hängt davon ab, wie es läuft.
let _runMode = { background: false, service: false, mac: false };
function restartHint() {
  if (_runMode.background && _runMode.mac) return "Wieder starten mit einem Doppelklick auf Tally im Programme-Ordner.";
  if (_runMode.background) return "Wieder starten über das Startmenü oder die Desktop-Verknüpfung.";
  if (_runMode.service) return "Tally läuft als Dienst. Wieder starten mit: systemctl --user start votebot";
  return "Wieder starten mit: python run.py";
}

async function quitTally() {
  if (!await askConfirm({ title: "Tally beenden?",
    text: `Das Dashboard schließt sich, der Bot stoppt und Votes werden nicht mehr gezählt.\n\n${restartHint()}`,
    ok: "Tally beenden", danger: true })) return;
  try {
    await api("/api/app/quit", "POST");
    _quitting = true;
    $("upd-overlay").classList.remove("hidden");
    setText("uo-title", "Tally wurde beendet");
    setText("uo-text", `${restartHint()} Dieses Fenster kann geschlossen werden.`);
    document.querySelector(".uo-bar").classList.add("hidden");
  } catch (e) { showAlert(e.message, "Tally konnte nicht beendet werden"); }
}
let _quitting = false;

function showUpdateOverlay(text) {
  $("upd-overlay").classList.remove("hidden");
  setText("uo-text", text);
}

function toggleUpdateNotes() {
  const open = $("upd-notes").classList.toggle("hidden") === false;
  setText("upd-toggle", open ? "Weniger" : "Was ist neu?");
}

function dismissUpdate() {
  if (_update) localStorage.setItem("tally-update-dismissed", _update.latest);
  $("update-banner").classList.add("hidden");
}

async function checkUpdate() {
  const btn = $("btn-upd-check");
  btn.disabled = true;
  try {
    const u = await api("/api/update/check", "POST");
    localStorage.removeItem("tally-update-dismissed");  // bewusst geprüft -> Hinweis wieder zeigen
    renderUpdate(u);
    showMsg("msg-settings", u.error ? `Prüfung nicht möglich: ${u.error}`
      : (u.available ? `Tally ${u.latest} ist verfügbar.` : `Du hast die neueste Version (${u.current}).`),
      u.error ? "err" : "ok");
  } catch (e) { showMsg("msg-settings", e.message, "err"); }
  btn.disabled = false;
}

// --- Nicht erkannte Eingaben ---
let _pendingUnmatched = null;   // Schreibweise, die gerade als neues Spiel angelegt wird
let _unmGames = [];

async function loadUnmatched() {
  try {
    const data = await api("/api/unmatched");
    _unmGames = data.games || [];
    renderUnmatched(data);
  } catch (e) { showMsg("msg-unm", e.message, "err"); }
}

function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000), today = new Date();
  const time = d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === today.toDateString() ? time : d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" }) + " " + time;
}

function renderUnmatched(data) {
  const groups = data.groups || [];
  const total = groups.reduce((a, g) => a + g.count, 0);
  _unmGroups = groups.length;
  updateVotesBadge();
  setText("unm-count", total ? String(total) : "");
  const list = $("unm-list");
  if (!groups.length) {
    list.innerHTML = '<div class="surface"><div class="empty">Alles erkannt. Hier landen Eingaben, zu denen kein Spiel passt.</div></div>';
  } else {
    list.innerHTML = groups.map(g => {
      const sugg = g.suggestions || [];
      const rest = _unmGames.filter(n => !sugg.includes(n));
      const opts = (sugg.length ? `<optgroup label="Vorschläge">${sugg.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("")}</optgroup>` : "")
        + `<optgroup label="Alle Spiele">${rest.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("")}</optgroup>`;
      const who = g.users.length ? esc(g.users.slice(0, 3).join(", ")) + (g.users.length > 3 ? ` +${g.users.length - 3}` : "") : (g.legacy ? "ältere Eingabe" : "Dashboard");
      const status = g.open_weight
        ? `<span class="tag open" title="Punkte wurden nicht erstattet. Beim Zuordnen zählen diese Votes nachträglich.">+${g.open_weight} Vote${g.open_weight === 1 ? "" : "s"} offen</span>`
        : `<span class="tag refund" title="Die Kanalpunkte wurden zurückgegeben. Zuordnen zählt keine Votes nach.">Punkte erstattet</span>`;
      return `<div class="unm-item" data-key="${esc(g.key)}">
        <div class="unm-head">
          <span class="unm-input" title="${esc(g.input)}">„${esc(g.input)}“</span>
          ${g.count > 1 ? `<span class="unm-n">${g.count}×</span>` : ""}
          ${status}
        </div>
        <div class="unm-meta">${who}${g.last ? " · " + fmtTime(g.last) : ""}</div>
        <div class="unm-actions">
          <div class="unm-select"><select aria-label="Spiel zum Zuordnen">${opts}</select></div>
          <button class="small" data-act="assign">Zuordnen</button>
          <button class="small secondary" data-act="add">Als Spiel aufnehmen</button>
          <button class="small ghost" data-act="dismiss" title="Eintrag löschen">Verwerfen</button>
        </div>
      </div>`;
    }).join("");
  }
  const aliases = data.aliases || [];
  $("alias-wrap").classList.toggle("hidden", !aliases.length);
  $("alias-list").innerHTML = aliases.map(a => `
    <span class="alias${a.missing ? " missing" : ""}" title="${a.missing ? "Spiel steht nicht mehr im Sheet" : ""}">
      <span class="ak">${esc(a.key)}</span><span class="aa">→</span><span class="ag">${esc(a.game)}</span>
      <button type="button" class="ax" data-alias="${esc(a.key)}" title="Schreibweise vergessen" aria-label="Schreibweise vergessen">×</button>
    </span>`).join("");
}

async function assignUnmatched(key, game) {
  try {
    const res = await api("/api/unmatched/assign", "POST", { key, game });
    showMsg("msg-unm", `„${key}“ zählt künftig für "${game}".` + (res.counted ? ` ${res.counted} offene Vote(s) nachgetragen.` : ""), "ok");
    loadUnmatched();
    if (res.counted) loadStandings(true);
  } catch (e) { showMsg("msg-unm", e.message, "err"); }
}

$("unm-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const item = btn.closest(".unm-item"), key = item.dataset.key;
  const input = item.querySelector(".unm-input").title;
  if (btn.dataset.act === "assign") {
    const game = item.querySelector("select").value;
    if (!game) return showMsg("msg-unm", "Bitte ein Spiel auswählen.", "err");
    btn.disabled = true;
    await assignUnmatched(key, game);
    btn.disabled = false;
  } else if (btn.dataset.act === "add") {
    // Formular "Neues Spiel aufnehmen" vorbefüllen; nach dem Hinzufügen wird zugeordnet.
    _pendingUnmatched = key;
    $("ng-name").value = input;
    $("ng-name").scrollIntoView({ behavior: "smooth", block: "center" });
    $("ng-name").focus();
    showMsg("msg-ng", `Namen prüfen und ergänzen, dann „Zum Sheet hinzufügen“. „${input}“ wird danach automatisch zugeordnet.`, "info");
  } else if (btn.dataset.act === "dismiss") {
    try { await api("/api/unmatched/dismiss", "POST", { key }); loadUnmatched(); }
    catch (e) { showMsg("msg-unm", e.message, "err"); }
  }
});

$("alias-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-alias]");
  if (!btn) return;
  try { await api(`/api/aliases/${encodeURIComponent(btn.dataset.alias)}`, "DELETE"); loadUnmatched(); }
  catch (e) { showMsg("msg-unm", e.message, "err"); }
});

// --- Rewards ---
// Verwaltung: Votes → Belohnungen (reward-center.js). Der Status meldet Änderungen.
function renderRewards(rewards) { rewardCenterChanged(rewards); }

// Neue Belohnung: Formular im Votes-Tab (common.js)
mountRewardForm("rf-votes", () => loadRewardCenter());

// --- Random Vote: Chancen je Seltenheit (gleiche Rechnung wie bot.roll_weights) ---
const RANDOM_CURVES = { flat: 0, light: 1.2, medium: 2.0, strong: 3.5 };
const RV_TIERS = [["common", "Häufig"], ["uncommon", "Ungewöhnlich"], ["rare", "Selten"], ["epic", "Episch"], ["legendary", "Legendär"]];
function renderRandomOdds() {
  const lo = Math.max(1, Number($("set-random-min").value) || 1);
  const hi = Math.max(lo, Number($("set-random-max").value) || lo);
  const a = RANDOM_CURVES[$("set-random-curve").value] ?? 2;
  const span = Math.max(1, hi - lo);
  const w = [];
  for (let k = lo; k <= hi; k++) w.push(Math.exp(-a * (k - lo) / span));
  const sum = w.reduce((x, y) => x + y, 0);
  const tiers = Object.fromEntries(RV_TIERS.map(([k]) => [k, 0]));
  let mean = 0;
  w.forEach((x, i) => {
    const k = lo + i, p = x / sum, f = hi > lo ? (k - lo) / (hi - lo) : 0.5;
    mean += k * p;
    tiers[f >= .95 ? "legendary" : f >= .75 ? "epic" : f >= .5 ? "rare" : f >= .25 ? "uncommon" : "common"] += p;
  });
  const pct = (p) => p >= 0.1 ? Math.round(p * 100) + " %" : (p * 100).toLocaleString("de-DE", { maximumFractionDigits: 1 }) + " %";
  $("rv-odds").innerHTML = RV_TIERS.map(([k, label]) =>
    `<span class="rv-tier r-${k}"><b>${pct(tiers[k])}</b><small>${label}</small></span>`).join("");
  setText("rv-odds-sub", `Im Schnitt ${mean.toLocaleString("de-DE", { maximumFractionDigits: 1 })} Punkte pro Einlösung · ${fmtNum(hi)} Punkte: ${pct(w[w.length - 1] / sum)}`);
}
["set-random-min", "set-random-max", "set-random-curve"].forEach(id => {
  $(id).addEventListener("change", renderRandomOdds);
  $(id).addEventListener("input", renderRandomOdds);
});

// --- Einstellungen ---
async function saveSettings() {
  if (Number($("set-random-min").value) > Number($("set-random-max").value))
    return toast("Random Vote: „von“ darf nicht größer als „bis“ sein.", "err");
  try {
    await api("/api/settings", "POST", {
      min_match_score: Number($("set-score").value),
      manual_vote_user: $("set-manual-user").value.trim(),
      autostart_bot: $("set-autostart").checked,
      stream_auto: { start: $("set-stream-start").checked, stop: $("set-stream-stop").checked },
      refund_unmatched: $("set-refund").checked,
      chat_commands: $("set-commands").checked,
      update_check: $("set-update").checked,
      milestones: $("set-milestones").checked,
      random_min: Number($("set-random-min").value),
      random_max: Number($("set-random-max").value),
      random_curve: $("set-random-curve").value,
    });
    toast("✓ Gespeichert");
  } catch (e) { toast(e.message, "err"); }
}

async function saveOpenAI() {
  try {
    const body = { model: $("set-model").value.trim() };
    const key = $("set-key").value.trim();
    if (key) body.api_key = key;
    await api("/api/openai", "POST", body);
    showMsg("msg-ai", "AI-Einstellungen gespeichert.", "ok");
    $("set-key").value = "";
  } catch (e) { showMsg("msg-ai", e.message, "err"); }
}

async function testSheet() {
  showMsg("msg-ai2", "Teste Sheet-Verbindung…", "info");
  try {
    const res = await fetch("/api/sheets/test", { method: "POST" });
    const data = await res.json();
    if (data.ok) showMsg("msg-ai2", `✓ Verbunden mit "${data.spreadsheet_title}".`, "ok");
    else showMsg("msg-ai2", data.error + (data.service_account_email ? ` – Sheet mit ${data.service_account_email} geteilt?` : ""), "err");
  } catch (e) { showMsg("msg-ai2", e.message, "err"); }
}

// --- Trophy Hour (Podcast-Warteschlange) ---
let _th = null;        // letzter Stand vom Server
let _thOpen = null;    // Zeile, deren „Abgedreht“-Formular offen ist
let _thCheckTimer = null;

function deDate(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
  return m ? `${m[3]}.${m[2]}.${m[1]}` : (iso || "");
}
function localIso(d = new Date()) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function daysAgo(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
  if (!m) return "";
  const then = new Date(+m[1], +m[2] - 1, +m[3]), now = new Date();
  const days = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate()) - then) / 86400000);
  return days <= 0 ? "heute" : days === 1 ? "gestern" : `vor ${days} Tagen`;
}
// Wie im Server: Komma (nicht zwischen Ziffern) oder Semikolon trennt Spiele.
const TH_SEP = /\s*(?:,(?!\d)|;)\s*/;
const thKey = (t) => (t || "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();

async function loadTrophy(fresh = false) {
  try { _th = await api("/api/trophyhour" + (fresh ? "?fresh=1" : "")); }
  catch (e) {
    // Panels nicht leer stehen lassen: kurzer Hinweis, die Meldung selbst steht im Formular
    ["th-queue", "th-games", "th-episodes"].forEach(id => {
      if (!$(id).innerHTML.trim()) $(id).innerHTML = '<div class="li-empty">Konnte gerade nicht geladen werden.</div>';
    });
    return showMsg("msg-th", e.message, "err");
  }
  renderTrophy();
}

// Kleine Symbole für die Zeilen-Aktionen
const TH_ICON = {
  x: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>',
  undo: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/></svg>',
  check: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
};

function renderTrophy() {
  const d = _th || {};
  $("th-body").classList.toggle("hidden", !d.available);
  $("th-missing").classList.toggle("hidden", !!d.available);
  if (!d.available) {
    $("th-missing").textContent = d.error || `Kein Blatt „${d.sheet || "Trophy Hour Liste"}“ in der Mappe. Lege ein Tabellenblatt mit diesem Namen an, mit den Spalten Einlöser, PSN ID, Folgennummer, Datum der Folge und zuletzt besprochenes Game.`;
    return;
  }
  const q = d.queue || [], games = d.games || [], eps = d.episodes || [];
  setBadge("nav-trophy", q.length);
  // Offenes Formular nicht überschreiben (Eingaben gingen sonst verloren).
  if (!(_thOpen && $("th-form"))) renderTrophyQueue();
  renderTrophyGames();
  $("th-episodes").innerHTML = eps.length ? eps.map(e => `
    <div class="li no-lead" data-row="${e.row}" data-user="${esc(e.user)}" data-psn="${esc(e.psn)}">
      <span class="li-main"><b>${esc(e.user)}</b><small>${e.games.length ? esc(e.games.join(", ")) : "ohne Spiel"}</small></span>
      <span class="li-act">
        <span class="li-pill" title="${esc(daysAgo(e.date))}">${esc(deDate(e.date))}</span>
        <button class="icon-btn" data-act="reopen" title="Zurück in die Warteschlange" aria-label="Zurück in die Warteschlange">${TH_ICON.undo}</button>
      </span>
    </div>`).join("") : '<div class="li-empty">Noch keine Folge eingetragen.</div>';
}

function renderTrophyQueue() {
  const q = (_th && _th.queue) || [];
  $("th-queue").innerHTML = q.length ? q.map(e => {
    const next = e.position === 1;
    return `<div class="li${next ? " next" : ""}${_thOpen === e.row ? " open" : ""}" data-row="${e.row}" data-user="${esc(e.user)}" data-psn="${esc(e.psn)}">
      <span class="li-lead num">${e.position}</span>
      <span class="li-main"><b>${esc(e.user)}${next ? ' <span class="li-tag">als Nächstes</span>' : ""}</b><small>PSN: ${esc(e.psn || "–")}${e.number ? ` · ${e.number}. Folge` : ""}</small></span>
      <span class="li-act">
        <button class="small${next ? "" : " secondary"}" data-act="done">${TH_ICON.check}<span>Abgedreht</span></button>
        <button class="icon-btn danger-hover" data-act="remove" title="Buchung löschen" aria-label="Buchung löschen">${TH_ICON.x}</button>
      </span>
      ${_thOpen === e.row ? trophyForm() : ""}
    </div>`;
  }).join("") : '<div class="li-empty">Keine offenen Buchungen.</div>';
  if (_thOpen && $("th-games-in")) $("th-games-in").focus();
}

function trophyForm() {
  return `<div class="li-form" id="th-form">
    <div class="li-form-grid">
      <div><label class="first">Datum der Folge</label><input type="date" id="th-date" value="${localIso()}"></div>
      <div><label class="first">Besprochene Spiele <span class="muted">(mehrere mit Komma trennen)</span></label>
        <input type="text" id="th-games-in" maxlength="300" placeholder="z. B. Far Cry 3, Dirt 2"></div>
    </div>
    <div class="th-check" id="th-check"></div>
    <div class="form-actions"><button class="small" data-act="save">Speichern</button><button class="small ghost" data-act="cancel">Abbrechen</button></div>
  </div>`;
}

// Ohne Suche nur die zuletzt besprochenen Spiele, aufklappbar statt Scrollbalken.
const TH_GAMES_SHORT = 8;
let _thGamesAll = false;
function renderTrophyGames() {
  const games = (_th && _th.games) || [];
  const term = thKey($("th-search").value);
  const matches = term ? games.filter(g => thKey(g.name).includes(term)) : games;
  const list = term || _thGamesAll ? matches : matches.slice(0, TH_GAMES_SHORT);
  if (!list.length) {
    $("th-games").innerHTML = `<div class="li-empty">${term
      ? `„${esc($("th-search").value.trim())}“ wurde noch in keiner Folge besprochen.`
      : "Noch keine Spiele eingetragen."}</div>`;
    return;
  }
  $("th-games").innerHTML = list.map(g => {
    const last = g.episodes[0];
    return `<div class="li no-lead${g.count > 1 ? " dup" : ""}" title="${esc(g.episodes.map(e => `${deDate(e.date)} · ${e.user}`).join("\n"))}">
      <span class="li-main"><b>${esc(g.name)}</b><small>zuletzt ${esc(deDate(last.date))} · ${esc(last.user)}</small></span>
      <span class="li-act">${g.count > 1 ? `<span class="li-pill warn">${g.count}× besprochen</span>` : ""}</span>
    </div>`;
  }).join("") + (!term && games.length > TH_GAMES_SHORT
    ? `<button type="button" class="li-more" data-act="more">${_thGamesAll ? "Weniger anzeigen" : `Alle ${games.length} anzeigen`}</button>` : "");
}

$("th-games").addEventListener("click", (ev) => {
  if (!ev.target.closest("button[data-act=more]")) return;
  _thGamesAll = !_thGamesAll;
  renderTrophyGames();
});

async function trophyCheck() {
  const box = $("th-check"), input = $("th-games-in");
  if (!box || !input) return;
  const names = input.value.split(TH_SEP).map(s => s.trim()).filter(Boolean);
  if (!names.length) { box.innerHTML = ""; return; }
  try {
    const { results } = await api("/api/trophyhour/check", "POST", { games: names });
    box.innerHTML = results.map(r => {
      if (r.discussed) {
        const e = r.discussed.episodes[0];
        return `<div class="warn">⚠️ <b>${esc(r.name)}</b> wurde schon besprochen${r.discussed.count > 1 ? ` (${r.discussed.count}×)` : ""}, zuletzt am ${esc(deDate(e.date))} mit ${esc(e.user)}.</div>`;
      }
      if (r.similar.length)
        return `<div class="info">ℹ️ <b>${esc(r.name)}</b> ist neu. Ähnlich: ${r.similar.map(s => `${esc(s.name)} (${esc(deDate(s.last))})`).join(", ")}.</div>`;
      return `<div class="ok">✓ <b>${esc(r.name)}</b> wurde noch nicht besprochen.</div>`;
    }).join("");
  } catch (e) { box.innerHTML = ""; }
}

function thBooking(el) {
  const item = el.closest("[data-row]");
  return { row: Number(item.dataset.row), user: item.dataset.user, psn: item.dataset.psn };
}

$("th-queue").addEventListener("input", (ev) => {
  if (ev.target.id !== "th-games-in") return;
  clearTimeout(_thCheckTimer);
  _thCheckTimer = setTimeout(trophyCheck, 300);
});
$("th-queue").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && ev.target.id === "th-games-in") $("th-form").querySelector("[data-act=save]").click();
  if (ev.key === "Escape") { _thOpen = null; renderTrophyQueue(); }
});
$("th-queue").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const b = thBooking(btn), act = btn.dataset.act;
  if (act === "done") { _thOpen = _thOpen === b.row ? null : b.row; renderTrophyQueue(); return; }
  if (act === "cancel") { _thOpen = null; renderTrophyQueue(); return; }
  if (act === "remove") {
    if (!await askConfirm({ title: "Buchung löschen?", text: `Die Buchung von ${b.user} (PSN: ${b.psn || "–"}) wird aus der Trophy-Hour-Liste gelöscht.\n\nDie Kanalpunkte werden dabei nicht erstattet.`, ok: "Löschen", danger: true })) return;
    try { await api("/api/trophyhour/remove", "POST", b); showMsg("msg-th", `Buchung von ${b.user} gelöscht.`, "ok"); }
    catch (e) { showMsg("msg-th", e.message, "err"); }
    return loadTrophy(true);
  }
  if (act === "save") {
    const games = $("th-games-in").value.split(TH_SEP).map(s => s.trim()).filter(Boolean);
    const date = $("th-date").value;
    if (!date) return showMsg("msg-th", "Bitte ein Datum wählen.", "err");
    if (!games.length && !await askConfirm({ title: "Ohne Spiel speichern?", text: "Für diese Folge ist kein besprochenes Spiel eingetragen.", ok: "Trotzdem speichern" })) return;
    btn.disabled = true;
    try {
      await api("/api/trophyhour/complete", "POST", { ...b, date, games });
      showMsg("msg-th", `Folge mit ${b.user} am ${deDate(date)} eingetragen.`, "ok");
      _thOpen = null;
    } catch (e) { showMsg("msg-th", e.message, "err"); btn.disabled = false; return; }
    loadTrophy(true);
  }
});
$("th-episodes").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act=reopen]");
  if (!btn) return;
  const b = thBooking(btn);
  if (!await askConfirm({ title: "Zurück in die Warteschlange?", text: `Die Folge mit ${b.user} gilt wieder als offen. Datum und besprochene Spiele werden aus der Zeile gelöscht.`, ok: "Zurückholen" })) return;
  try { await api("/api/trophyhour/reopen", "POST", b); showMsg("msg-th", `${b.user} steht wieder in der Warteschlange.`, "ok"); }
  catch (e) { showMsg("msg-th", e.message, "err"); }
  loadTrophy(true);
});

async function trophyBook() {
  const user = $("th-new-user").value.trim(), psn = $("th-new-psn").value.trim();
  if (!user || !psn) return showMsg("msg-th", "Einlöser und PSN-ID ausfüllen.", "err");
  try {
    const r = await api("/api/trophyhour/book", "POST", { user, psn });
    showMsg("msg-th", `${user} ist eingetragen (${r.number}. Folge, Platz ${r.position}).`, "ok");
    $("th-new-user").value = ""; $("th-new-psn").value = "";
  } catch (e) { showMsg("msg-th", e.message, "err"); }
  loadTrophy(true);
}

// --- Spielvorschläge (Platin Playlist) ---
let _sug = { open: [], recent: [] };

async function loadSuggestions() {
  try { _sug = await api("/api/suggestions"); }
  catch (e) { return showMsg("msg-sug", e.message, "err"); }
  renderSuggestions();
}

function renderSuggestions() {
  const open = _sug.open || [];
  setText("sug-count", open.length ? String(open.length) : "");
  const list = $("sug-list");
  // Ein Formular, in dem gerade getippt wird, nicht überschreiben.
  if (list.contains(document.activeElement) && document.activeElement.matches("input")) return;
  list.innerHTML = open.length ? open.map(e => `
    <div class="sug-item" data-id="${esc(e.id)}">
      <div class="sug-head">
        <span class="tag ${e.kind === "suggest_short" ? "short" : "long"}">${esc(e.kind_label)}</span>
        <span class="unm-meta">${esc(e.user)} · ${fmtTime(e.time)}</span>
      </div>
      ${e.similar ? `<div class="sug-similar">Ähnlich in der Liste: <b>${esc(e.similar)}</b></div>` : ""}
      <div class="row sug-fields">
        <div style="flex:3 1 12rem"><label class="first">Spielname</label><input type="text" data-f="name" value="${esc(e.input)}" maxlength="150"></div>
        <div style="flex:1 1 6rem"><label class="first">Plattform</label>
          <select data-f="system"><option value="">–</option><option>PS5</option><option>PS4</option><option>PS3</option><option>PS4/PS5</option></select></div>
        <div style="flex:1 1 5rem"><label class="first">Dauer (h)</label><input type="number" data-f="hours" min="1" max="999" placeholder="${e.kind === "suggest_short" ? "≤ 15" : ""}"></div>
      </div>
      <div class="row mt">
        <button class="small" data-act="approve">✓ Aufnehmen</button>
        <button class="small ghost" data-act="reject">✕ Ablehnen</button>
      </div>
    </div>`).join("") : '<div class="surface"><div class="empty">Keine offenen Vorschläge.</div></div>';
  const recent = _sug.recent || [];
  $("sug-recent-wrap").classList.toggle("hidden", !recent.length);
  $("sug-recent").innerHTML = recent.map(e => `
    <div class="pl-item"><span class="pl-main"><b>${esc(e.status === "approved" ? e.game : e.input)}</b>
      <small>${e.status === "approved" ? "✓ aufgenommen" : "✕ abgelehnt"} · ${esc(e.kind_label)} · ${esc(e.user)} · ${fmtTime(e.decided_at)}${e.note ? " · " + esc(e.note) : ""}</small></span></div>`).join("");
}

$("sug-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const item = btn.closest(".sug-item"), id = item.dataset.id;
  const entry = (_sug.open || []).find(e => e.id === id);
  if (!entry) return;
  const val = (f) => item.querySelector(`[data-f=${f}]`).value.trim();
  const announce = $("sug-announce").checked;
  if (btn.dataset.act === "approve") {
    const name = val("name");
    if (!name) return showMsg("msg-sug", "Spielname fehlt.", "err");
    const hours = val("hours");
    if (entry.kind === "suggest_short" && hours && Number(hours) > 15 &&
        !await askConfirm({ title: "Wirklich ein kurzes Spiel?", text: `Vorgeschlagen als kurzes Spiel, eingetragen sind aber ${hours} Stunden.`, ok: "Trotzdem aufnehmen" })) return;
    btn.disabled = true;
    try {
      await api(`/api/suggestions/${encodeURIComponent(id)}/approve`, "POST", { name, system: val("system"), hours, announce });
      showMsg("msg-sug", `„${name}“ ist jetzt in der Voting-Liste.`, "ok");
      loadStandings(true);
    } catch (e) { showMsg("msg-sug", e.message, "err"); btn.disabled = false; return; }
  } else {
    if (!await askConfirm({ title: "Vorschlag ablehnen?",
      text: `„${entry.input}“ von ${entry.user} wird nicht aufgenommen. Die Kanalpunkte werden erstattet${announce ? ", und Tally gibt im Chat Bescheid" : ""}.`,
      ok: "Ablehnen", danger: true })) return;
    btn.disabled = true;
    try {
      const r = await api(`/api/suggestions/${encodeURIComponent(id)}/reject`, "POST", { announce });
      showMsg("msg-sug", r.refunded ? "Abgelehnt, Punkte erstattet." : "Abgelehnt. Die Punkte konnten nicht erstattet werden (Einlösung bei Twitch nicht mehr offen).", r.refunded ? "ok" : "info");
    } catch (e) { showMsg("msg-sug", e.message, "err"); btn.disabled = false; return; }
  }
  loadSuggestions();
});

// --- Navigation: Bereiche als Tabs (Adresse #dashboard, #votes, …) ---
const VIEWS = ["dashboard", "votes", "games", "gamelist", "trophy", "tracker", "trophylist", "deaths", "community", "chat", "discord", "history", "log", "settings"];
let _prefilling = false;   // Einstellungen werden gerade vorbefüllt -> nicht speichern

// Adresse: #bereich oder #bereich/unterbereich (z. B. #settings/rewards).
// Ohne Unterbereich gilt der zuletzt gewählte, sonst der erste.
function showView(hash) {
  let [name, pane] = String(hash || "").split("/");
  if (!VIEWS.includes(name)) name = "dashboard";
  document.querySelectorAll("section.view").forEach(v => { v.hidden = v.dataset.view !== name; });
  document.querySelectorAll("#sidenav a[data-view]").forEach(a => {
    const on = a.dataset.view === name;
    a.classList.toggle("active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  const view = document.querySelector(`section.view[data-view="${name}"]`);
  const seg = view.querySelector(".seg");
  if (seg) {
    const panes = [...seg.querySelectorAll("[data-pane]")].map(b => b.dataset.pane);
    if (!panes.includes(pane)) pane = localStorage.getItem("tally-pane-" + name);
    if (!panes.includes(pane)) pane = panes[0];
    localStorage.setItem("tally-pane-" + name, pane);
    seg.querySelectorAll("[data-pane]").forEach(b => {
      const on = b.dataset.pane === pane;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    view.querySelectorAll(".pane").forEach(p => { p.hidden = p.dataset.pane !== pane; });
  }
  document.title = `Tally – ${view.dataset.title}`;
  // Tab-Leiste (schmale Fenster): aktiven Tab sichtbar machen
  document.querySelector(`#sidenav a[data-view="${name}"]`).scrollIntoView({ block: "nearest", inline: "nearest" });
  // Daten, die nur in diesem Bereich zu sehen sind, frisch holen
  if (name === "trophy") loadTrophy();
  if (name === "dashboard") { renderGreeting(true); replayDashboard(); }  // neue Begrüßung, Diagramme bauen sich auf
  if (name === "history") replayCharts(document.querySelector('.view[data-view="history"]'));
  trackerViewChanged(name, pane);
  trophylistViewChanged(name, pane);
  deathsViewChanged(name, pane);
  voteAlertsViewChanged(name, pane);
  specialVotesViewChanged(name, pane);
  rewardCenterViewChanged(name, pane);
  ytVotesViewChanged(name, pane);
  communityViewChanged(name, pane);
  chatViewChanged(name, pane);
  gamelistViewChanged(name, pane);
  discordViewChanged(name, pane);
  if (name === "games") { loadSuggestions(); loadPlayed(); }
  if (name === "history") loadSessions();
  if (name === "settings") loadBackups();
  if (name === "log") {
    _logAlerts = 0; setBadge("nav-log", 0);
    requestAnimationFrame(() => { $("log").scrollTop = $("log").scrollHeight; });
  }
}
// Unter-Tabs: Klick setzt die Adresse, showView zeigt den Bereich an.
document.querySelectorAll(".seg").forEach(seg => seg.addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-pane]");
  if (b) location.hash = `${seg.dataset.view}/${b.dataset.pane}`;
}));
let _lastView = null;
window.addEventListener("hashchange", () => {
  const view = location.hash.slice(1).split("/")[0];
  showView(location.hash.slice(1));
  if (view !== _lastView) scrollTo({ top: 0 });  // nur beim Bereichswechsel nach oben
  _lastView = view;
});

// Zahl am Navigationspunkt (0 = ausblenden)
function setBadge(id, n) {
  const el = $(id);
  if (!el) return;
  n = Number(n) || 0;
  el.textContent = n > 99 ? "99+" : String(n);
  el.classList.toggle("hidden", !n);
}


// Einstellungen speichern sich beim Ändern (Text erst beim Verlassen des Felds)
let _saveTimer = null;
document.querySelector('section[data-view="settings"]').addEventListener("change", (ev) => {
  if (_prefilling || !ev.target.matches("[data-autosave]")) return;
  clearTimeout(_saveTimer);
  _saveTimer = setTimeout(saveSettings, 400);
});

// --- Aktualisieren-Knöpfe: drehen sich, solange geladen wird ---
const REFRESHERS = { standings: () => loadStandings(true), trophy: () => loadTrophy(true),
                     tracker: () => trackerSyncNow(), titles: () => loadTrackerTitles(true),
                     trophylist: () => trophylistRefresh() };
document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button.refresh-btn[data-refresh]");
  if (!btn || btn.classList.contains("busy")) return;
  btn.classList.add("busy");
  const started = Date.now();
  try { await REFRESHERS[btn.dataset.refresh](); }
  finally {
    // mindestens eine Umdrehung zeigen, damit man das Neuladen auch sieht
    setTimeout(() => btn.classList.remove("busy"), Math.max(0, 600 - (Date.now() - started)));
  }
});

// --- Start ---
connectWS();
loadStandings();
loadTimeline();
loadUnmatched();
loadSessions();
loadBackups();
loadPlayed();
loadTrophy();
loadSuggestions();
showView(location.hash.slice(1));
setInterval(loadStandings, 20000); // Ranking regelmäßig auffrischen

// --- Dashboard: was nach der kurzen Einrichtung noch fehlt ---
// Die Einrichtung verlangt nur den Twitch-Login. Fehlen Vote-Liste oder
// Belohnungen, steht hier, wo es weitergeht (ausblendbar, kommt wieder,
// sobald sich etwas anderes ändert).
function renderSetupTodo(blocker, rewardCount) {
  const parts = [];
  if (blocker) parts.push('Für Votes braucht Tally eine <b>Vote-Liste</b>: verbinde ein <a href="/setup#sheet">Google Sheet</a> oder nutze Tallys eigene Liste unter <a href="#gamelist">Vote-Liste</a>. Bis dahin läuft alles andere normal, nur Votes zählen noch nicht (eingelöste Vote-Belohnungen erstattet Tally).');
  if (!rewardCount) parts.push('Noch zählt <b>keine Kanalpunkte-Belohnung</b> für Tally. Unter <a href="#votes/rewards">Votes → Belohnungen</a> legst du neue an oder lässt deine bestehenden mitzählen.');
  _kpi.noList = !!blocker;
  const key = (blocker ? "l" : "") + (rewardCount ? "" : "r");
  let hidden = "";
  try { hidden = localStorage.getItem("tally-setup-hint-hidden") || ""; } catch (e) { /* privat */ }
  $("dash-setup").classList.toggle("hidden", !parts.length || hidden === key);
  $("dash-setup-txt").innerHTML = parts.join(" ");
  $("dash-setup-hide").onclick = () => {
    try { localStorage.setItem("tally-setup-hint-hidden", key); } catch (e) { /* privat */ }
    $("dash-setup").classList.add("hidden");
  };
  if (blocker) $("dash-empty").classList.add("hidden");
}

// --- Stumm-Knopf in der Kopfleiste: alle OBS-Einblendungen auf einmal ---
const QUIET_INFO = {
  off: { icon: "qi-on", label: "", title: "OBS-Einblendungen: normal" },
  mute: { icon: "qi-mute", label: "Stumm", title: "OBS-Einblendungen: stumm (ohne Ton)" },
  pause: { icon: "qi-pause", label: "Pausiert", title: "OBS-Einblendungen: pausiert" },
};
let _quiet = null;
function renderQuiet(mode) {
  if (mode === _quiet) return;
  _quiet = mode;
  const info = QUIET_INFO[mode] || QUIET_INFO.off;
  const btn = $("quiet-btn");
  btn.className = "quiet-btn " + mode;
  btn.querySelector("use").setAttribute("href", "#" + info.icon);
  btn.title = info.title + " · klicken zum Ändern";
  btn.setAttribute("aria-label", info.title);
  setText("quiet-label", info.label);
  $("quiet-menu").querySelectorAll("[data-q]").forEach(b => b.setAttribute("aria-checked", String(b.dataset.q === mode)));
}
function quietMenu(open) {
  $("quiet-menu").classList.toggle("hidden", !open);
  $("quiet-btn").setAttribute("aria-expanded", String(open));
}
$("quiet-btn").addEventListener("click", (ev) => { ev.stopPropagation(); quietMenu($("quiet-menu").classList.contains("hidden")); });
document.addEventListener("click", (ev) => { if (!ev.target.closest("#quiet-ctl")) quietMenu(false); });
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") quietMenu(false); });
$("quiet-menu").addEventListener("click", async (ev) => {
  const b = ev.target.closest("[data-q]");
  if (!b) return;
  quietMenu(false);
  const prev = _quiet;
  renderQuiet(b.dataset.q);
  try {
    await api("/api/overlay/quiet", "POST", { mode: b.dataset.q });
    toast({ off: "OBS-Einblendungen wieder normal.", mute: "OBS-Einblendungen stumm: ohne Ton.", pause: "OBS-Einblendungen pausiert." }[b.dataset.q]);
  } catch (e) { renderQuiet(prev); showAlert(e.message, "Nicht geändert"); }
});
