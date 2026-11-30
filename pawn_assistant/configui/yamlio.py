"""Write settings into a YAML file without losing its comments or layout.

Round-trip ruamel.yaml: only the edited keys change, new keys are appended to their
section (created if missing), a ``.bak`` copy of the previous file is kept, and the
write is atomic (temp file + rename). Pawnai-recorder vendors this file too.
"""

from __future__ import annotations

import io
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq


def _yaml() -> YAML:
    y = YAML()  # round-trip
    y.preserve_quotes = True
    y.width = 4096  # never re-wrap long lines
    y.indent(mapping=2, sequence=4, offset=2)
    # Keep `key: null` as written (ruamel's default would leave `key:` empty).
    y.representer.add_representer(
        type(None), lambda r, _d: r.represent_scalar("tag:yaml.org,2002:null", "null")
    )
    return y


def load(path: Path) -> Any:
    if not path.is_file():
        return CommentedMap()
    data = _yaml().load(path.read_text(encoding="utf-8"))
    return data if data is not None else CommentedMap()


def _node(value: Any) -> Any:
    if isinstance(value, Mapping):
        m = CommentedMap()
        for k, v in value.items():
            m[k] = _node(v)
        return m
    if isinstance(value, (list, tuple)):
        seq = CommentedSeq(_node(v) for v in value)
        if all(not isinstance(v, (Mapping, list, tuple)) for v in value):
            seq.fa.set_flow_style()  # [a, b] like the example files
        return seq
    return value


def apply(data: Any, changes: Mapping[str, Any], reset: Iterable[str] = ()) -> Any:
    """Set ``{dotted.path: value}`` and delete ``reset`` paths in ``data`` (in place)."""
    for path, value in changes.items():
        *parents, leaf = path.split(".")
        node = data
        for part in parents:
            child = node.get(part)
            if not isinstance(child, Mapping):
                child = CommentedMap()
                node[part] = child
            node = child
        node[leaf] = _node(value)
    for path in reset:
        *parents, leaf = path.split(".")
        node = data
        for part in parents:
            node = node.get(part) if isinstance(node, Mapping) else None
            if node is None:
                break
        if isinstance(node, Mapping) and leaf in node:
            del node[leaf]
    return data


def dump(data: Any) -> str:
    buf = io.StringIO()
    _yaml().dump(data, buf)
    return buf.getvalue()


def write(path: Path, data: Any) -> Optional[Path]:
    """Atomically replace ``path``; returns the backup path (None for a new file)."""
    text = dump(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.is_file():
        backup = path.with_name(path.name + ".bak")
        shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if path.is_file():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return backup


def restore_backup(path: Path) -> bool:
    backup = path.with_name(path.name + ".bak")
    if not backup.is_file():
        return False
    os.replace(backup, path)
    return True


def import_section(
    target: Path, key: str, source: Path, *, force: bool = False, fix: Optional[Callable[[Any], None]] = None
) -> Optional[Path]:
    """Copy the whole YAML *source* into *target* as top-level ``key:`` (comments kept).

    *fix* may adjust the loaded mapping in place before it is written.

    Raises ``FileExistsError`` when *target* already has ``key`` and not *force*.
    Returns the backup path of *target* (None for a new file).
    """
    data = load(target)
    if key in data and not force:
        raise FileExistsError(f"{target} already has a `{key}:` section")
    incoming = load(source)
    if fix is not None:
        fix(incoming)
    data[key] = incoming
    return write(target, data)
