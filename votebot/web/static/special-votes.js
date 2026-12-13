// Votes → Geburtstage und Votes → Weihnachten (Weihnachtsvote an den Adventssonntagen).
// Wird vor app.js geladen; app.js ruft specialVotesViewChanged() beim Bereichswechsel
// und birthdaysChanged() bei neuem Stand vom Server.

const MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
                "Oktober", "November", "Dezember"];
const MONTHS_SHORT = ["JAN", "FEB", "MÄR", "APR", "MAI", "JUN", "JUL", "AUG", "SEP", "OKT", "NOV", "DEZ"];
const pad2 = (n) => String(n).padStart(2, "0");
const fmtDay = (iso) => { const [, m, d] = iso.split("-"); return `${d}.${m}.`; };
const fmtDays = (n) => n === 0 ? "heute" : n === 1 ? "morgen" : `in ${n} Tagen`;

function specialVotesViewChanged(name, pane) {
  if (name !== "votes") return;
  if (pane === "birthdays") loadBirthdays();
  if (pane === "advent") loadAdvent();
}

// =================== Geburtstage ===================
let _bd = null;          // letzter Stand vom Server
let _bdGive = null;      // ID, deren „Votes vergeben“-Formular offen ist
let _bdPrefill = false;

(function initBirthdayForm() {
  $("bd-day").innerHTML = '<option value="">Tag</option>' +
    Array.from({ length: 31 }, (_, i) => `<option value="${i + 1}">${i + 1}.</option>`).join("");
  $("bd-month").innerHTML = '<option value="">Monat</option>' +
    MONTHS.map((m, i) => `<option value="${i + 1}">${m}</option>`).join("");
  // Die Auswahlfelder wurden schon beim Laden von common.js umgebaut: Anzeige nachziehen
  for (const id of ["bd-day", "bd-month"]) $(id).dispatchEvent(new Event("change"));
})();

async function loadBirthdays() {
  try { _bd = await api("/api/birthdays"); }
  catch (e) { return showMsg("msg-bd", e.message, "err"); }
  renderBirthdays();
}

// Vom Status (WebSocket): fällige Geburtstage für Banner und Zähler.
let _bdVersion = null;
function birthdaysChanged(due, version) {
  setText("bd-count", due.length ? String(due.length) : "");
  const banner = $("bday-banner");
  banner.classList.toggle("hidden", !due.length);
  if (due.length) {
    const names = due.map(n => `<b>${esc(n)}</b>`);
    const list = names.length > 1 ? names.slice(0, -1).join(", ") + " und " + names[names.length - 1] : names[0];
    $("bday-text").innerHTML = `${list} ${due.length > 1 ? "haben" : "hat"} Geburtstag. Die Geburtstags-Votes sind noch offen.`;
  }
  if (version !== _bdVersion) {
    if (_bdVersion !== null && _bd) loadBirthdays();
    _bdVersion = version;
  }
}

function renderBirthdays() {
  const d = _bd, s = d.settings;
  _bdPrefill = true;
  for (const [id, v] of [["bd-points", s.points], ["bd-window", s.window_days]]) {
    const el = $(id);
    if (el !== document.activeElement && String(el.value) !== String(v)) {
      el.value = v;
      el.dispatchEvent(new Event("input"));
    }
  }
  $("bd-announce").checked = s.announce !== false;
  $("bd-alert").checked = s.alert !== false;
  _bdPrefill = false;

  const people = d.people || [];
  setText("bd-total", people.length ? String(people.length) : "");
  const due = people.filter(p => p.state === "due").length;
  setText("bd-sub", due ? `${due === 1 ? "1 Geburtstag wartet" : `${due} Geburtstage warten`} auf die Votes.`
                        : "Offene Geburtstage stehen oben.");
  if (!people.length) {
    $("bd-list").innerHTML = '<div class="li-empty">Noch keine Geburtstage eingetragen.</div>';
    return;
  }
  const games = gameNames();
  $("bd-list").innerHTML = people.map(p => {
    const date = `${pad2(p.day)}.${pad2(p.month)}.`;
    let tag = "", sub = "", act = "";
    if (p.state === "due") {
      tag = p.today ? '<span class="li-tag bd-tag due">heute 🎂</span>' : '<span class="li-tag bd-tag due">Geburtstag</span>';
      sub = p.today ? `Hat heute Geburtstag · ${s.points} Votes offen`
        : `Geburtstag am ${fmtDay(p.occurrence)} · noch ${p.left === 0 ? "heute" : p.left === 1 ? "bis morgen" : `${p.left} Tage`} nachträglich möglich`;
      act = `<button class="small" data-act="give">🎂 ${fmtNum(s.points)} Votes vergeben</button>`;
    } else if (p.state === "claimed") {
      tag = '<span class="li-tag bd-tag done">gratuliert</span>';
      sub = `${fmtNum(p.claim.points)} Votes für „${p.claim.game}“`;
    } else {
      if (p.state === "soon") tag = `<span class="li-tag bd-tag soon">${fmtDays(p.days)}</span>`;
      sub = `Geburtstag am ${date} · ${fmtDays(p.days)}`;
    }
    const open = _bdGive === p.id && p.state === "due";
    const form = open ? `<div class="li-form">
        <div class="bd-give">
          <span class="unm-select"><select data-f="game" aria-label="Spiel"><option value="">Spiel wählen …</option>${games.map(g => `<option value="${esc(g)}">${esc(g)}</option>`).join("")}</select></span>
          <button class="small" data-act="give-ok">Gutschreiben</button>
          <button class="small ghost" data-act="give-cancel">Abbrechen</button>
        </div>
      </div>` : "";
    return `<div class="li bd-item ${p.state}${open ? " open" : ""}" data-id="${esc(p.id)}">
      <span class="li-lead date"><b>${pad2(p.day)}.</b><small>${MONTHS_SHORT[p.month - 1]}</small></span>
      <span class="li-main"><b>${esc(p.user)}${tag}</b><small title="${esc(sub)}">${esc(sub)}</small></span>
      <span class="li-act">${open ? "" : act}<button class="icon-btn danger-hover" data-act="del" title="Geburtstag löschen" aria-label="Geburtstag von ${esc(p.user)} löschen">${TH_ICON.x}</button></span>
      ${form}
    </div>`;
  }).join("");
}

async function birthdayAdd() {
  const user = $("bd-user").value.trim(), day = $("bd-day").value, month = $("bd-month").value;
  if (!user) return showMsg("msg-bd", "Bitte den Twitch-Namen eingeben.", "err");
  if (!day || !month) return showMsg("msg-bd", "Bitte Tag und Monat wählen.", "err");
  try {
    const existed = (_bd && _bd.people || []).some(p => p.user.toLowerCase() === user.replace(/^@/, "").toLowerCase());
    _bd = await api("/api/birthdays", "POST", { user, day: Number(day), month: Number(month) });
    showMsg("msg-bd", existed ? `Geburtstag von ${_bd.person.user} geändert.` : `${_bd.person.user} eingetragen (${pad2(day)}.${pad2(month)}.).`, "ok");
    $("bd-user").value = "";
    for (const id of ["bd-day", "bd-month"]) { $(id).value = ""; $(id).dispatchEvent(new Event("change")); }
    renderBirthdays();
  } catch (e) { showMsg("msg-bd", e.message, "err"); }
}

$("bd-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const item = btn.closest(".bd-item"), id = item.dataset.id;
  const p = (_bd.people || []).find(x => x.id === id);
  if (!p) return;
  const act = btn.dataset.act;
  if (act === "del") {
    if (!await askConfirm({ title: "Geburtstag löschen?", text: `${p.user} wird aus der Liste entfernt.`, ok: "Löschen", danger: true })) return;
    try { _bd = await api(`/api/birthdays/${encodeURIComponent(id)}`, "DELETE"); renderBirthdays(); }
    catch (e) { showMsg("msg-bd", e.message, "err"); }
  } else if (act === "give") {
    _bdGive = id;
    renderBirthdays();
  } else if (act === "give-cancel") {
    _bdGive = null;
    renderBirthdays();
  } else if (act === "give-ok") {
    const game = item.querySelector('select[data-f="game"]').value;
    if (!game) return showMsg("msg-bd", "Bitte das Spiel wählen, das sich das Geburtstagskind wünscht.", "err");
    btn.disabled = true;
    try {
      const r = await api(`/api/birthdays/${encodeURIComponent(id)}/give`, "POST", { game });
      _bd = r;
      _bdGive = null;
      showMsg("msg-bd", `🎂 ${r.points} Votes für „${r.game}“ gutgeschrieben (jetzt Platz #${r.rank}).`, "ok");
      renderBirthdays();
      loadStandings(true);
    } catch (e) { showMsg("msg-bd", e.message, "err"); btn.disabled = false; }
  }
});

let _bdSaveTimer = null;
$("bd-set").addEventListener("change", () => {
  if (_bdPrefill) return;
  clearTimeout(_bdSaveTimer);
  _bdSaveTimer = setTimeout(async () => {
    try {
      _bd = await api("/api/birthdays/settings", "POST", {
        points: Number($("bd-points").value), window_days: Number($("bd-window").value),
        announce: $("bd-announce").checked, alert: $("bd-alert").checked,
      });
      renderBirthdays();
      showMsg("msg-bd-set", "Gespeichert.", "ok");
    } catch (e) { showMsg("msg-bd-set", e.message, "err"); }
  }, 400);
});

async function birthdayTestAlert() {
  try { await api("/api/birthdays/test-alert", "POST"); toast("Test-Einblendung gesendet."); }
  catch (e) { showMsg("msg-bd-set", e.message, "err"); }
}

// =================== Weihnachten (Advent) ===================
let _adv = null;
let _advPrefill = false;

async function loadAdvent() {
  try { _adv = await api("/api/advent"); }
  catch (e) { return showMsg("msg-adv", e.message, "err"); }
  renderAdvent();
}

function renderAdvent() {
  const d = _adv;
  const reward = (d.rewards || [])[0] || null;
  const visible = reward ? reward.enabled : null;

  // Kopfzeile: Was gilt heute?
  let icon = "🎄", head = "", text = "", cls = "";
  if (!reward) {
    head = "Noch kein Weihnachtsvote angelegt";
    text = "Lege ihn unten auf Twitch an. Danach kümmert sich Tally um den Rest.";
    cls = "idle";
  } else if (d.auto) {
    if (d.open_now) {
      head = `Heute ist der ${d.today}. Advent`;
      text = `Der Weihnachtsvote ist freigeschaltet und zählt ${fmtNum(d.advents[d.today - 1].points)} Votes.`;
      cls = "live";
    } else if (d.next) {
      head = `Nächster: ${d.next.n}. Advent am ${fmtDay(d.next.date)}`;
      text = `${fmtDays(d.next.days).replace(/^./, c => c.toUpperCase())}. Bis dahin ist der Weihnachtsvote auf Twitch ausgeblendet.`;
    } else {
      head = "Die Adventszeit ist vorbei";
      text = "Der Weihnachtsvote bleibt bis zum nächsten Advent ausgeblendet.";
      cls = "idle";
    }
  } else {
    const pts = d.advents[d.current - 1].points;
    head = visible ? "Weihnachtsvote freigeschaltet" : "Weihnachtsvote ausgeblendet";
    text = visible ? `Von Hand freigeschaltet, zählt ${fmtNum(pts)} Votes (Wert vom ${d.current}. Advent).`
                   : "Die Automatik ist aus. Du schaltest ihn unten unter „Von Hand“ frei.";
    cls = visible ? "live" : "idle";
  }
  const twitchState = reward == null ? "" : visible == null ? '<span class="tag">Twitch: unbekannt</span>'
    : visible ? '<span class="tag refund">auf Twitch sichtbar</span>' : '<span class="tag">auf Twitch ausgeblendet</span>';
  $("adv-status").className = `adv-status ${cls}`;
  $("adv-status").innerHTML = `<span class="adv-ic" aria-hidden="true">${icon}</span>
    <span class="adv-st-text"><b>${esc(head)}</b><small>${esc(text)}</small></span>${twitchState}`;
  if (d.error) showMsg("msg-adv", d.error, "err");

  // Die vier Adventssonntage
  _advPrefill = true;
  // Solange ein Feld oder Plus/Minus der Karten den Fokus hat, nicht neu zeichnen
  const focused = !!(document.activeElement && document.activeElement.closest("#adv-grid"));
  if (!focused) {
    $("adv-grid").innerHTML = d.advents.map(a => {
      const state = a.state === "today" ? '<span class="adv-when today">heute</span>'
        : a.state === "past" ? '<span class="adv-when past">vorbei</span>'
        : `<span class="adv-when">${fmtDays(a.days)}</span>`;
      return `<div class="adv-card ${a.state}${a.active ? "" : " off"}">
        <div class="adv-top">
          <span class="adv-n">${a.n}. Advent</span>
          <input type="checkbox" role="switch" data-n="${a.n}" data-f="active"${a.active ? " checked" : ""}${d.auto ? "" : " disabled"} title="${d.auto ? "Diesen Advent freischalten" : "Nur mit Automatik: Von Hand schaltest du unten frei"}" aria-label="${a.n}. Advent freischalten">
        </div>
        <div class="adv-date">So, ${fmtDay(a.date)} ${state}</div>
        <label class="adv-pts-label" for="adv-pts-${a.n}">Votes</label>
        <input type="number" id="adv-pts-${a.n}" data-n="${a.n}" data-f="points" min="1" max="1000" value="${a.points}">
      </div>`;
    }).join("");
  }
  $("adv-auto").checked = !!d.auto;
  $("adv-announce").checked = d.announce !== false;
  _advPrefill = false;

  // Belohnung: anlegen oder Zustand zeigen
  const host = $("adv-reward");
  if (reward) {
    if (host.dataset.mode !== "linked") {
      host.dataset.mode = "linked";
      host.innerHTML = "";
    }
    const lim = (REWARD_LIMITS.find(l => l[0] === (reward.limit || "none")) || REWARD_LIMITS[0])[1];
    setText("adv-create-sub", "Mit Tally verknüpft. Kosten und Name änderst du auf Twitch.");
    host.innerHTML = `<div class="li no-lead">
        <span class="li-main"><b>${esc(reward.title)} ${rewardTag({ kind: "advent" })}</b><small>Einlösbar: ${esc(lim)}</small></span>
        <span class="li-act">${twitchState}</span>
      </div>`;
  } else if (host.dataset.mode !== "create") {
    host.dataset.mode = "create";
    setText("adv-create-sub", "Tally legt den Weihnachtsvote auf deinem Kanal an.");
    host.innerHTML = `<div class="wz-body"><div class="form-grid">
        <div><label class="first" for="adv-title">Name auf Twitch</label><input type="text" id="adv-title" maxlength="45" value="Weihnachtsvote"></div>
        <div><label class="first" for="adv-cost">Kosten (Kanalpunkte)</label><input type="number" id="adv-cost" value="1000" min="1" step="50"></div>
        <div class="span-2"><label class="first" for="adv-limit">Einlösbar</label><select id="adv-limit">${limitOptions("user_stream")}</select></div>
        <div class="form-actions span-2"><button type="button" id="adv-create">Auf Twitch anlegen</button></div>
      </div><div class="msg" id="msg-adv-create"></div></div>`;
    $("adv-create").addEventListener("click", adventCreate);
  }

  // Von Hand freischalten (nur ohne Automatik)
  const manual = !d.auto && !!reward;
  $("adv-manual-row").classList.toggle("hidden", !manual);
  if (manual) {
    setText("adv-manual-desc", visible
      ? "Zuschauer sehen den Weihnachtsvote gerade auf Twitch und können ihn einlösen."
      : `Blendet ihn auf Twitch ein. Er zählt dann die Votes des ${d.current}. Advents (${fmtNum(d.advents[d.current - 1].points)}).`);
    const b = $("adv-manual-btn");
    b.textContent = visible ? "Ausblenden" : "Jetzt freischalten";
    b.className = visible ? "small secondary" : "small";
    b.dataset.enable = visible ? "0" : "1";
  }
}

async function adventCreate() {
  const body = { title: $("adv-title").value.trim(), kind: "advent", cost: Number($("adv-cost").value) || 1000,
                 limit: $("adv-limit").value, prompt: ADVENT_REWARD_PROMPT };
  if (!body.title) return showMsg("msg-adv-create", "Name fehlt.", "err");
  $("adv-create").disabled = true;
  try {
    await api("/api/rewards/create", "POST", body);
    toast(`„${body.title}“ auf Twitch angelegt.`);
    await loadAdvent();
  } catch (e) { showMsg("msg-adv-create", e.message, "err"); $("adv-create").disabled = false; }
}

async function saveAdvent(extra = {}) {
  const cards = [1, 2, 3, 4];
  const body = {
    auto: $("adv-auto").checked, announce: $("adv-announce").checked,
    points: cards.map(n => Number(document.querySelector(`#adv-grid [data-f="points"][data-n="${n}"]`).value) || 1),
    active: cards.map(n => document.querySelector(`#adv-grid [data-f="active"][data-n="${n}"]`).checked),
    ...extra,
  };
  try {
    _adv = await api("/api/advent/settings", "POST", body);
    renderAdvent();
    showMsg("msg-adv", "Gespeichert.", "ok");
  } catch (e) { showMsg("msg-adv", e.message, "err"); }
}

let _advSaveTimer = null;
document.querySelector('.pane[data-pane="advent"]').addEventListener("change", (ev) => {
  if (_advPrefill || !ev.target.closest("#adv-grid, #adv-auto, #adv-announce")) return;
  // Karte sofort ein-/ausgrauen, gespeichert wird kurz danach
  const card = ev.target.closest(".adv-card");
  if (card && ev.target.dataset.f === "active") card.classList.toggle("off", !ev.target.checked);
  clearTimeout(_advSaveTimer);
  _advSaveTimer = setTimeout(() => saveAdvent(), 400);
});
// Nach dem Tippen in ein Punktefeld neu zeichnen (solange es den Fokus hat, bleibt die Karte stehen)
$("adv-grid").addEventListener("focusout", () => setTimeout(() => {
  if (_adv && !(document.activeElement && document.activeElement.closest("#adv-grid"))) renderAdvent();
}, 450));

$("adv-manual-btn").addEventListener("click", async (ev) => {
  const btn = ev.currentTarget, enabled = btn.dataset.enable === "1";
  btn.disabled = true;
  try {
    _adv = await api("/api/advent/enable", "POST", { enabled });
    renderAdvent();
    toast(enabled ? "Weihnachtsvote freigeschaltet." : "Weihnachtsvote ausgeblendet.");
  } catch (e) { showMsg("msg-adv", e.message, "err"); }
  btn.disabled = false;
});
