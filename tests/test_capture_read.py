"""AudioCapture.read() waits for new input instead of spinning on a resampler carry."""

import time

import numpy as np
import pytest

from pawn_assistant.audio import capture as capture_mod
from pawn_assistant.audio.capture import AudioCapture


def _capture_at(rate: int) -> AudioCapture:
    cap = AudioCapture(sample_rate=16_000, frame_samples=1280)
    cap._stream_rate = rate  # no real stream: feed _native like the callback does
    return cap


def test_carry_alone_does_not_busy_loop(monkeypatch):
    cap = _capture_at(44_100)  # resampler step = 441 native samples
    cap._native.append(np.zeros(100, dtype=np.float32))  # < one step: all carry

    import pawn_assistant.audio.capture as capture_mod

    calls = {"n": 0}
    real = capture_mod._resample_with_remainder

    def counting(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(capture_mod, "_resample_with_remainder", counting)
    t0 = time.monotonic()
    assert cap.read(timeout=0.2) is None
    assert time.monotonic() - t0 >= 0.19
    assert calls["n"] == 1  # the carry is not re-resampled while waiting
    assert cap._native_carry.size == 100  # kept for the next block


def test_carry_joins_next_block():
    cap = _capture_at(44_100)
    cap._native.append(np.zeros(100, dtype=np.float32))
    assert cap.read(timeout=0.01) is None
    # Enough for one 1280-sample frame at 16 kHz (3528 native samples).
    cap._native.append(np.zeros(3600, dtype=np.float32))
    frame = cap.read(timeout=0.5)
    assert frame is not None and frame.size == 1280


def test_requested_monitor_device_is_not_skipped(monkeypatch):
    devices = [
        {"index": 0, "name": "pipewire", "max_input_channels": 64},
        {"index": 1, "name": "combined_io.monitor", "max_input_channels": 2},
    ]

    def query_devices(device=None, kind=None):
        if device is None:
            return devices
        if isinstance(device, int):
            return devices[device]
        return next(d for d in devices if d["name"] == device)

    monkeypatch.setattr(capture_mod.sd, "query_devices", query_devices)
    monkeypatch.setattr(capture_mod.sd, "query_hostapis", lambda: [])
    monkeypatch.setattr(capture_mod, "_default_input_index", lambda: 0)

    assert capture_mod._candidate_indices("combined_io.monitor")[0] == 1
    assert capture_mod._candidate_indices(1)[0] == 1
    assert 1 not in capture_mod._candidate_indices(None)  # auto-pick still skips monitors


def _pulse_hostapi(monkeypatch, devices):
    """Fake sounddevice with the native PulseAudio host API (no ALSA "pulse")."""

    def query_devices(device=None, kind=None):
        if device is None:
            return devices
        if isinstance(device, int):
            return devices[device]
        hits = [d for d in devices if device.lower() in f"{d['name']}, PulseAudio".lower()]
        if len(hits) != 1:
            raise ValueError(f"Multiple input devices found for {device!r}")
        return hits[0]

    monkeypatch.setattr(capture_mod.sd, "query_devices", query_devices)
    rescans = []
    monkeypatch.setattr(capture_mod, "_rescan_devices", lambda: rescans.append(1))
    return rescans


def test_route_mic_opens_by_exact_name_on_pulseaudio_hostapi(monkeypatch):
    mic = "alsa_input.usb-QTIL_Jabra_Speak2_55_MS-00.mono-fallback"
    devices = [
        {"name": "Default Source", "max_input_channels": 32, "default_samplerate": 44100.0},
        {"name": mic, "max_input_channels": 1, "default_samplerate": 16000.0},
        {"name": mic + ".x", "max_input_channels": 1, "default_samplerate": 16000.0},
    ]
    rescans = _pulse_hostapi(monkeypatch, devices)
    assert capture_mod.pulse_source_device(mic) == mic and rescans == []
    info = capture_mod.resolve_device(mic)  # substring of another name: exact wins
    assert info.index == 1 and info.name == mic


def test_route_mic_missing_rescans_then_errors(monkeypatch):
    rescans = _pulse_hostapi(monkeypatch, [{"name": "Default Source", "max_input_channels": 32}])
    with pytest.raises(RuntimeError, match="not visible"):
        capture_mod.pulse_source_device("alsa_input.gone")
    assert rescans == [1]
