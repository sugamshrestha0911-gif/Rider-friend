/*
 * Simple INMP441 I2S Microphone Input Calculator (ESP32-S3 SuperMini)
 *
 * Wiring (same as nepal_weather_s3.ino):
 *   INMP441 SCK -> GPIO 7
 *   INMP441 WS  -> GPIO 8
 *   INMP441 SD  -> GPIO 1
 *   INMP441 VDD -> 3.3V
 *   INMP441 GND -> GND
 *   INMP441 L/R -> GND (selects Left channel)
 *
 * Open Serial Monitor at 115200 baud to see live Peak, RMS, and dBFS values.
 */

#include <Arduino.h>
#include <ESP_I2S.h>
#include <math.h>

static const int MIC_SCK = 7;
static const int MIC_WS  = 8;
static const int MIC_SD  = 1;

static const uint32_t SAMPLE_RATE = 16000;
static const size_t   BLOCK_SAMPLES = 512; // ~32 ms per read

I2SClass i2sMic(I2S_NUM_1);

float dcOffset = 0.0f;
bool  dcInitialized = false;

void setup() {
  Serial.begin(115200);
  delay(1000);

  i2sMic.setPins(MIC_SCK, MIC_WS, -1, MIC_SD);
  if (!i2sMic.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT)) {
    Serial.println("ERROR: INMP441 I2S init failed!");
    while (true) {
      delay(1000);
    }
  }

  Serial.println("INMP441 Microphone Input Calculator Ready (16kHz, 16-bit scaled)");
}

void loop() {
  static int32_t rawBuf[BLOCK_SAMPLES];
  size_t bytesRead = i2sMic.readBytes((char *)rawBuf, sizeof(rawBuf));
  size_t count = bytesRead / sizeof(int32_t);
  if (count == 0) {
    delay(5);
    return;
  }

  double sumSq = 0.0;
  float peak = 0.0f;
  bool allZero = true;

  for (size_t i = 0; i < count; i++) {
    if (rawBuf[i] != 0) allZero = false;

    // INMP441 sends 24-bit signed audio MSB-aligned in a 32-bit frame
    float sample = (float)(rawBuf[i] >> 14);
    if (!dcInitialized) {
      dcOffset = sample;
      dcInitialized = true;
    } else {
      dcOffset = 0.995f * dcOffset + 0.005f * sample;
    }

    float ac = sample - dcOffset; // Remove DC bias before level math
    float absAc = fabsf(ac);
    if (absAc > peak) peak = absAc;
    sumSq += (double)ac * (double)ac;
  }

  float rms = sqrtf((float)(sumSq / count));
  float dbfs = (rms > 1.0f) ? (20.0f * log10f(rms / 32768.0f)) : -96.0f;

  // Build simple 20-char volume bar from dBFS (-70 dBFS = empty, -10 dBFS = full)
  int bars = constrain((int)roundf((dbfs + 70.0f) * 20.0f / 60.0f), 0, 20);

  Serial.print("Peak: ");
  Serial.print((int)peak);
  Serial.print(" | RMS: ");
  Serial.print(rms, 1);
  Serial.print(" | dBFS: ");
  Serial.print(dbfs, 1);
  Serial.print(" | [");
  for (int b = 0; b < 20; b++) {
    Serial.print(b < bars ? '#' : ' ');
  }
  Serial.print("]");
  if (allZero) {
    Serial.print("  <-- ALL ZEROS (check L/R->GND & wiring)");
  }
  Serial.println();

  delay(80);
}
