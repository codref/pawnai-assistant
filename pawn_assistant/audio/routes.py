"""Mic + speaker combos ("audio routes") guessed from PipeWire hardware info.

A route pairs one real sink with one real mic source of the *same card*: a USB
headset, a USB speakerphone, the laptop's built-in codec. Picking one steers
only PAWN (its capture opens the route's mic source by name, its playback via
:mod:`pawn_assistant.audio.routing`); the desktop defaults stay untouched.

Monitors, null-sinks (e.g. the recorder's ``combined_io``) and PAWN's own
echo-cancel nodes are not hardware and never form a route.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from pawn_assistant.audio.aec import AECUnavailable, _pactl

AUTO = "auto"

_SPEAKERPHONE = re.compile(r"speak(?!er)|conference|speakerphone|(?<!head)phone\b|puck", re.I)
_HEADSET = re.compile(r"headset|headphone|\bhs\b|earbud|buds|evolve|engage|h\d{3}", re.I)
_DESC_NOISE = re.compile(r"(\s+(analog|digital|stereo|mono|fallback|surround[\w.]*|multichannel))+\s*$", re.I)
_INTERNAL_MIC = re.compile(r"dmic|digital mic|internal|built-?in", re.I)
PCM_ID_KEY = "pawn.alsa.pcm_id"


@dataclass
class AudioRoute:
    id: str  # stable card key, survives replug / index changes
    label: str  # human name, e.g. "Jabra Speak2 55 MS"
    kind: str  # speakerphone | headset | headphones | builtin | other
    sink: str  # PipeWire sink node name
    source: str  # PipeWire source node name
    sink_label: str = ""
    source_label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _props(node: dict) -> dict:
    p = node.get("properties")
    return p if isinstance(p, dict) else {}


def _is_hardware(node: dict, exclude: Iterable[str]) -> bool:
    name = str(node.get("name") or "")
    p = _props(node)
    if not name or name in set(exclude) or name.endswith(".monitor"):
        return False
    if p.get("device.class") == "monitor":
        return False
    # Null-sinks / loopbacks / filters have no backing device.
    return bool(p.get("alsa.card") or p.get("api.bluez5.address") or p.get("device.name"))


def _card_key(node: dict) -> str:
    p = _props(node)
    dev = str(p.get("device.name") or "")
    if dev:
        return re.sub(r"^(alsa_card|bluez_card)\.", "", dev)
    if p.get("device.bus_path"):
        return str(p["device.bus_path"])
    name = str(node.get("name") or "")
    # alsa_output.<card>.<profile> / alsa_input.<card>.<profile>
    m = re.match(r"^(?:alsa|bluez)_(?:output|input)\.(.+?)(?:\.[^.]+)?$", name)
    return m.group(1) if m else name


def _clean(desc: str) -> str:
    out = _DESC_NOISE.sub("", desc or "")
    return re.sub(r"\s{2,}", " ", out).strip(" -·") or desc


def _guess_kind(sink: dict, source: dict) -> str:
    sp, so = _props(sink), _props(source)
    for p in (sp, so):
        ff = str(p.get("device.form_factor") or "").lower()
        if ff in ("speaker", "speakerphone", "handsfree", "hands-free"):
            return "speakerphone"
        if ff in ("headset",):
            return "headset"
        if ff in ("headphone", "headphones"):
            return "headphones"
        if ff == "internal":
            return "builtin"
    text = " ".join(
        str(x or "")
        for x in (
            sink.get("name"), sink.get("description"), sp.get("device.description"),
            sp.get("alsa.card_name"), source.get("description"),
        )
    )
    if _SPEAKERPHONE.search(text):
        return "speakerphone"
    if _HEADSET.search(text):
        return "headset"
    bus = str(sp.get("device.bus") or so.get("device.bus") or "").lower()
    if bus == "bluetooth" or sp.get("api.bluez5.address"):
        return "headset"
    if bus == "pci":
        return "builtin"
    if bus == "usb":
        # A mono mic on a USB card is almost always a headset boom mic.
        channels = so.get("audio.channels") or len(str(source.get("channel_map") or "x").split(","))
        return "headset" if str(channels) == "1" else "other"
    return "other"


def _label(sink: dict, kind: str) -> str:
    p = _props(sink)
    base = str(p.get("device.description") or sink.get("description") or sink.get("name") or "")
    if kind == "builtin":
        return "Built-in"
    return _clean(base)


def _rank(node: dict) -> tuple:
    """Prefer an available, non-fallback profile node on a card with several."""
    name = str(node.get("name") or "")
    port = str(node.get("active_port") or "")
    return ("fallback" in name, "hdmi" in name.lower() or "hdmi" in port.lower(), name)


def _active_port(node: dict) -> dict:
    active = node.get("active_port")
    for port in node.get("ports") or []:
        if isinstance(port, dict) and port.get("name") == active:
            return port
    return {}


def _source_rank(node: dict) -> tuple:
    """Mic pick on a card with several: a plugged-in, internal one first.

    A laptop codec exposes the headset jack (silent when nothing is plugged) next
    to the built-in mic array; under the Pro Audio profile only the ALSA PCM id
    ("HDA Analog" vs "DMIC Raw") tells them apart."""
    port = _active_port(node)
    text = " ".join(
        str(x or "")
        for x in (_props(node).get(PCM_ID_KEY), node.get("active_port"), port.get("description"))
    )
    unplugged = port.get("availability") == "not available"
    return (unplugged, not _INTERNAL_MIC.search(text), *_rank(node))


def guess_routes(
    sinks: list[dict], sources: list[dict], exclude: Iterable[str] = ()
) -> list[AudioRoute]:
    """Pair real sinks and mic sources by card (pure: feed it ``pactl -f json``)."""
    exclude = tuple(exclude)
    by_card: dict[str, dict[str, list[dict]]] = {}
    for kind, nodes in (("sink", sinks), ("source", sources)):
        for node in nodes or []:
            if isinstance(node, dict) and _is_hardware(node, exclude):
                by_card.setdefault(_card_key(node), {"sink": [], "source": []})[kind].append(node)

    routes: list[AudioRoute] = []
    for key, pair in by_card.items():
        if not pair["sink"] or not pair["source"]:
            continue
        sink = sorted(pair["sink"], key=_rank)[0]
        source = sorted(pair["source"], key=_source_rank)[0]
        kind = _guess_kind(sink, source)
        routes.append(
            AudioRoute(
                id=key,
                label=_label(sink, kind),
                kind=kind,
                sink=str(sink["name"]),
                source=str(source["name"]),
                sink_label=str(sink.get("description") or ""),
                source_label=str(source.get("description") or ""),
            )
        )
    # Built-in last: the external devices are what you switch between.
    routes.sort(key=lambda r: (r.kind == "builtin", r.label.lower()))
    return routes


def list_routes(exclude: Iterable[str] = ()) -> list[AudioRoute]:
    """Current routes from pipewire-pulse; raises :class:`AECUnavailable` without pactl."""
    if not shutil.which("pactl"):
        raise AECUnavailable("pactl not found (install pipewire-pulse / libpulse)")
    try:
        sinks = json.loads(_pactl("-f", "json", "list", "sinks") or "[]")
        sources = json.loads(_pactl("-f", "json", "list", "sources") or "[]")
    except json.JSONDecodeError as exc:
        raise AECUnavailable(f"pactl JSON output unreadable: {exc}") from exc
    annotate_pcm_ids(sources)
    return guess_routes(sinks, sources, exclude)


def annotate_pcm_ids(sources: list[dict], proc: Path = Path("/proc/asound")) -> None:
    """Add each ALSA source's PCM id (e.g. "DMIC Raw") as ``PCM_ID_KEY``."""
    for node in sources or []:
        p = _props(node) if isinstance(node, dict) else {}
        card, dev = p.get("alsa.card"), p.get("alsa.device")
        if card is None or dev is None or PCM_ID_KEY in p:
            continue
        try:
            info = (proc / f"card{card}" / f"pcm{dev}c" / "info").read_text()
        except OSError:
            continue
        m = re.search(r"^id:\s*(.*)$", info, re.M)
        if m:
            p[PCM_ID_KEY] = m.group(1).strip()


def find_route(routes: list[AudioRoute], route_id: str) -> Optional[AudioRoute]:
    return next((r for r in routes if r.id == route_id), None)
