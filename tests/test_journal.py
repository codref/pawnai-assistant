"""Turn journal: one record per turn, readable by `pawn-assistant turns`."""

from __future__ import annotations

import json

from pawn_assistant.pipeline.journal import TurnJournal, format_record, read_records


class _Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def _records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_a_turn_is_one_record(tmp_path):
    clock = _Clock()
    state = {"floor": None}
    j = TurnJournal(tmp_path, state=lambda: {k: v for k, v in state.items() if v}, clock=clock)
    j.observe({"name": "transcript", "text": "facciamo una conversazione, vorrei capire…", "duration_ms": 40000.0,
               "chunks": 2, "reason": "overflow"})
    j.observe({"name": "intent", "intent": "pawn.start", "source": "fastpath", "rule": "opener+content",
               "slots": {}, "parse_ms": 3.0})
    state["floor"] = "pawn"
    clock.t += 2.5
    j.observe({"name": "reply", "kind": "reply", "text": "Prima frase."})
    j.observe({"name": "reply", "kind": "reply", "text": "Prima frase. Seconda."})
    clock.t += 1.0
    j.end_turn()
    (rec,) = _records(tmp_path / "turns.jsonl")
    assert rec["kind"] == "turn" and rec["start"] == "overflow" and rec["chunks"] == 2
    assert rec["intent"] == "pawn.start" and rec["rule"] == "opener+content"
    assert rec["said"] == "Prima frase. Seconda."
    assert rec["first_reply_ms"] == 2500 and rec["total_ms"] == 3500
    assert rec["before"] == {} and rec["after"] == {"floor": "pawn"}
    text = format_record(rec)
    assert "opener+content" in text and "Seconda" in text


def test_parked_chunks_alerts_and_notes_are_their_own_records(tmp_path):
    j = TurnJournal(tmp_path)
    j.observe({"name": "transcript", "text": "prima parte", "parked": True})
    j.observe({"name": "reply", "kind": "alert", "text": "È tutto?"})
    j.note("followup-timeout", owner="pawn")
    kinds = [r["kind"] for r in _records(tmp_path / "turns.jsonl")]
    assert kinds == ["park", "alert", "note"]


def test_dropped_turn_says_why(tmp_path):
    j = TurnJournal(tmp_path)
    j.observe({"name": "transcript", "text": "grazie"})
    j.end_turn("dropped as noise (hallucination)")
    j.end_turn()  # the loop's own end of turn: nothing left to write
    (rec,) = _records(tmp_path / "turns.jsonl")
    assert rec["end"] == "dropped as noise (hallucination)" and "intent" not in rec


def test_rotation_and_reading_back(tmp_path):
    j = TurnJournal(tmp_path, max_bytes=200)
    for i in range(20):
        j.observe({"name": "transcript", "text": f"turno {i}"})
        j.end_turn()
    assert (tmp_path / "turns.jsonl.1").exists()
    last = read_records(tmp_path / "turns.jsonl", 3)
    assert [r["heard"] for r in last] == ["turno 17", "turno 18", "turno 19"]


def test_a_broken_state_callback_never_breaks_the_turn(tmp_path):
    def boom():
        raise RuntimeError("x")

    j = TurnJournal(tmp_path, state=boom)
    j.observe({"name": "transcript", "text": "ciao"})
    j.end_turn()
    assert _records(tmp_path / "turns.jsonl")[0]["heard"] == "ciao"
