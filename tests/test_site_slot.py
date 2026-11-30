"""File work goes through the queue; one site runs one file job at a time, only with no open PR (2026-11-30)."""

from __future__ import annotations

from app.office import jobs
from app.work import marketing, workqueue


def _isolate(monkeypatch, tmp_path, flow=None, dirty=()):
    from app import office, snapshot
    jobs.JOBS.clear()
    monkeypatch.setattr(office, "read_flow", lambda: dict(flow or {}))
    monkeypatch.setattr(snapshot, "_git_all_dirty", lambda: list(dirty))
    monkeypatch.setattr(snapshot, "owner_wip", lambda files=None: [])
    rows = []
    monkeypatch.setattr(workqueue, "enqueue", lambda item, site_id=None: rows.append(item) or {"id": "x"})
    monkeypatch.setattr(workqueue, "kick", lambda sid: None)
    monkeypatch.setattr(workqueue, "prefs", lambda *a: {"queue_paused": False})
    monkeypatch.setattr(workqueue, "_state", lambda *a: {"paused": False, "items": []})
    return rows


def test_a_button_puts_file_work_in_the_queue(monkeypatch, tmp_path):
    rows = _isolate(monkeypatch, tmp_path)
    jobs.reset_request()
    who = jobs.start_task("polish", "다듬기 시작", marketing.polish_many, ["a.md"], "")
    assert who is None and rows and rows[0]["task"] == "polish"
    assert jobs.request_result()["code"] == "queued"


def test_the_queue_waits_while_a_pr_is_open(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, flow={"pr": {"number": 7}, "merged": False})
    assert "PR #7" in jobs.site_slot()
    called = []
    with jobs.no_queue():
        jobs.reset_request()
        who = jobs.start_task("polish", "다듬기 시작", lambda w, *a: called.append(1) or "ok")
    assert who is None and not called and jobs.request_result()["code"] == "slot"


def test_unshipped_changes_also_wait(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, dirty=["app/content/x.md"])
    assert "PR로 안 올린" in jobs.site_slot()


def test_free_site_starts_from_the_queue(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    assert jobs.site_slot() == ""


def test_non_file_work_is_not_gated(monkeypatch, tmp_path):
    rows = _isolate(monkeypatch, tmp_path, flow={"pr": {"number": 7}, "merged": False})
    assert jobs._file_gate("analyze", "분석", marketing.analyze, ()) is False
    assert not rows
