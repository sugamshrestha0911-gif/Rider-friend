"""
Standalone I2S Speaker (MAX98357A) & Microphone (INMP441) Hardware Test Script.

Uses the already-flashed ESP32-S3 SuperMini firmware (nepal_weather_s3.ino) over USB Serial:
  1. Verifies ESP32 connection + PING status (speaker_ready / mic_ready)
  2. Tests MAX98357A I2S0 speaker with a synthesized 3-tone chime + optional Windows TTS
  3. Tests INMP441 I2S1 microphone with a 3-second recording, PCM signal diagnostics,
     speech-to-text transcription, and speaker loopback playback.

Usage:
  .venv\\Scripts\\python.exe scripts\\test_audio_hardware.py
  .venv\\Scripts\\python.exe scripts\\test_audio_hardware.py --speaker-only
  .venv\\Scripts\\python.exe scripts\\test_audio_hardware.py --mic-only --save-wav mic.wav
"""
from __future__ import annotations

import argparse
import array
import io
import math
import struct
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "nepal_weather_app"))
from esp32_bridge import ESP32Bridge, transcribe_wav_bytes

SAMPLE_RATE = 16000


def build_chime_pcm(sample_rate: int = SAMPLE_RATE) -> bytes:
    """Generate a clean 3-note ascending chime (C5 -> E5 -> G5) as 16-bit mono PCM."""
    notes_hz = [523.25, 659.25, 783.99]
    note_dur_s = 0.22
    gap_dur_s = 0.05
    amplitude = 14000
    fade_samples = int(sample_rate * 0.015)

    samples = array.array("h")
    gap_zeros = [0] * int(sample_rate * gap_dur_s)

    for idx, freq in enumerate(notes_hz):
        total = int(sample_rate * note_dur_s)
        for i in range(total):
            env = 1.0
            if i < fade_samples:
                env = i / fade_samples
            elif i > total - fade_samples:
                env = (total - i) / fade_samples
            val = int(amplitude * env * math.sin(2.0 * math.pi * freq * (i / sample_rate)))
            samples.append(max(-32768, min(32767, val)))
        if idx < len(notes_hz) - 1:
            samples.extend(gap_zeros)

    return samples.tobytes()


def analyze_wav_pcm(wav_bytes: bytes) -> dict[str, Any]:
    """Parse WAV bytes and return PCM signal statistics (peak, RMS, dBFS, zero ratio)."""
    if not wav_bytes or len(wav_bytes) <= 44:
        return {"ok": False, "error": "WAV payload is empty or truncated"}

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            sample_rate = wf.getframerate()
            num_frames = wf.getnframes()
            pcm_bytes = wf.readframes(num_frames)
    except wave.Error as exc:
        return {"ok": False, "error": f"Invalid WAV header: {exc}"}

    if sample_width != 2 or not pcm_bytes:
        return {"ok": False, "error": f"Unsupported sample width ({sample_width} bytes) or empty frames"}

    count = len(pcm_bytes) // 2
    pcm = struct.unpack(f"<{count}h", pcm_bytes[: count * 2])
    peak = max(abs(s) for s in pcm)
    mean_sq = sum(s * s for s in pcm) / count
    rms = math.sqrt(mean_sq)
    dbfs = 20.0 * math.log10(rms / 32768.0) if rms > 0 else -120.0
    zero_ratio = sum(1 for s in pcm if s == 0) / count

    return {
        "ok": True,
        "channels": channels,
        "sample_rate": sample_rate,
        "num_samples": count,
        "duration_s": count / max(1, sample_rate * channels),
        "peak": peak,
        "rms": rms,
        "dbfs": dbfs,
        "zero_ratio": zero_ratio,
        "pcm_bytes": pcm_bytes,
    }


def boost_pcm_for_playback(pcm_bytes: bytes, target_peak: int = 16000, max_gain: float = 12.0) -> bytes:
    """Normalize quiet 16-bit mono PCM safely so mic loopback playback is clearly audible."""
    count = len(pcm_bytes) // 2
    if count == 0:
        return pcm_bytes

    samples = array.array("h")
    samples.frombytes(pcm_bytes[: count * 2])
    peak = max(abs(s) for s in samples)
    if peak <= 0 or peak >= target_peak:
        return pcm_bytes

    gain = min(max_gain, target_peak / peak)
    if gain <= 1.1:
        return pcm_bytes

    for i, s in enumerate(samples):
        scaled = int(s * gain)
        samples[i] = max(-32768, min(32767, scaled))
    return samples.tobytes()


def wait_for_rx_log(bridge: ESP32Bridge, start_idx: int, needle: str, timeout_s: float) -> str | None:
    """Poll bridge.logs from start_idx until an rx log containing needle arrives."""
    deadline = time.monotonic() + timeout_s
    seen = start_idx
    while time.monotonic() < deadline:
        logs = bridge.logs
        while seen < len(logs):
            entry = logs[seen]
            seen += 1
            if entry.get("dir") == "rx" and needle in entry.get("text", ""):
                return entry.get("text", "")
        time.sleep(0.05)
    return None


def run_speaker_test(bridge: ESP32Bridge, use_tts: bool) -> bool:
    """Test MAX98357A speaker with a synthesized chime and optional Windows TTS."""
    print("\n--- [1/2] Speaker Test (MAX98357A on I2S0: BCLK=4, LRC=5, DIN=6) ---", flush=True)

    chime_pcm = build_chime_pcm(SAMPLE_RATE)
    log_idx = len(bridge.logs)
    print(f"Streaming 3-note test chime ({len(chime_pcm)} bytes)...", flush=True)
    res = bridge.send_pcm(chime_pcm, label="3-note chime")
    if not res.get("ok"):
        print(f"FAIL: Could not stream chime: {res.get('error')}", flush=True)
        return False

    if wait_for_rx_log(bridge, log_idx, "ACK:AUDIO", timeout_s=6.0):
        print("OK: ESP32 acknowledged chime playback (ACK:AUDIO).", flush=True)
    else:
        print("WARN: Did not see ACK:AUDIO within timeout (audio may still have played).", flush=True)

    if use_tts:
        time.sleep(0.4)
        log_idx = len(bridge.logs)
        phrase = "Speaker test complete. Ready to test the microphone."
        print(f"Streaming Windows TTS phrase: \"{phrase}\"", flush=True)
        tts_res = bridge.speak_text(phrase)
        if not tts_res.get("ok"):
            print(f"WARN: Windows TTS failed: {tts_res.get('error')}", flush=True)
        else:
            tts_bytes = int(tts_res.get("bytes", 0))
            wait_s = max(6.0, tts_bytes / (SAMPLE_RATE * 2) + 4.0)
            if wait_for_rx_log(bridge, log_idx, "ACK:AUDIO", timeout_s=wait_s):
                print("OK: ESP32 acknowledged TTS playback (ACK:AUDIO).", flush=True)

    return True


def run_mic_test(bridge: ESP32Bridge, loopback: bool, save_wav: str | None) -> bool:
    """Test INMP441 microphone (3s capture), check PCM levels, transcribe, and loop back to speaker."""
    print("\n--- [2/2] Microphone Test (INMP441 on I2S1: SCK=7, WS=8, SD=1, L/R=GND) ---", flush=True)

    bridge.last_wav_bytes = b""
    log_idx = len(bridge.logs)
    print(">>> Speak clearly near the INMP441 mic for 3 seconds starting NOW...", flush=True)
    if not bridge.trigger_listen():
        print("FAIL: Could not send LISTEN command to ESP32.", flush=True)
        return False

    deadline = time.monotonic() + 14.0
    mic_err: str | None = None
    seen = log_idx
    while time.monotonic() < deadline:
        logs = bridge.logs
        while seen < len(logs):
            entry = logs[seen]
            seen += 1
            txt = entry.get("text", "")
            if entry.get("dir") == "rx" and txt.startswith("ERR:"):
                mic_err = txt
                break
        if mic_err or len(bridge.last_wav_bytes) > 44:
            break
        time.sleep(0.05)

    if mic_err:
        print(f"FAIL: ESP32 reported {mic_err}", flush=True)
        return False

    wav_bytes = bridge.last_wav_bytes
    if len(wav_bytes) <= 44:
        print("FAIL: Timed out waiting for MIC_WAV recording from ESP32.", flush=True)
        return False

    stats = analyze_wav_pcm(wav_bytes)
    if not stats.get("ok"):
        print(f"FAIL: {stats.get('error')}", flush=True)
        return False

    out_path = Path(save_wav) if save_wav else Path(tempfile.gettempdir()) / "esp32_mic_test.wav"
    out_path.write_bytes(wav_bytes)

    print(
        f"Captured {stats['duration_s']:.2f}s @ {stats['sample_rate']} Hz "
        f"({len(wav_bytes)} bytes) -> saved to {out_path}",
        flush=True,
    )
    print(
        f"Signal levels: Peak={stats['peak']}/32767 | RMS={stats['rms']:.1f} "
        f"({stats['dbfs']:.1f} dBFS) | Zero-samples={stats['zero_ratio'] * 100:.1f}%",
        flush=True,
    )

    mic_ok = True
    if stats["peak"] == 0 or stats["zero_ratio"] > 0.99:
        mic_ok = False
        print(
            "FAIL: Microphone recorded silence (all zeros). Check:\n"
            "  - INMP441 L/R pin is tied to GND (Left channel)\n"
            "  - INMP441 VDD is on 3.3V and GND is common\n"
            "  - SCK=GPIO7, WS=GPIO8, SD=GPIO1 are firmly connected",
            flush=True,
        )
    elif stats["peak"] < 150:
        print("WARN: Signal is very quiet (Peak < 150). Try speaking closer or check SD/GND solder joints.", flush=True)
    else:
        print("OK: Microphone captured active audio signal.", flush=True)

    stt = transcribe_wav_bytes(wav_bytes)
    if stt.get("ok"):
        print(f"STT Transcript: \"{stt.get('text')}\"", flush=True)
    else:
        print(f"STT Note: {stt.get('error')}", flush=True)

    if loopback and mic_ok:
        time.sleep(0.3)
        pb_log_idx = len(bridge.logs)
        playback_pcm = boost_pcm_for_playback(stats["pcm_bytes"])
        print("Playing recorded mic audio back through MAX98357A speaker...", flush=True)
        pb_res = bridge.send_pcm(playback_pcm, label="mic loopback")
        if pb_res.get("ok"):
            wait_s = max(6.0, len(playback_pcm) / (SAMPLE_RATE * 2) + 4.0)
            if wait_for_rx_log(bridge, pb_log_idx, "ACK:AUDIO", timeout_s=wait_s):
                print("OK: Loopback playback finished.", flush=True)

    return mic_ok


def main(args: argparse.Namespace) -> int:
    bridge = ESP32Bridge()
    ports = bridge.list_ports()
    print("Detected serial ports:", [f"{p['device']} ({p['description']})" for p in ports], flush=True)

    target_port = args.port or bridge.find_esp32_port()
    if not target_port:
        print("ERROR: No ESP32-S3 COM port detected (VID 0x303A / COM3). Plug in USB-C and retry.", flush=True)
        return 1

    res = bridge.connect(target_port)
    if not res.get("ok"):
        print(f"ERROR: Could not open {target_port}: {res.get('error')}", flush=True)
        print("Tip: Stop the FastAPI server (uvicorn) and close Arduino Serial Monitor if open.", flush=True)
        return 1

    bridge.start()
    try:
        log_idx = len(bridge.logs)
        time.sleep(0.6)
        bridge.ping()
        wait_for_rx_log(bridge, log_idx, "STATUS:", timeout_s=3.0)
        st = bridge.get_status()
        print(
            f"ESP32 Status on {target_port}: "
            f"OLED={st.get('oled_ready')} ({st.get('oled_addr')}) | "
            f"Speaker={st.get('speaker_ready')} | Mic={st.get('mic_ready')}",
            flush=True,
        )

        speaker_ok = True
        mic_ok = True

        if not args.mic_only:
            speaker_ok = run_speaker_test(bridge, use_tts=not args.no_tts)
        if not args.speaker_only:
            mic_ok = run_mic_test(
                bridge,
                loopback=not args.no_loopback,
                save_wav=args.save_wav,
            )

        print("\n=== Summary ===", flush=True)
        if not args.mic_only:
            print(f"Speaker test: {'PASS' if speaker_ok else 'FAIL'}", flush=True)
        if not args.speaker_only:
            print(f"Mic test    : {'PASS' if mic_ok else 'FAIL'}", flush=True)

        return 0 if (speaker_ok and mic_ok) else 1
    finally:
        bridge.stop()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Test ESP32-S3 I2S Speaker (MAX98357A) & Mic (INMP441)")
    parser.add_argument("--port", default=None, help="Explicit COM port (e.g. COM3)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--speaker-only", action="store_true", help="Only test the MAX98357A speaker")
    mode.add_argument("--mic-only", action="store_true", help="Only test the INMP441 microphone")
    parser.add_argument("--no-tts", action="store_true", help="Skip Windows TTS and only play chime tone")
    parser.add_argument("--no-loopback", action="store_true", help="Do not play recorded mic audio back on speaker")
    parser.add_argument("--save-wav", default=None, help="Save recorded mic WAV to this file path")
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(main(parse_args()))
