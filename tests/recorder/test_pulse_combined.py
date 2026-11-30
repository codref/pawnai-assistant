"""combined_io sink management against a fake pactl (no audio server needed)."""

from __future__ import annotations

import pytest

from pawnai_recorder.core import pulse_combined as pc


class FakePulse:
    """Just enough of ``pactl`` state: sinks, sources, modules."""

    def __init__(self) -> None:
        self.sinks = ["alsa_output.analog-stereo"]
        self.sources = ["alsa_output.analog-stereo.monitor", "alsa_input.analog-stereo"]
        self.modules: list[tuple[str, str, str]] = [("1", "module-suspend-on-idle", "")]
        self.next_id = 10
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str) -> str:
        self.calls.append(args)
        if args[:2] == ("list", "short"):
            kind = args[2]
            if kind == "sinks":
                return "".join(f"{i}\t{n}\tmodule\ts16le\tIDLE\n" for i, n in enumerate(self.sinks))
            if kind == "sources":
                return "".join(f"{i}\t{n}\tmodule\ts16le\tIDLE\n" for i, n in enumerate(self.sources))
            return "".join(f"{m}\t{n}\t{a}\t\n" for m, n, a in self.modules)
        if args[0] == "load-module":
            name, rest = args[1], " ".join(args[2:])
            mid = str(self.next_id)
            self.next_id += 1
            self.modules.append((mid, name, rest))
            if name == "module-null-sink":
                self.sinks.append(pc.SINK)
                self.sources.append(pc.MONITOR)
            return f"{mid}\n"
        if args[0] == "unload-module":
            gone = [m for m in self.modules if m[0] == args[1]]
            self.modules = [m for m in self.modules if m[0] != args[1]]
            if gone and gone[0][1] == "module-null-sink":
                self.sinks.remove(pc.SINK)
                self.sources.remove(pc.MONITOR)
            return ""
        return ""

    def loads(self) -> list[tuple[str, ...]]:
        return [c for c in self.calls if c[0] == "load-module"]


@pytest.fixture
def pulse(monkeypatch, tmp_path):
    fake = FakePulse()
    monkeypatch.setattr(pc, "_pactl", fake)
    monkeypatch.setenv("HOME", str(tmp_path))
    return fake


def test_create_builds_the_bus_like_the_script(pulse):
    out = pc.create()
    assert out["active"] is True
    assert out["mic"] == "alsa_input.analog-stereo"
    assert out["speaker"] == "alsa_output.analog-stereo"
    loads = pulse.loads()
    assert loads[0][:3] == ("load-module", "module-null-sink", "sink_name=combined_io")
    assert ("load-module", "module-loopback", "source=alsa_output.analog-stereo.monitor", "sink=combined_io", "latency_msec=20") in loads
    assert ("load-module", "module-loopback", "source=alsa_input.analog-stereo", "sink=combined_io", "latency_msec=20") in loads
    assert ("set-default-source", "alsa_input.analog-stereo") in pulse.calls
    assert ("unload-module", "1") in pulse.calls  # old suspend-on-idle replaced
    assert ("load-module", "module-suspend-on-idle", "timeout=0") in loads
    assert {lb["source"] for lb in out["loopbacks"]} == {"alsa_output.analog-stereo.monitor", "alsa_input.analog-stereo"}


def test_create_is_idempotent(pulse):
    pc.create()
    before = len(pulse.loads())
    out = pc.create()
    assert len(pulse.loads()) == before
    assert any("already exists" in s for s in out["steps"])


def test_explicit_devices_override_detection(pulse):
    pulse.sinks.append("bluez_output.headset")
    pulse.sources.append("bluez_input.headset")
    out = pc.create(mic="bluez_input.headset", speaker="bluez_output.headset")
    assert ("load-module", "module-loopback", "source=bluez_output.headset.monitor", "sink=combined_io", "latency_msec=20") in pulse.loads()
    assert out["mic"] == "bluez_input.headset"


def test_remove_unloads_only_what_feeds_combined(pulse):
    pulse.modules.append(("5", "module-loopback", "source=x sink=other_sink"))
    pc.create()
    out = pc.remove()
    assert out["active"] is False
    assert out["loopbacks"] == []
    assert ("5", "module-loopback", "source=x sink=other_sink") in pulse.modules


def test_recreate_reloads(pulse):
    pc.create()
    out = pc.recreate()
    assert out["active"] is True
    assert any(s.startswith("unloaded combined_io") for s in out["steps"])


def test_persist_replaces_block_and_unpersist_removes_it(pulse, tmp_path):
    cfg = tmp_path / ".config" / "pulse" / "default.pa"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(f".include /etc/pulse/default.pa\n\n{pc.MARKER}\nold line\n{pc.MARKER_END}\n", encoding="utf-8")
    out = pc.persist()
    text = cfg.read_text(encoding="utf-8")
    assert out["persisted"] is True
    assert text.count(pc.MARKER) == 1
    assert "old line" not in text
    assert "load-module module-loopback source=alsa_input.analog-stereo sink=combined_io latency_msec=20" in text
    assert text.startswith(".include /etc/pulse/default.pa\n")

    out = pc.unpersist()
    assert out["persisted"] is False
    assert cfg.read_text(encoding="utf-8") == ".include /etc/pulse/default.pa\n"


def test_status_reports_missing_pactl(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(pc.shutil, "which", lambda _: None)
    st = pc.status()
    assert st["available"] is False and st["active"] is False
    with pytest.raises(pc.PulseError) as exc:
        pc.create()
    assert exc.value.missing is True


def test_is_combined():
    assert pc.is_combined("combined_io.monitor") and pc.is_combined("combined_io")
    assert not pc.is_combined("alsa_output.analog-stereo.monitor") and not pc.is_combined(None)
