"""What must hold when things go wrong during a take: dead sources, bad
networks, crashes. Audio comes from a fake ``parec`` on PATH."""

import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pawnai_recorder.core import queue_producer as qp
from pawnai_recorder.core.capture import PulseSource
from pawnai_recorder.core.log import RecordingLogger
from pawnai_recorder.core.outbox import Outbox
from pawnai_recorder.core.session import RecordingSession
from pawnai_recorder.core.writer import ChunkFile, TakeMeta, TakeWriter, recover_parts, unique_stem

RATE = 16000


def wait_for(pred, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def tone(seconds, level=8000):
    return np.full(int(seconds * RATE), level, dtype=np.int16)


class Uploader:
    bucket = "bkt"

    def __init__(self, delay=0.0):
        self.delay = delay
        self.fail = 0  # next N uploads raise
        self.keys = []

    def upload_file(self, local_path, session_id, conversation_id=None):
        time.sleep(self.delay)
        if self.fail:
            self.fail -= 1
            raise OSError("network down")
        self.keys.append(Path(local_path).name)
        return f"{session_id}/{Path(local_path).name}"


class Producer:
    def __init__(self):
        self.messages = []
        self.fail = 0

    def publish(self, payload):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("queue down")
        self.messages.append(payload)

    def close(self):
        pass


@pytest.fixture
def parec(tmp_path, monkeypatch):
    """Install a fake ``parec``. Files in the returned folder steer it:
    ``die`` ends the running one, ``stall`` silences it, ``refuse`` stops new ones."""
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    exe = tmp_path / "bin" / "parec"
    exe.parent.mkdir()
    exe.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import os, sys, time
        ctl = {str(ctl)!r}
        has = lambda n: os.path.exists(os.path.join(ctl, n))
        if has("refuse"):
            sys.stderr.write("No such entity\\n"); sys.exit(1)
        if has("die"):
            os.remove(os.path.join(ctl, "die"))
        block = (8000).to_bytes(2, "little") * 800
        while True:
            if has("die"):
                sys.exit(0)
            if not has("stall"):
                sys.stdout.buffer.write(block); sys.stdout.buffer.flush()
            time.sleep(0.05)
    """), encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{exe.parent}:{os.environ['PATH']}")
    return ctl


def make_session(tmp_path, *, uploader=None, producer=None, mode="per_chunk", chunk_size=60):
    out = tmp_path / "audio"
    live = RecordingSession(
        output_dir=str(out) + "/", rate=RATE, chunk_size=chunk_size, file_format="flac", gain=1.0,
        device_id=None, sink="combined_io", conversation_id=None, upload_enabled=False, verbose=False,
        timestamp_format="{ts}", datetime_format="%y%m%d%H%M%S", session_label="weekly",
        recording_logger=RecordingLogger(tmp_path / "log.jsonl"), queue_producer=producer,
        queue_job_config={"transcribe_diarize": {"mode": mode}},
    )
    if uploader is not None:
        live._uploader = uploader
        live.outbox = Outbox(
            live.output_dir, uploader, lambda: live.queue_producer,
            recording_logger=live.recording_logger, on_change=live._notify, backoff=(0.05,),
        )
    live.close_drain_s = 5.0
    return live


def fast_source(monkeypatch, stall_s=0.4):
    """Shorter watchdog so the tests do not wait for seconds."""
    from pawnai_recorder.core import session as session_mod

    class Fast(PulseSource):
        def __init__(self, *a, **kw):
            super().__init__(*a, stall_s=stall_s, retry_s=(0.05,), **kw)

    monkeypatch.setattr(session_mod, "PulseSource", Fast)


# --------------------------------------------------------------------------- source


@pytest.mark.parametrize("failure", ["die", "stall"])
def test_lost_source_is_reported_reconnected_and_the_gap_is_kept(tmp_path, parec, monkeypatch, failure):
    fast_source(monkeypatch)
    live = make_session(tmp_path)
    live.start()
    try:
        wait_for(lambda: live.db_level() > 0)
        assert live.snapshot()["source"]["ok"] is True
        (parec / "refuse").touch()
        (parec / failure).touch()
        wait_for(lambda: not live.snapshot()["source"]["ok"])
        snap = live.snapshot()
        assert snap["recording"] is True and "no audio" in snap["last_error"]
        time.sleep(1.2)
        (parec / "stall").unlink(missing_ok=True)
        (parec / "refuse").unlink()
        wait_for(lambda: live.snapshot()["source"]["ok"])
        snap = live.snapshot()
        assert snap["last_error"] is None
        assert snap["source"]["gaps"][0]["duration_sec"] >= 1.0
        assert any("audio lost" in n["text"] for n in snap["notes"])
        time.sleep(0.3)
        elapsed = live.elapsed_sec()
    finally:
        live.stop()
    path = next((tmp_path / "audio").glob("*.flac"))
    # The hole is filled with silence, so later notes still line up with the audio.
    assert abs(sf.info(str(path)).duration - elapsed) < 0.8
    live.close()


def test_start_fails_loudly_when_the_source_cannot_be_opened(tmp_path, parec):
    (parec / "refuse").touch()
    live = make_session(tmp_path)
    with pytest.raises(OSError, match="No such entity"):
        live.start()
    assert live.is_recording is False and live.state == "idle"
    assert "No such entity" in live.snapshot()["last_error"]
    live.close()


# --------------------------------------------------------------------------- delivery


def test_stop_returns_while_uploads_are_slow_and_the_job_has_every_chunk(tmp_path, parec):
    up, producer = Uploader(delay=0.8), Producer()
    live = make_session(tmp_path, uploader=up, producer=producer, mode="end_of_session")
    live.start()
    wait_for(lambda: live.elapsed_sec() > 0.4)
    live.force_flush()
    time.sleep(0.4)
    t0 = time.monotonic()
    live.stop()
    assert time.monotonic() - t0 < 0.7
    assert live.state == "delivering"
    assert producer.messages == []
    assert live.outbox.drain(8)
    assert live.state == "idle"
    assert len(producer.messages) == 1
    names = [p.rsplit("_", 1)[1] for p in producer.messages[0]["audio_paths"]]
    assert names == ["01.flac", "02.flac"]
    live.close()


def test_slow_upload_does_not_freeze_the_meter(tmp_path, parec):
    live = make_session(tmp_path, uploader=Uploader(delay=2.0), producer=Producer())
    live.start()
    wait_for(lambda: live.elapsed_sec() > 0.3)
    live.force_flush()
    cursor, _ = live.level_peaks_since(-1)
    time.sleep(0.8)
    _cursor, peaks = live.level_peaks_since(cursor)
    assert len(peaks) >= 8
    live.close_drain_s = 0
    live.close()


def _meta(stem="t1", session="s", mode="per_chunk"):
    return TakeMeta(stem=stem, session=session, rate=RATE, file_format="flac",
                    job_config={"transcribe_diarize": {"mode": mode}})


def _chunk(tmp_path, stem, index):
    path = tmp_path / f"{stem}_{index:02}.flac"
    sf.write(str(path), tone(0.1), RATE)
    return ChunkFile(index=index, path=str(path), started_at="2026-01-01T10:00:00", duration_sec=0.1)


def _outbox(tmp_path, up, producer):
    return Outbox(str(tmp_path), up, lambda: producer, backoff=(0.05,))


def test_failed_upload_and_publish_are_retried_in_order(tmp_path):
    up, producer = Uploader(), Producer()
    up.fail, producer.fail = 2, 2
    box = _outbox(tmp_path, up, producer)
    seen = []
    box.listen("t1", lambda info: seen.append((info["index"], info["status"])))
    meta = _meta()
    box.add_chunk(meta, _chunk(tmp_path, "t1", 2))  # out of order on purpose
    box.add_chunk(meta, _chunk(tmp_path, "t1", 1))
    box.close_take(meta, [{"id": "n", "text": "late"}])
    assert box.drain(5)
    sent = [m["audio_paths"][0].rsplit("_", 1)[1] for m in producer.messages]
    assert sorted(sent[:2]) == ["01.flac", "02.flac"] and len(sent) == 3
    assert producer.messages[-1]["chain_agent"] == {"command": "session_completed"}
    assert producer.messages[-1]["annotations"] == [{"id": "n", "text": "late"}]
    assert any(status == "upload_failed" for _i, status in seen)
    assert box.pending()["takes"] == 0 and not list((tmp_path / ".outbox").glob("*.json"))
    box.close()


def test_later_take_of_a_session_waits_for_the_earlier_one(tmp_path):
    up, producer = Uploader(), Producer()
    up.fail = 3
    box = _outbox(tmp_path, up, producer)
    for stem in ("t1", "t2"):
        box.add_chunk(_meta(stem), _chunk(tmp_path, stem, 1))
        box.close_take(_meta(stem))
        time.sleep(0.01)
    assert box.drain(5)
    order = [m["audio_paths"][0].rsplit("/", 1)[1] for m in producer.messages]
    assert order == ["t1_01.flac", "t1_01.flac", "t2_01.flac", "t2_01.flac"]
    box.close()


def test_restart_resumes_a_non_empty_outbox(tmp_path):
    down = Uploader()
    down.fail = 10_000
    first = _outbox(tmp_path, down, Producer())
    first.add_chunk(_meta(), _chunk(tmp_path, "t1", 1))
    first.close_take(_meta())
    wait_for(lambda: first.pending()["error"])
    assert first.pending()["chunks_waiting"] == 1
    first.close()
    wait_for(lambda: not first._thread.is_alive())

    up, producer = Uploader(), Producer()
    second = _outbox(tmp_path, up, producer)
    second.adopt(unfinished=True)
    assert second.drain(5)
    assert up.keys == ["t1_01.flac"] and len(producer.messages) == 2
    second.close()


def test_two_live_outboxes_do_not_steal_from_each_other(tmp_path):
    down = Uploader()
    down.fail = 10_000
    first = _outbox(tmp_path, down, Producer())
    first.add_chunk(_meta(), _chunk(tmp_path, "t1", 1))
    first.close_take(_meta())
    second = _outbox(tmp_path, Uploader(), Producer())
    second.adopt(unfinished=True)
    assert second.pending()["takes"] == 0
    first.close()
    second.close()


def test_screenshot_that_failed_to_upload_reaches_the_message(tmp_path):
    up, producer = Uploader(), Producer()
    png = tmp_path / "t1_shot_01.png"
    png.write_bytes(b"png")
    box = _outbox(tmp_path, up, producer)
    shot = {"id": "s", "at": "x", "s3_uri": None, "output": "DP-1", "region": None, "_file": str(png)}
    box.add_chunk(_meta(), _chunk(tmp_path, "t1", 1), shots=[shot])
    box.close_take(_meta())
    assert box.drain(5)
    sent = producer.messages[0]["screenshots"][0]
    assert sent["s3_uri"] == "s3://bkt/t1/t1_shot_01.png" and "_file" not in sent
    box.close()


# --------------------------------------------------------------------------- writer


def test_writer_splits_exactly_and_flushes_once(tmp_path):
    closed = []
    writer = TakeWriter(_meta(), str(tmp_path), 1.0, on_closed=closed.append)
    writer.put(tone(2.5))
    assert writer.flush() is True
    assert writer.flush() is False
    assert writer.close()
    assert [(c.index, c.duration_sec) for c in closed] == [(1, 1.0), (2, 1.0), (3, 0.5)]
    assert all(Path(c.path).is_file() for c in closed)
    assert not list((tmp_path / ".parts").iterdir())


def test_write_error_is_reported_once_and_recording_goes_on(tmp_path, monkeypatch):
    errors, closed = [], []
    writer = TakeWriter(_meta(), str(tmp_path), 10, on_closed=closed.append, on_error=errors.append)
    real, broken = writer._open, threading.Event()
    broken.set()

    def opening():
        if broken.is_set():
            raise OSError("No space left on device")
        real()

    monkeypatch.setattr(writer, "_open", opening)
    for _ in range(5):
        writer.put(tone(0.1))
    wait_for(lambda: errors)
    time.sleep(0.1)
    broken.clear()
    writer.put(tone(0.5))
    assert writer.close()
    assert errors == ["No space left on device"]
    assert closed[0].duration_sec == 0.5


def test_unique_stem_avoids_overwriting_an_earlier_take(tmp_path):
    (tmp_path / "a_01.flac").touch()
    assert unique_stem(tmp_path, "a") == "a-2"
    assert unique_stem(tmp_path, "b") == "b"


def test_killed_process_loses_almost_nothing(tmp_path):
    """kill -9 in the middle of a chunk; the next start turns it into a chunk."""
    script = textwrap.dedent(f"""
        import sys, time, numpy as np
        from pawnai_recorder.core.writer import TakeMeta, TakeWriter
        w = TakeWriter(TakeMeta("crash", "weekly", {RATE}, "flac",
                       job_config={{"transcribe_diarize": {{"mode": "per_chunk"}}}}), {str(tmp_path / "audio")!r}, 60)
        for _ in range(20):
            w.put(np.full({RATE // 10}, 8000, dtype=np.int16))
        time.sleep(0.5)
        print("ready", flush=True)
        time.sleep(60)
    """)
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, cwd=Path(__file__).parents[2])
    try:
        assert proc.stdout.readline().strip() == b"ready"
        assert recover_parts(tmp_path / "audio") == []  # still being written
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait()

    up, producer = Uploader(), Producer()
    live = make_session(tmp_path, uploader=up, producer=producer)
    live.recording_logger.write_note(session_id="crash", note_id="n1", text="keep me", at="00:01.00")
    live.recover()
    assert live.outbox.drain(5)
    assert sf.info(str(tmp_path / "audio" / "crash_01.flac")).duration == pytest.approx(2.0)
    assert producer.messages[-1]["session"] == "weekly"
    assert [n["text"] for n in producer.messages[-1]["annotations"]] == ["keep me"]
    live.close()


# --------------------------------------------------------------------------- queue


def test_verify_ssl_does_not_turn_tls_off():
    base = {"bucket": "b", "endpoint_url": "https://s3.example.com", "verify_ssl": False}
    assert qp._map_s3_config(base)["use_ssl"] is True
    assert qp._map_s3_config({**base, "endpoint_url": "http://localhost:9000"})["use_ssl"] is False


def test_lazy_producer_connects_again_after_a_failure():
    attempts, inner = [], Producer()

    def factory():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("queue down")
        return inner

    lazy = qp.LazyQueueProducer(factory)
    with pytest.raises(OSError):
        lazy.publish({"command": "x"})
    lazy.publish({"command": "x"})
    assert inner.messages == [{"command": "x"}] and len(attempts) == 2
    lazy.close()


def test_catalog_shows_a_chunk_once_after_its_upload(tmp_path):
    from pawnai_recorder.server.catalog import load_catalog

    log = RecordingLogger(tmp_path / "log.jsonl")
    common = dict(session_id="s", chunk_index=1, file_path="s_01.flac", started_at="2026-01-01T10:00:00", duration_sec=1)
    log.write_chunk(**common)
    log.write_chunk(**common, s3_object_key="k", s3_uploaded=True)
    sessions = load_catalog(tmp_path / "log.jsonl")
    sessions = sessions if isinstance(sessions, list) else list(sessions.values())
    chunks = sessions[0]["chunks"]
    assert len(chunks) == 1 and chunks[0]["status"] == "uploaded"
    assert json.loads((tmp_path / "log.jsonl").read_text().splitlines()[0])["s3_uploaded"] is False
