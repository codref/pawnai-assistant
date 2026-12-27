"""Session payload, force-flush, capture backend, and tray menu tests."""

import json

import pytest

from pawnai_recorder.core.jobs import (
    CHAIN_AGENT_OFF,
    CHAIN_AGENT_SESSION_COMPLETED,
    AttachmentTracker,
    chunk_payload,
    closing_payloads,
    resolve_diarize_mode,
    with_diarize_mode,
)
from pawnai_recorder.desktop.capture import _resolve_grim_output, select_backend
from pawnai_recorder.desktop.tray import build_menu_actions, dispatch_menu


def _jobs(mode):
    return {
        "transcribe_diarize": {"mode": mode, "threshold": 0.2, "device": "cpu"},
        "analyze": {"mode": "summary", "model": "gpt-4o"},
        "sync_siyuan": {},
    }


def test_diarize_mode_override_wins_over_yaml():
    cfg = {"transcribe_diarize": {"mode": "end_of_session", "threshold": 0.2}}
    assert resolve_diarize_mode(cfg, None) == "end_of_session"
    assert resolve_diarize_mode(cfg, "per_chunk") == "per_chunk"
    updated = with_diarize_mode(cfg, "per_chunk")
    assert updated["transcribe_diarize"]["mode"] == "per_chunk"
    assert cfg["transcribe_diarize"]["mode"] == "end_of_session"
    with pytest.raises(ValueError):
        resolve_diarize_mode(cfg, "sometimes")


def test_attachment_delta_is_published_once():
    tracker = AttachmentTracker()
    tracker.add_note("a")
    tracker.add_note("b")
    first, _shots = tracker.take_delta()
    assert [item["text"] for item in first] == ["a", "b"]
    tracker.add_note("c")
    second, _shots = tracker.take_delta()
    assert [item["text"] for item in second] == ["c"]
    third, _shots = tracker.take_delta()
    assert third == []


def test_full_set_marks_items_so_a_later_delta_is_empty():
    tracker = AttachmentTracker()
    tracker.add_note("a")
    notes, _shots = tracker.full_set()
    assert [item["text"] for item in notes] == ["a"]
    again, _shots = tracker.take_delta()
    assert again == []


def test_chunk_payload_carries_its_notes_and_never_chains():
    note = {"id": "n", "at": "00:01.00", "text": "first"}
    shot = {"id": "s", "at": "x", "s3_uri": "s3://bucket/shot.png", "output": "DP-1", "region": None}
    message = chunk_payload("sess", "s3://bucket/a.flac", _jobs("per_chunk"), [note], [shot])
    assert message["audio_paths"] == ["s3://bucket/a.flac"]
    assert message["annotations"] == [note]
    assert message["screenshots"] == [shot]
    assert message["chain_agent"] is CHAIN_AGENT_OFF
    bare = chunk_payload("sess", "s3://bucket/b.flac", _jobs("per_chunk"))
    assert "annotations" not in bare and "screenshots" not in bare


def test_per_chunk_close_resends_only_the_last_chunk_with_the_late_notes():
    early, late = {"id": "1", "text": "early"}, {"id": "2", "text": "late"}
    diarize, analyze, sync = closing_payloads(
        "sess", ["s3://b/1.flac", "s3://b/2.flac"], _jobs("per_chunk"), [early], [], [late], [],
    )
    assert diarize["audio_paths"] == ["s3://b/2.flac"]
    assert diarize["annotations"] == [late]
    assert diarize["chain_agent"] == CHAIN_AGENT_SESSION_COMPLETED
    assert [analyze["command"], sync["command"]] == ["analyze", "sync-siyuan"]
    assert "annotations" not in analyze and "screenshots" not in analyze


def test_end_of_session_close_sends_every_path_and_note():
    early, late = {"id": "1", "text": "early"}, {"id": "2", "text": "late"}
    diarize = closing_payloads(
        "sess", ["s3://b/1.flac", "s3://b/2.flac"], _jobs("end_of_session"), [early], [], [late], [],
    )[0]
    assert diarize["audio_paths"] == ["s3://b/1.flac", "s3://b/2.flac"]
    assert diarize["annotations"] == [early, late]
    assert diarize["chain_agent"] == CHAIN_AGENT_SESSION_COMPLETED


def test_nothing_is_sent_for_a_take_without_audio():
    assert closing_payloads("sess", [], _jobs("end_of_session")) == []


def test_session_offset_is_cumulative_and_restart_keeps_notes(tmp_path):
    import datetime
    import time

    from pawnai_recorder.core.jobs import format_session_offset
    from pawnai_recorder.core.log import RecordingLogger
    from pawnai_recorder.core.session import RecordingSession

    assert format_session_offset(49.2) == "00:49.20"

    live = RecordingSession(
        output_dir=str(tmp_path) + "/",
        rate=16000,
        chunk_size=2,
        file_format="flac",
        gain=1.0,
        device_id=0,
        sink=None,
        conversation_id=None,
        upload_enabled=False,
        verbose=False,
        timestamp_format="{ts}",
        datetime_format="%y%m%d%H%M%S",
        session_label="test-1001",
        recording_logger=RecordingLogger(tmp_path / "log.jsonl"),
        queue_producer=None,
        queue_job_config={},
    )
    live._running.set()
    live._take_started = time.monotonic() - 40
    live._stop_impl()
    assert live._recorded_sec >= 39
    live._attachments.add_note("keep", at="00:10.00", offset_sec=10)
    live._chunks[1] = {"index": 1, "file_path": "old_01.flac", "status": "uploaded"}
    live._chunk_count = 1

    class Backend:
        session_id = "261002000100"

        def start_recording(self):
            return {
                "session_id": self.session_id,
                "device_name": "mic",
                "device_id": 1,
                "sample_rate": 16000,
                "output_dir": str(tmp_path),
            }

        def get_current_db_level(self):
            return 0.0

        def stop_recording(self):
            pass

    seen = {}

    def _open():
        seen["index"] = live._chunk_count
        return Backend()

    live._open_backend = _open
    live._start_impl()
    assert seen["index"] == 1
    notes, _shots = live._attachments.snapshot()
    assert [note.text for note in notes] == ["keep"]
    assert live._chunks[1]["file_path"] == "old_01.flac"
    live._take_started = time.monotonic() - 9
    live._chunk_wall_start = datetime.datetime.now().astimezone() - datetime.timedelta(seconds=9)
    fresh = live.add_note("later")
    assert "T" in fresh.at
    assert fresh.offset_sec >= 48
    # (at - chunk start) is the session offset, which is what Pawn displays.
    parsed = datetime.datetime.fromisoformat(fresh.at)
    delta = (parsed - live._chunk_wall_start).total_seconds()
    assert abs(delta - fresh.offset_sec) < 1.5

    live._stop_impl()
    assert live.elapsed_sec() >= 48
    old_tracker = live._attachments
    stale_callback = live._chunk_callback()
    live._start_impl(new_session=True)
    assert live.elapsed_sec() < 1
    snap = live.snapshot()
    assert snap["notes"] == [] and snap["chunks"] == []
    assert snap["take_first_chunk"] == 1
    # The previous take still owns its notes for the end-of-session publish.
    assert [note.text for note in old_tracker.snapshot()[0]] == ["keep", "later"]
    # A late upload update from the previous recording does not leak in.
    stale_callback({"index": 2, "file_path": "old_02.flac", "status": "uploaded"})
    assert live.snapshot()["chunks"] == []
    live._chunk_callback()({"index": 1, "file_path": "new_01.flac", "status": "saving"})
    assert [c["file_path"] for c in live.snapshot()["chunks"]] == ["new_01.flac"]


def test_unset_device_is_resolved_before_portaudio_open(tmp_path, monkeypatch):
    from pawnai_recorder.core import recording as recording_mod
    from pawnai_recorder.core.recording import MicrophoneStream

    opened = {}

    class _Stream:
        def is_active(self):
            return False

    class _Audio:
        def get_default_input_device_info(self):
            return {"index": 4}

        def get_device_info_by_index(self, index):
            assert index == 4
            return {"defaultSampleRate": 48000, "name": "pulse"}

        def open(self, **kwargs):
            opened.update(kwargs)
            return _Stream()

    stream = MicrophoneStream(
        output_dir=str(tmp_path) + "/",
        device_id=None,
        chunk_size=2,
    )
    monkeypatch.setattr(recording_mod, "shared_pyaudio", lambda: _Audio())
    monkeypatch.setattr(
        recording_mod.RecordingEngine,
        "list_devices",
        staticmethod(lambda *args, **kwargs: [{"id": 4, "name": "pulse"}]),
    )
    monkeypatch.setattr(
        recording_mod,
        "first_openable_input",
        lambda devices, preferred, audio=None: 4,
    )

    info = stream.start_recording()
    stream.stop_recording()

    assert info["device_id"] == 4
    assert info["device_name"] == "pulse"
    assert opened["input_device_index"] == 4
    assert opened["rate"] == 48000


def test_add_note_is_logged_only_while_recording(tmp_path):
    from pawnai_recorder.core.log import RecordingLogger
    from pawnai_recorder.core.session import RecordingSession

    log_path = tmp_path / "recordings.jsonl"
    live = RecordingSession(
        output_dir=str(tmp_path) + "/",
        rate=16000,
        chunk_size=2,
        file_format="flac",
        gain=1.0,
        device_id=0,
        sink=None,
        conversation_id=None,
        upload_enabled=False,
        verbose=False,
        timestamp_format="{ts}",
        datetime_format="%y%m%d%H%M%S",
        session_label="label",
        recording_logger=RecordingLogger(log_path),
        queue_producer=None,
        queue_job_config={"transcribe_diarize": {"mode": "per_chunk"}},
    )
    with pytest.raises(RuntimeError, match="not recording"):
        live.add_note("hello")

    live._running.set()
    live._session_id = "sess"
    note = live.add_note("  hello  ")
    assert note is not None
    assert note.text == "hello"
    assert live.session_value() == "label"

    rows = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert rows[0]["type"] == "note"
    assert rows[0]["session_id"] == "sess"
    assert rows[0]["text"] == "hello"
    assert rows[0]["id"] == note.id


def test_input_candidates_try_pulse_before_alsa_plugins():
    from pawnai_recorder.core.recording import input_candidate_order

    devices = [
        {"id": 21, "name": "default", "driver": "default", "channels": 128},
        {"id": 15, "name": "pipewire", "driver": "pulse", "channels": 128},
        {"id": 16, "name": "pulse", "driver": "pulse", "channels": 32},
        {"id": 22, "name": "Built-in Audio Analog Stereo", "driver": "default", "channels": 2},
    ]
    order = input_candidate_order(devices, preferred_id=21)
    assert order[0] == 21
    assert order.index(16) < order.index(15)
    assert order.index(16) < order.index(22)


def test_select_backend_prefers_grim_on_wayland_and_mss_on_x11():
    def nowhere(_name):
        return None

    def grim(name):
        return "/usr/bin/grim" if name == "grim" else None

    assert select_backend({"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}, nowhere) == "portal"
    assert select_backend({"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}, grim) == "grim"
    assert select_backend({"DISPLAY": ":0"}, nowhere) == "mss"
    assert select_backend({}, nowhere) == "none"


def test_grim_output_index_uses_sway_names(monkeypatch):
    monkeypatch.setattr(
        "pawnai_recorder.desktop.capture._sway_output_names",
        lambda: ["eDP-1", "DP-1"],
    )
    assert _resolve_grim_output("1") == "DP-1"
    assert _resolve_grim_output("DP-1") == "DP-1"
    with pytest.raises(Exception, match="out of range"):
        _resolve_grim_output("4")


def test_tray_audio_ops_run_on_the_main_thread(tmp_path):
    """Pause/play from the tray thread must not touch PortAudio off the main thread."""
    import threading
    import time

    from pawnai_recorder.core.log import RecordingLogger
    from pawnai_recorder.core.session import RecordingSession

    live = RecordingSession(
        output_dir=str(tmp_path) + "/",
        rate=16000,
        chunk_size=2,
        file_format="flac",
        gain=1.0,
        device_id=0,
        sink=None,
        conversation_id=None,
        upload_enabled=False,
        verbose=False,
        timestamp_format="{ts}",
        datetime_format="%y%m%d%H%M%S",
        session_label=None,
        recording_logger=RecordingLogger(tmp_path / "log.jsonl"),
        queue_producer=None,
        queue_job_config={},
    )
    seen = []

    def _impl():
        seen.append(threading.current_thread() is threading.main_thread())

    worker = threading.Thread(target=lambda: live._on_audio_thread(_impl))
    worker.start()
    for _ in range(50):
        live.drain_audio_ops()
        if not worker.is_alive():
            break
        time.sleep(0.01)
    worker.join(timeout=1)
    assert seen == [True]


def test_tray_icon_uses_theme_names_and_menu_serialises():
    from jeepney import HeaderFields, Message, MessageType
    from jeepney.wrappers import new_header

    from pawnai_recorder.desktop.tray import icon_name, menu_layout, visible_menu_actions

    assert icon_name(False) == "media-playback-start"
    assert icon_name(True) == "media-playback-pause"

    class Fake:
        is_recording = True
        screenshots_enabled = False

    actions = visible_menu_actions(Fake())
    assert [row["id"] for row in actions] == ["start", "stop", "flush", "shot", "quit"]
    assert actions[1]["enabled"] is True
    message = Message(new_header(MessageType.method_return), (1, menu_layout(actions)))
    message.header.fields[HeaderFields.signature] = "u(ia{sv}av)"
    message.serialise(serial=1)


def test_tray_menu_and_dispatch():
    class Fake:
        def __init__(self):
            self.calls = []
            self.is_recording = False
            self.screenshots_enabled = False

        def toggle(self):
            self.calls.append("toggle")

        def start(self):
            self.calls.append("start")

        def stop(self):
            self.calls.append("stop")

        def force_flush(self):
            self.calls.append("flush")

        def take_screenshot(self):
            self.calls.append("shot")

        def quit(self):
            self.calls.append("quit")

    idle = Fake()
    actions = {row["id"]: row for row in build_menu_actions(idle)}
    assert actions["start"]["enabled"] is True
    assert actions["stop"]["enabled"] is False
    assert actions["flush"]["enabled"] is False
    assert actions["shot"]["enabled"] is False
    assert actions["toggle"]["default"] is True

    idle.is_recording = True
    idle.screenshots_enabled = True
    actions = {row["id"]: row for row in build_menu_actions(idle)}
    assert actions["start"]["enabled"] is False
    assert actions["stop"]["enabled"] is True
    assert actions["shot"]["enabled"] is True

    dispatch_menu(idle, "toggle")
    dispatch_menu(idle, "flush")
    dispatch_menu(idle, "shot")
    dispatch_menu(idle, "quit")
    assert idle.calls == ["toggle", "flush", "shot", "quit"]
