// Discord: Kanal per Webhook verbinden, Stream-Zusammenfassung einstellen und posten.

let _dsc = null;          // letzter Stand von /api/discord
let _dscPreviewSeq = 0;
let _dscFilling = false;  // Auswahl wird gerade per Skript befüllt

function discordViewChanged(name) {
  if (name === "discord") loadDiscord();
}

async function loadDiscord() {
  try { _dsc = await api("/api/discord"); } catch (e) { return; }
  renderDiscord();
  loadDiscordPreview();
}

function renderDiscord() {
  const d = _dsc, s = d.summary;
  const pill = $("dsc-pill");
  pill.textContent = d.connected ? (d.webhook_name ? `Verbunden: ${d.webhook_name}` : "Verbunden") : "Nicht verbunden";
  pill.classList.toggle("on", d.connected);
  $("dsc-off").classList.toggle("hidden", d.connected);
  $("dsc-post").disabled = !d.connected;
  $("dsc-post").title = d.connected ? "" : "Zuerst unter „Verbindung“ einen Kanal verbinden";
  setBadge("nav-discord", d.connected && s.auto ? 1 : 0);

  $("dsc-auto").checked = !!s.auto;
  $("dsc-risers").checked = !!s.risers;
  $("dsc-race").checked = !!s.race;
  $("dsc-lb").checked = !!s.leaderboard;
  if (document.activeElement !== $("dsc-title")) $("dsc-title").value = s.title || "";
  if (document.activeElement !== $("dsc-max")) $("dsc-max").value = s.max_games;
  if (document.activeElement !== $("dsc-lb-url")) $("dsc-lb-url").value = s.leaderboard_url || "";
  $("dsc-lb-url").placeholder = d.leaderboard_auto || "https://…";
  $("dsc-lb-desc").textContent = s.leaderboard_url ? "Führt zu deinem eigenen Link."
    : (d.leaderboard_auto ? "Führt zu deinem Google Sheet." : "Kein Google Sheet verbunden: Trag unten einen Link ein.");

  const sel = $("dsc-session"), cur = sel.value;
  sel.innerHTML = d.sessions.length
    ? d.sessions.map((x, i) => `<option value="${esc(x.id)}">${i === 0 ? "Letzte Session · " : ""}${esc(dscDate(x.started_at))} · ${x.points} Votes</option>`).join("")
    : '<option value="">Noch keine Session</option>';
  if (cur && d.sessions.some(x => x.id === cur)) sel.value = cur;
  sel.disabled = !d.sessions.length;
  _dscFilling = true;
  sel.dispatchEvent(new Event("change"));   // eigenes Dropdown neu beschriften
  _dscFilling = false;

  $("dsc-hook-desc").textContent = d.connected
    ? `Verbunden mit dem Webhook „${d.webhook_name || "ohne Namen"}“. Für einen anderen Kanal einfach eine neue Adresse einfügen.`
    : "Beginnt mit https://discord.com/api/webhooks/";
  $("dsc-connect").textContent = d.connected ? "Neue Adresse speichern" : "Verbinden";
  $("dsc-test").classList.toggle("hidden", !d.connected);
  $("dsc-disconnect").classList.toggle("hidden", !d.connected);

  const last = d.last || {};
  if (last.at && !$("msg-dsc-post").textContent) {
    showMsg("msg-dsc-post", last.ok
      ? `Zuletzt ${last.auto ? "automatisch " : ""}gepostet: ${dscDate(last.at)}.`
      : `Letzter Versuch fehlgeschlagen: ${last.error}`, last.ok ? "ok" : "err");
  }
}

function dscDate(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

async function loadDiscordPreview() {
  const id = $("dsc-session").value;
  const seq = ++_dscPreviewSeq;
  let p = null;
  try { p = (await api(`/api/discord/preview?session=${encodeURIComponent(id)}`)).preview; } catch (e) { return; }
  if (seq !== _dscPreviewSeq) return;
  const box = $("dsc-preview");
  if (!p) {
    box.innerHTML = '<div class="li-empty">Noch keine Session mit Votes. Nach dem ersten Vote erscheint hier die Vorschau.</div>';
    return;
  }
  const e = p.embed;
  box.innerHTML = `
    <div class="dsc-author"><span class="dsc-avatar">T</span><b>${esc(_dsc?.webhook_name || "Tally")}</b><span class="dsc-app">APP</span></div>
    <div class="dsc-embed">
      <div class="dsc-title">${esc(e.title)}</div>
      <div class="dsc-desc">${dscMarkdown(e.description)}</div>
      <div class="dsc-foot">${esc(e.footer.text)} · ${esc(dscDate(Date.parse(e.timestamp) / 1000))}</div>
    </div>
    ${p.posted_at ? `<div class="dsc-posted">✓ Diese Session wurde am ${esc(dscDate(p.posted_at))} gepostet.</div>` : ""}`;
}

// Das Nötigste aus Discord-Markdown: **fett**, [Text](Link), \-Escapes.
function dscMarkdown(text) {
  const keep = [];
  let t = String(text).replace(/\\([\\*_~`|>#\[\]])/g, (_, c) => { keep.push(c); return `\u0000${keep.length - 1}\u0000`; });
  t = esc(t)
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/\n/g, "<br>");
  return t.replace(/\u0000(\d+)\u0000/g, (_, i) => esc(keep[+i]));
}

async function saveDiscordSetting(key, value) {
  try {
    _dsc = Object.assign(_dsc || {}, await api("/api/discord/settings", "POST", { [key]: value }));
    showMsg("msg-dsc-set", "");
    renderDiscord();
    loadDiscordPreview();
  } catch (e) {
    showMsg("msg-dsc-set", e.message, "err");
    loadDiscord();
  }
}

document.querySelectorAll("[data-dsc]").forEach(el => {
  const key = el.dataset.dsc;
  if (el.type === "checkbox") el.addEventListener("change", () => saveDiscordSetting(key, el.checked));
  else el.addEventListener("change", () => saveDiscordSetting(key, el.value));
});
$("dsc-session").addEventListener("change", () => {
  if (_dscFilling) return;
  showMsg("msg-dsc-post", "");
  loadDiscordPreview();
});

$("dsc-connect").addEventListener("click", async (ev) => {
  const url = $("dsc-hook").value.trim();
  if (!url) { showMsg("msg-dsc-hook", "Bitte zuerst die Webhook-URL aus Discord einfügen.", "err"); return; }
  ev.target.disabled = true;
  showMsg("msg-dsc-hook", "Prüfe bei Discord …");
  try {
    const r = await api("/api/discord/webhook", "POST", { url });
    $("dsc-hook").value = "";
    showMsg("msg-dsc-hook", `Verbunden mit „${r.name || "Webhook"}“. Schick zur Probe eine Testnachricht.`, "ok");
    await loadDiscord();
  } catch (e) {
    showMsg("msg-dsc-hook", e.message, "err");
  } finally { ev.target.disabled = false; }
});

$("dsc-test").addEventListener("click", async (ev) => {
  ev.target.disabled = true;
  try {
    await api("/api/discord/test", "POST", {});
    showMsg("msg-dsc-hook", "Testnachricht gesendet. Schau im Kanal nach.", "ok");
  } catch (e) { showMsg("msg-dsc-hook", e.message, "err"); }
  finally { ev.target.disabled = false; }
});

$("dsc-disconnect").addEventListener("click", async () => {
  const ok = await askConfirm({ title: "Discord trennen?", text: "Tally postet dann nichts mehr. Den Webhook in Discord kannst du anschließend unter Kanal bearbeiten → Integrationen löschen.", ok: "Trennen", danger: true });
  if (!ok) return;
  try {
    await api("/api/discord/webhook", "POST", { url: "" });
    showMsg("msg-dsc-hook", "Getrennt.", "ok");
    await loadDiscord();
  } catch (e) { showMsg("msg-dsc-hook", e.message, "err"); }
});

$("dsc-post").addEventListener("click", async (ev) => {
  const id = $("dsc-session").value;
  const opt = $("dsc-session").selectedOptions[0];
  const ok = await askConfirm({ title: "In Discord posten?", text: `Die Zusammenfassung „${opt ? opt.textContent : ""}“ wird so wie in der Vorschau in den verbundenen Kanal gepostet.`, ok: "Posten" });
  if (!ok) return;
  ev.target.disabled = true;
  try {
    await api("/api/discord/post", "POST", { session: id });
    showMsg("msg-dsc-post", "In Discord gepostet.", "ok");
    toast("In Discord gepostet");
    await loadDiscord();
  } catch (e) {
    showMsg("msg-dsc-post", e.message, "err");
  } finally { ev.target.disabled = !(_dsc && _dsc.connected); }
});

// Punkt in der Seitenleiste auch ohne Besuch des Tabs
api("/api/discord").then(d => setBadge("nav-discord", d.connected && d.summary.auto ? 1 : 0)).catch(() => {});
