"""Work the line could not ship (2026-12-06: no 보관함 any more — 사장님 지시 「보관하면 쓰레기를 모으는 것 밖에 안 돼」).

Nothing is saved for later. What happens instead:
- a PR the review or the merge guard turned down → `reject_pr`: the PR is closed (its diff stays on
  GitHub as a closed PR), the repo goes back to main.
- the line's own changes that could not become a PR → `shelve_dirty`: only files a job recorded
  (jobfiles) are reverted; every other uncommitted file is left exactly as it is.
- pages the in-job review could not fix → `shelve_paths`: those job pages are reverted.
- files no job made (strays) are never reverted here: `workers` refuses to open the PR until they are
  committed or cleaned up by a person (2026-12-06: HQ deleted two of the owner's new files as strays).

`entries()` always returns [] and `restore()` only explains that, so the 「보관」 badge never shows.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from app import sites


def _repo() -> Path:
    return Path(sites.current().repo)


def _git(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(_repo()), *args],
                          capture_output=True, text=True, timeout=120, check=check)


def entries(site_id: str | None = None, limit: int = 20) -> list:
    """보관함 is gone: nothing is kept."""
    return []


def restore(aid: str) -> dict:
    return {"ok": False, "msg": "보관함은 없어졌어요 · 닫힌 PR은 GitHub에서 볼 수 있어요"}


def _event(text: str) -> None:
    try:
        from app import office
        office.append_event(who="HQ", dept="정리", text=text, state="wait")
    except Exception as exc:  # noqa: BLE001
        print(f"archive event: {exc}")


def _revert(paths: list[str]) -> None:
    """Put these files back as they are on HEAD (new ones removed)."""
    paths = [p for p in dict.fromkeys(paths) if p]
    if not paths:
        return
    tracked = set(_git("ls-files", "--", *paths).stdout.split())
    changed = [f for f in paths if f in tracked]
    if changed:
        _git("checkout", "HEAD", "--", *changed)
    for rel in paths:
        if rel in tracked:
            continue
        try:
            (_repo() / rel).unlink()
        except OSError:
            pass


def shelve_dirty(reason: str) -> str:
    """The line's own changes could not become a PR: revert only the files jobs recorded."""
    from app import snapshot
    from app.work import jobfiles
    files = snapshot._git_all_dirty() or []
    known = jobfiles.known() or set()
    mine = [f for f in files if f in known]
    if not mine:
        return ""
    _revert(mine)
    jobfiles.forget(mine)
    _event(f"PR로 올리지 못한 HQ 변경 {len(mine)}개를 되돌리고 다음 일로 넘어가요 · {reason[:120]}")
    return ""


def shelve_paths(paths: list[str], reason: str, title: str = "") -> str:
    """Revert these job pages (the in-job review could not fix them)."""
    paths = [p for p in dict.fromkeys(paths) if p]
    if not paths:
        return ""
    _revert(paths)
    _event(f"{title or f'파일 {len(paths)}개'}를 되돌리고 나머지는 그대로 가요 · {reason[:120]}")
    return ""


def drop_files_from_pr(required: list[str], reason: str) -> list[str]:
    """Take only the files the review still flags out of the open PR (2026-12-06), so the rest can merge.
    Works in a temporary worktree (the site folder and the owner's files are not touched). Returns the files
    taken out, or [] when nothing could be singled out (then the whole PR is closed)."""
    import tempfile
    from app import office
    flow = office.read_flow()
    pr = flow.get("pr") or {}
    branch = str(flow.get("branch") or "").strip()
    if not branch or branch in ("main", "master") or not required:
        return []
    _git("fetch", "-q", "origin")
    base = "origin/main" if _git("rev-parse", "--verify", "-q", "origin/main").returncode == 0 else "origin/master"
    files = [f for f in _git("diff", "--name-only", f"{base}...origin/{branch}").stdout.splitlines() if f.strip()]
    flagged = sorted({f for f in files for item in required if f in item or Path(f).name in item})
    if not flagged or len(flagged) >= len(files):
        return []
    if any(not any(f in item or Path(f).name in item for f in flagged) for item in required):
        return []   # a finding names no file: it may be about the whole PR
    tmp = Path(tempfile.mkdtemp(prefix="hq-drop-"))
    wt = tmp / "wt"
    try:
        if _git("worktree", "add", "-q", str(wt), f"origin/{branch}").returncode != 0:
            return []

        def g(*a):
            return subprocess.run(["git", "-C", str(wt), *a], capture_output=True, text=True, timeout=120)

        in_base = set(_git("ls-tree", "-r", "--name-only", base, "--", *flagged).stdout.split())
        for f in flagged:
            if f in in_base:
                g("checkout", base, "--", f)
            else:
                g("rm", "-q", "--", f)
        msg = f"HQ: 리뷰가 막은 파일 {len(flagged)}개를 이 PR에서 뺐어요"
        if g("-c", "user.name=Starful HQ", "-c", "user.email=hq@starful.local", "commit", "-qm", msg).returncode != 0:
            return []
        if g("push", "-q", "origin", f"HEAD:{branch}").returncode != 0:
            return []
    finally:
        _git("worktree", "remove", "--force", str(wt))
        shutil.rmtree(tmp, ignore_errors=True)
    office.write_flow(reviewed=False, verdict_ok=None, review="", required=[], needs_person=False,
                      review_round=0, seo_blockers=None)
    _event(f"PR #{pr.get('number')}에서 리뷰가 막은 파일 {len(flagged)}개를 빼고, 나머지는 다시 리뷰해요")
    return flagged


def reject_pr(reason: str) -> str:
    """Close the open PR (its diff stays on GitHub) and go back to main. Nothing is saved locally."""
    from app import office
    flow = office.read_flow()
    pr = flow.get("pr") or {}
    number = pr.get("number")
    branch = str(flow.get("branch") or "").strip() or _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    _git("fetch", "-q", "origin")
    base = "origin/main" if _git("rev-parse", "--verify", "-q", "origin/main").returncode == 0 else "origin/master"
    if number:
        subprocess.run(["gh", "pr", "close", str(number), "--comment", f"HQ: 닫았어요 ({reason[:200]})"],
                       cwd=str(_repo()), capture_output=True, text=True, timeout=120)
    if branch and branch not in ("main", "master"):
        _git("checkout", "-f", base.split("/", 1)[1])
        _git("pull", "-q", "--ff-only")
        _git("branch", "-D", branch)
    office.write_flow(pr=None, reviewed=False, verdict_ok=None, merged=False, needs_person=False, review="",
                      review_round=0, required=[], merge_conflict=False, last_pr=pr, rejected="")
    _event(f"PR #{number}을 닫았어요 · 다음 일로 넘어가요 · {reason[:120]}")
    return ""
