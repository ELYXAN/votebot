// Setup-Wizard-Steuerung (modusabhängig: Entwickler vs. End-User).

const ALL_LABELS = { 0: "Twitch-App", 1: "Streamer", 2: "Chat", 3: "Belohnungen", 4: "Google Sheet", 5: "AI", 6: "Fertig" };
// Pflicht ist nur das Nötigste (Twitch-App, Streamer-Login). Alles andere darf
// übersprungen werden und lässt sich später im Dashboard einrichten.
const OPTIONAL = new Set([2, 3, 4, 5, 6]);
// Direkt zu einem Schritt springen, z. B. /setup#sheet aus dem Dashboard
const STEP_HASH = { app: 0, login: 1, chat: 2, rewards: 3, sheet: 4, ai: 5, done: 6 };
let _hashApplied = false;
const STEP_HINT = {
  0: ["msg-app", "Bitte zuerst Client-ID und Client-Secret speichern."],
  1: ["msg-broadcaster", "Bitte zuerst mit deinem Streamer-Account anmelden."],
  2: ["msg-chat", "Bitte Chat-Account festlegen (bzw. Bot-Account anmelden)."],
  3: ["msg-rewards", "Bitte lege mindestens eine Belohnung an."],
  4: ["msg-sheet", "Bitte den Link deines Google Sheets einfügen und „Speichern & prüfen“ klicken. Weiter geht es, sobald die Verbindung klappt."],
};

let activeSteps = [0, 1, 2, 3, 4, 5, 6];
let pos = 0;
let stateCache = null;

const PRESETS = [
  { id: "normal", title: "Normaler Vote", kind: "vote", cost: 100, weight: 1, checked: true },
  { id: "super", title: "Super Vote", kind: "vote", cost: 500, weight: 10, checked: true },
  { id: "ultra", title: "Ultra Vote", kind: "vote", cost: 1000, weight: 25, checked: false },
  { id: "random", title: "Random Vote", kind: "random", cost: 300, checked: false },
  { id: "ai", title: "AI Chat", kind: "ai", cost: 1000, weight: 0, checked: false },
  { id: "trophy", title: "Trophy Hour buchen", kind: "trophy_hour", cost: 5000, checked: false },
  { id: "sugshort", title: "Vorschlag Platin Playlist (kurz)", kind: "suggest_short", cost: 2000, checked: false },
  { id: "suglong", title: "Vorschlag Platin Playlist", kind: "suggest_long", cost: 3000, checked: false },
];

function domStep() { return activeSteps[pos]; }

function stepDone(dom) {
  // Für Navigation/Gating: optionale Schritte (AI, Fertig) gelten als "passierbar".
  const s = stateCache.status;
  return { 0: s.twitch_app, 1: s.broadcaster, 2: s.chat, 3: s.rewards, 4: s.sheets, 5: true, 6: true }[dom];
}

function chipDone(dom) {
  // Für die Chip-Markierung: echter Abschluss-Status.
  const s = stateCache.status;
  return { 0: s.twitch_app, 1: s.broadcaster, 2: s.chat, 3: s.rewards, 4: s.sheets, 5: s.openai, 6: s.complete }[dom];
}

function canReachPos(j) {
  for (let k = 0; k < j; k++) {
    const dom = activeSteps[k];
    if (!OPTIONAL.has(dom) && !stepDone(dom)) return false;
  }
  return true;
}

function renderSteps() {
  const wrap = $("steps");
  wrap.innerHTML = "";
  activeSteps.forEach((dom, i) => {
    const chip = document.createElement("div");
    const opt = OPTIONAL.has(dom) && dom !== 6;
    chip.className = "step-chip" + (i === pos ? " active" : "") + (chipDone(dom) ? " done" : "") + (opt ? " opt" : "");
    chip.innerHTML = `<span>${i + 1}</span> ${esc(ALL_LABELS[dom])}`;
    if (opt) chip.title = "Optional, lässt sich auch später im Dashboard einrichten";
    chip.onclick = () => gotoPos(i);
    wrap.appendChild(chip);
  });
}

function gotoPos(j) {
  j = Math.max(0, Math.min(activeSteps.length - 1, j));
  if (j > pos && !canReachPos(j)) {
    // Erstes unerledigtes Pflichtfeld markieren.
    for (let k = pos; k < j; k++) {
      const dom = activeSteps[k];
      if (!OPTIONAL.has(dom) && !stepDone(dom)) { pos = k; showStepHint(dom); break; }
    }
    applyPos();
    return;
  }
  pos = j;
  applyPos();
}

function applyPos() {
  const dom = domStep();
  document.querySelectorAll(".step").forEach(el => {
    el.classList.toggle("hidden", Number(el.dataset.step) !== dom);
  });
  $("nav-back").classList.toggle("hidden", pos === 0);
  const next = $("nav-next");
  const isLast = pos === activeSteps.length - 1;
  next.classList.toggle("hidden", isLast);
  const blocked = !OPTIONAL.has(dom) && !stepDone(dom);
  // Nicht deaktivieren: Ein Klick zeigt dann den Grund direkt im Schritt an.
  next.classList.toggle("blocked", blocked);
  next.setAttribute("aria-disabled", blocked ? "true" : "false");
  next.title = blocked ? (STEP_HINT[dom] ? STEP_HINT[dom][1] : "Bitte diesen Schritt abschließen.") : "";
  // Optionaler Schritt, nichts eingerichtet: ehrlich „Überspringen“ statt „Weiter“
  next.textContent = OPTIONAL.has(dom) && !chipDone(dom) ? "Überspringen →" : "Weiter →";
  $("wz-ready").classList.toggle("hidden", !stateCache.status.complete || dom === 6);
  renderSteps();
  if (dom === 6) renderSummary();
  window.scrollTo(0, 0);
}

function nextStep() {
  const dom = domStep();
  if (!OPTIONAL.has(dom) && !stepDone(dom)) { showStepHint(dom); return; }
  gotoPos(pos + 1);
}
function prevStep() { gotoPos(pos - 1); }
// Rückwärtskompatibel (aus HTML-Buttons): zu einem DOM-Schritt springen.
function gotoStep(dom) { const i = activeSteps.indexOf(dom); if (i >= 0) gotoPos(i); }

function showStepHint(dom) {
  const h = STEP_HINT[dom];
  if (h) showMsg(h[0], h[1], "err");
}

async function refresh() {
  const prevDom = stateCache ? domStep() : null;
  stateCache = await getState();

  activeSteps = stateCache.mode === "enduser" ? [1, 2, 3, 4, 5, 6] : [0, 1, 2, 3, 4, 5, 6];
  if (prevDom !== null) { const i = activeSteps.indexOf(prevDom); pos = i >= 0 ? i : Math.min(pos, activeSteps.length - 1); }

  // Modus-Badge
  const badge = $("mode-badge");
  if (stateCache.mode === "developer") { badge.textContent = "Entwickler-Modus"; badge.classList.remove("hidden"); }
  else { badge.classList.add("hidden"); }

  // Felder vorbefüllen
  if ($("client_id")) $("client_id").value = stateCache.twitch.client_id || "";
  if (stateCache.twitch.client_secret_set && $("client_secret")) $("client_secret").placeholder = "•••••••• (gespeichert)";
  if ($("redirect-uri")) $("redirect-uri").textContent = stateCache.redirect_uri;
  $("spreadsheet_id").value = stateCache.sheets.spreadsheet_id || "";
  $("openai_model").value = stateCache.openai.model || "gpt-6-luna";
  if (stateCache.openai.api_key_set) $("openai_key").placeholder = "•••••••• (gespeichert)";

  updateOAuthStatus(stateCache.broadcaster.linked, stateCache.broadcaster.login, "broadcaster-status");
  updateOAuthStatus(stateCache.chat_bot.linked, stateCache.chat_bot.login, "bot-status");

  const mode = stateCache.chat_bot.use_broadcaster ? "broadcaster" : "bot";
  document.querySelectorAll("input[name=chatmode]").forEach(r => r.checked = r.value === mode);
  $("bot-login").classList.toggle("hidden", mode !== "bot");

  // Google-Sheets-Variante
  const bundled = stateCache.bundle.sheets;
  $("sheet-bundled").classList.toggle("hidden", !bundled);
  $("sheet-upload").classList.toggle("hidden", bundled);
  if (bundled && stateCache.sheets.service_account_email) $("sa-email").textContent = stateCache.sheets.service_account_email;
  if (stateCache.sheets.service_account_set && $("sa-status")) $("sa-status").textContent = "✓ JSON gespeichert";

  // Entwickler-Bundle-Karte
  $("dev-bundle").classList.toggle("hidden", stateCache.mode !== "developer");

  renderPresets();
  renderRewardList();
  refreshTrophySheet();
  if (!_wizardFormMounted) { _wizardFormMounted = true; mountRewardForm("rf-wizard", () => refresh()); }
  refreshForeign();
  if (!_hashApplied) {
    _hashApplied = true;
    const want = STEP_HASH[location.hash.slice(1)];
    if (want !== undefined && activeSteps.includes(want)) pos = activeSteps.indexOf(want);
    else if (stateCache.status.complete && prevDom === null) pos = Math.max(0, activeSteps.indexOf(2));
  }
  renderSteps();
  applyPos();
  $("to-dashboard").classList.toggle("hidden", !stateCache.status.complete);
  $("wz-beta-link").classList.toggle("hidden", !stateCache.status.complete);
  lockSidenav(!stateCache.status.complete);
  $("wz-skip-twitch").classList.toggle("hidden", !!stateCache.status.complete);
}

// Ohne Twitch: nur die Trophäen-Funktionen (PSN-Anmeldung im Trophy-Tracker)
$("wz-skip-twitch-btn").addEventListener("click", async () => {
  try {
    await api("/api/setup/skip-twitch", "POST", { skip: true });
    location.href = "/#trophylist";
  } catch (e) {
    alert(e.message);
  }
});

// Vor dem Abschluss führt jeder Bereich des Dashboards nur zurück hierher:
// Seitenleiste sichtbar sperren statt im Kreis zu schicken.
function lockSidenav(locked) {
  document.querySelectorAll("#sidenav a").forEach(a => {
    if (a.dataset.view === "setup") return;
    a.classList.toggle("nav-locked", locked);
    if (locked && a.dataset.origTitle === undefined) {
      a.dataset.origTitle = a.title || "";
      a.setAttribute("aria-disabled", "true");
      a.title = "Nach der Einrichtung verfügbar";
    } else if (!locked && a.dataset.origTitle !== undefined) {
      a.removeAttribute("aria-disabled");
      a.title = a.dataset.origTitle;
      delete a.dataset.origTitle;
    }
  });
}
document.addEventListener("click", (ev) => {
  const a = ev.target.closest("#sidenav a.nav-locked");
  if (!a) return;
  ev.preventDefault();
  showAlert("Die Bereiche des Dashboards öffnen sich, sobald du dich als Streamer bei Twitch angemeldet hast. Alles andere kannst du danach im Dashboard einrichten.", "Erst die Einrichtung abschließen");
});

function updateOAuthStatus(linked, login, elId) {
  const el = $(elId);
  if (!el) return;
  el.className = "pill " + (linked ? "ok" : "off");
  el.innerHTML = `<span class="dot ${linked ? "ok" : "off"}"></span> ${linked ? "verknüpft: " + esc(login) : "nicht verknüpft"}`;
}

// --- Twitch-App ---
async function saveTwitchApp() {
  const client_id = $("client_id").value.trim();
  const client_secret = $("client_secret").value.trim();
  if (!client_id) return showMsg("msg-app", "Client-ID fehlt.", "err");
  if (!client_secret && !stateCache.twitch.client_secret_set)
    return showMsg("msg-app", "Client-Secret fehlt.", "err");
  try {
    const body = { client_id };
    if (client_secret) body.client_secret = client_secret;
    await api("/api/twitch/app", "POST", body);
    showMsg("msg-app", "Gespeichert!", "ok");
    await refresh();
    nextStep();
  } catch (e) { showMsg("msg-app", e.message, "err"); }
}

// --- OAuth ---
async function startOAuth(account) {
  try {
    const { url } = await api(`/api/oauth/start?account=${account}`);
    window.open(url, "votebot_oauth", "width=520,height=720");
  } catch (e) {
    showMsg(account === "broadcaster" ? "msg-broadcaster" : "msg-chat", e.message, "err");
  }
}

window.addEventListener("message", (ev) => {
  if (!ev.data || !ev.data.votebotOAuth) return;
  setTimeout(async () => {
    const was = stateCache && stateCache.status.complete;
    await refresh();
    // Streamer-Login war der letzte Pflichtschritt: weiter, der Hinweis oben führt ins Dashboard
    if (!was && stateCache.status.complete && domStep() === 1) gotoPos(pos + 1);
  }, 400);
});

// --- Chat-Modus ---
async function onChatMode() {
  const mode = document.querySelector("input[name=chatmode]:checked").value;
  $("bot-login").classList.toggle("hidden", mode !== "bot");
  try { await api("/api/chat/mode", "POST", { use_broadcaster: mode === "broadcaster" }); await refresh(); }
  catch (e) { showMsg("msg-chat", e.message, "err"); }
}

// --- Rewards ---
const PRESET_DESC = {
  vote: "Kosten und Gewicht anpassbar",
  random: "zufällige Punkte, Bereich unter Einstellungen im Dashboard",
  ai: "Zuschauer stellen dem AI-Bot eine Frage (braucht den AI-Schritt)",
  trophy_hour: "Zuschauer buchen mit ihrer PSN-ID einen Platz in der Trophy Hour (braucht das Blatt aus dem Sheet-Schritt)",
  suggest_short: "Spielvorschlag, du prüfst ihn im Dashboard",
  suggest_long: "Spielvorschlag, du prüfst ihn im Dashboard",
};

let _foreignTitles = new Set();   // Namen von Belohnungen, die nicht von Tally stammen
async function refreshForeign() {
  if (!stateCache.status.broadcaster) return;
  const list = await renderForeignRewards("foreign-wizard");
  _foreignTitles = new Set(list.map(r => r.title.trim().toLowerCase()));
  renderPresets();
}

// Eingaben in den Vorlagen überstehen ein Neuzeichnen (z. B. nach „Eigene Belohnung anlegen“).
function presetDraft() {
  const d = {};
  PRESETS.forEach(p => {
    const cb = $(`pre-${p.id}`);
    if (!cb || cb.disabled) return;
    d[p.id] = { checked: cb.checked };
    for (const k of ["title", "cost", "weight", "limit-stream", "limit-user"]) {
      const el = $(`pre-${p.id}-${k}`);
      if (el) d[p.id][k] = el.value;
    }
  });
  return d;
}

function renderPresets() {
  const wrap = $("reward-presets");
  const draft = wrap.children.length ? presetDraft() : {};
  const existing = new Set((stateCache.rewards || []).map(r => r.title.toLowerCase()));
  wrap.innerHTML = '<div class="pre-head"><span></span><span class="pre-fields"><span>Name auf Twitch</span><span>Kosten</span><span>Gewicht</span><span title="Wie oft pro Stream insgesamt einlösbar (leer = unbegrenzt)">Pro Stream</span><span title="Wie oft jeder Zuschauer pro Stream einlösen kann (leer = unbegrenzt)">Pro Zuschauer</span></span></div>';
  PRESETS.forEach(p => {
    const already = existing.has(p.title.toLowerCase());
    const taken = !already && _foreignTitles.has(p.title.toLowerCase());
    const div = document.createElement("div");
    div.className = "reward-item";
    div.innerHTML = `
      <div class="row" style="gap:.6rem">
        <input type="checkbox" id="pre-${p.id}" ${p.checked && !already && !taken ? "checked" : ""} ${already ? "disabled" : ""}>
        <div class="meta">
          <span class="t">${esc(p.title)} ${rewardTag(p)}</span>
          <span class="s${taken ? " warn" : ""}">${already ? "bereits angelegt" : taken ? "Name schon vergeben (nicht von Tally), bitte anderen Namen wählen" : PRESET_DESC[p.kind] || "Kosten/Gewicht anpassbar"}</span>
        </div>
      </div>
      <div class="pre-fields">
        <input type="text" id="pre-${p.id}-title" value="${esc(p.title)}" title="Name auf Twitch" aria-label="Name" ${already ? "disabled" : ""}>
        <input type="number" id="pre-${p.id}-cost" value="${p.cost}" min="1" step="50" title="Kosten (Punkte)" aria-label="Kosten" ${already ? "disabled" : ""}>
        ${p.kind === "vote" ? `<input type="number" id="pre-${p.id}-weight" value="${p.weight}" min="1" title="Vote-Gewicht" aria-label="Gewicht" ${already ? "disabled" : ""}>` : '<span class="pre-none" aria-hidden="true">–</span>'}
        ${limitInputs(`pre-${p.id}-limit`, null, { labels: false, disabled: already }).join("")}
      </div>`;
    wrap.appendChild(div);
    const d = draft[p.id];
    if (d && !already) {
      $(`pre-${p.id}`).checked = d.checked && !taken;
      for (const [k, v] of Object.entries(d)) {
        const el = k !== "checked" && $(`pre-${p.id}-${k}`);
        if (el) el.value = v;
      }
    }
  });
}

// Ganze Zahl ab ``min`` oder null (leer zählt bei Grenzen als unbegrenzt, sonst als Fehler)
function wholeNumber(el, min, emptyOk) {
  const v = el.value.trim();
  if (v === "") return emptyOk ? 0 : null;
  const n = Number(v);
  return Number.isInteger(n) && n >= min ? n : null;
}

function checkPresets() {
  document.querySelectorAll("#reward-presets .invalid").forEach(el => el.classList.remove("invalid"));
  const problems = [];
  for (const p of PRESETS) {
    const cb = $(`pre-${p.id}`);
    if (!cb || !cb.checked || cb.disabled) continue;
    const name = $(`pre-${p.id}-title`).value.trim() || p.title;
    const bad = (el, text) => { el.classList.add("invalid"); problems.push(`${name}: ${text}`); };
    if (!$(`pre-${p.id}-title`).value.trim()) bad($(`pre-${p.id}-title`), "Name fehlt");
    if (wholeNumber($(`pre-${p.id}-cost`), 1) === null) bad($(`pre-${p.id}-cost`), "Kosten müssen eine ganze Zahl ab 1 sein");
    const w = $(`pre-${p.id}-weight`);
    if (w && wholeNumber(w, 1) === null) bad(w, "Gewicht muss eine ganze Zahl ab 1 sein");
    for (const k of ["stream", "user"]) {
      const el = $(`pre-${p.id}-limit-${k}`);
      if (el && wholeNumber(el, 1, true) === null) bad(el, "Grenzen müssen ganze Zahlen ab 1 sein (leer = unbegrenzt)");
    }
  }
  return problems;
}

async function createPresetRewards() {
  const btn = $("btn-rewards");
  const problems = checkPresets();
  if (problems.length) return showMsg("msg-rewards", problems.join(" · "), "err");
  btn.disabled = true;
  let created = 0, errors = [];
  for (const p of PRESETS) {
    const cb = $(`pre-${p.id}`);
    if (!cb || !cb.checked || cb.disabled) continue;
    const body = { title: $(`pre-${p.id}-title`).value.trim(), kind: p.kind, cost: Number($(`pre-${p.id}-cost`).value),
                   limit: readLimit(`pre-${p.id}-limit`) };
    if (p.kind === "vote") body.weight = Number($(`pre-${p.id}-weight`).value);
    if (p.kind === "random") body.prompt = RANDOM_REWARD_PROMPT;
    if (p.kind === "trophy_hour") body.prompt = TROPHY_REWARD_PROMPT;
    if (SUGGEST_REWARD_PROMPT[p.kind]) body.prompt = SUGGEST_REWARD_PROMPT[p.kind];
    try { await api("/api/rewards/create", "POST", body); created++; }
    catch (e) { errors.push(`${body.title}: ${e.message}`); }
  }
  btn.disabled = false;
  await refresh();
  if (errors.length) showMsg("msg-rewards", `Angelegt: ${created}. Fehler: ${errors.join(" | ")}`, created ? "info" : "err");
  else showMsg("msg-rewards", `${created} Belohnung(en) angelegt.`, "ok");
}

function renderRewardList() {
  const wrap = $("reward-list");
  const rewards = stateCache.rewards || [];
  if (!rewards.length) { wrap.innerHTML = '<p class="muted">Noch keine.</p>'; return; }
  wrap.innerHTML = "";
  rewards.forEach(r => {
    const div = document.createElement("div");
    div.className = "reward-item";
    div.innerHTML = `
      <div class="meta">
        <span class="t">${esc(r.title)} ${rewardTag(r)}</span>
        <span class="s">${esc(rewardDesc(r))} · einlösbar: ${esc(limitText(r.limit))}</span>
      </div>
      <button class="small danger" onclick="removeReward('${esc(r.reward_id)}')">Entfernen</button>`;
    wrap.appendChild(div);
  });
}

async function removeReward(id) {
  if (!await askConfirm({ title: "Belohnung entfernen?", text: "Tally verarbeitet sie nicht mehr. Die Belohnung auf Twitch bleibt bestehen.", ok: "Entfernen", danger: true })) return;
  try { await api(`/api/rewards/${encodeURIComponent(id)}`, "DELETE"); await refresh(); }
  catch (e) { showMsg("msg-rewards", e.message, "err"); }
}

// --- Google Sheets ---
function onFilePicked() {
  const file = $("sa-file").files[0];
  const drop = $("sa-drop");
  if (file) {
    $("sa-fname").textContent = file.name;
    $("sa-drop").querySelector(".fd-title").textContent = "Datei gewählt – jetzt hochladen";
    drop.classList.add("has-file");
  } else {
    drop.classList.remove("has-file");
  }
}

async function uploadServiceAccount() {
  const file = $("sa-file").files[0];
  if (!file) return showMsg("msg-sheet", "Bitte zuerst eine Datei wählen.", "err");
  const fd = new FormData();
  fd.append("file", file);
  try {
    const res = await fetch("/api/sheets/upload", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Upload fehlgeschlagen");
    $("sa-status").textContent = "✓ JSON gespeichert";
    showMsg("msg-sheet", "");
    showMsg("sa-share", `Teile dein Google Sheet mit dieser E-Mail (Bearbeiter): ${data.client_email}`, "info");
    await refresh();
  } catch (e) { showMsg("msg-sheet", e.message, "err"); }
}

// Speichern prüft gleich mit: Der Schritt gilt erst als erledigt, wenn Tally das Sheet erreicht.
async function saveSheet() { return testSheet(); }

async function testSheet() {
  showMsg("msg-sheet", "Teste Verbindung…", "info");
  try {
    await api("/api/sheets/config", "POST", { spreadsheet_id: $("spreadsheet_id").value.trim() });
    const res = await fetch("/api/sheets/test", { method: "POST" });
    const data = await res.json();
    if (data.ok && !data.games) {
      showMsg("msg-sheet", `✓ Verbunden mit „${data.spreadsheet_title}“ (Blatt „${data.worksheet_title}“). Im Blatt stehen aber noch keine Spiele: Trag sie in Spalte B ein (Spalte A sind die Votes), sonst kann Tally keinen Vote zuordnen und erstattet jede Einlösung.`, "info");
    } else if (data.ok) {
      showMsg("msg-sheet", `✓ Verbunden mit „${data.spreadsheet_title}“ (Blatt „${data.worksheet_title}“), ${data.games} ${data.games === 1 ? "Spiel" : "Spiele"} gefunden.`, "ok");
    } else showMsg("msg-sheet", data.error || "Die Verbindung hat nicht geklappt.", "err");
    await refresh();
  } catch (e) { showMsg("msg-sheet", e.message, "err"); }
}

// --- OpenAI ---
async function saveOpenAI() {
  if (!$("openai_key").value.trim() && !stateCache.openai.api_key_set) {
    showMsg("msg-openai", "");
    return nextStep();          // ohne Schlüssel: wie „Überspringen“
  }
  try {
    await api("/api/openai", "POST", { api_key: $("openai_key").value.trim(), model: $("openai_model").value.trim() });
    showMsg("msg-openai", "Gespeichert.", "ok");
    await refresh();
    nextStep();
  } catch (e) { showMsg("msg-openai", e.message, "err"); }
}

// --- Entwickler: Weitergabe-Bundle ---
async function createBundle() {
  try {
    const includeSheets = $("bundle-sheets").checked;
    const res = await api("/api/dev/bundle", "POST", { include_sheets: includeSheets });
    let warn = "";
    if (res.sheets_requested && !res.sheets_bundled)
      warn = " ⚠️ Kein Service-Account vorhanden – Sheets NICHT gebündelt. Richte zuerst Google Sheets ein.";
    showMsg("msg-bundle", "app_credentials.json erstellt." + warn, warn ? "info" : "ok");
    $("bundle-result").innerHTML = `
      <p class="muted" style="font-size:.85rem">Für die Weitergabe <b>diese Dateien mitgeben</b>:</p>
      <div class="code">${res.include.map(esc).join("  ·  ")}</div>
      <p class="muted" style="font-size:.85rem" class="mt"><b>Nicht</b> mitgeben (persönlich): ${res.exclude.map(esc).join(", ")}</p>
      <p class="muted" style="font-size:.85rem">Hinweis: Deine eigene Ansicht läuft nach einem Neuladen im End-User-Modus.
      Zum Weiterentwickeln <code>app_credentials.json</code> löschen oder „Bundle entfernen" klicken.</p>`;
  } catch (e) { showMsg("msg-bundle", e.message, "err"); }
}

async function deleteBundle() {
  try {
    await api("/api/dev/bundle", "DELETE");
    showMsg("msg-bundle", "Bundle entfernt – wieder Entwickler-Modus.", "ok");
    $("bundle-result").innerHTML = "";
    await refresh();
  } catch (e) { showMsg("msg-bundle", e.message, "err"); }
}

function renderSummary() {
  if (!stateCache) return;
  const s = stateCache.status;
  const item = (ok, label, opt) => `<div class="wz-sum-item${ok ? " ok" : ""}"><span class="dot ${ok ? "ok" : "off"}"></span>${label}${opt && !ok ? ' <span class="wz-opt">optional</span>' : ""}</div>`;
  $("final-summary").innerHTML =
    (stateCache.mode === "developer" ? item(s.twitch_app, "Twitch-App") : "") +
    item(s.broadcaster, "Streamer-Login") +
    item(s.chat, "Chat-Benachrichtigungen", true) +
    item(s.rewards, `Belohnungen (${(stateCache.rewards || []).length})`, true) +
    item(s.sheets, "Google Sheet", true) +
    item(s.openai, "AI-Chat", true);
  const todo = [];
  if (!s.sheets) todo.push('eine <b>Vote-Liste</b>: ein Google Sheet (<a href="#sheet" onclick="gotoStep(4)">jetzt verbinden</a>) oder Tallys eigene Liste unter <a href="/#gamelist">Vote-Liste</a>');
  if (!s.rewards) todo.push('<b>Belohnungen</b>: neue anlegen oder bestehende mitzählen lassen unter <a href="/#votes/rewards">Votes → Belohnungen</a>');
  $("final-todo").innerHTML = todo.length
    ? `Damit Tally Votes zählt, fehlt noch ${todo.join(" und ")}. Das geht jederzeit später, starten kannst du den Bot auch ohne.` : "";
  $("final-todo").classList.toggle("hidden", !todo.length);
  renderExtras();
  renderCommands();
}

// --- Trophy-Hour-Blatt (Sheet-Schritt und Checkliste) ---
let _wizardFormMounted = false;
let _thSheet = null;   // null = unbekannt, sonst Antwort von /api/trophyhour
async function refreshTrophySheet() {
  const box = $("th-sheet-box");
  if (!stateCache.status.sheets) { box.classList.add("hidden"); _thSheet = null; return; }
  try { _thSheet = await api("/api/trophyhour"); } catch (e) { _thSheet = { available: false, error: e.message }; }
  box.classList.remove("hidden");
  const ok = !!_thSheet.available;
  $("btn-th-sheet").classList.toggle("hidden", ok);
  $("th-sheet-text").innerHTML = ok
    ? `Blatt „${esc(_thSheet.sheet)}“ ist vorhanden, die Trophy Hour ist startklar.`
    : "Für die Trophy-Hour-Warteschlange braucht Tally ein eigenes Blatt „Trophy Hour Liste“ in derselben Mappe. Tally legt es mit den passenden Spalten an.";
  if (domStep() === 6) renderExtras();
}
async function createTrophySheet() {
  const btn = $("btn-th-sheet");
  btn.disabled = true;
  try {
    const r = await api("/api/trophyhour/create-sheet", "POST");
    showMsg("msg-th-sheet", r.created ? `Blatt „${r.sheet}“ angelegt.` : `Blatt „${r.sheet}“ gab es schon, es bleibt unverändert.`, "ok");
  } catch (e) { showMsg("msg-th-sheet", e.message, "err"); }
  btn.disabled = false;
  await refreshTrophySheet();
}

// --- Fertig: was es noch gibt (mit Status) ---
async function renderExtras() {
  const wrap = $("extras");
  const get = (url) => api(url).catch(() => null);
  const [tracker, deaths, chat] = await Promise.all([get("/api/tracker"), get("/api/deaths"), get("/api/chat/settings")]);
  const hasTrophyReward = (stateCache.rewards || []).some(r => r.kind === "trophy_hour");
  const chatOn = chat ? ["twitch", "youtube", "tiktok"].filter(k => chat.settings[k] && chat.settings[k].enabled) : [];
  const PLAT = { twitch: "Twitch", youtube: "YouTube", tiktok: "TikTok" };
  const st = (ok, on, off) => `<span class="li-pill${ok ? " ok" : ""}">${ok ? on : off}</span>`;
  const rows = [
    { icon: "📣", title: "Vote-Einblendung in OBS", text: "Zeigt jeden Vote mit Sound im Stream. Browserquelle in OBS anlegen, fertig.",
      status: "", href: "/#votes/alerts", btn: "Einrichten" },
    { icon: "🎙️", title: "Trophy Hour", text: "Warteschlange für den Podcast: Zuschauer buchen per Kanalpunkte, du hakst ab.",
      status: st(hasTrophyReward && _thSheet && _thSheet.available, "startklar",
        !hasTrophyReward ? "Belohnung fehlt" : "Blatt fehlt"),
      href: "/#trophy", btn: "Öffnen" },
    { icon: "🏆", title: "Trophy-Tracker", text: "Zeigt deine PlayStation-Trophäen live im Stream. Dafür einmal dein PSN-Konto verbinden.",
      status: st(tracker && tracker.linked, "PSN verbunden", "nicht verbunden"),
      href: tracker && tracker.linked ? "/#tracker" : "/#tracker/account", btn: tracker && tracker.linked ? "Öffnen" : "Verbinden" },
    { icon: "💀", title: "Death Counter", text: "Zählt deine Tode per Tastenkürzel, Chat-Befehl oder automatisch über das Spielbild in OBS.",
      status: st(deaths && deaths.enabled, "eingeschaltet", "aus"), href: "/#deaths", btn: "Öffnen" },
    { icon: "💬", title: "Live-Chat", text: "Twitch, YouTube und TikTok in einem Chat, auch als Overlay für OBS.",
      status: st(chatOn.length, chatOn.map(k => PLAT[k]).join(", "), "nicht verbunden"), href: "/#chat/sources", btn: "Plattformen" },
  ];
  wrap.innerHTML = rows.map(r => `<div class="li wz-extra-row">
      <span class="li-lead wz-ico" aria-hidden="true">${r.icon}</span>
      <span class="li-main"><b>${esc(r.title)}</b><small>${esc(r.text)}</small></span>
      <span class="li-act">${r.status}<a class="pill" href="${r.href}">${esc(r.btn)} →</a></span>
    </div>`).join("");
}

// Nur Befehle, auf die Tally gerade antwortet (wie !befehle im Chat)
async function renderCommands() {
  let groups = [];
  try { groups = (await api("/api/commands/active")).groups; } catch (e) { /* Liste bleibt leer */ }
  const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
  const rows = [];
  for (const g of groups) {
    if (g.title === "PSN") {
      rows.push([`!befehle psn`, `${g.items.length} PSN-Befehle für Zuschauer (Trophäen-Stände, Vergleiche …)`, "PSN-Community"]);
      continue;
    }
    for (const it of g.items) rows.push([it.usage, cap(it.text), g.title]);
  }
  rows.push(["!befehle", "Übersicht aller Befehle, die gerade eingeschaltet sind", "Hilfe"]);
  $("cmd-list").innerHTML = `<div class="wz-cmds">${rows.map(([c, d, area]) =>
    `<div class="wz-cmd"><code>${esc(c)}</code><span>${esc(d)}</span><small>${esc(area)}</small></div>`).join("")}</div>
    <p class="wz-text muted">Weitere Befehle kommen dazu, sobald du die passende Funktion einschaltest (z. B. Death Counter oder Trophy Hour).</p>`;
}

// --- Start ---
(async function init() {
  await refresh();
  const s = stateCache.status;
  let dom = 6;
  if (stateCache.mode === "developer" && !s.twitch_app) dom = 0;
  else if (!s.broadcaster) dom = 1;
  else if (!s.rewards) dom = 3;
  else if (!s.sheets) dom = 4;
  gotoStep(dom);
  // Neue Einrichtung (noch kein Streamer-Login): Wiederherstellen aus einer Sicherung anbieten.
  $("wz-restore").classList.toggle("hidden", !!s.broadcaster);
})();

$("wz-restore-btn").addEventListener("click", () => $("wz-restore-file").click());
$("wz-restore-file").addEventListener("change", async (ev) => {
  const file = ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  if (!await askConfirm({ title: `„${file.name}“ wiederherstellen?`,
    text: "Tally startet dafür neu und übernimmt Einstellungen und Daten aus der Sicherung. Enthält sie keine Zugangsdaten, meldest du dich danach noch bei Twitch (und ggf. PSN) an.",
    ok: "Wiederherstellen" })) return;
  try {
    const r = await fetch("/api/databackup/upload", { method: "POST", body: file, headers: { "Content-Type": "application/zip" } });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || "Die Sicherung konnte nicht hochgeladen werden.");
    tallyRestartWait("Tally startet neu", "Die Sicherung wird beim Start eingespielt. Gleich geht es weiter …",
                     data.secrets ? "/" : "/setup");
  } catch (e) { showAlert(e.message); }
});
