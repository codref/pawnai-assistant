"""PulseAudio / PipeWire capture that notices when the audio stops.

:class:`PulseSource` runs ``parec`` on its own thread. If the process ends or
delivers nothing for ``stall_s`` seconds, the source is *lost*: ``on_lost``
fires, and it reconnects with a growing delay until audio is back
(``on_restored`` gets the length of the gap).
"""

from __future__ import annotations

import os
import select
import subprocess
import threading
import time
from typing import Any, Callable, Optional

import numpy as np
from loguru import logger

STALL_S = 3.0
FIRST_AUDIO_S = 1.5
RETRY_S = (0.5, 1.0, 2.0, 5.0)


class SourceLost(RuntimeError):
    """The capture process ended or went quiet."""


def parec_command(device: str, rate: int, latency_ms: int = 50) -> list:
    return [
        "parec", f"--device={device}", "--format=s16le", f"--rate={rate}",
        "--channels=1", f"--latency-msec={latency_ms}",
    ]


def read_exact(proc: Any, nbytes: int, stall_s: float) -> bytes:
    """*nbytes* from *proc*'s stdout; fewer only at its end. Raises when it stalls."""
    fd = proc.stdout.fileno()
    data = b""
    deadline = time.monotonic() + stall_s
    while len(data) < nbytes:
        left = deadline - time.monotonic()
        if left <= 0:
            raise SourceLost(f"no audio for {stall_s:.0f} s")
        if not select.select([fd], [], [], left)[0]:
            continue
        piece = os.read(fd, nbytes - len(data))
        if not piece:
            return data
        data += piece
        deadline = time.monotonic() + stall_s
    return data


class PulseSource:
    def __init__(
        self,
        device: str,
        rate: int,
        on_audio: Callable[[np.ndarray], None],
        *,
        on_lost: Optional[Callable[[str], None]] = None,
        on_restored: Optional[Callable[[float], None]] = None,
        before_reconnect: Optional[Callable[[], None]] = None,
        block_s: float = 0.1,
        stall_s: float = STALL_S,
        retry_s: tuple = RETRY_S,
    ) -> None:
        self.device = device
        self.rate = rate
        self._on_audio = on_audio
        self._on_lost = on_lost
        self._on_restored = on_restored
        self._before_reconnect = before_reconnect
        self._block = max(2, int(rate * block_s)) * 2
        self._stall_s = stall_s
        self._retry_s = retry_s
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._first = threading.Event()  # first audio, or the first failure
        self._error = ""
        self._last_audio = 0.0
        self._lost = False
        self._starting = True

    def start(self) -> None:
        """Open the source. Raises :class:`OSError` when it cannot be recorded."""
        self._last_audio = time.monotonic()
        self._spawn()
        self._thread = threading.Thread(target=self._run, name="parec-capture", daemon=True)
        self._thread.start()
        self._first.wait(FIRST_AUDIO_S)
        self._starting = False
        if self._lost:
            message = self._error
            self.stop()
            raise OSError(f"Cannot record from {self.device}: {message}")

    def stop(self) -> None:
        self._stop.set()
        self._kill()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)

    def gap_s(self) -> float:
        """Seconds without audio so far (0 while the source is fine)."""
        return time.monotonic() - self._last_audio if self._lost else 0.0

    # ------------------------------------------------------------------ thread

    def _spawn(self) -> None:
        try:
            self._proc = subprocess.Popen(
                parec_command(self.device, self.rate), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise FileNotFoundError("parec not found — install pulseaudio-utils") from exc

    def _kill(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()

    def _run(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            try:
                if self._proc is None:
                    if self._before_reconnect is not None:
                        self._before_reconnect()
                    self._spawn()
                self._pump()
                return  # stopped
            except Exception as exc:  # noqa: BLE001
                if self._stop.is_set():
                    return
                attempt = 0 if not self._lost else attempt + 1
                self._note_lost(str(exc))
            self._kill()
            self._close_pipes()
            self._stop.wait(self._retry_s[min(attempt, len(self._retry_s) - 1)])

    def _pump(self) -> None:
        proc = self._proc
        assert proc is not None
        while not self._stop.is_set():
            data = read_exact(proc, self._block, self._stall_s)
            usable = len(data) - len(data) % 2
            if usable:
                if self._lost:
                    self._note_restored()
                self._last_audio = time.monotonic()
                self._first.set()
                self._on_audio(np.frombuffer(data[:usable], dtype=np.int16))
            if len(data) < self._block:
                raise SourceLost(self._exit_reason(proc))

    def _exit_reason(self, proc: Any) -> str:
        try:
            _out, err = proc.communicate(timeout=1)
        except Exception:  # noqa: BLE001
            err = b""
        text = (err or b"").decode("utf-8", "replace").strip()
        return text.splitlines()[-1] if text else "the capture process ended"

    def _close_pipes(self) -> None:
        proc, self._proc = self._proc, None
        for pipe in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass

    def _note_lost(self, reason: str) -> None:
        self._error = reason
        if self._lost:
            return
        self._lost = True
        self._first.set()
        logger.warning(f"recorder: lost {self.device}: {reason}")
        if not self._starting and self._on_lost is not None:
            self._on_lost(reason)

    def _note_restored(self) -> None:
        gap = time.monotonic() - self._last_audio
        self._lost = False
        self._error = ""
        logger.warning(f"recorder: {self.device} is back after {gap:.1f} s")
        if self._on_restored is not None:
            self._on_restored(gap)
