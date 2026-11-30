"""``/config`` routes: read and edit the recorder YAML from the PAWN settings UI.

Edits are written with comments kept (configyaml) and take effect when the service
restarts, which it does by itself once no take is running (``restart_requested``).
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from . import configyaml
from .config_schema import SCHEMA


class ConfigError(Exception):
    def __init__(self, status: int, message: str, detail: Optional[dict] = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.detail = detail or {}


class RecorderSettings:
    def __init__(self, path: Path, is_recording=lambda: False) -> None:
        self.path = Path(path)
        self.is_recording = is_recording
        self.restart_requested = threading.Event()
        self._lock = threading.Lock()

    def get(self) -> dict:
        raw = configyaml.load(self.path)
        return {
            "daemon": "recorder",
            "path": str(self.path),
            "exists": self.path.is_file(),
            "schema": SCHEMA.describe(),
            "values": SCHEMA.read(raw),
            "overridden": [],
            "can_revert": self.path.with_name(self.path.name + ".bak").is_file(),
            "restart_pending": ["*"] if self.restart_requested.is_set() else [],
            "recording": bool(self.is_recording()),
        }

    def validate(self, changes: Mapping[str, Any], reset: Iterable[str] = ()) -> dict:
        reset = list(reset)
        ok, errors = SCHEMA.validate_changes(changes)
        for p in reset:
            if SCHEMA.field(p) is None:
                errors[p] = "unknown setting"
        current = SCHEMA.read(configyaml.load(self.path))
        diff = []
        for p, v in ok.items():
            f = SCHEMA.field(p)
            old = current[p]
            if f is not None and f.kind == "secret":
                diff.append({"path": p, "old": "●●●●" if old["set"] else "", "new": "●●●●" if v else ""})
            elif not old["set"] or old["value"] != v:
                diff.append({"path": p, "old": old["value"], "new": v})
        for p in reset:
            if p in current and current[p]["set"]:
                f = SCHEMA.field(p)
                diff.append({"path": p, "old": current[p]["value"], "new": None if f is None else f.default, "reset": True})
        changed = [d["path"] for d in diff]
        return {"ok": not errors, "errors": errors, "diff": diff, "apply": SCHEMA.apply_levels(changed)}

    def save(self, changes: Mapping[str, Any], reset: Iterable[str] = ()) -> dict:
        reset = list(reset)
        with self._lock:
            check = self.validate(changes, reset)
            if not check["ok"]:
                raise ConfigError(422, "invalid settings", {"errors": check["errors"]})
            changed = [d["path"] for d in check["diff"]]
            if not changed:
                return {**check, "saved": False, "restart_pending": []}
            coerced, _ = SCHEMA.validate_changes({p: changes[p] for p in changes if p in changed})
            data = configyaml.load(self.path)
            configyaml.apply(data, coerced, [p for p in reset if p in changed])
            configyaml.write(self.path, data)
            return {**check, "saved": True, **self._schedule_restart()}

    def revert(self) -> dict:
        with self._lock:
            if not configyaml.restore_backup(self.path):
                raise ConfigError(409, "no backup to revert to")
            return {"saved": True, **self._schedule_restart()}

    def _schedule_restart(self) -> dict:
        self.restart_requested.set()
        waiting = bool(self.is_recording())
        return {
            "restart_pending": ["*"],
            "applied_live": [],
            # The service restarts right away when idle, else when the take stops.
            "restart_when": "after_session" if waiting else "now",
        }
