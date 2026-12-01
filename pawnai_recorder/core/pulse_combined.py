"""The ``combined_io`` PulseAudio/PipeWire bus: mic + speaker mixed into one monitor.

Python port of ``pawnai-recorder/scripts/setup_pulse_combined.sh`` (same sink name,
module arguments, ``default.pa`` markers and PipeWire drop-in, so the two can be mixed):

* :func:`create`   null-sink ``combined_io`` + a loopback from the speaker monitor and
  one from the mic. Without an explicit mic/speaker the loopbacks follow the *default*
  source / sink, so unplugging a headset just moves them to the next device.
* :func:`remove`   unload the loopbacks feeding ``combined_io`` and the null-sink
* :func:`recreate` both, in that order
* :func:`persist` / :func:`unpersist`  load the bus at login: a ``pulse.cmd`` drop-in
  under ``~/.config/pipewire/pipewire-pulse.conf.d`` on PipeWire (which ignores
  ``default.pa``), the marked block in ``~/.config/pulse/default.pa`` on PulseAudio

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
DEFAULT_SOURCE = "@DEFAULT_SOURCE@"
DEFAULT_MONITOR = "@DEFAULT_MONITOR@"
# pipewire-pulse: capture the monitor of the default sink, and keep following it.
_FOLLOW_SINK_PROP = "stream.capture.sink=true"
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
        # Parsed output: keep pactl's labels in English whatever the user's locale.
        env = {**os.environ, "LC_ALL": "C"}
        proc = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=_TIMEOUT_S, env=env)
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


def _is_pipewire() -> bool:
    try:
        return "pipewire" in _pactl("info").lower()
    except PulseError:
        return False


def _feeds_combined(name: str, args: str) -> bool:
    return name == "module-loopback" and _arg(args, "sink") == SINK


def _is_combined_null(name: str, args: str) -> bool:
    return name == "module-null-sink" and _arg(args, "sink_name") == SINK


def _loopback_source(args: str) -> str:
    """What a loopback into ``combined_io`` records: a source name or a default alias."""
    if _FOLLOW_SINK_PROP in args:
        return DEFAULT_MONITOR
    return _arg(args, "source") or DEFAULT_SOURCE


def _role(args: str) -> str:
    return "speaker" if _loopback_source(args).endswith((".monitor", DEFAULT_MONITOR)) else "mic"


def _descriptions(kind: str) -> dict[str, str]:
    """``name -> Description`` from ``pactl list <kind>`` (best effort)."""
    out: dict[str, str] = {}
    name = ""
    try:
        text = _pactl("list", kind)
    except PulseError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Name:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("Description:") and name:
            out[name] = line.split(":", 1)[1].strip()
    return out


def list_sources() -> list[dict]:
    """Capture sources for ``parec``: ``{name, description, kind, default}``.

    ``kind`` is ``monitor`` (what a sink plays: calls, media) or ``mic``.
    ``combined_io.monitor`` is always offered (enabling ambient on it creates the bus).
    Raises :class:`PulseError` when pactl is missing or fails.
    """
    names = _sources()
    desc = _descriptions("sources")
    default = _default("source")
    out = []
    for name in names:
        kind = "monitor" if name.endswith(".monitor") else "mic"
        label = desc.get(name) or name
        if name == MONITOR:
            label = "Mic + speaker (combined)"
        out.append({"name": name, "description": label, "kind": kind, "default": name == default})
    if MONITOR not in names:
        out.append({"name": MONITOR, "description": "Mic + speaker (combined)", "kind": "monitor", "default": False})
    return out


# ---------------------------------------------------------------- detection


def _default(kind: str) -> str:
    try:
        return _pactl(f"get-default-{kind}").strip()
    except PulseError:
        return ""


def detect(mic: Optional[str] = None, speaker: Optional[str] = None) -> tuple[str, str]:
    """``(mic source, speaker sink)``: the given ones, else the current defaults.

    Falls back to the first real sink / non-monitor source when there is no usable
    default (the first-listed devices are often HDMI outputs / an empty headset jack).
    """
    if not speaker:
        sinks = [s for s in _sinks() if s != SINK]
        default = _default("sink")
        speaker = default if default in sinks else next(iter(sinks), "")
    if not mic:
        sources = [s for s in _sources() if not s.endswith(".monitor")]
        default = _default("source")
        mic = default if default in sources else next(iter(sources), "")
    if not speaker:
        raise PulseError("no real output sink found")
    if not mic:
        raise PulseError("no real input source (microphone) found")
    return mic, speaker


def _monitor_of(speaker: str) -> str:
    return speaker if speaker.endswith(".monitor") else f"{speaker}.monitor"


def _loopback_args(role: str, device: Optional[str], pipewire: bool) -> list[str]:
    """module-loopback arguments; ``device`` None = follow the default source / sink."""
    tail = [f"sink={SINK}", f"latency_msec={LATENCY_MS}", "sink_dont_move=true"]
    if device:
        src = _monitor_of(device) if role == "speaker" else device
        return [f"source={src}", *tail]
    if role == "mic":
        return tail
    if pipewire:
        return [*tail, f"source_output_properties={_FOLLOW_SINK_PROP}"]
    return [f"source={DEFAULT_MONITOR}", *tail]  # PulseAudio resolves this once, at load


# ---------------------------------------------------------------- status


def pipewire_config_file() -> Path:
    return Path(os.path.expanduser("~")) / ".config" / "pipewire" / "pipewire-pulse.conf.d" / "pawnai-combined-io.conf"


def pulse_config_file() -> Path:
    return Path(os.path.expanduser("~")) / ".config" / "pulse" / "default.pa"


def config_file(pipewire: Optional[bool] = None) -> Path:
    if pipewire is None:
        pipewire = _is_pipewire()
    return pipewire_config_file() if pipewire else pulse_config_file()


def is_persisted() -> bool:
    if pipewire_config_file().is_file():
        return True
    path = pulse_config_file()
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
            {"module": mid, "source": _loopback_source(args), "role": _role(args)}
            for mid, name, args in _modules()
            if _feeds_combined(name, args)
        ]
    except PulseError as exc:
        result["available"] = not exc.missing
        result["error"] = exc.message
    return result


# ---------------------------------------------------------------- actions


def create(mic: Optional[str] = None, speaker: Optional[str] = None) -> dict:
    """Load whatever of the bus is missing. Returns :func:`status` plus ``steps``.

    ``mic`` / ``speaker`` pin the loopbacks to those devices; left empty they follow
    the default source / sink. Idempotent: an existing bus is left as is.
    """
    pipewire = _is_pipewire()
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

    present = {_role(args): _loopback_source(args) for _, name, args in _modules() if _feeds_combined(name, args)}
    for role, device in (("speaker", speaker), ("mic", mic)):
        if role in present:
            steps.append(f"{role} loopback from {present[role]} already exists")
            continue
        args = _loopback_args(role, device, pipewire)
        _pactl("load-module", "module-loopback", *args)
        steps.append(f"{role} loopback from {_loopback_source(' '.join(args))}")

    # WirePlumber may restore a saved muted / 0% state for combined_io.
    for cmd in (("set-sink-mute", SINK, "0"), ("set-sink-volume", SINK, "100%")):
        try:
            _pactl(*cmd)
        except PulseError:
            pass

    if mic:
        _pactl("set-default-source", mic)
        steps.append(f"default source {mic}")

    if not pipewire:  # pipewire-pulse has no module-suspend-on-idle; loopbacks keep nodes awake
        suspend = [(mid, args) for mid, name, args in _modules() if name == "module-suspend-on-idle"]
        if any(_arg(args, "timeout") == "0" for _, args in suspend):
            steps.append("auto-suspend already off")
        else:
            for mid, _ in suspend:
                try:
                    _pactl("unload-module", mid)
                except PulseError:
                    pass
            try:
                _pactl("load-module", "module-suspend-on-idle", "timeout=0")
                steps.append("auto-suspend off")
            except PulseError as exc:
                steps.append(f"auto-suspend unchanged ({exc.message})")

    out = status()
    out.update({"steps": steps, "mic": mic or DEFAULT_SOURCE, "speaker": speaker or DEFAULT_MONITOR})
    return out


def remove() -> dict:
    """Unload the loopbacks into ``combined_io``, then the null-sink."""
    steps: list[str] = []
    modules = _modules()
    for mid, name, args in modules:
        if _feeds_combined(name, args):
            _pactl("unload-module", mid)
            steps.append(f"unloaded loopback #{mid} ({_loopback_source(args)})")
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


# ---------------------------------------------------------------- persistence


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


def _null_sink_args() -> str:
    return f"module-null-sink sink_name={SINK} sink_properties=device.description={DESCRIPTION}"


def _write_pipewire(mic: Optional[str], speaker: Optional[str], stamp: str) -> Path:
    path = pipewire_config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    cmds = [_null_sink_args()] + [
        "module-loopback " + " ".join(_loopback_args(role, dev, True))
        for role, dev in (("speaker", speaker), ("mic", mic))
    ]
    body = "\n".join(f'    {{ cmd = "load-module" args = "{c}" flags = [ "nofail" ] }}' for c in cmds)
    path.write_text(
        f"# Created by PAWN (pawnai_recorder.core.pulse_combined) on {stamp}\n"
        "# Combined mic + speaker recording bus; loaded by pipewire-pulse at login.\n"
        "# Loopbacks without a source follow the default mic / speaker.\n"
        f"pulse.cmd = [\n{body}\n]\n",
        encoding="utf-8",
    )
    return path


def _write_pulse(mic: Optional[str], speaker: Optional[str], stamp: str) -> Path:
    path = pulse_config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = [
        "",
        MARKER,
        f"# Created by PAWN (pawnai_recorder.core.pulse_combined) on {stamp}",
        "# Combined mic + speaker recording bus.",
        "# The monitor source is marked device.class=abstract so browsers skip it as a mic candidate.",
        f"load-module {_null_sink_args()}",
        f"update-source-proplist {MONITOR} device.class=abstract",
        "load-module module-loopback " + " ".join(_loopback_args("speaker", speaker, False)),
        "load-module module-loopback " + " ".join(_loopback_args("mic", mic, False)),
    ]
    if mic:
        lines.append(f"set-default-source {mic}")
    lines += ["load-module module-suspend-on-idle timeout=0", MARKER_END, ""]
    path.write_text(_strip_block(existing) + "\n".join(lines), encoding="utf-8")
    return path


def persist(mic: Optional[str] = None, speaker: Optional[str] = None) -> dict:
    """Load the bus at every login, following the default devices unless pinned."""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    if _is_pipewire():
        path = _write_pipewire(mic, speaker, stamp)
    else:
        path = _write_pulse(mic, speaker, stamp)
    out = status()
    out.update({"steps": [f"wrote {path}"], "mic": mic or DEFAULT_SOURCE, "speaker": speaker or DEFAULT_MONITOR})
    return out


def unpersist() -> dict:
    steps: list[str] = []
    pw = pipewire_config_file()
    if pw.is_file():
        pw.unlink()
        steps.append(f"removed {pw}")
    path = pulse_config_file()
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        if MARKER in text:
            path.write_text(_strip_block(text), encoding="utf-8")
            steps.append(f"removed the block from {path}")
    out = status()
    out["steps"] = steps or ["nothing persisted"]
    return out


ACTIONS = {
    "create": create,
    "recreate": recreate,
    "remove": remove,
    "persist": persist,
    "unpersist": unpersist,
}
LIVE_ACTIONS = {"create", "recreate", "remove"}  # change the running audio graph
