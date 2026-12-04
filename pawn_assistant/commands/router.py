"""Transcript → intent → reply. Fast-path first, local LLM on a miss.

What still matches no command walks the reply chain (``brain.chain``):
``pawn`` (pawn-server, through the pawn command) and/or ``local`` (a brief
answer from the local LLM), in the user's order. The first backend that is
available and answers wins; local commands never reach the server.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, Sequence

from pawn_assistant.commands.base import UNKNOWN, Command, CommandContext
from pawn_assistant.commands.fastpath import FastPath
from pawn_assistant.commands.registry import CommandRegistry
from pawn_assistant.commands.text import normalize, strip_fillers

logger = logging.getLogger(__name__)

# Mid-conversation, another command's exact phrase or regex hit runs locally
# (and the conversation goes on) only when the utterance is this short:
# "metti un timer di 5 minuti" is a command, "che ore sono secondo te in
# Giappone" is a question for the agent.
FLOOR_ASIDE_MAX_WORDS = 5
# Small talk is part of the conversation, never a local aside.
FLOOR_NEVER_ASIDE = frozenset({UNKNOWN, "greeting"})


class IntentParser(Protocol):
    resident: bool

    def parse(self, text: str) -> Any: ...  # returns object with .intent / .slots


@dataclass
class CommandResult:
    text: str
    intent: str
    slots: dict[str, Any] = field(default_factory=dict)
    reply: str = ""
    source: str = "fastpath"  # fastpath | llm | none | floor | pawn | local
    parse_ms: float = 0.0
    score: Optional[float] = None
    # Reply-chain backends passed over ("pawn: unreachable").
    skipped: list[str] = field(default_factory=list)

    def as_event(self) -> dict[str, Any]:
        return {
            "type": "event",
            "name": "intent",
            "intent": self.intent,
            "slots": self.slots,
            "source": self.source,
            "parse_ms": round(self.parse_ms, 1),
        }


class CommandRouter:
    def __init__(
        self,
        ctx: Optional[CommandContext] = None,
        llm: Optional[IntentParser] = None,
        fastpath_ratio: float = 0.85,
        registry: Optional[CommandRegistry] = None,
        chain: Sequence[str] = (),
        local_reply: Optional[Callable[[str, str], Optional[str]]] = None,
    ) -> None:
        self.ctx = ctx or CommandContext()
        if registry is None:
            registry = self.ctx.registry or CommandRegistry(entry_points=False)
        self.registry = registry
        if self.ctx.registry is not registry:
            registry.setup(self.ctx)
        self.llm = llm
        self.fastpath = FastPath(registry, min_ratio=fastpath_ratio)
        self.chain = [str(c).strip().lower() for c in chain if str(c).strip()]
        self.local_reply = local_reply

    # ------------------------------------------------------------------ chain

    def _pawn(self) -> Optional[Command]:
        cmd = self.registry.get("pawn")
        if cmd is None or not self.registry.is_enabled("pawn") or not hasattr(cmd, "ask"):
            return None
        return cmd

    def _chain_reply(
        self, text: str, *, exclude: Optional[str] = None, skipped: Optional[list[str]] = None
    ) -> Optional[CommandResult]:
        skipped = skipped if skipped is not None else []
        self.ctx.utterance = text
        self.ctx.norm = strip_fillers(normalize(text))
        for name in self.chain:
            if name == exclude:
                continue
            t0 = time.perf_counter()
            reply: Optional[str] = None
            if name == "pawn":
                cmd = self._pawn()
                why = "disabled" if cmd is None else cmd.unavailable()  # type: ignore[attr-defined]
                if why:
                    skipped.append(f"pawn: {why}")
                    continue
                reply = cmd.ask(text, self.ctx)  # type: ignore[union-attr]
            elif name == "local":
                if self.local_reply is None:
                    skipped.append("local: no local model")
                    continue
                reply = self.local_reply(text, self.ctx.lang)
            else:
                continue
            if reply is None:
                skipped.append(f"{name}: declined")
                continue
            return CommandResult(
                text=text,
                intent=f"{name}.converse",
                reply=reply,
                source=name,
                parse_ms=(time.perf_counter() - t0) * 1000.0,
                skipped=skipped,
            )
        return None

    def classify(self, text: str) -> CommandResult:
        t0 = time.perf_counter()
        fast = self.fastpath.match(text)
        if fast is not None:
            return CommandResult(
                text=text,
                intent=fast.intent,
                slots=fast.slots,
                source="fastpath",
                parse_ms=(time.perf_counter() - t0) * 1000.0,
                score=fast.score,
            )
        if self.llm is None:
            return CommandResult(
                text=text, intent=UNKNOWN, source="none",
                parse_ms=(time.perf_counter() - t0) * 1000.0,
            )
        try:
            parsed = self.llm.parse(text)
            intent, slots = parsed.intent, parsed.slots
        except Exception:  # noqa: BLE001
            logger.exception("intent LLM failed")
            intent, slots = UNKNOWN, {}
        return CommandResult(
            text=text,
            intent=intent,
            slots=slots,
            source="llm",
            parse_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def floor_owner(self) -> Optional[Command]:
        """The enabled command holding the floor, if any (stale floors are cleared)."""
        name = self.ctx.floor
        if not name:
            return None
        cmd = self.registry.get(name)
        if cmd is None or not self.registry.is_enabled(name):
            self.ctx.floor = None
            return None
        try:
            holds = cmd.holds_floor(self.ctx)
        except Exception:  # noqa: BLE001
            logger.exception("floor owner %s holds_floor failed", name)
            holds = False
        if not holds:
            if self.ctx.floor == name:
                self.ctx.floor = None
            return None
        return cmd

    def _classify_floor(self, text: str, owner: Command) -> Optional[CommandResult]:
        """Fast-path only: the owner's own intents, or an exact generic stop."""
        t0 = time.perf_counter()
        norm = strip_fillers(normalize(text))
        # A raw match ("nota: …") is an explicit command: it wins over the floor.
        raw = self.registry.raw_match(text)
        if raw is not None:
            return CommandResult(
                text=text,
                intent=raw.intent,
                slots=raw.slots,
                source="fastpath",
                parse_ms=(time.perf_counter() - t0) * 1000.0,
                score=raw.score,
            )
        fast = None
        try:
            fast = owner.fast_match(norm) if norm else None
        except Exception:  # noqa: BLE001
            logger.exception("floor owner %s fast_match failed", owner.name)
        if fast is None:
            fast = self.fastpath.match(text)
        if fast is None:
            return None
        own = {i.name for i in owner.intents()}
        exact = (fast.score or 0.0) >= 1.0
        exact_cancel = fast.intent == "cancel" and exact
        aside = (
            exact
            and fast.intent not in own
            and fast.intent not in FLOOR_NEVER_ASIDE
            and len(norm.split()) <= FLOOR_ASIDE_MAX_WORDS
        )
        if fast.intent not in own and not exact_cancel and not aside:
            return None
        if exact_cancel:
            self.ctx.last_active = owner.name  # "stop" ends the conversation
        return CommandResult(
            text=text,
            intent=fast.intent,
            slots=fast.slots,
            source="fastpath",
            parse_ms=(time.perf_counter() - t0) * 1000.0,
            score=fast.score,
        )

    def handle(self, text: str) -> CommandResult:
        owner = self.floor_owner()
        aside_of: Optional[Command] = None
        if owner is not None:
            routed = self._classify_floor(text, owner)
            if routed is None:
                return self._handle_floor(text, owner)
            result = routed
            if result.intent not in {i.name for i in owner.intents()} and result.intent != "cancel":
                aside_of = owner  # a local command mid-conversation: the floor stays
        else:
            result = self.classify(text)
            if result.intent == UNKNOWN and self.chain:
                answered = self._chain_reply(text)
                if answered is not None:
                    logger.info(
                        "command %r → chain %s (%.0f ms, skipped %s) → %r",
                        text, answered.source, answered.parse_ms, answered.skipped, answered.reply,
                    )
                    return answered
        handler = self.registry.handler_for(result.intent)
        if handler is None:  # disabled meanwhile, or a stale LLM answer
            result.intent, result.slots = UNKNOWN, {}
            handler = self.registry.handler_for(UNKNOWN)
        assert handler is not None
        self.ctx.utterance = text
        self.ctx.norm = strip_fillers(normalize(text))
        try:
            result.reply = handler(result.slots, self.ctx)
        except Exception:  # noqa: BLE001
            logger.exception("handler %s failed", result.intent)
            fallback = self.registry.handler_for(UNKNOWN)
            result.reply = fallback({}, self.ctx) if fallback else ""
        if aside_of is not None and self.ctx.floor == aside_of.name:
            self._aside(aside_of, text, result.reply, result.intent)
        logger.info(
            "command %r → %s %s via %s (%.0f ms) → %r",
            text, result.intent, result.slots, result.source, result.parse_ms, result.reply,
        )
        return result

    def _aside(self, owner: Command, text: str, reply: str, source: str) -> None:
        try:
            owner.on_floor_aside(text, reply, source, self.ctx)
        except Exception:  # noqa: BLE001
            logger.exception("floor owner %s on_floor_aside failed", owner.name)

    def _handle_floor(self, text: str, owner: Command) -> CommandResult:
        self.ctx.utterance = text
        self.ctx.norm = strip_fillers(normalize(text))
        result = CommandResult(text=text, intent=f"{owner.name}.converse", source="floor")
        t0 = time.perf_counter()
        try:
            reply = owner.try_converse(text, self.ctx)
            if reply is None:
                # The holder (pawn-server) can't answer: let the rest of the chain try.
                skipped = [f"{owner.name}: unreachable"]
                answered = self._chain_reply(text, exclude=owner.name, skipped=skipped)
                if answered is not None:
                    self._aside(owner, text, answered.reply, answered.source)
                    return answered
                result.skipped = skipped
                reply = owner.converse(text, self.ctx)
            result.reply = reply
        except Exception:  # noqa: BLE001
            logger.exception("converse %s failed", owner.name)
            result.reply = self.ctx.t("Qualcosa è andato storto.", "Something went wrong.")
        result.parse_ms = (time.perf_counter() - t0) * 1000.0
        logger.info("floor %s %r → %r (%.0f ms)", owner.name, text, result.reply, result.parse_ms)
        return result
