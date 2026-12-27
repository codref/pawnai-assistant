"""Queue payload helpers shared by the microphone and sink recorders.

``transcribe-diarize`` messages may carry ``annotations`` and ``screenshots``.
Pawn ignores those keys until the contract in
``docs/PAWNAI_ANNOTATIONS_CONTRACT.md`` is implemented. They are omitted when
empty so older consumers see the same object they do today.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

DIARIZE_PER_CHUNK = "per_chunk"
DIARIZE_END_OF_SESSION = "end_of_session"
DIARIZE_MODES = (DIARIZE_PER_CHUNK, DIARIZE_END_OF_SESSION)

# Explicit chain control for pawn-diarize. Intermediate per-chunk jobs must
# set False so a server-side ``diarize_queue.chain_agent.enabled`` default does
# not re-run coworker item extraction after every chunk. Finalize once per
# recording with ``session_completed``.
ChainAgent = Union[bool, Dict[str, str]]

# Optional ``queue.transcribe_diarize`` keys forwarded to pawn-diarize as-is
# when set (manual takes and ambient sessions alike). ``backend``: nemo |
# whisper; ``language``: Whisper language code (empty = auto-detect).
TRANSCRIBE_PASSTHROUGH_KEYS = ("backend", "language", "chunk_duration", "store_new")
CHAIN_AGENT_OFF: ChainAgent = False
CHAIN_AGENT_SESSION_COMPLETED: ChainAgent = {"command": "session_completed"}


def resolve_diarize_mode(queue_job_config: Optional[dict], override: Optional[str]) -> str:
    """Return the diarize publish mode, with *override* winning over YAML.

    Args:
        queue_job_config: Result of :meth:`AppConfig.get_queue_job_config`.
        override: CLI value, or ``None`` to keep the configured mode.

    Raises:
        ValueError: If the resolved mode is not ``per_chunk`` or ``end_of_session``.
    """
    if override is not None:
        mode = override
    else:
        td = (queue_job_config or {}).get("transcribe_diarize") or {}
        mode = td.get("mode", DIARIZE_END_OF_SESSION)
    if mode not in DIARIZE_MODES:
        allowed = ", ".join(DIARIZE_MODES)
        raise ValueError(f"diarize mode must be one of {allowed}, got {mode!r}")
    return str(mode)


def with_diarize_mode(queue_job_config: Optional[dict], mode: str) -> Dict[str, Any]:
    """Copy *queue_job_config* with ``transcribe_diarize.mode`` set to *mode*."""
    resolve_diarize_mode(queue_job_config, mode)
    cfg = dict(queue_job_config or {})
    td = dict(cfg.get("transcribe_diarize") or {})
    td["mode"] = mode
    cfg["transcribe_diarize"] = td
    return cfg


def new_attachment_id() -> str:
    """Stable id for a note or screenshot, used to dedupe on the Pawn side."""
    return uuid.uuid4().hex


def iso_now() -> str:
    """Local time as compact ISO 8601 with the UTC offset."""
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def format_session_offset(seconds: float) -> str:
    """Format seconds from the start of the session as ``MM:SS.ss``."""
    if seconds < 0:
        seconds = 0.0
    whole = int(seconds)
    hundredths = int(round((seconds - whole) * 100))
    if hundredths >= 100:
        whole += 1
        hundredths -= 100
    minutes, secs = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{secs:02d}.{hundredths:02d}"
    return f"{minutes:02d}:{secs:02d}.{hundredths:02d}"


@dataclass
class Note:
    """A note taken during a recording.

    ``at`` is the offset from the start of the whole session (``MM:SS.ss``),
    not from the current chunk. ``offset_sec`` is that same offset in seconds.
    """

    id: str
    at: str
    text: str
    offset_sec: Optional[float] = None

    def to_payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"id": self.id, "at": self.at, "text": self.text}
        if self.offset_sec is not None:
            payload["offset_sec"] = round(float(self.offset_sec), 3)
        return payload


@dataclass
class Shot:
    """A screenshot captured for the current session.

    ``region`` is reserved for a future crop and stays ``None`` for now.
    """

    id: str
    at: str
    s3_uri: Optional[str]
    output: str
    region: Optional[dict] = None
    local_path: str = ""

    def to_payload(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at,
            "s3_uri": self.s3_uri,
            "output": self.output,
            "region": self.region,
        }


class AttachmentTracker:
    """Thread-safe notes and screenshots, with publish-once bookkeeping.

    :meth:`take_delta` returns items not yet attached to a queue message.
    :meth:`full_set` returns every item (used for the single end-of-session
    ``transcribe-diarize`` message) and marks them published.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.notes: List[Note] = []
        self.shots: List[Shot] = []
        self._published: set = set()

    def add_note(
        self,
        text: str,
        at: Optional[str] = None,
        offset_sec: Optional[float] = None,
    ) -> Note:
        note = Note(
            id=new_attachment_id(),
            at=at or iso_now(),
            text=text,
            offset_sec=offset_sec,
        )
        with self._lock:
            self.notes.append(note)
        return note

    def add_shot(self, shot: Shot) -> Shot:
        with self._lock:
            self.shots.append(shot)
        return shot

    def take_delta(self, with_files: bool = False) -> Tuple[List[dict], List[dict]]:
        """Return and mark unpublished notes and screenshots.

        *with_files* adds the local ``_file`` of screenshots that are not on S3
        yet, for the outbox (which removes it again before sending).
        """
        with self._lock:
            notes = [n for n in self.notes if n.id not in self._published]
            shots = [s for s in self.shots if s.id not in self._published]
            self._published.update(n.id for n in notes)
            self._published.update(s.id for s in shots)
        rows = [s.to_payload() for s in shots]
        if with_files:
            for row, shot in zip(rows, shots):
                if not shot.s3_uri and shot.local_path:
                    row["_file"] = shot.local_path
        return [n.to_payload() for n in notes], rows

    def full_set(self) -> Tuple[List[dict], List[dict]]:
        """Return every note and screenshot and mark them published."""
        with self._lock:
            notes = list(self.notes)
            shots = list(self.shots)
            self._published.update(n.id for n in notes)
            self._published.update(s.id for s in shots)
        return [n.to_payload() for n in notes], [s.to_payload() for s in shots]

    def snapshot(self) -> Tuple[List[Note], List[Shot]]:
        with self._lock:
            return list(self.notes), list(self.shots)


def build_transcribe_diarize_payload(
    session: str,
    audio_paths: Sequence[str],
    transcribe_config: Optional[dict],
    annotations: Optional[Sequence[dict]] = None,
    screenshots: Optional[Sequence[dict]] = None,
    chain_agent: Optional[ChainAgent] = None,
    kind: Optional[str] = None,
) -> Dict[str, Any]:
    """Build one ``transcribe-diarize`` message.

    Annotation and screenshot lists are included only when non-empty.
    When *chain_agent* is not ``None``, it is set on the payload (use
    :data:`CHAIN_AGENT_OFF` for intermediate chunks and
    :data:`CHAIN_AGENT_SESSION_COMPLETED` on finalize). *kind* (``ambient``)
    labels the session server-side; omitted for manual takes so older
    consumers see the same object.
    """
    td = transcribe_config or {}
    payload: Dict[str, Any] = {
        "command": "transcribe-diarize",
        "audio_paths": list(audio_paths),
        "threshold": td.get("threshold", 0.2),
        "cross_file_threshold": td.get("cross_file_threshold", 0.2),
        "session": session,
        "device": td.get("device", "cpu"),
    }
    for key in TRANSCRIBE_PASSTHROUGH_KEYS:
        value = td.get(key)
        if value is not None and value != "":
            payload[key] = value
    if chain_agent is not None:
        payload["chain_agent"] = chain_agent
    if kind:
        payload["kind"] = kind
    if annotations:
        payload["annotations"] = list(annotations)
    if screenshots:
        payload["screenshots"] = list(screenshots)
    return payload


def diarize_mode_of(job_config: Optional[dict]) -> str:
    td = (job_config or {}).get("transcribe_diarize") or {}
    return td.get("mode", DIARIZE_END_OF_SESSION)


def chunk_payload(
    session: str, uri: str, job_config: Optional[dict],
    notes: Sequence[dict] = (), shots: Sequence[dict] = (),
) -> Dict[str, Any]:
    """``per_chunk``: one message per uploaded chunk, with the notes and
    screenshots taken since the previous one. It never chains item extraction."""
    return build_transcribe_diarize_payload(
        session=session, audio_paths=[uri],
        transcribe_config=(job_config or {}).get("transcribe_diarize"),
        annotations=notes, screenshots=shots, chain_agent=CHAIN_AGENT_OFF,
    )


def closing_payloads(
    session: str, uris: Sequence[str], job_config: Optional[dict],
    chunk_notes: Sequence[dict] = (), chunk_shots: Sequence[dict] = (),
    notes: Sequence[dict] = (), shots: Sequence[dict] = (),
) -> List[Dict[str, Any]]:
    """The messages that end a take, in order. Empty when no audio was uploaded.

    ``per_chunk`` sends the last chunk again (a no-op for the transcript) so
    ``session_completed`` runs exactly once per take. ``end_of_session`` sends
    every chunk with all notes. ``analyze`` and ``sync-siyuan`` follow when
    configured and never carry notes.
    """
    if not uris:
        return []
    cfg = job_config or {}
    per_chunk = diarize_mode_of(cfg) == DIARIZE_PER_CHUNK
    out = [build_transcribe_diarize_payload(
        session=session,
        audio_paths=[uris[-1]] if per_chunk else list(uris),
        transcribe_config=cfg.get("transcribe_diarize"),
        annotations=list(notes) if per_chunk else [*chunk_notes, *notes],
        screenshots=list(shots) if per_chunk else [*chunk_shots, *shots],
        chain_agent=CHAIN_AGENT_SESSION_COMPLETED,
    )]
    analyze = cfg.get("analyze")
    if analyze is not None:
        out.append({
            "command": "analyze", "session": session,
            "mode": analyze.get("mode", "summary"), "model": analyze.get("model", "gpt-4o"),
        })
    if cfg.get("sync_siyuan") is not None:
        out.append({"command": "sync-siyuan", "session": session})
    return out
