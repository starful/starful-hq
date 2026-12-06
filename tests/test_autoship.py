"""자동 진행: the next step after each job (changes → PR → review → merge → deploy)."""
from app.work import autoship
from app.office import jobs
from app import office
from app import sites
from app.work import workers
from app.work import archive
from app import tools


def _setup(monkeypatch, tmp_path, flow, dirty=False, busy=()):
    started = []
    monkeypatch.setattr(workers, "sync_merged_pr_from_github", lambda: None)
    monkeypatch.setattr(workers, "ensure_on_main_if_idle", lambda: False)
    monkeypatch.setattr(tools, "claude_blocked", lambda: (False, ""))
    monkeypatch.setattr(tools, "line_stopped", lambda: "")
    monkeypatch.setattr(archive, "reject_pr", lambda reason: started.append(("reject", reason)) or "a1")
    monkeypatch.setattr(autoship, "_deploy_ready", lambda: (True, ""))
    monkeypatch.setattr(autoship, "STATE_PATH", tmp_path / "autoship.json")
    monkeypatch.setattr(office, "read_flow", lambda: dict(flow))
    monkeypatch.setattr(autoship, "_dirty", lambda: dirty)
    monkeypatch.setattr(autoship, "_site_busy", lambda sid: list(busy))
    monkeypatch.setattr(workers, "_pr_has_posts", lambda f: True)
    monkeypatch.setattr(jobs, "start_task", lambda task, line, *a, **k: started.append((task, a)) or "x")
    return started


def test_steps_in_order(monkeypatch, tmp_path):
    with sites.use("okpy"):
        s = _setup(monkeypatch, tmp_path, {}, dirty=True)
        autoship.next_step()
        assert s[-1][0] == "issue"                                   # changes → PR
        s = _setup(monkeypatch, tmp_path, {"pr": {"number": 7}})
        autoship.next_step()
        assert s[-1][0] == "review" and s[-1][1] == (workers.review_and_merge,)   # PR → review
        s = _setup(monkeypatch, tmp_path, {"pr": {"number": 7}, "reviewed": True, "verdict_ok": True})
        autoship.next_step()
        assert s[-1][0] == "review" and s[-1][1][-1] is True        # passed → merge
        s = _setup(monkeypatch, tmp_path, {"pr": {"number": 7}, "reviewed": True, "verdict_ok": False, "review_round": 1})
        autoship.next_step()
        assert s[-1][0] == "fix"                                     # still inside the two fix rounds
        s = _setup(monkeypatch, tmp_path, {"pr": {"number": 7}, "reviewed": True, "verdict_ok": False, "review_round": 2})
        autoship.next_step()
        assert s[-1][0] == "reject"                                  # two rounds used → archive, the line moves on
        s = _setup(monkeypatch, tmp_path, {"pr": {"number": 7}, "merged": True, "deployed": False})
        autoship.next_step()
        assert s[-1][0] == "deploy"                                  # merged → deploy
        # Merged but still dirty (pages built on feat/) → next PR, not stuck on deploy
        monkeypatch.setattr(workers, "ensure_on_main_if_idle", lambda: True)
        s = _setup(monkeypatch, tmp_path, {"pr": {"number": 7}, "merged": True, "deployed": False}, dirty=True)
        autoship.next_step()
        assert s[-1][0] == "issue"


def test_waits_and_stops(monkeypatch, tmp_path):
    with sites.use("okpy"):
        s = _setup(monkeypatch, tmp_path, {}, dirty=True, busy=["seoyeon"])
        assert autoship.next_step() is None and not s                # someone still working: wait for the batch
        s = _setup(monkeypatch, tmp_path, {}, dirty=True)
        monkeypatch.setattr(tools, "line_stopped", lambda: "전체 멈춤 중")
        assert autoship.next_step() is None and not s                # 전체 멈춤: nothing starts
        assert not autoship.enabled()


def test_a_dead_freeze_sentence_does_not_archive(monkeypatch, tmp_path):
    from app.work import seo_guard
    flow = {
        "pr": {"number": 93}, "reviewed": True, "verdict_ok": False, "review_round": 0,
        "required": ["주거 시작 시점이 서로 다름"],
        "seo_blockers": ["이 사이트는 2026-12-22까지 콘텐츠 변경 동결이에요 (노출 급락 감지 2026-11-22)"],
    }
    with sites.use("okpy"):
        s = _setup(monkeypatch, tmp_path, flow)
        monkeypatch.setattr(seo_guard, "frozen", lambda site_id=None: None)
        monkeypatch.setattr(office, "write_flow", lambda **k: None)
        autoship.next_step()
        assert s[-1][0] == "fix"
        s = _setup(monkeypatch, tmp_path, flow)
        monkeypatch.setattr(seo_guard, "frozen", lambda site_id=None: {"until": "2026-12-22"})
        autoship.next_step()
        assert s[-1][0] == "reject" and "동결" in s[-1][1]


def test_merge_conflict_goes_to_the_archive(monkeypatch, tmp_path):
    with sites.use("okpy"):
        flow = {"pr": {"number": 114}, "reviewed": True, "verdict_ok": True, "merge_conflict": True}
        s = _setup(monkeypatch, tmp_path, flow)
        assert autoship.next_step() is None
        assert s and s[-1][0] == "reject" and "충돌" in s[-1][1]


def test_stage_shows_deployed_without_confirm(monkeypatch, tmp_path):
    with sites.use("okpy"):
        _setup(monkeypatch, tmp_path, {"deployed": True, "deployed_at": "2026-10-24 08:30"})
        st = autoship.stage({})
        assert st["key"] == "check" and not st["needs_person"] and st["url"] == "https://okpy.net"
        assert "올렸어요" in st["label"] and st["office"] == "datalab" and st["floor_label"] == "1층"
        # mark_checked still clears the banner (하위 호환 · UI 버튼은 없음)
        autoship.mark_checked()
        assert autoship.stage({})["key"] == "idle"


def test_no_floor_switch_only_closed_floors_and_the_stop(monkeypatch, tmp_path):
    from app.office import staffing
    monkeypatch.setattr(tools, "line_stopped", lambda: "")
    monkeypatch.setattr(staffing, "closed_offices", lambda: ["playground"])
    assert autoship.enabled(office_id="datalab")
    assert not autoship.enabled(office_id="playground")   # lights off
    autoship.set_enabled(False, office_id="datalab")      # old callers: no effect
    assert autoship.enabled(office_id="datalab")
