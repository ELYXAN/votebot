// Live-Chat: gemeinsamer Chat aus Twitch, YouTube und TikTok, Plattform-Einstellungen, OBS-Overlay.
// Wird vor app.js geladen; app.js ruft chatViewChanged() beim Bereichswechsel.

let _chatAfter = 0;
let _chatTimer = null;
let _chatFilter = "";
let _chatInView = false;
let _chatSettings = null;
let _chatOvPrefill = false;
const CHAT_MAX_DOM = 300;
const CHAT_STATE = { live: "Live", connecting: "Verbinde …", offline: "Nicht live", error: "Fehler", off: "Aus" };

function chatViewChanged(name, pane) {
  const inView = name === "chat";
  if (inView && !_chatInView) {
    chatPoll();
    loadChatSettings();
  }
  if (!inView) { clearTimeout(_chatTimer); _chatTimer = null; }
  _chatInView = inView;
  const frame = $("co-frame");
  if (inView && pane === "overlay") { if (!frame.getAttribute("src")) frame.src = "/overlay/chat"; }
  else if (frame) frame.removeAttribute("src");
}

// --- Nachrichten ----------------------------------------------------------------
function chatAtBottom() {
  const el = $("chat-list");
  return el.scrollHeight - el.scrollTop - el.clientHeight < 40;
}
function chatJump() {
  const el = $("chat-list");
  el.scrollTop = el.scrollHeight;
  $("chat-jump").classList.add("hidden");
}
$("chat-list").addEventListener("scroll", () => { if (chatAtBottom()) $("chat-jump").classList.add("hidden"); });

async function chatPoll() {
  clearTimeout(_chatTimer);
  try {
    const d = await api(`/api/chat?after=${_chatAfter}`);
    if (d.seq < _chatAfter) { _chatAfter = 0; $("chat-list").querySelectorAll(".cm").forEach(e => e.remove()); }
    const list = $("chat-list");
    const stick = chatAtBottom();
    for (const id of d.removed || []) {
      const el = list.querySelector(`.cm[data-id="${CSS.escape(id)}"]`);
      if (el) el.classList.add("deleted");
    }
    for (const m of d.messages || []) {
      list.insertAdjacentHTML("beforeend", ChatRender.message(m));
      const el = list.lastElementChild;
      el.title = new Date(m.ts * 1000).toLocaleTimeString("de-DE");
      chatApplyVisibility(el);
    }
    const all = list.querySelectorAll(".cm");
    for (let i = 0; i < all.length - CHAT_MAX_DOM; i++) all[i].remove();
    $("chat-empty").classList.toggle("hidden", !!list.querySelector(".cm"));
    if ((d.messages || []).length) {
      if (stick) list.scrollTop = list.scrollHeight;
      else $("chat-jump").classList.remove("hidden");
    }
    _chatAfter = d.seq;
    renderChatStatus(d.status, d.emotes);
  } catch (e) { /* kurz nicht erreichbar */ }
  if (_chatInView) _chatTimer = setTimeout(chatPoll, 1000);
}

function renderChatStatus(status, emotes) {
  if (!status) return;
  const live = Object.values(status).some(s => s.state === "live");
  $("nav-chat")?.classList.toggle("hidden", !live);
  $("chat-status").innerHTML = ["twitch", "youtube", "tiktok"].map(p => {
    const s = status[p] || { state: "off" };
    return `<span class="chat-chip s-${esc(s.state)}" title="${esc(s.detail || "")}">${ChatRender.LOGO[p]}<span>${esc(CHAT_STATE[s.state] || s.state)}</span></span>`;
  }).join("");
  setText("chat-emotes", emotes ? `${emotes} 7TV-Emotes geladen` : "");
}

$("chat-filter").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-p]");
  if (!b) return;
  _chatFilter = b.dataset.p;
  $("chat-filter").querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
  $("chat-list").querySelectorAll(".cm").forEach(chatApplyVisibility);
  chatJump();
});

function chatApplyVisibility(el) {
  el.hidden = (!!_chatFilter && !el.classList.contains("p-" + _chatFilter))
           || (el.classList.contains("filtered") && !$("chat-show-hidden").checked);
}
$("chat-show-hidden").checked = localStorage.getItem("tally-chat-show-hidden") !== "0";
$("chat-show-hidden").addEventListener("change", (ev) => {
  localStorage.setItem("tally-chat-show-hidden", ev.target.checked ? "1" : "0");
  $("chat-list").querySelectorAll(".cm").forEach(chatApplyVisibility);
  chatJump();
});

// --- Filter --------------------------------------------------------------------------
let _chatFilterPrefill = false, _chatFilterTimer = null;
function renderChatFilters(f) {
  _chatFilterPrefill = true;
  for (const k of ["tally", "bots", "commands", "links"]) $("cf-" + k).checked = !!f[k];
  if ($("cf-botnames") !== document.activeElement) $("cf-botnames").value = f.bot_names || "";
  if ($("cf-words") !== document.activeElement) $("cf-words").value = f.words || "";
  _chatFilterPrefill = false;
}
$("cf-set").addEventListener("change", () => {
  if (_chatFilterPrefill) return;
  clearTimeout(_chatFilterTimer);
  _chatFilterTimer = setTimeout(async () => {
    try {
      await api("/api/chat/settings", "POST", { filters: {
        tally: $("cf-tally").checked, bots: $("cf-bots").checked, commands: $("cf-commands").checked,
        links: $("cf-links").checked, bot_names: $("cf-botnames").value, words: $("cf-words").value,
      } });
      showMsg("msg-chat-filter", "Gespeichert.", "ok");
    } catch (e) { showMsg("msg-chat-filter", e.message, "err"); }
  }, 300);
});

// --- Plattformen -----------------------------------------------------------------
async function loadChatSettings() {
  let d;
  try { d = await api("/api/chat/settings"); } catch (e) { return; }
  _chatSettings = d.settings;
  const s = d.settings;
  const fill = (id, v) => { const el = $(id); if (el !== document.activeElement) { el.value = v ?? ""; el.dispatchEvent(new Event("input")); } };
  $("cs-tw-on").checked = !!s.twitch.enabled;
  fill("cs-tw-ch", s.twitch.channel);
  $("cs-tw-ch").placeholder = s.twitch.default_channel || "dein Kanal";
  $("cs-yt-on").checked = !!s.youtube.enabled;
  fill("cs-yt-ch", s.youtube.channel);
  $("cs-yt-key").placeholder = s.youtube.api_key_set ? "gespeichert – zum Ändern neu einfügen" : "API-Schlüssel einfügen";
  fill("cs-yt-poll", s.youtube.poll_seconds);
  $("cs-tt-on").checked = !!s.tiktok.enabled;
  fill("cs-tt-user", s.tiktok.username ? "@" + s.tiktok.username : "");
  renderChatOverlaySettings(s.overlay);
  renderChatFilters(s.filters);
  renderChatStatus(d.status, d.emotes);
  if (d.seventv_error) setText("chat-emotes", d.seventv_error);
  loadYoutube();
}

async function chatSaveSources() {
  const body = {
    twitch: { enabled: $("cs-tw-on").checked, channel: $("cs-tw-ch").value },
    youtube: { enabled: $("cs-yt-on").checked, channel: $("cs-yt-ch").value, poll_seconds: $("cs-yt-poll").value },
    tiktok: { enabled: $("cs-tt-on").checked, username: $("cs-tt-user").value },
  };
  const key = $("cs-yt-key").value.trim();
  if (key) body.youtube.api_key = key;
  if (body.youtube.enabled && !key && !_chatSettings?.youtube.api_key_set && !(_yt && _yt.connected))
    return showMsg("msg-chat-src", "Für YouTube fehlt noch der API-Schlüssel oder ein verbundenes YouTube-Konto.", "err");
  try {
    await api("/api/chat/settings", "POST", body);
    $("cs-yt-key").value = "";
    showMsg("msg-chat-src", "Gespeichert – Tally verbindet sich neu. Den Stand siehst du oben rechts.", "ok");
  } catch (e) { return showMsg("msg-chat-src", e.message, "err"); }
  loadChatSettings();
}

// --- OBS-Overlay -------------------------------------------------------------------
function chatOverlayUrl() { return `${location.origin}/overlay/chat`; }
function copyChatOverlayUrl() {
  navigator.clipboard.writeText(chatOverlayUrl()).then(() => toast("Adresse kopiert.")).catch(() => {});
}

function renderChatOverlaySettings(o) {
  setText("co-url", chatOverlayUrl());
  _chatOvPrefill = true;
  for (const [id, v] of [["co-max", o.max], ["co-fade", o.fade], ["co-font", o.font], ["co-width", o.width]]) {
    const el = $(id);
    if (el !== document.activeElement && String(el.value) !== String(v)) { el.value = v; el.dispatchEvent(new Event("input")); }
  }
  $("co-logos").checked = o.logos !== false;
  $("co-bg").checked = o.bg !== false;
  _chatOvPrefill = false;
}

let _chatOvTimer = null;
$("co-set").addEventListener("change", () => {
  if (_chatOvPrefill) return;
  clearTimeout(_chatOvTimer);
  _chatOvTimer = setTimeout(async () => {
    try {
      await api("/api/chat/settings", "POST", { overlay: {
        max: $("co-max").value, fade: $("co-fade").value, font: $("co-font").value, width: $("co-width").value,
        logos: $("co-logos").checked, bg: $("co-bg").checked,
      } });
    } catch (e) { showAlert(e.message); }
  }, 350);
});

async function chatTest() {
  try { await api("/api/chat/test", "POST"); toast("Beispielnachrichten geschickt."); }
  catch (e) { showAlert(e.message); }
}

// Plattform-Logos in den Überschriften
document.querySelectorAll(".chat-plat-h[data-logo]").forEach(el => { el.innerHTML = ChatRender.LOGO[el.dataset.logo] || ""; });
