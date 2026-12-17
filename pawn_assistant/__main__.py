"""CLI entry: pawn-assistant serve | ask | say | models | list-devices | probe | monitor."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional

import numpy as np
import typer
import uvicorn
from rich.console import Console
from rich.live import Live
from rich.table import Table
from rich.text import Text

from pawn_assistant.audio.capture import (
    _is_skippable,
    list_input_devices,
    measure_device,
)
app = typer.Typer(
    name="pawn-assistant",
    help="Pawn always-listening wake loop and cyberpunk HUD.",
    no_args_is_help=True,
)
console = Console()


def _level_bar(db: float, width: int = 24) -> str:
    # Map -60..0 dBFS to bar.
    pct = max(0.0, min(1.0, (db + 60.0) / 60.0))
    filled = int(round(pct * width))
    return "█" * filled + "·" * (width - filled)


@app.command("list-devices")
def list_devices_cmd() -> None:
    """List sounddevice input devices."""
    devices = list_input_devices()
    table = Table(title="Input devices")
    table.add_column("index", justify="right")
    table.add_column("name")
    table.add_column("hostapi")
    table.add_column("ch", justify="right")
    table.add_column("rate", justify="right")
    table.add_column("note")
    for d in devices:
        note = "skip" if _is_skippable(d["name"]) else ""
        table.add_row(
            str(d["index"]),
            d["name"],
            d["hostapi"],
            str(d["channels"]),
            f"{d['default_samplerate']:.0f}",
            note,
        )
    console.print(table)
    console.print(
        "Tip: run [cyan]pawn-assistant probe[/] (speak during it), then "
        "[cyan]pawn-assistant monitor --device N[/]."
    )


@app.command("probe")
def probe(
    seconds: float = typer.Option(0.6, help="Capture length per device"),
) -> None:
    """Try each input briefly and report level — speak/tap the mic while it runs."""
    console.print(
        "[bold]Probing inputs[/] — make noise / speak for a few seconds…"
    )
    table = Table(title="Mic probe")
    table.add_column("index", justify="right")
    table.add_column("open")
    table.add_column("rate", justify="right")
    table.add_column("rms", justify="right")
    table.add_column("peak", justify="right")
    table.add_column("name")

    best: Optional[dict] = None
    for d in list_input_devices():
        if _is_skippable(d["name"]):
            table.add_row(str(d["index"]), "skip", "—", "—", "—", d["name"])
            continue
        result = measure_device(d["index"], seconds=seconds)
        if not result.get("ok"):
            err = result.get("error", "")
            table.add_row(
                str(d["index"]),
                "fail",
                "—",
                "—",
                "—",
                f"{d['name']}" + (f" — {err}" if err else ""),
            )
            continue
        silent = result["silent"]
        mark = "quiet" if silent else "LIVE"
        table.add_row(
            str(result["index"]),
            mark,
            str(result["stream_rate"]),
            f"{result['rms_db']:.1f}",
            f"{result['peak_db']:.1f}",
            result["name"],
        )
        if not silent and (best is None or result["peak_db"] > best["peak_db"]):
            best = result

    console.print(table)
    if best is None:
        console.print(
            "[yellow]No device showed signal.[/]\n"
            "On PipeWire this usually means the mic Source is disabled "
            "(profile is output-only). Check:\n"
            "  • System Settings → Audio → Input / enable Analog Stereo Duplex\n"
            "  • [cyan]wpctl status[/] — Audio → Sources should list a mic\n"
            "  • [cyan]pactl get-default-source[/] — should not end with [.monitor]\n"
            "Hardware ALSA ([cyan]hw:0,0[/]) may still work — try "
            "[cyan]pawn-assistant monitor --device 0[/]."
        )
        raise typer.Exit(code=1)

    console.print(
        f"Best signal: index [bold cyan]{best['index']}[/] "
        f"({best['name']}) @ {best['stream_rate']} Hz — "
        f"peak {best['peak_db']:.1f} dBFS\n"
        f"Serve with: [cyan]pawn-assistant serve --device {best['index']}[/]"
    )


@app.command("monitor")
def monitor(
    device: int = typer.Option(..., "--device", "-d", help="sounddevice input index"),
    seconds: float = typer.Option(0.0, help="Stop after N seconds (0 = until Ctrl-C)"),
) -> None:
    """Live level meter for one device — talk and watch the bar move."""
    from pawn_assistant.audio.capture import AudioCapture

    console.print(
        f"Monitoring device [cyan]{device}[/] — speak; Ctrl-C to stop."
    )
    cap = AudioCapture(device=device)
    try:
        cap.start()
    except Exception as exc:
        console.print(f"[red]Failed to open device {device}:[/] {exc}")
        raise typer.Exit(code=1) from exc

    info = cap.device_info
    console.print(
        f"Opened [cyan]{info.index}[/] {info.name} "
        f"@ {info.stream_rate} Hz → {info.sample_rate} Hz"
    )
    t0 = time.monotonic()
    try:
        with Live(console=console, refresh_per_second=12) as live:
            while True:
                if seconds > 0 and (time.monotonic() - t0) >= seconds:
                    break
                frame = cap.read(timeout=0.2)
                if frame is None:
                    continue
                peak = float(np.max(np.abs(frame)))
                rms = float(np.sqrt(np.mean(np.square(frame))))
                peak_db = 20.0 * np.log10(peak) if peak > 1e-9 else -120.0
                rms_db = 20.0 * np.log10(rms) if rms > 1e-9 else -120.0
                text = Text.assemble(
                    (f"rms {rms_db:7.1f} dBFS  ", "cyan"),
                    (f"peak {peak_db:7.1f}  ", "yellow"),
                    (_level_bar(peak_db), "bold green" if peak_db > -45 else "dim"),
                )
                live.update(text)
    except KeyboardInterrupt:
        console.print("\nstopped")
    finally:
        cap.stop()


@app.command("serve")
def serve(
    config: Optional[str] = typer.Option(
        None,
        "--config",
        "-c",
        help="YAML config (default: ./pawn-assistant.yaml or ~/.config/pawn-assistant/config.yaml)",
    ),
    host: Optional[str] = typer.Option(None, help="Bind address (overrides config)"),
    port: Optional[int] = typer.Option(None, help="Bind port (overrides config)"),
    device: Optional[int] = typer.Option(None, help="sounddevice input index"),
    wake_threshold: Optional[float] = typer.Option(None, help="Wake score threshold"),
    wake_model: Optional[str] = typer.Option(
        None, help="openWakeWord id or path to .onnx"
    ),
    whisper_model: Optional[str] = typer.Option(None, help="faster-whisper model size"),
    language: Optional[str] = typer.Option(
        None,
        "--language",
        help="ASR language (it/en/…). Overrides config; use 'auto' for autodetection",
    ),
    debug_audio: Optional[str] = typer.Option(
        None,
        "--debug-audio",
        help="Directory for wake/utterance WAV dumps (e.g. ./debug-audio)",
    ),
    log_level: Optional[str] = typer.Option(None, help="Logging level"),
) -> None:
    """Start the wake loop and serve the HUD."""
    from pawn_assistant.config import load_settings
    from pawn_assistant.memtrim import limit_arenas

    limit_arenas()  # before the pipeline threads start allocating

    overrides = {
        "host": host,
        "port": port,
        "device": device,
        "wake_threshold": wake_threshold,
        "wake_model": wake_model,
        "whisper_model": whisper_model,
        "asr_language": language,
        "debug_audio_dir": debug_audio,
        "log_level": log_level,
    }
    settings = load_settings(config, overrides=overrides)
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if settings.log_file:
        _add_log_file()
    if settings.wake_auto_update:
        _apply_server_wake_model(settings)
    from pawn_assistant.server.app import create_app

    application = create_app(settings, overrides=overrides)
    lang = settings.asr_language or "auto"
    console.print(
        f"[bold cyan]PAWN[/] listening — HUD at http://{settings.host}:{settings.port}/  "
        f"(wake=[yellow]{settings.wake_model}[/], thr={settings.wake_threshold}, "
        f"asr_lang=[yellow]{lang}[/])"
    )
    if settings.config_path:
        console.print(f"[dim]config {settings.config_path}[/dim]")
    else:
        console.print(
            "[dim]No config file — copy [cyan]pawn-assistant.example.yaml[/] "
            "to [cyan]pawn-assistant.yaml[/].[/dim]"
        )
    if settings.device is None:
        console.print(
            "[dim]No audio.device set; auto-picks pulse/sysdefault/hw. "
            "If the HUD stays silent, run [cyan]pawn-assistant probe[/].[/dim]"
        )
    if settings.debug_audio_dir:
        console.print(
            f"[dim]Debug WAVs → [cyan]{settings.debug_audio_dir}[/] "
            f"(wake_*, near_miss_*, utt_*, empty_*)[/dim]"
        )
    uvicorn.run(
        application,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
    )


def _add_log_file() -> None:
    """serve: the log also goes to a rotating file, readable after the fact."""
    from logging.handlers import RotatingFileHandler

    from pawn_assistant.commands.base import default_state_dir

    path = default_state_dir() / "serve.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    except OSError as exc:
        console.print(f"[yellow]log file {path}: {exc}[/]")
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    console.print(f"[dim]log {path}  (turns: pawn-assistant turns)[/dim]")


@app.command("replay")
def replay_cmd(
    wav: Path = typer.Argument(..., exists=True, help="A capture, e.g. debug-audio/…_utt.wav or …_park.wav"),
    wake: Optional[Path] = typer.Option(None, "--wake", exists=True, help="The matching …_wake_*.wav (learns your voice level)"),
    floor: bool = typer.Option(False, "--floor", help="A conversation held the floor (long pauses allowed)"),
    followup: bool = typer.Option(False, "--followup", help="A follow-up listen (no wake word)"),
    listen_s: float = typer.Option(8.0, "--listen-s", help="Follow-up window, seconds"),
    pad_s: float = typer.Option(3.0, "--pad-s", help="Room tone appended (captures lose their tail)"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="YAML config (VAD settings)"),
) -> None:
    """Run a recorded utterance through the endpointing: where the mic closes, and why."""
    from pawn_assistant.config import load_settings
    from pawn_assistant.pipeline.replay import pad_with_room, read_wav, replay

    settings = load_settings(config)
    audio = pad_with_room(read_wav(wav), pad_s) if pad_s > 0 else read_wav(wav)
    ends = replay(
        audio,
        wake_audio=read_wav(wake) if wake else None,
        floor=floor,
        followup=followup,
        listen_ms=listen_s * 1000.0,
        settings=settings,
    )
    console.print(f"[dim]{wav.name}: {audio.size / settings.sample_rate:.1f}s (incl. {pad_s:.1f}s pad)[/dim]")
    for end in ends:
        print(end)


@app.command("turns")
def turns_cmd(
    last: int = typer.Option(20, "-n", "--last", help="How many records"),
    full: bool = typer.Option(False, "--full", help="Do not shorten long texts"),
    follow: bool = typer.Option(False, "-f", "--follow", help="Keep printing new records"),
) -> None:
    """Show the last turns: what was heard, how it was routed, what was said."""
    import time as _time

    from pawn_assistant.commands.base import default_state_dir
    from pawn_assistant.pipeline.journal import JOURNAL_NAME, format_record, read_records

    path = default_state_dir() / JOURNAL_NAME
    records = read_records(path, last)
    if not records and not follow:
        console.print(f"[dim]No turns recorded yet ({path}).[/dim]")
        return
    for rec in records:
        print(format_record(rec, full=full))
    if not follow:
        return
    seen = path.stat().st_size if path.exists() else 0
    try:
        while True:
            _time.sleep(0.5)
            size = path.stat().st_size if path.exists() else 0
            if size < seen:
                seen = 0  # rotated
            if size == seen:
                continue
            with path.open(encoding="utf-8") as fh:
                fh.seek(seen)
                chunk = fh.read()
            seen = size
            import json as _json

            for line in chunk.splitlines():
                try:
                    print(format_record(_json.loads(line), full=full), flush=True)
                except ValueError:
                    continue
    except KeyboardInterrupt:
        pass


def _apply_server_wake_model(settings) -> None:
    """``wake.auto_update``: run pawn-server's active wake model (and its thresholds)."""
    from pawn_assistant.commands.base import default_state_dir
    from pawn_assistant.server_api import DeviceClient, load_identity
    from pawn_assistant.wake_train.sync import ensure_model

    ident = load_identity((settings.commands or {}).get("device") or {})
    if ident is None:
        console.print("[dim]wake.auto_update: not registered (pawn-assistant device register)[/dim]")
        return
    got = ensure_model(DeviceClient(ident), default_state_dir() / "wake")
    if got is None:
        return
    path, model = got
    settings.wake_model = str(path)
    levels = model.get("thresholds") or {}
    if isinstance(levels.get("wake"), (int, float)):
        settings.wake_threshold = float(levels["wake"])
    console.print(f"[dim]wake model {model['version']} from pawn-server[/dim]")


def _command_settings(config: Optional[str]):
    from pawn_assistant.config import load_settings

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    return load_settings(config)


def _force_backend(settings, backend: Optional[str]):
    """``--backend remote|local``: pin every model to one end of the chain."""
    import dataclasses

    settings = dataclasses.replace(settings, intent_idle_unload_s=0, tts_idle_unload_s=0)
    if backend in (None, "", "auto"):
        return settings
    if backend not in ("remote", "local"):
        console.print("[red]--backend must be remote, local or auto[/]")
        raise typer.Exit(2)
    raw = dict(settings.backends or {})
    raw.update({"llm": [backend], "tts": [backend], "asr": [backend]})
    return dataclasses.replace(settings, backends=raw)


def _build_router(settings, *, use_llm: bool = True):
    from pawn_assistant.backends import make_llm
    from pawn_assistant.commands import CommandContext, CommandRegistry, CommandRouter

    # Same enabled set as `serve` (YAML + HUD toggles), but read-only state.
    state_path = settings.commands_state_path()
    registry = CommandRegistry(config=settings.commands, state_path=state_path)
    registry.state_path = None  # `ask` never writes plugin state
    recorder = registry.get("recorder")
    if recorder is not None and hasattr(recorder, "attach_to_service"):
        recorder.attach_to_service(settings.config_path)  # talk to the recorder `serve` hosts
    llm = None
    if use_llm and settings.intent_enabled:
        llm = make_llm(settings, registry.intents())
    from pawn_assistant.commands.local_reply import LocalReplier

    ctx = CommandContext(lang=settings.reply_language, config_path=settings.config_path)
    return CommandRouter(
        ctx=ctx,
        llm=llm,
        fastpath_ratio=settings.intent_fastpath_ratio,
        registry=registry,
        chain=settings.chain(),
        command_max_words=settings.command_max_words,
        local_reply=LocalReplier(llm, dialog=ctx.dialog) if llm is not None else None,
    )


def _active_commands(router) -> list[str]:
    return [c.name for c in router.registry.commands() if c.is_active()]


def _run_eval(router, path: Path) -> None:
    import yaml

    cases = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    table = Table(title=f"intent eval — {path.name}")
    for col in ("utterance", "expected", "got", "via", "ms", ""):
        table.add_column(col)
    ok = 0
    llm_ms: list[float] = []
    for case in cases:
        text, want = case["text"], case["intent"]
        want_slots = case.get("slots") or {}
        res = router.classify(text)
        good = res.intent == want and res.slots == want_slots
        ok += good
        if res.source == "llm":
            llm_ms.append(res.parse_ms)
        got = res.intent + (f" {res.slots}" if res.slots else "")
        table.add_row(
            text, want + (f" {want_slots}" if want_slots else ""), got, res.source,
            f"{res.parse_ms:.0f}", "[green]✓[/]" if good else "[red]✗[/]",
        )
    router.registry.shutdown()
    console.print(table)
    console.print(f"[bold]accuracy[/] {ok}/{len(cases)} = {100.0 * ok / max(1, len(cases)):.1f}%")
    if llm_ms:
        arr = np.array(llm_ms)
        console.print(
            f"[bold]llm[/] n={arr.size} p50={np.percentile(arr, 50):.0f} ms "
            f"p95={np.percentile(arr, 95):.0f} ms max={arr.max():.0f} ms"
        )


def _phrase_samples(router, settings, res, text: str, samples: int) -> str:
    """Print ``samples`` phrased variants with timings; return the first."""
    from pawn_assistant.commands.phrasing import PhraseSettings, ReplyPhraser

    llm = router.llm
    phraser = ReplyPhraser(llm, PhraseSettings.from_settings(settings), registry=router.registry)
    if not phraser.applies(res.intent):
        console.print(f"[bold green]PAWN:[/] {res.reply}  [dim](phrasing off for {res.intent})[/]")
        return res.reply
    with console.status("warming up LLM prompts…"):
        llm.load()
        phraser.warmup()
    console.print(f"[dim]canonical:[/] {res.reply}")
    first_ms: list[float] = []
    fallbacks = 0
    first_reply = ""
    for _ in range(samples):
        out, stats = phraser.phrase(res.intent, text, res.reply)
        first_reply = first_reply or out
        if stats.phrased:
            first_ms.append(stats.first_ms)
            note = f"first {stats.first_ms:.0f} ms · total {stats.gen_ms:.0f} ms"
            if stats.reason:
                note += f" · {stats.reason}"
            console.print(f"[bold green]PAWN:[/] {out}  [dim]{note}[/]")
        else:
            fallbacks += 1
            console.print(f"[bold yellow]PAWN:[/] {out}  [dim]fallback · {stats.reason}[/]")
    if samples > 1:
        line = f"[bold]phrased[/] {samples - fallbacks}/{samples}"
        if first_ms:
            arr = np.array(first_ms)
            line += (
                f" · first sentence p50={np.percentile(arr, 50):.0f} ms "
                f"p95={np.percentile(arr, 95):.0f} ms"
            )
        console.print(line)
    return first_reply


@app.command("ask")
def ask(
    text: Optional[str] = typer.Argument(None, help="Command text, e.g. \"che ora è\""),
    config: Optional[str] = typer.Option(None, "--config", "-c", help="YAML config"),
    speak: bool = typer.Option(True, "--speak/--no-speak", help="Say the reply with Piper"),
    no_llm: bool = typer.Option(False, "--no-llm", help="Fast-path only"),
    eval_file: Optional[Path] = typer.Option(
        None, "--eval", help="YAML list of {text, intent, slots?} — prints accuracy/latency"
    ),
    phrase: Optional[bool] = typer.Option(
        None, "--phrase/--no-phrase", help="Reword the reply with the LLM (default: config)"
    ),
    samples: int = typer.Option(1, "--samples", "-n", help="Phrased variants to generate"),
    backend: Optional[str] = typer.Option(
        None, "--backend", help="remote | local | auto (config order) for LLM + TTS"
    ),
) -> None:
    """Route a typed command through fast-path → LLM → handler (no mic)."""
    settings = _force_backend(_command_settings(config), backend)
    router = _build_router(settings, use_llm=not no_llm)
    if eval_file is not None:
        if router.llm is not None:
            with console.status("warming up intent LLM…"):
                router.llm.warmup()
        _run_eval(router, eval_file)
        return
    if not text:
        console.print("[red]give a command text or --eval FILE[/]")
        raise typer.Exit(2)
    res = router.handle(text)
    console.print(
        f"[magenta]{res.intent}[/] {res.slots or ''} "
        f"[dim]via {res.source} · {res.parse_ms:.0f} ms[/]"
    )
    reply = res.reply
    use_phrase = settings.phrase_enabled if phrase is None else phrase
    if use_phrase and router.llm is not None and res.reply:
        reply = _phrase_samples(router, settings, res, text, max(1, samples))
    else:
        console.print(f"[bold green]PAWN:[/] {res.reply}")
    if speak and settings.tts_enabled and reply:
        from pawn_assistant.backends import make_tts

        tts = make_tts(settings)
        speech = tts.speak(reply)
        chain = getattr(tts, "chain", None)
        via = f" via {chain.status.last_used}" if chain is not None else ""
        console.print(f"[dim]tts{via} {speech.synth_ms:.0f} ms for {speech.duration_ms:.0f} ms audio[/]")
    llm_chain = getattr(router.llm, "chain", None)
    if llm_chain is not None and llm_chain.status.last_used:
        skipped = f" (skipped {'; '.join(llm_chain.status.skipped)})" if llm_chain.status.skipped else ""
        console.print(f"[dim]llm via {llm_chain.status.last_used}{skipped}[/]")
    active = _active_commands(router)
    if "radio" in active:
        console.print("[dim]radio playing — Ctrl+C to stop[/]")
        try:
            while "radio" in _active_commands(router):
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    elif active:
        console.print(f"[dim]{', '.join(active)} started — it only runs while `serve` is running[/]")
    router.registry.shutdown()


@app.command("recorder-import")
def recorder_import(
    source: Path = typer.Argument(..., help="Old recorder YAML, e.g. ../pawnai-recorder/.pawnai-recorder.yml"),
    config: Optional[str] = typer.Option(None, "--config", "-c", help="PAWN YAML to write into (default: the one serve loads)"),
    force: bool = typer.Option(False, "--force", help="Replace an existing recorder: section"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask"),
) -> None:
    """Move a standalone pawnai-recorder YAML into PAWN's config as its `recorder:` section.

    Comments are kept, a relative recording.output_dir is made absolute (so takes
    keep landing where they did) and the old file is left untouched.
    """
    from pawn_assistant.configui import yamlio
    from pawn_assistant.configui.assistant import DEFAULT_PATH

    settings = _command_settings(config)
    target = Path(config) if config else (Path(settings.config_path) if settings.config_path else DEFAULT_PATH)
    source = source.expanduser()
    if not source.is_file():
        console.print(f"[red]not found:[/] {source}")
        raise typer.Exit(1)
    base = source.resolve().parent

    def fix(data) -> None:
        rec = data.get("recording")
        out = rec.get("output_dir") if hasattr(rec, "get") else None
        if out and not Path(str(out)).expanduser().is_absolute():
            rec["output_dir"] = str((base / str(out)).resolve()) + "/"
        desktop = data.get("desktop")
        if hasattr(desktop, "pop"):
            desktop.pop("tray", None)  # PAWN's desktop app shows recording state

    if not yes and not typer.confirm(f"Write {source} into {target} as `recorder:`?", default=True):
        console.print("no change")
        return
    try:
        backup = yamlio.import_section(target, "recorder", source, force=force, fix=fix)
    except FileExistsError as exc:
        console.print(f"[yellow]{exc}[/] (use --force to replace it)")
        raise typer.Exit(1) from exc
    console.print(f"[green]imported[/] {source} → {target} [dim](backup {backup})[/dim]" if backup else f"[green]imported[/] {source} → {target}")
    console.print("[dim]Restart serve (or save any recorder setting) to apply.[/dim]")


@app.command("protocol-schema")
def protocol_schema_cmd(
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Write here instead of stdout"),
) -> None:
    """Print the HUD WebSocket protocol as JSON schema (source for the UI's types)."""
    import json as _json

    from pawn_assistant.server.protocol import protocol_schema

    text = _json.dumps(protocol_schema(), indent=2, ensure_ascii=False) + "\n"
    if output is None:
        typer.echo(text, nl=False)
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        console.print(f"wrote {output}")


@app.command("say")
def say(
    text: str = typer.Argument(..., help="Text to speak"),
    config: Optional[str] = typer.Option(None, "--config", "-c", help="YAML config"),
    voice: Optional[str] = typer.Option(None, help="Piper voice id or .onnx path"),
) -> None:
    """Speak text with the configured Piper voice."""
    from pawn_assistant.audio.tts import PiperTTS

    settings = _command_settings(config)
    tts = PiperTTS(
        voice=voice or settings.tts_voice,
        length_scale=settings.tts_length_scale,
        volume=settings.tts_volume,
        idle_unload_s=0,
        speaker_id=settings.tts_speaker_id,
    )
    speech = tts.speak(text)
    console.print(
        f"[dim]{tts.voice}: synth {speech.synth_ms:.0f} ms for {speech.duration_ms:.0f} ms "
        f"audio (rtf {speech.synth_ms / max(1.0, speech.duration_ms):.2f})[/]"
    )


voice_app = typer.Typer(
    name="voice", help="Choose, audition and configure the Piper voice.", no_args_is_help=True
)
app.add_typer(voice_app, name="voice")

_CONFIG_OPT = typer.Option(None, "--config", "-c", help="YAML config")


def _make_tts(settings, voice: str, speed: Optional[float], volume: Optional[float],
              speaker: Optional[int]):
    from pawn_assistant.audio.tts import PiperTTS

    return PiperTTS(
        voice=voice,
        length_scale=speed if speed is not None else settings.tts_length_scale,
        volume=volume if volume is not None else settings.tts_volume,
        idle_unload_s=0,
        speaker_id=speaker if speaker is not None else settings.tts_speaker_id,
    )


def _audition(tts, text: str) -> bool:
    """Speak ``text``; print timings. Returns False when the voice failed to load."""
    try:
        with console.status(f"loading {tts.voice}…"):
            tts.load()
        speech = tts.speak(text)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]{tts.voice}: {exc}[/]")
        return False
    console.print(
        f"[dim]synth {speech.synth_ms:.0f} ms · audio {speech.duration_ms:.0f} ms · "
        f"rtf {speech.synth_ms / max(1.0, speech.duration_ms):.2f}[/]"
    )
    return True


def _default_lang(settings, lang: Optional[str]) -> str:
    return lang or settings.reply_language or "en"


@voice_app.command("current")
def voice_current(config: Optional[str] = _CONFIG_OPT) -> None:
    """Show the configured voice and its settings."""
    from pawn_assistant.audio.voices import is_installed

    s = _command_settings(config)
    console.print(f"voice      [bold cyan]{s.tts_voice}[/]")
    console.print(f"downloaded {'yes' if is_installed(s.tts_voice) or s.tts_voice.endswith('.onnx') else 'no'}")
    console.print(
        f"speed      {s.tts_length_scale} (length_scale; >1 slower)\n"
        f"volume     {s.tts_volume}\n"
        f"speaker_id {s.tts_speaker_id}\n"
        f"config     {s.config_path or '[yellow]none found[/]'}"
    )


@voice_app.command("list")
def voice_list(
    lang: Optional[str] = typer.Option(
        None, "--lang", "-l", help="Language/locale prefix (it, en_GB…). Default: reply_language"
    ),
    all_langs: bool = typer.Option(False, "--all", help="Do not filter by language"),
    quality: Optional[str] = typer.Option(None, "--quality", "-q", help="x_low|low|medium|high"),
    installed: bool = typer.Option(False, "--installed", help="Only downloaded voices"),
    config: Optional[str] = _CONFIG_OPT,
) -> None:
    """List Piper voices from the rhasspy/piper-voices catalog."""
    from pawn_assistant.audio.voices import filter_voices, load_catalog

    settings = _command_settings(config)
    with console.status("loading voice catalog…"):
        voices, online = load_catalog()
    if not online:
        console.print("[yellow]Catalog unreachable — showing locally cached voices only.[/]")
    shown = filter_voices(
        voices,
        lang=None if all_langs else _default_lang(settings, lang),
        quality=quality,
        installed=installed,
    )
    table = Table(title=f"Piper voices ({len(shown)})")
    for col, just in (("id", "left"), ("locale", "left"), ("quality", "left"),
                      ("spk", "right"), ("rate", "right"), ("size", "right"), ("", "left")):
        table.add_column(col, justify=just, no_wrap=True)
    for v in shown:
        mark = "[green]✓ installed[/]" if v.installed else ""
        if v.id == settings.tts_voice:
            mark += " [bold cyan]← current[/]"
        table.add_row(
            v.id, v.locale, v.quality, str(v.speakers), str(v.sample_rate),
            f"{v.size_mb:.0f} MB" if v.size_mb else "—", mark,
        )
    console.print(table)
    console.print(
        "Audition: [cyan]pawn-assistant voice test ID [ID…][/]   "
        "Interactive: [cyan]pawn-assistant voice pick[/]"
    )


@voice_app.command("test")
def voice_test(
    voices: Optional[list[str]] = typer.Argument(
        None, help="Voice ids / .onnx paths (default: the configured voice)"
    ),
    text: Optional[str] = typer.Option(None, "--text", "-t", help="Sentence to speak"),
    long: bool = typer.Option(False, "--long", help="Use the longer built-in sentence"),
    lang: Optional[str] = typer.Option(
        None, "--lang", "-l", help="With --all: audition every voice of this language"
    ),
    all_voices: bool = typer.Option(False, "--all", help="Audition every voice for --lang"),
    quality: Optional[str] = typer.Option(None, "--quality", "-q"),
    speed: Optional[float] = typer.Option(None, "--speed", help="length_scale (>1 slower)"),
    volume: Optional[float] = typer.Option(None, "--volume"),
    speaker: Optional[int] = typer.Option(None, "--speaker", help="Speaker id (multi-speaker)"),
    config: Optional[str] = _CONFIG_OPT,
) -> None:
    """Speak the same sentence with one or more voices for A/B comparison."""
    from pawn_assistant.audio.voices import filter_voices, load_catalog, sample_text

    settings = _command_settings(config)
    ids = list(voices or [])
    if all_voices:
        cat, _ = load_catalog()
        ids += [v.id for v in filter_voices(cat, lang=_default_lang(settings, lang), quality=quality)]
    if not ids:
        ids = [settings.tts_voice]
    phrase = text or sample_text(_default_lang(settings, lang), long=long)
    console.print(f"[dim]“{phrase}”[/]")
    failed = 0
    for vid in ids:
        mark = " [bold cyan](current)[/]" if vid == settings.tts_voice else ""
        console.print(f"[bold]{vid}[/]{mark}")
        if not _audition(_make_tts(settings, vid, speed, volume, speaker), phrase):
            failed += 1
    if failed:
        raise typer.Exit(1)
    if len(ids) > 1:
        console.print("Keep one with: [cyan]pawn-assistant voice use ID[/]")


def _getkey() -> str:
    import sys

    if not sys.stdin.isatty():
        return (sys.stdin.readline() or "q")[:1].lower() or "q"
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        return sys.stdin.read(1).lower()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


@voice_app.command("pick")
def voice_pick(
    lang: Optional[str] = typer.Option(None, "--lang", "-l"),
    quality: Optional[str] = typer.Option(None, "--quality", "-q"),
    installed: bool = typer.Option(False, "--installed", help="Only already-downloaded voices"),
    text: Optional[str] = typer.Option(None, "--text", "-t"),
    config: Optional[str] = _CONFIG_OPT,
) -> None:
    """Browse voices interactively: n/p next/prev, r replay, +/- speed, enter=keep, q=quit."""
    from pawn_assistant.audio.voices import filter_voices, load_catalog, sample_text

    settings = _command_settings(config)
    use_lang = _default_lang(settings, lang)
    with console.status("loading voice catalog…"):
        cat, _ = load_catalog()
    pool = filter_voices(cat, lang=use_lang, quality=quality, installed=installed)
    if not pool:
        console.print(f"[red]No voices match lang={use_lang!r}.[/]")
        raise typer.Exit(1)
    phrase = text or sample_text(use_lang)
    idx = next((i for i, v in enumerate(pool) if v.id == settings.tts_voice), 0)
    speed = settings.tts_length_scale
    speaker: Optional[int] = settings.tts_speaker_id
    play = True
    while True:
        v = pool[idx]
        console.print(
            f"\n[bold cyan]{v.id}[/]  ({idx + 1}/{len(pool)})  speed {speed:.2f}"
            + (f"  speaker {speaker}" if v.speakers > 1 else "")
        )
        if play:
            _audition(_make_tts(settings, v.id, speed, None, speaker if v.speakers > 1 else None), phrase)
        play = True
        console.print("[dim]n/p next/prev · r replay · +/- speed · s speaker · enter keep · q quit[/]")
        key = _getkey()
        if key in ("n", " ", "\x1b"):
            idx = (idx + 1) % len(pool)
        elif key == "p":
            idx = (idx - 1) % len(pool)
        elif key == "r":
            pass
        elif key == "+":
            speed = max(0.5, round(speed - 0.05, 2))  # faster = smaller length_scale
        elif key == "-":
            speed = min(2.0, round(speed + 0.05, 2))
        elif key == "s" and v.speakers > 1:
            speaker = ((speaker or 0) + 1) % v.speakers
        elif key in ("\n", "\r"):
            _save_voice(settings, v.id, speed, speaker if v.speakers > 1 else None, yes=False)
            return
        elif key == "q":
            console.print("no change")
            return
        else:
            play = False


def _save_voice(settings, voice: str, speed: Optional[float], speaker: Optional[int],
                *, yes: bool, volume: Optional[float] = None, path: Optional[str] = None) -> None:
    from pawn_assistant.audio.voices import update_yaml_section

    target = Path(path) if path else (Path(settings.config_path) if settings.config_path else None)
    values: dict = {"voice": voice}
    if speed is not None:
        values["length_scale"] = speed
    if volume is not None:
        values["volume"] = volume
    if speaker is not None:
        values["speaker_id"] = speaker
    if target is None:
        console.print(
            "[yellow]No config file found.[/] Add to your YAML:\n"
            + "tts:\n" + "".join(f"  {k}: {v}\n" for k, v in values.items())
        )
        return
    if not yes and not typer.confirm(f"Write {values} to {target}?", default=True):
        console.print("no change")
        return
    update_yaml_section(target, "tts", values)
    console.print(f"[green]saved[/] tts.voice = [bold]{voice}[/] → {target}")


@voice_app.command("use")
def voice_use(
    voice: str = typer.Argument(..., help="Piper voice id or .onnx path"),
    speed: Optional[float] = typer.Option(None, "--speed", help="length_scale (>1 slower)"),
    volume: Optional[float] = typer.Option(None, "--volume"),
    speaker: Optional[int] = typer.Option(None, "--speaker"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask before writing"),
    no_check: bool = typer.Option(False, "--no-check", help="Skip download/load validation"),
    config: Optional[str] = _CONFIG_OPT,
) -> None:
    """Validate a voice (downloads it) and write it into the YAML config in place."""
    settings = _command_settings(config)
    if not no_check:
        tts = _make_tts(settings, voice, speed, volume, speaker)
        try:
            with console.status(f"downloading/loading {voice}…"):
                tts.load()
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Cannot use {voice}:[/] {exc}")
            raise typer.Exit(1) from exc
    _save_voice(settings, voice, speed, speaker, yes=yes, volume=volume)
    console.print("Restart [cyan]serve[/] to pick it up. Check with: [cyan]pawn-assistant say \"ciao\"[/]")


models_app = typer.Typer(name="models", help="Manage local model downloads.", no_args_is_help=True)
app.add_typer(models_app, name="models")


@models_app.command("pull")
def models_pull(
    config: Optional[str] = typer.Option(None, "--config", "-c", help="YAML config"),
) -> None:
    """Pre-download Whisper, the intent GGUF and the Piper voice."""
    settings = _command_settings(config)
    with console.status(f"faster-whisper {settings.whisper_model}…"):
        from faster_whisper.utils import download_model

        console.print(f"whisper  → {download_model(settings.whisper_model)}")
    if settings.intent_enabled:
        from pawn_assistant.commands.llm import resolve_model_path

        with console.status(f"intent LLM {settings.intent_model}…"):
            console.print(f"intent   → {resolve_model_path(settings.intent_model)}")
    if settings.tts_enabled:
        from pawn_assistant.audio.tts import resolve_voice

        with console.status(f"Piper voice {settings.tts_voice}…"):
            console.print(f"voice    → {resolve_voice(settings.tts_voice)[0]}")


backends_app = typer.Typer(
    name="backends", help="Remote-first (pawn-server) / local-fallback models.", no_args_is_help=True
)
app.add_typer(backends_app, name="backends")


def _hub(config: Optional[str]):
    from pawn_assistant.backends import RemoteHub

    settings = _command_settings(config)
    hub = RemoteHub.from_settings(settings)
    if not hub.cfg.configured:
        console.print("[yellow]no pawn-server configured[/] (backends.server_url or commands.pawn.server_url)")
        raise typer.Exit(1)
    return settings, hub


@backends_app.command("models")
def backends_models(config: Optional[str] = _CONFIG_OPT) -> None:
    """List pawn-server's model catalog; marks the ids picked per role."""
    from pawn_assistant.backends import EdgeError

    _settings, hub = _hub(config)
    try:
        catalog = hub.client.models()
    except EdgeError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1) from exc
    picked = {
        "intent": hub.cfg.intent_model,
        "phrase": hub.cfg.phrase_model,
        "conversation": hub.cfg.conversation_model,
    }
    table = Table(title=f"pawn-server models — {hub.cfg.server_url}")
    for col in ("id", "provider", "roles"):
        table.add_column(col)
    for entry in catalog.get("models") or []:
        mid = str(entry.get("id") or "")
        roles = [r for r, v in picked.items() if v == mid]
        if mid == catalog.get("default"):
            roles.append("server default")
        table.add_row(mid, str(entry.get("provider") or ""), ", ".join(roles))
    console.print(table)
    console.print(
        "[dim]pick per role in YAML: backends.models.intent / backends.models.phrase / "
        "commands.pawn.model (conversation)[/]"
    )


@backends_app.command("check")
def backends_check(config: Optional[str] = _CONFIG_OPT) -> None:
    """Probe pawn-server's edge endpoints: latency and the model that answered."""
    import numpy as np

    from pawn_assistant.backends import EdgeError
    from pawn_assistant.backends.audio import wav_bytes
    from pawn_assistant.commands.registry import CommandRegistry
    from pawn_assistant.commands.llm import build_json_schema, build_system_prompt

    settings, hub = _hub(config)
    c, cfg = hub.client, hub.cfg
    table = Table(title=f"edge check — {cfg.server_url}")
    for col in ("probe", "result", "ms", "model"):
        table.add_column(col)

    def probe(name: str, fn) -> None:
        t0 = time.perf_counter()
        try:
            detail, model = fn()
            table.add_row(name, f"[green]{detail}[/]", f"{(time.perf_counter() - t0) * 1000:.0f}", model or "")
        except EdgeError as exc:
            table.add_row(name, f"[red]{exc}[/]", f"{(time.perf_counter() - t0) * 1000:.0f}", "")

    intents = CommandRegistry(config=settings.commands, state_path=None).intents()
    def _warm():
        models = [m for m in dict.fromkeys((cfg.intent_model, cfg.phrase_model)) if m]
        c.warm(["llm", "tts", "asr"], models=models, asr_model=cfg.asr_model)
        return "ok", ", ".join(models) or None

    probe("health", lambda: (f"{c.health():.0f} ms", None))
    probe("warm", _warm)

    def _intent():
        out = c.intent(build_system_prompt(intents), "che ore sono", build_json_schema(intents), model=cfg.intent_model)
        return str(out.get("content")), out.get("model")

    def _phrase():
        text = "".join(c.phrase([{"role": "user", "content": "Di' ciao in una parola."}], model=cfg.phrase_model, max_tokens=8))
        return text.strip() or "(empty)", cfg.phrase_model or None

    def _asr():
        out = c.asr(wav_bytes(np.zeros(16_000, dtype=np.float32), 16_000), language=cfg.language, model=cfg.asr_model)
        return repr(out.get("text") or ""), out.get("model")

    def _tts():
        pcm = c.speech("ciao", voice=cfg.remote_voice, language=settings.reply_language)
        return f"{len(pcm) // 2 / 24_000:.2f} s audio", "kokoro"

    probe("intent", _intent)
    probe("phrase", _phrase)
    probe("asr", _asr)
    probe("tts", _tts)
    console.print(table)
    console.print(
        f"[dim]order: llm={list(cfg.llm)} tts={list(cfg.tts)} asr={list(cfg.asr)}[/]"
    )


wake_train_app = typer.Typer(
    name="wake-train",
    help="Train a custom openWakeWord ONNX model from your own recordings.",
    no_args_is_help=True,
)
app.add_typer(wake_train_app, name="wake-train")


@wake_train_app.command("init")
def wake_init(
    phrase: str = typer.Argument(..., help='Wake phrase, e.g. "hey pawn"'),
    out: str = typer.Option(
        "wakewords",
        "--out",
        help="Parent directory; creates <out>/<slug>/",
    ),
) -> None:
    """Create a training project folder and manifest."""
    from pawn_assistant.wake_train.project import WakeProject, slugify

    root = Path(out) / slugify(phrase)
    proj = WakeProject.create(root, phrase)
    console.print(f"[bold cyan]Project[/] {proj.root}")
    console.print(f"phrase=[yellow]{proj.phrase}[/]  model=[yellow]{proj.model_name}.onnx[/]")
    console.print(
        "Next:\n"
        f"  pawn-assistant wake-train record-pos --project {proj.root} --device 0 --count 40\n"
        f"  pawn-assistant wake-train record-neg --project {proj.root} --device 0 "
        "--category speech --count 60\n"
        f"  pawn-assistant wake-train record-neg --project {proj.root} --device 0 "
        "--category keyboard --count 40\n"
        f"  pawn-assistant wake-train record-neg --project {proj.root} --device 0 "
        "--category silence --count 30\n"
        f"  pawn-assistant wake-train train --project {proj.root}\n"
        f"  pawn-assistant serve --device 0 --wake-model {proj.model_path}"
    )


@wake_train_app.command("status")
def wake_status(
    project: str = typer.Option(..., "--project", "-p", help="Project directory"),
) -> None:
    """Show clip counts and whether a model exists."""
    from pawn_assistant.wake_train.project import WakeProject

    proj = WakeProject.load(Path(project))
    c = proj.counts()
    console.print(c)


@wake_train_app.command("record-pos")
def wake_record_pos(
    project: str = typer.Option(..., "--project", "-p"),
    device: Optional[int] = typer.Option(None, "--device", "-d"),
    count: int = typer.Option(40, help="Number of positive clips"),
    interval: float = typer.Option(3.5, help="Seconds between takes"),
) -> None:
    """Record positive clips of the wake phrase (hands-free cadence)."""
    from pawn_assistant.wake_train.project import WakeProject
    from pawn_assistant.wake_train.record import record_session

    proj = WakeProject.load(Path(project))
    record_session(
        proj, kind="pos", count=count, device=device, interval=interval
    )


@wake_train_app.command("record-neg")
def wake_record_neg(
    project: str = typer.Option(..., "--project", "-p"),
    device: Optional[int] = typer.Option(None, "--device", "-d"),
    count: int = typer.Option(40, help="Number of negative clips"),
    category: str = typer.Option(
        "speech",
        help="Category folder: speech | keyboard | silence | ambient | music | …",
    ),
    interval: float = typer.Option(2.5, help="Seconds between takes"),
) -> None:
    """Record negative clips (one category at a time)."""
    from pawn_assistant.wake_train.project import WakeProject
    from pawn_assistant.wake_train.record import record_session

    proj = WakeProject.load(Path(project))
    record_session(
        proj,
        kind="neg",
        count=count,
        device=device,
        category=category,
        interval=interval,
    )


@wake_train_app.command("gen-neg")
def wake_gen_neg(
    project: str = typer.Option(..., "--project", "-p"),
    count: int = typer.Option(600, help="Number of synthetic speech clips"),
    category: str = typer.Option("speech_tts", help="Negatives sub-folder"),
    seed: int = typer.Option(0),
) -> None:
    """Synthesize speech negatives with Piper (it + en voices, near-miss words)."""
    from pawn_assistant.wake_train.project import WakeProject
    from pawn_assistant.wake_train.synth_neg import generate_speech_negatives

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    proj = WakeProject.load(Path(project))
    out = generate_speech_negatives(proj, count=count, category=category, seed=seed)
    console.print(f"[green]speech negatives →[/] {out}")


@wake_train_app.command("train")
def wake_train_cmd(
    project: str = typer.Option(..., "--project", "-p"),
    steps: int = typer.Option(4000, help="Training steps"),
    augment: int = typer.Option(4, help="Augmentations per positive clip"),
    out: Optional[str] = typer.Option(
        None, "--out", help="Write the ONNX here instead of <project>/<model_name>.onnx (A/B)"
    ),
) -> None:
    """Embed clips, train classifier, write <model_name>.onnx."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from pawn_assistant.wake_train.project import WakeProject
    from pawn_assistant.wake_train.train_model import train_and_export

    proj = WakeProject.load(Path(project))
    path = train_and_export(
        proj, steps=steps, augment_positives=augment, out=Path(out) if out else None
    )
    console.print(f"[bold green]Model ready[/] {path}")
    console.print(
        f"Test:  pawn-assistant wake-train test --project {proj.root} --device 0\n"
        f"Serve: pawn-assistant serve --device 0 --wake-model {path}"
    )


@wake_train_app.command("inbox")
def wake_inbox_cmd(
    project: str = typer.Option(..., "--project", "-p"),
) -> None:
    """Clips harvested by `serve` (auto-labelled), waiting for review/accept."""
    from pawn_assistant.wake_train.harvest import ACCEPT_TO, inbox_clips

    proj_root = Path(project)
    clips = inbox_clips(proj_root)
    if not clips:
        console.print("inbox empty — run `serve` with this project's model (wake.harvest: auto)")
        return
    table = Table("label", "clips", "score range", "accept →")
    by: dict[str, list[float]] = {}
    for c in clips:
        by.setdefault(c.label, []).append(c.score)
    for label, scores in sorted(by.items()):
        table.add_row(
            label, str(len(scores)), f"{min(scores):.2f}–{max(scores):.2f}",
            {"pos": "positives", "neg": f"negatives/live_{label}"}.get(ACCEPT_TO.get(label) or "", "review"),
        )
    console.print(table)


@wake_train_app.command("review")
def wake_review_cmd(
    project: str = typer.Option(..., "--project", "-p"),
    label: Optional[list[str]] = typer.Option(None, "--label", "-l", help="Only these labels"),
) -> None:
    """Listen to inbox clips: w=wake (positive) · n=not wake · d=delete · r=replay · s=skip · q=quit."""
    from pawn_assistant.audio.beep import play_pcm
    from pawn_assistant.wake_train.harvest import file_clip, inbox_clips
    from pawn_assistant.wake_train.io_wav import load_clip_16k

    root = Path(project)
    clips = inbox_clips(root, label or None)
    if not clips:
        console.print("nothing to review")
        return
    moved = {"pos": 0, "neg": 0, "drop": 0}
    for i, clip in enumerate(clips, 1):
        audio = load_clip_16k(clip.path)
        pcm = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16).tobytes()
        extra = " ".join(f"{k}={v}" for k, v in clip.meta.items() if k in ("text", "intent", "reason"))
        console.print(
            f"\n[bold cyan]{clip.label}[/] {i}/{len(clips)} score {clip.score:.2f}  {extra}"
        )
        while True:
            play_pcm(pcm, 16_000, block=True)
            console.print("[dim]w wake · n not wake · d delete · r replay · s skip · q quit[/]")
            key = _getkey()
            if key == "r":
                continue
            break
        if key == "q":
            break
        kind = {"w": "pos", "y": "pos", "n": "neg", "d": "drop"}.get(key)
        if kind:
            file_clip(root, clip, kind)
            moved[kind] += 1
    console.print(
        f"positives +{moved['pos']} · negatives +{moved['neg']} · deleted {moved['drop']}"
        + ("  → retrain: pawn-assistant wake-train train -p " + project if moved["pos"] or moved["neg"] else "")
    )


@wake_train_app.command("accept")
def wake_accept_cmd(
    project: str = typer.Option(..., "--project", "-p"),
    label: Optional[list[str]] = typer.Option(
        None, "--label", "-l", help="Labels to accept (default: confirmed, barge, false_wake)"
    ),
    min_score: float = typer.Option(
        0.0, help="Only accept clips whose live wake score was at least this"
    ),
) -> None:
    """File auto-labelled inbox clips without listening (trust the outcome label)."""
    from pawn_assistant.wake_train.harvest import ACCEPT_TO, file_clip, inbox_clips

    root = Path(project)
    wanted = label or [k for k, v in ACCEPT_TO.items() if v]
    moved = {"pos": 0, "neg": 0}
    review_only = sorted({lb for lb in wanted if ACCEPT_TO.get(lb) is None})
    for lb in review_only:
        console.print(f"[yellow]{lb} needs a listen[/] (wake-train review -l {lb})")
    for clip in inbox_clips(root, wanted):
        kind = ACCEPT_TO.get(clip.label)
        if kind is None:
            continue
        if clip.score < min_score:
            continue
        file_clip(root, clip, kind)
        moved[kind] += 1
    console.print(f"positives +{moved['pos']} · negatives +{moved['neg']}")


@wake_train_app.command("calibrate")
def wake_calibrate_cmd(
    project: str = typer.Option(..., "--project", "-p"),
    model: Optional[str] = typer.Option(None, help="ONNX to score (default: project model)"),
    max_fpr: float = typer.Option(0.0, help="Allowed share of negatives over threshold"),
    margin: float = typer.Option(0.05, help="Headroom above the negatives' tail"),
    write: Optional[str] = typer.Option(
        None, "--write", help="YAML config to update (wake.threshold, barge_in.threshold)"
    ),
) -> None:
    """Score every clip like `serve` does and suggest wake / barge-in thresholds."""
    from pawn_assistant.wake_train.calibrate import calibrate, rates
    from pawn_assistant.wake_train.project import WakeProject

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    proj = WakeProject.load(Path(project))
    path = Path(model) if model else proj.model_path
    if not path.exists():
        console.print(f"[red]Missing model[/] {path}")
        raise typer.Exit(1)
    cal = calibrate(proj, model_path=path, max_fpr=max_fpr, margin=margin)

    table = Table("threshold", "recall (train)", "FP (train)", "recall (inbox)", "FP (inbox)")
    for thr in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8, cal.threshold):
        tr, tf = rates(cal.train.pos, cal.train.neg, thr)
        ir, inf = rates(cal.inbox.pos, cal.inbox.neg, thr)
        style = "bold green" if thr == cal.threshold else ""
        table.add_row(
            f"[{style}]{thr:.2f}[/]" if style else f"{thr:.2f}",
            f"{100 * tr:.0f}%", f"{tf}/{len(cal.train.neg)}",
            f"{100 * ir:.0f}%" if cal.inbox.pos else "–",
            f"{inf}/{len(cal.inbox.neg)}" if cal.inbox.neg else "–",
        )
    console.print(table)
    for title, rows in (("hardest negatives", cal.train.worst_neg + cal.inbox.worst_neg),
                        ("weakest positives", cal.train.worst_pos + cal.inbox.worst_pos)):
        rows = sorted(rows, reverse=title.startswith("hardest"))[:5]
        if rows:
            console.print(f"[dim]{title}:[/] " + ", ".join(f"{Path(p).name} {s:.2f}" for s, p in rows))
    console.print(
        f"suggested wake.threshold [bold]{cal.threshold:.2f}[/] (recall {100 * cal.recall:.0f}%, "
        f"{cal.false_positives}/{cal.negatives} negatives over) · barge_in.threshold "
        f"[bold]{cal.barge_threshold:.2f}[/]"
    )
    if not cal.inbox.pos and not cal.inbox.neg:
        console.print("[dim]train clips only — optimistic; harvest live clips for an honest check[/]")
    if write:
        from pawn_assistant.audio.voices import update_yaml_section

        cfg = Path(write)
        update_yaml_section(cfg, "wake", {"threshold": cal.threshold})
        update_yaml_section(cfg, "barge_in", {"threshold": cal.barge_threshold})
        console.print(f"[green]wrote[/] {cfg}")


@wake_train_app.command("test")
def wake_test_cmd(
    project: str = typer.Option(..., "--project", "-p"),
    device: Optional[int] = typer.Option(None, "--device", "-d"),
    seconds: float = typer.Option(30.0, help="How long to monitor"),
    threshold: float = typer.Option(0.5, help="Score highlight threshold"),
    model: Optional[str] = typer.Option(
        None, help="Override ONNX path (default: project model)"
    ),
) -> None:
    """Live-score the trained model from the mic."""
    from pawn_assistant.wake_train.project import WakeProject
    from pawn_assistant.wake_train.train_model import live_test

    proj = WakeProject.load(Path(project))
    path = Path(model) if model else proj.model_path
    if not path.exists():
        console.print(f"[red]Missing model[/] {path}")
        raise typer.Exit(1)
    live_test(path, device=device, seconds=seconds, threshold=threshold)



# --------------------------------------------------------------- echo cancel

def _admin(server: Optional[str], token: Optional[str], config: Optional[str]):
    """Shared-token client: --server/--token, else commands.pawn.server_url/token."""
    from pawn_assistant.server_api import AdminClient

    pawn_cfg = (_command_settings(config).commands or {}).get("pawn") or {}
    url = server or str(pawn_cfg.get("server_url") or "")
    tok = token or str(pawn_cfg.get("token") or "")
    if not url:
        console.print("[red]✗[/] no pawn-server URL (--server or commands.pawn.server_url)")
        raise typer.Exit(1)
    return AdminClient(url, tok)


def _device_client(config: Optional[str]):
    from pawn_assistant.server_api import DeviceClient, load_identity

    ident = load_identity((_command_settings(config).commands or {}).get("device") or {})
    if ident is None:
        console.print("[red]✗[/] not registered — run [cyan]pawn-assistant device register[/]")
        raise typer.Exit(1)
    return DeviceClient(ident)


@wake_train_app.command("pull")
def wake_pull_cmd(
    project: str = typer.Option(..., "--project", "-p"),
    label: Optional[list[str]] = typer.Option(None, "--label", "-l", help="Only these labels"),
    server: Optional[str] = typer.Option(None, help="pawn-server URL (default commands.pawn.server_url)"),
    token: Optional[str] = typer.Option(None, help="Shared API token (default commands.pawn.token)"),
    config: Optional[str] = _CONFIG_OPT,
) -> None:
    """Download wake clips other assistants uploaded into this project's inbox."""
    from pawn_assistant.server_api import ServerError
    from pawn_assistant.wake_train.sync import pull_clips

    try:
        rep = pull_clips(_admin(server, token, config), Path(project), labels=label or None)
    except ServerError as exc:
        console.print(f"[red]✗[/] {exc}")
        raise typer.Exit(1) from exc
    console.print(f"pulled {rep.added} · already had {rep.skipped} · failed {rep.failed}")
    if rep.added:
        console.print(f"next: pawn-assistant wake-train review -p {project}")


@wake_train_app.command("push")
def wake_push_cmd(
    project: str = typer.Option(..., "--project", "-p"),
    label: Optional[list[str]] = typer.Option(None, "--label", "-l"),
    config: Optional[str] = _CONFIG_OPT,
) -> None:
    """Upload this laptop's harvested inbox clips to pawn-server."""
    from pawn_assistant.wake_train.sync import push_clips

    rep = push_clips(_device_client(config), Path(project), labels=label or None)
    console.print(f"uploaded {rep.added} · skipped {rep.skipped} · failed {rep.failed}")


@wake_train_app.command("publish")
def wake_publish_cmd(
    model: str = typer.Option(..., "--model", "-m", help="Trained .onnx"),
    notes: str = typer.Option("", help="What changed in this model"),
    version: str = typer.Option("", help="Version label (default: timestamp)"),
    wake_threshold: Optional[float] = typer.Option(None, help="Suggested wake.threshold (from calibrate)"),
    barge_threshold: Optional[float] = typer.Option(None, help="Suggested barge_in.threshold"),
    server: Optional[str] = typer.Option(None),
    token: Optional[str] = typer.Option(None),
    config: Optional[str] = _CONFIG_OPT,
) -> None:
    """Make a trained model pawn-server's active wake model (every assistant downloads it)."""
    from pawn_assistant.server_api import ServerError
    from pawn_assistant.wake_train.sync import publish_model

    levels = {k: v for k, v in (("wake", wake_threshold), ("barge_in", barge_threshold)) if v is not None}
    try:
        info = publish_model(_admin(server, token, config), Path(model), notes=notes, version=version, thresholds=levels)
    except ServerError as exc:
        console.print(f"[red]✗[/] {exc}")
        raise typer.Exit(1) from exc
    console.print(f"[bold green]published[/] {info['version']} sha {info['sha256'][:12]}")


device_app = typer.Typer(name="device", help="Register this laptop with pawn-server.", no_args_is_help=True)
app.add_typer(device_app, name="device")


@device_app.command("register")
def device_register(
    name: str = typer.Option("laptop", help="Name shown in the portal and to the agent"),
    server: Optional[str] = typer.Option(None, help="pawn-server URL (default commands.pawn.server_url)"),
    token: Optional[str] = typer.Option(None, help="Shared API token, used once (default commands.pawn.token)"),
    device_id: Optional[str] = typer.Option(None, "--device-id", help="Already registered in the portal: its id"),
    device_token: Optional[str] = typer.Option(None, "--device-token", help="…and the token the portal showed"),
    config: Optional[str] = _CONFIG_OPT,
) -> None:
    """Register (or store a portal registration) and write device.json."""
    from pawn_assistant.server_api import (
        DESKTOP_CAPABILITIES,
        DeviceClient,
        DeviceIdentity,
        ServerError,
        register_device,
    )

    pawn_cfg = (_command_settings(config).commands or {}).get("pawn") or {}
    url = (server or str(pawn_cfg.get("server_url") or "")).rstrip("/")
    if not url:
        console.print("[red]✗[/] no pawn-server URL (--server or commands.pawn.server_url)")
        raise typer.Exit(1)
    try:
        if device_id and device_token:
            ident = DeviceIdentity(url, device_id, device_token, name)
            DeviceClient(ident).update(capabilities=list(DESKTOP_CAPABILITIES))
        else:
            ident = register_device(url, token or str(pawn_cfg.get("token") or ""), name)
    except ServerError as exc:
        console.print(f"[red]✗[/] {exc}")
        raise typer.Exit(1) from exc
    path = ident.save()
    console.print(f"[bold green]registered[/] {ident.name} ({ident.device_id}) → {path}")
    console.print("[dim]restart `pawn-assistant serve` to open the command stream[/dim]")


@device_app.command("status")
def device_status(config: Optional[str] = _CONFIG_OPT) -> None:
    """Show this laptop's registration as pawn-server sees it."""
    from pawn_assistant.server_api import ServerError

    client = _device_client(config)
    try:
        info = client.info()
    except ServerError as exc:
        console.print(f"[red]✗[/] {exc}")
        raise typer.Exit(1) from exc
    table = Table("field", "value")
    for key in ("name", "kind", "device_id", "capabilities", "presence", "last_seen"):
        table.add_row(key, str(info.get(key)))
    console.print(table)


@device_app.command("forget")
def device_forget(
    config: Optional[str] = _CONFIG_OPT,
    local_only: bool = typer.Option(False, help="Only delete device.json, keep the server entry"),
) -> None:
    """Revoke this laptop on pawn-server and delete device.json."""
    from pawn_assistant.server_api import ServerError, identity_path

    if not local_only:
        try:
            _device_client(config).forget()
        except ServerError as exc:
            console.print(f"[yellow]server:[/] {exc}")
    identity_path().unlink(missing_ok=True)
    console.print("forgotten")


aec_app = typer.Typer(
    name="aec", help="Echo cancellation (PipeWire) for barge-in.", no_args_is_help=True
)
app.add_typer(aec_app, name="aec")


@aec_app.command("check")
def aec_check(
    config: Optional[str] = _CONFIG_OPT,
    fix: bool = typer.Option(
        False, "--fix", help="Switch the sound card to a duplex profile if there is no mic source"
    ),
    test: bool = typer.Option(
        False, "--test", help="Load module-echo-cancel briefly and unload it again"
    ),
) -> None:
    """Can PAWN cancel its own voice? Shows what is missing and how to fix it."""
    from pawn_assistant.audio import aec
    from pawn_assistant.config import load_settings

    settings = load_settings(config)
    cfg = aec.AECSettings.from_mapping(settings.aec)
    try:
        state = aec.pulse_state()
    except aec.AECUnavailable as exc:
        console.print(f"[red]✗[/] {exc}")
        raise typer.Exit(1) from exc
    ok = "PipeWire" in state.server
    console.print(f"{'[green]✓' if ok else '[yellow]![/]'}[/] server: {state.server}")
    mics = aec.mic_sources(state, exclude=(cfg.source_name,))
    if not mics:
        console.print("[red]✗[/] no microphone source in PipeWire (card on an output-only profile)")
        profiles = aec.duplex_profiles()
        if not profiles:
            console.print("  no duplex profile available on any card")
            raise typer.Exit(1)
        card, profile, desc = profiles[0]
        console.print(f"  current: {aec.active_profile(card) or '?'}")
        console.print(f"  duplex:  {profile} ({desc})")
        if not fix:
            console.print(f"  fix: [bold]pactl set-card-profile {card} {profile}[/] (or --fix)")
            console.print(
                "  then use audio.device: pulse — a raw hw:X,Y mic would hold the device"
            )
            raise typer.Exit(1)
        aec.set_profile(card, profile)
        console.print(f"[green]✓[/] switched {card} → {profile}")
        state = aec.pulse_state()
        mics = aec.mic_sources(state, exclude=(cfg.source_name,))
        if not mics:
            console.print("[red]✗[/] still no mic source (is another app holding hw:X,Y?)")
            raise typer.Exit(1)
    console.print(f"[green]✓[/] mic sources: {', '.join(mics)}")
    console.print(f"  default sink: {state.default_sink}")
    console.print(
        f"  config: aec.enabled={cfg.enabled} method={cfg.method} "
        f"barge_in={settings.barge_in_enabled} threshold={settings.barge_threshold:.2f}"
    )
    if not test:
        if not cfg.enabled:
            console.print("  enable with [bold]aec: {enabled: true}[/] in the YAML")
        return
    ec = aec.EchoCancel(cfg)
    try:
        ec.start()
        console.print(
            f"[green]✓[/] module-echo-cancel up: {cfg.source_name} ← {ec.source_master or '(existing)'}"
        )
    except aec.AECUnavailable as exc:
        console.print(f"[red]✗[/] {exc}")
        raise typer.Exit(1) from exc
    finally:
        ec.stop()


def main() -> None:
    app()


if __name__ == "__main__":
    main()
