"""
音频采集模块
- PyAudio 回调模式采集
- 自动扫描 USB 设备，优先匹配 MAXHUB
- QThread 子类，发 audio_chunk_ready 信号
- 提供 get_level() 返回当前音量（0-100）
"""
from __future__ import annotations

import math
import struct
import threading
from typing import Optional

import pyaudiowpatch as pyaudio
from PyQt6.QtCore import QThread, pyqtSignal

from config import CHANNELS, CHUNK_FRAMES, SAMPLE_RATE, SAMPLE_WIDTH

import logging
log = logging.getLogger(__name__)


class AudioCapture(QThread):
    audio_chunk_ready = pyqtSignal(bytes)
    error_occurred = pyqtSignal(str)

    def __init__(self, device_index: Optional[int] = None, parent=None):
        super().__init__(parent)
        self._device_index = device_index
        self._pa: Optional[pyaudio.PyAudio] = None
        self._stream: Optional[pyaudio.Stream] = None
        self._running = False
        self._paused = False
        self._level = 0.0
        self._level_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    @staticmethod
    def list_devices() -> list[dict]:
        """Return list of input-capable audio devices."""
        pa = pyaudio.PyAudio()
        devices: list[dict] = []
        try:
            count = pa.get_device_count()
            for i in range(count):
                info = pa.get_device_info_by_index(i)
                if info.get("maxInputChannels", 0) > 0:
                    devices.append(
                        {
                            "index": i,
                            "name": info["name"],
                            "channels": info["maxInputChannels"],
                            "default_sample_rate": info["defaultSampleRate"],
                        }
                    )
        finally:
            pa.terminate()
        return devices

    @staticmethod
    def preferred_device_index() -> Optional[int]:
        """Return the index of the preferred device.

        Prefer devices whose native sample rate and channel count match the
        application config (16 kHz mono) so no resampling is needed.
        """
        devices = AudioCapture.list_devices()
        if not devices:
            return None

        def _matches_config(d: dict) -> bool:
            return (
                int(d["default_sample_rate"]) == SAMPLE_RATE
                and d["channels"] >= CHANNELS
            )

        # Priority 1 – MAXHUB device matching config
        for d in devices:
            if "MAXHUB" in d["name"].upper() and _matches_config(d):
                print(f"[AUDIO] Selected device: [{d['index']}] {d['name']} "
                      f"ch={d['channels']} rate={d['default_sample_rate']}", flush=True)
                return d["index"]

        # Priority 2 – any MAXHUB device (even if rate differs)
        for d in devices:
            if "MAXHUB" in d["name"].upper():
                print(f"[AUDIO] Selected MAXHUB (rate mismatch): [{d['index']}] {d['name']} "
                      f"ch={d['channels']} rate={d['default_sample_rate']}", flush=True)
                return d["index"]

        # Priority 3 – any USB device matching config
        for d in devices:
            if "USB" in d["name"].upper() and _matches_config(d):
                return d["index"]

        # Priority 4 – any USB device
        for d in devices:
            if "USB" in d["name"].upper():
                return d["index"]

        # Priority 5 – first available input device
        return devices[0]["index"]

    def set_device(self, device_index: Optional[int]) -> None:
        self._device_index = device_index

    def set_paused(self, paused: bool) -> None:
        self._paused = paused

    def get_level(self) -> int:
        """Return current audio level in range 0–100."""
        with self._level_lock:
            return int(self._level)

    # ------------------------------------------------------------------
    # QThread entry point
    # ------------------------------------------------------------------

    def run(self) -> None:
        self._running = True
        self._paused = False

        try:
            self._pa = pyaudio.PyAudio()
            self._stream = self._pa.open(
                rate=SAMPLE_RATE,
                channels=CHANNELS,
                format=pyaudio.paInt16,
                input=True,
                input_device_index=self._device_index,
                frames_per_buffer=CHUNK_FRAMES,
                stream_callback=self._callback,
            )
            self._stream.start_stream()

            while self._running and self._stream.is_active():
                self.msleep(50)

        except Exception as exc:
            self.error_occurred.emit(f"音频设备错误：{exc}")
        finally:
            self._cleanup()

    def stop_capture(self) -> None:
        self._running = False

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _callback(
        self,
        in_data: Optional[bytes],
        frame_count: int,
        time_info: dict,
        status_flags: int,
    ):
        if in_data and not self._paused:
            self._update_level(in_data)
            self.audio_chunk_ready.emit(in_data)
        elif self._paused:
            # Emit silence so level meter resets gradually
            with self._level_lock:
                self._level = max(0.0, self._level * 0.7)
        return (None, pyaudio.paContinue)

    def _update_level(self, data: bytes) -> None:
        """Compute RMS amplitude and map to 0-100."""
        sample_count = len(data) // SAMPLE_WIDTH
        if sample_count == 0:
            return
        samples = struct.unpack(f"<{sample_count}h", data)
        rms = math.sqrt(sum(s * s for s in samples) / sample_count)
        # 16-bit max = 32768; map to 0-100 with slight log compression
        normalized = min(rms / 32768.0, 1.0)
        level = min(100.0, normalized * 100.0 * 2.5)  # amplify a bit
        with self._level_lock:
            # Smooth: fast attack, slow release
            if level > self._level:
                self._level = level
            else:
                self._level = self._level * 0.85 + level * 0.15

    def _cleanup(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None
        with self._level_lock:
            self._level = 0.0
