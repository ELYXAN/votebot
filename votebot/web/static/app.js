// Dashboard-Logik: WebSocket-Log/Status, Bot-Steuerung, Rewards, Votes, Einstellungen.

let ws = null;
let running = false;

function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "history") { appendLogs(msg.logs); }
    else if (msg.type === "log") { appendLogs([msg.data]); }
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
function setText(id, value) {
  const el = $(id), text = String(value);
  if (el.textContent !== text) el.textContent = text;
}

// --- Kennzahlen-Kacheln oben ---
// Speisen sich aus zwei Quellen: dem Status (Session) und der Rangliste aus
// dem Sheet (Gesamtwerte). Beide rufen renderKpis() auf, sobald sie Neues haben.
const _kpi = { status: null, standings: null, sessionSeen: false };
const fmtNum = (n) => Number(n || 0).toLocaleString("de-DE");
function setKpi(id, value) { setText(id, fmtNum(value)); }

function renderKpis() {
  const bot = (_kpi.status && _kpi.status.bot) || {};
  const st = bot.stats || {};

  // Votes · Session: gewichtete Votes (ein Super Vote zählt mit seinem Gewicht),
  // also dieselbe Einheit wie im Sheet. Darunter die Zahl der Einlösungen.
  const sessionVotes = Object.values(st.votes_by_game || {}).reduce((a, b) => a + b, 0);
  const redeemed = st.votes_processed || 0;
  setKpi("st-votes", sessionVotes);
  setText("sub-votes", redeemed ? `aus ${fmtNum(redeemed)} ${redeemed === 1 ? "Einlösung" : "Einlösungen"}` : "in dieser Session");

  const voters = Object.entries(st.voters || {});
  setKpi("st-voters", voters.length);
  const top = voters.sort((a, b) => (b[1].weight || 0) - (a[1].weight || 0))[0];
  setText("sub-voters", top ? `aktivster: ${top[0]} (${fmtNum(top[1].weight)})` : "in dieser Session");

  const standings = _kpi.standings;
  if (standings) {
    const voted = standings.filter(g => Number(g.votes) > 0);
    setKpi("st-total", voted.reduce((a, g) => a + Number(g.votes), 0));
    setKpi("st-games", standings.length);
    setText("sub-games", voted.length ? `davon ${fmtNum(voted.length)} mit Votes` : "im Google Sheet");
  } else {
    setKpi("st-games", bot.games_count || 0);
  }
  // Alle Kacheln teilen sich eine Schriftgröße: sie richtet sich nach der
  // längsten Zahl (style.css rechnet mit --kpi-chars). Der Tausenderpunkt ist
  // schmal und zählt nur halb.
  const kpis = document.querySelector(".kpis");
  const width = (text) => text.replace(/\./g, "").length + (text.split(".").length - 1) * 0.5;
  const chars = String(Math.max(3, ...[...kpis.querySelectorAll(".v")].map(v => width(v.textContent))));
  if (kpis.style.getPropertyValue("--kpi-chars") !== chars) kpis.style.setProperty("--kpi-chars", chars);
}

function applyStatus(s) {
  const bot = s.bot || {};
  running = bot.running;
  if (changed("pill", [running, bot.push_live])) {
    const pill = $("bot-pill");
    pill.className = "pill " + (running ? "run" : "stop");
    // "Echtzeit" = Votes kommen per Twitch-Push, "Abfrage" = Rückfall auf Sekundentakt.
    const mode = !running ? "gestoppt" : (bot.push_live ? "läuft · Echtzeit" : "läuft · Abfrage");
    pill.title = !running ? "" : (bot.push_live
      ? "Votes kommen in Echtzeit über Twitch EventSub an."
      : "Echtzeit-Verbindung steht gerade nicht. Votes werden alle 2 Sekunden abgefragt.");
    pill.innerHTML = `<span class="dot ${running ? "ok" : "off"}"></span> ${mode}`;
  }
  setText("btn-toggle", running ? "⏸ Stoppen" : "▶ Starten");
  setText("channel-label", s.broadcaster.login || "");
  $("channel-label").title = s.broadcaster.login ? "Twitch-Kanal" : "";
  $("channel-label").classList.toggle("hidden", !s.broadcaster.login);

  if (s.update && changed("update", s.update)) renderUpdate(s.update);
  if (s.update) setText("app-version", "v" + s.update.current);
  $("btn-quit").classList.toggle("hidden", !s.background);

  // Letzte Votes und Session-Verlauf nachziehen, wenn sich etwas tut.
  if (changed("recent", bot.recent_votes)) renderRecent(bot.recent_votes || []);
  const stx = bot.stats || {};
  if (changed("his-trigger", [stx.votes_processed, Object.values(stx.votes_by_game || {}).reduce((a, b) => a + b, 0)])) loadSessions();

  // Neue nicht erkannte Eingabe -> Liste nachladen.
  if (changed("unm-count", bot.unmatched_count)) loadUnmatched();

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
    const vc = Object.keys(voters).length;
    setText("voters-count", vc ? `${vc} Voter` : "");
  }
  const rewards = s.rewards || [];
  if (changed("rewards", rewards)) renderRewards(rewards);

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
  const needsReauth = s.status && s.status.chat && !s.status.chat_scope;
  $("scope-warn").classList.toggle("hidden", !needsReauth);

  // Einstellungen vorbefüllen (nur initial, nicht bei jedem Tick überschreiben).
  if (!window._settingsInit) {
    $("set-score").value = (s.matching && s.matching.min_match_score) || 80;
    $("set-manual-user").value = s.manual_vote_user || "Dashboard";
    $("set-autostart").checked = !!s.autostart_bot;
    $("set-refund").checked = s.refund_unmatched !== false;
    $("set-commands").checked = s.chat_commands !== false;
    $("set-update").checked = s.update_check !== false;
    const rv = s.random_vote || {};
    for (const [id, val] of [["set-random-min", rv.min || 1], ["set-random-max", rv.max || 20]]) {
      $(id).value = val;
      $(id).dispatchEvent(new Event("change"));  // Plus/Minus-Knöpfe nachziehen
    }
    $("set-model").value = (s.openai && s.openai.model) || "gpt-4o";
    $("key-set-label").textContent = s.openai && s.openai.api_key_set ? "(gesetzt)" : "(nicht gesetzt)";
    window._settingsInit = true;
  }
}

async function toggleBot() {
  const btn = $("btn-toggle");
  btn.disabled = true;
  try {
    await api(running ? "/api/bot/stop" : "/api/bot/start", "POST");
  } catch (e) { alert(e.message); }
  btn.disabled = false;
}

// --- Top-Spiele-Chart (Gesamt, aus dem Sheet) ---
// fresh=true liest direkt aus dem Sheet (Aktualisieren-Knopf), sonst darf der
// Server einen wenige Sekunden alten Stand liefern.
async function loadStandings(fresh = false) {
  try {
    const { standings, issues } = await api("/api/sheets/standings" + (fresh ? "?fresh=1" : ""));
    renderIssues(issues);
    _kpi.standings = standings || [];
    renderKpis();
    if (!changed("standings", standings)) return;  // unverändert -> nichts neu zeichnen
    renderTopGames($("chart-top"), standings);
    const voted = (standings || []).filter(s => Number(s.votes) > 0);
    renderFoot($("foot-top"), voted.length ? [
      [voted.reduce((a, s) => a + Number(s.votes), 0), "Votes gesamt"],
      [voted.length, "Spiele mit Votes"],
    ] : []);
    renderQuickPicks(voted.slice(0, 8).map(s => s.name));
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
  if (!confirm("Zeilen ohne gültigen Spielnamen und ohne Votes aus dem Google Sheet entfernen?\n" +
               "Zeilen mit Votes bleiben stehen.")) return;
  btn.disabled = true;
  try {
    const res = await api("/api/sheets/cleanup", "POST");
    renderIssues(res.issues);
    loadStandings();
  } catch (e) { alert(e.message); }
  btn.disabled = false;
}

async function resetStats() {
  if (!confirm("Session-Statistiken (Session-Votes, Verteilung, Zähler) zurücksetzen?")) return;
  try { await api("/api/stats/reset", "POST"); } catch (e) { alert(e.message); }
}

// --- Manueller Vote ---
// Schnellauswahl: Klick auf ein Top-Spiel trägt den Namen ins Feld ein.
function renderQuickPicks(names) {
  const wrap = $("mv-quick");
  wrap.innerHTML = "";
  names.forEach(name => {
    const b = document.createElement("button");
    b.type = "button"; b.className = "secondary"; b.textContent = name; b.title = name;
    b.onclick = () => { $("mv-game").value = name; $("mv-game").focus(); };
    wrap.appendChild(b);
  });
}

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
  setText("rec-count", votes.length ? `${active} von ${votes.length}` : "");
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
    if (!confirm(`Vote für "${game}" zurücknehmen? Die Punkte werden im Sheet wieder abgezogen.`)) return;
    await undoVote(id, null);
  } else if (btn.dataset.act === "move") {
    // Auswahl einblenden: Spiel wählen, dann bestätigen.
    const opts = gameNames().filter(n => n !== game).map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
    item.querySelector(".rec-actions").outerHTML = `<span class="rec-move">
        <span class="unm-select"><select aria-label="Neues Spiel">${opts}</select></span>
        <button class="small" data-act="move-ok">Umbuchen</button>
        <button class="small ghost" data-act="move-cancel">Abbrechen</button></span>`;
  } else if (btn.dataset.act === "move-ok") {
    await undoVote(id, item.querySelector("select").value);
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

function renderSessions() {
  const s = _sessions;
  if (s.length) {
    const avg = Math.round(s.reduce((a, x) => a + x.points, 0) / s.length);
    setText("his-sub", `${s.length} Session${s.length === 1 ? "" : "s"} · Ø ${fmtNum(avg)} Votes`);
  } else setText("his-sub", "");
  renderSessionChart($("his-chart"), s, (id) => toggleSession(id));
  $("his-list").innerHTML = s.slice(0, 12).map(x => {
    const d = new Date(x.started_at * 1000);
    const date = d.toLocaleDateString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" });
    const t0 = d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
    const t1 = new Date((x.ended_at || x.started_at) * 1000).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
    return `<div class="his-item${_openSession === x.id ? " open" : ""}" data-id="${esc(x.id)}">
      <button type="button" class="his-row" data-act="open" aria-expanded="${_openSession === x.id}">
        <span class="his-date">${esc(date)}${x.live ? ' <span class="tag refund">läuft</span>' : ""}<small>${t0}–${t1} · ${fmtDuration(x.started_at, x.ended_at)}</small></span>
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
    if (!confirm("Diese Session aus dem Verlauf löschen? Votes im Sheet bleiben unverändert.")) return;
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
  if (!confirm(`Tally ${_update.latest} jetzt installieren?\n\n`
    + "Tally lädt das Setup von GitHub, prüft es und startet danach neu. Das dauert etwa eine Minute. "
    + "Der Bot wird dabei gestoppt, die Session-Statistik beginnt neu. Einstellungen bleiben erhalten.")) return;
  try {
    _updatingFrom = _update.current;
    renderUpdate(await api("/api/update/install", "POST"));
    pollUpdate();
  } catch (e) { _updatingFrom = null; alert(e.message); }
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
async function quitTally() {
  if (!confirm("Tally beenden?\n\nDer Bot stoppt, Votes werden nicht mehr gezählt. "
    + "Wieder starten über das Startmenü oder die Desktop-Verknüpfung.")) return;
  try {
    await api("/api/app/quit", "POST");
    _quitting = true;
    $("upd-overlay").classList.remove("hidden");
    setText("uo-title", "Tally wurde beendet");
    setText("uo-text", "Wieder starten über das Startmenü oder die Desktop-Verknüpfung. Dieses Fenster kann geschlossen werden.");
    document.querySelector(".uo-bar").classList.add("hidden");
  } catch (e) { alert(e.message); }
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
  setText("unm-count", total ? `${total} Eingabe${total === 1 ? "" : "n"}` : "");
  const list = $("unm-list");
  if (!groups.length) {
    list.innerHTML = '<div class="empty">Alles erkannt. Hier landen Eingaben, zu denen kein Spiel passt.</div>';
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
function renderRewards(rewards) {
  const wrap = $("reward-list");
  if (!rewards.length) { wrap.innerHTML = '<p class="muted">Keine Belohnungen verknüpft.</p>'; return; }
  wrap.innerHTML = "";
  rewards.forEach(r => {
    const div = document.createElement("div");
    div.className = "reward-item";
    div.innerHTML = `
      <div class="meta">
        <span class="t">${esc(r.title)} ${rewardTag(r)}</span>
        <span class="s">${esc(rewardDesc(r))}</span>
      </div>
      <button class="small danger" onclick="removeReward('${esc(r.reward_id)}')">Entfernen</button>`;
    wrap.appendChild(div);
  });
}

function onNewKind() {
  const kind = $("nr-kind").value;
  $("nr-weight-wrap").classList.toggle("hidden", kind !== "vote");
  $("nr-random-hint").classList.toggle("hidden", kind !== "random");
  // Passenden Namen vorschlagen, solange keiner eingetragen ist.
  const title = $("nr-title");
  const suggested = { random: "Random Vote", ai: "AI Chat" };
  if (!title.value.trim() || Object.values(suggested).includes(title.value.trim())) {
    title.value = suggested[kind] || "";
  }
}

async function createReward() {
  const kind = $("nr-kind").value;
  const body = {
    title: $("nr-title").value.trim(),
    kind,
    cost: Number($("nr-cost").value) || 500,
  };
  if (kind === "vote") body.weight = Number($("nr-weight").value) || 1;
  if (kind === "random") body.prompt = RANDOM_REWARD_PROMPT;
  if (!body.title) return showMsg("msg-reward", "Name fehlt.", "err");
  try {
    await api("/api/rewards/create", "POST", body);
    showMsg("msg-reward", `Belohnung "${body.title}" angelegt.`, "ok");
    $("nr-title").value = "";
  } catch (e) { showMsg("msg-reward", e.message, "err"); }
}

async function removeReward(id) {
  if (!confirm("Belohnung aus Tally entfernen? (Die Twitch-Belohnung bleibt bestehen.)")) return;
  try { await api(`/api/rewards/${encodeURIComponent(id)}`, "DELETE"); }
  catch (e) { alert(e.message); }
}

// --- Einstellungen ---
async function saveSettings() {
  if (Number($("set-random-min").value) > Number($("set-random-max").value))
    return showMsg("msg-settings", "Random Vote: „von“ darf nicht größer als „bis“ sein.", "err");
  try {
    await api("/api/settings", "POST", {
      min_match_score: Number($("set-score").value),
      manual_vote_user: $("set-manual-user").value.trim(),
      autostart_bot: $("set-autostart").checked,
      refund_unmatched: $("set-refund").checked,
      chat_commands: $("set-commands").checked,
      update_check: $("set-update").checked,
      random_min: Number($("set-random-min").value),
      random_max: Number($("set-random-max").value),
    });
    showMsg("msg-settings", "Gespeichert.", "ok");
  } catch (e) { showMsg("msg-settings", e.message, "err"); }
}

async function saveOpenAI() {
  try {
    const body = { model: $("set-model").value.trim() };
    const key = $("set-key").value.trim();
    if (key) body.api_key = key;
    await api("/api/openai", "POST", body);
    showMsg("msg-ai2", "AI-Einstellungen gespeichert.", "ok");
    $("set-key").value = "";
  } catch (e) { showMsg("msg-ai2", e.message, "err"); }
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

// --- Start ---
connectWS();
loadStandings();
loadUnmatched();
loadSessions();
setInterval(loadStandings, 20000); // Ranking regelmäßig auffrischen
