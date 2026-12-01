"""Ambient recording: VAD segmentation, coherence gate, promote / reject / upload."""

from __future__ import annotations

import datetime
import json
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from pawnai_recorder.core.ambient import (
    FRAME,
    FRAME_S,
    AmbientMonitor,
    AmbientSettings,
    Candidate,
    Segmenter,
    clean_label,
    proposed_label,
    slugify,
)
from pawnai_recorder.core.jobs import build_transcribe_diarize_payload
from pawnai_recorder.server.service import ApiError, RecorderService

SPEECH = np.full(FRAME, 3000, dtype=np.int16)
QUIET = np.zeros(FRAME, dtype=np.int16)


def vad(frame: np.ndarray) -> float:
    return 1.0 if np.abs(frame).max() > 1000 else 0.0


def frames(seconds: float) -> int:
    return int(round(seconds / FRAME_S))


def fast_settings(**kw: Any) -> AmbientSettings:
    base = dict(
        open_speech_s=2.0, open_window_s=4.0, pre_roll_s=1.0, close_gap_s=3.0,
        tail_keep_s=0.4, check_after_s=4.0, min_close_speech_s=3.0, chunk_s=2.0,
        check_max_audio_s=10.0, retention_days=3.0,
    )
    base.update(kw)
    return AmbientSettings(**base)


# --------------------------------------------------------------------------- segmenter


def feed(seg: Segmenter, frame: np.ndarray, n: int) -> list:
    out = []
    for _ in range(n):
        out += seg.feed(frame, vad(frame) > 0.5)
    return out


def test_segmenter_opens_after_enough_speech_with_pre_roll():
    seg = Segmenter(fast_settings())
    assert feed(seg, QUIET, frames(2)) == []
    evs = feed(seg, SPEECH, frames(2))
    kinds = [e.kind for e in evs]
    assert kinds[:2] == ["open", "audio"]
    assert seg.open
    # Pre-roll holds at most pre_roll_s of audio (the speech that opened it is inside it).
    assert len(evs[1].audio) <= frames(1.0) * FRAME


def test_segmenter_short_blips_do_not_open():
    seg = Segmenter(fast_settings())
    for _ in range(5):
        assert not any(e.kind == "open" for e in feed(seg, SPEECH, frames(0.3)))
        feed(seg, QUIET, frames(1.0))
    assert not seg.open


def test_segmenter_checks_once_and_closes_on_gap_with_trimmed_tail():
    s = fast_settings()
    seg = Segmenter(s)
    evs = feed(seg, SPEECH, frames(2))  # opens
    evs += feed(seg, SPEECH, frames(3))  # passes check_after_s of speech
    assert [e.kind for e in evs].count("check") == 1
    evs = feed(seg, QUIET, frames(s.close_gap_s) + 1)
    kinds = [e.kind for e in evs]
    assert kinds[-1] == "close" and evs[-1].reason == "silence"
    tail = [e for e in evs if e.kind == "audio"]
    assert len(tail) == 1 and len(tail[0].audio) == frames(s.tail_keep_s) * FRAME
    assert not seg.open


def test_segmenter_mid_conversation_pause_is_kept():
    seg = Segmenter(fast_settings())
    feed(seg, SPEECH, frames(2))
    feed(seg, QUIET, frames(1.5))  # shorter than close_gap_s
    evs = feed(seg, SPEECH, 1)
    audio = [e for e in evs if e.kind == "audio"]
    assert len(audio) == 1 and len(audio[0].audio) == (frames(1.5) + 1) * FRAME


def test_segmenter_max_duration():
    seg = Segmenter(fast_settings(max_duration_s=3.0))
    evs = feed(seg, SPEECH, frames(6))
    assert any(e.kind == "close" and e.reason == "max_duration" for e in evs)


# --------------------------------------------------------------------------- naming


def test_names():
    started = datetime.datetime(2026, 12, 1, 10, 30)
    assert proposed_label("amb", started, "Weekly sync con Marco") == "amb-261201-1030-weekly-sync-con-marco"
    assert proposed_label("amb", started, "") == "amb-261201-1030"
    assert slugify("Perché è così?") == "perche-e-cosi"
    assert clean_label("standup_2.final") == "standup_2.final"
    assert clean_label("Riunione / budget 2027") == "riunione-budget-2027"


def test_payload_kind_only_when_set():
    p = build_transcribe_diarize_payload("s", ["s3://b/k"], {}, chain_agent=False, kind="ambient")
    assert p["kind"] == "ambient" and p["chain_agent"] is False
    assert "kind" not in build_transcribe_diarize_payload("s", ["s3://b/k"], {})


# --------------------------------------------------------------------------- monitor


class FakeUploader:
    bucket = "bkt"

    def __init__(self) -> None:
        self.calls: list = []

    def upload_file(self, local_path: str, session_id: str, conversation_id=None) -> str:
        self.calls.append((local_path, session_id))
        return f"conversations/{session_id}/{Path(local_path).name}"


class FakeProducer:
    def __init__(self) -> None:
        self.published: list = []

    def publish(self, payload: dict) -> None:
        self.published.append(payload)


class FakeSession:
    def __init__(self) -> None:
        self.is_recording = False
        self._uploader = FakeUploader()
        self.queue_producer = FakeProducer()
        self.queue_job_config = {"transcribe_diarize": {"threshold": 0.3}}
        self.recording_logger = None
        self.ambient = None

    def snapshot(self) -> dict:
        return {"recording": self.is_recording, "ambient": self.ambient.summary() if self.ambient else None}


def make_monitor(tmp_path: Path, checker=None, **kw: Any) -> AmbientMonitor:
    session = FakeSession()
    mon = AmbientMonitor(
        fast_settings(output_dir=str(tmp_path / "amb"), **kw), session, vad=vad, checker=checker,
    )
    session.ambient = mon
    return mon


def run(mon: AmbientMonitor, frame: np.ndarray, seconds: float) -> None:
    for _ in range(frames(seconds)):
        mon.process_frame(frame)


def wait_for(pred, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def only(mon: AmbientMonitor) -> Candidate:
    assert len(mon.candidates) == 1
    return next(iter(mon.candidates.values()))


def test_coherent_conversation_is_promoted_then_published_on_close(tmp_path):
    seen: list = []

    def checker(audio, sr):
        seen.append((audio.dtype, sr, len(audio)))
        return {"coherent": True, "title": "Budget review", "slug": "budget-review", "reason": "meeting"}

    mon = make_monitor(tmp_path, checker)
    run(mon, SPEECH, 6)  # open + check
    cand = only(mon)
    wait_for(lambda: cand.state == "promoted")
    assert cand.label and cand.label.startswith("amb-") and cand.label.endswith("-budget-review")
    assert seen and seen[0][0] == np.float32 and seen[0][1] == 16000
    assert mon.session.queue_producer.published == []  # nothing leaves before close

    run(mon, QUIET, 3.2)  # close
    wait_for(lambda: cand.state == "published")
    pub = mon.session.queue_producer.published
    assert len(pub) == 1
    msg = pub[0]
    assert msg["command"] == "transcribe-diarize" and msg["kind"] == "ambient"
    assert msg["chain_agent"] is False and msg["session"] == cand.label and msg["threshold"] == 0.3
    assert all(u.startswith("s3://bkt/conversations/" + cand.label) for u in msg["audio_paths"])
    assert len(msg["audio_paths"]) == len(cand.chunks) >= 2
    sidecar = json.loads((tmp_path / "amb" / f"{cand.id}.json").read_text())
    assert sidecar["state"] == "published"


def test_rename_before_close_changes_the_published_session(tmp_path):
    mon = make_monitor(tmp_path, lambda a, sr: {"coherent": True, "title": "x", "slug": "x"})
    run(mon, SPEECH, 6)
    cand = only(mon)
    wait_for(lambda: cand.state == "promoted")
    mon.rename(cand.id, "Weekly sync")
    run(mon, QUIET, 3.2)
    wait_for(lambda: cand.state == "published")
    assert mon.session.queue_producer.published[0]["session"] == "weekly-sync"


def test_incoherent_is_rejected_and_kept_locally(tmp_path):
    mon = make_monitor(tmp_path, lambda a, sr: {"coherent": False, "reason": "tv"})
    run(mon, SPEECH, 6)
    cand = only(mon)
    wait_for(lambda: cand.state == "rejected")
    run(mon, QUIET, 3.2)
    assert cand.closed and cand.chunks and all(Path(p).exists() for p in cand.chunks)
    assert mon.session.queue_producer.published == []

    mon.promote(cand.id, "keep this")  # manual second chance
    wait_for(lambda: cand.state == "published")
    assert mon.session.queue_producer.published[0]["session"] == "keep-this"


def test_discard_deletes_audio_and_never_publishes(tmp_path):
    mon = make_monitor(tmp_path, lambda a, sr: {"coherent": True, "title": "x", "slug": "x"})
    run(mon, SPEECH, 6)
    cand = only(mon)
    wait_for(lambda: cand.state == "promoted")
    paths = list(cand.chunks)
    mon.discard(cand.id)
    run(mon, SPEECH, 2)
    run(mon, QUIET, 3.2)
    assert cand.state == "discarded" and cand.chunks == []
    assert not any(Path(p).exists() for p in paths)
    assert mon.session.queue_producer.published == []


def test_short_candidate_closed_before_check_is_rejected_without_checker(tmp_path):
    calls = []
    mon = make_monitor(tmp_path, lambda a, sr: calls.append(1) or {"coherent": True})
    run(mon, SPEECH, 2.2)  # opens, speech < min_close_speech_s
    run(mon, QUIET, 3.2)
    cand = only(mon)
    assert cand.state == "rejected" and cand.reason == "too short" and calls == []


def test_no_checker_keeps_candidate_undecided(tmp_path):
    mon = make_monitor(tmp_path, None)
    run(mon, SPEECH, 6)
    cand = only(mon)
    assert cand.state == "undecided"
    run(mon, QUIET, 3.2)
    assert cand.closed and mon.session.queue_producer.published == []


def test_checker_error_is_undecided_and_retried_at_close(tmp_path):
    answers = [RuntimeError("asr down"), {"coherent": True, "title": "t", "slug": "t"}]

    def checker(audio, sr):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    mon = make_monitor(tmp_path, checker)
    run(mon, SPEECH, 6)
    cand = only(mon)
    wait_for(lambda: cand.state == "undecided")
    run(mon, QUIET, 3.2)
    wait_for(lambda: cand.state == "published")
    assert cand.checks == 2


def test_manual_take_closes_candidate_and_pauses(tmp_path):
    mon = make_monitor(tmp_path, None)
    run(mon, SPEECH, 3)
    cand = only(mon)
    assert not cand.closed
    mon.session.is_recording = True
    run(mon, SPEECH, 10)
    assert cand.closed and cand.close_reason == "manual"
    assert mon.paused_reason == "manual" and len(mon.candidates) == 1  # nothing new while paused
    mon.session.is_recording = False
    run(mon, QUIET, 0.2)
    assert mon.paused_reason is None


def test_assistant_turn_drops_frames_without_splitting(tmp_path):
    busy = threading.Event()
    mon = make_monitor(tmp_path, None)
    mon.busy = busy.is_set
    run(mon, SPEECH, 3)
    cand = only(mon)
    busy.set()
    run(mon, QUIET, 10)  # would close on silence if fed
    assert not cand.closed and mon.paused_reason == "assistant"
    busy.clear()
    run(mon, SPEECH, 1)
    assert not cand.closed and len(mon.candidates) == 1


def test_purge_removes_only_old_kept_candidates(tmp_path):
    mon = make_monitor(tmp_path, lambda a, sr: {"coherent": False, "reason": "noise"})
    run(mon, SPEECH, 6)
    cand = only(mon)
    wait_for(lambda: cand.state == "rejected")
    run(mon, QUIET, 3.2)
    assert mon.purge() == []  # too recent
    later = datetime.datetime.now().astimezone() + datetime.timedelta(days=4)
    paths = list(cand.chunks)
    assert mon.purge(now=later) == [cand.id]
    assert not any(Path(p).exists() for p in paths)
    assert not (tmp_path / "amb" / f"{cand.id}.json").exists()


def test_reload_marks_interrupted_candidates_undecided(tmp_path):
    mon = make_monitor(tmp_path, None)
    run(mon, SPEECH, 3)
    cid = only(mon).id
    again = make_monitor(tmp_path, None)
    cand = again.candidates[cid]
    assert cand.closed and cand.state == "undecided" and cand.close_reason == "interrupted"


def test_publish_failure_is_kept_and_can_be_retried(tmp_path):
    mon = make_monitor(tmp_path, lambda a, sr: {"coherent": True, "title": "x", "slug": "x"})
    mon.session.queue_producer = None
    run(mon, SPEECH, 6)
    cand = only(mon)
    run(mon, QUIET, 3.2)
    wait_for(lambda: cand.state == "failed")
    assert "not configured" in (cand.error or "")
    mon.session.queue_producer = FakeProducer()
    mon.promote(cand.id)
    wait_for(lambda: cand.state == "published")


# --------------------------------------------------------------------------- service routes


def test_service_ambient_routes(tmp_path):
    mon = make_monitor(tmp_path, lambda a, sr: {"coherent": False, "reason": "tv"})
    svc = RecorderService(mon.session, tmp_path / "recordings.jsonl", capture={})
    status, body = svc.handle("GET", "/ambient", None)
    assert status == 200 and body["enabled"] is False and body["candidates"] == []

    run(mon, SPEECH, 6)
    cand = only(mon)
    wait_for(lambda: cand.state == "rejected")
    status, body = svc.handle("POST", f"/ambient/candidates/{cand.id}/rename", {"label": "Lunch chat"})
    assert body["candidate"]["label"] == "lunch-chat"
    status, body = svc.handle("POST", f"/ambient/candidates/{cand.id}/discard", {})
    assert body["candidate"]["state"] == "discarded"
    with pytest.raises(ApiError) as err:
        svc.handle("POST", "/ambient/candidates/nope/promote", {})
    assert err.value.status == 404
    with pytest.raises(ApiError) as err:
        svc.handle("POST", f"/ambient/candidates/{cand.id}/explode", {})
    assert err.value.status == 404


def test_service_without_ambient_is_404(tmp_path):
    session = FakeSession()
    svc = RecorderService(session, tmp_path / "r.jsonl", capture={})
    with pytest.raises(ApiError) as err:
        svc.handle("GET", "/ambient", None)
    assert err.value.status == 404
