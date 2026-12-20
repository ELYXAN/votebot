// Gemeinsame Darstellung des Live-Chats (Dashboard und OBS-Overlay):
// Plattform-Logo, Name in Farbe, Text mit Twitch- und 7TV-Emotes (Zero-Width übereinander).
const ChatRender = (() => {
  const LOGO = {
    twitch: '<svg viewBox="0 0 24 24" aria-label="Twitch"><path fill="#9146ff" d="M4.3 2 3 5.4v14.1h4.7V22h2.7l2.5-2.5h3.8l5-5V2zm15.3 11.5-2.9 2.9h-4.6l-2.5 2.5v-2.5H5.8V3.8h13.8z"/><path fill="#9146ff" d="M16.3 6.9h-1.9v5.4h1.9zm-5.1 0H9.3v5.4h1.9z"/></svg>',
    youtube: '<svg viewBox="0 0 24 24" aria-label="YouTube"><rect x="1.5" y="4.5" width="21" height="15" rx="4.5" fill="#ff0033"/><path d="M10 8.6v6.8l5.8-3.4z" fill="#fff"/></svg>',
    tiktok: '<svg viewBox="0 0 24 24" aria-label="TikTok"><path d="M15.6 3.2c.4 2.1 1.8 3.6 3.9 3.8v3a7 7 0 0 1-3.9-1.2v6.3a5.4 5.4 0 1 1-5.4-5.4c.3 0 .6 0 .9.1v3.1a2.4 2.4 0 1 0 1.5 2.2V3.2z" fill="#25f4ee" transform="translate(-.6 -.5)"/><path d="M15.6 3.2c.4 2.1 1.8 3.6 3.9 3.8v3a7 7 0 0 1-3.9-1.2v6.3a5.4 5.4 0 1 1-5.4-5.4c.3 0 .6 0 .9.1v3.1a2.4 2.4 0 1 0 1.5 2.2V3.2z" fill="#fe2c55" transform="translate(.6 .5)"/><path d="M15.6 3.2c.4 2.1 1.8 3.6 3.9 3.8v3a7 7 0 0 1-3.9-1.2v6.3a5.4 5.4 0 1 1-5.4-5.4c.3 0 .6 0 .9.1v3.1a2.4 2.4 0 1 0 1.5 2.2V3.2z" fill="#fff"/></svg>',
  };
  const NAME = { twitch: "Twitch", youtube: "YouTube", tiktok: "TikTok" };
  const ROLE = { owner: "Streamer", mod: "Mod", vip: "VIP", sub: "Abo" };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // Nur Bilder der bekannten Emote-Server einbinden.
  const safeUrl = (u) => /^https:\/\/(cdn\.7tv\.app|static-cdn\.jtvnw\.net)\//.test(u || "") ? u : "";
  const safeColor = (c) => /^#[0-9a-f]{6}$/i.test(c || "") ? c : "#c8ced8";

  function parts(list) {
    let html = "";
    for (let i = 0; i < list.length; i++) {
      const p = list[i];
      if (p.t !== "emote") { html += esc(p.v); continue; }
      const url = safeUrl(p.url);
      if (!url) { html += esc(p.name); continue; }
      // Zero-Width-Emotes der nachfolgenden Wörter in denselben Stapel legen.
      let stack = `<img class="emote" src="${esc(url)}" alt="${esc(p.name)}" title="${esc(p.name)}">`;
      while (list[i + 1] && list[i + 1].t === "emote" && list[i + 1].zw && safeUrl(list[i + 1].url)
             || (list[i + 1] && list[i + 1].t === "text" && !list[i + 1].v.trim() && list[i + 2] && list[i + 2].t === "emote" && list[i + 2].zw)) {
        if (list[i + 1].t === "text") i++;
        i++;
        stack += `<img class="emote zw" src="${esc(safeUrl(list[i].url))}" alt="${esc(list[i].name)}" title="${esc(list[i].name)}">`;
      }
      html += `<span class="emote-stack">${stack}</span>`;
    }
    return html;
  }

  function message(m, { logos = true } = {}) {
    const color = safeColor(m.color);
    // Twitch: Badges als Bilder wie im Twitch-Chat; sonst (YouTube) Rolle als kleines Schild.
    const badges = (m.badges || []).filter(b => safeUrl(b.url))
      .map(b => `<img class="cm-badge" src="${esc(b.url)}" alt="${esc(b.title)}" title="${esc(b.title)}">`).join("");
    const role = badges || (ROLE[m.role] ? `<span class="cm-role r-${esc(m.role)}">${ROLE[m.role]}</span>` : "");
    const hl = m.highlight && m.highlight !== "action" ? `<span class="cm-hl">${esc(m.highlight)}</span>` : "";
    const filtered = m.hidden ? `<span class="cm-filtered" title="Ausgeblendet im Overlay">${esc(m.hidden)}</span>` : "";
    return `<div class="cm p-${esc(m.platform)}${m.highlight ? " hl" : ""}${m.highlight === "action" ? " action" : ""}${m.hidden ? " filtered" : ""}" data-id="${esc(m.id)}">` +
      (logos && LOGO[m.platform] ? `<span class="cm-logo" title="${NAME[m.platform]}">${LOGO[m.platform]}</span>` : "") +
      `<span class="cm-body">${role}${hl}<b class="cm-user" data-no-i18n style="color:${color}">${esc(m.user)}</b>` +
      `<span class="cm-sep">${m.highlight === "action" ? " " : ": "}</span>` +
      `<span class="cm-text" data-no-i18n${m.highlight === "action" ? ` style="color:${color}"` : ""}>${parts(m.parts || [])}</span>${filtered}</span></div>`;
  }

  return { message, LOGO, NAME };
})();
