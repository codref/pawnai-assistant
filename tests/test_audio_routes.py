"""Mic + speaker combos guessed from ``pactl -f json`` and the loop's route switch — no audio."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from pawn_assistant.audio import routes as routes_mod
from pawn_assistant.audio import routing
from pawn_assistant.audio.aec import AECSettings
from pawn_assistant.audio.routes import AudioRoute, guess_routes
from pawn_assistant.config import Settings
from pawn_assistant.pipeline import loop as loop_mod
from pawn_assistant.pipeline.loop import State, WakeLoop

FIX = Path(__file__).parent / "fixtures" / "pactl"
JABRA = "usb-QTIL_Jabra_Speak2_55_MS_6CFBED93FE68-00"


def _office():
    return (
        json.loads((FIX / "office_sinks.json").read_text()),
        json.loads((FIX / "office_sources.json").read_text()),
    )


def _node(name, desc, card, bus="usb", channels="2", **props):
    return {
        "name": name,
        "description": desc,
        "properties": {
            "device.name": f"alsa_card.{card}",
            "device.bus": bus,
            "alsa.card": "3",
            "device.description": desc.rsplit(" ", 1)[0],
            "audio.channels": channels,
            **props,
        },
    }


def test_office_hardware_pairs_by_card():
    sinks, sources = _office()
    found = guess_routes(sinks, sources)
    assert [r.id for r in found] == [JABRA, "pci-0000_00_1f.3"]
    jabra, builtin = found
    assert jabra.kind == "speakerphone" and jabra.label == "Jabra Speak2 55 MS"
    assert jabra.sink.startswith("alsa_output.usb-QTIL_Jabra")
    assert jabra.source.startswith("alsa_input.usb-QTIL_Jabra")
    assert builtin.kind == "builtin" and builtin.source == "alsa_input.pci-0000_00_1f.3.analog-stereo"
    # combined_io (recorder null-sink) and every monitor are not hardware.
    names = {r.sink for r in found} | {r.source for r in found}
    assert not any("combined_io" in n or n.endswith(".monitor") for n in names)


def test_usb_headset_is_guessed_and_listed_before_builtin():
    sinks, sources = _office()
    card = "usb-Logitech_USB_Headset_H390-00"
    sinks.append(_node(f"alsa_output.{card}.analog-stereo", "Logitech USB Headset Analog Stereo", card))
    sources.append(_node(f"alsa_input.{card}.mono-fallback", "Logitech USB Headset Mono", card, channels="1"))
    found = guess_routes(sinks, sources)
    assert [r.kind for r in found] == ["speakerphone", "headset", "builtin"]
    assert found[1].id == card and found[1].label == "Logitech USB Headset"


def test_unknown_usb_card_with_mono_mic_counts_as_headset():
    card = "usb-C-Media_Electronics_Inc._USB_Audio_Device-00"
    sinks = [_node(f"alsa_output.{card}.analog-stereo", "USB Audio Device Analog Stereo", card)]
    sources = [_node(f"alsa_input.{card}.mono-fallback", "USB Audio Device Mono", card, channels="1")]
    assert guess_routes(sinks, sources)[0].kind == "headset"


def test_card_without_mic_and_own_aec_nodes_are_skipped():
    sinks, sources = _office()
    sinks.append(_node("alsa_output.usb-Some_DAC-00.analog-stereo", "Some DAC Analog Stereo", "usb-Some_DAC-00"))
    sinks.append({"name": "pawn_ec_sink", "description": "x", "properties": {"device.name": "x"}})
    sources.append({"name": "pawn_ec_source", "description": "x", "properties": {"device.name": "x"}})
    found = guess_routes(sinks, sources, exclude=("pawn_ec_sink", "pawn_ec_source"))
    assert len(found) == 2


# --------------------------------------------------------------------- loop switch


class _Capture:
    instances: list = []

    def __init__(self, sample_rate, frame_samples, device):
        self.device = device
        self.started = self.stopped = 0
        self.device_info = SimpleNamespace(name=str(device))
        _Capture.instances.append(self)

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


class _Gain:
    backend = "software"

    def __init__(self, capture, control=None):
        self.capture = capture

    def set(self, value):
        pass

    def state(self):
        return {}


class _Registry:
    def __init__(self, saved=None):
        self.data = {} if saved is None else {"audio_route": saved}

    def state_get(self, command, key, default=None):
        return self.data.get(key, default)

    def state_set(self, command, key, value):
        self.data[key] = value


@pytest.fixture
def loop(monkeypatch):
    sinks, sources = _office()
    monkeypatch.setattr(loop_mod, "list_routes", lambda exclude=(): guess_routes(sinks, sources, exclude))
    monkeypatch.setattr(loop_mod, "AudioCapture", _Capture)
    monkeypatch.setattr(loop_mod, "InputGain", _Gain)
    monkeypatch.delenv("PULSE_SOURCE", raising=False)
    _Capture.instances = []
    wl = WakeLoop.__new__(WakeLoop)
    wl.settings = Settings(device=None)
    wl.aec_cfg = AECSettings()
    wl.aec = None
    wl._aec_masters = (None, None)
    wl._env_pulse_source = None
    wl._audio_route = "auto"
    wl._routes = []
    wl._route_request = None
    wl._route_error = ""
    wl._thread = None
    wl._state = State.IDLE
    wl._set_state = lambda s: setattr(wl, "_state", s)
    wl.events = []
    wl._emit_event = wl.events.append
    wl.commands = _Registry()
    wl.capture = _Capture(16000, 1280, None)
    wl.wake = SimpleNamespace(reset=lambda: None)
    yield wl
    routing.set_output_sink(None)


def test_switch_moves_only_pawn_and_persists(loop):
    assert loop.set_audio_route(JABRA) is True
    assert os.environ["PULSE_SOURCE"].startswith("alsa_input.usb-QTIL_Jabra")
    assert routing.output_sink().startswith("alsa_output.usb-QTIL_Jabra")
    assert loop.capture.device == "pulse"
    assert loop.commands.data["audio_route"] == JABRA
    state = loop.events[-1]
    assert state["type"] == "audio_route" and state["current"] == JABRA and len(state["routes"]) == 2

    assert loop.set_audio_route("auto") is True
    assert "PULSE_SOURCE" not in os.environ and routing.output_sink() is None
    assert loop.capture.device is None  # back to audio.device from the config


def test_unknown_route_is_refused(loop):
    assert loop.set_audio_route("usb-Not_Plugged-00") is False
    assert loop.events == [] and loop._audio_route == "auto"


def test_live_request_waits_for_idle_then_reopens_capture(loop):
    loop._thread = SimpleNamespace(is_alive=lambda: True)
    loop._state = State.SPEAK
    old = loop.capture
    loop._apply_startup_gain = lambda: None
    assert loop.set_audio_route(JABRA) is True
    assert loop.events[-1]["pending"] == JABRA
    loop._maybe_apply_route()
    assert loop.capture is old  # mid-turn: untouched
    loop._state = State.IDLE
    loop._maybe_apply_route()
    assert old.stopped == 1 and loop.capture is not old and loop.capture.started == 1
    assert loop._route_request is None and loop.events[-1]["current"] == JABRA


def test_saved_route_restored_at_start_when_plugged(loop):
    loop.commands = _Registry(saved=JABRA)
    loop._restore_audio_route()
    assert loop._audio_route == JABRA and routing.output_sink().startswith("alsa_output.usb-QTIL_Jabra")
    loop.commands = _Registry(saved="usb-Gone-00")
    loop._audio_route = "auto"
    routing.set_output_sink(None)
    loop._restore_audio_route()
    assert loop._audio_route == "auto" and routing.output_sink() is None


def test_routes_module_exports():
    assert isinstance(guess_routes([], []), list)
    assert routes_mod.find_route([AudioRoute("a", "A", "other", "s", "o")], "a").label == "A"
