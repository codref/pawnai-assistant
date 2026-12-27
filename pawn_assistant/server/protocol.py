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
    # Listen mode: why the wake word is paused ("user" | "recording" | None),
    # the HUD override (None = follow recordings) and whether a muting
    # recording runs (listen.mute_while_recording).
    wake_pause_reason: Optional[Literal["user", "recording"]] = None
    wake_override: Optional[bool] = None
    recording_active: bool = False
    # "take" = a recording runs: recorder commands only, replies on screen.
    listen_mode: Literal["live", "take", "paused"] = "live"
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
    language: Optional[str] = None  # the turn's language (reply + voice)
    detected: Optional[str] = None  # what the ASR heard (None = unknown)
    language_prob: Optional[float] = None  # confidence of ``detected``
    source: Optional[Literal["typed"]] = None  # typed in the HUD prompt dock (no audio)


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
    silent: bool = False  # shown, not spoken (a recording mutes PAWN)


class BargeInEvent(_Msg):
    type: Literal["event"] = "event"
    name: Literal["barge_in"] = "barge_in"
    score: float


class HushedEvent(_Msg):
    """The HUD stopped PAWN mid-reply (``stop_speaking``): the turn ends in IDLE."""

    type: Literal["event"] = "event"
    name: Literal["hushed"] = "hushed"


class PromptRejectedEvent(_Msg):
    """Sent to the one client whose ``prompt`` could not run now."""

    type: Literal["event"] = "event"
    name: Literal["prompt_rejected"] = "prompt_rejected"
    text: str
    reason: Literal["busy", "empty", "unavailable"]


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
    HushedEvent,
    PromptRejectedEvent,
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


class LanguageMessage(_Msg):
    """Server → client on hello, after ``set_language`` and after each turn."""

    type: Literal["language"] = "language"
    mode: str  # "auto" | a locked language code
    current: str  # language of the last / next turn
    allowed: list[str] = Field(default_factory=list)
    detected: Optional[str] = None  # last ASR language (before stickiness)
    prob: float = 0.0
    kept: bool = False  # detected a different language but kept ``current`` (low confidence)


class SetLanguageMessage(_Msg):
    """Client → server: ``auto`` or lock to one of ``allowed`` (persisted)."""

    type: Literal["set_language"] = "set_language"
    mode: str


class AudioRoute(BaseModel):
    """A mic + speaker pair on one card, guessed from PipeWire properties."""

    id: str  # stable card key
    label: str
    kind: str  # speakerphone | headset | headphones | builtin | other
    sink: str
    source: str
    sink_label: str = ""
    source_label: str = ""


class AudioRouteMessage(_Msg):
    """Server → client on hello and after ``set_audio_route``: PAWN's mic + speaker."""

    type: Literal["audio_route"] = "audio_route"
    current: str  # "auto" | an AudioRoute.id
    pending: Optional[str] = None  # requested, applied when PAWN is idle
    routes: list[AudioRoute] = Field(default_factory=list)
    error: Optional[str] = None


class SetAudioRouteMessage(_Msg):
    """Client → server: switch PAWN only (desktop defaults stay); ``id: null`` = rescan."""

    type: Literal["set_audio_route"] = "set_audio_route"
    id: Optional[str] = None


class HelloMessage(_Msg):
    type: Literal["hello"] = "hello"
    protocol: int = 2  # highest protocol the server speaks
    wake_model: str
    wake_threshold: float
    device_name: str
    sample_rate: int
    status: dict = Field(default_factory=dict)
    gain: Optional[dict] = None
    language: Optional[dict] = None  # LanguageMessage
    audio_route: Optional[dict] = None  # AudioRouteMessage
    commands: list[dict] = Field(default_factory=list)
    assets: dict = Field(default_factory=dict)  # {"js": [...], "css": [...]} plugin widget files
    ui: list[dict] = Field(default_factory=list)  # open windows (UiMessage op=open)
    now_ms: Optional[int] = None  # server clock, for countdown skew
    prompts: list["PromptPreset"] = Field(default_factory=list)  # dock buttons (hud.prompts)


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


# --------------------------------------------------------------------- listen mode / prompt dock


class PromptPreset(_Msg):
    """A prompt dock button (``hud.prompts``): ``text`` is sent as if typed."""

    label: str
    text: str
    when: Literal["always", "recording", "idle"] = "always"


class SetListenMessage(_Msg):
    """Client → server: force the wake word paused / live, or ``null`` to follow recordings."""

    type: Literal["set_listen"] = "set_listen"
    paused: Optional[bool] = None


class StopSpeakingMessage(_Msg):
    """Client → server: cut PAWN off now; the turn ends in IDLE (no re-listen)."""

    type: Literal["stop_speaking"] = "stop_speaking"


class PromptMessage(_Msg):
    """Client → server: run ``text`` like a spoken command (text-only replies while recording)."""

    type: Literal["prompt"] = "prompt"
    text: str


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
    HushedEvent,
    PromptRejectedEvent,
    AecEvent,
    FaultEvent,
    GainMessage,
    LanguageMessage,
    AudioRouteMessage,
    UiMessage,
    CommandsMessage,
)
CLIENT_MESSAGES = (
    SubscribeMessage,
    SetGainMessage,
    SetLanguageMessage,
    SetAudioRouteMessage,
    SetCommandMessage,
    UiActionMessage,
    SetListenMessage,
    StopSpeakingMessage,
    PromptMessage,
)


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


HelloMessage.model_rebuild()
