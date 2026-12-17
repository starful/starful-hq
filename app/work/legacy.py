"""옛 자동 진행 (2026-12-16): the team line that ran by itself before playbooks — PR made automatically → review →
fixes → review again → merge → deploy (autoship.next_step), and the run queue starting queued team work
(workqueue.next_item). Every step calls Claude, and the review/fix rounds burned the Claude limit.

Off unless switched on in HQ (실행 큐 팝업). Sites that already run on playbooks never use it, switch or not.
"""

from __future__ import annotations

import json
from typing import Any

from app.paths import HQ_ROOT

PATH = HQ_ROOT / "data" / "legacy_line.json"


def _read() -> dict[str, Any]:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def on() -> bool:
    return bool(_read().get("on", False))


def set_on(value: bool) -> str:
    from app import snapshot
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps({"on": bool(value), "at": snapshot.now_stamp()}, ensure_ascii=False), encoding="utf-8")
    return "옛 자동 진행을 켰어요 (플레이북 사이트는 빼고)" if value else "옛 자동 진행을 껐어요"


def runs(site_id: str | None = None) -> bool:
    """Does the old line run for this site (the current one if None)?"""
    if not on():
        return False
    from app import sites
    from app.work import playbook
    sid = site_id or sites.current_id()
    return not any(v.get("site") == sid for v in playbook.PLAYBOOKS.values())
