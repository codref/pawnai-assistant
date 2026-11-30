"""The assistant's settings service behind ``/api/settings/assistant``.

Reads and writes the YAML that ``serve`` loaded (or creates
``~/.config/pawn-assistant/config.yaml``), applies ``live`` fields to the running
process at once and remembers that a restart is pending for the others.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from pawn_assistant.config import YAML_KEYS, Settings, load_settings

from . import yamlio
from .assistant_schema import SCHEMA

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path("~/.config/pawn-assistant/config.yaml").expanduser()
_ATTR_TO_PATH = {attr: ".".join(key) for key, attr in YAML_KEYS.items()}


class SettingsError(Exception):
    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(str(detail))
        self.status = status
        self.detail = detail


class AssistantConfig:
    def __init__(
        self,
        settings: Settings,
        *,
        overrides: Optional[Mapping[str, Any]] = None,
        on_live: Optional[Callable[[Settings, list[str]], None]] = None,
        on_saved: Optional[Callable[[list[str]], None]] = None,
    ) -> None:
        self.settings = settings  # the running instance (shared with the wake loop)
        self.overrides = {k: v for k, v in (overrides or {}).items() if v is not None}
        self.on_live = on_live or (lambda _s, _p: None)
        # Every changed path after a write (the recorder reloads on ``recorder.*``).
        self.on_saved = on_saved or (lambda _p: None)
        self.restart_pending: set[str] = set()
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- paths

    @property
    def path(self) -> Path:
        return Path(self.settings.config_path).expanduser() if self.settings.config_path else DEFAULT_PATH

    def overridden(self) -> list[str]:
        """Paths the command line overrides: file edits there wait for a restart without the flag."""
        return sorted(_ATTR_TO_PATH[a] for a in self.overrides if a in _ATTR_TO_PATH)

    # ---------------------------------------------------------------- read

    def get(self) -> dict[str, Any]:
        raw = yamlio.load(self.path)
        return {
            "daemon": "assistant",
            "path": str(self.path),
            "exists": self.path.is_file(),
            "schema": SCHEMA.describe(),
            "values": SCHEMA.read(raw),
            "overridden": self.overridden(),
            "can_revert": self.path.with_name(self.path.name + ".bak").is_file(),
            "restart_pending": sorted(self.restart_pending),
        }

    # ---------------------------------------------------------------- validate / save

    def validate(self, changes: Mapping[str, Any], reset: Iterable[str] = ()) -> dict[str, Any]:
        reset = list(reset)
        ok, errors = SCHEMA.validate_changes(changes)
        for p in reset:
            if SCHEMA.field(p) is None:
                errors[p] = "unknown setting"
        current = SCHEMA.read(yamlio.load(self.path))
        diff = []
        for p, v in ok.items():
            f = SCHEMA.field(p)
            old = current[p]
            if f and f.kind == "secret":
                diff.append({"path": p, "old": "●●●●" if old["set"] else "", "new": "●●●●" if v else ""})
            elif not old["set"] or old["value"] != v:
                diff.append({"path": p, "old": old["value"], "new": v})
        for p in reset:
            if p in current and current[p]["set"]:
                f = SCHEMA.field(p)
                diff.append({"path": p, "old": current[p]["value"], "new": None if f is None else f.default, "reset": True})
        changed = [d["path"] for d in diff]
        return {"ok": not errors, "errors": errors, "diff": diff, "apply": SCHEMA.apply_levels(changed)}

    def save(self, changes: Mapping[str, Any], reset: Iterable[str] = ()) -> dict[str, Any]:
        reset = list(reset)
        with self._lock:
            check = self.validate(changes, reset)
            if not check["ok"]:
                raise SettingsError(422, {"errors": check["errors"]})
            changed = [d["path"] for d in check["diff"]]
            if not changed:
                return {**check, "saved": False, "restart_pending": sorted(self.restart_pending)}
            coerced, _ = SCHEMA.validate_changes({p: changes[p] for p in changes if p in changed})
            data = yamlio.load(self.path)
            yamlio.apply(data, coerced, [p for p in reset if p in changed])
            yamlio.write(self.path, data)
            logger.info("settings saved to %s: %s", self.path, ", ".join(changed))
            return {**check, "saved": True, **self._after_write(changed)}

    def revert(self) -> dict[str, Any]:
        with self._lock:
            before = SCHEMA.read(yamlio.load(self.path))
            if not yamlio.restore_backup(self.path):
                raise SettingsError(409, "no backup to revert to")
            after = SCHEMA.read(yamlio.load(self.path))
            changed = [p for p in SCHEMA.paths() if before[p] != after[p]]
            return {"saved": True, "diff": [{"path": p} for p in changed], **self._after_write(changed)}

    def _after_write(self, changed: list[str]) -> dict[str, Any]:
        levels = SCHEMA.apply_levels(changed)
        if self.settings.config_path is None:
            self.settings.config_path = str(self.path)  # a new file: future loads use it
        fresh = load_settings(self.path, overrides=self.overrides)
        applied: list[str] = []
        overridden = set(self.overridden())
        for p in levels["live"]:
            attr = YAML_KEYS.get(tuple(p.split(".", 1)))  # type: ignore[arg-type]
            if attr is None or p in overridden:
                continue
            setattr(self.settings, attr, getattr(fresh, attr))
            applied.append(p)
        self.restart_pending.update(levels["restart"])
        if applied:
            self.on_live(self.settings, applied)
        if changed:
            try:
                self.on_saved(changed)
            except Exception:  # noqa: BLE001
                logger.exception("on_saved hook failed")
        return {
            "apply": levels,
            "applied_live": applied,
            "restart_pending": sorted(self.restart_pending),
        }
