"""Which files each job changed (2026-12-06).

A PR used to take every change in the site folder, so files no job meant to ship went along
(okramen PR #84·#86: the visitor log DB). Now each file job records the files it changed, and the
PR takes only those. Anything else that is dirty is a stray: it is left alone, and no PR opens until a person deals with it.

Per site: data/sites/<id>/job_files.json  {"files": {path: {"task", "at"}}}
Until the first job records here (rollout), nothing is treated as a stray.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from app import sites

_NAME = "job_files.json"


def _path(site_id: str | None = None) -> Path:
    return Path(sites.data_path(_NAME, site_id) if site_id else sites.data_path(_NAME))


def _read(site_id: str | None = None) -> dict[str, Any] | None:
    try:
        data = json.loads(_path(site_id).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write(data: dict[str, Any], site_id: str | None = None) -> None:
    p = _path(site_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _skip(path: str) -> bool:
    from app import snapshot
    from app.work import handoff
    low = path.lower()
    return (path == handoff.NAME or snapshot.is_generated(path) or "__pycache__" in path or ".pytest_cache" in path
            or low.endswith((".ds_store", ".sqlite3", ".sqlite3-journal", ".sqlite3-wal", ".sqlite3-shm", ".db", ".log", ".pyc")))


def changed_since(repo: Path | str, since: float) -> list[str]:
    """Dirty paths in repo written at or after `since` (the owner's own files left out)."""
    from app import snapshot
    out = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(repo), "status", "--porcelain",
                          "--untracked-files=all"], capture_output=True, text=True, timeout=60).stdout
    owner = set(snapshot.owner_wip())
    found: list[str] = []
    for ln in out.splitlines():
        code, path = ln[:2], ln[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if not path or path in owner or _skip(path):
            continue
        full = Path(repo) / path
        try:
            if full.exists() and full.stat().st_mtime < since:
                continue
        except OSError:
            continue
        if code.strip() == "D" or full.exists():
            found.append(path)
    return found


def record(paths: list[str], task: str) -> None:
    data = _read() or {"files": {}}
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for p in paths:
        data["files"][p] = {"task": task, "at": now}
    _write(data)


def forget(paths: list[str]) -> None:
    data = _read()
    if not data:
        return
    for p in paths:
        data["files"].pop(p, None)
    _write(data)


def known() -> set[str] | None:
    """Files jobs recorded since the last PR, or None before the first record (rollout)."""
    data = _read()
    return None if data is None else set((data.get("files") or {}).keys())


def strays(dirty: list[str]) -> list[str]:
    """Dirty files no job recorded. Empty during rollout."""
    mine = known()
    if mine is None:
        return []
    from app.work import handoff
    return [p for p in dirty if p not in mine and p != handoff.NAME and "__pycache__" not in p]


def clear() -> None:
    """The recorded files went into a PR: start a fresh list (the list itself stays, so strays keep being caught)."""
    if _read() is not None:
        _write({"files": {}})
