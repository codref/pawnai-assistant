"""Build a :class:`RecordingSession` for the long-lived ``serve`` process."""

from __future__ import annotations

from typing import Optional

from loguru import logger

from pawnai_recorder.core.config import (
    DATETIME_FORMAT,
    FILE_EXTENSION,
    RATE,
    RECORDING_CHUNK_SIZE,
    TIMESTAMP_FORMAT,
    AppConfig,
)
from pawnai_recorder.core.jobs import with_diarize_mode
from pawnai_recorder.core.log import RecordingLogger
from pawnai_recorder.core.queue_producer import LazyQueueProducer, SessionQueueProducer
from pawnai_recorder.core.session import RecordingSession


def build_session(
    config: AppConfig,
    *,
    verbose: bool = False,
    diarize_mode: Optional[str] = None,
) -> RecordingSession:
    """Idle session. Audio opens later, on ``POST /sessions/start``.

    ``queue.transcribe_diarize.mode`` from the YAML config is applied, same as
    ``record``. Pass *diarize_mode* to override that value for this process.
    """
    output = config.get_output_dir()
    output_dir = str(output)
    if not output_dir.endswith("/"):
        output_dir += "/"
    desktop = config.get_desktop_config()
    every = desktop.get("screenshot_every")
    screenshot_every: Optional[float] = None
    if every:
        screenshot_every = float(every)
    queue_job_config = config.get_queue_job_config()
    if diarize_mode is not None:
        queue_job_config = with_diarize_mode(queue_job_config, diarize_mode)
    session = RecordingSession(
        output_dir=output_dir,
        rate=int(config.get("rate", RATE)),
        chunk_size=int(config.get("chunk_size", RECORDING_CHUNK_SIZE)),
        file_format=str(config.get("file_extension", FILE_EXTENSION)),
        gain=1.0,
        device_id=capture_device_id(config),
        sink=capture_sink(config),
        conversation_id=None,
        upload_enabled=True,
        verbose=verbose,
        timestamp_format=str(config.get("timestamp_format", TIMESTAMP_FORMAT)),
        datetime_format=str(config.get("datetime_format", DATETIME_FORMAT)),
        session_label=None,
        recording_logger=RecordingLogger(config.get_log_path(output)),
        queue_producer=_open_queue(config),
        queue_job_config=queue_job_config,
        screenshot_output=_screenshot_output(desktop),
        screenshot_every=screenshot_every,
        app_config=config,
    )
    session.recover()
    return session


def capture_config(config: AppConfig) -> dict:
    """``capture:`` from the YAML (``sink``, ``device_id``, ``combined: {...}``)."""
    capture = config.get("capture")
    return capture if isinstance(capture, dict) else {}


def capture_sink(config: AppConfig) -> Optional[str]:
    return str(capture_config(config).get("sink") or "") or None


def capture_device_id(config: AppConfig) -> Optional[int]:
    value = capture_config(config).get("device_id")
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        logger.warning(f"capture.device_id {value!r} is not an integer — using the default mic")
        return None


def _screenshot_output(desktop: dict) -> Optional[str]:
    """Monitor for screenshots. An empty string means the whole desktop.

    When the config does not mention ``screenshot_output`` and a graphical
    session is present, capture is on. Set ``screenshot_output: false`` to
    turn it off.
    """
    if "screenshot_output" in desktop:
        value = desktop.get("screenshot_output")
        if value in (False, None):
            return None
        return str(value)
    from pawnai_recorder.desktop.tray import desktop_session_present

    if desktop_session_present():
        return ""
    return None


def _open_queue(config: AppConfig) -> Optional[LazyQueueProducer]:
    """The configured queue, connected on first use (None = not configured)."""
    queue_cfg = config.get_queue_config()
    if not queue_cfg or not queue_cfg.get("enabled", True) or not queue_cfg.get("topic"):
        return None
    s3_cfg = config.get_s3_config()
    if not s3_cfg:
        logger.warning("PawnQueue: no S3 config — publishing disabled")
        return None
    topic = str(queue_cfg["topic"])
    return LazyQueueProducer(lambda: SessionQueueProducer(s3_config=s3_cfg, topic=topic))


def ambient_source(config: AppConfig, configured: str = "") -> str:
    """Where ambient listens: ``recorder.ambient.source``, else the capture sink's
    monitor (``combined_io.monitor`` when that bus is set up), else the default mic."""
    if configured:
        return configured
    sink = capture_sink(config)
    if sink:
        return sink if sink.endswith(".monitor") else f"{sink}.monitor"
    combined = capture_config(config).get("combined")
    if isinstance(combined, dict) and combined.get("ensure_on_start"):
        return "combined_io.monitor"
    return "@DEFAULT_SOURCE@"


def build_ambient(config: AppConfig, session: RecordingSession, *, base_dir=None):
    """The :class:`AmbientMonitor` for ``recorder.ambient`` (None when the block is absent).

    It is built even when ``enabled`` is false so the HUD can switch it on at runtime;
    the caller starts it when enabled.
    """
    from pawnai_recorder.core.ambient import AmbientMonitor, AmbientSettings

    raw = config.get("ambient")
    if not isinstance(raw, dict):
        raw = {}
    settings = AmbientSettings.from_mapping(raw)
    if not settings.output_dir or settings.output_dir == "ambient":
        settings.output_dir = str(config.get_output_dir() / "ambient")
    # Chunks are written exactly like a manual take's (session.rate/file_format/
    # chunk_size come from ``recording:``), so diarize sees the same audio.
    monitor = AmbientMonitor(
        settings,
        session,
        base_dir=base_dir,
        source=ambient_source(config, settings.source),
        notify=session._notify,
        rate=session.rate,
        file_format=session.file_format,
        chunk_s=float(session.chunk_size),
    )
    session.ambient = monitor
    monitor.resume_pending()
    return monitor
