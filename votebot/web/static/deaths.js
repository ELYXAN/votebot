// Death Counter: Zähler je Spiel, automatische Erkennung (OBS), Overlay, Kürzel & Chat.
// Wird vor app.js geladen; app.js ruft deathsViewChanged() beim Bereichswechsel.

let _dc = null;              // letzter Stand vom Server (/api/deaths)
let _dcTimer = null;
let _dcPane = null;
let _dcInView = false;
let _dcPrefill = false;
let _dcSources = null;       // Quellen aus OBS
let _dcSnap = null;          // {id, width, height}
let _dcSel = null;           // markierter Rahmen {x, y, w, h} (0–1)
let _dcCapture = null;       // Name des Kürzels, das gerade aufgenommen wird
let _dcListKey = "";

const DC_SOURCE = {
  dashboard: ["Dashboard", '<svg class="ic" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="13" rx="2.5"/><path d="M8 21h8M12 17v4"/></svg>'],
  hotkey: ["Tastenkürzel", '<svg class="ic" viewBox="0 0 24 24"><rect x="2.5" y="6" width="19" height="12" rx="2.5"/><path d="M6.5 10h1M10 10h1M13.5 10h1M17 10h.5M7.5 14h9"/></svg>'],
  remote: ["Adresse", '<svg class="ic" viewBox="0 0 24 24"><path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/></svg>'],
  chat: ["Chat", '<svg class="ic" viewBox="0 0 24 24"><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H10l-4.5 4v-4A1.5 1.5 0 0 1 4 14.5z"/></svg>'],
  auto: ["Erkannt", '<svg class="ic" viewBox="0 0 24 24"><path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/></svg>'],
};

const dcWord = (n) => (n === 1 ? "Tod" : "Tode");
const dcFmt = (n) => Number(n || 0).toLocaleString("de-DE");

// --- Laden ------------------------------------------------------------------
async function loadDeaths() {
  const live = _dcInView && _dcPane === "auto";
  try { _dc = await api("/api/deaths" + (live ? "?live=1" : "")); }
  catch (e) { return; }
  renderDeaths();
}

function deathsViewChanged(name, pane) {
  const inView = name === "deaths";
  _dcPane = inView ? pane : null;
  clearInterval(_dcTimer);
  // In der Erkennung schneller nachfragen (Live-Wert), sonst gemächlich.
  _dcTimer = setInterval(loadDeaths, inView ? (pane === "auto" ? 700 : 2000) : 15000);
  if (inView) loadDeaths();
  if (inView && pane === "auto" && !_dcSources && _dc && _dc.settings.auto.source) deathsObsConnect(true);
  _dcInView = inView;
  const frame = $("dc-ov-frame");
  if (frame) {
    if (inView && pane === "overlay") { if (!frame.getAttribute("src")) frame.src = "/overlay/deaths"; }
    else frame.removeAttribute("src");
    watchOverlayFrame(frame, inView && pane === "overlay");
  }
  if (!(inView && pane === "control")) dcStopCapture();
}

// --- Darstellung ------------------------------------------------------------
function renderDeaths() {
  const d = _dc;
  if (!d) return;
  const det = d.detector || {};
  $("nav-deaths")?.classList.toggle("hidden", !(d.enabled && det.counting && det.status === "watching"));
  const en = $("dc-enabled");
  if (document.activeElement !== en) en.checked = !!d.enabled;
  setText("dc-enabled-txt", d.enabled ? "Eingeschaltet" : "Ausgeschaltet");
  $("dc-off").classList.toggle("hidden", !!d.enabled);

  // Zähler
  setText("dc-game", d.game_label);
  $("dc-follow").classList.toggle("hidden", !(d.follow_tracker && d.tracker_game && d.tracker_game === d.game));
  const countEl = $("dc-count");
  if (countEl.textContent !== String(dcFmt(d.count))) {
    countEl.textContent = dcFmt(d.count);
    countEl.classList.remove("bump"); void countEl.offsetWidth; countEl.classList.add("bump");
  }
  setText("dc-count-word", dcWord(d.count));
  const sub = [];
  sub.push(d.session ? `Diese Session: <b>${dcFmt(d.session)}</b>` : "Diese Session: noch keiner");
  if (d.total !== d.count) sub.push(`Alle Spiele zusammen: <b>${dcFmt(d.total)}</b>`);
  $("dc-sub").innerHTML = sub.join('<span class="dot-sep">·</span>');
  const follow = $("dc-follow-sw");
  if (document.activeElement !== follow) follow.checked = !!d.follow_tracker;
  follow.closest("label").title = d.tracker_game ? `Trophy-Tracker: ${d.tracker_game}` : "Im Trophy-Tracker ist gerade kein Spiel gewählt.";
  renderDeathLists(d);

  // Automatisch
  renderDeathsAuto(d);
  renderDeathsOverlaySettings(d);
  renderDeathsControl(d);
}

function dcAgo(ts) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (s < 10) return "gerade eben";
  if (s < 60) return `vor ${s} s`;
  if (s < 3600) return `vor ${Math.round(s / 60)} min`;
  if (s < 86400) return `vor ${Math.round(s / 3600)} h`;
  return new Date(ts * 1000).toLocaleDateString("de-DE");
}

function renderDeathLists(d) {
  const key = JSON.stringify([d.games, d.events.map(e => e.seq), Math.floor(Date.now() / 30000)]);
  if (key === _dcListKey) return;
  _dcListKey = key;
  $("dc-games").innerHTML = d.games.map(g => `
    <div class="li dc-game${g.current ? " next" : ""}" data-game="${esc(g.name)}">
      <span class="li-lead num">${dcFmt(g.count)}</span>
      <span class="li-main"><b>${esc(g.label)}</b><small>${g.count} ${dcWord(g.count)}${g.templates ? ` · ${g.templates} Todesbild${g.templates === 1 ? "" : "er"}` : ""}${g.last_at ? ` · zuletzt ${esc(dcAgo(g.last_at))}` : ""}</small></span>
      <span class="li-act">${g.current ? '<span class="li-tag">aktuell</span>' : '<button class="small secondary" data-act="pick">Wählen</button>'}
        <button class="icon-btn" data-act="edit" title="Zähler ändern" aria-label="Zähler ändern"><svg class="ic" viewBox="0 0 24 24"><path d="M4 20l4.5-1 10-10a2.1 2.1 0 0 0-3-3l-10 10z"/></svg></button>
        ${g.count || g.templates ? `<button class="icon-btn" data-act="del" title="Zähler löschen" aria-label="Zähler löschen"><svg class="ic" viewBox="0 0 24 24"><path d="M5 7h14M10 7V4.5h4V7M7 7l1 13h8l1-13"/></svg></button>` : ""}
      </span>
    </div>`).join("");
  const list = $("dc-game-list");
  list.innerHTML = [...new Set([d.tracker_game, ...d.games.map(g => g.name)].filter(Boolean))].map(n => `<option value="${esc(n)}">`).join("");

  setText("dc-events-sub", d.session_started ? `Session seit ${new Date(d.session_started * 1000).toLocaleString("de-DE", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })} Uhr.` : "Wer oder was den Tod gemeldet hat.");
  $("dc-events").innerHTML = d.events.length ? d.events.slice(0, 12).map(e => {
    const [label, icon] = DC_SOURCE[e.source] || DC_SOURCE.dashboard;
    const who = e.source === "chat" && e.user ? e.user : label;
    const extra = e.score != null ? ` · ${Math.round(e.score * 100)} % Übereinstimmung` : "";
    return `<div class="li dc-ev${e.delta < 0 ? " minus" : ""}">
      <span class="li-lead dc-src s-${esc(e.source)}" title="${esc(label)}">${icon}</span>
      <span class="li-main"><b>${e.delta < 0 ? "Tod abgezogen" : `Tod Nr. ${dcFmt(e.count)}`}<span class="dc-ev-game">${esc(e.game || "Ohne Spiel")}</span></b><small>${esc(who)}${esc(extra)}</small></span>
      <span class="li-act"><span class="tr-when">${esc(dcAgo(e.ts))}</span></span>
    </div>`;
  }).join("") : '<div class="li-empty">Noch kein Tod gezählt. Viel Glück!</div>';
}

$("dc-games").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const game = btn.closest(".dc-game").dataset.game;
  const g = (_dc.games || []).find(x => x.name === game) || {};
  const label = g.label || game || "Ohne Spiel";
  try {
    if (btn.dataset.act === "pick") {
      await api("/api/deaths/game", "POST", { game });
      toast(`Zähler für ${label} ist aktiv.`);
    } else if (btn.dataset.act === "edit") {
      const v = await dcAskNumber(`Zähler für ${label}`, g.count || 0);
      if (v === null) return;
      await api("/api/deaths/set", "POST", { game, count: v });
      toast("Zähler geändert.");
    } else if (btn.dataset.act === "del") {
      const ok = await askConfirm({ title: `Zähler für ${label} löschen?`, text: `Der Stand (${g.count} ${dcWord(g.count)}) und alle Todesbilder dieses Spiels werden gelöscht.`, ok: "Löschen", danger: true });
      if (!ok) return;
      await api("/api/deaths/games/delete", "POST", { game });
      toast("Zähler gelöscht.");
    }
  } catch (e) { showAlert(e.message); }
  loadDeaths();
});

// Kleiner Dialog mit Zahlenfeld (eigener Dialog statt prompt())
function dcAskNumber(title, value) {
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog");
    dlg.className = "app-dialog";
    dlg.innerHTML = `<form method="dialog"><h3 class="dlg-title"></h3>
      <div class="dlg-text"><p>Neuer Stand (0–999.999):</p><input type="number" min="0" max="999999" step="1" class="dc-num"></div>
      <div class="dlg-actions"><button type="submit" value="cancel" class="ghost">Abbrechen</button><button type="submit" value="ok">Übernehmen</button></div></form>`;
    dlg.querySelector(".dlg-title").textContent = title;
    const input = dlg.querySelector("input");
    input.value = value;
    dlg.addEventListener("click", (ev) => { if (ev.target === dlg) dlg.close("cancel"); });
    dlg.addEventListener("close", () => {
      const v = Math.round(Number(input.value));
      resolve(dlg.returnValue === "ok" && input.value !== "" && v >= 0 ? Math.min(999999, v) : null);
      dlg.remove();
    });
    document.body.appendChild(dlg);
    dlg.showModal();
    input.select();
  });
}

async function deathsAdd(delta) {
  try {
    const r = await api("/api/deaths/add", "POST", { delta });
    if (!r.counted && delta < 0) toast("Der Zähler steht schon bei 0.", "info");
  } catch (e) { showAlert(e.message); }
  loadDeaths();
}

async function deathsPickGame() {
  const name = ($("dc-game-input").value || "").trim();
  if (!name) return $("dc-game-input").focus();
  try { await api("/api/deaths/game", "POST", { game: name }); toast(`Zähler für ${name} ist aktiv.`); $("dc-game-input").value = ""; }
  catch (e) { showAlert(e.message); }
  loadDeaths();
}

$("dc-follow-sw").addEventListener("change", async (ev) => {
  try { await api("/api/deaths/game", "POST", { follow: ev.target.checked }); }
  catch (e) { showAlert(e.message); }
  loadDeaths();
});

async function deathsNewSession() {
  const ok = await askConfirm({ title: "Neue Session beginnen?", text: "Der Session-Zähler startet wieder bei 0. Die Zähler der Spiele bleiben, wie sie sind.\n\nEine neue Session beginnt auch von selbst, wenn 4 Stunden lang kein Tod gezählt wurde.", ok: "Neue Session" });
  if (!ok) return;
  try { await api("/api/deaths/session/new", "POST"); toast("Neue Session begonnen."); }
  catch (e) { showAlert(e.message); }
  loadDeaths();
}

$("dc-enabled").addEventListener("change", async (ev) => {
  await deathsSave({ enabled: ev.target.checked }, null);
  toast(ev.target.checked ? "Death Counter eingeschaltet." : "Death Counter ausgeschaltet.");
});

async function deathsSave(patch, msgId = null) {
  try {
    const r = await api("/api/deaths/settings", "POST", patch);
    if (msgId) showMsg(msgId, "Gespeichert.", "ok");
    loadDeaths();
    return r;
  } catch (e) {
    if (msgId) showMsg(msgId, e.message, "err"); else showAlert(e.message);
    loadDeaths();
    return null;
  }
}

// Felder nur füllen, wenn man nicht gerade darin tippt
function dcFill(id, value) {
  const el = $(id);
  if (!el || el === document.activeElement || el.closest(".dd.open") || String(el.value) === String(value ?? "")) return;
  el.value = value ?? "";
  el.dispatchEvent(new Event("change"));
}

// --- Automatisch ------------------------------------------------------------
function renderDeathsAuto(d) {
  const s = d.settings, a = s.auto, det = d.detector || {};
  _dcPrefill = true;
  dcFill("dc-obs-host", s.obs.host);
  dcFill("dc-obs-port", s.obs.port);
  dcFill("dc-threshold", a.threshold);
  dcFill("dc-cooldown", a.cooldown);
  if ($("dc-auto-on") !== document.activeElement) $("dc-auto-on").checked = !!a.enabled;
  _dcPrefill = false;
  $("dc-obs-pw").placeholder = s.obs.password_set ? "•••••••• (gespeichert)" : "Server-Passwort";
  renderDeathsSources(a.source);
  setText("dc-auto-game", d.game_label);

  // Todesbilder
  $("dc-tpls").innerHTML = d.templates.length ? `<div class="dc-tpl-head">Gespeicherte Todesbilder</div><div class="dc-tpl-grid">${d.templates.map(t => `
    <div class="dc-tpl${det.best === t.id && det.score >= a.threshold / 100 ? " hit" : ""}" data-id="${esc(t.id)}">
      <img src="${esc(t.preview)}" alt="Todesbild">
      <div class="dc-tpl-foot"><small>${esc(new Date(t.created * 1000).toLocaleDateString("de-DE"))}</small>
        <button class="icon-btn" data-act="del-tpl" title="Todesbild löschen" aria-label="Todesbild löschen"><svg class="ic" viewBox="0 0 24 24"><path d="M5 7h14M10 7V4.5h4V7M7 7l1 13h8l1-13"/></svg></button></div>
    </div>`).join("")}</div>`
    : `<div class="dc-tpl-empty">Für ${esc(d.game_label)} ist noch kein Todesbild gespeichert.</div>`;

  // Live-Wert
  const pct = Math.round((det.score || 0) * 100);
  const watching = det.status === "watching";
  $("dc-meter-fill").style.width = (watching ? pct : 0) + "%";
  $("dc-meter-th").style.left = a.threshold + "%";
  $("dc-meter").classList.toggle("over", watching && pct >= a.threshold);
  setText("dc-meter-val", watching ? `${pct} %` : "–");
  const recentHit = det.last_hit && Date.now() / 1000 - det.last_hit < 4;
  const desc = det.status === "error" ? `⚠️ ${det.message}`
    : det.status === "idle" || det.status === "connecting" ? det.message
    : recentHit ? (det.counting ? "💀 Tod erkannt und gezählt!" : "💀 Würde jetzt zählen (automatisches Zählen ist aus).")
    : watching ? "Live-Wert des Vergleichs. Im Spiel liegt er meist weit unten und springt beim Todesbildschirm nach oben."
    : "Wird angezeigt, sobald OBS verbunden, eine Quelle gewählt und ein Todesbild gespeichert ist.";
  const el = $("dc-meter-desc");
  el.textContent = desc;
  el.classList.toggle("err", det.status === "error");
  el.classList.toggle("hit", !!recentHit && det.status === "watching");
}

function renderDeathsSources(current) {
  const sel = $("dc-source");
  const list = _dcSources || (current ? [{ name: current, kind: "" }] : []);
  const key = JSON.stringify([list, current]);
  if (sel.dataset.key === key) return;
  sel.dataset.key = key;
  const inputs = list.filter(x => !x.scene), scenes = list.filter(x => x.scene);
  const opt = (x) => `<option value="${esc(x.name)}"${x.name === current ? " selected" : ""}>${esc(x.name)}</option>`;
  sel.innerHTML = (current ? "" : `<option value="" selected>${_dcSources ? "– Quelle wählen –" : "– erst verbinden –"}</option>`) +
    (inputs.length ? `<optgroup label="Quellen">${inputs.map(opt).join("")}</optgroup>` : "") +
    (scenes.length ? `<optgroup label="Szenen">${scenes.map(opt).join("")}</optgroup>` : "");
  sel.dispatchEvent(new Event("change"));
}

async function deathsObsConnect(quiet = false) {
  const btn = $("btn-dc-obs");
  btn.disabled = true;
  if (!quiet) showMsg("msg-dc-obs", "Verbinde mit OBS …", "info");
  try {
    const r = await api("/api/deaths/obs/test", "POST");
    _dcSources = r.sources || [];
    $("dc-source").dataset.key = "";
    showMsg("msg-dc-obs", `Verbunden (obs-websocket ${r.version || "?"}), ${_dcSources.length} Quellen gefunden.${_dc && !_dc.settings.auto.source ? " Jetzt die Quelle mit dem Spielbild wählen." : ""}`, "ok");
  } catch (e) { if (!quiet) showMsg("msg-dc-obs", e.message, "err"); }
  btn.disabled = false;
  loadDeaths();
}

// Verbindungsdaten speichern, sobald ein Feld verlassen wird
for (const id of ["dc-obs-host", "dc-obs-port", "dc-obs-pw"]) {
  $(id).addEventListener("change", async (ev) => {
    if (_dcPrefill) return;
    const patch = { obs: {} };
    if (id === "dc-obs-host") patch.obs.host = $("dc-obs-host").value;
    if (id === "dc-obs-port") patch.obs.port = $("dc-obs-port").value;
    if (id === "dc-obs-pw") { patch.obs.password = $("dc-obs-pw").value; $("dc-obs-pw").value = ""; }
    if (await deathsSave(patch, "msg-dc-obs") && id === "dc-obs-pw") deathsObsConnect();
  });
}
$("dc-obs-pw").addEventListener("keydown", (ev) => { if (ev.key === "Enter") ev.target.blur(); });

$("dc-source").addEventListener("input", () => {
  const v = $("dc-source").value;
  if (_dc && v !== _dc.settings.auto.source) deathsSave({ auto: { source: v } }, "msg-dc-obs");
});

let _dcAutoTimer = null;
$("dc-auto-set").addEventListener("change", (ev) => {
  if (_dcPrefill) return;
  if (ev.target.id === "dc-auto-on") {
    deathsSave({ auto: { enabled: ev.target.checked } }, "msg-dc-auto");
    return;
  }
  clearTimeout(_dcAutoTimer);
  _dcAutoTimer = setTimeout(() => deathsSave({ auto: { threshold: $("dc-threshold").value, cooldown: $("dc-cooldown").value } }, "msg-dc-auto"), 400);
});

async function deathsSnapshot(delay = 0) {
  const btns = [$("btn-dc-snap"), $("btn-dc-snap-delay")];
  btns.forEach(b => (b.disabled = true));
  try {
    for (let s = delay; s > 0; s--) {
      setText("dc-snap-hint", `Aufnahme in ${s} s …`);
      await new Promise(r => setTimeout(r, 1000));
    }
    setText("dc-snap-hint", "Hole Standbild aus OBS …");
    const r = await api("/api/deaths/obs/snapshot", "POST", { source: $("dc-source").value });
    _dcSnap = { id: r.id, width: r.width, height: r.height };
    _dcSel = null;
    $("dc-shot-img").src = r.image;
    $("dc-sel").classList.add("hidden");
    $("btn-dc-save-tpl").disabled = true;
    $("dc-shot").classList.remove("hidden");
    setText("dc-sel-hint", "Zieh mit der Maus einen Rahmen eng um den Schriftzug.");
    setText("dc-snap-hint", "Kein Schriftzug zu sehen? Einfach neu aufnehmen.");
  } catch (e) {
    setText("dc-snap-hint", "Nimm das Bild auf, während der Schriftzug zu sehen ist.");
    showAlert(e.message);
  }
  btns.forEach(b => (b.disabled = false));
}

function deathsShotClose() {
  _dcSnap = null; _dcSel = null;
  $("dc-shot").classList.add("hidden");
  $("dc-shot-img").removeAttribute("src");
  setText("dc-snap-hint", "Nimm das Bild auf, während der Schriftzug zu sehen ist.");
}

// Rahmen aufziehen (Maus, Stift oder Finger)
(function () {
  const frame = $("dc-shot-frame"), sel = $("dc-sel");
  let start = null;
  const pos = (ev) => {
    const r = frame.getBoundingClientRect();
    return { x: Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)), y: Math.max(0, Math.min(1, (ev.clientY - r.top) / r.height)) };
  };
  const draw = () => {
    if (!_dcSel) return sel.classList.add("hidden");
    sel.classList.remove("hidden");
    Object.assign(sel.style, { left: _dcSel.x * 100 + "%", top: _dcSel.y * 100 + "%", width: _dcSel.w * 100 + "%", height: _dcSel.h * 100 + "%" });
  };
  frame.addEventListener("pointerdown", (ev) => {
    if (!_dcSnap || ev.button !== 0) return;
    ev.preventDefault();
    frame.setPointerCapture(ev.pointerId);
    start = pos(ev);
    _dcSel = { x: start.x, y: start.y, w: 0, h: 0 };
    draw();
  });
  frame.addEventListener("pointermove", (ev) => {
    if (!start) return;
    const p = pos(ev);
    _dcSel = { x: Math.min(start.x, p.x), y: Math.min(start.y, p.y), w: Math.abs(p.x - start.x), h: Math.abs(p.y - start.y) };
    draw();
  });
  const end = () => {
    if (!start) return;
    start = null;
    const ok = _dcSel && _dcSel.w >= 0.03 && _dcSel.h >= 0.02;
    if (!ok) { _dcSel = null; draw(); }
    $("btn-dc-save-tpl").disabled = !ok;
    setText("dc-sel-hint", ok ? "Passt der Rahmen? Dann speichern – oder neu ziehen." : "Der Rahmen ist zu klein. Zieh ihn um den ganzen Schriftzug.");
  };
  frame.addEventListener("pointerup", end);
  frame.addEventListener("pointercancel", end);
})();

async function deathsSaveTemplate() {
  if (!_dcSnap || !_dcSel) return;
  const btn = $("btn-dc-save-tpl");
  btn.disabled = true;
  try {
    await api("/api/deaths/templates", "POST", { snap_id: _dcSnap.id, region: _dcSel });
    toast("Todesbild gespeichert.");
    deathsShotClose();
  } catch (e) { showAlert(e.message); btn.disabled = false; }
  loadDeaths();
}

$("dc-tpls").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act=del-tpl]");
  if (!btn) return;
  const ok = await askConfirm({ title: "Todesbild löschen?", text: "Ohne Todesbild erkennt Tally in diesem Spiel keine Tode mehr automatisch.", ok: "Löschen", danger: true });
  if (!ok) return;
  try { await api(`/api/deaths/templates/${encodeURIComponent(btn.closest(".dc-tpl").dataset.id)}`, "DELETE"); toast("Todesbild gelöscht."); }
  catch (e) { showAlert(e.message); }
  loadDeaths();
});

// --- OBS-Overlay ------------------------------------------------------------
const deathsOverlayUrl = () => `${location.origin}/overlay/deaths`;
function copyDeathsOverlayUrl() {
  navigator.clipboard.writeText(deathsOverlayUrl()).then(() => toast("Adresse kopiert.")).catch(() => {});
}

function renderDeathsOverlaySettings(d) {
  setText("dc-ov-url", deathsOverlayUrl());
  const o = d.settings.overlay;
  _dcPrefill = true;
  dcFill("dc-ov-layout", o.layout);
  dcFill("dc-ov-label", o.label);
  dcFill("dc-ov-scale", o.scale);
  for (const [id, k] of [["dc-ov-game", "show_game"], ["dc-ov-session", "show_session"], ["dc-ov-animate", "animate"]])
    if ($(id) !== document.activeElement) $(id).checked = !!o[k];
  _dcPrefill = false;
}

let _dcOvTimer = null;
$("dc-ov-set").addEventListener("change", () => {
  if (_dcPrefill) return;
  clearTimeout(_dcOvTimer);
  _dcOvTimer = setTimeout(() => deathsSave({ overlay: {
    layout: $("dc-ov-layout").value, label: $("dc-ov-label").value, scale: $("dc-ov-scale").value,
    show_game: $("dc-ov-game").checked, show_session: $("dc-ov-session").checked, animate: $("dc-ov-animate").checked,
  } }), 350);
});

async function deathsTestOverlay() {
  try { await api("/api/deaths/test-overlay", "POST"); toast("Test-Animation geschickt."); }
  catch (e) { showAlert(e.message); }
}

// --- Kürzel & Chat ----------------------------------------------------------
const DC_KEY_LABEL = { ctrl: "Strg", shift: "Umschalt", alt: "Alt", win: "Win", pageup: "Bild ↑", pagedown: "Bild ↓",
  up: "↑", down: "↓", left: "←", right: "→", scrolllock: "Rollen", pause: "Pause", insert: "Einfg", delete: "Entf",
  home: "Pos1", end: "Ende", space: "Leertaste", enter: "Enter" };
function dcKeyLabel(part) {
  if (DC_KEY_LABEL[part]) return DC_KEY_LABEL[part];
  if (part.startsWith("num")) return "Num " + part.slice(3);
  return part.toUpperCase();
}
function dcKeys(combo) {
  if (!combo) return '<span class="muted">kein Kürzel</span>';
  // "ctrl+num+": das letzte Plus gehört zur Taste
  let parts = combo.split("+");
  if (combo.endsWith("+")) { parts = combo.slice(0, -1).split("+"); parts[parts.length - 1] += "+"; }
  return parts.map(p => `<kbd>${esc(dcKeyLabel(p))}</kbd>`).join('<i>+</i>');
}

const DC_HK_STATUS = {
  busy: "⚠️ Dieses Kürzel benutzt schon ein anderes Programm. Bitte ein anderes wählen.",
  invalid: "⚠️ Dieses Kürzel geht nicht.",
};
function renderDeathsControl(d) {
  const s = d.settings, hk = d.hotkeys || {};
  $("dc-hk-unsupported").classList.toggle("hidden", !!hk.supported);
  // Ohne Tastenkürzel-Unterstützung (nicht Windows) nichts anbieten, was nicht wirkt
  document.querySelectorAll("[data-hk], [data-hk-clear]").forEach(b => {
    b.disabled = !hk.supported;
    b.title = hk.supported ? (b.dataset.hkClear ? "Kürzel entfernen" : "") : "Nur in der Windows-Version";
  });
  for (const name of ["add", "sub"]) {
    if (_dcCapture !== name) $(`dc-hk-${name}`).innerHTML = dcKeys(s.hotkeys[name]);
    const st = (hk.status || {})[name];
    const base = name === "add" ? "Wirkt systemweit, auch wenn OBS oder ein anderes Programm im Vordergrund ist." : "Für Fehlzählungen.";
    const off = hk.supported && !d.enabled && s.hotkeys[name] ? " Aktiv, sobald der Death Counter eingeschaltet ist." : "";
    const el = $(`dc-hk-${name}-desc`);
    el.textContent = DC_HK_STATUS[st] || base + off;
    el.classList.toggle("err", !!DC_HK_STATUS[st]);
  }
  setText("dc-remote", `curl -X POST ${location.origin}/api/deaths/add -H "Content-Type: application/json" -d "{\\"source\\":\\"remote\\"}"`);
  _dcPrefill = true;
  dcFill("dc-perm", s.chat_permission);
  dcFill("dc-merge", s.merge_seconds);
  if ($("dc-announce") !== document.activeElement) $("dc-announce").checked = !!s.announce_other;
  _dcPrefill = false;
}

function copyDeathsRemote() {
  navigator.clipboard.writeText($("dc-remote").textContent).then(() => toast("Befehl kopiert.")).catch(() => {});
}

// Kürzel aufnehmen: Knopf drücken, dann die Tasten
const DC_CODE = (code) => {
  let m;
  if ((m = /^Key([A-Z])$/.exec(code))) return m[1].toLowerCase();
  if ((m = /^Digit(\d)$/.exec(code))) return m[1];
  if ((m = /^F(\d{1,2})$/.exec(code))) return "f" + m[1];
  if ((m = /^Numpad(\d)$/.exec(code))) return "num" + m[1];
  return { NumpadAdd: "num+", NumpadSubtract: "num-", NumpadMultiply: "num*", NumpadDivide: "num/", NumpadDecimal: "num.",
    NumpadEnter: "enter", Enter: "enter", Space: "space", Pause: "pause", ScrollLock: "scrolllock", Insert: "insert", Delete: "delete",
    Home: "home", End: "end", PageUp: "pageup", PageDown: "pagedown", ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right" }[code] || null;
};

function dcStopCapture() {
  if (!_dcCapture) return;
  document.querySelector(`button[data-hk="${_dcCapture}"]`)?.classList.remove("capturing");
  _dcCapture = null;
  removeEventListener("keydown", dcCaptureKey, true);
  if (_dc) renderDeathsControl(_dc);
}

async function dcCaptureKey(ev) {
  ev.preventDefault();
  ev.stopPropagation();
  if (ev.key === "Escape") return dcStopCapture();
  const key = DC_CODE(ev.code);
  if (!key) return;   // nur Zusatztaste gedrückt: weiter warten
  const mods = [ev.ctrlKey && "ctrl", ev.altKey && "alt", ev.shiftKey && "shift", ev.metaKey && "win"].filter(Boolean);
  const combo = [...mods, key].join("+");
  const name = _dcCapture;
  dcStopCapture();
  const r = await deathsSave({ hotkeys: { [name]: combo } }, "msg-dc-hk");
  if (r && r.hotkeys && r.hotkeys[name] === "busy") showMsg("msg-dc-hk", "Gespeichert, aber das Kürzel benutzt schon ein anderes Programm.", "err");
}

$("dc-hk-set").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-hk]");
  const c = ev.target.closest("button[data-hk-clear]");
  if (c) { dcStopCapture(); deathsSave({ hotkeys: { [c.dataset.hkClear]: "" } }, "msg-dc-hk"); return; }
  if (!b) return;
  if (_dcCapture === b.dataset.hk) return dcStopCapture();
  dcStopCapture();
  _dcCapture = b.dataset.hk;
  b.classList.add("capturing");
  $(`dc-hk-${_dcCapture}`).innerHTML = '<span class="dc-wait">Tasten drücken … (Esc bricht ab)</span>';
  addEventListener("keydown", dcCaptureKey, true);
});

let _dcChatTimer = null;
$("dc-chat-set").addEventListener("change", () => {
  if (_dcPrefill) return;
  clearTimeout(_dcChatTimer);
  _dcChatTimer = setTimeout(() => deathsSave({ chat_permission: $("dc-perm").value, merge_seconds: $("dc-merge").value,
    announce_other: $("dc-announce").checked }, "msg-dc-chat"), 350);
});

// Stand für den Punkt in der Seitenleiste auch außerhalb des Bereichs
loadDeaths();
_dcTimer = setInterval(loadDeaths, 15000);
