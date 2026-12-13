(() => {
  const ICON_EMOJI = {
    sun: "☀️",
    partly_cloudy: "⛅",
    cloud: "☁️",
    rain: "🌧️",
    storm: "⛈️",
    snow: "❄️",
    fog: "🌫️",
  };

  let currentWeather = null;
  let searchTimer = null;

  const $ = (id) => document.getElementById(id);

  function appendLog(dir, text) {
    const box = $("serialConsole");
    if (!box) return;
    const line = document.createElement("div");
    line.className = dir === "tx" ? "log-tx" : dir === "rx" ? "log-rx" : "log-sys";
    const ts = new Date().toLocaleTimeString();
    line.textContent = `[${ts}] [${dir.toUpperCase()}] ${text}`;
    box.appendChild(line);
    while (box.children.length > 80) box.removeChild(box.firstChild);
    box.scrollTop = box.scrollHeight;
  }

  function updateEspStatus(st) {
    const dot = $("espDot");
    const txt = $("espStatusText");
    const flags = $("hwFlags");
    const sel = $("portSelect");

    const pill = $("espStatusPill");
    if (st.connected) {
      dot.classList.add("online");
      txt.textContent = `ESP32: ${st.port} (OLED ${st.oled_ready ? st.oled_addr : "ERR"})`;
    } else {
      dot.classList.remove("online");
      txt.textContent = st.last_error ? `ESP32: Disconnected (Check Log)` : "ESP32: Disconnected";
    }
    if (pill) {
      pill.title = st.last_error || (st.connected ? `Connected on ${st.port}` : "Click Connect ESP32 below");
    }

    flags.textContent = `OLED: ${st.oled_ready ? "OK (" + st.oled_addr + ")" : "Not Ready"} | Speaker: ${st.speaker_ready ? "OK" : "--"} | Mic: ${st.mic_ready ? "OK" : "--"}${st.last_error ? " • " + st.last_error : ""}`;

    if (Array.isArray(st.available_ports) && sel) {
      const prev = sel.value;
      sel.innerHTML = "";
      if (st.available_ports.length === 0) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No COM ports detected";
        sel.appendChild(opt);
      } else {
        st.available_ports.forEach((p) => {
          const opt = document.createElement("option");
          opt.value = p.device;
          opt.textContent = `${p.device} — ${p.description}${p.is_esp32 ? " [ESP32]" : ""}`;
          sel.appendChild(opt);
        });
        if (st.port) sel.value = st.port;
        else if (prev) sel.value = prev;
      }
    }
  }

  function renderWeather(data) {
    currentWeather = data;
    const cur = data.current;
    const aqi = data.aqi;
    const loc = data.location || {};

    $("wCity").textContent = data.city;
    $("wMeta").textContent = loc.district
      ? `${loc.type || "Municipality"} • ${loc.district}, ${loc.province || "Nepal"}`
      : `Nepal • Lat ${data.lat}, Lon ${data.lon}`;
    $("wIcon").textContent = ICON_EMOJI[cur.icon] || "🌤️";
    $("wTemp").textContent = `${cur.temp}°C`;
    $("wCondition").textContent = cur.condition;
    $("wHighLow").textContent = `${cur.high}° / ${cur.low}°C`;
    $("wCoords").textContent = `${data.lat.toFixed(4)}°N, ${data.lon.toFixed(4)}°E`;

    $("mFeels").textContent = `${cur.feels_like}°C`;
    $("mHumidity").textContent = `${cur.humidity}%`;
    $("mWind").textContent = `${cur.wind} km/h`;
    $("mPressure").textContent = `${cur.pressure} hPa`;

    $("aqiValue").textContent = aqi.us_aqi;
    $("aqiCategoryLabel").textContent = aqi.category;
    $("aqiCategoryLabel").style.color = aqi.color;
    $("aqiBadge").style.background = aqi.color;
    $("aqiBadge").style.color = aqi.us_aqi > 150 ? "#ffffff" : "#07111e";
    const pct = Math.min(98, Math.max(2, (aqi.us_aqi / 250) * 100));
    $("aqiPointer").style.left = `${pct}%`;

    $("aqiAdvice").textContent =
      aqi.us_aqi <= 50
        ? "Clean air — ideal for riding."
        : aqi.us_aqi <= 100
        ? "Moderate air quality."
        : "Elevated particulates — wear a riding mask.";

    $("mPm25").textContent = `${aqi.pm2_5} µg/m³`;
    $("mPm10").textContent = `${aqi.pm10} µg/m³`;
    $("mO3").textContent = `${aqi.o3} µg/m³`;
    $("mNo2").textContent = `${aqi.no2} µg/m³`;

    // 12-hour forecast
    const hStrip = $("hourlyStrip");
    hStrip.innerHTML = "";
    (data.hourly_12h || []).forEach((h) => {
      const div = document.createElement("div");
      div.className = "hour-card";
      div.innerHTML = `
        <div style="color:var(--muted); font-size:0.75rem;">${h.time}</div>
        <div style="font-size:1.35rem; margin:4px 0;">${ICON_EMOJI[h.icon] || "🌤️"}</div>
        <div style="font-weight:700;">${h.temp}°C</div>
        <div style="color:var(--accent); font-size:0.72rem;">${h.precip_prob}% rain</div>
      `;
      hStrip.appendChild(div);
    });

    // 5-day forecast
    const dList = $("dailyList");
    dList.innerHTML = "";
    (data.daily_5d || []).forEach((d) => {
      const row = document.createElement("div");
      row.className = "daily-row";
      row.innerHTML = `
        <div style="font-weight:600;">${d.date}</div>
        <div>${ICON_EMOJI[d.icon] || "🌤️"} ${d.condition}</div>
        <div style="color:var(--accent);">${d.precip_mm} mm</div>
        <div style="text-align:right; font-weight:700;">${d.high}° / ${d.low}°</div>
      `;
      dList.appendChild(row);
    });
  }

  async function loadWeather(params) {
    const qs = new URLSearchParams(params).toString();
    try {
      const r = await fetch(`/api/weather?${qs}`);
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        throw new Error(err.detail || "Failed to fetch weather");
      }
      const data = await r.json();
      renderWeather(data);
    } catch (e) {
      $("voiceStatusLabel").textContent = e.message;
    }
  }

  async function fetchAutocomplete(q) {
    const list = $("cityAutocomplete");
    const r = await fetch(`/api/search?q=${encodeURIComponent(q)}&limit=12`);
    if (!r.ok) return;
    const data = await r.json();
    list.innerHTML = "";
    if (!data.results.length) {
      list.classList.remove("open");
      return;
    }
    data.results.forEach((loc) => {
      const item = document.createElement("div");
      item.className = "ac-item";
      item.innerHTML = `
        <span class="ac-name">${loc.name}</span>
        <span class="ac-meta">${loc.type} • ${loc.district}</span>
      `;
      item.addEventListener("click", () => {
        $("citySearchInput").value = loc.name;
        list.classList.remove("open");
        loadWeather({ city: loc.name, lat: loc.lat, lon: loc.lon });
      });
      list.appendChild(item);
    });
    list.classList.add("open");
  }

  async function processVoiceTranscript(text, speakReply = true) {
    $("voiceStatusLabel").textContent = `Heard: "${text}"`;
    $("citySearchInput").value = text;
    try {
      const r = await fetch("/api/voice/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, speak_reply: speakReply }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || "City not matched");
      renderWeather(data);
      $("voiceStatusLabel").textContent = `Voice synced: ${data.city}`;
    } catch (e) {
      $("voiceStatusLabel").textContent = `Voice error: ${e.message}`;
    }
  }

  function startBrowserVoice() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      $("voiceStatusLabel").textContent = "Browser SpeechRecognition unsupported (try Chrome/Edge or ESP32 Mic).";
      return;
    }
    const rec = new SR();
    rec.lang = "en-US";
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    $("voiceStatusLabel").textContent = "Listening via Browser Mic...";
    rec.onresult = (ev) => {
      const text = ev.results[0][0].transcript;
      processVoiceTranscript(text, true);
    };
    rec.onerror = (ev) => {
      $("voiceStatusLabel").textContent = `Browser Mic error: ${ev.error}`;
    };
    rec.start();
  }

  async function triggerEspVoice() {
    $("voiceStatusLabel").textContent = "Recording 3s on ESP32 INMP441 mic...";
    try {
      const r = await fetch("/api/esp32/listen", { method: "POST" });
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        throw new Error(err.detail || "ESP32 not connected");
      }
    } catch (e) {
      $("voiceStatusLabel").textContent = e.message;
    }
  }

  async function speakCurrentWeather() {
    if (!currentWeather) return;
    const cur = currentWeather.current;
    const aqi = currentWeather.aqi;
    const text = `${currentWeather.city} weather is ${cur.condition}, temperature ${cur.temp} degrees Celsius, humidity ${cur.humidity} percent. US air quality index is ${aqi.us_aqi}, ${aqi.category}.`;
    const r = await fetch("/api/esp32/speak", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!r.ok) {
      const err = await r.json().catch(() => ({}));
      $("voiceStatusLabel").textContent = err.detail || "ESP32 speaker not connected";
    }
  }

  function initSSE() {
    const ev = new EventSource("/api/events");
    ev.onmessage = (msg) => {
      try {
        const payload = JSON.parse(msg.data);
        if (payload.type === "status") {
          updateEspStatus(payload);
        } else if (payload.type === "log") {
          appendLog(payload.dir || "sys", payload.text || "");
        } else if (payload.type === "voice_state") {
          if (payload.state === "listening") $("voiceStatusLabel").textContent = "ESP32 Mic listening (3s)...";
          else if (payload.state === "transcribing") $("voiceStatusLabel").textContent = "Transcribing ESP32 voice...";
        } else if (payload.type === "voice_transcript") {
          if (payload.ok && payload.text) {
            processVoiceTranscript(payload.text, true);
          } else {
            $("voiceStatusLabel").textContent = `ESP32 Mic: ${payload.error || "No speech detected"}`;
          }
        } else if (payload.type === "oled_scan") {
          appendLog("sys", `OLED_SCAN found: ${JSON.stringify(payload.found)} ready=${payload.oledReady}`);
        }
      } catch (_) {}
    };
  }

  // Event listeners
  const input = $("citySearchInput");
  input.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => fetchAutocomplete(input.value), 160);
  });
  input.addEventListener("focus", () => fetchAutocomplete(input.value));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      $("cityAutocomplete").classList.remove("open");
      loadWeather({ city: input.value.trim() || "Kathmandu" });
    }
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".autocomplete-wrap")) {
      $("cityAutocomplete").classList.remove("open");
    }
  });

  $("searchBtn").addEventListener("click", () => {
    $("cityAutocomplete").classList.remove("open");
    loadWeather({ city: input.value.trim() || "Kathmandu" });
  });

  document.querySelectorAll("#quickCities .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const c = chip.dataset.city;
      input.value = c;
      loadWeather({ city: c });
    });
  });

  $("browserVoiceBtn").addEventListener("click", startBrowserVoice);
  $("espVoiceBtn").addEventListener("click", triggerEspVoice);
  $("speakWeatherBtn").addEventListener("click", speakCurrentWeather);

  $("connectBtn").addEventListener("click", async () => {
    const port = $("portSelect").value || null;
    const r = await fetch("/api/esp32/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ port }),
    });
    const res = await r.json().catch(() => ({}));
    if (res.status) updateEspStatus(res.status);
    if (!res.ok && res.error) appendLog("sys", `Connect failed: ${res.error}`);
  });
  $("disconnectBtn").addEventListener("click", async () => {
    await fetch("/api/esp32/disconnect", { method: "POST" });
  });
  $("pingBtn").addEventListener("click", () => fetch("/api/esp32/ping", { method: "POST" }));
  $("oledScanBtn").addEventListener("click", () => fetch("/api/esp32/oled-scan", { method: "POST" }));
  $("customSpeakBtn").addEventListener("click", async () => {
    const text = $("customSpeakInput").value.trim();
    if (!text) return;
    await fetch("/api/esp32/speak", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
  });

  // Boot
  fetch("/api/esp32/status")
    .then((r) => r.json())
    .then((st) => {
      updateEspStatus(st);
      (st.logs || []).forEach((l) => appendLog(l.dir || "sys", l.text || ""));
    })
    .catch(() => {});

  initSSE();
  loadWeather({ city: "Kathmandu" });
})();
