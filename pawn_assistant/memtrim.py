"""Give freed model memory back to the OS after an idle unload.

Dropping the last reference to a Whisper / llama.cpp / Piper model frees its
buffers, but glibc keeps them in its arenas (one per thread that allocated, and
the pipeline runs many threads), so RSS stays at the high-water mark and every
reload stacks on top. ``malloc_trim(0)`` returns the free pages.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import gc
import logging
import os
import sys
import threading
from typing import Any

logger = logging.getLogger(__name__)

# mallopt(M_ARENA_MAX): glibc otherwise allows 8 arenas per core, each holding
# its own freed pages. The audio pipeline is not allocation-heavy enough to
# need more than a couple.
_M_ARENA_MAX = -8
DEFAULT_ARENAS = 2

_libc: Any | None = None
_libc_lock = threading.Lock()
_libc_checked = False


def _glibc() -> Any | None:
    if not sys.platform.startswith("linux"):
        return None
    try:
        return ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
    except OSError:
        return None


def limit_arenas(arenas: int = DEFAULT_ARENAS) -> bool:
    """Cap glibc malloc arenas, unless ``MALLOC_ARENA_MAX`` is already set.

    Call once at startup, before worker threads exist. True when applied."""
    if os.environ.get("MALLOC_ARENA_MAX"):
        return False
    lib = _glibc()
    try:
        mallopt = lib.mallopt if lib is not None else None
    except AttributeError:  # not glibc
        mallopt = None
    if mallopt is None:
        return False
    mallopt.argtypes = [ctypes.c_int, ctypes.c_int]
    mallopt.restype = ctypes.c_int
    return bool(mallopt(_M_ARENA_MAX, int(arenas)))


def _malloc_trim() -> Any | None:
    global _libc, _libc_checked
    with _libc_lock:
        if not _libc_checked:
            _libc_checked = True
            lib = _glibc()
            try:
                fn = lib.malloc_trim if lib is not None else None  # glibc only
            except AttributeError:
                fn = None
            if fn is not None:
                fn.argtypes = [ctypes.c_size_t]
                fn.restype = ctypes.c_int
            _libc = fn
        return _libc


def release_memory(reason: str = "") -> None:
    """Collect cycles, then hand free heap pages back to the OS (best effort)."""
    try:
        gc.collect()
        trim = _malloc_trim()
        if trim is not None:
            trim(0)
            logger.debug("released memory%s", f" after {reason}" if reason else "")
    except Exception:
        logger.debug("memory release failed", exc_info=True)
