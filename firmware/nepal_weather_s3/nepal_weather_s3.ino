/*
 * Nepal Live Weather, AQI & Rider Navigation System
 * Target: ESP32-S3 SuperMini
 * FQBN:   esp32:esp32:esp32s3:CDCOnBoot=cdc,PSRAM=enabled
 *
 * Hardware Pinout:
 *   OLED SSD1306 (128x64 I2C) : SDA = GPIO 12, SCL = GPIO 13
 *   I2S0 Speaker (MAX98357A)  : BCLK = GPIO 4, LRC = GPIO 5, DIN = GPIO 6
 *   I2S1 Mic (INMP441)        : SCK = GPIO 7, WS = GPIO 8, SD = GPIO 1
 *   BOOT Button (3s Voice)    : GPIO 0 (Active LOW)
 *   Onboard RGB NeoPixel      : GPIO 48
 */

#include <Arduino.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <ArduinoJson.h>
#include <ESP_I2S.h>

// -------------------- Pin Configuration --------------------
static const int OLED_SDA     = 12;
static const int OLED_SCL     = 13;
static const int SCREEN_W     = 128;
static const int SCREEN_H     = 64;

static const int SPK_BCLK     = 4;
static const int SPK_LRC      = 5;
static const int SPK_DIN      = 6;

static const int MIC_SCK      = 7;
static const int MIC_WS       = 8;
static const int MIC_SD       = 1;

static const int BOOT_BTN_PIN = 0;
static const int RGB_LED_PIN  = 48;

static const uint32_t I2S_SAMPLE_RATE = 16000;
static const size_t   RECORD_SECONDS  = 3;

// -------------------- Peripherals --------------------
Adafruit_SSD1306 display(SCREEN_W, SCREEN_H, &Wire, -1, 100000UL, 100000UL);
I2SClass i2sSpeaker(I2S_NUM_0);
I2SClass i2sMic(I2S_NUM_1);

bool wireBegun      = false;
bool oledReady      = false;
uint8_t oledAddr    = 0x3C;
uint8_t oledI2cErr  = 0;
bool speakerReady   = false;
bool micReady       = false;

// -------------------- State --------------------
enum DisplayMode {
  MODE_BOOT = 0,
  MODE_WEATHER,
  MODE_NAV
};

DisplayMode currentMode = MODE_BOOT;

struct WeatherData {
  String city      = "Kathmandu";
  float  temp      = 0.0f;
  int    aqi       = 0;
  String condition = "Waiting...";
  int    humidity  = 0;
  float  wind      = 0.0f;
  float  high      = 0.0f;
  float  low       = 0.0f;
  String icon      = "sun";
} lastWeather;

struct NavData {
  String dest        = "Pokhara";
  float  distKm      = 0.0f;
  int    etaMin      = 0;
  float  progress    = 0.0f;
  bool   alt         = false;
  String maneuver    = "straight";
  String instruction = "Ready for route";
  String hazard      = "";
  String cornerCity  = "KTM";
  float  cornerTemp  = 0.0f;
  int    cornerAqi   = 0;
  String cornerIcon  = "sun";
} lastNav;

unsigned long hazardOverlayUntil = 0;
bool hazardOverlayActive = false;
unsigned long lastHazardFlashMs = 0;
bool hazardFlashToggle = false;

bool lastBtnState = HIGH;
unsigned long lastBtnDebounceMs = 0;
bool btnTriggered = false;

// Line buffer for text commands
String serialLineBuf;
static const size_t MAX_LINE_LEN = 2048;

// -------------------- 16x16 & 8x8 Bitmaps --------------------
static const uint8_t PROGMEM ICON16_SUN[] = {
  0x01,0x80, 0x21,0x84, 0x10,0x08, 0x03,0xC0,
  0x07,0xE0, 0x4F,0xF2, 0x8F,0xF1, 0x1F,0xF8,
  0x1F,0xF8, 0x8F,0xF1, 0x4F,0xF2, 0x07,0xE0,
  0x03,0xC0, 0x10,0x08, 0x21,0x84, 0x01,0x80
};

static const uint8_t PROGMEM ICON16_CLOUD[] = {
  0x00,0x00, 0x00,0x00, 0x03,0xC0, 0x0F,0xF0,
  0x1F,0xF8, 0x3F,0xFC, 0x7F,0xFE, 0xFF,0xFF,
  0xFF,0xFF, 0xFF,0xFF, 0x7F,0xFE, 0x3F,0xFC,
  0x00,0x00, 0x00,0x00, 0x00,0x00, 0x00,0x00
};

static const uint8_t PROGMEM ICON16_PARTLY[] = {
  0x0C,0x00, 0x4C,0x80, 0x20,0x00, 0x1E,0x00,
  0x3F,0x00, 0x7F,0x80, 0x3F,0xE0, 0x1F,0xF8,
  0x3F,0xFC, 0x7F,0xFE, 0x7F,0xFE, 0x3F,0xFC,
  0x00,0x00, 0x00,0x00, 0x00,0x00, 0x00,0x00
};

static const uint8_t PROGMEM ICON16_RAIN[] = {
  0x03,0xC0, 0x0F,0xF0, 0x1F,0xF8, 0x3F,0xFC,
  0x7F,0xFE, 0x7F,0xFE, 0x3F,0xFC, 0x00,0x00,
  0x24,0x92, 0x49,0x24, 0x00,0x00, 0x24,0x92,
  0x49,0x24, 0x00,0x00, 0x00,0x00, 0x00,0x00
};

static const uint8_t PROGMEM ICON16_STORM[] = {
  0x03,0xC0, 0x0F,0xF0, 0x1F,0xF8, 0x3F,0xFC,
  0x7F,0xFE, 0x3F,0xFC, 0x01,0x80, 0x03,0x00,
  0x07,0xE0, 0x00,0xC0, 0x01,0x80, 0x03,0x00,
  0x20,0x04, 0x40,0x08, 0x00,0x00, 0x00,0x00
};

static const uint8_t PROGMEM ICON16_SNOW[] = {
  0x03,0xC0, 0x0F,0xF0, 0x1F,0xF8, 0x3F,0xFC,
  0x7F,0xFE, 0x3F,0xFC, 0x00,0x00, 0x21,0x08,
  0x52,0x94, 0x21,0x08, 0x00,0x00, 0x08,0x42,
  0x14,0xA5, 0x08,0x42, 0x00,0x00, 0x00,0x00
};

static const uint8_t PROGMEM ICON16_FOG[] = {
  0x00,0x00, 0x07,0xE0, 0x1F,0xF8, 0x3F,0xFC,
  0x3F,0xFC, 0x00,0x00, 0x7F,0xFE, 0x00,0x00,
  0x3F,0xFC, 0x00,0x00, 0x7F,0xFE, 0x00,0x00,
  0x1F,0xF8, 0x00,0x00, 0x00,0x00, 0x00,0x00
};

// Mini 8x8 icons for Rider corner weather box
static const uint8_t PROGMEM ICON8_SUN[]    = {0x18,0x5A,0x3C,0xFF,0xFF,0x3C,0x5A,0x18};
static const uint8_t PROGMEM ICON8_CLOUD[]  = {0x00,0x1C,0x3E,0x7F,0xFF,0xFF,0x7E,0x00};
static const uint8_t PROGMEM ICON8_RAIN[]   = {0x1C,0x3E,0x7F,0x7F,0x00,0x49,0x92,0x00};
static const uint8_t PROGMEM ICON8_STORM[]  = {0x1C,0x3E,0x7F,0x08,0x1C,0x08,0x10,0x00};
static const uint8_t PROGMEM ICON8_SNOW[]   = {0x1C,0x3E,0x7F,0x00,0x55,0x22,0x55,0x00};
static const uint8_t PROGMEM ICON8_FOG[]    = {0x00,0x7E,0x00,0xFF,0x00,0x7E,0x00,0x3C};

// -------------------- NeoPixel Helpers --------------------
void setLed(uint8_t r, uint8_t g, uint8_t b) {
  rgbLedWrite(RGB_LED_PIN, r, g, b);
}

void setLedIdle() {
  setLed(0, 8, 18); // soft dim blue
}

// -------------------- I2C Bus Recovery & OLED Init --------------------
void recoverI2CBus() {
  if (wireBegun) {
    Wire.end();
  }
  pinMode(OLED_SDA, INPUT_PULLUP);
  pinMode(OLED_SCL, INPUT_PULLUP);
  delayMicroseconds(20);

  if (digitalRead(OLED_SDA) == LOW) {
    pinMode(OLED_SCL, OUTPUT);
    for (int i = 0; i < 9; i++) {
      digitalWrite(OLED_SCL, LOW);
      delayMicroseconds(15);
      digitalWrite(OLED_SCL, HIGH);
      delayMicroseconds(15);
      if (digitalRead(OLED_SDA) == HIGH) {
        break;
      }
    }
    // STOP condition: SDA LOW -> SCL HIGH -> SDA HIGH
    pinMode(OLED_SDA, OUTPUT);
    digitalWrite(OLED_SDA, LOW);
    delayMicroseconds(15);
    pinMode(OLED_SCL, INPUT_PULLUP);
    delayMicroseconds(15);
    pinMode(OLED_SDA, INPUT_PULLUP);
    delayMicroseconds(15);
  }

  Wire.begin(OLED_SDA, OLED_SCL);
  wireBegun = true;
  Wire.setClock(100000); // 100 kHz reliable clock
}

bool probeI2CAddress(uint8_t addr) {
  Wire.beginTransmission(addr);
  return (Wire.endTransmission() == 0);
}

bool oledWriteCmd(uint8_t cmd) {
  Wire.beginTransmission(oledAddr);
  Wire.write((uint8_t)0x00);
  Wire.write(cmd);
  uint8_t err = Wire.endTransmission();
  if (err != 0) oledI2cErr = err;
  return (err == 0);
}

bool flushOLED() {
  uint8_t *buf = display.getBuffer();
  if (!buf) return false;

  oledI2cErr = 0;
  Wire.setClock(100000);

  // Page Addressing Mode (0x20, 0x02) works cleanly on SSD1306 and is safe on SH1106
  oledWriteCmd(0x20);
  oledWriteCmd(0x02);
  oledWriteCmd(SSD1306_CHARGEPUMP);
  oledWriteCmd(0x14);
  oledWriteCmd(SSD1306_SETCONTRAST);
  oledWriteCmd(0xCF);
  oledWriteCmd(SSD1306_DISPLAYALLON_RESUME);
  oledWriteCmd(SSD1306_NORMALDISPLAY);
  oledWriteCmd(SSD1306_DISPLAYON);

  for (uint8_t page = 0; page < 8; page++) {
    oledWriteCmd((uint8_t)(0xB0 | page));
    oledWriteCmd(0x00);
    oledWriteCmd(0x10);

    const uint8_t *pagePtr = buf + ((size_t)page * SCREEN_W);
    for (uint8_t col = 0; col < SCREEN_W; col += 16) {
      Wire.beginTransmission(oledAddr);
      Wire.write((uint8_t)0x40);
      Wire.write(pagePtr + col, 16);
      uint8_t err = Wire.endTransmission();
      if (err != 0) {
        oledI2cErr = err;
      }
    }
  }
  return (oledI2cErr == 0);
}

bool initOLED() {
  recoverI2CBus();
  oledI2cErr = 0;
  uint8_t candidates[2] = {0x3C, 0x3D};
  for (int i = 0; i < 2; i++) {
    uint8_t addr = candidates[i];
    if (probeI2CAddress(addr)) {
      if (display.begin(SSD1306_SWITCHCAPVCC, addr, true, false)) { // periphBegin = false
        oledAddr = addr;
        Wire.setClock(100000);
        oledWriteCmd(SSD1306_DISPLAYOFF);
        oledWriteCmd(SSD1306_SETDISPLAYCLOCKDIV);
        oledWriteCmd(0x80);
        oledWriteCmd(SSD1306_SETMULTIPLEX);
        oledWriteCmd(0x3F);
        oledWriteCmd(SSD1306_SETDISPLAYOFFSET);
        oledWriteCmd(0x00);
        oledWriteCmd(SSD1306_SETSTARTLINE | 0x00);
        oledWriteCmd(SSD1306_CHARGEPUMP);
        oledWriteCmd(0x14);
        oledWriteCmd(SSD1306_MEMORYMODE);
        oledWriteCmd(0x02);
        oledWriteCmd(SSD1306_SEGREMAP | 0x01);
        oledWriteCmd(SSD1306_COMSCANDEC);
        oledWriteCmd(SSD1306_SETCOMPINS);
        oledWriteCmd(0x12);
        oledWriteCmd(SSD1306_SETCONTRAST);
        oledWriteCmd(0xCF);
        oledWriteCmd(SSD1306_SETPRECHARGE);
        oledWriteCmd(0xF1);
        oledWriteCmd(SSD1306_SETVCOMDETECT);
        oledWriteCmd(0x40);
        oledWriteCmd(SSD1306_DISPLAYALLON_RESUME);
        oledWriteCmd(SSD1306_NORMALDISPLAY);
        oledWriteCmd(SSD1306_DEACTIVATE_SCROLL);
        oledWriteCmd(SSD1306_DISPLAYON);

        display.setTextWrap(false);
        display.setTextColor(SSD1306_WHITE);
        display.clearDisplay();
        flushOLED();
        oledReady = (oledI2cErr == 0);
        return oledReady;
      }
    }
  }
  // Fallback direct try at 0x3C even if probe missed
  if (display.begin(SSD1306_SWITCHCAPVCC, 0x3C, true, false)) {
    oledAddr = 0x3C;
    Wire.setClock(100000);
    oledWriteCmd(SSD1306_CHARGEPUMP);
    oledWriteCmd(0x14);
    oledWriteCmd(SSD1306_SETCONTRAST);
    oledWriteCmd(0xCF);
    oledWriteCmd(SSD1306_DISPLAYALLON_RESUME);
    oledWriteCmd(SSD1306_NORMALDISPLAY);
    oledWriteCmd(SSD1306_DISPLAYON);
    display.setTextWrap(false);
    display.setTextColor(SSD1306_WHITE);
    display.clearDisplay();
    flushOLED();
    oledReady = (oledI2cErr == 0);
    return oledReady;
  }
  oledReady = false;
  return false;
}

bool ensureOLED() {
  if (oledReady && probeI2CAddress(oledAddr)) {
    Wire.setClock(100000);
    oledWriteCmd(SSD1306_DISPLAYON);
    return true;
  }
  oledReady = false;
  return initOLED();
}

// -------------------- Drawing Helpers --------------------
void drawDegree(int x, int y) {
  display.drawCircle(x, y, 1, SSD1306_WHITE);
}

void drawWeatherIcon16(int x, int y, const String &icon) {
  const uint8_t *bmp = ICON16_SUN;
  if (icon == "partly_cloudy" || icon == "partly") bmp = ICON16_PARTLY;
  else if (icon == "cloud" || icon == "cloudy") bmp = ICON16_CLOUD;
  else if (icon == "rain" || icon == "drizzle") bmp = ICON16_RAIN;
  else if (icon == "storm" || icon == "thunder") bmp = ICON16_STORM;
  else if (icon == "snow") bmp = ICON16_SNOW;
  else if (icon == "fog" || icon == "mist") bmp = ICON16_FOG;
  display.drawBitmap(x, y, bmp, 16, 16, SSD1306_WHITE);
}

void drawWeatherIcon8(int x, int y, const String &icon) {
  const uint8_t *bmp = ICON8_SUN;
  if (icon == "partly_cloudy" || icon == "partly" || icon == "cloud" || icon == "cloudy") bmp = ICON8_CLOUD;
  else if (icon == "rain" || icon == "drizzle") bmp = ICON8_RAIN;
  else if (icon == "storm" || icon == "thunder") bmp = ICON8_STORM;
  else if (icon == "snow") bmp = ICON8_SNOW;
  else if (icon == "fog" || icon == "mist") bmp = ICON8_FOG;
  display.drawBitmap(x, y, bmp, 8, 8, SSD1306_WHITE);
}

void drawTurnArrow(int x, int y, const String &maneuver) {
  // 20x20 bounding box at (x, y)
  int cx = x + 10;
  int cy = y + 10;

  if (maneuver == "arrive") {
    display.drawCircle(cx, cy - 2, 6, SSD1306_WHITE);
    display.fillCircle(cx, cy - 2, 2, SSD1306_WHITE);
    display.drawTriangle(cx - 5, cy + 1, cx + 5, cy + 1, cx, cy + 9, SSD1306_WHITE);
    return;
  }
  if (maneuver == "reroute") {
    display.drawCircle(cx, cy, 8, SSD1306_WHITE);
    display.drawLine(cx - 4, cy + 3, cx + 4, cy - 3, SSD1306_WHITE);
    display.fillTriangle(cx + 5, cy - 4, cx + 1, cy - 5, cx + 5, cy, SSD1306_WHITE);
    return;
  }
  if (maneuver == "uturn") {
    // U-turn loop pointing down-left
    display.drawFastVLine(cx + 4, cy - 4, 12, SSD1306_WHITE);
    display.drawFastVLine(cx + 5, cy - 4, 12, SSD1306_WHITE);
    display.drawFastHLine(cx - 4, cy - 5, 9, SSD1306_WHITE);
    display.drawFastHLine(cx - 4, cy - 4, 9, SSD1306_WHITE);
    display.drawFastVLine(cx - 5, cy - 4, 8, SSD1306_WHITE);
    display.drawFastVLine(cx - 4, cy - 4, 8, SSD1306_WHITE);
    display.fillTriangle(cx - 8, cy + 4, cx - 1, cy + 4, cx - 4, cy + 9, SSD1306_WHITE);
    return;
  }
  if (maneuver == "left") {
    display.drawFastVLine(cx + 4, cy - 1, 9, SSD1306_WHITE);
    display.drawFastVLine(cx + 5, cy - 1, 9, SSD1306_WHITE);
    display.drawFastHLine(cx - 3, cy - 1, 8, SSD1306_WHITE);
    display.drawFastHLine(cx - 3, cy, 8, SSD1306_WHITE);
    display.fillTriangle(cx - 9, cy - 1, cx - 2, cy - 6, cx - 2, cy + 5, SSD1306_WHITE);
    return;
  }
  if (maneuver == "right") {
    display.drawFastVLine(cx - 5, cy - 1, 9, SSD1306_WHITE);
    display.drawFastVLine(cx - 4, cy - 1, 9, SSD1306_WHITE);
    display.drawFastHLine(cx - 4, cy - 1, 8, SSD1306_WHITE);
    display.drawFastHLine(cx - 4, cy, 8, SSD1306_WHITE);
    display.fillTriangle(cx + 9, cy - 1, cx + 2, cy - 6, cx + 2, cy + 5, SSD1306_WHITE);
    return;
  }
  if (maneuver == "slight_left") {
    display.drawFastVLine(cx + 3, cy + 1, 8, SSD1306_WHITE);
    display.drawFastVLine(cx + 4, cy + 1, 8, SSD1306_WHITE);
    display.drawLine(cx + 3, cy + 1, cx - 5, cy - 6, SSD1306_WHITE);
    display.drawLine(cx + 4, cy + 1, cx - 4, cy - 6, SSD1306_WHITE);
    display.fillTriangle(cx - 8, cy - 8, cx - 1, cy - 8, cx - 7, cy - 1, SSD1306_WHITE);
    return;
  }
  if (maneuver == "slight_right") {
    display.drawFastVLine(cx - 4, cy + 1, 8, SSD1306_WHITE);
    display.drawFastVLine(cx - 3, cy + 1, 8, SSD1306_WHITE);
    display.drawLine(cx - 4, cy + 1, cx + 4, cy - 6, SSD1306_WHITE);
    display.drawLine(cx - 3, cy + 1, cx + 5, cy - 6, SSD1306_WHITE);
    display.fillTriangle(cx + 8, cy - 8, cx + 1, cy - 8, cx + 7, cy - 1, SSD1306_WHITE);
    return;
  }
  // Default: straight
  display.drawFastVLine(cx - 1, cy - 3, 12, SSD1306_WHITE);
  display.drawFastVLine(cx,     cy - 3, 12, SSD1306_WHITE);
  display.fillTriangle(cx, cy - 9, cx - 6, cy - 2, cx + 5, cy - 2, SSD1306_WHITE);
}

void drawWrappedText(int x, int y, int maxCols, int maxLines, const String &text) {
  String s = text;
  s.trim();
  int line = 0;
  int idx = 0;
  while (idx < (int)s.length() && line < maxLines) {
    int remaining = s.length() - idx;
    if (remaining <= maxCols) {
      display.setCursor(x, y + line * 9);
      display.print(s.substring(idx));
      break;
    }
    int cut = idx + maxCols;
    int spacePos = s.lastIndexOf(' ', cut);
    if (spacePos > idx) {
      cut = spacePos;
    }
    String chunk = s.substring(idx, cut);
    chunk.trim();
    if (line == maxLines - 1 && cut < (int)s.length()) {
      if ((int)chunk.length() > maxCols - 2) {
        chunk = chunk.substring(0, maxCols - 2);
      }
      chunk += "..";
    }
    display.setCursor(x, y + line * 9);
    display.print(chunk);
    idx = cut;
    while (idx < (int)s.length() && s[idx] == ' ') idx++;
    line++;
  }
}

String truncateStr(const String &s, int maxLen) {
  if ((int)s.length() <= maxLen) return s;
  if (maxLen <= 2) return s.substring(0, maxLen);
  return s.substring(0, maxLen - 1) + ".";
}

// -------------------- Render Screens --------------------
void renderBootScreen() {
  if (!ensureOLED()) return;
  display.clearDisplay();
  display.drawRoundRect(0, 0, 128, 64, 4, SSD1306_WHITE);
  display.setTextSize(1);
  display.setTextColor(SSD1306_WHITE);
  display.setCursor(14, 10);
  display.print("NEPAL WEATHER +");
  display.setCursor(16, 21);
  display.print("RIDER NAV SYSTEM");
  display.drawFastHLine(10, 34, 108, SSD1306_WHITE);
  display.setCursor(12, 40);
  display.print("OLED: OK (0x");
  display.print(oledAddr, HEX);
  display.print(")");
  display.setCursor(12, 51);
  display.print("BOOT: 3s Voice");
  flushOLED();
}

void renderListeningScreen() {
  if (!ensureOLED()) return;
  display.clearDisplay();
  display.drawRoundRect(0, 0, 128, 64, 4, SSD1306_WHITE);
  display.setTextSize(1);
  display.setTextColor(SSD1306_WHITE);
  display.setCursor(22, 14);
  display.print("LISTENING (3s)");
  display.drawCircle(64, 36, 10, SSD1306_WHITE);
  display.fillCircle(64, 36, 4, SSD1306_WHITE);
  display.setCursor(20, 52);
  display.print("Speak Nepal City");
  flushOLED();
}

void renderWeatherScreen() {
  if (!ensureOLED()) return;
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);

  // Top bar: City + US AQI Pill Box
  display.setTextSize(1);
  display.setCursor(0, 2);
  display.print(truncateStr(lastWeather.city, 12));

  String aqiStr = "AQI " + String(lastWeather.aqi);
  int pillW = aqiStr.length() * 6 + 8;
  int pillX = 128 - pillW;
  display.fillRoundRect(pillX, 0, pillW, 12, 3, SSD1306_WHITE);
  display.setTextColor(SSD1306_BLACK);
  display.setCursor(pillX + 4, 2);
  display.print(aqiStr);
  display.setTextColor(SSD1306_WHITE);

  // Weather icon (left)
  drawWeatherIcon16(2, 17, lastWeather.icon);

  // Temperature (large)
  String tempStr = String(lastWeather.temp, 1);
  display.setTextSize(2);
  display.setCursor(24, 16);
  display.print(tempStr);
  int degX = 24 + tempStr.length() * 12 + 2;
  drawDegree(degX, 18);
  display.setCursor(degX + 4, 16);
  display.print("C");

  // Condition
  display.setTextSize(1);
  display.setCursor(24, 35);
  display.print(truncateStr(lastWeather.condition, 17));

  // Divider & Metrics
  display.drawFastHLine(0, 46, 128, SSD1306_WHITE);
  display.setCursor(0, 51);
  display.print("H:");
  display.print(lastWeather.humidity);
  display.print("%");

  display.setCursor(40, 51);
  display.print("W:");
  display.print((int)round(lastWeather.wind));
  display.print("k");

  display.setCursor(78, 51);
  display.print((int)round(lastWeather.high));
  display.print("/");
  display.print((int)round(lastWeather.low));
  display.print("C");

  flushOLED();
}

void renderHazardOverlay() {
  if (!ensureOLED()) return;
  display.clearDisplay();
  display.fillRect(0, 0, 128, 14, SSD1306_WHITE);
  display.setTextSize(1);
  display.setTextColor(SSD1306_BLACK);

  String h = lastNav.hazard;
  h.toUpperCase();

  String banner = "! HAZARD ALERT !";
  String sub = "Taking Alt Route!";
  String mid = h;
  if (h == "NO SAFE ROUTE") {
    banner = "! ROUTE BLOCKED !";
    mid = "NO SAFE ROUTE";
    sub = "Simulation Stopped";
  } else if (h == "ARRIVED") {
    banner = "! TRIP COMPLETE !";
    mid = lastNav.dest;
    sub = "Reached Safely!";
  }

  int bx = max(0, (128 - (int)banner.length() * 6) / 2);
  display.setCursor(bx, 3);
  display.print(banner);

  display.setTextColor(SSD1306_WHITE);
  int hx = max(0, (128 - (int)mid.length() * 6) / 2);
  display.setCursor(hx, 22);
  display.print(truncateStr(mid, 21));

  display.fillRoundRect(6, 38, 116, 20, 3, SSD1306_WHITE);
  display.setTextColor(SSD1306_BLACK);
  int sx = max(8, (128 - (int)sub.length() * 6) / 2);
  display.setCursor(sx, 44);
  display.print(sub);
  display.setTextColor(SSD1306_WHITE);
  flushOLED();
}

void renderNavScreen() {
  if (!ensureOLED()) return;
  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  display.setTextSize(1);

  // Top-left: >Destination + [ALT] + distance & ETA
  display.setCursor(0, 1);
  String destLine = ">" + truncateStr(lastNav.dest, 11);
  display.print(destLine);

  int infoX = 0;
  if (lastNav.alt) {
    display.fillRect(0, 11, 29, 9, SSD1306_WHITE);
    display.setTextColor(SSD1306_BLACK);
    display.setCursor(1, 12);
    display.print("[ALT]");
    display.setTextColor(SSD1306_WHITE);
    infoX = 31;
  }

  String distEta = String(lastNav.distKm, lastNav.distKm < 10 ? 1 : 0) + "k ";
  if (lastNav.etaMin >= 60) {
    distEta += String(lastNav.etaMin / 60) + "h" + String(lastNav.etaMin % 60) + "m";
  } else {
    distEta += String(lastNav.etaMin) + "m";
  }
  display.setCursor(infoX, 12);
  display.print(truncateStr(distEta, lastNav.alt ? 8 : 13));

  // Top-right corner weather box (x=78..127, y=0..26)
  display.drawRoundRect(78, 0, 50, 27, 2, SSD1306_WHITE);
  String cCity = lastNav.cornerCity;
  cCity.toUpperCase();
  display.setCursor(81, 2);
  display.print(truncateStr(cCity, 7));

  drawWeatherIcon8(81, 10, lastNav.cornerIcon);
  display.setCursor(91, 10);
  display.print((int)round(lastNav.cornerTemp));
  display.print("C");

  display.setCursor(81, 18);
  display.print("AQ:");
  display.print(lastNav.cornerAqi);

  // Horizontal divider under header
  display.drawFastHLine(0, 28, 128, SSD1306_WHITE);

  // Middle: Turn arrow (left) + turn-by-turn instruction (right)
  drawTurnArrow(0, 31, lastNav.maneuver);
  drawWrappedText(24, 31, 17, 3, lastNav.instruction);

  // Bottom: Route progress bar
  int pct = constrain((int)round(lastNav.progress), 0, 100);
  display.drawRect(0, 58, 102, 6, SSD1306_WHITE);
  int fillW = (pct * 98) / 100;
  if (fillW > 0) {
    display.fillRect(2, 60, fillW, 2, SSD1306_WHITE);
  }
  display.setCursor(105, 57);
  display.print(pct);
  display.print("%");

  flushOLED();
}

void refreshCurrentScreen() {
  if (currentMode == MODE_WEATHER) {
    renderWeatherScreen();
  } else if (currentMode == MODE_NAV) {
    if (hazardOverlayActive) renderHazardOverlay();
    else renderNavScreen();
  } else {
    renderBootScreen();
  }
}

// -------------------- Audio Init & Operations --------------------
bool initSpeaker() {
  i2sSpeaker.setPins(SPK_BCLK, SPK_LRC, SPK_DIN);
  if (!i2sSpeaker.begin(I2S_MODE_STD, I2S_SAMPLE_RATE, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO)) {
    speakerReady = false;
    return false;
  }
  speakerReady = true;
  return true;
}

bool initMic() {
  i2sMic.setPins(MIC_SCK, MIC_WS, -1, MIC_SD);
  if (!i2sMic.begin(I2S_MODE_STD, I2S_SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT)) {
    micReady = false;
    return false;
  }
  micReady = true;
  return true;
}

void writeWavHeader(uint8_t *hdr, uint32_t dataBytes, uint32_t sampleRate) {
  uint32_t fileSize = dataBytes + 36;
  uint32_t byteRate = sampleRate * 2; // 16-bit mono
  memcpy(hdr + 0,  "RIFF", 4);
  memcpy(hdr + 4,  &fileSize, 4);
  memcpy(hdr + 8,  "WAVE", 4);
  memcpy(hdr + 12, "fmt ", 4);
  uint32_t fmtSize = 16;
  uint16_t audioFmt = 1; // PCM
  uint16_t numCh = 1;
  uint16_t blockAlign = 2;
  uint16_t bitsPerSample = 16;
  memcpy(hdr + 16, &fmtSize, 4);
  memcpy(hdr + 20, &audioFmt, 2);
  memcpy(hdr + 22, &numCh, 2);
  memcpy(hdr + 24, &sampleRate, 4);
  memcpy(hdr + 28, &byteRate, 4);
  memcpy(hdr + 32, &blockAlign, 2);
  memcpy(hdr + 34, &bitsPerSample, 2);
  memcpy(hdr + 36, "data", 4);
  memcpy(hdr + 40, &dataBytes, 4);
}

void recordAndSendVoice() {
  if (!micReady) {
    if (!initMic()) {
      Serial.println("ERR:MIC_INIT_FAILED");
      return;
    }
  }

  const size_t totalSamples = I2S_SAMPLE_RATE * RECORD_SECONDS;
  const size_t pcmBytes     = totalSamples * sizeof(int16_t);
  const size_t wavBytes     = 44 + pcmBytes;

  uint8_t *wavBuf = (uint8_t *)ps_malloc(wavBytes);
  if (!wavBuf) {
    wavBuf = (uint8_t *)malloc(wavBytes);
  }
  if (!wavBuf) {
    Serial.println("ERR:OOM_MIC");
    return;
  }

  setLed(48, 0, 24); // magenta/red recording indicator
  renderListeningScreen();

  // Warm-up read (~120ms) to settle INMP441 DC bias
  int32_t rawChunk[256];
  float dcEstimate = 0.0f;
  const float dcAlpha = 0.995f;
  for (int w = 0; w < 8; w++) {
    size_t got = i2sMic.readBytes((char *)rawChunk, sizeof(rawChunk));
    size_t gotSamples = got / sizeof(int32_t);
    for (size_t i = 0; i < gotSamples; i++) {
      float s = (float)(rawChunk[i] >> 14);
      dcEstimate = (w == 0 && i == 0) ? s : (dcAlpha * dcEstimate + (1.0f - dcAlpha) * s);
    }
  }

  int16_t *pcmOut = (int16_t *)(wavBuf + 44);
  size_t captured = 0;

  while (captured < totalSamples) {
    size_t n = min((size_t)256, totalSamples - captured);
    size_t got = i2sMic.readBytes((char *)rawChunk, n * sizeof(int32_t));
    size_t gotSamples = got / sizeof(int32_t);
    if (gotSamples == 0) break;

    for (size_t i = 0; i < gotSamples; i++) {
      // INMP441 outputs 24-bit signed audio MSB-aligned in 32-bit word
      float s = (float)(rawChunk[i] >> 14);
      dcEstimate = dcAlpha * dcEstimate + (1.0f - dcAlpha) * s;
      float hp = s - dcEstimate;
      if (hp > 32767.0f) hp = 32767.0f;
      if (hp < -32768.0f) hp = -32768.0f;
      pcmOut[captured++] = (int16_t)hp;
    }
  }

  size_t actualPcmBytes = captured * sizeof(int16_t);
  size_t actualWavBytes = 44 + actualPcmBytes;
  writeWavHeader(wavBuf, (uint32_t)actualPcmBytes, I2S_SAMPLE_RATE);

  setLed(0, 16, 40); // blue sending indicator
  Serial.print("MIC_WAV:");
  Serial.println((unsigned long)actualWavBytes);

  // Stream out in 1024-byte chunks over USB CDC
  size_t sent = 0;
  while (sent < actualWavBytes) {
    size_t chunk = min((size_t)1024, actualWavBytes - sent);
    size_t w = Serial.write(wavBuf + sent, chunk);
    if (w == 0) {
      delay(2);
    } else {
      sent += w;
    }
  }
  Serial.flush();
  Serial.println();
  Serial.println("MIC_DONE");

  free(wavBuf);
  setLedIdle();
  refreshCurrentScreen();
}

void handleAudioStream(size_t totalBytes) {
  if (!speakerReady) {
    initSpeaker();
  }
  if (totalBytes == 0 || totalBytes > 1024 * 1024) {
    Serial.println("ERR:AUDIO_LEN");
    return;
  }

  setLed(0, 35, 25); // cyan/green speaking

  uint8_t buf[1024];
  size_t remaining = totalBytes;
  bool firstChunk = true;
  uint32_t activeRate = I2S_SAMPLE_RATE;

  while (remaining > 0) {
    size_t want = min(sizeof(buf), remaining);
    size_t got = 0;
    unsigned long deadline = millis() + 2500;
    while (got < want && millis() < deadline) {
      int avail = Serial.available();
      if (avail > 0) {
        size_t r = Serial.readBytes(buf + got, min((size_t)avail, want - got));
        got += r;
        deadline = millis() + 2500;
      } else {
        delay(1);
      }
    }
    if (got == 0) {
      Serial.println("ERR:AUDIO_TIMEOUT");
      break;
    }

    size_t playOffset = 0;
    if (firstChunk) {
      firstChunk = false;
      if (got >= 44 && memcmp(buf, "RIFF", 4) == 0 && memcmp(buf + 8, "WAVE", 4) == 0) {
        uint32_t wavRate = 0;
        memcpy(&wavRate, buf + 24, 4);
        if (wavRate >= 8000 && wavRate <= 48000 && wavRate != activeRate) {
          activeRate = wavRate;
          if (speakerReady) {
            i2sSpeaker.configureTX(activeRate, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
          }
        }
        // Locate "data" subchunk inside header
        size_t pos = 12;
        while (pos + 8 <= got) {
          uint32_t chunkLen = 0;
          memcpy(&chunkLen, buf + pos + 4, 4);
          if (memcmp(buf + pos, "data", 4) == 0) {
            playOffset = pos + 8;
            break;
          }
          pos += 8 + chunkLen;
        }
        if (playOffset == 0 || playOffset > got) playOffset = 44;
      }
    }

    if (speakerReady && got > playOffset) {
      i2sSpeaker.write(buf + playOffset, got - playOffset);
    }
    remaining -= got;
  }

  // Push brief silence to flush MAX98357A cleanly
  if (speakerReady) {
    uint8_t silence[256] = {0};
    i2sSpeaker.write(silence, sizeof(silence));
    if (activeRate != I2S_SAMPLE_RATE) {
      i2sSpeaker.configureTX(I2S_SAMPLE_RATE, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
    }
  }

  setLedIdle();
  Serial.println("ACK:AUDIO");
}

// -------------------- Command Handlers --------------------
void handleWeatherCmd(const String &jsonStr) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, jsonStr);
  if (err) {
    Serial.print("ERR:WEATHER_JSON:");
    Serial.println(err.c_str());
    return;
  }

  lastWeather.city      = doc["city"] | "Kathmandu";
  lastWeather.temp      = doc["temp"] | 0.0f;
  lastWeather.aqi       = doc["aqi"] | (doc["us_aqi"] | 0);
  lastWeather.condition = doc["condition"] | "Clear";
  lastWeather.humidity  = doc["humidity"] | 0;
  lastWeather.wind      = doc["wind"] | 0.0f;
  lastWeather.high      = doc["high"] | lastWeather.temp;
  lastWeather.low       = doc["low"] | lastWeather.temp;
  lastWeather.icon      = doc["icon"] | "sun";

  currentMode = MODE_WEATHER;
  hazardOverlayActive = false;

  // Brief NeoPixel AQI tint
  if (lastWeather.aqi <= 50) setLed(0, 20, 6);
  else if (lastWeather.aqi <= 100) setLed(20, 16, 0);
  else setLed(24, 4, 0);

  renderWeatherScreen();
  Serial.println("ACK:WEATHER");
}

void handleNavCmd(const String &jsonStr) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, jsonStr);
  if (err) {
    Serial.print("ERR:NAV_JSON:");
    Serial.println(err.c_str());
    return;
  }

  lastNav.dest        = doc["dest"] | (doc["destination"] | "Pokhara");
  lastNav.distKm      = doc["dist_km"] | (doc["remaining_km"] | 0.0f);
  lastNav.etaMin      = doc["eta_min"] | 0;
  lastNav.progress    = doc["progress"] | 0.0f;
  if (lastNav.progress > 0.0f && lastNav.progress <= 1.0f && !doc["progress_pct"].is<float>()) {
    // Support both 0..1 and 0..100
    lastNav.progress *= 100.0f;
  }
  lastNav.alt         = doc["alt"] | (doc["rerouted"] | false);
  lastNav.maneuver    = doc["maneuver"] | "straight";
  lastNav.instruction = doc["instruction"] | "Continue straight";
  lastNav.hazard      = doc["hazard"] | "";

  if (doc["corner"].is<JsonObject>()) {
    JsonObject c = doc["corner"];
    lastNav.cornerCity = c["city"] | lastNav.cornerCity;
    lastNav.cornerTemp = c["temp"] | 0.0f;
    lastNav.cornerAqi  = c["aqi"] | 0;
    lastNav.cornerIcon = c["icon"] | "sun";
  } else {
    lastNav.cornerCity = doc["corner_city"] | (doc["current_city"] | lastNav.cornerCity);
    lastNav.cornerTemp = doc["corner_temp"] | (doc["temp"] | 0.0f);
    lastNav.cornerAqi  = doc["corner_aqi"]  | (doc["aqi"] | 0);
    lastNav.cornerIcon = doc["corner_icon"] | (doc["icon"] | "sun");
  }

  currentMode = MODE_NAV;

  if (lastNav.hazard.length() > 0) {
    hazardOverlayActive = true;
    hazardOverlayUntil = millis() + 2000;
    renderHazardOverlay();
  } else if (hazardOverlayActive && millis() < hazardOverlayUntil) {
    // Keep active 2s hazard banner visible while updated nav state is cached
  } else {
    hazardOverlayActive = false;
    setLedIdle();
    renderNavScreen();
  }

  Serial.println("ACK:NAV");
}

void handleOledScan() {
  recoverI2CBus();
  JsonDocument doc;
  JsonArray found = doc["found"].to<JsonArray>();
  for (uint8_t addr = 1; addr < 127; addr++) {
    if (probeI2CAddress(addr)) {
      char buf[8];
      snprintf(buf, sizeof(buf), "0x%02X", addr);
      found.add(String(buf));
    }
  }
  bool ok = initOLED();
  doc["oledReady"] = ok;
  doc["i2cErr"] = oledI2cErr;
  char addrBuf[8];
  snprintf(addrBuf, sizeof(addrBuf), "0x%02X", oledAddr);
  doc["addr"] = String(addrBuf);
  Serial.print("OLED_SCAN:");
  serializeJson(doc, Serial);
  Serial.println();
  if (ok) refreshCurrentScreen();
}

void handlePing() {
  if (!oledReady) {
    initOLED();
  }
  Serial.println("PONG");
  JsonDocument doc;
  doc["oled"] = oledReady;
  doc["i2cErr"] = oledI2cErr;
  char addrBuf[8];
  snprintf(addrBuf, sizeof(addrBuf), "0x%02X", oledAddr);
  doc["addr"] = String(addrBuf);
  doc["speaker"] = speakerReady;
  doc["mic"] = micReady;
  doc["psram"] = ESP.getPsramSize();
  Serial.print("STATUS:");
  serializeJson(doc, Serial);
  Serial.println();
}

void processSerialLine(String line) {
  line.trim();
  if (line.length() == 0) return;

  if (line == "PING") {
    handlePing();
  } else if (line == "OLED_SCAN") {
    handleOledScan();
  } else if (line == "LISTEN") {
    recordAndSendVoice();
  } else if (line.startsWith("WEATHER:")) {
    handleWeatherCmd(line.substring(8));
  } else if (line.startsWith("NAV:")) {
    handleNavCmd(line.substring(4));
  } else if (line.startsWith("AUDIO:")) {
    size_t len = (size_t)line.substring(6).toInt();
    handleAudioStream(len);
  } else {
    Serial.print("ERR:UNKNOWN_CMD:");
    Serial.println(line);
  }
}

// -------------------- Setup & Loop --------------------
void setup() {
  Serial.begin(115200);
  Serial.setTimeout(250);
  pinMode(BOOT_BTN_PIN, INPUT_PULLUP);
  setLedIdle();

  delay(150); // Allow SSD1306 power rail & charge pump to settle
  initOLED();
  initSpeaker();
  initMic();

  renderBootScreen();
  delay(200);
  Serial.println("READY:NEPAL_WEATHER_S3");
}

void loop() {
  // 1. Read incoming serial commands line-by-line
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n') {
      String cmd = serialLineBuf;
      serialLineBuf = "";
      processSerialLine(cmd);
    } else if (c != '\r') {
      if (serialLineBuf.length() < MAX_LINE_LEN) {
        serialLineBuf += c;
      }
    }
  }

  // 2. Handle BOOT (GPIO 0) button press -> 3s voice recording
  bool btnNow = digitalRead(BOOT_BTN_PIN);
  if (btnNow != lastBtnState) {
    lastBtnDebounceMs = millis();
    lastBtnState = btnNow;
  }
  if (btnNow == LOW && !btnTriggered && (millis() - lastBtnDebounceMs > 40)) {
    btnTriggered = true;
    recordAndSendVoice();
  } else if (btnNow == HIGH) {
    btnTriggered = false;
  }

  // 3. Non-blocking Hazard Alert overlay & NeoPixel flash
  if (hazardOverlayActive) {
    unsigned long now = millis();
    if (now >= hazardOverlayUntil) {
      hazardOverlayActive = false;
      setLedIdle();
      renderNavScreen();
    } else if (now - lastHazardFlashMs >= 110) {
      lastHazardFlashMs = now;
      hazardFlashToggle = !hazardFlashToggle;
      if (hazardFlashToggle) {
        setLed(80, 0, 0);   // bright red
      } else {
        setLed(70, 35, 0);  // bright amber
      }
    }
  }

  delay(2);
}
