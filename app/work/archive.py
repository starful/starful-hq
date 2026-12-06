"""보관함 (2026-11-30): work the line could not ship is kept here, never lost, and the line moves on.

- a PR the review or the merge guard turned down → `reject_pr`: its diff is saved, the PR closed,
  the repo back on main.
- changes that could not become a PR (PR creation kept failing) → `shelve_dirty`: the changed files are
  saved and the working tree cleaned (the owner's own uncommitted files are never touched).
- `restore(id)`: the saved change comes back as uncommitted changes, so the line opens a new PR for it.

Each entry: data/archive/<site>/<id>/ with meta.json, changes.patch (tracked files) and files/ (new files).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from app import sites


def _root(site_id: str | None = None) -> Path:
    return sites.ROOT / "data" / "archive" / (site_id or sites.current_id())


def _repo() -> Path:
    return Path(sites.current().repo)


def _git(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(_repo()), *args],
                          capture_output=True, text=True, timeout=120, check=check)


def _new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _save(kind: str, reason: str, patch: str, new_files: list[str], extra: dict[str, Any]) -> str:
    aid = _new_id()
    box = _root() / aid
    box.mkdir(parents=True, exist_ok=True)
    (box / "changes.patch").write_text(patch, encoding="utf-8")
    for rel in new_files:
        src = _repo() / rel
        if src.is_file():
            dst = box / "files" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    meta = {"id": aid, "at": datetime.now().strftime("%Y-%m-%d %H:%M"), "kind": kind, "reason": reason[:600],
            "files": sorted({*_patch_files(patch), *new_files}), "new_files": new_files, **extra}
    (box / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return aid


def _patch_files(patch: str) -> list[str]:
    return [ln[6:] for ln in patch.splitlines() if ln.startswith("+++ b/")]


def _event(text: str) -> None:
    try:
        from app import office
        office.append_event(who="HQ", dept="보관함", text=text, state="wait")
    except Exception as exc:  # noqa: BLE001
        print(f"archive event: {exc}")


def shelve_dirty(reason: str) -> str:
    """Save the line's uncommitted changes and clean them out of the working tree. Returns the entry id."""
    from app import snapshot
    files = snapshot._git_all_dirty() or []
    owner = set(snapshot.owner_wip(files))
    mine = [f for f in files if f not in owner]
    if not mine:
        return ""
    tracked = set(_git("ls-files", "--", *mine).stdout.split())
    changed = [f for f in mine if f in tracked]
    new = [f for f in mine if f not in tracked]
    patch = _git("diff", "HEAD", "--binary", "--", *changed).stdout if changed else ""
    aid = _save("shelved", reason, patch, new, {"title": f"PR로 못 올린 변경 {len(mine)}개"})
    if changed:
        _git("checkout", "HEAD", "--", *changed)
    for rel in new:
        try:
            (_repo() / rel).unlink()
        except OSError:
            pass
    _event(f"PR로 올리지 못한 변경 {len(mine)}개를 보관함에 두고 다음 일로 넘어가요 · {reason[:120]}")
    return aid


def shelve_paths(paths: list[str], reason: str, title: str = "") -> str:
    """Save only these changed files and put them back as they were (new ones removed). Returns the entry id.
    Used for pages the in-job review could not fix and for stray files no job made (2026-12-06)."""
    paths = [p for p in dict.fromkeys(paths) if p]
    if not paths:
        return ""
    tracked = set(_git("ls-files", "--", *paths).stdout.split())
    changed = [f for f in paths if f in tracked]
    new = [f for f in paths if f not in tracked]
    patch = _git("diff", "HEAD", "--binary", "--", *changed).stdout if changed else ""
    aid = _save("pages", reason, patch, new, {"title": title or f"뺀 파일 {len(paths)}개"})
    if changed:
        _git("checkout", "HEAD", "--", *changed)
    for rel in new:
        try:
            (_repo() / rel).unlink()
        except OSError:
            pass
    _event(f"{title or f'파일 {len(paths)}개'}를 보관함에 두고 나머지는 그대로 가요 · {reason[:120]}")
    return aid


def drop_files_from_pr(required: list[str], reason: str) -> list[str]:
    """Take only the files the review still flags out of the open PR (2026-12-06), so the rest can merge.
    Works in a temporary worktree (the site folder and the owner's files are not touched). Returns the files
    taken out, or [] when nothing could be singled out (then the whole PR goes to the 보관함 as before)."""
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
    patch = _git("diff", "--binary", f"{base}...origin/{branch}", "--", *flagged).stdout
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
        msg = f"HQ: 리뷰가 막은 파일 {len(flagged)}개를 이 PR에서 뺐어요 (보관함)"
        if g("-c", "user.name=Starful HQ", "-c", "user.email=hq@starful.local", "commit", "-qm", msg).returncode != 0:
            return []
        if g("push", "-q", "origin", f"HEAD:{branch}").returncode != 0:
            return []
    finally:
        _git("worktree", "remove", "--force", str(wt))
        shutil.rmtree(tmp, ignore_errors=True)
    _save("pages", reason, patch, [], {"title": f"PR #{pr.get('number')}에서 뺀 파일 {len(flagged)}개",
                                       "pr": pr.get("number"), "from_pr": True})
    office.write_flow(reviewed=False, verdict_ok=None, review="", required=[], needs_person=False,
                      review_round=0, seo_blockers=None)
    _event(f"PR #{pr.get('number')}에서 리뷰가 막은 파일 {len(flagged)}개만 보관함으로 빼고, 나머지는 다시 리뷰해요")
    return flagged


def reject_pr(reason: str) -> str:
    """Save the open PR's change, close the PR, go back to main. Returns the entry id."""
    from app import office
    flow = office.read_flow()
    pr = flow.get("pr") or {}
    number = pr.get("number")
    branch = str(flow.get("branch") or "").strip() or _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    _git("fetch", "-q", "origin")
    base = "origin/main" if _git("rev-parse", "--verify", "-q", "origin/main").returncode == 0 else "origin/master"
    patch = _git("diff", "--binary", f"{base}...{branch}").stdout if branch and branch not in ("main", "master") else ""
    dup = next((e for e in entries(limit=50) if number and e.get("pr") == number), None)
    aid = dup["id"] if dup else _save("rejected", reason, patch, [], {
        "title": str(pr.get("title") or f"PR #{number}"), "pr": number, "pr_url": pr.get("url"),
        "review": str(flow.get("review") or "")[:4000], "branch": branch,
    })
    if number:
        subprocess.run(["gh", "pr", "close", str(number), "--comment",
                        f"HQ: 보관함으로 옮기고 닫았어요 ({reason[:200]})"],
                       cwd=str(_repo()), capture_output=True, text=True, timeout=120)
    if branch and branch not in ("main", "master"):
        _git("checkout", "-f", base.split("/", 1)[1])
        _git("pull", "-q", "--ff-only")
        _git("branch", "-D", branch)
    office.write_flow(pr=None, reviewed=False, verdict_ok=None, merged=False, needs_person=False, review="",
                      review_round=0, required=[], merge_conflict=False, last_pr=pr, rejected=aid)
    _event(f"PR #{number}을 보관함에 두고 닫았어요 · 다음 일로 넘어가요 · {reason[:120]}")
    return aid


def entries(site_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    root = _root(site_id)
    if not root.is_dir():
        return []
    out = []
    for box in sorted(root.iterdir(), reverse=True):
        try:
            meta = json.loads((box / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if meta.get("restored"):
            continue
        out.append(meta)
        if len(out) >= limit:
            break
    return out


def restore(aid: str) -> dict[str, Any]:
    """Put a saved change back as uncommitted changes (the line then opens a PR for it)."""
    from app.office import jobs
    box = _root() / aid
    if not aid or "/" in aid or not (box / "meta.json").is_file():
        return {"ok": False, "msg": "보관함에서 찾지 못했어요"}
    why = jobs.site_slot()
    if why:
        return {"ok": False, "msg": f"지금은 되살릴 수 없어요 · {why}"}
    meta = json.loads((box / "meta.json").read_text(encoding="utf-8"))
    patch = box / "changes.patch"
    if patch.is_file() and patch.read_text(encoding="utf-8").strip():
        res = _git("apply", "--3way", "--whitespace=nowarn", str(patch))
        if res.returncode != 0:
            return {"ok": False, "msg": f"지금 main과 겹쳐서 되살리지 못했어요 · {(res.stderr or '').strip()[:160]}"}
    files = box / "files"
    if files.is_dir():
        for src in files.rglob("*"):
            if src.is_file():
                dst = _repo() / src.relative_to(files)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
    _git("reset", "-q")   # leave them as plain uncommitted changes
    meta["restored"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    (box / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    _event(f"보관함에서 되살렸어요 · {meta.get('title') or aid} · 새 PR로 올라가요")
    return {"ok": True, "msg": f"되살렸어요 · {meta.get('title') or aid} · 곧 새 PR로 올라가요"}
