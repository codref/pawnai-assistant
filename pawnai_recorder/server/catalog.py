"""Build a session catalog from ``recordings.jsonl`` and the live snapshot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

_UPLOADED = ("uploaded", "diarize_published")


def load_catalog(log_path: Path) -> List[dict]:
    """Return sessions from the JSONL log, newest start time first.

    Missing or empty logs yield an empty list. Lines that are not JSON are
    skipped. Chunk upload state comes from ``s3_uploaded``.
    """
    path = Path(log_path)
    if not path.is_file():
        return []

    sessions: Dict[str, dict] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        session_id = record.get("session_id")
        if not session_id:
            continue
        session = sessions.get(session_id)
        if session is None:
            session = _blank(str(session_id))
            sessions[session_id] = session
        _apply_record(session, record)

    ordered = list(sessions.values())
    for session in ordered:
        session["take_ids"] = [session["session_id"]]
        _finish(session)
    ordered.sort(key=lambda item: item.get("started_at") or "", reverse=True)
    return _group_by_name(ordered)


def overlay_live(sessions: List[dict], snapshot: Optional[dict]) -> List[dict]:
    """Merge the open take into *sessions*.

    Chunks are matched by filename so earlier takes kept in the process
    snapshot are not attached to the current session id. The recording take
    is moved to the front of the list.
    """
    if not snapshot:
        return sessions
    session_id = str(snapshot.get("session_id") or "")
    if not session_id:
        return sessions

    found: Optional[dict] = None
    rest: List[dict] = []
    label = str(snapshot.get("session_label") or "")
    for session in sessions:
        take_ids = session.get("take_ids") or []
        same_take = session.get("session_id") == session_id or session_id in take_ids
        if same_take:
            found = session
        else:
            rest.append(session)
    if found is None and label:
        still: List[dict] = []
        for session in rest:
            if session.get("session_label") == label and found is None:
                found = session
            else:
                still.append(session)
        rest = still
    if found is None:
        found = _blank(session_id)
        found["session_label"] = label or session_id
        found["device_name"] = snapshot.get("device_name") or ""
        found["take_ids"] = [session_id]
    elif session_id and session_id not in (found.get("take_ids") or []):
        found["take_ids"] = list(found.get("take_ids") or []) + [session_id]
        found["session_id"] = session_id

    recording = bool(snapshot.get("recording"))
    found["recording"] = recording
    label = snapshot.get("session_label")
    if label:
        found["session_label"] = label
        if label != session_id:
            found["named"] = True
    if snapshot.get("device_name"):
        found["device_name"] = snapshot["device_name"]
    found["elapsed_sec"] = float(snapshot.get("elapsed_sec") or 0)
    found["db"] = float(snapshot.get("db") or 0)
    found["last_error"] = snapshot.get("last_error")
    if recording:
        found["ended_at"] = None
        found["total_duration_sec"] = found["elapsed_sec"]

    by_key = {_chunk_identity(chunk): chunk for chunk in found["chunks"]}
    for chunk in snapshot.get("chunks") or []:
        file_path = str(chunk.get("file_path") or "")
        if not _belongs(file_path, session_id):
            continue
        index = int(chunk["index"])
        previous = by_key.get(_chunk_identity({"file_path": file_path, "chunk_index": index}), {})
        status = str(chunk.get("status") or previous.get("status") or "saved")
        key = chunk.get("s3_object_key")
        if key is None:
            key = previous.get("s3_object_key")
        merged = {
            "chunk_index": index,
            "file_path": file_path or previous.get("file_path") or "",
            "filename": Path(file_path or previous.get("file_path") or "").name,
            "duration_sec": float(
                chunk.get("duration_sec")
                if chunk.get("duration_sec") is not None
                else previous.get("duration_sec") or 0
            ),
            "started_at": previous.get("started_at"),
            "s3_object_key": key,
            "s3_uploaded": status in _UPLOADED,
            "status": status,
        }
        by_key[_chunk_identity(merged)] = merged
    found["chunks"] = list(by_key.values())

    known_elsewhere = {
        note["id"]
        for session in rest
        for note in session.get("notes") or []
        if note.get("id")
    }
    notes_by_id = {note["id"]: note for note in found["notes"] if note.get("id")}
    for note in snapshot.get("notes") or []:
        note_id = note.get("id")
        if not note_id or note_id in known_elsewhere:
            continue
        current = notes_by_id.get(note_id, {})
        notes_by_id[note_id] = {
            "id": note_id,
            "at": note.get("at") or current.get("at"),
            "text": note.get("text") or current.get("text") or "",
            "offset_sec": note.get("offset_sec", current.get("offset_sec")),
        }
    found["notes"] = list(notes_by_id.values())
    _finish(found)

    if recording:
        return [found] + rest
    return _insert_sorted(found, rest)


def _insert_sorted(found: dict, rest: List[dict]) -> List[dict]:
    combined = rest + [found]
    combined.sort(key=lambda item: item.get("started_at") or "", reverse=True)
    return combined


def _blank(session_id: str) -> dict:
    return {
        "session_id": session_id,
        "session_label": session_id,
        "conversation_id": None,
        "device_id": None,
        "device_name": "",
        "format": None,
        "started_at": None,
        "ended_at": None,
        "total_duration_sec": 0.0,
        "chunk_count": 0,
        "uploaded_count": 0,
        "recording": False,
        "elapsed_sec": 0.0,
        "db": 0.0,
        "last_error": None,
        "chunks": [],
        "notes": [],
        "screenshots": [],
        "take_ids": [session_id],
        "named": False,
        "kind": "manual",
    }


def _apply_record(session: dict, record: dict) -> None:
    kind = record.get("type")
    if kind == "session" and record.get("event") == "start":
        session["conversation_id"] = record.get("conversation_id")
        session["device_id"] = record.get("device_id")
        session["device_name"] = record.get("device_name") or ""
        session["format"] = record.get("format")
        session["started_at"] = record.get("started_at")
        if record.get("kind"):
            session["kind"] = str(record["kind"])
        label = record.get("session_label")
        if label:
            session["session_label"] = str(label)
            session["named"] = True
        return
    if kind == "session" and record.get("event") == "end":
        session["ended_at"] = record.get("ended_at")
        session["total_duration_sec"] = float(record.get("total_duration_sec") or 0)
        return
    if kind == "chunk":
        chunk = _chunk_from_log(record)
        for i, known in enumerate(session["chunks"]):
            if chunk["filename"] and known["filename"] == chunk["filename"]:
                if chunk["s3_uploaded"] or not known["s3_uploaded"]:
                    session["chunks"][i] = chunk  # logged at save, then after the upload
                return
        session["chunks"].append(chunk)
        return
    if kind == "note":
        session["notes"].append({
            "id": record.get("id"),
            "at": record.get("at"),
            "text": record.get("text") or "",
            "offset_sec": None,
        })
        return
    if kind == "screenshot":
        session["screenshots"].append({
            "id": record.get("id"),
            "at": record.get("at"),
            "file_path": record.get("file_path") or "",
            "output": record.get("output") or "",
            "s3_object_key": record.get("s3_object_key"),
            "s3_uri": record.get("s3_uri"),
        })


def _chunk_from_log(record: dict) -> dict:
    uploaded = bool(record.get("s3_uploaded"))
    file_path = str(record.get("file_path") or "")
    return {
        "chunk_index": int(record.get("chunk_index") or 0),
        "file_path": file_path,
        "filename": Path(file_path).name,
        "duration_sec": float(record.get("duration_sec") or 0),
        "started_at": record.get("started_at"),
        "s3_object_key": record.get("s3_object_key"),
        "s3_uploaded": uploaded,
        "status": "uploaded" if uploaded else "saved",
    }


def _finish(session: dict) -> None:
    keyed: Dict[str, dict] = {}
    for chunk in session["chunks"]:
        keyed[_chunk_identity(chunk)] = chunk
    session["chunks"] = sorted(
        keyed.values(),
        key=lambda chunk: (
            chunk.get("started_at") or "9999",
            int(chunk.get("chunk_index") or 0),
            chunk.get("filename") or "",
        ),
    )
    session["chunk_count"] = len(session["chunks"])
    session["uploaded_count"] = sum(1 for chunk in session["chunks"] if chunk["s3_uploaded"])
    if not session["recording"] and not session["elapsed_sec"]:
        session["elapsed_sec"] = float(session["total_duration_sec"] or 0)


def _chunk_identity(chunk: dict) -> str:
    path = str(chunk.get("file_path") or "")
    if path:
        return path
    return f"idx:{chunk.get('chunk_index')}"


def _group_by_name(takes: List[dict]) -> List[dict]:
    """Collapse file stems that share a session name. Oldest logs use the stem."""
    groups: Dict[str, dict] = {}
    order: List[str] = []
    for take in takes:
        name = str(take.get("session_label") or take["session_id"])
        group = groups.get(name)
        if group is None:
            group = dict(take)
            group["session_label"] = name
            group["take_ids"] = list(take.get("take_ids") or [take["session_id"]])
            group["chunks"] = list(take["chunks"])
            group["notes"] = list(take["notes"])
            group["screenshots"] = list(take["screenshots"])
            groups[name] = group
            order.append(name)
            continue
        for take_id in take.get("take_ids") or [take["session_id"]]:
            if take_id not in group["take_ids"]:
                group["take_ids"].append(take_id)
        group["chunks"].extend(take["chunks"])
        group["notes"].extend(take["notes"])
        group["screenshots"].extend(take["screenshots"])
        if take.get("named"):
            group["named"] = True
        if take.get("recording"):
            group["recording"] = True
            group["session_id"] = take["session_id"]
    for group in groups.values():
        _finish(group)
    return [groups[name] for name in order]


def _belongs(file_path: str, session_id: str) -> bool:
    return Path(file_path).name.startswith(session_id + "_")


def session_by_id(sessions: List[dict], session_id: str) -> Optional[dict]:
    """Return one catalog row by file id, take id, or session name."""
    for session in sessions:
        if session.get("session_id") == session_id or session.get("session_label") == session_id:
            return session
        if session_id in (session.get("take_ids") or []):
            return session
    return None
