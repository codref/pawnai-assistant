"""Recorder plugin: session recording by voice and from the HUD.

By default (``commands.recorder.mode: embedded``) the recorder runs inside this
process (:mod:`.local`): one service, no ``pawnai-recorder serve`` needed. Its own
settings are the top-level ``recorder:`` section of the same YAML; its loopback API
stays up on ``recorder.api.bind`` for the Obsidian plugin. ``mode: remote`` follows an
external ``pawnai-recorder serve`` at ``url`` / ``token`` instead.

Voice: "inizia a registrare", "ferma la registrazione", "aggiungi una nota …",
"fai uno screenshot", "stai registrando?". The HUD gets a live ``recorder`` status
(REC chip, orb ring) from :class:`RecorderRelay` and a session window while a take
runs. Plugin config: ``commands.recorder`` (enabled, mode, url, token).
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Optional

from pawn_assistant.commands.base import SLOT_STR, Command, CommandContext, intent
from pawn_assistant.commands.text import FastMatch, normalize, strip_fillers

from .client import RecorderClient, RecorderError
from .local import DEFAULT_BIND, LocalRecorderClient, RecorderHost, api_settings, load_section
from .relay import RecorderRelay

logger = logging.getLogger(__name__)

WINDOW_LINGER_S = 6.0
_NOTE_RE = re.compile(
    r"^(?:aggiungi (?:una )?nota|prendi nota|annota|segna|nota|add (?:a )?note|take (?:a )?note|note)"
    r"(?: che| di| che dice)?[ :]+(?P<text>.+)$"
)
# The same on the words as said, so the note keeps its capitals and punctuation.
_NOTE_RAW_RE = re.compile(
    r"^\W*(?:(?:(?:hey|ehi|ok)\W+)?pawn\W+)?(?:(?:aggiungi|prendi)\s+(?:una\s+)?nota|annota|segna(?:ti)?|nota|(?:add|take)\s+(?:a\s+)?note|note)\b"
    r"(?:\s+che(?:\s+dice)?\b|\s+that\b)?[\s:,.\-]+(?P<text>\S.*)$",
    re.IGNORECASE | re.DOTALL,
)
# "segna questo momento", "mark this": a note with a time and no words.
_MARK_RE = re.compile(
    r"^(?:segna(?:mi)?(?: qui| questo(?: momento| punto)?| il (?:momento|punto))?|metti un segno|momento importante"
    r"|mark(?: this| here| it)?(?: moment| point)?|bookmark(?: this)?)$"
)
# "registra la riunione come standup", "start recording as weekly sync"
_START_AS_RE = re.compile(
    r"^(?:inizia a registrare|avvia la registrazione|inizia la registrazione|registra(?: la riunione| la sessione)?"
    r"|start recording|record(?: the meeting| the session)?)"
    r"(?: come| con nome| chiamata| nella sessione| as| named| called| into(?: session)?)[ :]+(?P<name>.+)$"
)
_COMBINED_RE = re.compile(
    r"^(?P<verb>crea|ricrea|rimuovi|elimina|scarica|create|recreate|remove|unload)"
    r" (?:il |the )?(?:sink combinato|combined sink|sink combined)$"
)
_OFF_WORDS = {"off", "disable", "disattiva", "spegni", "ferma", "stop", "false", "no"}
# "attiva / disattiva l'ascolto ambientale", "enable / disable ambient recording"
_AMBIENT_RE = re.compile(
    r"^(?P<verb>attiva|disattiva|accendi|spegni|enable|disable|turn on|turn off)"
    r" (?:l'|l |la |the )?(?:ascolto ambientale|registrazione ambientale|registrazione automatica|ambient recording|ambient mode)$"
)
_COMBINED_VERBS = {
    "crea": "create", "create": "create",
    "ricrea": "recreate", "recreate": "recreate",
    "rimuovi": "remove", "elimina": "remove", "scarica": "remove", "remove": "remove", "unload": "remove",
}


def _clock(seconds: float, lang: str) -> str:
    s = int(round(seconds))
    h, m = divmod(s // 60, 60)
    if lang == "it":
        if h:
            return f"{h} ore e {m} minuti" if m else f"{h} ore"
        return f"{m} minuti" if m else f"{s % 60} secondi"
    if h:
        return f"{h} hours {m} minutes" if m else f"{h} hours"
    return f"{m} minutes" if m else f"{s % 60} seconds"


def _settings_path(path: Any):
    """PAWN's YAML: the one ``serve`` loaded, else where the settings UI creates it."""
    from pathlib import Path

    from pawn_assistant.configui.assistant import DEFAULT_PATH

    return Path(str(path)).expanduser() if path else DEFAULT_PATH


class RecorderCommand(Command):
    name = "recorder"
    title = "Recorder"
    description = "Session recording: start and stop takes, notes, screenshots."
    cues = ("registra*", "record*")
    during_take = (
        "recording.start", "recording.stop", "recording.flush", "recording.note", "recording.mark",
        "recording.screenshot", "recording.status",
    )
    _followers: tuple[Any, ...] = ()
    order = 80  # after the everyday intents: keeps their prompt neighbourhood unchanged

    def __init__(self) -> None:
        super().__init__()
        self.client: Any = RecorderClient()
        self.host: Optional[RecorderHost] = None
        self.relay: Optional[RecorderRelay] = None
        self.enabled = True
        self._closer: Optional[threading.Timer] = None

    def follow(self, on_status: Any, tap: Any) -> bool:
        """Another command follows the takes: ``on_status(status, events)`` on every
        change and ``tap(int16 samples, rate)`` for the audio. False when the audio
        is not here (recorder off, or an external one)."""
        if not self.enabled or self.host is None:
            return False
        self._followers += (on_status,)
        self.host.tap(tap)
        return True

    # ------------------------------------------------------------------ lifecycle

    def configure(self, cfg: dict[str, Any]) -> None:
        super().configure(cfg)
        self.enabled = bool(self.config.get("enabled", True))
        self.mode = str(self.config.get("mode") or "embedded").lower()
        if self.mode == "remote":
            self.host = None
            self.client = RecorderClient(
                str(self.config.get("url") or "http://127.0.0.1:8765"),
                str(self.config.get("token") or ""),
            )
        else:
            # The YAML path comes with setup(ctx) (ctx.config_path).
            self.host = RecorderHost(None)
            self.client = LocalRecorderClient(self.host)

    @property
    def embedded(self) -> bool:
        return self.host is not None

    def attach_to_service(self, settings_path: Any = None) -> None:
        """One-shot CLI processes (``ask``): drive the recorder a running ``serve`` hosts.

        Uses its loopback API (``recorder.api.bind`` / ``token``) instead of starting a
        second recorder here.
        """
        if self.host is None:
            return
        self.host = None
        try:
            bind, token = api_settings(load_section(_settings_path(settings_path)))
        except Exception:  # noqa: BLE001
            logger.debug("recorder api settings not read", exc_info=True)
            bind, token = DEFAULT_BIND, ""
        self.client = RecorderClient(f"http://{bind or DEFAULT_BIND}", token)

    def setup(self, ctx: CommandContext) -> None:
        if not self.enabled:
            return
        if self.host is not None:
            self.host.settings_path = _settings_path(ctx.config_path)
            self.host.ambient_checker = self._ambient_check
            self.host.ambient_busy = lambda: bool(ctx.busy())
            self.host.start()
        # Late-bound: the loop wires ctx.ui.emit to the HUD socket.
        self.relay = RecorderRelay(self.client, lambda p: ctx.ui.emit(p), on_change=self._on_change)
        self.relay.start()

    def shutdown(self) -> None:
        if self.ctx is not None:
            self.ctx.set_recording(False, False)  # listen mode must not stay muted
        if self.relay is not None:
            self.relay.stop()
        if self.host is not None:
            self.host.stop()

    @property
    def status(self) -> dict[str, Any]:
        return self.relay.status if self.relay is not None else {"reachable": False, "recording": False, "disabled": True}

    # ------------------------------------------------------------------ ambient

    def _ambient_check(self, audio: Any, sample_rate: int) -> dict[str, Any]:
        """Coherence + name for an ambient candidate, with the voice loop's own models."""
        from .ambient_check import AmbientChecker

        ctx = self.ctx
        if ctx is None:
            return {"coherent": None, "reason": "assistant not ready"}
        session = getattr(self.host, "session", None) if self.host is not None else None
        ambient = getattr(session, "ambient", None)
        model = str(getattr(getattr(ambient, "s", None), "check_model", "") or "")
        return AmbientChecker(asr=ctx.asr, remote=ctx.remote, llm=ctx.llm, model=model)(audio, sample_rate)

    # ------------------------------------------------------------------ HUD window

    def _on_change(self, status: dict[str, Any], events: list[dict[str, Any]]) -> None:
        ctx = self.ctx
        if ctx is None:
            return
        amb = status.get("ambient") or {}
        cur = amb.get("current") if isinstance(amb, dict) else None
        capturing = bool(cur and not cur.get("closed"))
        try:
            self._report(bool(status.get("recording")), capturing)
        except Exception:  # noqa: BLE001
            logger.exception("listen mode update failed")
        for fn in self._followers:
            try:
                fn(status, events)
            except Exception:  # noqa: BLE001
                logger.exception("recorder follower failed")
        wid = self.widget_id("session")
        names = {e["name"] for e in events}
        if status.get("recording"):
            if self._closer is not None:
                self._closer.cancel()
                self._closer = None
            if "session_started" in names or not ctx.ui.is_open(wid):
                ctx.ui.open(wid, "recorder", command=self.name, title="REC", anchor="bl", data=status)
                self.mark_active()
            else:
                ctx.ui.update(wid, status)
        elif "session_stopped" in names and ctx.ui.is_open(wid):
            ctx.ui.update(wid, status)
            self._closer = threading.Timer(WINDOW_LINGER_S, ctx.ui.close, args=(wid,))
            self._closer.daemon = True
            self._closer.start()

    def _report(self, recording: bool, capturing: bool = False) -> None:
        """Tell the voice loop. Start and stop call it too: the relay's snapshot
        comes a moment later, and the reply must not be spoken into the take."""
        if self.ctx is not None:
            self.ctx.taking = recording
            self.ctx.set_recording(recording, capturing)

    def on_ui_action(self, widget_id: str, action: str, data: dict[str, Any]) -> None:
        try:
            if action == "stop":
                self.client.stop()
            elif action == "flush":
                self.client.flush()
            elif action == "note" and str(data.get("text") or "").strip():
                self.client.note(str(data["text"]).strip())
            elif action == "mark":
                self.client.note(self.mark_text())
            elif action == "screenshot":
                self.client.screenshot()
            elif action == "close" and self.ctx is not None:
                self.ctx.ui.close(widget_id)
        except RecorderError as exc:
            logger.warning("recorder %s: %s", action, exc.message)
            if self.ctx is not None:
                self.ctx.ui.emit({"type": "recorder", "op": "event", "name": "error", "message": exc.message})

    # ------------------------------------------------------------------ matching

    def mark_text(self) -> str:
        ctx = self.ctx
        return ctx.t("★ Momento segnato", "★ Marked moment") if ctx is not None else "★"

    def note_match(self, text: str) -> Optional[FastMatch]:
        """A note phrase in the words as said (the router asks first during a take)."""
        if _MARK_RE.match(strip_fillers(normalize(text))):
            return FastMatch("recording.mark", {}, 1.0)
        m = _NOTE_RAW_RE.match(text or "")
        return FastMatch("recording.note", {"text": m.group("text").strip()}, 1.0) if m else None

    def fast_match(self, norm: str) -> Optional[FastMatch]:
        m = _NOTE_RE.match(norm)
        if m and m.group("text").strip():
            return FastMatch("recording.note", {"text": m.group("text").strip()}, 1.0)
        m = _START_AS_RE.match(norm)
        if m and m.group("name").strip():
            return FastMatch("recording.start", {"name": m.group("name").strip()}, 1.0)
        m = _AMBIENT_RE.match(norm)
        if m:
            verb = m.group("verb")
            off = verb in ("disattiva", "spegni", "disable", "turn off")
            return FastMatch("recording.ambient", {"action": "off" if off else "on"}, 1.0)
        m = _COMBINED_RE.match(norm)
        if m:
            return FastMatch("recording.combined", {"action": _COMBINED_VERBS[m.group("verb")]}, 1.0)
        return None

    def _fail(self, exc: RecorderError, ctx: CommandContext) -> str:
        if exc.status == 0:
            return ctx.t("Il registratore non risponde.", "The recorder is not responding.")
        if exc.status == 401:
            return ctx.t("Il registratore rifiuta il token.", "The recorder rejected the token.")
        return ctx.t(f"Il registratore dice: {exc.message}.", f"The recorder says: {exc.message}.")

    # ------------------------------------------------------------------ intents

    @intent(
        "recording.start",
        "the user wants to start recording the meeting (session name if said)",
        slots={"name": SLOT_STR},
        examples=(
            "inizia a registrare",
            "inizia la registrazione",
            "avvia la registrazione",
            "registra la riunione",
            "start recording",
        ),
        fewshot=(
            ("registra la riunione come standup", {"name": "standup"}),
            ("start recording as weekly sync", {"name": "weekly sync"}),
        ),
    )
    def start(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        name = str(slots.get("name") or "").strip() or None
        try:
            snap = self.client.start(name)
        except RecorderError as exc:
            if exc.status == 409:
                return ctx.t("Sto già registrando.", "I'm already recording.")
            return self._fail(exc, ctx)
        self._report(True)
        self.mark_active()
        if name:
            label = str(snap.get("session_label") or name)
            return ctx.t(f"Registrazione avviata in {label}.", f"Recording started in {label}.")
        return ctx.t("Registrazione avviata.", "Recording started.")

    @intent(
        "recording.combined",
        "the user wants to create, recreate or remove the combined mic+speaker sink",
        slots={"action": SLOT_STR},
        examples=("crea il sink combinato", "rimuovi il sink combinato", "create the combined sink"),
        fewshot=(
            ("ricrea il sink combinato", {"action": "recreate"}),
            ("togli il sink combinato", {"action": "remove"}),
        ),
        phrase=False,
    )
    def combined(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        action = str(slots.get("action") or "create").strip().lower()
        action = _COMBINED_VERBS.get(action, action)
        if action not in ("create", "recreate", "remove"):
            action = "create"
        try:
            self.client.combined(action)
        except RecorderError as exc:
            if exc.status == 409:
                return ctx.t("Prima ferma la registrazione.", "Stop the recording first.")
            return self._fail(exc, ctx)
        if action == "remove":
            return ctx.t("Sink combinato rimosso.", "Combined sink removed.")
        return ctx.t("Sink combinato pronto.", "Combined sink ready.")

    @intent(
        "recording.stop",
        "the user wants to stop the recording",
        examples=(
            "ferma la registrazione",
            "stop alla registrazione",
            "smetti di registrare",
            "termina la registrazione",
            "stop recording",
        ),
    )
    def stop(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        try:
            snap = self.client.stop()
        except RecorderError as exc:
            if exc.status == 409:
                return ctx.t("Non sto registrando.", "I'm not recording.")
            return self._fail(exc, ctx)
        self._report(False)
        took = _clock(float(snap.get("elapsed_sec") or 0.0), ctx.lang)
        return ctx.t(f"Registrazione fermata dopo {took}.", f"Recording stopped after {took}.")

    @intent(
        "recording.flush",
        "the user wants to upload the recording so far, without stopping",
        examples=("salva la registrazione", "invia il blocco registrato", "carica quello che hai registrato", "flush the recording"),
    )
    def flush(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        try:
            self.client.flush()
        except RecorderError as exc:
            if exc.status == 409:
                return ctx.t("Non c'è niente da salvare.", "There's nothing to save.")
            return self._fail(exc, ctx)
        return ctx.t("Blocco salvato e in caricamento.", "Chunk saved and uploading.")

    @intent(
        "recording.note",
        "the user dictates a note for the recording",
        slots={"text": SLOT_STR},
        examples=("aggiungi una nota", "prendi nota", "add a note"),
        fewshot=(("aggiungi una nota: chiamare Marco domani", {"text": "chiamare Marco domani"}),),
        phrase=False,
    )
    def note(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        text = str(slots.get("text") or "").strip()
        if not text:
            return ctx.t("Cosa devo annotare?", "What should I note?")
        try:
            self.client.note(text)
        except RecorderError as exc:
            if exc.status == 409:
                return ctx.t("Non sto registrando: niente nota.", "I'm not recording, so no note.")
            return self._fail(exc, ctx)
        return ctx.t("Nota aggiunta.", "Note added.")

    @intent(
        "recording.mark",
        "the user wants to mark this moment of the recording",
        examples=("segna questo momento", "segna il momento", "mark this moment", "bookmark this moment"),
    )
    def mark(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        try:
            self.client.note(self.mark_text())
        except RecorderError as exc:
            if exc.status == 409:
                return ctx.t("Non sto registrando.", "I'm not recording.")
            return self._fail(exc, ctx)
        return ctx.t("Segnato.", "Marked.")

    @intent(
        "recording.screenshot",
        "the user wants a screenshot for the recording",
        examples=("fai uno screenshot", "cattura lo schermo", "screenshot", "take a screenshot"),
    )
    def screenshot(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        try:
            self.client.screenshot()
        except RecorderError as exc:
            return self._fail(exc, ctx)
        return ctx.t("Screenshot fatto.", "Screenshot taken.")

    @intent(
        "recording.status",
        "the user asks if a recording is running",
        examples=("stai registrando", "da quanto stai registrando", "sei in registrazione", "are you recording"),
    )
    def status_intent(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        try:
            snap = self.client.status()
        except RecorderError as exc:
            return self._fail(exc, ctx)
        if not snap.get("recording"):
            return ctx.t("No, non sto registrando.", "No, I'm not recording.")
        took = _clock(float(snap.get("elapsed_sec") or 0.0), ctx.lang)
        return ctx.t(f"Sì, registro da {took}.", f"Yes, recording for {took}.")

    @intent(
        "recording.ambient",
        "the user turns always-on ambient conversation recording on or off",
        slots={"action": SLOT_STR},
        examples=(
            "attiva l'ascolto ambientale",
            "disattiva l'ascolto ambientale",
            "registra in automatico le conversazioni",
            "enable ambient recording",
            "turn off ambient recording",
        ),
        fewshot=(
            ("attiva la registrazione automatica", {"action": "on"}),
            ("smetti di ascoltare le conversazioni", {"action": "off"}),
        ),
    )
    def ambient_toggle(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        on = str(slots.get("action") or "on").strip().lower() not in _OFF_WORDS
        try:
            self.client.ambient("enable" if on else "disable")
        except RecorderError as exc:
            if exc.status == 404:
                return ctx.t("L'ascolto ambientale non è configurato.", "Ambient recording is not configured.")
            return self._fail(exc, ctx)
        if on:
            return ctx.t("Ascolto ambientale attivo: registro le conversazioni da solo.",
                         "Ambient recording on: I'll record conversations by myself.")
        return ctx.t("Ascolto ambientale spento.", "Ambient recording off.")

    @intent(
        "recording.ambient_discard",
        "the user wants the conversation being recorded automatically to be thrown away",
        examples=(
            "scarta questa conversazione",
            "non registrare questa conversazione",
            "butta via questa registrazione",
            "discard this conversation",
        ),
    )
    def ambient_discard(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        try:
            amb = self.client.ambient()
        except RecorderError as exc:
            return self._fail(exc, ctx)
        target = amb.get("current") or next(
            (c for c in amb.get("candidates") or [] if c.get("state") in ("promoted", "checking", "listening")),
            None,
        )
        if not target:
            return ctx.t("Non c'è nessuna conversazione da scartare.", "There's no conversation to discard.")
        try:
            self.client.ambient("discard", str(target["id"]))
        except RecorderError as exc:
            if exc.status == 409:
                return ctx.t("È già stata inviata, non posso più scartarla.", "It was already sent; I can't discard it.")
            return self._fail(exc, ctx)
        return ctx.t("Conversazione scartata.", "Conversation discarded.")

    @intent(
        "recording.ambient_cut",
        "the user wants the conversation being recorded automatically to be closed now, kept and sent",
        examples=(
            "chiudi e invia questa conversazione",
            "taglia qui la registrazione ambientale",
            "salva questa conversazione e ricomincia",
            "cut and send this conversation",
        ),
    )
    def ambient_cut(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        try:
            res = self.client.ambient("cut")
        except RecorderError as exc:
            if exc.status == 404:
                return ctx.t("L'ascolto ambientale non è configurato.", "Ambient recording is not configured.")
            return self._fail(exc, ctx)
        cand = res.get("candidate")
        if not cand:
            return ctx.t("Non c'è nessuna conversazione in corso.", "There's no conversation in progress.")
        return ctx.t(f"Chiusa e inviata come {cand.get('label')}.", f"Closed and sent as {cand.get('label')}.")
