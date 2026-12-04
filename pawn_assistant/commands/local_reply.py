"""Brief free-form answers from the local intent LLM (the ``local`` reply backend).

Used by the router's reply chain when no local command matched and pawn-server
is not first or is unreachable. No grammar, a short system prompt and the last
few exchanges, so offline answers are not stateless. It has no tools: anything
actionable is a local command, matched before the chain runs.

With a shared :class:`~pawn_assistant.commands.dialog.Dialog` its context is
the recent exchanges of *every* backend, so answering while pawn-server is
down it still knows what pawn said a minute ago.
"""

from __future__ import annotations

import logging
from collections import deque
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:  # pragma: no cover
    from pawn_assistant.commands.dialog import Dialog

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


def system_prompt(lang: str) -> str:
    code = (lang or "en")[:2]
    if code in _SYSTEM:
        return _SYSTEM[code]
    from pawn_assistant.lang import lang_name

    return _SYSTEM["en"].replace("in English", f"in {lang_name(code)}")


class LocalReplier:
    # Older exchanges are another topic for a two-sentence offline answer.
    MAX_AGE_S = 30 * 60.0

    def __init__(
        self, llm: Any, *, max_tokens: int = 80, history: int = 3, dialog: Optional["Dialog"] = None
    ) -> None:
        self.llm = llm
        self.max_tokens = max_tokens
        self.history = max(0, history)
        self.dialog = dialog
        self._history: deque[tuple[str, str]] = deque(maxlen=self.history)

    def unavailable(self) -> Optional[str]:
        return None if self.llm is not None else "no local model"

    def reset(self) -> None:
        self._history.clear()
        if self.dialog is not None:
            self.dialog.clear()

    def _context(self) -> list[tuple[str, str]]:
        if self.dialog is None:
            return list(self._history)
        return [(e.user, e.reply) for e in self.dialog.recent(self.history, max_age_s=self.MAX_AGE_S)]

    def __call__(self, text: str, lang: str = "it") -> Optional[str]:
        if self.llm is None:
            return None
        messages = [{"role": "system", "content": system_prompt(lang)}]
        for user, answer in self._context():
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
        if self.dialog is not None:
            self.dialog.add(text, reply, source="local")
        else:
            self._history.append((text, reply))
        return reply
