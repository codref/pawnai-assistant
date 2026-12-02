"""Every key of .pawnai-recorder.yml.example, as the PAWN settings UI shows it.

All recorder settings are read when ``serve`` builds its session, so they apply
from the next session: after a save the service restarts itself as soon as no
take is running (see http.serve).
"""

from __future__ import annotations

from .configspec import Field as F
from .configspec import Schema, Section

NS = "next_session"

SCHEMA = Schema(
    "recorder",
    (
        Section("recording", "Recording", group="Capture", fields=(
            F("chunk_size", "int", 120, "Seconds per chunk (each chunk is uploaded and queued on its own).", apply=NS, min=10, max=3600, step=10, unit="s"),
            F("file_extension", "enum", "flac", "Chunk format.", apply=NS, options=("flac", "wav", "mp3", "ogg")),
            F("output_dir", "str", "audio/", "Where chunks are written. Relative = next to the config file.", apply=NS, widget="path"),
            F("rate", "enum", 16000, "Sample rate (mp3 needs 16000).", apply=NS, options=(16000, 22050, 44100, 48000), unit="Hz"),
            F("channel", "int", 1, "Channels.", apply=NS, min=1, max=2),
            F("chunk", "int", 16000, "Frames per audio buffer.", apply=NS, min=256, max=96000, advanced=True),
            F("sample_width", "int", 2, "Bytes per sample (2 = int16).", apply=NS, min=2, max=4, advanced=True),
            F("timestamp_format", "str", "{ts}", "File name: {ts} (datetime_format) and {device_id}.", apply=NS, advanced=True),
            F("datetime_format", "str", "%y%m%d%H%M%S", "strftime pattern for {ts}.", apply=NS, advanced=True),
        )),
        Section("capture", "Source", group="Capture", help="What a take records when the start popover (or a voice command) does not choose.", fields=(
            F("sink", "str", "", "PulseAudio source to record, e.g. combined_io.monitor or <sink>.monitor. Empty = the microphone below.", apply=NS),
            F("device_id", "int", None, "PortAudio input device index. Unset = the system default mic.", apply=NS, nullable=True, null_label="default", min=0, max=999),
        )),
        Section("capture.combined", "Combined mic + speaker sink", group="Capture", help="combined_io: a virtual sink mixing the mic and the speaker output. Record combined_io.monitor to capture both sides of a call.", fields=(
            F("ensure_on_start", "bool", False, "Create combined_io (if missing) before a take that records it.", apply=NS),
            F("mic", "str", "", "Mic source fed into combined_io. Empty = the first non-monitor source.", apply=NS),
            F("speaker", "str", "", "Speaker sink whose monitor is fed into combined_io. Empty = the first real sink.", apply=NS),
        )),
        Section("ambient", "Ambient recording", group="Capture", help="Always-on listening: voice activity groups speech into conversations, the first minutes are checked (ASR + LLM) and coherent ones become sessions named amb-<date>-<topic>, diarized only (no item extraction). Paused while a take runs. Toggle at runtime from the HUD.", fields=(
            F("enabled", "bool", False, "Start ambient listening with the recorder.", apply=NS),
            F("source", "str", "", "PulseAudio source to listen to. Empty = capture.sink's monitor, combined_io.monitor when ensure_on_start, else the default mic.", apply=NS),
            F("vad_threshold", "float", 0.45, "Speech probability that counts as voice.", apply=NS, min=0.1, max=0.95, step=0.05),
            F("open_speech_s", "float", 8, "Seconds of speech within open_window_s that open a conversation.", apply=NS, min=1, max=120, unit="s"),
            F("open_window_s", "float", 30, "Window for open_speech_s.", apply=NS, min=5, max=300, unit="s", advanced=True),
            F("pre_roll_s", "float", 10, "Audio kept from before the conversation opened.", apply=NS, min=0, max=60, unit="s", advanced=True),
            F("close_gap_s", "float", 120, "Silence that ends a conversation.", apply=NS, min=10, max=1800, unit="s"),
            F("check_after_s", "float", 90, "Seconds of speech before the coherence check (and naming).", apply=NS, min=20, max=600, unit="s"),
            F("max_duration_s", "float", 10800, "Longest conversation; a new one starts after.", apply=NS, min=300, max=28800, unit="s", advanced=True),
            F("chunk_s", "float", 0, "Seconds per chunk file. 0 = recording.chunk_size (rate, format and gain always follow recording).", apply=NS, min=0, max=1800, unit="s", advanced=True),
            F("retention_days", "float", 3, "Days rejected conversations stay on disk (promotable by hand) before they are deleted.", apply=NS, min=0, max=60, unit="d"),
            F("output_dir", "str", "", "Where ambient audio is kept. Empty = <recording.output_dir>/ambient.", apply=NS, widget="path", advanced=True),
            F("name_prefix", "str", "amb", "Session name prefix.", apply=NS, advanced=True),
            F("check_model", "str", "", "pawn-server model id for the coherence check. Empty = the server's background model.", apply=NS, advanced=True),
        )),
        Section("s3", "S3 storage", group="Upload", help="S3-compatible bucket the chunks and screenshots go to.", fields=(
            F("endpoint_url", "str", "", "Endpoint, e.g. https://s3.example.com", apply=NS),
            F("bucket", "str", "", "Bucket name.", apply=NS),
            F("prefix", "str", "conversations", "Key prefix.", apply=NS),
            F("region", "str", "us-east-1", "Region.", apply=NS),
            F("access_key", "secret", "", "Access key.", apply=NS),
            F("secret_key", "secret", "", "Secret key.", apply=NS),
            F("verify_ssl", "bool", True, "Verify TLS certificates.", apply=NS, advanced=True),
            F("path_style", "bool", True, "Path-style addressing (most self-hosted S3).", apply=NS, advanced=True),
        )),
        Section("queue", "PawnQueue", group="Upload", help="Jobs published for transcription, diarization and analysis.", fields=(
            F("enabled", "bool", True, "Master switch for publishing.", apply=NS),
            F("topic", "str", "audio-chunks", "Topic (created on first use).", apply=NS),
            F("producer_name", "str", "pawnai-recorder", "Producer name in the registry.", apply=NS, advanced=True),
        )),
        Section("queue.transcribe_diarize", "Transcribe + diarize", group="Upload", fields=(
            F("mode", "enum", "end_of_session", "end_of_session: one job when the take stops. per_chunk: a job per uploaded chunk (live transcript).", apply=NS, options=("end_of_session", "per_chunk")),
            F("threshold", "float", 0.2, "Speaker-change sensitivity (lower = more segments).", apply=NS, min=0, max=1, step=0.01),
            F("cross_file_threshold", "float", 0.2, "Speaker matching across chunks.", apply=NS, min=0, max=1, step=0.01),
            F("device", "enum", "cpu", "Inference device on the worker.", apply=NS, options=("cpu", "cuda", "mps")),
            F("backend", "enum", "", "Transcription backend on the worker. Empty = the worker default (nemo).", apply=NS, options=("", "nemo", "whisper")),
            F("language", "str", "", "Language code for Whisper (e.g. it, en). Empty = auto-detect. Ignored by nemo.", apply=NS),
        )),
        Section("queue.analyze", "Analyze", group="Upload", help="Published once per session after all chunks are uploaded.", fields=(
            F("mode", "enum", "summary", "Analysis mode.", apply=NS, options=("summary", "action-items", "transcript", "qa"), free=True),
            F("model", "str", "gpt-4o", "LLM used by the analyzer.", apply=NS),
        )),
        Section("desktop", "Desktop", group="Service", fields=(
            F("tray", "bool", True, "Show the recorder's own status-bar icon (off when the PAWN desktop app provides one).", apply=NS),
            F("screenshot_output", "str", None, "Monitor for screenshots: Wayland output (DP-1) or index. Unset = whole desktop when a session is graphical.", apply=NS, nullable=True, null_label="auto"),
            F("screenshot_every", "float", 0, "Periodic screenshot every N seconds while recording. 0 = off.", apply=NS, min=0, max=3600, step=5, unit="s"),
        )),
        Section("log", "Log", group="Service", fields=(
            F("file", "str", "recordings.jsonl", "JSONL log inside the output folder.", apply=NS),
        )),
        Section("api", "API", group="Service", fields=(
            F("token", "secret", "", "Bearer token for this API. PAWN's recorder link must use the same one.", apply=NS),
        )),
    ),
)
