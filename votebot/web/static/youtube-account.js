// Live-Chat → Quellen → YouTube-Konto: Anmeldung über das eigene Google-Projekt,
// Chat-Befehle auf YouTube und Anzeige des Tageskontingents.
// live-chat.js ruft loadYoutube() auf, wenn die Quellen geladen werden.

let _yt = null;
let _ytPrefill = false;

async function loadYoutube() {
  try { _yt = await api("/api/youtube"); } catch (e) { return; }
  renderYoutube();
}

function renderYoutube() {
  const y = _yt;
  if (!y) return;
  $("yt-conn").classList.toggle("hidden", !y.connected);
  $("yt-setup").classList.toggle("hidden", y.connected);
  if (y.connected) {
    setText("yt-conn-title", `Verbunden: ${y.channel_title || "YouTube-Kanal"}`);
    const chat = y.chat || {};
    setText("yt-conn-desc", y.live ? "Livestream läuft, Tally liest den Chat mit und kann antworten."
      : !y.chat_enabled ? "YouTube-Chat ist oben ausgeschaltet. Ohne ihn sieht Tally keine Befehle."
      : chat.state === "error" ? `Chat: ${chat.detail || "Fehler"}`
      : "Gerade kein Livestream. Sobald du live gehst, verbindet Tally sich mit dem Chat.");
    $("yt-test-btn").disabled = !y.live;
  } else {
    if ($("yt-client-id") !== document.activeElement) $("yt-client-id").value = y.client_id || "";
    $("yt-client-secret").placeholder = y.client_secret_set ? "gespeichert – zum Ändern neu einfügen" : "Client-Secret";
  }
  _ytPrefill = true;
  $("yt-commands").checked = !!y.commands;
  $("yt-commands").disabled = !y.connected;
  _ytPrefill = false;

  const q = y.quota || {};
  const limit = q.limit || 10000, used = Math.min(limit, q.used || 0), reserve = q.reserve || 0;
  $("yt-quota-used").style.width = `${(used / limit) * 100}%`;
  $("yt-quota-used").classList.toggle("warn", !q.can_send);
  $("yt-quota-reserve").style.width = `${(reserve / limit) * 100}%`;
  setText("yt-quota-desc", `Heute etwa ${fmtNum(used)} von ${fmtNum(limit)} Einheiten verbraucht (Neustart um 9 Uhr). `
    + (q.can_send ? `Die letzten ${fmtNum(reserve)} hält Tally fürs Mitlesen frei und antwortet dann nicht mehr.`
                  : "Antworten sind für heute pausiert, damit das Mitlesen weiterläuft."));
}

async function youtubeConnect() {
  const client_id = $("yt-client-id").value.trim(), client_secret = $("yt-client-secret").value.trim();
  try {
    if (client_id !== (_yt && _yt.client_id) || client_secret) {
      _yt = await api("/api/youtube/app", "POST", { client_id, client_secret });
      $("yt-client-secret").value = "";
      renderYoutube();
    }
    const { url } = await api("/api/youtube/oauth/start");
    const win = window.open(url, "tally-youtube", "width=520,height=720");
    if (!win) location.href = url;
    showMsg("msg-yt", "Im neuen Fenster bei Google anmelden und den Kanal wählen, auf dem du streamst.", "info");
  } catch (e) { showMsg("msg-yt", e.message, "err"); }
}

// Das Anmeldefenster meldet sich zurück, wenn es fertig ist
window.addEventListener("message", (ev) => {
  if (ev.origin !== location.origin || !ev.data || !ev.data.votebotOAuth) return;
  loadYoutube().then(() => {
    if (_yt && _yt.connected) showMsg("msg-yt", `Verbunden mit „${_yt.channel_title}“.`, "ok");
  });
  if (typeof loadChatSettings === "function") loadChatSettings();
});

async function youtubeDisconnect() {
  if (!await askConfirm({ title: "YouTube-Konto trennen?",
    text: "Tally antwortet dann nicht mehr im YouTube-Chat. Mitlesen geht weiter, wenn oben ein API-Schlüssel eingetragen ist.",
    ok: "Trennen", danger: true })) return;
  try {
    _yt = await api("/api/youtube", "DELETE");
    renderYoutube();
    showMsg("msg-yt", "Getrennt.", "ok");
  } catch (e) { showMsg("msg-yt", e.message, "err"); }
}

async function youtubeTest() {
  try {
    _yt = await api("/api/youtube/test", "POST", {});
    renderYoutube();
    showMsg("msg-yt", "Testnachricht gesendet. Sie sollte gleich im Chat stehen.", "ok");
  } catch (e) { showMsg("msg-yt", e.message, "err"); }
}

$("yt-commands").addEventListener("change", async () => {
  if (_ytPrefill) return;
  try {
    _yt = await api("/api/youtube/settings", "POST", { commands: $("yt-commands").checked });
    renderYoutube();
    showMsg("msg-yt", "Gespeichert.", "ok");
  } catch (e) { showMsg("msg-yt", e.message, "err"); }
});

// Status (live, Kontingent) nachziehen, solange die Quellen offen sind
setInterval(() => {
  const pane = document.querySelector('.view[data-view="chat"] .pane[data-pane="sources"]');
  if (pane && !pane.hidden && !document.querySelector('.view[data-view="chat"]').hidden) loadYoutube();
}, 15000);
