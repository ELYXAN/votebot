// Trophy-Tracker: Trophäen im aktuellen Spiel (PSN), Spielauswahl, OBS-Overlay, PSN-Konto.
// Wird vor app.js geladen; app.js ruft trackerViewChanged() beim Bereichswechsel.

let _tr = null;               // letzter Stand vom Server (/api/tracker)
let _trTitles = null;         // Spieleliste von PSN
let _trFilter = "all";
let _trPlat = "";
let _trTimer = null;
let _trInView = false;
let _trOvPrefill = false;
let _trTitlesBusy = false;
let _trListKey = "";
const _trReveal = new Set();  // aufgedeckte versteckte Trophäen

const TR_TYPE = { platinum: ["plat", "Platin"], gold: ["gold", "Gold"], silver: ["silv", "Silber"], bronze: ["brnz", "Bronze"] };
const TR_TYPES = ["platinum", "gold", "silver", "bronze"];

function trCup(type, title = true) {
  ensureTrophySprite();
  const [k, name] = TR_TYPE[type] || TR_TYPE.bronze;
  return `<span class="trophy t-${k}"${title ? ` title="${name}"` : ""}><svg viewBox="0 0 24 24"><use href="#trophy-${k}"/></svg></span>`;
}
// Bilder nur von Sony-Servern einbinden (die Adressen kommen von PSN).
function trImg(u) {
  return /^https?:\/\/[a-z0-9.-]+\.(playstation\.(net|com)|sonyentertainmentnetwork\.com)\//i.test(u || "") ? u : "";
}
// Seltenheit: Anteil aller Spieler des Spiels, die die Trophäe haben (Stufen wie bei PSN).
// Symbol: Pyramide aus vier Ebenen. Je seltener die Trophäe, desto weniger
// Ebenen sind ausgefüllt (von der Spitze aus): Häufig 4, Selten 3, Sehr selten 2,
// Ultra selten nur die Spitze. Die übrigen Ebenen bleiben blass sichtbar.
const TR_PYR_LEVELS = (() => {
  const top = 2, base = 22, cx = 12, halfBase = 10.5, gap = 1.5;
  const h = (base - top - 3 * gap) / 4;
  const half = (y) => halfBase * (y - top) / (base - top);
  const f = (n) => n.toFixed(2);
  return [0, 1, 2, 3].map((i) => {
    const y0 = top + i * (h + gap), y1 = y0 + h, w0 = half(y0), w1 = half(y1);
    return i === 0
      ? `${f(cx)},${f(y0)} ${f(cx + w1)},${f(y1)} ${f(cx - w1)},${f(y1)}`
      : `${f(cx - w0)},${f(y0)} ${f(cx + w0)},${f(y0)} ${f(cx + w1)},${f(y1)} ${f(cx - w1)},${f(y1)}`;
  });
})();
function trPyramid(filled) {
  return `<svg class="tr-pyr" viewBox="0 0 24 24" aria-hidden="true">${TR_PYR_LEVELS.map((pts, i) =>
    `<polygon points="${pts}"${i < filled ? "" : ' class="off"'}/>`).join("")}</svg>`;
}
function trRate(rate) {
  if (rate == null) return "";
  const v = Number(rate);
  const [cls, tier, filled] = v <= 5 ? ["ultra", "Ultra selten", 1] : v <= 15 ? ["very", "Sehr selten", 2]
    : v <= 50 ? ["rare", "Selten", 3] : ["common", "Häufig", 4];
  const pct = v.toLocaleString("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  return `<span class="li-pill tr-rate r-${cls}" title="${tier}: ${pct} % aller Spieler dieses Spiels haben diese Trophäe">${trPyramid(filled)}<span>${pct} %</span></span>`;
}

function trWhen(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  return d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "2-digit" }) + " " +
         d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
}
function trAgo(ts) {
  if (!ts) return "";
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (s < 10) return "gerade eben";
  if (s < 60) return `vor ${s} s`;
  if (s < 3600) return `vor ${Math.round(s / 60)} min`;
  return `vor ${Math.round(s / 3600)} h`;
}
const trPlatLabel = (p) => String(p || "").split(",").map(x => x.trim() === "PSVITA" ? "Vita" : x.trim()).filter(Boolean).join(" / ");

// --- Laden ------------------------------------------------------------------
async function loadTracker() {
  try { _tr = await api("/api/tracker"); }
  catch (e) { return; }
  renderTracker();
}

function trackerViewChanged(name, pane) {
  const inView = name === "tracker";
  if (inView && !_trInView) {
    loadTracker();
    clearInterval(_trTimer);
    _trTimer = setInterval(loadTracker, 5000);
  }
  if (!inView && _trInView) clearInterval(_trTimer);
  _trInView = inView;
  if (!inView) pane = null;
  if (pane === "pick" && !_trTitles) loadTrackerTitles();
  // Vorschau nur laden, solange sie zu sehen ist (sie fragt alle 2 s nach).
  const frame = $("tr-ov-frame");
  if (frame) {
    if (pane === "overlay") { if (!frame.getAttribute("src")) frame.src = "/overlay/trophies"; }
    else frame.removeAttribute("src");
    const pf = $("tr-plat-frame");
    if (pane === "overlay") { if (!pf.getAttribute("src")) pf.src = "/overlay/platinum?volume=0"; }
    else pf.removeAttribute("src");
    const prf = $("tr-prof-frame");
    if (pane === "overlay") { if (!prf.getAttribute("src")) prf.src = "/overlay/profile"; }
    else prf.removeAttribute("src");
    watchOverlayFrame(prf, pane === "overlay");
    watchOverlayFrame(frame, pane === "overlay");
  }
}

// --- Darstellung ------------------------------------------------------------
function trWait(sec) {
  return sec < 60 ? `${sec} s` : `${Math.ceil(sec / 60)} Min.`;
}

function renderTracker() {
  const d = _tr || {};
  $("nav-tracker")?.classList.toggle("hidden", !d.running || d.paused_offline);
  renderTrackerAccount(d);
  renderTrackerOverlaySettings(d);
  const t = d.title;

  // Aktuelles Spiel
  const emptyLive = !d.linked
    ? 'Noch kein PSN-Konto verbunden. Unter <a href="#tracker/account">PSN-Konto</a> in drei kurzen Schritten dein Konto verknüpfen, dann kannst du ein Spiel wählen.'
    : !t ? 'Noch kein Spiel gewählt. Unter <a href="#tracker/pick">Spiel wählen</a> das Spiel aussuchen, das du gerade streamst.' : "";
  $("tr-empty").innerHTML = emptyLive;
  $("tr-empty").classList.toggle("hidden", !emptyLive);
  $("tr-live").classList.toggle("hidden", !!emptyLive);
  $("tr-pick-empty").innerHTML = d.linked ? "" : 'Zuerst unter <a href="#tracker/account">PSN-Konto</a> verbinden.';
  $("tr-pick-empty").classList.toggle("hidden", !!d.linked);
  $("tr-pick").classList.toggle("hidden", !d.linked);
  setText("tr-sync-txt", !t ? "" : d.paused_offline
    ? `Pausiert, bis du live gehst${d.last_sync ? ` · Stand: ${trAgo(d.last_sync)}` : ""}`
    : d.last_sync ? `Stand: ${trAgo(d.last_sync)}` : "");
  setText("tr-now-txt", d.auto_switch === "off"
    ? "Läuft das Spiel schon? Tally fragt PSN, was gerade auf PS4/PS5 läuft (automatische Erkennung ist unter „PSN-Konto“ aus)."
    : "Läuft das Spiel schon? Während des Streams erkennt Tally PS4- und PS5-Spiele von selbst.");
  // Spiel erkannt (PSN-Präsenz): übernehmen? Auch ohne gewähltes Spiel sichtbar.
  const det = d.detected;
  $("tr-detect").classList.toggle("hidden", !det);
  if (det) {
    setText("tr-detect-head", t ? "Anderes Spiel erkannt." : "Spiel erkannt.");
    setText("tr-detect-ask", t ? "Soll der Tracker umstellen?" : "Soll der Tracker dieses Spiel verfolgen?");
    setText("btn-tr-detect-yes", t ? "Umstellen" : "Verfolgen");
    setText("tr-detect-name", det.name);
    setText("tr-detect-plat", det.platform_label || "");
    const di = $("tr-detect-icon"), src = trImg(det.icon) || "/static/favicon.svg";
    if (di.getAttribute("src") !== src) di.src = src;
  }
  if (emptyLive) return;

  $("tr-error").textContent = d.error ? `⚠️ ${d.error}` : "";
  $("tr-error").classList.toggle("hidden", !d.error);

  const icon = trImg(t.icon);
  const hero = $("tr-icon");
  hero.onerror = () => { hero.onerror = null; hero.src = "/static/favicon.svg"; };
  if (hero.getAttribute("src") !== (icon || "/static/favicon.svg")) hero.src = icon || "/static/favicon.svg";
  setText("tr-name", t.name);
  setText("tr-platform", t.platform_label);
  const s = d.summary;
  setText("tr-earned", String(s.earned_count));
  setText("tr-total", ` / ${s.count} Trophäen`);
  setText("tr-pct", `${s.percent} %`);
  $("tr-fill").style.width = s.percent + "%";
  $("tr-types").innerHTML = TR_TYPES.filter(k => s.total[k]).map(k =>
    `<span class="tr-type">${trCup(k)}<b>${s.earned[k]}</b><small>/ ${s.total[k]}</small></span>`).join("");
  const active = $("tr-active");
  if (document.activeElement !== active) active.checked = !!d.active;
  const b = d.budget || {};
  const paused = b.paused_for > 0;
  setText("tr-interval", !d.active ? "pausiert"
    : paused ? `Schutzpause: noch ${trWait(b.paused_for)}`
    : d.syncing ? "fragt gerade nach …" : `alle ${d.interval} s`);
  setText("tr-budget", b.max ? `${b.used} / ${b.max} PSN-Anfragen (15 Min.)` : "");
  $("tr-budget").classList.toggle("warn", paused || b.used >= b.max * 0.8);
  $("tr-legacy").classList.toggle("hidden", !t.legacy);
  setText("tr-list-sub", t.legacy ? "Erhaltene Trophäen abhaken, solange die PS3 nicht synchronisiert hat." : "");
  renderTrackerList();
}

// Sortierung der Trophäenliste (wird im Browser gemerkt)
let _trSort = localStorage.getItem("tally-trophy-sort") || "default";
const TR_TYPE_RANK = { platinum: 0, gold: 1, silver: 2, bronze: 3 };
const byGame = (a, b) => a.id - b.id;
const byRate = (dir) => (a, b) => {
  const x = a.rate ?? null, y = b.rate ?? null;          // ohne Seltenheit ans Ende
  if (x === null || y === null) return (x === null) - (y === null) || byGame(a, b);
  return dir * (x - y) || byGame(a, b);
};
const TR_SORTS = {
  game: byGame,
  rarest: byRate(1),
  common: byRate(-1),
  type: (a, b) => (TR_TYPE_RANK[a.type] ?? 9) - (TR_TYPE_RANK[b.type] ?? 9) || byGame(a, b),
  name: (a, b) => trShownName(a).localeCompare(trShownName(b), "de", { sensitivity: "base" }) || byGame(a, b),
};
// Versteckte, noch nicht aufgedeckte Trophäen nicht über ihren echten Namen einsortieren
const trShownName = (r) => r.hidden && !r.earned && !_trReveal.has(r.id) ? "\uffff" : r.name;

function trRows() {
  const rows = (_tr && _tr.trophies) || [];
  const list = _trFilter === "earned" ? rows.filter(r => r.earned) : _trFilter === "open" ? rows.filter(r => !r.earned) : rows.slice();
  if (TR_SORTS[_trSort]) return list.sort(TR_SORTS[_trSort]);
  // Standard: erhaltene neueste zuerst, offene darunter in Spielreihenfolge
  const earned = list.filter(r => r.earned).sort((a, b) => (b.earned_at || "").localeCompare(a.earned_at || "") || byGame(a, b));
  return earned.concat(list.filter(r => !r.earned).sort(byGame));
}

$("tr-sort").value = _trSort in TR_SORTS || _trSort === "default" ? _trSort : "default";
$("tr-sort").addEventListener("change", (ev) => {
  _trSort = ev.target.value;
  localStorage.setItem("tally-trophy-sort", _trSort);
  renderTrackerList();
});

function renderTrackerList() {
  if (!_tr || !_tr.title) return;
  const legacy = _tr.title.legacy;
  const groups = _tr.groups || {};
  const multi = Object.keys(groups).length > 1;
  const q = ($("tr-search").value || "").trim().toLowerCase();
  let rows = trRows();
  if (q) rows = rows.filter(r => (r.name + " " + r.detail).toLowerCase().includes(q) && (!r.hidden || r.earned || _trReveal.has(r.id)));
  // Nur neu zeichnen, wenn sich etwas geändert hat (sonst flackern die Bilder alle 5 s).
  const key = JSON.stringify([rows, legacy, groups, [..._trReveal], _trFilter, _trSort, q]);
  if (key === _trListKey) return;
  _trListKey = key;
  $("tr-list").classList.toggle("legacy", !!legacy);
  const rowHtml = (r) => {
    const secret = r.hidden && !r.earned && !_trReveal.has(r.id);
    const name = secret ? "Versteckte Trophäe" : r.name;
    const sub = secret ? "Zum Aufdecken anklicken" : r.detail;
    const group = "";   // DLCs stehen in eigenen Abschnitten
    const icon = trImg(r.icon);
    const lead = `<span class="li-lead tr-ticon${r.earned ? "" : " locked"}">${icon && !secret ? `<img src="${esc(icon)}" alt="" loading="lazy" onerror="this.replaceWith(document.createRange().createContextualFragment(trCup('${TR_TYPE[r.type] ? r.type : "bronze"}', false)))">` : trCup(r.type, false)}</span>`;
    // Feste Spalten rechts: Datum bzw. Fortschritt | Seltenheit | Aktion – so steht alles bündig untereinander.
    let info = "", extra = "";
    if (r.earned) {
      const manual = r.source === "manual";
      info = `<span class="tr-when"${manual ? ' title="Von Hand abgehakt"' : ""}>${manual ? `<i class="tr-manual">abgehakt</i>` : ""}${esc(trWhen(r.earned_at))}</span>`;
      if (manual) extra = `<button class="icon-btn" data-act="unmark" title="Haken entfernen" aria-label="Haken entfernen">${TH_ICON.undo}</button>`;
    } else {
      if (r.target && r.progress != null) info = `<span class="li-pill tr-progress-pill" title="Fortschritt (PS5)">${r.progress} / ${r.target}</span>`;
      if (legacy) extra = `<button class="small secondary" data-act="mark">${TH_ICON.check}<span>Abhaken</span></button>`;
    }
    const act = `<span class="tr-c-info">${info}</span><span class="tr-c-rate">${trRate(r.rate)}</span>` +
                (legacy ? `<span class="tr-c-extra">${extra}</span>` : "");
    return `<div class="li tr-row${r.earned ? " got" : ""}${secret ? " secret" : ""}" data-id="${r.id}">
      ${lead}
      <span class="li-main"><b>${trCup(r.type)}${esc(name)}${group}</b><small>${esc(sub)}</small></span>
      <span class="li-act tr-act">${act}</span>
    </div>`;
  };
  const empty = `<div class="li-empty">${q ? "Keine Trophäe passt zur Suche." : _trFilter === "earned" ? "Noch keine Trophäe erhalten." : "Alle Trophäen erhalten – Glückwunsch!"}</div>`;
  if (!rows.length) { $("tr-list").innerHTML = empty; return; }
  if (!multi) { $("tr-list").innerHTML = rows.map(rowHtml).join(""); return; }
  // DLCs: eigene Abschnitte (Hauptspiel zuerst), innerhalb jeweils die gewählte Sortierung
  const all = (_tr && _tr.trophies) || [];
  const ids = Object.keys(groups).sort((a, b) => (a === "default" ? -1 : b === "default" ? 1 : a.localeCompare(b, undefined, { numeric: true })));
  $("tr-list").innerHTML = ids.map(gid => {
    const part = rows.filter(r => (r.group || "default") === gid);
    if (!part.length) return "";
    const inGroup = all.filter(r => (r.group || "default") === gid);
    const got = inGroup.filter(r => r.earned).length;
    const pct = inGroup.length ? Math.round(100 * got / inGroup.length) : 0;
    const title = gid === "default" ? "Hauptspiel" : (groups[gid] || `DLC ${gid}`);
    return `<div class="tr-group-head${gid === "default" ? "" : " dlc"}">
        <span class="tr-group-name">${gid === "default" ? "" : '<span class="tr-dlc-tag">DLC</span>'}${esc(title)}</span>
        <span class="tr-group-bar"><span style="width:${pct}%"></span></span>
        <span class="tr-group-count">${got} / ${inGroup.length}</span>
      </div>${part.map(rowHtml).join("")}`;
  }).join("");
}

$("tr-filter").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-f]");
  if (!b) return;
  _trFilter = b.dataset.f;
  $("tr-filter").querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
  renderTrackerList();
});

$("tr-list").addEventListener("click", async (ev) => {
  const row = ev.target.closest(".tr-row");
  if (!row) return;
  const id = Number(row.dataset.id);
  const btn = ev.target.closest("button[data-act]");
  if (!btn) {
    if (row.classList.contains("secret")) { _trReveal.add(id); renderTrackerList(); }
    return;
  }
  btn.disabled = true;
  try {
    await api("/api/tracker/mark", "POST", { id, on: btn.dataset.act === "mark" });
    if (btn.dataset.act === "mark") toast("Trophäe abgehakt – das Overlay zeigt sie jetzt an.");
  } catch (e) { showAlert(e.message); }
  loadTracker();
});

$("tr-active").addEventListener("change", async (ev) => {
  try { await api("/api/tracker/active", "POST", { active: ev.target.checked }); }
  catch (e) { showAlert(e.message); }
  loadTracker();
});

async function trackerSyncNow() {
  if (!_tr || !_tr.title) return loadTracker();
  try {
    const r = await api("/api/tracker/sync", "POST");
    toast(r.new ? `${r.new} neue Trophäe${r.new === 1 ? "" : "n"}!` : "Aktuell – nichts Neues.");
  } catch (e) { showAlert(e.message); }
  await loadTracker();
}

// --- Spiel wählen -------------------------------------------------------------
async function loadTrackerTitles(fresh = false) {
  if (_trTitlesBusy) return;
  _trTitlesBusy = true;
  showMsg("msg-tr-titles", "", "info");
  if (!fresh || !_trTitles)   // Ladezustand in der Liste statt gelber Textzeile
    $("tr-titles").innerHTML = '<div class="li-empty tr-loading"><span class="tr-spin" aria-hidden="true"></span>Lade deine Spiele von PSN …</div>';
  try { _trTitles = (await api("/api/tracker/titles" + (fresh ? "?fresh=1" : ""))).titles || []; }
  catch (e) { _trTitles = null; $("tr-titles").innerHTML = ""; return showMsg("msg-tr-titles", e.message, "err"); }
  finally { _trTitlesBusy = false; }
  showMsg("msg-tr-titles", "", "info");
  renderTrackerTitles();
}

function renderTrackerTitles() {
  const all = _trTitles || [];
  const q = ($("tr-title-search").value || "").trim().toLowerCase();
  const current = _tr && _tr.title && _tr.title.np_id;
  const list = all.filter(t => (!_trPlat || t.platform.split(",").includes(_trPlat)) && (!q || t.name.toLowerCase().includes(q)));
  // Anzahl mit Bedeutung: „128 Spiele“, beim Filtern „12 von 128 Spielen“
  const nAll = all.length, nList = list.length;
  setText("tr-titles-count", !_trTitles ? "" : nList === nAll
    ? `${nAll} ${nAll === 1 ? "Spiel" : "Spiele"}` : `${nList} von ${nAll} ${nAll === 1 ? "Spiel" : "Spielen"}`);
  $("tr-titles").innerHTML = list.length ? list.slice(0, 300).map(t => {
    const got = TR_TYPES.reduce((n, k) => n + (t.earned[k] || 0), 0);
    const total = TR_TYPES.reduce((n, k) => n + (t.defined[k] || 0), 0);
    const last = t.last_updated ? new Date(t.last_updated).toLocaleDateString("de-DE") : "";
    const icon = trImg(t.icon);
    const on = t.np_id === current;
    const pct = Math.max(0, Math.min(100, Math.round(Number(t.progress) || 0)));
    return `<div class="li tr-title${on ? " next" : ""}" data-np="${esc(t.np_id)}">
      <span class="li-lead tr-gicon"${icon ? ` style="--bg:url('${esc(encodeURI(icon).replace(/'/g, "%27"))}')"` : ""}>${icon ? `<img src="${esc(icon)}" alt="" loading="lazy" onerror="this.remove()">` : ""}</span>
      <span class="li-main"><b>${esc(t.name)}</b><small>${esc(trPlatLabel(t.platform))} · ${got}/${total} Trophäen${last ? ` · zuletzt ${esc(last)}` : ""}</small>
        <span class="tr-title-prog" title="${pct} % abgeschlossen"><span class="tr-group-bar"><span style="width:${pct}%"></span></span><span class="tr-title-pct">${pct} %</span></span></span>
      <span class="li-act">${on ? '<span class="li-tag">läuft</span>' : '<button class="small secondary" data-act="pick">Auswählen</button>'}</span>
    </div>`;
  }).join("") : `<div class="li-empty">${_trTitles ? (q || _trPlat ? "Kein Spiel passt zum Filter." : "In deiner Liste sind noch keine Spiele.") : ""}</div>`;
}

$("tr-plat-filter").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-p]");
  if (!b) return;
  _trPlat = b.dataset.p;
  $("tr-plat-filter").querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
  renderTrackerTitles();
});

async function trackerSelect(title, btn) {
  if (btn) btn.disabled = true;
  try {
    await api("/api/tracker/select", "POST", title);
    toast(`${title.name || "Spiel"} wird jetzt verfolgt.`);
    location.hash = "tracker/live";
  } catch (e) { showAlert(e.message); if (btn) btn.disabled = false; }
  await loadTracker();
  renderTrackerTitles();
}

$("tr-titles").addEventListener("click", (ev) => {
  const btn = ev.target.closest("button[data-act=pick]");
  if (!btn) return;
  const t = (_trTitles || []).find(x => x.np_id === btn.closest(".tr-title").dataset.np);
  if (t) trackerSelect(t, btn);
});

let _trNow = [];
async function trackerNowPlaying() {
  const btn = $("btn-tr-now");
  btn.disabled = true;
  showMsg("msg-tr-now", "Frage PSN …", "info");
  $("tr-now").innerHTML = "";
  try {
    _trNow = (await api("/api/tracker/now-playing")).playing || [];
    showMsg("msg-tr-now", _trNow.length ? "" : "Gerade läuft kein Spiel auf PS4/PS5 (oder die Konsole ist offline). PS3-Spiele bitte unten in der Liste auswählen.", "info");
    $("tr-now").innerHTML = _trNow.map((g, i) => `
      <div class="li no-lead">
        <span class="li-main"><b>${esc(g.name || g.title_id)}</b><small>${esc(g.platform)}${g.title ? ` · Liste: ${esc(g.title.name)}` : " · keine Trophäenliste gefunden"}</small></span>
        <span class="li-act">${g.title ? `<button class="small" data-now="${i}">Übernehmen</button>` : ""}</span>
      </div>`).join("");
  } catch (e) { showMsg("msg-tr-now", e.message, "err"); }
  btn.disabled = false;
}
$("tr-now").addEventListener("click", (ev) => {
  const btn = ev.target.closest("button[data-now]");
  const g = btn && _trNow[Number(btn.dataset.now)];
  if (g && g.title) trackerSelect(g.title, btn);
});

async function trackerSelectById() {
  const np_id = ($("tr-id").value || "").trim().toUpperCase();
  const platform = $("tr-id-plat").value;
  if (!/^NPWR\d{5}_\d{2}$/.test(np_id)) return showMsg("msg-tr-id", "Die ID hat die Form NPWR12345_00.", "err");
  showMsg("msg-tr-id", "", "info");
  await trackerSelect({ np_id, platform, service: platform === "PS5" ? "trophy2" : "trophy" });
}

// --- OBS-Overlay ----------------------------------------------------------------
function overlayUrl(kind = "trophies") { return `${location.origin}/overlay/${kind}`; }
function copyOverlayUrl(kind = "trophies") {
  navigator.clipboard.writeText(overlayUrl(kind)).then(() => toast("Adresse kopiert.")).catch(() => {});
}

function renderTrackerOverlaySettings(d) {
  setText("tr-ov-url", overlayUrl());
  setText("tr-plat-url", overlayUrl("platinum"));
  setText("tr-prof-url", overlayUrl("profile"));
  const o = d.overlay || {};
  const fields = [["tr-ov-layout", o.layout], ["tr-ov-recent", o.recent], ["tr-ov-secs", o.popup_seconds], ["tr-ov-scale", o.scale],
                  ["tr-ov-rare", o.rare_percent ?? 5]];
  _trOvPrefill = true;
  for (const [id, v] of fields) {
    const el = $(id);
    if (el && el !== document.activeElement && !el.closest(".dd.open") && String(el.value) !== String(v ?? "")) {
      el.value = v ?? "";
      el.dispatchEvent(new Event("change"));
    }
  }
  if ($("tr-ov-popup") !== document.activeElement) $("tr-ov-popup").checked = o.popup !== false;
  for (const [id, key] of [["tr-plat-fx", "platinum_fx"], ["tr-plat-sound", "platinum_sound"], ["tr-plat-chat", "platinum_chat"]])
    if ($(id) !== document.activeElement) $(id).checked = o[key] !== false;
  const po = d.profile_overlay || {};
  for (const [id, v] of [["tr-prof-layout", po.layout || "card"], ["tr-prof-scale", po.scale || 100]]) {
    const el = $(id);
    if (el !== document.activeElement && !el.closest(".dd.open") && String(el.value) !== String(v)) {
      el.value = v;
      el.dispatchEvent(new Event("change"));
    }
  }
  for (const [id, key] of [["tr-prof-avatar", "avatar"], ["tr-prof-level", "level"], ["tr-prof-total", "total"],
                           ["tr-prof-completion", "completion"]])
    if ($(id) !== document.activeElement) $(id).checked = po[key] !== false;
  if ($("tr-prof-transparent") !== document.activeElement) $("tr-prof-transparent").checked = !!po.transparent;
  // Profilbild und Level gibt es bei „Kompakt“ nicht
  document.querySelectorAll("#tr-prof-set .tr-prof-full").forEach(el => el.classList.toggle("hidden", po.layout === "compact"));
  if ($("tr-ov-transparent") !== document.activeElement) $("tr-ov-transparent").checked = !!o.transparent;
  _trOvPrefill = false;
}

let _trOvTimer = null;
$("tr-ov-set").addEventListener("change", () => {
  if (_trOvPrefill) return;
  clearTimeout(_trOvTimer);
  _trOvTimer = setTimeout(() => trackerSaveSettings({ overlay: {
    layout: $("tr-ov-layout").value, recent: $("tr-ov-recent").value, popup: $("tr-ov-popup").checked,
    popup_seconds: $("tr-ov-secs").value, scale: $("tr-ov-scale").value, rare_percent: $("tr-ov-rare").value,
    transparent: $("tr-ov-transparent").checked,
  } }, true), 350);
});
$("tr-plat-set").addEventListener("change", () => {
  if (_trOvPrefill) return;
  trackerSaveSettings({ overlay: { platinum_fx: $("tr-plat-fx").checked, platinum_sound: $("tr-plat-sound").checked,
                                   platinum_chat: $("tr-plat-chat").checked } }, true);
});

let _trProfTimer = null;
$("tr-prof-set").addEventListener("change", () => {
  if (_trOvPrefill) return;
  clearTimeout(_trProfTimer);
  _trProfTimer = setTimeout(() => trackerSaveSettings({ profile_overlay: {
    layout: $("tr-prof-layout").value, avatar: $("tr-prof-avatar").checked, level: $("tr-prof-level").checked,
    total: $("tr-prof-total").checked, scale: $("tr-prof-scale").value,
    completion: $("tr-prof-completion").checked, transparent: $("tr-prof-transparent").checked,
  } }, true), 350);
});

async function trackerTestProfile() {
  try {
    await api("/api/tracker/test-profile", "POST");
    toast("Test geschickt: eine Gold-Trophäe mehr, bis zum nächsten echten Abruf.");
  } catch (e) { showAlert(e.message); }
}

async function trackerTestPopup(kind = "normal") {
  try {
    await api(`/api/tracker/test-popup?kind=${encodeURIComponent(kind)}`, "POST");
    toast(kind === "platinum" ? "Platin-Feier geschickt (zählt nicht als echte Trophäe, keine Chat-Nachricht)."
                              : "Test-Einblendung geschickt.");
  } catch (e) { showAlert(e.message); }
}

async function trackerDetected(accept) {
  try {
    await api("/api/tracker/detected", "POST", { accept });
    if (accept) { toast("Tracker umgestellt."); _trTitles = null; }
  } catch (e) { showAlert(e.message); }
  loadTracker();
}

// --- PSN-Konto ----------------------------------------------------------------
function renderTrackerAccount(d) {
  $("tr-acc-status").textContent = d.linked
    ? `Verbunden${d.login_online_id ? ` als ${d.login_online_id}` : ""}.`
    : "Nicht verbunden. Einfach die drei Schritte unten durchgehen.";
  $("btn-psn-unlink").classList.toggle("hidden", !d.linked);
  setText("tr-link-title", d.linked ? "Neu verknüpfen (z. B. wenn der Token abgelaufen ist)" : "PSN-Konto verknüpfen");
  const tk = d.token || {};
  $("tr-token-row").classList.toggle("hidden", !d.linked || !tk.expires_at);
  if (tk.expires_at) {
    const until = new Date(tk.expires_at * 1000).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" });
    const renewed = tk.renewed_at
      ? ` Zuletzt erneuert am ${new Date(tk.renewed_at * 1000).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" })}.` : "";
    setText("tr-token-txt", tk.expired ? "Abgelaufen – bitte unten neu verknüpfen."
      : tk.renew_error ? `${tk.renew_error} Noch gültig bis ca. ${until}.`
      : tk.auto_renew ? `Bis ca. ${until}. Tally erneuert die Anmeldung rechtzeitig vorher automatisch, du musst nichts tun.${renewed}`
      : `Bis ca. ${until} (noch ${tk.days_left} ${tk.days_left === 1 ? "Tag" : "Tage"}). Danach bitte neu verknüpfen.`);
    $("tr-token-txt").classList.toggle("warn-text", !!tk.warn);
  }
  const sw = $("tr-switch");
  if (sw !== document.activeElement && !sw.closest(".dd.open") && sw.value !== (d.auto_switch || "ask")) {
    sw.value = d.auto_switch || "ask";
    _trSwPrefill = true;
    sw.dispatchEvent(new Event("change"));   // Anzeige des Dropdowns nachziehen
    _trSwPrefill = false;
  }
  setText("tr-presence-err", d.presence_error && d.auto_switch !== "off" ? ` Zuletzt nicht möglich: ${d.presence_error}` : "");
  const onlyLive = $("tr-only-live");
  if (onlyLive !== document.activeElement) onlyLive.checked = d.only_live !== false;
  const track = $("tr-track-id"), poll = $("tr-poll");
  if (track !== document.activeElement) track.value = d.track_online_id || "";
  if (poll !== document.activeElement && String(poll.value) !== String(d.poll_seconds || 30)) {
    poll.value = d.poll_seconds || 30;
    poll.dispatchEvent(new Event("input"));
  }
}

let _trSwPrefill = false;
$("tr-switch").addEventListener("change", (ev) => {
  if (!_trSwPrefill) trackerSaveSettings({ auto_switch: ev.target.value });
});

async function psnLink() {
  const npsso = ($("tr-npsso").value || "").trim();
  if (!npsso) return showMsg("msg-psn", "Bitte den kopierten Inhalt der Token-Seite einfügen.", "err");
  const btn = $("btn-psn-link");
  btn.disabled = true;
  showMsg("msg-psn", "Verbinde mit PSN …", "info");
  try {
    const r = await api("/api/psn/link", "POST", { npsso });
    $("tr-npsso").value = "";
    showMsg("msg-psn", `Verbunden${r.online_id ? ` als ${r.online_id}` : ""}. Jetzt unter „Spiel wählen“ das Spiel aussuchen.`, "ok");
    toast("PSN-Konto verknüpft.");
    _trTitles = null;
  } catch (e) { showMsg("msg-psn", e.message, "err"); }
  btn.disabled = false;
  loadTracker();
}

async function psnUnlink() {
  const ok = await askConfirm({ title: "PSN-Verbindung trennen?", text: "Tally löscht den gespeicherten Token und hört auf, Trophäen abzufragen. Das gewählte Spiel bleibt gespeichert.", ok: "Trennen", danger: true });
  if (!ok) return;
  try { await api("/api/psn/link", "DELETE"); toast("PSN-Verbindung getrennt."); }
  catch (e) { showAlert(e.message); }
  _trTitles = null;
  loadTracker();
}

// Einfügen genügt: sofort verbinden
$("tr-npsso").addEventListener("paste", () => setTimeout(psnLink, 50));

async function trackerSaveSettings(patch, quiet = false) {
  const msg = patch.overlay ? null : "msg-tr-set";
  try {
    await api("/api/tracker/settings", "POST", patch);
    if (msg) showMsg(msg, "Gespeichert.", "ok");
    if ("track_online_id" in patch) _trTitles = null;
  } catch (e) {
    if (msg) showMsg(msg, e.message, "err"); else showAlert(e.message);
  }
  loadTracker();
}
