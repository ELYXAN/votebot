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
let _pcCatalogKey = "";

// Ausführlichere Texte für die ersten Befehle; alle anderen kommen aus der Hilfe des Servers.
const PC_DESC = {
  psn: "Kurzübersicht: Level, Trophäen, Platins. Mit <code>!psn link Name</code> verknüpfen Zuschauer ihr Konto, mit <code>!psn unlink</code> lösen sie es.",
  stats: "Ganzes Profil: Level und Fortschritt, Trophäen je Typ, Zahl der Spiele, Ø-Completion, Spiele auf 100 %.",
  plat: "Anzahl der Platins und die letzte Platin mit Datum und Seltenheit.",
  fortschritt: "Fortschritt im Spiel, das du gerade spielst (aus dem Trophy-Tracker), oder <code>!fortschritt Spiel</code>.",
  letzte: "Die drei zuletzt verdienten Trophäen mit Seltenheit. Kostet die meisten Anfragen (bis zu 6).",
  meilenstein: "Was bis zur nächsten Platin-Marke, Trophäen-Marke und zum nächsten Level fehlt.",
  vergleich: "Stellt zwei Profile nebeneinander.",
  seltenheit: "Durchschnittliche Seltenheit aller Trophäen eines Spiels (Anteil der PSN-Spieler, die sie haben), dazu Hauptspiel, Platin und seltenste Trophäe. Ohne Spiel: das Spiel im Trophy-Tracker.",
  dauer: "Echte Platin-Zeiten aus deiner Community: Mittelwert, schnellste und längste Platin im Spiel, gemessen von der ersten Trophäe bis zur Platin (Kalenderzeit, keine Spielstunden). Ohne Spiel: das Spiel im Trophy-Tracker. Kostet keine PSN-Anfrage.",
  fastfertig: "Die fünf Spiele, in denen am wenigsten Trophäen zur Platin fehlen. Bei Spielen mit DLC zählt nur das Hauptspiel.",
};

function renderCommunityCommands(d) {
  const box = $("pc-cmd-set");
  const key = JSON.stringify(d.catalog.map(g => g.commands.map(c => c.name)));
  if (key !== _pcCatalogKey) {
    _pcCatalogKey = key;
    const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
    box.innerHTML = d.catalog.map((g, i) => `<h3 class="sec-title${i ? "" : " first"}">${esc(g.group)}</h3>
      <div class="set-list">${g.commands.map(c => {
        const desc = PC_DESC[c.name] || esc(cap(c.text));
        const pill = c.cost === "archive" ? ' <span class="li-pill pc-cost" title="Braucht das Trophäen-Archiv: nur für verknüpfte Zuschauer">Archiv</span>'
          : c.cost === "free" ? ' <span class="li-pill pc-cost free" title="Rechnet mit gespeicherten Daten">ohne Anfrage</span>' : "";
        return `<label class="set-row">
          <span class="sr-text"><span class="sr-label"><code>${esc(c.name === "psn" ? "!psn" : c.usage)}</code>${pill}</span><span class="sr-desc">${desc}</span></span>
          <span class="sr-ctrl"><input type="checkbox" role="switch" data-cmd="${esc(c.name)}" aria-label="${esc(c.usage.split(" ")[0])} erlauben"></span>
        </label>`;
      }).join("")}</div>`).join("");
  }
  box.querySelectorAll("[data-cmd]").forEach(el => { el.checked = d.settings.commands[el.dataset.cmd] !== false; });
}

function pcEta(min) {
  // Grobe Restzeit: unter 90 Minuten in Minuten, sonst in ganzen Stunden.
  if (min < 90) return `noch ~${min} Min.`;
  const h = Math.round(min / 60);
  return `noch ~${h} Std.`;
}

function pcArchiveTag(a) {
  // Nur zeigen, solange etwas fehlt; ein fertiges Archiv braucht kein Etikett.
  if (!a) return "";
  let txt, tip;
  if (a.error) { txt = "Archiv: " + a.error; tip = "Die Trophäen sind nicht öffentlich. Tally versucht es später erneut."; }
  else if (!a.titles_at) { txt = "Archiv wartet"; tip = "Tally lädt die Trophäen-Historie bald im Hintergrund."; }
  else if (a.done >= a.games) return "";
  else if (a.plats_done < a.plats) { txt = `Archiv ${Math.floor(a.done / a.games * 100)} %`; tip = `Lädt Platin-Spiele: ${pcFmt(a.plats_done)} von ${pcFmt(a.plats)}`; }
  else { txt = `Archiv ${Math.floor(a.done / a.games * 100)} %`; tip = `${pcFmt(a.done)} von ${pcFmt(a.games)} Spielen geladen, alle Platins sind da`; }
  if (a.eta && !a.error && a.titles_at) {
    txt += ` · ${pcEta(a.eta)}`;
    tip += `. Fertig in ${pcEta(a.eta)} (geschätzt, Zuschauer werden der Reihe nach geladen).`;
  }
  return `<span class="li-tag pc-arc-tag" title="${esc(tip)}">${esc(txt)}</span>`;
}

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

const pcOverlayUrl = () => `${TALLY_LOCAL}/overlay/community`;

function communityViewChanged(name, pane) {
  const live = name === "community" && pane === "live";
  const frame = $("pc-ov-frame");
  if (!live) frame.removeAttribute("src");
  else if (!frame.getAttribute("src")) frame.src = "/overlay/community?mute=1";   // Ton kommt vom Dashboard
  watchOverlayFrame(frame, live);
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
  setText("pc-total", "");   // die Zahl steht schon im Tab „Zuschauer“

  // Befehle + Live-Einstellungen
  renderCommunityCommands(d);
  pcFill("pc-cooldown", s.cooldown);
  $("pc-live-plat").checked = !!s.live_platinum;
  $("pc-live-ms").checked = !!s.live_milestones;
  pcFill("pc-interval", s.live_interval);
  pcFill("pc-active", s.active_minutes);
  pcFill("pc-max", s.max_users);
  $("pc-ov-enabled").checked = !!s.overlay.enabled;
  $("pc-ov-sound").checked = !!s.overlay.sound;
  for (const k of ["volume", "seconds", "scale"]) pcFill(`pc-ov-${k}`, s.overlay[k]);
  setText("pc-ov-url", pcOverlayUrl());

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
    const tag = (l.active ? '<span class="li-tag pc-tag">im Chat</span>' : "") + pcArchiveTag(l.archive);
    const sub = (st ? `PSN: ${l.online_id} · Level ${pcFmt(st.level)} · ${pcFmt(st.total)} Trophäen · geprüft ${pcAgo(l.checked_at)}`
                    : `PSN: ${l.online_id} · noch nicht abgefragt`);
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
    : '<div class="li-empty">Noch keine Ansagen in dieser Session.</div>';
  const a = d.archive;
  const loading = d.links.filter(l => l.archive && l.archive.titles_at && l.archive.done < l.archive.games).length;
  $("pc-arc-bar").style.width = (a.games ? Math.min(100, a.done / a.games * 100) : 0) + "%";
  setText("pc-arc-sub", a.games ? `${pcFmt(a.done)} von ${pcFmt(a.games)} Spielen geladen` : "Noch nichts geladen");
  setText("pc-arc-txt", !d.links.length ? "Sobald sich Zuschauer verknüpfen, lädt Tally hier ihre Trophäen-Historie."
    : (loading ? `Lädt gerade bei ${loading === 1 ? "1 Zuschauer" : `${loading} Zuschauern`}, Platin-Spiele zuerst. ` : "Alles aktuell. Danach lädt Tally nur noch Spiele mit neuen Trophäen. ")
      + (a.own
        ? `Mit dem eigenen Community-Konto höchstens ${pcFmt(a.max)} Anfragen je 15 Minuten, live wie offline (gerade ${pcFmt(a.used)})`
        : `Höchstens ${pcFmt(a.max_offline)} Anfragen je 15 Minuten, im Stream ${pcFmt(a.max_live)}`
          + ` (gerade ${a.live ? "live" : "offline"}: ${pcFmt(a.used)} von ${pcFmt(a.max)})`)
      + ((a.extras || []).length ? `, dazu ${a.extras.length === 1 ? "1 Zusatzkonto" : `${a.extras.length} Zusatzkonten`} mit je ${pcFmt(a.extra_max)}` : "")
      + (a.tracker_helps ? ". Solange du offline bist, lädt das Konto des Trophy-Trackers mit." : "."));
  renderCommunityExtras(d);
  renderCommunityAccount(d);
  renderCommunityAccounts(d);
}

function renderCommunityAccounts(d) {
  // Alle PSN-Konten mit ihrem Kontingent: Tracker, Community, Zusatzkonten fürs Archiv.
  const rows = d.accounts || [];
  const used = rows.reduce((n, r) => n + r.used, 0), max = rows.reduce((n, r) => n + r.max, 0);
  setText("pc-budget-sub", rows.length > 1
    ? `${pcFmt(used)} von ${pcFmt(max)} Anfragen auf ${rows.length} Konten (letzte 15 Minuten)`
    : rows.length ? `${pcFmt(used)} von ${pcFmt(max)} in den letzten 15 Minuten` : "Kein PSN-Konto verbunden");
  $("pc-accs").innerHTML = rows.map(r => {
    const pct = Math.min(100, r.used / r.max * 100);
    const state = r.paused_for
      ? `<span class="pc-accs-warn">Pause, noch ${Math.ceil(r.paused_for / 60)} Min.</span>`
      : `${pcFmt(r.used)} / ${pcFmt(r.max)}`;
    const tip = r.error ? ` title="${esc(r.error)}"` : "";
    return `<div class="pc-accs-row"${tip}>
      <div class="pc-accs-head">
        <span class="pc-accs-name"><b>${esc(r.online_id || r.role)}</b><span class="li-pill">${esc(r.role)}</span></span>
        <span class="pc-accs-num">${state}</span>
      </div>
      <div class="pc-bar"><span style="width:${pct}%"></span>${r.reserve ? `<i style="width:${r.reserve / r.max * 100}%"></i>` : ""}</div>
      <small class="pc-accs-what">${esc(r.what)}</small>
    </div>`;
  }).join("");
  const shared = rows.find(r => r.reserve);
  setText("pc-budget-txt", shared
    ? `Die Community teilt sich das Konto mit dem Trophy-Tracker. Die letzten ${pcFmt(shared.reserve)} Anfragen (gestreift) bleiben immer für den Tracker frei.`
    : "Jedes Konto hat bei Sony sein eigenes Kontingent. Tally schickt höchstens 900 Anfragen je Konto und 15 Minuten.");
}

function renderCommunityAccount(d) {
  const a = d.account || {};
  setText("pc-acc-sub", a.own ? `Eigenes Konto: ${a.helper_online_id || "verbunden"}` : "Gemeinsam mit dem Trophy-Tracker");
  setText("pc-acc-txt", a.own
    ? `Alle Abfragen der Zuschauer laufen über ${a.helper_online_id || "dieses Konto"}. Dein Trophy-Tracker`
      + (a.main_online_id ? ` (${a.main_online_id})` : "") + " hat damit seine eigenen Anfragen und bleibt auch dann frei, wenn im Chat viel los ist."
      + (a.helper_token && a.helper_token.warn ? " ⚠️ Die Anmeldung läuft bald ab, bitte neu verbinden." : "")
    : "Die Zuschauer fragen gerade über das Konto des Trophy-Trackers ab und teilen sich dessen Anfragen. "
      + "Mit einem zweiten PSN-Konto (z. B. einem Nebenkonto) hat die Community doppelt so viel Platz und der Tracker bleibt immer frei.");
  $("pc-acc-open").classList.toggle("hidden", !!a.own);
  $("pc-acc-unlink").classList.toggle("hidden", !a.own);
  if (a.own) $("pc-acc-steps").classList.add("hidden");
  setText("pc-acc-open", $("pc-acc-steps").classList.contains("hidden") ? "Zweites Konto verbinden" : "Abbrechen");

  const q = d.link_queue || [];
  const box = $("pc-queue");
  box.classList.toggle("hidden", !q.length);
  box.innerHTML = q.length
    ? `<b>⏳ ${q.length === 1 ? "1 Verknüpfung wartet" : `${q.length} Verknüpfungen warten`}</b> auf freie PSN-Anfragen. Tally erledigt sie der Reihe nach und sagt im Chat Bescheid: `
      + q.map(p => `<span class="li-pill">${esc(p.twitch)} → ${esc(p.psn)}</span>`).join(" ")
    : "";
}

function renderCommunityExtras(d) {
  const xs = (d.archive && d.archive.extras) || [];
  const slots = (d.account && d.account.extra_slots) || 4;
  const tok = Object.fromEntries(((d.account && d.account.extras) || []).map(x => [x.key, x.token]));
  $("pc-x-list").innerHTML = xs.map(x => {
    const t = tok[x.key];
    const state = x.error ? `Pause, noch ${Math.ceil(x.paused_for / 60)} Min.: ${x.error}`
      : (t && t.warn ? "⚠️ Anmeldung läuft bald ab, bitte neu verbinden" : `${pcFmt(x.used)} von ${pcFmt(x.max)} Anfragen in 15 Min.`);
    return `<div class="li pc-x" data-key="${esc(x.key)}">
      <span class="li-lead">🎮</span>
      <span class="li-main"><b>${esc(x.online_id || "Zusatzkonto")}</b><small title="${esc(state)}">${esc(state)}</small></span>
      <span class="li-act"><button class="icon-btn danger-hover" data-act="x-unlink" title="Trennen" aria-label="${esc(x.online_id)} trennen">${PC_X}</button></span>
    </div>`;
  }).join("");
  const full = xs.length >= slots;
  $("pc-x-open").classList.toggle("hidden", full);
  if (full) $("pc-x-steps").classList.add("hidden");
  setText("pc-x-open", $("pc-x-steps").classList.contains("hidden")
    ? (xs.length ? "Noch ein Konto hinzufügen" : "Konto zum Laden hinzufügen") : "Abbrechen");
}

async function pcXLink() {
  const npsso = ($("pc-x-npsso").value || "").trim();
  if (!npsso) return showMsg("msg-pc-x", "Bitte den kopierten Inhalt der Token-Seite einfügen.", "err");
  $("pc-x-link").disabled = true;
  showMsg("msg-pc-x", "Verbinde mit PSN …", "info");
  try {
    _pc = await api("/api/community/archive-accounts", "POST", { npsso });
    $("pc-x-npsso").value = "";
    $("pc-x-steps").classList.add("hidden");
    showMsg("msg-pc-x", `${_pc.online_id || "Konto"} lädt ab jetzt Historien mit.`, "ok");
    renderCommunity();
  } catch (e) { showMsg("msg-pc-x", e.message, "err"); }
  $("pc-x-link").disabled = false;
}

$("pc-x-open").addEventListener("click", () => {
  $("pc-x-steps").classList.toggle("hidden");
  if (_pc) renderCommunityExtras(_pc);
  if (!$("pc-x-steps").classList.contains("hidden")) $("pc-x-npsso").focus();
});
$("pc-x-link").addEventListener("click", pcXLink);
$("pc-x-npsso").addEventListener("keydown", (ev) => { if (ev.key === "Enter") pcXLink(); });
$("pc-x-npsso").addEventListener("paste", () => setTimeout(pcXLink, 50));
$("pc-x-list").addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-act='x-unlink']");
  if (!btn) return;
  const key = btn.closest("[data-key]").dataset.key;
  const ok = await askConfirm({ title: "Zusatzkonto trennen?", text: "Tally löscht dessen Token. Geladene Historien bleiben erhalten, es lädt nur langsamer weiter.", ok: "Trennen", danger: true });
  if (!ok) return;
  try { _pc = await api(`/api/community/archive-accounts/${encodeURIComponent(key)}`, "DELETE"); renderCommunity(); toast("Zusatzkonto getrennt."); }
  catch (e) { showAlert(e.message); }
});

async function pcAccLink() {
  const npsso = ($("pc-acc-npsso").value || "").trim();
  if (!npsso) return showMsg("msg-pc-acc", "Bitte den kopierten Inhalt der Token-Seite einfügen.", "err");
  $("pc-acc-link").disabled = true;
  showMsg("msg-pc-acc", "Verbinde mit PSN …", "info");
  try {
    _pc = await api("/api/community/account", "POST", { npsso });
    $("pc-acc-npsso").value = "";
    $("pc-acc-steps").classList.add("hidden");
    showMsg("msg-pc-acc", `Verbunden als ${_pc.online_id || "zweites Konto"}. Die Community nutzt ab jetzt dieses Konto.`, "ok");
    renderCommunity();
  } catch (e) { showMsg("msg-pc-acc", e.message, "err"); }
  $("pc-acc-link").disabled = false;
}

$("pc-acc-open").addEventListener("click", () => {
  $("pc-acc-steps").classList.toggle("hidden");
  if (_pc) renderCommunityAccount(_pc);
  if (!$("pc-acc-steps").classList.contains("hidden")) $("pc-acc-npsso").focus();
});
$("pc-acc-link").addEventListener("click", pcAccLink);
$("pc-acc-npsso").addEventListener("keydown", (ev) => { if (ev.key === "Enter") pcAccLink(); });
$("pc-acc-npsso").addEventListener("paste", () => setTimeout(pcAccLink, 50));
$("pc-acc-unlink").addEventListener("click", async () => {
  const ok = await askConfirm({ title: "Community-Konto trennen?", text: "Die Zuschauer fragen danach wieder über das Konto des Trophy-Trackers ab. Verknüpfungen und Archive bleiben erhalten.", ok: "Trennen", danger: true });
  if (!ok) return;
  try { _pc = await api("/api/community/account", "DELETE"); renderCommunity(); toast("Community-Konto getrennt."); }
  catch (e) { showAlert(e.message); }
});

function renderCommunityLive(d) {
  const l = d.live, s = d.settings;
  let state, kind;
  if (!s.enabled) { state = "Die PSN-Community ist ausgeschaltet."; kind = "off"; }
  else if (!s.live_platinum && !s.live_milestones && !s.overlay.enabled) { state = "Live-Ansagen sind ausgeschaltet."; kind = "off"; }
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

// „change“ statt „input“: Zahlen erst speichern, wenn sie fertig eingegeben sind.
$("pc-ov-set").addEventListener("change", () => communitySave({ overlay: {
  enabled: $("pc-ov-enabled").checked, sound: $("pc-ov-sound").checked,
  volume: $("pc-ov-volume").value, seconds: $("pc-ov-seconds").value, scale: $("pc-ov-scale").value,
} }, "msg-pc-ov"));
$("pc-ov-copy").addEventListener("click", () => {
  navigator.clipboard.writeText(pcOverlayUrl()).then(() => toast("Adresse kopiert.")).catch(() => {});
});
$("pc-ov-test").addEventListener("click", async (ev) => {
  const btn = ev.currentTarget;
  btn.disabled = true;
  try {
    await api("/api/community/test-overlay", "POST");
    if ($("pc-ov-sound").checked) TallySounds.play("bling", Number($("pc-ov-volume").value));
  } catch (e) { showMsg("msg-pc-ov", e.message, "err"); }
  setTimeout(() => { btn.disabled = false; }, 800);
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
