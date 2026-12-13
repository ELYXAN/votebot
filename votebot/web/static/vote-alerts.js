// Votes → OBS-Einblendung: allgemeine Einstellungen, Farbe/Seltenheit je Belohnung, Test.
// Wird vor app.js geladen; app.js ruft voteAlertsViewChanged() beim Bereichswechsel.

let _va = null;
let _vaPrefill = false;
let _vaTimer = null;

function voteOverlayUrl() { return `${location.origin}/overlay/votes`; }
function copyVoteOverlayUrl() {
  navigator.clipboard.writeText(voteOverlayUrl()).then(() => toast("Adresse kopiert.")).catch(() => {});
}

function voteAlertsViewChanged(name, pane) {
  const on = name === "votes" && pane === "alerts";
  const frame = $("va-frame");
  if (on) {
    loadVoteAlerts();
    if (!frame.getAttribute("src")) frame.src = "/overlay/votes?mute=1";   // Ton kommt vom Dashboard
  } else if (frame) {
    frame.removeAttribute("src");
  }
  if (frame) watchOverlayFrame(frame, on);
}

async function loadVoteAlerts() {
  try { _va = await api("/api/vote-alerts"); }
  catch (e) { return showMsg("msg-va", e.message, "err"); }
  renderVoteAlerts();
}

function renderVoteAlerts() {
  const d = _va;
  setText("va-url", voteOverlayUrl());
  const s = d.settings;
  _vaPrefill = true;
  $("va-enabled").checked = !!s.enabled;
  $("va-sound").checked = s.sound !== false;
  for (const [id, v] of [["va-volume", s.volume], ["va-seconds", s.seconds], ["va-scale", s.scale]]) {
    const el = $(id);
    if (el !== document.activeElement && String(el.value) !== String(v)) {
      el.value = v;
      el.dispatchEvent(new Event("input"));
    }
  }
  _vaPrefill = false;

  const rar = d.rarities;
  const rarColor = Object.fromEntries(rar.map(r => [r.key, r.color]));
  const row = (r) => {
    const a = r.alert;
    const auto = a.rarity === "auto";
    const color = a.color || (auto ? "#308fff" : rarColor[a.rarity]);
    const opts = (r.kind === "random" ? [`<option value="auto"${auto ? " selected" : ""}>Nach Würfelergebnis</option>`] : [])
      .concat(rar.map(x => `<option value="${x.key}"${x.key === a.rarity ? " selected" : ""}>${esc(x.label)}</option>`)).join("");
    const desc = r.kind === "random" ? "Random Vote · zufällige Punkte"
      : r.kind === "advent" ? "Weihnachtsvote · Votes je Advent"
      : r.kind === "trophy_hour" ? "Trophy Hour · Einblendung bei jeder Buchung"
      : r.kind === "suggest_short" || r.kind === "suggest_long" ? "Spielvorschlag · Einblendung, sobald der Vorschlag eingeht"
      : `Vote · ${r.weight} Punkt${r.weight === 1 ? "" : "e"}`;
    return `<div class="va-row${a.enabled ? "" : " off"}" data-id="${esc(r.reward_id)}">
      <label class="va-swatch${auto && !a.color ? " va-auto" : ""}" style="--c:${esc(color)}" title="Farbe wählen">
        <input type="color" value="${esc(color)}" data-f="color" aria-label="Farbe für ${esc(r.title)}">
      </label>
      <span class="va-main"><b>${esc(r.title)}</b><small>${esc(desc)}${a.color ? "" : auto ? " · Farbe folgt dem Wurf" : " · Farbe der Seltenheit"}</small></span>
      <span class="va-ctrl">
        <span class="va-sel"><select data-f="rarity" aria-label="Seltenheit">${opts}</select></span>
        <button class="icon-btn${a.color ? "" : " va-hide"}" data-act="reset" title="Eigene Farbe entfernen" aria-label="Eigene Farbe entfernen"${a.color ? "" : ' tabindex="-1"'}>${TH_ICON.undo}</button>
        <input type="checkbox" role="switch" data-f="enabled"${a.enabled ? " checked" : ""} title="Einblendung für diese Belohnung" aria-label="Einblendung an">
        <button class="small secondary" data-act="test">Test</button>
      </span>
    </div>`;
  };
  // Kategorien: Votes (nach Punkten, Random Vote zuletzt), Trophy Hour, Spielvorschläge (kurz vor lang)
  const order = (r) => r.kind === "vote" ? Number(r.weight) || 1 : r.kind === "random" ? 1e6 : r.kind === "advent" ? 2e6 : r.kind === "suggest_short" ? 0 : 1;
  const groups = [
    ["Votes", "vote-ic", d.rewards.filter(r => r.kind === "vote" || r.kind === "random" || r.kind === "advent")],
    ["Trophy Hour", "th-ic", d.rewards.filter(r => r.kind === "trophy_hour")],
    ["Spielvorschläge", "sug-ic", d.rewards.filter(r => r.kind === "suggest_short" || r.kind === "suggest_long")],
  ].filter(([, , list]) => list.length);
  $("va-rewards").innerHTML = groups.length ? groups.map(([title, , list]) => `
    <section class="panel va-group">
      <header class="panel-head"><div><h3>${title}</h3></div><span class="panel-count">${list.length}</span></header>
      <div class="va-group-body">${list.slice().sort((a, b) => order(a) - order(b)).map(row).join("")}</div>
    </section>`).join("")
    : '<div class="surface"><div class="li-empty">Noch keine passende Belohnung angelegt. Das geht unter <a href="#settings/rewards">Einstellungen → Belohnungen</a>.</div></div>';
}

// Alle Einblendungen nacheinander zeigen (in Kategorie-Reihenfolge)
async function voteAlertsTestAll() {
  const btn = $("va-test-all");
  const ids = [...document.querySelectorAll("#va-rewards .va-row")].map(el => el.dataset.id);
  if (!ids.length) return;
  btn.disabled = true;
  try {
    for (const id of ids) {
      const r = await api("/api/vote-alerts/test", "POST", { reward_id: id });
      if (r.event && $("va-sound").checked) setTimeout(() => TallySounds.play(r.event.rarity, Number($("va-volume").value) || 70), 0);
      // so lange wie eine Einblendung im Overlay dauert (Einfahren + Anzeige + Ausblenden)
      const secs = Math.max(3, Math.min(20, Number($("va-seconds").value) || 6)) * (r.event?.rarity === "legendary" ? 1.4 : 1);
      await new Promise(res => setTimeout(res, (secs + 1.4) * 1000));
    }
  } catch (e) { showAlert(e.message); }
  btn.disabled = false;
}

// Allgemeine Einstellungen speichern sich beim Ändern.
$("va-set").addEventListener("change", () => {
  if (_vaPrefill) return;
  clearTimeout(_vaTimer);
  _vaTimer = setTimeout(async () => {
    try {
      await api("/api/vote-alerts/settings", "POST", {
        enabled: $("va-enabled").checked, sound: $("va-sound").checked,
        volume: $("va-volume").value, seconds: $("va-seconds").value, scale: $("va-scale").value,
      });
      showMsg("msg-va", "", "info");
    } catch (e) { showMsg("msg-va", e.message, "err"); }
    loadVoteAlerts();
  }, 350);
});

async function saveRewardAlert(id, patch) {
  try {
    await api(`/api/rewards/${encodeURIComponent(id)}/alert`, "POST", patch);
  } catch (e) { showMsg("msg-va", e.message, "err"); }
  await loadVoteAlerts();
}

$("va-rewards").addEventListener("input", (ev) => {
  // Farbe live am Farbfeld zeigen, gespeichert wird bei „change“.
  if (ev.target.dataset.f === "color") ev.target.closest(".va-swatch").style.setProperty("--c", ev.target.value);
});
$("va-rewards").addEventListener("change", (ev) => {
  const f = ev.target.dataset.f;
  const row = ev.target.closest(".va-row");
  if (!f || !row) return;
  const value = f === "enabled" ? ev.target.checked : ev.target.value;
  saveRewardAlert(row.dataset.id, { [f]: value });
});

$("va-rewards").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const id = btn.closest(".va-row").dataset.id;
  if (btn.dataset.act === "reset") return saveRewardAlert(id, { color: "" });
  btn.disabled = true;
  try {
    const r = await api("/api/vote-alerts/test", "POST", { reward_id: id });
    if (r.event && $("va-sound").checked) TallySounds.play(r.event.rarity, Number($("va-volume").value) || 70);
  } catch (e) { showAlert(e.message); }
  setTimeout(() => { btn.disabled = false; }, 800);
});
