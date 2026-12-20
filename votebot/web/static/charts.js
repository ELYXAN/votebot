// Eigenständige Diagramme (SVG/HTML, keine externen Abhängigkeiten).
// Farben: Plätze 1-4 in den Trophäen-Metallen (Platin, Gold, Silber, Bronze),
// alle weiteren in silbrig-weißen Tönen.

function _hx(h) { h = h.replace("#", ""); return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]; }
function _hex(r, g, b) { return "#" + [r, g, b].map(v => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, "0")).join(""); }
function _lerp(a, b, t) { const A = _hx(a), B = _hx(b); return _hex(A[0] + (B[0] - A[0]) * t, A[1] + (B[1] - A[1]) * t, A[2] + (B[2] - A[2]) * t); }

// Verlaufsfarben der Diagramme wie --grad in style.css. Ein Theme kann sie über
// --viz-stops ändern („0 #34d6c6, .28 #4a9eff, …“); ohne Angabe der Clean-Rainbow.
const RAINBOW_DEFAULT = [[0, "#34d6c6"], [0.28, "#4a9eff"], [0.52, "#8b7bff"], [0.76, "#e46fd1"], [1, "#ff9a63"]];
let _vizPalette = null;
function vizPalette() {
  if (_vizPalette) return _vizPalette;
  let stops = [];
  try {
    const raw = getComputedStyle(document.documentElement).getPropertyValue("--viz-stops").trim();
    stops = raw.split(",").map(x => x.trim().split(/\s+/)).filter(x => x.length === 2 && /^#[0-9a-f]{6}$/i.test(x[1]))
      .map(([p, c]) => [parseFloat(p), c]).filter(([p]) => p >= 0 && p <= 1);
  } catch (e) { /* ohne Stylesheet: Standard */ }
  _vizPalette = stops.length >= 2 ? stops : RAINBOW_DEFAULT;
  return _vizPalette;
}
function vizPaletteReset() { _vizPalette = null; }
function rainbowAt(u) {
  const P = vizPalette();
  u = Math.min(1, Math.max(0, u));
  for (let i = 1; i < P.length; i++) {
    const [p1, c1] = P[i], [p0, c0] = P[i - 1];
    if (u <= p1) return _lerp(c0, c1, (u - p0) / (p1 - p0));
  }
  return P[P.length - 1][1];
}
// <stop>-Elemente des Verlaufs für SVG (links nach rechts)
function vizStops() {
  return vizPalette().map(([p, c]) => `<stop offset="${p}" stop-color="${c}"/>`).join("");
}

// --- Trophäen: Plätze 1-4 in Platin, Gold, Silber, Bronze ---
// Ein Pokal-Symbol pro Metall liegt einmal als <symbol> im Dokument und wird
// per <use> eingebunden (keine doppelten Verlaufs-IDs).
const TROPHIES = [
  { key: "plat", name: "Platin", stops: ["#ffffff", "#dcebfa", "#93b6dc", "#f4faff", "#7e9fc6"], pair: ["#f4faff", "#8fb3dc"] },
  { key: "gold", name: "Gold",   stops: ["#fff6c2", "#ffd75a", "#c98d16", "#ffe58a", "#9a6408"], pair: ["#ffe27a", "#c98d16"] },
  { key: "silv", name: "Silber", stops: ["#ffffff", "#e3e8ef", "#8e98a9", "#f5f7fa", "#6f7a8c"], pair: ["#ffffff", "#8e98a9"] },
  { key: "brnz", name: "Bronze", stops: ["#ffe0c4", "#eea46a", "#9d5527", "#f6bb88", "#7a3c17"], pair: ["#f6bb88", "#9d5527"] },
];

function ensureTrophySprite() {
  if (document.getElementById("trophy-sprite")) return;
  const grads = TROPHIES.map(t => `
    <linearGradient id="tr-${t.key}" x1="0" y1="0" x2="1" y2="1">
      ${t.stops.map((c, i) => `<stop offset="${[0, .32, .52, .62, 1][i]}" stop-color="${c}"/>`).join("")}
    </linearGradient>`).join("");
  // Pokal: Schale mit zwei Henkeln, Stiel, zweistufiger Sockel, Glanzlicht.
  const cup = (k) => `
    <symbol id="trophy-${k}" viewBox="0 0 24 24">
      <path d="M7.2 5.2H4.6a.9.9 0 0 0-.9 1c.2 2.6 1.6 4.4 4 4.9M16.8 5.2h2.6a.9.9 0 0 1 .9 1c-.2 2.6-1.6 4.4-4 4.9"
        fill="none" stroke="url(#tr-${k})" stroke-width="1.6" stroke-linecap="round"/>
      <path d="M6.8 3.2h10.4v4.3a5.2 5.2 0 0 1-10.4 0z" fill="url(#tr-${k})" stroke="rgba(0,0,0,.35)" stroke-width=".5"/>
      <path d="M10.8 12.5h2.4l.5 3.6h-3.4z" fill="url(#tr-${k})"/>
      <rect x="7.6" y="16" width="8.8" height="2.2" rx=".7" fill="url(#tr-${k})" stroke="rgba(0,0,0,.3)" stroke-width=".4"/>
      <rect x="6.2" y="18.6" width="11.6" height="2.4" rx=".9" fill="url(#tr-${k})" stroke="rgba(0,0,0,.35)" stroke-width=".4"/>
      <path d="M8.6 4.4v2.8a3.6 3.6 0 0 0 1.4 2.9" fill="none" stroke="#fff" stroke-opacity=".75" stroke-width=".9" stroke-linecap="round"/>
    </symbol>`;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.id = "trophy-sprite";
  svg.setAttribute("aria-hidden", "true");
  svg.style.cssText = "position:absolute;width:0;height:0;overflow:hidden";
  svg.innerHTML = `<defs>${grads}</defs>${TROPHIES.map(t => cup(t.key)).join("")}`;
  document.body.prepend(svg);
}

// Rang-Markierung: Pokal für Platz 1-4, sonst Nummer im Kästchen.
function rankMark(rank) {
  const t = TROPHIES[rank - 1];
  if (!t) return `<span class="hbar-rank">${rank}</span>`;
  ensureTrophySprite();
  return `<span class="trophy t-${t.key}" title="Platz ${rank} · ${t.name}"><svg viewBox="0 0 24 24"><use href="#trophy-${t.key}"/></svg></span>`;
}

// --- gemeinsamer Tooltip ---
let _tip = null;
function tip() {
  if (!_tip) { _tip = document.createElement("div"); _tip.className = "viz-tip"; document.body.appendChild(_tip); }
  return _tip;
}
function showTip(ev, html) {
  const t = tip();
  t.innerHTML = html;
  t.style.left = ev.clientX + "px";
  t.style.top = ev.clientY + "px";
  t.style.opacity = "1";
}
function hideTip() { if (_tip) _tip.style.opacity = "0"; }

function escC(s) {
  return (s == null ? "" : String(s)).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Kennzahlen-Leiste unter einem Chart: items = [[Wert, Beschriftung], ...]
function renderFoot(el, items) {
  if (!el) return;
  el.innerHTML = (items || []).map(([v, k]) =>
    `<div class="cf"><b title="${escC(v)}">${escC(v)}</b><span>${escC(k)}</span></div>`).join("");
}

// --- Leer-Grafiken: ein angedeutetes Diagramm in Kachelgröße statt eines Symbols.
// kind: line | bars | donut | table | columns. Die Formen liegen als silbrige
// Schemen da, ein Lichtstreif zieht langsam darüber (ein Platzhalter, der auf
// Daten wartet). Ohne Text: der Hinweis steht nur für Screenreader im aria-label.
function emptyArt(kind, title, text) {
  const u = "ea" + Math.random().toString(36).slice(2, 7);
  const defs = `<defs>
    <linearGradient id="${u}-g" x1="0" y1="0" x2="1" y2="0">${vizStops()}</linearGradient>
    <linearGradient id="${u}-a" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${rainbowAt(.5)}" stop-opacity=".2"/><stop offset="1" stop-color="${rainbowAt(.5)}" stop-opacity="0"/></linearGradient>
    <linearGradient id="${u}-s" x1="0" y1="0" x2="0" y2="1"><stop offset="0" class="ea-s1"/><stop offset="1" class="ea-s2"/></linearGradient>
    <linearGradient id="${u}-w" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#fff"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
    <mask id="${u}-m" maskUnits="userSpaceOnUse" x="0" y="0" width="400" height="200"><rect width="400" height="200" fill="#fff" fill-opacity=".4"/><rect class="ea-sweep" x="-180" y="0" width="180" height="200" fill="url(#${u}-w)"/></mask>
  </defs>`;
  const grid = () => [40, 80, 120, 160].map(y => `<line x1="0" x2="400" y1="${y}" y2="${y}" class="ea-grid"/>`).join("");
  let art = "";
  if (kind === "line") {
    const pts = [[0, 150], [40, 128], [80, 138], [120, 96], [160, 108], [200, 70], [240, 88], [280, 52], [320, 66], [360, 34], [400, 44]];
    const d = _smoothPath(pts, 200);
    const cols = pts.map(([x, y]) => `<rect x="${Math.min(382, Math.max(0, x - 9))}" y="${y + 16}" width="18" height="${184 - y}" rx="4" fill="url(#${u}-s)"/>`).join("");
    art = `${grid()}${cols}<path d="${d}L400,200L0,200Z" fill="url(#${u}-a)"/>
      <path d="${d}" fill="none" stroke="url(#${u}-g)" stroke-width="3" stroke-linecap="round" stroke-dasharray="1 9" opacity=".6"/>
      <path d="${d}" fill="none" stroke="url(#${u}-g)" stroke-width="3.5" stroke-linecap="round" mask="url(#${u}-m)"/>`;
  } else if (kind === "bars" || kind === "table") {
    const rows = [.92, .7, .55, .42, .3, .2];
    art = rows.map((w, i) => {
      const y = 8 + i * 32;
      if (kind === "table") return `<rect x="0" y="${y + 4}" width="16" height="10" rx="5" fill="url(#${u}-s)"/>
        <rect x="30" y="${y + 4}" width="${110 + w * 90}" height="10" rx="5" fill="url(#${u}-s)"/>
        <rect x="${330 - w * 40}" y="${y + 4}" width="${70 + w * 40}" height="10" rx="5" fill="url(#${u}-g)" opacity=".45" mask="url(#${u}-m)"/>
        <line x1="0" x2="400" y1="${y + 26}" y2="${y + 26}" class="ea-grid"/>`;
      return `<rect x="0" y="${y}" width="${110 + w * 70}" height="8" rx="4" fill="url(#${u}-s)"/>
        <rect x="370" y="${y}" width="30" height="8" rx="4" fill="url(#${u}-s)"/>
        <rect x="0" y="${y + 15}" width="400" height="5" rx="2.5" class="ea-track"/>
        <rect x="0" y="${y + 15}" width="${400 * w}" height="5" rx="2.5" fill="url(#${u}-g)" opacity=".55" mask="url(#${u}-m)"/>`;
    }).join("");
  } else if (kind === "donut") {
    const C = 2 * Math.PI * 80;
    art = `<circle cx="200" cy="100" r="80" fill="none" class="ea-ring" stroke-width="26"/>
      ${[[.45, 0], [.3, .465], [.205, .78]].map(([f, o]) => `<circle cx="200" cy="100" r="80" fill="none" stroke="url(#${u}-g)" stroke-width="26" stroke-dasharray="${(f * C).toFixed(1)} ${C.toFixed(1)}" stroke-dashoffset="${(-o * C).toFixed(1)}" transform="rotate(-90 200 100)" opacity=".5" mask="url(#${u}-m)"/>`).join("")}
      <circle cx="200" cy="100" r="56" fill="url(#${u}-s)"/>`;
  } else if (kind === "columns") {
    const hs = [.35, .55, .42, .7, .5, .82, .62, .9, .48, .66, .76, .58];
    art = grid() + hs.map((h, i) => {
      const x = 6 + i * 33.4, hh = h * 160;
      return `<rect x="${x}" y="${196 - hh}" width="22" height="${hh}" rx="5" fill="url(#${u}-s)"/>
        <rect x="${x}" y="${196 - hh}" width="22" height="${hh}" rx="5" fill="url(#${u}-g)" opacity=".4" mask="url(#${u}-m)"/>`;
    }).join("");
  }
  return `<div class="empty ea ea-${kind}">
    <svg class="ea-art" viewBox="0 0 400 200" preserveAspectRatio="${kind === "donut" ? "xMidYMid meet" : "none"}" role="img" aria-label="${escC(title)}">${defs}${art}</svg></div>`;
}

// --- Animationen ------------------------------------------------------------
// Jedes Diagramm baut sich beim ersten Zeichnen auf (Klasse .intro). Spätere
// Updates (neue Votes) gleiten nur weich zum neuen Stand. replayCharts() lässt
// das Intro erneut laufen, z. B. beim Öffnen des Dashboards.
const _reduceMotion = () => window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
function _intro(el) { const f = !el._introDone; el._introDone = true; return f && !_reduceMotion(); }
function replayCharts(root) {
  if (!root) return;
  root.querySelectorAll("[data-chart]").forEach(el => {
    if (typeof el._redraw !== "function") return;
    el._introDone = false;
    el._prevW = null;
    el._redraw();
  });
}
// Zahl weich hochzählen (für Kennzahlen und die Zahl im Ring)
function countTo(el, to, ms = 900) {
  if (!el) return;
  to = Number(to) || 0;
  const fmt = (v) => Math.round(v).toLocaleString("de-DE");
  // Gleiches Ziel wie die laufende Animation: weiterlaufen lassen
  if (el._countRaf && el._countVal === to) return;
  // Neues Ziel mitten in einer Animation: vom gerade angezeigten Wert aus weiter
  const from = el._countRaf ? (el._countNow || 0) : (el._countVal == null ? 0 : el._countVal);
  el._countVal = to;
  cancelAnimationFrame(el._countRaf);
  el._countRaf = 0;
  if (from === to || _reduceMotion()) { el.textContent = fmt(to); return; }
  const t0 = performance.now();
  const step = (t) => {
    const k = Math.min(1, (t - t0) / ms), e = 1 - Math.pow(1 - k, 3);
    el._countNow = from + (to - from) * e;
    el.textContent = fmt(el._countNow);
    el._countRaf = k < 1 ? requestAnimationFrame(step) : 0;
  };
  el._countRaf = requestAnimationFrame(step);
}

// --- generischer horizontaler Balken-Chart (Name + Wert oben, Balken darunter) ---
// Futuristisch wie die Linie: schmale Spur mit feinen Skalenstrichen, der Balken
// zeigt den Regenbogen-Verlauf bis zu seiner Länge und endet in einem leuchtenden
// Punkt in genau der Farbe an dieser Stelle. Neue Werte gleiten weich hin.
function renderBars(el, items, opts = {}) {
  el.dataset.chart = "bars";
  el._redraw = () => renderBars(el, items, opts);
  const count = opts.count || 10;
  const emptyText = opts.empty || "Noch keine Daten.";
  if (!items || !items.length) {
    el.classList.remove("bars");
    el.innerHTML = emptyArt("bars", emptyText, opts.emptyHint || "");
    el._prevW = {};
    return;
  }
  const intro = _intro(el);
  const prev = el._prevW || {};
  const data = items.slice(0, count);
  const max = Math.max(...data.map(d => d.votes), 1);
  el.classList.add("bars");
  el.innerHTML = "";
  const next = {};
  const fills = [];
  data.forEach((d, i) => {
    const row = document.createElement("div");
    row.className = "hbar-row hk" + (intro ? " intro" : "");
    row.style.setProperty("--i", i);
    const pct = Math.max((d.votes / max) * 100, 2);
    next[d.name] = pct;
    const rank = i + 1;
    const from = prev[d.name] != null ? prev[d.name] : 0;
    // Platz als erstes, breiteres Segment des Balkens („01“), gleiche Höhe und Neigung
    row.innerHTML = `
      <span class="hb-rank" style="--rc:${rainbowAt(0)}"><span>${String(rank).padStart(2, "0")}</span></span>
      <span class="hbar-label" title="${escC(d.name)}">${escC(d.name)}</span>
      <span class="hbar-val">${Number(d.votes).toLocaleString("de-DE")}</span>
      <div class="hbar-track"><div class="hbar-fill" style="width:${from}%;--c:${rainbowAt(pct / 100)};--gw:${(10000 / pct).toFixed(1)}%"></div></div>`;
    fills.push([row.querySelector(".hbar-fill"), pct, from, i]);
    row.addEventListener("mousemove", (ev) => showTip(ev, `<b>#${rank} ${escC(d.name)}</b><br>${d.votes} ${opts.unit || "Votes"}`));
    row.addEventListener("mouseleave", hideTip);
    el.appendChild(row);
  });
  el._prevW = next;
  // Im nächsten Frame auf die Zielbreite setzen: die CSS-Transition lässt sie wachsen
  requestAnimationFrame(() => requestAnimationFrame(() => fills.forEach(([f, pct, from, i]) => {
    if (intro) f.style.transitionDelay = `${120 + i * 60}ms`;
    if (from !== pct) f.style.width = pct + "%";
  })));
  if (_reduceMotion()) fills.forEach(([f, pct]) => { f.style.transition = "none"; f.style.width = pct + "%"; });
}

// Top-Spiele (Gesamt, aus dem Sheet)
function renderTopGames(el, standings) {
  renderBars(el, (standings || []).map(s => ({ name: s.name, votes: s.votes })),
    { count: 10, empty: "Noch keine Votes im Sheet.", emptyHint: "Sobald Spiele Votes haben, steht hier die Rangliste." });
}

// Meistgevotete Spiele dieser Session/Stream (aus bot.stats.votes_by_game)
function renderSessionTop(el, byGame) {
  const items = Object.entries(byGame || {}).map(([name, votes]) => ({ name, votes }))
    .sort((a, b) => b.votes - a.votes);
  renderBars(el, items, { count: 10, empty: "Noch keine Votes in dieser Session.", emptyHint: "Die meistgevoteten Spiele des Streams erscheinen hier." });
}

// Voter dieser Session: wer hat wie oft für welche Spiele gevotet
function renderVoters(el, voters) {
  el.dataset.chart = "voters";
  el._redraw = () => renderVoters(el, voters);
  const rows = Object.entries(voters || {}).map(([user, v]) => ({
    user, count: v.count || 0, weight: v.weight || 0, games: v.games || {},
  })).sort((a, b) => b.weight - a.weight);

  if (!rows.length) {
    el.innerHTML = emptyArt("table", "Noch keine Voter in dieser Session.", "Wer einlöst, landet hier mit Votes und Spielen.");
    return;
  }

  // Anteil jedes Voters am Session-Gewicht, als Haken-Balken wie bei den Spielen
  const wSum = Math.max(1, rows.reduce((t, r) => t + r.weight, 0));
  const body = rows.map((r, i) => {
    const games = Object.entries(r.games).sort((a, b) => b[1] - a[1])
      .map(([g, w]) => `<span class="gchip">${escC(g)} <b>${w}</b></span>`).join(" ");
    const share = r.weight / wSum * 100;
    const pct = Math.max(share, 2);
    return `<tr style="--i:${i}" title="${escC(r.user)}: ${r.count} ${r.count === 1 ? "Vote" : "Votes"}, Gewicht ${r.weight.toLocaleString("de-DE")}">
      <td class="vuser"><div class="hk vhk">
        <span class="hb-rank" style="--rc:${rainbowAt(0)}"><span>${String(i + 1).padStart(2, "0")}</span></span>
        <span class="hbar-label"><b>${escC(r.user)}</b><span class="vcount">${r.count} ${r.count === 1 ? "Vote" : "Votes"}</span></span>
        <span class="hbar-val">${share.toLocaleString("de-DE", { minimumFractionDigits: share < 10 ? 1 : 0, maximumFractionDigits: share < 10 ? 1 : 0 })} %</span>
        <div class="hbar-track"><div class="hbar-fill" style="width:${pct}%;--c:${rainbowAt(pct / 100)};--gw:${(10000 / pct).toFixed(1)}%"></div></div>
      </div></td>
      <td class="vgames"><div>${games}</div></td>
    </tr>`;
  }).join("");

  el.innerHTML = `<table class="${_intro(el) ? "intro" : ""}">
    <tr><th>Voter · Anteil am Gewicht</th><th>Spiele</th></tr>
    ${body}
  </table>`;
}

// --- Verteilung nach Belohnung: breiter Ring aus Verlaufsflächen, Zahl in der Mitte ---

// Zahl und „VOTES“ in der Donut-Mitte als Block genau mittig setzen: nach der
// sichtbaren Höhe der Zeichen (Ziffern und Großbuchstaben haben keine Unterlänge),
// nicht nach der Schriftbox, die oben mehr Luft hat als unten.
// Die Laufweite (letter-spacing) hängt auch hinter dem letzten Zeichen an und
// würde den Text seitlich verschieben, daher x um die halbe Laufweite versetzt.
const NUM_LS = -2, CAP_LS = 4, CAP_FS = 12, CAP_GAP = 11;
let _inkCanvas;
function _inkHeight(text, weight, size, family) {
  _inkCanvas = _inkCanvas || document.createElement("canvas");
  const ctx = _inkCanvas.getContext("2d");
  ctx.font = `${weight} ${size}px ${family}`;
  const m = ctx.measureText(text);
  return m.actualBoundingBoxAscent || size * 0.72;
}
function centerDonutText(svg, cx, fs) {
  const num = svg.querySelector(".dn-num"), cap = svg.querySelector(".dn-cap");
  const family = getComputedStyle(num).fontFamily || "sans-serif";
  const hNum = _inkHeight(num.textContent, 750, fs, family);
  const hCap = _inkHeight("VOTES", 700, CAP_FS, family);
  const topY = cx - (hNum + CAP_GAP + hCap) / 2;
  num.setAttribute("y", (topY + hNum).toFixed(2));
  cap.setAttribute("y", (topY + hNum + CAP_GAP + hCap).toFixed(2));
}

function renderRewardDonut(el, byReward) {
  el.dataset.chart = "donut";
  el._redraw = () => renderRewardDonut(el, byReward);
  const entries = Object.entries(byReward || {}).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  const total = entries.reduce((s, [, v]) => s + v, 0);
  if (!total) {
    el.classList.remove("donut");
    el.innerHTML = emptyArt("donut", "Noch keine Votes in dieser Session.", "Hier siehst du, welche Belohnungen eingelöst werden.");
    return;
  }
  el.classList.add("donut");
  const intro = _intro(el);
  const prevTotal = intro ? 0 : (el._donutTotal || 0);
  el._donutTotal = total;

  // Ring: außen 124, innen 90 -> 34 breit. Flächen mit geraden Kanten.
  const size = 260, cx = size / 2, ro = 124, ri = 90, rm = (ro + ri) / 2;
  const re = ri - 8;                      // Radius der feinen Farblinie in der Mitte
  const TAU = 2 * Math.PI, top = -Math.PI / 2;
  const many = entries.length > 1;
  // Lücke zwischen zwei Flächen: überall gleich breit (parallele Kanten), nicht
  // als Winkel, sonst liefe sie nach außen keilförmig auseinander.
  const half = many ? 2.5 : 0;            // halbe Lückenbreite in px
  const cut = (r) => Math.asin(half / r); // Winkel, um den die Kante bei Radius r zurückweicht
  // Sehr kleine Anteile bekommen eine Mindestbreite, damit sie als eigene
  // Fläche sichtbar bleiben; die übrigen teilen sich den Rest anteilig.
  const minSpan = 2 * cut(ri) + 6 / ri;
  const isSmall = (v) => many && (v / total) * TAU < minSpan;
  const small = entries.filter(([, v]) => isSmall(v)).length;
  const restTotal = entries.reduce((s, [, v]) => s + (isSmall(v) ? 0 : v), 0);

  const pt = (r, a) => `${(cx + r * Math.cos(a)).toFixed(2)} ${(cx + r * Math.sin(a)).toFixed(2)}`;
  // Ringstück von s bis e; an einer echten Segmentgrenze (cs/ce) springt die
  // Kante um die halbe Lücke zurück, so bleibt sie gerade und die Lücke gleich breit.
  const sector = (s0, e0, cs, ce) => {
    const so = s0 + (cs ? cut(ro) : 0), eo = e0 - (ce ? cut(ro) : 0);
    const si = s0 + (cs ? cut(ri) : 0), ei = e0 - (ce ? cut(ri) : 0);
    return `M${pt(ro, so)} A${ro} ${ro} 0 0 1 ${pt(ro, eo)} L${pt(ri, ei)} A${ri} ${ri} 0 0 0 ${pt(ri, si)}Z`;
  };

  let pos = top, defs = "";
  const arcs = entries.map(([name, val], i) => {
    const frac = val / total;
    const span = !many ? TAU : (isSmall(val) ? minSpan : (val / restTotal) * (TAU - small * minSpan));
    const a0 = pos, a1 = pos + span;
    pos += span;
    // Der ganze Ring trägt den Clean-Rainbow-Verlauf (wie die Fortschrittsleisten),
    // im Uhrzeigersinn von oben: jedes Segment zeigt den Ausschnitt an seiner Stelle.
    // Ein geschlossener Ring läuft Türkis -> Orange -> Türkis, damit oben keine Naht entsteht.
    const u0 = (a0 - top) / TAU, u1 = (a1 - top) / TAU;
    const colorAt = (t) => many ? rainbowAt(u0 + (u1 - u0) * t) : rainbowAt(1 - Math.abs(2 * t - 1));
    const c0 = colorAt(0), c1 = many ? colorAt(1) : rainbowAt(1);
    // Der Verlauf soll dem Bogen folgen. SVG kennt nur gerade Verläufe, deshalb
    // wird die Fläche in Stücke von höchstens 22,5° geteilt, jedes mit eigenem
    // Verlauf entlang seiner Sehne. Innere Stücke ragen ein wenig ins nächste
    // (gleiche Farbe an der Naht), so entsteht keine feine Haarlinie.
    const n = Math.max(1, Math.ceil(span / (Math.PI / 8)));
    let paths = "", echo = "";
    for (let k = 0; k < n; k++) {
      const s = a0 + span * k / n, e = a0 + span * (k + 1) / n;
      const first = k === 0, last = k === n - 1;
      const id = `dn-g-${i}-${k}`;
      const [x1, y1] = pt(rm, s).split(" "), [x2, y2] = pt(rm, e).split(" ");
      defs += `<linearGradient id="${id}" gradientUnits="userSpaceOnUse" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}">
        <stop offset="0" stop-color="${colorAt(k / n)}"/><stop offset="1" stop-color="${colorAt((k + 1) / n)}"/></linearGradient>`;
      const cs = many && first, ce = many && last;
      const over = ce ? 0 : 0.015;
      const es = s + (cs ? cut(re) : 0), ee = e - (ce ? cut(re) : 0);
      echo += `<path d="M${pt(re, es)} A${re} ${re} 0 0 1 ${pt(re, ee + (ce ? 0 : over))}" stroke="url(#${id})"/>`;
      paths += `<path d="${sector(s, e + over, cs, ce)}" fill="url(#${id})"/>`;
    }
    const pct = frac * 100 < 1 ? "<1%" : Math.round(frac * 100) + "%";
    // Legende: derselbe Ausschnitt mit mehreren Stützstellen, damit der Verlauf
    // nicht direkt (und matschig) von einer Farbe zur anderen springt.
    const css = many ? `linear-gradient(90deg,${[0, .25, .5, .75, 1].map(colorAt).join(",")})` : "var(--grad)";
    return { name, val, frac, c0, c1, css, paths, echo, pct };
  });

  const segs = arcs.map((a, i) => `<g class="seg" data-i="${i}">${a.paths}</g>`).join("");

  // Schriftgröße der Zahl richtet sich nach der Stellenzahl.
  const digits = String(total).length;
  const fs = digits <= 2 ? 70 : digits === 3 ? 58 : digits === 4 ? 46 : 38;

  const legend = arcs.map((a, i) => {
    const grad = a.css;
    return `<div class="li hk" data-i="${i}">
       <span class="hb-rank" style="--rc:${a.c0}"><span>${String(i + 1).padStart(2, "0")}</span></span>
       <div class="lrow">
         <span class="ln" title="${escC(a.name)}">${escC(a.name)}</span>
         <span class="lv">${a.val}</span>
         <span class="lp">${a.pct}</span>
       </div>
       <div class="lbar"><span style="width:${Math.max(a.frac * 100, 1.5)}%;background:${grad};--c:${a.c1};--i:${i}"></span></div>
     </div>`;
  }).join("");

  el.innerHTML = `
    <div class="donut-wrap${intro ? " intro" : ""}">
      <svg viewBox="0 0 ${size} ${size}" role="img" aria-label="Vote-Verteilung nach Belohnung">
        <defs>
          <linearGradient id="dn-num" x1="0" y1="0" x2="1" y2="0.35">
            ${vizStops()}
          </linearGradient>
          <mask id="dn-mask" maskUnits="userSpaceOnUse" x="-60" y="-60" width="${size + 120}" height="${size + 120}">
            <circle class="dn-sweep" cx="${cx}" cy="${cx}" r="${rm - 4}" fill="none" stroke="#fff" stroke-width="${ro - ri + 60}" pathLength="1" transform="rotate(-90 ${cx} ${cx})"/>
          </mask>
          <linearGradient id="dn-well" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stop-color="#05070c" stop-opacity="0.62"/>
            <stop offset="1" stop-color="#05070c" stop-opacity="0.30"/>
          </linearGradient>
          <linearGradient id="dn-wellrim" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stop-color="#000000" stop-opacity="0.55"/>
            <stop offset="0.6" stop-color="#ffffff" stop-opacity="0.04"/>
            <stop offset="1" stop-color="#ffffff" stop-opacity="0.26"/>
          </linearGradient>
          <linearGradient id="dn-gloss" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stop-color="#ffffff" stop-opacity="0.20"/>
            <stop offset="0.5" stop-color="#ffffff" stop-opacity="0"/>
            <stop offset="1" stop-color="#000000" stop-opacity="0.14"/>
          </linearGradient>
          ${defs}
        </defs>
        <!-- Mitte: dunkle, eingelassene Mulde; darum eine feine Linie in den Segmentfarben -->
        <circle cx="${cx}" cy="${cx}" r="${re - 7}" fill="url(#dn-well)" stroke="url(#dn-wellrim)" stroke-width="1.2"/>
        <!-- feiner Skalenring außen, dreht sich langsam (HUD) -->
        <circle class="dn-hud" cx="${cx}" cy="${cx}" r="${ro + 4}" fill="none" stroke-width="3" pathLength="120" stroke-dasharray="0.25 0.75"/>
        <g class="echo"${intro ? ' mask="url(#dn-mask)"' : ""} fill="none" stroke-width="2.5" stroke-linecap="round">${arcs.map((a, i) => `<g data-i="${i}">${a.echo}</g>`).join("")}</g>
        <!-- Spur des Rings -->
        <circle cx="${cx}" cy="${cx}" r="${rm}" fill="none" stroke="rgba(0,0,0,0.30)" stroke-width="${ro - ri}"/>
        <g class="segs"${intro ? ' mask="url(#dn-mask)"' : ""}>${segs}</g>
        <!-- Glanz: oben etwas heller, unten etwas dunkler -->
        <circle cx="${cx}" cy="${cx}" r="${rm}" fill="none" stroke="url(#dn-gloss)" stroke-width="${ro - ri}" pointer-events="none"/>
        <text class="dn-num" x="${cx - NUM_LS / 2}" y="${cx}" text-anchor="middle"
          fill="url(#dn-num)" font-size="${fs}">${prevTotal}</text>
        <text class="dn-cap" x="${cx + CAP_LS / 2}" y="${cx}" text-anchor="middle">VOTES</text>
      </svg>
      <div class="legend">${legend}</div>
    </div>`;

  centerDonutText(el.querySelector(".donut-wrap svg"), cx, fs);
  const num = el.querySelector(".dn-num");
  num._countVal = prevTotal;
  countTo(num, total, intro ? 1100 : 600);

  // Segment und Legendenzeile heben sich gegenseitig hervor.
  const wrap = el.querySelector(".donut-wrap");
  const focus = (i) => {
    wrap.classList.toggle("has-focus", i !== null);
    wrap.querySelectorAll("[data-i]").forEach(n => n.classList.toggle("on", Number(n.dataset.i) === i));
  };
  wrap.querySelectorAll(".seg, .li").forEach((n) => {
    const i = Number(n.dataset.i), a = arcs[i];
    n.addEventListener("mouseenter", () => focus(i));
    n.addEventListener("mouseleave", () => { focus(null); hideTip(); });
    if (n.classList.contains("seg")) {
      n.addEventListener("mousemove", (ev) => showTip(ev, `<b>${escC(a.name)}</b><br>${a.val} Votes · ${a.pct}`));
    }
  });
}

// --- Session-Verlauf: Votes je Session als Säulen (älteste links) ---
// Eine Reihe, eine Farbe (silbrig); die laufende bzw. jüngste Session in
// Platin hervorgehoben. Säulen höchstens 24px breit, oben 4px gerundet, am
// Boden gerade. Werte stehen nur an der höchsten und der jüngsten Säule,
// alle anderen im Tooltip.
// --- Verlauf: Votes je Session als Linie (wie der Sessionverlauf im Dashboard) ---
// Weiche Linie im Regenbogen-Verlauf mit Fläche und dezenten Säulen, dazu der
// Durchschnitt als gestrichelte Linie. Klick auf einen Punkt öffnet die Session.
let _sesObs = null;
function renderSessionChart(el, sessions, onPick, emptyMsg = null) {
  const key = JSON.stringify([sessions, emptyMsg]);
  if (el._sesKey === key && el.firstChild) { el._ses.onPick = onPick; return; }
  el._sesKey = key;
  el._ses = { data: (sessions || []).slice().reverse(), onPick, emptyMsg };
  el.dataset.chart = "sessions";
  el._redraw = () => _drawSessions(el);
  if (!_sesObs) _sesObs = new ResizeObserver(entries => entries.forEach(e => _redrawOnResize(e.target, _drawSessions)));
  if (!el._observed) { _sesObs.observe(el); el._observed = true; }
  _drawSessions(el);
}

function _drawSessions(el) {
  const { data, onPick, emptyMsg } = el._ses || { data: [] };
  el._drawnW = Math.round(el.clientWidth);
  if (!data.length) {
    el.innerHTML = emptyArt("line", ...(emptyMsg || ["Noch keine Sessions.", "Der Verlauf beginnt mit dem ersten Vote."]));
    return;
  }
  const intro = _intro(el);
  const W = Math.max(280, Math.round(el.clientWidth)), H = 250;
  const padL = 40, padR = 14, padT = 22, padB = 28;
  const pw = W - padL - padR, ph = H - padT - padB;
  const n = data.length;
  const vals = data.map(s => Number(s.points) || 0);
  const avg = vals.reduce((a, b) => a + b, 0) / n;
  const maxV = Math.max(4, ...vals);
  const raw = maxV / 4, mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const tick = [1, 2, 2.5, 5, 10].map(f => f * mag).find(t => t >= raw);
  const top = tick * 4;
  // Bei nur einer Session steht der Punkt in der Mitte
  const x = (i) => n === 1 ? padL + pw / 2 : padL + 12 + (i / (n - 1)) * (pw - 24);
  const y = (v) => padT + ph - (v / top) * ph;
  const fmt = (v) => Number(Math.round(v)).toLocaleString("de-DE");
  // Über mehr als ein Jahr hinweg braucht die Achse das Jahr
  const spanDays = n > 1 ? (data[n - 1].started_at - data[0].started_at) / 86400 : 0;
  const day = (ts) => new Date(ts * 1000).toLocaleDateString("de-DE", spanDays > 300
    ? { month: "short", year: "2-digit" } : { day: "2-digit", month: "2-digit" });
  const uid = "hs" + Math.random().toString(36).slice(2, 7);
  const maxIdx = vals.indexOf(Math.max(...vals)), lastIdx = n - 1;

  let grid = "";
  for (let k = 0; k <= 4; k++) {
    const yy = y(tick * k).toFixed(1);
    grid += `<line x1="${padL}" x2="${W - padR}" y1="${yy}" y2="${yy}" class="lc-grid${k ? "" : " base"}"/>
      <text x="${padL - 8}" y="${yy}" class="lc-tick" text-anchor="end" dominant-baseline="central">${fmt(tick * k)}</text>`;
  }
  // Datumsachse: höchstens ~8 Beschriftungen, die letzte immer
  const every = Math.max(1, Math.ceil(n / 8));
  let xl = "";
  data.forEach((s, i) => {
    if (i % every && i !== lastIdx) return;
    if (i !== lastIdx && lastIdx - i < every) return;
    xl += `<text x="${x(i).toFixed(1)}" y="${H - 8}" class="lc-tick" text-anchor="middle">${day(s.started_at)}</text>`;
  });
  const pts = vals.map((v, i) => [x(i), y(v)]);
  const line = n > 1 ? _smoothPath(pts, padT + ph) : "";
  const area = n > 1 ? `${line}L${x(n - 1).toFixed(1)},${(padT + ph).toFixed(1)}L${x(0).toFixed(1)},${(padT + ph).toFixed(1)}Z` : "";
  const step = n > 1 ? (pw - 24) / (n - 1) : pw;
  const cw = Math.max(2, Math.min(30, step * .5));
  // Viele Sessions: nur die wichtigen Punkte zeichnen, sonst wird die Linie zur Perlenkette
  const dense = n > 40;
  const cols = vals.map((v, i) => {
    const h = Math.max(0, padT + ph - y(v));
    return h > 0 ? `<rect class="lc-col${i === lastIdx && data[i].live ? " now" : ""}" style="--i:${i}" x="${(x(i) - cw / 2).toFixed(1)}" y="${(padT + ph - h).toFixed(1)}" width="${cw.toFixed(1)}" height="${h.toFixed(1)}" rx="${Math.min(5, cw / 2).toFixed(1)}"/>` : "";
  }).join("");
  const label = (i, cls) => `<text x="${x(i).toFixed(1)}" y="${(y(vals[i]) - 12).toFixed(1)}" class="hs-val ${cls}" text-anchor="middle">${fmt(vals[i])}</text>`;
  const avgY = y(avg).toFixed(1);
  // Farbe der Verlaufslinie an einer x-Position (der Verlauf spannt vom ersten bis zum letzten Punkt)
  const colAt = (px) => rainbowAt(n > 1 ? (px - x(0)) / (x(n - 1) - x(0)) : .5);

  el.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" class="lc hs${intro ? " intro" : ""}" style="--n:${n}" role="img" aria-label="Votes je Session">
    <defs>
      <linearGradient id="${uid}-s" x1="0" y1="0" x2="1" y2="0">${vizStops()}</linearGradient>
      <linearGradient id="${uid}-a" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${rainbowAt(.5)}" stop-opacity=".32"/><stop offset="1" stop-color="${rainbowAt(.5)}" stop-opacity="0"/></linearGradient>
    </defs>
    ${grid}${cols}
    <rect class="lc-band" y="${padT}" height="${ph}" width="0" x="0"/>
    ${area ? `<path class="lc-area" d="${area}" fill="url(#${uid}-a)"/>` : ""}
    ${n > 1 ? `<line x1="${padL}" x2="${W - padR}" y1="${avgY}" y2="${avgY}" class="lc-cmp"/>` : ""}
    ${line ? `<path d="${line}" class="lc-line" pathLength="1" stroke="url(#${uid}-s)"/>` : ""}
    ${pts.map(([px, py], i) => {
      if (dense && i !== lastIdx && i !== maxIdx) return "";
      // Einfarbig in der Linienfarbe an dieser Stelle, dunkler Ring trennt ihn von der Linie
      const c = colAt(px), last = i === lastIdx;
      return `${last ? `<circle class="hs-halo" cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="11" fill="${c}"/>` : ""}
        <circle class="hs-pt${last ? " last" : ""}" cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${last ? 7 : 5.5}" fill="${c}" style="--c:${c};--u:${n > 1 ? (i / (n - 1)).toFixed(3) : 1}"/>`;
    }).join("")}
    ${label(maxIdx, "max")}${maxIdx !== lastIdx ? label(lastIdx, "last") : ""}
    <line class="lc-cursor" y1="${padT}" y2="${padT + ph}" x1="0" x2="0"/>
    <circle class="lc-dot pt" r="7.5"/>
    ${xl}
    <rect class="lc-hit" x="${padL}" y="${padT}" width="${pw}" height="${ph + padB}" style="cursor:pointer"/>
  </svg>`;
  const svg = el.querySelector("svg"), band = svg.querySelector(".lc-band"), cur = svg.querySelector(".lc-cursor"), dot = svg.querySelector(".lc-dot");
  const hit = svg.querySelector(".lc-hit");
  const idxAt = (ev) => {
    const r = svg.getBoundingClientRect();
    return n === 1 ? 0 : Math.max(0, Math.min(n - 1, Math.round((ev.clientX - r.left - padL - 12) / step)));
  };
  hit.addEventListener("mousemove", (ev) => {
    const i = idxAt(ev), s = data[i], xi = x(i);
    svg.classList.add("hover");
    const bx = Math.max(padL, xi - step / 2);
    band.setAttribute("x", bx); band.setAttribute("width", Math.min(step, W - padR - bx));
    cur.setAttribute("x1", xi); cur.setAttribute("x2", xi);
    dot.setAttribute("cx", xi); dot.setAttribute("cy", y(vals[i]));
    dot.style.fill = colAt(xi);
    const diff = avg ? Math.round((vals[i] - avg) / avg * 100) : 0;
    showTip(ev, `<b>${escC(new Date(s.started_at * 1000).toLocaleDateString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" }))}${s.live ? " · Aktiv" : ""}</b><br>`
      + `${fmt(s.points)} Votes · ${s.votes} Einlösungen · ${s.voters} Voter`
      + (n > 1 ? `<br><span class="lc-tip-cmp">${diff >= 0 ? "+" : "−"}${Math.abs(diff)} % zum Durchschnitt</span>` : "")
      + (s.top_game ? `<br>Top: ${escC(s.top_game)}` : ""));
  });
  hit.addEventListener("mouseleave", () => { svg.classList.remove("hover"); hideTip(); });
  if (onPick) hit.addEventListener("click", (ev) => onPick(data[idxAt(ev)].id));
}

// --- Sessionverlauf: weiche Linie mit Fläche, dazu die Vergleichslinie -------
// d = Antwort von /api/dashboard/timeline. Gezeichnet wird in der echten
// Breite des Containers (neu bei Größenänderung), damit Schrift scharf bleibt.
let _lineObs = null;
// Nur bei echter Breitenänderung neu zeichnen. Der Beobachter meldet sich auch
// direkt nach dem ersten Zeichnen; das würde das Intro sofort abbrechen.
function _redrawOnResize(el, draw) {
  const w = Math.round(el.clientWidth);
  if (!w || w === el._drawnW) return;
  draw(el);
}
function renderLineChart(el, d) {
  // Gleiche Daten (nur die Uhrzeit ist weitergelaufen, aber noch im selben
  // Abschnitt): nicht neu zeichnen, sonst bräche ein laufendes Intro ab.
  const key = d ? JSON.stringify([d.session, d.compare, d.live, Math.floor(d.now / d.step)]) : "";
  if (el._lineKey === key && el.firstChild) return;
  el._lineKey = key;
  el._lineData = d;
  el.dataset.chart = "line";
  el._redraw = () => _drawLine(el);
  if (!_lineObs) _lineObs = new ResizeObserver(entries => entries.forEach(e => _redrawOnResize(e.target, _drawLine)));
  if (!el._observed) { _lineObs.observe(el); el._observed = true; }
  _drawLine(el);
}

// Weiche Kurve durch alle Punkte (Catmull-Rom als Bézier). k > 1 macht die
// Bögen runder. yMax = Nulllinie: Die Kurve schwingt nie darunter (keine
// „negativen Votes“), ebenso nie über den höchsten Punkt hinaus.
function _smoothPath(pts, yMax = Infinity, k = 1.25) {
  const n = pts.length;
  if (n < 2) return n ? `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}` : "";
  const yMin = Math.min(...pts.map(p => p[1]));
  const cy = (v) => Math.max(yMin, Math.min(yMax, v));
  let p = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < n - 1; i++) {
    const p0 = pts[Math.max(0, i - 1)], p1 = pts[i], p2 = pts[i + 1], p3 = pts[Math.min(n - 1, i + 2)];
    // Steigung nie breiter als der Abschnitt selbst, sonst bilden sich Schlaufen
    const span = p2[0] - p1[0];
    const t1x = Math.min((p2[0] - p0[0]) * k / 6, span * .5), t2x = Math.min((p3[0] - p1[0]) * k / 6, span * .5);
    const c1 = [p1[0] + t1x, cy(p1[1] + (p2[1] - p0[1]) * k / 6)];
    const c2 = [p2[0] - t2x, cy(p2[1] - (p3[1] - p1[1]) * k / 6)];
    p += `C${c1[0].toFixed(1)},${c1[1].toFixed(1)} ${c2[0].toFixed(1)},${c2[1].toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
  }
  return p;
}

function _drawLine(el) {
  const d = el._lineData;
  el._drawnW = Math.round(el.clientWidth);
  const W = Math.max(280, Math.round(el.clientWidth)), H = Math.max(180, Math.round(el.clientHeight) || 250);
  const sess = d && d.session;
  if (!sess || (!sess.slots.length && !d.compare.slots.length)) {
    el.innerHTML = emptyArt("line", "Noch kein Verlauf", "Mit dem ersten Vote einer Session wächst hier die Kurve.");
    return;
  }
  const intro = _intro(el);
  // Länge: bis jetzt (läuft) bzw. bis zum letzten Vote; der Vergleich nur so weit.
  const step = d.step;
  const startSlot = Math.floor(sess.started_at / step);
  const lastOwn = Math.max(0, ...sess.slots.map(s => s[0]));
  let len = d.live ? Math.max(lastOwn, Math.floor(d.now / step) - startSlot) + 1 : lastOwn + 1;
  if (!sess.slots.length) len = Math.max(len, d.compare.slots.length);
  len = Math.max(len, 2);
  // Lange Sessions zu 10- oder 15-Minuten-Abschnitten bündeln, damit die Linie ruhig bleibt.
  const group = len > 72 ? 3 : len > 36 ? 2 : 1;
  const n = Math.ceil(len / group);
  const own = new Array(n).fill(0), cnt = new Array(n).fill(0), cmp = new Array(n).fill(null);
  sess.slots.forEach(([i, p, c]) => { if (i < len) { own[Math.floor(i / group)] += p; cnt[Math.floor(i / group)] += c; } });
  d.compare.slots.forEach(([i, p]) => { if (i < len) { const k = Math.floor(i / group); cmp[k] = (cmp[k] || 0) + p; } });
  const hasCmp = d.compare.sessions > 0;

  const padL = 34, padR = 6, padT = 12, padB = 26;
  const pw = W - padL - padR, ph = H - padT - padB;
  const maxV = Math.max(4, ...own, ...cmp.map(v => v || 0));
  const raw = maxV / 4, mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const tick = [1, 2, 2.5, 5, 10].map(f => f * mag).find(s => s >= raw);
  const top = tick * 4;
  const x = (i) => padL + (n === 1 ? pw / 2 : (i / (n - 1)) * pw);
  const y = (v) => padT + ph - (v / top) * ph;
  const fmt = (v) => Number(Math.round(v)).toLocaleString("de-DE");
  const clock = (k) => new Date((startSlot + k * group) * step * 1000).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });

  let grid = "";
  for (let k = 0; k <= 4; k++) {
    const yy = y(tick * k).toFixed(1);
    grid += `<line x1="${padL}" x2="${W - padR}" y1="${yy}" y2="${yy}" class="lc-grid${k ? "" : " base"}"/>
      <text x="${padL - 8}" y="${yy}" class="lc-tick" text-anchor="end" dominant-baseline="central">${fmt(tick * k)}</text>`;
  }
  const xt = Math.min(6, n);
  let xl = "";
  for (let k = 0; k < xt; k++) {
    const i = Math.round(k * (n - 1) / Math.max(1, xt - 1));
    xl += `<text x="${x(i).toFixed(1)}" y="${H - 8}" class="lc-tick" text-anchor="${k === 0 ? "start" : k === xt - 1 ? "end" : "middle"}">${clock(i)}</text>`;
  }
  const ownPts = own.map((v, i) => [x(i), y(v)]);
  // Läuft die Session, ist der letzte Abschnitt noch nicht vorbei: gepunktet anhängen,
  // sonst sähe es aus, als bräche die Kurve gerade ein.
  const open = d.live && n > 2;
  const line = _smoothPath(open ? ownPts.slice(0, n - 1) : ownPts, padT + ph);
  const area = `${_smoothPath(ownPts, padT + ph)}L${x(n - 1).toFixed(1)},${(padT + ph).toFixed(1)}L${x(0).toFixed(1)},${(padT + ph).toFixed(1)}Z`;
  const cmpPts = cmp.map((v, i) => v == null ? null : [x(i), y(v)]).filter(Boolean);
  const cmpLine = hasCmp && cmpPts.length > 1 ? `<path d="${_smoothPath(cmpPts, padT + ph)}" class="lc-cmp"/>` : "";
  const uid = "lc" + Math.random().toString(36).slice(2, 7);

  el.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" class="lc${intro ? " intro" : ""}" style="--n:${n}" role="img" aria-label="Votes je Abschnitt in dieser Session">
    <defs>
      <linearGradient id="${uid}-s" x1="0" y1="0" x2="1" y2="0">${vizStops()}</linearGradient>
      <linearGradient id="${uid}-a" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${rainbowAt(.5)}" stop-opacity=".32"/><stop offset="1" stop-color="${rainbowAt(.5)}" stop-opacity="0"/></linearGradient>
    </defs>
    ${grid}
    ${own.map((v, i) => {
      const cw = Math.max(3, Math.min(26, (n > 1 ? pw / (n - 1) : pw) * .56)), h = Math.max(0, padT + ph - y(v));
      const xx = Math.min(Math.max(x(i) - cw / 2, padL), W - padR - cw);
      return h > 0 ? `<rect class="lc-col${open && i === n - 1 ? " now" : ""}" style="--i:${i}" x="${xx.toFixed(1)}" y="${(padT + ph - h).toFixed(1)}" width="${cw.toFixed(1)}" height="${h.toFixed(1)}" rx="${Math.min(5, cw / 2).toFixed(1)}"/>` : "";
    }).join("")}
    <rect class="lc-band" y="${padT}" height="${ph}" width="0" x="0"/>
    <path class="lc-area" d="${area}" fill="url(#${uid}-a)"/>
    ${cmpLine}
    ${open ? `<path d="M${ownPts[n - 2][0].toFixed(1)},${ownPts[n - 2][1].toFixed(1)}L${ownPts[n - 1][0].toFixed(1)},${ownPts[n - 1][1].toFixed(1)}" class="lc-tail" stroke="${rainbowAt(1)}"/>` : ""}
    <path d="${line}" class="lc-line" pathLength="1" stroke="url(#${uid}-s)"/>
    ${d.live ? (() => { const lp = ownPts[open ? n - 2 : n - 1], c = rainbowAt(open ? (n - 2) / (n - 1) : 1);
      return `<circle class="hs-halo" cx="${lp[0].toFixed(1)}" cy="${lp[1].toFixed(1)}" r="11" fill="${c}"/>
        <circle class="hs-pt last live" cx="${lp[0].toFixed(1)}" cy="${lp[1].toFixed(1)}" r="6" fill="${c}" style="--c:${c};--u:1"/>`; })() : ""}
    <line class="lc-cursor" y1="${padT}" y2="${padT + ph}" x1="0" x2="0"/>
    <circle class="lc-dot cmp" r="4"/><circle class="lc-dot pt" r="7"/>
    ${xl}
    <rect class="lc-hit" x="${padL}" y="${padT}" width="${pw}" height="${ph + padB}"/>
  </svg>`;
  const svg = el.querySelector("svg"), band = svg.querySelector(".lc-band"), cur = svg.querySelector(".lc-cursor");
  const dot = svg.querySelector(".lc-dot:not(.cmp)"), dotC = svg.querySelector(".lc-dot.cmp");
  const bw = n > 1 ? pw / (n - 1) : pw;
  const hide = () => { svg.classList.remove("hover"); hideTip(); };
  svg.querySelector(".lc-hit").addEventListener("mousemove", (ev) => {
    const r = svg.getBoundingClientRect();
    const i = Math.max(0, Math.min(n - 1, Math.round((ev.clientX - r.left - padL) / (bw || 1))));
    const xi = x(i);
    svg.classList.add("hover");
    band.setAttribute("x", Math.max(padL, xi - bw / 2)); band.setAttribute("width", Math.min(bw, W - padR - Math.max(padL, xi - bw / 2)));
    cur.setAttribute("x1", xi); cur.setAttribute("x2", xi);
    dot.setAttribute("cx", xi); dot.setAttribute("cy", y(own[i]));
    dot.style.fill = rainbowAt(n > 1 ? i / (n - 1) : .5);
    const hc = cmp[i] != null && hasCmp;
    dotC.style.display = hc ? "" : "none";
    if (hc) { dotC.setAttribute("cx", xi); dotC.setAttribute("cy", y(cmp[i])); }
    const span = group * step / 60;
    showTip(ev, `<b>${clock(i)}–${open && i === n - 1 ? "jetzt" : clock(i + 1)}</b><br>${fmt(own[i])} Votes · ${cnt[i]} Einlösung${cnt[i] === 1 ? "" : "en"}`
      + (hc ? `<br><span class="lc-tip-cmp">Ø letzte Sessions: ${fmt(cmp[i])}</span>` : "") + (span !== 5 ? `<br><small>je ${span} Minuten</small>` : ""));
  });
  svg.querySelector(".lc-hit").addEventListener("mouseleave", hide);
}
