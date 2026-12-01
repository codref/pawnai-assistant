"""``backends:`` YAML section — remote-first / local-fallback order per model.

```yaml
backends:
  server_url: ""        # empty → commands.pawn.server_url
  token: ""             # empty → commands.pawn.token
  llm: [remote, local]  # [local] = standalone device, no network
  tts: [remote, local]
  asr: [remote, local]
  models: {intent: "", phrase: "", asr: ""}   # pawn-server catalog ids / whisper size
  remote_voice: ""
  down_unreachable_s: 60
  down_error_s: 20
  local_standby: true
  timeouts: {connect_s: 1.5, intent_s: 4, phrase_first_token_s: 2.5, asr_s: 6, tts_s: 5}
```
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

REMOTE = "remote"
LOCAL = "local"
_VALID = (REMOTE, LOCAL)
DEFAULT_ORDER = (REMOTE, LOCAL)


def parse_order(raw: Any, default: tuple[str, ...] = DEFAULT_ORDER) -> tuple[str, ...]:
    """``[remote, local]`` / ``"remote,local"`` / ``"local"`` → validated tuple."""
    if raw is None or raw == "":
        return default
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    out: list[str] = []
    for item in items:
        name = str(item).strip().lower()
        if name in _VALID and name not in out:
            out.append(name)
    return tuple(out) or default


def _num(data: Mapping[str, Any], key: str, default: float) -> float:
    try:
        return float(data.get(key, default))
    except (TypeError, ValueError):
        return default


@dataclass
class Timeouts:
    connect_s: float = 1.5
    intent_s: float = 4.0
    phrase_first_token_s: float = 2.5
    asr_s: float = 6.0
    tts_s: float = 5.0
    json_s: float = 5.0


@dataclass
class BackendSettings:
    server_url: str = ""
    token: str = ""
    llm: tuple[str, ...] = DEFAULT_ORDER
    tts: tuple[str, ...] = DEFAULT_ORDER
    asr: tuple[str, ...] = DEFAULT_ORDER
    intent_model: str = ""
    phrase_model: str = ""
    asr_model: str = ""
    conversation_model: str = ""  # commands.pawn.model (agent turns, /v1/pawn/voice)
    remote_voice: str = ""
    language: str = "it"
    down_unreachable_s: float = 60.0
    down_error_s: float = 20.0
    local_standby: bool = True
    timeouts: Timeouts = field(default_factory=Timeouts)

    @property
    def configured(self) -> bool:
        return bool(self.server_url)

    @classmethod
    def from_settings(cls, settings: Any) -> BackendSettings:
        raw = getattr(settings, "backends", None) or {}
        commands = getattr(settings, "commands", None) or {}
        pawn = commands.get("pawn") if isinstance(commands, Mapping) else None
        pawn = pawn if isinstance(pawn, Mapping) else {}
        lang = getattr(settings, "asr_language", None) or getattr(settings, "reply_language", "it") or "it"
        out = cls.from_mapping(raw, fallback_url=pawn.get("server_url"), fallback_token=pawn.get("token"), language=lang)
        out.conversation_model = str(pawn.get("model") or "").strip()
        return out

    @classmethod
    def from_mapping(
        cls,
        raw: Mapping[str, Any] | None,
        *,
        fallback_url: str | None = None,
        fallback_token: str | None = None,
        language: str = "it",
    ) -> BackendSettings:
        raw = raw if isinstance(raw, Mapping) else {}
        models = raw.get("models") if isinstance(raw.get("models"), Mapping) else {}
        t = raw.get("timeouts") if isinstance(raw.get("timeouts"), Mapping) else {}
        d = Timeouts()
        timeouts = Timeouts(**{k: _num(t, k, getattr(d, k)) for k in vars(d)})
        url = str(raw.get("server_url") or fallback_url or "").strip().rstrip("/")
        token = str(raw.get("token") or fallback_token or "").strip()
        intent_model = str(models.get("intent") or "").strip()
        return cls(
            server_url=url,
            token=token,
            llm=parse_order(raw.get("llm")),
            tts=parse_order(raw.get("tts")),
            asr=parse_order(raw.get("asr")),
            intent_model=intent_model,
            phrase_model=str(models.get("phrase") or "").strip() or intent_model,
            asr_model=str(models.get("asr") or "").strip(),
            remote_voice=str(raw.get("remote_voice") or "").strip(),
            language=str(language or "it"),
            down_unreachable_s=_num(raw, "down_unreachable_s", 60.0),
            down_error_s=_num(raw, "down_error_s", 20.0),
            local_standby=bool(raw.get("local_standby", True)),
            timeouts=timeouts,
        )
