"""Keep tests away from the real ~/.local/state/pawn-assistant (device.json, toggles)
and from ~/.config/pawn-assistant: a registry starts the recorder it describes."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))
    config = tmp_path_factory.mktemp("config") / "config.yaml"
    config.write_text("recorder:\n  api:\n    bind: ''\n", encoding="utf-8")  # no loopback port
    monkeypatch.setattr("pawn_assistant.configui.assistant.DEFAULT_PATH", config)
