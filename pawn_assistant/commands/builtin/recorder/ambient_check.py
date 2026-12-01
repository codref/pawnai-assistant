"""Coherence check + session name for ambient recording candidates.

The recorder's :class:`~pawnai_recorder.core.ambient.AmbientMonitor` hands the
first minutes of a speech segment here. We transcribe it with the same
remote-first ASR the voice loop uses (pawn-server ``/edge/asr``, local Whisper
as fallback), then ask one LLM call whether it is a real multi-turn
conversation and what to call it: ``/edge/intent`` with a JSON schema, then
``/edge/phrase`` with a JSON-only prompt, then the local chat model. The model is
``recorder.ambient.check_model``, else pawn-server's ``background`` model (the
interactive intent model is tuned for tiny budgets and often returns nothing).

Returns ``{coherent: bool | None, title, slug, reason, language}``; ``None``
means "could not decide" (no backend), and the candidate is kept for a manual
decision.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

import numpy as np

logger = logging.getLogger(__name__)

PIECE_S = 30.0  # ASR pieces: keeps each /edge/asr upload small
MIN_WORDS = 25  # less than this in ~90 s of "speech" is not a conversation
MAX_CHARS = 3000
CHAT_MAX_CHARS = 1500  # the local model's context is sized for the intent prompt

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "coherent": {"type": "boolean"},
        "title": {"type": "string"},
        "slug": {"type": "string"},
        "language": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["coherent", "title", "slug", "reason"],
}

SYSTEM = (
    "You screen audio transcripts captured by an always-on desk recorder. "
    "Decide if the transcript is a real conversation worth keeping: people talking "
    "to each other (meeting, call, discussion, interview, planning), with several turns "
    "and a recognisable topic. It is NOT one when it is mostly TV, radio, music lyrics, "
    "a video playing, a single person muttering, isolated remarks, or ASR noise / gibberish. "
    "Reply with JSON only: "
    '{"coherent": true|false, "title": "<3-6 word title in the transcript language>", '
    '"slug": "<2-4 lowercase ascii words joined by hyphens>", '
    '"language": "<iso code>", "reason": "<max 12 words>"}.'
)

_JSON_RE = re.compile(r"\{.*\}", re.S)


def parse_verdict(raw: Any) -> Optional[dict[str, Any]]:
    """The model's JSON (dict or text with a JSON object in it) → verdict, or None."""
    if isinstance(raw, dict):
        data = raw
    else:
        m = _JSON_RE.search(str(raw or ""))
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except ValueError:
            return None
    if not isinstance(data, dict) or not isinstance(data.get("coherent"), bool):
        return None
    return {
        "coherent": data["coherent"],
        "title": str(data.get("title") or "").strip()[:80],
        "slug": str(data.get("slug") or "").strip()[:60],
        "language": str(data.get("language") or "").strip()[:8],
        "reason": str(data.get("reason") or "").strip()[:160],
    }


class AmbientChecker:
    """Callable ``(audio float32 mono, sample_rate) -> verdict`` for the ambient monitor."""

    def __init__(self, *, asr: Any = None, remote: Any = None, llm: Any = None, model: str = "") -> None:
        self.model = model  # recorder.ambient.check_model ("" = server background model)
        self.asr = asr  # WhisperASR | FallbackASR (``transcribe(audio, sr)``)
        self.remote = remote  # RemoteHub (``client.intent`` behind ``gates["llm"]``)
        self.llm = llm  # IntentLLM | FallbackLLM (``stream_chat``)

    def __call__(self, audio: np.ndarray, sample_rate: int) -> dict[str, Any]:
        if self.asr is None:
            return {"coherent": None, "reason": "no ASR backend"}
        text = self.transcribe(audio, sample_rate)
        words = len(text.split())
        logger.info("ambient check: %d words transcribed", words)
        if words < MIN_WORDS:
            return {"coherent": False, "title": "", "slug": "", "reason": f"only {words} words"}
        verdict = self.judge(text[:MAX_CHARS])
        if verdict is None:
            return {"coherent": None, "reason": "no LLM verdict"}
        return verdict

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        step = int(PIECE_S * sample_rate)
        parts: list[str] = []
        for start in range(0, len(audio), step):
            piece = audio[start : start + step]
            if len(piece) < sample_rate:  # < 1 s tail
                continue
            try:
                text = self.asr.transcribe(piece, sample_rate).text
            except Exception as exc:  # noqa: BLE001
                logger.warning("ambient check: ASR failed on a piece: %s", exc)
                continue
            if text:
                parts.append(text.strip())
        return " ".join(parts).strip()

    def judge(self, text: str) -> Optional[dict[str, Any]]:
        """Edge ``/intent`` (JSON schema), then edge ``/phrase`` (JSON prompt), then the
        local chat model. Each step runs only if the previous gave no verdict."""
        for step in (self._judge_intent, self._judge_phrase, self._judge_chat):
            verdict = step(text)
            if verdict is not None:
                return verdict
        return None

    # ------------------------------------------------------------------ remote

    def _gate(self) -> Any:
        hub = self.remote
        gate = hub.gates.get("llm") if hub is not None and hasattr(hub, "gates") else None
        if gate is None or gate.unavailable() is not None:
            return None
        return gate

    def resolve_model(self) -> str:
        """``check_model``, else the server's ``background`` model, else the intent model.

        Interactive intent models are tuned for tiny budgets (and reasoning models
        spend them thinking); a background model answers this JSON reliably.
        """
        if self.model:
            return self.model
        hub = self.remote
        cached = getattr(hub, "_ambient_check_model", None)
        if cached is not None:
            return cached
        model = ""
        try:
            model = str((hub.client.models() or {}).get("background") or "")
        except Exception:  # noqa: BLE001
            model = ""
        model = model or str(getattr(getattr(hub, "cfg", None), "intent_model", "") or "")
        try:
            hub._ambient_check_model = model
        except Exception:  # noqa: BLE001
            pass
        return model

    def _failed(self, gate: Any, exc: Exception) -> None:
        failed = getattr(gate, "failed", None)
        if failed is None:
            return
        try:
            failed(exc)
        except Exception:  # noqa: BLE001
            pass

    def _judge_intent(self, text: str) -> Optional[dict[str, Any]]:
        gate = self._gate()
        if gate is None:
            return None
        model = self.resolve_model()
        try:
            out = self.remote.client.intent(SYSTEM, text, SCHEMA, model=model)
        except Exception as exc:  # noqa: BLE001
            logger.info("ambient check: edge intent (%s) failed: %s", model or "default", exc)
            self._failed(gate, exc)
            return None
        verdict = parse_verdict(out.get("content"))
        if verdict is None:
            logger.info("ambient check: edge intent (%s) gave no JSON verdict", out.get("model") or model)
        return verdict

    def _judge_phrase(self, text: str) -> Optional[dict[str, Any]]:
        gate = self._gate()
        phrase = getattr(getattr(self.remote, "client", None), "phrase", None)
        if gate is None or phrase is None:
            return None
        model = self.resolve_model()
        try:
            raw = "".join(phrase(_messages(text), model=model, temperature=0.0, max_tokens=200))
        except Exception as exc:  # noqa: BLE001
            logger.info("ambient check: edge phrase (%s) failed: %s", model or "default", exc)
            return None
        return parse_verdict(raw)

    # ------------------------------------------------------------------ local

    def _judge_chat(self, text: str) -> Optional[dict[str, Any]]:
        llm = self.llm
        if llm is None or not hasattr(llm, "stream_chat"):
            return None
        try:
            raw = "".join(llm.stream_chat(_messages(text[:CHAT_MAX_CHARS]), temperature=0.0, max_tokens=160))
        except Exception as exc:  # noqa: BLE001
            logger.warning("ambient check: chat model failed: %s", exc)
            return None
        return parse_verdict(raw)


def _messages(text: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Transcript:\n{text}\n\nJSON:"},
    ]


__all__ = ["AmbientChecker", "parse_verdict", "SCHEMA", "SYSTEM"]
