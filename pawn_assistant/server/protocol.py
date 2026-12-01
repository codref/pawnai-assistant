"""WebSocket payload shapes (documented for clients; runtime uses dicts)."""

from __future__ import annotations

from typing import Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field


class _Msg(BaseModel):
    # Messages are always serialized with their defaults, so the schema marks those
    # fields (the ``type``/``name`` discriminators included) as required.
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class MeterMessage(_Msg):
    """Server → client, fast fields (protocol 2).

    Sent at ``hud.meter_hz`` while PAWN is not ``IDLE`` or when the client subscribed
    with ``meter: "fast"``; otherwise at most ``hud.idle_meter_hz``.
    """

    type: Literal["meter"] = "meter"
    rms_db: float
    peak_db: float
    wake_score: float
    vad_prob: float
    silence_ms: int
    state: str
    since_ms: int = 0
    queue_depth: int = 0


class StatusMessage(_Msg):
    """Server → protocol-2 clients: slow fields, only on change (≤ 1 Hz)."""

    type: Literal["status"] = "status"
    wake_threshold: float
    rss_mb: float
    overruns: int = 0
    whisper_resident: bool = False
    llm_resident: bool = False
    tts_resident: bool = False
    device_name: str = ""
    sample_rate: int = 16_000
    stream_rate: Optional[int] = None
    wake_paused: bool = False
    # Remote-first models: which backend leads now ("remote" | "local" | None when
    # the model is off), and why pawn-server is being skipped (breaker reason).
    llm_backend: Optional[str] = None
    tts_backend: Optional[str] = None
    asr_backend: Optional[str] = None
    remote_down: Optional[str] = None


class MeterMessageV1(MeterMessage):
    """Protocol-1 meter: the v2 meter merged with the last status (old HUD shape)."""

    wake_threshold: float
    rss_mb: float
    overruns: int = 0
    whisper_resident: bool = False
    llm_resident: bool = False
    tts_resident: bool = False
    device_name: str = ""
    sample_rate: int = 16_000
    stream_rate: Optional[int] = None


class SubscribeMessage(_Msg):
    """Client → server: pick the protocol and the meter rate.

    A client that never sends this is protocol 1 with the ``slow`` meter. Send it again
    any time to switch (e.g. ``fast`` while a diagnostics view is open).
    """

    type: Literal["subscribe"] = "subscribe"
    protocol: int = 2
    meter: Literal["slow", "fast"] = "slow"


class StateEvent(_Msg):
    type: Literal["event"] = "event"
    name: Literal["state"] = "state"
    state: str
    since_ms: int = 0


class BeepEvent(_Msg):
    type: Literal["event"] = "event"
    name: Literal["beep"] = "beep"


class TranscriptEvent(_Msg):
    type: Literal["event"] = "event"
    name: Literal["transcript"] = "transcript"
    text: str
    duration_ms: float
    infer_ms: float
    rtf: float
    engine: Optional[str] = None  # whisper | zipformer
    reason: Optional[str] = None  # empty utterance: no_speech | too_short


class PartialEvent(_Msg):
    """Streaming ASR hypothesis while LISTEN (replaced by the final transcript)."""

    type: Literal["event"] = "event"
    name: Literal["partial"] = "partial"
    text: str


class IntentEvent(_Msg):
    type: Literal["event"] = "event"
    name: Literal["intent"] = "intent"
    intent: str
    slots: dict = Field(default_factory=dict)
    source: Literal["fastpath", "llm", "none", "floor"]
    parse_ms: float


class ReplyEvent(_Msg):
    """``seq`` 0 opens a reply line; ``seq`` > 0 replaces it (phrased replies stream)."""

    model_config = ConfigDict(extra="allow", json_schema_serialization_defaults_required=True)

    type: Literal["event"] = "event"
    name: Literal["reply"] = "reply"
    kind: Literal["reply", "alert"] = "reply"
    text: str
    seq: int = 0
    tts_ms: float = 0.0


class BargeInEvent(_Msg):
    type: Literal["event"] = "event"
    name: Literal["barge_in"] = "barge_in"
    score: float


class AecEvent(_Msg):
    type: Literal["event"] = "event"
    name: Literal["aec"] = "aec"
    active: bool
    message: str


class FaultEvent(_Msg):
    type: Literal["event"] = "event"
    name: Literal["fault"] = "fault"
    message: str


EventMessage = Union[
    StateEvent,
    BeepEvent,
    PartialEvent,
    TranscriptEvent,
    IntentEvent,
    ReplyEvent,
    BargeInEvent,
    AecEvent,
    FaultEvent,
]


class GainMessage(_Msg):
    """Server → client on hello and after every ``set_gain``."""

    type: Literal["gain"] = "gain"
    backend: Literal["alsa", "software"]
    label: str
    value: float
    min: float
    max: float
    step: float
    unit: str
    db: Optional[float] = None


class SetGainMessage(_Msg):
    """Client → server: percent for ``alsa``, dB for ``software``."""

    type: Literal["set_gain"] = "set_gain"
    value: float


class HelloMessage(_Msg):
    type: Literal["hello"] = "hello"
    protocol: int = 2  # highest protocol the server speaks
    wake_model: str
    wake_threshold: float
    device_name: str
    sample_rate: int
    status: dict = Field(default_factory=dict)
    gain: Optional[dict] = None
    commands: list[dict] = Field(default_factory=list)
    assets: dict = Field(default_factory=dict)  # {"js": [...], "css": [...]} plugin widget files
    ui: list[dict] = Field(default_factory=list)  # open windows (UiMessage op=open)
    now_ms: Optional[int] = None  # server clock, for countdown skew


# --------------------------------------------------------------------- command plugins / windows


class UiMessage(_Msg):
    """Server → client: a command opens/updates/closes a HUD window.

    ``update`` carries only the changed ``data`` keys; ``hello.ui`` replays every
    open window (``op: open``) to late clients.
    """

    type: Literal["ui"] = "ui"
    op: Literal["open", "update", "close"]
    id: str
    kind: Optional[str] = None  # widget renderer, e.g. "countdown", "radio"
    command: Optional[str] = None
    title: Optional[str] = None
    anchor: Optional[str] = None  # tl | tr | bl | br | center
    data: dict = Field(default_factory=dict)


class CommandInfo(_Msg):
    name: str
    title: str
    description: str
    core: bool
    enabled: bool
    active: bool
    intents: list[dict] = Field(default_factory=list)


class CommandsMessage(_Msg):
    """Server → all clients after a toggle (also ``hello.commands``)."""

    type: Literal["commands"] = "commands"
    commands: list[CommandInfo]


class SetCommandMessage(_Msg):
    """Client → server: enable/disable a command plugin (persisted)."""

    type: Literal["set_command"] = "set_command"
    name: str
    enabled: bool


class UiActionMessage(_Msg):
    """Client → server: a widget control was used (routed to the owning command)."""

    type: Literal["ui_action"] = "ui_action"
    id: str
    action: str
    data: dict = Field(default_factory=dict)


# --------------------------------------------------------------------- schema export

SERVER_MESSAGES = (
    HelloMessage,
    MeterMessage,
    StatusMessage,
    MeterMessageV1,
    StateEvent,
    BeepEvent,
    PartialEvent,
    TranscriptEvent,
    IntentEvent,
    ReplyEvent,
    BargeInEvent,
    AecEvent,
    FaultEvent,
    GainMessage,
    UiMessage,
    CommandsMessage,
)
CLIENT_MESSAGES = (SubscribeMessage, SetGainMessage, SetCommandMessage, UiActionMessage)


def protocol_schema() -> dict:
    """JSON schema of every HUD WebSocket message (input for generated UI types)."""
    from pydantic.json_schema import models_json_schema

    from pawn_assistant.server.hub import PROTOCOL_VERSION

    models = [(m, "serialization") for m in SERVER_MESSAGES + CLIENT_MESSAGES]
    _, schema = models_json_schema(models, ref_template="#/$defs/{model}")
    defs = schema.get("$defs", {})
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "PawnHudProtocol",
        "description": "Pawn Assistant HUD WebSocket protocol (/ws). Generated from "
        "pawn_assistant/server/protocol.py: pawn-assistant protocol-schema -o <file>.",
        "x-protocol-version": PROTOCOL_VERSION,
        "x-server-messages": [m.__name__ for m in SERVER_MESSAGES],
        "x-client-messages": [m.__name__ for m in CLIENT_MESSAGES],
        "$defs": dict(sorted(defs.items())),
    }
