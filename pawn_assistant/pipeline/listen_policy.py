"""When PAWN listens, and when it may make a sound.

One object answers for the whole voice loop, so no reply path keeps its own
copy of the rules:

- ``live``: normal.
- ``take``: a recording runs and PAWN stays available, but only for the
  recorder's own commands and without a sound (``listen.mute_while_recording:
  commands``, or listening forced from the HUD during a take).
- ``paused``: the wake word is not scored: paused by the user, or by a
  recording with ``manual`` / ``manual+ambient``.

``off`` ignores recordings altogether.
"""

from __future__ import annotations

from typing import Callable, Literal, Optional

Mode = Literal["live", "take", "paused"]


class ListenPolicy:
    def __init__(self, setting: Callable[[], str]) -> None:
        self._setting = setting  # Settings.recording_mute_mode, read live
        self.override: Optional[bool] = None  # True = paused, False = listening, None = follow takes
        self.manual = False  # a manual take is running
        self.ambient = False  # an ambient capture is open

    @property
    def recording_active(self) -> bool:
        """A recording PAWN has to respect is running."""
        setting = self._setting()
        if setting == "off":
            return False
        return self.manual or (setting == "manual+ambient" and self.ambient)

    @property
    def pause_reason(self) -> Optional[str]:
        """``"user"`` (forced), ``"recording"`` (automatic) or None (listening)."""
        if self.override is not None:
            return "user" if self.override else None
        return "recording" if self.recording_active and self._setting() != "commands" else None

    @property
    def mode(self) -> Mode:
        if self.pause_reason is not None:
            return "paused"
        return "take" if self.recording_active else "live"

    @property
    def may_speak(self) -> bool:
        """False while a sound would end up in the recording, whatever the override."""
        return not self.recording_active

    def set_recording(self, manual: bool, ambient: bool) -> bool:
        """The recorder reports. True when :attr:`recording_active` changed.

        A take starting or stopping drops a forced *listen*, so every take
        starts from the configured behaviour; a user *pause* is kept."""
        before = self.recording_active
        self.manual, self.ambient = bool(manual), bool(ambient)
        changed = self.recording_active != before
        if changed and self.override is False:
            self.override = None
        return changed
