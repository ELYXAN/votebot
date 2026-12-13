// PSN-Community: verknüpfte Zuschauer, Chat-Befehle, Live-Ansagen.
// Wird vor app.js geladen; app.js ruft communityViewChanged() beim Bereichswechsel.

let _pc = null;
let _pcTimer = null;
let _pcAll = false;
let _pcSaveTimer = null;
const PC_LIST_MAX = 30;
const PC_X = '<svg class="ic" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg>';
const PC_REFRESH = '<svg class="ic" viewBox="0 0 24 24"><path d="M20 11a8 8 0 0 0-14.3-4.9L4 8M4 4v4h4M4 13a8 8 0 0 0 14.3 4.9L20 16M20 20v-4h-4"/></svg>';

const pcFmt = (n) => Number(n || 0).toLocaleString("de-DE");

function pcAgo(ts) {
  if (!ts) return "noch nie";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "gerade eben";
  if (s < 3600) return `vor ${Math.floor(s / 60)} Min.`;
  if (s < 86400) return `vor ${Math.floor(s / 3600)} Std.`;
  const d = Math.floor(s / 86400);
  return d === 1 ? "gestern" : `vor ${d} Tagen`;
}

async function loadCommunity() {
  try { _pc = await api("/api/community"); } catch (e) { return; }
  renderCommunity();
}

function communityViewChanged(name) {
  clearInterval(_pcTimer);
  _pcTimer = setInterval(loadCommunity, name === "community" ? 5000 : 30000);
  if (name === "community") loadCommunity();
}

function pcFill(id, value) {
  const el = $(id);
  if (el && el !== document.activeElement && String(el.value) !== String(value)) el.value = value;
}

function renderCommunity() {
  const d = _pc;
  if (!d) return;
  const s = d.settings;
  $("nav-community").classList.toggle("hidden", !d.live.wanted);
  const en = $("pc-enabled");
  if (en !== document.activeElement) en.checked = !!s.enabled;
  setText("pc-enabled-txt", s.enabled ? "Eingeschaltet" : "Ausgeschaltet");
  $("pc-nopsn").classList.toggle("hidden", d.psn_linked);
  setText("pc-count", d.links.length ? String(d.links.length) : "");
  setText("pc-total", d.links.length ? `${pcFmt(d.links.length)} Zuschauer` : "");

  // Befehle + Live-Einstellungen
  document.querySelectorAll("#pc-cmd-set [data-cmd]").forEach(el => { el.checked = s.commands[el.dataset.cmd] !== false; });
  pcFill("pc-cooldown", s.cooldown);
  $("pc-live-plat").checked = !!s.live_platinum;
  $("pc-live-ms").checked = !!s.live_milestones;
  pcFill("pc-interval", s.live_interval);
  pcFill("pc-active", s.active_minutes);
  pcFill("pc-max", s.max_users);

  renderCommunityList(d);
  renderCommunitySide(d);
  renderCommunityLive(d);
}

function renderCommunityList(d) {
  const q = $("pc-search").value.trim().toLowerCase();
  let rows = d.links.filter(l => !q || l.twitch.toLowerCase().includes(q) || l.online_id.toLowerCase().includes(q));
  const active = d.active;
  setText("pc-sub", d.links.length
    ? (active ? `${active === 1 ? "1 verknüpfter Zuschauer ist" : `${active} verknüpfte Zuschauer sind`} gerade im Chat aktiv.`
              : "Gerade ist niemand davon im Chat aktiv.")
    : "Zuschauer verknüpfen sich selbst im Chat mit !psn link DeinPSNName.");
  if (!d.links.length) {
    $("pc-list").innerHTML = '<div class="li-empty">Noch hat sich niemand verknüpft. Sobald du die Community einschaltest, geht das im Chat mit <code>!psn link DeinPSNName</code>.</div>';
    return;
  }
  if (!rows.length) {
    $("pc-list").innerHTML = '<div class="li-empty">Niemand passt zur Suche.</div>';
    return;
  }
  const total = rows.length;
  if (!_pcAll && !q) rows = rows.slice(0, PC_LIST_MAX);
  $("pc-list").innerHTML = rows.map(l => {
    const st = l.stats;
    const lead = st ? `<span class="li-lead pc-plat" title="Platins">🏆<small>${pcFmt(st.platinum)}</small></span>`
                    : '<span class="li-lead">?</span>';
    const tag = l.active ? '<span class="li-tag pc-tag">im Chat</span>' : "";
    const sub = st ? `PSN: ${l.online_id} · Level ${pcFmt(st.level)} · ${pcFmt(st.total)} Trophäen · geprüft ${pcAgo(l.checked_at)}`
                   : `PSN: ${l.online_id} · noch nicht abgefragt`;
    return `<div class="li" data-uid="${esc(l.uid)}">
      ${lead}
      <span class="li-main"><b>${esc(l.twitch || l.online_id)}${tag}</b><small title="${esc(sub)}">${esc(sub)}</small></span>
      <span class="li-act">
        <button class="icon-btn" data-act="refresh" title="Jetzt neu abfragen" aria-label="${esc(l.twitch)} neu abfragen">${PC_REFRESH}</button>
        <button class="icon-btn danger-hover" data-act="unlink" title="Verknüpfung lösen" aria-label="Verknüpfung von ${esc(l.twitch)} lösen">${PC_X}</button>
      </span>
    </div>`;
  }).join("") + (total > PC_LIST_MAX && !q
    ? `<button type="button" class="li-more" data-act="more">${_pcAll ? "Weniger anzeigen" : `Alle ${pcFmt(total)} anzeigen`}</button>` : "");
}

function renderCommunitySide(d) {
  $("pc-events").innerHTML = d.events.length
    ? d.events.slice(0, 8).map(e => `<div class="li pc-event"><span class="li-lead">${e.text.startsWith("🏆") ? "🏆" : e.text.startsWith("⭐") ? "⭐" : "🎉"}</span>
        <span class="li-main"><b title="${esc(e.text)}">${esc(e.text.replace(/^\S+\s/, ""))}</b><small>${pcAgo(e.ts)}</small></span><span></span></div>`).join("")
    : '<div class="li-empty">Noch keine Ansagen in dieser Sitzung.</div>';
  const b = d.budget;
  const limit = b.max - b.reserve;
  $("pc-bar-used").style.width = Math.min(100, b.used / b.max * 100) + "%";
  $("pc-bar-reserve").style.width = (b.reserve / b.max * 100) + "%";
  setText("pc-budget-sub", `${pcFmt(b.used)} von ${pcFmt(b.max)} in den letzten 15 Minuten`);
  setText("pc-budget-txt", b.paused_for
    ? `PSN hat gebremst. Tally pausiert noch ${Math.ceil(b.paused_for / 60)} Min.`
    : `Die Community nutzt höchstens ${pcFmt(limit)} davon. Die letzten ${pcFmt(b.reserve)} (gestreift) bleiben immer für deinen Trophy-Tracker frei.`);
}

function renderCommunityLive(d) {
  const l = d.live, s = d.settings;
  let state, kind;
  if (!s.enabled) { state = "Die PSN-Community ist ausgeschaltet."; kind = "off"; }
  else if (!s.live_platinum && !s.live_milestones) { state = "Live-Ansagen sind ausgeschaltet."; kind = "off"; }
  else if (!l.bot_running) { state = "Wartet: Der Bot läuft gerade nicht."; kind = "wait"; }
  else if (!l.stream_live) { state = "Wartet: Du bist gerade nicht live."; kind = "wait"; }
  else {
    state = `Aktiv · ${d.active === 1 ? "1 Zuschauer" : `${d.active} Zuschauer`} im Chat`;
    if (l.last_round) state += ` · letzte Runde ${pcAgo(l.last_round)} (${l.info})`;
    kind = "on";
  }
  const el = $("pc-live-state");
  el.className = `pc-live-state surface ${kind}`;
  el.innerHTML = `<span class="pc-dot"></span><span>${esc(state)}</span>`;
}

async function communitySave(patch, msgId) {
  try {
    _pc = await api("/api/community/settings", "POST", patch);
    if (msgId) showMsg(msgId, "Gespeichert.", "ok");
    renderCommunity();
  } catch (e) {
    if (msgId) showMsg(msgId, e.message, "err"); else showAlert(e.message);
  }
}

$("pc-enabled").addEventListener("change", async (ev) => {
  await communitySave({ enabled: ev.target.checked });
  toast(ev.target.checked ? "PSN-Community eingeschaltet." : "PSN-Community ausgeschaltet.");
});

$("pc-cmd-set").addEventListener("change", (ev) => {
  const el = ev.target.closest("[data-cmd]");
  if (el) communitySave({ commands: { [el.dataset.cmd]: el.checked } }, "msg-pc-cmd");
});

function pcDebounced(patchFn, msgId) {
  clearTimeout(_pcSaveTimer);
  _pcSaveTimer = setTimeout(() => communitySave(patchFn(), msgId), 500);
}

$("pc-cd-set").addEventListener("input", () => pcDebounced(() => ({ cooldown: $("pc-cooldown").value }), "msg-pc-cmd"));

$("pc-live-set").addEventListener("change", (ev) => {
  if (ev.target.type === "checkbox") {
    communitySave({ live_platinum: $("pc-live-plat").checked, live_milestones: $("pc-live-ms").checked }, "msg-pc-live");
  }
});
$("pc-live-set").addEventListener("input", (ev) => {
  if (ev.target.type !== "number") return;
  pcDebounced(() => ({ live_interval: $("pc-interval").value, active_minutes: $("pc-active").value,
                       max_users: $("pc-max").value }), "msg-pc-live");
});

$("pc-search").addEventListener("input", () => { if (_pc) renderCommunityList(_pc); });

$("pc-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-act]");
  if (!btn) return;
  if (btn.dataset.act === "more") { _pcAll = !_pcAll; renderCommunityList(_pc); return; }
  const uid = btn.closest("[data-uid]").dataset.uid;
  const link = _pc.links.find(l => l.uid === uid);
  if (btn.dataset.act === "unlink") {
    const ok = await askConfirm({ title: "Verknüpfung lösen?", text: `${link.twitch} (PSN: ${link.online_id}) kann sich danach im Chat neu verknüpfen.`, ok: "Lösen", danger: true });
    if (!ok) return;
    try { _pc = await api(`/api/community/links/${encodeURIComponent(uid)}`, "DELETE"); renderCommunity(); toast("Verknüpfung gelöst."); }
    catch (e) { showAlert(e.message); }
  } else if (btn.dataset.act === "refresh") {
    btn.disabled = true;
    try { _pc = await api(`/api/community/refresh/${encodeURIComponent(uid)}`, "POST"); renderCommunity(); showMsg("msg-pc", `${link.twitch} neu abgefragt.`, "ok"); }
    catch (e) { showMsg("msg-pc", e.message, "err"); }
    btn.disabled = false;
  }
});
