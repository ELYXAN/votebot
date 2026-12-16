// Votes → Belohnungen: alle Kanalpunkte-Belohnungen des Kanals verwalten.
// Von Tally angelegte lassen sich voll bearbeiten (Name, Kosten, Text, Grenze,
// an/aus, löschen). Alle anderen kann Tally nur mitzählen; ändern geht dort auf Twitch.
// app.js ruft rewardCenterViewChanged() beim Bereichswechsel und
// rewardCenterChanged() bei neuem Status.

let _rc = null;            // Antwort von /api/rewards/all
let _rcOpen = false;
let _rcFilter = "all";
let _rcEdit = null;        // ID der aufgeklappten Belohnung
let _rcLinkedKey = null;

function rewardCenterViewChanged(name, pane) {
  _rcOpen = name === "votes" && pane === "rewards";
  if (_rcOpen) loadRewardCenter();
}

function rewardCenterChanged(rewards) {
  // Verknüpfungen geändert (auch aus einem anderen Fenster): neu laden, solange nichts offen ist
  const key = JSON.stringify(rewards.map(r => [r.reward_id, r.kind, r.weight, r.title, r.foreign]));
  if (key === _rcLinkedKey) return;
  _rcLinkedKey = key;
  if (_rcOpen && !_rcEdit) loadRewardCenter();
}

async function loadRewardCenter() {
  try { _rc = await api("/api/rewards/all"); }
  catch (e) {
    setText("rc-sub", "");
    $("rc-list").innerHTML = `<div class="li-empty">Belohnungen konnten nicht von Twitch geladen werden: ${esc(e.message)}</div>`;
    return;
  }
  renderRewardCenter();
}

function rcKindLine(entry) {
  if (!entry) return "";
  return entry.kind === "vote" ? `Vote ×${entry.weight || 1}` : (REWARD_KIND_LABEL[entry.kind] || entry.kind);
}

function renderRewardCenter() {
  const d = _rc;
  if (d.login) $("rc-twitch").href = `https://dashboard.twitch.tv/u/${encodeURIComponent(d.login)}/viewer-rewards/channel-points/rewards`;
  const linked = d.rewards.filter(r => r.linked).length;
  setText("rc-count", d.rewards.length ? String(d.rewards.length) : "");
  setText("rc-sub", d.rewards.length
    ? `${linked} von ${d.rewards.length} zählen für Tally.`
    : "Auf deinem Kanal gibt es noch keine Belohnungen.");
  const foreignLinked = d.rewards.some(r => r.linked && !r.manageable);
  $("rc-push").classList.toggle("hidden", !(foreignLinked && d.running && !d.push));

  const rows = d.rewards.filter(r => _rcFilter === "all" || (_rcFilter === "linked") === !!r.linked);
  let html = rows.map(rcRow).join("");
  if (_rcFilter !== "other") html += (d.missing || []).map(m => `<div class="li rc-row missing" data-id="${esc(m.reward_id)}">
      <span class="li-lead rc-dot" aria-hidden="true"></span>
      <span class="li-main"><b>${esc(m.title || "?")} ${rewardTag(m)}</b><small>Gibt es auf Twitch nicht mehr. Trenn sie von Tally, damit sie hier verschwindet.</small></span>
      <span class="li-act"><button class="small ghost" data-act="unlink">Trennen</button></span>
    </div>`).join("");
  $("rc-list").innerHTML = html || `<div class="li-empty">${_rcFilter === "linked" ? "Noch zählt keine Belohnung für Tally. Wähl unter „Alle“ eine aus oder leg unten eine neue an." : "Keine Belohnung in dieser Ansicht."}</div>`;
}

function rcRow(r) {
  const e = r.linked, open = _rcEdit === r.id;
  const bits = [`${fmtNum(r.cost)} Punkte`];
  if (e) bits.push(rcKindLine(e));
  const lim = limitText(r.limit, true);
  if (lim !== "unbegrenzt") bits.push(lim);
  if (r.paused) bits.push("pausiert");
  if (!r.enabled) bits.push("ausgeschaltet");
  if (e && !r.manageable) bits.push("nur mitgezählt, keine Erstattung");
  if (!e && !r.input) bits.push("ohne Texteingabe");
  const origin = r.manageable
    ? '<span class="rc-origin tally" title="Mit Tally angelegt: lässt sich hier voll bearbeiten">Tally</span>'
    : '<span class="rc-origin" title="Von Hand oder mit einer anderen App angelegt: ändern und löschen nur auf Twitch">Twitch</span>';
  const state = e ? '<span class="li-pill ok">zählt</span>' : "";
  const toggle = r.manageable
    ? `<input type="checkbox" role="switch" data-act="toggle"${r.enabled ? " checked" : ""} title="${r.enabled ? "Auf Twitch sichtbar" : "Auf Twitch ausgeschaltet"}" aria-label="${esc(r.title)} auf Twitch an oder aus">`
    : "";
  const mainBtn = e
    ? `<button class="small secondary" data-act="edit" aria-expanded="${open}">${open ? "Schließen" : "Bearbeiten"}</button>`
    : `<button class="small ghost" data-act="edit" aria-expanded="${open}">${open ? "Schließen" : "Für Tally zählen"}</button>`;
  return `<div class="li rc-row${open ? " open" : ""}${e ? " linked" : ""}${r.enabled ? "" : " off"}" data-id="${esc(r.id)}">
      <span class="li-lead rc-dot" style="${r.color ? `background:${esc(r.color)}` : ""}" aria-hidden="true"></span>
      <span class="li-main"><b>${esc(r.title)} ${origin}</b><small>${esc(bits.join(" · "))}</small></span>
      <span class="li-act">${state}${toggle}${mainBtn}</span>
    </div>${open ? rcEditForm(r) : ""}`;
}

function rcEditForm(r) {
  const e = r.linked, id = `rce-${r.id}`;
  const kind = e ? e.kind : "vote";
  const twitchPart = r.manageable ? `
      <div><label class="first" for="${id}-title">Name auf Twitch</label><input type="text" id="${id}-title" maxlength="45" value="${esc(r.title)}"></div>
      <div><label class="first" for="${id}-cost">Kosten (Kanalpunkte)</label><input type="number" id="${id}-cost" min="1" step="50" value="${r.cost}"></div>
      <div class="span-2"><label class="first" for="${id}-prompt">Text für Zuschauer</label><input type="text" id="${id}-prompt" maxlength="200" value="${esc(r.prompt || "")}" placeholder="z. B. Spielname eingeben"></div>
      ${limitInputs(`${id}-limit`, r.limit)}` : `
      <p class="pane-desc span-2 rc-foreign-note">Diese Belohnung stammt nicht von Tally. Name, Kosten, Grenzen und Löschen gehen nur auf <a href="${esc($("rc-twitch").href)}" target="_blank" rel="noopener">Twitch</a>. Tally kann sie mitzählen, aber Einlösungen nicht abhaken und bei Tippfehlern keine Punkte erstatten.</p>`;
  const noInput = !r.input ? `<p class="pane-desc span-2 rc-warn">Diese Belohnung fragt keinen Text ab. Für einen Vote muss der Zuschauer aber ein Spiel eintippen. ${r.manageable ? "Tally schaltet die Texteingabe beim Speichern ein." : "Schalte auf Twitch „Zuschauer muss Text eingeben“ ein."}</p>` : "";
  return `<div class="rc-edit" data-for="${esc(r.id)}">
    <div class="form-grid">
      ${twitchPart}
      <div><label class="first" for="${id}-kind">Zählt in Tally als</label>
        <select id="${id}-kind">${REWARD_KIND_OPTIONS.map(([v, l]) => `<option value="${v}"${v === kind ? " selected" : ""}>${l}</option>`).join("")}</select></div>
      <div id="${id}-wwrap"${kind === "vote" ? "" : " hidden"}><label class="first" for="${id}-weight">Gewicht (zählt als … Votes)</label><input type="number" id="${id}-weight" min="1" value="${(e && e.weight) || 1}"></div>
      ${noInput}
    </div>
    <div class="form-actions rc-actions">
      <button data-act="save">${e ? "Speichern" : "Für Tally zählen"}</button>
      ${e ? '<button class="ghost" data-act="unlink" title="Tally zählt sie nicht mehr, auf Twitch bleibt sie bestehen">Nicht mehr zählen</button>' : ""}
      <span class="grow"></span>
      ${r.manageable ? '<button class="ghost danger-hover" data-act="delete">Auf Twitch löschen</button>' : ""}
    </div>
  </div>`;
}

$("rc-filter").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-f]");
  if (!b) return;
  _rcFilter = b.dataset.f;
  $("rc-filter").querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
  if (_rc) renderRewardCenter();
});

$("rc-list").addEventListener("change", async (ev) => {
  const el = ev.target;
  if (el.matches('select[id$="-kind"]')) {
    const wrap = document.getElementById(el.id.replace(/-kind$/, "-wwrap"));
    if (wrap) wrap.hidden = el.value !== "vote";
    return;
  }
  if (el.dataset.act !== "toggle") return;
  const id = el.closest("[data-id]").dataset.id;
  try {
    await api(`/api/rewards/${encodeURIComponent(id)}/edit`, "POST", { enabled: el.checked });
    toast(el.checked ? "Belohnung auf Twitch eingeschaltet." : "Belohnung auf Twitch ausgeschaltet.");
    await loadRewardCenter();
  } catch (e) { el.checked = !el.checked; showMsg("msg-rc", e.message, "err"); }
});

$("rc-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const id = btn.closest("[data-id], [data-for]").dataset.id || btn.closest("[data-for]").dataset.for;
  const r = (_rc.rewards || []).find(x => x.id === id);
  const act = btn.dataset.act;
  if (act === "edit") { _rcEdit = _rcEdit === id ? null : id; renderRewardCenter(); return; }
  if (act === "unlink") return rcUnlink(id, r ? r.title : "");
  if (act === "delete") return rcDelete(r);
  if (act === "save") return rcSave(r, btn);
});

async function rcSave(r, btn) {
  const id = `rce-${r.id}`, val = (k) => document.getElementById(`${id}-${k}`);
  const kind = val("kind").value;
  const tally = { kind };
  if (kind === "vote") tally.weight = Number(val("weight").value) || 1;
  const tw = {};
  if (r.manageable) {
    const title = val("title").value.trim(), cost = Number(val("cost").value), prompt = val("prompt").value.trim();
    const limit = readLimit(`${id}-limit`), cur = normLimit(r.limit);
    if (title !== r.title) tw.title = title;
    if (cost !== r.cost) tw.cost = cost;
    if (prompt !== (r.prompt || "")) tw.prompt = prompt;
    if (limit.stream !== cur.stream || limit.user !== cur.user) tw.limit = limit;
    if (!r.input) tw.require_input = true;     // ohne Texteingabe kann niemand ein Spiel nennen
  }
  btn.disabled = true;
  try {
    if (!r.linked) {
      if (Object.keys(tw).length) await api(`/api/rewards/${encodeURIComponent(r.id)}/edit`, "POST", tw);
      await api("/api/rewards/link", "POST", { reward_id: r.id, ...tally });
      toast(r.manageable ? `„${r.title}“ zählt jetzt für Tally.` : `„${r.title}“ zählt jetzt für Tally (nur mitgezählt, ohne Erstattung).`);
    } else {
      await api(`/api/rewards/${encodeURIComponent(r.id)}/edit`, "POST", { ...tw, ...tally });
      toast("Gespeichert.");
    }
    _rcEdit = null;
    await loadRewardCenter();
  } catch (e) { showMsg("msg-rc", e.message, "err"); }
  btn.disabled = false;
}

async function rcUnlink(id, title) {
  if (!await askConfirm({ title: `„${title || "Belohnung"}“ nicht mehr zählen?`,
    text: "Tally verarbeitet Einlösungen dieser Belohnung dann nicht mehr. Auf Twitch bleibt sie unverändert bestehen.",
    ok: "Nicht mehr zählen" })) return;
  try {
    await api(`/api/rewards/${encodeURIComponent(id)}`, "DELETE");
    _rcEdit = null;
    toast("Belohnung von Tally getrennt.");
    await loadRewardCenter();
  } catch (e) { showMsg("msg-rc", e.message, "err"); }
}

async function rcDelete(r) {
  if (!await askConfirm({ title: `„${r.title}“ auf Twitch löschen?`,
    text: "Die Belohnung verschwindet von deinem Kanal. Noch offene Einlösungen erstattet Twitch automatisch. Das lässt sich nicht rückgängig machen.",
    ok: "Löschen", danger: true })) return;
  try {
    const res = await api(`/api/rewards/${encodeURIComponent(r.id)}?delete_on_twitch=true`, "DELETE");
    if (res && res.warning) showMsg("msg-rc", res.warning, "err");
    else toast(`„${r.title}“ gelöscht.`);
    _rcEdit = null;
    await loadRewardCenter();
  } catch (e) { showMsg("msg-rc", e.message, "err"); }
}
