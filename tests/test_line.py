"""One line per site (2026-11-30): 일 → PR → 리뷰 → 머지 → 배포, driven by the run queue.
Nothing stalls the line for a person except a failed deploy; the one switch is 전체 멈춤."""

from __future__ import annotations

import subprocess
import time

from app import office, sites, tools
from app.office import jobs
from app.work import archive, autoship, seo_guard, watchdog, workers, workqueue


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)


def _repo(tmp_path):
    r = tmp_path / "site"
    (r / "app" / "content").mkdir(parents=True)
    _git(r, "init", "-q", "-b", "main")
    (r / "app" / "content" / "a.md").write_text("---\ntitle: A\n---\nbody A\n", encoding="utf-8")
    _git(r, "add", "-A")
    _git(r, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "base")
    return r


def _site_repo(monkeypatch, r):
    from app import snapshot
    cur = sites.current()
    monkeypatch.setattr(type(cur), "repo", property(lambda self: r), raising=False)
    monkeypatch.setattr(snapshot, "OKPY_ROOT", r)
    monkeypatch.setattr(snapshot, "owner_wip", lambda files=None: [])
    monkeypatch.setattr(sites, "ROOT", r.parent)


def test_one_switch_only(monkeypatch, tmp_path):
    monkeypatch.setattr(tools, "_STOP_PATH", tmp_path / "stop.json")
    monkeypatch.setattr(tools, "_HALT_PATH", tmp_path / "halt.json")
    monkeypatch.setattr(office, "append_event", lambda **k: None)
    assert tools.line_stopped() == "" and autoship.enabled(office_id="datalab")
    tools.set_manual_stop(True)
    assert tools.line_stopped() and not autoship.enabled(office_id="datalab")
    assert workqueue._stopped()
    tools.set_manual_stop(False)
    assert tools.line_stopped() == ""


def test_a_first_review_fail_starts_a_fix_instead_of_the_archive(monkeypatch, tmp_path):
    flow = {"pr": {"number": 9}, "reviewed": True, "verdict_ok": False, "required": ["오타"]}
    monkeypatch.setattr(office, "read_flow", lambda: dict(flow))
    monkeypatch.setattr(autoship, "_site_busy", lambda sid: [])
    monkeypatch.setattr(workers, "sync_merged_pr_from_github", lambda: None)
    monkeypatch.setattr(workers, "ensure_on_main_if_idle", lambda: False)
    monkeypatch.setattr(workers, "_pr_has_posts", lambda f: True)
    monkeypatch.setattr(tools, "claude_blocked", lambda: (False, ""))
    monkeypatch.setattr(autoship, "enabled", lambda *a, **k: True)
    got = []
    monkeypatch.setattr(archive, "reject_pr", lambda reason: got.append(reason) or "id1")
    started = []
    monkeypatch.setattr(jobs, "start_task", lambda *a, **k: started.append(a[0]) or "x")
    autoship.next_step()
    assert not got and started == ["fix"]


def test_a_review_that_still_fails_after_two_rounds_goes_to_the_archive(monkeypatch, tmp_path):
    flow = {"pr": {"number": 9}, "reviewed": True, "verdict_ok": False, "required": ["오타"],
            "review_round": workers.MAX_FIX_ROUNDS}
    monkeypatch.setattr(office, "read_flow", lambda: dict(flow))
    monkeypatch.setattr(autoship, "_site_busy", lambda sid: [])
    monkeypatch.setattr(workers, "sync_merged_pr_from_github", lambda: None)
    monkeypatch.setattr(workers, "ensure_on_main_if_idle", lambda: False)
    monkeypatch.setattr(tools, "claude_blocked", lambda: (False, ""))
    monkeypatch.setattr(autoship, "enabled", lambda *a, **k: True)
    got = []
    monkeypatch.setattr(archive, "reject_pr", lambda reason: got.append(reason) or "id1")
    started = []
    monkeypatch.setattr(jobs, "start_task", lambda *a, **k: started.append(a) or "x")
    autoship.next_step()
    assert got and "리뷰 반려" in got[0] and not started


def test_pr_creation_failing_three_times_shelves_the_change(monkeypatch, tmp_path):
    monkeypatch.setattr(office, "read_flow", lambda: {})
    monkeypatch.setattr(autoship, "_site_busy", lambda sid: [])
    monkeypatch.setattr(autoship, "_dirty", lambda: True)
    monkeypatch.setattr(workers, "sync_merged_pr_from_github", lambda: None)
    monkeypatch.setattr(workers, "ensure_on_main_if_idle", lambda: False)
    monkeypatch.setattr(tools, "claude_blocked", lambda: (False, ""))
    monkeypatch.setattr(autoship, "enabled", lambda *a, **k: True)
    monkeypatch.setattr(watchdog, "PATH", tmp_path / "wd.json")
    for _ in range(3):
        watchdog.record(sites.current_id(), "issue", False, "못 했어요. Claude가 JSON을 주지 않았어요")
    got = []
    monkeypatch.setattr(archive, "shelve_dirty", lambda reason: got.append(reason) or "id2")
    autoship.next_step()
    assert got and "3번 실패" in got[0]
    assert watchdog.blocked(sites.current_id(), "issue") is None


def test_shelve_reverts_only_job_files_and_keeps_nothing(monkeypatch, tmp_path):
    """No 보관함 (2026-12-06): the line's own files go back, anything else stays, nothing is saved."""
    from app.work import jobfiles
    r = _repo(tmp_path)
    _site_repo(monkeypatch, r)
    monkeypatch.setattr(office, "append_event", lambda **k: None)
    (r / "app" / "content" / "a.md").write_text("---\ntitle: A\n---\nbody A changed\n", encoding="utf-8")
    (r / "app" / "content" / "b.md").write_text("---\ntitle: B\n---\nowner new page\n", encoding="utf-8")
    jobfiles.record(["app/content/a.md"], "polish")
    archive.shelve_dirty("테스트")
    assert "changed" not in (r / "app" / "content" / "a.md").read_text(encoding="utf-8")   # job file back
    assert (r / "app" / "content" / "b.md").read_text(encoding="utf-8").endswith("owner new page\n")  # untouched
    assert archive.entries() == []
    assert archive.restore("anything")["ok"] is False
    assert not (tmp_path / "data" / "archive").exists()


def test_a_failed_job_leaves_nothing_behind(monkeypatch, tmp_path):
    r = _repo(tmp_path)
    _site_repo(monkeypatch, r)
    began = time.time() - 1
    (r / "app" / "content" / "a.md").write_text("half written", encoding="utf-8")
    (r / "app" / "content" / "c.md").write_text("half new", encoding="utf-8")
    undone = seo_guard.revert_since(r, began)
    assert sorted(undone) == ["app/content/a.md", "app/content/c.md"]
    assert _git(r, "status", "--porcelain").stdout.strip() == ""


def test_line_stage_reads_the_flow(monkeypatch):
    jobs.JOBS.clear()
    monkeypatch.setattr(jobs, "site_slot", lambda site_id=None: "")
    monkeypatch.setattr(office, "read_flow", lambda: {"pr": {"number": 3}, "reviewed": True, "verdict_ok": True})
    assert workqueue.line_stage()["step"] == 3
    monkeypatch.setattr(office, "read_flow", lambda: {"merged": True, "deployed": False})
    assert workqueue.line_stage()["step"] == 4
    monkeypatch.setattr(office, "read_flow", lambda: {})
    assert workqueue.line_stage()["step"] == -1
