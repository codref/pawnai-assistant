"""Live insights: silent HUD cards while a recording runs.

Follows the recorder plugin: when a take starts, its audio is transcribed in
pieces and pawn-server answers with the current topics and now and then a card
(a question to ask, where things stand, a commitment). Nothing is spoken. A
pinned card becomes a note of the recording. When the take ends the window
shows a recap. Ambient recordings are never analysed.

Needs pawn-server's ``POST /v1/pawn/live/insights``; on an older server the
window does not appear. Config: ``commands.insights`` (enabled, interval_s,
max_cards_per_min). The pause button is remembered for the next takes.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import numpy as np

from pawn_assistant.commands.base import Command, CommandContext, intent

from .engine import InsightsEngine

logger = logging.getLogger(__name__)

ASR_RATE = 16_000
SILENT_PEAK = 0.003  # of full scale: nothing worth sending


def _number(value: Any, default: float, low: float, high: float) -> float:
    try:
        return min(high, max(low, float(value)))
    except (TypeError, ValueError):
        return default


class InsightsCommand(Command):
    name = "insights"
    title = "Live insights"
    description = "Topics, questions and commitments on screen while recording."
    during_take = ("insights.show", "insights.hide")
    order = 85  # after the recorder, which it follows

    def __init__(self) -> None:
        super().__init__()
        self.wanted = True
        self.hidden = False  # closed by the user during this take
        self.event_id = ""  # planner event of the running or next take
        self._recording = False
        self._client: Any = None
        self.engine = InsightsEngine(transcribe=self._transcribe, ask=self._ask, on_change=self._show)

    # ------------------------------------------------------------------ lifecycle

    def configure(self, cfg: dict[str, Any]) -> None:
        super().configure(cfg)
        self.wanted = bool(self.config.get("enabled", True))
        self.engine.interval_s = _number(self.config.get("interval_s"), 60.0, 20.0, 600.0)
        self.engine.max_per_min = int(_number(self.config.get("max_cards_per_min"), 1, 1, 10))

    def setup(self, ctx: CommandContext) -> None:
        recorder = ctx.registry.get("recorder") if ctx.registry is not None else None
        follow = getattr(recorder, "follow", None)
        if self.wanted and follow is not None:
            follow(self._on_recorder, self.engine.feed)

    def shutdown(self) -> None:
        self.engine.drop()

    def on_disable(self) -> None:
        self.engine.drop()
        if self.ctx is not None:
            self.ctx.ui.close(self.window)

    @property
    def window(self) -> str:
        return self.widget_id()

    @property
    def paused(self) -> bool:
        return bool(self.state_get("paused", False))

    # ------------------------------------------------------------------ following the take

    def link_event(self, event_id: str) -> None:
        """The running (or next) take belongs to this planner event."""
        self.event_id = event_id
        self.engine.set_event(event_id)

    def _on_recorder(self, status: dict[str, Any], _events: list[dict[str, Any]]) -> None:
        recording = bool(status.get("recording"))
        if recording == self._recording:
            return
        self._recording = recording
        if not recording:
            self.event_id = ""
            self.engine.finish()
        elif self._possible():
            self.hidden = self.paused  # switched off last time: stay out of the way
            self.engine.start(event_id=self.event_id, paused=self.paused)

    def _possible(self) -> bool:
        ctx = self.ctx
        hub = ctx.remote if ctx is not None else None
        if hub is None or not getattr(hub.cfg, "server_url", "") or not ctx.registry.is_enabled(self.name):
            return False
        from pawn_assistant.backends.config import Timeouts
        from pawn_assistant.backends.edge_client import EdgeClient

        # Its own client: slower limits than a voice turn has, and a timeout
        # here must not send the voice commands to the local models.
        self._client = EdgeClient(hub.cfg.server_url, hub.cfg.token, Timeouts(asr_s=30.0, json_s=45.0))
        return True

    def _ask(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._client.insights(payload)

    def _transcribe(self, samples: np.ndarray, rate: int) -> str:
        from pawn_assistant.audio.capture import resample_mono
        from pawn_assistant.backends.audio import wav_bytes
        from pawn_assistant.backends.config import REMOTE

        audio = resample_mono(samples.astype(np.float32) / 32768.0, rate, ASR_RATE)
        if not len(audio) or float(np.max(np.abs(audio))) < SILENT_PEAK:
            return ""
        ctx = self.ctx
        if REMOTE not in ctx.remote.cfg.asr:  # the user keeps speech recognition local
            return ctx.asr.transcribe(audio, ASR_RATE).text.strip() if ctx.asr is not None else ""
        # No prompt: the assistant's one leans towards its own commands.
        allowed = tuple(ctx.languages() or ())
        out = self._client.asr(
            wav_bytes(audio, ASR_RATE), model=ctx.remote.cfg.asr_model,
            languages=",".join(allowed) if len(allowed) > 1 else "",
        )
        return str(out.get("text") or "").strip()

    # ------------------------------------------------------------------ window

    def _show(self, view: dict[str, Any]) -> None:
        """Engine state → window (worker thread)."""
        ctx = self.ctx
        if ctx is None:
            return
        state = view["state"]
        nothing = not (view["topics"] or view["cards"] or view["summary"])
        if state == "unsupported" or (state == "recap" and nothing):
            ctx.ui.close(self.window)
            return
        if ctx.ui.is_open(self.window):
            ctx.ui.update(self.window, view)
        elif not self.hidden and state not in ("starting", "idle"):
            self._open(view)

    def _open(self, view: dict[str, Any]) -> None:
        self.ctx.ui.open(self.window, "insights", command=self.name, title="INSIGHTS", anchor="br", data=view)

    def show_window(self) -> bool:
        """Open it (switching insights back on). False when no take has any."""
        view = self.engine.view()
        if view["state"] in ("idle", "unsupported"):
            return False
        self.hidden = False
        if view["state"] == "paused":
            self._pause(False)
            view = self.engine.view()
        if self.ctx.ui.is_open(self.window):
            self.ctx.ui.update(self.window, view)
        else:
            self._open(view)
        return True

    def hide_window(self) -> None:
        self.hidden = True
        self.ctx.ui.close(self.window)

    def _pause(self, on: bool) -> None:
        self.state_set("paused", on)
        self.engine.pause(on)

    def on_ui_action(self, widget_id: str, action: str, data: dict[str, Any]) -> None:
        if self.ctx is None:
            return
        card_id = str(data.get("id") or "")
        if action == "pin":
            self._pin(card_id)
        elif action == "dismiss":
            self.engine.dismiss(card_id)
        elif action in ("pause", "resume"):
            self._pause(action == "pause")
        elif action == "close":
            self.hide_window()
        elif action == "toggle":
            if self.ctx.ui.is_open(self.window):
                self.hide_window()
            else:
                self.show_window()

    def _pin(self, card_id: str) -> None:
        """Save the card as a note of the recording, so it reaches the session."""
        card, ctx = self.engine.card(card_id), self.ctx
        if card is None or card["pinned"]:
            return
        label = {
            "question": ctx.t("Domanda", "Question"),
            "commitment": ctx.t("Impegno", "Commitment"),
        }.get(card["kind"], ctx.t("Punto fermo", "Agreed"))
        recorder = ctx.registry.get("recorder")
        try:
            recorder.client.note(f"{label}: {card['text']}")
        except Exception as exc:  # noqa: BLE001 - RecorderError; the card just stays unpinned
            message = str(getattr(exc, "message", "") or exc)
            logger.warning("insights: note not saved: %s", message)
            ctx.ui.emit({"type": "recorder", "op": "event", "name": "error", "message": message})
            return
        self.engine.pin(card_id)

    # ------------------------------------------------------------------ voice

    @intent(
        "insights.show",
        "the user wants to see the live insights of the recording",
        examples=("mostra gli insight", "mostrami gli spunti", "show the insights", "show insights"),
        phrase=False,
    )
    def show(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if self.show_window():
            return ctx.t("Ecco gli insight.", "Here are the insights.")
        return ctx.t("Non ci sono insight: servono una registrazione e pawn-server.",
                     "No insights: they need a recording and pawn-server.")

    @intent(
        "insights.hide",
        "the user wants to hide the live insights of the recording",
        examples=("nascondi gli insight", "nascondi gli spunti", "hide the insights", "hide insights"),
        phrase=False,
    )
    def hide(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        self.hide_window()
        return ctx.t("Insight nascosti.", "Insights hidden.")
