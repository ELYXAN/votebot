// Trophäenliste: alle Spiele und Trophäen eines PSN-Kontos zum Nachschlagen.
// Nutzt die Bausteine aus tracker.js (trCup, trImg, trRate, trWhen, …); app.js ruft
// trophylistViewChanged() beim Bereichswechsel. Adresse: #trophylist = Spieleliste,
// #trophylist/NPWR… = Trophäen dieses Spiels als eigene Seite.

let _tli = null;                 // Spieleliste + Gesamtstand (/api/trophylist/titles)
let _tliGame = null;             // gewähltes Spiel (/api/trophylist/game)
let _tliInView = false;
let _tliBusy = false;
let _tliListAt = 0, _tliGameAt = 0;   // letzter Ladeversuch von Liste und Spiel (ms)
let _tliAcc = localStorage.getItem("tally-tl-account") || "";
let _tliSel = localStorage.getItem("tally-tl-game") || "";
let _tliStatus = "";
let _tliPlat = "";
let _tliFilter = "open";
let _tliGameSort = localStorage.getItem("tally-tl-game-sort") || "recent";
let _tliSort = localStorage.getItem("tally-tl-sort") || "game";
let _tliListKey = "";
let _tliReq = 0;
let _tliGuides = {};             // np_id -> Schwierigkeit/Dauer laut Guides (/api/trophylist/guides)
let _tliPlay = {};              // np_id -> eigene Spielzeit laut Sony (/api/trophylist/playtime)
let _tliPlayReq = 0;
let _tliRoute = "";              // NP-ID aus der Adresse, "" = Spieleliste
let _tliListScroll = 0;          // Scrollstand der Spieleliste (fürs Zurück)
const _tliReveal = new Set();    // aufgedeckte versteckte Trophäen ("np_id:id")
let _tliRevealAll = localStorage.getItem("tally-tl-reveal") === "1";   // alle versteckten aufdecken (gemerkt)
let _tliLang = localStorage.getItem("tally-tl-lang") === "en" ? "en" : "de";   // Sprache der Trophäentexte (gemerkt)
const _tliEn = {};               // np_id -> englische Texte (/api/trophylist/english)
const _tliEnBusy = new Set();
let _tliLive = localStorage.getItem("tally-tl-live") !== "0";   // Spielseite laufend aktualisieren (gemerkt)
let _tliLiveTimer = 0, _tliLiveBusy = false;

const tlSum = (o) => TR_TYPES.reduce((n, k) => n + (Number((o || {})[k]) || 0), 0);
const tlQuery = (o) => Object.entries(o).filter(([, v]) => v !== "" && v != null && v !== false)
  .map(([k, v]) => `${k}=${encodeURIComponent(v === true ? 1 : v)}`).join("&");
const tlNum = (n) => Number(n || 0).toLocaleString("de-DE");

function trophylistViewChanged(name, pane) {
  const inView = name === "trophylist";
  const wasIn = _tliInView;
  _tliInView = inView;
  if (!inView) return tlLiveStop();
  _tliRoute = /^NPWR\d{5}_\d{2}$/i.test(pane || "") ? pane.toUpperCase() : "";
  if (!wasIn || !_tli) loadTrophylist();
  else tlApplyRoute();
}

// Liste oder Spiel zeigen, je nach Adresse
function tlApplyRoute() {
  const t = _tliRoute && ((_tli && _tli.titles) || []).find(x => x.np_id === _tliRoute);
  const detail = !!t;
  const wasDetail = !$("tl-detail").classList.contains("hidden");
  $("tl-overview").classList.toggle("hidden", detail);
  $("tl-detail").classList.toggle("hidden", !detail);
  if (detail) {
    if (!wasDetail) scrollTo({ top: 0 });
    if (!_tliGame || _tliGame.np_id !== t.np_id || _tliGame.error) openTrophylistGame(t);
    else { _tliGame.title = t; renderTrophylistGame(); tlLiveKick(); }
  } else {
    tlLiveStop();
    if (_tliRoute && _tli) {   // Spiel gibt es in diesem Konto nicht (mehr)
      _tliRoute = "";
      history.replaceState(null, "", "#trophylist");
    }
    if (wasDetail) requestAnimationFrame(() => scrollTo({ top: _tliListScroll }));
  }
}

async function loadTrophylist() {
  if (_tliBusy) return;
  _tliBusy = true;
  _tliListAt = Date.now();
  const acc = _tliAcc;
  showMsg("msg-tl", "", "info");
  try {
    let linked = _tr ? _tr.linked : null;
    if (linked === null) { try { _tr = await api("/api/tracker"); linked = _tr.linked; } catch (e) { linked = true; } }
    $("tl-empty").innerHTML = linked ? "" : 'Tally ist noch nicht bei PSN angemeldet. Im <a href="#tracker/account">Trophy-Tracker unter „PSN-Konto“</a> in drei kurzen Schritten verbinden, dann erscheinen hier alle deine Spiele.';
    $("tl-empty").classList.toggle("hidden", !!linked);
    $("tl-main").classList.toggle("hidden", !linked);
    $("tl-head").classList.toggle("hidden", !linked || !_tli);
    if (!linked) return;
    if (!_tli) $("tl-games").innerHTML = '<div class="li-empty tr-loading"><span class="tr-spin" aria-hidden="true"></span>Lade die Spiele von PSN …</div>';
    const old = _tli;
    try {
      const d = await api("/api/trophylist/titles?" + tlQuery({ online_id: acc }));
      if (acc !== _tliAcc) return;
      _tli = d;
    } catch (e) {
      if (acc !== _tliAcc) return;
      if (!_tli) $("tl-games").innerHTML = "";
      showMsg("msg-tl", e.message, "err");
      return;
    }
    $("tl-head").classList.remove("hidden");
    if (!old || JSON.stringify(old) !== JSON.stringify(_tli)) renderTrophylist();
    tlApplyRoute();
    if (!old || old.titles.length !== _tli.titles.length) loadTrophylistGuides();
    loadTrophylistPlaytime();
  } finally {
    _tliBusy = false;
    if (acc !== _tliAcc) loadTrophylist();     // währenddessen wurde das Konto gewechselt
  }
}

// Guide-Werte kommen getrennt, weil das Nachschlagen bei großen Listen einige Sekunden dauert.
async function loadTrophylistGuides() {
  const acc = _tliAcc;
  try {
    const r = await api("/api/trophylist/guides?" + tlQuery({ online_id: acc }));
    if (acc !== _tliAcc) return;
    _tliGuides = r.guides || {};
  } catch (e) { return; }
  renderTrophylistGames();
}

// Spielzeiten ebenfalls getrennt: Beim ersten Mal muss Tally manche Spiele erst bei Sony zuordnen
// und liefert dann Zwischenstände (more).
async function loadTrophylistPlaytime() {
  const acc = _tliAcc, req = ++_tliPlayReq;
  for (let more = true; more;) {
    try {
      const r = await api("/api/trophylist/playtime?" + tlQuery({ online_id: acc }));
      if (acc !== _tliAcc || req !== _tliPlayReq) return;
      _tliPlay = r.playtimes || {};
      more = !!r.more;
    } catch (e) { return; }
    renderTrophylistGames();
    tlRenderGamePlaytime();
  }
}
function tlPlayTag(np) {
  const p = _tliPlay[np];
  if (!p || !p.seconds) return "";
  const min = Math.max(1, Math.floor(p.seconds / 60)), h = Math.floor(min / 60);
  const time = `${tlNum(h)} Std. ${min % 60} Min.`;
  const tip = p.shared ? `Deine Spielzeit laut PSN: ${time} (ganze Sammlung)` : `Deine Spielzeit laut PSN: ${time}`;
  return `<span class="tl-diff tl-play" title="${esc(_tli && _tli.own ? tip : tip.replace("Deine Spielzeit", "Spielzeit"))}"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/></svg>${h ? `${tlNum(h)}h` : `${min}min`}</span>`;
}
function tlRenderGamePlaytime() {
  if (_tliGame && _tliGame.title) $("tl-game-play").innerHTML = tlPlayTag(_tliGame.title.np_id);
}

// --- Guide-Werte -------------------------------------------------------------
const tlHalf = (v) => (Math.round(v * 2) / 2).toLocaleString("de-DE");
// Kurzformen: „6/10“ und „80h“, farbig nach Stufe (leicht → brutal)
const tlLevel = (v, steps) => ["easy", "mid", "hard", "brutal"][steps.filter(x => v > x).length];
function tlDiff(d, title) {
  if (!d) return "";
  return `<span class="tl-diff d-${tlLevel(d, [3, 5, 7])}" title="${esc(title || "Schwierigkeit laut Guides (1–10)")}">${tlHalf(d)}/10</span>`;
}
function tlHrs(h, title) {
  if (!h) return "";
  return `<span class="tl-diff d-${tlLevel(h, [15, 40, 100])}" title="${esc(title || "Dauer laut Guides")}">${h < 1 ? "<1" : Math.round(h)}h</span>`;
}
function tlRunsTag(n) {
  if (!n) return "";
  return `<span class="tl-diff d-${tlLevel(n, [1, 2, 3])}" title="${tlRuns(n)} laut Guides">${n}×</span>`;
}
function tlRuns(n) { return n ? `${n} ${n === 1 ? "Durchgang" : "Durchgänge"}` : ""; }
// Hinter dem Spielnamen: Schwierigkeit, Dauer und Durchgänge der Platin (ohne Platin: 100 %)
// laut Guides. Die Werte je DLC stehen auf der Seite des Spiels.
function tlGuideTags(t, g) {
  if (!g) return "";
  const p = g.plat;
  const out = tlDiff(p.difficulty) + tlHrs(p.hours) + tlRunsTag(p.runs);
  return out ? `<span class="tl-tags" title="${t.defined.platinum ? "Platin" : "100 %"} laut Guides">${out}</span>` : "";
}

// Nicht mehr erreichbare Trophäen und angekündigte Server-Abschaltungen laut PSNP+
function tlLostText(lost) {
  if (!lost || !(lost.whole || lost.count)) return "";
  if (lost.whole) return "🚫 Dieses Spiel ist laut PSNP+ komplett nicht mehr erreichbar.";
  return (lost.count === 1 ? "🚫 1 Trophäe ist laut PSNP+ nicht mehr erreichbar."
    : `🚫 ${lost.count} Trophäen sind laut PSNP+ nicht mehr erreichbar.`)
    + (lost.platin ? " Die Platin ist damit auch nicht mehr möglich." : "");
}
const tlShutDay = (shut) => new Date(shut.at * 1000).toLocaleDateString("de-DE");
const tlShutText = (shut) => shut ? `⚠️ Server-Abschaltung am ${tlShutDay(shut)} angekündigt. Online-Trophäen danach nicht mehr erreichbar.` : "";
function tlWarnTags(np) {
  const w = ((_tli && _tli.warnings) || {})[np];
  if (!w) return "";
  const lost = w.unobtainable, shut = w.shutdown;
  return (lost ? `<span class="tl-diff tl-warn tl-lost-pill" title="${esc(tlLostText(lost))}">${lost.whole ? "nicht erreichbar" : `${lost.count} nicht erreichbar`}</span>` : "")
    + (shut ? `<span class="tl-diff tl-warn d-hard" title="${esc(tlShutText(shut))}">Abschaltung am ${tlShutDay(shut)}</span>` : "");
}

// --- Konto ------------------------------------------------------------------
$("tl-account-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  tlSetAccount(($("tl-account").value || "").trim());
});
$("tl-account-own").addEventListener("click", () => tlSetAccount(""));

function tlSetAccount(id) {
  _tliAcc = id;
  localStorage.setItem("tally-tl-account", id);
  _tli = null; _tliGame = null; _tliPlay = {}; _tliListKey = ""; _tliShowAll = false;
  $("tl-account").value = "";
  $("tl-games").innerHTML = "";
  if (location.hash !== "#trophylist") location.hash = "trophylist";
  loadTrophylist();
}

// --- Gesamtstand und Spieleliste ---------------------------------------------
function renderTrophylist() {
  const d = _tli || {};
  const s = d.summary || {};
  setText("tl-account-name", d.online_id || "Dein Konto");
  $("tl-account-own").classList.toggle("hidden", !!d.own);
  const pct = s.count ? Math.floor(100 * s.earned_count / s.count) : 0;
  setText("tl-earned", tlNum(s.earned_count));
  setText("tl-total", ` / ${tlNum(s.count)} Trophäen`);
  setText("tl-pct", `${pct} %`);
  $("tl-fill").style.width = pct + "%";
  $("tl-types").innerHTML = TR_TYPES.filter(k => (s.defined || {})[k]).map(k =>
    `<span class="tr-type">${trCup(k)}<b>${tlNum(s.earned[k])}</b><small>/ ${tlNum(s.defined[k])}</small></span>`).join("");
  const stat = (n, label) => `<div class="tl-stat"><b>${tlNum(n)}</b><span>${label}</span></div>`;
  $("tl-stats").innerHTML = stat(s.games, s.games === 1 ? "Spiel" : "Spiele") +
    stat(s.complete, "auf 100 %") + stat(s.open, s.open === 1 ? "Trophäe offen" : "Trophäen offen");
  renderTrophylistGames();
}

// Ohne Guide-Wert ans Ende
const tlByGuide = (pick) => (a, b) => {
  const x = pick(_tliGuides[a.np_id]), y = pick(_tliGuides[b.np_id]);
  if (!x || !y) return (!x) - (!y) || a.name.localeCompare(b.name, "de");
  return x - y || a.name.localeCompare(b.name, "de");
};
const TL_GAME_SORTS = {
  recent: null,   // Reihenfolge von PSN: zuletzt gespielt zuerst
  easy: tlByGuide(g => g && g.plat.difficulty),
  short: tlByGuide(g => g && g.plat.hours),
  close: (a, b) => (b.progress < 100) - (a.progress < 100) || b.progress - a.progress || tlOpen(a) - tlOpen(b),
  open: (a, b) => tlOpen(b) - tlOpen(a) || a.name.localeCompare(b.name, "de"),
  name: (a, b) => a.name.localeCompare(b.name, "de", { sensitivity: "base" }),
};
const tlOpen = (t) => tlSum(t.defined) - tlSum(t.earned);

function tlGames() {
  const q = ($("tl-game-search").value || "").trim().toLowerCase();
  const list = ((_tli && _tli.titles) || []).filter(t =>
    (!_tliPlat || String(t.platform).split(",").includes(_tliPlat)) &&
    (!q || t.name.toLowerCase().includes(q)) &&
    (_tliStatus === "open" ? t.progress < 100
      : _tliStatus === "done" ? t.progress >= 100
      : _tliStatus === "noplat" ? (t.defined.platinum && !t.earned.platinum) : true));
  const sort = TL_GAME_SORTS[_tliGameSort];
  return sort ? list.slice().sort(sort) : list;
}

let _tliShowAll = false;
const TL_PAGE = 60;              // so viele Spiele zeigt die Liste, Rest über „Alle anzeigen“
function renderTrophylistGames() {
  if (!_tli) return;
  const all = _tli.titles || [], list = tlGames();
  const nAll = all.length, nList = list.length;
  setText("tl-games-count", nList === nAll ? `${nAll} ${nAll === 1 ? "Spiel" : "Spiele"}`
                                          : `${nList} von ${nAll} ${nAll === 1 ? "Spiel" : "Spielen"}`);
  const tracked = _tr && _tr.title && _tr.title.np_id;
  const limit = _tliShowAll ? list.length : TL_PAGE;
  const rows = list.slice(0, limit).map(t => {
    const got = tlSum(t.earned), total = tlSum(t.defined);
    const pct = Math.max(0, Math.min(100, Math.round(Number(t.progress) || 0)));
    const icon = trImg(t.icon);
    const last = t.last_updated ? new Date(t.last_updated).toLocaleDateString("de-DE") : "";
    const types = TR_TYPES.map(k => !t.defined[k] ? "<span></span>" :   // feste Spalten je Typ
      `<span class="tl-gt${t.earned[k] >= t.defined[k] ? " full" : ""}">${trCup(k)}<b>${t.earned[k] || 0}</b><small>/${t.defined[k]}</small></span>`).join("");
    const tag = t.np_id === tracked && _tli.own ? '<span class="li-tag">Im Tracker</span>' : "";
    return `<div class="li tr-title tl-title${t.np_id === _tliSel ? " next" : ""}" data-np="${esc(t.np_id)}" tabindex="0" role="link">
      <span class="li-lead tr-gicon"${icon ? ` style="--bg:url('${esc(encodeURI(icon).replace(/'/g, "%27"))}')"` : ""}>${icon ? `<img src="${esc(icon)}" alt="" loading="lazy" onerror="this.remove()">` : ""}</span>
      <span class="li-main"><span class="tl-name-row"><b>${esc(t.name)}</b>${tlPlayTag(t.np_id)}${tlGuideTags(t, _tliGuides[t.np_id])}${tlWarnTags(t.np_id)}${tag}</span><small>${esc(trPlatLabel(t.platform))}${last ? ` · zuletzt ${esc(last)}` : ""}${got < total ? ` · ${total - got} offen` : ""}</small></span>
      <span class="tl-g-prog" title="${got} / ${total} Trophäen · ${pct} % abgeschlossen">
        <span class="tl-g-head"><b class="tl-g-pct${t.earned.platinum ? " plat" : ""}">${t.earned.platinum ? trCup("platinum") : ""}${pct} %</b><small>${got} / ${total}</small></span>
        <span class="tr-group-bar"><span style="width:${pct}%"></span></span></span>
      <span class="tl-g-types">${types}</span>
      <span class="li-act"><svg class="ic tl-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg></span>
    </div>`;
  }).join("");
  const more = list.length > limit ? `<button class="li-more" id="tl-more">Alle ${list.length} anzeigen</button>` : "";
  $("tl-games").innerHTML = rows ? rows + more
    : `<div class="li-empty">${all.length ? "Kein Spiel passt zum Filter." : "In dieser Liste sind noch keine Spiele."}</div>`;
}

$("tl-games").addEventListener("click", (ev) => {
  if (ev.target.closest("#tl-more")) { _tliShowAll = true; return renderTrophylistGames(); }
  const row = ev.target.closest(".tl-title");
  if (!row) return;
  _tliListScroll = scrollY;
  location.hash = `trophylist/${row.dataset.np}`;
});
$("btn-tl-back").addEventListener("click", () => { location.hash = "trophylist"; });
$("tl-games").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && ev.target.closest(".tl-title")) ev.target.click();
});
$("tl-game-search").addEventListener("input", renderTrophylistGames);
$("tl-game-sort").value = _tliGameSort in TL_GAME_SORTS ? _tliGameSort : "recent";
$("tl-game-sort").addEventListener("change", (ev) => {
  _tliGameSort = ev.target.value;
  localStorage.setItem("tally-tl-game-sort", _tliGameSort);
  renderTrophylistGames();
});
for (const [id, attr, set] of [["tl-status", "s", (v) => { _tliStatus = v; }], ["tl-plat", "p", (v) => { _tliPlat = v; }]]) {
  $(id).addEventListener("click", (ev) => {
    const b = ev.target.closest(`button[data-${attr}]`);
    if (!b) return;
    set(b.dataset[attr]);
    $(id).querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
    renderTrophylistGames();
  });
}

// --- Ein Spiel ---------------------------------------------------------------
async function openTrophylistGame(t) {
  _tliGameAt = Date.now();
  _tliSel = t.np_id;
  localStorage.setItem("tally-tl-game", t.np_id);
  $("tl-games").querySelectorAll(".tl-title").forEach(r => r.classList.toggle("next", r.dataset.np === t.np_id));
  const req = ++_tliReq;
  if (!_tliGame || _tliGame.np_id !== t.np_id) {
    if (_tliGame) $("tl-search").value = "";
    _tliGame = { np_id: t.np_id, title: t, loading: true };
    renderTrophylistGame();
  }
  try {
    const g = await api("/api/trophylist/game?" + tlQuery({ np_id: t.np_id, service: t.service, platform: t.platform,
                                                             name: t.name, online_id: _tliAcc }));
    if (req !== _tliReq) return;
    tlTakeGame(g, t);
    _tliListKey = "";
    showMsg("msg-tl-game", "", "info");
  } catch (e) {
    if (req !== _tliReq) return;
    if (_tliGame.loading) _tliGame = { np_id: t.np_id, title: t, error: e.message };
    else showAlert(e.message);
  }
  renderTrophylistGame();
  loadTrophylistEnglish();
  tlLiveNext();
}

function tlTakeGame(g, t) {
  _tliGame = { ...g, title: t };
  if (!g.summary) return;
  // Stand in der Spieleliste gleich mitziehen
  t.earned = { ...g.summary.earned };
  const n = g.summary.count, e = g.summary.earned_count;
  if (t.progress < 100 || e < n) t.progress = e >= n ? 100 : Math.min(99, Math.round(100 * e / n));
}

// --- Live: neue Trophäen erscheinen von selbst ------------------------------------
// Nur solange die Seite eines Spiels sichtbar ist; je Abfrage höchstens 1 PSN-Anfrage.
const tlLiveOn = () => _tliLive && _tliInView && !document.hidden && _tliGame && _tliGame.trophies
  && !$("tl-detail").classList.contains("hidden");
const TL_LIVE_EVERY = 1;         // Sekunden, wie LIVE_EVERY in trophylist.py
let _tliLiveWait = 0;            // vom Limit erzwungener Abstand in Sekunden, 0 = keiner
const tlLiveLegacy = (t) => String(t.platform || "").split(",").every(p => ["PS3", "PSVITA"].includes(p.trim()));

function tlLiveStop() { clearTimeout(_tliLiveTimer); }
function tlLiveNext(failed = false, took = 0) {
  tlLiveStop();
  if (!tlLiveOn()) return;
  // live_next: Tally streckt den Abstand, wenn das PSN-Limit knapp wird. Nach Fehlern mindestens 30 s.
  const sec = Math.max(tlLiveLegacy(_tliGame.title) ? 120 : TL_LIVE_EVERY, _tliLiveWait, failed ? 30 : 0);
  // Takt ab Beginn der letzten Abfrage, sonst käme ihre Laufzeit jedes Mal obendrauf
  _tliLiveTimer = setTimeout(tlLiveTick, Math.max(250, sec * 1000 - took));
}
// Gleich nachsehen (Seite wieder sichtbar, Live eingeschaltet); Tally bremst zu häufige Abfragen selbst.
function tlLiveKick() {
  tlLiveStop();
  if (tlLiveOn()) tlLiveTick();
}
async function tlLiveTick() {
  if (!tlLiveOn() || _tliLiveBusy) return;
  _tliLiveBusy = true;
  const start = Date.now();
  const old = _tliGame, t = old.title, req = _tliReq;
  let failed = false;
  try {
    const g = await api("/api/trophylist/game?" + tlQuery({ np_id: t.np_id, service: t.service, platform: t.platform,
                                                             name: t.name, online_id: _tliAcc, live: true }));
    if (req !== _tliReq || _tliGame !== old) return;      // inzwischen anderes Spiel oder neu geladen
    _tliLiveWait = !tlLiveLegacy(t) && g.live_next > TL_LIVE_EVERY ? g.live_next : 0;
    const had = new Set(old.trophies.filter(r => r.earned).map(r => r.id));
    const fresh = g.trophies.filter(r => r.earned && !had.has(r.id));
    tlTakeGame(g, t);
    renderTrophylistGame();
    if (fresh.length) {
      renderTrophylistGames();
      const en = _tliLang === "en" && _tliEn[g.np_id];
      const name = (r) => (en && en.trophies[r.id] && en.trophies[r.id].name) || r.name;
      toast(fresh.length === 1 ? `Neue Trophäe: ${name(fresh[0])}` : `${fresh.length} neue Trophäen`);
    }
  } catch (e) {
    failed = true;         // still weiterversuchen, der letzte Stand bleibt stehen
  } finally {
    _tliLiveBusy = false;
    tlLiveNext(failed, Date.now() - start);
  }
}
function tlRenderLive() {
  $("btn-tl-live").setAttribute("aria-pressed", _tliLive ? "true" : "false");
  // Nur wenn Sony das Konto gebremst hat: Dann fragt Tally vorübergehend seltener.
  const hit = _tliLive && _tliGame && !tlLiveLegacy(_tliGame.title) && _tliGame.limit_hit;
  const time = (ms) => new Date(ms).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
  $("btn-tl-live").classList.toggle("slow", !!hit);
  $("tl-limit-txt").classList.toggle("hidden", !hit);
  $("tl-limit-txt").textContent = !hit ? ""       // setText (app.js) gibt es beim Laden dieser Datei noch nicht
    : _tliLiveWait >= 60 ? `Sony hat bei ${hit.used} Anfragen in 15 Min. gebremst, Live pausiert bis ${time(Date.now() + _tliLiveWait * 1000)}`
    : `Sony hat um ${time(hit.at * 1000)} bei ${hit.used} Anfragen in 15 Min. gebremst, Live fragt bis morgen seltener`;
}
$("btn-tl-live").addEventListener("click", () => {
  _tliLive = !_tliLive;
  localStorage.setItem("tally-tl-live", _tliLive ? "1" : "0");
  tlRenderLive();
  tlLiveKick();
  tlKeepFresh();
});
document.addEventListener("visibilitychange", () => { tlLiveKick(); tlKeepFresh(); });
// Spieleliste jede Minute neu holen (Tally merkt sie sich 60 s, je Abruf 1–2 PSN-Anfragen).
// Was wegen eines Fehlers fehlt, versucht Tally auch ohne Live alle 30 s wieder.
function tlKeepFresh() {
  if (!_tliInView || document.hidden || _tliBusy) return;
  const now = Date.now();
  if (_tli && !$("tl-detail").classList.contains("hidden")) {
    if (_tliGame && _tliGame.error && now - _tliGameAt > 30000) openTrophylistGame(_tliGame.title);
  } else if (_tli ? _tliLive && now - _tliListAt > 62000 : now - _tliListAt > 30000) loadTrophylist();
}
setInterval(tlKeepFresh, 5000);
tlRenderLive();

// --- Sprache der Trophäen (DE/EN) ----------------------------------------------
// Englische Texte erst holen, wenn sie gebraucht werden; bis dahin bleiben die deutschen stehen.
async function loadTrophylistEnglish() {
  const g = _tliGame;
  if (_tliLang !== "en" || !g || !g.trophies || _tliEn[g.np_id] || _tliEnBusy.has(g.np_id)) return;
  const t = g.title;
  _tliEnBusy.add(g.np_id);
  try {
    _tliEn[g.np_id] = await api("/api/trophylist/english?" + tlQuery({ np_id: t.np_id, service: t.service, platform: t.platform }));
  } catch (e) {
    if (_tliGame && _tliGame.np_id === g.np_id && _tliLang === "en") {
      _tliLang = "de";           // nur für jetzt: die gemerkte Wahl bleibt
      showAlert(e.message);
    }
  } finally { _tliEnBusy.delete(g.np_id); }
  renderTrophylistTrophies();
}
function tlRenderLang() {
  $("tl-lang").querySelectorAll("button").forEach(b => {
    const on = b.dataset.l === _tliLang;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
}
$("tl-lang").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-l]");
  if (!b) return;
  _tliLang = b.dataset.l;
  localStorage.setItem("tally-tl-lang", _tliLang);
  renderTrophylistTrophies();
  loadTrophylistEnglish();
});

function renderTrophylistGame() {
  const g = _tliGame;
  if (!g) return;
  const t = g.title;
  const icon = trImg(t.icon), img = $("tl-game-icon");
  img.onerror = () => { img.onerror = null; img.src = "/static/favicon.svg"; };
  if (img.getAttribute("src") !== (icon || "/static/favicon.svg")) img.src = icon || "/static/favicon.svg";
  setText("tl-game-name", t.name);
  setText("tl-game-plat", trPlatLabel(t.platform));
  tlRenderGamePlaytime();
  tlRenderLive();
  const s = g.summary || { earned_count: tlSum(t.earned), count: tlSum(t.defined), total: t.defined, earned: t.earned };
  // wie bei PSN gerundet, aber 100 % erst, wenn wirklich alles da ist
  const pct = !s.count ? 0 : s.earned_count >= s.count ? 100 : Math.min(99, Math.round(100 * s.earned_count / s.count));
  setText("tl-game-earned", String(s.earned_count));
  setText("tl-game-total", ` / ${s.count} Trophäen`);
  setText("tl-game-pct", `${pct} %`);
  $("tl-game-fill").style.width = pct + "%";
  $("tl-game-types").innerHTML = TR_TYPES.filter(k => s.total[k]).map(k =>
    `<span class="tr-type">${trCup(k)}<b>${s.earned[k] || 0}</b><small>/ ${s.total[k]}</small></span>`).join("");
  const tracked = _tr && _tr.title && _tr.title.np_id === t.np_id;
  const btn = $("btn-tl-track");
  btn.classList.toggle("hidden", !(_tli && _tli.own));
  btn.disabled = !!tracked;
  btn.textContent = tracked ? "Wird im Tracker verfolgt" : "Im Tracker verfolgen";

  const lost = g.unobtainable || {};
  const lostTxt = tlLostText(lost);
  $("tl-lost").innerHTML = lostTxt ? `<div><span>${esc(lostTxt)}</span>${lost.reason ? ` <span class="tl-reason">(${esc(lost.reason)})</span>` : ""}</div>` : "";
  $("tl-lost").classList.toggle("hidden", !lostTxt);
  const shut = g.shutdown;
  $("tl-shutdown").textContent = tlShutText(shut);
  $("tl-shutdown").classList.toggle("hidden", !shut);
  renderTrophylistTrophies();
}

// Spielseite, Kopf einer Trophäengruppe: Schwierigkeit, Dauer, Durchgänge und Knopf zum Guide
function tlGroupGuide(g, gid) {
  const gd = g.guide;
  const p = gd && ((gd.groups || {})[gid] || (gid === "default" ? gd.plat : null));
  if (!p) return "";
  const tags = tlDiff(p.difficulty) + tlHrs(p.hours) + tlRunsTag(p.runs);
  const l = p.link && /^https:\/\//.test(p.link.url) ? p.link : null;
  return (tags ? `<span class="tl-tags">${tags}</span>` : "") + (l
    ? `<a class="tl-guide-link" href="${esc(l.url)}" target="_blank" rel="noopener noreferrer" title="Guide bei ${esc(l.source)} öffnen">Guide<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5h11v11M19 5L5 19"/></svg></a>` : "");
}

const TL_SORTS = {
  game: (a, b) => a.id - b.id,
  rarest: byRate(1),
  common: byRate(-1),
  type: (a, b) => (TR_TYPE_RANK[a.type] ?? 9) - (TR_TYPE_RANK[b.type] ?? 9) || a.id - b.id,
  recent: (a, b) => (b.earned_at || "").localeCompare(a.earned_at || "") || a.id - b.id,
  name: (a, b) => tlShownName(a).localeCompare(tlShownName(b), "de", { sensitivity: "base" }) || a.id - b.id,
};
const tlSecret = (r) => r.hidden && !r.earned && !_tliRevealAll && !_tliReveal.has(`${_tliGame.np_id}:${r.id}`);
const tlShownName = (r) => tlSecret(r) ? "\uffff" : r.name;

// Google-Suche zu einer fehlenden Trophäe; der Server setzt die englischen Namen ein.
// Verdeckte Trophäen: Name nicht in die Adresse schreiben (Vorschau beim Überfahren).
function tlSearch(title, r, secret) {
  if (r.earned) return "";
  const q = new URLSearchParams({ np_id: title.np_id, id: r.id, service: title.service || "", platform: title.platform || "",
    name: title.name || "", trophy: secret ? "" : r.name });
  const tip = secret ? "Bei Google suchen (verrät die Trophäe)" : "Bei Google nach dieser Trophäe suchen";
  return `<a class="tl-search-link" href="/api/trophylist/search?${esc(q.toString())}" target="_blank" rel="noopener noreferrer" title="${tip}" aria-label="${tip}"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg></a>`;
}

function renderTrophylistTrophies() {
  const g = _tliGame;
  tlRenderLang();
  if (!g) return;
  const box = $("tl-list");
  if (g.loading || g.error) {
    _tliListKey = "";
    box.innerHTML = g.error ? `<div class="li-empty">${esc(g.error)}</div>`
      : '<div class="li-empty tr-loading"><span class="tr-spin" aria-hidden="true"></span>Lade die Trophäen von PSN …</div>';
    return;
  }
  const en = _tliLang === "en" ? _tliEn[g.np_id] : null;
  const all = !en ? g.trophies || [] : (g.trophies || []).map(r => {
    const x = en.trophies[r.id] || {};
    return { ...r, name: x.name || r.name, detail: x.detail || r.detail };
  });
  const q = ($("tl-search").value || "").trim().toLowerCase();
  let rows = _tliFilter === "earned" ? all.filter(r => r.earned) : _tliFilter === "open" ? all.filter(r => !r.earned)
    : _tliFilter === "hidden" ? all.filter(r => r.hidden) : all.slice();
  if (q) rows = rows.filter(r => (r.name + " " + r.detail).toLowerCase().includes(q) && !tlSecret(r));
  rows.sort(TL_SORTS[_tliSort] || TL_SORTS.game);
  // Nur neu zeichnen, wenn sich sichtbar etwas geändert hat (die Live-Ansicht kommt jede Sekunde vorbei)
  const key = JSON.stringify([g.np_id, rows.map(r => [r.id, r.earned, r.source, r.earned_at, r.progress, r.rate, r.lost]),
    all.filter(r => r.earned).length, g.guide, [..._tliReveal], _tliRevealAll, _tliFilter, _tliSort, !!en]);
  if (key === _tliListKey) return;
  _tliListKey = key;
  // Zähler in den Filtern
  const nOpen = all.filter(r => !r.earned).length;
  $("tl-filter").querySelector('[data-f="open"]').textContent = `Offen (${nOpen})`;
  $("tl-filter").querySelector('[data-f="earned"]').textContent = `Erhalten (${all.length - nOpen})`;
  const nHidden = all.filter(r => r.hidden).length;
  $("tl-f-hidden").textContent = `Versteckt (${nHidden})`;
  $("tl-f-hidden").classList.toggle("hidden", !nHidden && _tliFilter !== "hidden");
  const nSecret = all.filter(r => r.hidden && !r.earned).length;
  $("btn-tl-reveal").classList.toggle("hidden", !nSecret);
  $("btn-tl-reveal").setAttribute("aria-pressed", _tliRevealAll ? "true" : "false");
  $("btn-tl-reveal").querySelector("span").textContent = _tliRevealAll ? "Wieder verdecken" : "Alle aufdecken";

  // Erhaltene Trophäen zeigen rechts das Datum, der Hinweis steht dort deshalb neben dem Namen
  const LOST_TAG = '<span class="tl-hid-tag tl-lost-pill" title="Laut PSNP+ nicht mehr erreichbar">nicht erreichbar</span>';
  const rowHtml = (r) => {
    const secret = tlSecret(r);
    const icon = trImg(r.icon);
    const lead = `<span class="li-lead tr-ticon${r.earned ? "" : " locked"}">${icon && !secret ? `<img src="${esc(icon)}" alt="" loading="lazy" onerror="this.replaceWith(document.createRange().createContextualFragment(trCup('${TR_TYPE[r.type] ? r.type : "bronze"}', false)))">` : trCup(r.type, false)}</span>`;
    let info = "";
    if (r.earned) {
      const manual = r.source === "manual";
      info = `<span class="tr-when"${manual ? ' title="Im Tracker von Hand abgehakt"' : ""}>${manual ? '<i class="tr-manual">abgehakt</i>' : ""}${esc(trWhen(r.earned_at))}</span>`;
    } else if (r.lost) {
      info = '<span class="li-pill tl-lost-pill" title="Laut PSNP+ nicht mehr erreichbar">nicht erreichbar</span>';
    } else if (r.target && r.progress != null) {
      info = `<span class="li-pill tr-progress-pill" title="Fortschritt (PS5)">${r.progress} / ${r.target}</span>`;
    }
    return `<div class="li tr-row${r.earned ? " got" : ""}${secret ? " secret" : ""}${r.lost && !r.earned ? " lost" : ""}" data-id="${r.id}">
      ${lead}
      <span class="li-main"><b>${trCup(r.type)}${esc(secret ? "Versteckte Trophäe" : r.name)}${r.hidden && !secret ? '<span class="tl-hid-tag" title="Versteckte Trophäe">versteckt</span>' : ""}${r.lost && r.earned ? LOST_TAG : ""}</b><small>${esc(secret ? "Zum Aufdecken anklicken" : r.detail)}</small></span>
      <span class="li-act tr-act"><span class="tr-c-info">${info}</span><span class="tr-c-rate">${trRate(r.rate)}</span>${tlSearch(g.title, r, secret)}</span>
    </div>`;
  };
  if (!rows.length) {
    box.innerHTML = `<div class="li-empty">${q ? "Keine Trophäe passt zur Suche." : _tliFilter === "hidden" ? "Dieses Spiel hat keine versteckten Trophäen." : _tliFilter === "earned" ? "Noch keine Trophäe erhalten." : _tliFilter === "open" ? "Alle Trophäen erhalten – Glückwunsch!" : "Keine Trophäen."}</div>`;
    return;
  }
  const groups = { ...g.groups, ...(en && en.groups) };
  const ids = [...new Set(all.map(r => r.group || "default"))]
    .sort((a, b) => (a === "default" ? -1 : b === "default" ? 1 : a.localeCompare(b, undefined, { numeric: true })));
  box.innerHTML = ids.map(gid => {
    const part = rows.filter(r => (r.group || "default") === gid);
    if (!part.length) return "";
    const inGroup = all.filter(r => (r.group || "default") === gid);
    const got = inGroup.filter(r => r.earned).length;
    const pct = inGroup.length ? Math.round(100 * got / inGroup.length) : 0;
    const title = gid === "default" ? "Hauptspiel" : (groups[gid] || `DLC ${gid}`);
    return `<div class="tr-group-head tl-group-head${gid === "default" ? "" : " dlc"}">
        <span class="tr-group-name">${gid === "default" ? "" : '<span class="tr-dlc-tag">DLC</span>'}<span class="tl-group-title" title="${esc(title)}">${esc(title)}</span>${tlGroupGuide(g, gid)}</span>
        <span class="tr-group-bar"><span style="width:${pct}%"></span></span>
        <span class="tr-group-count">${got} / ${inGroup.length}</span>
      </div>${part.map(rowHtml).join("")}`;
  }).join("");
}

$("tl-list").addEventListener("click", (ev) => {
  const row = ev.target.closest(".tr-row.secret");
  if (!row || !_tliGame || ev.target.closest(".tl-search-link")) return;
  _tliReveal.add(`${_tliGame.np_id}:${row.dataset.id}`);
  renderTrophylistTrophies();
});
$("tl-filter").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-f]");
  if (!b) return;
  _tliFilter = b.dataset.f;
  $("tl-filter").querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
  renderTrophylistTrophies();
});
$("btn-tl-reveal").addEventListener("click", () => {
  _tliRevealAll = !_tliRevealAll;
  localStorage.setItem("tally-tl-reveal", _tliRevealAll ? "1" : "0");
  renderTrophylistTrophies();
});
$("tl-sort").value = _tliSort in TL_SORTS ? _tliSort : "game";
$("tl-sort").addEventListener("change", (ev) => {
  _tliSort = ev.target.value;
  localStorage.setItem("tally-tl-sort", _tliSort);
  renderTrophylistTrophies();
});
$("tl-search").addEventListener("input", renderTrophylistTrophies);

$("btn-tl-track").addEventListener("click", async () => {
  const t = _tliGame && _tliGame.title;
  if (!t) return;
  const btn = $("btn-tl-track");
  btn.disabled = true;
  try {
    await api("/api/tracker/select", "POST", t);
    toast(`${t.name} wird jetzt im Trophy-Tracker verfolgt.`);
    _tr = await api("/api/tracker");
  } catch (e) { showAlert(e.message); }
  renderTrophylistGame();
  renderTrophylistGames();
});
