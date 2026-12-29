/* Sprache des Dashboards. Tally ist auf Deutsch geschrieben; ist Englisch gewählt,
   übersetzt dieses Skript alles, was angezeigt wird, anhand von i18n-en.js
   (window.TALLY_EN: deutscher Text → englischer Text, {} steht für eingesetzte Werte).
   Ein MutationObserver erfasst auch alles, was die Skripte später einfügen.
   Muss im <head> nach i18n-en.js und vor allen anderen Skripten stehen. */
(function () {
  "use strict";
  const LANGS = ["de", "en"];
  function pick() {
    try {
      const q = new URLSearchParams(location.search).get("lang");
      if (LANGS.includes(q)) return q;
      const s = localStorage.getItem("tally-lang");
      if (LANGS.includes(s)) return s;
    } catch (e) { /* localStorage gesperrt */ }
    return "de";
  }
  const lang = pick();
  window.TALLY_LANG = lang;
  document.documentElement.lang = lang;
  window.setLanguage = function (next) {
    if (!LANGS.includes(next)) return;
    try { localStorage.setItem("tally-lang", next); } catch (e) { /* egal */ }
    const u = new URL(location.href);
    u.searchParams.delete("lang");
    history.replaceState(null, "", u);
    location.reload();   // alle Texte kommen frisch; location.replace lädt bei gleicher Adresse mit #… nicht neu
  };
  const dict = window.TALLY_EN || {};
  if (lang !== "en") { window.tr = (s) => s; return; }

  // --- Wörterbuch vorbereiten ---
  const norm = (s) => s.replace(/\s+/g, " ").trim();
  const exact = new Map();
  const patterns = [];
  const esc = (s) => s.replace(/[.*+?^$()|[\]\\]/g, "\\$&");
  for (const [de, en] of Object.entries(dict)) {
    const key = norm(de.replace(/\\n/g, " "));
    const val = en.replace(/\\n/g, "\n");
    if (/\{\d*\}/.test(key)) {
      const parts = key.split(/\{\d*\}/);
      const literal = parts.reduce((a, b) => (b.length > a.length ? b : a), "");
      patterns.push({
        re: new RegExp("^" + parts.map((p) => esc(p).replace(/\{/g, "\\{").replace(/\}/g, "\\}")).join("([\\s\\S]+?)") + "$"),
        literal, val, n: parts.length - 1,
        // Muster mit wenig festem Text (z. B. „{} von {}“) dürfen nur Zahlen oder kurze Namen
        // einsetzen, sonst würden sie mitten in fremden Sätzen greifen.
        loose: parts.join("").replace(/[^A-Za-zÄÖÜäöüß]/g, "").length < 8,
      });
    } else {
      exact.set(key, val);
    }
  }
  patterns.sort((a, b) => b.literal.length - a.literal.length);   // genauere Muster zuerst

  function fill(val, groups) {
    let i = 0;
    return val.replace(/\{(\d*)\}/g, (m, d) => {
      const g = groups[d === "" ? i++ : Number(d)];
      return g === undefined ? "" : translate(g, true);
    });
  }
  const cache = new Map();
  function translate(text, inner) {
    if (!text || !/[A-Za-zÄÖÜäöüß]/.test(text)) return text;
    const key = norm(text);
    if (!key) return text;
    let out = exact.get(key);
    if (out === undefined) {
      if (cache.has(key)) out = cache.get(key);
      else {
        out = null;
        for (const p of patterns) {
          if (p.literal && !key.includes(p.literal)) continue;
          const m = p.re.exec(key);
          if (m && p.loose && m.slice(1).some((g) => !/\d/.test(g) && g.split(" ").length > 3)) continue;
          if (m) { out = fill(p.val, m.slice(1)); break; }
        }
        if (cache.size > 5000) cache.clear();
        cache.set(key, out);
      }
    }
    if (out == null) return text;
    if (inner) return out;
    // Leerzeichen am Rand erhalten (Text zwischen Tags)
    // Fängt die Übersetzung mit einem Satzzeichen an („ ein.“ → „.“), fällt das Leerzeichen davor weg.
    const lead = /^\s/.test(text) && !/^[.,;:!?)]/.test(out) ? text.match(/^\s+/)[0].replace(/\n/g, " ") : "";
    const trail = /\s$/.test(text) ? text.match(/\s+$/)[0].replace(/\n/g, " ") : "";
    return lead + out + trail;
  }
  window.tr = (s) => (typeof s === "string" ? translate(s) : s);

  // --- DOM übersetzen ---
  const SKIP = new Set(["SCRIPT", "STYLE", "TEXTAREA", "CODE", "PRE"]);
  const ATTRS = ["placeholder", "title", "aria-label", "data-tip", "alt"];
  const done = new WeakMap();   // Textknoten → zuletzt geschriebene Übersetzung
  function skipEl(el) {
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      if (SKIP.has(e.tagName) || e.isContentEditable || e.hasAttribute("data-no-i18n")) return true;
    }
    return false;
  }
  function doText(node) {
    const v = node.data;
    if (done.get(node) === v) return;
    const out = translate(v);
    if (out !== v) node.data = out;
    done.set(node, out);
  }
  function doAttrs(el) {
    for (const a of ATTRS) {
      const v = el.getAttribute(a);
      if (v) { const out = translate(v); if (out !== v) el.setAttribute(a, out); }
    }
    if (el.tagName === "INPUT" && (el.type === "button" || el.type === "submit") && el.value) {
      const out = translate(el.value); if (out !== el.value) el.value = out;
    }
  }
  function walk(root) {
    if (root.nodeType === 3) { if (!skipEl(root.parentElement)) doText(root); return; }
    if (root.nodeType !== 1 || skipEl(root)) return;
    doAttrs(root);
    const it = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode: (n) => (n.nodeType === 1 && (SKIP.has(n.tagName) || n.hasAttribute("data-no-i18n"))
        ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
    });
    for (let n = it.nextNode(); n; n = it.nextNode()) {
      if (n.nodeType === 3) doText(n); else doAttrs(n);
    }
  }
  const mo = new MutationObserver((list) => {
    for (const m of list) {
      if (m.type === "childList") m.addedNodes.forEach(walk);
      else if (m.type === "characterData") { if (!skipEl(m.target.parentElement)) doText(m.target); }
      else if (m.type === "attributes") { if (!skipEl(m.target)) doAttrs(m.target); }
    }
  });
  mo.observe(document.documentElement, {
    childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS.concat(["value"]),
  });
  document.addEventListener("DOMContentLoaded", () => { walk(document.body); document.title = translate(document.title); });

  // --- Dialoge, Zahlen und Daten ---
  for (const fn of ["alert", "confirm", "prompt"]) {
    const orig = window[fn];
    window[fn] = function (msg, ...rest) { return orig.call(window, translate(String(msg ?? "")), ...rest); };
  }
  const swap = (loc) => (loc === "de-DE" || loc === "de" ? "en-US" : loc);
  for (const [proto, names] of [[Number.prototype, ["toLocaleString"]],
    [Date.prototype, ["toLocaleString", "toLocaleDateString", "toLocaleTimeString"]]]) {
    for (const name of names) {
      const orig = proto[name];
      proto[name] = function (loc, opts) { return orig.call(this, swap(loc), opts); };
    }
  }
})();
