# Nepal Live Weather, AQI & Rider Navigation System

Full-stack real-time Nepal weather, US AQI, voice assistant, and dynamic hazard-rerouting navigation system built with **FastAPI**, **Leaflet + Google Maps + OSRM**, **Open-Meteo**, and **ESP32-S3 SuperMini**.

## Hardware Wiring (ESP32-S3 SuperMini)

| Peripheral | Signal | ESP32-S3 GPIO |
|---|---|---|
| **OLED SSD1306 (128x64 I2C)** | SDA | GPIO 12 |
| | SCL | GPIO 13 |
| **MAX98357A I2S0 Speaker Amp** | BCLK | GPIO 4 |
| | LRC | GPIO 5 |
| | DIN | GPIO 6 |
| **INMP441 I2S1 Microphone** | SCK | GPIO 7 |
| | WS | GPIO 8 |
| | SD | GPIO 1 |
| **Voice Query Trigger** | BOOT Button | GPIO 0 |
| **Status / Hazard LED** | Onboard RGB NeoPixel | GPIO 48 |

## 1. Flash ESP32-S3 Firmware

```powershell
powershell -ExecutionPolicy Bypass -File scripts\flash_esp32.ps1
```

Or specify a COM port explicitly:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\flash_esp32.ps1 -Port COM3
```

## 2. Run the FastAPI Server (PC & Mobile Phone Access)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_server.ps1
```

Or run uvicorn directly on all network interfaces (`0.0.0.0`):

```powershell
python -m uvicorn server:app --app-dir nepal_weather_app --host 0.0.0.0 --port 8000
```

## 3. Demo Flow

1. Open `http://127.0.0.1:8000` for the **Weather & AQI Hub** (753 Nepal municipalities & rural municipalities, 12h & 5-day forecast, Browser/ESP32 voice input, ESP32 OLED + MAX98357A speaker TTS).
2. Click **Rider Direction** (`/rider`), compute **Kathmandu → Pokhara**, click **Start Ride** so the top-right corner weather box & ESP32 OLED update as you pass cities.
3. Click **Random Hazard Ahead** (or **Earthquake** / **Road Blockage** / **Flooding** / **Click Map to Block**) to trigger dashed-red blocked route visualization, green alternative-road OSRM rerouting from the rider's current spot, NeoPixel flash + `"Taking Alt Route!"` OLED alert, and optional spoken alert on the ESP32 speaker.
