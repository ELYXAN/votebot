// Vote-Liste (Beta): Tallys eigene Spieleliste ansehen, bearbeiten und aus
// Google Sheet, Excel/CSV oder Text übernehmen. Wird vor app.js geladen;
// app.js ruft gamelistViewChanged() beim Bereichswechsel.

let _gl = null;            // letzter Stand von /api/gamelist
let _glSrc = null;         // eingelesene Quelle (Token, Zeilen, Zuordnung)
let _glAll = false;        // alle Spiele statt der ersten GL_MAX zeigen
let _glPreviewTimer = null;
let _glPreviewSeq = 0;
const GL_MAX = 100;
const GL_PREVIEW_ROWS = 8;

const glFmt = (n) => Number(n || 0).toLocaleString("de-DE");
const glN = (n, one, many) => `${glFmt(n)} ${Number(n) === 1 ? one : many}`;
const glVotes = (n) => `${glFmt(n)} ${Number(n) === 1 ? "Vote" : "Votes"}`;
const glDate = (ts) => ts ? new Date(ts * 1000).toLocaleString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
const GL_KIND = { google: "Google Sheet", file: "Datei", text: "eingefügtem Text" };
const GL_EDIT = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9a2.1 2.1 0 0 0-3-3L5 17z"/><path d="M14.5 7.5l2 2"/></svg>';

function gamelistViewChanged(name, pane) {
  if (name !== "gamelist") return;
  loadGamelist();
  if (pane === "sheet") loadGlOutput();
}

async function loadGamelist() {
  try { _gl = await api("/api/gamelist"); }
  catch (e) { showMsg("msg-gl-src", e.message, "err"); return; }
  renderGamelist();
}

// --- Liste --------------------------------------------------------------------
function renderGamelist() {
  const d = _gl;
  if (!d) return;
  renderGlMode();
  setText("gl-count", d.games.length ? glFmt(d.games.length) : "");
  $("gl-danger").classList.toggle("hidden", !d.games.length && !d.has_output);
  const src = d.source;
  setText("gl-sub", src
    ? `${glFmt(d.games.length)} Spiele, ${glVotes(d.total_votes)}. Übernommen aus ${GL_KIND[src.kind] || src.kind}${src.label && src.kind !== "text" ? ` „${src.label}“` : ""} am ${glDate(src.imported_at)}.`
    : "Noch leer. Übernimm deine bestehende Liste oder füge Spiele von Hand hinzu.");
  // Plattform-Filter
  const sel = $("gl-plat");
  const cur = sel.value;
  const opts = '<option value="">Alle Plattformen</option>' + d.platforms.map(([p, n]) => `<option value="${esc(p)}">${esc(p)} (${glFmt(n)})</option>`).join("");
  if (sel.dataset.opts !== opts) {
    sel.dataset.opts = opts;
    sel.innerHTML = opts;
    sel.value = d.platforms.some(([p]) => p === cur) ? cur : "";
    sel.dispatchEvent(new Event("change"));
  }
  renderGamelistRows();
}

function renderGamelistRows() {
  const d = _gl;
  const host = $("gl-list");
  if (!d.games.length) {
    host.innerHTML = `<div class="li-empty">Noch keine Spiele. <a href="#gamelist/import">Bestehende Liste übernehmen →</a></div>`;
    return;
  }
  const q = $("gl-search").value.trim().toLowerCase();
  const plat = $("gl-plat").value;
  let rows = d.games.filter(g => (!q || g.name.toLowerCase().includes(q)) && (!plat || (g.platforms || []).includes(plat)));
  if (!rows.length) { host.innerHTML = '<div class="li-empty">Kein Spiel passt zur Suche.</div>'; return; }
  const total = rows.length;
  if (!_glAll && !q && !plat) rows = rows.slice(0, GL_MAX);
  host.innerHTML = rows.map(g => {
    const bits = [glVotes(g.votes)];
    if (g.duration) bits.push(g.duration);
    if (g.difficulty) bits.push(`Schwierigkeit ${g.difficulty}`);
    if (g.notes) bits.push(g.notes);
    const sub = bits.join(" · ");
    const pills = (g.platforms || []).map(p => `<span class="li-tag gl-plat">${esc(p)}</span>`).join("");
    return `<div class="li gl-li" data-id="${esc(g.id)}">
      <span class="li-lead gl-rank">${g.rank}</span>
      <span class="li-main"><b>${esc(g.name)}${pills}</b><small title="${esc(sub)}">${esc(sub)}</small></span>
      <span class="li-act"><button class="icon-btn" data-act="edit" title="Bearbeiten" aria-label="${esc(g.name)} bearbeiten">${GL_EDIT}</button></span>
    </div>`;
  }).join("") + (total > GL_MAX && !q && !plat
    ? `<button type="button" class="li-more" data-act="more">${_glAll ? "Weniger anzeigen" : `Alle ${glFmt(total)} anzeigen`}</button>` : "");
}

$("gl-search").addEventListener("input", () => _gl && renderGamelistRows());
$("gl-plat").addEventListener("change", () => _gl && renderGamelistRows());
$("gl-list").addEventListener("click", (ev) => {
  const more = ev.target.closest('[data-act="more"]');
  if (more) { _glAll = !_glAll; renderGamelistRows(); return; }
  const row = ev.target.closest(".gl-li");
  if (row) openGameEditor(row.dataset.id);
});
$("gl-add").addEventListener("click", () => openGameEditor(null));

$("gl-clear").addEventListener("click", async () => {
  const d = _gl;
  if (d.vote_mode === "tally") {
    showAlert("Tally zählt die Votes gerade in dieser Liste. Schalte oben bei „Votes zählen“ zuerst auf „Im Google Sheet“ zurück, dann kannst du die Liste löschen.", "Liste wird gerade benutzt");
    return;
  }
  const parts = [`Tally verwirft seine Vote-Liste mit ${glN(d.games.length, "Spiel", "Spielen")}. Danach kannst du neu übernehmen oder von vorn anfangen.`];
  if (d.has_output) parts.push("Die Verbindung zum Google Sheet unter „Google Sheet“ wird getrennt. Dein Sheet selbst bleibt unverändert, es wird nichts daraus gelöscht.");
  parts.push("Tally legt vorher eine Sicherung im Ordner „gamelist_backups“ an.");
  const ok = await askConfirm({ title: "Vote-Liste löschen?", text: parts.join("\n\n"), ok: "Liste löschen", danger: true });
  if (!ok) return;
  try {
    await api("/api/gamelist", "DELETE");
    toast("Vote-Liste gelöscht.");
    await loadGamelist();
    if (typeof loadGlOutput === "function") loadGlOutput();
  } catch (e) { showAlert(e.message, "Löschen fehlgeschlagen"); }
});

// --- Bearbeiten -----------------------------------------------------------------
let _glDlg = null;
function _glDialog() {
  if (_glDlg) return _glDlg;
  _glDlg = document.createElement("dialog");
  _glDlg.className = "app-dialog gl-dialog";
  _glDlg.addEventListener("click", (ev) => { if (ev.target === _glDlg) _glDlg.close(); });
  document.body.appendChild(_glDlg);
  return _glDlg;
}

function openGameEditor(id) {
  const g = id ? (_gl.games.find(x => x.id === id)) : null;
  if (id && !g) return;
  const v = g || { name: "", votes: 0, platforms: [], duration: "", difficulty: "", notes: "", followups: "", cover: "", guide: "", extra: {} };
  const dlg = _glDialog();
  const extraCols = [...new Set([...(_gl.extra_columns || []), ...Object.keys(v.extra || {})])];
  const field = (key, label, val, attrs = "", cls = "") => `<div class="${cls}"><label class="first" for="gle-${key}">${label}</label><input type="text" id="gle-${key}" value="${esc(val || "")}" ${attrs}></div>`;
  dlg.innerHTML = `<form method="dialog" class="gl-form">
      <h3 class="dlg-title">${g ? "Spiel bearbeiten" : "Spiel hinzufügen"}</h3>
      <div class="form-grid">
        <div class="span-2"><label class="first" for="gle-name">Spielname</label><input type="text" id="gle-name" value="${esc(v.name)}" maxlength="150" required></div>
        <div><label class="first" for="gle-votes">Votes</label><input type="number" id="gle-votes" value="${Number(v.votes) || 0}" min="0" step="1"></div>
        ${field("platforms", "Plattform", (v.platforms || []).join(" / "), 'placeholder="z. B. PS4 / PS5"')}
        ${field("duration", "Dauer", v.duration, 'placeholder="z. B. 25 h"')}
        ${field("difficulty", "Schwierigkeitsgrad", v.difficulty)}
        ${field("notes", "Besonderheiten", v.notes, "", "span-2")}
        ${field("followups", "Folgeprojekte", v.followups)}
        ${field("guide", "Guide", v.guide, 'placeholder="Link oder Text"')}
        ${field("cover", "Cover (Bild-Adresse)", v.cover, 'placeholder="https://…"', "span-2")}
        ${extraCols.map((h, i) => `<div><label class="first" for="gle-x${i}">${esc(h)}</label><input type="text" id="gle-x${i}" data-extra="${esc(h)}" value="${esc((v.extra || {})[h] || "")}"></div>`).join("")}
      </div>
      <div class="msg" id="msg-gle"></div>
      <div class="dlg-actions">
        ${g ? '<button type="button" class="ghost danger gl-del">Löschen</button><span class="grow"></span>' : ""}
        <button type="submit" value="cancel" class="ghost" formnovalidate>Abbrechen</button>
        <button type="button" class="gl-save">${g ? "Speichern" : "Hinzufügen"}</button>
      </div>
    </form>`;
  const save = async () => {
    const body = {
      name: $("gle-name").value.trim(), votes: Number($("gle-votes").value) || 0,
      platforms: $("gle-platforms").value, duration: $("gle-duration").value, difficulty: $("gle-difficulty").value,
      notes: $("gle-notes").value, followups: $("gle-followups").value, guide: $("gle-guide").value, cover: $("gle-cover").value.trim(),
      extra: Object.fromEntries([...dlg.querySelectorAll("[data-extra]")].map(i => [i.dataset.extra, i.value])),
    };
    if (!body.name) return showMsg("msg-gle", "Der Spielname fehlt.", "err");
    try {
      if (g) await api(`/api/gamelist/games/${encodeURIComponent(g.id)}`, "PATCH", body);
      else await api("/api/gamelist/games", "POST", body);
      dlg.close();
      toast(g ? `„${body.name}“ gespeichert.` : `„${body.name}“ hinzugefügt.`);
      loadGamelist();
    } catch (e) { showMsg("msg-gle", e.message, "err"); }
  };
  dlg.querySelector(".gl-save").addEventListener("click", save);
  dlg.querySelector("form").addEventListener("keydown", (ev) => { if (ev.key === "Enter" && ev.target.tagName === "INPUT") { ev.preventDefault(); save(); } });
  dlg.querySelector(".gl-del")?.addEventListener("click", async () => {
    dlg.close();
    if (!await askConfirm({ title: `„${g.name}“ löschen?`, text: "Das Spiel verschwindet aus Tallys Liste. Dein Google Sheet bleibt unverändert.", ok: "Löschen", danger: true })) return;
    try { await api(`/api/gamelist/games/${encodeURIComponent(g.id)}`, "DELETE"); toast(`„${g.name}“ gelöscht.`); loadGamelist(); }
    catch (e) { showAlert(e.message, "Löschen fehlgeschlagen"); }
  });
  dlg.showModal();
  $("gle-name").focus();
}

// --- Übernehmen: 1. Quelle ------------------------------------------------------
$("gl-src-tabs").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-src]");
  if (!b) return;
  $("gl-src-tabs").querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
  document.querySelectorAll(".gl-src-pane").forEach(p => p.classList.toggle("hidden", p.dataset.src !== b.dataset.src));
  showMsg("msg-gl-src", "");
});

async function glRead(btn, fn) {
  if (btn) btn.disabled = true;
  showMsg("msg-gl-src", "Tally liest die Liste ein …", "info");
  try {
    const res = await fn();
    showMsg("msg-gl-src", "");
    glLoaded(res);
  } catch (e) { showMsg("msg-gl-src", e.message, "err"); }
  if (btn) btn.disabled = false;
}

$("gl-read-google").addEventListener("click", () =>
  glRead($("gl-read-google"), () => api("/api/gamelist/source/google", "POST", { url: $("gl-url").value.trim() })));
$("gl-url").addEventListener("keydown", (ev) => { if (ev.key === "Enter") $("gl-read-google").click(); });
$("gl-read-text").addEventListener("click", () =>
  glRead($("gl-read-text"), () => api("/api/gamelist/source/text", "POST", { text: $("gl-text").value })));

async function glUpload(file, sheet = "", token = "") {
  const q = new URLSearchParams({ name: file ? file.name : "" });
  if (sheet) q.set("sheet", sheet);
  if (token) q.set("token", token);
  const res = await fetch(`/api/gamelist/source/file?${q}`, { method: "POST", body: file || "" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Fehler ${res.status}`);
  return data;
}
$("gl-file").addEventListener("change", () => {
  const f = $("gl-file").files[0];
  if (f) glRead(null, () => glUpload(f));
  $("gl-file").value = "";
});
const drop = $("gl-drop");
drop.addEventListener("dragover", (ev) => { ev.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", (ev) => {
  ev.preventDefault();
  drop.classList.remove("over");
  const f = ev.dataTransfer.files[0];
  if (f) glRead(null, () => glUpload(f));
});

// --- 2. Spalten zuordnen --------------------------------------------------------
function glLoaded(res) {
  _glSrc = res;
  $("gl-map-panel").classList.remove("hidden");
  $("gl-res-panel").classList.remove("hidden");
  setText("gl-map-sub", `${res.label} · ${glFmt(res.total_rows)} Zeilen gelesen`);
  glFillSheets("gl-sheet-wrap", "gl-sheet", res);
  glFillHeader("gl-header", res);
  renderGlTable();
  glPreview();
  $("gl-map-panel").scrollIntoView({ behavior: "smooth", block: "start" });
}

function glHeaderRow(id = "gl-header") { const v = Number($(id).value); return v < 0 ? null : v; }

// Kopfzeilen-Auswahl füllen (erste 10 Zeilen der Quelle)
function glFillHeader(id, res) {
  const hs = $(id);
  const label = (r) => r.map(c => String(c ?? "").trim()).filter(Boolean).slice(0, 4).join(" · ").slice(0, 60) || "(leer)";
  hs.innerHTML = '<option value="-1">Keine Kopfzeile</option>' +
    res.rows.slice(0, 10).map((r, i) => `<option value="${i}">Zeile ${i + 1}: ${esc(label(r))}</option>`).join("");
  hs.value = res.header_row == null ? "-1" : String(res.header_row);
  hs.dispatchEvent(new Event("change"));
}
function glFillSheets(wrapId, selId, res) {
  $(wrapId).classList.toggle("hidden", (res.sheets || []).length < 2);
  if ((res.sheets || []).length > 1) {
    const sel = $(selId);
    sel.innerHTML = res.sheets.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
    sel.value = res.sheet;
    sel.dispatchEvent(new Event("change"));
  }
}
// Spalte umstellen: Felder, die nur einmal vorkommen dürfen, bei der anderen Spalte freigeben
function glSetColumn(src, i, val) {
  if (!["extra", "skip"].includes(val)) src.mapping = src.mapping.map((m, j) => (j !== i && m === val ? "skip" : m));
  src.mapping[i] = val;
}

function renderGlTable(s = _glSrc, tableId = "gl-table", hr = glHeaderRow()) {
  const cols = s.width;
  const opts = (sel) => s.fields.map(([k, l]) => `<option value="${k}"${k === sel ? " selected" : ""}>${esc(l)}</option>`).join("");
  const colName = (i) => i < 26 ? String.fromCharCode(65 + i) : String(i + 1);
  const head = `<tr>${Array.from({ length: cols }, (_, i) =>
    `<th class="${s.mapping[i] === "skip" ? "off" : ""}"><small>Spalte ${colName(i)}</small><select data-col="${i}" aria-label="Bedeutung von Spalte ${colName(i)}">${opts(s.mapping[i])}</select></th>`).join("")}</tr>`;
  const cell = (v) => esc(String(v ?? ""));
  const start = hr == null ? 0 : hr + 1;
  const body = s.rows.slice(start, start + GL_PREVIEW_ROWS);
  const hrow = hr == null ? "" : `<tr class="gl-hrow">${Array.from({ length: cols }, (_, i) => `<td>${cell(s.rows[hr][i])}</td>`).join("")}</tr>`;
  const rows = body.map(r => `<tr>${Array.from({ length: cols }, (_, i) => `<td class="${s.mapping[i] === "skip" ? "off" : ""}">${cell(r[i])}</td>`).join("")}</tr>`).join("");
  $(tableId).innerHTML = `<thead>${head}</thead><tbody>${hrow}${rows}</tbody>`;
}

$("gl-table").addEventListener("change", (ev) => {
  const sel = ev.target.closest("select[data-col]");
  if (!sel || !_glSrc) return;
  glSetColumn(_glSrc, Number(sel.dataset.col), sel.value);
  renderGlTable();
  glPreview();
});
$("gl-header").addEventListener("change", () => { if (_glSrc) { renderGlTable(); glPreview(); } });
$("gl-sheet").addEventListener("change", () => {
  const s = _glSrc;
  const sheet = $("gl-sheet").value;
  if (!s || sheet === s.sheet) return;
  glRead(null, () => s.kind === "google"
    ? api("/api/gamelist/source/google", "POST", { url: $("gl-url").value.trim(), sheet })
    : glUpload(null, sheet, s.token));
});

// --- 3. Ergebnis ----------------------------------------------------------------
function glPreview() {
  clearTimeout(_glPreviewTimer);
  _glPreviewTimer = setTimeout(async () => {
    const seq = ++_glPreviewSeq;
    try {
      const r = await api("/api/gamelist/preview", "POST", { token: _glSrc.token, header_row: glHeaderRow(), mapping: _glSrc.mapping });
      if (seq === _glPreviewSeq) renderGlResult(r);
    } catch (e) {
      if (seq !== _glPreviewSeq) return;
      $("gl-stats").innerHTML = ""; $("gl-sample").innerHTML = ""; $("gl-issues").innerHTML = "";
      $("gl-import").disabled = true;
      showMsg("msg-gl-res", e.message, "err");
    }
  }, 150);
}

function renderGlResult(r) {
  showMsg("msg-gl-res", "");
  const st = r.stats;
  const tile = (n, l, warn = false) => `<div class="gl-stat${warn && n ? " warn" : ""}"><b>${glFmt(n)}</b><span>${l}</span></div>`;
  $("gl-stats").innerHTML = tile(st.games, "Spiele") + tile(st.votes, "Votes gesamt") +
    tile(st.merged, "doppelt, zusammengelegt", true) + tile(st.votes_fixed, "Votes korrigiert", true) +
    tile(st.platforms_fixed, "Plattformen vereinheitlicht") + tile(st.skipped, "Zeilen übersprungen", true);
  $("gl-issues").innerHTML = r.issue_count ? `<details class="gl-issues"><summary>${glFmt(r.issue_count)} ${r.issue_count === 1 ? "Hinweis" : "Hinweise"} ansehen</summary>
      <ul>${r.issues.map(i => `<li>${esc(i.text)}</li>`).join("")}${r.issue_count > r.issues.length ? `<li>… und ${glFmt(r.issue_count - r.issues.length)} weitere</li>` : ""}</ul></details>` : "";
  $("gl-sample").innerHTML = r.sample.length ? `<h4 class="sec-title">Die ersten ${Math.min(10, r.sample.length)} Plätze</h4>` + r.sample.slice(0, 10).map(g => {
    const bits = [glVotes(g.votes)];
    if (g.duration) bits.push(g.duration);
    if (g.notes) bits.push(g.notes);
    const extra = Object.entries(g.extra || {}).map(([k, v]) => `${k}: ${v}`);
    const sub = [...bits, ...extra].join(" · ");
    return `<div class="li"><span class="li-lead gl-rank">${g.rank}</span><span class="li-main"><b>${esc(g.name)}${(g.platforms || []).map(p => `<span class="li-tag gl-plat">${esc(p)}</span>`).join("")}</b><small title="${esc(sub)}">${esc(sub)}</small></span></div>`;
  }).join("") : "";
  $("gl-import").disabled = !st.games;
}

$("gl-import").addEventListener("click", async () => {
  if (!_glSrc) return;
  const have = _gl ? _gl.games.length : 0;
  if (have && !await askConfirm({ title: "Liste ersetzen?",
      text: `Tallys Liste hat schon ${glFmt(have)} Spiele. Sie wird durch die eingelesene Liste ersetzt.\n\nDer bisherige Stand wird vorher gesichert.`,
      ok: "Ersetzen" })) return;
  $("gl-import").disabled = true;
  try {
    const r = await api("/api/gamelist/import", "POST", { token: _glSrc.token, header_row: glHeaderRow(), mapping: _glSrc.mapping });
    toast(`${glFmt(r.games)} Spiele übernommen.`);
    _glSrc = null;
    $("gl-map-panel").classList.add("hidden");
    $("gl-res-panel").classList.add("hidden");
    location.hash = "#gamelist/list";
    loadGamelist();
  } catch (e) { showMsg("msg-gl-res", e.message, "err"); $("gl-import").disabled = false; }
});

// --- Ausgabe ins Google Sheet (Stufe 2) --------------------------------------------
let _glo = null;           // Stand von /api/gamelist/output
let _gloSrc = null;        // eingelesenes Ziel-Blatt (für die Zuordnung)
const GLO_FIELD = { platform: "Plattform", duration: "Dauer", notes: "Besonderheiten", difficulty: "Schwierigkeitsgrad",
                    followups: "Folgeprojekte", cover: "Cover", guide: "Guide" };
const gloField = (k) => k.startsWith("x:") ? k.slice(2) : (GLO_FIELD[k] || k);

async function loadGlOutput() {
  try { _glo = await api("/api/gamelist/output"); } catch (e) { return; }
  renderGlOutput();
}

function renderGlOutput() {
  const d = _glo, out = d.output;
  $("glo-setup").classList.toggle("hidden", !!out);
  $("glo-ready").classList.toggle("hidden", !out);
  setText("glo-email", d.service_email || "Noch kein Google-Zugang eingerichtet (Einrichtung → Google Sheet)");
  $("glo-copy").classList.toggle("hidden", !d.service_email);
  if (!out) return;
  $("glo-votesheet").classList.toggle("hidden", !d.vote_sheet);
  $("glo-votesheet-txt").innerHTML = d.tally_mode
    ? "<strong>Tally zählt die Votes selbst</strong> und schreibt sie wenige Sekunden nach jedem Vote in dieses Blatt."
    : "<strong>Dein Vote-Bot zählt in dieses Blatt.</strong> Beim Abgleich übernimmt Tally deshalb die Votes aus dem Sheet und schreibt alles andere zurück. Oben unter „Votes zählen“ kannst du Tally die Votes selbst zählen lassen.";
  const sid = out.spreadsheet_id;
  $("glo-title").innerHTML = `${esc(out.title || out.sheet)}${sid ? ` · <a href="https://docs.google.com/spreadsheets/d/${encodeURIComponent(sid)}" target="_blank" rel="noopener">öffnen ↗</a>` : ""}`;
  const r = out.last_result;
  const facts = [
    ["Art", out.mode === "template" ? `Tally-Vorlage (Version ${out.template_version || 1})` : "Bestehendes Layout"],
    ["Spalten", out.mapping.map((m, i) => m === "skip" ? null : `${i < 26 ? String.fromCharCode(65 + i) : i + 1}:\u00a0${glFieldLabel(m).replace(/ /g, "\u00a0")}`).filter(Boolean).join(" · ")],
    ["Letzter Abgleich", out.last_sync ? `${glDate(out.last_sync)}${r ? ` · ${glN(r.rows, "Spiel", "Spiele")} geschrieben, ${glN(r.changes, "Änderung", "Änderungen")} aus dem Sheet${r.new_games ? `, ${glN(r.new_games, "neues Spiel", "neue Spiele")}` : ""}` : ""}` : "Noch nie, es wurde noch nichts geschrieben."],
  ];
  if (d.error) facts.push(["Fehler", d.error]);
  $("glo-facts").innerHTML = facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd${k === "Fehler" ? ' class="err-text"' : ""}>${esc(v)}</dd>`).join("");
  const auto = $("glo-auto");
  if (document.activeElement !== auto) auto.checked = !!out.auto;
  const ev = $("glo-every");
  const opts = d.auto_minutes.map(m => `<option value="${m}">${m < 60 ? `${m} Minuten` : "1 Stunde"}</option>`).join("");
  if (ev.dataset.opts !== opts) { ev.dataset.opts = opts; ev.innerHTML = opts; }
  if (ev.value !== String(out.auto_minutes || 15)) { ev.value = String(out.auto_minutes || 15); ev.dispatchEvent(new Event("change")); }
  $("glo-sync").disabled = !!d.running;
}
function glFieldLabel(m) {
  const f = (_gl && _gl.fields) || [];
  const hit = f.find(([k]) => k === m);
  return hit ? hit[1] : m;
}

// Art wählen
$("glo-modes").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-mode]");
  if (!b) return;
  $("glo-modes").querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
  document.querySelectorAll('#glo-setup section[data-mode]').forEach(p => p.classList.toggle("hidden", p.dataset.mode !== b.dataset.mode));
});

// Bestehendes Blatt einlesen und zuordnen
async function gloRead(sheet = "") {
  $("glo-read").disabled = true;
  showMsg("msg-glo-read", "Tally liest das Blatt …", "info");
  try {
    const res = await api("/api/gamelist/source/google", "POST", { url: $("glo-url").value.trim(), sheet });
    _gloSrc = res;
    showMsg("msg-glo-read", "");
    $("glo-map").classList.remove("hidden");
    glFillSheets("glo-sheet-wrap", "glo-sheet", res);
    glFillHeader("glo-header", res);
    renderGlTable(_gloSrc, "glo-table", glHeaderRow("glo-header"));
  } catch (e) { showMsg("msg-glo-read", e.message, "err"); }
  $("glo-read").disabled = false;
}
$("glo-read").addEventListener("click", () => gloRead());
$("glo-url").addEventListener("keydown", (ev) => { if (ev.key === "Enter") gloRead(); });
$("glo-sheet").addEventListener("change", () => { if (_gloSrc && $("glo-sheet").value !== _gloSrc.sheet) gloRead($("glo-sheet").value); });
$("glo-header").addEventListener("change", () => { if (_gloSrc) renderGlTable(_gloSrc, "glo-table", glHeaderRow("glo-header")); });
$("glo-table").addEventListener("change", (ev) => {
  const sel = ev.target.closest("select[data-col]");
  if (!sel || !_gloSrc) return;
  glSetColumn(_gloSrc, Number(sel.dataset.col), sel.value);
  renderGlTable(_gloSrc, "glo-table", glHeaderRow("glo-header"));
});
$("glo-save").addEventListener("click", async () => {
  if (!_gloSrc) return;
  try {
    _glo = await api("/api/gamelist/output/layout", "POST", { token: _gloSrc.token, header_row: glHeaderRow("glo-header"), mapping: _gloSrc.mapping });
    _gloSrc = null;
    $("glo-map").classList.add("hidden");
    toast("Ziel-Sheet festgelegt. Noch ist nichts geschrieben.");
    renderGlOutput();
  } catch (e) { showMsg("msg-glo-save", e.message, "err"); }
});

// Vorlage
$("glo-copy").addEventListener("click", () => copyText("glo-email"));
$("glo-template").addEventListener("click", async () => {
  const url = $("glo-turl").value.trim();
  if (!url) return showMsg("msg-glo-tpl", "Füge den Link zur Tabelle ein.", "err");
  $("glo-template").disabled = true;
  showMsg("msg-glo-tpl", "Tally richtet die Tabelle ein …", "info");
  try {
    const r = await api("/api/gamelist/output/template", "POST", { url });
    _glo = r;
    toast(r.sync_error ? "Vorlage eingerichtet, der erste Abgleich ist fehlgeschlagen." : "Vorlage eingerichtet und Liste eingetragen.");
    showMsg("msg-glo-tpl", "");
    renderGlOutput();
    if (r.result) renderGlResult2(r.result);
    if (r.sync_error) showMsg("msg-glo-sync", r.sync_error, "err");
  } catch (e) { showMsg("msg-glo-tpl", e.message, "err"); }
  $("glo-template").disabled = false;
});

// Abgleichen: erst durchrechnen, Zusammenfassung zeigen, dann schreiben
function glSyncSummary(r) {
  const parts = [];
  parts.push(`${glN(r.rows, "Spiel wird", "Spiele werden")} ins Sheet geschrieben, sortiert nach Votes.`);
  if (r.changes.length) parts.push(`${glN(r.changes.length, "Änderung", "Änderungen")} aus dem Sheet übernimmt Tally.`);
  if (r.votes.length) parts.push(`Bei ${glN(r.votes.length, "Spiel", "Spielen")} übernimmt Tally die Votes aus dem Sheet.`);
  if (r.new_games.length) parts.push(`Neu aus dem Sheet: ${r.new_games.slice(0, 5).join(", ")}${r.new_games.length > 5 ? ` und ${r.new_games.length - 5} weitere` : ""}.`);
  if (r.readded.length) parts.push(`Fehlen im Sheet und werden eingetragen: ${r.readded.slice(0, 5).join(", ")}${r.readded.length > 5 ? ` und ${r.readded.length - 5} weitere` : ""}.`);
  if (r.removed.length) parts.push(`In Tally gelöscht, fallen aus dem Sheet: ${r.removed.join(", ")}.`);
  const over = r.conflicts.filter(c => c.first).length;
  if (over) parts.push(`In ${glN(over, "Feld", "Feldern")} unterscheidet sich das Sheet von Tallys Liste. Tallys Wert überschreibt das Sheet.`);
  const both = r.conflicts.length - over;
  if (both) parts.push(`${glN(both, "Feld wurde", "Felder wurden")} in Sheet und Tally geändert. Tallys Wert gewinnt.`);
  return parts;
}

$("glo-sync").addEventListener("click", async () => {
  const btn = $("glo-sync");
  btn.disabled = true;
  showMsg("msg-glo-sync", "Tally vergleicht Sheet und Liste …", "info");
  try {
    const dry = await api("/api/gamelist/output/sync", "POST", { dry: true });
    showMsg("msg-glo-sync", "");
    const first = !_glo.output.last_sync;
    const text = glSyncSummary(dry.result).join("\n\n") + (first ? "\n\nVor dem ersten Schreiben sichert Tally das Blatt im Datenordner." : "");
    if (!await askConfirm({ title: "Jetzt abgleichen?", text, ok: "Abgleichen" })) { btn.disabled = false; return; }
    showMsg("msg-glo-sync", "Tally gleicht ab …", "info");
    const r = await api("/api/gamelist/output/sync", "POST", { dry: false });
    _glo = r;
    showMsg("msg-glo-sync", "");
    toast("Abgleich fertig.");
    renderGlOutput();
    renderGlResult2(r.result);
    loadGamelist();
  } catch (e) { showMsg("msg-glo-sync", e.message, "err"); }
  btn.disabled = false;
});

function renderGlResult2(r) {
  const sec = (title, items) => items.length ? `<details class="gl-issues"><summary>${esc(title)} (${glFmt(items.length)})</summary><ul>${items.map(t => `<li>${esc(t)}</li>`).join("")}</ul></details>` : "";
  $("glo-result").innerHTML =
    sec("Aus dem Sheet übernommen", r.changes.map(c => `${c.name}: ${gloField(c.field)} „${c.from || "leer"}“ → „${c.to || "leer"}“`)) +
    sec("Votes aus dem Sheet", r.votes.map(v => `${v.name}: ${glFmt(v.from)} → ${glFmt(v.to)}`)) +
    sec("Neue Spiele aus dem Sheet", r.new_games) +
    sec("Ins Sheet eingetragen", r.readded) +
    sec("Aus dem Sheet entfernt", r.removed) +
    sec("Tallys Wert hat gewonnen", r.conflicts.map(c => `${c.name}: ${gloField(c.field)} – Sheet „${c.sheet || "leer"}“, Tally „${c.tally || "leer"}“`));
}

$("glo-auto").addEventListener("change", async () => {
  try { _glo = await api("/api/gamelist/output/settings", "POST", { auto: $("glo-auto").checked }); renderGlOutput(); toast($("glo-auto").checked ? "Automatischer Abgleich an." : "Automatischer Abgleich aus."); }
  catch (e) { showAlert(e.message); }
});
$("glo-every").addEventListener("change", async () => {
  if (!_glo || !_glo.output || $("glo-every").value === String(_glo.output.auto_minutes)) return;
  try { _glo = await api("/api/gamelist/output/settings", "POST", { auto_minutes: Number($("glo-every").value) }); renderGlOutput(); }
  catch (e) { showAlert(e.message); }
});
$("glo-unlink").addEventListener("click", async () => {
  if (!await askConfirm({ title: "Ziel-Sheet trennen?", text: "Tally schreibt nicht mehr in dieses Sheet. Sheet und Tallys Liste bleiben unverändert.", ok: "Trennen", danger: true })) return;
  try { _glo = await api("/api/gamelist/output", "DELETE"); $("glo-result").innerHTML = ""; renderGlOutput(); }
  catch (e) { showAlert(e.message); }
});

// --- Stufe 3: Wo werden Votes gezählt? ---------------------------------------------
function renderGlMode() {
  const d = _gl, tally = d.vote_mode === "tally";
  document.querySelectorAll(".gl-mode-switch button").forEach(b => {
    const on = b.dataset.mode === d.vote_mode;
    b.classList.toggle("active", on);
    b.setAttribute("aria-checked", on ? "true" : "false");
  });
  $("gl-mode").classList.toggle("on", tally);
  $("gl-mode-desc").textContent = tally
    ? (d.has_output
      ? "Tally zählt die Votes selbst in dieser Liste und trägt sie wenige Sekunden später ins Google Sheet ein. Das Sheet ist nur noch Anzeige für deine Zuschauer."
      : "Tally zählt die Votes selbst in dieser Liste. Es ist kein Google Sheet als Ausgabe eingerichtet, deine Zuschauer sehen den Stand also nur über Chat-Befehle und die OBS-Einblendung.")
    : "Votes landen wie bisher direkt in deinem Google Sheet. Diese Liste ändert sich im Stream nicht.";
}

function glModeText(r) {
  const parts = [];
  const d = r.diff;
  if (r.mode === "tally") {
    parts.push("Ab sofort verbucht Tally jeden Vote in seiner eigenen Liste. Das Google Sheet schreibt der Vote-Bot dann nicht mehr selbst.");
    if (d) {
      if (d.differ.length) parts.push(`Bei ${glN(d.differ.length, "Spiel", "Spielen")} sind die Votes im Sheet neuer. Tally übernimmt sie vorher, z. B. ${d.differ.slice(0, 3).map(x => `${x.name}: ${glFmt(x.tally)} → ${glFmt(x.sheet)}`).join(", ")}.`);
      if (d.only_sheet.length) parts.push(`Nur im Sheet und neu für Tally: ${d.only_sheet.slice(0, 5).join(", ")}${d.only_sheet.length > 5 ? ` und ${d.only_sheet.length - 5} weitere` : ""}.`);
      if (!d.differ.length && !d.only_sheet.length) parts.push("Tallys Liste und dein Vote-Sheet stimmen überein.");
    } else if (!r.sheet_configured) {
      parts.push("Es ist kein Vote-Sheet eingerichtet. Tally zählt mit dem Stand seiner Liste weiter.");
    }
    parts.push(r.has_output ? "Danach schreibt Tally den Stand sofort ins eingerichtete Google Sheet." :
      "Hinweis: Es ist kein Google Sheet als Ausgabe eingerichtet. Deine Zuschauer sehen neue Votes dann nicht im Sheet. Das richtest du unter „Google Sheet“ ein.");
  } else {
    parts.push("Votes landen dann wieder direkt im Google Sheet.");
    if (r.output_is_vote_sheet) parts.push("Vorher schreibt Tally seinen aktuellen Stand ein letztes Mal ins Sheet.");
    else if (d && (d.differ.length || d.only_tally.length))
      parts.push(`Tally überträgt seine Votes vorher ins Vote-Sheet: ${glN(d.differ.length, "Spiel", "Spiele")} mit geänderten Votes${d.only_tally.length ? `, ${glN(d.only_tally.length, "neues Spiel", "neue Spiele")}` : ""}.`);
  }
  parts.push(r.sheet_configured ? "Tally sichert vorher die Liste und das Vote-Sheet." : "Tally sichert vorher seine Liste.");
  return parts.join("\n\n");
}

$("gl-mode").querySelector(".gl-mode-switch").addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-mode]");
  if (!b || !_gl || b.dataset.mode === _gl.vote_mode) return;
  const mode = b.dataset.mode;
  const btns = document.querySelectorAll(".gl-mode-switch button");
  btns.forEach(x => (x.disabled = true));
  try {
    const dry = await api("/api/gamelist/mode", "POST", { mode, dry: true });
    const ok = await askConfirm({ title: mode === "tally" ? "Votes in Tallys Liste zählen?" : "Zurück zum Google Sheet?",
                                  text: glModeText(dry), ok: "Umschalten" });
    if (ok) {
      const r = await api("/api/gamelist/mode", "POST", { mode });
      toast(mode === "tally" ? "Tally zählt die Votes jetzt selbst." : "Votes landen wieder im Google Sheet.");
      if (r.sync_error) showAlert(`Umgeschaltet, aber das Sheet konnte nicht aktualisiert werden: ${r.sync_error}`, "Abgleich fehlgeschlagen");
      await loadGamelist();
      if (_glo) loadGlOutput();
    }
  } catch (e) { showAlert(e.message, "Umschalten fehlgeschlagen"); }
  btns.forEach(x => (x.disabled = false));
});
