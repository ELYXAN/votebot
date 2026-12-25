// Gemeinsame Helfer für Wizard & Dashboard.

// Gerät im lokalen Netzwerk (iPad, Handy)? Dann fehlen Dinge, die nur am PC gehen (.pc-only),
// und OBS-Adressen zeigen trotzdem auf den PC selbst.
const TALLY_REMOTE = !["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
const TALLY_LOCAL = TALLY_REMOTE ? "http://localhost:17563" : location.origin;
document.documentElement.classList.toggle("is-remote", TALLY_REMOTE);
// Ohne HTTPS gibt es navigator.clipboard nur auf localhost: Ersatz über ein Textfeld
if (!navigator.clipboard) {
  Object.defineProperty(navigator, "clipboard", { value: { writeText: async (text) => {
    const t = document.createElement("textarea");
    t.value = text;
    t.style.cssText = "position:fixed;opacity:0";
    document.body.appendChild(t);
    t.select();
    const ok = document.execCommand("copy");
    t.remove();
    if (!ok) throw new Error("Kopieren nicht möglich");
  } } });
}

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = {};
  try { data = await res.json(); } catch (e) {}
  if (!res.ok) {
    if (res.status === 401 && data.pair) location.reload();   // Gerät wurde entfernt: Kopplungsseite
    throw new Error(data.error || data.detail || `HTTP ${res.status}`);
  }
  return data;
}

function getState() { return api("/api/state"); }

function $(id) { return document.getElementById(id); }

function showMsg(id, text, kind = "info") {
  const el = $(id);
  if (!el) return;
  // Nur die Art tauschen, weitere Klassen (z. B. panel-msg für den Abstand im Kasten) behalten
  el.classList.remove("ok", "err", "info");
  el.classList.add("msg", kind);
  el.textContent = text;
}

function copyText(id) {
  const el = $(id);
  const text = el.textContent || el.value;
  navigator.clipboard.writeText(text).then(() => {
    const old = el.dataset.old;
    if (!old) el.dataset.old = "1";
  }).catch(() => {});
}

// --- Belohnungen: Anzeige je Typ (Dashboard und Einrichtung) ---
const REWARD_KIND_LABEL = { vote: "vote", random: "random", advent: "advent", ai: "ai", trophy_hour: "trophy hour",
                            suggest_short: "vorschlag kurz", suggest_long: "vorschlag" };
function rewardTag(r) {
  return `<span class="tag ${r.kind === "vote" ? "" : esc(r.kind)}">${esc(REWARD_KIND_LABEL[r.kind] || r.kind)}</span>`;
}
// Wie oft eine Belohnung pro Stream eingelöst werden kann (Twitch-Einstellung):
// {stream: n, user: n}, 0 = unbegrenzt. Ältere Einträge haben feste Stufen als Text.
const LEGACY_LIMITS = { none: { stream: 0, user: 0 }, stream: { stream: 1, user: 0 }, user_stream: { stream: 0, user: 1 } };
function normLimit(l) {
  if (!l) return { stream: 0, user: 0 };
  if (typeof l === "string") return { ...(LEGACY_LIMITS[l] || LEGACY_LIMITS.none) };
  return { stream: Number(l.stream) || 0, user: Number(l.user) || 0 };
}
function limitText(l, short = false) {
  const { stream: st, user: us } = normLimit(l);
  if (short) {
    if (st && us) return `${st}× / Stream, ${us}× / Zuschauer`;
    if (st) return `${st}× / Stream`;
    if (us) return `${us}× / Zuschauer`;
    return "unbegrenzt";
  }
  if (st && us) return `höchstens ${st}× pro Stream, je Zuschauer ${us}×`;
  if (st) return `höchstens ${st}× pro Stream (insgesamt)`;
  if (us) return `${us}× pro Zuschauer und Stream`;
  return "beliebig oft";
}
// Zwei Zahlenfelder für die Grenze; leer = unbegrenzt. ``id``: Präfix der Feld-IDs.
function limitInputs(id, l = null, { disabled = false, labels = true } = {}) {
  const v = normLimit(l);
  const field = (key, label, title) => `<input type="number" id="${id}-${key}" data-limit min="0" max="100000" step="1"
      value="${v[key] || ""}" placeholder="∞" title="${title}" aria-label="${label}"${disabled ? " disabled" : ""}>`;
  const st = field("stream", "Pro Stream insgesamt", "Wie oft pro Stream insgesamt einlösbar (leer = unbegrenzt)");
  const us = field("user", "Pro Zuschauer und Stream", "Wie oft jeder Zuschauer pro Stream einlösen kann (leer = unbegrenzt)");
  if (!labels) return [st, us];
  return `<div><label class="first" for="${id}-stream">Pro Stream insgesamt</label>${st}</div>
    <div><label class="first" for="${id}-user">Pro Zuschauer und Stream</label>${us}</div>`;
}
// 0 heißt unbegrenzt: Feld leeren, damit „∞“ erscheint (auch nach „−“ bei 1).
document.addEventListener("input", (ev) => {
  const el = ev.target;
  if (el.matches && el.matches("input[data-limit]") && el.value !== "" && Number(el.value) <= 0) el.value = "";
}, true);
function readLimit(id) {
  const get = (key) => {
    const el = document.getElementById(`${id}-${key}`);
    const n = el && el.value.trim() !== "" ? Math.floor(Number(el.value)) : 0;
    return Number.isFinite(n) && n > 0 ? n : 0;
  };
  return { stream: get("stream"), user: get("user") };
}
function setLimit(id, l) {
  const v = normLimit(l);
  for (const key of ["stream", "user"]) {
    const el = document.getElementById(`${id}-${key}`);
    if (el) { el.value = v[key] || ""; el.dispatchEvent(new Event("change")); }
  }
}
function rewardDesc(r) {
  if (r.kind === "random") return "Zufällige Punkte";
  if (r.kind === "advent") return "Weihnachtsvote, zählt an den Adventssonntagen";
  if (r.kind === "ai") return "AI-Antwort";
  if (r.kind === "trophy_hour") return "Bucht eine Trophy-Hour-Folge";
  if (r.kind === "suggest_short") return "Spielvorschlag (kurzes Spiel), wird von dir geprüft";
  if (r.kind === "suggest_long") return "Spielvorschlag (längeres Spiel), wird von dir geprüft";
  return "Gewicht: " + (r.weight || 1);
}

// Beschreibung der Belohnung auf Twitch (Zuschauer sehen sie beim Einlösen).
// Ohne Zahlen, weil der Bereich jederzeit in den Einstellungen änderbar ist.
const SUGGEST_REWARD_PROMPT = {
  suggest_short: "Welches kurze Spiel (bis ca. 15 Stunden) soll in die Platin Playlist? Der Streamer prüft deinen Vorschlag, bei Ablehnung gibt es die Punkte zurück.",
  suggest_long: "Welches Spiel soll in die Platin Playlist? Der Streamer prüft deinen Vorschlag, bei Ablehnung gibt es die Punkte zurück.",
};
const TROPHY_REWARD_PROMPT = "Gib deine PSN-ID ein. Du kommst in die Warteschlange für die Trophy Hour.";
const RANDOM_REWARD_PROMPT = "Spielname eingeben. Dein Vote zählt eine zufällige Anzahl Punkte!";
const ADVENT_REWARD_PROMPT = "Spielname eingeben. Am Adventssonntag zählt dein Vote mehrfach!";

// --- Eigene Belohnung anlegen: ein Formular für Einrichtung, Votes-Tab und Einstellungen ---
const REWARD_KIND_OPTIONS = [
  ["vote", "Vote (zählt ins Sheet)"],
  ["random", "Random Vote (zufällige Punkte)"],
  ["advent", "Weihnachtsvote (zählt an den Adventssonntagen)"],
  ["ai", "AI-Chat"],
  ["trophy_hour", "Trophy Hour (Folge buchen, Eingabe: PSN-ID)"],
  ["suggest_short", "Vorschlag Platin Playlist (kurzes Spiel)"],
  ["suggest_long", "Vorschlag Platin Playlist (längeres Spiel)"],
];
const REWARD_KIND_HINT = {
  random: "Bei jeder Einlösung wird neu gewürfelt, der Chat zeigt die gewürfelten Punkte an. Den Bereich legst du unter <b>Einstellungen → Allgemein → Random Vote</b> fest.",
  advent: "Zählt nur an den vier Adventssonntagen, von Advent zu Advent mehr Votes. Punkte und Automatik stellst du unter <b>Votes → Weihnachten</b> ein. Mit Automatik legt Tally die Belohnung ausgeblendet an und zeigt sie erst am Adventssonntag.",
  ai: "Zuschauer stellen beim Einlösen eine Frage, der AI-Bot antwortet im Chat. Braucht einen OpenAI-Key (Einstellungen → AI-Chat).",
  trophy_hour: "Zuschauer geben beim Einlösen ihre PSN-ID ein. Tally trägt die Buchung in das Blatt „Trophy Hour Liste“ ein und nennt im Chat den Platz in der Warteschlange.",
  suggest_short: "Zuschauer geben einen Spielnamen ein. Der Vorschlag landet unter <b>Spiele → Vorschläge</b>: <b>Aufnehmen</b> trägt das Spiel mit 0 Votes ein, <b>Ablehnen</b> erstattet die Kanalpunkte.",
  suggest_long: "Zuschauer geben einen Spielnamen ein. Der Vorschlag landet unter <b>Spiele → Vorschläge</b>: <b>Aufnehmen</b> trägt das Spiel mit 0 Votes ein, <b>Ablehnen</b> erstattet die Kanalpunkte.",
};
const REWARD_KIND_TITLE = { random: "Random Vote", advent: "Weihnachtsvote", ai: "AI Chat", trophy_hour: "Trophy Hour buchen",
                            suggest_short: "Vorschlag Platin Playlist (kurz)", suggest_long: "Vorschlag Platin Playlist" };

// Baut das Formular in das Element ``hostId``. ``onCreated(entry)`` läuft nach dem Anlegen.
function mountRewardForm(hostId, onCreated) {
  const host = document.getElementById(hostId);
  if (!host) return;
  const p = hostId;
  host.innerHTML = `<div class="form-grid rf-grid">
      <div><label class="first" for="${p}-kind">Typ</label>
        <select id="${p}-kind">${REWARD_KIND_OPTIONS.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select></div>
      <div><label class="first" for="${p}-title">Name auf Twitch</label><input type="text" id="${p}-title" maxlength="45" placeholder="z. B. Mega Vote"></div>
      <div><label class="first" for="${p}-cost">Kosten (Kanalpunkte)</label><input type="number" id="${p}-cost" value="500" min="1" step="50"></div>
      <div id="${p}-weight-wrap"><label class="first" for="${p}-weight">Gewicht (zählt als … Votes)</label><input type="number" id="${p}-weight" value="5" min="1"></div>
      ${limitInputs(`${p}-limit`)}
      <p class="pane-desc span-2 rf-limit-hint">Wie oft die Belohnung pro Stream eingelöst werden kann. Leer lassen = unbegrenzt. Twitch setzt die Grenze durch; ändern kannst du sie später jederzeit bei der verknüpften Belohnung.</p>
      <p class="pane-desc span-2 hidden" id="${p}-hint"></p>
      <div class="form-actions span-2"><button type="button" id="${p}-btn">Auf Twitch anlegen</button></div>
    </div>
    <div class="msg" id="${p}-msg"></div>`;
  const $f = (k) => document.getElementById(`${p}-${k}`);
  const onKind = () => {
    const kind = $f("kind").value;
    $f("weight-wrap").classList.toggle("hidden", kind !== "vote");
    $f("hint").innerHTML = REWARD_KIND_HINT[kind] || "";
    $f("hint").classList.toggle("hidden", !REWARD_KIND_HINT[kind]);
    // Passenden Namen vorschlagen, solange keiner eingetragen ist.
    const t = $f("title");
    if (!t.value.trim() || Object.values(REWARD_KIND_TITLE).includes(t.value.trim())) t.value = REWARD_KIND_TITLE[kind] || "";
    // Weihnachtsvote: standardmäßig einmal pro Zuschauer und Stream
    if (kind === "advent" && !readLimit(`${p}-limit`).user) setLimit(`${p}-limit`, { stream: readLimit(`${p}-limit`).stream, user: 1 });
  };
  $f("kind").addEventListener("change", onKind);
  $f("btn").addEventListener("click", async () => {
    const kind = $f("kind").value;
    const body = { title: $f("title").value.trim(), kind, cost: Number($f("cost").value) || 500, limit: readLimit(`${p}-limit`) };
    if (kind === "vote") body.weight = Number($f("weight").value) || 1;
    if (kind === "random") body.prompt = RANDOM_REWARD_PROMPT;
    if (kind === "advent") body.prompt = ADVENT_REWARD_PROMPT;
    if (kind === "trophy_hour") body.prompt = TROPHY_REWARD_PROMPT;
    if (SUGGEST_REWARD_PROMPT[kind]) body.prompt = SUGGEST_REWARD_PROMPT[kind];
    if (!body.title) return showMsg(`${p}-msg`, "Name fehlt.", "err");
    $f("btn").disabled = true;
    try {
      const r = await api("/api/rewards/create", "POST", body);
      showMsg(`${p}-msg`, `Belohnung „${body.title}“ auf Twitch angelegt und mit Tally verknüpft.`, "ok");
      $f("title").value = "";
      onKind();
      if (onCreated) onCreated(r.reward);
    } catch (e) { showMsg(`${p}-msg`, e.message, "err"); }
    $f("btn").disabled = false;
  });
  onKind();
}

// Hinweis auf Belohnungen, die nicht mit Tally angelegt wurden (von Hand oder mit
// einer anderen App). Twitch lässt nur die anlegende App Einlösungen abhaken oder
// erstatten, Tally kann sie deshalb nicht nutzen. Gibt die Liste zurück.
async function renderForeignRewards(hostId) {
  const host = document.getElementById(hostId);
  if (!host) return [];
  let d;
  try { d = await api("/api/rewards/foreign"); } catch (e) { host.innerHTML = ""; return []; }
  const list = d.rewards || [];
  if (!list.length) { host.innerHTML = ""; return []; }
  const url = d.login ? `https://dashboard.twitch.tv/u/${encodeURIComponent(d.login)}/viewer-rewards/channel-points/rewards` : "https://dashboard.twitch.tv/";
  host.innerHTML = `<div class="foreign-box">
      <div class="fb-head"><b>${list.length === 1 ? "1 Belohnung" : `${list.length} Belohnungen`} auf deinem Kanal stammen nicht von Tally</b>
        <a class="pill" href="${url}" target="_blank" rel="noopener">Auf Twitch öffnen →</a></div>
      <p>Sie wurden von Hand oder mit einer anderen Anwendung angelegt. Für normale Kanal-Belohnungen (z. B. „Hydrate“) ist das egal, sie funktionieren wie bisher. <b>Soll eine davon für Tally zählen</b>, lege sie hier neu mit Tally an: Twitch erlaubt nur der Anwendung, die eine Belohnung angelegt hat, Einlösungen zu bestätigen oder Punkte zu erstatten. Hat die alte denselben Namen, benenne sie auf Twitch vorher um oder lösche sie.</p>
      <div class="fb-list">${list.map(r => `<span class="fb-item${r.enabled ? "" : " off"}">${esc(r.title)}<small>${Number(r.cost || 0).toLocaleString("de-DE")} Punkte${r.enabled ? "" : " · pausiert"}</small></span>`).join("")}</div>
    </div>`;
  return list;
}

function esc(s) {
  return (s == null ? "" : String(s)).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

// --- Zahlenfelder mit eigenen Minus-/Plus-Knöpfen ---
// Ersetzt die winzigen Browser-Pfeile: jedes <input type="number"> bekommt
// links ein Minus und rechts ein Plus. min, max und step des Feldes gelten
// weiter; Gedrückthalten zählt fortlaufend. Später eingefügte Felder (z. B. im
// Einrichtungs-Assistenten) werden automatisch erfasst.
const STEP_ICONS = {
  "-1": '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8h9"/></svg>',
  "1": '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8h9M8 3.5v9"/></svg>',
};

function makeStepper(input) {
  if (input.dataset.stepper) return;
  input.dataset.stepper = "1";
  const wrap = document.createElement("div");
  wrap.className = "stepper";
  if (input.title) wrap.title = input.title;
  if (input.style.width) { wrap.style.width = input.style.width; input.style.width = ""; }
  input.parentNode.insertBefore(wrap, input);

  const num = (attr) => (input[attr] === "" ? null : Number(input[attr]));
  const btns = {};
  const sync = () => {
    const v = input.value === "" ? null : Number(input.value), min = num("min"), max = num("max");
    wrap.classList.toggle("disabled", input.disabled);
    btns[-1].disabled = input.disabled || (v !== null && min !== null && v <= min);
    btns[1].disabled = input.disabled || (v !== null && max !== null && v >= max);
  };
  const step = (dir) => {
    if (btns[dir].disabled) return;
    try { dir > 0 ? input.stepUp() : input.stepDown(); } catch (e) { return; }
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    sync();
  };

  for (const dir of [-1, 1]) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "step";
    b.tabIndex = -1;  // Tastatur: Pfeiltasten im Feld selbst
    b.setAttribute("aria-label", dir > 0 ? "Erhöhen" : "Verringern");
    b.innerHTML = STEP_ICONS[dir];
    let wait = null, repeat = null;
    const stop = () => { clearTimeout(wait); clearInterval(repeat); wait = repeat = null; };
    b.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0) return;
      ev.preventDefault();  // Fokus bleibt, wo er ist
      stop();
      step(dir);
      wait = setTimeout(() => { repeat = setInterval(() => step(dir), 70); }, 380);
    });
    for (const type of ["pointerup", "pointerleave", "pointercancel"]) b.addEventListener(type, stop);
    btns[dir] = b;
  }
  wrap.append(btns[-1], input, btns[1]);
  input.addEventListener("input", sync);
  input.addEventListener("change", sync);
  wrap.addEventListener("pointerenter", sync);  // Wert kann per Skript geändert worden sein
  sync();
}

// --- Auswahlfelder im eigenen Design ---
// Ersetzt die Browser-Darstellung von <select>: ein Knopf im Stil der
// Eingabefelder und eine eigene Liste darunter. Das echte <select> bleibt
// unsichtbar im Dokument und behält Wert und change-Ereignis, sodass der
// übrige Code nichts davon merkt. Tastatur: Pfeile, Enter/Leertaste, Escape.
const DD_CHEVRON = '<svg class="dd-chev" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 6.5l4 4 4-4"/></svg>';
const DD_CHECK = '<svg class="dd-check" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7"/></svg>';
let _ddSeq = 0;

// Auswahlfeld im eigenen Design. Die Liste wird beim Öffnen direkt an <body>
// gehängt und fest am Bildschirm positioniert (unter dem Knopf, bei zu wenig
// Platz darüber). So wird sie weder von Widgets mit eigenem Scrollbereich
// abgeschnitten noch von deren Hover-Animation verschoben. Ab
// DD_SEARCH_MIN Einträgen gibt es oben ein Suchfeld.
const DD_SEARCH_MIN = 9;
const DD_MAX_HEIGHT = 340;

function makeDropdown(select) {
  if (select.dataset.dropdown || select.multiple) return;
  select.dataset.dropdown = "1";
  const uid = "dd" + (++_ddSeq);
  const wrap = document.createElement("div");
  wrap.className = "dd";
  select.parentNode.insertBefore(wrap, select);
  select.classList.add("dd-native");
  select.tabIndex = -1;
  select.setAttribute("aria-hidden", "true");

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "dd-btn";
  btn.setAttribute("aria-haspopup", "listbox");
  btn.setAttribute("aria-expanded", "false");
  btn.innerHTML = `<span class="dd-val"></span>${DD_CHEVRON}`;
  wrap.append(select, btn);

  const list = document.createElement("div");
  list.className = "dd-list";
  list.id = uid + "-list";
  btn.setAttribute("aria-controls", list.id);
  const search = document.createElement("input");
  search.type = "text";
  search.className = "dd-search";
  search.placeholder = "Suchen …";
  search.setAttribute("aria-label", "Einträge filtern");
  search.autocomplete = "off";
  const box = document.createElement("div");
  box.className = "dd-opts";
  box.setAttribute("role", "listbox");
  const searchBox = makeClearable(search);
  list.append(searchBox, box);

  let active = -1;      // markierter Eintrag (Index im <select>)
  let visible = [];     // Indizes der aktuell sichtbaren Einträge
  const isOpen = () => wrap.classList.contains("open");
  const norm = (t) => String(t).toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, " ").trim();

  const setActive = (i, scroll = true) => {
    active = i;
    box.querySelectorAll(".dd-opt").forEach(o => o.classList.toggle("active", Number(o.dataset.i) === i));
    const el = box.querySelector(`.dd-opt[data-i="${i}"]`);
    if (el) {
      btn.setAttribute("aria-activedescendant", el.id);
      if (scroll) el.scrollIntoView({ block: "nearest" });
    } else btn.removeAttribute("aria-activedescendant");
  };

  const syncButton = () => {
    const cur = select.selectedIndex;
    btn.querySelector(".dd-val").textContent = cur >= 0 ? select.options[cur].textContent : "";
    btn.disabled = select.disabled;
  };

  // Liste aufbauen; Gruppen (<optgroup>) erscheinen als Zwischenüberschrift.
  const renderList = () => {
    const q = norm(search.value), cur = select.selectedIndex;
    let html = "", lastGroup = null;
    visible = [];
    [...select.options].forEach((o, i) => {
      if (q && !norm(o.textContent).includes(q)) return;
      const group = o.parentElement.tagName === "OPTGROUP" ? o.parentElement.label : null;
      if (group && group !== lastGroup) html += `<div class="dd-group">${esc(group)}</div>`;
      lastGroup = group;
      visible.push(i);
      html += `<div class="dd-opt${i === cur ? " selected" : ""}${o.disabled ? " disabled" : ""}" id="${uid}-o${i}"
        role="option" data-i="${i}" aria-selected="${i === cur}"><span>${esc(o.textContent)}</span>${DD_CHECK}</div>`;
    });
    box.innerHTML = html || '<div class="dd-none">Kein Treffer</div>';
  };

  // Fest am Bildschirm ausrichten: unter dem Knopf, sonst darüber.
  const place = () => {
    if (!wrap.isConnected) { close(); return; }
    const r = btn.getBoundingClientRect();
    if (r.bottom < 0 || r.top > innerHeight) { close(); return; }
    const gap = 6, margin = 10;
    const below = innerHeight - r.bottom - gap - margin, above = r.top - gap - margin;
    list.style.maxHeight = "";
    const natural = Math.min(list.scrollHeight, DD_MAX_HEIGHT);
    const up = below < Math.min(natural, 220) && above > below;
    const room = Math.max(120, Math.min(DD_MAX_HEIGHT, up ? above : below));
    list.style.maxHeight = room + "px";
    const width = Math.max(r.width, 240);
    list.style.width = width + "px";
    list.style.left = Math.min(Math.max(margin, r.left), innerWidth - width - margin) + "px";
    list.style.top = up ? "" : (r.bottom + gap) + "px";
    list.style.bottom = up ? (innerHeight - r.top + gap) + "px" : "";
    list.classList.toggle("up", up);
  };

  const open = () => {
    if (select.disabled || isOpen()) return;
    search.value = "";
    const withSearch = select.options.length >= DD_SEARCH_MIN;
    searchBox.classList.toggle("hidden", !withSearch);
    renderList();
    document.body.appendChild(list);
    wrap.classList.add("open");
    btn.setAttribute("aria-expanded", "true");
    place();
    requestAnimationFrame(() => list.classList.add("show"));
    setActive(select.selectedIndex);
    if (withSearch) search.focus({ preventScroll: true });
    addEventListener("resize", place);
    addEventListener("scroll", place, true);
  };
  function close() {
    if (!isOpen()) return;
    wrap.classList.remove("open");
    list.classList.remove("show");
    list.remove();
    btn.setAttribute("aria-expanded", "false");
    removeEventListener("resize", place);
    removeEventListener("scroll", place, true);
    active = -1;
  }
  const choose = (i) => {
    const o = select.options[i];
    if (!o || o.disabled) return;
    const changed = select.selectedIndex !== i;
    select.selectedIndex = i;
    close();
    syncButton();
    btn.focus();
    if (changed) {
      select.dispatchEvent(new Event("input", { bubbles: true }));
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
  };
  const move = (dir) => {
    const opts = visible.filter(i => !select.options[i].disabled);
    if (!opts.length) return;
    const pos = opts.indexOf(active);
    setActive(opts[pos < 0 ? (dir > 0 ? 0 : opts.length - 1) : (pos + dir + opts.length) % opts.length]);
  };
  const keys = (ev) => {
    const k = ev.key;
    if (k === "ArrowDown") { ev.preventDefault(); move(1); }
    else if (k === "ArrowUp") { ev.preventDefault(); move(-1); }
    else if (k === "Enter") { ev.preventDefault(); choose(active); }
    else if (k === "Escape") { ev.preventDefault(); close(); btn.focus(); }
    else if (k === "Tab") close();
  };

  btn.addEventListener("click", () => (isOpen() ? close() : open()));
  btn.addEventListener("keydown", (ev) => {
    if (!isOpen()) {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") { ev.preventDefault(); open(); }
      return;  // Enter/Leertaste öffnen über das normale click-Ereignis
    }
    if (ev.key === " ") { ev.preventDefault(); choose(active); return; }
    keys(ev);
  });
  search.addEventListener("keydown", keys);
  search.addEventListener("input", () => {
    renderList();
    const first = visible.find(i => !select.options[i].disabled);
    setActive(first ?? -1);
    place();
  });
  box.addEventListener("pointermove", (ev) => {
    const o = ev.target.closest(".dd-opt");
    if (o && Number(o.dataset.i) !== active) setActive(Number(o.dataset.i), false);
  });
  box.addEventListener("click", (ev) => {
    const o = ev.target.closest(".dd-opt");
    if (o) choose(Number(o.dataset.i));
  });
  document.addEventListener("pointerdown", (ev) => {
    if (isOpen() && !wrap.contains(ev.target) && !list.contains(ev.target)) close();
  });
  select.addEventListener("change", syncButton);  // z. B. wenn ein Skript change auslöst
  syncButton();
}

// Suchfelder: Sobald etwas drinsteht, erscheint rechts ein „x“ zum Leeren. Sichtbar ist es
// allein über CSS (:placeholder-shown), also auch richtig, wenn ein Skript den Wert setzt.
function makeClearable(input) {
  if (input.closest(".search-box")) return;
  const wrap = document.createElement("span");
  wrap.className = "search-box";
  if (input.parentNode) input.parentNode.insertBefore(wrap, input);
  if (!input.placeholder) input.placeholder = " ";
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "search-x";
  btn.title = "Eingabe löschen";
  btn.setAttribute("aria-label", "Eingabe löschen");
  btn.innerHTML = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
  btn.addEventListener("click", () => {
    input.value = "";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus({ preventScroll: true });
  });
  wrap.append(input, btn);
  return wrap;
}

function enhanceControls(root) {
  if (root.matches && root.matches('input[type="search"]')) makeClearable(root);
  if (root.matches && root.matches('input[type="number"]')) makeStepper(root);
  if (root.matches && root.matches("select")) makeDropdown(root);
  if (root.querySelectorAll) {
    root.querySelectorAll('input[type="number"]').forEach(makeStepper);
    root.querySelectorAll("select").forEach(makeDropdown);
    root.querySelectorAll('input[type="search"]').forEach(makeClearable);
  }
}

enhanceControls(document);
new MutationObserver((muts) => {
  for (const m of muts) m.addedNodes.forEach((n) => { if (n.nodeType === 1) enhanceControls(n); });
}).observe(document.documentElement, { childList: true, subtree: true });

// --- Eigene Dialoge statt der Browser-Boxen confirm()/alert() ---
// askConfirm(...) liefert ein Promise<boolean>, showAlert(...) ein Promise, das
// beim Schließen erfüllt wird. Text wird nie als HTML eingefügt; Absätze per "\n\n".
let _dlg = null;
function _dialog() {
  if (_dlg) return _dlg;
  _dlg = document.createElement("dialog");
  _dlg.className = "app-dialog";
  _dlg.innerHTML = `<form method="dialog">
      <h3 class="dlg-title"></h3>
      <div class="dlg-text"></div>
      <div class="dlg-actions">
        <button type="submit" value="cancel" class="ghost dlg-cancel"></button>
        <button type="submit" value="ok" class="dlg-ok"></button>
      </div>
    </form>`;
  // Klick auf den abgedunkelten Hintergrund = Abbrechen
  _dlg.addEventListener("click", (ev) => { if (ev.target === _dlg) _dlg.close("cancel"); });
  document.body.appendChild(_dlg);
  return _dlg;
}

function askConfirm({ title = "Bist du sicher?", text = "", ok = "OK", cancel = "Abbrechen", danger = false, alertOnly = false } = {}) {
  const dlg = _dialog();
  if (dlg.open) dlg.close("cancel");
  dlg.querySelector(".dlg-title").textContent = title;
  const body = dlg.querySelector(".dlg-text");
  body.innerHTML = "";
  String(text || "").split(/\n\s*\n/).filter(p => p.trim()).forEach(p => {
    const el = document.createElement("p");
    el.textContent = p.trim();
    body.appendChild(el);
  });
  const okBtn = dlg.querySelector(".dlg-ok"), cancelBtn = dlg.querySelector(".dlg-cancel");
  okBtn.textContent = ok;
  okBtn.classList.toggle("danger", danger);
  cancelBtn.textContent = cancel;
  cancelBtn.classList.toggle("hidden", alertOnly);
  dlg.returnValue = "cancel";
  return new Promise((resolve) => {
    dlg.addEventListener("close", () => resolve(dlg.returnValue === "ok"), { once: true });
    dlg.showModal();
    // Bei riskanten Aktionen liegt der Fokus auf „Abbrechen“ (Enter löst nichts aus).
    (danger && !alertOnly ? cancelBtn : okBtn).focus();
  });
}

// Kurze Rückmeldung unten rechts (z. B. „Gespeichert“), verschwindet von selbst.
let _toastTimer = null;
function toast(text, kind = "ok") {
  const el = $("toast");
  if (!el) return;
  el.textContent = text;
  el.className = `toast show ${kind}`;
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.remove("show"), kind === "err" ? 5000 : 2200);
}

function showAlert(text, title = "Das hat nicht geklappt") {
  return askConfirm({ title, text, ok: "OK", alertOnly: true });
}

// Tally startet neu (z. B. nach einer Wiederherstellung): Überblendung zeigen,
// warten, bis der Server weg und wieder da ist, dann die Seite neu laden.
function tallyRestartWait(title, text, target = location.pathname) {
  let el = document.getElementById("restart-overlay");
  if (!el) {
    el = document.createElement("div");
    el.id = "restart-overlay";
    el.className = "update-overlay";
    el.setAttribute("role", "status");
    el.innerHTML = '<div class="uo-card"><img src="/static/favicon.svg" alt="" width="64" height="64"><h3></h3><p></p><div class="uo-bar"><span></span></div></div>';
    document.body.appendChild(el);
  }
  el.querySelector("h3").textContent = title;
  el.querySelector("p").textContent = text;
  let wentDown = false;
  const started = Date.now();
  const tick = async () => {
    try {
      const r = await fetch("/api/state", { cache: "no-store" });
      if (r.ok && (wentDown || Date.now() - started > 20000)) { location.href = target; return; }
    } catch (e) { wentDown = true; }
    if (Date.now() - started > 120000) {
      el.querySelector("p").textContent = "Tally meldet sich nicht zurück. Bitte Tally von Hand starten und die Seite neu laden.";
      el.querySelector(".uo-bar").classList.add("hidden");
      return;
    }
    setTimeout(tick, 1000);
  };
  setTimeout(tick, 1500);
}

// --- Seitenleiste (Dashboard und Einrichtung teilen sie) ---
// Alle Links zeigen auf "/#bereich": Auf dem Dashboard wechselt das nur den
// Tab, von der Einrichtung aus öffnet es das Dashboard im richtigen Bereich.
const SIDENAV_HTML = `
      <a href="/#dashboard" data-view="dashboard" title="Dashboard"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="7.5" height="9" rx="2"/><rect x="13.5" y="3" width="7.5" height="5.5" rx="2"/><rect x="13.5" y="11.5" width="7.5" height="9.5" rx="2"/><rect x="3" y="15" width="7.5" height="6" rx="2"/></svg><span>Dashboard</span></a>
      <a href="/#votes" data-view="votes" title="Votes"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 12.5l4.5 4.5L20 6.5"/><path d="M4 20h16"/></svg><span>Votes</span><b class="nav-badge hidden" id="nav-votes" title="Offene Events und nicht erkannte Eingaben"></b></a>
      <a href="/#games" data-view="games" title="Spiele"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M7 8h10a4 4 0 0 1 4 4v1.5a3.5 3.5 0 0 1-6.3 2.1L14 14.5h-4l-.7 1.1A3.5 3.5 0 0 1 3 13.5V12a4 4 0 0 1 4-4z"/><path d="M8 10.5v3M6.5 12h3"/><circle cx="16" cy="11.2" r=".6"/><circle cx="17.6" cy="12.8" r=".6"/></svg><span>Spiele</span><b class="nav-badge hidden" id="nav-games" title="Offene Spielvorschläge"></b></a>
      <a href="/#gamelist" data-view="gamelist" title="Vote-Liste (Beta)"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6h11M9 12h11M9 18h11"/><path d="M4 5.5h1.5v2M4 11.5h1.8L4 13.5h2M4 17h1.8v2H4"/></svg><span>Vote-Liste</span><b class="nav-beta">Beta</b></a>
      <a href="/#trophy" data-view="trophy" title="Trophy Hour"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7"/></svg><span>Trophy Hour</span><b class="nav-badge hidden" id="nav-trophy" title="Buchungen in der Warteschlange"></b></a>
      <a href="/#tracker" data-view="tracker" title="Trophy-Tracker"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M7.5 4h9v4.5a4.5 4.5 0 0 1-9 0z"/><path d="M7.5 6H5a3 3 0 0 0 3 4.2M16.5 6H19a3 3 0 0 1-3 4.2M12 13v3.5M8.5 20.5h7M9.5 16.5h5v4h-5z"/></svg><span>Trophy-Tracker</span><b class="nav-badge dot hidden" id="nav-tracker" title="Tracking läuft"></b></a>
      <a href="/#trophylist" data-view="trophylist" title="Trophäenliste"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M3.5 6.5l1.6 1.6 2.9-3"/><path d="M3.5 12.5l1.6 1.6 2.9-3"/><circle cx="5.7" cy="18.6" r="1.8"/><path d="M11 6.6h9.5M11 12.6h9.5M11 18.6h6"/></svg><span>Trophäenliste</span></a>
      <a href="/#deaths" data-view="deaths" title="Death Counter"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3c-4.4 0-7.6 3.1-7.6 7.3 0 2.4 1.1 4.3 2.9 5.5V18a1.5 1.5 0 0 0 1.5 1.5h6.4a1.5 1.5 0 0 0 1.5-1.5v-2.2c1.8-1.2 2.9-3.1 2.9-5.5C19.6 6.1 16.4 3 12 3z"/><circle cx="9.2" cy="11" r="1.7"/><circle cx="14.8" cy="11" r="1.7"/><path d="M10.5 19.5v-2M13.5 19.5v-2"/></svg><span>Death Counter</span><b class="nav-badge dot hidden" id="nav-deaths" title="Automatische Erkennung läuft"></b></a>
      <a href="/#community" data-view="community" title="PSN-Community"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="8" r="3.2"/><path d="M3 19.5c.6-3.3 3-5.2 6-5.2s5.4 1.9 6 5.2"/><circle cx="17" cy="9" r="2.5"/><path d="M16.5 14.4c2.4.2 4 1.8 4.5 4.6"/></svg><span>PSN-Community</span><b class="nav-badge dot hidden" id="nav-community" title="Live-Ansagen aktiv"></b></a>
      <a href="/#chat" data-view="chat" title="Live-Chat"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H10l-4.5 4v-4h0A1.5 1.5 0 0 1 4 14.5z"/><path d="M8 8.5h8M8 12h5"/></svg><span>Live-Chat</span><b class="nav-badge dot hidden" id="nav-chat" title="Chat verbunden"></b></a>
      <a href="/#discord" data-view="discord" title="Discord"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 5.5c-1.6.3-3 .8-4.2 1.6C2.6 9.8 2 12.6 2.2 15.6c1.4 1.1 3 1.9 4.7 2.4l1-1.7"/><path d="M15.5 5.5c1.6.3 3 .8 4.2 1.6 1.7 2.7 2.3 5.5 2.1 8.5-1.4 1.1-3 1.9-4.7 2.4l-1-1.7"/><path d="M6.8 16.2c3.3 1.5 7.1 1.5 10.4 0M8.3 6.6c2.4-.6 5-.6 7.4 0"/><circle cx="9" cy="12" r="1.2"/><circle cx="15" cy="12" r="1.2"/></svg><span>Discord</span><b class="nav-badge dot hidden" id="nav-discord" title="Automatisches Posten aktiv"></b></a>
      <a href="/#history" data-view="history" title="Verlauf"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/></svg><span>Verlauf</span></a>
      <a href="/#log" data-view="log" title="Live-Log"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M7 9l3 3-3 3M12.5 15H17"/></svg><span>Live-Log</span><b class="nav-badge warn hidden" id="nav-log" title="Neue Warnungen oder Fehler"></b></a>
      <span class="nav-gap"></span>
      <a href="/setup" class="pc-only" data-view="setup" title="Einrichtung"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M14.5 4.5l5 5M4 20l5.5-1.5L19 9a2.1 2.1 0 0 0-3-3l-9.5 9.5z"/><path d="M4 4l1 2.5L7.5 7 5 8l-1 2.5L3 8 .5 7 3 6z" transform="translate(1 0)"/></svg><span>Einrichtung</span></a>
      <a href="/#settings" data-view="settings" title="Einstellungen"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3.2"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg><span>Einstellungen</span><b class="nav-badge dot hidden" id="nav-settings" title="Neue Version verfügbar"></b></a>`;

function buildSidenav() {
  const nav = document.getElementById("sidenav");
  if (!nav) return;
  nav.innerHTML = SIDENAV_HTML;
  const active = nav.dataset.active;
  if (active) nav.querySelector(`a[data-view="${active}"]`)?.classList.add("active");
  buildNavToggle(nav);
}

// Schmale Fenster: Menü-Knopf in der Kopfzeile klappt die Navigation von links auf (style.css)
function buildNavToggle(nav) {
  const bar = document.querySelector("header.topbar");
  if (!bar) return;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "nav-toggle";
  btn.setAttribute("aria-controls", "sidenav");
  btn.innerHTML = '<svg class="ic bars" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg><svg class="ic x" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
  bar.prepend(btn);
  const backdrop = document.createElement("div");
  backdrop.className = "nav-backdrop";
  nav.after(backdrop);
  const isOpen = () => document.documentElement.classList.contains("nav-open");
  const set = (open) => {
    document.documentElement.classList.toggle("nav-open", open);
    btn.setAttribute("aria-expanded", String(open));
    btn.title = btn.ariaLabel = open ? "Menü schließen" : "Menü öffnen";
    if (open) nav.querySelector("a.active")?.scrollIntoView({ block: "nearest" });
  };
  set(false);
  btn.addEventListener("click", () => set(!isOpen()));
  backdrop.addEventListener("click", () => set(false));
  nav.addEventListener("click", (ev) => { if (ev.target.closest("a")) set(false); });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && isOpen()) { set(false); btn.focus(); }
  });
  matchMedia("(max-width: 760px)").addEventListener("change", () => set(false));
  // Zähler und Warnungen im zugeklappten Menü als Punkt am Knopf zeigen (grüne „läuft“-Punkte nicht)
  const news = () => btn.classList.toggle("news", !!nav.querySelector(".nav-badge:not(.dot):not(.hidden)"));
  new MutationObserver(news).observe(nav, { subtree: true, attributes: true, attributeFilter: ["class"] });
  news();
}

// Kopfzeilenhöhe für die klebende Navigation
function syncTopbar() {
  const bar = document.querySelector("header.topbar");
  if (bar) document.documentElement.style.setProperty("--topbar-h", bar.offsetHeight + "px");
}
buildSidenav();
syncTopbar();
addEventListener("resize", syncTopbar);

// --- Overlay-Vorschau: Inhalt immer vollständig zeigen --------------------------
// Misst im (gleich-originigen) iframe, wie groß das Overlay gerade ist (Karte,
// Leiste, Größe in %), und verkleinert die Vorschau bei Bedarf, damit nichts
// abgeschnitten wird. Größer als 100 % wird nie skaliert.
const _fitTimers = new Map();
function fitOverlayFrame(frame, rootSelector = "#root", margin = 16) {
  const stage = frame && frame.parentElement;
  if (!stage) return;
  let doc = null;
  try { doc = frame.contentDocument; } catch (e) { return; }
  const root = doc && doc.querySelector(rootSelector);
  const sw = stage.clientWidth, sh = stage.clientHeight;
  if (!root || !sw || !sh) return;
  // Ausmaß des Overlays samt Einblendung (#pop) in Pixeln des iframes
  let w = 0, h = 0;
  for (const el of [root, ...root.querySelectorAll("#pop, .card, .strip, .alert")]) {
    const r = el.getBoundingClientRect();
    if (r.width && r.height) { w = Math.max(w, r.right); h = Math.max(h, r.bottom); }
  }
  if (!w || !h) return;
  const s = Math.min(1, (sw - margin) / (w + margin / 2), (sh - margin) / (h + margin / 2));
  const scale = Math.max(0.2, Math.round(s * 100) / 100);
  if (frame.dataset.scale === String(scale)) return;
  frame.dataset.scale = String(scale);
  frame.style.transformOrigin = "0 0";
  frame.style.transform = scale < 1 ? `scale(${scale})` : "";
  frame.style.width = `${sw / scale}px`;
  frame.style.height = `${sh / scale}px`;
}
function watchOverlayFrame(frame, on, rootSelector) {
  clearInterval(_fitTimers.get(frame));
  _fitTimers.delete(frame);
  if (!on) return;
  _fitTimers.set(frame, setInterval(() => fitOverlayFrame(frame, rootSelector), 500));
  frame.addEventListener("load", () => fitOverlayFrame(frame, rootSelector), { once: true });
}

// --- Hell/Dunkel: Schalter oben rechts (Sonne | Mond), Wahl bleibt im Browser gespeichert ---
function syncThemeSwitch() {
  const b = document.getElementById("theme-toggle");
  if (!b) return;
  const dark = document.documentElement.dataset.theme !== "light";
  b.setAttribute("aria-checked", String(dark));
  b.title = b.ariaLabel = dark ? "Dunkler Modus – zum hellen wechseln" : "Heller Modus – zum dunklen wechseln";
}
function toggleTheme() {
  setThemeMode(document.documentElement.dataset.theme === "light" ? "dark" : "light");
}
function setThemeMode(next) {
  document.documentElement.dataset.theme = next === "light" ? "light" : "dark";
  try { localStorage.setItem("tally-theme", document.documentElement.dataset.theme); } catch (e) { /* privates Fenster: nur für diese Seite */ }
  syncThemeSwitch();
  syncThemePicker();
}

// --- Themes (Einstellungen → Darstellung): Aussehen der ganzen Oberfläche, je Browser gespeichert.
// Hell/Dunkel gilt in jedem Theme. Overlays für OBS behalten ihr eigenes Design.
const UI_THEMES = ["tally", "shadcn"];
function setUiTheme(name) {
  if (!UI_THEMES.includes(name)) return;
  document.documentElement.dataset.ui = name;
  try { localStorage.setItem("tally-ui", name); } catch (e) { /* privates Fenster: nur für diese Seite */ }
  if (typeof vizPaletteReset === "function") vizPaletteReset();
  // Diagramme nehmen ihre Farben beim Zeichnen aus dem Theme: gleich neu zeichnen
  if (typeof loadTimeline === "function") loadTimeline();
  if (typeof loadStandings === "function") loadStandings();
  syncThemePicker();
}
function syncThemePicker() {
  const ui = document.documentElement.dataset.ui || "tally", mode = document.documentElement.dataset.theme || "dark";
  document.querySelectorAll("[data-lang-pick]").forEach(b => b.setAttribute("aria-checked", String(b.dataset.langPick === (window.TALLY_LANG || "de"))));
  const lt = document.getElementById("lang-toggle");
  if (lt) { const en = window.TALLY_LANG === "en"; lt.textContent = en ? "Deutsch" : "English"; lt.title = en ? "Auf Deutsch umstellen" : "Switch to English"; }
  document.querySelectorAll("[data-ui-pick]").forEach(b => b.setAttribute("aria-checked", String(b.dataset.uiPick === ui)));
  document.querySelectorAll("[data-mode-pick]").forEach(b => b.setAttribute("aria-checked", String(b.dataset.modePick === mode)));
}
syncThemeSwitch();
document.addEventListener("DOMContentLoaded", syncThemePicker);
syncThemePicker();

// Mac: Tastenkürzel mit ⌘ statt Strg anzeigen (z. B. bei der PSN-Anmeldung)
function macShortcuts() {
  if (!/Mac/i.test(navigator.platform || navigator.userAgent)) return;
  document.querySelectorAll("kbd").forEach(k => {
    if (/^(Strg|Ctrl)$/.test(k.textContent.trim())) k.textContent = "⌘";
  });
  document.querySelectorAll("[placeholder]").forEach(el => {
    const p = el.getAttribute("placeholder");
    if (/\b(Strg|Ctrl)\+/.test(p)) el.setAttribute("placeholder", p.replace(/\b(Strg|Ctrl)\+/g, "⌘"));
  });
}
document.addEventListener("DOMContentLoaded", () => { macShortcuts(); setTimeout(macShortcuts, 800); });
