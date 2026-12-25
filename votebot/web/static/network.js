// Zugriff aus dem lokalen Netzwerk (Einstellungen → App & Updates): ein-/ausschalten,
// Geräte per Code/QR koppeln und entfernen. Nur am PC, für Geräte im Netzwerk ausgeblendet.

let _net = null;
let _netTimer = null;
let _netWaiting = -1;            // Anzahl Geräte, während ein Code angezeigt wird, sonst -1

const netWhen = (ts) => new Date(ts * 1000).toLocaleString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });

async function netCall(path, method = "GET", body = null) {
  try { _net = await api(path, method, body); }
  catch (e) {
    if (method !== "GET") showAlert(e.message);
    if (!_net) return;
  }
  renderNetwork();
}

function renderNetwork() {
  const n = _net, p = n.pairing;
  $("net-enabled").checked = n.enabled;
  $("net-error").textContent = n.enabled && !n.running ? n.error : "";
  $("net-rows").classList.toggle("hidden", !n.running);
  setText("net-url", n.url || n.alt_url);
  setText("net-alt", n.url ? n.alt_url : "");
  $("net-pair").classList.toggle("hidden", !p);
  $("btn-net-pair").textContent = p ? "Abbrechen" : "Gerät koppeln";
  if (p) {
    if ($("net-qr").dataset.code !== p.code) {
      $("net-qr").dataset.code = p.code;
      $("net-qr").innerHTML = p.qr;       // SVG vom eigenen Server
    }
    setText("net-code", `${p.code.slice(0, 3)} ${p.code.slice(3)}`);
    setText("net-left", `Gilt noch ${Math.max(1, Math.ceil(p.expires_in / 60))} Min. und nur einmal.`);
    _netWaiting = n.devices.length;
  } else if (_netWaiting >= 0 && n.devices.length > _netWaiting && $("net-qr").dataset.code) {
    toast("Gerät gekoppelt.");
  }
  if (!p) { $("net-qr").dataset.code = ""; $("net-qr").innerHTML = ""; _netWaiting = -1; }
  $("net-devices").innerHTML = n.devices.map(d => `<div class="set-row">
      <div class="sr-text"><div class="sr-label">${esc(d.name)}</div><div class="sr-desc">Gekoppelt am ${esc(netWhen(d.created))} · zuletzt aktiv ${esc(netWhen(d.seen))}</div></div>
      <div class="sr-ctrl"><button class="danger small" data-id="${esc(d.id)}">Entfernen</button></div>
    </div>`).join("");
}

$("net-enabled").addEventListener("change", async (ev) => {
  ev.target.disabled = true;
  await netCall("/api/network", "POST", { enabled: ev.target.checked });
  ev.target.disabled = false;
});
$("btn-net-pair").addEventListener("click", () =>
  netCall("/api/network/pair", _net && _net.pairing ? "DELETE" : "POST"));
$("btn-net-copy").addEventListener("click", () =>
  navigator.clipboard.writeText($("net-url").textContent).then(() => toast("Adresse kopiert.")).catch(() => {}));
$("net-devices").addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-id]");
  if (!b) return;
  if (!await askConfirm({ title: "Gerät entfernen?", text: "Es hat danach keinen Zugriff mehr auf Tally, bis du es neu koppelst.",
    ok: "Entfernen", danger: true })) return;
  netCall(`/api/network/devices/${encodeURIComponent(b.dataset.id)}`, "DELETE");
});

function networkViewChanged() {
  clearInterval(_netTimer);
  if (TALLY_REMOTE || !location.hash.startsWith("#settings/app")) return;
  netCall("/api/network");
  _netTimer = setInterval(() => netCall("/api/network"), 3000);
}
window.addEventListener("hashchange", networkViewChanged);
document.querySelector('.seg[data-view="settings"]').addEventListener("click", () => setTimeout(networkViewChanged, 0));
networkViewChanged();
