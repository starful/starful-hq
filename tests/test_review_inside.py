"""Review inside the job (2026-12-06): only a job's own files reach the PR; a page the review flags is
fixed with the finding in hand; a page that stays wrong is left out; findings become site rules."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from app import office, sites
from app.work import archive, jobfiles, learned, selfreview, workers


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    from app import snapshot
    r = tmp_path / "site"
    (r / "app" / "content").mkdir(parents=True)
    _git(r, "init", "-q", "-b", "main")
    (r / "app" / "content" / "a.md").write_text("---\ntitle: A\n---\nNiseko rental ¥4,000\n", encoding="utf-8")
    (r / "app" / "content" / "b.md").write_text("---\ntitle: B\n---\nbody B\n", encoding="utf-8")
    _git(r, "add", "-A")
    _git(r, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "base")
    cur = sites.current()
    monkeypatch.setattr(type(cur), "repo", property(lambda self: r), raising=False)
    monkeypatch.setattr(snapshot, "OKPY_ROOT", r)
    monkeypatch.setattr(snapshot, "owner_wip", lambda files=None: [])
    monkeypatch.setattr(sites, "ROOT", tmp_path)
    monkeypatch.setattr(office, "append_event", lambda **k: None)
    return r


class _W:
    role = "seoyeon"

    def say(self, *_a, **_k):
        pass


def test_only_job_files_are_recorded_and_strays_found(repo):
    began = time.time() - 1
    (repo / "app" / "content" / "a.md").write_text("---\ntitle: A\n---\nchanged\n", encoding="utf-8")
    assert jobfiles.strays(["x.sqlite3"]) == []            # rollout: nothing recorded yet → no strays
    jobfiles.record(jobfiles.changed_since(repo, began), "polish")
    (repo / "data").mkdir()
    (repo / "data" / "visitlog.sqlite3").write_bytes(b"db")
    assert jobfiles.changed_since(repo, began) == ["app/content/a.md"]   # runtime DB never counts as a job's file
    assert jobfiles.strays(["app/content/a.md", "data/visitlog.sqlite3"]) == ["data/visitlog.sqlite3"]
    jobfiles.clear()
    assert jobfiles.known() == set()


def test_flagged_page_is_fixed_and_the_rest_untouched(repo, monkeypatch):
    (repo / "app" / "content" / "a.md").write_text("---\ntitle: A\n---\nNiseko rental ¥6,500\n", encoding="utf-8")
    (repo / "app" / "content" / "b.md").write_text("---\ntitle: B\n---\nbody B better\n", encoding="utf-8")
    reviews = iter([["app/content/a.md — 니세코 가격이 다른 언어 글과 달라요"], []])
    monkeypatch.setattr(selfreview, "_review", lambda diff, stat: next(reviews))
    learned_from = []
    monkeypatch.setattr(learned, "learn", lambda f, s: learned_from.append(f) or [])
    fixed = []

    def fix(r, page, items):
        (r / page).write_text("---\ntitle: A\n---\nNiseko rental ¥4,000\n", encoding="utf-8")
        fixed.append((page, items))
        return True

    monkeypatch.setattr(selfreview, "_fix", fix)
    note = selfreview.run(_W(), ["app/content/a.md", "app/content/b.md"], "polish")
    assert fixed and fixed[0][0] == "app/content/a.md"
    assert "1편 고침" in note and "보관함" not in note
    assert "better" in (repo / "app" / "content" / "b.md").read_text()
    assert learned_from


def test_a_page_that_stays_wrong_is_left_out(repo, monkeypatch):
    (repo / "app" / "content" / "a.md").write_text("---\ntitle: A\n---\nWorkation Korea is great\n", encoding="utf-8")
    (repo / "app" / "content" / "b.md").write_text("---\ntitle: B\n---\nbody B better\n", encoding="utf-8")
    monkeypatch.setattr(selfreview, "_review", lambda diff, stat: ["app/content/a.md — Workation Korea는 실존 확인이 안 돼요"])
    monkeypatch.setattr(selfreview, "_fix", lambda r, p, i: False)
    monkeypatch.setattr(learned, "learn", lambda f, s: [])
    jobfiles.record(["app/content/a.md", "app/content/b.md"], "polish")
    note = selfreview.run(_W(), ["app/content/a.md", "app/content/b.md"], "polish")
    assert "1편은 보관함으로" in note
    assert "Workation" not in (repo / "app" / "content" / "a.md").read_text()   # page back as it was
    assert "better" in (repo / "app" / "content" / "b.md").read_text()          # the rest goes on
    assert jobfiles.known() == {"app/content/b.md"}
    kept = archive.entries()
    assert kept and "Workation" in kept[0]["reason"]


def test_learned_rules_go_into_the_review_prompt(repo, monkeypatch):
    monkeypatch.setattr(learned, "_ask", lambda prompt: "- 언어별 글의 가격·숫자는 한 출처로 맞춘다\n- 없음")
    added = learned.learn(["app/content/a.md — 니세코 가격이 영어 글과 달라요"], "test")
    assert added == ["언어별 글의 가격·숫자는 한 출처로 맞춘다"]
    assert "한 출처로 맞춘다" in learned.prompt_block()
    assert learned.learn(["같은 지적"], "test") == []   # same rule again is not added


def test_code_jobs_are_not_reviewed_here(repo):
    assert selfreview.run(_W(), ["app/routes.py"], "refactor") == ""


def test_rules_ride_along_on_claude_calls_of_a_page_job(repo, monkeypatch):
    monkeypatch.setattr(learned, "rules", lambda: [{"rule": "zh-tw 페이지는 번체로만 쓴다"}])
    seen = []
    call = learned._with_rules(lambda prompt, **k: seen.append(prompt) or "ok")
    learned.set_for_this_job(True)
    call("글을 써라")
    call("글을 써라\n" + learned.prompt_block())        # already there: not added twice
    learned.set_for_this_job(False)
    call("다른 일")
    assert "번체로만" in seen[0] and seen[1].count("번체로만") == 1 and "번체로만" not in seen[2]


def test_flagged_files_are_taken_out_of_the_pr_and_the_rest_stays(repo, tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", str(remote))
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "checkout", "-q", "-b", "feat/x")
    (repo / "app" / "content" / "a.md").write_text("---\ntitle: A\n---\nwrong price\n", encoding="utf-8")
    (repo / "app" / "content" / "c.md").write_text("---\ntitle: C\n---\nnew good page\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "pr")
    _git(repo, "push", "-q", "origin", "feat/x")
    _git(repo, "checkout", "-q", "main")
    flow = {"pr": {"number": 9}, "branch": "feat/x"}
    monkeypatch.setattr(office, "read_flow", lambda: dict(flow))
    monkeypatch.setattr(office, "write_flow", lambda **k: flow.update(k))
    out = archive.drop_files_from_pr(["app/content/a.md — 가격이 다른 언어 글과 달라요"], "리뷰 반려")
    assert out == ["app/content/a.md"]
    _git(repo, "fetch", "-q", "origin")
    left = _git(repo, "diff", "--name-only", "origin/main...origin/feat/x").stdout.split()
    assert left == ["app/content/c.md"]
    assert flow["reviewed"] is False
    assert archive.entries()[0]["title"].startswith("PR #9에서 뺀 파일 1개")
    # every file flagged → nothing singled out (the whole PR goes to the 보관함 as before)
    assert archive.drop_files_from_pr(["app/content/c.md 문제"], "x") == []


def test_excluding_an_idea_takes_it_out_of_the_queue(monkeypatch, tmp_path):
    from app.work import workqueue
    monkeypatch.setattr(workqueue, "_save", lambda state, sid=None: None)
    st = {"items": [{"source": "meeting", "pid": "p1", "idx": 5, "status": "queued"},
                    {"source": "meeting", "pid": "p1", "idx": 6, "status": "running"}]}
    monkeypatch.setattr(workqueue, "_state", lambda sid=None: st)
    monkeypatch.setattr(sites, "enabled", lambda: [sites.current()])
    assert workqueue.drop_meeting_row("p1", 5) == "dropped" and len(st["items"]) == 1
    assert workqueue.drop_meeting_row("p1", 6) == "running"


def test_a_frozen_site_shows_frozen_not_pr_step(monkeypatch):
    from app.work import seo_guard, workqueue
    monkeypatch.setattr(seo_guard, "frozen", lambda sid=None: {"until": "2026-12-31"})
    st = workqueue.line_stage()
    assert st["frozen"] and st["step"] == -1 and "12-31" in st["note"]
