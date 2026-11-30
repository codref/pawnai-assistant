"""The ``combined_io`` PulseAudio/PipeWire bus: mic + speaker mixed into one monitor.

Python port of ``pawnai-recorder/scripts/setup_pulse_combined.sh`` (same sink name,
module arguments and ``default.pa`` markers, so the two can be mixed):

* :func:`create`   null-sink ``combined_io`` + a loopback from the speaker monitor and
  one from the mic, default source pinned to the mic, auto-suspend off
* :func:`remove`   unload the loopbacks feeding ``combined_io`` and the null-sink
* :func:`recreate` both, in that order
* :func:`persist` / :func:`unpersist`  the marked block in ``~/.config/pulse/default.pa``

Record from ``combined_io.monitor``.
"""

from __future__ import annotations

import datetime
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

SINK = "combined_io"
MONITOR = f"{SINK}.monitor"
DESCRIPTION = "Combined_Mic_and_Speaker"
LATENCY_MS = 20
MARKER = "# == pawnai-recorder combined_io begin =="
MARKER_END = "# == pawnai-recorder combined_io end =="
_TIMEOUT_S = 5.0


class PulseError(Exception):
    """A pactl call failed. ``missing`` is True when pactl is not installed."""

    def __init__(self, message: str, missing: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.missing = missing


def is_combined(sink: Optional[str]) -> bool:
    return (sink or "") in (SINK, MONITOR)


# ---------------------------------------------------------------- pactl


def _pactl(*args: str) -> str:
    if shutil.which("pactl") is None:
        raise PulseError("pactl not found (install pulseaudio-utils / pipewire-pulse)", missing=True)
    try:
        proc = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise PulseError(f"pactl {' '.join(args)} timed out") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        raise PulseError(f"pactl {' '.join(args)}: {detail}")
    return proc.stdout


def _rows(kind: str) -> list[list[str]]:
    return [line.split("\t") for line in _pactl("list", "short", kind).splitlines() if line.strip()]


def _sinks() -> list[str]:
    return [r[1] for r in _rows("sinks") if len(r) > 1]


def _sources() -> list[str]:
    return [r[1] for r in _rows("sources") if len(r) > 1]


def _modules() -> list[tuple[str, str, str]]:
    """``(id, name, args)`` per loaded module."""
    out = []
    for r in _rows("modules"):
        if len(r) >= 2:
            out.append((r[0], r[1], r[2] if len(r) > 2 else ""))
    return out


def _arg(args: str, key: str) -> str:
    m = re.search(rf"(?:^|\s){re.escape(key)}=(\"[^\"]*\"|\S+)", args)
    return m.group(1).strip('"') if m else ""


def _feeds_combined(name: str, args: str) -> bool:
    return name == "module-loopback" and _arg(args, "sink") == SINK


def _is_combined_null(name: str, args: str) -> bool:
    return name == "module-null-sink" and _arg(args, "sink_name") == SINK


# ---------------------------------------------------------------- detection


def detect(mic: Optional[str] = None, speaker: Optional[str] = None) -> tuple[str, str]:
    """``(mic source, speaker sink)``: the given ones, else the script's picks.

    Speaker: the first sink that is not ``combined_io``. Mic: the first source that
    is not a monitor.
    """
    if not speaker:
        speaker = next((s for s in _sinks() if s != SINK), "")
    if not mic:
        mic = next((s for s in _sources() if not s.endswith(".monitor")), "")
    if not speaker:
        raise PulseError("no real output sink found")
    if not mic:
        raise PulseError("no real input source (microphone) found")
    return mic, speaker


def _monitor_of(speaker: str) -> str:
    return speaker if speaker.endswith(".monitor") else f"{speaker}.monitor"


# ---------------------------------------------------------------- status


def config_file() -> Path:
    return Path(os.path.expanduser("~")) / ".config" / "pulse" / "default.pa"


def is_persisted() -> bool:
    path = config_file()
    try:
        return path.is_file() and MARKER in path.read_text(encoding="utf-8")
    except OSError:
        return False


def status() -> dict:
    """What is loaded now. Never raises: a missing pactl shows as ``available: False``."""
    result: dict = {
        "available": True,
        "sink": SINK,
        "monitor": MONITOR,
        "active": False,
        "loopbacks": [],
        "persisted": is_persisted(),
        "config_file": str(config_file()),
        "error": None,
    }
    try:
        result["active"] = SINK in _sinks()
        result["loopbacks"] = [
            {"module": mid, "source": _arg(args, "source")}
            for mid, name, args in _modules()
            if _feeds_combined(name, args)
        ]
    except PulseError as exc:
        result["available"] = not exc.missing
        result["error"] = exc.message
    return result


# ---------------------------------------------------------------- actions


def create(mic: Optional[str] = None, speaker: Optional[str] = None) -> dict:
    """Load whatever of the bus is missing. Returns :func:`status` plus ``steps``."""
    mic, speaker = detect(mic, speaker)
    monitor = _monitor_of(speaker)
    steps: list[str] = []

    if SINK in _sinks():
        steps.append(f"{SINK} already exists")
    else:
        _pactl(
            "load-module", "module-null-sink",
            f"sink_name={SINK}",
            f"sink_properties=device.description={DESCRIPTION}",
        )
        try:  # browsers skip abstract sources as mic candidates
            _pactl("update-source-proplist", MONITOR, "device.class=abstract")
        except PulseError:
            pass
        steps.append(f"created {SINK}")

    feeding = {_arg(args, "source") for _, name, args in _modules() if _feeds_combined(name, args)}
    for source, what in ((monitor, "speaker"), (mic, "mic")):
        if source in feeding:
            steps.append(f"{what} loopback from {source} already exists")
            continue
        _pactl(
            "load-module", "module-loopback",
            f"source={source}", f"sink={SINK}", f"latency_msec={LATENCY_MS}",
        )
        steps.append(f"{what} loopback from {source}")

    _pactl("set-default-source", mic)
    steps.append(f"default source {mic}")

    suspend = [(mid, args) for mid, name, args in _modules() if name == "module-suspend-on-idle"]
    if any(_arg(args, "timeout") == "0" for _, args in suspend):
        steps.append("auto-suspend already off")
    else:
        for mid, _ in suspend:
            try:
                _pactl("unload-module", mid)
            except PulseError:
                pass
        _pactl("load-module", "module-suspend-on-idle", "timeout=0")
        steps.append("auto-suspend off")

    out = status()
    out.update({"steps": steps, "mic": mic, "speaker": speaker})
    return out


def remove() -> dict:
    """Unload the loopbacks into ``combined_io``, then the null-sink."""
    steps: list[str] = []
    modules = _modules()
    for mid, name, args in modules:
        if _feeds_combined(name, args):
            _pactl("unload-module", mid)
            steps.append(f"unloaded loopback #{mid} ({_arg(args, 'source')})")
    for mid, name, args in modules:
        if _is_combined_null(name, args):
            _pactl("unload-module", mid)
            steps.append(f"unloaded {SINK} #{mid}")
    if not steps:
        steps.append(f"{SINK} was not loaded")
    out = status()
    out["steps"] = steps
    return out


def recreate(mic: Optional[str] = None, speaker: Optional[str] = None) -> dict:
    removed = remove()["steps"]
    out = create(mic, speaker)
    out["steps"] = removed + out["steps"]
    return out


# ---------------------------------------------------------------- default.pa


def _strip_block(text: str) -> str:
    lines, out, inside = text.splitlines(keepends=True), [], False
    for line in lines:
        if line.strip() == MARKER:
            inside = True
            continue
        if inside and line.strip() == MARKER_END:
            inside = False
            continue
        if not inside:
            out.append(line)
    return "".join(out).rstrip("\n") + ("\n" if out else "")


def persist(mic: Optional[str] = None, speaker: Optional[str] = None) -> dict:
    """Write (or replace) the marked block so the bus survives a PulseAudio restart."""
    mic, speaker = detect(mic, speaker)
    monitor = _monitor_of(speaker)
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    block = "\n".join((
        "",
        MARKER,
        f"# Created by PAWN (pawnai_recorder.core.pulse_combined) on {stamp}",
        "# Combined mic + speaker recording bus.",
        "# The monitor source is marked device.class=abstract so browsers skip it as a mic candidate.",
        f'load-module module-null-sink sink_name={SINK} sink_properties=device.description="{DESCRIPTION}"',
        f"update-source-proplist {MONITOR} device.class=abstract",
        f"load-module module-loopback source={monitor} sink={SINK} latency_msec={LATENCY_MS}",
        f"load-module module-loopback source={mic} sink={SINK} latency_msec={LATENCY_MS}",
        f"set-default-source {mic}",
        "load-module module-suspend-on-idle timeout=0",
        MARKER_END,
        "",
    ))
    path.write_text(_strip_block(existing) + block, encoding="utf-8")
    out = status()
    out.update({"steps": [f"wrote {path}"], "mic": mic, "speaker": speaker})
    return out


def unpersist() -> dict:
    path = config_file()
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        if MARKER in text:
            path.write_text(_strip_block(text), encoding="utf-8")
            out = status()
            out["steps"] = [f"removed the block from {path}"]
            return out
    out = status()
    out["steps"] = [f"no pawnai-recorder block in {path}"]
    return out


ACTIONS = {
    "create": create,
    "recreate": recreate,
    "remove": remove,
    "persist": persist,
    "unpersist": unpersist,
}
LIVE_ACTIONS = {"create", "recreate", "remove"}  # change the running audio graph
