"""Review inside the job, before any PR (2026-12-06).

Before: job → PR → review. A mistake was found only at the end, the whole PR was turned down, and the
worker never heard why, so the next try made it again. Now the same review runs on the job's own pages
as soon as the job ends:

1. review the pages the job changed (same rules as the PR review + the site's learned rules)
2. each blocking finding names its file → that page is fixed with the finding in hand (at most ROUNDS)
3. the fixed pages are reviewed again
4. a page that still fails is reverted (with what is still wrong noted); the rest goes on to the PR

Findings become the site's learned rules (learned.py), so the next job is told up front.
Pages only (content .md); code jobs keep their own checks (site tests) for now.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from app import sites

TASKS = ("write", "polish", "search", "ba_ja", "fix")   # jobs that write pages
ROUNDS = 2
MAX_PAGES = 20


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
                          capture_output=True, text=True, timeout=120).stdout


def _pages(repo: Path, files: list[str]) -> list[str]:
    from app.work.seo_guard import CONTENT_EXT
    return [f for f in files if f.lower().endswith(CONTENT_EXT) and "content/" in f and (repo / f).is_file()][:MAX_PAGES]


def _diff(repo: Path, pages: list[str]) -> tuple[str, str]:
    tracked = set(_git(repo, "ls-files", "--", *pages).split())
    parts, stat = [], []
    for f in pages:
        if f in tracked:
            d = _git(repo, "diff", "HEAD", "--", f)
            if d.strip():
                parts.append(d)
                stat.append(f"M {f}")
        else:
            text = (repo / f).read_text(encoding="utf-8", errors="replace")
            body = "".join(f"+{ln}\n" for ln in text.splitlines())
            parts.append(f"diff --git a/{f} b/{f}\nnew file\n--- /dev/null\n+++ b/{f}\n{body}")
            stat.append(f"A {f}")
    return "".join(parts), "\n".join(stat)


def _by_file(required: list[str], pages: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """Each finding → the page it names (full path, else the file name). Findings naming no page come back apart."""
    out: dict[str, list[str]] = {}
    loose: list[str] = []
    for item in required:
        hit = [p for p in pages if p in item] or [p for p in pages if Path(p).name in item]
        if not hit and len(pages) == 1:
            hit = pages
        if not hit:
            loose.append(item)
        for p in hit:
            out.setdefault(p, []).append(item)
    return out, loose


def _review(diff: str, stat: str) -> list[str]:
    from app.work import workers
    text = workers.review_text(diff, stat, again=(
        "이번 리뷰는 PR 전에 일한 사람이 스스로 고치려고 하는 리뷰다. 기준은 PR 리뷰와 똑같이 보되, "
        "필수마다 어느 파일의 무엇이 틀렸는지와 어떻게 고치면 되는지를 함께 적어라.\n"))
    required, _ = workers.split_review(text)
    return required


def _fix(repo: Path, page: str, findings: list[str]) -> bool:
    """Rewrite one page so the findings are gone. False when the answer looks unsafe (page kept as it was)."""
    from app.work import learned, workers
    workers._okadmin_import()
    from llm_claude import MODEL_HEAVY, claude_text
    path = repo / page
    old = path.read_text(encoding="utf-8", errors="replace")
    prompt = (
        f"아래는 {sites.current().about} 사이트의 글 파일({page})이다. 리뷰 지적을 모두 고쳐라.\n"
        "- 지적과 관계없는 부분은 한 글자도 바꾸지 마라. 머리말(--- 사이 YAML)의 키와 순서, 글의 언어는 그대로 둔다.\n"
        "- 사실을 확인할 수 없는 내용은 지어내지 말고 그 문장이나 항목을 빼라.\n"
        "- 같은 내용의 다른 언어 글과 숫자·이름이 다르다는 지적이면, 더 보수적인(확실한) 쪽으로 맞추거나 숫자를 빼라.\n"
        "- 고친 파일 전체만 그대로 출력해라. 설명, 코드 블록 표시(```)는 쓰지 마라.\n\n"
        + learned.prompt_block()
        + "리뷰 지적:\n" + "".join(f"- {x}\n" for x in findings)
        + f"\n파일 내용:\n{old}"
    )
    new = (claude_text(prompt, timeout_sec=900, model=MODEL_HEAVY) or "").strip("\n")
    if new.startswith("```"):
        new = "\n".join(new.splitlines()[1:])
        if new.rstrip().endswith("```"):
            new = new.rstrip()[:-3]
    new = new.strip("\n") + "\n"
    if not new.strip() or (old.lstrip().startswith("---") and not new.lstrip().startswith("---")):
        return False
    if not (0.5 <= len(new) / max(len(old), 1) <= 2.0):
        return False
    from app.work import seo_guard
    if seo_guard.page_problem(old, new):
        return False
    path.write_text(new, encoding="utf-8")
    return True


def run(work: Any, files: list[str], task: str) -> str:
    """Review → fix → review again the job's pages. Returns a short note for the job's last line."""
    if task not in TASKS:
        return ""
    repo = Path(sites.current().repo)
    pages = _pages(repo, files)
    if not pages:
        return ""
    from app.work import archive, jobfiles, learned
    work.say(f"올리기 전에 {len(pages)}편 스스로 리뷰하는 중")
    required = _review(*_diff(repo, pages))
    if not required:
        return f" · 스스로 리뷰 통과 ({len(pages)}편)"
    learned.learn(required, f"{task} 일 안 리뷰")
    todo, _loose = _by_file(required, pages)   # findings naming no page: the PR review sees them again
    fixed: set[str] = set()
    for rnd in range(1, ROUNDS + 1):
        if not todo:
            break
        work.say(f"리뷰 지적대로 {len(todo)}편 고치는 중 ({rnd}번째)")
        for page, items in list(todo.items()):
            try:
                if _fix(repo, page, items):
                    fixed.add(page)
            except Exception as exc:  # noqa: BLE001 - one page failing must not stop the others
                print(f"selfreview fix {page}: {exc}")
        again = _review(*_diff(repo, list(todo)))
        todo, _ = _by_file(again, list(todo))
    left = sorted(todo)
    if left:
        why = " / ".join(todo[left[0]])[:400]
        archive.shelve_paths(left, f"스스로 리뷰에서 {ROUNDS}번 고쳐도 남은 지적: {why}",
                             title=f"못 고친 글 {len(left)}편")
        jobfiles.forget(left)
    note = f" · 스스로 리뷰: 지적 {len(required)}개, {len(fixed - set(left))}편 고침"
    if left:
        note += f", {len(left)}편은 되돌렸어요 (남은 지적: {todo[left[0]][0][:80]})"
    return note
