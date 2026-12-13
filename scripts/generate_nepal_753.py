"""
Build nepal_weather_app/data/nepal_locations.json containing all 753 local levels
(Metropolitan Cities, Sub-Metropolitan Cities, Municipalities, and Rural Municipalities)
of Nepal with accurate centroid coordinates, district, province, and type.
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

BASE_CDN = "https://cdn.jsdelivr.net/npm/nepali-geo-pro-max@2.0.0/dist/geo"

PROVINCE_MAP = {
    "P1": "Koshi",
    "P2": "Madhesh",
    "P3": "Bagmati",
    "P4": "Gandaki",
    "P5": "Lumbini",
    "P6": "Karnali",
    "P7": "Sudurpashchim",
}


def fetch_js_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "NepalWeatherAppSetup/1.0"})
    text = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
    # Extract the JSON object literal assigned to `var NAME = { ... };`
    start = text.find("{")
    if start < 0:
        raise ValueError(f"Could not find JSON object in {url}")
    obj, _ = json.JSONDecoder().raw_decode(text, start)
    return obj


def ring_area_and_centroid(ring):
    if not ring or len(ring) < 3:
        return 0.0, 0.0, 0.0
    area2 = 0.0
    cx = 0.0
    cy = 0.0
    n = len(ring)
    for i in range(n):
        x0, y0 = ring[i][0], ring[i][1]
        x1, y1 = ring[(i + 1) % n][0], ring[(i + 1) % n][1]
        cross = x0 * y1 - x1 * y0
        area2 += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(area2) < 1e-12:
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        return 1e-9, sum(xs) / len(xs), sum(ys) / len(ys)
    return abs(area2) * 0.5, cx / (3.0 * area2), cy / (3.0 * area2)


def geometry_centroid(geom):
    gtype = geom.get("type")
    coords = geom.get("coordinates", [])
    if gtype == "Point":
        return round(float(coords[1]), 6), round(float(coords[0]), 6)
    if gtype == "Polygon":
        _, cx, cy = ring_area_and_centroid(coords[0])
        return round(cy, 6), round(cx, 6)
    if gtype == "MultiPolygon":
        best_area = -1.0
        best_cx, best_cy = 0.0, 0.0
        for poly in coords:
            if not poly:
                continue
            area, cx, cy = ring_area_and_centroid(poly[0])
            if area > best_area:
                best_area = area
                best_cx, best_cy = cx, cy
        return round(best_cy, 6), round(best_cx, 6)
    raise ValueError(f"Unsupported geometry type: {gtype}")


def normalize_type(raw_type: str) -> str:
    low = (raw_type or "").strip().lower()
    if low == "metropolitan" or "mahanagarpalika" in low:
        return "Metropolitan City"
    if "sub-metropolitan" in low or "submetropolitan" in low or "upamahanagarpalika" in low:
        return "Sub-Metropolitan City"
    if "rural" in low or "gaunpalika" in low:
        return "Rural Municipality"
    if "municipality" in low or "nagarpalika" in low:
        return "Municipality"
    return raw_type.title() if raw_type else "Municipality"


def main():
    districts_geo = fetch_js_json(f"{BASE_CDN}/districts.js")
    district_lookup = {}
    for feat in districts_geo.get("features", []):
        props = feat.get("properties", {})
        did = props.get("id") or props.get("districtId")
        dname = props.get("nameEn") or props.get("name") or ""
        if did and dname:
            district_lookup[did] = dname

    local_geo = fetch_js_json(f"{BASE_CDN}/local-units.js")
    features = local_geo.get("features", [])
    print(f"Fetched {len(features)} local-unit features, {len(district_lookup)} districts")

    locations = []
    seen = set()
    for feat in features:
        props = feat.get("properties", {}) or {}
        geom = feat.get("geometry")
        if not geom:
            continue
        name = (props.get("nameEn") or "").strip()
        if not name:
            continue
        loc_type = normalize_type(props.get("type") or "")
        did = props.get("districtId") or ""
        pid = props.get("provinceId") or ""
        district = district_lookup.get(did, did)
        province = PROVINCE_MAP.get(pid, pid)
        lat, lon = geometry_centroid(geom)

        key = (name.lower(), district.lower(), loc_type.lower())
        if key in seen:
            continue
        seen.add(key)

        locations.append({
            "name": name,
            "name_ne": props.get("nameNe") or "",
            "type": loc_type,
            "district": district,
            "province": province,
            "lat": lat,
            "lon": lon,
            "display_name": f"{name} ({loc_type}, {district})" if district else name,
        })

    locations.sort(key=lambda x: (x["name"], x["district"]))
    out_path = Path(__file__).resolve().parent.parent / "nepal_weather_app" / "data" / "nepal_locations.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(locations, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {len(locations)} locations to {out_path}")
    if len(locations) != 753:
        print(f"WARNING: expected 753 locations, got {len(locations)}", file=sys.stderr)


if __name__ == "__main__":
    main()
