// Datensicherung (Einstellungen → Datensicherung): automatisch in einen Ordner,
// von Hand sichern/herunterladen, wiederherstellen (Tally startet dafür neu).

let _db = null;
let _dbAll = false;
let _dbTimer = null;
let _dbSync = false;
const DB_SHORT = 5;

function dbWhen(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" }) + " " +
    d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
}

function dbSize(n) {
  return n >= 1048576 ? `${(n / 1048576).toLocaleString("de-DE", { maximumFractionDigits: 1 })} MB`
    : `${Math.max(1, Math.round(n / 1024)).toLocaleString("de-DE")} KB`;
}

async function loadDataBackup() {
  try { _db = await api("/api/databackup"); } catch (e) { return; }
  renderDataBackup();
}

function renderDataBackup() {
  const d = _db, s = d.settings;
  const en = $("db-enabled");
  if (en !== document.activeElement) en.checked = !!s.enabled;
  const folder = $("db-folder");
  if (folder !== document.activeElement && !folder.dataset.dirty) folder.value = s.folder || "";
  const iv = $("db-interval");
  if (iv.value !== String(s.interval_hours) && !iv.closest(".dd.open")) {
    // Eigenes Dropdown (common.js) übernimmt den Wert erst beim change-Ereignis; dabei nicht speichern.
    iv.value = String(s.interval_hours);
    _dbSync = true;
    iv.dispatchEvent(new Event("change"));
    _dbSync = false;
  }
  if ($("db-keep") !== document.activeElement) $("db-keep").value = s.keep;
  $("db-shutdown").checked = !!s.on_shutdown;
  $("db-secrets").checked = !!s.secrets;

  let status;
  if (s.last_error) status = `Letzter Versuch fehlgeschlagen: ${s.last_error}`;
  else if (!s.folder) status = "Wähle zuerst einen Ordner (unten).";
  else if (!s.enabled) status = s.last_at ? `Aus · letzte Sicherung ${dbWhen(s.last_at)}` : "Aus";
  else status = (s.last_at ? `Letzte Sicherung ${dbWhen(s.last_at)}` : "Noch keine Sicherung")
    + (d.next_at ? ` · nächste ${d.next_at * 1000 <= Date.now() ? "in Kürze" : dbWhen(d.next_at)}` : "");
  setText("db-status", status);
  $("db-status").classList.toggle("err-text", !!s.last_error);

  const sug = d.suggestions.filter(x => x.path !== s.folder);
  $("db-suggest").innerHTML = sug.length
    ? `<span class="muted">Gefunden:</span>` + sug.map(x =>
        `<button type="button" class="chip" data-path="${esc(x.path)}" title="${esc(x.path)}">${esc(x.label)}</button>`).join("")
    : (s.folder ? "" : '<span class="muted">Kein OneDrive-, Google-Drive- oder Dropbox-Ordner gefunden. Jeder andere Ordner geht auch, z. B. auf einer zweiten Festplatte.</span>');

  $("db-run").disabled = d.busy || !s.folder;
  setText("db-sub", `Deine Daten sind gerade ${dbSize(d.data_size)} groß (ohne Zugangsdaten). Wiederherstellen startet Tally neu und spielt die Sicherung dabei ein. Den aktuellen Stand sichert Tally vorher selbst.`);

  const list = _dbAll ? d.backups : d.backups.slice(0, DB_SHORT);
  $("db-list").innerHTML = list.length ? list.map(b => `<div class="bk-item" data-name="${esc(b.name)}">
      <span class="bk-main"><b>${esc(dbWhen(b.created))}</b><small>${dbSize(b.size)}${b.secrets ? " · mit Zugangsdaten" : ""}${b.version ? ` · Tally ${esc(b.version)}` : ""}${b.valid ? "" : " · beschädigt"}</small></span>
      <button class="small ghost" data-act="restore"${b.valid ? "" : " disabled"}>Wiederherstellen</button>
    </div>`).join("") + (d.backups.length > DB_SHORT
      ? `<button type="button" class="li-more" data-act="more">${_dbAll ? "Weniger anzeigen" : `Alle ${d.backups.length} Sicherungen anzeigen`}</button>` : "")
    : `<p class="muted" style="font-size:.84rem">${s.folder ? "In diesem Ordner liegt noch keine Sicherung." : "Sobald ein Ordner gewählt ist, erscheinen hier die Sicherungen."}</p>`;
}

async function dbSave(patch, msgId = "msg-db", okText = "Gespeichert.") {
  try {
    _db = { ..._db, ...(await api("/api/databackup/settings", "POST", patch)) };
    showMsg(msgId, okText, "ok");
  } catch (e) {
    showMsg(msgId, e.message, "err");
    await loadDataBackup();
    return false;
  }
  renderDataBackup();
  return true;
}

$("db-enabled").addEventListener("change", (ev) => dbSave({ enabled: ev.target.checked }, "msg-db",
  ev.target.checked ? "Automatische Sicherung eingeschaltet." : "Automatische Sicherung ausgeschaltet."));
$("db-interval").addEventListener("change", (ev) => { if (!_dbSync) dbSave({ interval_hours: ev.target.value }); });
$("db-keep").addEventListener("change", (ev) => dbSave({ keep: ev.target.value }));
$("db-shutdown").addEventListener("change", (ev) => dbSave({ on_shutdown: ev.target.checked }));
$("db-secrets").addEventListener("change", async (ev) => {
  if (ev.target.checked && !await askConfirm({ title: "Zugangsdaten mitsichern?",
    text: "Die Sicherung enthält dann deine Twitch- und PSN-Anmeldung, API-Schlüssel und das Google-Dienstkonto. Wer die Datei hat, kann diese Zugänge nutzen. Gib sie nicht weiter.",
    ok: "Mitsichern" })) { ev.target.checked = false; return; }
  dbSave({ secrets: ev.target.checked });
});

$("db-folder").addEventListener("input", (ev) => { ev.target.dataset.dirty = "1"; });
$("db-folder").addEventListener("keydown", (ev) => { if (ev.key === "Enter") $("db-folder-save").click(); });
$("db-folder-save").addEventListener("click", async () => {
  const el = $("db-folder");
  if (await dbSave({ folder: el.value }, "msg-db", el.value.trim() ? "Ordner übernommen." : "Ordner entfernt.")) delete el.dataset.dirty;
});
$("db-suggest").addEventListener("click", async (ev) => {
  const b = ev.target.closest("[data-path]");
  if (!b) return;
  $("db-folder").value = b.dataset.path;
  if (await dbSave({ folder: b.dataset.path }, "msg-db", "Ordner übernommen.")) delete $("db-folder").dataset.dirty;
});

$("db-run").addEventListener("click", async (ev) => {
  const btn = ev.target;
  btn.disabled = true;
  try { _db = { ..._db, ...(await api("/api/databackup/run", "POST")) }; showMsg("msg-db-list", "Gesichert.", "ok"); renderDataBackup(); }
  catch (e) { showMsg("msg-db-list", e.message, "err"); btn.disabled = false; }
});

$("db-download").addEventListener("click", () => {
  const a = document.createElement("a");
  a.href = `/api/databackup/download?secrets=${_db && _db.settings.secrets ? 1 : 0}`;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
});

$("db-list").addEventListener("click", async (ev) => {
  if (ev.target.closest("button[data-act=more]")) { _dbAll = !_dbAll; return renderDataBackup(); }
  const btn = ev.target.closest("button[data-act=restore]");
  if (!btn) return;
  const item = btn.closest(".bk-item");
  const b = _db.backups.find(x => x.name === item.dataset.name);
  if (!await dbConfirmRestore(dbWhen(b.created), b.secrets)) return;
  btn.disabled = true;
  try { dbRestarting(await api("/api/databackup/restore", "POST", { name: b.name })); }
  catch (e) { showMsg("msg-db-list", e.message, "err"); btn.disabled = false; }
});

$("db-upload-btn").addEventListener("click", () => $("db-upload").click());
$("db-upload").addEventListener("change", async (ev) => {
  const file = ev.target.files[0];
  ev.target.value = "";
  if (!file || !await dbConfirmRestore(`„${file.name}“`, null)) return;
  try { dbRestarting(await dbUpload(file)); }
  catch (e) { showMsg("msg-db-list", e.message, "err"); }
});

function dbConfirmRestore(what, secrets) {
  return askConfirm({ title: `Sicherung ${what} wiederherstellen?`,
    text: "Tally startet dafür neu und ersetzt Einstellungen und Daten durch den Stand der Sicherung. Der Bot stoppt kurz.\n\n"
      + "Den aktuellen Stand sichert Tally vorher im Datenordner (Unterordner „vor-wiederherstellung“), du kannst also zurück."
      + (secrets === false ? "\n\nDiese Sicherung enthält keine Zugangsdaten: Deine jetzigen Anmeldungen bleiben erhalten." : ""),
    ok: "Wiederherstellen", danger: true });
}

// Sicherung als Datei hochladen (roher ZIP-Inhalt, kein Formular).
async function dbUpload(file) {
  const r = await fetch("/api/databackup/upload", { method: "POST", body: file, headers: { "Content-Type": "application/zip" } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "Die Sicherung konnte nicht hochgeladen werden.");
  return data;
}

function dbRestarting(r) {
  tallyRestartWait("Tally startet neu",
    r.how === "service" ? "Die Sicherung wird beim Start eingespielt. Der Dienst startet gleich von selbst neu …"
                        : "Die Sicherung wird beim Start eingespielt. Die Seite lädt neu, sobald Tally wieder da ist …");
}

function dataBackupViewChanged() {
  clearInterval(_dbTimer);
  if (location.hash.startsWith("#settings/backup")) {
    loadDataBackup();
    _dbTimer = setInterval(loadDataBackup, 15000);
  }
}
window.addEventListener("hashchange", dataBackupViewChanged);
document.querySelector('.seg[data-view="settings"]').addEventListener("click", () => setTimeout(dataBackupViewChanged, 0));
loadDataBackup().then(() => {
  const r = _db && _db.restored;
  if (r) {
    if (r.ok) toast(`Sicherung vom ${dbWhen(r.created)} wiederhergestellt.` + (r.secrets ? "" : " Bitte bei Twitch und PSN neu anmelden, falls nötig."));
    else showAlert(r.error || "Unbekannter Fehler.", "Wiederherstellung fehlgeschlagen");
  }
});
dataBackupViewChanged();
