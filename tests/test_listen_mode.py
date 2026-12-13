"""Listen mode (mute while recording + HUD override), HUD stop, typed prompts — no audio."""

import queue
import threading
from types import SimpleNamespace

import numpy as np

from pawn_assistant.config import Settings
from pawn_assistant.pipeline.loop import State, WakeLoop

FRAME = np.zeros(1280, dtype=np.float32)


class _Wake:
    def __init__(self, scores=()):
        self.scores = list(scores)
        self.fed = 0

    def score(self, frame):
        self.fed += 1
        return self.scores.pop(0) if self.scores else 0.0

    def reset(self):
        pass


class _Aec:
    active = True


class _Capture:
    def stop_utt_record(self):
        pass


def _loop(state=State.IDLE, **settings):
    loop = WakeLoop.__new__(WakeLoop)  # skip audio/model setup
    loop.settings = Settings(**{"wake_threshold": 0.5, "barge_in_arm_ms": 0, **settings})
    loop.aec = _Aec()
    loop.wake = _Wake()
    loop.debug = None
    loop.harvest = None
    loop.events = []
    loop._emit_event = loop.events.append
    loop._state = state
    loop._set_state = lambda s: setattr(loop, "_state", s)
    loop._barge = threading.Event()
    loop._barge_hits = 0
    loop._speak_since = None
    loop._wake_score = 0.0
    loop._wake_mute_until = 0.0
    loop._next_status = 1.0
    loop._stop = threading.Event()
    loop._followup = False
    loop._heard_speech = False
    loop._asr_thread = None
    loop._typed = queue.Queue(maxsize=4)
    loop.capture = _Capture()
    loop.ctx = SimpleNamespace(floor=None, lang="it")
    loop.tts = None
    loop.router = object()
    idle = []
    loop._return_to_idle = lambda **_kw: (idle.append(True), setattr(loop, "_state", State.IDLE))
    loop.idled = idle
    return loop


# ------------------------------------------------------------ listen mode


def test_manual_take_auto_mutes_and_unmutes():
    loop = _loop()
    assert not loop.wake_paused and loop.wake_pause_reason is None
    loop.set_recording(True, False)
    assert loop.wake_paused and loop.wake_pause_reason == "recording"
    assert loop._next_status == 0.0  # clients told on the next tick
    loop.set_recording(False, False)
    assert not loop.wake_paused


def test_override_both_ways_and_reset_on_take_change():
    loop = _loop()
    loop.set_recording(True)
    loop.set_wake_paused(False)  # listen during the take
    assert not loop.wake_paused and loop.wake_override is False
    loop.set_recording(False)  # take over: back to auto (listening)
    assert loop.wake_override is None and not loop.wake_paused

    loop.set_wake_paused(True)  # forced pause, no take
    assert loop.wake_pause_reason == "user"
    loop.set_recording(True)  # a new take keeps the user pause
    assert loop.wake_override is True and loop.wake_pause_reason == "user"
    loop.set_recording(False)  # ...and it survives the take's end
    assert loop.wake_override is True and loop.wake_paused
    loop.set_recording(True)
    loop.set_wake_paused(None)
    assert loop.wake_pause_reason == "recording"


def test_ambient_capture_only_mutes_in_manual_plus_ambient():
    loop = _loop()
    loop.set_recording(False, True)
    assert not loop.wake_paused
    loop = _loop(mute_while_recording="manual+ambient")
    loop.set_recording(False, True)
    assert loop.wake_pause_reason == "recording"


def test_off_never_mutes_and_ambient_flaps_keep_override():
    loop = _loop(mute_while_recording="off")
    loop.set_recording(True, True)
    assert not loop.wake_paused
    loop = _loop()
    loop.set_wake_paused(True)
    loop.set_recording(False, True)  # ambient capture does not matter in "manual"
    assert loop.wake_override is True


def test_paused_wake_word_is_not_scored_in_idle():
    loop = _loop()
    loop.set_recording(True)
    loop._end_barge_window = lambda: None
    loop._handle_frame(FRAME, 80.0)
    assert loop.wake.fed == 0


def test_paused_skips_barge_in_scoring_while_speaking():
    loop = _loop(state=State.SPEAK, barge_in_require_aec=False)
    loop.wake = _Wake([0.99, 0.99])
    loop.set_recording(True)
    loop._handle_frame(FRAME, 80.0)
    loop._handle_frame(FRAME, 80.0)
    assert not loop._barge.is_set() and loop.wake.fed == 0


def test_status_payload_carries_listen_mode():
    loop = _loop()
    loop.set_recording(True)
    snap = {k: getattr(loop, k) for k in ("wake_paused", "wake_pause_reason", "wake_override", "recording_active")}
    assert snap == {"wake_paused": True, "wake_pause_reason": "recording", "wake_override": None, "recording_active": True}


# ------------------------------------------------------------ stop speaking


def test_stop_speaking_cuts_reply_and_ends_idle_without_relisten():
    loop = _loop(state=State.SPEAK)
    loop.ctx.floor = "pawn"
    spoken = []
    real_say = WakeLoop._say

    def _say(self, text, **kw):
        spoken.append(text)
        loop.stop_speaking()  # HUD button during the first sentence
        return real_say(self, text, **kw)

    loop._say = _say.__get__(loop)
    loop._say_sentences("Prima frase. Seconda frase. Terza.")
    assert spoken == ["Prima frase."]
    assert any(e.get("name") == "hushed" for e in loop.events)

    relisten = []
    loop._barge_listen = lambda: relisten.append(True)
    loop._follow_up_listen = lambda: relisten.append(True)
    loop._after_turn()
    assert relisten == [] and loop.idled == [True]
    assert loop.ctx.floor is None  # conversation over
    assert not loop._barge.is_set() and not loop._hush


def test_stop_speaking_is_noop_when_idle():
    loop = _loop()
    assert loop.stop_speaking() is False
    assert not loop._barge.is_set()


# ------------------------------------------------------------ typed prompts


def _run_typed(loop, text):
    commands = []
    loop._run_command = lambda t: (commands.append(t), loop._say("ok", lang="it"))
    loop._reset_turn = lambda **_kw: None
    assert loop.submit_text(text)
    loop._maybe_run_typed()
    loop._asr_thread.join(2)
    return commands


def test_typed_prompt_runs_router_and_goes_idle():
    loop = _loop()
    loop._follow_up_listen = lambda: (_ for _ in ()).throw(AssertionError("mic opened"))
    loop.ctx.floor = "pawn"  # even with a floor holder the mic stays shut
    assert _run_typed(loop, "che ore sono") == ["che ore sono"]
    transcript = next(e for e in loop.events if e.get("name") == "transcript")
    assert transcript["source"] == "typed" and transcript["text"] == "che ore sono"
    assert loop.idled == [True]


def test_typed_prompt_is_silent_while_recording():
    loop = _loop()
    synth = []
    loop.tts = SimpleNamespace(synthesize=lambda *a: synth.append(a))
    loop.set_recording(True)
    _run_typed(loop, "nota: comprare il latte")
    reply = next(e for e in loop.events if e.get("name") == "reply")
    assert reply["silent"] is True and synth == []


def test_typed_prompt_rejected_when_busy():
    loop = _loop(state=State.THINK)
    assert loop.submit_text("ciao") is False
    loop = _loop()
    loop.router = None
    assert loop.submit_text("ciao") is False
    assert _loop().submit_text("   ") is False


def test_recorder_reports_take_and_ambient_capture():
    from pawn_assistant.commands.builtin.recorder import RecorderCommand

    calls = []
    cmd = RecorderCommand.__new__(RecorderCommand)
    cmd.ctx = SimpleNamespace(set_recording=lambda m, a: calls.append((m, a)))
    cmd._on_change({"recording": False, "ambient": {"current": {"id": "c1", "closed": False}}}, [])
    cmd._on_change({"recording": False, "ambient": {"current": {"id": "c1", "closed": True}}}, [])
    cmd._on_change({"reachable": False, "recording": False}, [])
    assert calls == [(False, True), (False, False), (False, False)]
