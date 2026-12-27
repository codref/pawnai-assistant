"""Talk to the remote pawn agent; unlock its full toolset with an on-screen keypad.

"Parliamo" / "let's start a conversation" opens a conversation: the plugin
takes the floor, so every utterance goes to pawn-server ``/v1/pawn/voice``.

Three lifetimes, kept apart on purpose:

* **Topic** (the server conversation key): looked up once — a registered
  device asks pawn-server for its rolling session (``/v1/pawn/voice/session``),
  an unregistered one makes a local key — then cached until
  ``session_idle_hours`` pass without a turn or the user says "nuova
  conversazione". Ending a conversation never drops or re-resolves it.
* **Access**: ``chat`` (no tools) until unlocked by the keypad code or the
  phone; then ``full`` for ``unlock_max_minutes`` of wall time, like the
  Android client. Only expiry, "blocca", the agent's ``lock`` control or a new
  topic lock it again — not the end of the conversation.
* **Floor** (who gets the next utterance): *hot* after each reply — the mic
  re-opens with no wake word for ``listen_s``; then *warm* — the mic closes but
  the next wake word goes straight back into the conversation, for
  ``conversation_idle_minutes``; then it ends quietly. "Fine conversazione" or
  closing the chat ends it at once.

"Continua qui" takes over the conversation the phone (or another assistant)
was having in the last few minutes (pawn-server ``/v1/pawn/voice/active`` +
``claim``). Turns carry this laptop's ``device_id`` once it is registered
(``pawn-assistant device register``). See pawnai docs/VOICE_PROTOCOL.md.
"""

from __future__ import annotations

import hmac
import logging
import re
import threading
import time
import uuid
from typing import Any, Callable, Optional, Protocol

from pawn_assistant.commands.base import Command, CommandContext, intent
from pawn_assistant.commands.builtin.pawn.client import PawnClient, PawnError, VoiceAnswer
from pawn_assistant.commands.text import FastMatch, normalize, strip_fillers

logger = logging.getLogger(__name__)

CHAT_WIDGET = "pawn:chat"
KEYPAD_WIDGET = "pawn:keypad"
MAX_TURNS_SHOWN = 8
MAX_FAILURES = 3

# Lead-in words before a command phrase ("ok pawn, parliamo").
_LEAD = r"^(?:(?:ok|okay|allora|senti|dai|ehi|hey|ciao|pawn|bene|va\s+bene|ascolta)\s+)*"
# "puoi …", "adesso vorrei …" before a request.
_MODAL = r"(?:(?:possiamo|puoi|potresti|vorrei|voglio|ora|adesso|ok|please|can\s+you|let\s?s)\s+)*"
# Anchored: the phrase starts the utterance. "Ne parliamo dopo" is not a request.
_START_PHRASE = (
    r"(?:parliamo|chiacchieriamo|conversiamo"
    r"|(?:(?:vorrei|voglio|volevo)\s+)?(?:inizia\w*|avvia\w*|comincia\w*|facciamo|fare|apri|start|begin|open|have)"
    r"\s+(?:una\s+|la\s+|a\s+|the\s+)?(?:conversazione|chiacchierata|conversation|chat)"
    r"|let\s?s\s+(?:talk|chat)|(?:vorrei|voglio|volevo)\s+(?:parlare|conversare|parlarti))\b"
)
_START_RE = re.compile(_LEAD + _START_PHRASE)
# Inside a conversation these are checked before anything goes to the agent,
# so they are deliberately loose: a missed "stop" is far worse than ending a
# chat one turn early. Text is already normalize()d (lowercase, no accents).
_END_VERB = (
    r"(?:smett\w*|fine|finisc\w*|finiamo|finire|chiud\w*|termin\w*|interromp\w*"
    r"|ferm\w*|stop\w*|basta|esc\w*|end|quit|exit|close|finish)"
)
_END_OBJECT = (
    r"(?:conversa\w*|parlare|parliamo|ascolt\w*|chiacchier\w*"
    r"|conversation|chat|talking|listening)"
)
# Anchored to the whole (short) utterance: "quando ho finito la riunione…" or
# "ho chiuso la chat con mio fratello e…" must never end the conversation.
_END_RE = re.compile(
    _LEAD + _MODAL +
    rf"(?:{_END_VERB}(?:\s+\w+){{0,2}}\s+{_END_OBJECT}"
    r"|abbiamo finito|ho finito|basta cosi|that s all|we re done|ciao ciao)"
    r"(?:\s+(?:qui|per\s+ora|per\s+oggi|grazie|pawn|per\s+favore|please|thanks|now))*$"
)
# Short utterances (≤ 4 words) that are a stop on their own — incl. Whisper
# mishearings like "fa ermati" for "fermati". Not "ciao": it opens chats too.
_END_SHORT_RE = re.compile(
    r"\b(?:\w*ermat[aio]|ferm\w*|stop\w*|basta|esci|smettila|zitt[oa]|silenzio"
    r"|arrivederci|a dopo|bye|goodbye|shut up|quiet)\b"
)
# Whole utterance only: inside a conversation anything else goes to the agent,
# and "forget about the meeting, what's next?" is a question, not a reset.
_NEW_RE = re.compile(
    r"^(?:(?:ok|okay|allora|senti|dai|pawn)\s+)*(?:"
    r"(?:(?:facciamo|iniziamo|inizia|apri|avvia|start|begin|let\s?s\s+start)\s+)?"
    r"(?:una\s+|un\s+|a\s+)?(?:nuova|un\s?altra|altra|new|another)\s+"
    r"(?:conversazione|chiacchierata|conversation|chat)"
    r"|ricominciamo(?:\s+da\s+capo)?|start\s+(?:over|again)"
    r"|(?:cambiamo|cambia|change)\s+(?:the\s+)?(?:argomento|discorso|subject|topic)"
    r"|new\s+(?:subject|topic)"
    r"|dimentica(?:\s+tutto)?(?:\s+quello\s+che\s+ci\s+siamo\s+detti)?"
    r"|forget\s+(?:about\s+)?(?:it|that|everything)"
    r")(?:\s+(?:per\s+favore|please|grazie))?$"
)
# "Leggimelo tutto": read aloud what the agent only put on the screen.
_READ_RE = re.compile(
    r"^(?:(?:ok|okay|allora|dai|pawn)\s+)*"
    r"(?:leggi(?:melo|mi|lo|ci)?|read(?:\s+(?:me|it|us))?)"
    r"(?:\s+(?:tutto|il\s+resto|lo\s+schermo|i\s+dettagli|quello\s+sullo\s+schermo"
    r"|all|it\s+all|the\s+rest|the\s+screen|the\s+details|out|it\s+out))?"
    r"(?:\s+(?:per\s+favore|please))?$"
)
# Quick drop: "nota: …", "drop, …" (pawnai docs/plans/QUICK_DROP.md). After
# the noun prefixes the colon or comma is required, so "note che cosa hai
# detto" is not a drop; the verbs ("annota comprare il latte") may take plain
# whitespace, since ASR rarely writes the colon. Matched on the raw text
# because normalisation strips punctuation.
_DROP_NOUNS = r"nota|note|drop"
# Verbs with their clitic forms ("segnati", "annotamelo") and the ASR's
# doubled consonant ("annotta"): heard on the laptop mic, 2026-12-17.
_DROP_VERBS = (
    r"(?:appunta|annott?a|segna)(?:ti|mi|telo|melo|lo)?"
    r"|prendi\s+nota|take\s+a\s+note|note\s+down"
)
_DROP_PREFIXES = rf"{_DROP_VERBS}|{_DROP_NOUNS}"
_HEAD = r"^\s*(?:(?:ok|okay|ehi|hey|pawn|jarvis)\b[\s,.!]*)*"
_DROP_RE = re.compile(
    _HEAD
    + rf"(?:(?:{_DROP_PREFIXES})\s*[:,]\s*|(?P<loose>{_DROP_VERBS})\s+(?:(?:che|di|that)\s+)?)"
    r"(?P<text>\S.*?)\s*$",
    re.IGNORECASE | re.DOTALL,
)
# Whitespace form only: "segna questo punto…" is places, "prendi nota di
# questo" names nothing to save.
_DROP_LOOSE_SKIP_RE = re.compile(
    r"^(?:(?:questo|questa|quello|quella|this|that|it)[\s.!?]*$"
    r"|(?:questo\s+(?:punto|posto)|qui|qua|dove|here|where|this\s+(?:place|spot))\b)",
    re.IGNORECASE,
)
# Lenient form for an LLM-picked note.drop with no slot: strip a bare prefix.
_DROP_LOOSE_RE = re.compile(
    _HEAD + rf"(?:{_DROP_PREFIXES})\b[\s:,.]*(?:(?:che|di|that)\s+)?", re.IGNORECASE
)
# A model's note.remind slot can still start with the head ("Ricordami di …").
_REMIND_STRIP_RE = re.compile(
    _HEAD + r"(?:ricordamelo|ricorda(?:\w{0,2}|\s)mi|promemoria|remind\s+me|reminder)\b[\s:,.]*"
    r"(?:(?:di|che|to|that|about)\s+|d['’]\s*)?",
    re.IGNORECASE,
)
# Spoken read-back of a saved note: at most this many words.
_READBACK_WORDS = 12

# Reminder drop: "ricordami tra qualche ora di chiamare Anna", "remind me
# tomorrow at 9 to send the invoice". Only with a body: after di/che/to/that
# (or a colon), or after a time phrase. "Ricordami tra dieci minuti" has none
# and stays timer.set. The time phrase goes to pawn-server raw (``when``); the
# server resolves it.
# "ricordami" and what the ASR makes of it ("ricordasmi", "ricorda mi").
_REMIND_HEAD_RE = re.compile(
    _HEAD + r"(?:ricordamelo|ricorda(?:\w{0,2}|\s)mi|promemoria|remind\s+me|reminder)\b",
    re.IGNORECASE,
)
_N_IT = (
    r"\d+|un|una|uno|due|tre|quattro|cinque|sei|sette|otto|nove|dieci|undici|dodici"
    r"|quindici|venti|trenta|quaranta|quarantacinque|cinquanta|mezz|qualche|alcun[ie]"
    r"|poch[ie]|un\s+paio\s+di|un\s+paio\s+d"
)
_H_IT = (
    r"\d{1,2}(?:[:.]\d{2})?|una|due|tre|quattro|cinque|sei|sette|otto|nove|dieci|undici|dodici"
)
_TOD_IT = (
    rf"(?:alle\s+(?:ore\s+)?(?:{_H_IT})|all['’]\s*una|a\s+mezzogiorno|a\s+mezzanotte)"
    r"(?:\s+e\s+(?:mezza|un\s+quarto|\d{1,2}))?"
    r"(?:\s+(?:di|del|della)\s+(?:mattina|pomeriggio|sera|notte))?"
)
_DAY_IT = (
    r"(?:oggi|domani|dopodomani|stasera|stamattina|stamani|stanotte|stasera"
    r"|questa\s+(?:sera|notte|mattina)|questo\s+pomeriggio"
    r"|(?:luned|marted|mercoled|gioved|venerd)[iì](?:\s+prossimo)?|sabato(?:\s+prossimo)?|domenica(?:\s+prossima)?"
    r"|la\s+settimana\s+prossima|il\s+mese\s+prossimo)"
    r"(?:\s+(?:mattina|pomeriggio|sera|notte))?"
)
_REL_IT = (
    rf"(?:tra|fra)\s+(?:(?:(?:{_N_IT})[\s'’]*)?(?:second[oi]|minut[oi]|or[ae]|giorn[oi]|settiman[ae]|mes[ei])"
    r"(?:\s+e\s+(?:mezz[ao]|un\s+quarto|\d+(?:\s+minuti)?))?"
    r"|un\s+quarto\s+d['’\s]\s*ora|poco|un\s+po['’]?)"
    r"|pi[uù]\s+tardi"
)
_N_EN = (
    r"\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen"
    r"|twenty|thirty|forty|forty[\s-]five|fifty|a\s+few|a\s+couple\s+of|a\s+couple|few|several|half\s+an"
)
_H_EN = r"\d{1,2}(?::\d{2})?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|noon|midnight"
_TOD_EN = (
    rf"at\s+(?:{_H_EN})(?:\s*(?:am|pm|a\.m\.|p\.m\.|o['’]clock))?"
    r"(?:\s+(?:in\s+the\s+(?:morning|afternoon|evening)|tonight))?"
)
_DAY_EN = (
    r"(?:today|tomorrow|tonight|this\s+(?:morning|afternoon|evening)"
    r"|(?:on\s+|next\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|next\s+week)"
    r"(?:\s+(?:morning|afternoon|evening|night))?"
)
_REL_EN = (
    rf"in\s+(?:(?:{_N_EN})\s+)?(?:seconds?|minutes?|mins?|hours?|days?|weeks?|months?)(?:\s+and\s+a\s+half)?"
    r"|later(?:\s+today)?"
)
_WHEN = (
    rf"(?:{_DAY_IT})(?:\s*,?\s*{_TOD_IT})?|{_TOD_IT}(?:\s+(?:di\s+)?{_DAY_IT})?|{_REL_IT}"
    rf"|(?:{_DAY_EN})(?:\s*,?\s*{_TOD_EN})?|{_TOD_EN}(?:\s+{_DAY_EN})?|{_REL_EN}"
)
_WHEN_START_RE = re.compile(rf"(?:(?:per|for)\s+)?(?P<when>{_WHEN})(?!\w)", re.IGNORECASE)
_WHEN_END_RE = re.compile(rf"[\s,]+(?P<when>{_WHEN})[\s.!?]*$", re.IGNORECASE)
_WHEN_ANY_RE = re.compile(rf"(?<!\w)(?P<when>{_WHEN})(?!\w)", re.IGNORECASE)
_REMIND_LINK_RE = re.compile(r"(?:(?:di|che|to|that|about)\s+|d['’]\s*)", re.IGNORECASE)
_REMIND_TAIL_RE = re.compile(
    r"(?:(?:^|[\s,]+)(?:per\s+favore|grazie|please|thanks|pawn))*[\s.!?,]*$", re.IGNORECASE
)
# A question, not something to remember: "ricordami dove ho parcheggiato".
_REMIND_SKIP_RE = re.compile(
    r"^(?:dove|cosa|come|quando|perch\w*|chi|quale|quanto|che\s+(?:ore|giorno|cosa|tempo)"
    r"|where|what|how|when|why|who|which)\b",
    re.IGNORECASE,
)

_UNLOCK_RE = re.compile(r"\b(?:sblocca\w*|unlock\w*)\b")
_PHONE_RE = re.compile(r"\b(?:telefon\w*|cellulare|smartphone|phone)\b")
_RESUME_RE = re.compile(
    r"\b(?:continu\w*|riprend\w*|prosegu\w*)\s+(?:qui|qua|da qui|la conversazione|la chiacchierata|il discorso)\b"
    r"|\b(?:continue|resume|pick up)\s+(?:here|the conversation|where we left off)\b"
)
# "\bbloc" never matches inside "sblocca" (no word boundary after the s).
_LOCK_RE = re.compile(
    _LEAD + _MODAL + r"(?:(?:ri)?bloc\w*|richiud\w*|revoc\w*|togli\w*|disattiv\w*|lock\w*|revoke|disable)"
    r"(?:\s+\w+){0,3}?\s+(?:access\w*|session\w*|sblocc\w*|strumenti|tool\w*|pawn|tutto|permess\w*|it)"
    r"(?:\s+(?:completo|pieno|full|per\s+favore|please|grazie))*$"
    r"|^(?:(?:ri)?blocc[ao](?:lo|la|le)?|lock(?: it)?)$"
)


class VoiceBackend(Protocol):
    configured: bool

    def voice(
        self,
        conversation: str,
        message: str,
        *,
        access: str = ...,
        lang: str = ...,
        on_progress: Optional[Callable[[str], None]] = ...,
    ) -> VoiceAnswer: ...

    def session(self, device_id: str, *, lang: str = ..., new: bool = ...) -> dict: ...


ACCESS_POLL_S = 1.0
DOWN_UNREACHABLE_S = 60.0
DOWN_ERROR_S = 20.0


HOT, WARM = "hot", "warm"
# Listen mode ("ti racconto una cosa"): the user talks, pawn only takes it in.
PARKING, ASKING = "parking", "asking"

# Listen mode. Text here is normalize()d: lowercase, no accents ("è" → "e").
_LISTEN_START_RE = re.compile(
    r"\b(?:ti\s+(?:racconto|devo\s+(?:dire|raccontare))(?:\s+una\s+cosa)?"
    r"|ascoltami|stammi\s+a\s+sentire|fammi\s+(?:parlare|spiegare|raccontare)"
    r"|let\s+me\s+(?:tell\s+you|explain|talk)|listen\s+to\s+me|hear\s+me\s+out)\b"
)
# Opener form: a long utterance that starts with the listen phrase.
_LISTEN_OPEN_RE = re.compile(
    _LEAD + r"(?:ti\s+(?:racconto|devo\s+(?:dire|raccontare))|ascoltami|stammi\s+a\s+sentire"
    r"|fammi\s+(?:parlare|spiegare|raccontare)|let\s+me\s+(?:tell\s+you|explain|talk)"
    r"|listen\s+to\s+me|hear\s+me\s+out)\b"
)
# A short chunk that only says "I'm done": send what was parked.
_LISTEN_DONE_RE = re.compile(
    r"^(?:(?:ecco|ok|okay|allora|bene|pawn|si)\s+)*"
    r"(?:(?:questo\s+)?e\s+tutto|ho\s+finito|finito|fatto|basta\s+cosi"
    r"|that\s+s\s+(?:all|it)|i\s+m\s+done|done|over)"
    r"(?:\s+(?:pawn|grazie|thanks))*$"
)
# Answers to "È tutto?": judged on how the answer *starts*; the rest of it
# ("sì, dimmi cosa ne pensi") is more content.
_LISTEN_YES_RE = re.compile(
    r"^(?:(?:ok|okay|allora|pawn)\s+)*(?:si|yes|yeah|yep|esatto|certo|va\s+bene|vai|manda|invia"
    r"|(?:questo\s+)?e\s+tutto|ho\s+finito|finito|fatto|basta\s+cosi"
    r"|that\s+s\s+(?:all|it)|i\s+m\s+done|done|send\s+it|go\s+ahead)\b\s*(?P<rest>.*)$"
)
_LISTEN_MORE_RE = re.compile(
    r"^(?:(?:ok|allora|pawn)\s+)*(?:no|non\s+ancora|aspetta|un\s+attimo|not\s+yet|wait|hold\s+on)"
    r"\b\s*(?P<rest>.*)$"
)
# The start phrase is the whole request, not a word inside a long sentence.
LISTEN_START_MAX_WORDS = 6
# How long "È tutto?" waits for an answer before sending what was said.
LISTEN_ANSWER_MS = 10_000.0
_LISTEN_DROP_RE = re.compile(
    r"^(?:(?:ok|allora|no|pawn)\s+)*(?:lascia\s+(?:perdere|stare)|annulla|cancella|dimentica|butta\s+via"
    r"|never\s?mind|forget\s+it|scrap\s+(?:it|that)|cancel|throw\s+it\s+away)"
    r"(?:\s+(?:tutto|everything|all))?$"
)


class PawnCommand(Command):
    name = "pawn"
    title = "Pawn agent"
    description = "Spoken conversation with the pawn agent; keypad unlock for full access."
    order = 40
    cancel_words = ("conversazione", "conversation", "pawn")

    def __init__(self) -> None:
        super().__init__()
        self.client: VoiceBackend = PawnClient("")
        self.clock: Callable[[], float] = time.monotonic
        self.cue: Callable[[], None] = _thinking_cue
        self._lock = threading.RLock()
        # Topic: the server conversation key, cached across conversations until
        # it idles out (`session_idle_s` since `last_turn_at`) or "nuova".
        self.conversation: Optional[str] = None
        self.key_origin = ""  # server-resumed | server-new | local | claimed
        self.last_turn_at = 0.0
        # Floor: `active` = hot or warm; `phase` says which.
        self.active = False
        self.phase = ""
        self.warm_until = 0.0
        self._warm_token = 0
        self.access = "chat"
        self.unlocked_until = 0.0
        self.failures = 0
        self.lockout_until = 0.0
        self.turns: list[dict[str, str]] = []
        # Registered device id (pawn-server); None until `device register`.
        self.device_id: Optional[str] = None
        self.access_request: Optional[str] = None  # pending phone approval id
        self.sleep: Callable[[float], None] = time.sleep
        self.spawn: Callable[[Callable[[], None]], None] = _spawn
        # (delay_s, fn) → run fn later; ends a warm conversation on time.
        self.schedule: Callable[[float, Callable[[], None]], None] = _schedule
        # Circuit breaker for the reply chain: skip pawn-server briefly after a miss.
        self.down_until = 0.0
        self.down_reason = ""
        # Listen mode: "" | PARKING (speech collects in listen_buf) | ASKING
        # ("È tutto?" said). listen_out: the buffer was handed to the loop
        # and its turn has not run yet (late chunks still join it).
        self.listen_state = ""
        self.listen_buf: list[str] = []
        self.listen_out = False

    # ------------------------------------------------------------------ config

    def configure(self, cfg: dict[str, Any]) -> None:
        super().configure(cfg)
        self.client = PawnClient(
            str(self.config.get("server_url") or ""),
            token=str(self.config.get("token") or ""),
            timeout_s=float(self.config.get("timeout_s") or 90.0),
        )

    def setup(self, ctx: CommandContext) -> None:
        self.device_id = str(self.config.get("device_id") or "") or None
        if self.device_id is None and self.config.get("link_device", True):
            try:
                from pawn_assistant.server_api import load_identity

                ident = load_identity()
            except Exception:  # noqa: BLE001
                ident = None
            if ident is not None and ident.server_url.rstrip("/") == self.client.server_url:
                self.device_id = ident.device_id

    @property
    def unlock_code(self) -> str:
        return str(self.config.get("unlock_code") or "")

    @property
    def unlock_max_s(self) -> float:
        return float(self.config.get("unlock_max_minutes") or 15) * 60.0

    @property
    def followup_ms(self) -> float:
        """Hot window: silence after a reply before the mic closes."""
        raw = self.config.get("listen_s")
        if raw is None:  # older configs
            raw = self.config.get("followup_timeout_s")
        return float(raw or 45) * 1000.0

    @property
    def listen_pause_ms(self) -> float:
        """Listen mode: silence after the last chunk before "È tutto?"."""
        return float(self.config.get("listen_pause_s") or 4) * 1000.0

    @property
    def warm_s(self) -> float:
        """Warm window: the next wake word still continues the conversation."""
        raw = self.config.get("conversation_idle_minutes")
        return max(0.0, float(10 if raw is None else raw)) * 60.0

    @property
    def session_idle_s(self) -> float:
        return float(self.config.get("session_idle_hours") or 8) * 3600.0

    @property
    def thinking_cue_s(self) -> float:
        return float(self.config.get("thinking_cue_s") or 4.0)

    @property
    def lockout_s(self) -> float:
        return float(self.config.get("lockout_s") or 60.0)

    def unavailable(self) -> Optional[str]:
        """Why pawn-server can't take a turn right now (no network), or None."""
        if not self.client.configured:
            return "no server configured"
        left = self.down_until - self.clock()
        if left > 0:
            return f"{self.down_reason}; retrying in {int(left) + 1} s"
        return None

    def _trip(self, exc: PawnError) -> None:
        unreachable = str(exc).startswith("unreachable")
        self.down_reason = str(exc) or "error"
        self.down_until = self.clock() + (DOWN_UNREACHABLE_S if unreachable else DOWN_ERROR_S)

    # ------------------------------------------------------------------ matching

    @property
    def in_conversation(self) -> bool:
        if not self.active or self.conversation is None:
            return False
        # Something else (the HUD stop) may have taken the floor away.
        return self.ctx is None or self.ctx.floor == self.name

    def holds_floor(self, ctx: CommandContext) -> bool:
        """Router check: a warm conversation past its window ends quietly."""
        if self.active and self.phase == WARM and self.clock() >= self.warm_until:
            logger.info("pawn conversation idle for %.0f s — ended", self.warm_s)
            self._end(ctx)
            return False
        return True

    def fast_match(self, norm: str) -> Optional[FastMatch]:
        if self.in_conversation and self.listen_state == ASKING:
            if len(norm.split()) <= 5 and _LISTEN_DROP_RE.search(norm):
                return FastMatch("pawn.listen", {"answer": "drop"}, 1.0)
            for answer, rx in (("send", _LISTEN_YES_RE), ("more", _LISTEN_MORE_RE)):
                m = rx.match(norm)
                if m is not None:
                    return FastMatch("pawn.listen", {"answer": answer, "rest": m.group("rest")}, 1.0)
        if (
            not self.listen_state
            and len(norm.split()) <= LISTEN_START_MAX_WORDS
            and _LISTEN_START_RE.search(norm)
        ):
            return FastMatch("pawn.listen", {}, 1.0)
        if _NEW_RE.search(norm):
            return FastMatch("pawn.new", {}, 1.0)
        if _READ_RE.search(norm) and self._last_display():
            return FastMatch("pawn.read", {}, 1.0)
        if self.in_conversation:
            if _LOCK_RE.search(norm):
                return FastMatch("pawn.lock", {}, 1.0)
            if _END_RE.search(norm) or (
                len(norm.split()) <= 4 and _END_SHORT_RE.search(norm)
            ):
                return FastMatch("pawn.end", {}, 1.0)
        if _UNLOCK_RE.search(norm) and _PHONE_RE.search(norm):
            return FastMatch("pawn.unlock_phone", {}, 1.0)
        if _UNLOCK_RE.search(norm) and (
            self.in_conversation or re.search(r"session|pawn|accesso|access", norm)
        ):
            return FastMatch("pawn.unlock", {}, 1.0)
        if _RESUME_RE.search(norm):
            return FastMatch("pawn.resume", {}, 1.0)
        if not self.in_conversation and _START_RE.search(norm):
            return FastMatch("pawn.start", {}, 1.0)
        return None

    def raw_match(self, text: str) -> Optional[FastMatch]:
        # Reminders first: they own "ricordami tra … di …" before the timer's
        # fast_match ("ricordami tra dieci minuti", no body) gets a look.
        remind = parse_remind(text)
        if remind is not None:
            body, when = remind
            return FastMatch("note.remind", {"text": body, "when": when}, 1.0)
        drop = parse_drop(text)
        if drop is None:
            return None
        body, when = drop
        if when is not None:
            # "annota di controllare le mail domani": a note with a time is a reminder.
            return FastMatch("note.remind", {"text": body, "when": when}, 1.0)
        return FastMatch("note.drop", {"text": body}, 1.0)

    def opener(self, norm: str, text: str) -> Optional[FastMatch]:
        """Long utterances that start with "ti racconto…" / "facciamo una
        conversazione…": open listen mode / the chat with all of it as content."""
        if self.listen_state:
            return None  # already listening: it is all content
        if _LISTEN_OPEN_RE.match(norm):
            return FastMatch("pawn.listen", {"content": text}, 1.0)
        if not self.in_conversation and _START_RE.match(norm):
            return FastMatch("pawn.start", {"content": text}, 1.0)
        return None

    def is_active(self) -> bool:
        return self.in_conversation

    # ------------------------------------------------------------------ intents

    @intent(
        "pawn.start",
        "the user wants to start a free conversation with the pawn agent",
        examples=(
            "parliamo",
            "iniziamo una conversazione",
            "facciamo una chiacchierata",
            "let's start a conversation",
            "let's talk",
        ),
        fewshot=(("ho voglia di fare due chiacchiere", {}),),
        slots={"content": "str"},
        phrase=False,
    )
    def start(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.client.configured:
            return ctx.t("Il server di pawn non è configurato.", "The pawn server is not configured.")
        content = str(slots.get("content") or "").strip()
        if not self.in_conversation:
            conversation, resumed = self._conversation_key(ctx)
            self._open(ctx, conversation)
        else:
            resumed = False
        if content:
            # "Facciamo una conversazione, vorrei capire…": the request *and*
            # the first message. Pawn gets all of it.
            return self.converse(content, ctx)
        if resumed:
            return ctx.t("Riprendiamo. Dimmi.", "Picking up where we left off.")
        return ctx.t("Dimmi.", "I'm listening.")

    @intent(
        "pawn.new",
        "the user wants a new conversation with the pawn agent, forgetting the current topic",
        examples=("nuova conversazione", "cambiamo argomento", "ricominciamo da capo", "new conversation"),
        phrase=False,
    )
    def new_conversation(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.client.configured:
            return ctx.t("Il server di pawn non è configurato.", "The pawn server is not configured.")
        conversation, _ = self._conversation_key(ctx, new=True)
        with self._lock:
            self.turns = []
            self._relock()
        ctx.dialog.clear()
        self._open(ctx, conversation)
        return ctx.t("Ok, nuova conversazione.", "Okay, new conversation.")

    @intent(
        "pawn.read",
        "the user wants the details pawn showed on the screen read aloud",
        examples=("leggimelo tutto", "leggi il resto", "read it all"),
        phrase=False,
    )
    def read_screen(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        display = self._last_display()
        if not display:
            return ctx.t("Non c'è altro da leggere.", "There's nothing more to read.")
        if self.in_conversation:
            self.mark_active()
        return speakable(display) or ctx.t("Non c'è altro da leggere.", "There's nothing more to read.")

    @intent(
        "note.drop",
        "the user dictates a quick note to save as is, after 'nota:' / 'annota' / 'note:' / 'drop:'",
        slots={"text": "the note text after the prefix, unchanged"},
        phrase=False,
    )
    def drop(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        """Save a quick drop on pawn-server: no model turn, no conversation."""
        # The words as heard beat a model's slot (it kept "Segnati …" in the text).
        parsed = parse_drop(ctx.utterance or "")
        if parsed is not None:
            text, when = parsed
        else:
            text = str(slots.get("text") or "").strip() or (ctx.utterance or "")
            text = _DROP_LOOSE_RE.sub("", text, count=1).strip()
            when = split_when(text)[1] if text else None
        if not text:
            return ctx.t("Cosa devo annotare?", "What should I note?")
        return self._post_drop(text, when, ctx)

    @intent(
        "note.remind",
        "the user asks to be reminded of something, maybe at a time: "
        "'ricordami di …', 'remind me tomorrow at 9 to …'",
        slots={
            "text": "what to remind, without the time phrase",
            "when": "the time phrase as said ('tra qualche ora', 'domani alle 9'), empty if none",
        },
        phrase=False,
    )
    def remind(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        """Save a reminder drop: pawn-server resolves ``when`` and later pushes a ``notify``."""
        # The words as heard first (also covers the fast path's own slots);
        # a model's slots only when the utterance does not parse.
        parsed = parse_remind(ctx.utterance or "") or parse_drop(ctx.utterance or "")
        if parsed is not None and parsed[0]:
            text, when = parsed[0], parsed[1] or str(slots.get("when") or "").strip() or None
        else:
            text = _REMIND_STRIP_RE.sub("", str(slots.get("text") or "").strip(), count=1).strip()
            when = str(slots.get("when") or "").strip() or None
        if not text:
            return ctx.t("Cosa devo ricordarti?", "What should I remind you of?")
        # Always send ``when`` ("" = no time said): it is what makes the server
        # treat the drop as a reminder and pick a time itself.
        return self._post_drop(text, when or "", ctx)

    def _post_drop(self, text: str, when: Optional[str], ctx: CommandContext) -> str:
        if not self.client.configured:
            return ctx.t("Il server di pawn non è configurato.", "The pawn server is not configured.")
        drop = getattr(self.client, "drop", None)
        if drop is None:
            return ctx.t("Non riesco a salvare la nota.", "I couldn't save the note.")
        kwargs: dict[str, Any] = {"device_id": self.device_id, "lang": ctx.lang}
        if when is not None:
            kwargs["when"] = when
        try:
            out = drop(text, **kwargs)
        except PawnError as exc:
            logger.warning("pawn drop: %s", exc)
            if exc.status == 401:
                return ctx.t("Il server ha rifiutato la nota.", "The server refused the note.")
            return ctx.t("Non riesco a salvare la nota.", "I couldn't save the note.")
        return self._drop_ack(out or {}, text, when, ctx)

    def _drop_ack(self, out: dict[str, Any], text: str, when: Optional[str], ctx: CommandContext) -> str:
        """What to say once the drop is saved: the note read back, or the reminder's time."""
        receipt = out.get("receipt") or {}
        speak = str(out.get("speak") or "").strip()
        said = readback(text)
        if when is not None:
            if receipt.get("remind_at") or receipt.get("duplicate"):
                return speak or ctx.t("Promemoria impostato.", "Reminder set.")
            # The server took the note but ignored ``when``: say so, or the
            # user waits for a reminder that will never come.
            logger.warning("pawn drop: sent when=%r but no reminder was set (pawn-server without reminders?)", when)
            return ctx.t(
                f"Annotato: {said}. Ma il server non ha impostato il promemoria.",
                f"Noted: {said}. But the server didn't set the reminder.",
            )
        ack = (speak or ctx.t("Annotato.", "Noted.")).rstrip(" .!")
        return f"{ack}: {said}." if said else f"{ack}."

    def ask(self, text: str, ctx: CommandContext) -> Optional[str]:
        """Reply-chain entry: one turn on the rolling session; None if pawn can't answer.

        A successful answer opens the conversation (floor + chat widget) so
        follow-ups need no wake word.
        """
        if self.unavailable():
            return None
        conversation, _ = self._conversation_key(ctx)
        with self._lock:
            if conversation != self.conversation:
                self.turns = []  # another topic: the earlier transcript doesn't apply
            self.conversation = conversation
            self.active = True
        reply = self._turn(text, ctx, push=False)
        if reply is None:
            with self._lock:
                if self.conversation == conversation and ctx.floor != self.name:
                    self.active = False
            return None
        if self.active and self.conversation == conversation:
            self._open(ctx, conversation)  # same key → turns kept
        return reply

    def _last_display(self) -> str:
        with self._lock:
            for turn in reversed(self.turns):
                if turn.get("who") == "pawn":
                    return str(turn.get("display") or "")
        return ""

    def _conversation_key(self, ctx: CommandContext, new: bool = False) -> tuple[str, bool]:
        """The topic key for this turn, and whether it continues earlier talk.

        The cached key is reused until it idles out (``session_idle_hours``
        without a turn, the server's own rollover window) or ``new``; only
        then does a registered device ask pawn-server for its rolling session
        and an unregistered one make a fresh local key.
        """
        with self._lock:
            current = self.conversation
            had_turns = bool(self.turns) or self.last_turn_at > 0
            idle = self.last_turn_at > 0 and self.clock() - self.last_turn_at > self.session_idle_s
        if current and not new and not idle:
            return current, had_turns and not self.in_conversation
        if current and new and not self.device_id:
            self._reset_remote(ctx, current)
        if not new:
            self._relock()  # a topic that idled out takes its unlock with it
        if self.device_id:
            try:
                info = self.client.session(self.device_id, lang=ctx.lang, new=new)
                key = str(info.get("conversation") or "")
                if key.startswith("voice:"):
                    resumed = bool(info.get("resumed")) and int(info.get("turns") or 0) > 0
                    logger.info("pawn session %s (resumed=%s, was %s)", key, resumed, current)
                    self.key_origin = "server-resumed" if resumed else "server-new"
                    with self._lock:
                        self.last_turn_at = self.clock() if resumed else 0.0
                    return key, resumed and not new
                logger.warning("pawn session: bad conversation %r", key)
            except PawnError as exc:
                logger.warning("pawn session: %s — using a local key", exc)
        with self._lock:
            self.last_turn_at = 0.0
        self.key_origin = "local"
        key = f"voice:{uuid.uuid4().hex[:12]}"
        logger.info("pawn local conversation %s (was %s)", key, current)
        return key, False

    def _reset_remote(self, ctx: CommandContext, conversation: str) -> None:
        """Best effort: tell pawn-server to drop a conversation's history."""
        try:
            self.client.voice(conversation, "/reset", lang=ctx.lang)
        except PawnError as exc:
            logger.debug("pawn reset of %s failed: %s", conversation, exc)

    def _open(self, ctx: CommandContext, conversation: str) -> None:
        with self._lock:
            if conversation != self.conversation:
                self.turns = []  # another topic: the earlier transcript doesn't apply
            self.conversation = conversation
            self.active = True
            self._go_hot()
            ctx.floor = self.name
            ctx.floor_listen_ms = self.followup_ms
            self.mark_active()
        ctx.ui.open(
            CHAT_WIDGET,
            "pawn-chat",
            command=self.name,
            title="PAWN",
            data=self._chat_data(status=ctx.t("in ascolto", "listening")),
            anchor="tr",
        )

    @intent(
        "pawn.listen",
        "the user wants to tell pawn something long without being interrupted: "
        "pawn just listens until the user is done",
        examples=("ti racconto una cosa", "ascoltami", "let me tell you something"),
        slots={"answer": "str", "rest": "str", "content": "str"},
        phrase=False,
    )
    def listen(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        answer = str(slots.get("answer") or "").strip().lower()
        if answer and self.listen_state == ASKING:
            return self._listen_answer(answer, str(slots.get("rest") or "").strip(), ctx)
        if not self.client.configured:
            return ctx.t("Il server di pawn non è configurato.", "The pawn server is not configured.")
        if not self.in_conversation:
            conversation, _resumed = self._conversation_key(ctx)
            self._open(ctx, conversation)
        content = str(slots.get("content") or "").strip()
        if not content and len((ctx.norm or "").split()) > LISTEN_START_MAX_WORDS:
            # The intent model's pick of a longish sentence: it already *is*
            # what they wanted to say — a plain turn, not listen mode.
            return self.converse(ctx.utterance, ctx)
        with self._lock:
            # "Ti racconto una cosa: ieri…" — what follows the phrase is
            # already the story: it is the first parked piece.
            self.listen_buf = [content] if content else []
            self.listen_out = False
            self._park(ctx)
        logger.info("pawn listen: parking%s", f" ({len(content)} chars to start)" if content else "")
        self._push_chat(ctx, status=self._status(ctx))
        return ctx.t("Ti ascolto.", "I'm listening.")

    def _listen_answer(self, answer: str, rest: str, ctx: CommandContext) -> str:
        logger.info("pawn listen: answer to 'È tutto?' = %s%s", answer, f" (+{len(rest.split())} words)" if rest else "")
        if answer == "drop":
            self._listen_reset(ctx)
            self._push_chat(ctx, status=self._status(ctx))
            return ctx.t("Ok, lascio perdere.", "Okay, forget it.")
        substantial = len(rest.split()) >= 2  # "no, e poi…" / "sì, dimmi cosa ne pensi"
        if answer == "more":
            with self._lock:
                if substantial:
                    self.listen_buf.append(rest)
                self._park(ctx)
            self._push_chat(ctx, status=self._status(ctx))
            return "" if substantial else ctx.t("Ok, continua.", "Okay, go on.")
        with self._lock:
            if substantial:
                self.listen_buf.append(rest)
            text = self._listen_text()
            self._listen_reset(ctx)
        if not text:
            return ctx.t("Non ho niente da mandare.", "There's nothing to send.")
        return self.converse(text, ctx)

    def parking(self, ctx: CommandContext) -> bool:
        return self.listen_state == PARKING and self.in_conversation

    def on_parked(self, text: str, ctx: CommandContext) -> Optional[str]:
        norm = strip_fillers(normalize(text))
        with self._lock:
            if self.listen_out:  # said while the buffer was on its way: it joins
                self.listen_buf.append(text)
                return self._listen_text()
            if self.listen_state != PARKING:
                return None
            short = len(norm.split()) <= 5
            if short and _LISTEN_DONE_RE.search(norm):
                if not self.listen_buf:
                    return None
                logger.info("pawn listen: done after %d chunks", len(self.listen_buf))
                self.listen_state = ""
                self.listen_out = True
                ctx.floor_listen_ms = self.followup_ms
                return self._listen_text()
            if short and _LISTEN_DROP_RE.search(norm):
                self._listen_reset(ctx)
                drop = True
            else:
                self.listen_buf.append(text)
                drop = False
        if drop:
            self._push_chat(ctx, status=self._status(ctx))
            ctx.announce(ctx.t("Ok, lascio perdere.", "Okay, forget it."), intent="pawn.listen", beeps=0, command=self.name)
        else:
            self._push_chat(ctx, status=self._status(ctx))
        return None

    def _send_listened(self, text: str, ctx: CommandContext) -> None:
        reply = self._turn(text, ctx)
        if reply is None:
            self._push_chat(ctx, status=self._status(ctx))
            reply = ctx.t("Pawn non risponde.", "Pawn is not answering.")
        ctx.announce(reply, intent="pawn.listen", beeps=0, command=self.name)

    def _park(self, ctx: CommandContext) -> None:
        self.listen_state = PARKING
        ctx.floor_listen_ms = self.listen_pause_ms

    def _listen_text(self) -> str:
        return " ".join(part.strip() for part in self.listen_buf if part.strip())

    def _listen_reset(self, ctx: Optional[CommandContext]) -> None:
        self.listen_state = ""
        self.listen_buf = []
        self.listen_out = False
        if ctx is not None:
            ctx.floor_listen_ms = self.followup_ms

    @intent(
        "pawn.resume",
        "the user wants to continue here the conversation started on another device",
        examples=("continua qui", "riprendi la conversazione", "continue here"),
        phrase=False,
    )
    def resume(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.client.configured:
            return ctx.t("Il server di pawn non è configurato.", "The pawn server is not configured.")
        try:
            thread = self.client.active_thread(exclude_device=self.device_id)
        except PawnError as exc:
            logger.warning("pawn resume: %s", exc)
            return ctx.t("Pawn non risponde.", "Pawn is not answering.")
        if not thread:
            return ctx.t("Non c'è una conversazione da riprendere.", "There's no conversation to pick up.")
        conversation = str(thread["conversation"])
        origin = thread.get("device_name")
        if self.device_id:
            try:
                claimed = self.client.claim(conversation, self.device_id)
                origin = claimed.get("from_device") or origin
            except PawnError as exc:
                logger.warning("pawn resume: claim failed: %s", exc)
                return ctx.t("Non riesco a riprendere quella conversazione.", "I can't pick that conversation up.")
        if conversation != self.conversation:
            self._relock()  # another device's thread: its unlock is not ours
        self.key_origin = "claimed"
        self.last_turn_at = self.clock()
        self._open(ctx, conversation)
        last = _first_sentence(str(thread.get("last_answer") or ""))
        if last:
            self.turns = [{"who": "pawn", "text": str(thread.get("last_answer"))}]
            self._push_chat(ctx, status=self._status(ctx))
        where = f" da {origin}" if origin and ctx.lang == "it" else (f" from {origin}" if origin else "")
        head = ctx.t(f"Riprendo{where}.", f"Picking up{where}.")
        return f"{head} {ctx.t('Ero rimasto a:', 'Last thing I said:')} {last}" if last else head

    @intent(
        "pawn.unlock_phone",
        "the user wants to unlock full access by confirming on the phone",
        examples=("sblocca col telefono", "unlock with the phone"),
        phrase=False,
    )
    def unlock_phone(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.client.configured:
            return ctx.t("Il server di pawn non è configurato.", "The pawn server is not configured.")
        if not self.device_id:
            return ctx.t(
                "Questo computer non è registrato con pawn.", "This computer isn't registered with pawn."
            )
        if not self.in_conversation:
            self.start({}, ctx)
        if self._is_unlocked():
            return ctx.t("È già sbloccato.", "It's already unlocked.")
        if self.access_request:
            return ctx.t("Sto già aspettando il telefono.", "Already waiting for the phone.")
        minutes = max(1, int(self.unlock_max_s // 60))
        try:
            req = self.client.request_access(
                self.device_id, conversation=self.conversation, minutes=minutes
            )
        except PawnError as exc:
            logger.warning("pawn unlock_phone: %s", exc)
            if exc.status == 409:
                return ctx.t("Nessun telefono può confermare.", "No phone can confirm.")
            return ctx.t("Pawn non risponde.", "Pawn is not answering.")
        self.access_request = str(req["id"])
        conversation = self.conversation
        self._push_chat(ctx, status=ctx.t("conferma sul telefono…", "confirm on the phone…"))
        self.spawn(lambda: self.wait_access(ctx, self.access_request or "", conversation))
        return ctx.t("Conferma sul telefono.", "Confirm on your phone.")

    def wait_access(self, ctx: CommandContext, request_id: str, conversation: Optional[str]) -> str:
        """Poll the approval until it is final; announce the outcome. Returns the status."""
        status = "pending"
        deadline = self.clock() + 120.0
        req: dict[str, Any] = {}
        while status == "pending" and self.clock() < deadline:
            self.sleep(ACCESS_POLL_S)
            try:
                req = self.client.access_status(request_id)
            except PawnError as exc:
                logger.debug("pawn access status: %s", exc)
                continue
            status = str(req.get("status") or "pending")
        with self._lock:
            if self.access_request == request_id:
                self.access_request = None
            if self.conversation != conversation or conversation is None:
                return status  # another topic meanwhile: grant nothing
            if status == "approved":
                minutes = float(req.get("minutes") or self.unlock_max_s / 60)
                self.access = "full"
                self.unlocked_until = self.clock() + min(minutes * 60.0, self.unlock_max_s)
                self.failures = 0
                if self.in_conversation:
                    self._go_hot()  # the announcement re-opens the mic
                text = ctx.t("Accesso completo.", "Full access unlocked.")
            elif status == "denied":
                text = ctx.t("Il telefono ha rifiutato.", "The phone declined.")
            else:
                text = ctx.t("Il telefono non ha risposto.", "The phone didn't answer.")
        logger.info("pawn phone unlock %s: %s", request_id, status)
        self._push_chat(ctx)
        ctx.announce(text, intent="pawn.unlock", beeps=0, command=self.name)
        return status

    @intent(
        "pawn.end",
        "the user wants to end the conversation with the pawn agent",
        examples=("fine conversazione", "chiudi la conversazione", "end conversation"),
        phrase=False,
    )
    def end(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.in_conversation:
            return ctx.t("Non stiamo parlando.", "We're not talking.")
        self._end(ctx)
        return ctx.t("Ok, a dopo.", "Okay, talk later.")

    @intent(
        "pawn.unlock",
        "the user wants to unlock full access (sessions skills) of the pawn agent",
        examples=("sblocca le sessioni", "unlock the sessions skills", "sblocca pawn"),
        phrase=False,
    )
    def unlock(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.in_conversation:
            if not self.client.configured:
                return ctx.t("Il server di pawn non è configurato.", "The pawn server is not configured.")
            self.start({}, ctx)  # unlocking implies talking: open the conversation too
        if not self.unlock_code:
            return ctx.t("Nessun codice configurato.", "No unlock code is configured.")
        if self._is_unlocked():
            return ctx.t("È già sbloccato.", "It's already unlocked.")
        if self.clock() < self.lockout_until:
            return ctx.t("Tastierino bloccato, riprova tra poco.", "Keypad locked, try again shortly.")
        ctx.ui.open(
            KEYPAD_WIDGET,
            "keypad",
            command=self.name,
            title="UNLOCK",
            data={"length": len(self.unlock_code), "result": "", "nonce": 0},
            anchor="center",
        )
        return ctx.t("Inserisci il codice.", "Enter the code.")

    @intent(
        "pawn.lock",
        "the user wants to lock the pawn agent back to chat only",
        examples=("blocca le sessioni", "lock the sessions"),
        phrase=False,
    )
    def lock(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self._is_unlocked():
            return ctx.t("È già bloccato.", "It's already locked.")
        self._relock()
        self._push_chat(ctx)
        return ctx.t("Accesso completo bloccato.", "Full access locked.")

    # ------------------------------------------------------------------ floor

    def _asking_answer(self, text: str, ctx: CommandContext) -> Optional[str]:
        """While "È tutto?" is open: a yes / no / drop answer of any length
        (the router only fast-matches short ones). None = not an answer."""
        if self.listen_state != ASKING:
            return None
        norm = strip_fillers(normalize(text))
        if len(norm.split()) <= 5 and _LISTEN_DROP_RE.search(norm):
            return self._listen_answer("drop", "", ctx)
        for answer, rx in (("send", _LISTEN_YES_RE), ("more", _LISTEN_MORE_RE)):
            m = rx.match(norm)
            if m is not None:
                return self._listen_answer(answer, m.group("rest").strip(), ctx)
        return None

    def _listen_converse(self, text: str, ctx: CommandContext) -> bool:
        """Listen mode's share of a floor turn; True = taken in, say nothing."""
        with self._lock:
            if self.listen_out:  # the parked buffer arriving as one turn
                self.listen_buf = []
                self.listen_out = False
                return False
            if self.listen_state != ASKING:
                return False
            # Not a yes/no to "È tutto?": they simply carried on talking.
            logger.info("pawn listen: no answer, more content — parking again")
            self.listen_buf.append(text)
            self._park(ctx)
        self._push_chat(ctx, status=self._status(ctx))
        return True

    def converse(self, text: str, ctx: CommandContext) -> str:
        if self.conversation is None or not self.active:
            return ""
        answered = self._asking_answer(text, ctx)
        if answered is not None:
            return answered
        if self._listen_converse(text, ctx):
            return ""
        reply = self._turn(text, ctx)
        if reply is None:
            reply = ctx.t("Pawn non risponde.", "Pawn is not answering.")
            self._push_chat(ctx, status=self._status(ctx))
        return reply

    def try_converse(self, text: str, ctx: CommandContext) -> Optional[str]:
        if self.conversation is None or not self.active:
            return ""
        answered = self._asking_answer(text, ctx)
        if answered is not None:
            return answered
        if self._listen_converse(text, ctx):
            return ""
        return self._turn(text, ctx)

    def _turn(self, text: str, ctx: CommandContext, *, push: bool = True) -> Optional[str]:
        """One server turn on the open conversation; None when pawn can't answer."""
        conversation = self.conversation
        if conversation is None or not self.active:
            return None
        if self.unavailable():
            return None
        self.mark_active()
        if ctx.floor == self.name:
            self._go_hot()
        access = "full" if self._is_unlocked() else "chat"
        if access == "chat" and self.access == "full":  # deadline passed
            self._relock()
        logger.info(
            "pawn turn on %s (%s) access=%s floor=%s",
            conversation, self.key_origin or "cached", access, self.phase or "none",
        )
        self.turns.append({"who": "you", "text": text})
        if push:
            self._push_chat(ctx, status=ctx.t("penso…", "thinking…"))

        cue = threading.Timer(self.thinking_cue_s, lambda: self.cue() if ctx.may_speak() else None)
        cue.daemon = True
        cue.start()
        controls: list[str] = []
        display: Optional[str] = None
        try:
            extra: dict[str, Any] = {"device_id": self.device_id} if self.device_id else {}
            model = str(self.config.get("model") or "").strip()
            if model:
                extra["model"] = model
            answer = self.client.voice(
                conversation,
                text,
                access=access,
                lang=ctx.lang,
                on_progress=lambda line: ctx.ui.update(CHAT_WIDGET, {"status": line}),
                **extra,
            )
            reply = answer.text.strip() or ctx.t("Non ho una risposta.", "I have no answer.")
            controls = list(answer.controls)
            display = answer.display
            self.down_until = 0.0
            with self._lock:
                if self.conversation == conversation:
                    self.last_turn_at = self.clock()
        except PawnError as exc:
            logger.warning("pawn voice turn failed: %s", exc)
            self._trip(exc)
            if self.turns and self.turns[-1] == {"who": "you", "text": text}:
                self.turns.pop()
            return None
        finally:
            cue.cancel()
        if not self.active or self.conversation != conversation:  # ended meanwhile
            return reply
        if "lock" in controls and self.access == "full":
            logger.info("pawn agent asked to lock full access")
            self._relock()
        turn = {"who": "pawn", "text": reply}
        if display:
            turn["display"] = display  # shown under the spoken reply, never spoken
        self.turns.append(turn)
        ctx.dialog.add(text, reply, source="pawn")
        if "end" in controls:
            # Releases the floor; the rolling session stays open for next time.
            logger.info("pawn agent asked to end the conversation")
            self._end(ctx)
            return reply
        if push:
            self._push_chat(ctx, status=self._status(ctx))
        return reply

    def on_floor_timeout(self, ctx: CommandContext) -> None:
        if not self.in_conversation:
            return
        if self.listen_state == PARKING:
            with self._lock:
                has_text = bool(self.listen_buf)
                if has_text:
                    self.listen_state = ASKING
                    ctx.floor_listen_ms = self.followup_ms
                else:  # "ti racconto…" and then nothing: back to a plain chat
                    self._listen_reset(ctx)
            logger.info("pawn listen: pause — %s", "asking 'È tutto?'" if has_text else "nothing said, back to the chat")
            if has_text:
                ctx.floor_listen_ms = LISTEN_ANSWER_MS
                self._push_chat(ctx, status=ctx.t("è tutto?", "is that all?"))
                ctx.announce(ctx.t("È tutto?", "Is that all?"), intent="pawn.listen", beeps=0, command=self.name)
                return
        if self.listen_state == ASKING:
            # No answer to "È tutto?": they were done. Send it (in the
            # background — this runs on the audio thread) and say the reply.
            with self._lock:
                text = self._listen_text()
                self._listen_reset(ctx)
            if text:
                logger.info("pawn listen: no answer to the question — sending %d chars", len(text))
                self.spawn(lambda: self._send_listened(text, ctx))
                return
        if self.phase == WARM:
            return  # a local command's follow-up lapsed: the warm clock keeps running
        unlocking = ctx.ui.is_open(KEYPAD_WIDGET) or bool(self.access_request)
        if self.warm_s > 0:
            self._go_warm(ctx)
        elif unlocking:
            # Typing the code / confirming on the phone: keep the floor; the
            # unlock announcement re-opens the mic.
            self._push_chat(ctx, status=ctx.t("in pausa", "paused"))
        else:
            self._end(ctx)
            ctx.announce(ctx.t("Ok, a dopo.", "Okay, talk later."), intent="pawn.end", beeps=0)

    def on_floor_aside(self, text: str, reply: str, source: str, ctx: CommandContext) -> None:
        """A local command or the local model answered while we held the floor."""
        with self._lock:
            self.turns.append({"who": "you", "text": text})
            if reply:
                self.turns.append({"who": "pawn", "text": reply, "source": source})
        self._push_chat(ctx, status=self._status(ctx))

    def _go_hot(self) -> None:
        self.phase = HOT
        self.warm_until = 0.0
        self._warm_token += 1

    def _go_warm(self, ctx: CommandContext) -> None:
        """Mic closed, floor kept: the next wake word continues the conversation."""
        with self._lock:
            self.phase = WARM
            self.warm_until = self.clock() + self.warm_s
            self._warm_token += 1
            token = self._warm_token
        logger.info("pawn conversation paused: wake word continues it for %.0f s", self.warm_s)
        self._push_chat(ctx, status=self._status(ctx))

        def _expire() -> None:
            if self._warm_token == token and self.active and self.phase == WARM:
                self.holds_floor(ctx)

        self.schedule(self.warm_s + 0.5, _expire)

    def _status(self, ctx: CommandContext) -> str:
        if self.listen_state == ASKING and self.phase == WARM:
            return ctx.t("in pausa — di' la parola chiave e 'sì' per inviare", "paused — wake word, then 'yes' to send")
        if self.listen_state == PARKING:
            return ctx.t("ti ascolto…", "listening…")
        if self.listen_state == ASKING:
            return ctx.t("è tutto?", "is that all?")
        if self.phase == WARM:
            return ctx.t("in pausa — di' la parola chiave", "paused — say the wake word")
        return ctx.t("in ascolto", "listening")

    def on_cancel(self, ctx: CommandContext) -> Optional[str]:
        if not self.in_conversation:
            return None
        self._end(ctx)
        return ctx.t("Conversazione chiusa.", "Conversation closed.")

    def on_disable(self) -> None:
        if self.ctx is not None and self.in_conversation:
            self._end(self.ctx)

    # ------------------------------------------------------------------ UI

    def on_ui_action(self, widget_id: str, action: str, data: dict[str, Any]) -> None:
        ctx = self.ctx
        if ctx is None:
            return
        if widget_id == CHAT_WIDGET and action == "close":
            if self.in_conversation:
                self._end(ctx)
            return
        if widget_id != KEYPAD_WIDGET:
            return
        if action == "close":
            ctx.ui.close(KEYPAD_WIDGET)
            return
        if action == "submit":
            self._submit(ctx, str(data.get("code") or ""))

    def _submit(self, ctx: CommandContext, code: str) -> None:
        with self._lock:
            now = self.clock()
            if not self.in_conversation:
                ctx.ui.close(KEYPAD_WIDGET)
                return
            if now < self.lockout_until:
                self._keypad(ctx, "locked")
                return
            expected = self.unlock_code
            ok = bool(expected) and hmac.compare_digest(
                code.encode("utf-8"), expected.encode("utf-8")
            )
            if ok:
                self.failures = 0
                self.access = "full"
                self.unlocked_until = now + self.unlock_max_s
                self._go_hot()  # the announcement re-opens the mic
                ctx.ui.close(KEYPAD_WIDGET)
                self._push_chat(ctx)
                logger.info("pawn full access unlocked for %s", self.conversation)
                ctx.announce(
                    ctx.t("Accesso completo.", "Full access unlocked."),
                    intent="pawn.unlock",
                    beeps=0,
                    command=self.name,
                )
                return
            self.failures += 1
            logger.warning("pawn unlock: wrong code (%d)", self.failures)
            if self.failures >= MAX_FAILURES:
                self.failures = 0
                self.lockout_until = now + self.lockout_s
                self._keypad(ctx, "locked")
                ctx.ui.close(KEYPAD_WIDGET)
                ctx.announce(
                    ctx.t("Troppi tentativi. Riprova più tardi.", "Too many attempts. Try later."),
                    intent="pawn.unlock",
                    beeps=0,
                    command=self.name,
                )
                return
            self._keypad(ctx, "wrong")
            ctx.announce(
                ctx.t("Codice errato.", "Wrong code."), intent="pawn.unlock", beeps=0, command=self.name
            )

    # ------------------------------------------------------------------ helpers

    def _is_unlocked(self) -> bool:
        return self.access == "full" and self.clock() < self.unlocked_until

    def _relock(self) -> None:
        self.access = "chat"
        self.unlocked_until = 0.0

    def _end(self, ctx: CommandContext) -> None:
        """Release the floor. The topic key, transcript and any unlock stay:
        the next "parliamo" continues where we left off."""
        with self._lock:
            self.active = False
            self.phase = ""
            self.warm_until = 0.0
            self._warm_token += 1
            self.access_request = None
            self._listen_reset(None)
            self.turns = self.turns[-MAX_TURNS_SHOWN:]
            if ctx.floor == self.name:
                ctx.floor = None
        ctx.ui.close(KEYPAD_WIDGET)
        ctx.ui.close(CHAT_WIDGET)

    def _keypad(self, ctx: CommandContext, result: str) -> None:
        nonce = int(ctx.ui.data(KEYPAD_WIDGET).get("nonce") or 0) + 1
        ctx.ui.update(KEYPAD_WIDGET, {"result": result, "nonce": nonce})

    def _chat_data(self, status: str = "") -> dict[str, Any]:
        turns = list(self.turns[-MAX_TURNS_SHOWN:])
        if self.listen_state and self.listen_buf:
            turns = turns[-(MAX_TURNS_SHOWN - 1):] + [{"who": "you", "text": self._listen_text(), "draft": "1"}]
        data: dict[str, Any] = {
            "turns": turns,
            "access": "full" if self._is_unlocked() else "chat",
            "unlocked_until_s": max(0, int(self.unlocked_until - self.clock()))
            if self._is_unlocked()
            else 0,
        }
        data["phase"] = self.phase or "ended"
        data["paused_until_s"] = (
            max(0, int(self.warm_until - self.clock())) if self.phase == WARM else 0
        )
        data["session"] = (self.conversation or "")[-6:]
        if status:
            data["status"] = status
        return data

    def _push_chat(self, ctx: CommandContext, status: str = "") -> None:
        ctx.ui.update(CHAT_WIDGET, self._chat_data(status))


def parse_drop(text: str) -> Optional[tuple[str, Optional[str]]]:
    """``(body, when)`` for a quick drop ("annota …", "nota: …"), or None.

    ``when`` is set only when the note ends with a time phrase (or starts with
    a clock / relative time): then it is also a reminder. The body keeps the
    words as said — the time phrase included — so the note reads naturally.
    """
    m = _DROP_RE.match(text or "")
    if m is None:
        return None
    body = m.group("text")
    if m.group("loose") and _DROP_LOOSE_SKIP_RE.match(body):
        return None
    return body, split_when(body)[1]


_CLOCK_OR_RELATIVE_RE = re.compile(r"\b(?:alle|all['’]|tra|fra|in|at|later|pi[uù]\s+tardi)\b", re.IGNORECASE)


def split_when(body: str) -> tuple[str, Optional[str]]:
    """``(body, when)``: a time phrase that ends the note ("… domani"), or one that
    starts it with a clock or relative time ("alle 9 …", "tra due ore …").

    A bare day at the start ("domani piove") or a time mid-sentence ("la
    riunione di domani è spostata") is part of the note, not a reminder.
    """
    stripped = (body or "").strip()
    end = _WHEN_END_RE.search(stripped)
    if end and end.start() > 0:
        return body, end.group("when").strip()
    start = _WHEN_START_RE.match(stripped)
    if start and _CLOCK_OR_RELATIVE_RE.search(start.group("when")) and stripped[start.end():].strip(" ,.;:"):
        return body, start.group("when").strip()
    return body, None


def readback(text: str) -> str:
    """The note as pawn says it back: no ``!task`` marker or end punctuation, ≤ 12 words."""
    words = re.sub(r"^\s*!task\b", "", text or "", flags=re.IGNORECASE).split()
    out = " ".join(words[:_READBACK_WORDS]).rstrip(" .!?,;:")
    return out + "…" if len(words) > _READBACK_WORDS else out


def parse_remind(text: str) -> Optional[tuple[str, Optional[str]]]:
    """``(body, when)`` for a reminder drop, or None. ``when`` is the raw time
    phrase ("tra qualche ora", "domani alle 9"), None if none was said."""
    head = _REMIND_HEAD_RE.match(text or "")
    if head is None:
        return None
    rest = text[head.end():]
    linked = bool(re.match(r"\s*[:,;]", rest))
    rest = rest.lstrip(" \t,:;.")
    when: Optional[str] = None
    tm = _WHEN_START_RE.match(rest)
    if tm:
        when = tm.group("when")
        after = rest[tm.end():]
        linked = linked or bool(re.match(r"\s*[:,;]", after))
        rest = after.lstrip(" \t,:;.")
    if _REMIND_SKIP_RE.match(rest):
        return None
    link = _REMIND_LINK_RE.match(rest)
    if link:
        rest = rest[link.end():]
    elif not (linked or when):
        return None  # "ricordami il latte" / "ricordami dove…": no body marker
    body = _REMIND_TAIL_RE.sub("", rest).strip()
    if not body or _REMIND_SKIP_RE.match(body):
        return None
    if when is None:
        end = _WHEN_END_RE.search(body)
        if end and end.start() > 0:
            when, body = end.group("when"), body[: end.start()].strip()
        else:
            anywhere = _WHEN_ANY_RE.search(body)
            if anywhere:
                when = anywhere.group("when")
    return body, (when.strip() if when else None)


def _first_sentence(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    match = re.match(r"(.+?[.!?])(?:\s|$)", text)
    out = match.group(1) if match else text
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


_FENCE_RE = re.compile(r"```.*?```", re.S)
_TABLE_RULE_RE = re.compile(r"^\s*\|?[\s:-]+(\|[\s:-]+)+\|?\s*$")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_WIKI_LINK_RE = re.compile(r"\[\[(?:[^\]|]+\|)?([^\]]+)\]\]")
_LIST_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.)]|#{1,6})\s+")
_EMPH_RE = re.compile(r"(\*\*|__|\*|_|~~|`)(?=\S)(.+?)(?<=\S)\1")


def speakable(markdown: str) -> str:
    """Screen Markdown → text for TTS: no symbols, one sentence per line/row."""
    text = _FENCE_RE.sub(" ", markdown or "")
    text = _WIKI_LINK_RE.sub(r"\1", _MD_LINK_RE.sub(r"\1", text))
    text = re.sub(r"https?://\S+", "", text)
    lines = []
    for raw in text.splitlines():
        if not raw.strip() or _TABLE_RULE_RE.match(raw):
            continue
        line = _LIST_RE.sub("", raw)
        if "|" in line:
            line = ", ".join(c.strip() for c in line.strip().strip("|").split("|") if c.strip())
        line = _EMPH_RE.sub(r"\2", line).strip()
        if line:
            lines.append(line if line[-1] in ".!?…:;," else line + ".")
    return " ".join(lines)


def _spawn(fn: Callable[[], None]) -> None:
    thread = threading.Thread(target=fn, name="pawn-access-wait", daemon=True)
    thread.start()


def _schedule(delay_s: float, fn: Callable[[], None]) -> None:
    timer = threading.Timer(delay_s, fn)
    timer.daemon = True
    timer.start()


def _thinking_cue() -> None:
    """Soft double blip while pawn is still thinking."""
    try:
        from pawn_assistant.audio.beep import play_beep

        play_beep(freq_hz=660.0, duration_ms=70, volume=0.12, block=True)
        play_beep(freq_hz=880.0, duration_ms=70, volume=0.12)
    except Exception:  # noqa: BLE001
        logger.debug("thinking cue failed", exc_info=True)
