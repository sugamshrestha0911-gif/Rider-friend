"""
End-to-end hardware diagnostic & verification script for ESP32-S3 SuperMini.
Tests: COM port discovery -> PING -> OLED_SCAN -> WEATHER -> NAV + Hazard -> TTS AUDIO.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "nepal_weather_app"))
from esp32_bridge import ESP32Bridge


def main():
    bridge = ESP32Bridge()
    ports = bridge.list_ports()
    print("Detected serial ports:", json.dumps(ports, indent=2))

    port = bridge.find_esp32_port()
    if not port:
        print("No ESP32-S3 COM port (VID 303A / COM3) currently plugged in.")
        print("Plug in the ESP32-S3 SuperMini via USB-C and re-run this script.")
        return 1

    res = bridge.connect(port)
    print("Connect result:", res)
    if not res.get("ok"):
        return 1

    bridge.start()
    time.sleep(1.0)
    print("PING ->", bridge.ping())
    time.sleep(0.5)
    print("OLED_SCAN ->", bridge.oled_scan())
    time.sleep(0.8)

    print("Sending WEATHER test...")
    bridge.send_weather({
        "city": "Kathmandu",
        "temp": 22.5,
        "aqi": 68,
        "condition": "Partly Cloudy",
        "humidity": 54,
        "wind": 9.2,
        "high": 25,
        "low": 13,
        "icon": "partly_cloudy",
    })
    time.sleep(1.5)

    print("Sending NAV + Hazard Alert test...")
    bridge.send_nav({
        "dest": "Pokhara",
        "dist_km": 142.0,
        "eta_min": 215,
        "progress": 34,
        "alt": True,
        "maneuver": "reroute",
        "instruction": "Take alt route via Muglin",
        "hazard": "EARTHQUAKE",
        "corner": {"city": "Muglin", "temp": 25.4, "aqi": 48, "icon": "sun"},
    })
    time.sleep(2.5)

    print("Testing offline Windows TTS -> ESP32 MAX98357A speaker...")
    tts_res = bridge.speak_text("Namaste! Nepal weather and rider navigation hardware is ready.")
    print("TTS result:", tts_res)
    time.sleep(2.5)

    print("Hardware status:", json.dumps(bridge.get_status(), indent=2))
    bridge.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
