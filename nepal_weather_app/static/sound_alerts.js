(() => {
  let audioCtx = null;

  function getAudioCtx() {
    if (!audioCtx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (Ctx) audioCtx = new Ctx();
    }
    if (audioCtx && audioCtx.state === "suspended") {
      audioCtx.resume().catch(() => {});
    }
    return audioCtx;
  }

  function unlock() {
    getAudioCtx();
  }

  ["pointerdown", "touchstart", "keydown", "click"].forEach((ev) => {
    window.addEventListener(ev, unlock, { passive: true, once: false });
  });

  function isEnabled() {
    const toggle = document.getElementById("speakHazardToggle");
    return toggle ? Boolean(toggle.checked) : true;
  }

  function playSequence(notes, wave = "triangle", gainPeak = 0.28) {
    if (!isEnabled()) return;
    const ctx = getAudioCtx();
    if (!ctx) return;

    let t = ctx.currentTime + 0.01;
    notes.forEach(([freq, dur]) => {
      if (freq > 0) {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = wave;
        osc.frequency.setValueAtTime(freq, t);

        gain.gain.setValueAtTime(0.0001, t);
        gain.gain.linearRampToValueAtTime(gainPeak, t + 0.012);
        gain.gain.setValueAtTime(gainPeak, Math.max(t + 0.015, t + dur - 0.018));
        gain.gain.exponentialRampToValueAtTime(0.0001, t + dur);

        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(t);
        osc.stop(t + dur + 0.01);
      }
      t += dur;
    });
  }

  function speakBrowser(text, delayMs = 380) {
    if (!isEnabled() || !text || !("speechSynthesis" in window)) return;
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(text);
      utter.rate = 1.04;
      utter.pitch = 1.0;
      utter.volume = 1.0;
      setTimeout(() => {
        try {
          window.speechSynthesis.speak(utter);
        } catch (_) {}
      }, delayMs);
    } catch (_) {}
  }

  function playHazardBeep(spokenText = "") {
    playSequence(
      [
        [988, 0.11],
        [0, 0.05],
        [1318, 0.11],
        [0, 0.05],
        [988, 0.13],
      ],
      "square",
      0.22
    );
    if (spokenText) speakBrowser(spokenText, 480);
  }

  function playBlockedAlarm(spokenText = "") {
    playSequence(
      [
        [880, 0.14],
        [0, 0.06],
        [520, 0.20],
        [0, 0.06],
        [520, 0.22],
      ],
      "sawtooth",
      0.22
    );
    if (spokenText) speakBrowser(spokenText, 680);
  }

  function playChime(spokenText = "") {
    playSequence(
      [
        [660, 0.10],
        [0, 0.03],
        [880, 0.15],
      ],
      "triangle",
      0.2
    );
    if (spokenText) speakBrowser(spokenText, 300);
  }

  async function triggerDeviceAlert(pattern = "hazard", text = "") {
    if (!isEnabled()) return;
    try {
      await fetch("/api/esp32/alert-sound", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pattern, text }),
      });
    } catch (_) {}
  }

  window.SawariSound = {
    unlock,
    isEnabled,
    playHazardBeep,
    playBlockedAlarm,
    playChime,
    speakBrowser,
    triggerDeviceAlert,
  };
})();
