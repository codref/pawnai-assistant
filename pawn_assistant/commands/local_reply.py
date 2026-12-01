"""Brief free-form answers from the local intent LLM (the ``local`` reply backend).

Used by the router's reply chain when no local command matched and pawn-server
is not first or is unreachable. No grammar, a short system prompt and the last
few exchanges, so offline answers are not stateless. It has no tools: anything
actionable is a local command, matched before the chain runs.
"""

from __future__ import annotations

import logging
from collections import deque
from typing import Any, Optional

logger = logging.getLogger(__name__)

_SYSTEM = {
    "it": (
        "Sei PAWN, un assistente vocale che funziona offline. Rispondi in italiano, "
        "in una o due frasi brevi, senza elenchi né markdown. Se non sai qualcosa, dillo."
    ),
    "en": (
        "You are PAWN, an offline voice assistant. Answer in English in one or two short "
        "sentences, with no lists or markdown. If you don't know something, say so."
    ),
}


class LocalReplier:
    def __init__(self, llm: Any, *, max_tokens: int = 80, history: int = 3) -> None:
        self.llm = llm
        self.max_tokens = max_tokens
        self._history: deque[tuple[str, str]] = deque(maxlen=max(0, history))

    def unavailable(self) -> Optional[str]:
        return None if self.llm is not None else "no local model"

    def reset(self) -> None:
        self._history.clear()

    def __call__(self, text: str, lang: str = "it") -> Optional[str]:
        if self.llm is None:
            return None
        messages = [{"role": "system", "content": _SYSTEM.get(lang[:2], _SYSTEM["en"])}]
        for user, answer in self._history:
            messages += [{"role": "user", "content": user}, {"role": "assistant", "content": answer}]
        messages.append({"role": "user", "content": text})
        try:
            reply = "".join(
                self.llm.stream_chat(messages, temperature=0.4, max_tokens=self.max_tokens)
            ).strip()
        except Exception:  # noqa: BLE001
            logger.exception("local reply failed")
            return None
        if not reply:
            return None
        self._history.append((text, reply))
        return reply
