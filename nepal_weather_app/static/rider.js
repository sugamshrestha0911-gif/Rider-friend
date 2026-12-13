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

  const HAZARD_RADIUS_KM = 2.2;
  const APPROACH_TRIGGER_KM = 6.0; // Trigger diversion well BEFORE the 2.2 km blockage circle
  const TICK_MS = 140;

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

  // ---------------- Route, Rider & Hazard State ----------------
  let startLoc = { name: "Kathmandu", lat: 27.7172, lon: 85.324 };
  let endLoc = { name: "Pokhara", lat: 28.2096, lon: 83.9856 };

  let activeRoute = null;
  let primaryRouteBackup = null;
  let routeCoords = [];
  let cumDistances = [];
  let totalRouteKm = 0;

  // Keeps trip progress bar smooth across reroutes
  let initialTripKm = 0;
  let completedKmBeforeReroute = 0;

  let primaryLine = null;
  let blockedLine = null;
  let altPreviewLine = null;
  let altLine = null;
  let startMarker = null;
  let endMarker = null;
  let riderMarker = null;
  let cityMarkersLayer = L.layerGroup().addTo(map);

  let activeHazards = []; // [{ id, type, label, lat, lon, radiusKm, circle, marker, state, diversionIdx, precomputedAlt, isPrecomputing }]
  let hazardSeq = 0;
  let routeGeneration = 0;

  let simPlaying = false;
  let simTimer = null;
  let simDistKm = 0; // Exact distance along current routeCoords
  let simIndex = 0;
  let rerouteInFlightCount = 0;
  let isHoldingForReroute = false;
  let currentPos = [startLoc.lat, startLoc.lon];
  let lastSyncedCity = "";
  let lastSyncTime = 0;
  let passedCities = [];
  let clickToBlockMode = false;
  let gpsWatchId = null;

  const riderIcon = L.divIcon({
    className: "rider-marker-icon",
    html: `<div class="rider-pin-pulse">🏍️</div>`,
    iconSize: [30, 30],
    iconAnchor: [15, 15],
  });

  // ---------------- Geometry Helpers ----------------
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

  function pointToSegmentKm(latP, lonP, latA, lonA, latB, lonB) {
    const ky = 111.32;
    const kx = 111.32 * Math.cos((latP * Math.PI) / 180);
    const ax = (lonA - lonP) * kx;
    const ay = (latA - latP) * ky;
    const bx = (lonB - lonP) * kx;
    const by = (latB - latP) * ky;
    const dx = bx - ax;
    const dy = by - ay;
    const lenSq = dx * dx + dy * dy;
    if (lenSq <= 1e-12) return Math.hypot(ax, ay);
    let t = (-(ax * dx + ay * dy)) / lenSq;
    if (t < 0) t = 0;
    else if (t > 1) t = 1;
    return Math.hypot(ax + t * dx, ay + t * dy);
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

  function interpolateAtDist(coords, cumDists, targetKm) {
    if (!coords.length) return { pos: [startLoc.lat, startLoc.lon], index: 0 };
    if (targetKm <= 0) return { pos: coords[0], index: 0 };
    const maxKm = cumDists[cumDists.length - 1] || 0;
    if (targetKm >= maxKm) {
      return { pos: coords[coords.length - 1], index: coords.length - 1 };
    }
    let lo = 0;
    let hi = cumDists.length - 1;
    while (lo < hi - 1) {
      const mid = (lo + hi) >> 1;
      if (cumDists[mid] <= targetKm) lo = mid;
      else hi = mid;
    }
    const segStart = cumDists[lo];
    const segEnd = cumDists[hi];
    const segLen = segEnd - segStart;
    const t = segLen > 1e-6 ? (targetKm - segStart) / segLen : 0;
    const lat = coords[lo][0] + (coords[hi][0] - coords[lo][0]) * t;
    const lon = coords[lo][1] + (coords[hi][1] - coords[lo][1]) * t;
    return { pos: [lat, lon], index: lo };
  }

  function analyzeHazardOnRoute(coords, cumDists, fromIdx, hLat, hLon, radiusKm) {
    if (!coords || coords.length < 2 || fromIdx >= coords.length - 1) {
      return { affectsRoute: false, minSegmentDist: 1e9, firstHitIdx: -1, diversionIdx: fromIdx };
    }

    let minSegDist = 1e9;
    let firstHitIdx = -1;
    for (let i = fromIdx; i < coords.length - 1; i++) {
      const d = pointToSegmentKm(hLat, hLon, coords[i][0], coords[i][1], coords[i + 1][0], coords[i + 1][1]);
      if (d < minSegDist) minSegDist = d;
      if (firstHitIdx === -1 && d <= radiusKm + 1.5) {
        firstHitIdx = i;
      }
    }

    const affectsRoute = firstHitIdx !== -1;
    let diversionIdx = fromIdx;
    if (affectsRoute) {
      // Walk backward from firstHitIdx until we are safely outside APPROACH_TRIGGER_KM
      diversionIdx = fromIdx;
      for (let i = firstHitIdx; i >= fromIdx; i--) {
        const dPt = haversineKm(coords[i][0], coords[i][1], hLat, hLon);
        if (dPt >= APPROACH_TRIGGER_KM) {
          diversionIdx = i;
          break;
        }
      }
    }

    return {
      affectsRoute,
      minSegmentDist,
      firstHitIdx,
      diversionIdx,
      distAlongToDiversionKm: Math.max(0, (cumDists[diversionIdx] || 0) - (cumDists[fromIdx] || 0)),
    };
  }

  // ---------------- Screen Warning Notifications & UI Updates ----------------
  function showScreenWarning(severity, title, body, badgeText = "ALERT") {
    const toast = $("screenWarningToast");
    if (toast) {
      toast.classList.remove("warn-amber", "warn-red", "warn-green", "visible");
      toast.classList.add(
        severity === "green" ? "warn-green" : severity === "amber" ? "warn-amber" : "warn-red",
        "visible"
      );
      if ($("screenWarningBadge")) $("screenWarningBadge").textContent = badgeText;
      if ($("screenWarningTitle")) $("screenWarningTitle").textContent = title;
      if ($("screenWarningBody")) $("screenWarningBody").textContent = body;
    }

    const banner = $("hazardAlertBanner");
    if (banner) {
      banner.textContent = `${title} — ${body}`;
      banner.classList.add("active");
    }
  }

  function hideScreenWarning() {
    const toast = $("screenWarningToast");
    if (toast) toast.classList.remove("visible");
    const banner = $("hazardAlertBanner");
    if (banner) banner.classList.remove("active");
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

  function renderDirectionSteps(distKmDone) {
    const list = $("altDirectionsList");
    const card = $("altDirectionsCard");
    if (!list) return;
    const steps = activeRoute?.steps || [];
    if (card) {
      card.classList.toggle("is-alt", Boolean(activeRoute?.alt));
    }
    if ($("altDirHeaderLabel")) {
      $("altDirHeaderLabel").textContent = activeRoute?.alt
        ? "Alternative Directions (Active)"
        : "Turn-by-Turn Directions";
    }
    if (!steps.length) {
      list.innerHTML = `<div style="font-size:0.8rem;color:var(--muted);">Compute a route to see turn directions.</div>`;
      return;
    }

    let activeStepIdx = 0;
    for (let i = 0; i < steps.length; i++) {
      if ((steps[i].start_km || 0) <= distKmDone + 0.35) activeStepIdx = i;
      else break;
    }

    list.innerHTML = "";
    steps.slice(0, 12).forEach((s, idx) => {
      const row = document.createElement("div");
      row.className = `dir-step-item${idx === activeStepIdx ? " active" : ""}${activeRoute?.alt ? " alt" : ""}`;
      const arrow = MANEUVER_ARROW[s.maneuver] || "⬆️";
      row.innerHTML = `
        <span class="dir-step-icon">${arrow}</span>
        <div style="min-width:0; flex:1;">
          <div class="dir-step-text">${s.instruction}</div>
          <div class="dir-step-meta">${s.road ? s.road + " • " : ""}${Number(s.distance_km || 0).toFixed(1)} km</div>
        </div>
      `;
      list.appendChild(row);
    });
  }

  function findStepAtDistance(distKm) {
    const steps = activeRoute?.steps || [];
    if (!steps.length) return { maneuver: "straight", instruction: `Head toward ${endLoc.name}` };
    let chosen = steps[0];
    for (const s of steps) {
      if ((s.start_km || 0) <= distKm + 0.35) chosen = s;
      else break;
    }
    return chosen;
  }

  function findCityAtProgress(lat, lon) {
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
    const cityChanged = Boolean(cityName && cityName !== lastSyncedCity);
    if (!force && !cityChanged && !hazardLabel && now - lastSyncTime < 2200) return;

    lastSyncTime = now;
    if (cityChanged) lastSyncedCity = cityName;
    const remKm = Math.max(0, totalKm - distKmDone);
    const ratio = totalKm > 0 ? remKm / totalKm : 0;
    const etaMin = remKm <= 0.1 ? 0 : Math.max(1, Math.round((activeRoute?.duration_min || 60) * ratio));
    const overallTotal = Math.max(initialTripKm, completedKmBeforeReroute + totalKm, 1);
    const progress = Math.min(100, ((completedKmBeforeReroute + distKmDone) / overallTotal) * 100);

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
          lastSyncedCity = cityName || data.weather.city;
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

  function updateHudAtDistance(distKm, forceSync = false, hazardLabelForSync = "") {
    if (!routeCoords.length) return;
    const maxRouteKm = cumDistances[cumDistances.length - 1] || totalRouteKm || 0;
    const clampedDist = Math.max(0, Math.min(maxRouteKm, distKm));
    const { pos, index } = interpolateAtDist(routeCoords, cumDistances, clampedDist);

    simDistKm = clampedDist;
    simIndex = index;
    currentPos = pos;

    if (riderMarker) riderMarker.setLatLng(pos);
    updateGoogleMapsLink(pos[0], pos[1]);

    // Scale display remaining km to route's official distance_km
    const scale = maxRouteKm > 0 ? totalRouteKm / maxRouteKm : 1;
    const doneKm = clampedDist * scale;
    const remKm = Math.max(0, totalRouteKm - doneKm);
    const overallTotal = Math.max(initialTripKm, completedKmBeforeReroute + totalRouteKm, 1);
    const pct = clampedDist >= maxRouteKm - 0.01 ? 100 : Math.min(99.5, ((completedKmBeforeReroute + doneKm) / overallTotal) * 100);
    const ratio = totalRouteKm > 0 ? remKm / totalRouteKm : 0;
    const etaMin = clampedDist >= maxRouteKm - 0.01 ? 0 : Math.max(1, Math.round((activeRoute?.duration_min || 60) * ratio));

    const step = clampedDist >= maxRouteKm - 0.01
      ? { maneuver: "arrive", instruction: `Arrived at ${endLoc.name}` }
      : findStepAtDistance(doneKm);

    $("rideProgressBar").style.width = `${pct.toFixed(1)}%`;
    $("rideProgressPct").textContent = `${pct.toFixed(0)}% completed`;
    $("rideRemainingText").textContent = `${remKm.toFixed(1)} km left`;
    $("hudArrow").textContent = MANEUVER_ARROW[step.maneuver] || "⬆️";
    $("hudAltBadge").style.display = activeRoute?.alt ? "inline-block" : "none";
    $("hudDestEta").textContent = `> ${endLoc.name} • ${remKm.toFixed(1)} km • ${etaMin} min`;
    $("hudInstruction").textContent = step.instruction;

    renderDirectionSteps(doneKm);

    const city = findCityAtProgress(pos[0], pos[1]);
    syncRiderToBackend(pos[0], pos[1], doneKm, totalRouteKm, step, city, hazardLabelForSync, forceSync);
  }

  // ---------------- Map Drawing ----------------
  function clearHazardLayers() {
    activeHazards.forEach((h) => {
      if (h.circle) map.removeLayer(h.circle);
      if (h.marker) map.removeLayer(h.marker);
    });
    activeHazards = [];
    if (altPreviewLine) {
      map.removeLayer(altPreviewLine);
      altPreviewLine = null;
    }
    if (blockedLine) {
      map.removeLayer(blockedLine);
      blockedLine = null;
    }
    if (altLine) {
      map.removeLayer(altLine);
      altLine = null;
    }
    hideScreenWarning();
  }

  function drawRouteOnMap(route, isAlt = false, blockedTailCoords = null) {
    if (!route || !route.coords?.length) return;

    if (!isAlt) {
      if (primaryLine) map.removeLayer(primaryLine);
      if (blockedLine) { map.removeLayer(blockedLine); blockedLine = null; }
      if (altPreviewLine) { map.removeLayer(altPreviewLine); altPreviewLine = null; }
      if (altLine) { map.removeLayer(altLine); altLine = null; }

      primaryLine = L.polyline(route.coords, {
        color: "#E83434",
        weight: 6,
        opacity: 0.9,
      }).addTo(map);
      map.fitBounds(primaryLine.getBounds(), { padding: [45, 45] });
    } else {
      if (altPreviewLine) {
        map.removeLayer(altPreviewLine);
        altPreviewLine = null;
      }
      if (primaryLine) {
        // Keep the already-ridden portion muted, or replace with blocked tail
        map.removeLayer(primaryLine);
        primaryLine = null;
      }
      if (blockedLine) map.removeLayer(blockedLine);
      const tail = blockedTailCoords || routeCoords.slice(simIndex);
      if (tail.length >= 2) {
        blockedLine = L.polyline(tail, {
          color: "#ef4444",
          weight: 5,
          opacity: 0.85,
          dashArray: "9, 9",
        }).addTo(map);
      }

      if (altLine) map.removeLayer(altLine);
      altLine = L.polyline(route.coords, {
        color: "#16a34a",
        weight: 6,
        opacity: 0.95,
      }).addTo(map);
      if (blockedLine) blockedLine.bringToFront();
    }

    cityMarkersLayer.clearLayers();
    (route.cities_along || []).forEach((c) => {
      L.circleMarker([c.lat, c.lon], {
        radius: 4.5,
        color: "#ffffff",
        fillColor: isAlt ? "#16a34a" : "#E83434",
        fillOpacity: 0.95,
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

  // ---------------- Route Computation & Rerouting ----------------
  async function computeRoute() {
    pauseRide();
    rerouteInFlightCount = 0;
    isHoldingForReroute = false;
    const gen = ++routeGeneration;
    clearHazardLayers();
    $("hudInstruction").textContent = "Computing driving route...";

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
    if (gen !== routeGeneration) return;
    if (!r.ok) {
      $("hudInstruction").textContent = "Failed to compute route";
      return;
    }
    const data = await r.json();
    if (gen !== routeGeneration) return;

    primaryRouteBackup = data;
    startLoc = data.start;
    endLoc = data.end;
    initialTripKm = data.distance_km || 1;
    completedKmBeforeReroute = 0;
    simDistKm = 0;
    simIndex = 0;
    lastSyncedCity = "";
    passedCities = [];
    renderCitiesPassed();
    drawRouteOnMap(data, false);
    if (data.current_weather) updateCornerWeather(data.current_weather);
    updateHudAtDistance(0, true);
  }

  function serializeActiveHazards() {
    return activeHazards.map((h) => ({
      lat: h.lat,
      lon: h.lon,
      radius_km: h.radiusKm,
      type: h.type,
    }));
  }

  async function fetchRerouteForHazard(hazard, fromLat, fromLon, tailCoords, speakAlert) {
    const doneKm = (cumDistances[simIndex] || 0);
    const overallTotal = Math.max(initialTripKm, completedKmBeforeReroute + totalRouteKm, 1);
    const pct = Math.min(99, ((completedKmBeforeReroute + doneKm) / overallTotal) * 100);

    const r = await fetch("/api/rider/reroute", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        cur_lat: fromLat,
        cur_lon: fromLon,
        dest_lat: endLoc.lat,
        dest_lon: endLoc.lon,
        dest_name: endLoc.name,
        hazard_lat: hazard.lat,
        hazard_lon: hazard.lon,
        hazard_type: hazard.type,
        hazard_radius_km: hazard.radiusKm,
        hazards: serializeActiveHazards(),
        original_tail: tailCoords,
        speak_alert: speakAlert,
        progress: pct,
      }),
    });
    if (!r.ok) return null;
    return await r.json();
  }

  function applyAltRoute(altData, hazard, junctionPos, tailCoords) {
    if (!altData || !altData.coords?.length) return;
    // Ensure the alt route starts cleanly at rider's exact current position so marker never teleports backwards
    const first = altData.coords[0];
    if (haversineKm(junctionPos[0], junctionPos[1], first[0], first[1]) > 0.05) {
      altData.coords.unshift([Number(junctionPos[0].toFixed(6)), Number(junctionPos[1].toFixed(6))]);
    }

    const scale = (cumDistances[cumDistances.length - 1] || 0) > 0
      ? totalRouteKm / cumDistances[cumDistances.length - 1]
      : 1;
    completedKmBeforeReroute += simDistKm * scale;

    drawRouteOnMap(altData, true, tailCoords);
    simDistKm = 0;
    simIndex = 0;
    hazard.state = "bypassed";

    // Re-evaluate every active hazard against the new route so ALL cleared zones stay avoided
    const altCum = computeCumDist(altData.coords);
    activeHazards.forEach((h) => {
      if (routeClearsHazard(altData.coords, h, 1.02)) {
        h.state = "bypassed";
      } else {
        const chk = analyzeHazardOnRoute(altData.coords, altCum, 0, h.lat, h.lon, h.radiusKm);
        h.state = "monitoring";
        h.diversionIdx = chk.diversionIdx;
        h.precomputedAlt = null;
      }
    });

    const firstStep = altData.steps?.[0]?.instruction || `Take alternative route to ${endLoc.name}`;
    showScreenWarning(
      "green",
      `⚠️ ${hazard.label} Bypassed — Alternative Direction Active`,
      `${firstStep} (${altData.distance_km} km • ${altData.duration_min} min)`,
      "ALT ROUTE"
    );

    if (altData.current_weather) updateCornerWeather(altData.current_weather);
    updateHudAtDistance(0, true, hazard.label);
  }

  function routeClearsHazard(coords, hazard, minFactor = 1.1) {
    if (!coords || coords.length < 2) return false;
    for (let i = 0; i < coords.length - 1; i++) {
      const d = pointToSegmentKm(
        hazard.lat, hazard.lon,
        coords[i][0], coords[i][1],
        coords[i + 1][0], coords[i + 1][1]
      );
      if (d < hazard.radiusKm * minFactor) return false;
    }
    return true;
  }

  function routeClearsAllHazards(coords, minFactor = 1.05) {
    return activeHazards.every((h) => routeClearsHazard(coords, h, minFactor));
  }

  async function activateDiversionNow(hazard, holdPos) {
    if (hazard.state === "bypassed" || hazard.state === "rerouting") return;
    const gen = routeGeneration;
    const pos = holdPos || currentPos;
    const tail = routeCoords.slice(simIndex);

    // If precomputed alternative starts close to our current position AND strictly clears ALL hazards, switch instantaneously!
    if (hazard.precomputedAlt && hazard.precomputedAlt.coords?.length) {
      const altStart = hazard.precomputedAlt.coords[0];
      if (
        haversineKm(pos[0], pos[1], altStart[0], altStart[1]) <= 1.2 &&
        routeClearsAllHazards(hazard.precomputedAlt.coords, 1.05)
      ) {
        applyAltRoute(hazard.precomputedAlt, hazard, pos, tail);
        if ($("speakHazardToggle")?.checked) {
          syncRiderToBackend(pos[0], pos[1], 0, totalRouteKm, findStepAtDistance(0), findCityAtProgress(pos[0], pos[1]), hazard.label, true);
        }
        return;
      }
    }

    // Hold rider safely BEFORE the blockage while computing alternative route
    hazard.state = "rerouting";
    rerouteInFlightCount++;
    isHoldingForReroute = true;

    showScreenWarning(
      "red",
      `⚠️ ${hazard.label} Ahead! Redirecting Route`,
      `Calculating safe alternative route around ${hazard.label.toLowerCase()}...`,
      "WARNING"
    );

    // Push immediate warning notification to ESP32 OLED screen
    syncRiderToBackend(
      pos[0],
      pos[1],
      simDistKm,
      totalRouteKm,
      { maneuver: "reroute", instruction: `Avoid ${hazard.label}` },
      findCityAtProgress(pos[0], pos[1]),
      hazard.label,
      true
    );

    try {
      const altData = await fetchRerouteForHazard(
        hazard,
        pos[0],
        pos[1],
        tail,
        Boolean($("speakHazardToggle")?.checked)
      );
      if (gen !== routeGeneration) return;
      if (altData && altData.coords?.length) {
        applyAltRoute(altData, hazard, pos, tail);
      } else {
        hazard.state = "monitoring";
        pauseRide();
        showScreenWarning(
          "red",
          `⛔ Stopped Before ${hazard.label}`,
          "Could not fetch alternative route right now. Ride paused safely before blockage.",
          "STOPPED"
        );
      }
    } catch (_) {
      if (gen === routeGeneration) {
        hazard.state = "monitoring";
        pauseRide();
        showScreenWarning(
          "red",
          `⛔ Stopped Before ${hazard.label}`,
          "Reroute request failed. Ride paused safely before blockage.",
          "STOPPED"
        );
      }
    } finally {
      if (gen === routeGeneration) {
        rerouteInFlightCount = Math.max(0, rerouteInFlightCount - 1);
        isHoldingForReroute = rerouteInFlightCount > 0;
      }
    }
  }

  async function placeHazardAt(hazardType, hLat, hLon) {
    if (!routeCoords.length) return;
    const label = hazardType.toUpperCase().replace(/_/g, " ");

    const circle = L.circle([hLat, hLon], {
      radius: HAZARD_RADIUS_KM * 1000,
      color: "#E83434",
      fillColor: "#ef4444",
      fillOpacity: 0.24,
      weight: 2.5,
    }).addTo(map);

    const marker = L.marker([hLat, hLon], {
      icon: L.divIcon({
        className: "hazard-pin",
        html: `<div class="hazard-pin-badge">⚠️ ${label}</div>`,
        iconAnchor: [52, 14],
      }),
    }).addTo(map);

    const analysis = analyzeHazardOnRoute(routeCoords, cumDistances, simIndex, hLat, hLon, HAZARD_RADIUS_KM);
    const directDistKm = haversineKm(currentPos[0], currentPos[1], hLat, hLon);

    const hazard = {
      id: ++hazardSeq,
      type: hazardType,
      label,
      lat: hLat,
      lon: hLon,
      radiusKm: HAZARD_RADIUS_KM,
      circle,
      marker,
      state: analysis.affectsRoute ? "monitoring" : "off_route",
      diversionIdx: analysis.diversionIdx,
      precomputedAlt: null,
      isPrecomputing: false,
    };
    activeHazards.push(hazard);

    if (!analysis.affectsRoute && directDistKm > APPROACH_TRIGGER_KM) {
      showScreenWarning(
        "amber",
        `📌 ${label} Marked on Map`,
        `Placed ${directDistKm.toFixed(1)} km away (off current route). Future reroutes will avoid this zone.`,
        "MAP BLOCK"
      );
      return;
    }

    // Immediate warning notification on website screen + ESP32 OLED screen
    syncRiderToBackend(
      currentPos[0],
      currentPos[1],
      simDistKm,
      totalRouteKm,
      findStepAtDistance(simDistKm),
      findCityAtProgress(currentPos[0], currentPos[1]),
      label,
      true
    );

    // Redirect immediately as soon as we know there is a hazard ahead on the route (or nearby)
    await activateDiversionNow(hazard, currentPos);
  }

  function triggerHazardAhead(hazardType) {
    if (!routeCoords.length) return;
    const maxKm = cumDistances[cumDistances.length - 1] || 0;
    const remainingKm = Math.max(0, maxKm - simDistKm);
    if (remainingKm < 0.4) return;
    let targetOffsetKm = Math.min(18, Math.max(6.5, remainingKm * 0.32));
    if (remainingKm < 8) {
      targetOffsetKm = Math.max(0.6, remainingKm * 0.5);
    }
    const targetKm = Math.min(maxKm - 0.2, simDistKm + targetOffsetKm);
    const { pos } = interpolateAtDist(routeCoords, cumDistances, targetKm);
    placeHazardAt(hazardType, pos[0], pos[1]);
  }

  function clearHazards() {
    clearHazardLayers();
    if (primaryRouteBackup) {
      computeRoute();
    }
  }

  // ---------------- Glitch-Free Distance-Based Ride Loop ----------------
  function startRide() {
    if (!routeCoords.length) return;
    const maxRouteKm = cumDistances[cumDistances.length - 1] || 0;
    if (simDistKm >= maxRouteKm - 0.05) {
      simDistKm = 0;
      simIndex = 0;
      completedKmBeforeReroute = 0;
    }
    simPlaying = true;
    $("startRideBtn").innerHTML = "&#10074;&#10074; Pause Ride";
    $("startRideBtn").classList.remove("btn-green");
    $("startRideBtn").classList.add("btn-primary");

    clearInterval(simTimer);
    simTimer = setInterval(() => {
      if (!simPlaying || isHoldingForReroute || !routeCoords.length) return;

      const speed = parseInt($("speedSlider").value, 10) || 6;
      // Smooth distance step: 0.06 km * speed per 140ms tick
      const stepKm = Math.max(0.05, speed * 0.065);
      const maxKm = cumDistances[cumDistances.length - 1] || 0;
      let nextDistKm = Math.min(maxKm, simDistKm + stepKm);

      // PROXIMITY GUARD: Check BEFORE advancing so rider NEVER crosses into any un-bypassed hazard
      const { pos: nextPos, index: nextIdx } = interpolateAtDist(routeCoords, cumDistances, nextDistKm);
      for (const h of activeHazards) {
        if (h.state === "bypassed" || h.state === "rerouting") continue;

        const dCur = haversineKm(currentPos[0], currentPos[1], h.lat, h.lon);
        const dNext = haversineKm(nextPos[0], nextPos[1], h.lat, h.lon);
        const segDist = pointToSegmentKm(h.lat, h.lon, currentPos[0], currentPos[1], nextPos[0], nextPos[1]);
        const isOnRoute = h.state === "monitoring";
        const divKm = isOnRoute ? (cumDistances[h.diversionIdx] ?? maxKm) : maxKm;

        if (
          dCur <= APPROACH_TRIGGER_KM ||
          dNext <= APPROACH_TRIGGER_KM ||
          segDist <= APPROACH_TRIGGER_KM ||
          (isOnRoute && (nextIdx >= h.diversionIdx || nextDistKm >= divKm))
        ) {
          // Stay strictly outside APPROACH_TRIGGER_KM before the blockage and divert immediately
          const safeKm = isOnRoute ? Math.max(simDistKm, Math.min(divKm, nextDistKm)) : simDistKm;
          const safePt = interpolateAtDist(routeCoords, cumDistances, safeKm);
          updateHudAtDistance(safeKm, false);
          activateDiversionNow(h, safePt.pos);
          return;
        }

        // Update live approach countdown in warning banner while getting closer
        if (isOnRoute && dNext <= 16.0) {
          const banner = $("hazardAlertBanner");
          if (banner && banner.classList.contains("active")) {
            banner.textContent = `⚠️ ${h.label} in ${dNext.toFixed(1)} km — Alternative direction triggers at ${APPROACH_TRIGGER_KM.toFixed(1)} km`;
          }
          if ($("screenWarningToast")?.classList.contains("visible") && $("screenWarningToast")?.classList.contains("warn-amber")) {
            $("screenWarningTitle").textContent = `⚠️ ${h.label} Approaching (${dNext.toFixed(1)} km)`;
          }
        }
      }

      updateHudAtDistance(nextDistKm, false);

      if (nextDistKm >= maxKm - 0.01) {
        pauseRide();
        updateHudAtDistance(maxKm, true);
      }
    }, TICK_MS);
  }

  function pauseRide() {
    simPlaying = false;
    clearInterval(simTimer);
    $("startRideBtn").innerHTML = "&#9654; Start Ride";
    $("startRideBtn").classList.remove("btn-primary");
    $("startRideBtn").classList.add("btn-green");
  }

  function resetRide() {
    pauseRide();
    rerouteInFlightCount = 0;
    isHoldingForReroute = false;
    routeGeneration++;
    clearHazardLayers();
    if (primaryRouteBackup) {
      initialTripKm = primaryRouteBackup.distance_km || 1;
      completedKmBeforeReroute = 0;
      simDistKm = 0;
      simIndex = 0;
      lastSyncedCity = "";
      passedCities = [];
      renderCitiesPassed();
      drawRouteOnMap(primaryRouteBackup, false);
      updateHudAtDistance(0, true);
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

        for (const h of activeHazards) {
          if (h.state === "monitoring" && haversineKm(lat, lon, h.lat, h.lon) <= APPROACH_TRIGGER_KM) {
            activateDiversionNow(h, currentPos);
            break;
          }
        }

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
    $("btnClickMapHazard").classList.toggle("btn-primary", clickToBlockMode);
    $("btnClickMapHazard").textContent = clickToBlockMode ? "📍 Click Road on Map..." : "📌 Click Map to Block";
  });

  map.on("click", (e) => {
    if (!clickToBlockMode) return;
    clickToBlockMode = false;
    $("btnClickMapHazard").classList.remove("btn-primary");
    $("btnClickMapHazard").textContent = "📌 Click Map to Block";
    placeHazardAt("road_block", e.latlng.lat, e.latlng.lng);
  });

  $("btnClearHazards").addEventListener("click", clearHazards);

  if ($("dismissWarningBtn")) {
    $("dismissWarningBtn").addEventListener("click", () => {
      $("screenWarningToast")?.classList.remove("visible");
    });
  }

  // ---------------- SSE Status ----------------
  let lastEspState = { connected: false, oled_ready: false };
  function updateEspPill(st) {
    lastEspState = st || lastEspState;
    const dot = $("espDot");
    const txt = $("espStatusText");
    const pill = $("espStatusPill");
    if (st.connected) {
      dot.classList.add("online");
      txt.textContent = `ESP32: ${st.port} (OLED ${st.oled_ready ? st.oled_addr : "ERR"})`;
    } else {
      dot.classList.remove("online");
      txt.textContent = st.last_error ? "ESP32: Disconnected (Click)" : "ESP32: Disconnected";
    }
    if (pill) {
      pill.title = st.last_error || (st.connected ? `Connected on ${st.port} — click to rescan OLED` : "Click to connect ESP32");
    }
  }

  if ($("espStatusPill")) {
    $("espStatusPill").addEventListener("click", async () => {
      if (lastEspState.connected) {
        await fetch("/api/esp32/oled-scan", { method: "POST" }).catch(() => {});
      } else {
        const r = await fetch("/api/esp32/connect", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        }).catch(() => null);
        if (r) {
          const res = await r.json().catch(() => ({}));
          if (res.status) updateEspPill(res.status);
        }
      }
    });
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
