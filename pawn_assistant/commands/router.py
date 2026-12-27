"""Transcript → intent → reply. Fast-path first, local LLM on a miss.

What still matches no command walks the reply chain (``brain.chain``):
``pawn`` (pawn-server, through the pawn command) and/or ``local`` (a brief
answer from the local LLM), in the user's order. The first backend that is
available and answers wins; local commands never reach the server.

Mid-conversation, an utterance that mentions (or sounds like) another
command's ``cues`` ("metti un taimer") goes to the intent model before the
conversation gets it; only a pick of a local command runs.

Length decides the role (``command_max_words``): only a short utterance can
be a command. A longer one is content — for the floor holder, else the reply
chain — and is never shown to the intent model, so a 40-second monologue that
mentions "timer" or "conversazione" is not turned into that command. Two
explicit exceptions: a raw match ("nota: …", dictation is long by nature) and
an *opener* — a command phrase at the start of the utterance ("facciamo una
conversazione, vorrei capire…") that runs its intent with the rest of the
utterance as its ``content`` slot.

Each result carries the ``rule`` that decided it (the turn journal logs it).

Questions: a command whose ``needs`` slots were not said, and cannot be found
in the sentence, is asked about (``Intent.ask``: "Per quanto tempo?"). The
next utterance, within :data:`ANSWER_S`, completes it unless it is a command
of its own or does not fit; "lascia perdere" drops only the question.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, Sequence

from pawn_assistant.commands.base import SLOT_INT, UNKNOWN, Command, CommandContext, Intent
from pawn_assistant.commands.fastpath import FastPath
from pawn_assistant.commands.numbers import number_pattern, parse_number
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

# Longer than this (normalised words) is content, never a command.
COMMAND_MAX_WORDS = 12

# How long a question waits for its answer.
ANSWER_S = 30.0
# Answers that drop the question and nothing else.
_DROP_QUESTION = frozenset({
    "lascia perdere", "lascia stare", "niente", "non importa", "annulla", "no", "no grazie",
    "never mind", "nevermind", "forget it", "cancel", "no thanks", "nothing",
})
_NUMBER_RE = re.compile(rf"\b({number_pattern()})\b")
# Longest free-text answer taken as a string slot.
_MAX_STR_ANSWER = 40


@dataclass
class _Question:
    """A command waiting for one of its ``needs`` slots."""

    intent: str
    slots: dict[str, Any]
    source: str
    until: float


class IntentParser(Protocol):
    resident: bool

    def parse(self, text: str) -> Any: ...  # returns object with .intent / .slots


@dataclass
class CommandResult:
    text: str
    intent: str
    slots: dict[str, Any] = field(default_factory=dict)
    reply: str = ""
    source: str = "fastpath"  # fastpath | llm | none | floor | pawn | local | ask | answer
    parse_ms: float = 0.0
    score: Optional[float] = None
    # Reply-chain backends passed over ("pawn: unreachable").
    skipped: list[str] = field(default_factory=list)
    # Which routing rule decided: short-command, llm, long-content, opener+content,
    # raw, answer, floor, floor-own, aside, cued-llm, chain, none.
    rule: str = ""

    def as_event(self) -> dict[str, Any]:
        return {
            "type": "event",
            "name": "intent",
            "intent": self.intent,
            "slots": self.slots,
            "source": self.source,
            "rule": self.rule,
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
        clock: Callable[[], float] = time.monotonic,
        command_max_words: int = COMMAND_MAX_WORDS,
    ) -> None:
        self.ctx = ctx or CommandContext()
        self.command_max_words = int(command_max_words)
        if registry is None:
            registry = self.ctx.registry or CommandRegistry(entry_points=False)
        self.registry = registry
        if self.ctx.registry is not registry:
            registry.setup(self.ctx)
        self.llm = llm
        self.fastpath = FastPath(registry, min_ratio=fastpath_ratio)
        self.chain = [str(c).strip().lower() for c in chain if str(c).strip()]
        self.local_reply = local_reply
        self.clock = clock
        self._question: Optional[_Question] = None

    # ------------------------------------------------------------ questions

    def awaiting_answer(self) -> bool:
        """A question is open: the loop keeps the mic open for the answer."""
        q = self._question
        return q is not None and self.clock() <= q.until

    def drop_question(self) -> None:
        self._question = None

    def _recover(self, intent: str, norm: str) -> dict[str, Any]:
        cmd = self.registry.command_for(intent)
        if cmd is None or not norm:
            return {}
        try:
            found = cmd.recover_slots(intent, norm) or {}
        except Exception:  # noqa: BLE001
            logger.exception("command %s recover_slots failed", cmd.name)
            return {}
        return {k: v for k, v in found.items() if _said(v)}

    @staticmethod
    def _plain_answer(spec: Intent, norm: str) -> dict[str, Any]:
        """The answer as the value of the one slot asked about, when its type says how."""
        if len(spec.needs) != 1 or not norm:
            return {}
        slot = spec.needs[0]
        if spec.slots.get(slot) == SLOT_INT:
            m = _NUMBER_RE.search(norm)
            value = parse_number(m.group(1)) if m else None
            return {slot: value} if value else {}
        return {slot: norm} if len(norm) <= _MAX_STR_ANSWER else {}

    def _question_for(self, result: CommandResult) -> Optional[str]:
        """Before running ``result``: fill a missing ``needs`` slot from the
        sentence, or ask for it. Returns the question, or None to run."""
        spec = self.registry.intent(result.intent)
        if spec is None or not spec.needs or any(_said(result.slots.get(s)) for s in spec.needs):
            return None
        found = self._recover(result.intent, strip_fillers(normalize(result.text)))
        if found:
            logger.info("%s: %s taken from the words", result.intent, found)
            result.slots.update(found)
            return None
        if not spec.ask:
            return None
        self._question = _Question(result.intent, dict(result.slots), result.source, self.clock() + ANSWER_S)
        return self.ctx.t(*spec.ask)

    def _answer(self, text: str) -> Optional[CommandResult]:
        """``text`` as the answer to the open question; None = route it."""
        q, self._question = self._question, None
        if q is None or self.clock() > q.until:
            return None
        norm = strip_fillers(normalize(text))
        fast = self.registry.raw_match(text) or self.fastpath.match(text)
        exact = fast is not None and (fast.score or 0.0) >= 1.0
        if norm in _DROP_QUESTION or (exact and fast.intent == "cancel"):  # type: ignore[union-attr]
            return CommandResult(
                text=text, intent=q.intent, source="answer",
                reply=self.ctx.t("Va bene, lascio stare.", "OK, never mind."),
            )
        if exact:
            return None  # a command of its own
        spec = self.registry.intent(q.intent)
        if spec is None or self.registry.handler_for(q.intent) is None:
            return None
        found = self._recover(q.intent, norm) or self._plain_answer(spec, norm)
        if not found:
            logger.info("question for %s dropped: %r does not answer it", q.intent, text)
            return None
        return CommandResult(text=text, intent=q.intent, slots={**q.slots, **found}, source="answer")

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
                rule="short-command",
            )
        if self.llm is None:
            return CommandResult(
                text=text, intent=UNKNOWN, source="none",
                parse_ms=(time.perf_counter() - t0) * 1000.0, rule="none",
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
            rule="llm",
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
                rule="raw",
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
            rule="cancel" if exact_cancel else "floor-own",
        )

    def _cued_model(self, text: str, owner: Command) -> Optional[CommandResult]:
        """Mid-conversation: an utterance with another command's cue goes to
        the intent model; only its pick of a local command counts."""
        if self.llm is None:
            return None
        norm = strip_fillers(normalize(text))
        cue = self.registry.cued_command(norm, exclude={owner.name})
        if cue is None:
            return None
        t0 = time.perf_counter()
        try:
            parsed = self.llm.parse(text)
            intent, slots = parsed.intent, dict(parsed.slots or {})
        except Exception:  # noqa: BLE001
            logger.exception("intent LLM failed on a cued utterance")
            return None
        ms = (time.perf_counter() - t0) * 1000.0
        own = {i.name for i in owner.intents()}
        target = self.registry.command_for(intent)
        if intent in FLOOR_NEVER_ASIDE or intent == "cancel" or intent in own or target is None or target is owner:
            logger.info("cue %s in %r: model picked %s (%.0f ms) — left to %s", cue, text, intent, ms, owner.name)
            return None
        logger.info("cue %s in %r: model picked %s (%.0f ms)", cue, text, intent, ms)
        return CommandResult(text=text, intent=intent, slots=slots, source="llm", parse_ms=ms, rule="cued-llm")

    def is_long(self, text: str) -> bool:
        """Too long to be a command: content for the conversation."""
        if self.command_max_words <= 0:
            return False
        return len(strip_fillers(normalize(text)).split()) > self.command_max_words

    def _take_note(self, text: str) -> Optional[CommandResult]:
        """During a take every note phrase is a note of that recording, before
        any other command that listens for the same words."""
        cmd = self.registry.get("recorder") if self.ctx.taking else None
        match = getattr(cmd, "note_match", None)
        hit = match(text) if match is not None else None
        if hit is None or self.registry.handler_for(hit.intent) is None:
            return None
        self._question = None
        result = CommandResult(
            text=text, intent=hit.intent, slots=hit.slots, source="fastpath", score=hit.score, rule="take-note",
        )
        return self._finish(result, text, None)

    def handle_take(self, text: str) -> CommandResult:
        """A spoken command while a recording runs: only what commands allow in
        ``during_take``. No model and no conversation, so nothing said in the
        meeting can reach either."""
        t0 = time.perf_counter()
        self._question = None
        noted = self._take_note(text)
        if noted is not None:
            return noted
        fast = self.fastpath.match(text)
        if fast is not None:
            cmd = self.registry.command_for(fast.intent)
            if cmd is not None and fast.intent in cmd.during_take:
                return self._finish(CommandResult(
                    text=text, intent=fast.intent, slots=fast.slots, source="fastpath",
                    parse_ms=(time.perf_counter() - t0) * 1000.0, score=fast.score, rule="take",
                ), text, None)
        logger.info("not a recorder command during a take: %r", text)
        return CommandResult(
            text=text, intent=UNKNOWN, source="none", rule="take-refused",
            parse_ms=(time.perf_counter() - t0) * 1000.0,
            reply=self.ctx.t("Non durante una registrazione.", "Not during a recording."),
        )

    def handle(self, text: str) -> CommandResult:
        noted = self._take_note(text)
        if noted is not None:
            return noted
        owner = self.floor_owner()
        if text.strip() and self.is_long(text):
            return self._handle_long(text, owner)
        aside_of: Optional[Command] = None
        answered = self._answer(text) if text.strip() else None
        if answered is not None:
            answered.rule = "answer"
            if owner is not None and self.ctx.floor == owner.name:
                aside_of = owner
            return self._finish(answered, text, aside_of, run=not answered.reply)
        if owner is not None:
            routed = self._classify_floor(text, owner) or self._cued_model(text, owner)
            if routed is None:
                return self._handle_floor(text, owner)
            result = routed
            if result.intent not in {i.name for i in owner.intents()} and result.intent != "cancel":
                aside_of = owner  # a local command mid-conversation: the floor stays
                if result.rule == "floor-own":
                    result.rule = "aside"
        else:
            result = self.classify(text)
            if result.intent == UNKNOWN and self.chain:
                answered = self._chain_reply(text)
                if answered is not None:
                    answered.rule = "chain"
                    logger.info(
                        "command %r → chain %s (%.0f ms, skipped %s) → %r",
                        text, answered.source, answered.parse_ms, answered.skipped, answered.reply,
                    )
                    return answered
        return self._finish(result, text, aside_of)

    def _handle_long(self, text: str, owner: Optional[Command]) -> CommandResult:
        """A long utterance: content, unless it is a raw command or starts with an opener."""
        t0 = time.perf_counter()
        if self._question is not None:
            logger.info("question for %s dropped: a long utterance is not its answer", self._question.intent)
            self._question = None
        raw = self.registry.raw_match(text)
        if raw is not None:
            result = CommandResult(
                text=text, intent=raw.intent, slots=raw.slots, source="fastpath",
                parse_ms=(time.perf_counter() - t0) * 1000.0, score=raw.score, rule="raw",
            )
            aside_of = owner if owner is not None and raw.intent not in {i.name for i in owner.intents()} else None
            return self._finish(result, text, aside_of)
        opened = self.registry.opener(strip_fillers(normalize(text)), text)
        if opened is not None:
            result = CommandResult(
                text=text, intent=opened.intent, slots=opened.slots, source="fastpath",
                parse_ms=(time.perf_counter() - t0) * 1000.0, score=opened.score, rule="opener+content",
            )
            logger.info("long utterance opens %s with %d chars of content",
                        opened.intent, len(str(opened.slots.get("content") or "")))
            aside_of = None
            if owner is not None and opened.intent not in {i.name for i in owner.intents()}:
                aside_of = owner
            return self._finish(result, text, aside_of)
        logger.info("long utterance (%d words): content, not a command", len(strip_fillers(normalize(text)).split()))
        if owner is not None:
            result = self._handle_floor(text, owner)
            if result.rule in ("", "floor"):
                result.rule = "long-content"
            return result
        if self.chain:
            answered = self._chain_reply(text)
            if answered is not None:
                answered.rule = "long-content"
                logger.info(
                    "long %r → chain %s (%.0f ms, skipped %s) → %r",
                    text, answered.source, answered.parse_ms, answered.skipped, answered.reply,
                )
                return answered
        result = CommandResult(
            text=text, intent=UNKNOWN, source="none",
            parse_ms=(time.perf_counter() - t0) * 1000.0, rule="long-content",
        )
        return self._finish(result, text, None)

    def handle_floor(self, text: str) -> CommandResult:
        """Hand ``text`` to the floor holder as is: no intent matching.

        For text the holder itself collected (a parked buffer): a long
        dictation that happens to contain "ho finito" or "timer" must not end
        the conversation or start a timer."""
        owner = self.floor_owner()
        if owner is None:
            return self.handle(text)
        return self._handle_floor(text, owner)

    def _finish(
        self, result: CommandResult, text: str, aside_of: Optional[Command], *, run: bool = True
    ) -> CommandResult:
        """Ask for a missing detail, or run the handler; then tell the floor owner."""
        if self.registry.handler_for(result.intent) is None:  # disabled meanwhile, or a stale LLM answer
            result.intent, result.slots = UNKNOWN, {}
        self.ctx.utterance = text
        self.ctx.norm = strip_fillers(normalize(text))
        question = self._question_for(result) if run else None
        if question is not None:
            result.reply, result.source = question, "ask"
        elif run:
            handler = self.registry.handler_for(result.intent)
            assert handler is not None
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
        result = CommandResult(text=text, intent=f"{owner.name}.converse", source="floor", rule="floor")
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


def _said(value: Any) -> bool:
    """A slot value that says something (0, "" and None do not)."""
    return value is not None and value != "" and value != 0
