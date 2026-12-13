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

  const MANEUVER_ARROW = {
    straight: "⬆️",
    left: "⬅️",
    right: "➡️",
    slight_left: "↖️",
    slight_right: "↗️",
    uturn: "↩️",
    reroute: "🔀",
    arrive: "🏁",
  };

  const $ = (id) => document.getElementById(id);

  // ---------------- Map Setup (Google Maps + OSM fallback) ----------------
  const map = L.map("riderMap", { zoomControl: true }).setView([27.95, 84.6], 8);

  const googleStreet = L.tileLayer("https://mt1.google.com/vt/lyrs=m&x={x}&y={y}&z={z}", {
    maxZoom: 20,
    attribution: "Map data &copy; Google",
  });
  const googleHybrid = L.tileLayer("https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}", {
    maxZoom: 20,
    attribution: "Map data &copy; Google",
  });
  const osmLayer = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap contributors",
  });

  googleStreet.addTo(map);
  let googleErrors = 0;
  googleStreet.on("tileerror", () => {
    googleErrors++;
    if (googleErrors > 6 && map.hasLayer(googleStreet)) {
      map.removeLayer(googleStreet);
      osmLayer.addTo(map);
    }
  });

  L.control.layers(
    {
      "Google Maps Street": googleStreet,
      "Google Satellite Hybrid": googleHybrid,
      "OpenStreetMap (Fallback)": osmLayer,
    },
    {},
    { position: "topleft" }
  ).addTo(map);

  // ---------------- Route & Marker State ----------------
  let startLoc = { name: "Kathmandu", lat: 27.7172, lon: 85.324 };
  let endLoc = { name: "Pokhara", lat: 28.2096, lon: 83.9856 };

  let activeRoute = null;     // { coords, distance_km, duration_min, steps, cities_along, alt }
  let primaryRouteBackup = null;
  let routeCoords = [];
  let cumDistances = [];
  let totalRouteKm = 0;

  let primaryLine = null;
  let blockedLine = null;
  let altLine = null;
  let hazardCircle = null;
  let hazardMarker = null;
  let startMarker = null;
  let endMarker = null;
  let riderMarker = null;
  let cityMarkersLayer = L.layerGroup().addTo(map);

  let simPlaying = false;
  let simTimer = null;
  let simIndex = 0;
  let currentPos = [startLoc.lat, startLoc.lon];
  let lastSyncedCity = "";
  let lastSyncTime = 0;
  let passedCities = [];
  let clickToBlockMode = false;
  let gpsWatchId = null;

  const riderIcon = L.divIcon({
    className: "rider-marker-icon",
    html: `<div style="width:24px;height:24px;border-radius:50%;background:#38bdf8;border:3px solid #fff;box-shadow:0 0 14px #38bdf8;display:grid;place-items:center;font-size:12px;">🏍️</div>`,
    iconSize: [24, 24],
    iconAnchor: [12, 12],
  });

  function haversineKm(lat1, lon1, lat2, lon2) {
    const R = 6371;
    const dLat = ((lat2 - lat1) * Math.PI) / 180;
    const dLon = ((lon2 - lon1) * Math.PI) / 180;
    const a =
      Math.sin(dLat / 2) ** 2 +
      Math.cos((lat1 * Math.PI) / 180) *
        Math.cos((lat2 * Math.PI) / 180) *
        Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
  }

  function computeCumDist(coords) {
    const out = [0];
    let total = 0;
    for (let i = 1; i < coords.length; i++) {
      total += haversineKm(coords[i - 1][0], coords[i - 1][1], coords[i][0], coords[i][1]);
      out.push(total);
    }
    return out;
  }

  function updateGoogleMapsLink(lat, lon) {
    const url = `https://www.google.com/maps/dir/?api=1&origin=${lat.toFixed(5)},${lon.toFixed(5)}&destination=${endLoc.lat.toFixed(5)},${endLoc.lon.toFixed(5)}&travelmode=driving`;
    $("googleMapsLink").href = url;
  }

  function updateCornerWeather(w) {
    if (!w) return;
    $("cwCity").textContent = w.city || "--";
    $("cwIcon").textContent = ICON_EMOJI[w.current?.icon] || "🌤️";
    $("cwTemp").textContent = `${w.current?.temp ?? "--"}°C`;
    $("cwCondition").textContent = w.current?.condition || "";
    const aqiVal = w.aqi?.us_aqi ?? "--";
    const aqiCol = w.aqi?.color || "#22c55e";
    const badge = $("cwAqi");
    badge.textContent = `AQI ${aqiVal}`;
    badge.style.background = aqiCol;
    badge.style.color = aqiVal > 150 ? "#fff" : "#07111e";
  }

  function renderCitiesPassed() {
    const list = $("citiesPassedList");
    $("citiesPassedCount").textContent = passedCities.length;
    if (!passedCities.length) {
      list.innerHTML = `<div style="font-size:0.8rem; color:var(--muted);">Waiting to enter first city...</div>`;
      return;
    }
    list.innerHTML = "";
    [...passedCities].reverse().forEach((c, idx) => {
      const div = document.createElement("div");
      div.className = `city-log-item${idx === 0 ? " current" : ""}`;
      div.innerHTML = `
        <div>
          <strong>${c.name}</strong>
          <div style="font-size:0.72rem; color:var(--muted);">${c.time}</div>
        </div>
        <div style="text-align:right;">
          <div>${ICON_EMOJI[c.icon] || "🌤️"} ${c.temp}°C</div>
          <div style="font-size:0.72rem; color:${c.aqiColor};">AQI ${c.aqi}</div>
        </div>
      `;
      list.appendChild(div);
    });
  }

  function findStepAtDistance(distKm) {
    const steps = activeRoute?.steps || [];
    if (!steps.length) return { maneuver: "straight", instruction: `Head toward ${endLoc.name}` };
    let chosen = steps[0];
    for (const s of steps) {
      if ((s.start_km || 0) <= distKm + 0.5) chosen = s;
      else break;
    }
    return chosen;
  }

  function findCityAtProgress(lat, lon, routeIdx) {
    const cities = activeRoute?.cities_along || [];
    if (!cities.length) return "";
    let best = cities[0];
    let bestD = 1e9;
    for (const c of cities) {
      const d = haversineKm(lat, lon, c.lat, c.lon);
      if (d < bestD) {
        bestD = d;
        best = c;
      }
    }
    return best.name;
  }

  async function syncRiderToBackend(lat, lon, distKmDone, totalKm, step, cityName, hazardLabel = "", force = false) {
    const now = Date.now();
    const cityChanged = cityName && cityName !== lastSyncedCity;
    if (!force && !cityChanged && now - lastSyncTime < 2200) return;

    lastSyncTime = now;
    const remKm = Math.max(0, totalKm - distKmDone);
    const ratio = totalKm > 0 ? remKm / totalKm : 0;
    const etaMin = Math.max(1, Math.round((activeRoute?.duration_min || 60) * ratio));
    const progress = totalKm > 0 ? Math.min(100, (distKmDone / totalKm) * 100) : 0;

    try {
      const r = await fetch("/api/rider/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          dest: endLoc.name,
          dist_km: remKm,
          eta_min: etaMin,
          progress,
          alt: Boolean(activeRoute?.alt),
          maneuver: step.maneuver || "straight",
          instruction: step.instruction || "Continue straight",
          hazard: hazardLabel,
          current_lat: lat,
          current_lon: lon,
          current_city: cityName,
        }),
      });
      if (!r.ok) return;
      const data = await r.json();
      if (data.weather) {
        updateCornerWeather(data.weather);
        if (cityChanged || !passedCities.length) {
          lastSyncedCity = data.weather.city;
          if (!passedCities.some((p) => p.name === data.weather.city)) {
            passedCities.push({
              name: data.weather.city,
              temp: data.weather.current?.temp ?? "--",
              icon: data.weather.current?.icon || "sun",
              aqi: data.weather.aqi?.us_aqi ?? "--",
              aqiColor: data.weather.aqi?.color || "#22c55e",
              time: new Date().toLocaleTimeString(),
            });
            renderCitiesPassed();
          }
        }
      }
    } catch (_) {}
  }

  function updateHudAtIndex(idx, forceSync = false) {
    if (!routeCoords.length) return;
    const clamped = Math.max(0, Math.min(routeCoords.length - 1, idx));
    const pt = routeCoords[clamped];
    currentPos = pt;

    if (riderMarker) riderMarker.setLatLng(pt);
    updateGoogleMapsLink(pt[0], pt[1]);

    const doneKm = cumDistances[clamped] || 0;
    const remKm = Math.max(0, totalRouteKm - doneKm);
    const pct = totalRouteKm > 0 ? Math.min(100, (doneKm / totalRouteKm) * 100) : 100;
    const ratio = totalRouteKm > 0 ? remKm / totalRouteKm : 0;
    const etaMin = clamped >= routeCoords.length - 1 ? 0 : Math.max(1, Math.round((activeRoute?.duration_min || 60) * ratio));

    const step = clamped >= routeCoords.length - 1
      ? { maneuver: "arrive", instruction: `Arrived at ${endLoc.name}` }
      : findStepAtDistance(doneKm);

    $("rideProgressBar").style.width = `${pct.toFixed(1)}%`;
    $("rideProgressPct").textContent = `${pct.toFixed(0)}% completed`;
    $("rideRemainingText").textContent = `${remKm.toFixed(1)} km left`;
    $("hudArrow").textContent = MANEUVER_ARROW[step.maneuver] || "⬆️";
    $("hudAltBadge").style.display = activeRoute?.alt ? "inline-block" : "none";
    $("hudDestEta").textContent = `> ${endLoc.name} • ${remKm.toFixed(1)} km • ${etaMin} min`;
    $("hudInstruction").textContent = step.instruction;

    const city = findCityAtProgress(pt[0], pt[1], clamped);
    syncRiderToBackend(pt[0], pt[1], doneKm, totalRouteKm, step, city, "", forceSync);
  }

  function drawRouteOnMap(route, isAlt = false) {
    if (!route || !route.coords?.length) return;

    if (!isAlt) {
      if (primaryLine) map.removeLayer(primaryLine);
      if (blockedLine) { map.removeLayer(blockedLine); blockedLine = null; }
      if (altLine) { map.removeLayer(altLine); altLine = null; }
      if (hazardCircle) { map.removeLayer(hazardCircle); hazardCircle = null; }
      if (hazardMarker) { map.removeLayer(hazardMarker); hazardMarker = null; }
      $("hazardAlertBanner").classList.remove("active");

      primaryLine = L.polyline(route.coords, {
        color: "#38bdf8",
        weight: 6,
        opacity: 0.9,
      }).addTo(map);
      map.fitBounds(primaryLine.getBounds(), { padding: [45, 45] });
    } else {
      // Turn original remaining route into dashed red blocked line
      if (primaryLine) {
        map.removeLayer(primaryLine);
        primaryLine = null;
      }
      if (blockedLine) map.removeLayer(blockedLine);
      const blockedTail = routeCoords.slice(simIndex);
      if (blockedTail.length >= 2) {
        blockedLine = L.polyline(blockedTail, {
          color: "#ef4444",
          weight: 5,
          opacity: 0.85,
          dashArray: "10, 8",
        }).addTo(map);
      }

      if (altLine) map.removeLayer(altLine);
      altLine = L.polyline(route.coords, {
        color: "#22c55e",
        weight: 6,
        opacity: 0.95,
      }).addTo(map);
    }

    // Update city dots along active route
    cityMarkersLayer.clearLayers();
    (route.cities_along || []).forEach((c) => {
      L.circleMarker([c.lat, c.lon], {
        radius: 4,
        color: "#f8fafc",
        fillColor: "#0ea5e9",
        fillOpacity: 0.9,
        weight: 1.5,
      })
        .bindTooltip(`${c.name} (${c.district})`)
        .addTo(cityMarkersLayer);
    });

    activeRoute = route;
    routeCoords = route.coords;
    cumDistances = computeCumDist(routeCoords);
    totalRouteKm = route.distance_km || cumDistances[cumDistances.length - 1] || 1;
    $("routeSummaryText").textContent = `${route.distance_km} km • ${route.duration_min} min`;

    if (startMarker) map.removeLayer(startMarker);
    if (endMarker) map.removeLayer(endMarker);
    startMarker = L.marker([startLoc.lat, startLoc.lon]).bindPopup(`Start: ${startLoc.name}`).addTo(map);
    endMarker = L.marker([endLoc.lat, endLoc.lon]).bindPopup(`Destination: ${endLoc.name}`).addTo(map);

    if (!riderMarker) {
      riderMarker = L.marker(routeCoords[0], { icon: riderIcon, zIndexOffset: 1000 }).addTo(map);
    }
  }

  async function computeRoute() {
    pauseRide();
    $("hudInstruction").textContent = "Computing OSRM driving route...";
    const r = await fetch("/api/rider/route", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        start_query: $("startInput").value.trim() || startLoc.name,
        end_query: $("endInput").value.trim() || endLoc.name,
        start_lat: startLoc.lat,
        start_lon: startLoc.lon,
        end_lat: endLoc.lat,
        end_lon: endLoc.lon,
        start_name: startLoc.name,
        end_name: endLoc.name,
      }),
    });
    if (!r.ok) {
      $("hudInstruction").textContent = "Failed to compute route";
      return;
    }
    const data = await r.json();
    primaryRouteBackup = data;
    startLoc = data.start;
    endLoc = data.end;
    simIndex = 0;
    lastSyncedCity = "";
    passedCities = [];
    renderCitiesPassed();
    drawRouteOnMap(data, false);
    if (data.current_weather) updateCornerWeather(data.current_weather);
    updateHudAtIndex(0, true);
  }

  function startRide() {
    if (!routeCoords.length) return;
    if (simIndex >= routeCoords.length - 1) simIndex = 0;
    simPlaying = true;
    $("startRideBtn").innerHTML = "&#10074;&#10074; Pause Ride";
    $("startRideBtn").classList.remove("btn-green");
    $("startRideBtn").classList.add("btn-amber");

    clearInterval(simTimer);
    simTimer = setInterval(() => {
      if (!simPlaying) return;
      const speed = parseInt($("speedSlider").value, 10) || 6;
      const stepPts = Math.max(1, Math.round((routeCoords.length / 450) * (speed / 3)));
      simIndex = Math.min(routeCoords.length - 1, simIndex + stepPts);
      updateHudAtIndex(simIndex, false);
      if (simIndex >= routeCoords.length - 1) {
        pauseRide();
        updateHudAtIndex(routeCoords.length - 1, true);
      }
    }, 180);
  }

  function pauseRide() {
    simPlaying = false;
    clearInterval(simTimer);
    $("startRideBtn").innerHTML = "&#9654; Start Ride";
    $("startRideBtn").classList.remove("btn-amber");
    $("startRideBtn").classList.add("btn-green");
  }

  function resetRide() {
    pauseRide();
    if (primaryRouteBackup) {
      simIndex = 0;
      lastSyncedCity = "";
      passedCities = [];
      renderCitiesPassed();
      drawRouteOnMap(primaryRouteBackup, false);
      updateHudAtIndex(0, true);
    }
  }

  async function triggerHazardAt(hazardType, hLat, hLon) {
    if (!routeCoords.length) return;
    const curPt = routeCoords[Math.min(simIndex, routeCoords.length - 1)];
    const doneKm = cumDistances[simIndex] || 0;
    const pct = totalRouteKm > 0 ? (doneKm / totalRouteKm) * 100 : 0;

    if (hazardCircle) map.removeLayer(hazardCircle);
    if (hazardMarker) map.removeLayer(hazardMarker);

    const label = hazardType.toUpperCase().replace("_", " ");
    hazardCircle = L.circle([hLat, hLon], {
      radius: 2200,
      color: "#ef4444",
      fillColor: "#ef4444",
      fillOpacity: 0.28,
      weight: 2,
    }).addTo(map);

    hazardMarker = L.marker([hLat, hLon], {
      icon: L.divIcon({
        className: "hazard-pin",
        html: `<div style="background:#ef4444;color:#fff;padding:3px 7px;border-radius:8px;font-size:11px;font-weight:800;white-space:nowrap;border:2px solid #fff;box-shadow:0 4px 12px rgba(0,0,0,0.5);">⚠️ ${label}</div>`,
        iconAnchor: [40, 12],
      }),
    }).addTo(map);

    const banner = $("hazardAlertBanner");
    banner.textContent = `⚠️ ${label} detected ahead! Calculating alternative route...`;
    banner.classList.add("active");

    const r = await fetch("/api/rider/reroute", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        cur_lat: curPt[0],
        cur_lon: curPt[1],
        dest_lat: endLoc.lat,
        dest_lon: endLoc.lon,
        dest_name: endLoc.name,
        hazard_lat: hLat,
        hazard_lon: hLon,
        hazard_type: hazardType,
        hazard_radius_km: 2.2,
        original_tail: routeCoords.slice(simIndex),
        speak_alert: $("speakHazardToggle").checked,
        progress: pct,
      }),
    });

    if (!r.ok) return;
    const altData = await r.json();
    drawRouteOnMap(altData, true);
    simIndex = 0;
    banner.textContent = `⚠️ ${label} bypassed! Taking Alternative Route (${altData.source}).`;
    if (altData.current_weather) updateCornerWeather(altData.current_weather);
    updateHudAtIndex(0, true);
  }

  function triggerHazardAhead(hazardType) {
    if (!routeCoords.length) return;
    const aheadOffset = Math.max(8, Math.floor((routeCoords.length - simIndex) * 0.25));
    const targetIdx = Math.min(routeCoords.length - 3, simIndex + aheadOffset);
    const pt = routeCoords[targetIdx];
    triggerHazardAt(hazardType, pt[0], pt[1]);
  }

  function clearHazards() {
    if (blockedLine) { map.removeLayer(blockedLine); blockedLine = null; }
    if (altLine) { map.removeLayer(altLine); altLine = null; }
    if (hazardCircle) { map.removeLayer(hazardCircle); hazardCircle = null; }
    if (hazardMarker) { map.removeLayer(hazardMarker); hazardMarker = null; }
    $("hazardAlertBanner").classList.remove("active");
    if (primaryRouteBackup) {
      // Restore primary route from current position or start
      computeRoute();
    }
  }

  // ---------------- Autocomplete Helper ----------------
  function attachAutocomplete(inputId, listId, onPick) {
    const inp = $(inputId);
    const list = $(listId);
    let timer = null;
    inp.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const r = await fetch(`/api/search?q=${encodeURIComponent(inp.value)}&limit=10`);
        if (!r.ok) return;
        const data = await r.json();
        list.innerHTML = "";
        if (!data.results.length) {
          list.classList.remove("open");
          return;
        }
        data.results.forEach((loc) => {
          const div = document.createElement("div");
          div.className = "ac-item";
          div.innerHTML = `<span class="ac-name">${loc.name}</span><span class="ac-meta">${loc.district}</span>`;
          div.addEventListener("click", () => {
            inp.value = loc.name;
            list.classList.remove("open");
            onPick({ name: loc.name, lat: loc.lat, lon: loc.lon });
          });
          list.appendChild(div);
        });
        list.classList.add("open");
      }, 150);
    });
  }

  attachAutocomplete("startInput", "startAutocomplete", (loc) => { startLoc = loc; });
  attachAutocomplete("endInput", "endAutocomplete", (loc) => { endLoc = loc; });

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".autocomplete-wrap")) {
      $("startAutocomplete").classList.remove("open");
      $("endAutocomplete").classList.remove("open");
    }
  });

  // ---------------- Event Listeners ----------------
  $("computeRouteBtn").addEventListener("click", async () => {
    // Allow typed city names without clicking dropdown
    const sq = $("startInput").value.trim();
    const eq = $("endInput").value.trim();
    if (sq && sq.toLowerCase() !== startLoc.name.toLowerCase()) {
      const r = await fetch(`/api/search?q=${encodeURIComponent(sq)}&limit=1`).then((x) => x.json());
      if (r.results?.[0]) startLoc = r.results[0];
    }
    if (eq && eq.toLowerCase() !== endLoc.name.toLowerCase()) {
      const r = await fetch(`/api/search?q=${encodeURIComponent(eq)}&limit=1`).then((x) => x.json());
      if (r.results?.[0]) endLoc = r.results[0];
    }
    computeRoute();
  });

  document.querySelectorAll("#presetRoutes .chip").forEach((chip) => {
    chip.addEventListener("click", async () => {
      const s = chip.dataset.start;
      const e = chip.dataset.end;
      $("startInput").value = s;
      $("endInput").value = e;
      const [sr, er] = await Promise.all([
        fetch(`/api/search?q=${encodeURIComponent(s)}&limit=1`).then((x) => x.json()),
        fetch(`/api/search?q=${encodeURIComponent(e)}&limit=1`).then((x) => x.json()),
      ]);
      if (sr.results?.[0]) startLoc = sr.results[0];
      if (er.results?.[0]) endLoc = er.results[0];
      computeRoute();
    });
  });

  $("useLiveGpsBtn").addEventListener("click", () => {
    if (!navigator.geolocation) return;
    navigator.geolocation.getCurrentPosition((pos) => {
      startLoc = { name: "Live GPS", lat: pos.coords.latitude, lon: pos.coords.longitude };
      $("startInput").value = `${startLoc.lat.toFixed(4)}, ${startLoc.lon.toFixed(4)}`;
      computeRoute();
    });
  });

  $("realGpsToggle").addEventListener("change", (ev) => {
    if (ev.target.checked && navigator.geolocation) {
      pauseRide();
      gpsWatchId = navigator.geolocation.watchPosition((pos) => {
        const lat = pos.coords.latitude;
        const lon = pos.coords.longitude;
        currentPos = [lat, lon];
        if (riderMarker) riderMarker.setLatLng(currentPos);
        map.panTo(currentPos);
        updateGoogleMapsLink(lat, lon);
        const remKm = haversineKm(lat, lon, endLoc.lat, endLoc.lon);
        syncRiderToBackend(lat, lon, Math.max(0, totalRouteKm - remKm), Math.max(totalRouteKm, remKm), { maneuver: "straight", instruction: `Head to ${endLoc.name}` }, "", "", false);
      }, null, { enableHighAccuracy: true });
    } else if (gpsWatchId !== null) {
      navigator.geolocation.clearWatch(gpsWatchId);
      gpsWatchId = null;
    }
  });

  $("startRideBtn").addEventListener("click", () => {
    if (simPlaying) pauseRide();
    else startRide();
  });
  $("resetRideBtn").addEventListener("click", resetRide);
  $("speedSlider").addEventListener("input", () => {
    $("speedLabel").textContent = `${$("speedSlider").value}x`;
  });

  $("btnRandomHazard").addEventListener("click", () => {
    const types = ["earthquake", "road_block", "flooding"];
    const pick = types[Math.floor(Math.random() * types.length)];
    triggerHazardAhead(pick);
  });

  document.querySelectorAll("[data-hazard]").forEach((btn) => {
    btn.addEventListener("click", () => triggerHazardAhead(btn.dataset.hazard));
  });

  $("btnClickMapHazard").addEventListener("click", () => {
    clickToBlockMode = !clickToBlockMode;
    $("btnClickMapHazard").classList.toggle("btn-red", clickToBlockMode);
    $("btnClickMapHazard").textContent = clickToBlockMode ? "📍 Click Map Now..." : "📌 Click Map to Block";
  });

  map.on("click", (e) => {
    if (!clickToBlockMode) return;
    clickToBlockMode = false;
    $("btnClickMapHazard").classList.remove("btn-red");
    $("btnClickMapHazard").textContent = "📌 Click Map to Block";
    triggerHazardAt("road_block", e.latlng.lat, e.latlng.lng);
  });

  $("btnClearHazards").addEventListener("click", clearHazards);

  // ---------------- SSE Status ----------------
  function updateEspPill(st) {
    const dot = $("espDot");
    const txt = $("espStatusText");
    if (st.connected) {
      dot.classList.add("online");
      txt.textContent = `ESP32: ${st.port} (OLED ${st.oled_ready ? st.oled_addr : "ERR"})`;
    } else {
      dot.classList.remove("online");
      txt.textContent = "ESP32: Disconnected";
    }
  }

  const sse = new EventSource("/api/events");
  sse.onmessage = (msg) => {
    try {
      const payload = JSON.parse(msg.data);
      if (payload.type === "status") updateEspPill(payload);
    } catch (_) {}
  };

  fetch("/api/esp32/status").then((r) => r.json()).then(updateEspPill).catch(() => {});

  // Load default Kathmandu -> Pokhara route on open
  computeRoute();
})();
