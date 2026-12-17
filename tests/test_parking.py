"""Parking mode: the mic keeps listening while chunks transcribe in the background."""

import threading
from types import SimpleNamespace
import time
from typing import Optional

import numpy as np
import pytest

from pawn_assistant.commands.base import CommandContext
from pawn_assistant.config import Settings
from pawn_assistant.pipeline.asr import TranscriptResult
from pawn_assistant.pipeline.loop import State, WakeLoop

SR = 16_000
FRAME = 1280  # 80 ms
SPEECH = np.full(FRAME, 0.2, np.float32)
QUIET = np.zeros(FRAME, np.float32)


class _Capture:
    """Native take = every frame fed, so a gap would show as missing samples."""

    def __init__(self):
        self.take: list[np.ndarray] = []
        self.recording = False
        self.cuts: list[int] = []
        self.overruns = 0

    def feed(self, frame):
        if self.recording:
            self.take.append(frame)

    def cut_utt_record(self):
        audio = np.concatenate(self.take) if self.take else np.zeros(0, np.float32)
        self.take = []
        self.recording = True
        self.cuts.append(audio.size)
        return audio, SR

    def stop_utt_record(self):
        self.recording = False
        audio = np.concatenate(self.take) if self.take else np.zeros(0, np.float32)
        self.take = []
        return audio, SR

    def start_utt_record(self):
        self.take, self.recording = [], True

    def drain(self):
        pass


class _VAD:
    def prob(self, frame):
        return 0.9 if float(np.max(np.abs(frame))) > 0.1 else 0.0

    def reset(self):
        pass


class _Wake:
    def reset(self):
        pass


class _Owner:
    name = "talk"

    def __init__(self, release_after: Optional[int] = None):
        self.parked: list[str] = []
        self.parking_on = True
        self.release_after = release_after
        self.conversed: list[str] = []
        self.timeouts = 0

    def parking(self, ctx):
        return self.parking_on

    def on_parked(self, text, ctx):
        self.parked.append(text)
        if self.release_after is not None and len(self.parked) >= self.release_after:
            self.parking_on = False
            return " ".join(self.parked)
        return None

    def on_floor_timeout(self, ctx):
        self.timeouts += 1


class _Router:
    def __init__(self, owner):
        self.owner = owner
        self.handled: list[str] = []

    def floor_owner(self):
        return self.owner

    def drop_question(self):
        pass

    def handle_floor(self, text):
        self.handled.append(text)
        return SimpleNamespace(reply="", as_event=lambda: {"type": "event", "name": "command"})

    def awaiting_answer(self):
        return False


def _loop(owner, *, asr_delay=0.0):
    loop = WakeLoop.__new__(WakeLoop)
    loop.settings = Settings(head_trim_ms=0, post_wake_arm_ms=0, max_followup_turns=0)
    loop.capture = _Capture()
    loop.vad = _VAD()
    loop.wake = _Wake()
    loop.stream_asr = None
    loop._streaming = False
    loop.debug = None
    loop.harvest = None
    loop.events = []
    loop._emit_event = loop.events.append
    loop._lock = threading.Lock()
    loop._stop = threading.Event()
    loop._barge = threading.Event()
    loop._state = State.IDLE
    loop._asr_thread = None
    loop.ctx = CommandContext()
    loop.ctx.floor_listen_ms = 2000.0
    loop.router = _Router(owner)
    loop._lang = lambda: "it"
    loop._turn_language = lambda result: "it"
    calls = {"n": 0}

    def transcribe(audio, streamed):
        calls["n"] += 1
        time.sleep(asr_delay)
        return TranscriptResult(f"chunk{calls['n']}:{audio.size}", 100.0, 10.0), "fake"

    loop._transcribe = transcribe
    loop._run_command = lambda text: pytest.fail(f"parked text intent-routed: {text!r}")
    loop._say_sentences = lambda *a, **k: None
    loop.turns = loop.router.handled
    loop._follow_up_listen(beep=False)
    return loop


def _feed(loop, frames, n):
    for _ in range(n):
        loop.capture.feed(frames)
        loop._handle_frame(frames, 80.0)


def _settle(loop, timeout=2.0):
    end = time.monotonic() + timeout
    while loop._park_busy() and time.monotonic() < end:
        time.sleep(0.01)


def test_chunks_park_without_gaps_and_never_go_busy():
    owner = _Owner()
    loop = _loop(owner, asr_delay=0.05)
    states = []
    for burst in range(3):
        _feed(loop, SPEECH, 15)  # 1.2 s talking
        _feed(loop, QUIET, 22)   # ~1.8 s pause: ends the chunk
        states.append(loop._state)
    _settle(loop)
    assert len(owner.parked) == 3
    assert all(s in (State.LISTEN, State.HOLD) for s in states)
    assert loop.turns == []  # nothing routed while parking
    # Every fed sample landed in exactly one cut: no audio lost between chunks.
    fed = (15 + 22) * 3 * FRAME
    assert sum(loop.capture.cuts) + sum(f.size for f in loop.capture.take) == fed
    assert all(e.get("parked") for e in loop.events if e.get("name") == "transcript")


def test_pause_after_parking_hands_owner_the_timeout():
    owner = _Owner()
    loop = _loop(owner)
    _feed(loop, SPEECH, 10)
    _feed(loop, QUIET, 22)
    _settle(loop)
    _feed(loop, QUIET, 30)  # 2.4 s > floor_listen_ms
    assert owner.timeouts == 1
    assert loop._state == State.IDLE


def test_timeout_waits_for_chunks_still_transcribing():
    owner = _Owner()
    loop = _loop(owner, asr_delay=0.4)
    _feed(loop, SPEECH, 10)
    _feed(loop, QUIET, 22)
    _feed(loop, QUIET, 30)  # window over, but the chunk is still decoding
    assert owner.timeouts == 0
    _settle(loop)
    _feed(loop, QUIET, 1)
    assert owner.timeouts == 1
    assert len(owner.parked) == 1


def test_release_routes_the_whole_buffer_as_one_turn():
    owner = _Owner(release_after=2)
    loop = _loop(owner)
    _feed(loop, SPEECH, 10)
    _feed(loop, QUIET, 22)
    _feed(loop, SPEECH, 10)
    _feed(loop, QUIET, 22)
    _settle(loop)
    _feed(loop, QUIET, 1)  # audio thread notices the release
    loop._asr_thread.join(timeout=2.0)
    assert loop.turns == [" ".join(owner.parked)]
    assert len(owner.parked) == 2


def test_release_waits_for_speech_in_flight():
    owner = _Owner(release_after=1)
    loop = _loop(owner, asr_delay=0.2)
    _feed(loop, SPEECH, 10)
    _feed(loop, QUIET, 22)  # chunk 1 queued
    _feed(loop, SPEECH, 5)   # user carries on while it decodes
    time.sleep(0.3)          # chunk 1 lands → release pending
    _feed(loop, SPEECH, 5)
    assert loop.turns == []  # never cut someone off mid-sentence
    _feed(loop, QUIET, 22)   # this speech still goes to on_parked
    _settle(loop)
    _feed(loop, QUIET, 1)
    loop._asr_thread.join(timeout=2.0)
    assert len(owner.parked) == 2
    # The late chunk replaced the pending release: one turn with both.
    assert loop.turns == [owner.parked[0] + " " + owner.parked[1]]


def test_not_parking_keeps_the_normal_turn():
    owner = _Owner()
    owner.parking_on = False
    loop = _loop(owner)
    began = []
    loop._begin_transcribe = lambda: began.append(True)
    _feed(loop, SPEECH, 10)
    _feed(loop, QUIET, 22)
    assert began  # the ordinary turn path (stubbed here, so it fires each frame)
    assert owner.parked == []


def _talk_past_cap(loop, seconds):
    loop.settings.max_utterance_ms = 2000
    loop.settings.max_utterance_long_ms = 2000
    _feed(loop, SPEECH, int(seconds * 1000 / 80))


def test_talking_past_the_cap_is_one_turn_not_a_cut():
    owner = _Owner()
    owner.parking_on = False  # an ordinary conversation, not listen mode
    loop = _loop(owner, asr_delay=0.05)
    # The joined text is routed like any utterance: the router's length gate
    # makes it conversation content.
    loop._run_command = loop.turns.append
    began = []
    loop._begin_transcribe = lambda: began.append(True)
    _talk_past_cap(loop, 6.5)  # three caps' worth and then some
    assert began == [] and loop.turns == []
    assert loop._state in (State.LISTEN, State.HOLD)  # mic never went busy
    quiet = 0
    while loop._state in (State.LISTEN, State.HOLD) and quiet < 40:  # the pause that ends it
        _feed(loop, QUIET, 1)
        quiet += 1
    assert 20 <= quiet <= 22  # ~1.6 s, not a fresh pause after each cut
    loop._asr_thread.join(timeout=3.0)
    assert len(loop.turns) == 1
    pieces = loop.turns[0].split()
    assert len(pieces) == 4  # 3 cap cuts + the tail, joined in order
    assert [p.split(":")[0] for p in pieces] == ["chunk1", "chunk2", "chunk3", "chunk4"]
    fed = (int(6.5 * 1000 / 80) + quiet) * FRAME
    assert sum(loop.capture.cuts) == fed  # nothing lost across the cuts
    assert owner.parked == []


def test_overflow_without_a_conversation_is_an_ordinary_command():
    loop = _loop(None)
    loop._followup = False
    ran = []
    loop._run_command = lambda text: ran.append(text)
    _talk_past_cap(loop, 4.5)
    _feed(loop, QUIET, 22)
    loop._asr_thread.join(timeout=3.0)
    assert len(ran) == 1 and len(ran[0].split()) == 3


def test_short_blip_then_silence_does_not_hold_until_the_cap():
    # A click or breath latches "speech" but is under min_speech_ms: the pause
    # after it must not wait for the 30 s cap — the listen window applies.
    owner = _Owner()
    loop = _loop(owner)
    assert loop.settings.min_speech_ms > 4 * 80
    _feed(loop, SPEECH, 4)  # 320 ms blip
    assert loop._heard_speech
    _feed(loop, QUIET, 30)  # 2.4 s of silence (window is 2 s)
    _settle(loop)
    assert owner.timeouts == 1
    assert owner.parked == []  # nothing transcribed from the blip
