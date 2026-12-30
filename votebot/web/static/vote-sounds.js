// Töne für die Vote-Einblendungen, im Browser erzeugt (Web Audio, keine Dateien).
// Je seltener, desto reicher: Häufig = kurzes „Pling“, Legendär = Fanfare mit Funkeln.
// Dazu „platinum“ (große Platin-Feier) und „bling“ (Platin aus der PSN-Community).
// Genutzt von den OBS-Overlays (votes, platinum, community) und vom Test-Knopf im Dashboard.
const TallySounds = (() => {
  let ctx = null;
  function audio() {
    ctx = ctx || new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state === "suspended") ctx.resume();
    return ctx;
  }
  const note = (semis) => 523.25 * Math.pow(2, semis / 12);   // 0 = C5

  // Ein Ton mit weicher Hüllkurve; optional gleitend (f2) und gefiltert (Blech-Klang).
  function tone(c, out, { f, t, dur, type = "sine", gain = 0.25, f2 = null, attack = 0.012, lp = null, vibrato = 0 }) {
    const o = c.createOscillator(), g = c.createGain();
    o.type = type;
    o.frequency.setValueAtTime(f, t);
    if (f2) o.frequency.exponentialRampToValueAtTime(f2, t + dur);
    if (vibrato) {
      const lfo = c.createOscillator(), lg = c.createGain();
      lfo.frequency.value = 5.5; lg.gain.value = f * vibrato;
      lfo.connect(lg).connect(o.frequency);
      lfo.start(t); lfo.stop(t + dur + 0.05);
    }
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(gain, t + attack);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    let node = o.connect(g);
    if (lp) {
      const fl = c.createBiquadFilter();
      fl.type = "lowpass"; fl.frequency.value = lp; fl.Q.value = 0.8;
      node = node.connect(fl);
    }
    node.connect(out);
    o.start(t); o.stop(t + dur + 0.05);
  }

  // Funkeln: viele kurze, hohe Töne verteilt über eine Zeitspanne.
  function sparkle(c, out, t, n, span, gain = 0.06) {
    for (let i = 0; i < n; i++) {
      const at = t + Math.random() * span;
      tone(c, out, { f: 1800 + Math.random() * 2600, t: at, dur: 0.12 + Math.random() * 0.1, type: "triangle", gain, attack: 0.004 });
    }
  }

  // Heller Glockenton: Grundton plus leicht verstimmte Obertöne, die schneller verklingen.
  function bell(c, out, { f, t, dur, gain }) {
    [[1, 1, 1], [2.003, 0.45, 0.7], [3.01, 0.22, 0.45], [5.42, 0.1, 0.2]].forEach(([mult, level, len]) =>
      tone(c, out, { f: f * mult, t, dur: dur * len, gain: gain * level, attack: 0.003 }));
  }

  function echo(c, out, time = 0.17, feedback = 0.3) {
    const d = c.createDelay(1), fb = c.createGain(), wet = c.createGain();
    d.delayTime.value = time; fb.gain.value = feedback; wet.gain.value = 0.35;
    d.connect(fb).connect(d);
    d.connect(wet).connect(out);
    return d;
  }

  function play(rarity, volume = 70) {
    let c;
    try { c = audio(); } catch (e) { return; }
    const t = c.currentTime + 0.03;
    const master = c.createGain();
    master.gain.value = Math.max(0, Math.min(1, volume / 100)) * 2.2;   // Spitze bei 100 %: ca. 0,45–0,8
    master.connect(c.destination);
    // Alles geht direkt raus; ab „Selten“ zusätzlich in ein leichtes Echo.
    const bus = c.createGain();
    bus.connect(master);
    if (["rare", "epic", "legendary", "bling"].includes(rarity)) bus.connect(echo(c, master));

    if (rarity === "common") {
      tone(c, bus, { f: note(7), t, dur: 0.22, gain: 0.22 });
      tone(c, bus, { f: note(12), t: t + 0.07, dur: 0.3, gain: 0.18 });
    } else if (rarity === "uncommon") {
      [0, 4, 7].forEach((s, i) => tone(c, bus, { f: note(s), t: t + i * 0.085, dur: 0.32, type: "triangle", gain: 0.22 }));
      tone(c, bus, { f: note(12), t: t + 0.26, dur: 0.45, gain: 0.14 });
    } else if (rarity === "rare") {
      [0, 4, 7, 12].forEach((s, i) => {
        tone(c, bus, { f: note(s), t: t + i * 0.075, dur: 0.4, type: "triangle", gain: 0.2 });
        tone(c, bus, { f: note(s + 12), t: t + i * 0.075, dur: 0.3, gain: 0.06 });
      });
      [0, 7, 16].forEach(s => tone(c, bus, { f: note(s), t: t + 0.32, dur: 0.9, gain: 0.08, attack: 0.05 }));
      sparkle(c, bus, t + 0.3, 4, 0.4);
    } else if (rarity === "epic") {
      tone(c, bus, { f: 260, f2: 1040, t, dur: 0.32, type: "triangle", gain: 0.12 });
      [0, 3, 7, 10, 12, 15].forEach((s, i) => tone(c, bus, { f: note(s), t: t + 0.18 + i * 0.06, dur: 0.35, type: "triangle", gain: 0.17 }));
      [0, 7, 12, 15].forEach(s => tone(c, bus, { f: note(s - 12), t: t + 0.55, dur: 1.3, type: "sawtooth", lp: 1800, gain: 0.07, attack: 0.08, vibrato: 0.004 }));
      sparkle(c, bus, t + 0.5, 8, 0.8);
    } else if (rarity === "platinum") {   // Platin-Feier: lange Fanfare, großer Schlussakkord, Funkelregen
      tone(c, bus, { f: 80, f2: 34, t, dur: 0.9, gain: 0.4, attack: 0.005 });
      [[0, 0], [0, 0.16], [0, 0.32], [4, 0.48], [7, 0.8], [4, 1.1], [7, 1.26]].forEach(([s, at], i) =>
        tone(c, bus, { f: note(s - 12), t: t + at, dur: i === 4 ? 0.28 : 0.14, type: "sawtooth", lp: 2600, gain: 0.15 }));
      tone(c, bus, { f: 70, f2: 36, t: t + 1.5, dur: 0.8, gain: 0.34, attack: 0.005 });
      [0, 4, 7, 12, 16, 19].forEach(s => tone(c, bus, { f: note(s - 12), t: t + 1.5, dur: 3.2, type: "sawtooth", lp: 2800, gain: 0.06, attack: 0.05, vibrato: 0.005 }));
      [12, 16, 19, 24, 28, 31].forEach((s, i) => tone(c, bus, { f: note(s), t: t + 1.5 + i * 0.07, dur: 0.8, type: "triangle", gain: 0.09 }));
      sparkle(c, bus, t + 1.5, 28, 2.6, 0.06);
    } else if (rarity === "bling") {   // Community-Platin: zwei schnelle Glocken, dann ein glitzernder Akkord
      bell(c, bus, { f: note(11), t, dur: 0.5, gain: 0.13 });
      bell(c, bus, { f: note(16), t: t + 0.09, dur: 0.6, gain: 0.14 });
      [12, 19, 23, 28].forEach((s, i) => bell(c, bus, { f: note(s), t: t + 0.24 + i * 0.045, dur: 2.2 - i * 0.2, gain: 0.1 }));
      sparkle(c, bus, t + 0.3, 14, 1.1, 0.035);
    } else {   // legendary: Fanfare (kurz-kurz-lang), großer Akkord, tiefer Schlag, viel Funkeln
      tone(c, bus, { f: 90, f2: 40, t, dur: 0.6, gain: 0.35, attack: 0.005 });
      [[0, 0], [0, 0.14], [7, 0.28]].forEach(([s, at]) =>
        tone(c, bus, { f: note(s - 12), t: t + at, dur: at < 0.2 ? 0.12 : 0.3, type: "sawtooth", lp: 2400, gain: 0.16 }));
      [0, 4, 7, 12, 16].forEach(s => tone(c, bus, { f: note(s - 12), t: t + 0.6, dur: 1.8, type: "sawtooth", lp: 2600, gain: 0.07, attack: 0.04, vibrato: 0.005 }));
      [12, 16, 19, 24].forEach((s, i) => tone(c, bus, { f: note(s), t: t + 0.6 + i * 0.07, dur: 0.6, type: "triangle", gain: 0.1 }));
      sparkle(c, bus, t + 0.6, 16, 1.4, 0.07);
    }
  }

  return { play, unlock: () => { try { audio(); } catch (e) {} } };
})();
