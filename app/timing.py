"""Timing lines for slow pages (2026-12-03).

Read them in the terminal that runs ./start.sh, lines start with `[timing]`.
- `with step("name"):` logs the block when it took at least `min_sec`.
- `request_begin()` / `request_end()` log one web request and how many others were still running.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Iterator

_LOCK = threading.Lock()
_INFLIGHT = 0


def start() -> float:
    return time.perf_counter()


def log(name: str, t0: float, min_sec: float = 0.0) -> None:
    dt = time.perf_counter() - t0
    if dt >= min_sec:
        print(f"[timing] {name} {dt:.2f}s", flush=True)


@contextmanager
def step(name: str, min_sec: float = 0.0) -> Iterator[None]:
    t0 = start()
    try:
        yield
    finally:
        log(name, t0, min_sec)


def request_begin() -> float:
    global _INFLIGHT
    with _LOCK:
        _INFLIGHT += 1
    return start()


def request_end(name: str, t0: float, min_sec: float = 0.0) -> None:
    global _INFLIGHT
    with _LOCK:
        _INFLIGHT -= 1
        others = _INFLIGHT
    dt = time.perf_counter() - t0
    if dt >= min_sec:
        print(f"[timing] request {name} {dt:.2f}s (other requests still running: {others})", flush=True)
