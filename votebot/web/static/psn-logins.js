// PSN-Anmeldungen (Einstellungen → PSN-Anmeldungen): alle Konten mit Ablaufdatum,
// Erneuern per frisch kopiertem Token. Tally prüft, ob der Token zum richtigen Konto gehört.

let _pl = null;
let _plOpen = "";          // Konto, dessen Schritte gerade offen sind
let _plTimer = null;

function plDay(ts) {
  return new Date(ts * 1000).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" });
}

function plState(r) {
  if (r.expired) return { cls: "err-text", txt: "Abgelaufen – bitte einen frischen Token einfügen." };
  if (r.renew_error) return { cls: "err-text", txt: `Automatische Erneuerung gescheitert – bitte einen frischen Token einfügen. Gültig noch bis ${plDay(r.expires_at)}.` };
  if (r.days_left == null) return { cls: "", txt: "Verbunden (Ablaufdatum unbekannt)" };
  const left = r.days_left === 0 ? "läuft heute ab" : r.days_left === 1 ? "läuft morgen ab" : `noch ${r.days_left} Tage`;
  let txt = `Gültig bis ${plDay(r.expires_at)} · ${left}`;
  if (r.renew_at) txt += r.renew_at * 1000 <= Date.now() ? " · Tally erneuert in Kürze selbst" : ` · Tally erneuert ab ${plDay(r.renew_at)} selbst`;
  return { cls: r.due ? "warn-text" : "", txt };
}

async function loadPsnLogins() {
  try { _pl = await api("/api/psn/logins"); } catch (e) { return; }
  renderPsnLogins();
}

function renderPsnLogins() {
  const box = $("psl-list");
  if (!box || !_pl) return;
  if (box.contains(document.activeElement) && document.activeElement.tagName === "INPUT") return;  // nicht beim Einfügen neu zeichnen
  const rows = _pl.logins;
  box.classList.toggle("hidden", !rows.length);
  box.innerHTML = rows.map(r => {
    const st = plState(r);
    const name = esc(r.online_id || r.role);
    const open = _plOpen === r.key;
    return `<div class="set-row psl-row" data-key="${esc(r.key)}">
        <div class="sr-text">
          <div class="sr-label psl-name">${name}<span class="li-pill">${esc(r.role)}</span>${r.optional ? '<span class="li-pill psl-opt">optional</span>' : ""}</div>
          <div class="sr-desc ${st.cls}">${esc(st.txt)}</div>
          <div class="sr-desc">${esc(r.what)}${r.npsso_at ? ` · Token eingefügt am ${plDay(r.npsso_at)}` : ""}${r.npsso_uses ? ` · ${r.npsso_uses}× wiederverwendet` : ""}${r.renewed_at ? `, zuletzt am ${plDay(r.renewed_at)}` : ""}</div>
        </div>
        <div class="sr-ctrl"><button class="small ${r.due && !open ? "" : "secondary"}" type="button" data-act="toggle">${open ? "Abbrechen" : "Erneuern"}</button></div>
      </div>
      <div class="psl-steps pc-acc-steps${open ? "" : " hidden"}" data-key="${esc(r.key)}">
        <ol>
          <li>Ein privates Fenster öffnen (vorher alle anderen privaten Fenster schließen) und bei <a href="https://www.playstation.com/de-de/" target="_blank" rel="noopener">playstation.com</a> mit <b>${name}</b> anmelden.</li>
          <li>Im selben Fenster die <a href="https://ca.account.sony.com/api/v1/ssocookie" target="_blank" rel="noopener">Token-Seite</a> öffnen, alles markieren und kopieren.</li>
          <li>Hier einfügen:</li>
        </ol>
        <div class="tr-step-input">
          <input type="password" autocomplete="off" spellcheck="false" placeholder="Hier einfügen (Strg+V)" aria-label="Neuer Token für ${name}">
          <button class="small" type="button" data-act="renew">Erneuern</button>
        </div>
        <div class="msg"></div>
      </div>`;
  }).join("");
  const miss = _pl.missing || [];
  $("psl-missing").innerHTML = miss.length
    ? "Noch nicht verbunden: " + miss.map(m => `<a href="/${m.where}">${esc(m.role)}</a>`).join(" · ")
      + (miss.some(m => m.role === "Community") ? ". Ein eigenes Community-Konto ist optional, entlastet aber den Tracker." : ".")
    : "";
}

async function plRenew(key, steps) {
  const input = steps.querySelector("input"), btn = steps.querySelector('[data-act="renew"]'), msg = steps.querySelector(".msg");
  const npsso = input.value.trim();
  if (!npsso) { input.focus(); return; }
  btn.disabled = true;
  msg.className = "msg";
  msg.textContent = "Prüfe den Token …";
  try {
    const r = await api(`/api/psn/logins/${encodeURIComponent(key)}/renew`, "POST", { npsso });
    _pl.logins = r.logins;
    _plOpen = "";
    input.blur();
    renderPsnLogins();
    const row = r.logins.find(x => x.key === key);
    toast(`Anmeldung von ${(row && row.online_id) || "dem Konto"} erneuert` + (row && row.expires_at ? `, gültig bis ${plDay(row.expires_at)}.` : "."));
  } catch (e) {
    msg.className = "msg err";
    msg.textContent = e.message;
    btn.disabled = false;
  }
}

document.addEventListener("click", e => {
  const b = e.target.closest("#psl-list [data-act]");
  if (!b) return;
  const key = b.closest("[data-key]").dataset.key;
  if (b.dataset.act === "toggle") {
    _plOpen = _plOpen === key ? "" : key;
    if (document.activeElement) document.activeElement.blur();
    renderPsnLogins();
    if (_plOpen) setTimeout(() => { const i = $("psl-list").querySelector(`.psl-steps[data-key="${key}"] input`); if (i) i.focus(); }, 0);
  } else if (b.dataset.act === "renew") {
    plRenew(key, b.closest(".psl-steps"));
  }
});
document.addEventListener("keydown", e => {
  if (e.key !== "Enter") return;
  const i = e.target.closest && e.target.closest("#psl-list .psl-steps input");
  if (i) plRenew(i.closest(".psl-steps").dataset.key, i.closest(".psl-steps"));
});

function psnLoginsViewChanged() {
  clearInterval(_plTimer);
  if (location.hash.startsWith("#settings/psn")) {
    loadPsnLogins();
    _plTimer = setInterval(loadPsnLogins, 30000);
  }
}
window.addEventListener("hashchange", psnLoginsViewChanged);
document.querySelector('.seg[data-view="settings"]').addEventListener("click", () => setTimeout(psnLoginsViewChanged, 0));
psnLoginsViewChanged();
