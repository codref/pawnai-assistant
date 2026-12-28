"""Wake → beep → VAD → ASR state machine with meter/event fan-out."""

from __future__ import annotations

import logging
import os
import queue
import re
import subprocess
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
import psutil

from pawn_assistant.audio import routing
from pawn_assistant.audio.aec import AECSettings, AECUnavailable, EchoCancel
from pawn_assistant.audio.routes import AUTO as ROUTE_AUTO, AudioRoute, find_route, list_routes
from pawn_assistant.audio.beep import play_beep, play_pcm
from pawn_assistant.backends import RemoteHub, make_asr, make_llm, make_tts
from pawn_assistant.commands import CommandContext, CommandRegistry, CommandRouter
from pawn_assistant.commands.base import Announcement
from pawn_assistant.commands.phrasing import (
    CANONICAL_LANGS,
    canonical_lang,
    PhraseFailed,
    PhraseSettings,
    PhraseStats,
    ReplyPhraser,
)
from pawn_assistant.audio.capture import AudioCapture, pulse_source_device, resample_mono
from pawn_assistant.audio.gain import InputGain
from pawn_assistant.audio.debug_dump import DebugAudioDump
from pawn_assistant.config import Settings
from pawn_assistant.lang import LanguageTracker, guess_from_text
from pawn_assistant.pipeline.listen_policy import ListenPolicy
from pawn_assistant.pipeline.streaming_asr import (
    StreamingSettings,
    ZipformerASR,
    resolve_model_files,
)
from pawn_assistant.pipeline.journal import TurnJournal
from pawn_assistant.pipeline.level import LevelTracker, normalize_peak
from pawn_assistant.pipeline.vad import SileroVAD
from pawn_assistant.pipeline.wake import WakeDetector
from pawn_assistant.wake_train.harvest import WakeHarvester, resolve_harvest_root

logger = logging.getLogger(__name__)

EventCallback = Callable[[dict[str, Any]], None]


def _local_resident(model: Any) -> bool:
    """In-process residency: ``local_resident`` on fallback wrappers, else ``resident``."""
    if model is None:
        return False
    return bool(getattr(model, "local_resident", model.resident))


STATUS_INTERVAL_S = 1.0


class State(str, Enum):
    IDLE = "IDLE"
    STIR = "STIR"
    AWAKE = "AWAKE"
    LISTEN = "LISTEN"
    HOLD = "HOLD"
    BUSY = "BUSY"
    THINK = "THINK"
    SPEAK = "SPEAK"
    FAULT = "FAULT"


def _dbfs(samples: np.ndarray) -> tuple[float, float]:
    if samples.size == 0:
        return -120.0, -120.0
    peak = float(np.max(np.abs(samples)))
    rms = float(np.sqrt(np.mean(np.square(samples))))
    peak_db = 20.0 * np.log10(peak) if peak > 1e-9 else -120.0
    rms_db = 20.0 * np.log10(rms) if rms > 1e-9 else -120.0
    return rms_db, peak_db


# States in which the mic is ignored (worker thread owns the turn).
_BUSY_STATES = (State.BUSY, State.THINK, State.SPEAK)
# Overflow safety net: one turn never runs past this, however long the talk.
MAX_OVERFLOW_S = 300.0
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+")
# Room noise Whisper turns into a "word" while the mic is open for a
# follow-up: never worth sending to the agent ("ok" / "sì" are, so not here).
_NOISE_WORDS = frozenset({"uh", "um", "umm", "mm", "mmm", "hm", "hmm", "ah", "eh", "ehm", "oh", "uhm"})
# Whisper's stock lines on background audio. Real English too, but with the
# mic open and no wake word they are far likelier noise than an answer.
_FOLLOWUP_STOCK = frozenset({"thank you", "thank you very much", "thanks", "you", "bye", "bye bye"})


def is_followup_noise(text: str) -> bool:
    """True for a follow-up transcript with nothing a person meant to say."""
    from pawn_assistant.commands.text import normalize

    words = normalize(text or "").split()
    if not words or all(len(w) < 2 or w in _NOISE_WORDS for w in words):
        return True
    return " ".join(words) in _FOLLOWUP_STOCK


def followup_noise_reason(result: Any, min_lang_mass: float = 0.0) -> Optional[str]:
    """Why a follow-up transcript is not the user talking to PAWN, or None."""
    if is_followup_noise(getattr(result, "text", "")):
        return "noise_words"
    mass = getattr(result, "allowed_mass", None)
    if min_lang_mass > 0 and mass is not None and mass < min_lang_mass:
        return f"foreign_language(mass={mass:.2f})"
    return None



def _text_lang(text: str, lang: str) -> str:
    """Voice for an unphrased reply: handlers write Italian / English, so a turn in
    another language speaks their English fallback with the English voice, and
    their own text (``ctx.t(..., fr=...)``) with the turn's voice."""
    if lang in CANONICAL_LANGS:
        return lang
    guess, _ = guess_from_text(text, (lang, canonical_lang(lang)))
    return guess or lang

class WakeLoop:
    """Background audio pipeline that publishes meters and events."""

    # Class defaults so loops built without __init__ (tests) behave like a fresh one.
    _hush = False
    _typed_turn = False
    # Follow-up listen: when its window closes (monotonic s), and whether the
    # last follow-up transcript was dropped as noise (re-listen, no turn).
    _followup = False
    _followup_deadline = 0.0
    _followup_noise = False
    # Follow-up turns since the last wake word (see ``max_followup_turns``).
    _followup_turns = 0
    # Parking (``Command.parking``): chunks queued for background ASR, the
    # text the floor holder asked to route once they land, and whether the
    # next chunk still carries the follow-up beep at its head.
    _park_queue: "Optional[queue.Queue[Optional[tuple[np.ndarray, Optional[list[str]]]]]]" = None
    _park_thread: Optional[threading.Thread] = None
    _park_pending = 0
    _park_release: Optional[str] = None
    _park_head = False
    journal: Optional[TurnJournal] = None
    # Overflow: an utterance that outlasts the length cap is cut into chunks
    # (same background ASR) and sent as one turn when the speaker pauses.
    _overflow = False
    _overflow_since = 0.0
    _overflow_texts: Optional[list[str]] = None
    # Endpointing (see _handle_frame): voice level for the VAD, loud frames
    # since the latch, un-latched blips this listen, why the listen ended.
    level: Optional[LevelTracker] = None
    _energy_total_ms = 0.0
    _blips = 0
    _blip_turn = False
    _end_info: Optional[dict[str, Any]] = None

    def __init__(
        self,
        settings: Settings,
        on_event: Optional[EventCallback] = None,
        on_meter: Optional[EventCallback] = None,
    ) -> None:
        self.settings = settings
        self.on_event = on_event or (lambda _e: None)
        self.on_meter = on_meter or (lambda _m: None)

        self.aec_cfg = AECSettings.from_mapping(settings.aec)
        self.aec: Optional[EchoCancel] = None
        # Mic + speaker combo (HUD chip): "auto" = config / desktop defaults.
        self._aec_masters = (self.aec_cfg.source_master, self.aec_cfg.sink_master)
        self._env_pulse_source = os.environ.get("PULSE_SOURCE")
        self._audio_route = ROUTE_AUTO
        self._routes: list[AudioRoute] = []
        self._route_request: Optional[str] = None
        self._route_error = ""
        self.capture = AudioCapture(
            sample_rate=settings.sample_rate,
            frame_samples=settings.frame_samples,
            device=settings.device,
        )
        self.gain = InputGain(self.capture, control=settings.gain_control)
        self.wake = WakeDetector(settings.wake_model)
        self.vad = SileroVAD(threshold=settings.vad_threshold)
        self.level = LevelTracker(
            max_gain_db=float(settings.vad_normalize_max_gain_db),
            enabled=bool(settings.vad_normalize),
        )
        # Remote-first models (pawn-server edge) with local fallback: while the
        # server answers, Whisper / Qwen / Piper never load in this process.
        self.remote = RemoteHub.from_settings(settings)
        # Which language each turn is in (allowed set, sticky prior, user lock).
        self.language = LanguageTracker(settings.language_settings(), on_change=self._on_language)
        self.asr = make_asr(settings, self.remote, self.language)
        # Point 5 — streaming Zipformer (Whisper stays the fallback).
        self.stream_asr: Optional[ZipformerASR] = None
        if str(settings.asr_engine).lower() == "zipformer":
            stream_cfg = StreamingSettings.from_mapping(settings.asr_streaming)
            try:
                resolve_model_files(stream_cfg)
            except FileNotFoundError as exc:
                # Say it once here instead of a traceback on every wake.
                logger.warning(
                    "asr.engine is zipformer but %s; using Whisper "
                    "(set asr.streaming.model_dir, or asr.engine: whisper)",
                    exc,
                )
            else:
                self.stream_asr = ZipformerASR(stream_cfg, sample_rate=settings.sample_rate)
        self._streaming = False  # a stream is live for the current utterance
        self._stream_skip = 0  # frames still to drop (beep leakage) before feeding
        # Point 2 — command plugins + spoken replies.
        self.ctx = CommandContext(lang=self.language.current, config_path=settings.config_path)
        self.ctx.ui.emit = self._emit_event
        self._alerts = self.ctx.alerts
        self.commands = CommandRegistry(
            config=settings.commands,
            state_path=settings.commands_state_path(),
        )
        self.commands.setup(self.ctx)
        self._restore_language_lock()
        self.llm: Optional[Any] = None  # IntentLLM | FallbackLLM
        self.router: Optional[CommandRouter] = None
        if settings.intent_enabled:
            self.llm = make_llm(settings, self.commands.intents(), self.remote)
            from pawn_assistant.commands.local_reply import LocalReplier

            self.router = CommandRouter(
                ctx=self.ctx,
                llm=self.llm,
                fastpath_ratio=settings.intent_fastpath_ratio,
                registry=self.commands,
                chain=settings.chain(),
                command_max_words=settings.command_max_words,
                local_reply=LocalReplier(self.llm, dialog=self.ctx.dialog),
            )
            llm = self.llm
            self.commands.add_listener(lambda: llm.set_intents(self.commands.intents()))
            # A conversation raises the bar to switch language mid-way.
            self.language.in_conversation = self._floor_active
        self.phraser: Optional[ReplyPhraser] = None
        if self.llm is not None and settings.phrase_enabled:
            self.phraser = ReplyPhraser(
                self.llm, PhraseSettings.from_settings(settings), registry=self.commands
            )
            self.llm.add_warmup(self.phraser.warmup)
        self.tts: Optional[Any] = None  # PiperTTS | FallbackTTS
        if settings.tts_enabled:
            self.tts = make_tts(settings, self.remote)
        # Plugins that run their own model calls (recorder ambient check).
        self.ctx.asr, self.ctx.llm, self.ctx.remote = self.asr, self.llm, self.remote
        self.ctx.set_language = self.set_language
        self.ctx.languages = lambda: self.language.allowed
        self.ctx.busy = lambda: self._state not in (State.IDLE, State.STIR, State.FAULT)
        self.ctx.set_recording = self.set_recording
        self.ctx.may_speak = lambda: self.listen.may_speak

        self.debug: Optional[DebugAudioDump] = None
        if settings.debug_audio_dir:
            self.debug = DebugAudioDump(
                Path(settings.debug_audio_dir),
                sample_rate=settings.sample_rate,
                preroll_s=settings.debug_preroll_s,
            )

        self.harvest: Optional[WakeHarvester] = None
        harvest_root = resolve_harvest_root(settings.wake_harvest, settings.wake_model)
        if harvest_root is not None:
            self.harvest = WakeHarvester(
                harvest_root,
                sample_rate=settings.sample_rate,
                max_per_label=settings.wake_harvest_max,
            )

        self._state = State.IDLE
        self._state_since = time.monotonic()
        self._thread: Optional[threading.Thread] = None
        self._asr_thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._wake_mute_until = 0.0
        self._wake_score = 0.0
        self._vad_prob = 0.0
        self._silence_ms = 0.0
        self._heard_speech = False
        self._speech_run_ms = 0.0
        self._speech_total_ms = 0.0
        self._listen_since = 0.0
        self._listen_wait_ms = float(settings.speech_wait_ms)
        self._followup = False  # LISTEN opened by a floor holder, not the wake word
        self._utterance: list[np.ndarray] = []
        self._last_rms = -120.0
        self._last_peak = -120.0
        self._last_frame_at = 0.0
        self._last_near_miss_dump = 0.0
        self._process = psutil.Process()
        self._meter_interval = 1.0 / settings.meter_hz
        self._next_meter = 0.0
        # Slow fields go out as a separate "status" message, only when they change
        # and at most once per STATUS_INTERVAL_S (protocol v2).
        self._next_status = 0.0
        self._last_status: Optional[dict[str, Any]] = None
        self._rss_cache = (0.0, -1.0)  # (value_mb, monotonic stamp)
        # Listen mode: None = follow the recorder, True/False = HUD / tray override.
        self._hush = False  # HUD "stop speaking": end the turn in IDLE, no re-listen
        self._typed_turn = False  # this turn came from the HUD prompt dock
        self._typed: "queue.Queue[str]" = queue.Queue(maxsize=4)
        self._lock = threading.Lock()
        # Barge-in: set by the audio thread when the wake word cuts PAWN off;
        # doubles as the stop flag for playback on the worker thread.
        self._barge = threading.Event()
        self._barge_hits = 0
        self._speak_since: Optional[float] = None

    @property
    def state(self) -> State:
        return self._state

    def snapshot_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state.value,
                "device_name": self.capture.device_info.name,
                "sample_rate": self.settings.sample_rate,
                "wake_model": self.settings.wake_model,
                "wake_threshold": self.settings.wake_threshold,
                "whisper_resident": _local_resident(self.asr),
                "asr_engine": "zipformer" if self.stream_asr else "whisper",
                "llm_resident": self.llm_resident,
                "tts_resident": self.tts_resident,
                "overruns": self.capture.overruns,
                "rss_mb": self._rss_mb(),
                "debug_audio": str(self.debug.directory) if self.debug else None,
                "aec": self.aec_active,
                "barge_in": self.barge_in_ready,
                "wake_paused": self.wake_paused,
                "listen_mode": self.listen_mode,
                "wake_pause_reason": self.wake_pause_reason,
                "wake_override": self.wake_override,
                "recording_active": self.recording_active,
                **self.backend_status(),
                "backends": self.backend_detail(),
            }

    @property
    def aec_active(self) -> bool:
        aec = getattr(self, "aec", None)
        return bool(aec and aec.active)

    @property
    def barge_in_ready(self) -> bool:
        s = self.settings
        return bool(s.barge_in_enabled and (self.aec_active or not s.barge_in_require_aec))

    def _harvest(self) -> Optional[WakeHarvester]:
        return getattr(self, "harvest", None)

    def _harvest_resolve(self, label: str, **meta: Any) -> None:
        harvest = self._harvest()
        if harvest is not None:
            harvest.resolve(label, **meta)

    def _clear_barge(self) -> None:
        barge = getattr(self, "_barge", None)
        if barge is not None:
            barge.clear()
        self._hush = False

    def _barged(self) -> bool:
        barge = getattr(self, "_barge", None)
        return bool(barge is not None and barge.is_set())

    @property
    def llm_resident(self) -> bool:
        """Local model loaded in this process (memory), not "ready to answer"."""
        return bool(self.llm and _local_resident(self.llm))

    @property
    def tts_resident(self) -> bool:
        return bool(self.tts and _local_resident(self.tts))

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._restore_audio_route()
        self._start_aec()
        try:
            self.wake.load()
            self.vad.load()
            self.capture.start()
        except Exception as exc:  # noqa: BLE001
            self._set_state(State.FAULT)
            self._emit_event({"type": "event", "name": "fault", "message": str(exc)})
            raise
        self._apply_startup_gain()
        self._last_frame_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="pawn-wake-loop", daemon=True)
        self._thread.start()
        # Prefill the intent prompt once at boot; its KV state then survives
        # idle unloads, so later reloads cost ~1 s instead of several.
        self._prefetch_models()
        logger.info(
            "wake loop started device=%r model=%s threshold=%.2f debug=%s",
            self.capture.device_info.name,
            self.settings.wake_model,
            self.settings.wake_threshold,
            self.settings.debug_audio_dir,
        )

    def _start_aec(self) -> None:
        """Route mic + playback through PipeWire echo-cancel when configured."""
        if not self.aec_cfg.enabled or self.aec_active:
            return
        aec = EchoCancel(self.aec_cfg)
        try:
            aec.start()
        except (AECUnavailable, OSError, subprocess.SubprocessError) as exc:
            logger.warning("echo cancellation unavailable: %s", exc)
            self._emit_event({"type": "event", "name": "aec", "active": False, "message": str(exc)})
            return
        try:
            device = pulse_source_device(aec.cfg.source_name)
            capture = AudioCapture(
                sample_rate=self.settings.sample_rate,
                frame_samples=self.settings.frame_samples,
                device=device,
            )
        except Exception as exc:  # noqa: BLE001
            aec.stop()
            logger.warning("echo cancellation unavailable: %s", exc)
            self._emit_event({"type": "event", "name": "aec", "active": False, "message": str(exc)})
            return
        self.aec = aec
        self.capture = capture
        self.gain = InputGain(self.capture, control=self.settings.gain_control)
        logger.info("AEC active: capture=%s playback=%s", aec.cfg.source_name, aec.cfg.sink_name)
        self._emit_event({"type": "event", "name": "aec", "active": True, "message": aec.cfg.source_name})

    # ------------------------------------------------------------------ audio route

    def _scan_routes(self) -> list[AudioRoute]:
        try:
            self._routes = list_routes(exclude=(self.aec_cfg.source_name, self.aec_cfg.sink_name))
        except (AECUnavailable, OSError, subprocess.SubprocessError) as exc:
            logger.warning("audio routes unavailable: %s", exc)
            self._routes = []
        return self._routes

    def audio_route_state(self, rescan: bool = False) -> dict[str, Any]:
        if rescan or not self._routes:
            self._scan_routes()
        return {
            "type": "audio_route",
            "current": self._audio_route,
            "pending": self._route_request,
            "routes": [r.to_dict() for r in self._routes],
            "error": self._route_error or None,
        }

    def set_audio_route(self, route_id: Optional[str]) -> bool:
        """HUD: switch PAWN's mic + speaker to a guessed card combo (or ``auto``).

        Only PAWN moves (``PULSE_SOURCE`` + its playback sink); the desktop
        defaults stay. The capture swap runs on the audio thread once it is idle,
        so a request mid-turn lands when the turn ends. False = unknown route."""
        route_id = (route_id or ROUTE_AUTO).strip()
        routes = self._scan_routes()
        if route_id != ROUTE_AUTO and find_route(routes, route_id) is None:
            return False
        if self._thread is None or not self._thread.is_alive():
            self._apply_audio_route(route_id, live=False)
            return True
        self._route_request = route_id
        self._emit_event(self.audio_route_state())
        return True

    def _maybe_apply_route(self) -> None:
        req = self._route_request
        if req is None or self._state not in (State.IDLE, State.FAULT):
            return
        self._route_request = None
        self._apply_audio_route(req, live=True)

    def _restore_audio_route(self) -> None:
        saved = self.commands.state_get("core", "audio_route")
        if not saved or saved == ROUTE_AUTO:
            return
        if find_route(self._scan_routes(), str(saved)) is None:
            logger.info("saved audio route %r not plugged in — using auto", saved)
            return
        self._apply_audio_route(str(saved), live=False, persist=False)

    def _set_pulse_source(self, name: Optional[str]) -> None:
        if name:
            os.environ["PULSE_SOURCE"] = name
        else:
            os.environ.pop("PULSE_SOURCE", None)

    def _apply_audio_route(self, route_id: str, *, live: bool, persist: bool = True) -> None:
        """Point capture + playback at ``route_id`` (audio thread, or before start).

        A mic that cannot be opened is reported (``error``) instead of raised: on
        the audio thread an escaped error would silently end wake-word listening."""
        route = find_route(self._routes, route_id) if route_id != ROUTE_AUTO else None
        if route is None:
            route_id = ROUTE_AUTO
        if live:
            self.capture.stop()
        if self.aec is not None:
            keep = self.aec.cfg.keep_loaded
            self.aec.cfg.keep_loaded = False  # the masters change: reload the module
            self.aec.stop()
            self.aec.cfg.keep_loaded = keep
            self.aec = None
        error = ""
        device = self.settings.device
        if route is not None:
            try:
                device = pulse_source_device(route.source)
            except Exception as exc:  # noqa: BLE001
                logger.warning("audio route %s unusable (%s) — staying on auto", route_id, exc)
                error = f"{route.label}: {exc}"
                route, route_id, persist = None, ROUTE_AUTO, False
        logger.info(
            "audio route -> %s (mic=%s speaker=%s)",
            route_id, route.source if route else "default", route.sink if route else "default",
        )
        if route is not None:
            self.aec_cfg.source_master, self.aec_cfg.sink_master = route.source, route.sink
            self._set_pulse_source(route.source)
            routing.set_output_sink(route.sink)
        else:
            self.aec_cfg.source_master, self.aec_cfg.sink_master = self._aec_masters
            self._set_pulse_source(self._env_pulse_source)
            routing.set_output_sink(None)
        self._audio_route = route_id
        self._route_error = error
        try:
            self.capture = AudioCapture(
                sample_rate=self.settings.sample_rate,
                frame_samples=self.settings.frame_samples,
                device=device,
            )
            self.gain = InputGain(self.capture, control=self.settings.gain_control)
            if live:
                self._start_aec()  # rebuilds capture on the echo-cancel source when on
                self.capture.start()
        except Exception as exc:  # noqa: BLE001
            logger.exception("capture on route %s failed: %s", route_id, exc)
            self._route_error = str(exc)
            if live:
                self._set_state(State.FAULT)
                self._emit_event({"type": "event", "name": "fault", "message": str(exc)})
        else:
            if live:
                if self._state == State.FAULT:
                    self._set_state(State.IDLE)
                self._apply_startup_gain()
        if live:
            self.wake.reset()
            self._last_frame_at = time.monotonic()
            self._next_status = 0.0
        if persist:
            try:
                self.commands.state_set("core", "audio_route", route_id)
            except Exception:  # noqa: BLE001
                logger.exception("could not save the audio route")
        self._emit_event(self.audio_route_state())

    def _apply_startup_gain(self) -> None:
        cfg = self.settings
        if self.gain.backend == "alsa":
            if cfg.input_gain_percent is not None:
                self.gain.set(cfg.input_gain_percent)
        elif cfg.software_gain_db:
            self.gain.set(cfg.software_gain_db)
        logger.info("input gain %s", self.gain.state())

    def stop(self) -> None:
        self._stop.set()
        if self._park_queue is not None:
            self._park_queue.put(None)
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None
        if self._asr_thread and self._asr_thread.is_alive():
            self._asr_thread.join(timeout=5.0)
        self.capture.stop()
        self.commands.shutdown()
        if self.aec is not None:
            self.aec.stop()
            self.aec = None

    # ------------------------------------------------------------------ commands API (server)

    def set_command_enabled(self, name: str, enabled: bool) -> bool:
        return self.commands.set_enabled(name, enabled)

    # ------------------------------------------------------------ language

    def language_state(self) -> dict[str, Any]:
        tracker = getattr(self, "language", None)
        if tracker is None:
            lang = getattr(getattr(self, "ctx", None), "lang", "it")
            return {"type": "language", "mode": "auto", "current": lang, "allowed": [lang],
                    "detected": None, "prob": 0.0, "kept": False}
        return tracker.snapshot()

    def set_language(self, mode: str) -> bool:
        """HUD / voice: ``auto`` or lock to an allowed language (saved across restarts)."""
        tracker = getattr(self, "language", None)
        if tracker is None or not tracker.set_mode(mode):
            return False
        self.ctx.lang = tracker.current
        try:
            self.commands.state_set("core", "language_lock", tracker.mode)
        except Exception:  # noqa: BLE001
            logger.exception("could not save the language lock")
        return True

    def _restore_language_lock(self) -> None:
        saved = self.commands.state_get("core", "language_lock")
        if saved and saved != self.language.mode and self.language.set_mode(str(saved)):
            self.ctx.lang = self.language.current

    def _lang(self) -> str:
        ctx = getattr(self, "ctx", None)
        return ctx.lang if ctx is not None else "it"

    def _on_language(self, snapshot: dict[str, Any]) -> None:
        self._emit_event(snapshot)

    def _turn_language(self, result: Any) -> str:
        """Commit the transcript's language as this turn's language."""
        tracker = getattr(self, "language", None)
        if tracker is None:
            return self.ctx.lang
        from pawn_assistant.lang import SHORT_CLIP_S

        short = float(getattr(result, "duration_ms", 0.0) or 0.0) < SHORT_CLIP_S * 1000.0
        lang = tracker.commit(getattr(result, "language", None), getattr(result, "language_prob", 0.0), short=short)
        self.ctx.lang = lang
        return lang

    def ui_action(self, widget_id: str, action: str, data: Optional[dict[str, Any]] = None) -> bool:
        return self.commands.ui_action(widget_id, action, data)

    def _rss_mb(self) -> float:
        # Cached for a second: memory_info() reads /proc, and the meter asks often.
        value, stamp = self._rss_cache
        now = time.monotonic()
        if stamp >= 0 and now - stamp < 1.0:
            return value
        try:
            value = self._process.memory_info().rss / (1024.0 * 1024.0)
        except Exception:  # noqa: BLE001
            value = 0.0
        self._rss_cache = (value, now)
        return value

    def _set_state(self, state: State) -> None:
        if state == self._state:
            return
        prev = self._state
        self._state = state
        self._state_since = time.monotonic()
        logger.info("state %s → %s", prev.value, state.value)
        self._emit_event(
            {
                "type": "event",
                "name": "state",
                "state": state.value,
                "since_ms": 0,
            }
        )
        commands = getattr(self, "commands", None)
        if commands is not None:
            commands.on_state(state.value)  # e.g. radio ducking; hooks must not block

    def _emit_event(self, payload: dict[str, Any]) -> None:
        journal = getattr(self, "journal", None)
        if journal is not None:
            journal.observe(payload)
        try:
            self.on_event(payload)
        except Exception:  # noqa: BLE001
            logger.exception("on_event failed")

    def _emit_meter(self) -> None:
        now = time.monotonic()
        if now < self._next_meter:
            return
        self._next_meter = now + self._meter_interval
        self._publish_meter(self.meter_payload(now))
        if now >= self._next_status:
            status = self.status_payload()
            if status != self._last_status:
                self._last_status = status
                self._next_status = now + STATUS_INTERVAL_S
                self._publish_meter(status)

    def meter_payload(self, now: Optional[float] = None) -> dict[str, Any]:
        """Fast fields (protocol v2 ``meter``): sent at ``meter_hz``, gated per client."""
        now = time.monotonic() if now is None else now
        return {
            "type": "meter",
            "rms_db": round(self._last_rms, 1),
            "peak_db": round(self._last_peak, 1),
            "wake_score": round(self._wake_score, 3),
            "vad_prob": round(self._vad_prob, 3),
            "silence_ms": int(self._silence_ms),
            "state": self._state.value,
            "since_ms": int((now - self._state_since) * 1000),
            "queue_depth": self.capture.queue_depth,
        }

    def status_payload(self) -> dict[str, Any]:
        """Slow fields (protocol v2 ``status``): sent only on change, at most 1 Hz."""
        return {
            "type": "status",
            "wake_threshold": self.settings.wake_threshold,
            # Whole MB: finer steps would make the "on change" message fire every second.
            "rss_mb": float(round(self._rss_mb())),
            "overruns": self.capture.overruns,
            "whisper_resident": _local_resident(self.asr),
            "llm_resident": self.llm_resident,
            "tts_resident": self.tts_resident,
            "device_name": self.capture.device_info.name,
            "sample_rate": self.settings.sample_rate,
            "stream_rate": self.capture.device_info.stream_rate,
            "wake_paused": self.wake_paused,
            "listen_mode": self.listen_mode,
            "wake_pause_reason": self.wake_pause_reason,
            "wake_override": self.wake_override,
            "recording_active": self.recording_active,
            **self.backend_status(),
        }

    def backend_status(self) -> dict[str, Any]:
        """Which backend leads per model + the breaker reason (HUD ``status``)."""
        out: dict[str, Any] = {}
        for key, model in (("llm", self.llm), ("tts", self.tts), ("asr", getattr(self, "asr", None))):
            chain = getattr(model, "chain", None)
            if model is None:
                out[f"{key}_backend"] = None
            elif chain is None:
                out[f"{key}_backend"] = "local"
            else:
                lead = chain.first()
                out[f"{key}_backend"] = getattr(lead, "id", None)
        remote = getattr(self, "remote", None)
        out["remote_down"] = remote.down() if remote is not None and remote.cfg.configured else None
        return out

    def backend_detail(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, model in (("llm", self.llm), ("tts", self.tts), ("asr", getattr(self, "asr", None))):
            describe = getattr(model, "describe", None)
            if describe is not None:
                out[key] = describe()
        return out

    # ------------------------------------------------------------ listen mode

    @property
    def listen(self) -> ListenPolicy:
        """The rules for listening and speaking (see :mod:`.listen_policy`)."""
        policy = self.__dict__.get("_listen_policy")
        if policy is None:
            policy = self._listen_policy = ListenPolicy(
                lambda: getattr(getattr(self, "settings", None), "recording_mute_mode", "commands")
            )
        return policy

    @property
    def wake_paused(self) -> bool:
        """The wake word is not scored (HUD / tray pause, or a recording runs)."""
        return self.listen.pause_reason is not None

    @wake_paused.setter
    def wake_paused(self, value: bool) -> None:  # legacy: same as an override
        self.listen.override = bool(value)

    @property
    def wake_override(self) -> Optional[bool]:
        """None = follow the recorder; True / False = forced paused / live."""
        return self.listen.override

    @property
    def recording_active(self) -> bool:
        return self.listen.recording_active

    @property
    def wake_pause_reason(self) -> Optional[str]:
        return self.listen.pause_reason

    @property
    def listen_mode(self) -> str:
        """``live`` | ``take`` (recorder commands only, silent) | ``paused``."""
        return self.listen.mode

    def _wake_needs(self) -> float:
        """Wake score needed now: stricter while people talk into a recording."""
        if self.listen.mode == "take":
            return self.settings.take_wake_threshold
        return self.settings.wake_threshold

    def set_wake_paused(self, paused: Optional[bool]) -> None:
        """HUD / tray override: True = pause, False = listen, None = follow recordings."""
        self.listen.override = None if paused is None else bool(paused)
        self._next_status = 0.0  # tell clients on the next meter tick
        logger.info("listen mode %s (%s)", self.listen.mode, "auto" if paused is None else "override")

    def set_recording(self, manual: bool, ambient: bool = False) -> None:
        """Recorder → loop: a take or an ambient capture started or ended."""
        if self.listen.set_recording(manual, ambient):
            self._next_status = 0.0
            logger.info("recording %s — listen mode %s",
                        "started" if self.recording_active else "ended", self.listen.mode)
            if self.recording_active and self._state == State.SPEAK:
                self.stop_speaking()  # do not finish the sentence into the take

    def _cue(self, *, freq: float = 1.0, ms: Optional[int] = None, volume: float = 1.0, block: bool = False) -> None:
        """A beep, unless a recording would pick it up."""
        if not self.listen.may_speak:
            return
        play_beep(
            sample_rate=self.settings.sample_rate,
            freq_hz=self.settings.beep_freq_hz * freq,
            duration_ms=self.settings.beep_duration_ms if ms is None else ms,
            volume=self.settings.beep_volume * volume,
            block=block,
        )
        if not block:
            self._wake_mute_until = time.monotonic() + (self.settings.beep_mute_ms / 1000.0)

    # ------------------------------------------------------- HUD stop / typing

    def stop_speaking(self) -> bool:
        """HUD "stop": cut the reply now and end the turn in IDLE (no re-listen)."""
        if self._state not in _BUSY_STATES:
            return False
        logger.info("stop speaking (HUD) in %s", self._state.value)
        self._hush = True
        self._barge.set()  # kills playback, skips the remaining sentences
        self._emit_event({"type": "event", "name": "hushed"})
        return True

    def submit_text(self, text: str, *, source: str = "ui") -> bool:
        """HUD prompt dock: run ``text`` like a transcript (queued for the audio
        thread, which owns state changes). False when PAWN is busy."""
        text = (text or "").strip()
        if not text or self.router is None:
            return False
        if not self._typed_ready():
            return False
        try:
            self._typed.put_nowait(text)
        except queue.Full:
            return False
        return True

    def _typed_ready(self) -> bool:
        in_followup = self._followup and self._state == State.LISTEN and not self._heard_speech
        if self._state not in (State.IDLE, State.STIR) and not in_followup:
            return False
        return not (self._asr_thread is not None and self._asr_thread.is_alive())

    def _maybe_run_typed(self) -> None:
        """Audio thread: start a queued typed prompt between turns."""
        typed = getattr(self, "_typed", None)
        if typed is None or typed.empty() or not self._typed_ready():
            return
        try:
            text = typed.get_nowait()
        except queue.Empty:
            return
        if self._state == State.LISTEN:
            self.capture.stop_utt_record()
        self._reset_turn(debounce_ms=0)
        self._set_state(State.BUSY)

        def _worker() -> None:
            try:
                self._emit_event(
                    {
                        "type": "event",
                        "name": "transcript",
                        "text": text,
                        "duration_ms": 0,
                        "infer_ms": 0,
                        "rtf": 0,
                        "source": "typed",
                        "language": self._lang(),
                    }
                )
                self.ctx.typed = True
                try:
                    self._run_command(text)
                finally:
                    self.ctx.typed = False
            except Exception as exc:  # noqa: BLE001
                logger.exception("typed prompt failed")
                self._emit_event({"type": "event", "name": "fault", "message": f"prompt: {exc}"})
            finally:
                self._after_turn()

        self._clear_barge()
        self._typed_turn = True
        self._asr_thread = threading.Thread(target=_worker, name="pawn-typed", daemon=True)
        self._asr_thread.start()

    def _publish_meter(self, payload: dict[str, Any]) -> None:
        try:
            self.on_meter(payload)
        except Exception:  # noqa: BLE001
            logger.exception("on_meter failed")

    def _is_speech_frame(
        self, frame: np.ndarray, *, allow_energy: bool = True, latched: bool = False
    ) -> bool:
        level = getattr(self, "level", None)
        self._vad_prob = self.vad.prob(level.apply(frame) if level is not None else frame)
        # Hysteresis: starting needs the full threshold; once you are talking a
        # softer syllable (down to vad_neg_threshold) is still speech, not a pause.
        threshold = self.settings.vad_threshold
        if latched:
            threshold = min(threshold, float(getattr(self.settings, "vad_neg_threshold", threshold)))
        if self._vad_prob >= threshold:
            return True
        if not allow_energy:
            return False
        # Energy fallback only to *start* an utterance (Silero shy on hot mics).
        # Do not use it to keep LISTEN open — room noise would never end the turn.
        _rms, peak_db = _dbfs(frame)
        return peak_db >= self.settings.energy_speech_db

    def _return_to_idle(self, *, debounce_ms: Optional[float] = None) -> None:
        self._followup_turns = 0  # the next conversation starts from a wake word
        self._park_release = None
        self._reset_turn(debounce_ms=debounce_ms)
        self._set_state(State.IDLE)

    def _reset_turn(self, *, debounce_ms: Optional[float] = None) -> None:
        """Clear per-utterance state and audio buffers (no state change)."""
        self._followup = False
        self._listen_wait_ms = float(self.settings.speech_wait_ms)
        self._utterance = []
        self._silence_ms = 0.0
        self._heard_speech = False
        self._speech_run_ms = 0.0
        self._speech_total_ms = 0.0
        self._energy_total_ms = 0.0
        self._blips = 0
        self._blip_turn = False
        self._end_info = None
        self._listen_since = 0.0
        self._vad_prob = 0.0
        self._wake_score = 0.0
        self._overflow = False
        self.capture.stop_utt_record()  # discard any in-flight native buffer
        self._stream_cancel()
        self.capture.drain()
        self.wake.reset()
        self.vad.reset()
        wait = (
            self.settings.wake_debounce_ms if debounce_ms is None else debounce_ms
        )
        self._wake_mute_until = time.monotonic() + (wait / 1000.0)

    def _utt_audio_16k(self) -> np.ndarray:
        """Prefer native-rate capture (no callback drops), resample once for ASR."""
        native, native_rate = self.capture.stop_utt_record()
        if native.size > 0:
            audio = resample_mono(native, native_rate, self.settings.sample_rate)
            if audio.size > 0:
                return audio
        if self._utterance:
            return np.concatenate(self._utterance)
        return np.zeros(0, dtype=np.float32)

    def _run(self) -> None:
        frame_ms = self.settings.frame_ms
        while not self._stop.is_set():
            try:
                self._maybe_apply_route()
            except Exception:  # noqa: BLE001
                logger.exception("audio route switch failed")
            frame = self.capture.read(timeout=0.5)
            if frame is None:
                if (
                    self._last_frame_at
                    and time.monotonic() - self._last_frame_at > 2.0
                    and self._state not in _BUSY_STATES + (State.FAULT,)
                ):
                    logger.warning("no audio frames for 2s — restarting capture")
                    try:
                        self.capture.stop()
                        self.capture.start()
                        self._last_frame_at = time.monotonic()
                        self.wake.reset()
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("capture restart failed: %s", exc)
                        self._set_state(State.FAULT)
                        self._emit_event(
                            {"type": "event", "name": "fault", "message": str(exc)}
                        )
                self._maybe_run_typed()
                self._emit_meter()
                continue
            self._last_frame_at = time.monotonic()
            if self.debug is not None:
                self.debug.push(frame)
            if self.harvest is not None:
                self.harvest.push(frame)
            try:
                self._handle_frame(frame, frame_ms)
            except Exception as exc:  # noqa: BLE001
                logger.exception("frame handler failed")
                self._set_state(State.FAULT)
                self._emit_event({"type": "event", "name": "fault", "message": str(exc)})
                self._utterance.clear()
                time.sleep(0.5)
                self._return_to_idle()
            self._maybe_play_alert()
            self._maybe_run_typed()
            self._emit_meter()

    def _handle_frame(self, frame: np.ndarray, frame_ms: float) -> None:
        self._last_rms, self._last_peak = _dbfs(frame)
        muted = time.monotonic() < self._wake_mute_until

        if self._state in _BUSY_STATES:
            if self._state == State.SPEAK and self.barge_in_ready and self.listen.mode == "live":
                self._score_barge_in(frame)
            else:
                # No AEC: never score PAWN's own voice.
                self._speak_since = None
                self._wake_score = 0.0
            return
        self._end_barge_window()

        if self._state in (State.IDLE, State.STIR):
            level = getattr(self, "level", None)
            if level is not None:
                level.observe_idle(frame)
            if muted or self.wake_paused:
                # Paused from the HUD / tray: not even scored (saves the model's CPU too).
                self._wake_score = 0.0
            else:
                self._wake_score = self.wake.score(frame)
                self._maybe_dump_near_miss()
                harvest = self._harvest()
                if harvest is not None:
                    harvest.on_score(
                        self._wake_score,
                        self.settings.stir_threshold,
                        self._wake_needs(),
                    )
            if self._wake_score >= self._wake_needs():
                self._on_wake()
            elif self._wake_score >= self.settings.stir_threshold:
                self._set_state(State.STIR)
            else:
                self._set_state(State.IDLE)
            return

        if self._state == State.AWAKE:
            self._set_state(State.LISTEN)
            self.vad.reset()
            self._utterance = [frame]
            self._silence_ms = 0.0
            self._speech_run_ms = 0.0
            self._speech_total_ms = 0.0
            self._energy_total_ms = 0.0
            self._blips = 0
            self._heard_speech = False
            self._listen_since = time.monotonic()
            self._park_head = True  # this listen opened with a beep
            self._stream_begin()
            return

        if self._state in (State.LISTEN, State.HOLD):
            if (
                self._park_release is not None
                and self._followup
                and not self._heard_speech
                and not self._park_busy()
            ):
                self._release_park()
                return
            armed = (
                time.monotonic() - self._listen_since
                >= self.settings.post_wake_arm_ms / 1000.0
            )
            # Before arm: Silero only (skip energy — wake-word echo is loud).
            # After speech latched: VAD-only so room noise cannot prolong the turn.
            allow_energy = armed and not self._heard_speech
            speech = self._is_speech_frame(frame, allow_energy=allow_energy, latched=self._heard_speech)
            if not armed:
                # Still fill VAD meters, but never latch speech on the wake tail.
                speech = False
            self._utterance.append(frame)
            self._stream_feed(frame)
            utterance_ms = len(self._utterance) * frame_ms

            if speech:
                self._speech_run_ms += frame_ms
                self._silence_ms = 0.0
                if (
                    not self._heard_speech
                    and self._speech_run_ms >= self.settings.speech_start_ms
                ):
                    self._heard_speech = True
                    logger.info(
                        "speech start after %.0f ms listen",
                        utterance_ms,
                    )
                if self._heard_speech:
                    self._speech_total_ms += frame_ms
                    level = getattr(self, "level", None)
                    if level is not None and self._vad_prob >= self.settings.vad_threshold:
                        level.observe_speech(frame)
                    self._set_state(State.LISTEN)
            elif self._heard_speech:
                self._speech_run_ms = 0.0
                self._silence_ms += frame_ms
                self._set_state(State.HOLD)
            else:
                self._speech_run_ms = 0.0
                self._silence_ms = 0.0
                self._set_state(State.LISTEN)
            if self._heard_speech and self._last_peak >= self.settings.energy_speech_db:
                self._energy_total_ms = getattr(self, "_energy_total_ms", 0.0) + frame_ms

            if (
                self._heard_speech
                and self._silence_ms >= self._silence_end_ms()
                and self._is_blip()
            ):
                # A cough, a click, the beep's echo — then a full pause. Not a
                # turn yet: un-latch and keep listening (the audio is kept, so
                # a quiet start the VAD missed still reaches the ASR).
                logger.info(
                    "speech blip (%.0f ms voice, %.0f ms loud) then silence — still listening",
                    self._speech_total_ms,
                    getattr(self, "_energy_total_ms", 0.0),
                )
                self._heard_speech = False
                self._speech_total_ms = 0.0
                self._energy_total_ms = 0.0
                self._silence_ms = 0.0
                self._blips = getattr(self, "_blips", 0) + 1
                self._set_state(State.LISTEN)

            if not self._heard_speech and utterance_ms >= self._listen_wait_ms:
                if getattr(self, "_blips", 0) and not self._parked_listen():
                    # Only blips in the whole window: let the ASR judge what
                    # they were instead of throwing the audio away.
                    self._end_info = self._end_note("window", utterance_ms)
                    logger.info("listen window over after %d blip(s) — transcribing it", self._blips)
                    self._blip_turn = True
                    self._begin_transcribe()
                    return
                if self._followup and self._park_busy():
                    return  # parked chunks still transcribing: the pause counts once they land
                if self._followup:
                    self._on_followup_timeout()
                    return
                logger.info("no speech after wake — back to idle")
                self._harvest_resolve("false_wake", reason="no_speech")
                if self.debug is not None:
                    audio = self._utt_audio_16k()
                    self.debug.save(
                        "empty_utt",
                        audio,
                        meta=(
                            f"reason=no_speech_wait vad={self._vad_prob:.3f} "
                            f"peak_db={self._last_peak:.1f} "
                            f"overruns={self.capture.overruns}"
                        ),
                    )
                    self.debug.save(
                        "empty_preroll",
                        meta=f"reason=no_speech_wait score_at_wake see wake_*.wav",
                    )
                self._emit_event(
                    {
                        "type": "event",
                        "name": "transcript",
                        "text": "",
                        "duration_ms": 0,
                        "infer_ms": 0,
                        "rtf": 0,
                        "reason": "no_speech",
                    }
                )
                self._return_to_idle()
                return

            # A latched turn always ends on a pause (blips were un-latched
            # above): nothing waits for the length cap because a counter fell short.
            can_end = self._heard_speech and self._silence_ms >= self._silence_end_ms()
            if can_end or utterance_ms >= self._max_utterance_ms():
                self._end_info = self._end_note("silence" if can_end else "cap", utterance_ms)
                logger.info(
                    "turn end: %s after %.1f s (voice %.0f ms, loud %.0f ms, vad gain %+.1f dB)",
                    self._end_info["end"],
                    utterance_ms / 1000.0,
                    self._speech_total_ms,
                    getattr(self, "_energy_total_ms", 0.0),
                    self._end_info.get("gain_db", 0.0),
                )
                if self._parked_listen():
                    self._park_chunk()
                elif self._overflow or (not can_end and self._heard_speech):
                    # Still talking at the cap: never cut them off, chunk it.
                    self._overflow_chunk(final=can_end)
                else:
                    self._begin_transcribe()
            return

        self._wake_score = 0.0

    def _score_barge_in(self, frame: np.ndarray) -> None:
        """While PAWN speaks (echo-cancelled), listen for the wake word."""
        now = time.monotonic()
        if self._barge.is_set():
            self._wake_score = 0.0
            return
        if self._speak_since is None:
            # Fresh reply: wake features still hold pre-turn audio (often the
            # wake word itself) — flush them before scoring.
            self._speak_since = now
            self._barge_hits = 0
            self._barge_peak = 0.0
            self.wake.reset()
        score = self.wake.score(frame)
        if now - self._speak_since >= self.settings.barge_in_arm_ms / 1000.0:
            self._barge_peak = max(getattr(self, "_barge_peak", 0.0), score)
        armed = now - self._speak_since >= self.settings.barge_in_arm_ms / 1000.0
        self._wake_score = score if armed else 0.0
        if not armed:
            return
        if score >= self.settings.barge_threshold:
            self._barge_hits += 1
        else:
            self._barge_hits = 0
        if self._barge_hits >= max(1, int(self.settings.barge_in_frames)):
            self._on_barge_in(score)

    def _end_barge_window(self) -> None:
        """Reply over: log how close the room came to a barge-in (tuning aid)."""
        if getattr(self, "_speak_since", None) is not None:
            logger.info(
                "reply window %.1f s: peak wake score %.3f (barge threshold %.2f)",
                time.monotonic() - self._speak_since,
                getattr(self, "_barge_peak", 0.0),
                self.settings.barge_threshold,
            )
        self._speak_since = None

    def _on_barge_in(self, score: float) -> None:
        """Audio thread: cut PAWN off; the worker re-opens the mic when it unwinds."""
        logger.info("barge-in score=%.3f — stopping reply", score)
        self._barge.set()
        self._barge_hits = 0
        if self.debug is not None:
            self.debug.save(
                f"barge_{score:.2f}",
                meta=f"wake_score={score:.3f} threshold={self.settings.barge_threshold}",
            )
        self._emit_event({"type": "event", "name": "barge_in", "score": round(score, 3)})
        harvest = self._harvest()
        if harvest is not None:
            harvest.on_barge(score)

    # ------------------------------------------------------------ streaming ASR

    def _stream_begin(self) -> None:
        self._streaming = False
        if self.stream_asr is None or self._parked_listen():
            return  # parked chunks decode in the background, no partials
        try:
            self.stream_asr.begin()
        except Exception as exc:  # noqa: BLE001
            logger.warning("streaming ASR unavailable, using Whisper: %s", exc)
            return
        self._streaming = True
        self._stream_skip = int(self.settings.head_trim_ms / self.settings.frame_ms)

    def _stream_feed(self, frame: np.ndarray) -> None:
        if not getattr(self, "_streaming", False) or self.stream_asr is None:
            return
        if self._stream_skip > 0:  # wake-beep leakage: never let it decode
            self._stream_skip -= 1
            return
        try:
            partial = self.stream_asr.feed(frame)
        except Exception:  # noqa: BLE001
            logger.exception("streaming ASR feed failed — Whisper for this turn")
            self._stream_cancel()
            return
        if partial is not None:
            self._emit_event({"type": "event", "name": "partial", "text": partial})

    def _stream_cancel(self) -> None:
        if getattr(self, "_streaming", False) and self.stream_asr is not None:
            self.stream_asr.cancel()
        self._streaming = False

    def _is_blip(self) -> bool:
        """Too little to be a turn: under min_speech_ms of voice *and* of loud frames."""
        floor = float(self.settings.min_speech_ms)
        return (
            self._speech_total_ms < floor
            and float(getattr(self, "_energy_total_ms", 0.0)) < floor
        )

    def _end_note(self, why: str, utterance_ms: float) -> dict[str, Any]:
        """Why this listen ended, for the log and the turn journal."""
        level = getattr(self, "level", None)
        return {
            "end": why,
            "listen_ms": round(utterance_ms),
            "voice_ms": round(self._speech_total_ms),
            "loud_ms": round(float(getattr(self, "_energy_total_ms", 0.0))),
            "blips": int(getattr(self, "_blips", 0)),
            "gain_db": level.gain_db if level is not None else 0.0,
        }

    def _silence_end_ms(self) -> float:
        if getattr(self, "_streaming", False) and self.stream_asr is not None:
            override = self.stream_asr.cfg.silence_end_ms
            if override:
                base = float(override)
            else:
                base = float(self.settings.silence_end_ms)
        else:
            base = float(self.settings.silence_end_ms)
        if self._long_turn():
            return max(base, float(self.settings.silence_end_long_ms))
        return base

    def _transcribe(self, audio: np.ndarray, streamed: bool) -> tuple[Any, str]:
        """Final transcript: the stream's result, else Whisper on the same audio."""
        if streamed and self.stream_asr is not None:
            try:
                result = self.stream_asr.finish()
            except Exception:  # noqa: BLE001
                logger.exception("streaming ASR finish failed")
                result = None
            if result is not None and not self._stream_final_ok():
                # The streaming model knows one language: with several allowed,
                # its text is only a HUD preview and Whisper decodes the turn.
                result = None
            elif result is not None and (result.text or not self.stream_asr.cfg.fallback_whisper):
                return result, "zipformer"
            else:
                logger.info("streaming result empty — Whisper fallback")
        if getattr(self.settings, "asr_normalize", False):
            audio = normalize_peak(audio, float(self.settings.vad_normalize_max_gain_db))
        return self.asr.transcribe(audio, sample_rate=self.settings.sample_rate), "whisper"

    def _stream_final_ok(self) -> bool:
        tracker = getattr(self, "language", None)
        if tracker is None or not tracker.multilingual:
            return True
        return tracker.mode == tracker.cfg.default  # locked to the default language

    def _maybe_dump_near_miss(self) -> None:
        if self.debug is None:
            return
        thr = self.settings.debug_wake_score_dump
        if self._wake_score < thr:
            return
        now = time.monotonic()
        if now - self._last_near_miss_dump < 2.0:
            return
        self._last_near_miss_dump = now
        self.debug.save(
            f"near_miss_{self._wake_score:.2f}",
            meta=(
                f"wake_score={self._wake_score:.3f} "
                f"threshold={self.settings.wake_threshold}"
            ),
        )

    def _on_wake(self) -> None:
        logger.info("wake detected score=%.3f", self._wake_score)
        level = getattr(self, "level", None)
        if level is not None:
            level.on_wake()
            if level.gain_db:
                logger.info("voice level %.3f → vad gain %+.1f dB", level.speech_peak or 0.0, level.gain_db)
        harvest = self._harvest()
        if harvest is not None:
            harvest.on_wake(self._wake_score)
        if self.debug is not None:
            self.debug.save(
                f"wake_{self._wake_score:.2f}",
                meta=(
                    f"wake_score={self._wake_score:.3f} "
                    f"threshold={self.settings.wake_threshold} "
                    f"device={self.capture.device_info.name}"
                ),
            )
        self._set_state(State.AWAKE)
        self._emit_event({"type": "event", "name": "beep"})
        self._cue()
        self.wake.reset()
        self._utterance = []
        self._silence_ms = 0.0
        self._speech_run_ms = 0.0
        self._speech_total_ms = 0.0
        self._heard_speech = False
        self._vad_prob = 0.0
        # Drop wake-word audio still sitting in the convert queue so it cannot
        # latch "heard speech" and burn the silence budget before you talk.
        self.capture.drain()
        self.capture.start_utt_record()
        self._prefetch_models()

    def _prefetch_models(self) -> None:
        """Load LLM (+ prompt prefix) and voice while the user is still talking."""
        jobs = []
        stream_asr = getattr(self, "stream_asr", None)
        if stream_asr is not None and not stream_asr.resident:
            jobs.append(stream_asr.load)
        if self.llm is not None and not self.llm.resident:
            jobs.append(self.llm.warmup)
        if self.tts is not None and not self.tts.resident:
            jobs.append(self.tts.load)
        remote = getattr(self, "remote", None)
        if remote is not None:
            parts: list[str] = []
            for model in (getattr(self, "asr", None), self.llm, self.tts):
                fn = getattr(model, "remote_parts", None)
                if fn is not None:
                    parts += fn()
            remote.warm_async(parts)
        if not jobs:
            return

        def _run() -> None:
            for job in jobs:
                try:
                    job()
                except Exception:  # noqa: BLE001
                    logger.exception("model prefetch failed")

        threading.Thread(target=_run, name="pawn-prefetch", daemon=True).start()

    def _begin_transcribe(self) -> None:
        streamed = bool(getattr(self, "_streaming", False))
        # A window of blips is judged like a follow-up: noise words are dropped.
        followup = bool(getattr(self, "_followup", False)) or bool(getattr(self, "_blip_turn", False))
        end_info = getattr(self, "_end_info", None)
        self._streaming = False  # the worker owns the stream from here
        audio = self._utt_audio_16k()
        self._utterance = []
        self._silence_ms = 0.0
        self._set_state(State.BUSY)

        trim = int(
            self.settings.sample_rate * (self._silence_end_ms() / 1000.0) * 0.5
        )
        if trim > 0 and audio.size > trim:
            audio = audio[:-trim]

        # Head: wake-beep leakage from speaker to mic.
        head = int(self.settings.sample_rate * self.settings.head_trim_ms / 1000.0)
        min_keep = int(self.settings.sample_rate * 0.3)
        if head > 0 and audio.size > head + min_keep:
            audio = audio[head:]

        dur_s = audio.size / float(self.settings.sample_rate) if audio.size else 0.0
        if self.debug is not None:
            self.debug.save(
                "utt",
                audio,
                meta=(
                    f"samples={audio.size} dur_s={dur_s:.2f} "
                    f"peak={float(np.max(np.abs(audio))) if audio.size else 0:.3f} "
                    f"overruns={self.capture.overruns} "
                    f"stream_rate={self.capture.device_info.stream_rate}"
                ),
            )

        def _worker() -> None:
            try:
                if audio.size < self.settings.sample_rate * 0.15:
                    if streamed and self.stream_asr is not None:
                        self.stream_asr.cancel()
                    self._emit_event(
                        {
                            "type": "event",
                            "name": "transcript",
                            "text": "",
                            "duration_ms": 0,
                            "infer_ms": 0,
                            "rtf": 0,
                            "reason": "too_short",
                        }
                    )
                    self._harvest_resolve("false_wake", reason="too_short")
                else:
                    result, engine = self._transcribe(audio, streamed)
                    lang = self._turn_language(result) if result.text else self._lang()
                    self._emit_event(
                        {
                            "type": "event",
                            "name": "transcript",
                            "text": result.text,
                            "duration_ms": round(result.duration_ms, 1),
                            "infer_ms": round(result.infer_ms, 1),
                            "rtf": round(result.rtf, 3),
                            "engine": engine,
                            "language": lang,
                            "detected": getattr(result, "language", None),
                            "language_prob": round(float(getattr(result, "language_prob", 0.0) or 0.0), 3),
                            **({"end": end_info} if end_info else {}),
                        }
                    )
                    noise_reason = (
                        followup_noise_reason(result, float(getattr(self.settings, "followup_min_lang_mass", 0.0) or 0.0))
                        if result.text and followup
                        else None
                    )
                    if noise_reason is not None:
                        logger.info("follow-up noise %r (%s) — still listening", result.text, noise_reason)
                        self._followup_noise = True
                        self._journal_end(f"dropped as noise ({noise_reason})")
                        self._harvest_resolve("false_wake", reason="followup_noise")
                    elif result.text:
                        intent = self._run_command(result.text)
                        label = "unsure" if intent == "unknown" else "confirmed"
                        self._harvest_resolve(label, text=result.text, intent=intent)
                    else:
                        self._journal_end("empty transcript")
                        self._harvest_resolve("false_wake", reason="empty_transcript")
            except Exception as exc:  # noqa: BLE001
                logger.exception("ASR failed")
                self._emit_event(
                    {"type": "event", "name": "fault", "message": f"ASR: {exc}"}
                )
            finally:
                self._after_turn()

        self._clear_barge()  # a late barge from the previous reply must not mute this one
        self._typed_turn = False
        self._asr_thread = threading.Thread(
            target=_worker, name="pawn-asr", daemon=True
        )
        self._asr_thread.start()

    # ------------------------------------------------------------------ point 2

    def _run_command(self, text: str) -> Optional[str]:
        """THINK → intent → SPEAK reply. Runs on the ASR worker thread."""
        if self.router is None:
            return None
        self._set_state(State.THINK)
        if self.listen.mode == "take" and not self._typed_turn:
            result = self.router.handle_take(text)
        else:
            result = self.router.handle(text)
        self._emit_event(result.as_event())
        if result.source == "floor":
            self._say_sentences(result.reply)
            return "floor"
        if result.source == "ask":
            # The router's question: said as written, never reworded.
            self._say_sentences(result.reply)
            return result.intent
        self._reply(result.intent, text, result.reply)
        return result.intent

    def _reply(self, intent: str, user_text: str, canonical: str, *, kind: str = "reply") -> None:
        """Speak ``canonical``, reworded by the LLM when phrasing applies.

        Sentences are synthesized and played as they arrive while the model
        keeps generating; if no valid first sentence comes in time, the
        canonical text is spoken instead.
        """
        lang = self._lang()
        if (
            self.phraser is None or not canonical or not self.listen.may_speak
            or not self.phraser.applies(intent)
        ):
            # Sentence by sentence: a long answer (pawn's, via an opener)
            # starts playing after its first sentence is synthesized.
            self._say_sentences(canonical, kind=kind, lang=_text_lang(canonical, lang))
            return
        self._set_state(State.SPEAK)
        stats = PhraseStats()
        spoken: list[str] = []
        try:
            for sentence in self.phraser.sentences(intent, user_text, canonical, stats, lang=lang):
                if self._barged():
                    stats.reason = "barge-in"
                    break
                spoken.append(sentence)
                self._say(
                    sentence,
                    kind=kind,
                    full=" ".join(spoken),
                    seq=len(spoken) - 1,
                    phrased=True,
                    first_ms=round(stats.first_ms, 1),
                )
        except PhraseFailed as exc:
            stats.reason = str(exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("reply phrasing failed")
            stats.reason = f"error: {exc}"
        if self._barged():
            return
        if not spoken:
            logger.info("phrasing fell back to canonical (%s)", stats.reason)
            self._say(canonical, kind=kind, phrased=False, lang=_text_lang(canonical, lang))
        else:
            logger.info(
                "phrased %r → %r (first %.0f ms, total %.0f ms%s)",
                canonical, " ".join(spoken), stats.first_ms, stats.gen_ms,
                f", {stats.reason}" if stats.reason else "",
            )

    def _say(
        self,
        text: str,
        *,
        kind: str = "reply",
        full: Optional[str] = None,
        seq: int = 0,
        lang: Optional[str] = None,
        **extra: Any,
    ) -> None:
        """Synthesize + play ``text``; the event carries ``full`` (reply so far).

        ``lang`` picks the voice (default: the turn's language)."""
        if not text or self._barged():
            return
        self._set_state(State.SPEAK)
        payload = {
            "type": "event",
            "name": "reply",
            "kind": kind,
            "text": full if full is not None else text,
            "seq": seq,
            "tts_ms": 0.0,
            **extra,
        }
        if self.tts is None or not self.listen.may_speak:
            payload["silent"] = not self.listen.may_speak
            self._emit_event(payload)
            return
        try:
            speech = self.tts.synthesize(text, lang or self._lang())
            payload["tts_ms"] = round(speech.synth_ms, 1)
            silent = not self.listen.may_speak  # a take started meanwhile
            if silent:
                payload["silent"] = True
            self._emit_event(payload)
            if silent or self._barged():
                return
            play_pcm(
                speech.pcm,
                speech.sample_rate,
                block=True,
                stop=getattr(self, "_barge", None),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("TTS failed")
            self._emit_event(payload)
            self._emit_event({"type": "event", "name": "fault", "message": f"TTS: {exc}"})

    def _say_sentences(self, text: str, *, kind: str = "reply", lang: Optional[str] = None) -> None:
        """Speak a remote (already concise) answer one sentence at a time."""
        parts = [p for p in _SENTENCE_SPLIT.split((text or "").strip()) if p.strip()]
        spoken: list[str] = []
        for part in parts:
            if self._barged():
                break
            spoken.append(part.strip())
            self._say(part.strip(), kind=kind, full=" ".join(spoken), seq=len(spoken) - 1, lang=lang)

    # ------------------------------------------------------------ conversation

    def _long_turn(self) -> bool:
        """Someone is talking (conversation, or past long_speech_ms), not issuing a command."""
        if float(getattr(self, "_speech_total_ms", 0.0)) >= self.settings.long_speech_ms:
            return True
        return self._floor_active()

    def _max_utterance_ms(self) -> float:
        base = float(self.settings.max_utterance_ms)
        if self._long_turn():
            return max(base, float(self.settings.max_utterance_long_ms))
        return base

    # ------------------------------------------------------------------ parking

    def _parking_active(self) -> bool:
        router = getattr(self, "router", None)
        owner = router.floor_owner() if router is not None else None
        if owner is None:
            return False
        try:
            return bool(owner.parking(self.ctx))
        except Exception:  # noqa: BLE001
            logger.exception("%s.parking failed", owner.name)
            return False

    def _parked_listen(self) -> bool:
        """This follow-up listen parks its speech (or finishes parking it)."""
        if not self._followup:
            return False
        return self._park_release is not None or self._parking_active()

    def _park_busy(self) -> bool:
        return self._park_pending > 0

    def _park_chunk(self, sink: Optional[list[str]] = None) -> None:
        """Audio thread: cut this chunk off, queue its ASR, keep listening.

        ``sink``: an overflow turn's text list (the chunk's text is appended
        there) instead of the floor holder's ``on_parked``.
        """
        sr = self.settings.sample_rate
        native, rate = self.capture.cut_utt_record()
        if native.size > 0:
            audio = resample_mono(native, rate, sr)
        elif self._utterance:
            audio = np.concatenate(self._utterance)
        else:
            audio = np.zeros(0, dtype=np.float32)
        # Tail: half the trailing silence (the rest pads the last word).
        trim = int(sr * (self._silence_ms / 1000.0) * 0.5)
        if trim > 0 and audio.size > trim:
            audio = audio[:-trim]
        # Head: only the first chunk after the follow-up beep carries it.
        if self._park_head:
            head = int(sr * self.settings.head_trim_ms / 1000.0)
            if head > 0 and audio.size > head + int(sr * 0.3):
                audio = audio[head:]
        self._park_head = False
        if self.debug is not None:
            self.debug.save("park", audio, meta=f"samples={audio.size} dur_s={audio.size / float(sr):.2f}")

        # Next chunk starts right here: no drain, no beep, VAD state kept.
        self._utterance = []
        self._silence_ms = 0.0
        self._speech_run_ms = 0.0
        self._speech_total_ms = 0.0
        self._energy_total_ms = 0.0
        self._blips = 0
        self._heard_speech = False
        self._listen_since = time.monotonic() - self.settings.post_wake_arm_ms / 1000.0
        self._listen_wait_ms = max(1000.0, float(self.ctx.floor_listen_ms))
        self._followup_deadline = time.monotonic() + self._listen_wait_ms / 1000.0
        self._set_state(State.LISTEN)

        if audio.size < sr * 0.15:
            return
        if self._park_queue is None:
            self._park_queue = queue.Queue()
        if self._park_thread is None or not self._park_thread.is_alive():
            self._park_thread = threading.Thread(target=self._park_worker, name="pawn-park", daemon=True)
            self._park_thread.start()
        with self._lock:
            self._park_pending += 1
        self._park_queue.put((audio, sink))

    def _park_worker(self) -> None:
        assert self._park_queue is not None
        while True:
            item = self._park_queue.get()
            if item is None:
                return
            audio, sink = item
            try:
                if sink is not None:
                    self._overflow_transcribe(audio, sink)
                else:
                    self._park_transcribe(audio)
            except Exception as exc:  # noqa: BLE001
                logger.exception("parked chunk failed")
                self._emit_event({"type": "event", "name": "fault", "message": f"ASR: {exc}"})
            finally:
                with self._lock:
                    self._park_pending -= 1

    def _park_transcribe(self, audio: np.ndarray) -> None:
        """Park worker: one chunk → text → the floor holder's ``on_parked``."""
        result, engine = self._transcribe(audio, False)
        text = (result.text or "").strip()
        lang = self._turn_language(result) if text else self._lang()
        self._emit_event(
            {
                "type": "event",
                "name": "transcript",
                "text": text,
                "duration_ms": round(result.duration_ms, 1),
                "infer_ms": round(result.infer_ms, 1),
                "rtf": round(result.rtf, 3),
                "engine": engine,
                "language": lang,
                "parked": True,
            }
        )
        if not text:
            return
        min_mass = float(getattr(self.settings, "followup_min_lang_mass", 0.0) or 0.0)
        reason = followup_noise_reason(result, min_mass)
        if reason is not None:
            logger.info("parked noise %r (%s) — dropped", text, reason)
            if self.journal is not None:
                self.journal.note("park-noise", heard=text, why=reason)
            return
        router = getattr(self, "router", None)
        owner = router.floor_owner() if router is not None else None
        if owner is None:
            logger.info("parked chunk with nobody on the floor — dropped: %r", text)
            if self.journal is not None:
                self.journal.note("park-dropped", heard=text, why="no floor")
            return
        release = owner.on_parked(text, self.ctx)
        if release is not None and self._followup:
            self._park_release = release

    def _overflow_chunk(self, *, final: bool) -> None:
        """Audio thread: one more piece of an over-long utterance."""
        if not self._overflow:
            self._overflow = True
            self._overflow_since = time.monotonic()
            self._overflow_texts = []
            logger.info("utterance past %.0f s and still talking — continuing in chunks", self._max_utterance_ms() / 1000.0)
        if time.monotonic() - self._overflow_since >= MAX_OVERFLOW_S:
            final = True
        sink = self._overflow_texts
        assert sink is not None
        silence = self._silence_ms
        self._park_chunk(sink)
        if not final:
            # Mid-sentence: the turn goes on, and the next pause ends it — a
            # pause the cut fell into keeps counting across it.
            self._heard_speech = True
            self._speech_total_ms = float(self.settings.long_speech_ms)
            self._silence_ms = silence
            return
        self._finish_overflow(sink)

    def _overflow_transcribe(self, audio: np.ndarray, sink: list[str]) -> None:
        result, _engine = self._transcribe(audio, False)
        text = (result.text or "").strip()
        if text:
            self._turn_language(result)
            sink.append(text)
            self._emit_event({"type": "event", "name": "partial", "text": " ".join(sink)})

    def _finish_overflow(self, sink: list[str]) -> None:
        """Audio thread: the long utterance ended; one turn once all chunks land."""
        self.capture.stop_utt_record()
        self._overflow = False
        self._overflow_texts = None
        self._utterance = []
        self._silence_ms = 0.0
        self._set_state(State.BUSY)

        def _worker() -> None:
            try:
                while self._park_busy() and not self._stop.is_set():
                    time.sleep(0.02)
                text = " ".join(sink).strip()
                logger.info("long utterance: %d chunks, %d chars", len(sink), len(text))
                self._emit_event(
                    {"type": "event", "name": "transcript", "text": text, "chunks": len(sink), "reason": "overflow"}
                )
                if not text:
                    return
                # The router's length gate makes it content (an opener at its
                # start opens the conversation with all of it).
                self._run_command(text)
            except Exception as exc:  # noqa: BLE001
                logger.exception("long utterance turn failed")
                self._emit_event({"type": "event", "name": "fault", "message": str(exc)})
            finally:
                self._after_turn()

        self._clear_barge()
        self._typed_turn = False
        self._asr_thread = threading.Thread(target=_worker, name="pawn-long-turn", daemon=True)
        self._asr_thread.start()

    def _release_park(self) -> None:
        """Audio thread: parking is over, route the held text as one turn."""
        text, self._park_release = self._park_release or "", None
        self.capture.stop_utt_record()
        self._utterance = []
        self._silence_ms = 0.0
        self._set_state(State.BUSY)
        logger.info("parking released: %d chars as one turn", len(text))
        journal = getattr(self, "journal", None)
        if journal is not None:
            journal.begin("listen-release", text)

        def _worker() -> None:
            try:
                if text.strip():
                    router = self.router
                    if router is not None:
                        # Straight to the floor holder: it collected this text.
                        self._set_state(State.THINK)
                        result = router.handle_floor(text)
                        self._emit_event(result.as_event())
                        self._say_sentences(result.reply)
            except Exception as exc:  # noqa: BLE001
                logger.exception("parked turn failed")
                self._emit_event({"type": "event", "name": "fault", "message": str(exc)})
            finally:
                self._after_turn()

        self._clear_barge()
        self._typed_turn = False
        self._asr_thread = threading.Thread(target=_worker, name="pawn-park-turn", daemon=True)
        self._asr_thread.start()

    def _floor_active(self) -> bool:
        router = getattr(self, "router", None)
        return bool(router is not None and router.floor_owner() is not None)

    def _awaiting_answer(self) -> bool:
        """The router asked a question: the next sentence is its answer."""
        return bool(self.router is not None and self.router.awaiting_answer())

    def _journal_end(self, how: str) -> None:
        journal = getattr(self, "journal", None)
        if journal is not None:
            journal.end_turn(how)

    def journal_state(self) -> dict[str, Any]:
        """Conversation state for the turn journal: who holds the floor, listen mode."""
        ctx = getattr(self, "ctx", None)
        out: dict[str, Any] = {}
        if ctx is not None and ctx.floor:
            out["floor"] = ctx.floor
            if self._parking_active():
                out["parking"] = True
        return out

    def _after_turn(self) -> None:
        """End of a spoken turn: keep the mic open while a command holds the floor."""
        journal = getattr(self, "journal", None)
        if journal is not None:
            journal.end_turn()
        typed, self._typed_turn = self._typed_turn, False
        noise, self._followup_noise = self._followup_noise, False
        if self._hush:
            # HUD stop: no beep, no re-listen, and the conversation is over.
            self._hush = False
            self._clear_barge()
            ctx = getattr(self, "ctx", None)
            if ctx is not None and ctx.floor is not None:
                logger.info("stop speaking: %s releases the floor", ctx.floor)
                ctx.floor = None
            self._return_to_idle()
            return
        if self.listen.mode != "live" and not typed:
            # A recording runs: one command per wake word, no open conversation.
            self._clear_barge()
            self.ctx.floor = None
            self._return_to_idle()
            return
        if typed and not self._barged():
            # Typed in the dock: the mic never opens by itself.
            self._return_to_idle()
            return
        if self._barged() and not self._stop.is_set():
            self._barge.clear()
            self._barge_listen()
            return
        if not (self._floor_active() or self._awaiting_answer()) or self._stop.is_set():
            self._return_to_idle()
            return
        if noise:
            # Noise in the follow-up window: keep listening for what is left of it.
            left_ms = (self._followup_deadline - time.monotonic()) * 1000.0
            if left_ms < 1000.0:
                self._on_followup_timeout()
                return
            self._follow_up_listen(wait_ms=left_ms, beep=False)
            return
        cap = int(getattr(getattr(self, "settings", None), "max_followup_turns", 0) or 0)
        turns = int(getattr(self, "_followup_turns", 0)) + 1
        if cap > 0 and turns > cap:
            # Room noise can keep a conversation alive forever: make the user
            # say the wake word again.
            logger.info("conversation: %d follow-up turns without the wake word — back to idle", cap)
            self._on_followup_timeout()
            return
        self._followup_turns = turns
        self._follow_up_listen()

    def _follow_up_listen(self, *, wait_ms: Optional[float] = None, beep: bool = True) -> None:
        """Re-open the mic without the wake word (conversation mode)."""
        self._reset_turn(debounce_ms=0)
        self._followup = True
        if wait_ms is None:
            wait_ms = float(self.ctx.floor_listen_ms)
        self._listen_wait_ms = max(1000.0, wait_ms)
        self._followup_deadline = time.monotonic() + self._listen_wait_ms / 1000.0
        self._set_state(State.AWAKE)
        if beep:
            self._emit_event({"type": "event", "name": "beep", "kind": "followup"})
            self._cue(freq=1.25, ms=max(60, int(self.settings.beep_duration_ms * 0.6)), volume=0.6)
        self._wake_mute_until = time.monotonic() + (self.settings.beep_mute_ms / 1000.0)
        self.capture.drain()
        self.capture.start_utt_record()

    def _barge_listen(self) -> None:
        """After a barge-in: same as a fresh wake (beep, LISTEN), minus the score."""
        self._reset_turn(debounce_ms=0)
        if self._floor_active():
            # Mid-conversation: silence after the interruption hands the floor
            # holder its usual timeout instead of dropping to IDLE.
            self._followup = True
            self._listen_wait_ms = max(1000.0, float(self.ctx.floor_listen_ms))
            self._followup_deadline = time.monotonic() + self._listen_wait_ms / 1000.0
        self._set_state(State.AWAKE)
        self._emit_event({"type": "event", "name": "beep", "kind": "barge"})
        self._cue()
        self.capture.drain()
        self.capture.start_utt_record()
        self._prefetch_models()

    def _on_followup_timeout(self) -> None:
        """No reply in the follow-up window: let the floor holder decide."""
        owner = self.router.floor_owner() if self.router is not None else None
        logger.info("conversation follow-up timed out (owner=%s)", owner and owner.name)
        journal = getattr(self, "journal", None)
        if journal is not None:
            journal.note("followup-timeout", owner=owner and owner.name)
        if self.router is not None:
            self.router.drop_question()
        if owner is not None:
            try:
                owner.on_floor_timeout(self.ctx)
            except Exception:  # noqa: BLE001
                logger.exception("on_floor_timeout failed")
                self.ctx.floor = None
        self._return_to_idle()

    def _maybe_play_alert(self) -> None:
        """Speak a queued plugin alert only between turns, never over an active one."""
        if self._alerts.empty():
            return
        in_followup = (
            self._followup
            and self._state == State.LISTEN
            and not self._heard_speech
        )
        if self._state != State.IDLE and not in_followup:
            return
        if self._asr_thread is not None and self._asr_thread.is_alive():
            return
        if in_followup:
            self.capture.stop_utt_record()
        try:
            alert: Announcement = self._alerts.get_nowait()
        except queue.Empty:
            return
        self._set_state(State.SPEAK)

        if alert.lang:
            self.ctx.lang = alert.lang  # speak it in the language it was asked in

        def _alert() -> None:
            try:
                for _ in range(max(0, alert.beeps)):
                    if self._barged():
                        break
                    self._cue(freq=1.5, ms=180, block=True)
                self._reply(alert.intent, "", alert.text, kind="alert")
            finally:
                self._after_turn()

        self._clear_barge()
        self._typed_turn = False
        self._asr_thread = threading.Thread(target=_alert, name="pawn-alert", daemon=True)
        self._asr_thread.start()
