"""
ESP32-S3 USB Serial Bridge
- Auto-connects to ESP32-S3 COM port (VID 0x303A / COM3)
- Sends WEATHER: and NAV: JSON updates + PING / OLED_SCAN / LISTEN
- Synthesizes offline Windows TTS 16kHz 16-bit mono PCM audio and streams AUDIO:<len>
- Receives MIC_WAV:<len> from ESP32 INMP441 mic and transcribes via SpeechRecognition
- Publishes live status & voice events to SSE subscribers
"""
from __future__ import annotations

import asyncio
import io
import json
import math
import os
import struct
import subprocess
import tempfile
import threading
import time
from typing import Any

import serial
import serial.tools.list_ports
import speech_recognition as sr

TARGET_VID = 0x303A
DEFAULT_PORT = "COM3"
BAUD_RATE = 115200


def synthesize_alert_beep_pcm(pattern: str = "hazard", sample_rate: int = 16000) -> bytes:
    """
    Generate crisp 16kHz 16-bit mono PCM alert beeps for the ESP32 MAX98357A speaker.
    """
    if pattern == "blocked":
        notes = [(880.0, 0.14), (0.0, 0.06), (520.0, 0.22), (0.0, 0.06), (520.0, 0.22)]
    elif pattern == "chime":
        notes = [(660.0, 0.10), (0.0, 0.03), (880.0, 0.14)]
    else:
        # Urgent triple hazard alert beep
        notes = [
            (988.0, 0.11),
            (0.0, 0.05),
            (1318.0, 0.11),
            (0.0, 0.05),
            (988.0, 0.13),
            (0.0, 0.08),
        ]

    amp = 15000
    fade_samples = max(1, int(sample_rate * 0.006))
    chunks: list[bytes] = []
    for freq, dur in notes:
        total = max(1, int(sample_rate * dur))
        if freq <= 0.0:
            chunks.append(b"\x00\x00" * total)
            continue
        buf = bytearray(total * 2)
        for i in range(total):
            env = 1.0
            if i < fade_samples:
                env = i / fade_samples
            elif i > total - fade_samples:
                env = max(0.0, (total - i) / fade_samples)
            val = int(amp * env * math.sin(2.0 * math.pi * freq * (i / sample_rate)))
            struct.pack_into("<h", buf, i * 2, max(-32768, min(32767, val)))
        chunks.append(bytes(buf))
    return b"".join(chunks)


def synthesize_windows_tts_pcm(text: str, sample_rate: int = 16000) -> bytes:
    """
    Use Windows built-in System.Speech offline TTS to render 16kHz 16-bit mono PCM bytes.
    """
    clean_text = (text or "").strip()
    if not clean_text:
        return b""

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        wav_path = tf.name

    try:
        # Pass text safely via environment variable to avoid PowerShell quoting issues
        ps_script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$s.Rate = 0; "
            f"$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo({sample_rate}, "
            "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
            "[System.Speech.AudioFormat.AudioChannel]::Mono); "
            "$s.SetOutputToWaveFile($env:TTS_OUT_WAV, $fmt); "
            "$s.Speak($env:TTS_INPUT_TEXT); "
            "$s.Dispose()"
        )
        env = os.environ.copy()
        env["TTS_INPUT_TEXT"] = clean_text
        env["TTS_OUT_WAV"] = wav_path

        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            env=env,
            capture_output=True,
            timeout=20,
        )
        if proc.returncode != 0 or not os.path.exists(wav_path):
            return b""

        raw_wav = open(wav_path, "rb").read()
        # Strip standard 44-byte RIFF/WAVE header if present to send clean raw PCM
        if len(raw_wav) > 44 and raw_wav[:4] == b"RIFF":
            idx = raw_wav.find(b"data")
            if idx != -1 and idx + 8 <= len(raw_wav):
                return raw_wav[idx + 8 :]
            return raw_wav[44:]
        return raw_wav
    finally:
        try:
            if os.path.exists(wav_path):
                os.remove(wav_path)
        except OSError:
            pass


def transcribe_wav_bytes(wav_bytes: bytes) -> dict[str, Any]:
    """Transcribe WAV audio bytes recorded from ESP32 INMP441 mic using SpeechRecognition."""
    if not wav_bytes or len(wav_bytes) <= 44:
        return {"ok": False, "text": "", "error": "Empty audio recording"}

    recognizer = sr.Recognizer()
    try:
        with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
            audio_data = recognizer.record(source)
        text = recognizer.recognize_google(audio_data)
        return {"ok": True, "text": text, "error": ""}
    except sr.UnknownValueError:
        return {"ok": False, "text": "", "error": "Could not understand speech clearly"}
    except sr.RequestError as exc:
        return {"ok": False, "text": "", "error": f"Speech recognition service error: {exc}"}
    except Exception as exc:
        return {"ok": False, "text": "", "error": str(exc)}


class ESP32Bridge:
    def __init__(self) -> None:
        self._ser: serial.Serial | None = None
        self._write_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._auto_connect_enabled = True
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

        self.port_name: str | None = None
        self.connected: bool = False
        self.oled_ready: bool = False
        self.oled_addr: str = "0x3C"
        self.speaker_ready: bool = False
        self.mic_ready: bool = False
        self.last_error: str = ""
        self.last_transcript: str = ""
        self.last_wav_bytes: bytes = b""
        self.logs: list[dict[str, Any]] = []
        self._last_nav_sent_ts: float = 0.0
        self._last_weather_payload: dict[str, Any] | None = None
        self._last_nav_payload: dict[str, Any] | None = None
        self._last_display_mode: str = ""
        self._session_synced: bool = False
        self._status_received: bool = False
        self._audio_active = threading.Event()
        self._audio_ack = threading.Event()
        self._last_nav_alt: bool | None = None

        self._reader_thread: threading.Thread | None = None

    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def start(self) -> None:
        if self._reader_thread and self._reader_thread.is_alive():
            return
        self._stop_event.clear()
        self._reader_thread = threading.Thread(target=self._worker_loop, daemon=True, name="ESP32SerialWorker")
        self._reader_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self.disconnect(disable_auto=True)

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        msg = {"type": event_type, "ts": time.time(), **payload}
        if event_type == "log":
            self.logs.append(msg)
            if len(self.logs) > 80:
                self.logs = self.logs[-80:]

        if not self._loop or self._loop.is_closed():
            return
        for q in list(self._subscribers):
            def _put(queue=q, item=msg):
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    queue.put_nowait(item)
                except asyncio.QueueFull:
                    pass
            self._loop.call_soon_threadsafe(_put)

    def list_ports(self) -> list[dict[str, Any]]:
        ports = []
        for p in serial.tools.list_ports.comports():
            is_esp = (p.vid == TARGET_VID) or (p.device.upper() == DEFAULT_PORT)
            ports.append({
                "device": p.device,
                "description": p.description,
                "vid": f"0x{p.vid:04X}" if p.vid else None,
                "pid": f"0x{p.pid:04X}" if p.pid else None,
                "is_esp32": is_esp,
            })
        ports.sort(key=lambda x: (not x["is_esp32"], x["device"]))
        return ports

    def find_esp32_port(self) -> str | None:
        ports = list(serial.tools.list_ports.comports())
        for p in ports:
            if p.vid == TARGET_VID:
                return p.device
        for p in ports:
            if p.device.upper() == DEFAULT_PORT:
                return p.device
        return None

    def get_status(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "port": self.port_name,
            "auto_connect": self._auto_connect_enabled,
            "oled_ready": self.oled_ready,
            "oled_addr": self.oled_addr,
            "speaker_ready": self.speaker_ready,
            "mic_ready": self.mic_ready,
            "last_error": self.last_error,
            "last_transcript": self.last_transcript,
            "available_ports": self.list_ports(),
        }

    def connect(self, port: str | None = None) -> dict[str, Any]:
        self._auto_connect_enabled = True
        target = port or self.find_esp32_port()
        if not target:
            self.last_error = "No ESP32-S3 port found (waiting for VID 303A / COM3)"
            self._emit("status", self.get_status())
            return {"ok": False, "error": self.last_error}

        with self._write_lock:
            if self._ser and self._ser.is_open:
                if self.port_name == target:
                    return {"ok": True, "port": target}
                try:
                    self._ser.close()
                except Exception:
                    pass
                self._ser = None

            try:
                # Set DTR/RTS before opening to avoid an unintended RTS reset pulse on ESP32-S3 HWCDC
                ser = serial.Serial()
                ser.port = target
                ser.baudrate = BAUD_RATE
                ser.timeout = 0.15
                ser.write_timeout = 1.5
                ser.dsrdtr = False
                ser.rtscts = False
                ser.dtr = False
                ser.rts = False
                ser.open()
                ser.dtr = True
                ser.rts = False
                self._ser = ser
                self.port_name = target
                self.connected = True
                self._session_synced = False
                self._status_received = False
                self.last_error = ""
                self._emit("log", {"dir": "sys", "text": f"Connected to {target} @ {BAUD_RATE}"})
                self._emit("status", self.get_status())
            except Exception as exc:
                self.connected = False
                self.port_name = None
                self.last_error = str(exc)
                self._emit("log", {"dir": "sys", "text": f"Connect error ({target}): {exc}"})
                self._emit("status", self.get_status())
                return {"ok": False, "error": str(exc)}

        # Probe device shortly after opening (and retry once if board needed boot time)
        threading.Timer(0.5, self.ping).start()
        threading.Timer(1.8, self._retry_initial_ping).start()
        return {"ok": True, "port": target}

    def _retry_initial_ping(self) -> None:
        if self.connected and not self._status_received:
            self.ping()

    def disconnect(self, disable_auto: bool = False) -> None:
        if disable_auto:
            self._auto_connect_enabled = False
        with self._write_lock:
            if self._ser:
                try:
                    self._ser.close()
                except Exception:
                    pass
                self._ser = None
            was = self.connected
            self.connected = False
            self.oled_ready = False
            self.speaker_ready = False
            self.mic_ready = False
            self.port_name = None
        if was:
            self._emit("log", {"dir": "sys", "text": "ESP32 disconnected"})
            self._emit("status", self.get_status())

    def send_line(self, line: str) -> bool:
        with self._write_lock:
            if not self._ser or not self._ser.is_open:
                return False
            try:
                data = (line.rstrip("\r\n") + "\n").encode("utf-8")
                self._ser.write(data)
                self._ser.flush()
                short = line if len(line) <= 140 else line[:137] + "..."
                self._emit("log", {"dir": "tx", "text": short})
                return True
            except Exception as exc:
                err_msg = str(exc)
                if isinstance(exc, serial.SerialTimeoutException) or "timeout" in err_msg.lower():
                    err_msg = (
                        f"Serial write timeout on {self.port_name}: ESP32 did not read USB CDC data "
                        "(ensure nepal_weather_s3.ino is flashed with CDCOnBoot=cdc or press RST)."
                    )
                self.last_error = err_msg
                self._emit("log", {"dir": "sys", "text": err_msg})
                self._handle_serial_drop()
                return False

    def ping(self) -> bool:
        return self.send_line("PING")

    def oled_scan(self) -> bool:
        return self.send_line("OLED_SCAN")

    def trigger_listen(self) -> bool:
        self._emit("voice_state", {"state": "listening", "source": "esp32"})
        return self.send_line("LISTEN")

    @staticmethod
    def _clean_ascii(text: Any, max_len: int, fallback: str = "") -> str:
        raw = str(text or "")
        ascii_only = "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in raw)
        cleaned = " ".join(ascii_only.split()).strip()
        # Strip dangling prepositions left after removing non-ASCII street names
        for tail in (" onto", " toward", " towards", " on", " at"):
            if cleaned.lower().endswith(tail):
                cleaned = cleaned[: -len(tail)].strip()
        if not cleaned:
            cleaned = fallback
        if len(cleaned) > max_len:
            cleaned = cleaned[: max_len - 1].rstrip() + "."
        return cleaned

    def cache_weather(self, payload: dict[str, Any]) -> None:
        self._last_weather_payload = dict(payload)
        self._last_display_mode = "weather"

    def cache_nav(self, payload: dict[str, Any]) -> None:
        self._last_nav_payload = dict(payload)
        self._last_display_mode = "nav"

    def _sync_cached_screen(self) -> None:
        if not self.connected or self._session_synced:
            return
        self._session_synced = True
        if self._last_display_mode == "nav" and self._last_nav_payload:
            self.send_nav(self._last_nav_payload)
        elif self._last_weather_payload:
            self.send_weather(self._last_weather_payload)

    def send_weather(self, payload: dict[str, Any]) -> bool:
        self.cache_weather(payload)
        if not self.connected or self._audio_active.is_set():
            return False
        compact = {
            "city": self._clean_ascii(payload.get("city"), 18, "Nepal"),
            "temp": round(float(payload.get("temp", 0.0)), 1),
            "aqi": int(payload.get("aqi", payload.get("us_aqi", 0))),
            "condition": self._clean_ascii(payload.get("condition"), 18, "Clear"),
            "humidity": int(payload.get("humidity", 0)),
            "wind": round(float(payload.get("wind", 0.0)), 1),
            "high": round(float(payload.get("high", 0.0)), 1),
            "low": round(float(payload.get("low", 0.0)), 1),
            "icon": self._clean_ascii(payload.get("icon"), 14, "sun"),
        }
        return self.send_line("WEATHER:" + json.dumps(compact, separators=(",", ":"), ensure_ascii=True))

    def send_nav(self, payload: dict[str, Any]) -> bool:
        self.cache_nav(payload)
        if not self.connected or self._audio_active.is_set():
            return False
        hazard = self._clean_ascii(payload.get("hazard"), 20, "")
        dist_km = round(float(payload.get("dist_km", 0.0)), 1)
        progress = round(float(payload.get("progress", 0.0)), 1)
        alt = bool(payload.get("alt", False))
        urgent = bool(hazard) or progress >= 99.9 or dist_km <= 0.05 or (self._last_nav_alt is not None and alt != self._last_nav_alt)
        now = time.monotonic()
        # Prevent flooding ESP32-S3 256-byte USB CDC RX buffer while flushOLED() runs
        if not urgent and (now - self._last_nav_sent_ts) < 0.38:
            return False
        if urgent and (now - self._last_nav_sent_ts) < 0.16:
            time.sleep(0.16 - (now - self._last_nav_sent_ts))
        self._last_nav_sent_ts = time.monotonic()
        self._last_nav_alt = alt

        corner_in = payload.get("corner") or {}
        compact = {
            "dest": self._clean_ascii(payload.get("dest"), 14, "Dest"),
            "dist_km": dist_km,
            "eta_min": int(payload.get("eta_min", 0)),
            "progress": progress,
            "alt": alt,
            "maneuver": self._clean_ascii(payload.get("maneuver"), 14, "straight"),
            "instruction": self._clean_ascii(payload.get("instruction"), 38, "Continue on route"),
            "hazard": hazard,
            "corner": {
                "city": self._clean_ascii(corner_in.get("city"), 10, "NP"),
                "temp": round(float(corner_in.get("temp", 0.0)), 1),
                "aqi": int(corner_in.get("aqi", 0)),
                "icon": self._clean_ascii(corner_in.get("icon"), 14, "sun"),
            },
        }
        return self.send_line("NAV:" + json.dumps(compact, separators=(",", ":"), ensure_ascii=True))

    def _sync_latest_after_audio(self) -> None:
        if not self.connected:
            return
        if self._last_display_mode == "nav" and self._last_nav_payload:
            self.send_nav(self._last_nav_payload)
        elif self._last_weather_payload:
            self.send_weather(self._last_weather_payload)

    def send_pcm(self, pcm: bytes, label: str = "PCM") -> dict[str, Any]:
        """Stream raw 16kHz 16-bit mono PCM bytes to the ESP32 MAX98357A speaker."""
        if not pcm:
            return {"ok": False, "error": "Empty PCM audio buffer"}

        self._audio_active.set()
        self._audio_ack.clear()
        try:
            with self._write_lock:
                if not self._ser or not self._ser.is_open:
                    return {"ok": False, "error": "ESP32 not connected"}
                try:
                    header = f"AUDIO:{len(pcm)}\n".encode("ascii")
                    self._ser.write(header)
                    self._ser.flush()
                    # Pace chunks near 32 KB/s (16kHz 16-bit mono) to prevent ESP32 USB CDC RX overrun
                    chunk_size = 512
                    for offset in range(0, len(pcm), chunk_size):
                        if self._stop_event.is_set():
                            break
                        self._ser.write(pcm[offset : offset + chunk_size])
                        self._ser.flush()
                        time.sleep(0.013)
                    self._emit("log", {"dir": "tx", "text": f"AUDIO:{len(pcm)} bytes ({label})"})
                except Exception as exc:
                    self.last_error = str(exc)
                    self._handle_serial_drop()
                    return {"ok": False, "error": str(exc)}

            # Wait briefly for ESP32 ACK:AUDIO before resuming OLED NAV/WEATHER writes
            self._audio_ack.wait(timeout=3.0)
            return {"ok": True, "bytes": len(pcm)}
        finally:
            self._audio_active.clear()
            self._sync_latest_after_audio()

    def speak_text(self, text: str, alert_beep: str | None = None) -> dict[str, Any]:
        beep_pcm = synthesize_alert_beep_pcm(alert_beep) if alert_beep else b""
        tts_pcm = synthesize_windows_tts_pcm(text, sample_rate=16000) if (text or "").strip() else b""
        pcm = beep_pcm + tts_pcm
        if not pcm:
            return {"ok": False, "error": "TTS synthesis produced empty audio"}
        label = f"{alert_beep.upper()}+TTS: {text[:40]}" if alert_beep else text[:50]
        return self.send_pcm(pcm, label=label)

    def play_alert_beep(self, pattern: str = "hazard") -> dict[str, Any]:
        pcm = synthesize_alert_beep_pcm(pattern)
        return self.send_pcm(pcm, label=f"BEEP:{pattern}")

    def _handle_serial_drop(self) -> None:
        if self._ser:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None
        if self.connected:
            self.connected = False
            self.oled_ready = False
            self.speaker_ready = False
            self.mic_ready = False
            self.port_name = None
            self._emit("status", self.get_status())

    def _read_exact(self, ser: serial.Serial, n: int, timeout_s: float = 8.0) -> bytes:
        buf = bytearray()
        deadline = time.time() + timeout_s
        while len(buf) < n and time.time() < deadline and not self._stop_event.is_set():
            chunk = ser.read(min(2048, n - len(buf)))
            if chunk:
                buf.extend(chunk)
            else:
                time.sleep(0.005)
        return bytes(buf)

    def _worker_loop(self) -> None:
        last_auto_try = 0.0
        while not self._stop_event.is_set():
            ser = self._ser
            if not ser or not ser.is_open:
                now = time.time()
                if self._auto_connect_enabled and (now - last_auto_try) >= 3.0:
                    last_auto_try = now
                    if self.find_esp32_port():
                        self.connect()
                time.sleep(0.25)
                continue

            try:
                raw = ser.readline()
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue

                self._emit("log", {"dir": "rx", "text": line[:180]})

                if line.startswith("MIC_WAV:"):
                    try:
                        byte_len = int(line.split(":", 1)[1].strip())
                    except ValueError:
                        continue
                    self._emit("voice_state", {"state": "receiving", "bytes": byte_len})
                    wav_bytes = self._read_exact(ser, byte_len, timeout_s=10.0)
                    self.last_wav_bytes = wav_bytes
                    self._emit("voice_state", {"state": "transcribing", "bytes": len(wav_bytes)})
                    # Process transcription in a helper thread so serial reader keeps running
                    threading.Thread(
                        target=self._process_mic_wav,
                        args=(wav_bytes,),
                        daemon=True,
                    ).start()

                elif line.startswith("STATUS:"):
                    try:
                        st = json.loads(line[7:])
                        self._status_received = True
                        self.oled_ready = bool(st.get("oled", self.oled_ready))
                        self.oled_addr = str(st.get("addr", self.oled_addr))
                        self.speaker_ready = bool(st.get("speaker", self.speaker_ready))
                        self.mic_ready = bool(st.get("mic", self.mic_ready))
                        self._emit("status", self.get_status())
                        if not self._session_synced:
                            threading.Thread(target=self._sync_cached_screen, daemon=True).start()
                    except json.JSONDecodeError:
                        pass

                elif line.startswith("OLED_SCAN:"):
                    try:
                        sc = json.loads(line[10:])
                        self.oled_ready = bool(sc.get("oledReady", self.oled_ready))
                        self.oled_addr = str(sc.get("addr", self.oled_addr))
                        self._emit("oled_scan", sc)
                        self._emit("status", self.get_status())
                        if self.oled_ready and not self._session_synced:
                            threading.Thread(target=self._sync_cached_screen, daemon=True).start()
                    except json.JSONDecodeError:
                        pass

                elif line.startswith("ACK:AUDIO") or line.startswith("ERR:AUDIO"):
                    self._audio_ack.set()

                elif line.startswith("READY:"):
                    self._session_synced = False
                    self.ping()

            except Exception as exc:
                self.last_error = str(exc)
                self._handle_serial_drop()
                time.sleep(0.5)

    def _process_mic_wav(self, wav_bytes: bytes) -> None:
        res = transcribe_wav_bytes(wav_bytes)
        if res["ok"]:
            self.last_transcript = res["text"]
        self._emit("voice_transcript", {
            "ok": res["ok"],
            "text": res["text"],
            "error": res["error"],
            "source": "esp32_mic",
        })
        self._emit("voice_state", {"state": "idle", "text": res["text"]})
