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
