(() => {
  const $ = (id) => document.getElementById(id);

  const toggleBtn = $("chatToggleBtn");
  const topbarBtn = $("topbarChatBtn");
  const drawer = $("riderChatDrawer");
  const closeBtn = $("chatCloseBtn");
  const messagesEl = $("chatMessages");
  const inputEl = $("chatInput");
  const sendBtn = $("chatSendBtn");
  const voiceBtn = $("chatVoiceBtn");
  const testSoundBtn = $("chatTestSoundBtn");
  const badgeEl = $("chatUnreadBadge");

  if (!drawer || !messagesEl || !inputEl) return;

  let unreadCount = 0;

  function setDrawerOpen(open) {
    drawer.classList.toggle("open", open);
    if (open) {
      unreadCount = 0;
      if (badgeEl) {
        badgeEl.textContent = "0";
        badgeEl.style.display = "none";
      }
      setTimeout(() => inputEl.focus(), 120);
    }
  }

  function appendMessage(role, text, severity = "") {
    const bubble = document.createElement("div");
    bubble.className = `chat-msg ${role}${severity ? ` sev-${severity}` : ""}`;
    const time = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    bubble.innerHTML = `
      <div class="chat-msg-text"></div>
      <div class="chat-msg-time">${time}</div>
    `;
    bubble.querySelector(".chat-msg-text").textContent = text;
    messagesEl.appendChild(bubble);
    messagesEl.scrollTop = messagesEl.scrollHeight;

    if (!drawer.classList.contains("open") && role === "bot" && severity) {
      unreadCount++;
      if (badgeEl) {
        badgeEl.textContent = String(unreadCount);
        badgeEl.style.display = "inline-grid";
      }
    }
  }

  async function sendChat(textOverride = null) {
    const msg = (textOverride ?? inputEl.value).trim();
    if (!msg) return;
    if (textOverride === null) inputEl.value = "";

    window.SawariSound?.unlock();
    appendMessage("user", msg);

    const locs = window.SawariRider?.getLocations?.() || {};
    const speakReply = Boolean($("speakHazardToggle")?.checked);

    try {
      const r = await fetch("/api/rider/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: msg,
          current_start: locs.startLoc?.name || "Kathmandu",
          current_end: locs.endLoc?.name || "Pokhara",
          speak_reply: speakReply,
        }),
      });
      const data = await r.json();
      if (!r.ok) {
        appendMessage("bot", data.detail || "Sorry, I could not process that request.", "warning");
        return;
      }

      appendMessage("bot", data.reply || "Done.");

      if (data.beep === "chime") {
        window.SawariSound?.playChime(speakReply && data.action === "set_route" ? `Route ready from ${data.start.name} to ${data.end.name}.` : "");
      }

      if (data.action === "set_route" && data.route) {
        window.SawariRider?.applyComputedRoute?.(data.route);
        if (data.auto_start) {
          setTimeout(() => window.SawariRider?.startRide?.(), 250);
        }
      } else if (data.action === "start_ride") {
        window.SawariRider?.startRide?.();
      } else if (data.action === "pause_ride") {
        window.SawariRider?.pauseRide?.();
      } else if (data.action === "reset_ride") {
        window.SawariRider?.resetRide?.();
      } else if (data.action === "clear_hazards") {
        window.SawariRider?.clearHazards?.();
      } else if (data.action === "trigger_hazard") {
        window.SawariRider?.triggerHazardAhead?.(data.hazard_type || "road_block");
      }
    } catch (_) {
      appendMessage("bot", "Network error talking to assistant.", "warning");
    }
  }

  function startVoicePrompt() {
    window.SawariSound?.unlock();
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      appendMessage("bot", "Voice input requires Chrome/Edge/Safari SpeechRecognition. Please type your route.", "warning");
      return;
    }
    const rec = new SR();
    rec.lang = "en-US";
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    if (voiceBtn) voiceBtn.textContent = "Listening...";
    rec.onresult = (ev) => {
      const text = ev.results?.[0]?.[0]?.transcript || "";
      if (voiceBtn) voiceBtn.textContent = "🎤";
      if (text) sendChat(text);
    };
    rec.onerror = () => {
      if (voiceBtn) voiceBtn.textContent = "🎤";
    };
    rec.onend = () => {
      if (voiceBtn) voiceBtn.textContent = "🎤";
    };
    rec.start();
  }

  if (toggleBtn) toggleBtn.addEventListener("click", () => setDrawerOpen(!drawer.classList.contains("open")));
  if (topbarBtn) topbarBtn.addEventListener("click", () => setDrawerOpen(!drawer.classList.contains("open")));
  if (closeBtn) closeBtn.addEventListener("click", () => setDrawerOpen(false));
  if (sendBtn) sendBtn.addEventListener("click", () => sendChat());
  if (voiceBtn) voiceBtn.addEventListener("click", startVoicePrompt);

  if (testSoundBtn) {
    testSoundBtn.addEventListener("click", () => {
      window.SawariSound?.unlock();
      window.SawariSound?.playHazardBeep("Hazard sound alert test on browser and device speaker.");
      window.SawariSound?.triggerDeviceAlert("hazard", "Hazard alert speaker test active.");
      appendMessage("bot", "🔊 Tested hazard beep + voice alert on browser speakers and ESP32 speaker.", "success");
    });
  }

  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter") sendChat();
  });

  document.querySelectorAll(".chat-quick-chip").forEach((chip) => {
    chip.addEventListener("click", () => sendChat(chip.dataset.prompt || chip.textContent));
  });

  // Expose live alert logger for rider.js simulation events
  window.SawariChat = {
    pushAlert(severity, text) {
      appendMessage("bot", text, severity);
    },
    open() {
      setDrawerOpen(true);
    },
  };
})();
