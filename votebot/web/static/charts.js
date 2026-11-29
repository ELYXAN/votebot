// Eigenständige Diagramme (SVG/HTML, keine externen Abhängigkeiten).
// Farben: Plätze 1-4 in den Trophäen-Metallen (Platin, Gold, Silber, Bronze),
// alle weiteren in silbrig-weißen Tönen.

function _hx(h) { h = h.replace("#", ""); return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]; }
function _hex(r, g, b) { return "#" + [r, g, b].map(v => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, "0")).join(""); }
function _lerp(a, b, t) { const A = _hx(a), B = _hx(b); return _hex(A[0] + (B[0] - A[0]) * t, A[1] + (B[1] - A[1]) * t, A[2] + (B[2] - A[2]) * t); }

// Clean-Rainbow wie --grad in style.css: Farbe an Stelle u (0…1) des Verlaufs
const RAINBOW = [[0, "#34d6c6"], [0.28, "#4a9eff"], [0.52, "#8b7bff"], [0.76, "#e46fd1"], [1, "#ff9a63"]];
function rainbowAt(u) {
  u = Math.min(1, Math.max(0, u));
  for (let i = 1; i < RAINBOW.length; i++) {
    const [p1, c1] = RAINBOW[i], [p0, c0] = RAINBOW[i - 1];
    if (u <= p1) return _lerp(c0, c1, (u - p0) / (p1 - p0));
  }
  return RAINBOW[RAINBOW.length - 1][1];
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

// --- generischer horizontaler Balken-Chart (Name + Wert oben, Balken darunter) ---
function renderBars(el, items, opts = {}) {
  const count = opts.count || 10;
  const emptyText = opts.empty || "Noch keine Daten.";
  if (!items || !items.length) {
    el.classList.remove("bars");
    el.innerHTML = `<div class="empty">${escC(emptyText)}</div>`;
    return;
  }
  const data = items.slice(0, count);
  const max = Math.max(...data.map(d => d.votes), 1);
  el.classList.add("bars");
  el.innerHTML = "";
  data.forEach((d, i) => {
    const row = document.createElement("div");
    row.className = "hbar-row";
    const pct = Math.max((d.votes / max) * 100, 2);
    const rank = i + 1;
    // Plätze 1-4 in den Trophäen-Metallen, alle weiteren silbrig-weiß (CSS).
    const tier = TROPHIES[i] ? TROPHIES[i].key : "rest";
    row.innerHTML = `
      <span class="hbar-label" title="${escC(d.name)}">${rankMark(rank)}${escC(d.name)}</span>
      <span class="hbar-val">${d.votes}</span>
      <div class="hbar-track"><div class="hbar-fill m-${tier}" style="width:${pct}%"></div></div>`;
    row.addEventListener("mousemove", (ev) => showTip(ev, `<b>#${rank} ${escC(d.name)}</b><br>${d.votes} ${opts.unit || "Votes"}`));
    row.addEventListener("mouseleave", hideTip);
    el.appendChild(row);
  });
}

// Top-Spiele (Gesamt, aus dem Sheet)
function renderTopGames(el, standings) {
  renderBars(el, (standings || []).map(s => ({ name: s.name, votes: s.votes })),
    { count: 10, empty: "Noch keine Votes im Sheet." });
}

// Meistgevotete Spiele dieser Session/Stream (aus bot.stats.votes_by_game)
function renderSessionTop(el, byGame) {
  const items = Object.entries(byGame || {}).map(([name, votes]) => ({ name, votes }))
    .sort((a, b) => b.votes - a.votes);
  renderBars(el, items, { count: 10, empty: "Noch keine Votes in dieser Session." });
}

// Voter dieser Session: wer hat wie oft für welche Spiele gevotet
function renderVoters(el, voters) {
  const rows = Object.entries(voters || {}).map(([user, v]) => ({
    user, count: v.count || 0, weight: v.weight || 0, games: v.games || {},
  })).sort((a, b) => b.weight - a.weight);

  if (!rows.length) {
    el.innerHTML = '<div class="empty">Noch keine Voter in dieser Session.</div>';
    return;
  }

  const body = rows.map((r, i) => {
    const games = Object.entries(r.games).sort((a, b) => b[1] - a[1])
      .map(([g, w]) => `<span class="gchip">${escC(g)} <b>${w}</b></span>`).join(" ");
    return `<tr>
      <td>${rankMark(i + 1)}</td>
      <td class="vuser">${escC(r.user)}</td>
      <td style="text-align:right">${r.count}</td>
      <td style="text-align:right">${r.weight}</td>
      <td class="vgames"><div>${games}</div></td>
    </tr>`;
  }).join("");

  el.innerHTML = `<table>
    <tr><th>#</th><th>User</th><th style="text-align:right">Votes</th><th style="text-align:right">Gewicht</th><th>Spiele</th></tr>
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
  const entries = Object.entries(byReward || {}).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  const total = entries.reduce((s, [, v]) => s + v, 0);
  if (!total) {
    el.classList.remove("donut");
    el.innerHTML = '<div class="empty">Noch keine Votes in dieser Session.</div>';
    return;
  }
  el.classList.add("donut");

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
    return `<div class="li" data-i="${i}">
       <div class="lrow">
         ${TROPHIES[i] ? rankMark(i + 1) : `<span class="sw" style="background:${grad}"></span>`}
         <span class="ln" title="${escC(a.name)}">${escC(a.name)}</span>
         <span class="lv">${a.val}</span>
         <span class="lp">${a.pct}</span>
       </div>
       <div class="lbar"><span style="width:${Math.max(a.frac * 100, 1.5)}%;background:${grad}"></span></div>
     </div>`;
  }).join("");

  el.innerHTML = `
    <div class="donut-wrap">
      <svg viewBox="0 0 ${size} ${size}" role="img" aria-label="Vote-Verteilung nach Belohnung">
        <defs>
          <linearGradient id="dn-num" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0.1" stop-color="#ffffff"/><stop offset="0.55" stop-color="#dfe5ee"/><stop offset="1" stop-color="#97a2b6"/>
          </linearGradient>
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
        <g class="echo" fill="none" stroke-width="2.5" stroke-linecap="round">${arcs.map((a, i) => `<g data-i="${i}">${a.echo}</g>`).join("")}</g>
        <!-- Spur des Rings -->
        <circle cx="${cx}" cy="${cx}" r="${rm}" fill="none" stroke="rgba(0,0,0,0.30)" stroke-width="${ro - ri}"/>
        <g class="segs">${segs}</g>
        <!-- Glanz: oben etwas heller, unten etwas dunkler -->
        <circle cx="${cx}" cy="${cx}" r="${rm}" fill="none" stroke="url(#dn-gloss)" stroke-width="${ro - ri}" pointer-events="none"/>
        <text class="dn-num" x="${cx - NUM_LS / 2}" y="${cx}" text-anchor="middle"
          fill="url(#dn-num)" font-size="${fs}">${total}</text>
        <text class="dn-cap" x="${cx + CAP_LS / 2}" y="${cx}" text-anchor="middle">VOTES</text>
      </svg>
      <div class="legend">${legend}</div>
    </div>`;

  centerDonutText(el.querySelector(".donut-wrap svg"), cx, fs);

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
function renderSessionChart(el, sessions, onPick) {
  const data = (sessions || []).slice(0, 12).reverse();
  if (!data.length) {
    el.innerHTML = '<div class="empty">Noch keine Sessions. Der Verlauf beginnt mit dem ersten Vote.</div>';
    return;
  }
  const W = 640, H = 210, padL = 36, padR = 8, padT = 22, padB = 26;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const maxV = Math.max(...data.map(s => s.points), 1);
  // runde Achsenteilung: 1, 2, 5 × 10^n, drei Linien
  const raw = maxV / 3, mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 5, 10].map(m => m * mag).find(s => s >= raw);
  const top = step * 3;
  const band = plotW / data.length, bw = Math.min(24, band * 0.6), r = Math.min(4, bw / 2);
  const y = (v) => padT + plotH - (v / top) * plotH;
  const fmt = (n) => Number(n).toLocaleString("de-DE");
  const day = (ts) => new Date(ts * 1000).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" });
  const maxIdx = data.reduce((bi, s, i) => s.points > data[bi].points ? i : bi, 0), lastIdx = data.length - 1;

  let grid = "";
  for (let k = 0; k <= 3; k++) {
    const v = step * k, yy = y(v).toFixed(1);
    grid += `<line x1="${padL}" x2="${W - padR}" y1="${yy}" y2="${yy}" class="hc-grid${k ? "" : " base"}"/>
      <text x="${padL - 6}" y="${yy}" class="hc-tick" text-anchor="end" dominant-baseline="central">${fmt(v)}</text>`;
  }
  let cols = "";
  data.forEach((s, i) => {
    const cx = padL + band * i + band / 2, x = cx - bw / 2, yTop = y(s.points), h = padT + plotH - yTop;
    const hl = i === lastIdx;
    // Säule: oben gerundet, unten gerade
    const d = h <= r ? `M${x} ${padT + plotH}h${bw}v${-h}h${-bw}Z`
      : `M${x} ${padT + plotH}V${yTop + r}Q${x} ${yTop} ${x + r} ${yTop}H${x + bw - r}Q${x + bw} ${yTop} ${x + bw} ${yTop + r}V${padT + plotH}Z`;
    const label = (i === maxIdx || hl) ? `<text x="${cx}" y="${yTop - 6}" class="hc-val" text-anchor="middle">${fmt(s.points)}</text>` : "";
    cols += `<g class="hc-col${hl ? " hl" : ""}" data-i="${i}">
      <rect x="${cx - band / 2}" y="${padT}" width="${band}" height="${plotH + padB}" class="hc-hit"/>
      <path d="${d}" fill="url(#${hl ? "hc-plat" : "hc-silver"})"/>${label}
      <text x="${cx}" y="${H - 8}" class="hc-x" text-anchor="middle">${day(s.started_at)}</text></g>`;
  });
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="hc" role="img" aria-label="Votes je Session">
    <defs>
      <linearGradient id="hc-silver" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#8d97a8"/><stop offset=".45" stop-color="#eef1f5"/><stop offset="1" stop-color="#a9b3c2"/></linearGradient>
      <linearGradient id="hc-plat" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#7fa3cf"/><stop offset=".45" stop-color="#eef6ff"/><stop offset="1" stop-color="#93b6dc"/></linearGradient>
    </defs>${grid}${cols}</svg>`;
  el.querySelectorAll(".hc-col").forEach(g => {
    const s = data[Number(g.dataset.i)];
    g.addEventListener("mousemove", (ev) => showTip(ev,
      `<b>${escC(day(s.started_at))}${s.live ? " · läuft" : ""}</b><br>${fmt(s.points)} Votes · ${s.votes} Einlösungen · ${s.voters} Voter`
      + (s.top_game ? `<br>Top: ${escC(s.top_game)}` : "")));
    g.addEventListener("mouseleave", hideTip);
    if (onPick) g.addEventListener("click", () => onPick(s.id));
  });
}
