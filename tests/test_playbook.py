"""Playbook (2026-12-11): one run owns CompanyDB 「회사 추가」 from build to live site."""

from __future__ import annotations

import subprocess
import types
from pathlib import Path

import pytest

from app import office, sites
from app.work import playbook

GOOD = ("<html><body><h1>Snowflake Inc.</h1>" + "<p>Revenue $3.6B $4.7B Operating profit -$1.5B -$1.4B "
        "Takeaway: mixed signals, operating margin is -30.6% while cash flow stayed positive.</p>" * 20 + "</body></html>")


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)


def test_machine_check_catches_broken_pages():
    assert playbook.machine_check(GOOD) == []
    assert any("짧" in p for p in playbook.machine_check("<p>Revenue $1B</p>"))
    assert any("None" in p for p in playbook.machine_check(GOOD.replace("$4.7B", "None")))
    assert any("영어" in p for p in playbook.machine_check(GOOD.replace("mixed signals", "売上高と営業利益が大きく伸びた" * 40)))


def test_silent_reviewer_does_not_ship(monkeypatch):
    monkeypatch.setattr(playbook, "_ask_review", lambda text, title: {})
    assert playbook.review(GOOD, "x")
    monkeypatch.setattr(playbook, "_ask_review", lambda text, title: {
        "english": True, "no_placeholder": True, "numbers_coherent": False, "takeaway_fits": True,
        "problems": ["numbers_coherent: 매출이 늘었는데 ▼로 표시"]})
    assert playbook.review(GOOD, "x") == ["numbers_coherent: 매출이 늘었는데 ▼로 표시"]
    monkeypatch.setattr(playbook, "_ask_review", lambda text, title: {k: True for k, _ in playbook.CHECKLIST})
    assert playbook.review(GOOD, "x") == []


@pytest.fixture
def site(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    repo = tmp_path / "companydb"
    (repo / "output" / "companies").mkdir(parents=True)
    (repo / "data").mkdir()
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    (repo / "data" / "catalog.json").write_text("[]", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "base")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-q", "origin", "main")
    cur = sites.current()
    monkeypatch.setattr(type(cur), "repo", property(lambda self: repo), raising=False)
    monkeypatch.setattr(playbook, "_history_path", lambda: tmp_path / "playbooks.json")
    monkeypatch.setattr(office, "append_event", lambda **k: None)
    return repo


def test_one_run_builds_checks_and_ships_only_what_passed(site, monkeypatch):
    from app import tools
    from app.content import cdbcontent as cdb
    from app.work import workers
    picks = [{"row": {"market": "US", "ticker": t, "name": t}} for t in ("SNOW", "BAD", "NOFILE")]
    monkeypatch.setattr(cdb, "queue_picks", lambda: picks)
    monkeypatch.setattr(tools, "need", lambda *a: None)

    def add_company(work, m, t, row):
        if t == "NOFILE":
            (site / "data" / "catalog.json").write_text("[1]", encoding="utf-8")   # a half write that must go
            return {"ok": False, "error": "No annual revenue/income in SEC facts"}
        (site / "output" / "companies" / f"{t}.html").write_text(GOOD if t == "SNOW" else "<p>None</p>", encoding="utf-8")
        return {"ok": True, "ticker": t, "title": f"{t} Inc."}

    monkeypatch.setattr(cdb, "add_company", add_company)
    monkeypatch.setattr(cdb, "page_path_for_ticker", lambda t: (site / "output" / "companies" / f"{t}.html")
                        if (site / "output" / "companies" / f"{t}.html").is_file() else None)
    skipped = []
    monkeypatch.setattr(cdb, "mark_skipped", lambda m, t, **k: skipped.append(t) or (site / "data" / "skip.json").write_text(t))
    monkeypatch.setattr(cdb, "drop_from_queue", lambda m, t: True)
    monkeypatch.setattr(playbook, "_ask_review", lambda text, title: {k: True for k, _ in playbook.CHECKLIST})
    finds = []

    def find(work, n=10):
        finds.append(n)
        (site / "data" / "universe_extra.json").write_text('{"US": []}', encoding="utf-8")

    monkeypatch.setattr(workers, "find_and_queue_companies", find)
    gh_calls = []

    def gh(repo, *args, timeout=120):
        gh_calls.append(args[:2])
        if args[:2] == ("pr", "create"):
            return types.SimpleNamespace(returncode=0, stdout="https://github.com/x/companydb/pull/77\n", stderr="")
        if args[:2] == ("pr", "merge"):   # stand-in for GitHub: put the branch on main
            br = args[2]
            _git(repo, "checkout", "-q", "main")
            _git(repo, "merge", "-q", "--squash", br)
            _git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "squash")
            _git(repo, "push", "-q", "origin", "main")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(playbook, "_gh", gh)
    deployed = []
    monkeypatch.setattr(workers, "deploy", lambda work: deployed.append(1) or "사이트에 올렸어요")
    work = types.SimpleNamespace(say=lambda *a, **k: None, role="sakura")

    line = playbook.run_companydb_add(work, 3)

    assert "1곳 추가" in line and "PR #77" in line and "배포까지 끝" in line
    assert ("pr", "create") in gh_calls and ("pr", "merge") in gh_calls and deployed
    assert (site / "output" / "companies" / "SNOW.html").is_file()
    assert not (site / "output" / "companies" / "BAD.html").exists()          # failed check → put back
    assert (site / "data" / "catalog.json").read_text() == "[]"              # half write of NOFILE put back
    assert skipped == ["NOFILE"]
    assert finds == [6]                       # queue used up before 3 pages → looked for more once
    assert not playbook.history()[0]["failed"]
    run = playbook.history()[0]
    assert [a["ticker"] for a in run["added"]] == ["SNOW"]
    assert run["dropped"][0]["company"].startswith("US BAD") and run["skipped"][0]["company"].startswith("US NOFILE")
    assert _git(site, "status", "--porcelain").stdout.strip() == ""
    assert _git(site, "branch", "--show-current").stdout.strip() == "main"


def test_a_busy_site_does_not_start(monkeypatch):
    from app.office import jobs
    monkeypatch.setattr(sites, "current_id", lambda: "companydb")
    monkeypatch.setattr(jobs, "site_slot", lambda site_id=None: "열린 PR #5이 머지된 뒤 다음 일을 시작해요")
    from app import tools
    monkeypatch.setattr(tools, "line_stopped", lambda: "")
    ok, msg = playbook.start("companydb_add", 3)
    assert not ok and "PR #5" in msg


def test_an_empty_queue_finds_companies_first(site, monkeypatch):
    from app import tools
    from app.content import cdbcontent as cdb
    from app.work import workers
    monkeypatch.setattr(tools, "need", lambda *a: None)
    found = []
    state = {"picks": []}
    monkeypatch.setattr(cdb, "queue_picks", lambda: state["picks"])

    def find(work, n=10):
        found.append(n)
        (site / "data" / "universe_extra.json").write_text('{"US": ["ZZZ"]}', encoding="utf-8")
        state["picks"] = []   # all found ones already covered → stops cleanly

    monkeypatch.setattr(workers, "find_and_queue_companies", find)
    work = types.SimpleNamespace(say=lambda *a, **k: None, role="subin")
    with pytest.raises(RuntimeError, match="이미 있거나"):
        playbook.run_companydb_add(work, 3)
    assert found == [6]
    assert _git(site, "branch", "--show-current").stdout.strip() == "main"
    assert playbook.history()[0]["stage"] == "대기열"


def test_review_exception_does_not_ship(site, monkeypatch):
    """Review that raises must put the page back — never commit unreviewed HTML."""
    from app import tools
    from app.content import cdbcontent as cdb
    from app.work import workers
    picks = [{"row": {"market": "US", "ticker": "SNOW", "name": "SNOW"}}]
    monkeypatch.setattr(cdb, "queue_picks", lambda: picks)
    monkeypatch.setattr(tools, "need", lambda *a: None)

    def add_company(work, m, t, row):
        (site / "output" / "companies" / f"{t}.html").write_text(GOOD, encoding="utf-8")
        return {"ok": True, "ticker": t, "title": f"{t} Inc."}

    monkeypatch.setattr(cdb, "add_company", add_company)
    monkeypatch.setattr(cdb, "page_path_for_ticker",
                        lambda t: site / "output" / "companies" / f"{t}.html")
    monkeypatch.setattr(playbook, "review", lambda html, title: (_ for _ in ()).throw(RuntimeError("cli down")))

    def find(work, n=10):
        # one refill after the drop (queue still empty of untried tickers)
        (site / "data" / "universe_extra.json").write_text('{"US": []}', encoding="utf-8")

    monkeypatch.setattr(workers, "find_and_queue_companies", find)
    monkeypatch.setattr(playbook, "_gh", lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(workers, "deploy", lambda work: "사이트에 올렸어요")
    work = types.SimpleNamespace(say=lambda *a, **k: None, role="subin")

    line = playbook.run_companydb_add(work, 1)

    assert "올릴 것 없음" in line or "대기열만 정리" in line
    assert not (site / "output" / "companies" / "SNOW.html").exists()
    run = playbook.history()[0]
    assert not run["added"] and "리뷰어 오류" in run["dropped"][0]["why"]
    assert _git(site, "branch", "--show-current").stdout.strip() == "main"


def test_failed_branch_create_stops(site, monkeypatch):
    """checkout -b failure must stop — do not keep writing on main."""
    from app import tools
    monkeypatch.setattr(tools, "need", lambda *a: None)
    real_git = playbook._git

    def git(repo, *args, timeout=120):
        if len(args) >= 2 and args[0] == "checkout" and "-b" in args:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="fatal: a branch named 'x' already exists")
        return real_git(repo, *args, timeout=timeout)

    monkeypatch.setattr(playbook, "_git", git)
    work = types.SimpleNamespace(say=lambda *a, **k: None, role="subin")
    with pytest.raises(RuntimeError, match="브랜치"):
        playbook.run_companydb_add(work, 1)
    assert playbook.history()[0]["stage"] == "브랜치"
    assert _git(site, "branch", "--show-current").stdout.strip() == "main"



# ---------- 2026-12-14: 공시 업데이트 · 주가 새로고침 · 색인 점검 ----------

from app.work import playbook_cdb  # noqa: E402


def _fake_ship(site, monkeypatch):
    gh_calls = []

    def gh(repo, *args, timeout=120):
        gh_calls.append(args[:2])
        if args[:2] == ("pr", "create"):
            return types.SimpleNamespace(returncode=0, stdout="https://github.com/x/companydb/pull/88\n", stderr="")
        if args[:2] == ("pr", "merge"):
            br = args[2]
            _git(repo, "checkout", "-q", "main")
            _git(repo, "merge", "-q", "--squash", br)
            _git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "squash")
            _git(repo, "push", "-q", "origin", "main")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    from app import tools
    from app.work import workers
    monkeypatch.setattr(playbook, "_gh", gh)
    monkeypatch.setattr(tools, "need", lambda *a: None)
    deployed = []
    monkeypatch.setattr(workers, "deploy", lambda work: deployed.append(1) or "ok")
    return gh_calls, deployed


def test_updates_rebuild_only_newer_filings_and_ship(site, monkeypatch, tmp_path):
    gh_calls, deployed = _fake_ship(site, monkeypatch)
    monkeypatch.setattr(playbook_cdb, "_rest_path", lambda: tmp_path / "rest.json")
    calls = []

    def run(work, code, args, timeout=0):
        if code is playbook_cdb._UPDATES_CHECK:
            return {"ok": True, "checked": 3, "found": [
                {"market": "KR", "ticker": "005930", "name": "Samsung", "old": "2025-03-31", "new": "2026-03-11", "year": 2025},
                {"market": "US", "ticker": "SAME", "name": "Same", "old": "2026-02-01", "new": "2026-02-02"}]}
        m, t, year, quote = args
        calls.append((t, year, quote))
        (site / "output" / "companies" / f"{t}.html").write_text(GOOD, encoding="utf-8")
        new = "2026-03-11" if t == "005930" else "2026-02-01"   # SAME: the rebuild did not move the date
        return {"ok": True, "path": f"{t}.html", "ticker": t, "title": t, "old_date": "2025-03-31" if t == "005930" else "2026-02-01", "new_date": new}

    monkeypatch.setattr(playbook_cdb, "_run", run)
    monkeypatch.setattr(playbook, "_ask_review", lambda text, title: {k: True for k, _ in playbook.CHECKLIST})
    cur = sites.current()
    monkeypatch.setattr(type(cur), "posts_rel", property(lambda self: Path("output/companies")), raising=False)
    work = types.SimpleNamespace(say=lambda *a, **k: None, role="subin")
    line = playbook_cdb.run_updates(work, 5)
    assert calls[0] == ("005930", 2025, False)
    assert "1곳 최신 공시로 갱신" in line and "PR #88" in line and deployed
    run_row = playbook.history()[0]
    assert run_row["playbook"] == "companydb_updates" and run_row["dropped"][0]["company"].startswith("US SAME")
    assert (site / "output" / "companies" / "005930.html").is_file() and not (site / "output" / "companies" / "SAME.html").exists()
    assert _git(site, "status", "--porcelain").stdout.strip() == ""
    assert playbook_cdb._resting() == {"SAME"}            # dropped → rests 14 days, not first in line again


def test_quotes_rotate_oldest_first(site, monkeypatch, tmp_path):
    from app.content import cdbcontent as cdb
    _fake_ship(site, monkeypatch)
    monkeypatch.setattr(playbook_cdb, "_quote_state_path", lambda: tmp_path / "q.json")
    (tmp_path / "q.json").write_text('{"AAA": "2026-12-10 09:00"}', encoding="utf-8")
    monkeypatch.setattr(cdb, "catalog", lambda: [{"ticker": "AAA", "market": "US"}, {"ticker": "BBB", "market": "US"}])
    seen = []

    def run(work, code, args, timeout=0):
        m, t, year, quote = args
        seen.append((t, quote))
        (site / "output" / "companies" / f"{t}.html").write_text(GOOD.replace("$4.7B", "$4.8B"), encoding="utf-8")
        return {"ok": True, "path": f"{t}.html", "ticker": t, "old_price": "USD 1", "new_price": "USD 2",
                "old_date": "2026-01-01", "new_date": "2026-01-01"}

    monkeypatch.setattr(playbook_cdb, "_run", run)
    cur = sites.current()
    monkeypatch.setattr(type(cur), "posts_rel", property(lambda self: Path("output/companies")), raising=False)
    work = types.SimpleNamespace(say=lambda *a, **k: None, role="subin")
    line = playbook_cdb.run_quotes(work, 1)
    assert seen == [("BBB", True)]                      # never refreshed comes before AAA
    assert "1곳 주가 새로고침" in line
    import json as _json
    assert "BBB" in _json.loads((tmp_path / "q.json").read_text())


def test_index_reports_and_ships_only_a_real_fix(site, monkeypatch):
    gh_calls, deployed = _fake_ship(site, monkeypatch)
    monkeypatch.setattr(playbook_cdb, "_run", lambda work, code, args, timeout=0: {
        "ok": True, "n_before": 0, "n_after": 0, "before": [], "after": [], "sitemap_urls": 351,
        "site": "https://companydb.net", "sample": [f"https://companydb.net/companies/T{i}.html" for i in range(30)]})
    monkeypatch.setattr(playbook_cdb, "_live_check", lambda site_url, sample: [])
    monkeypatch.setattr(playbook_cdb, "_inspect", lambda urls: {"sitemap": {"total_submitted": 351, "total_sitemap_indexed": 40},
                                                                "company_pages_seen": 12,
                                                                "inspection": {"Discovered - currently not indexed": len(urls)}})
    work = types.SimpleNamespace(say=lambda *a, **k: None, role="subin")
    line = playbook_cdb.run_index(work, 10)
    assert not gh_calls and not deployed                # nothing to fix → no PR
    r = playbook.history()[0]
    assert any("색인 40" in x for x in r["report"]) and any("Discovered - currently not indexed 10" in x for x in r["report"])
    assert "문제 0개" in line


def test_code_playbook_same_flow_and_review_can_stop_it(site, monkeypatch):
    from app.work import devwork, workers
    gh_calls, deployed = _fake_ship(site, monkeypatch)

    def refactor(work, kind, area, hand_off=True):
        assert kind == "common" and area == "all" and hand_off is False
        (site / "app.py").write_text("def shared():\n    return 1\n", encoding="utf-8")
        return "공통화: 1개 파일을 고쳤어요 (문법·테스트 확인)"

    monkeypatch.setattr(devwork, "refactor", refactor)
    monkeypatch.setattr(workers, "review_text", lambda diff, stat, **k: "판정: 머지 좋아요\n필수: 없음\n제안: 없음")
    work = types.SimpleNamespace(say=lambda *a, **k: None, role="hyunwoo")
    line = playbook_cdb.run_code(work, 1, "companydb_code_common")
    assert "배포까지 끝" in line and ("pr", "merge") in gh_calls and deployed
    assert (site / "app.py").is_file()
    # a review that blocks puts the change back and ships nothing
    gh_calls.clear()
    deployed.clear()

    def refactor2(work, kind, area, hand_off=True):
        (site / "app.py").write_text("def shared():\n    return 2\n", encoding="utf-8")
        return "소스정리: 1개 파일"

    monkeypatch.setattr(devwork, "refactor", refactor2)
    monkeypatch.setattr(workers, "review_text", lambda diff, stat, **k: "판정: 고칠 게 있어요\n필수:\n- app.py — 반환값이 바뀌었어요\n제안: 없음")
    line = playbook_cdb.run_code(work, 1, "companydb_code_tidy")
    assert "리뷰가 막아서" in line and not gh_calls and not deployed
    assert "return 1" in (site / "app.py").read_text()
    assert _git(site, "status", "--porcelain").stdout.strip() == ""


def _merge_setup(site, tmp_path):
    """A run branch with one commit, pushed; then a tracked file changed after the commit (a rebuilt .pyc)."""
    _git(site, "checkout", "-q", "-b", "pb/x")
    (site / "page.md").write_text("new shop", encoding="utf-8")
    (site / "cache.pyc").write_text("v1", encoding="utf-8")
    _git(site, "add", "-A")
    _git(site, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "add")
    _git(site, "push", "-q", "-u", "origin", "pb/x")
    (site / "cache.pyc").write_text("v2", encoding="utf-8")
    remote = tmp_path / "remote.git"
    clone = tmp_path / "gh_side"
    _git(tmp_path, "clone", "-q", str(remote), str(clone))

    def github_merge():   # GitHub's side of a squash merge, away from the local folder
        _git(clone, "fetch", "-q", "origin")
        _git(clone, "merge", "-q", "--squash", "origin/pb/x")
        _git(clone, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "squash")
        _git(clone, "push", "-q", "origin", "main")
    return github_merge


def test_merge_goes_on_when_github_merged_but_local_checkout_failed(site, tmp_path, monkeypatch):
    github_merge = _merge_setup(site, tmp_path)
    calls = []

    def gh(repo, *args, timeout=120):
        calls.append(args)
        if args[:2] == ("pr", "merge"):
            github_merge()
            return types.SimpleNamespace(returncode=1, stdout="", stderr=(
                "failed to run git: error: Your local changes to the following files would be overwritten by checkout:\n"
                "\tcache.pyc"))
        if args[:2] == ("pr", "view"):
            return types.SimpleNamespace(returncode=0, stdout="MERGED\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(playbook, "_gh", gh)
    assert playbook.merge_pr(site, "pb/x") == ""
    assert "--delete-branch" not in calls[0]
    assert _git(site, "branch", "--show-current").stdout.strip() == "main"
    assert (site / "page.md").read_text(encoding="utf-8") == "new shop"      # merged work is on local main
    assert _git(site, "status", "--porcelain").stdout.strip() == ""
    assert "pb/x" not in _git(site, "branch", "--list").stdout
    assert "pb/x" not in _git(site, "ls-remote", "--heads", "origin").stdout


def test_merge_reports_a_real_failure(site, tmp_path, monkeypatch):
    _merge_setup(site, tmp_path)

    def gh(repo, *args, timeout=120):
        if args[:2] == ("pr", "merge"):
            return types.SimpleNamespace(returncode=1, stdout="", stderr="Pull request is not mergeable: conflicts")
        if args[:2] == ("pr", "view"):
            return types.SimpleNamespace(returncode=0, stdout="OPEN\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(playbook, "_gh", gh)
    assert "not mergeable" in playbook.merge_pr(site, "pb/x")
    assert _git(site, "branch", "--show-current").stdout.strip() == "pb/x"   # nothing touched: the run's stop() reports it
