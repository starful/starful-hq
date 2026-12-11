"""Per-person job slots. Several people can work at once; git work takes turns."""

from __future__ import annotations

import json
import threading
import time
import traceback
from typing import Any, Callable

from app import office
from app import sites
_LOCK = threading.Lock()
GIT_LOCK = sites.git_lock(sites.DEFAULT_SITE)   # okpy's; every site has its own (sites.git_lock)
_REQ = threading.local()            # per web request: who got the work handed out (or why nobody did)
_IN_JOB = threading.local()        # set inside a job thread: hand-offs pass the concurrency cap
REFRESH_LOCK = threading.Lock()    # one snapshot rewrite at a time
JOBS: dict[str, dict[str, Any]] = {}


def get(role: str) -> dict[str, Any]:
    with _LOCK:
        return dict(JOBS.get(role) or {"running": False, "kind": role, "line": ""})


def all_jobs() -> dict[str, dict[str, Any]]:
    with _LOCK:
        return {r: dict(j) for r, j in JOBS.items()}


def running(role: str) -> bool:
    return bool(get(role).get("running"))


def any_running() -> bool:
    with _LOCK:
        return any(j.get("running") for j in JOBS.values())


def _set(role: str, **kw: Any) -> None:
    with _LOCK:
        JOBS.setdefault(role, {"running": False, "kind": role, "line": "", "state": ""}).update(kw)


def _bubble_err(exc: BaseException) -> str:
    """One Korean line for the office bubble — never show raw ```json fences."""
    raw = str(exc or "").strip() or "알 수 없는 오류"
    low = raw.lower()
    first = raw.splitlines()[0].strip() if raw else ""
    if "session limit" in low or "usage limit" in low or "rate limit" in low:
        return "Claude 사용 한도에 걸렸어요. 잠시 뒤에 다시 맡겨 주세요"
    if "returned no json" in low or "no json" in low:
        return "Claude가 JSON을 주지 않았어요. 다시 맡겨 주세요"
    if first.startswith("```") or first in ("json", "{", "["):
        return "Claude 응답을 읽지 못했어요. 다시 맡겨 주세요"
    if "not logged in" in low and "claude" in low:
        return "Claude CLI 로그인이 필요해요"
    return first[:200]


class Work:
    """Handle passed to a worker: say(line) updates the bubble and the feed line."""

    def __init__(self, role: str):
        self.role = role
        self.person = office.staff_by_role(role)
        self.site = sites.current_id()

    def say(self, line: str, state: str = "work") -> None:
        _set(self.role, line=line, state=state)

    def event(self, text: str, state: str = "done") -> None:
        office.append_event(who=self.person["name"], dept=self.person["dept"], text=text, state=state, site=self.site)

    def git_turn(self):
        """Context manager: wait for the git lock, showing 'waiting' meanwhile."""
        work = self

        class _Turn:
            lock = sites.git_lock(work.site)   # one repo, one git job at a time

            def __enter__(self_inner):
                if not self_inner.lock.acquire(blocking=False):
                    work.say("앞 git 작업이 끝나길 기다리는 중", state="think")
                    self_inner.lock.acquire()
                work.say("작업 중")
                return work

            def __exit__(self_inner, *exc):
                self_inner.lock.release()
                return False

        return _Turn()


def refresh_snapshot() -> None:
    from app import snapshot
    with REFRESH_LOCK:
        try:
            snapshot.refresh_snapshot()
        except Exception:
            traceback.print_exc()


def _same_site(j: dict[str, Any], site: str) -> bool:
    return j.get("site", sites.DEFAULT_SITE) == site


def busy_groups(site: str | None = None) -> dict[str, str]:
    """Work kinds someone is doing right now on this site: group → person id (see office.TASK_GROUP).
    Meetings count everywhere (people, not a repo)."""
    site = site or sites.current_id()
    with _LOCK:
        out = {}
        for role, j in JOBS.items():
            if j.get("running") and j.get("task"):
                group = office.task_group(j["task"])
                if group.startswith("meeting") or _same_site(j, site):
                    out.setdefault(group, role)
        return out


def busy_items(task: str, site: str | None = None) -> dict[str, str]:
    """Items (post, URL, topic id) of this task someone is working on (this site): item → person id."""
    site = site or sites.current_id()
    with _LOCK:
        out = {}
        for role, j in JOBS.items():
            if j.get("running") and j.get("task") == task and _same_site(j, site):
                for item in j.get("items") or []:
                    out[str(item)] = role
        return out


def _review_and_record(work: "Work", task: str, began: float) -> str:
    """After a job (2026-12-06): review its own pages before any PR (selfreview), then record which files
    it changed so the PR takes only those (jobfiles). Never fails the job."""
    note = ""
    try:
        from app.work import jobfiles, selfreview
        repo = sites.current().repo
        files = jobfiles.changed_since(repo, began)
        if task in selfreview.TASKS and files:
            try:
                note = selfreview.run(work, files, task)
            except Exception as sr_exc:  # noqa: BLE001 - the PR review still sees everything
                print(f"selfreview: {sr_exc}")
            if task in FROZEN_TASKS:
                from app.work import seo_guard
                seo_guard.screen_worktree(repo, since=began)   # fixed pages pass the page rules too
            files = jobfiles.changed_since(repo, began)
        if files:
            jobfiles.record(files, task)
    except Exception as exc:  # noqa: BLE001
        print(f"job files: {exc}")
    return note


def start(role: str, start_line: str, target: Callable[..., str], *args: Any,
          _task: str = "", _items: list | None = None, **kwargs: Any) -> bool:
    """Run target(work, *args) in a thread. Returns False if this person is already busy.

    target returns the finished line ("3편을 고쳤어요"). Raising marks the person as needing a check.
    _task/_items record what is being done so nobody else is handed the same work meanwhile.
    """
    site = sites.current_id()
    _cap = max_concurrent()   # outside _LOCK: reads the staff files
    with _LOCK:
        if (JOBS.get(role) or {}).get("running"):
            return False
        if not _task.startswith("meeting") and not getattr(_IN_JOB, "on", False) and _heavy_count() >= _cap:
            return False   # usage limit guard; a hand-off from a running job still goes through
        JOBS[role] = {"running": True, "kind": role, "line": start_line, "state": "work", "site": site,
                      "task": _task, "items": [str(i) if not isinstance(i, (list, tuple)) else str(i[-1]) for i in (_items or [])]}
        if not _task.startswith("meeting"):
            office.note_assigned(role)   # the next task of this team goes to someone else first
    work = Work(role)
    work.event(start_line, state="work")

    def run() -> None:
        sites.set_current(site)   # the job keeps its site; hand-offs started here stay on it
        _IN_JOB.on = True
        began = time.time() - 2
        try:
            try:   # page jobs: the site's learned rules ride along on every Claude call of this job
                from app.work import learned, selfreview
                if _task in selfreview.TASKS:
                    learned.install()
                    learned.set_for_this_job(True)
            except Exception as lr_exc:  # noqa: BLE001
                print(f"learned rules: {lr_exc}")
            done = target(work, *args, **kwargs) or "끝났어요"
            if _task in FROZEN_TASKS:   # a job that writes pages: check its own pages now, not at the PR
                try:
                    from app.work import seo_guard
                    bad = seo_guard.screen_worktree(sites.current().repo, since=began)
                    if bad:
                        done += (f" · 검사에 걸린 {len(bad)}편은 되돌렸어요 "
                                 f"({bad[0][0].split('/')[-1]}: {bad[0][1][:80]})")
                except Exception as sc_exc:  # noqa: BLE001
                    print(f"job-end screen: {sc_exc}")
            if not _task.startswith("meeting"):
                done += _review_and_record(work, _task, began)
            _set(role, running=False, line=done, state="done")
            work.event(done, state="done")
            try:
                from app.work import watchdog
                watchdog.record(site, _task, True)
            except Exception as wd_exc:  # noqa: BLE001
                print(f"watchdog record: {wd_exc}")
            try:
                from app.work import handoff
                handoff.clear()
            except Exception as hand_exc:  # noqa: BLE001
                print(f"handoff clear failed: {hand_exc}")
        except Exception as exc:  # noqa: BLE001 - surface any failure on the bubble
            traceback.print_exc()
            from app import tools as tools_mod
            limit_hit = tools_mod.is_claude_limit_error(exc)
            if not limit_hit and any(w in str(exc).lower() for w in ("no json", "returned nothing", "claude cli failed")):
                try:   # the CLI sometimes answers the limit as plain text: check the usage itself
                    limit_hit = bool(tools_mod.claude_blocked()[0])
                except Exception:  # noqa: BLE001
                    limit_hit = False
            if limit_hit:
                try:
                    tools_mod.halt_claude_limit(str(exc))
                except Exception as halt_exc:  # noqa: BLE001
                    print(f"claude halt failed: {halt_exc}")
            msg = f"못 했어요. {_bubble_err(exc)}"
            if _task in FILE_TASKS:   # nothing half-done stays behind: the site's line goes on clean
                try:
                    from app.work import seo_guard
                    undone = seo_guard.revert_since(sites.current().repo, began)
                    if undone:
                        msg += f" · 바꾸던 파일 {len(undone)}개는 되돌렸어요"
                except Exception as rv_exc:  # noqa: BLE001
                    print(f"job-fail revert: {rv_exc}")
            _set(role, running=False, line=msg, state="wait")
            work.event(msg, state="wait")
            try:   # same failure again and again → stop handing it out for a while (no tokens burned)
                from app.work import watchdog
                if not limit_hit:
                    note = watchdog.record(site, _task, False, msg)
                    if note:
                        work.event(note, state="wait")
            except Exception as wd_exc:  # noqa: BLE001
                print(f"watchdog record: {wd_exc}")
            try:   # leave a note in the site repo so no other tool ships the leftovers blind
                from app.work import handoff
                handoff.write(msg, task=_task, who=role)
            except Exception as hand_exc:  # noqa: BLE001
                print(f"handoff note failed: {hand_exc}")
        finally:
            try:
                from app.work import learned
                learned.set_for_this_job(False)
            except Exception:  # noqa: BLE001
                pass
            refresh_snapshot()
            from app import tools as tools_mod
            claude_halted = tools_mod.claude_halt_info() is not None or tools_mod.claude_blocked()[0]
            if not _task.startswith("meeting") and not claude_halted:
                # CompanyDB 회사 찾기(queue)는 universe_extra만 바꿈 → 페이지 빌드 전이라 PR autoship 안 탐.
                if _task != "queue":
                    try:   # 자동 진행: changes → PR → review → merge → deploy
                        from app.work import autoship
                        autoship.kick(site)
                    except Exception as exc:  # noqa: BLE001
                        print(f"autoship kick failed: {exc}")
                try:   # 실행 큐: 다음 대기 건
                    from app.work import workqueue
                    workqueue.kick(site)
                except Exception as exc:  # noqa: BLE001
                    print(f"workqueue kick failed: {exc}")

    threading.Thread(target=run, name=f"job-{role}", daemon=True).start()
    return True


def _heavy_count() -> int:
    """Running jobs that use Claude (meetings are one call for many people: not counted). Call with _LOCK held."""
    return sum(1 for j in JOBS.values() if j.get("running") and not str(j.get("task") or "").startswith("meeting"))


def max_concurrent() -> int:
    """How many Claude jobs may run at once over all sites (2026-11-24: was a flat 6).

    One per working person: the sum of team members (plan · mkt · design · dev) on open floors (not B1 TF),
    so each team can have as many jobs as it has people. NEXT_MAX_JOBS in the environment still wins.
    """
    import os
    env = (os.environ.get("NEXT_MAX_JOBS") or "").strip()
    if env.isdigit() and int(env) > 0:
        return int(env)
    try:
        from app.office import staffing
        closed = set(staffing.closed_offices())
        n = sum(1 for p in staffing.active_staff_dicts()
                if p.get("team") in office.TEAM_INFO and p.get("office") not in closed
                and p.get("office") != "basement" and not p.get("temp"))   # B1 TF only meets
        return max(n, 1)
    except Exception as exc:  # noqa: BLE001
        print(f"max_concurrent: {exc}")
        return sites.MAX_CONCURRENT


def at_capacity() -> bool:
    cap = max_concurrent()
    with _LOCK:
        return _heavy_count() >= cap


def free_members(team: tuple[str, ...] | list[str]) -> list[str]:
    from app.office import schedule
    with _LOCK:
        return [r for r in team
                if not (JOBS.get(r) or {}).get("running") and not schedule.on_vacation(r)]


def start_team(
    team: tuple[str, ...] | list[str],
    items: list,
    start_line: Callable[[int], str],
    target: Callable[..., str],
    *extra: Any,
    stagger: float = 2.0,
    task: str = "",
) -> list[tuple[str, int]]:
    """Split items across the free members of a team (round-robin) and start one job each.

    target(work, chunk, *extra). Returns [(role, n_items)]. Members start `stagger` seconds
    apart so files named by timestamp (covers) don't collide.
    """
    free = free_members(team)
    if task:  # items someone is already doing are not handed out twice
        taken = busy_items(task)
        items = [i for i in items if (str(i) if not isinstance(i, (list, tuple)) else str(i[-1])) not in taken]
    if not free or not items:
        return []
    chunks: dict[str, list] = {r: [] for r in free}
    for i, item in enumerate(items):
        chunks[free[i % len(free)]].append(item)
    started: list[tuple[str, int]] = []
    for n, (role, chunk) in enumerate((r, c) for r, c in chunks.items() if c):
        delay = n * stagger

        def run_later(work, chunk=chunk, delay=delay):
            if delay:
                import time

                time.sleep(delay)
            return target(work, chunk, *extra)

        if start(role, start_line(len(chunk)), run_later, _task=task, _items=chunk):
            started.append((role, len(chunk)))
    return started


WIP_TASKS = ("issue", "push", "deploy", "optimize", "refactor", "refactor_front", "refactor_back")   # wait for the owner's uncommitted work
CONTENT_TASKS = ("research", "write", "queue", "images")   # need the site's own post generator (okpy only for now)
FROZEN_TASKS = ("write", "polish", "search", "fix", "images", "ba_ja")   # change the site's pages: refused while the site is frozen (seo_guard)


# Why a start was refused, as a code the run queue can act on (2026-11-23, instead of matching words):
#   busy      team/kind busy · capacity  all MAX_CONCURRENT slots used · hours  outside office hours
#   wip       owner's uncommitted files · frozen  site frozen (SEO) · nobody  no one on the team (closed floor)
#   person    a person has to decide (parked PR) · held  open PR first · skip  nothing to do (done)
#   never     this site cannot do this work
WAIT_CODES = ("busy", "capacity", "hours", "wip", "")
HOLD_CODES = ("frozen", "nobody", "person", "held")


def reset_request() -> None:
    _REQ.tried, _REQ.who, _REQ.why, _REQ.code = False, [], "", ""


def request_result() -> dict[str, Any]:
    """What the last start_task / start_task_split of this web request did (for buttons sent with fetch)."""
    return {"tried": bool(getattr(_REQ, "tried", False)), "who": list(getattr(_REQ, "who", []) or []),
            "why": str(getattr(_REQ, "why", "") or ""), "code": str(getattr(_REQ, "code", "") or "")}


_LAST = threading.local()   # last refusal code on this thread, also inside jobs (hand-offs)
_NOQ = threading.local()    # set while the run queue / autoship starts work: never park it again
PARK_CODES = ("busy", "capacity", "hours", "wip", "queue_first")
# Work that changes a site's files (pages, images, code). One site runs ONE of these at a time, and only
# when the site has no open PR and nothing unshipped: each job becomes its own PR (2026-11-30).
# Every start of such work goes through the run queue; the queue starts it when the site is free.
FILE_TASKS = ("write", "polish", "search", "ba_ja", "images", "refactor", "refactor_front", "refactor_back", "optimize")


def site_slot(site_id: str | None = None) -> str:
    """'' when this site may start file work now, else why it waits."""
    sid = site_id or sites.current_id()
    with _LOCK:
        for j in JOBS.values():
            if j.get("running") and (j.get("site") or sites.DEFAULT_SITE) == sid and (
                    j.get("task") in FILE_TASKS or str(j.get("task") or "").startswith("playbook")):
                return f"{office.staff_by_role(j.get('kind') or '')['name'] if j.get('kind') else '누군가'}이(가) 이 사이트 파일 작업 중이에요 · 끝나고 PR이 나간 뒤 다음 일"
    flow = office.read_flow()
    pr = flow.get("pr") or {}
    if pr and not flow.get("merged"):
        return f"열린 PR #{pr.get('number', '?')}이 머지된 뒤 다음 일을 시작해요"
    if flow.get("merged") and not flow.get("deployed"):
        return "머지된 변경을 올린 뒤 다음 일을 시작해요"
    try:
        from app import snapshot
        files = snapshot._git_all_dirty()
        mine = [f for f in files if f not in set(snapshot.owner_wip(files))]
        if mine:
            return f"아직 PR로 안 올린 변경이 있어요 ({mine[0]} 등 {len(mine)}개) · PR이 나간 뒤 다음 일"
    except Exception as exc:  # noqa: BLE001
        print(f"site_slot dirty: {exc}")
    return ""


def _file_gate(task: str, line: str, fn: Callable[..., Any], args: tuple, items: list | None = None) -> bool:
    """File work: from outside the queue → put it in the queue (True = handled, do not start here).
    From the queue → start only when the site slot is free (True = refused, wait)."""
    if task not in FILE_TASKS:
        return False
    if not getattr(_NOQ, "on", False):
        _LAST.code = "queue_first"
        if not getattr(_IN_JOB, "on", False):
            _REQ.tried, _REQ.why, _REQ.code = True, "파일 작업은 사이트마다 하나씩 차례로 해요", "queue_first"
        if _park(task, line, fn, args, items):
            from app.work import workqueue
            workqueue.kick(sites.current_id())
            return True
        # cannot be stored (a lambda target): fall through to the slot rule below
    why = site_slot()
    if why:
        _refused(why, "slot")
        return True
    return False


def _refused(why: str, code: str = "busy") -> None:
    _LAST.code, _LAST.why = code, why
    if not getattr(_IN_JOB, "on", False):
        _REQ.tried, _REQ.why, _REQ.code = True, why, code


class no_queue:
    """`with jobs.no_queue():` — a refused start is not parked (the caller retries by itself)."""
    def __enter__(self):
        self.prev = getattr(_NOQ, "on", False)
        _NOQ.on = True

    def __exit__(self, *exc):
        _NOQ.on = self.prev
        return False


def _fn_path(fn: Callable[..., Any]) -> str:
    """'module:qualname' when fn can be found again by name (not a lambda/closure)."""
    import importlib
    mod, qual = getattr(fn, "__module__", ""), getattr(fn, "__qualname__", "")
    if not mod or not qual or "<" in qual:
        return ""
    try:
        obj = importlib.import_module(mod)
        for part in qual.split("."):
            obj = getattr(obj, part)
        return f"{mod}:{qual}" if obj is fn else ""
    except Exception:  # noqa: BLE001
        return ""


def _park(task: str, line: str, fn: Callable[..., Any], args: tuple, items: list | None = None) -> bool:
    """Single entry point (2026-11-23): a start refused only for seats/hours/WIP goes into the run queue
    instead of being dropped, so 「담기면 안 돌고 · 안 담기면 바로 도는」 split disappears."""
    if getattr(_NOQ, "on", False) or getattr(_LAST, "code", "") not in PARK_CODES:
        return False
    path = _fn_path(fn)
    try:
        json.dumps([list(args), items or []])
    except (TypeError, ValueError):
        path = ""
    if not path:
        return False
    try:
        from app.work import workqueue
        row = workqueue.enqueue({
            "source": "call", "task": task, "title": line.replace("{n}", str(len(items or [])) if items else "")[:200],
            "call": {"fn": path, "args": list(args), "items": items, "line": line},
            "priority": 2 if getattr(_IN_JOB, "on", False) else 0,   # hand-offs of a running chain first
        })
    except Exception as exc:  # noqa: BLE001
        print(f"jobs park: {exc}")
        return False
    if not getattr(_IN_JOB, "on", False):
        why = str(getattr(_REQ, "why", "") or "").split(" · ")[0]
        _REQ.why = f"{why} · 실행 큐에 담았어요 · 자리가 나면 차례로 시작해요" if row else f"{why} · 이미 실행 큐에 있어요"
        try:
            if workqueue._stopped():
                _REQ.why += f" ({workqueue._stopped()})"
        except Exception:  # noqa: BLE001
            pass
        _REQ.code = "queued"
    return True


_GROUP_WHY = {   # work that goes one at a time per site, and why
    "refactor": "{who}이(가) {site} 코드를 고치는 중이에요 · 코드 작업은 사이트마다 한 번에 한 명만 해요 (변경이 한 PR에 섞이지 않게)",
    "pr": "{who}이(가) {site} PR 작업(이슈·리뷰·푸시) 중이에요 · PR 일은 한 번에 하나씩 해요",
    "deploy": "{who}이(가) {site}를 올리는 중이에요 · 배포는 한 번에 하나씩 해요",
}


def _busy_why(holder: str, group: str) -> str:
    who, site = office.staff_by_role(holder)["name"], sites.current().label
    return _GROUP_WHY.get(group, "{who}이(가) 이 일을 하는 중이에요").format(who=who, site=site) + " · 끝나면 다시 맡겨 주세요"


def start_task(task: str, start_line: str, target: Callable[..., str], *args: Any, _from: str = "") -> str | None:
    """Start now, or (refused for seats/hours/WIP) park it in the run queue — see _park."""
    _LAST.code = ""
    who = _start_task_now(task, start_line, target, *args, _from=_from)
    if not who and getattr(_LAST, "code", "") != "queue_first":   # queue_first: already in the queue
        _park(task, start_line, target, args)
    return who


def _line_template(start_line: Callable[[int], str], task: str) -> str:
    try:
        return start_line("{n}")
    except Exception:  # noqa: BLE001
        return task


def _repeat_block(task: str) -> bool:
    """watchdog: this site's task failed the same way 3× — refuse before any Claude call."""
    try:
        from app.work import watchdog
        rec = watchdog.blocked(sites.current_id(), task)
    except Exception as exc:  # noqa: BLE001
        print(f"watchdog blocked: {exc}")
        return False
    if rec:
        _refused(f"같은 이유로 {rec.get('n', 3)}번 실패해서 {str(rec.get('until'))[11:]}까지 쉬어요 · "
                 f"{str(rec.get('line') or '')[:120]}", "repeat")
        return True
    return False


def _start_task_now(task: str, start_line: str, target: Callable[..., str], *args: Any, _from: str = "") -> str | None:
    """Give a task to the first free person of the team that owns it (preferred people first).

    Returns the person id, or None when the whole team is busy or someone already does this kind of
    work (e.g. a second 소스정리 while one is running).
    """
    if _repeat_block(task):
        return None
    if _file_gate(task, start_line, target, args):
        return None
    if task in FROZEN_TASKS:
        try:
            from app.work import seo_guard
            rec = seo_guard.frozen()
        except Exception as exc:  # noqa: BLE001
            print(f"seo_guard frozen check: {exc}")
            rec = None
        if rec:
            _refused(f"{sites.current().label}는 {rec.get('until')}까지 콘텐츠 동결이에요 ({rec.get('reason')}) · 페이지를 고치는 일은 안 맡아요", "frozen")
            return None   # SEO recovery: no page changes on a frozen site (code fixes still allowed)
    if task in CONTENT_TASKS and not sites.current().can_write:
        _refused(f"{sites.current().label}는 아직 이 일이 연결되지 않았어요", "never")
        return None   # this site's posts/images are not connected yet: nobody is handed work that can only fail
    if task == "polish" and not sites.current().can_polish:
        _refused("이 사이트 페이지는 다듬지 않아요", "never")
        return None   # company pages are built from filings, not written: nothing to polish
    if task == "research" and not sites.current().can_research:
        _refused("CompanyDB는 키워드 리서치 없이 대기열·분석에서 회사를 추가해요", "never")
        return None
    if task in WIP_TASKS:
        from app import snapshot
        if snapshot.owner_wip():
            _refused("사장님이 커밋하지 않은 파일이 있어서 기다려요 · 커밋하거나 정리한 뒤 다시 맡겨 주세요", "wip")
            return None   # the owner's uncommitted files would end up in the PR / on the live site: wait
    from app.office import schedule
    if schedule.enforce_hours() and not schedule.is_work_hours():
        why = schedule.off_reason() or "근무 시간 외"
        _refused(f"지금은 {why}라서 새 일을 안 맡아요 · 근무 시간에 다시 맡겨 주세요", "hours")
        return None
    holder = busy_groups().get(office.task_group(task))
    if holder and holder != _from:  # a hand-off from the person doing it (fix → push → review) is fine
        _refused(_busy_why(holder, office.task_group(task)))
        return None
    members = office.ordered_members(task)
    if not members:
        tip = (
            f"task {task!r}에 배정된 사람이 없어요 · office.TASK_TEAM에 팀을 넣었는지 확인하세요"
            if task not in office.TASK_TEAM
            else f"{task} 담당 팀이 비어 있어요 · 휴가·스케줄을 확인하세요"
        )
        _refused(tip, "nobody")
        return None
    for person in members:
        if start(person, start_line, target, *args, _task=task):
            with _LOCK:
                taken = [j.get("seat") for r, j in JOBS.items() if r != person and j.get("running") and j.get("seat")]
            seat = office.work_seat(task, person, taken)
            if seat:
                _set(person, seat=seat)
            if not getattr(_IN_JOB, "on", False):
                _REQ.tried, _REQ.who = True, [*getattr(_REQ, "who", []), person]
            return person
    _refused("동시 작업 자리가 다 찼어요 · 자리가 나면 시작해요" if at_capacity() else "팀 모두 일하는 중이에요 · 끝나면 다시 맡겨 주세요",
             "capacity" if at_capacity() else "busy")
    return None


def start_task_split(task: str, items: list, start_line: Callable[[int], str], target: Callable[..., str], *extra: Any):
    """Start now, or park it in the run queue (see _park). start_line is kept as a "{n}" template."""
    _LAST.code = ""
    if task in ("search", "polish") and items:
        from app.work import seo_guard
        left, changed = seo_guard.edit_budget()
        if left <= 0:
            _refused(f"고친 기존 페이지 {changed}개가 아직 PR 전이에요 · 한 PR에 {changed}개까지라 PR이 머지된 뒤 이어서 해요", "held")
            return []
        items = list(items)[:left]   # one PR stays inside the SEO guard (pages · titles)
    started = _start_task_split_now(task, items, start_line, target, *extra)
    if not started and items and getattr(_LAST, "code", "") != "queue_first":
        try:
            line = start_line("{n}")
        except Exception:  # noqa: BLE001
            line = task
        _park(task, line, target, extra, list(items))
    return started


def _start_task_split_now(task: str, items: list, start_line: Callable[[int], str], target: Callable[..., str], *extra: Any):
    """Split items across the free members of the task's team (see start_team)."""
    if _repeat_block(task):
        return []
    if _file_gate(task, _line_template(start_line, task), target, extra, list(items)):
        return []
    if task in FROZEN_TASKS:
        try:
            from app.work import seo_guard
            rec = seo_guard.frozen()
        except Exception as exc:  # noqa: BLE001
            print(f"seo_guard frozen check: {exc}")
            rec = None
        if rec:
            _refused(f"{sites.current().label}는 {rec.get('until')}까지 콘텐츠 동결이에요 ({rec.get('reason')}) · 페이지를 고치는 일은 안 맡아요", "frozen")
            return []
    if task in CONTENT_TASKS and not sites.current().can_write:
        _refused(f"{sites.current().label}는 아직 이 일이 연결되지 않았어요", "never")
        return []
    if task == "polish" and not sites.current().can_polish:
        _refused("이 사이트 페이지는 다듬지 않아요", "never")
        return []
    from app.office import schedule
    if schedule.enforce_hours() and not schedule.is_work_hours():
        why = schedule.off_reason() or "근무 시간 외"
        _refused(f"지금은 {why}라서 새 일을 안 맡아요 · 근무 시간에 다시 맡겨 주세요", "hours")
        return []
    started = start_team(office.ordered_members(task), items, start_line, target, *extra, task=task)
    if started:
        if not getattr(_IN_JOB, "on", False):
            _REQ.tried, _REQ.who = True, [*getattr(_REQ, "who", []), *[r for r, _ in started]]
    elif items:
        _refused("동시 작업 자리가 다 찼어요 · 자리가 나면 시작해요" if at_capacity() else "팀 모두 일하는 중이거나 같은 일이 진행 중이에요 · 끝나면 다시 맡겨 주세요",
                 "capacity" if at_capacity() else "busy")
    return started
