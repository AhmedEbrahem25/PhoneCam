"""Phone microphone -> virtual audio cable, so call apps can pick it as a microphone.

Windows has no built-in virtual microphone, so the audio is played into the input side of
a virtual cable driver (VB-CABLE by default) and apps record from its output side.
"""
from __future__ import annotations

import sys
import threading
import time

import numpy as np

try:
    import sounddevice as sd
except Exception as e:  # PortAudio missing or broken
    sd = None
    _IMPORT_ERROR = str(e)
else:
    _IMPORT_ERROR = ""

RATE = 48000
PREBUFFER = int(RATE * 0.04)   # wait for 40 ms before playing, to ride out Wi-Fi jitter
MAX_BUFFER = int(RATE * 0.25)  # beyond 250 ms queued, drop audio so latency stays low
TRIM_TO = int(RATE * 0.06)

# Output devices whose recording side shows up as a microphone, best first.
VIRTUAL_HINTS = ("CABLE Input", "VoiceMeeter Input", "VoiceMeeter Aux Input", "Virtual Audio Cable", "Line 1")
VBCABLE_URL = "https://vb-audio.com/Cable/"


def _recording_side(name: str) -> str:
    """The name call apps show for the microphone end of a known cable."""
    if "CABLE Input" in name:
        return "CABLE Output (VB-Audio Virtual Cable)"
    if "VoiceMeeter" in name:
        return "VoiceMeeter Output"
    return name


def _com_init() -> None:
    """WASAPI streams only open on threads where COM is initialised; ours are worker threads."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED; repeat calls are harmless


class AudioSink:
    def __init__(self, preferred: str | None = None):
        self.preferred = preferred      # device name chosen by the user, or None for auto
        self._lock = threading.Lock()
        self._buf = np.zeros(0, np.int16)
        self._primed = False
        self._stream = None
        self.device_name = ""
        self.error = _IMPORT_ERROR
        self.level = 0.0
        self.last_audio = 0.0

    # devices ----------------------------------------------------------------
    def outputs(self) -> list[dict]:
        """Output devices, one entry per name, WASAPI first (lowest latency)."""
        if sd is None:
            return []
        try:
            apis = [a["name"] for a in sd.query_hostapis()]
            devices = list(enumerate(sd.query_devices()))
        except Exception:
            return []
        rank = {"Windows WASAPI": 0, "Windows DirectSound": 1, "MME": 2}
        devices.sort(key=lambda x: rank.get(apis[x[1]["hostapi"]], 9))
        out, seen = [], set()
        for idx, d in devices:
            api = apis[d["hostapi"]]
            if d["max_output_channels"] < 1 or api not in rank:
                continue
            name = d["name"].strip()
            if "Sound Mapper" in name or "Primary Sound" in name:
                continue
            if any(s.startswith(name) for s in seen):  # same device, or MME's 31-char truncation of it
                continue
            seen.add(name)
            virtual = any(h.lower() in name.lower() for h in VIRTUAL_HINTS)
            out.append({"index": idx, "name": name, "api": api, "virtual": virtual})
        return out

    def rescan(self) -> None:
        """Pick up a cable installed while the app is running."""
        if sd is None:
            return
        self.close()
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            pass
        self.open()

    def _choose(self) -> dict | None:
        outs = self.outputs()
        if self.preferred:
            for d in outs:
                if d["name"] == self.preferred:
                    return d
        for hint in VIRTUAL_HINTS:  # auto: the first virtual cable found
            for d in outs:
                if hint.lower() in d["name"].lower():
                    return d
        return None

    # stream -----------------------------------------------------------------
    def open(self) -> None:
        self.close()
        if sd is None:
            return
        dev = self._choose()
        if dev is None:
            self.device_name, self.error = "", ""
            return
        extra = sd.WasapiSettings(auto_convert=True) if dev["api"] == "Windows WASAPI" else None
        _com_init()
        try:
            self._stream = sd.OutputStream(
                samplerate=RATE, channels=1, dtype="int16", device=dev["index"],
                blocksize=480, latency="low", callback=self._callback, extra_settings=extra)
            self._stream.start()
            self.device_name, self.error = dev["name"], ""
        except Exception as e:
            self._stream, self.device_name, self.error = None, "", f"{dev['name']}: {e}"

    def close(self) -> None:
        s, self._stream = self._stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:
                pass
        with self._lock:
            self._buf, self._primed = np.zeros(0, np.int16), False

    def set_device(self, name: str | None) -> None:
        self.preferred = name or None
        self.open()

    def _callback(self, outdata, frames, _time, _status) -> None:
        out = outdata[:, 0]
        with self._lock:
            if not self._primed and len(self._buf) < PREBUFFER:
                out[:] = 0
                return
            self._primed = True
            n = min(frames, len(self._buf))
            out[:n] = self._buf[:n]
            out[n:] = 0
            self._buf = self._buf[n:]
            if n < frames:  # ran dry: build up a cushion again before resuming
                self._primed = False

    # input ------------------------------------------------------------------
    def push(self, pcm: bytes, rate: int) -> None:
        self.push_array(np.frombuffer(pcm, np.int16), rate)

    def push_array(self, a: np.ndarray, rate: int) -> None:
        """Mono int16 samples at `rate` Hz."""
        if a.size == 0:
            return
        if rate != RATE and rate > 0:
            n = max(1, round(a.size * RATE / rate))
            a = np.interp(np.linspace(0, a.size - 1, n), np.arange(a.size), a).astype(np.int16)
        rms = float(np.sqrt(np.mean(a.astype(np.float32) ** 2))) / 32768
        self.level = max(rms * 4, self.level * 0.6)  # fast attack, slow-ish release for the meter
        self.last_audio = time.monotonic()
        if self._stream is None:
            return
        with self._lock:
            self._buf = np.concatenate((self._buf, a))
            if len(self._buf) > MAX_BUFFER:
                self._buf = self._buf[-TRIM_TO:]

    def status(self) -> dict:
        live = time.monotonic() - self.last_audio < 1.0
        return {
            "available": sd is not None,
            "device": self.device_name,
            "mic_name": _recording_side(self.device_name) if self.device_name else "",
            "preferred": self.preferred,
            "outputs": [{"name": d["name"], "virtual": d["virtual"]} for d in self.outputs()],
            "error": self.error,
            "receiving": live,
            "level": round(min(self.level, 1.0), 3) if live else 0,
        }
