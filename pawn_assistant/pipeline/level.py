"""Speech-level normalisation for the VAD (and a peak normaliser for ASR).

Silero scores a quiet voice (laptop mic, peak ~0.04) at 0.2–0.45: below the
speech threshold, so words count as silence and turns are cut mid-phrase, or
never counted at all and the turn waits for the length cap. Scaled to a normal
level, the same audio scores 0.9+ (replayed from debug captures, 2026-12-17).

``LevelTracker`` learns how loud *your voice* is on this mic — from the wake
word, then from latched speech — and gives the VAD the frame at about −6 dBFS.
Gain only goes up (never below 1×) and is capped, and it only learns from
speech, so silence stays silence: room noise is not what sets it.
The energy fallback and the saved captures stay raw; ASR input is scaled
separately, a whole utterance at a time (``normalize_peak``, asr.normalize).
"""

from __future__ import annotations

import collections

import numpy as np

TARGET_PEAK = 0.5  # −6 dBFS
# Below this a "speech peak" is noise the wake model happened to like.
MIN_SPEECH_PEAK = 0.004


def db_to_gain(db: float) -> float:
    return float(10.0 ** (db / 20.0))


class LevelTracker:
    """Per-mic speech level → gain applied to VAD input."""

    def __init__(self, max_gain_db: float = 24.0, enabled: bool = True) -> None:
        self.enabled = enabled
        self.max_gain = max(1.0, db_to_gain(max_gain_db))
        self.speech_peak: float | None = None  # learned voice level (raw)
        # Recent raw frame peaks while idle: the wake word is in there.
        self._recent: collections.deque[float] = collections.deque(maxlen=16)  # ~1.3 s

    @property
    def gain(self) -> float:
        if not self.enabled or not self.speech_peak:
            return 1.0
        return float(min(self.max_gain, max(1.0, TARGET_PEAK / self.speech_peak)))

    @property
    def gain_db(self) -> float:
        return round(20.0 * float(np.log10(self.gain)), 1)

    def apply(self, frame: np.ndarray) -> np.ndarray:
        g = self.gain
        if g == 1.0:
            return frame
        return np.clip(frame * g, -1.0, 1.0)

    def observe_idle(self, frame: np.ndarray) -> None:
        """IDLE/STIR frames: keep the last second of peaks for :meth:`on_wake`."""
        if frame.size:
            self._recent.append(float(np.max(np.abs(frame))))

    def on_wake(self) -> None:
        """The wake word was just said: its loudest frames are your voice level."""
        if not self._recent:
            return
        peaks = sorted(self._recent, reverse=True)
        # Second loudest: one click or pop must not set the level.
        peak = peaks[1] if len(peaks) > 1 else peaks[0]
        self._recent.clear()
        if peak < MIN_SPEECH_PEAK:
            return
        if self.speech_peak is None:
            self.speech_peak = peak
        else:
            self.speech_peak = 0.5 * self.speech_peak + 0.5 * peak

    def observe_speech(self, raw_frame: np.ndarray) -> None:
        """A latched speech frame (raw samples): track the voice level slowly."""
        if not raw_frame.size:
            return
        peak = float(np.max(np.abs(raw_frame)))
        if peak < MIN_SPEECH_PEAK:
            return
        if self.speech_peak is None:
            self.speech_peak = peak
            return
        # Louder: follow within a few frames. Quieter: drift down slowly, since
        # syllable tails and soft consonants are quieter than the voice.
        alpha = 0.2 if peak > self.speech_peak else 0.02
        self.speech_peak += alpha * (peak - self.speech_peak)


def normalize_peak(audio: np.ndarray, max_gain_db: float = 24.0, target: float = TARGET_PEAK) -> np.ndarray:
    """Scale a whole utterance so its peak sits at ``target`` (gain ≥ 1, capped)."""
    if audio.size == 0:
        return audio
    peak = float(np.max(np.abs(audio)))
    if peak <= 1e-6:
        return audio
    gain = min(db_to_gain(max_gain_db), target / peak)
    if gain <= 1.0:
        return audio
    return (audio * gain).astype(np.float32, copy=False)
