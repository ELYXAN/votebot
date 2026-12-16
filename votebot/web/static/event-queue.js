// Votes → Warteschlange (Subs, Bits …) oben auf der Votes-Seite und Votes → Event-Regeln.
// Wird vor app.js geladen; app.js ruft eventsChanged() bei jedem Status vom Server.

const EQ_ICON = {
  sub: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5l2.6 5.3 5.8.8-4.2 4.1 1 5.8L12 16.8l-5.2 2.7 1-5.8-4.2-4.1 5.8-.8z"/></svg>',
  resub: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5l2.6 5.3 5.8.8-4.2 4.1 1 5.8L12 16.8l-5.2 2.7 1-5.8-4.2-4.1 5.8-.8z"/><path d="M12 9.5v3.5l2 1.2"/></svg>',
  gift: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="8" width="17" height="4" rx="1"/><path d="M5 12v8h14v-8M12 8v12"/><path d="M12 8c-1.2-2.6-4.8-3.6-5.4-1.6C6 8.3 9.6 8 12 8zM12 8c1.2-2.6 4.8-3.6 5.4-1.6.6 1.9-3 1.6-5.4 1.6z"/></svg>',
  bits: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l7 6.5-7 11.5-7-11.5z"/><path d="M5 9.5h14M12 3l-2.5 6.5L12 21l2.5-11.5z"/></svg>',
  pencil: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/></svg>',
  x: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>',
};
// Farben der Zeilen im Zuordnungs-Formular (Segment-Balken), aus dem Marken-Verlauf
const EQ_SEG = ["#4a9eff", "#e46fd1", "#34d6c6", "#ff9a63", "#8b7bff"];

let _eq = null;            // letzter Stand vom Server (/api/events)
let _eqVersion = null;
let _eqForm = null;        // offenes Zuordnungs-Formular: {id, rows: [{game, votes}]}
let _eqEdit = null;        // Event, dessen Votes gerade geändert werden
let _eqDoneOpen = false;
let _eqBusy = false;
let _unmGroups = 0, _eqOpenCount = 0;

function updateVotesBadge() { setBadge("nav-votes", _unmGroups + _eqOpenCount); }

function eventsChanged(count, version, state, botRunning) {
  // Server ohne Warteschlange (alte Version läuft noch, Seite schon neu geladen): ausblenden
  $("eq-panel").hidden = version === undefined;
  if (version === undefined) return;
  _eqOpenCount = count;
  updateVotesBadge();
  setText("eq-count", count ? String(count) : "");
  renderEqState(state, botRunning);
  if (version !== _eqVersion) {
    _eqVersion = version;
    loadEvents();
  }
}

async function loadEvents() {
  try { _eq = await api("/api/events"); }
  catch (e) { return showMsg("msg-eq", e.message, "err"); }
  renderEvents();
  renderEventRules();
}

function setEq(res) {
  // Antworten der Event-API enthalten immer den neuen Stand
  if (res && res.open) { _eq = res; renderEvents(); renderEventRules(); }
}

// --- Verbindung -------------------------------------------------------------------
let _eqState = null;
function renderEqState(state, botRunning) {
  const key = `${state}|${botRunning}`;
  if (key === _eqState) return;
  _eqState = key;
  const [cls, text, title] = !botRunning
    ? ["off", "Tally gestoppt", "Neue Subs und Bits kommen erst an, wenn Tally läuft."]
    : state === "live" ? ["ok", "Twitch verbunden", "Subs und Bits kommen in Echtzeit an."]
    : state === "connecting" ? ["warn", "Verbindet …", "Die Echtzeit-Verbindung zu Twitch ist gerade unterbrochen. Subs und Bits aus dieser Zeit kommen nicht an, Tally verbindet sich neu."]
    : state === "missing_scope" ? ["warn", "Berechtigung fehlt", "Dem Broadcaster-Konto fehlt die Berechtigung, den Chat zu lesen. Bitte in der Einrichtung neu anmelden."]
    : state === "error" ? ["warn", "Twitch nicht verbunden", "Subs und Bits konnten nicht abonniert werden. Tally versucht es beim nächsten Verbindungsaufbau erneut."]
    : ["off", "Event-Regeln aus", "Alle Event-Regeln sind ausgeschaltet."];
  const el = $("eq-state");
  el.className = "eq-state " + cls;
  el.title = title;
  el.innerHTML = `<span class="dot ${cls === "ok" ? "ok" : cls === "warn" ? "warn" : "off"}"></span>${esc(text)}`;
  setText("er-state", title);
}

// --- Liste ------------------------------------------------------------------------
function eqAgo(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "gerade eben";
  if (s < 3600) return `vor ${Math.floor(s / 60)} Min.`;
  if (s < 6 * 3600) return `vor ${Math.floor(s / 3600)} Std.`;
  return fmtTime(ts);
}

function eqTag(e) {
  if (e.test) return "Test";
  if (e.kind === "gift") return (e.count || 1) > 1 ? "Sub-Bombe" : "Geschenk-Sub";
  if (e.kind === "sub") return e.tier === "prime" ? "Prime" : "Sub";
  return e.label || "Event";
}

function renderEvents() {
  const d = _eq;
  if (!d) return;
  const open = d.open || [];
  if (_eqForm && !open.some(e => e.id === _eqForm.id)) _eqForm = null;
  if (_eqEdit && !open.some(e => e.id === _eqEdit)) _eqEdit = null;
  const total = open.reduce((a, e) => a + e.remaining, 0);
  setText("eq-sub", open.length
    ? `${open.length === 1 ? "1 Event wartet" : `${open.length} Events warten`} auf Zuordnung, zusammen ${fmtNum(total)} Votes. Frag nach den Wunschspielen und verteile die Votes.`
    : "Subs und Bits warten hier, bis du ihre Votes einem oder mehreren Spielen zuordnest.");
  $("eq-list").innerHTML = open.length ? open.map(eqItem).join("")
    : '<div class="li-empty eq-empty">Gerade ist nichts offen. Neue Subs und Bits erscheinen hier automatisch.</div>';
  renderEqDone();
}

function eqItem(e) {
  const formOpen = _eqForm && _eqForm.id === e.id, editOpen = _eqEdit === e.id;
  const sub = [esc(e.detail)];
  if (e.boost > 1) sub.push(`<span class="eq-boost">🔥 Event ×${e.boost}</span>`);
  sub.push(esc(eqAgo(e.ts)));
  if (e.asked_at) sub.push('<span class="eq-asked">nachgefragt</span>');
  const allocs = (e.allocations || []).length
    ? `<span class="eq-allocs">${e.allocations.map(a => `<span class="eq-alloc"><b>${fmtNum(a.votes)}</b> ${esc(a.game)}</span>`).join("")}</span>` : "";
  const anon = !e.user_id && !e.test;
  const act = formOpen || editOpen ? "" : `
      <button class="small secondary" data-act="ask"${anon ? ' disabled title="Anonym: Tally kann niemanden im Chat ansprechen"' : ' title="Im Chat nach den Wunschspielen fragen"'}>${e.asked_at ? "Nochmal fragen" : "Nachfragen"}</button>
      <button class="small" data-act="assign">Zuordnen</button>
      <button class="icon-btn" data-act="edit" title="Votes ändern" aria-label="Votes von ${esc(e.user)} ändern">${EQ_ICON.pencil}</button>
      <button class="icon-btn danger-hover" data-act="dismiss" title="Verwerfen" aria-label="Event von ${esc(e.user)} verwerfen">${EQ_ICON.x}</button>`;
  const votes = `<span class="eq-votes"><b>${fmtNum(e.remaining)}</b><small>${e.allocated ? `von ${fmtNum(e.votes)} offen` : "Votes"}</small></span>`;
  const form = formOpen ? eqFormHtml(e) : editOpen ? `<div class="li-form eq-edit">
      <label>Votes für dieses Event</label>
      <div class="tool-row"><input type="number" data-f="total" min="${Math.max(1, e.allocated)}" max="100000" value="${e.votes}" aria-label="Votes">
      <button class="small" data-act="edit-ok">Speichern</button><button class="small ghost" data-act="edit-cancel">Abbrechen</button></div>
      <p class="hint">Zum Beispiel als Bonus oder wenn eine Regel nicht passt.${e.allocated ? ` Mindestens ${fmtNum(e.allocated)}, so viele sind schon zugeordnet.` : ""}</p>
    </div>` : "";
  return `<div class="li eq-item ${e.kind}${e.test ? " test" : ""}${formOpen || editOpen ? " open" : ""}" data-id="${esc(e.id)}">
    <span class="li-lead eq-lead ${esc(e.kind)}" title="Twitch">${EQ_ICON[e.kind] || EQ_ICON.sub}</span>
    <span class="li-main"><b>${esc(e.user)}<span class="li-tag eq-tag ${esc(e.kind)}">${esc(eqTag(e))}</span></b>
      <small>${sub.join(" · ")}</small>${allocs}</span>
    ${votes}
    <span class="li-act">${act}</span>
    ${form}
  </div>`;
}

// --- Zuordnen ---------------------------------------------------------------------
function eqFormHtml(e) {
  const games = gameNames();
  const rows = _eqForm.rows.map((r, i) => {
    const opts = games.map(g => `<option value="${esc(g)}"${g === r.game ? " selected" : ""}>${esc(g)}</option>`).join("");
    return `<div class="eq-row" data-i="${i}">
      <span class="eq-dot" style="background:${EQ_SEG[i % EQ_SEG.length]}"></span>
      <span class="unm-select"><select data-f="game" aria-label="Spiel ${i + 1}"><option value="">Spiel wählen …</option>${opts}</select></span>
      <input type="number" data-f="votes" min="1" max="${e.remaining}" value="${r.votes}" aria-label="Votes für Spiel ${i + 1}">
      <button class="small ghost" data-act="rest" title="Alle noch offenen Votes in diese Zeile">Rest</button>
      <button class="icon-btn danger-hover" data-act="row-del" title="Zeile entfernen" aria-label="Zeile ${i + 1} entfernen"${_eqForm.rows.length < 2 ? " disabled" : ""}>${EQ_ICON.x}</button>
    </div>`;
  }).join("");
  return `<div class="li-form eq-form">
    <div class="eq-rows">${rows}</div>
    <div class="eq-split"><div class="eq-bar" aria-hidden="true"></div><span class="eq-left"></span></div>
    <div class="eq-form-act">
      <button class="small secondary" data-act="row-add">+ Weiteres Spiel</button>
      <span class="grow"></span>
      <button class="small ghost" data-act="form-cancel">Abbrechen</button>
      <button class="small" data-act="book">${e.test ? "Test verbuchen" : "Verbuchen"}</button>
    </div>
  </div>`;
}

// Balken, Rest-Anzeige und Knopf nachziehen, ohne das Formular neu zu bauen (Fokus bleibt)
function eqFormRefresh() {
  if (!_eqForm) return;
  const e = (_eq.open || []).find(x => x.id === _eqForm.id), item = document.querySelector(`.eq-item[data-id="${CSS.escape(_eqForm.id)}"]`);
  if (!e || !item) return;
  const used = _eqForm.rows.reduce((a, r) => a + (Math.max(0, Number(r.votes) || 0)), 0);
  const left = e.remaining - used, scale = Math.max(e.remaining, used) || 1;
  item.querySelector(".eq-bar").innerHTML = _eqForm.rows.map((r, i) => {
    const v = Math.max(0, Number(r.votes) || 0);
    return v ? `<span style="width:${(v / scale) * 100}%;background:${EQ_SEG[i % EQ_SEG.length]}" title="${esc(r.game || "Spiel " + (i + 1))}: ${fmtNum(v)}"></span>` : "";
  }).join("") + (left > 0 ? `<span class="rest" style="width:${(left / scale) * 100}%"></span>` : "");
  const lbl = item.querySelector(".eq-left");
  lbl.className = "eq-left" + (left < 0 ? " over" : left === 0 ? " full" : "");
  lbl.textContent = left < 0 ? `${fmtNum(-left)} zu viel` : left === 0 ? "Alle Votes verteilt" : `${fmtNum(left)} bleiben offen`;
  item.querySelector('[data-act="book"]').disabled = left < 0 || used === 0 || _eqBusy;
}

function eqReadForm() {
  if (!_eqForm) return;
  document.querySelectorAll(`.eq-item[data-id="${CSS.escape(_eqForm.id)}"] .eq-row`).forEach(row => {
    const r = _eqForm.rows[Number(row.dataset.i)];
    if (!r) return;
    r.game = row.querySelector('[data-f="game"]').value;
    r.votes = row.querySelector('[data-f="votes"]').value;
  });
}

function eqRerender() {
  renderEvents();
  eqFormRefresh();
}

$("eq-list").addEventListener("input", (ev) => {
  if (!ev.target.closest(".eq-form")) return;
  eqReadForm();
  eqFormRefresh();
});
$("eq-list").addEventListener("change", (ev) => {
  if (!ev.target.closest(".eq-form")) return;
  eqReadForm();
  eqFormRefresh();
});

$("eq-panel").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn || btn.disabled) return;
  const act = btn.dataset.act;
  if (act === "done-toggle") { _eqDoneOpen = !_eqDoneOpen; return renderEqDone(); }
  const item = btn.closest("[data-id]");
  if (!item) return;
  const id = item.dataset.id;
  const e = [...(_eq.open || []), ...(_eq.done || [])].find(x => x.id === id);
  if (!e) return;
  if (act === "assign") {
    _eqEdit = null;
    _eqForm = { id, rows: [{ game: "", votes: e.remaining }] };
    eqRerender();
    const sel = item.parentNode.querySelector(`.eq-item[data-id="${CSS.escape(id)}"] .dd-btn`);
    if (sel) sel.focus();
  } else if (act === "form-cancel") {
    _eqForm = null; renderEvents();
  } else if (act === "row-add") {
    eqReadForm();
    const used = _eqForm.rows.reduce((a, r) => a + (Number(r.votes) || 0), 0);
    _eqForm.rows.push({ game: "", votes: Math.max(0, e.remaining - used) || "" });
    eqRerender();
  } else if (act === "row-del") {
    eqReadForm();
    _eqForm.rows.splice(Number(btn.closest(".eq-row").dataset.i), 1);
    eqRerender();
  } else if (act === "rest") {
    eqReadForm();
    const i = Number(btn.closest(".eq-row").dataset.i);
    const others = _eqForm.rows.reduce((a, r, j) => a + (j === i ? 0 : (Number(r.votes) || 0)), 0);
    _eqForm.rows[i].votes = Math.max(0, e.remaining - others);
    eqRerender();
  } else if (act === "book") {
    eqReadForm();
    await eqBook(e);
  } else if (act === "ask") {
    await eqAsk(e, btn);
  } else if (act === "edit") {
    _eqForm = null; _eqEdit = id; renderEvents();
  } else if (act === "edit-cancel") {
    _eqEdit = null; renderEvents();
  } else if (act === "edit-ok") {
    const votes = Number(item.querySelector('[data-f="total"]').value);
    try {
      setEq(await api(`/api/events/${encodeURIComponent(id)}/votes`, "POST", { votes }));
      _eqEdit = null; renderEvents();
      showMsg("msg-eq", `${e.user} bekommt jetzt ${fmtNum(votes)} Votes.`, "ok");
    } catch (err) { showMsg("msg-eq", err.message, "err"); }
  } else if (act === "dismiss") {
    if (!await askConfirm({ title: "Event verwerfen?",
      text: `Die ${fmtNum(e.remaining)} offenen Votes von ${e.user} verfallen. Unter „Zuletzt erledigt“ kannst du das Event zurückholen.`,
      ok: "Verwerfen", danger: true })) return;
    try { setEq(await api(`/api/events/${encodeURIComponent(id)}/dismiss`, "POST", {})); }
    catch (err) { showMsg("msg-eq", err.message, "err"); }
  } else if (act === "restore") {
    try {
      setEq(await api(`/api/events/${encodeURIComponent(id)}/restore`, "POST", {}));
      showMsg("msg-eq", `Das Event von ${e.user} ist wieder offen.`, "ok");
    } catch (err) { showMsg("msg-eq", err.message, "err"); }
  }
});

async function eqBook(e) {
  if (_eqBusy) return;
  const rows = _eqForm.rows.map(r => ({ game: r.game, votes: r.votes }));
  _eqBusy = true;
  eqFormRefresh();
  try {
    const res = await api(`/api/events/${encodeURIComponent(e.id)}/book`, "POST", { allocations: rows });
    const list = (res.booked || []).map(b => `${fmtNum(b.votes)} → ${b.game}`).join(", ");
    _eqForm = null;
    setEq(res);
    showMsg("msg-eq", res.test ? `Test-Event: ${list}. Es wurde nichts verbucht.`
      : `Verbucht für ${e.user}: ${list}.${res.remaining ? ` Noch offen: ${fmtNum(res.remaining)}.` : ""}`, "ok");
    if (!res.test) loadStandings(true);
  } catch (err) {
    showMsg("msg-eq", err.message, "err");
    loadEvents();   // Teilweise verbucht? Dann zeigt die Liste den echten Stand
  } finally {
    _eqBusy = false;
    eqFormRefresh();
  }
}

async function eqAsk(e, btn) {
  btn.disabled = true;
  try {
    const res = await api(`/api/events/${encodeURIComponent(e.id)}/ask`, "POST", {});
    setEq(res);
    showMsg("msg-eq", res.test ? `Test: Im Chat stünde „${res.message}“` : `Im Chat gefragt: „${res.message}“`, "ok");
  } catch (err) { showMsg("msg-eq", err.message, "err"); btn.disabled = false; }
}

// --- Zuletzt erledigt ---------------------------------------------------------------
function renderEqDone() {
  const done = (_eq && _eq.done) || [];
  if (!done.length) { $("eq-done").innerHTML = ""; return; }
  $("eq-done").innerHTML = `<button class="li-more eq-done-toggle" data-act="done-toggle" aria-expanded="${_eqDoneOpen}">
      ${_eqDoneOpen ? "Zuletzt erledigt ausblenden" : `Zuletzt erledigt anzeigen (${done.length})`}</button>
    ${_eqDoneOpen ? `<div class="eq-done-list">${done.map(eqDoneItem).join("")}</div>` : ""}`;
}

function eqDoneItem(e) {
  const dismissed = e.status === "dismissed";
  const what = dismissed
    ? `verworfen${e.remaining ? ` · ${fmtNum(e.remaining)} Votes verfallen` : ""}`
    : (e.allocations || []).map(a => `${fmtNum(a.votes)} → ${a.game}`).join(", ");
  return `<div class="li eq-item done ${dismissed ? "dismissed" : ""}" data-id="${esc(e.id)}">
    <span class="li-lead eq-lead ${esc(e.kind)}">${EQ_ICON[e.kind] || EQ_ICON.sub}</span>
    <span class="li-main"><b>${esc(e.user)}<span class="li-tag eq-tag ${esc(e.kind)}">${esc(eqTag(e))}</span></b>
      <small title="${esc(what)}">${esc(e.detail)} · ${esc(what)} · ${esc(eqAgo(e.closed_at || e.ts))}</small></span>
    <span class="li-act">${dismissed ? '<button class="small ghost" data-act="restore">Zurückholen</button>' : ""}</span>
  </div>`;
}

// Zeitangaben („vor 3 Min.“) frisch halten, solange kein Formular offen ist
setInterval(() => {
  const view = document.querySelector('.view[data-view="votes"]');
  if (_eq && !_eqForm && !_eqEdit && view && !view.hidden) renderEvents();
}, 30000);

// --- Event-Regeln ---------------------------------------------------------------------
let _erPrefill = false, _erTimer = null;
const ER_KINDS = ["sub", "resub", "gift", "bits"];

function erInputs(kind) {
  const root = kind === "bits" ? document.querySelector('.er-bits[data-kind="bits"]')
    : document.querySelector(`#er-table tr[data-kind="${kind}"]`);
  return root ? [...root.querySelectorAll("[data-k]")] : [];
}

function renderEventRules() {
  if (!_eq) return;
  const s = _eq.settings || {};
  _erPrefill = true;
  for (const kind of ER_KINDS) {
    const rule = s[kind] || {};
    for (const el of erInputs(kind)) {
      const v = rule[el.dataset.k];
      if (el.type === "checkbox") el.checked = !!v;
      else if (el !== document.activeElement && String(el.value) !== String(v ?? "")) {
        el.value = v ?? "";
        el.dispatchEvent(new Event("input"));
      }
    }
    // Ausgeschaltete Regel: Zahlen abgedimmt
    const row = kind === "bits" ? null : document.querySelector(`#er-table tr[data-kind="${kind}"]`);
    if (row) row.classList.toggle("off", !rule.on);
  }
  if ($("er-ask") !== document.activeElement) $("er-ask").value = s.ask_text || "";
  $("er-announce").checked = s.announce !== false;
  $("er-alert").checked = s.alert !== false;
  const b = s.bits || {};
  const per = Number(b.per) || 100, votes = Number(b.votes) || 0;
  setText("er-bits-desc", `Beispiel: ${fmtNum(per * 5)} Bits = ${fmtNum(votes * 5)} Votes. Mehrere Cheers kurz hintereinander werden ein Event, Reste unter ${fmtNum(per)} Bits sammelt Tally pro Zuschauer.`);
  if (_eq.need_restart) showMsg("msg-er", "Damit die geänderten Regeln greifen, stoppe Tally einmal und starte es wieder.", "info");
  _erPrefill = false;
}

function erPayload() {
  const out = { ask_text: $("er-ask").value, announce: $("er-announce").checked, alert: $("er-alert").checked };
  for (const kind of ER_KINDS) {
    out[kind] = {};
    for (const el of erInputs(kind)) out[kind][el.dataset.k] = el.type === "checkbox" ? el.checked : el.value;
  }
  return out;
}

async function saveEventRules() {
  try {
    setEq(await api("/api/events/settings", "POST", erPayload()));
    if (!_eq.need_restart) showMsg("msg-er", "Gespeichert. Gilt für neue Events.", "ok");
  } catch (e) { showMsg("msg-er", e.message, "err"); }
}

document.querySelector('.pane[data-pane="eventrules"]').addEventListener("change", (ev) => {
  if (_erPrefill || !ev.target.matches("[data-k], #er-ask, #er-announce, #er-alert")) return;
  clearTimeout(_erTimer);
  _erTimer = setTimeout(saveEventRules, 400);
});

async function eventTest() {
  try {
    setEq(await api("/api/events/test", "POST", {}));
    showMsg("msg-er-set", "Die Test-Sub-Bombe liegt jetzt oben in der Warteschlange.", "ok");
  } catch (e) { showMsg("msg-er-set", e.message, "err"); }
}
