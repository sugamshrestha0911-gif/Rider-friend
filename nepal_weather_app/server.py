"""
FastAPI Backend for Nepal Live Weather, AQI & Rider Navigation System.
Run: python -m uvicorn server:app --app-dir nepal_weather_app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse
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


app = FastAPI(title="Nepal Live Weather, AQI & Rider Navigation", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


# -------------------- Request Schemas --------------------
class ConnectReq(BaseModel):
    port: str | None = None


class SpeakReq(BaseModel):
    text: str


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
    hazard_radius_km: float = 2.0
    hazards: list[dict[str, Any]] | None = None
    original_tail: list[list[float]] | None = None
    speak_alert: bool = True
    progress: float = 0.0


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
    if sync_esp32 and esp32_bridge.connected:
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

    if esp32_bridge.connected and route["steps"]:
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
    )

    near = weather_service.nearest_location(req.cur_lat, req.cur_lon)
    cur_city = near["name"] if near else "En Route"
    w = await weather_service.get_weather(req.cur_lat, req.cur_lon, city_name=cur_city)
    alt_route["current_weather"] = w

    h_label = req.hazard_type.upper().replace("_", " ")
    if esp32_bridge.connected:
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

        if req.speak_alert:
            speech = (
                f"Warning! {h_label} detected ahead near {cur_city}. "
                f"Taking alternative route to {req.dest_name}."
            )
            asyncio.create_task(asyncio.to_thread(esp32_bridge.speak_text, speech))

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

    oled_sent = False
    if esp32_bridge.connected:
        oled_sent = esp32_bridge.send_nav(nav_payload)

    return {
        "ok": True,
        "oled_sent": oled_sent,
        "weather": w,
        "nav_payload": nav_payload,
    }
