"""
Rider Routing, Ordered Nepal City Extraction, and Dynamic Hazard Rerouting Service.
Uses OSRM (router.project-osrm.org) with alternatives, perpendicular/nearby-town
detour probes, and a local bypass arc fallback.
"""
from __future__ import annotations

import asyncio
import math
from typing import Any

import httpx

from weather_service import WeatherService, haversine_km

OSRM_BASE = "https://router.project-osrm.org/route/v1/driving"


def _map_osrm_maneuver(m_type: str, modifier: str) -> str:
    mt = (m_type or "").lower()
    mod = (modifier or "").lower()
    if mt == "arrive":
        return "arrive"
    if "uturn" in mod:
        return "uturn"
    if "slight left" in mod or "sharp left" in mod:
        return "slight_left" if "slight" in mod else "left"
    if "slight right" in mod or "sharp right" in mod:
        return "slight_right" if "slight" in mod else "right"
    if "left" in mod:
        return "left"
    if "right" in mod:
        return "right"
    return "straight"


def _format_step_instruction(step: dict[str, Any]) -> str:
    maneuver = step.get("maneuver") or {}
    m_type = (maneuver.get("type") or "continue").lower()
    mod = (maneuver.get("modifier") or "").lower()
    name = (step.get("name") or "").strip()

    if m_type == "depart":
        base = f"Head {mod}".strip() if mod else "Start route"
    elif m_type == "arrive":
        return f"Arrive at {name}" if name else "Arrive at destination"
    elif m_type in ("turn", "end of road", "fork", "off ramp", "on ramp"):
        base = f"Turn {mod}".strip() if mod else "Turn"
    elif m_type == "roundabout":
        ex = maneuver.get("exit")
        base = f"Roundabout exit {ex}" if ex else "Enter roundabout"
    else:
        base = f"Continue {mod}".strip() if mod else "Continue straight"

    if name:
        return f"{base} onto {name}"
    return base[0].upper() + base[1:]


def _cumulative_distances(coords: list[list[float]]) -> list[float]:
    dists = [0.0]
    total = 0.0
    for i in range(1, len(coords)):
        total += haversine_km(coords[i - 1][0], coords[i - 1][1], coords[i][0], coords[i][1])
        dists.append(total)
    return dists


def _min_distance_to_point(coords: list[list[float]], lat: float, lon: float) -> float:
    if not coords:
        return 1e9
    step = max(1, len(coords) // 400)
    best = 1e9
    for i in range(0, len(coords), step):
        d = haversine_km(coords[i][0], coords[i][1], lat, lon)
        if d < best:
            best = d
    d_last = haversine_km(coords[-1][0], coords[-1][1], lat, lon)
    return min(best, d_last)


class RiderService:
    def __init__(self, weather_service: WeatherService) -> None:
        self.weather_service = weather_service

    def extract_cities_along_route(self, coords: list[list[float]], total_km: float) -> list[dict[str, Any]]:
        if not coords or not self.weather_service.locations:
            return []

        cum = _cumulative_distances(coords)
        cities: list[dict[str, Any]] = []
        last_name = None
        last_km = -10.0

        # Sample roughly every 2.5 km along the route
        next_sample_km = 0.0
        for idx, pt in enumerate(coords):
            d_km = cum[idx]
            if idx != 0 and idx != len(coords) - 1 and d_km < next_sample_km:
                continue
            next_sample_km = d_km + 2.5

            near = self.weather_service.nearest_location(pt[0], pt[1])
            if not near:
                continue
            if near["distance_km"] > 18.0 and idx not in (0, len(coords) - 1):
                continue

            if near["name"] != last_name and (d_km - last_km >= 3.0 or idx in (0, len(coords) - 1)):
                pct = round((d_km / total_km) * 100.0, 1) if total_km > 0 else 0.0
                cities.append({
                    "name": near["name"],
                    "district": near.get("district", ""),
                    "type": near.get("type", ""),
                    "lat": near["lat"],
                    "lon": near["lon"],
                    "route_index": idx,
                    "distance_km": round(d_km, 2),
                    "progress_pct": pct,
                })
                last_name = near["name"]
                last_km = d_km

        return cities

    def _parse_osrm_route(self, route_obj: dict[str, Any], alt: bool = False, source: str = "osrm") -> dict[str, Any]:
        geom = route_obj.get("geometry", {})
        raw_coords = geom.get("coordinates") or []
        # Convert GeoJSON [lon, lat] -> Leaflet [lat, lon]
        coords = [[round(float(c[1]), 6), round(float(c[0]), 6)] for c in raw_coords]
        dist_km = round(float(route_obj.get("distance", 0.0)) / 1000.0, 2)
        dur_min = max(1, int(round(float(route_obj.get("duration", 0.0)) / 60.0)))
        cum = _cumulative_distances(coords)
        total_geo_km = cum[-1] if cum else dist_km

        steps_out: list[dict[str, Any]] = []
        running_km = 0.0
        for leg in route_obj.get("legs") or []:
            for st in leg.get("steps") or []:
                m = st.get("maneuver") or {}
                loc = m.get("location") or [0, 0]
                s_km = float(st.get("distance", 0.0)) / 1000.0
                s_min = max(0, int(round(float(st.get("duration", 0.0)) / 60.0)))
                steps_out.append({
                    "instruction": _format_step_instruction(st),
                    "maneuver": _map_osrm_maneuver(m.get("type", ""), m.get("modifier", "")),
                    "distance_km": round(s_km, 2),
                    "duration_min": s_min,
                    "start_km": round(running_km, 2),
                    "lat": float(loc[1]),
                    "lon": float(loc[0]),
                    "road": st.get("name") or "",
                })
                running_km += s_km

        cities = self.extract_cities_along_route(coords, total_geo_km or dist_km)
        return {
            "coords": coords,
            "distance_km": dist_km,
            "duration_min": dur_min,
            "steps": steps_out,
            "cities_along": cities,
            "alt": alt,
            "source": source,
        }

    async def _query_osrm(self, waypoints: list[tuple[float, float]], alternatives: bool = True) -> list[dict[str, Any]]:
        coord_str = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in waypoints)
        url = f"{OSRM_BASE}/{coord_str}"
        params = {
            "overview": "full",
            "geometries": "geojson",
            "steps": "true",
            "alternatives": "true" if alternatives else "false",
        }
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                r = await client.get(url, params=params)
            if r.status_code != 200:
                return []
            data = r.json()
            if data.get("code") != "Ok":
                return []
            return data.get("routes") or []
        except Exception:
            return []

    def _straight_line_fallback(
        self, start_lat: float, start_lon: float, end_lat: float, end_lon: float, dest_name: str
    ) -> dict[str, Any]:
        n = 40
        coords = []
        for i in range(n + 1):
            t = i / n
            coords.append([
                round(start_lat + (end_lat - start_lat) * t, 6),
                round(start_lon + (end_lon - start_lon) * t, 6),
            ])
        dist_km = round(haversine_km(start_lat, start_lon, end_lat, end_lon) * 1.35, 2)
        dur_min = max(5, int(round(dist_km / 38.0 * 60.0)))
        cities = self.extract_cities_along_route(coords, dist_km)
        return {
            "coords": coords,
            "distance_km": dist_km,
            "duration_min": dur_min,
            "steps": [
                {
                    "instruction": f"Proceed toward {dest_name}",
                    "maneuver": "straight",
                    "distance_km": dist_km,
                    "duration_min": dur_min,
                    "start_km": 0.0,
                    "lat": start_lat,
                    "lon": start_lon,
                    "road": "Highway",
                },
                {
                    "instruction": f"Arrive at {dest_name}",
                    "maneuver": "arrive",
                    "distance_km": 0.0,
                    "duration_min": 0,
                    "start_km": dist_km,
                    "lat": end_lat,
                    "lon": end_lon,
                    "road": "",
                },
            ],
            "cities_along": cities,
            "alt": False,
            "source": "fallback",
        }

    async def compute_route(
        self,
        start_lat: float,
        start_lon: float,
        end_lat: float,
        end_lon: float,
        start_name: str = "Start",
        end_name: str = "Destination",
    ) -> dict[str, Any]:
        routes = await self._query_osrm([(start_lat, start_lon), (end_lat, end_lon)], alternatives=True)
        if routes:
            parsed = self._parse_osrm_route(routes[0], alt=False, source="osrm")
        else:
            parsed = self._straight_line_fallback(start_lat, start_lon, end_lat, end_lon, end_name)

        parsed["start"] = {"name": start_name, "lat": start_lat, "lon": start_lon}
        parsed["end"] = {"name": end_name, "lat": end_lat, "lon": end_lon}
        return parsed

    def _build_local_bypass_arc(
        self,
        cur_lat: float,
        cur_lon: float,
        dest_lat: float,
        dest_lon: float,
        hazard_lat: float,
        hazard_lon: float,
        hazard_radius_km: float,
        dest_name: str,
        hazard_type: str,
        original_tail: list[list[float]] | None = None,
    ) -> dict[str, Any]:
        """Construct a clean local bypass arc around the blocked hazard zone."""
        # Bearing vector from current -> dest (or hazard)
        dlat = dest_lat - cur_lat
        dlon = dest_lon - cur_lon
        norm = math.hypot(dlat, dlon) or 1e-6
        # Perpendicular unit vector (deg space scaled roughly for lat ~28N)
        perp_lat = -dlon / norm
        perp_lon = dlat / norm

        offset_km = max(3.0, hazard_radius_km * 1.8)
        offset_deg = offset_km / 111.0

        # Entry point just before hazard, apex beside hazard, rejoin beyond hazard
        pre_lat = (cur_lat + hazard_lat) * 0.5
        pre_lon = (cur_lon + hazard_lon) * 0.5
        post_lat = hazard_lat + (dest_lat - hazard_lat) * 0.25
        post_lon = hazard_lon + (dest_lon - hazard_lon) * 0.25
        if original_tail and len(original_tail) > 8:
            # Find first point along original tail well past the hazard
            passed_hazard = False
            for pt in original_tail:
                d_haz = haversine_km(pt[0], pt[1], hazard_lat, hazard_lon)
                if d_haz < hazard_radius_km * 1.1:
                    passed_hazard = True
                elif passed_hazard and d_haz > hazard_radius_km * 1.6:
                    post_lat, post_lon = pt[0], pt[1]
                    break

        apex_lat = hazard_lat + perp_lat * offset_deg
        apex_lon = hazard_lon + perp_lon * offset_deg

        # Smooth quadratic Bezier-like arc from cur -> pre -> apex -> post -> dest
        ctrl_pts = [
            (cur_lat, cur_lon),
            (pre_lat + perp_lat * offset_deg * 0.45, pre_lon + perp_lon * offset_deg * 0.45),
            (apex_lat, apex_lon),
            (post_lat + perp_lat * offset_deg * 0.45, post_lon + perp_lon * offset_deg * 0.45),
            (post_lat, post_lon),
        ]

        arc_coords: list[list[float]] = []
        for i in range(len(ctrl_pts) - 1):
            a, b = ctrl_pts[i], ctrl_pts[i + 1]
            for s in range(8):
                t = s / 8.0
                arc_coords.append([
                    round(a[0] + (b[0] - a[0]) * t, 6),
                    round(a[1] + (b[1] - a[1]) * t, 6),
                ])

        # Append remaining original route tail after post point if available
        if original_tail:
            best_idx = 0
            best_d = 1e9
            for idx, pt in enumerate(original_tail):
                d = haversine_km(pt[0], pt[1], post_lat, post_lon)
                if d < best_d:
                    best_d = d
                    best_idx = idx
            arc_coords.extend(original_tail[best_idx:])
        else:
            for s in range(1, 21):
                t = s / 20.0
                arc_coords.append([
                    round(post_lat + (dest_lat - post_lat) * t, 6),
                    round(post_lon + (dest_lon - post_lon) * t, 6),
                ])

        cum = _cumulative_distances(arc_coords)
        dist_km = round(cum[-1] * 1.15, 2) if cum else round(haversine_km(cur_lat, cur_lon, dest_lat, dest_lon) * 1.4, 2)
        dur_min = max(5, int(round(dist_km / 35.0 * 60.0)))
        cities = self.extract_cities_along_route(arc_coords, dist_km)
        h_label = hazard_type.replace("_", " ").title()
        return {
            "coords": arc_coords,
            "distance_km": dist_km,
            "duration_min": dur_min,
            "steps": [
                {
                    "instruction": f"Detour around {h_label} bypass",
                    "maneuver": "reroute",
                    "distance_km": round(offset_km * 1.5, 2),
                    "duration_min": max(2, int(offset_km * 2)),
                    "start_km": 0.0,
                    "lat": cur_lat,
                    "lon": cur_lon,
                    "road": "Alt Bypass Road",
                },
                {
                    "instruction": f"Rejoin highway toward {dest_name}",
                    "maneuver": "slight_right",
                    "distance_km": max(1.0, round(dist_km - offset_km * 1.5, 2)),
                    "duration_min": max(3, dur_min - 3),
                    "start_km": round(offset_km * 1.5, 2),
                    "lat": post_lat,
                    "lon": post_lon,
                    "road": "Highway",
                },
                {
                    "instruction": f"Arrive at {dest_name}",
                    "maneuver": "arrive",
                    "distance_km": 0.0,
                    "duration_min": 0,
                    "start_km": dist_km,
                    "lat": dest_lat,
                    "lon": dest_lon,
                    "road": "",
                },
            ],
            "cities_along": cities,
            "alt": True,
            "source": "bypass_arc",
        }

    async def reroute_around_hazard(
        self,
        cur_lat: float,
        cur_lon: float,
        dest_lat: float,
        dest_lon: float,
        hazard_lat: float,
        hazard_lon: float,
        hazard_type: str = "road_block",
        hazard_radius_km: float = 2.0,
        dest_name: str = "Destination",
        original_tail: list[list[float]] | None = None,
    ) -> dict[str, Any]:
        candidates: list[tuple[float, dict[str, Any]]] = []

        # 1. Probe OSRM alternatives=true directly
        direct_alts = await self._query_osrm([(cur_lat, cur_lon), (dest_lat, dest_lon)], alternatives=True)
        for r in direct_alts:
            parsed = self._parse_osrm_route(r, alt=True, source="osrm_alt")
            min_d = _min_distance_to_point(parsed["coords"], hazard_lat, hazard_lon)
            if min_d >= hazard_radius_km:
                candidates.append((min_d, parsed))

        # 2. If direct alternatives still pass through hazard, probe perpendicular & nearby-town waypoints
        if not candidates:
            dlat = dest_lat - cur_lat
            dlon = dest_lon - cur_lon
            norm = math.hypot(dlat, dlon) or 1e-6
            perp_lat = -dlon / norm
            perp_lon = dlat / norm

            probe_waypoints: list[tuple[float, float]] = []
            for side in (1.0, -1.0):
                for km in (6.0, 14.0, 26.0):
                    deg = km / 111.0
                    probe_waypoints.append((
                        hazard_lat + side * perp_lat * deg,
                        hazard_lon + side * perp_lon * deg,
                    ))

            # Add nearby Nepal towns 5..40 km from hazard as realistic road-network detour anchors
            nearby_towns: list[tuple[float, dict[str, Any]]] = []
            for loc in self.weather_service.locations:
                d_haz = haversine_km(loc["lat"], loc["lon"], hazard_lat, hazard_lon)
                if 4.5 <= d_haz <= 38.0:
                    nearby_towns.append((d_haz, loc))
            nearby_towns.sort(key=lambda x: x[0])
            for _, loc in nearby_towns[:4]:
                probe_waypoints.append((loc["lat"], loc["lon"]))

            # Fire OSRM detour probes concurrently (capped)
            tasks = [
                self._query_osrm([(cur_lat, cur_lon), wp, (dest_lat, dest_lon)], alternatives=False)
                for wp in probe_waypoints[:10]
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for res in results:
                if not isinstance(res, list) or not res:
                    continue
                parsed = self._parse_osrm_route(res[0], alt=True, source="osrm_detour")
                min_d = _min_distance_to_point(parsed["coords"], hazard_lat, hazard_lon)
                if min_d >= hazard_radius_km * 0.9:
                    candidates.append((min_d, parsed))

        if candidates:
            # Prefer shortest route that clears the hazard zone
            candidates.sort(key=lambda item: item[1]["distance_km"])
            chosen = candidates[0][1]
        else:
            # 3. Local bypass arc fallback
            chosen = self._build_local_bypass_arc(
                cur_lat, cur_lon, dest_lat, dest_lon,
                hazard_lat, hazard_lon, hazard_radius_km,
                dest_name, hazard_type, original_tail=original_tail,
            )

        chosen["hazard"] = {
            "type": hazard_type,
            "label": hazard_type.upper().replace("_", " "),
            "lat": hazard_lat,
            "lon": hazard_lon,
            "radius_km": hazard_radius_km,
        }
        chosen["end"] = {"name": dest_name, "lat": dest_lat, "lon": dest_lon}
        return chosen
