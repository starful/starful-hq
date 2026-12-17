"""자동 진행: changes → PR → review → merge → deploy, without anyone pressing a button.

After every job of a site ends (jobs.run → kick) and every few minutes (start_loop), next_step() looks at where the
site stands and hands the next piece of work to the right team — one step at a time, only when nobody is still
working on that site (so a batch of writers ends up in one PR):
  uncommitted changes, no open PR          → 기획팀 PR 만들기 (issue_pr; the owner's own WIP still blocks it)
  open PR, not reviewed                    → 개발팀 리뷰 (review_and_merge; merges by itself when it passes)
  open PR, reviewed OK, not merged         → 개발팀 머지
  open PR, review asks for fixes           → 마케팀 / 개발팀 고치기 (up to workers.MAX_FIX_ROUNDS, then the PR is closed)
  merged, not deployed                     → 개발팀 배포
  deployed                                 → 현황 「올렸어요 · 시각」(확인 버튼 없음)

On/off is per office (floor): data/autoship.json → offices.<id>.on. checked_at는 사이트별(표시용·하위 호환).
"""

from __future__ import annotations
from app.paths import HQ_ROOT

import json
import threading
import time
from pathlib import Path
from typing import Any

from app import sites
ROOT = HQ_ROOT  # starful-hq/ (data lives next to app/)
STATE_PATH = ROOT / "data" / "autoship.json"
LOOP_SEC = 180
KICK_DELAY = 4.0
_LOCK = threading.Lock()


def _office_id(site_id: str | None = None) -> str:
    sid = site_id or sites.current_id()
    try:
        return sites.SITES[sid].office
    except KeyError:
        return sites.current().office


def _read_raw() -> dict[str, Any]:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _migrate(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize to {offices: {oid: {on}}, sites: {sid: {checked_at}}}."""
    if isinstance(raw.get("offices"), dict) and isinstance(raw.get("sites"), dict):
        return {"offices": dict(raw["offices"]), "sites": dict(raw["sites"])}

    offices: dict[str, Any] = {}
    site_checked: dict[str, Any] = {}
    legacy_on: dict[str, list[bool]] = {}

    # Already partially migrated
    if isinstance(raw.get("offices"), dict):
        for oid, blk in raw["offices"].items():
            if isinstance(blk, dict):
                offices[str(oid)] = {"on": bool(blk.get("on", False))}

    for key, blk in raw.items():
        if key in ("offices", "sites") or not isinstance(blk, dict):
            continue
        if key in sites.OFFICES:
            offices.setdefault(key, {})["on"] = bool(blk.get("on", False))
            continue
        if key in sites.SITES:
            if "checked_at" in blk and blk["checked_at"]:
                site_checked[key] = {"checked_at": str(blk["checked_at"])}
            if "on" in blk:
                oid = sites.SITES[key].office
                legacy_on.setdefault(oid, []).append(bool(blk["on"]))

    if isinstance(raw.get("sites"), dict):
        for sid, blk in raw["sites"].items():
            if isinstance(blk, dict) and blk.get("checked_at"):
                site_checked[str(sid)] = {"checked_at": str(blk["checked_at"])}

    for oid in sites.OFFICES:
        if oid in offices:
            continue
        votes = legacy_on.get(oid) or []
        # Floor on unless every known site vote was off
        offices[oid] = {"on": True if not votes else any(votes)}

    return {"offices": offices, "sites": site_checked}


def _read() -> dict[str, Any]:
    return _migrate(_read_raw())


def _write(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "offices": {oid: {"on": bool((blk or {}).get("on", True))} for oid, blk in (data.get("offices") or {}).items()},
        "sites": {
            sid: {"checked_at": str((blk or {}).get("checked_at") or "")}
            for sid, blk in (data.get("sites") or {}).items()
            if (blk or {}).get("checked_at")
        },
    }
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE_PATH)


def enabled(site_id: str | None = None, *, office_id: str | None = None) -> bool:
    """2026-11-30: no floor switch. The line ships (PR → review → merge → deploy) on every open floor
    unless 「전체 멈춤」 or the Claude limit stops it."""
    from app import tools as tools_mod
    from app.office import staffing
    oid = office_id or _office_id(site_id)
    return oid not in staffing.closed_offices() and not tools_mod.line_stopped()


def set_enabled(on: bool, site_id: str | None = None, *, office_id: str | None = None) -> str:
    """Kept for old callers: floors have no switch any more (use 전체 멈춤)."""
    return office_id or _office_id(site_id)


def office_states() -> dict[str, bool]:
    """office_id → does the line ship there (open floor, not stopped)."""
    return {oid: enabled(office_id=oid) for oid in sites.OFFICES}


def mark_checked(site_id: str | None = None) -> str:
    from app import snapshot
    sid = site_id or sites.current_id()
    with _LOCK:
        data = _read()
        data.setdefault("sites", {}).setdefault(sid, {})["checked_at"] = snapshot.now_stamp()
        _write(data)
    return data["sites"][sid]["checked_at"]


def checked_at(site_id: str | None = None) -> str:
    sid = site_id or sites.current_id()
    return str(((_read().get("sites") or {}).get(sid) or {}).get("checked_at") or "")


def _site_busy(sid: str) -> list[str]:
    from app.office import jobs
    with jobs._LOCK:
        return [r for r, j in jobs.JOBS.items() if j.get("running") and (j.get("site") or sites.DEFAULT_SITE) == sid
                and not str(j.get("task") or "").startswith("meeting")]


def _dirty() -> bool:
    from app import snapshot
    files = snapshot._git_all_dirty()
    return bool(files) and not snapshot.owner_wip(files)


def _deploy_ready() -> tuple[bool, str]:
    """Deploy only from main/master. Wrong branch → stuck (no retry spam)."""
    from app.work import workers
    workers._okadmin_import()
    from git_ops import git_current_branch, is_production_branch
    root = sites.current().repo
    branch = (git_current_branch(root) or "").strip() or "?"
    if is_production_branch(root, branch):
        return True, ""
    return False, f"지금 브랜치가 {branch}예요 · main으로 맞춘 뒤 올려요 (소이에게 머지)"


def ship_step(site_id: str) -> str | None:
    """The line's shipping half for one site, called by the run queue every round."""
    from app.work import seo_guard
    if seo_guard.frozen(site_id):
        return None   # frozen sites take no automatic work
    with sites.use(site_id):
        return next_step()


def next_step() -> str | None:
    """Autoship retries every loop by itself, so its refused starts are not parked in the run queue."""
    from app.office import jobs
    from app.work import legacy
    if not legacy.runs():   # 2026-12-16: 옛 자동 진행 off (and never on playbook sites)
        return None
    with jobs.no_queue():
        return _next_step()


def _next_step() -> str | None:
    """Hand out the next step for the current site. Returns the person it went to (or None)."""
    from app.office import jobs
    from app import office
    from app import tools as tools_mod
    from app.work import workers
    site = sites.current()
    if not site.enabled or not enabled(site.id) or _site_busy(site.id):
        return None
    blocked, why = tools_mod.claude_blocked()
    if blocked:
        # Don't keep starting Claude-heavy PR/review loops while the session is empty.
        try:
            tools_mod.halt_claude_limit(why)
        except Exception as exc:  # noqa: BLE001
            print(f"autoship claude halt: {exc}")
        return None
    flow = office.read_flow()
    # Always reconcile: GitHub-merged PRs, stale flow.merged=false, leftover feat/ checkout
    try:
        workers.sync_merged_pr_from_github()
        workers.ensure_on_main_if_idle()
    except Exception as exc:  # noqa: BLE001
        print(f"autoship sync_merged: {exc}")
    flow = office.read_flow()
    open_pr = bool(flow.get("pr")) and not flow.get("merged")
    with jobs._LOCK:   # a half-finished job's files must not go into a PR
        if any(j.get("running") and (j.get("site") or sites.DEFAULT_SITE) == sites.current_id()
               and j.get("task") in jobs.FILE_TASKS for j in jobs.JOBS.values()):
            return None
    from app.work import archive, watchdog
    if open_pr:
        if flow.get("merge_conflict"):
            archive.reject_pr("머지 충돌 · main과 겹쳐서 머지하지 못했어요")
            return None
        if flow.get("reviewed") and not flow.get("verdict_ok"):
            from app.work import seo_guard
            raw = [str(x) for x in (flow.get("seo_blockers") or [])]
            # A freeze sentence stays only while the site is still frozen. An old one must not close a later PR.
            if raw and not seo_guard.frozen(site.id):
                live = [b for b in raw if "콘텐츠 변경 동결" not in b]
                if live != raw:
                    office.write_flow(seo_blockers=live or None)
                    raw = live
            blockers = " / ".join(raw)
            required = " / ".join(str(x) for x in (flow.get("required") or []))
            rounds = int(flow.get("review_round") or 0)
            # Safety check, two failed fix rounds, or a fix the agent cannot do: close the PR and move on.
            # A first 필수 is a fix round, not a rejection (2026-12-05).
            if blockers or rounds >= workers.MAX_FIX_ROUNDS or flow.get("needs_person"):
                why = ("머지 검사: " + blockers) if blockers else ("리뷰 반려: " + (required or "고칠 게 있어요"))
                # 2026-12-06: when the review names the files, take only those out and let the rest merge
                if not blockers and archive.drop_files_from_pr([str(x) for x in (flow.get("required") or [])], why):
                    return None
                archive.reject_pr(why)
                return None
        if not flow.get("reviewed"):
            return jobs.start_task("review", f"PR #{flow['pr'].get('number')} 리뷰 시작 (자동)", workers.review_and_merge)
        if flow.get("verdict_ok"):
            return jobs.start_task("review", f"PR #{flow['pr'].get('number')} 머지 시작 (자동)", workers.review_and_merge, True)
        if not workers.AUTO_FIX_REVIEW or int(flow.get("review_round") or 0) >= workers.MAX_FIX_ROUNDS:
            return None
        who, kind = workers.start_fix_for_review()
        if kind == "needs_person":
            required = " / ".join(str(x) for x in (flow.get("required") or []))
            archive.reject_pr("리뷰 반려: " + (required or "사람이 봐야 하는 지적"))
            return None
        return who
    if flow.get("merged") and not flow.get("deployed"):
        # New dirty work after merge (pages built on the feat branch) must become
        # the next PR — otherwise we sit forever on 「머지됨 · 올릴 차례」 while
        # also showing 「올릴 파일 N개」 and never leave the feat checkout.
        if _dirty():
            try:
                workers.ensure_on_main_if_idle()
            except Exception as exc:  # noqa: BLE001
                print(f"autoship ensure_on_main: {exc}")
            return jobs.start_task("issue", "바뀐 내용 PR 만들기 시작 (자동)", workers.issue_pr, "")
        ready, _why = _deploy_ready()
        if not ready:
            return None  # stage shows stuck; do not keep starting deploy jobs
        return jobs.start_task("deploy", "사이트 올리기 시작 (자동)", workers.deploy)
    if _dirty():
        rec = watchdog.blocked(site.id, "issue")
        if rec:   # PR creation failed the same way 3 times: keep the change, clean the folder, move on
            archive.shelve_dirty(f"PR 만들기 {rec.get('n', 3)}번 실패 · {str(rec.get('line') or '')[:160]}")
            watchdog.unblock(site.id, "issue")
            return None
        return jobs.start_task("issue", "바뀐 내용 PR 만들기 시작 (자동)", workers.issue_pr, "")
    return None


def kick(site_id: str) -> None:
    """A job of this site just ended: look for the next step a moment later (after its hand-offs started)."""
    def later() -> None:
        time.sleep(KICK_DELAY)
        try:
            with sites.use(site_id):
                next_step()
        except Exception as exc:  # noqa: BLE001 - never break the job that ended
            print(f"autoship {site_id}: {exc}")

    threading.Thread(target=later, name=f"autoship-{site_id}", daemon=True).start()


def stage(snap_git: dict[str, Any] | None = None) -> dict[str, Any]:
    """Where the current site stands, for the 반영 card: {key, label, detail, needs_person, url, auto, floor_*}."""
    from app import office
    from app.work import workers
    site = sites.current()
    off = sites.office_of(site.id)
    try:
        workers.sync_merged_pr_from_github()
    except Exception:  # noqa: BLE001 - UI must still render
        pass
    flow = office.read_flow()
    pr = flow.get("pr") if isinstance(flow.get("pr"), dict) else None
    open_pr = bool(pr) and not flow.get("merged")
    git = snap_git or {}
    url = f"https://{site.domain}" if site.domain else ""
    busy = _site_busy(site.id)
    out: dict[str, Any] = {
        "auto": enabled(site.id),
        "office": off.id,
        "floor_label": off.floor_label,
        "url": url,
        "busy": len(busy),
        "checked_at": checked_at(site.id),
        "deployed_at": str(flow.get("deployed_at") or ""),
        "pr": pr,
    }
    if open_pr and flow.get("merge_conflict"):
        detail = str(flow.get("merge_conflict_detail") or "main과 충돌 · 맞춘 뒤 다시 머지해 주세요")[:200]
        out.update(key="stuck", label=f"PR #{pr.get('number')} 충돌", detail=detail, needs_person=True)
    elif open_pr and flow.get("reviewed") and not flow.get("verdict_ok") and int(flow.get("review_round") or 0) >= workers.MAX_FIX_ROUNDS:
        out.update(key="stuck", label=f"PR #{pr.get('number')} 리뷰가 계속 막아요", detail=(flow.get("review") or "")[:200], needs_person=True)
    elif open_pr:
        step = "머지" if flow.get("verdict_ok") else ("고치는 중" if flow.get("reviewed") else "리뷰")
        out.update(key="pr", label=f"PR #{pr.get('number')} {step}", detail="개발팀이 검토해서 통과하면 머지·배포까지 해요", needs_person=False)
    elif flow.get("merged") and not flow.get("deployed"):
        if _dirty():
            n = int((snap_git or {}).get("file_count") or 0) or len((snap_git or {}).get("files") or [])
            label = f"머지 후 남은 변경 {n}개 · 다음 PR" if n else "머지 후 남은 변경 · 다음 PR"
            out.update(key="changes", label=label, detail="배포보다 먼저 남은 파일을 PR로 올려요", needs_person=False)
        else:
            ready, why = _deploy_ready()
            if not ready:
                out.update(key="stuck", label="배포 대기 · main이 아님", detail=why, needs_person=True)
            else:
                out.update(key="deploy", label="머지됨 · 사이트 올리는 차례", detail="개발팀이 Cloud Build로 올려요", needs_person=False)
    elif git.get("dirty"):
        detail = (f"{off.floor_label} 자동 진행이 꺼져 있어요 · 아래 버튼으로 PR을 만들거나 자동 진행을 켜 주세요" if not out["auto"]
                  else ("진행 중인 일이 끝나면 PR을 만들어요" if busy else "곧 PR을 만들어요"))
        out.update(key="changes", label=f"올릴 변경 {git.get('file_count') or 0}개", detail=detail, needs_person=not out["auto"])
    elif out["deployed_at"] and out["deployed_at"] > out["checked_at"]:
        out.update(
            key="check",
            label=f"올렸어요 · {out['deployed_at'][5:16]}",
            detail="라이브에 반영됐어요",
            needs_person=False,
        )
    else:
        out.update(
            key="idle",
            label="올릴 변경 없음",
            detail=(f"마지막 배포 {out['deployed_at'][5:16]}" if out["deployed_at"] else ""),
            needs_person=False,
        )
    return out


def _loop() -> None:
    time.sleep(60)
    try:   # leftovers from before the restart: note them in each site repo
        from app.work import handoff
        handoff.scan_all()
    except Exception as exc:  # noqa: BLE001
        print(f"handoff scan: {exc}")
    while True:
        try:
            from app.work import watchdog
            watchdog.beat("autoship")
        except Exception:  # noqa: BLE001
            pass
        try:
            from app.work import seo_guard
            for line in seo_guard.watch_traffic():
                print(f"seo_guard alert {line}")
        except Exception as exc:  # noqa: BLE001
            print(f"seo_guard watch: {exc}")
        # 2026-11-30: the run queue's loop drives each site's line (workqueue._loop → ship_step);
        # this loop only watches search traffic.
        time.sleep(LOOP_SEC)


_STARTED = False


def start_loop() -> None:
    global _STARTED
    if _STARTED:
        return
    _STARTED = True
    threading.Thread(target=_loop, name="autoship", daemon=True).start()
    from app.work import watchdog
    watchdog.register("autoship", _loop)
