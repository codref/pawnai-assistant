"""Command plugin API.

A command is one class: its intents are decorated handler methods, and every
other hook is optional. The registry (``registry.py``) discovers commands,
builds the fast-path table, LLM prompt/grammar and phrasing few-shots from the
enabled ones, and routes UI actions and loop state changes back to them.

```python
from pawn_assistant.commands.base import SLOT_STR, Command, intent


class Coin(Command):
    name = "coin"
    title = "Coin flip"
    description = "Heads or tails."

    @intent("coin.flip", "the user wants to flip a coin",
            examples=("lancia una moneta", "flip a coin"))
    def flip(self, slots, ctx) -> str:
        return ctx.t("Testa.", "Heads.")
```

Handlers return the canonical reply text (the ground truth the phraser may
reword). They run on the loop's worker thread.
"""

from __future__ import annotations

import inspect
import logging
import os
import queue
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from pawn_assistant.commands.dialog import Dialog
from pawn_assistant.commands.text import FastMatch
from pawn_assistant.commands.ui import UiBridge

if TYPE_CHECKING:  # pragma: no cover
    from pawn_assistant.commands.registry import CommandRegistry

logger = logging.getLogger(__name__)

# Slot types understood by the grammar builder (llm.py).
SLOT_INT = "integer"
SLOT_STR = "string"

UNKNOWN = "unknown"

# Phrasing few-shot row: (user said, fact, mood, now, reply).
Shot = tuple[str, str, str, str, str]

Handler = Callable[[dict[str, Any], "CommandContext"], str]


@dataclass(frozen=True)
class Intent:
    name: str
    description: str
    # Canonical phrasings (it + en). Used verbatim by the fast-path matcher.
    examples: tuple[str, ...] = ()
    # slot name → SLOT_INT | SLOT_STR
    slots: dict[str, str] = field(default_factory=dict)
    # (utterance, slots) pairs shown to the LLM as few-shot examples.
    fewshot: tuple[tuple[str, dict[str, Any]], ...] = ()
    # False = speak the canonical reply verbatim (the phrasing guard only
    # protects numbers/dates, not e.g. station names).
    phrase: bool = True
    # The handler needs at least one of these slots ("hours", "minutes",
    # "seconds" for a timer). With ``ask`` set, the router asks for it instead
    # of running the handler, and the next sentence is the answer.
    needs: tuple[str, ...] = ()
    # (it, en) question when none of ``needs`` was said ("Per quanto tempo?").
    ask: tuple[str, str] = ()


def intent(
    name: str,
    description: str,
    *,
    examples: tuple[str, ...] = (),
    slots: Optional[dict[str, str]] = None,
    fewshot: tuple[tuple[str, dict[str, Any]], ...] = (),
    phrase: bool = True,
    needs: tuple[str, ...] = (),
    ask: tuple[str, str] = (),
) -> Callable[[Callable[..., str]], Callable[..., str]]:
    """Mark a ``Command`` method as the handler of intent ``name``."""

    spec = Intent(
        name=name,
        description=description,
        examples=tuple(examples),
        slots=dict(slots or {}),
        fewshot=tuple(fewshot),
        phrase=phrase,
        needs=tuple(needs),
        ask=tuple(ask),
    )
    unknown = set(spec.needs) - set(spec.slots)
    if unknown:
        raise ValueError(f"intent {name}: needs {sorted(unknown)} are not slots")
    if spec.ask and (len(spec.ask) != 2 or not spec.needs):
        raise ValueError(f"intent {name}: ask must be (it, en) and comes with needs")

    def deco(fn: Callable[..., str]) -> Callable[..., str]:
        fn.__pawn_intent__ = spec  # type: ignore[attr-defined]
        return fn

    return deco


# --------------------------------------------------------------------- context


@dataclass
class Announcement:
    """A spoken alert queued by a plugin; played only when the loop is idle."""

    text: str
    intent: str = "alert"  # phrasing few-shot key, e.g. "timer.alert"
    beeps: int = 3
    command: str = ""
    lang: str = ""  # language of the turn that queued it ("" = current)


def default_state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "pawn-assistant"


@dataclass
class CommandContext:
    lang: str = "it"
    now: Callable[[], datetime] = datetime.now
    ui: UiBridge = field(default_factory=UiBridge)
    # Spoken alerts; the loop drains this between turns.
    alerts: "queue.SimpleQueue[Announcement]" = field(default_factory=queue.SimpleQueue)
    # Set by the registry / router.
    registry: Optional["CommandRegistry"] = None
    utterance: str = ""  # raw text of the command being handled
    norm: str = ""  # normalised text (fillers stripped)
    last_active: str = ""  # command that most recently started something
    # Conversation mode: the command that "holds the floor" receives every
    # utterance via ``Command.converse`` (bar its own intents and an exact
    # "stop"), and the loop re-opens the mic after each reply.
    floor: Optional[str] = None
    floor_listen_ms: float = 8000.0  # follow-up listen window before on_floor_timeout
    # True while a turn typed in the HUD dock runs: the mic does not re-open
    # after it, so a command must not wait for more speech (no parking).
    typed: bool = False
    # Recent exchanges from every reply backend (pawn, local model, commands
    # answered mid-conversation): the local model's context.
    dialog: Dialog = field(default_factory=Dialog)
    # The YAML ``serve`` loaded (None = none found); plugins with their own
    # sections in it (the recorder) read them from here.
    config_path: Optional[str] = None
    # Set by the voice loop once its models exist (after command setup): the
    # remote-first ASR / LLM, the edge hub, and "is a voice turn running".
    asr: Any = None
    llm: Any = None
    remote: Any = None
    busy: Callable[[], bool] = lambda: False
    # Set by the voice loop: the recorder reports (manual take running,
    # ambient capture open) so listen mode can mute PAWN during recordings.
    set_recording: Callable[[bool, bool], None] = lambda _manual, _ambient: None
    # False while a sound would end up in a recording.
    may_speak: Callable[[], bool] = lambda: True
    # A manual take is running: note phrases belong to it.
    taking: bool = False
    # Set by the voice loop: lock the turn language ("auto" | code → accepted?)
    # and the languages PAWN is configured for.
    set_language: Callable[[str], bool] = lambda _mode: False
    languages: Callable[[], tuple[str, ...]] = lambda: ()

    def t(self, it: str, en: str, **more: str) -> str:
        """Reply text for the turn's language: ``more`` holds other languages
        (``fr="…"``); anything without its own text gets English, which reply
        phrasing translates."""
        if self.lang in more:
            return more[self.lang]
        return it if self.lang == "it" else en

    def announce(self, text: str, *, intent: str = "alert", beeps: int = 3, command: str = "") -> None:
        self.alerts.put(Announcement(text, intent, beeps, command, self.lang))


# --------------------------------------------------------------------- command


class Command:
    """Base class for command plugins. Override what you need."""

    name: str = ""  # unique id, also the config key under ``commands:``
    title: str = ""
    description: str = ""
    core: bool = False  # core commands cannot be disabled
    default_enabled: bool = True
    order: int = 100  # registry order (prompt / grammar / UI listing)
    # Words that make a generic "stop"/"annulla" target this command.
    cancel_words: tuple[str, ...] = ()
    # Words that point at this command even when misheard (it + en; a trailing
    # "*" matches a stem: "registra*"). Mid-conversation, an utterance with a
    # cue goes to the intent model before the conversation gets it; one-word
    # cues of 5+ letters also match words that sound alike ("taimer").
    cues: tuple[str, ...] = ()
    # Intents that also work by voice while a recording runs. Keep them quick
    # and visual: no conversation, no spoken answer.
    during_take: tuple[str, ...] = ()
    # lang → intent → few-shot rows for reply phrasing.
    phrasing: dict[str, dict[str, tuple[Shot, ...]]] = {}
    # Widget files next to the plugin module, served at /plugins/<name>/<file>.
    assets: dict[str, tuple[str, ...]] = {}

    def __init__(self) -> None:
        self.ctx: Optional[CommandContext] = None
        self.config: dict[str, Any] = {}

    # -- introspection -----------------------------------------------------

    @classmethod
    def intents(cls) -> tuple[Intent, ...]:
        """Decorated handlers in definition order (base classes first)."""
        seen: dict[str, Intent] = {}
        for klass in reversed(cls.__mro__):
            for attr in vars(klass).values():
                spec = getattr(attr, "__pawn_intent__", None)
                if isinstance(spec, Intent):
                    seen[spec.name] = spec
        return tuple(seen.values())

    def handlers(self) -> dict[str, Handler]:
        out: dict[str, Handler] = {}
        for klass in reversed(type(self).__mro__):
            for attr_name, attr in vars(klass).items():
                spec = getattr(attr, "__pawn_intent__", None)
                if isinstance(spec, Intent):
                    out[spec.name] = getattr(self, attr_name)
        return out

    @classmethod
    def base_dir(cls) -> Path:
        return Path(inspect.getfile(cls)).resolve().parent

    # -- state helpers -----------------------------------------------------

    def state_get(self, key: str, default: Any = None) -> Any:
        reg = self.ctx.registry if self.ctx else None
        return reg.state_get(self.name, key, default) if reg else default

    def state_set(self, key: str, value: Any) -> None:
        reg = self.ctx.registry if self.ctx else None
        if reg:
            reg.state_set(self.name, key, value)

    def mark_active(self) -> None:
        """Record this command as the latest to start something (for 'stop')."""
        if self.ctx is not None:
            self.ctx.last_active = self.name

    def widget_id(self, suffix: str = "main") -> str:
        return f"{self.name}:{suffix}"

    # -- hooks (all optional) ---------------------------------------------

    def configure(self, cfg: dict[str, Any]) -> None:
        """Receives ``commands.<name>`` from the YAML config."""
        self.config = dict(cfg or {})

    def setup(self, ctx: CommandContext) -> None:
        """Called once with the shared context."""

    def fast_match(self, norm: str) -> Optional[FastMatch]:
        """Zero-LLM match on normalised text (slot-bearing intents)."""
        return None

    def raw_match(self, text: str) -> Optional[FastMatch]:
        """Zero-LLM match on the raw utterance (punctuation kept), tried first.

        For intents marked by punctuation ("nota: …"), which normalisation
        erases. A hit wins even while another command holds the floor.
        """
        return None

    def opener(self, norm: str, text: str) -> Optional[FastMatch]:
        """A long utterance (past the router's ``command_max_words``) that
        *starts* with one of this command's phrases: "facciamo una
        conversazione, vorrei capire…". Return the intent to run with the rest
        of the utterance in a ``content`` slot, which the handler must not
        drop. Anchor the phrase at the start: anywhere else it is just a word
        in the conversation. ``text`` is the raw utterance."""
        return None

    def recover_slots(self, intent: str, norm: str) -> dict[str, Any]:
        """Slots of ``intent`` said somewhere in ``norm`` (normalised text),
        when that is unambiguous. Used when the model left out a slot the
        intent ``needs``, and to read the answer to the router's question."""
        return {}

    def is_active(self) -> bool:
        """True while something is running that a generic 'stop' could end."""
        return False

    def on_cancel(self, ctx: CommandContext) -> Optional[str]:
        """Stop what is running; return the reply, or None if nothing to say."""
        return None

    def on_state(self, state: str) -> None:
        """Loop state change (IDLE, AWAKE, LISTEN, THINK, SPEAK, …). Must not block."""

    def on_ui_action(self, widget_id: str, action: str, data: dict[str, Any]) -> None:
        """A button/slider in one of this command's widgets was used."""

    def converse(self, text: str, ctx: CommandContext) -> str:
        """Floor holder only: handle a free-form utterance, return the reply."""
        return ""

    def try_converse(self, text: str, ctx: CommandContext) -> Optional[str]:
        """:meth:`converse` as a reply-chain step: None = can't answer now
        (server unreachable), so the router tries the next backend."""
        return self.converse(text, ctx)

    def holds_floor(self, ctx: CommandContext) -> bool:
        """Floor holder only, checked before each routed utterance: False =
        the conversation lapsed (release anything you hold); the utterance is
        then routed as if nobody held the floor."""
        return True

    def parking(self, ctx: CommandContext) -> bool:
        """Floor holder only: True = *park* what the user says instead of
        answering each sentence. The mic stays open and every chunk of speech
        is transcribed in the background and handed to :meth:`on_parked`; the
        follow-up window (``ctx.floor_listen_ms``) then counts from the last
        chunk, and when it lapses :meth:`on_floor_timeout` runs as usual."""
        return False

    def on_parked(self, text: str, ctx: CommandContext) -> Optional[str]:
        """Floor holder only, while :meth:`parking`: one transcribed chunk
        (background thread, in speaking order). Return None to keep parking,
        or a text to stop and hand it to :meth:`converse` as one turn (normally
        the whole parked buffer, never intent-matched) once nothing is still
        being said or transcribed. Speech
        already in flight may still arrive here afterwards: return a text again
        to replace the pending one."""
        return None

    def on_floor_aside(self, text: str, reply: str, source: str, ctx: CommandContext) -> None:
        """Floor holder only: someone else answered ``text`` mid-conversation
        (a local command, or the local model while you were unreachable)."""

    def on_floor_timeout(self, ctx: CommandContext) -> None:
        """Floor holder only: nobody spoke in the follow-up window.

        Release ``ctx.floor`` to end the conversation (announce a goodbye if
        you like), or keep it to pause until the next wake word.
        """
        if ctx.floor == self.name:
            ctx.floor = None

    def on_disable(self) -> None:
        """The user switched the command off: stop anything running."""
        if self.is_active() and self.ctx is not None:
            self.on_cancel(self.ctx)

    def shutdown(self) -> None:
        """Process exit."""
