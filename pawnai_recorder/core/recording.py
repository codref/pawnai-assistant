"""Audio recording engine for PawnAI Recorder.

This module provides real-time audio capture capabilities with support for
multiple audio devices and formats.

Main public classes
-------------------
:class:`RecordingEngine`
    Static helpers for enumerating available input devices.

:class:`MicrophoneStream`
    Streams audio from a PyAudio input device and saves it to disk in
    configurable chunks.  The stream is **non-blocking**: audio is captured
    in a callback thread and written by the take's own writer thread
    (:mod:`pawnai_recorder.core.writer`).

Timestamp / filename formatting
-------------------------------
Every session and individual chunk file is named using a configurable
timestamp template.  Pass ``timestamp_format`` and/or ``datetime_format`` to
:class:`MicrophoneStream` (or set them as CLI options / YAML config entries)
to customise how filenames look.

Supported ``timestamp_format`` placeholders:

==================  ==========================================================
Placeholder         Example value
==================  ==========================================================
``{ts}``            ``231015143022``  (shaped by ``datetime_format``)
``{device_id}``     ``3``  (numeric device ID; ``'default'`` when not set)
==================  ==========================================================

Examples::

    # default – datetime only
    MicrophoneStream(timestamp_format='{ts}', device_id=3)
    # session_id → '231015143022'
    # files     → audio/231015143022_01.flac

    # include device ID
    MicrophoneStream(timestamp_format='{ts}_dev{device_id}', device_id=3)
    # session_id → '231015143022_dev3'
    # files     → audio/231015143022_dev3_01.flac

    # ISO-style date with device tag
    MicrophoneStream(
        timestamp_format='{ts}_dev{device_id}',
        datetime_format='%Y-%m-%dT%H%M%S',
        device_id=3,
    )
    # files → audio/2023-10-15T143022_dev3_01.flac
"""

import atexit
import datetime
import os
import subprocess
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pyaudio
from loguru import logger

from .config import (
    RATE, CHUNK, CHANNEL, RECORDING_CHUNK_SIZE, FILE_EXTENSION,
    MP3_REQUIRED_RATE, MP3_REQUIRED_CHANNELS,
    TIMESTAMP_FORMAT, DATETIME_FORMAT,
)
from .processing import LevelTrace, apply_gain, calculate_db_level, peak_bins
from .capture import STALL_S
from .writer import TakeMeta, TakeWriter, unique_stem

# Seconds between attempts to reopen a dead input (longer than one buffer).
_REOPEN_S = (2.0, 3.0, 5.0)

# PortAudio crashes if Pa_Initialize / Pa_Terminate run on different threads,
# or if a second instance is created while the first is still shutting down.
# One instance is created on the thread that first records and kept until exit.
_pyaudio_lock = threading.Lock()
_pyaudio_instance = None


def shared_pyaudio():
    """Return the process-wide PyAudio instance, creating it once."""
    global _pyaudio_instance
    with _pyaudio_lock:
        if _pyaudio_instance is None:
            _pyaudio_instance = pyaudio.PyAudio()
        return _pyaudio_instance


def _shutdown_pyaudio() -> None:
    global _pyaudio_instance
    with _pyaudio_lock:
        instance = _pyaudio_instance
        _pyaudio_instance = None
    if instance is not None:
        try:
            instance.terminate()
        except Exception:
            pass


atexit.register(_shutdown_pyaudio)

# ALSA plugin names that PortAudio lists as inputs but that fail to open
# under PipeWire. The real capture devices are "pulse" and the hardware input.
_UNOPENABLE_INPUT_NAMES = frozenset({
    "default",
    "sysdefault",
    "pipewire",
    "lavrate",
    "samplerate",
    "speexrate",
    "speex",
    "upmix",
    "vdownmix",
})


@contextmanager
def quiet_stderr():
    """Hide C-library noise on stderr (ALSA, JACK, PortAudio)."""
    original_stderr_fd = os.dup(2)
    try:
        null_fd = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(null_fd, 2)
            yield
        finally:
            os.close(null_fd)
    finally:
        os.dup2(original_stderr_fd, 2)
        os.close(original_stderr_fd)


def input_candidate_order(devices: list, preferred_id: Optional[int]) -> list:
    """Order input device ids: preferred, then Pulse, then real hardware, then the rest.

    The ALSA ``default`` plugin is often PortAudio's default and refuses to
    open on PipeWire. Pulse and modest-channel hardware devices are tried next.
    """
    by_id = {device["id"]: device for device in devices}
    ordered: list = []

    def add(device_id: Optional[int]) -> None:
        if device_id in by_id and device_id not in ordered:
            ordered.append(device_id)

    add(preferred_id)
    for device in devices:
        if str(device.get("name", "")).strip().lower() == "pulse":
            add(device["id"])
    for device in devices:
        if device.get("driver") == "pulse":
            add(device["id"])
    for device in devices:
        name = str(device.get("name", "")).strip().lower()
        channels = int(device.get("channels") or 0)
        if name not in _UNOPENABLE_INPUT_NAMES and 0 < channels <= 8:
            add(device["id"])
    for device in devices:
        add(device["id"])
    return ordered


def first_openable_input(
    devices: list,
    preferred_id: Optional[int],
    audio: Optional["pyaudio.PyAudio"] = None,
) -> Optional[int]:
    """Return the first input device id that accepts a mono capture stream.

    Pass *audio* to probe with an existing PyAudio instance. A temporary
    instance is created and terminated only when *audio* is omitted.
    """
    if not devices:
        return None
    owns_audio = audio is None
    if owns_audio:
        audio = pyaudio.PyAudio()
    try:
        for device_id in input_candidate_order(devices, preferred_id):
            try:
                info = audio.get_device_info_by_index(device_id)
            except OSError:
                continue
            rate = int(info.get("defaultSampleRate") or RATE)
            try:
                with quiet_stderr():
                    stream = audio.open(
                        format=pyaudio.paInt16,
                        channels=1,
                        rate=rate,
                        input=True,
                        input_device_index=device_id,
                        frames_per_buffer=1024,
                    )
                stream.close()
                return device_id
            except OSError:
                continue
        return None
    finally:
        if owns_audio:
            audio.terminate()


def format_input_open_error(device_id, device_name: str, exc: BaseException) -> str:
    """Explain a PortAudio open failure, including the usual PipeWire case."""
    message = f"Could not open input {device_id} ({device_name}): {exc}."
    if str(device_name).strip().lower() == "default":
        message += (
            " That ALSA device often fails under PipeWire;"
            " choose pulse or the hardware input from list-devices."
        )
    else:
        message += " Try another id from 'pawnai-recorder list-devices'."
    return message


class RecordingEngine:
    """Real-time audio recording engine with device and format support."""

    @staticmethod
    def list_output_devices() -> list:
        """List available PulseAudio/PipeWire output sinks and their monitor sources.

        Uses ``pactl list short sinks`` to enumerate sinks.  Each entry includes
        the sink name and the corresponding ``.monitor`` source name that can be
        passed to ``parec --device=<monitor>`` for loopback capture.

        Returns:
            List of dicts with keys: name, monitor, description, state.
            Returns an empty list if ``pactl`` is unavailable or fails.
        """
        try:
            result = subprocess.run(
                ["pactl", "list", "short", "sinks"],
                capture_output=True, text=True, timeout=3,
            )
            sinks = []
            for line in result.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2:
                    sink_name = parts[1].strip()
                    state = parts[4].strip() if len(parts) >= 5 else "UNKNOWN"
                    sinks.append({
                        "name": sink_name,
                        "monitor": f"{sink_name}.monitor",
                        "description": sink_name,
                        "state": state,
                    })
            # Also get human-readable descriptions
            try:
                desc_result = subprocess.run(
                    ["pactl", "list", "sinks"],
                    capture_output=True, text=True, timeout=3,
                )
                current_name = None
                desc_map: dict = {}
                for line in desc_result.stdout.splitlines():
                    line_stripped = line.strip()
                    if line_stripped.startswith("Name:"):
                        current_name = line_stripped.split(":", 1)[1].strip()
                    elif line_stripped.startswith("Description:") and current_name:
                        desc_map[current_name] = line_stripped.split(":", 1)[1].strip()
                for sink in sinks:
                    if sink["name"] in desc_map:
                        sink["description"] = desc_map[sink["name"]]
            except Exception:
                pass
            return sinks
        except (FileNotFoundError, subprocess.TimeoutExpired, Exception):
            return []

    @staticmethod
    def list_devices(
        driver_filter: Optional[str] = None,
        audio: Optional["pyaudio.PyAudio"] = None,
    ) -> list:
        """List all available input audio devices.

        Args:
            driver_filter: Optional driver type to filter by ('pulse', 'alsa', 'jack', 'usb', 'default')
            audio: Optional existing PyAudio instance to reuse.  When provided the
                caller is responsible for calling ``audio.terminate()``; when
                omitted a temporary instance is created and terminated internally.
                Reusing an instance across enumeration **and** stream opening is
                important on PulseAudio systems — multiple rapid init/terminate
                cycles can cause PortAudio to enumerate stale ALSA virtual
                devices that have no real audio signal.

        Returns:
            List of dicts with keys: id, name, driver, channels, rate, is_default
        """
        from .processing import detect_driver_type

        _owns_audio = audio is None
        if _owns_audio:
            audio = pyaudio.PyAudio()
        try:
            device_count = audio.get_device_count()
            try:
                default_device = audio.get_default_input_device_info()
                default_device_id = int(default_device['index'])
            except OSError:
                # No default input device registered yet (e.g. PulseAudio still
                # enumerating on first PortAudio init).  Continue without marking
                # any device as default so the caller still gets the full list.
                default_device_id = -1

            devices = []

            for i in range(device_count):
                try:
                    device_info = audio.get_device_info_by_index(i)
                except OSError:
                    continue
                if device_info.get('maxInputChannels', 0) > 0:
                    device_name = device_info.get('name', 'Unknown')
                    driver_type = detect_driver_type(device_name)

                    # Skip if driver filter is specified and doesn't match
                    if driver_filter and driver_type != driver_filter.lower():
                        continue

                    channels = device_info.get('maxInputChannels', 0)
                    output_channels = device_info.get('maxOutputChannels', 0)
                    sample_rate = int(device_info.get('defaultSampleRate', 0))
                    devices.append({
                        'id': i,
                        'name': device_name,
                        'driver': driver_type,
                        'channels': channels,
                        'output_channels': output_channels,
                        'rate': sample_rate,
                        'is_default': (i == default_device_id),
                    })
        finally:
            if _owns_audio:
                audio.terminate()

        return devices


class MicrophoneStream:
    """Capture from a PortAudio input device.

    The PortAudio callback applies the gain, updates the meter and hands the
    samples to a :class:`~pawnai_recorder.core.writer.TakeWriter`; it never
    touches the disk or the network. PortAudio streams may only be opened on
    one thread, so the owner calls :meth:`check` regularly: it notices a dead
    or silent stream and reopens it.
    """

    def __init__(
        self,
        rate: int = RATE,
        chunk: int = CHUNK,
        output_dir: str = "audio/",
        chunk_size: int = RECORDING_CHUNK_SIZE,
        device_id: Optional[int] = None,
        gain_factor: float = 1.0,
        file_format: str = FILE_EXTENSION,
        verbose: bool = False,
        timestamp_format: str = TIMESTAMP_FORMAT,
        datetime_format: str = DATETIME_FORMAT,
        make_writer: Optional[Callable[..., TakeWriter]] = None,
        on_lost: Optional[Callable[[str], None]] = None,
        on_restored: Optional[Callable[[float], None]] = None,
    ) -> None:
        """Prepare a take (nothing is opened yet).

        Args:
            rate: Sample rate in Hz; the device's native rate replaces it at start.
            chunk: Samples per PortAudio buffer at *rate*.
            output_dir: Folder for the chunk files.
            chunk_size: Seconds of audio per file.
            device_id: PortAudio input index (``None`` = first one that opens).
            gain_factor: Input gain.
            file_format: flac, wav, ogg or mp3.
            verbose: Keep the ALSA / PortAudio messages on stderr.
            timestamp_format: Template for the file stem: ``{ts}``, ``{device_id}``.
            datetime_format: strftime format of ``{ts}``.
            make_writer: ``(stem, rate, device_name, device_id) -> TakeWriter``;
                the default writes local files only.
            on_lost: Called with the reason when audio stops arriving.
            on_restored: Called with the gap in seconds when it is back.

        Raises:
            ValueError: MP3 with an unsupported sample rate or channel count.
        """
        if file_format.lower() == 'mp3':
            if rate != MP3_REQUIRED_RATE:
                raise ValueError(
                    f"MP3 format requires {MP3_REQUIRED_RATE}Hz sample rate, got {rate}Hz"
                )
            if CHANNEL != MP3_REQUIRED_CHANNELS:
                raise ValueError(
                    f"MP3 format requires {MP3_REQUIRED_CHANNELS} channel (mono), got {CHANNEL}"
                )

        self._rate = rate
        self._chunk = chunk
        self._output_dir = output_dir
        self._chunk_size = chunk_size
        self._device_id = device_id
        self._gain_factor = gain_factor
        self._file_format = file_format
        self._verbose = verbose
        self._make_writer = make_writer or self._local_writer
        self._on_lost = on_lost
        self._on_restored = on_restored

        self._current_db_level = 0.0
        self.level_trace = LevelTrace()
        self._audio_interface = None
        self._audio_stream = None
        self._accepting = False
        self.writer: Optional[TakeWriter] = None

        self._last_audio = 0.0
        self._lost = False
        self._attempts = 0
        self._next_try = 0.0

        Path(output_dir).mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime(datetime_format)
        device = device_id if device_id is not None else 'default'
        self._session_id = unique_stem(
            Path(output_dir), timestamp_format.format(ts=ts, device_id=device)
        )

    def _local_writer(self, stem: str, rate: int, device_name: str, device_id: Optional[int]) -> TakeWriter:
        meta = TakeMeta(stem=stem, session=stem, rate=rate, file_format=self._file_format)
        return TakeWriter(meta, self._output_dir, self._chunk_size)

    @property
    def session_id(self) -> str:
        """Timestamp session id used in filenames and queue messages."""
        return self._session_id

    def get_current_db_level(self) -> float:
        return self._current_db_level

    # ------------------------------------------------------------------ start / stop

    def start_recording(self) -> dict:
        """Open the device and start capturing."""
        with self._quiet():
            self._audio_interface = shared_pyaudio()
            device_name = "unknown"
            try:
                self._ensure_input_device()
                device_name = str(self._device_id)
                device_info = self._audio_interface.get_device_info_by_index(self._device_id)
                native = int(device_info.get('defaultSampleRate', self._rate))
                device_name = device_info.get('name', 'Unknown')
                # Record at the device's own rate; the buffer keeps its duration.
                if native != self._rate and self._rate:
                    self._chunk = max(1, round(self._chunk * native / self._rate))
                self._rate = native
                self.writer = self._make_writer(self._session_id, self._rate, device_name, self._device_id)
                self._last_audio = time.monotonic()
                self._open_stream()
            except OSError as exc:
                self._release_audio()
                if self.writer is not None:
                    self.writer.close()
                raise OSError(format_input_open_error(self._device_id, device_name, exc)) from exc
        return {
            'session_id': self._session_id,
            'device_name': device_name,
            'device_id': self._device_id,
            'sample_rate': self._rate,
            'output_dir': self._output_dir,
        }

    def stop_recording(self) -> None:
        """Close the device and finish the last chunk file."""
        self._release_audio()
        writer = self.writer
        if writer is None:
            return
        if self._lost:
            writer.silence(time.monotonic() - self._last_audio)
        if not writer.close():
            raise RuntimeError("the last chunk is still being written")
        logger.info('Microphone has been closed')

    def force_flush(self) -> bool:
        """Close the open chunk early. ``False`` when it is empty."""
        return self.writer is not None and self.writer.flush()

    # ------------------------------------------------------------------ watchdog

    def check(self) -> None:
        """Reopen the stream when audio stopped. Call it on the audio thread."""
        if not self._accepting:
            return
        now = time.monotonic()
        quiet = now - self._last_audio
        limit = max(STALL_S, 3 * self._chunk / self._rate)
        if not self._lost:
            if quiet < limit:
                return
            self._lost = True
            self._attempts = 0
            self._next_try = now
            reason = f"no audio for {quiet:.0f} s"
            logger.warning(f"recorder: microphone lost: {reason}")
            if self._on_lost is not None:
                self._on_lost(reason)
        if now < self._next_try:
            return
        self._next_try = now + _REOPEN_S[min(self._attempts, len(_REOPEN_S) - 1)]
        self._attempts += 1
        try:
            with self._quiet():
                self._close_stream()
                self._open_stream()
        except Exception as exc:
            logger.warning(f"recorder: reopening the microphone failed: {exc}")

    def _quiet(self):
        return nullcontext() if self._verbose else quiet_stderr()

    def _open_stream(self) -> None:
        self._accepting = True
        self._audio_stream = self._audio_interface.open(
            format=pyaudio.paInt16,
            channels=CHANNEL,
            rate=self._rate,
            input=True,
            input_device_index=self._device_id,
            frames_per_buffer=self._chunk,
            stream_callback=self._fill_buffer,
        )

    def _ensure_input_device(self) -> None:
        """Pick an openable input when the caller did not choose one.

        ``serve`` starts takes without a device id. PortAudio rejects
        ``get_device_info_by_index(None)``.
        """
        if self._device_id is not None:
            return
        audio = self._audio_interface
        with quiet_stderr():
            devices = RecordingEngine.list_devices(audio=audio)
            preferred = None
            try:
                default = audio.get_default_input_device_info()
                if default:
                    preferred = int(default["index"])
            except (OSError, TypeError, ValueError):
                preferred = None
            chosen = first_openable_input(devices, preferred, audio=audio)
        if chosen is None:
            raise OSError(
                "No input device could be opened. "
                "Check that PipeWire or PulseAudio is running."
            )
        self._device_id = chosen

    def _close_stream(self) -> None:
        stream, self._audio_stream = self._audio_stream, None
        if stream is None:
            return
        try:
            if stream.is_active():
                stream.stop_stream()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass

    def _release_audio(self) -> None:
        """Close this capture stream. The shared PyAudio instance stays up.

        Terminating PortAudio here segfaults when the next take starts, and
        when stop runs on a different thread from the one that opened it.
        """
        self._accepting = False
        self._close_stream()
        self._audio_interface = None

    def _fill_buffer(
        self,
        in_data: bytes,
        frame_count: int,
        time_info: object,
        status_flags: object,
    ) -> tuple:
        """PortAudio callback: meter the block and queue it for the writer."""
        if not self._accepting:
            return None, pyaudio.paComplete

        now = time.monotonic()
        if self._lost:
            gap, self._lost = now - self._last_audio, False
            logger.warning(f"recorder: microphone is back after {gap:.1f} s")
            if self.writer is not None:
                self.writer.silence(gap)
            if self._on_restored is not None:
                self._on_restored(gap)
        self._last_audio = now

        processed = apply_gain(in_data, self._gain_factor)
        self._current_db_level = calculate_db_level(processed, sample_width=2)
        samples = np.frombuffer(processed, dtype=np.int16)
        self.level_trace.push(peak_bins(samples, self._rate))
        if self.writer is not None:
            self.writer.put(samples)
        return None, pyaudio.paContinue
