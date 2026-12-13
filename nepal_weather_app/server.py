"""
FastAPI Backend for Nepal Live Weather, AQI & Rider Navigation System.
Run: python -m uvicorn server:app --app-dir nepal_weather_app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import asyncio
import json
import re
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from esp32_bridge import ESP32Bridge
from rider_service import RiderService
from weather_service import WeatherService

BASE_DIR = Path(__file__).resolve().parent

weather_service = WeatherService()
rider_service = RiderService(weather_service)
esp32_bridge = ESP32Bridge()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    esp32_bridge.set_event_loop(asyncio.get_running_loop())
    esp32_bridge.start()
    yield
    esp32_bridge.stop()


app = FastAPI(title="Sawari Surakshya • Live Weather, AQI & Rider Navigation", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


# -------------------- Request Schemas --------------------
class ConnectReq(BaseModel):
    port: str | None = None


class SpeakReq(BaseModel):
    text: str


class AlertSoundReq(BaseModel):
    pattern: str = "hazard"
    text: str = ""


class RiderChatReq(BaseModel):
    message: str
    current_start: str = "Kathmandu"
    current_end: str = "Pokhara"
    speak_reply: bool = True


class VoiceQueryReq(BaseModel):
    text: str
    speak_reply: bool = True


class RiderRouteReq(BaseModel):
    start_query: str | None = None
    end_query: str | None = None
    start_lat: float | None = None
    start_lon: float | None = None
    end_lat: float | None = None
    end_lon: float | None = None
    start_name: str | None = None
    end_name: str | None = None


class RiderRerouteReq(BaseModel):
    cur_lat: float
    cur_lon: float
    dest_lat: float
    dest_lon: float
    dest_name: str = "Destination"
    hazard_lat: float
    hazard_lon: float
    hazard_type: str = "road_block"
    hazard_radius_km: float = 1.2
    hazards: list[dict[str, Any]] | None = None
    original_tail: list[list[float]] | None = None
    speak_alert: bool = True
    progress: float = 0.0
    attempt: int = 1


class RiderSyncReq(BaseModel):
    dest: str
    dist_km: float
    eta_min: int
    progress: float
    alt: bool = False
    maneuver: str = "straight"
    instruction: str = "Continue straight"
    hazard: str = ""
    current_lat: float
    current_lon: float
    current_city: str = ""


# -------------------- Page Routes --------------------
@app.get("/", response_class=HTMLResponse)
async def home_page(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {"location_count": len(weather_service.locations)},
    )


@app.get("/rider", response_class=HTMLResponse)
async def rider_page(request: Request):
    return templates.TemplateResponse(
        request,
        "rider.html",
        {"location_count": len(weather_service.locations)},
    )


# -------------------- Search & Weather APIs --------------------
@app.get("/api/search")
async def api_search(q: str = Query("", max_length=120), limit: int = Query(12, ge=1, le=30)):
    results = await weather_service.search_locations(q, limit=limit, allow_remote=True)
    return {"query": q, "total_dataset": len(weather_service.locations), "results": results}


@app.get("/api/weather")
async def api_weather(
    city: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    sync_esp32: bool = True,
):
    loc_info: dict[str, Any] | None = None
    resolved_name = city or ""

    if lat is None or lon is None:
        query = (city or "Kathmandu").strip()
        loc_info = await weather_service.resolve_location(query)
        if not loc_info:
            raise HTTPException(status_code=404, detail=f"Could not locate '{query}' in Nepal")
        lat = loc_info["lat"]
        lon = loc_info["lon"]
        resolved_name = loc_info["name"]
    else:
        near = weather_service.nearest_location(lat, lon)
        if not resolved_name and near:
            resolved_name = near["name"]
        loc_info = near

    data = await weather_service.get_weather(lat, lon, city_name=resolved_name)
    if loc_info:
        data["location"] = loc_info

    oled_sent = False
    if sync_esp32:
        oled_sent = esp32_bridge.send_weather(data["oled_payload"])
    data["oled_sent"] = oled_sent
    return data


@app.post("/api/voice/query")
async def api_voice_query(req: VoiceQueryReq):
    raw = (req.text or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty voice query")

    # Strip common conversational prefixes so city matching succeeds naturally
    cleaned = re.sub(
        r"^(?:what(?:'s| is) the |tell me (?:the )?|check |show |how(?:'s| is) )?(?:weather|aqi|air quality|temperature|forecast)?\s*(?:in|at|for|of)?\s*",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip(" ?!.")
    if not cleaned:
        cleaned = raw

    loc = await weather_service.resolve_location(cleaned)
    if not loc:
        # Try matching any token in the phrase against the 753 locations
        for token in re.findall(r"[A-Za-z]+", raw):
            if len(token) < 3:
                continue
            cand = weather_service.search_local(token, limit=1)
            if cand:
                loc = cand[0]
                break

    if not loc:
        raise HTTPException(status_code=404, detail=f"No Nepal city matched from '{raw}'")

    data = await weather_service.get_weather(loc["lat"], loc["lon"], city_name=loc["name"])
    data["location"] = loc
    data["spoken_query"] = raw

    if esp32_bridge.connected:
        esp32_bridge.send_weather(data["oled_payload"])
        if req.speak_reply:
            cur = data["current"]
            aqi = data["aqi"]
            speech = (
                f"{data['city']} weather is {cur['condition']}, "
                f"{round(cur['temp'])} degrees Celsius. "
                f"Air quality index is {aqi['us_aqi']}, {aqi['category']}."
            )
            asyncio.create_task(asyncio.to_thread(esp32_bridge.speak_text, speech))

    return data


# -------------------- ESP32 Hardware & SSE APIs --------------------
@app.get("/api/esp32/status")
async def api_esp32_status():
    return {**esp32_bridge.get_status(), "logs": esp32_bridge.logs[-25:]}


@app.post("/api/esp32/connect")
async def api_esp32_connect(req: ConnectReq):
    res = await asyncio.to_thread(esp32_bridge.connect, req.port)
    return {**res, "status": esp32_bridge.get_status()}


@app.post("/api/esp32/disconnect")
async def api_esp32_disconnect():
    await asyncio.to_thread(esp32_bridge.disconnect, True)
    return {"ok": True, "status": esp32_bridge.get_status()}


@app.post("/api/esp32/ping")
async def api_esp32_ping():
    ok = esp32_bridge.ping()
    return {"ok": ok}


@app.post("/api/esp32/oled-scan")
async def api_esp32_oled_scan():
    ok = esp32_bridge.oled_scan()
    return {"ok": ok}


@app.post("/api/esp32/listen")
async def api_esp32_listen():
    if not esp32_bridge.connected:
        raise HTTPException(status_code=400, detail="ESP32-S3 is not connected")
    ok = esp32_bridge.trigger_listen()
    return {"ok": ok}


@app.post("/api/esp32/speak")
async def api_esp32_speak(req: SpeakReq):
    if not esp32_bridge.connected:
        raise HTTPException(status_code=400, detail="ESP32-S3 is not connected")
    res = await asyncio.to_thread(esp32_bridge.speak_text, req.text)
    if not res.get("ok"):
        raise HTTPException(status_code=500, detail=res.get("error", "TTS failed"))
    return res


@app.post("/api/esp32/alert-sound")
async def api_esp32_alert_sound(req: AlertSoundReq):
    if not esp32_bridge.connected:
        return {"ok": False, "connected": False}
    pattern = req.pattern if req.pattern in ("hazard", "blocked", "chime") else "hazard"
    if req.text.strip():
        asyncio.create_task(asyncio.to_thread(esp32_bridge.speak_text, req.text.strip(), pattern))
    else:
        asyncio.create_task(asyncio.to_thread(esp32_bridge.play_alert_beep, pattern))
    return {"ok": True, "connected": True, "pattern": pattern}


@app.get("/api/events")
async def api_events(request: Request):
    queue = esp32_bridge.subscribe()

    async def event_stream():
        try:
            init_payload = json.dumps({"type": "status", **esp32_bridge.get_status()})
            yield f"data: {init_payload}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(msg)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            esp32_bridge.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# -------------------- Rider Routing & Hazard Rerouting APIs --------------------
@app.post("/api/rider/route")
async def api_rider_route(req: RiderRouteReq):
    s_lat, s_lon, s_name = req.start_lat, req.start_lon, req.start_name
    e_lat, e_lon, e_name = req.end_lat, req.end_lon, req.end_name

    if s_lat is None or s_lon is None:
        loc = await weather_service.resolve_location(req.start_query or "Kathmandu")
        if not loc:
            raise HTTPException(status_code=404, detail=f"Start location not found: {req.start_query}")
        s_lat, s_lon, s_name = loc["lat"], loc["lon"], loc["name"]

    if e_lat is None or e_lon is None:
        loc = await weather_service.resolve_location(req.end_query or "Pokhara")
        if not loc:
            raise HTTPException(status_code=404, detail=f"End location not found: {req.end_query}")
        e_lat, e_lon, e_name = loc["lat"], loc["lon"], loc["name"]

    route = await rider_service.compute_route(
        s_lat, s_lon, e_lat, e_lon,
        start_name=s_name or "Start",
        end_name=e_name or "Destination",
    )

    # Fetch starting city weather immediately for corner overlay & OLED sync
    start_city = route["cities_along"][0]["name"] if route["cities_along"] else (s_name or "Start")
    w = await weather_service.get_weather(s_lat, s_lon, city_name=start_city)
    route["current_weather"] = w

    if route["steps"]:
        first_step = route["steps"][0]
        nav_payload = {
            "dest": e_name or "Destination",
            "dist_km": route["distance_km"],
            "eta_min": route["duration_min"],
            "progress": 0,
            "alt": False,
            "maneuver": first_step["maneuver"],
            "instruction": first_step["instruction"],
            "hazard": "",
            "corner": {
                "city": w["city"],
                "temp": w["current"]["temp"],
                "aqi": w["aqi"]["us_aqi"],
                "icon": w["current"]["icon"],
            },
        }
        esp32_bridge.send_nav(nav_payload)

    return route


@app.post("/api/rider/reroute")
async def api_rider_reroute(req: RiderRerouteReq):
    alt_route = await rider_service.reroute_around_hazard(
        cur_lat=req.cur_lat,
        cur_lon=req.cur_lon,
        dest_lat=req.dest_lat,
        dest_lon=req.dest_lon,
        hazard_lat=req.hazard_lat,
        hazard_lon=req.hazard_lon,
        hazard_type=req.hazard_type,
        hazard_radius_km=req.hazard_radius_km,
        dest_name=req.dest_name,
        original_tail=req.original_tail,
        hazards=req.hazards,
        attempt=req.attempt,
    )

    if not alt_route.get("ok", True) or not alt_route.get("coords"):
        if esp32_bridge.connected and req.speak_alert:
            asyncio.create_task(
                asyncio.to_thread(
                    esp32_bridge.speak_text,
                    f"Alert! No safe alternative route found around {req.hazard_type.replace('_', ' ')}. Simulation stopped.",
                    "blocked",
                )
            )
        return alt_route

    near = weather_service.nearest_location(req.cur_lat, req.cur_lon)
    cur_city = near["name"] if near else "En Route"
    w = await weather_service.get_weather(req.cur_lat, req.cur_lon, city_name=cur_city)
    alt_route["current_weather"] = w

    h_label = req.hazard_type.upper().replace("_", " ")
    first_step = alt_route["steps"][0] if alt_route["steps"] else {"maneuver": "reroute", "instruction": "Taking Alt Route"}
    nav_payload = {
        "dest": req.dest_name,
        "dist_km": alt_route["distance_km"],
        "eta_min": alt_route["duration_min"],
        "progress": round(req.progress, 1),
        "alt": True,
        "maneuver": "reroute",
        "instruction": first_step["instruction"],
        "hazard": h_label,
        "corner": {
            "city": w["city"],
            "temp": w["current"]["temp"],
            "aqi": w["aqi"]["us_aqi"],
            "icon": w["current"]["icon"],
        },
    }
    esp32_bridge.send_nav(nav_payload)
    if esp32_bridge.connected:
        if req.speak_alert:
            speech = (
                f"Warning! {h_label} detected ahead near {cur_city}. "
                f"Taking fastest alternative route to {req.dest_name}."
            )
            asyncio.create_task(asyncio.to_thread(esp32_bridge.speak_text, speech, "hazard"))

    return alt_route


@app.post("/api/rider/sync")
async def api_rider_sync(req: RiderSyncReq):
    city = req.current_city
    if not city:
        near = weather_service.nearest_location(req.current_lat, req.current_lon)
        city = near["name"] if near else "En Route"

    w = await weather_service.get_weather(req.current_lat, req.current_lon, city_name=city)

    nav_payload = {
        "dest": req.dest,
        "dist_km": round(req.dist_km, 1),
        "eta_min": int(req.eta_min),
        "progress": round(req.progress, 1),
        "alt": req.alt,
        "maneuver": req.maneuver,
        "instruction": req.instruction,
        "hazard": req.hazard,
        "corner": {
            "city": w["city"],
            "temp": w["current"]["temp"],
            "aqi": w["aqi"]["us_aqi"],
            "icon": w["current"]["icon"],
        },
    }

    oled_sent = esp32_bridge.send_nav(nav_payload)

    return {
        "ok": True,
        "oled_sent": oled_sent,
        "weather": w,
        "nav_payload": nav_payload,
    }


def _clean_place_phrase(text: str) -> str:
    cleaned = re.sub(
        r"\b(please|route|direction|directions|original|origin|starting|start|final|destination|end|location|and\s+start|start\s+ride|navigate|go)\b",
        " ",
        text or "",
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"[:\-\>]+", " ", cleaned)
    return " ".join(cleaned.split()).strip(" .,!?")


def _extract_origin_dest_from_chat(raw: str) -> tuple[str | None, str | None]:
    text = (raw or "").strip()
    # 1. Explicit "from X to Y" or "X to Y" or "X -> Y"
    m = re.search(
        r"(?:from|origin|original(?:\s+direction)?|start(?:ing)?(?:\s+location)?)\s+(.+?)\s+(?:to|->|until|final(?:\s+direction)?|destination|end(?:\s+location)?)\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if m:
        return _clean_place_phrase(m.group(1)), _clean_place_phrase(m.group(2))

    # 2. Reverse "go to Y from X"
    m_rev = re.search(
        r"(?:to|destination)\s+(.+?)\s+(?:from|origin)\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if m_rev:
        return _clean_place_phrase(m_rev.group(2)), _clean_place_phrase(m_rev.group(1))

    # 3. Arrow or "A to B"
    m_arrow = re.match(
        r"^(?:route|navigate|take\s+me|drive|ride)?\s*(.+?)\s*(?:->|to)\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if m_arrow:
        a = _clean_place_phrase(m_arrow.group(1))
        b = _clean_place_phrase(m_arrow.group(2))
        if a and b:
            return a, b

    # 4. Destination only: "take me to Pokhara" / "go to Pokhara"
    m_dest = re.search(
        r"(?:take\s+me\s+to|go\s+to|route\s+to|navigate\s+to|head\s+to|destination\s+is)\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if m_dest:
        return None, _clean_place_phrase(m_dest.group(1))

    return None, None


@app.post("/api/rider/chat")
async def api_rider_chat(req: RiderChatReq):
    raw = (req.message or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty chat message")
    lower = raw.lower()

    # Check explicit ride / hazard control commands first (when not specifying a route)
    origin_q, dest_q = _extract_origin_dest_from_chat(raw)
    wants_auto_start = bool(re.search(r"\b(and\s+start|start\s+ride|begin\s+ride|go\s+now)\b", lower))

    if not origin_q and not dest_q:
        if any(k in lower for k in ("clear hazard", "remove hazard", "clear block")):
            return {
                "ok": True,
                "action": "clear_hazards",
                "reply": "Cleared all active hazards and restored the primary route.",
                "beep": "chime",
            }
        if any(k in lower for k in ("earthquake", "flood", "road block", "blockage", "add hazard", "trigger hazard", "simulate hazard")):
            h_type = "earthquake" if "earthquake" in lower else ("flooding" if "flood" in lower else "road_block")
            return {
                "ok": True,
                "action": "trigger_hazard",
                "hazard_type": h_type,
                "reply": f"Placed {h_type.replace('_', ' ')} ahead on your route. Sound alerts will trigger automatically within 2 km.",
                "beep": "chime",
            }
        if any(k in lower for k in ("pause ride", "pause simulation", "stop ride", "stop simulation")):
            return {
                "ok": True,
                "action": "pause_ride",
                "reply": "Rider simulation paused.",
            }
        if any(k in lower for k in ("reset ride", "restart ride")):
            return {
                "ok": True,
                "action": "reset_ride",
                "reply": "Ride simulation reset to the starting location.",
            }
        if any(k in lower for k in ("start ride", "begin simulation", "start simulation", "let's go", "lets go")):
            return {
                "ok": True,
                "action": "start_ride",
                "reply": "Ride simulation started! Monitoring active hazards within 2 km ahead.",
                "beep": "chime",
            }
        if "weather" in lower or "aqi" in lower:
            cleaned = re.sub(r"^.*?\b(?:weather|aqi|air quality)\b\s*(?:in|at|for|of)?\s*", "", raw, flags=re.IGNORECASE).strip(" ?!.")
            loc = await weather_service.resolve_location(cleaned or req.current_start or "Kathmandu")
            if loc:
                w = await weather_service.get_weather(loc["lat"], loc["lon"], city_name=loc["name"])
                cur, aqi = w["current"], w["aqi"]
                reply = f"{w['city']}: {cur['condition']}, {cur['temp']}°C, US AQI {aqi['us_aqi']} ({aqi['category']})."
                if esp32_bridge.connected and req.speak_reply:
                    asyncio.create_task(asyncio.to_thread(esp32_bridge.speak_text, reply))
                return {"ok": True, "action": "weather_info", "reply": reply, "weather": w}

        return {
            "ok": True,
            "action": "help",
            "reply": "Ask me for any route like 'Kathmandu to Pokhara' or 'From Muglin to Chitwan', or say 'Start Ride', 'Road Blockage', or 'Weather in Pokhara'. When a hazard is within 2 km ahead, I will alert you with sound on both your browser and device speaker!",
        }

    # Resolve origin & destination and compute route
    start_query = origin_q or req.current_start or "Kathmandu"
    end_query = dest_q or req.current_end or "Pokhara"

    start_loc = await weather_service.resolve_location(start_query)
    if not start_loc:
        return {
            "ok": False,
            "action": "error",
            "reply": f"I couldn't find starting location '{start_query}' in Nepal. Try a city or municipality like Kathmandu, Pokhara, or Muglin.",
        }

    end_loc = await weather_service.resolve_location(end_query)
    if not end_loc:
        return {
            "ok": False,
            "action": "error",
            "reply": f"I couldn't find final destination '{end_query}' in Nepal. Try another city or municipality name.",
        }

    route = await rider_service.compute_route(
        start_loc["lat"], start_loc["lon"],
        end_loc["lat"], end_loc["lon"],
        start_name=start_loc["name"],
        end_name=end_loc["name"],
    )
    start_city = route["cities_along"][0]["name"] if route["cities_along"] else start_loc["name"]
    w = await weather_service.get_weather(start_loc["lat"], start_loc["lon"], city_name=start_city)
    route["current_weather"] = w

    if route["steps"]:
        first_step = route["steps"][0]
        esp32_bridge.send_nav({
            "dest": end_loc["name"],
            "dist_km": route["distance_km"],
            "eta_min": route["duration_min"],
            "progress": 0,
            "alt": False,
            "maneuver": first_step["maneuver"],
            "instruction": first_step["instruction"],
            "hazard": "",
            "corner": {
                "city": w["city"],
                "temp": w["current"]["temp"],
                "aqi": w["aqi"]["us_aqi"],
                "icon": w["current"]["icon"],
            },
        })

    reply = (
        f"Route calculated: {start_loc['name']} -> {end_loc['name']} "
        f"({route['distance_km']} km, ~{route['duration_min']} min). "
        f"Hazard sound & voice alerts are armed for your browser and ESP32 speaker."
    )
    if esp32_bridge.connected and req.speak_reply:
        speech = f"Route ready from {start_loc['name']} to {end_loc['name']}, {round(route['distance_km'])} kilometers."
        asyncio.create_task(asyncio.to_thread(esp32_bridge.speak_text, speech, "chime"))

    return {
        "ok": True,
        "action": "set_route",
        "auto_start": wants_auto_start,
        "start": start_loc,
        "end": end_loc,
        "route": route,
        "reply": reply,
        "beep": "chime",
    }


def _get_lan_ips() -> list[str]:
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127."):
                ips.append(primary)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


@app.get("/api/network-info")
async def api_network_info(request: Request):
    port = request.url.port or 8000
    ips = _get_lan_ips()
    urls = [f"http://{ip}:{port}" for ip in ips]
    rider_urls = [f"http://{ip}:{port}/rider" for ip in ips]
    return {
        "port": port,
        "lan_ips": ips,
        "urls": urls,
        "rider_urls": rider_urls,
        "host_header": request.headers.get("host", f"localhost:{port}"),
    }


@app.get("/manifest.webmanifest")
async def web_manifest():
    return JSONResponse(
        content={
            "name": "Sawari Surakshya • Rider & Weather",
            "short_name": "Sawari",
            "description": "Live Nepal Weather, AQI & Fastest Safe Rider Routing",
            "start_url": "/rider",
            "display": "standalone",
            "background_color": "#f5f7fa",
            "theme_color": "#e83434",
        },
        media_type="application/manifest+json",
    )
