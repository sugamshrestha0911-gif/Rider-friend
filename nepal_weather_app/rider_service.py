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


def _point_to_segment_km(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    dx = bx - ax
    dy = by - ay
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / len_sq
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    cx = ax + t * dx
    cy = ay + t * dy
    return math.hypot(px - cx, py - cy)


def _min_distance_to_point(coords: list[list[float]], lat: float, lon: float) -> float:
    """Exact minimum point-to-polyline distance (km) across every segment."""
    if not coords:
        return 1e9
    ky = 111.32
    kx = 111.32 * math.cos(math.radians(lat))
    if len(coords) == 1:
        return math.hypot((coords[0][1] - lon) * kx, (coords[0][0] - lat) * ky)

    best = 1e9
    ax = (coords[0][1] - lon) * kx
    ay = (coords[0][0] - lat) * ky
    for i in range(1, len(coords)):
        bx = (coords[i][1] - lon) * kx
        by = (coords[i][0] - lat) * ky
        d = _point_to_segment_km(0.0, 0.0, ax, ay, bx, by)
        if d < best:
            best = d
        ax, ay = bx, by
    return best


def _clears_all_hazards(
    coords: list[list[float]], hazards: list[dict[str, Any]], factor: float = 1.0
) -> tuple[bool, float]:
    """Return (clears_all, worst_clearance_margin_km)."""
    if not hazards:
        return True, 1e9
    min_margin = 1e9
    for h in hazards:
        h_lat = float(h["lat"])
        h_lon = float(h["lon"])
        h_rad = float(h.get("radius_km", 2.0)) * factor
        d = _min_distance_to_point(coords, h_lat, h_lon)
        margin = d - h_rad
        if margin < min_margin:
            min_margin = margin
    return min_margin >= 0.0, min_margin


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
        duration_sec = round(float(route_obj.get("duration", 0.0)), 1)
        dur_min = max(1, int(round(duration_sec / 60.0)))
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
            "duration_sec": duration_sec,
            "steps": steps_out,
            "cities_along": cities,
            "alt": alt,
            "source": source,
        }

    async def _query_osrm(
        self,
        waypoints: list[tuple[float, float]],
        alternatives: bool = True,
        client: httpx.AsyncClient | None = None,
    ) -> list[dict[str, Any]]:
        coord_str = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in waypoints)
        url = f"{OSRM_BASE}/{coord_str}"
        params = {
            "overview": "full",
            "geometries": "geojson",
            "steps": "true",
            "alternatives": "true" if alternatives else "false",
        }
        try:
            if client is not None:
                r = await client.get(url, params=params)
            else:
                async with httpx.AsyncClient(timeout=10.0) as local_client:
                    r = await local_client.get(url, params=params)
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
            fastest = min(routes, key=lambda r: (float(r.get("duration", 1e9)), float(r.get("distance", 1e9))))
            parsed = self._parse_osrm_route(fastest, alt=False, source="osrm")
        else:
            parsed = self._straight_line_fallback(start_lat, start_lon, end_lat, end_lon, end_name)

        parsed["start"] = {"name": start_name, "lat": start_lat, "lon": start_lon}
        parsed["end"] = {"name": end_name, "lat": end_lat, "lon": end_lon}
        return parsed

    def _bypass_single_hazard_segment(
        self,
        cur_lat: float,
        cur_lon: float,
        post_lat: float,
        post_lon: float,
        hazard_lat: float,
        hazard_lon: float,
        hazard_radius_km: float,
        all_hazards: list[dict[str, Any]],
    ) -> list[list[float]]:
        """Build a smooth polyline detour from (cur_lat, cur_lon) to (post_lat, post_lon) avoiding hazards."""
        ky = 111.32
        kx = 111.32 * math.cos(math.radians(hazard_lat)) or 1e-6
        vx = (post_lon - cur_lon) * kx
        vy = (post_lat - cur_lat) * ky
        vnorm = math.hypot(vx, vy) or 1.0
        ux, uy = vx / vnorm, vy / vnorm
        px, py = -uy, ux  # perpendicular unit vector in km space

        def to_latlon(dx_km: float, dy_km: float) -> tuple[float, float]:
            return (hazard_lat + dy_km / ky, hazard_lon + dx_km / kx)

        # If starting inside or very close to the hazard zone, step radially outward first
        cur_dx = (cur_lon - hazard_lon) * kx
        cur_dy = (cur_lat - hazard_lat) * ky
        cur_r = math.hypot(cur_dx, cur_dy)
        escape_pt: tuple[float, float] | None = None
        if cur_r < hazard_radius_km * 1.35:
            if cur_r > 0.05:
                ex_u, ey_u = cur_dx / cur_r, cur_dy / cur_r
            else:
                ex_u, ey_u = px, py
            escape_pt = to_latlon(ex_u * (hazard_radius_km * 1.45), ey_u * (hazard_radius_km * 1.45))

        best_clearing_arc: list[list[float]] | None = None
        best_clearing_km = 1e9
        best_arc: list[list[float]] | None = None
        best_margin = -1e9

        for scale in (1.85, 2.4, 3.1, 4.0):
            offset_km = max(hazard_radius_km * scale, hazard_radius_km + 1.8)
            for side in (1.0, -1.0):
                sh_in = to_latlon(
                    -ux * (hazard_radius_km * 1.25) + side * px * (offset_km * 0.72),
                    -uy * (hazard_radius_km * 1.25) + side * py * (offset_km * 0.72),
                )
                apex = to_latlon(side * px * offset_km, side * py * offset_km)
                sh_out = to_latlon(
                    ux * (hazard_radius_km * 1.25) + side * px * (offset_km * 0.72),
                    uy * (hazard_radius_km * 1.25) + side * py * (offset_km * 0.72),
                )

                ctrl_pts: list[tuple[float, float]] = [(cur_lat, cur_lon)]
                if escape_pt is not None:
                    ctrl_pts.append(escape_pt)
                elif cur_r > hazard_radius_km * 1.25:
                    ctrl_pts.append(sh_in)
                ctrl_pts.extend([apex, sh_out, (post_lat, post_lon)])

                candidate_arc: list[list[float]] = []
                for i in range(len(ctrl_pts) - 1):
                    a, b = ctrl_pts[i], ctrl_pts[i + 1]
                    steps = 10
                    for s in range(steps):
                        t = s / float(steps)
                        candidate_arc.append([
                            round(a[0] + (b[0] - a[0]) * t, 6),
                            round(a[1] + (b[1] - a[1]) * t, 6),
                        ])
                candidate_arc.append([round(post_lat, 6), round(post_lon, 6)])

                clears, margin = _clears_all_hazards(candidate_arc, all_hazards, factor=1.2)
                if clears:
                    arc_km = _cumulative_distances(candidate_arc)[-1]
                    if arc_km < best_clearing_km:
                        best_clearing_km = arc_km
                        best_clearing_arc = candidate_arc
                elif margin > best_margin:
                    best_margin = margin
                    best_arc = candidate_arc

        if best_clearing_arc is not None:
            return best_clearing_arc
        return list(best_arc or [[round(cur_lat, 6), round(cur_lon, 6)], [round(post_lat, 6), round(post_lon, 6)]])

    def _ensure_route_clears_all_hazards(
        self,
        coords: list[list[float]],
        all_hazards: list[dict[str, Any]],
        dest_lat: float,
        dest_lon: float,
    ) -> list[list[float]]:
        """Splice local bypass arcs around any remaining hazard intersections along coords."""
        if not coords or len(coords) < 2 or not all_hazards:
            return coords

        out = list(coords)
        for _ in range(2):
            changed = False
            for h in all_hazards:
                h_lat = float(h["lat"])
                h_lon = float(h["lon"])
                h_rad = float(h.get("radius_km", 2.0))
                safe_rad = h_rad * 1.15

                hit_idx = -1
                for i in range(len(out) - 1):
                    ky = 111.32
                    kx = 111.32 * math.cos(math.radians(h_lat))
                    d = _point_to_segment_km(
                        0.0, 0.0,
                        (out[i][1] - h_lon) * kx, (out[i][0] - h_lat) * ky,
                        (out[i + 1][1] - h_lon) * kx, (out[i + 1][0] - h_lat) * ky,
                    )
                    if d < safe_rad:
                        hit_idx = i
                        break
                if hit_idx == -1:
                    continue

                in_idx = hit_idx
                for i in range(hit_idx, -1, -1):
                    if haversine_km(out[i][0], out[i][1], h_lat, h_lon) >= h_rad * 1.4:
                        in_idx = i
                        break
                else:
                    in_idx = 0

                out_idx = -1
                for i in range(hit_idx + 1, len(out)):
                    if haversine_km(out[i][0], out[i][1], h_lat, h_lon) >= h_rad * 1.4:
                        out_idx = i
                        break

                entry_pt = out[in_idx]
                if out_idx != -1:
                    exit_pt = out[out_idx]
                    tail = out[out_idx + 1 :]
                else:
                    exit_pt = [dest_lat, dest_lon]
                    tail = []

                arc = self._bypass_single_hazard_segment(
                    entry_pt[0], entry_pt[1],
                    exit_pt[0], exit_pt[1],
                    h_lat, h_lon, h_rad, all_hazards,
                )
                out = out[:in_idx] + arc + tail
                changed = True
            if not changed:
                break
        return out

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
        hazards: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Construct a clean local bypass arc strictly outside all blocked hazard zones."""
        all_hazards = hazards or [{
            "lat": hazard_lat,
            "lon": hazard_lon,
            "radius_km": hazard_radius_km,
            "type": hazard_type,
        }]

        # Find rejoin point along original_tail strictly past the hazard
        post_lat = hazard_lat + (dest_lat - hazard_lat) * 0.25
        post_lon = hazard_lon + (dest_lon - hazard_lon) * 0.25
        post_idx = -1
        if original_tail and len(original_tail) > 4:
            passed_hazard = False
            closest_idx = 0
            closest_d = 1e9
            for idx, pt in enumerate(original_tail):
                d_haz = haversine_km(pt[0], pt[1], hazard_lat, hazard_lon)
                if d_haz < closest_d:
                    closest_d = d_haz
                    closest_idx = idx
                if d_haz <= hazard_radius_km * 1.15:
                    passed_hazard = True
                elif passed_hazard and d_haz >= hazard_radius_km * 1.5:
                    post_lat, post_lon = pt[0], pt[1]
                    post_idx = idx
                    break
            if post_idx == -1:
                for idx in range(closest_idx, len(original_tail)):
                    pt = original_tail[idx]
                    if haversine_km(pt[0], pt[1], hazard_lat, hazard_lon) >= hazard_radius_km * 1.45:
                        post_lat, post_lon = pt[0], pt[1]
                        post_idx = idx
                        break

        arc_coords = self._bypass_single_hazard_segment(
            cur_lat, cur_lon, post_lat, post_lon,
            hazard_lat, hazard_lon, hazard_radius_km, all_hazards,
        )

        # Append remaining original route tail after post point if available
        if original_tail and post_idx >= 0 and post_idx < len(original_tail):
            arc_coords.extend(original_tail[post_idx + 1 :])
        elif original_tail:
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

        # Guarantee the entire route clears every active hazard zone
        arc_coords = self._ensure_route_clears_all_hazards(arc_coords, all_hazards, dest_lat, dest_lon)

        cum = _cumulative_distances(arc_coords)
        bypass_km = round(cum[min(len(cum) - 1, 35)] if cum else max(hazard_radius_km * 2.5, 4.0), 2)
        dist_km = round(cum[-1] * 1.04, 2) if cum else round(haversine_km(cur_lat, cur_lon, dest_lat, dest_lon) * 1.35, 2)
        duration_sec = round(dist_km / 36.0 * 3600.0, 1)
        dur_min = max(3, int(round(duration_sec / 60.0)))
        cities = self.extract_cities_along_route(arc_coords, dist_km)
        h_label = hazard_type.replace("_", " ").title()
        return {
            "coords": arc_coords,
            "distance_km": dist_km,
            "duration_min": dur_min,
            "duration_sec": duration_sec,
            "steps": [
                {
                    "instruction": f"Take alternative bypass around {h_label}",
                    "maneuver": "reroute",
                    "distance_km": bypass_km,
                    "duration_min": max(2, int(round(bypass_km / 30.0 * 60.0))),
                    "start_km": 0.0,
                    "lat": cur_lat,
                    "lon": cur_lon,
                    "road": "Alternative Bypass",
                },
                {
                    "instruction": f"Rejoin main route toward {dest_name}",
                    "maneuver": "slight_right",
                    "distance_km": max(0.5, round(dist_km - bypass_km, 2)),
                    "duration_min": max(1, dur_min - 2),
                    "start_km": bypass_km,
                    "lat": post_lat,
                    "lon": post_lon,
                    "road": "Main Highway",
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
        hazard_radius_km: float = 1.2,
        dest_name: str = "Destination",
        original_tail: list[list[float]] | None = None,
        hazards: list[dict[str, Any]] | None = None,
        attempt: int = 1,
    ) -> dict[str, Any]:
        all_hazards = list(hazards or [])
        if not all_hazards:
            all_hazards = [{
                "lat": hazard_lat,
                "lon": hazard_lon,
                "radius_km": hazard_radius_km,
                "type": hazard_type,
            }]

        # If rider or destination is trapped inside an active hazard zone, no safe route exists
        start_clear, _ = _clears_all_hazards([[cur_lat, cur_lon]], all_hazards, factor=1.0)
        dest_clear, _ = _clears_all_hazards([[dest_lat, dest_lon]], all_hazards, factor=1.0)
        if not start_clear or not dest_clear:
            return {
                "ok": False,
                "trapped": True,
                "error": "No safe alternative route found",
                "coords": [],
                "distance_km": 0.0,
                "duration_min": 0,
                "steps": [],
                "cities_along": [],
                "alt": True,
                "source": "blocked",
                "end": {"name": dest_name, "lat": dest_lat, "lon": dest_lon},
            }

        candidates: list[tuple[float, dict[str, Any]]] = []
        est_direct_km = max(10.0, haversine_km(cur_lat, cur_lon, dest_lat, dest_lon) * 1.4)
        baseline_km = est_direct_km
        baseline_dur_sec = est_direct_km / 38.0 * 3600.0

        async with httpx.AsyncClient(timeout=8.0) as client:
            # 1. Probe OSRM alternatives=true directly
            direct_alts = await self._query_osrm([(cur_lat, cur_lon), (dest_lat, dest_lon)], alternatives=True, client=client)
            if direct_alts:
                baseline_km = max(baseline_km, float(direct_alts[0].get("distance", 0.0)) / 1000.0)
                baseline_dur_sec = max(60.0, float(direct_alts[0].get("duration", baseline_dur_sec)))
            max_allowed_km = max(baseline_km * (2.4 + 0.3 * max(0, attempt - 1)) + 35.0, 120.0)

            for r in direct_alts:
                parsed = self._parse_osrm_route(r, alt=True, source="osrm_alt")
                if parsed["distance_km"] > max_allowed_km:
                    continue
                clears, margin = _clears_all_hazards(parsed["coords"], all_hazards, factor=1.0)
                if clears:
                    candidates.append((margin, parsed))

            # 2. Probe lateral & regional town detours unless a direct alt is already near-optimal in travel time
            has_near_optimal_fast = any(
                c[1].get("duration_sec", 1e9) <= baseline_dur_sec * 1.10 for c in candidates
            )
            if not has_near_optimal_fast:
                ky = 111.32
                kx = 111.32 * math.cos(math.radians(hazard_lat)) or 1e-6
                vx = (dest_lon - cur_lon) * kx
                vy = (dest_lat - cur_lat) * ky
                norm = math.hypot(vx, vy) or 1.0
                ux, uy = vx / norm, vy / norm
                px, py = -uy, ux

                if attempt <= 1:
                    lat_scales = (max(3.8, hazard_radius_km * 2.5), 10.0, 24.0)
                elif attempt == 2:
                    lat_scales = (max(6.0, hazard_radius_km * 3.5), 18.0, 42.0)
                else:
                    lat_scales = (max(9.0, hazard_radius_km * 4.5), 28.0, 65.0)

                probe_chains: list[list[tuple[float, float]]] = []
                for side in (1.0, -1.0):
                    for km in lat_scales:
                        wp_lat = hazard_lat + (side * py * km) / ky
                        wp_lon = hazard_lon + (side * px * km) / kx
                        probe_chains.append([(cur_lat, cur_lon), (wp_lat, wp_lon), (dest_lat, dest_lon)])

                    # Two-point flanking bypass around hazard
                    flank_mult = 2.6 if attempt <= 1 else 3.6 + 0.8 * (attempt - 2)
                    flank_km = max(4.2, hazard_radius_km * flank_mult)
                    pre_lat = hazard_lat + (-uy * flank_km * 0.7 + side * py * flank_km) / ky
                    pre_lon = hazard_lon + (-ux * flank_km * 0.7 + side * px * flank_km) / kx
                    post_lat = hazard_lat + (uy * flank_km * 0.7 + side * py * flank_km) / ky
                    post_lon = hazard_lon + (ux * flank_km * 0.7 + side * px * flank_km) / kx
                    probe_chains.append([(cur_lat, cur_lon), (pre_lat, pre_lon), (post_lat, post_lon), (dest_lat, dest_lon)])

                # Add laterally offset Nepal towns across short/medium/regional bands (4..115 km)
                band_near: list[tuple[float, dict[str, Any]]] = []
                band_mid: list[tuple[float, dict[str, Any]]] = []
                band_far: list[tuple[float, dict[str, Any]]] = []
                for loc in self.weather_service.locations:
                    d_haz = haversine_km(loc["lat"], loc["lon"], hazard_lat, hazard_lon)
                    if not (max(3.5, hazard_radius_km * 1.8) <= d_haz <= 115.0):
                        continue
                    pt_clear, _ = _clears_all_hazards([[loc["lat"], loc["lon"]]], all_hazards, factor=1.25)
                    if not pt_clear:
                        continue
                    dx = (loc["lon"] - hazard_lon) * kx
                    dy = (loc["lat"] - hazard_lat) * ky
                    lat_offset = abs(dx * px + dy * py)
                    if lat_offset < 2.5:
                        continue
                    score = d_haz - lat_offset * 0.6
                    if d_haz <= 30.0:
                        band_near.append((score, loc))
                    elif d_haz <= 65.0:
                        band_mid.append((score, loc))
                    else:
                        band_far.append((score, loc))
                band_near.sort(key=lambda x: x[0])
                band_mid.sort(key=lambda x: x[0])
                band_far.sort(key=lambda x: x[0])
                for _, loc in (band_near[:2] + band_mid[:3] + band_far[:3]):
                    probe_chains.append([(cur_lat, cur_lon), (loc["lat"], loc["lon"]), (dest_lat, dest_lon)])

                sem = asyncio.Semaphore(8)

                async def _probe(chain: list[tuple[float, float]]):
                    async with sem:
                        return await self._query_osrm(chain, alternatives=True, client=client)

                results = await asyncio.gather(*[_probe(c) for c in probe_chains[:16]], return_exceptions=True)
                for res in results:
                    if not isinstance(res, list) or not res:
                        continue
                    for r_alt in res:
                        parsed = self._parse_osrm_route(r_alt, alt=True, source="osrm_detour")
                        if parsed["distance_km"] > max_allowed_km:
                            continue
                        clears, margin = _clears_all_hazards(parsed["coords"], all_hazards, factor=1.0)
                        if clears:
                            candidates.append((margin, parsed))

        if candidates:
            # Pick the FASTEST safe route to the final destination (duration_sec, then distance_km, then margin)
            candidates.sort(
                key=lambda item: (
                    float(item[1].get("duration_sec", item[1]["duration_min"] * 60.0)),
                    float(item[1]["distance_km"]),
                    -float(item[0]),
                )
            )
            chosen = candidates[0][1]
        else:
            # 3. Local bypass arc fallback (strictly clearing all hazard zones)
            chosen = self._build_local_bypass_arc(
                cur_lat, cur_lon, dest_lat, dest_lon,
                hazard_lat, hazard_lon, hazard_radius_km,
                dest_name, hazard_type, original_tail=original_tail,
                hazards=all_hazards,
            )

        clears_final, _ = _clears_all_hazards(chosen["coords"], all_hazards, factor=1.0)
        if not clears_final:
            return {
                "ok": False,
                "error": "No safe alternative route found",
                "coords": [],
                "distance_km": 0.0,
                "duration_min": 0,
                "steps": [],
                "cities_along": [],
                "alt": True,
                "source": "blocked",
                "end": {"name": dest_name, "lat": dest_lat, "lon": dest_lon},
            }

        chosen["ok"] = True
        chosen["hazard"] = {
            "type": hazard_type,
            "label": hazard_type.upper().replace("_", " "),
            "lat": hazard_lat,
            "lon": hazard_lon,
            "radius_km": hazard_radius_km,
        }
        chosen["end"] = {"name": dest_name, "lat": dest_lat, "lon": dest_lon}
        return chosen
