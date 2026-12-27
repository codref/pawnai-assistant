"""Every key of pawn-assistant.example.yaml, as the settings UI shows it.

``apply="live"`` only for settings the wake loop reads on each use (see
``pipeline/loop.py``); everything else needs a restart of ``serve``.
"""

from __future__ import annotations

from pawn_assistant.config import Settings

from .spec import Field as F
from .spec import Schema, Section

LANGS = ("it", "en", "fr", "de", "es", "pt", "nl")

# Recorder fields PAWN does not show: its own tray icon (the PAWN desktop app has one).
_RECORDER_SKIP = {"desktop.tray"}
_RECORDER_HELP = {
    "recording.output_dir": "Where chunks are written. Relative = next to this YAML file.",
    "api.token": "Bearer token for the loopback API (Obsidian plugin and other local clients). Empty = any local client.",
}
_RECORDER_EXTRA = {
    # The loopback API's address: owned by PAWN when it hosts the recorder.
    "api": (F("bind", "str", "127.0.0.1:8765", "Loopback API for local clients (the Obsidian plugin). Empty = off.", apply="next_session"),),
}


def recorder_sections() -> tuple[Section, ...]:
    """The recorder's own schema (pawnai_recorder) under ``recorder.*`` in PAWN's YAML."""
    from dataclasses import asdict

    from pawnai_recorder.server.config_schema import SCHEMA as RECORDER

    out = []
    for sec in RECORDER.sections:
        fields = []
        for f in sec.fields:
            path = f"{sec.path}.{f.key}"
            if path in _RECORDER_SKIP:
                continue
            spec = asdict(f)
            spec["help"] = _RECORDER_HELP.get(path, spec["help"])
            fields.append(F(**spec))
        fields.extend(_RECORDER_EXTRA.get(sec.path, ()))
        if fields:
            out.append(Section(f"recorder.{sec.path}", sec.title, tuple(fields), help=sec.help, group="Recorder"))
    return tuple(out)
_PROMPT = Settings.asr_initial_prompt
WHISPER = ("tiny", "base", "small", "medium", "large-v3")

SCHEMA = Schema(
    "assistant",
    (
        # ------------------------------------------------------------------ listening
        Section("audio", "Microphone", group="Listening", fields=(
            F("device", "device", None, "Input device from the list (index or name). Unset = auto: pulse → sysdefault → hw, skipping silent sources.", nullable=True, null_label="auto", widget="audio-device"),
            F("gain_percent", "float", None, "Mixer gain in % of its range on ALSA hw devices (the HUD knob drives the same control). Unset = leave the mixer alone.", nullable=True, null_label="unchanged", min=0, max=100, step=1, unit="%"),
            F("software_gain_db", "float", 0.0, "Software gain on non-ALSA devices.", min=-30, max=30, step=0.5, unit="dB"),
            F("gain_control", "str", "Capture", "ALSA mixer control the gain applies to.", advanced=True),
            F("sample_rate", "int", 16000, "Capture rate. The wake and VAD models expect 16 kHz.", min=8000, max=48000, unit="Hz", advanced=True),
            F("channels", "int", 1, "Capture channels.", min=1, max=2, advanced=True),
            F("frame_samples", "int", 1280, "openWakeWord frame size (80 ms at 16 kHz).", min=160, max=4800, advanced=True),
        )),
        Section("wake", "Wake word", group="Listening", fields=(
            F("model", "enum", "hey_jarvis", "Stock model or a path to a trained .onnx (wake-train project).", options=("hey_jarvis", "hey_mycroft", "alexa", "hey_rhasspy"), free=True, widget="path"),
            F("threshold", "float", 0.4, "Wake score that triggers PAWN. Watch the live score while you tune it.", apply="live", min=0.05, max=0.99, step=0.01, widget="wake-threshold"),
            F("stir_threshold", "float", 0.2, "HUD \"stirring\" band below the threshold.", apply="live", min=0, max=0.99, step=0.01),
            F("beep_mute_ms", "int", 600, "Ignore the wake word this long after the beep / after a turn.", apply="live", min=0, max=5000, step=50, unit="ms"),
            F("debounce_ms", "int", 1200, "Minimum gap between two wakes.", apply="live", min=0, max=10000, step=100, unit="ms"),
            F("harvest", "enum", "auto", "Keep each live wake's 2 s clip for wake-train review: auto = only with a wake-train model, or a folder path.", options=("auto", True, False), free=True),
            F("harvest_max", "int", 500, "Newest clips kept per label.", min=10, max=100000, advanced=True),
            F("auto_update", "bool", False, "Run pawn-server's published wake model and threshold (needs `device register`)."),
        )),
        Section("vad", "Voice activity", group="Listening", help="When an utterance starts and ends.", fields=(
            F("threshold", "float", 0.45, "Silero speech probability needed to start an utterance.", apply="live", min=0.05, max=0.95, step=0.01),
            F("neg_threshold", "float", 0.25, "Once you are talking, still speech down to this score (soft syllables are not a pause).", apply="live", min=0.05, max=0.95, step=0.01),
            F("normalize", "bool", True, "Give the VAD your voice at a normal level (quiet mics score low). Learned from the wake word."),
            F("normalize_max_gain_db", "float", 24.0, "Most gain the level normaliser may add (VAD and ASR).", min=0, max=40, step=1, unit="dB", advanced=True),
            F("energy_speech_db", "float", -28.0, "Peak level that can start an utterance when Silero is shy. Raise toward -25 on hot mics.", apply="live", min=-80, max=0, step=1, unit="dBFS"),
            F("silence_end_ms", "int", 900, "Trailing silence that ends your turn. 800–1000 feels calm.", apply="live", min=200, max=5000, step=50, unit="ms"),
            F("max_utterance_ms", "int", 10000, "Longest listen window.", apply="live", min=1000, max=60000, step=500, unit="ms"),
            F("long_speech_ms", "int", 2500, "Past this much speech (or in a conversation) you're talking, not commanding: the two settings below apply.", apply="live", min=500, max=20000, step=250, unit="ms"),
            F("silence_end_long_ms", "int", 1600, "Trailing silence that ends a long turn — room for a thinking pause.", apply="live", min=200, max=5000, step=50, unit="ms"),
            F("max_utterance_long_ms", "int", 30000, "Longest listen window for a long turn.", apply="live", min=1000, max=120000, step=1000, unit="ms"),
            F("speech_wait_ms", "int", 8000, "Give up if nothing is said after the wake.", apply="live", min=1000, max=30000, step=500, unit="ms"),
            F("speech_start_ms", "int", 240, "Speech needed before the start latches (filters the wake word's echo).", apply="live", min=0, max=2000, step=20, unit="ms"),
            F("min_speech_ms", "int", 400, "Less voice than this before a pause is a blip (cough, click): the mic keeps listening.", apply="live", min=0, max=5000, step=50, unit="ms"),
            F("post_wake_arm_ms", "int", 400, "After the beep, ignore the energy fallback this long.", apply="live", min=0, max=3000, step=50, unit="ms"),
            F("head_trim_ms", "int", 400, "Cut from the head of each utterance (beep leakage).", apply="live", min=0, max=2000, step=50, unit="ms"),
            F("max_followup_turns", "int", 6, "Conversation turns in a row without the wake word (stops noise loops). 0 = no cap.", apply="live", min=0, max=50, step=1),
            F("followup_min_lang_mass", "float", 0.5, "In a conversation, drop what doesn't sound like your languages (TV, noise). 0 = off.", apply="live", min=0, max=1, step=0.05),
        )),
        Section("barge_in", "Barge-in", group="Listening", help="Say the wake word while PAWN talks to cut it off.", fields=(
            F("enabled", "bool", True, "Allow cutting PAWN off."),
            F("threshold", "float", None, "Wake score needed while PAWN speaks. Unset = wake threshold + 0.1.", apply="live", nullable=True, null_label="wake + 0.1", min=0.05, max=0.99, step=0.01),
            F("frames", "int", 2, "Consecutive 80 ms frames over the threshold.", apply="live", min=1, max=10),
            F("arm_ms", "int", 300, "Ignore the first part of each reply.", apply="live", min=0, max=3000, step=50, unit="ms"),
            F("require_aec", "bool", True, "Off without echo cancellation (PAWN's own voice would reach the wake model)."),
        )),
        Section("listen", "Listen mode", group="Listening", help="What PAWN does while a recording runs. It never makes a sound into a recording it respects. The HUD mic chip overrides the listening part.", fields=(
            F("mute_while_recording", "enum", "commands", "commands: during a take the wake word works for recorder commands only, with replies on screen. manual: no wake word during takes. manual+ambient: nor during ambient captures. off: ignore recordings.", apply="live", options=("commands", "manual", "manual+ambient", "off")),
            F("take_threshold", "float", None, "Wake score needed during a take. Unset = wake threshold + 0.15.", apply="live", nullable=True, null_label="wake + 0.15", min=0.05, max=0.99, step=0.01),
        )),
        Section("aec", "Echo cancellation", group="Listening", help="PipeWire module-echo-cancel: PAWN hears the wake word over its own voice and the radio. Check with `pawn-assistant aec check`.", fields=(
            F("enabled", "bool", False, "Capture from the echo-cancelled source (audio.device is then ignored)."),
            F("method", "enum", "webrtc", "webrtc, or null for a passthrough A/B.", options=("webrtc", "null")),
            F("source_master", "str", None, "Mic source (default: the default mic).", nullable=True, null_label="default", advanced=True),
            F("sink_master", "str", None, "Output sink (default: the default sink).", nullable=True, null_label="default", advanced=True),
            F("aec_args", "str", None, "Extra module arguments.", nullable=True, null_label="none", advanced=True),
            F("keep_loaded", "bool", False, "Leave the module loaded when PAWN exits.", advanced=True),
        )),
        Section("beep", "Beep", group="Listening", fields=(
            F("freq_hz", "float", 880.0, "Tone.", apply="live", min=200, max=4000, step=10, unit="Hz"),
            F("duration_ms", "int", 120, "Length.", apply="live", min=20, max=1000, step=10, unit="ms"),
            F("volume", "float", 0.25, "Loudness.", apply="live", min=0, max=1, step=0.01),
        )),
        # ------------------------------------------------------------------ understanding
        Section("languages", "Languages", group="Understanding", help="Several languages: each utterance is assigned one of `allowed` and PAWN answers in it. Unset = one language (asr.language).", fields=(
            F("allowed", "list", [], "Languages PAWN understands and answers in; the first is the default. Empty = single language (asr.language / reply_language)."),
            F("detect_min_prob", "float", 0.6, "Confidence needed to switch away from the last turn's language.", min=0, max=1, step=0.05),
            F("floor_min_prob", "float", 0.85, "Same, during a conversation.", min=0, max=1, step=0.05, advanced=True),
            F("sticky_s", "float", 120, "How long the last turn's language stays the one to beat.", min=0, max=3600, step=10, unit="s", advanced=True),
            F("lock", "enum", "auto", "Startup mode: auto, or always use one language. The HUD chip changes it at runtime.", options=("auto", *LANGS), free=True),
            F("prompts", "map", {}, "ASR prompt per language (biases decoding toward your commands). Missing = built-in.", advanced=True),
            F("voices", "map", {}, "Piper voice per language, e.g. en: en_GB-alan-medium. Missing = built-in."),
            F("remote_voices", "map", {}, "Voice per language on pawn-server: Kokoro id (if_sara) or xtts:@Speaker / xtts:<cloned>. Missing = server default.", advanced=True),
            F("personas", "map", {}, "Phrasing persona per language. Missing = built-in.", advanced=True),
        )),
        Section("asr", "Speech recognition", group="Understanding", fields=(
            F("engine", "enum", "whisper", "whisper decodes after you stop; zipformer streams partials while you talk.", options=("whisper", "zipformer")),
            F("model", "enum", "small", "faster-whisper size. base/small are slower on CPU but much better on short Italian commands.", options=WHISPER, free=True),
            F("language", "enum", None, "Single language to transcribe (ignored when languages.allowed is set). Free auto-detection is messy on short commands.", options=LANGS, free=True, nullable=True, null_label="auto"),
            F("compute_type", "enum", "int8", "Quantization.", options=("int8", "int8_float32", "float32"), advanced=True),
            F("idle_unload_s", "float", 60.0, "Unload Whisper after idle. 0 = keep loaded.", min=0, max=86400, step=10, unit="s"),
            F("initial_prompt", "text", _PROMPT, "Biases decoding toward your commands. Empty = off."),
            F("normalize", "bool", True, "Peak-normalise each utterance before ASR (quiet mics).", apply="live"),
            F("vad_filter", "bool", True, "faster-whisper's own speech filter.", advanced=True),
        )),
        Section("asr.streaming", "Streaming ASR (zipformer)", group="Understanding", fields=(
            F("model_dir", "str", "~/.local/share/pawn-assistant/zipformer-it", "sherpa-onnx online transducer folder.", widget="path"),
            F("threads", "int", 2, "Decoder threads.", min=1, max=16),
            F("silence_end_ms", "int", 600, "Shorter end-of-speech wait: the transcript is already done.", min=200, max=5000, step=50, unit="ms"),
            F("fallback_whisper", "bool", True, "Empty streaming result → Whisper decodes the same audio."),
            F("hotwords_file", "str", None, "One command phrase per line (beam search).", nullable=True, null_label="none", widget="path", advanced=True),
            F("idle_unload_s", "float", 300, "Unload after idle. 0 = keep loaded.", min=0, max=86400, step=10, unit="s"),
        )),
        Section("brain", "Reply chain", group="Understanding", help="Who answers what no local command matched, in order. Local commands always run first and never reach the server.", fields=(
            F("command_max_words", "int", 12, "Only utterances up to this many words can be commands; longer ones always go to the conversation (a command phrase at their start, like 'facciamo una conversazione, …', opens it with the rest as the first message). 0 = no limit.", min=0, max=40),
            F("chain", "list", ["pawn", "local"], "pawn = pawn-server (memory, tools); local = a short offline answer from the intent LLM. An unreachable server is skipped for a minute. [] = local commands only."),
        )),
        Section("intent", "Intents", group="Understanding", help="Fast-path phrase match first; the local LLM only runs on a miss.", fields=(
            F("enabled", "bool", True, "Use the local intent LLM."),
            F("model", "enum", "qwen2.5-1.5b", "1.5b: ~1 GB, good Italian. 0.5b: ~0.4 GB, faster. Or a path to any instruct .gguf.", options=("qwen2.5-1.5b", "qwen2.5-0.5b"), free=True),
            F("threads", "int", 4, "llama.cpp threads: use physical cores.", min=1, max=32),
            F("idle_unload_s", "float", 300, "Unload after idle (the prompt cache survives). 0 = keep loaded.", min=0, max=86400, step=10, unit="s"),
            F("fastpath_ratio", "float", 0.85, "Phrase similarity needed to skip the LLM.", min=0.5, max=1, step=0.01),
            F("reply_language", "enum", "it", "Language of replies (single-language setups; with languages.allowed each turn answers in its own language).", options=("it", "en")),
        )),
        Section("phrase", "Reply phrasing", group="Understanding", help="The intent LLM rewords canned replies; numbers and dates are checked, failures fall back to the original.", fields=(
            F("enabled", "bool", True, "Reword replies (needs intents)."),
            F("persona", "text", "", "Persona for the rewording prompt. Empty = built-in dry HUD voice."),
            F("temperature", "float", 0.6, "Higher = more varied; the 1.5B model gets odd above ~0.7.", min=0, max=1.5, step=0.05),
            F("top_p", "float", 0.95, "Nucleus sampling.", min=0.1, max=1, step=0.01, advanced=True),
            F("max_tokens", "int", 60, "Reply length cap.", min=10, max=400, advanced=True),
            F("max_sentences", "int", 2, "Sentences kept.", min=1, max=6),
            F("first_sentence_timeout_s", "float", 2.5, "Wait for the first sentence before falling back.", min=0.5, max=20, step=0.5, unit="s"),
            F("intents", "list", "all", "Intents to reword: all, or a list (radio.* is never reworded).", options=("all",)),
        )),
        Section("backends", "Remote models", group="Understanding", help=(
            "Remote-first models on pawn-server, local as the fallback (like the Android app). "
            "While the server answers, Qwen / Piper / Whisper never load here. "
            "A failing server is skipped for a minute, then tried again. [local] = standalone device."
        ), fields=(
            F("llm", "list", ["remote", "local"], "Intent + phrasing order.", options=("remote", "local")),
            F("tts", "list", ["remote", "local"], "Voice order: Kokoro on pawn-server, Piper here.", options=("remote", "local")),
            F("asr", "list", ["remote", "local"], "Command transcription order (Zipformer streaming stays local).", options=("remote", "local")),
            F("models.intent", "str", "", "pawn-server model for intents — pick something small and fast (e.g. a light Gemma). Empty = server default.", widget="model-catalog"),
            F("models.phrase", "str", "", "pawn-server model for reply phrasing. Empty = same as intents.", widget="model-catalog"),
            F("models.asr", "enum", "", "Server ASR for commands: a Whisper size, or parakeet (best for mixed Italian/English). Empty = server default.", options=("", "tiny", "base", "small", "medium", "parakeet"), advanced=True),
            F("remote_voice", "str", "", "Kokoro voice id, or xtts:@Speaker for XTTS-v2 (better with mixed languages). Empty = server default.", advanced=True),
            F("server_url", "str", "", "Empty = the pawn plugin's server URL.", advanced=True),
            F("token", "secret", "", "Empty = the pawn plugin's token.", advanced=True),
            F("local_standby", "bool", True, "Load the local LLM in the background as soon as the server fails.", advanced=True),
            F("down_unreachable_s", "float", 60, "Skip an unreachable server for this long.", min=5, max=3600, step=5, unit="s", advanced=True),
            F("down_error_s", "float", 20, "Skip the server for this long after an error.", min=5, max=3600, step=5, unit="s", advanced=True),
            F("timeouts.connect_s", "float", 1.5, "Connect timeout for edge calls.", min=0.2, max=30, step=0.1, unit="s", advanced=True),
            F("timeouts.intent_s", "float", 4, "Intent parse budget before the local fallback.", min=0.5, max=60, step=0.5, unit="s", advanced=True),
            F("timeouts.phrase_first_token_s", "float", 2.5, "Wait for the first phrasing token.", min=0.5, max=60, step=0.5, unit="s", advanced=True),
            F("timeouts.asr_s", "float", 6, "Remote transcription budget.", min=0.5, max=60, step=0.5, unit="s", advanced=True),
            F("timeouts.tts_s", "float", 5, "Remote speech budget per sentence.", min=0.5, max=60, step=0.5, unit="s", advanced=True),
        )),
        # ------------------------------------------------------------------ speaking
        Section("tts", "Voice", group="Speaking", fields=(
            F("enabled", "bool", True, "Speak replies (Piper, local)."),
            F("voice", "str", "it_IT-paola-medium", "Piper voice id (downloaded on first use) or a .onnx path.", widget="voice"),
            F("length_scale", "float", 1.0, ">1 slower, <1 faster.", min=0.5, max=2, step=0.05),
            F("volume", "float", 1.0, "Loudness.", min=0, max=2, step=0.05),
            F("speaker_id", "int", None, "Multi-speaker voices only.", nullable=True, null_label="default", min=0, max=1000, advanced=True),
            F("idle_unload_s", "float", 300, "Unload after idle. 0 = keep loaded.", min=0, max=86400, step=10, unit="s"),
        )),
        # ------------------------------------------------------------------ commands
        Section("commands", "Command modules", group="Commands", help="HUD → MODULES toggles override `disabled` and are saved in the state file.", fields=(
            F("disabled", "list", [], "Modules off by default (core cannot be disabled).", widget="commands"),
            F("state_file", "str", None, "Runtime toggles and plugin state. Unset = ~/.local/state/pawn-assistant/commands.json.", nullable=True, null_label="default", widget="path", advanced=True),
        )),
        Section("commands.radio", "Web radio", group="Commands", fields=(
            F("presets", "map", {}, "Spoken name → TuneIn guide id (the s… id in a tunein.com URL), for stations search ranks badly."),
            F("default_station", "str", None, "Played by \"accendi la radio\" before any station was played.", nullable=True, null_label="none"),
            F("prefer", "list", [], "Rank search hits whose language/location contain one of these first."),
            F("volume", "int", 70, "mpv volume.", min=0, max=100),
            F("duck_volume", "int", 12, "Volume while PAWN listens, thinks or speaks.", min=0, max=100),
            F("duck_ramp_ms", "int", 300, "Ducking fade.", min=0, max=3000, step=50, unit="ms"),
        )),
        Section("commands.media", "Library playback", group="Commands", help="Plays Pawn library audio (narrated articles, collections, uploaded music) with mpv. Needs the device link.", fields=(
            F("volume", "int", 70, "mpv volume.", min=0, max=100),
            F("duck_volume", "int", 12, "Volume while PAWN listens, thinks or speaks.", min=0, max=100),
            F("duck_ramp_ms", "int", 300, "Ducking fade.", min=0, max=3000, step=50, unit="ms"),
            F("progress_interval_s", "int", 15, "How often the play position is saved on the server.", min=5, max=300, unit="s"),
            F("default_target", "str", "listen", "\"Riprendi\" with nothing loaded and nothing to resume: listen, music or unread."),
        )),
        Section("commands.pawn", "Pawn agent", group="Commands", help="\"Parliamo\" starts a conversation with the pawn agent on pawn-server.", fields=(
            F("server_url", "str", "", "pawn-server base URL."),
            F("token", "secret", "", "pawn-server api.token (Bearer)."),
            F("model", "str", "", label="conversation model", help="pawn-server model for conversations, like the model picker in the pawn chat UI. Empty = the server's voice model (devices.voice_model, else its background model). The server ignores it when devices.allow_device_model is off.", widget="model-catalog"),
            F("unlock_code", "secret", "", "Keypad code for full agent access (\"sblocca le sessioni\")."),
            F("unlock_max_minutes", "int", 15, "Full access lasts this long (ending the conversation keeps it; \"blocca\" or a new topic ends it).", min=1, max=480, unit="min"),
            F("lockout_s", "int", 60, "Keypad disabled after 3 wrong codes.", min=0, max=3600, unit="s"),
            F("timeout_s", "int", 90, "Per agent turn.", min=5, max=600, unit="s"),
            F("listen_s", "int", 45, "After each reply the mic stays open this long, no wake word needed.", min=3, max=600, unit="s"),
            F("listen_pause_s", "int", 4, "\"Ti racconto una cosa\": pawn only listens; after this much silence it asks \"È tutto?\".", min=1, max=60, unit="s"),
            F("conversation_idle_minutes", "int", 10, "Then the conversation pauses: the next wake word continues it for this long. 0 = end when the mic closes.", min=0, max=120, unit="min"),
            F("session_idle_hours", "int", 8, "Reuse the topic (server conversation) until this long without a turn; match the server's devices.session_idle_hours.", min=1, max=168, unit="h"),
            F("thinking_cue_s", "int", 4, "Soft blip while pawn is still thinking.", min=0, max=60, unit="s"),
            F("link_device", "bool", True, "Turns carry this laptop's device id (handover, phone unlock)."),
        )),
        Section("commands.device", "Device link", group="Commands", help="Runs commands pawn-server sends and reports presence. Identity comes from `device register`; these override it.", fields=(
            F("server_url", "str", None, "Override the registered server.", nullable=True, null_label="registered"),
            F("device_id", "str", None, "Override the registered id.", nullable=True, null_label="registered", advanced=True),
            F("device_token", "secret", "", "Override the registered token.", advanced=True),
            F("idle_after_s", "int", 300, "No wake for this long → presence idle.", min=30, max=86400, unit="s"),
            F("heartbeat_s", "int", 120, "Presence heartbeat.", min=10, max=3600, unit="s"),
            F("capabilities_s", "int", 60, "Re-check what this desktop offers (browse tools follow the toggle and Browse's connection).", min=10, max=3600, unit="s", advanced=True),
        )),
        Section("commands.browse", "Lend my browser to Pawn", group="Commands", help="Pawn's browse tools on this desktop's browser (OpenCode Browse). Turn it on in MODULES; it is off by default. Only Pawn's own tabs; actions and recipes ask you on the HUD. Docs: docs/BROWSE.md.", fields=(
            F("binary", "str", "", "browse CLI. Empty = `browse` on PATH, else ~/.local/bin/browse.", advanced=True),
            F("trusted_hosts", "list", [], "Hosts where click / fill / type / press / select run without asking (subdomains included)."),
            F("deny_hosts", "list", [], "Hosts Pawn may never open (e.g. your bank)."),
            F("allow_hosts", "list", [], "If set, Pawn may only open these hosts.", advanced=True),
            F("confirm_timeout_s", "int", 25, "No answer to an action prompt → deny.", min=5, max=35, unit="s"),
            F("recipe_confirm_timeout_s", "int", 45, "No answer to a recipe approval → not approved.", min=5, max=65, unit="s", advanced=True),
            F("timeout_ms", "int", 20000, "Default time for one Browse call.", min=1000, max=35000, unit="ms", advanced=True),
            F("handoff_s", "int", 0, "On a captcha/login wall, hand the tab to you for this long (0 = just show a notice).", min=0, max=30, unit="s", advanced=True),
            F("approved_recipes", "str", None, "Approved recipes file.", nullable=True, null_label="~/.config/pawn-assistant/approved-recipes.json", advanced=True),
        )),
        # ------------------------------------------------------------------ recorder
        Section("commands.recorder", "Recorder", group="Recorder", help="Session recording by voice, from the HUD and the tray. It runs inside PAWN; the sections below are its settings (they apply from the next take).", fields=(
            F("enabled", "bool", True, "Run the recorder, show it in the HUD and accept recording intents."),
            F("mode", "enum", "embedded", "embedded = the recorder runs inside PAWN (settings below). remote = follow an external `pawnai-recorder serve` at url; the settings below are then ignored.", options=("embedded", "remote"), advanced=True),
            F("url", "str", "http://127.0.0.1:8765", "remote mode: recorder API base URL.", advanced=True),
            F("token", "secret", "", "remote mode: that recorder's api.token, if it sets one.", advanced=True),
        )),
        Section("commands.insights", "Live insights", group="Recorder", help="During a recording PAWN shows the topics and now and then a question, a confirmation or a commitment. Silent, on the HUD only. Needs a pawn-server with /v1/pawn/live/insights; the audio is transcribed there (backends.asr). Never runs on ambient recordings.", fields=(
            F("enabled", "bool", True, "Analyse recordings while they run."),
            F("interval_s", "float", 60.0, "Seconds between two looks at what was said.", min=20, max=600, unit="s"),
            F("max_cards_per_min", "int", 1, "Most cards shown per minute; the rest wait their turn.", min=1, max=10),
        )),
        *recorder_sections(),
        # ------------------------------------------------------------------ system
        Section("server", "HUD server", group="System", fields=(
            F("host", "str", "127.0.0.1", "Bind address. Keep loopback unless you add allowed origins."),
            F("port", "int", 8787, "HUD port.", min=1, max=65535),
            F("log_level", "enum", "INFO", "Logging.", options=("DEBUG", "INFO", "WARNING", "ERROR")),
            F("log_file", "bool", True, "Also log to ~/.local/state/pawn-assistant/serve.log (rotated)."),
            F("turn_journal", "bool", True, "Record every turn (heard, routing, reply) in turns.jsonl next to the log; read it with `pawn-assistant turns`."),
            F("allowed_origins", "list", [], "Browser origins allowed besides loopback, e.g. http://192.168.1.20:8787.", advanced=True),
        )),
        Section("hud", "HUD", group="System", fields=(
            F("meter_hz", "float", 20.0, "Meter rate while PAWN is awake or diagnostics are open (the real ceiling is 12.5 Hz).", apply="live", min=1, max=50, step=1, unit="Hz"),
            F("idle_meter_hz", "float", 2.0, "Meter rate for other clients while PAWN is idle.", apply="live", min=0.2, max=20, step=0.2, unit="Hz"),
            F("prompts", "map", {}, "Prompt dock presets: button label → command text (sent as if typed).", apply="live"),
        )),
        Section("debug", "Debug", group="System", fields=(
            F("audio_dir", "str", None, "Folder for wake_*/utt_*/near_miss_* WAVs. Unset = off.", nullable=True, null_label="off", widget="path"),
            F("preroll_s", "float", 8.0, "Audio kept before each dump.", min=1, max=60, step=1, unit="s"),
            F("wake_score_dump", "float", 0.25, "Dump a near-miss when the wake score crosses this.", apply="live", min=0, max=1, step=0.01),
        )),
    ),
)
