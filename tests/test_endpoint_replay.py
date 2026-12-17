"""Endpointing on real recordings (debug captures, 2026-12-14/17) and its rules.

The WAVs in tests/fixtures/audio are what the mic really heard when turns went
wrong; they run through the real loop and the real Silero VAD
(``pipeline/replay.py``, also ``pawn-assistant replay``).
"""

import dataclasses
from pathlib import Path

import numpy as np
import pytest

from pawn_assistant.config import Settings
from pawn_assistant.pipeline.level import LevelTracker, normalize_peak
from pawn_assistant.pipeline.replay import pad_with_room, read_wav, replay

AUDIO = Path(__file__).parent / "fixtures" / "audio"
SR = 16_000
FRAME = 1280


def _wav(name):
    return read_wav(AUDIO / name)


def _ends(utt, wake, **kw):
    return replay(pad_with_room(_wav(utt), 3.0), wake_audio=_wav(wake), **kw)


# ------------------------------------------------------------ real recordings


def test_quiet_laptop_mic_reminder_is_one_turn_with_all_its_words():
    # 00:30:48 — "ricordami di cambiare Windows 11 con Windows 7, Windows
    # Server con Windows 8", peak 0.04: Silero scored most of it under 0.45.
    ends = _ends("laptop_reminder_utt.wav", "laptop_reminder_wake.wav")
    first = ends[0]
    assert first.end == "silence"
    assert first.at_s >= 7.4  # not before the last word (~7.3 s)
    assert first.info["voice_ms"] >= 5000  # was ~3200 without normalisation
    assert first.info["gain_db"] >= 12


def test_without_normalisation_the_same_voice_is_half_silence():
    raw = dataclasses.replace(Settings(), vad_normalize=False, vad_neg_threshold=0.45)
    ends = _ends("laptop_reminder_utt.wav", "laptop_reminder_wake.wav", settings=raw)
    assert ends[0].info["voice_ms"] < 4000  # why the turns were cut / never ended


def test_followup_with_little_voice_ends_on_the_pause_not_the_cap():
    # 00:31:18 — 2.5 s of speech then silence: held 27 s before (min_speech gate).
    ends = _ends(
        "laptop_followup_park.wav",
        "laptop_reminder_wake.wav",
        followup=True,
        floor=True,
        listen_ms=2500,
    )
    assert ends[0].end == "silence"
    assert ends[0].at_s < 6.0


def test_short_question_on_the_jabra_ends_in_seconds():
    # 23:59:53 — "che ore sono" in the first second, then the mic stayed open
    # 20 s until it was repeated.
    ends = _ends("jabra_time_utt.wav", "jabra_time_wake.wav", floor=True)
    assert ends[0].end == "silence"
    assert ends[0].at_s < 3.5


def test_ordinary_note_command_unchanged():
    ends = _ends("laptop_note_utt.wav", "laptop_note_wake.wav")
    assert ends[0].end == "silence"
    assert 5.0 <= ends[0].at_s <= 7.0


# ------------------------------------------------------------ rules (fake VAD)


class _AmpVAD:
    """prob from amplitude: 0.9 loud, 0.3 soft (only the hysteresis keeps it), 0 quiet."""

    def prob(self, frame):
        peak = float(np.max(np.abs(frame)))
        return 0.9 if peak > 0.1 else (0.3 if peak > 0.02 else 0.0)

    def reset(self):
        pass


def _tone(amp, seconds):
    n = int(seconds * SR) // FRAME * FRAME
    return np.full(n, amp, np.float32)


def _settings(**kw):
    return dataclasses.replace(Settings(), vad_normalize=False, **kw)


def test_soft_syllables_inside_speech_are_not_a_pause():
    audio = np.concatenate([_tone(0.2, 1.0), _tone(0.05, 2.0), _tone(0.2, 1.0), _tone(0.0, 3.0)])
    ends = replay(audio, vad=_AmpVAD(), settings=_settings())
    assert ends[0].end == "silence" and ends[0].at_s >= 4.0  # one turn


def test_soft_syllables_count_as_pause_without_hysteresis():
    audio = np.concatenate([_tone(0.2, 1.0), _tone(0.05, 2.0), _tone(0.2, 1.0), _tone(0.0, 3.0)])
    ends = replay(audio, vad=_AmpVAD(), settings=_settings(vad_neg_threshold=0.45))
    assert ends[0].at_s < 2.5  # cut in the soft stretch: the old behaviour


def test_blip_then_silence_keeps_listening_and_the_window_goes_to_asr():
    # A 320 ms click (quiet in dBFS terms: no "loud" frames), then nothing.
    audio = np.concatenate([_tone(0.0, 0.4), _tone(0.15, 0.32), _tone(0.0, 9.0)])
    settings = _settings(energy_speech_db=-6.0)
    ends = replay(audio, vad=_AmpVAD(), settings=settings, continue_after_end=False)
    assert [e.end for e in ends] == ["window"]
    assert ends[0].info["blips"] == 1
    assert ends[0].at_s == pytest.approx(settings.speech_wait_ms / 1000.0, abs=0.1)


class _DeafVAD:
    def prob(self, frame):
        return 0.0

    def reset(self):
        pass


def test_loud_speech_the_vad_misses_still_ends_on_the_pause():
    # Jabra 23:59: Silero scored a spoken phrase ~0. It latches on energy and
    # used to hold the mic to the cap (no "voice" ms); now loud frames count.
    audio = np.concatenate([_tone(0.0, 0.4), _tone(0.15, 1.0), _tone(0.0, 3.0)])
    ends = replay(audio, vad=_DeafVAD(), settings=_settings(energy_speech_db=-20.0))
    assert ends[0].end == "silence" and ends[0].at_s < 2.5
    assert ends[0].info["voice_ms"] < 400 <= ends[0].info["loud_ms"]  # only the latch frame is "voice"


def test_nothing_at_all_is_still_no_speech():
    ends = replay(_tone(0.0, 9.0), vad=_AmpVAD(), settings=_settings())
    assert [e.end for e in ends] == ["no_speech"]


# ------------------------------------------------------------ level tracker


def test_level_learns_the_wake_word_not_a_single_click():
    level = LevelTracker(max_gain_db=24)
    for peak in [0.002] * 10 + [0.04, 0.05, 0.9]:  # wake word ~0.05, one pop
        level.observe_idle(np.full(FRAME, peak, np.float32))
    level.on_wake()
    assert level.speech_peak == pytest.approx(0.05)
    assert level.gain == pytest.approx(10.0)


def test_level_gain_is_capped_and_never_attenuates():
    level = LevelTracker(max_gain_db=12)
    level.observe_speech(np.full(FRAME, 0.01, np.float32))
    assert level.gain == pytest.approx(10 ** (12 / 20))
    level.observe_speech(np.full(FRAME, 0.95, np.float32))
    for _ in range(50):
        level.observe_speech(np.full(FRAME, 0.95, np.float32))
    assert level.gain == 1.0


def test_level_ignores_room_noise_and_can_be_off():
    level = LevelTracker()
    level.observe_speech(np.full(FRAME, 0.001, np.float32))
    assert level.speech_peak is None and level.gain == 1.0
    off = LevelTracker(enabled=False)
    off.observe_speech(np.full(FRAME, 0.01, np.float32))
    assert off.gain == 1.0


def test_normalize_peak_lifts_quiet_audio_only():
    quiet = np.full(100, 0.05, np.float32)
    assert float(np.max(normalize_peak(quiet))) == pytest.approx(0.5)
    loud = np.full(100, 0.8, np.float32)
    assert normalize_peak(loud) is loud
