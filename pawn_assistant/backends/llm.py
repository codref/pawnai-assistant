"""Remote-first intent parsing + reply phrasing with the local llama.cpp model as fallback.

``FallbackLLM`` exposes the surface ``WakeLoop``, ``CommandRouter`` and
``ReplyPhraser`` already use on ``IntentLLM`` (``resident``, ``parse``,
``stream_chat``, ``warmup``, ``add_warmup``, ``set_intents``). While the remote
leads the chain and is healthy, the local model is never loaded.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterable, Iterator
from typing import Any

from pawn_assistant.backends.chain import Chain, NoBackend, RemoteGate
from pawn_assistant.backends.edge_client import EdgeClient, EdgeError
from pawn_assistant.commands.base import Intent
from pawn_assistant.commands.llm import (
    IntentLLM,
    LLMParse,
    _resolve,
    build_json_schema,
    build_system_prompt,
    parse_output,
)

logger = logging.getLogger(__name__)


class RemoteIntentLLM:
    id = "remote"

    def __init__(
        self,
        gate: RemoteGate,
        *,
        intents: Iterable[Intent] | None = None,
        intent_model: str = "",
        phrase_model: str = "",
    ) -> None:
        self.gate = gate
        self.intent_model = intent_model
        self.phrase_model = phrase_model or intent_model
        self.last_model: str | None = None
        self.set_intents(_resolve(intents))

    @property
    def client(self) -> EdgeClient:
        return self.gate.client

    def unavailable(self) -> str | None:
        return self.gate.unavailable()

    def set_intents(self, intents: Iterable[Intent], *, warm: bool = True) -> None:
        intents = tuple(intents)
        self._names = frozenset(i.name for i in intents)
        self.system_prompt = build_system_prompt(intents)
        self.schema = build_json_schema(intents)

    def parse(self, text: str) -> LLMParse:
        t0 = time.perf_counter()
        out = self.client.intent(self.system_prompt, text.strip()[:300], self.schema, model=self.intent_model)
        content = out.get("content")
        raw = content if isinstance(content, str) else json.dumps(content or {}, ensure_ascii=False)
        self.last_model = out.get("model")
        if not raw.strip() or raw.strip() == "{}":
            # No JSON at all (e.g. a reasoning model spent its budget thinking):
            # a failed call, not "unknown" — else every command would silently
            # fall through to the agent. The chain trips this role and falls back.
            raise EdgeError(f"empty intent from {self.last_model or 'server'}")
        intent, slots = parse_output(raw.strip(), self._names)
        return LLMParse(intent=intent, slots=slots, infer_ms=(time.perf_counter() - t0) * 1000.0, raw=raw)

    def stream_chat(self, messages: list[dict[str, str]], **sampling: Any) -> Iterator[str]:
        sampling.pop("seed", None)  # local-only concern (llama-cpp seed reuse)
        return self.client.phrase(messages, model=self.phrase_model, **sampling)


class LocalLLM:
    """Chain adapter around the in-process :class:`IntentLLM`."""

    id = "local"
    gate = None

    def __init__(self, llm: IntentLLM) -> None:
        self.llm = llm

    def unavailable(self) -> str | None:
        return None

    def parse(self, text: str) -> LLMParse:
        return self.llm.parse(text)

    def stream_chat(self, messages: list[dict[str, str]], **sampling: Any) -> Iterator[str]:
        return self.llm.stream_chat(messages, **sampling)


class FallbackLLM:
    def __init__(self, backends: list[Any], *, local_standby: bool = True) -> None:
        self.chain = Chain(backends, name="llm")
        self.local: IntentLLM | None = next((b.llm for b in backends if isinstance(b, LocalLLM)), None)
        self.remote: RemoteIntentLLM | None = next(
            (b for b in backends if isinstance(b, RemoteIntentLLM)), None
        )
        if self.remote is not None and self.local is not None and local_standby:
            self.remote.gate.on_trip.append(lambda _why: self._standby())

    # -- state -----------------------------------------------------------

    def _lead(self) -> Any | None:
        return self.chain.first()

    @property
    def remote_leads(self) -> bool:
        return self.remote is not None and self._lead() is self.remote

    @property
    def resident(self) -> bool:
        """True when a turn needs no local load: the remote leads, or local is loaded."""
        return self.remote_leads or bool(self.local is not None and self.local.resident)

    @property
    def local_resident(self) -> bool:
        return bool(self.local is not None and self.local.resident)

    def describe(self) -> dict[str, Any]:
        out = self.chain.describe()
        out["local_resident"] = self.local_resident
        if self.remote is not None:
            out["remote_model"] = self.remote.last_model or self.remote.intent_model or None
        return out

    def _standby(self) -> None:
        local = self.local
        if local is None or local.resident:
            return
        logger.info("remote LLM down — loading the local model on standby")
        threading.Thread(target=self._safe_local_warmup, name="pawn-llm-standby", daemon=True).start()

    def _safe_local_warmup(self) -> None:
        try:
            if self.local is not None:
                self.local.warmup()
        except Exception:
            logger.exception("local LLM standby warmup failed")

    # -- IntentLLM surface -------------------------------------------------

    def set_intents(self, intents: Iterable[Intent], *, warm: bool = True) -> None:
        intents = tuple(intents)
        if self.remote is not None:
            self.remote.set_intents(intents)
        if self.local is not None:
            self.local.set_intents(intents, warm=warm)

    def add_warmup(self, fn: Any) -> None:
        if self.local is not None:
            self.local.add_warmup(fn)

    def remote_parts(self) -> list[str]:
        return ["llm"] if self.remote_leads else []

    def warmup(self) -> None:
        """Warm only the backend that will answer: never loads local while remote leads."""
        lead = self._lead()
        if lead is None:
            return
        if lead is self.remote:
            try:
                self.remote.client.warm(["llm"])
            except EdgeError as exc:
                self.remote.gate.failed(exc)
                if self.local is not None and self._lead() is not None:
                    self._safe_local_warmup()
            return
        if self.local is not None:
            self.local.warmup()

    def parse(self, text: str) -> LLMParse:
        try:
            return self.chain.run(lambda b: b.parse(text))
        except NoBackend as exc:
            raise RuntimeError(str(exc)) from exc

    def stream_chat(self, messages: list[dict[str, str]], **sampling: Any) -> Iterator[str]:
        """Fall back only before the first token; a mid-stream failure ends the reply."""
        skipped: list[str] = []
        for backend in self.chain.backends:
            why = backend.unavailable()
            if why is not None:
                skipped.append(f"{backend.id}: {why}")
                continue
            started = False
            try:
                for piece in backend.stream_chat(messages, **dict(sampling)):
                    if not started:
                        started = True
                        self.chain.status.last_used = backend.id
                        self.chain.status.skipped = skipped
                    yield piece
            except EdgeError as exc:
                if backend.gate is not None:
                    backend.gate.failed(exc)
                if started:
                    logger.warning("remote phrasing broke mid-stream: %s", exc)
                    return
                skipped.append(f"{backend.id}: {exc}")
                continue
            if backend.gate is not None:
                backend.gate.ok()
            return
        raise RuntimeError(f"llm: no backend answered ({'; '.join(skipped) or 'empty chain'})")
