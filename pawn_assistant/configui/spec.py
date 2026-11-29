"""Settings schema for the HUD settings UI: sections of typed fields over a YAML file.

Deliberately dependency-free (no pydantic): pawnai-recorder vendors a copy of this
file (pawnai_recorder/server/configspec.py) so both daemons describe their config
the same way. Keep the two copies in sync.

A field is addressed by its dotted path: ``f"{section.path}.{field.key}"``
(``wake.threshold``, ``commands.radio.volume``). The UI renders forms from
:func:`describe`; edits come back as ``{path: value}`` and go through
:func:`validate_changes` before anything is written.

``apply`` says when an edit takes effect:

* ``live``          applied to the running process right away
* ``restart``       needs the daemon restarted (the UI offers a button)
* ``next_session``  recorder: used by the next recording session
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

KINDS = ("bool", "int", "float", "str", "text", "enum", "list", "map", "secret", "device")
APPLY = ("live", "restart", "next_session")


@dataclass(frozen=True)
class Field:
    key: str
    kind: str
    default: Any = None
    help: str = ""
    label: str = ""
    apply: str = "restart"
    nullable: bool = False
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    unit: str = ""
    options: tuple = ()  # enum choices (or suggestions when free=True)
    free: bool = False  # enum: any string allowed besides the options
    null_label: str = ""  # how the UI names None ("auto", "off", "default")
    widget: str = ""  # custom UI widget id
    advanced: bool = False

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"{self.key}: unknown kind {self.kind}")
        if self.apply not in APPLY:
            raise ValueError(f"{self.key}: unknown apply {self.apply}")


@dataclass(frozen=True)
class Section:
    path: str
    title: str
    fields: tuple[Field, ...]
    help: str = ""
    group: str = ""

    def full(self, f: Field) -> str:
        return f"{self.path}.{f.key}"


@dataclass
class Schema:
    daemon: str
    sections: tuple[Section, ...]
    _index: dict[str, tuple[Section, Field]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        for sec in self.sections:
            for f in sec.fields:
                self._index[sec.full(f)] = (sec, f)

    def field(self, path: str) -> Optional[Field]:
        hit = self._index.get(path)
        return hit[1] if hit else None

    def paths(self) -> Iterable[str]:
        return self._index.keys()

    # ---------------------------------------------------------------- describe

    def describe(self) -> dict[str, Any]:
        return {
            "daemon": self.daemon,
            "sections": [
                {
                    "path": s.path,
                    "title": s.title,
                    "help": s.help,
                    "group": s.group,
                    "fields": [_describe_field(s, f) for f in s.fields],
                }
                for s in self.sections
            ],
        }

    # ---------------------------------------------------------------- values

    def read(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        """Current values from a parsed YAML mapping: ``{path: {value, set}}``.

        ``set`` is False when the key is absent (the default applies). Secrets never
        leave the process: their ``value`` is None and ``set`` says whether one exists.
        """
        out: dict[str, Any] = {}
        for path, (_sec, f) in self._index.items():
            present, value = dig(raw, path)
            if f.kind == "secret":
                out[path] = {"value": None, "set": bool(present and value)}
            else:
                out[path] = {"value": value if present else f.default, "set": present}
        return out

    def validate_changes(
        self, changes: Mapping[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Coerce ``{path: value}``; unknown paths and bad values become errors."""
        ok: dict[str, Any] = {}
        errors: dict[str, str] = {}
        for path, value in changes.items():
            f = self.field(path)
            if f is None:
                errors[path] = "unknown setting"
                continue
            try:
                ok[path] = coerce(f, value)
            except ValueError as exc:
                errors[path] = str(exc)
        return ok, errors

    def apply_levels(self, paths: Iterable[str]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {a: [] for a in APPLY}
        for p in paths:
            f = self.field(p)
            if f is not None:
                out[f.apply].append(p)
        return out


def _describe_field(sec: Section, f: Field) -> dict[str, Any]:
    d: dict[str, Any] = {
        "path": sec.full(f),
        "key": f.key,
        "kind": f.kind,
        "label": f.label or f.key.replace("_", " "),
        "help": f.help,
        "apply": f.apply,
        "default": None if f.kind == "secret" else f.default,
        "nullable": f.nullable,
    }
    for name in ("min", "max", "step"):
        if getattr(f, name) is not None:
            d[name] = getattr(f, name)
    for name in ("unit", "widget", "null_label"):
        if getattr(f, name):
            d[name] = getattr(f, name)
    if f.options:
        d["options"] = list(f.options)
        d["free"] = f.free
    if f.advanced:
        d["advanced"] = True
    return d


def dig(raw: Any, path: str) -> tuple[bool, Any]:
    node = raw
    for part in path.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return False, None
        node = node[part]
    return True, node


_BOOL_TRUE = {"true", "yes", "on", "1"}
_BOOL_FALSE = {"false", "no", "off", "0"}


def coerce(f: Field, value: Any) -> Any:
    """Validate one value for ``f``; returns the value to write or raises ValueError."""
    if value is None:
        if f.nullable:
            return None
        raise ValueError("required")
    k = f.kind
    if k == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in _BOOL_TRUE | _BOOL_FALSE:
            return value.strip().lower() in _BOOL_TRUE
        raise ValueError("expected true/false")
    if k in ("int", "float"):
        if isinstance(value, bool):
            raise ValueError("expected a number")
        try:
            num = float(value)
        except (TypeError, ValueError):
            raise ValueError("expected a number") from None
        if k == "int":
            if num != int(num):
                raise ValueError("expected a whole number")
            num = int(num)
        if f.min is not None and num < f.min:
            raise ValueError(f"must be ≥ {_fmt(f.min)}")
        if f.max is not None and num > f.max:
            raise ValueError(f"must be ≤ {_fmt(f.max)}")
        return num
    if k in ("str", "text", "secret"):
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise ValueError("expected text")
        return str(value) if k != "str" else str(value).strip()
    if k == "enum":
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise ValueError("expected one of the options")
        s = str(value).strip()
        if f.free or s in [str(o) for o in f.options]:
            return _restore_type(f.options, s)
        raise ValueError(f"one of: {', '.join(map(str, f.options))}")
    if k == "device":
        if isinstance(value, bool):
            raise ValueError("expected a device index or name")
        if isinstance(value, (int, float)):
            if value < 0 or value != int(value):
                raise ValueError("expected a device index")
            return int(value)
        s = str(value).strip()
        if re.fullmatch(r"\d+", s):
            return int(s)
        if not s:
            raise ValueError("expected a device index or name")
        return s
    if k == "list":
        if isinstance(value, str) and value in f.options:
            return value  # sentinel such as "all"
        if isinstance(value, str):
            value = [v for v in (x.strip() for x in value.split(",")) if v]
        if not isinstance(value, (list, tuple)):
            raise ValueError("expected a list")
        out = []
        for item in value:
            if not isinstance(item, (str, int, float)) or isinstance(item, bool):
                raise ValueError("list items must be text")
            item = str(item).strip()
            if item:
                out.append(item)
        return out
    if k == "map":
        if not isinstance(value, Mapping):
            raise ValueError("expected key → value pairs")
        out_map: dict[str, Any] = {}
        for key, item in value.items():
            key = str(key).strip()
            if not key:
                raise ValueError("empty key")
            if not isinstance(item, (str, int, float)) or isinstance(item, bool):
                raise ValueError(f"{key}: value must be text")
            out_map[key] = str(item).strip()
        return out_map
    raise ValueError(f"unsupported kind {k}")  # pragma: no cover


def _restore_type(options: tuple, s: str) -> Any:
    for o in options:
        if str(o) == s:
            return o
    return s


def _fmt(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)
