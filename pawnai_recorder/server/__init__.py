"""Local HTTP service for the Obsidian recorder client."""

from .catalog import load_catalog, overlay_live
from .http import parse_bind, serve
from .service import ApiError, RecorderService

__all__ = [
    "ApiError",
    "RecorderService",
    "load_catalog",
    "overlay_live",
    "parse_bind",
    "serve",
]
