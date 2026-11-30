"""Audio processing utilities for PawnAI Recorder.

This module provides audio processing functions including level calculation,
gain adjustment, and driver detection.
"""

import threading
from collections import deque
from typing import Optional

import numpy as np
from loguru import logger


def calculate_db_level(audio_data: bytes, sample_width: int = 2) -> float:
    """Calculate dB level from audio data.

    Args:
        audio_data: Raw audio bytes
        sample_width: Number of bytes per sample (2 for int16)

    Returns:
        dB level (0-120 range)
    """
    try:
        # Convert bytes to numpy array
        audio_array = np.frombuffer(audio_data, dtype=np.int16)

        # Calculate RMS (Root Mean Square)
        rms = np.sqrt(np.mean(audio_array.astype(float) ** 2))

        # Convert to dB (reference is max int16 value)
        max_int16 = 32768
        if rms > 0:
            db = 20 * np.log10(rms / max_int16)
            # Normalize to 0-120 range
            db = max(0, min(120, db + 120))
        else:
            db = 0

        return db
    except Exception as e:
        logger.debug(f"Error calculating dB level: {e}")
        return 0


WAVE_BINS_PER_SEC = 20  # waveform envelope resolution sent to the HUD


def peak_bins(samples: np.ndarray, rate: int, bins_per_sec: int = WAVE_BINS_PER_SEC) -> list:
    """Per-bin absolute peak of int16 *samples*, as linear 0..1 (a waveform envelope)."""
    n = int(samples.size)
    if n == 0 or rate <= 0:
        return []
    bins = max(1, round(n * bins_per_sec / rate))
    edges = np.linspace(0, n, bins + 1).astype(int)
    mags = np.abs(samples.astype(np.int32))
    return [round(float(mags[a:b].max()) / 32768.0, 3) if b > a else 0.0 for a, b in zip(edges[:-1], edges[1:])]


class LevelTrace:
    """Recent waveform envelope from the capture thread, read by any number of consumers.

    Each consumer keeps the sequence number :meth:`since` returned and passes it back;
    a cursor from an older trace (new take, new backend) gets the whole buffer.
    """

    def __init__(self, maxlen: int = 10 * WAVE_BINS_PER_SEC) -> None:
        self._buf: deque = deque(maxlen=maxlen)
        self._seq = 0
        self._lock = threading.Lock()

    def push(self, peaks: list) -> None:
        with self._lock:
            self._buf.extend(peaks)
            self._seq += len(peaks)

    def since(self, seq: int) -> tuple:
        """``(new_seq, peaks pushed after seq)``."""
        with self._lock:
            new = self._seq - seq
            if new < 0 or new > len(self._buf):
                new = len(self._buf)
            return self._seq, list(self._buf)[len(self._buf) - new:] if new else []


def draw_db_bar(db_level: float, width: int = 50) -> str:
    """Create a visual bar representation of dB level.

    Args:
        db_level: dB level (0-120)
        width: Width of the bar in characters

    Returns:
        A string representation of the dB bar
    """
    filled = int((db_level / 120) * width)
    bar = '█' * filled + '░' * (width - filled)
    return f"[{bar}] {db_level:.1f} dB"


def apply_gain(audio_data: bytes, gain_factor: float = 1.0) -> bytes:
    """Apply gain/amplification to audio data.

    Args:
        audio_data: Raw audio bytes (int16)
        gain_factor: Gain multiplier (1.0 = no change, 2.0 = +6dB, 0.5 = -6dB)

    Returns:
        Amplified audio data as bytes
    """
    if gain_factor == 1.0:
        return audio_data

    try:
        # Convert bytes to numpy array (int16)
        audio_array = np.frombuffer(audio_data, dtype=np.int16).copy()

        # Apply gain
        audio_array = (audio_array.astype(np.float32) * gain_factor).astype(np.int16)

        # Clip to prevent distortion
        max_int16 = 32767
        audio_array = np.clip(audio_array, -max_int16, max_int16)

        return audio_array.tobytes()
    except Exception as e:
        logger.debug(f"Error applying gain: {e}")
        return audio_data


def detect_driver_type(device_name: str) -> str:
    """Detect the audio driver type from device name.

    Args:
        device_name: The name of the audio device

    Returns:
        Driver type: 'pulse', 'alsa', 'jack', 'default', etc.
    """
    name_lower = device_name.lower()

    if 'pulse' in name_lower or 'pipewire' in name_lower:
        return 'pulse'
    elif 'alsa' in name_lower or 'hw:' in name_lower or 'plughw' in name_lower:
        return 'alsa'
    elif 'jack' in name_lower:
        return 'jack'
    elif 'usb' in name_lower:
        return 'usb'
    else:
        return 'default'
