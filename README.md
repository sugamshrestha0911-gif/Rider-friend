# 🏍️ Sawari Surakshya (सवारी सुरक्षा)

**Real-Time Weather, Air Quality Monitoring & Proactive Hazard Rerouting System for Riders in Nepal**

[![Platform](https://img.shields.io/badge/Platform-Web%20%7C%20ESP32--S3-blue.svg)](#) [![Coverage](https://img.shields.io/badge/Coverage-753%20Local%20Levels%20of%20Nepal-red.svg)](#) [![Status](https://img.shields.io/badge/Status-Active%20Prototype-success.svg)](#)

---

## 📖 Overview

**Sawari Surakshya** (*Rider Safety*) is an intelligent, IoT-integrated rider safety and navigation platform built specifically for the challenging roads, micro-climates, and unpredictable terrain of Nepal.

Our mission is simple: **to protect riders from sudden road and environmental hazards while preventing them from going through unnecessary travel hassles.** By combining live meteorological data, Air Quality Index (AQI) alerts, turn-by-turn navigation, and proactive hazard rerouting with a handlebar-mounted **ESP32-S3 OLED & Audio HUD**, riders stay informed and safe without ever needing to pull over or check their phones mid-ride.

---

## ✨ Key Features

### 🌦️ Hyper-Local Weather & Air Quality (All 753 Local Levels)

* **Complete Nepal Coverage:** Instant access to live weather conditions across all **753 Municipalities and Rural Municipalities** in Nepal.
* **Detailed Atmospheric Metrics:** Real-time temperature, "Feels Like" index, humidity, wind speed, atmospheric pressure, 12-hour hourly breakdown, and 5-day forecasts.
* **US AQI & Health Advisories:** Live monitoring of **PM2.5, PM10, Ozone ($\text{O}_3$), and $\text{NO}_2$** levels with actionable rider health prompts (e.g., *"Elevated particulates — wear a riding mask"*).

### 🧭 Rider Direction & Proactive Hazard Rerouting

* **Smart Route Planning:** Turn-by-turn navigation between major hubs and local levels (e.g., Kathmandu $\rightarrow$ Pokhara, Chitwan, Lumbini, Hetauda) with live GPS tracking and ride simulation.
* **Proactive Hazard Detection:** Real-time monitoring for **Earthquakes, Flooding, Landslides, and Road Blockages**.
* **Automatic Safe Bypass:** When a hazard is detected on the active path (e.g., an earthquake warning 10.1 km ahead), the system monitors proximity and automatically triggers the fastest safe alternative route (e.g., rerouting onto Prithvi Rajmarg) once within the 2.0 km threshold.
* **Interactive Hazard Mapping:** Riders or dispatchers can manually drop custom road blockages directly onto the map to test or report live conditions.

### 🔌 ESP32-S3 Hardware & Voice Integration

* **Handlebar OLED Sync (`0x3C`):** Seamlessly syncs live passing-city weather, AQI badges, and turn-by-turn directional arrows directly to an ESP32-connected OLED display over Serial/COM (`COM3`).
* **Hands-Free Voice Control & Audio Alerts:**
  * **Voice Input:** Search destinations via **Browser Voice** or the onboard **ESP32 Microphone (3s capture)**.
  * **Audio Dispatch (TTS):** Spoken turn-by-turn cues, weather summaries, and urgent hazard warnings played directly through the **ESP32 Speaker** so riders keep their eyes on the road.
* **Built-in AI Rider Assistant & Phone Link:** Integrated chat assistant and companion phone linking for effortless trip management.

---

## 🛠️ System Architecture & Tech Stack

* **Frontend & Mapping:** Interactive Web Dashboard, Leaflet / Google Maps Routing Engine, Web Speech API (Voice Recognition & TTS)
* **Weather & Environmental Data:** Hyper-local Meteorological & Air Quality APIs covering 753 Nepalese administrative units
* **Hardware / IoT Module:**
  * **Microcontroller:** ESP32-S3
  * **Display:** I2C OLED Display (`0x3C`) for handlebar telemetry
  * **Audio I/O:** Onboard Microphone (Voice Commands) & Speaker (TTS Hazard Alerts)
  * **Communication:** Web Serial API (`COM` port sync) / Phone Link

---

## 🚀 Getting Started

### Prerequisites

* A modern Chromium-based browser (Chrome, Edge, or Brave) with **Web Serial API** support for ESP32 communication.
* **ESP32-S3** microcontroller wired to an I2C OLED (`0x3C`), microphone module, and speaker/amplifier.

### Installation & Setup

1. **Clone the repository:**

   ```bash
   git clone https://github.com/your-username/sawari-surakshya.git
   cd sawari-surakshya
   ```

2. **Flash the ESP32-S3 Firmware:**

   * Open the `/firmware` directory in Arduino IDE or PlatformIO.
   * Install required OLED (`Adafruit_SSD1306` / `U8g2`) and Audio/Serial libraries.
   * Connect your ESP32-S3 via USB (e.g., `COM3`) and upload the sketch.

3. **Launch the Web Dashboard:**

   * Open `index.html` (or start your local development server).
   * Click **`ESP32: COM3 (OLED 0x3C)`** in the top navigation bar to pair your handlebar unit.
   * Select a municipality or switch to **Rider Direction** to start a safe, hazard-monitored journey!

---

## 👥 Meet the Team

| Name | Section / Group |
| :--- | :--- |
| **Prajin Ganesh** | MB2 |
| **Shrilesh Shrestha** | MC2 |
| **Sugam Shrestha** | MC2 |
| **Rahul Ray** | DD1 |

---

## 🔮 Future Roadmap

* \[ \] Crowdsourced real-time rider hazard reporting (potholes, landslides, traffic jams).
* \[ \] Offline map caching and LoRa/BLE fallback for high-altitude Himalayan highways with low cellular connectivity.
* \[ \] Automatic crash/fall detection using an onboard IMU (MPU6050) on the ESP32-S3 with emergency SOS dispatch.

---

<p align="center"> Built with ❤️ for safer roads across Nepal — <strong>Sawari Surakshya</strong> </p>
