// Votes → YouTube: Vote-Befehle für den YouTube-Chat, Tally-Punkte für Aktivität, Punktestand.
// Wird vor app.js geladen; app.js ruft ytVotesViewChanged() beim Bereichswechsel
// und ytVotesChanged() bei neuem Status vom Server.

let _yv = null;
let _yvOpen = false;        // Tab gerade sichtbar
let _yvVersion = null;
let _yvPrefill = false;
let _yvTimer = null;
let _yvEditing = null;      // Zuschauer, dessen Punkte gerade geändert werden
let _yvCmds = [];           // Befehle, wie sie gerade im Formular stehen

function ytVotesViewChanged(name, pane) {
  _yvOpen = name === "votes" && pane === "youtube";
  if (_yvOpen) loadYtVotes();
}

function ytVotesChanged(version) {
  if (version === _yvVersion) return;
  _yvVersion = version;
  if (_yvOpen && !_yvEditing) loadYtVotes();
}

async function loadYtVotes() {
  try { _yv = await api("/api/ytvotes"); } catch (e) { return; }
  renderYtVotes();
}

function setYv(res) { if (res && res.settings) { _yv = res; renderYtVotes(); } }

function renderYtVotes() {
  const d = _yv, s = d.settings;
  _yvPrefill = true;
  $("yv-enabled").checked = !!s.enabled;
  $("yv-confirm").checked = !!s.confirm;
  $("yv-points-on").checked = !!s.points_enabled;
  for (const [id, v] of [["yv-per-tick", s.per_tick], ["yv-tick", s.tick_minutes], ["yv-active", s.active_minutes]]) {
    const el = $(id);
    if (el !== document.activeElement && String(el.value) !== String(v)) { el.value = v; el.dispatchEvent(new Event("input")); }
  }
  if ($("yv-name") !== document.activeElement) $("yv-name").value = s.points_name || "Punkte";
  // Befehle nur neu aufbauen, wenn gerade niemand darin tippt
  if (!$("yv-cmds").contains(document.activeElement)) { _yvCmds = s.commands.map(c => ({ ...c })); renderYvCommands(); }
  _yvPrefill = false;

  const hint = !d.chat_enabled
    ? 'Der YouTube-Chat ist aus. Schalte ihn unter <a href="#chat/sources">Live-Chat → Quellen</a> ein, sonst sieht Tally keine Befehle.'
    : !d.connected
    ? 'Votes zählen auch ohne YouTube-Konto, Tally kann dann aber nicht im Chat antworten (z. B. „Spiel nicht gefunden“ oder <code>!punkte</code>). Verbinden unter <a href="#chat/sources">Live-Chat → Quellen</a>.'
    : "";
  $("yv-hint").innerHTML = hint;
  $("yv-hint").classList.toggle("hidden", !hint || !s.enabled);
  setText("yv-sub", !s.enabled ? "Aus: Tally reagiert im YouTube-Chat nicht auf diese Befehle."
    : !d.bot_running ? "Zählt, sobald Tally läuft."
    : d.live ? "Livestream läuft, Befehle werden gezählt." : "Gerade kein YouTube-Livestream.");

  const perHour = s.tick_minutes ? Math.round(60 / s.tick_minutes) * s.per_tick : 0;
  setText("yv-points-example", s.points_enabled
    ? `Wer in den letzten ${s.active_minutes} Minuten geschrieben hat, bekommt alle ${s.tick_minutes} Minuten ${fmtNum(s.per_tick)} ${s.points_name}. Eine Stunde aktiv ≈ ${fmtNum(perHour)} ${s.points_name}.`
    : `Aus: Es werden keine ${s.points_name} vergeben. Befehle mit Kosten kann dann niemand nutzen.`);
  $("yv-points-set").classList.toggle("off", !s.points_enabled);
  renderYvList();
}

// --- Befehle ---------------------------------------------------------------------------
function renderYvCommands() {
  const s = _yv.settings;
  $("yv-cmds").innerHTML = _yvCmds.map((c, i) => `<tr data-i="${i}" class="${c.enabled ? "" : "off"}">
      <th scope="row"><input type="text" data-f="command" value="${esc(c.command)}" maxlength="21" aria-label="Befehl" spellcheck="false"></th>
      <td><input type="number" data-f="votes" min="1" max="1000" value="${c.votes}" aria-label="Votes je Einsatz"></td>
      <td><input type="number" data-f="per_stream" min="0" max="100" value="${c.per_stream}" aria-label="Wie oft pro Stream"></td>
      <td><input type="number" data-f="cooldown" min="0" max="240" value="${c.cooldown}" aria-label="Abklingzeit in Minuten"></td>
      <td><input type="number" data-f="cost" min="0" max="1000000" step="50" value="${c.cost}" aria-label="Kosten in ${esc(s.points_name)}"></td>
      <td><input type="checkbox" role="switch" data-f="enabled"${c.enabled ? " checked" : ""} aria-label="${esc(c.command)} aktiv"></td>
      <td><button class="icon-btn danger-hover" data-act="del" title="Befehl löschen" aria-label="${esc(c.command)} löschen">${EQ_ICON.x}</button></td>
    </tr>`).join("") || '<tr><td colspan="7" class="li-empty">Noch kein Vote-Befehl. Leg unten einen an.</td></tr>';
}

function yvReadCommands() {
  $("yv-cmds").querySelectorAll("tr[data-i]").forEach(tr => {
    const c = _yvCmds[Number(tr.dataset.i)];
    tr.querySelectorAll("[data-f]").forEach(el => {
      c[el.dataset.f] = el.type === "checkbox" ? el.checked : el.type === "number" ? Number(el.value) : el.value.trim();
    });
    tr.classList.toggle("off", !c.enabled);
  });
}

function yvAddCommand() {
  yvReadCommands();
  const names = new Set(_yvCmds.map(c => c.command));
  let n = 2, name = "!vote";
  while (names.has(name)) name = `!vote${n++}`;
  _yvCmds.push({ command: name, votes: 1, per_stream: 1, cooldown: 0, cost: 0, enabled: true });
  renderYvCommands();
  const inp = $("yv-cmds").querySelector(`tr[data-i="${_yvCmds.length - 1}"] input[data-f="command"]`);
  inp.focus(); inp.select();
  yvSave("msg-yv");
}

$("yv-cmds").addEventListener("click", (ev) => {
  const btn = ev.target.closest('button[data-act="del"]');
  if (!btn) return;
  yvReadCommands();
  _yvCmds.splice(Number(btn.closest("tr").dataset.i), 1);
  renderYvCommands();
  yvSave("msg-yv");
});

function yvPayload() {
  yvReadCommands();
  return {
    enabled: $("yv-enabled").checked, confirm: $("yv-confirm").checked, points_enabled: $("yv-points-on").checked,
    per_tick: $("yv-per-tick").value, tick_minutes: $("yv-tick").value, active_minutes: $("yv-active").value,
    points_name: $("yv-name").value, commands: _yvCmds,
  };
}

function yvSave(msgId) {
  clearTimeout(_yvTimer);
  _yvTimer = setTimeout(async () => {
    try {
      const res = await api("/api/ytvotes/settings", "POST", yvPayload());
      // Befehle aus der Antwort übernehmen (bereinigte Namen, IDs), Fokus bleibt
      _yvCmds = res.settings.commands.map(c => ({ ...c }));
      _yv = res;
      if (!$("yv-cmds").contains(document.activeElement)) renderYvCommands();
      else $("yv-cmds").querySelectorAll('input[data-f="command"]').forEach((el, i) => {
        if (el !== document.activeElement && _yvCmds[i]) el.value = _yvCmds[i].command;
      });
      renderYtVotes();
      showMsg(msgId, "Gespeichert.", "ok");
    } catch (e) { showMsg(msgId, e.message, "err"); }
  }, 500);
}

document.querySelector('.pane[data-pane="youtube"]').addEventListener("change", (ev) => {
  if (_yvPrefill || ev.target.closest("#yv-list") || ev.target.id === "yv-search") return;
  const inPoints = ev.target.closest("#yv-points-set") || ev.target.id === "yv-points-on";
  yvSave(inPoints ? "msg-yv-points" : "msg-yv");
});

// --- Punktestand -----------------------------------------------------------------------
function yvAgo(ts) {
  if (!ts) return "noch nie aktiv";
  const s = Date.now() / 1000 - ts;
  if (s < 90) return "gerade aktiv";
  if (s < 3600) return `vor ${Math.round(s / 60)} Min. aktiv`;
  if (s < 86400) return `vor ${Math.round(s / 3600)} Std. aktiv`;
  return `zuletzt am ${new Date(ts * 1000).toLocaleDateString("de-DE")}`;
}

function renderYvList() {
  const d = _yv, name = d.settings.points_name || "Punkte";
  const q = $("yv-search").value.trim().toLowerCase();
  const rows = (d.viewers || []).filter(v => !q || String(v.name || "").toLowerCase().includes(q));
  setText("yv-count", d.viewers.length ? String(d.viewers.length) : "");
  setText("yv-active-now", d.live ? `${d.active} gerade aktiv. Sortiert nach ${name}.` : `Sortiert nach ${name}.`);
  if (!rows.length) {
    $("yv-list").innerHTML = `<div class="li-empty">${q ? "Niemand gefunden." : "Noch niemand. Sobald im YouTube-Chat geschrieben wird, erscheinen die Zuschauer hier."}</div>`;
    return;
  }
  $("yv-list").innerHTML = rows.map((v, i) => {
    const edit = _yvEditing === v.id;
    return `<div class="li yv-row${edit ? " open" : ""}" data-id="${esc(v.id)}">
      <span class="li-lead count">${i + 1}</span>
      <span class="li-main"><b>${esc(v.name || "?")}</b><small>${esc(yvAgo(v.last_seen))} · ${fmtNum(v.earned || 0)} gesammelt · ${fmtNum(v.spent || 0)} ausgegeben</small></span>
      <span class="li-act">${edit
        ? `<input type="number" data-f="points" min="0" max="1000000" value="${v.points || 0}" aria-label="${esc(name)}"><button class="small" data-act="save">Speichern</button><button class="small ghost" data-act="cancel">Abbrechen</button>`
        : `<span class="li-pill">${fmtNum(v.points || 0)} ${esc(name)}</span><button class="icon-btn" data-act="edit" title="${esc(name)} ändern" aria-label="${esc(name)} von ${esc(v.name)} ändern">${EQ_ICON.pencil}</button>`}</span>
    </div>`;
  }).join("");
}

$("yv-search").addEventListener("input", () => _yv && renderYvList());

$("yv-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const id = btn.closest("[data-id]").dataset.id;
  if (btn.dataset.act === "edit") { _yvEditing = id; renderYvList(); btn.closest("[data-id]"); }
  else if (btn.dataset.act === "cancel") { _yvEditing = null; renderYvList(); }
  else if (btn.dataset.act === "save") {
    const points = Number(btn.closest("[data-id]").querySelector('[data-f="points"]').value);
    try {
      setYv(await api(`/api/ytvotes/points/${encodeURIComponent(id)}`, "POST", { points }));
      _yvEditing = null; renderYvList();
      showMsg("msg-yv-list", "Gespeichert.", "ok");
    } catch (e) { showMsg("msg-yv-list", e.message, "err"); }
  }
});

async function yvResetPoints() {
  const name = (_yv && _yv.settings.points_name) || "Punkte";
  if (!await askConfirm({ title: `Alle ${name} auf 0?`,
    text: `Alle Zuschauer verlieren ihre gesammelten ${name}. Das lässt sich nicht rückgängig machen.`,
    ok: "Auf 0 setzen", danger: true })) return;
  try { setYv(await api("/api/ytvotes/points-reset", "POST", {})); showMsg("msg-yv-list", `Alle ${name} stehen auf 0.`, "ok"); }
  catch (e) { showMsg("msg-yv-list", e.message, "err"); }
}

// „vor X Min. aktiv“ frisch halten
setInterval(() => { if (_yvOpen && !_yvEditing) loadYtVotes(); }, 30000);
