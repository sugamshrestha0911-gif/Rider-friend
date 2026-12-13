"""
Nepal Location, Geocoding, Live Weather & Air Quality Service.
Loads all 753 Nepal municipalities & rural municipalities and queries
Open-Meteo Forecast + Air Quality APIs with a 5-minute TTL cache.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
from pathlib import Path
from typing import Any

import httpx

DATA_PATH = Path(__file__).resolve().parent / "data" / "nepal_locations.json"
CACHE_TTL_SECONDS = 300  # 5-minute weather & AQI cache

CITY_ALIASES = {
    "ktm": "Kathmandu",
    "pkr": "Pokhara",
    "bkt": "Bhaktapur",
    "ltp": "Lalitpur",
    "patan": "Lalitpur",
    "bwa": "Siddharthanagar",
    "bhairahawa": "Siddharthanagar",
    "brt": "Biratnagar",
    "birgunj": "Birgunj",
    "bharatpur": "Bharatpur",
    "chitwan": "Bharatpur",
    "lumbini": "Lumbini Sanskritik",
    "muktinath": "Waragung Muktikshetra",
    "namche": "Khumbu Pasanglhamu",
    "lukla": "Khumbu Pasanglhamu",
    "muglin": "Ichchhyakamana",
    "damauli": "Byas",
    "kurintar": "Ichchhyakamana",
    "naubise": "Dhunibesi",
    "malekhu": "Benighat Rorang",
    "dumre": "Bandipur",
    "abukhaireni": "Aanbookhaireni",
    "nagarkot": "Changunarayan",
    "dhulikhel": "Dhulikhel",
    "hetauda": "Hetauda",
    "janakpur": "Janakpurdham",
    "nepalgunj": "Nepalgunj",
    "dhangadhi": "Dhangadhi",
    "butwal": "Butwal",
    "itahari": "Itahari",
    "dharan": "Dharan",
}

WMO_MAP: dict[int, tuple[str, str]] = {
    0: ("Clear Sky", "sun"),
    1: ("Mainly Clear", "sun"),
    2: ("Partly Cloudy", "partly_cloudy"),
    3: ("Overcast", "cloud"),
    45: ("Foggy", "fog"),
    48: ("Rime Fog", "fog"),
    51: ("Light Drizzle", "rain"),
    53: ("Drizzle", "rain"),
    55: ("Dense Drizzle", "rain"),
    56: ("Freezing Drizzle", "rain"),
    57: ("Freezing Drizzle", "rain"),
    61: ("Light Rain", "rain"),
    63: ("Moderate Rain", "rain"),
    65: ("Heavy Rain", "rain"),
    66: ("Freezing Rain", "rain"),
    67: ("Heavy Frz Rain", "rain"),
    71: ("Light Snow", "snow"),
    73: ("Snowfall", "snow"),
    75: ("Heavy Snow", "snow"),
    77: ("Snow Grains", "snow"),
    80: ("Rain Showers", "rain"),
    81: ("Mod Showers", "rain"),
    82: ("Heavy Showers", "rain"),
    85: ("Snow Showers", "snow"),
    86: ("Heavy Snow Shwr", "snow"),
    95: ("Thunderstorm", "storm"),
    96: ("T-Storm & Hail", "storm"),
    99: ("Severe T-Storm", "storm"),
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def aqi_category(us_aqi: int) -> tuple[str, str]:
    if us_aqi <= 50:
        return "Good", "#22c55e"
    if us_aqi <= 100:
        return "Moderate", "#eab308"
    if us_aqi <= 150:
        return "Sensitive", "#f97316"
    if us_aqi <= 200:
        return "Unhealthy", "#ef4444"
    if us_aqi <= 300:
        return "Very Unhealthy", "#a855f7"
    return "Hazardous", "#991b1b"


def decode_wmo(code: int | None) -> tuple[str, str]:
    if code is None:
        return "Clear Sky", "sun"
    return WMO_MAP.get(int(code), ("Variable", "partly_cloudy"))


class WeatherService:
    def __init__(self) -> None:
        self.locations: list[dict[str, Any]] = []
        self._weather_cache: dict[tuple[float, float], tuple[float, dict[str, Any]]] = {}
        self._load_locations()

    def _load_locations(self) -> None:
        if DATA_PATH.exists():
            self.locations = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        else:
            self.locations = []

    def search_local(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            popular = ["Kathmandu", "Pokhara Lekhnath", "Lalitpur", "Bhaktapur", "Bharatpur", "Biratnagar", "Birgunj", "Butwal", "Hetauda", "Nepalgunj", "Janakpurdham", "Dhangadhi"]
            out = []
            for p in popular:
                for loc in self.locations:
                    if loc["name"].lower() == p.lower():
                        out.append(loc)
                        break
            return out[:limit]

        q_low = q.lower()
        alias_target = CITY_ALIASES.get(q_low)
        q_norm = alias_target.lower() if alias_target else q_low

        type_rank = {
            "Metropolitan City": 0,
            "Sub-Metropolitan City": 1,
            "Municipality": 2,
            "Rural Municipality": 3,
        }

        scored: list[tuple[int, int, int, str, dict[str, Any]]] = []
        for loc in self.locations:
            name_low = loc["name"].lower()
            dist_low = (loc.get("district") or "").lower()
            t_rank = type_rank.get(loc.get("type", ""), 4)
            if name_low == q_norm:
                tier = 0
            elif name_low.startswith(q_norm):
                tier = 1
            elif q_norm in name_low:
                tier = 2
            elif dist_low.startswith(q_norm):
                tier = 3
            elif q_norm in dist_low or q_low in (loc.get("display_name") or "").lower():
                tier = 4
            else:
                continue
            scored.append((tier, t_rank, len(loc["name"]), loc["name"], loc))

        scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        return [item[4] for item in scored[:limit]]

    async def search_locations(self, query: str, limit: int = 12, allow_remote: bool = True) -> list[dict[str, Any]]:
        local = self.search_local(query, limit=limit)
        q = (query or "").strip()
        if not allow_remote or not q or len(local) >= min(limit, 5):
            return local

        seen = {(l["name"].lower(), round(l["lat"], 2), round(l["lon"], 2)) for l in local}
        results = list(local)

        # Open-Meteo Geocoding fallback (Nepal)
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    params={"name": q, "count": 6, "language": "en", "format": "json", "country_code": "NP"},
                )
                if r.status_code == 200:
                    for item in r.json().get("results") or []:
                        lat = float(item["latitude"])
                        lon = float(item["longitude"])
                        name = item.get("name") or q
                        key = (name.lower(), round(lat, 2), round(lon, 2))
                        if key in seen:
                            continue
                        seen.add(key)
                        admin2 = item.get("admin2") or item.get("admin1") or "Nepal"
                        results.append({
                            "name": name,
                            "type": item.get("feature_code") or "Place",
                            "district": admin2,
                            "province": item.get("admin1") or "",
                            "lat": round(lat, 6),
                            "lon": round(lon, 6),
                            "display_name": f"{name} ({admin2}, Nepal)",
                        })
        except Exception:
            pass

        # OSM Nominatim fallback if still empty
        if not results:
            try:
                async with httpx.AsyncClient(timeout=6.0, headers={"User-Agent": "NepalWeatherRiderApp/1.0"}) as client:
                    r = await client.get(
                        "https://nominatim.openstreetmap.org/search",
                        params={"q": f"{q}, Nepal", "format": "json", "limit": 5, "countrycodes": "np"},
                    )
                    if r.status_code == 200:
                        for item in r.json() or []:
                            lat = float(item["lat"])
                            lon = float(item["lon"])
                            disp = item.get("display_name") or q
                            short = disp.split(",")[0].strip()
                            results.append({
                                "name": short,
                                "type": item.get("type") or "Place",
                                "district": "Nepal",
                                "province": "",
                                "lat": round(lat, 6),
                                "lon": round(lon, 6),
                                "display_name": disp,
                            })
            except Exception:
                pass

        return results[:limit]

    async def resolve_location(self, query: str) -> dict[str, Any] | None:
        matches = await self.search_locations(query, limit=1, allow_remote=True)
        return matches[0] if matches else None

    def nearest_location(self, lat: float, lon: float) -> dict[str, Any] | None:
        if not self.locations:
            return None
        best = None
        best_d = 1e9
        for loc in self.locations:
            d = haversine_km(lat, lon, loc["lat"], loc["lon"])
            if d < best_d:
                best_d = d
                best = loc
        if best is None:
            return None
        copy = dict(best)
        copy["distance_km"] = round(best_d, 2)
        return copy

    async def get_weather(self, lat: float, lon: float, city_name: str = "") -> dict[str, Any]:
        cache_key = (round(lat, 2), round(lon, 2))
        now = time.time()
        cached = self._weather_cache.get(cache_key)
        if cached and (now - cached[0]) < CACHE_TTL_SECONDS:
            data = dict(cached[1])
            if city_name:
                data["city"] = city_name
                data["oled_payload"] = self._build_oled_weather_payload(data)
            return data

        if not city_name:
            near = self.nearest_location(lat, lon)
            city_name = near["name"] if near else f"{lat:.2f}, {lon:.2f}"

        forecast_params = {
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m,wind_direction_10m,surface_pressure",
            "hourly": "temperature_2m,weather_code,precipitation_probability",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,sunrise,sunset",
            "timezone": "Asia/Kathmandu",
            "forecast_days": 5,
        }
        aqi_params = {
            "latitude": lat,
            "longitude": lon,
            "current": "us_aqi,pm2_5,pm10,ozone,nitrogen_dioxide",
            "timezone": "Asia/Kathmandu",
        }

        async with httpx.AsyncClient(timeout=10.0) as client:
            f_req = client.get("https://api.open-meteo.com/v1/forecast", params=forecast_params)
            a_req = client.get("https://air-quality-api.open-meteo.com/v1/air-quality", params=aqi_params)
            f_resp, a_resp = await asyncio.gather(f_req, a_req, return_exceptions=True)

        f_json: dict[str, Any] = {}
        a_json: dict[str, Any] = {}
        if isinstance(f_resp, httpx.Response) and f_resp.status_code == 200:
            f_json = f_resp.json()
        if isinstance(a_resp, httpx.Response) and a_resp.status_code == 200:
            a_json = a_resp.json()

        cur = f_json.get("current", {})
        daily = f_json.get("daily", {})
        hourly = f_json.get("hourly", {})
        aqi_cur = a_json.get("current", {})

        wcode = cur.get("weather_code", 0)
        condition, icon = decode_wmo(wcode)

        temp = float(cur.get("temperature_2m", 20.0))
        high = float((daily.get("temperature_2m_max") or [temp])[0])
        low = float((daily.get("temperature_2m_min") or [temp])[0])
        humidity = int(round(float(cur.get("relative_humidity_2m", 55))))
        wind = float(cur.get("wind_speed_10m", 5.0))
        feels_like = float(cur.get("apparent_temperature", temp))
        pressure = float(cur.get("surface_pressure", 1013.0))

        us_aqi = int(round(float(aqi_cur.get("us_aqi") or 50)))
        pm25 = round(float(aqi_cur.get("pm2_5") or 12.0), 1)
        pm10 = round(float(aqi_cur.get("pm10") or 20.0), 1)
        o3 = round(float(aqi_cur.get("ozone") or 40.0), 1)
        no2 = round(float(aqi_cur.get("nitrogen_dioxide") or 10.0), 1)
        cat, color = aqi_category(us_aqi)

        # Build 12-hour slice starting at current hour index
        h_times = hourly.get("time") or []
        h_temps = hourly.get("temperature_2m") or []
        h_codes = hourly.get("weather_code") or []
        h_pops = hourly.get("precipitation_probability") or []

        cur_time_str = str(cur.get("time") or "")[:13]
        start_idx = 0
        for idx, t in enumerate(h_times):
            if str(t)[:13] >= cur_time_str:
                start_idx = idx
                break

        hourly_12h = []
        for idx in range(start_idx, min(start_idx + 12, len(h_times))):
            hc, hi = decode_wmo(h_codes[idx] if idx < len(h_codes) else 0)
            hourly_12h.append({
                "time": h_times[idx][-5:],
                "iso": h_times[idx],
                "temp": round(float(h_temps[idx]), 1) if idx < len(h_temps) else temp,
                "condition": hc,
                "icon": hi,
                "precip_prob": int(h_pops[idx] or 0) if idx < len(h_pops) else 0,
            })

        # Build 5-day forecast
        d_times = daily.get("time") or []
        d_max = daily.get("temperature_2m_max") or []
        d_min = daily.get("temperature_2m_min") or []
        d_codes = daily.get("weather_code") or []
        d_prec = daily.get("precipitation_sum") or []

        daily_5d = []
        for idx in range(min(5, len(d_times))):
            dc, di = decode_wmo(d_codes[idx] if idx < len(d_codes) else 0)
            daily_5d.append({
                "date": d_times[idx],
                "high": round(float(d_max[idx]), 1) if idx < len(d_max) else high,
                "low": round(float(d_min[idx]), 1) if idx < len(d_min) else low,
                "condition": dc,
                "icon": di,
                "precip_mm": round(float(d_prec[idx] or 0.0), 1) if idx < len(d_prec) else 0.0,
            })

        result: dict[str, Any] = {
            "city": city_name,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "fetched_at": int(now),
            "cached": False,
            "current": {
                "temp": round(temp, 1),
                "feels_like": round(feels_like, 1),
                "humidity": humidity,
                "wind": round(wind, 1),
                "wind_dir": int(cur.get("wind_direction_10m") or 0),
                "pressure": round(pressure, 1),
                "weather_code": int(wcode or 0),
                "condition": condition,
                "icon": icon,
                "high": round(high, 1),
                "low": round(low, 1),
            },
            "aqi": {
                "us_aqi": us_aqi,
                "pm2_5": pm25,
                "pm10": pm10,
                "o3": o3,
                "no2": no2,
                "category": cat,
                "color": color,
            },
            "hourly_12h": hourly_12h,
            "daily_5d": daily_5d,
        }
        result["oled_payload"] = self._build_oled_weather_payload(result)

        stored = dict(result)
        stored["cached"] = True
        self._weather_cache[cache_key] = (now, stored)
        return result

    @staticmethod
    def _build_oled_weather_payload(data: dict[str, Any]) -> dict[str, Any]:
        cur = data["current"]
        aqi = data["aqi"]
        return {
            "city": data["city"],
            "temp": cur["temp"],
            "aqi": aqi["us_aqi"],
            "condition": cur["condition"],
            "humidity": cur["humidity"],
            "wind": cur["wind"],
            "high": cur["high"],
            "low": cur["low"],
            "icon": cur["icon"],
        }
