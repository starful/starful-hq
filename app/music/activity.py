"""Music-room edits that are running (or just finished) — shown in the 「지금 · 이벤트」 card.

In-memory only: a restart clears it. Finished rows stay for a short while so the
result line ("적용 n곡 · 실패 n") can be read before it drops off.
"""

from __future__ import annotations

import itertools
import threading
import time
from typing import Any

KEEP_DONE_SEC = 90

_LOCK = threading.Lock()
_SEQ = itertools.count(1)
_ITEMS: dict[int, dict[str, Any]] = {}


def begin(label: str) -> int:
    with _LOCK:
        key = next(_SEQ)
        _ITEMS[key] = {
            "id": key,
            "label": label,
            "line": f"{label} 중…",
            "running": True,
            "state": "work",
            "at": time.time(),
        }
        return key


def end(key: int, line: str, state: str = "done") -> None:
    with _LOCK:
        item = _ITEMS.get(key)
        if item:
            item.update(running=False, line=line, state=state, at=time.time())


def snapshot() -> list[dict[str, Any]]:
    now = time.time()
    with _LOCK:
        for key in [k for k, v in _ITEMS.items() if not v["running"] and now - v["at"] > KEEP_DONE_SEC]:
            del _ITEMS[key]
        return [dict(v) for v in _ITEMS.values()]
