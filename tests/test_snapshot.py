import errno

from app import snapshot
def test_sentence_names_unrecorded_files_first():
    text = snapshot.sentence_for({"dirty": True, "file_count": 2}, {"shown_count": 4})
    assert text == "고친 파일 2개가 아직 기록에 없다"


def test_claude_line_uses_saved_windows():
    text = snapshot.claude_line(
        {"windows": [{"label": "5시간", "percent": 7}, {"label": "주간", "percent": 1}]}
    )
    assert text == "5시간 7% · 주간 1%"


def test_affiliate_rows_follow_the_active_programs_without_a8():
    rows = snapshot.affiliate_rows(
        {"months": {"2026-10": {"rakuten": {"clicks": 3, "orders": 1, "commission": 10}}}},
        month="2026-10",
    )
    assert [row["label"] for row in rows] == ["楽天", "Agoda", "Amazon"]
    assert "a8" not in [row["id"] for row in rows]
    assert rows[0]["clicks"] == 3
    assert rows[1]["clicks"] == 0


def test_search_row_hidden_after_four_tries_or_without_markdown():
    assert not snapshot.row_hidden({"has_md": True}, 3)
    assert snapshot.row_hidden({"has_md": True}, 4)
    assert snapshot.row_hidden({"has_md": False}, 0)


def test_search_lists_both_patterns_and_drops_fixed_four_times(tmp_path, monkeypatch):
    import json
    from app.work import workqueue
    hist = tmp_path / "hist.json"
    hist.write_text(json.dumps({
        "https://okpy.net/blog/a#2": {"seo_attempts": [{}, {}]},
        "https://okpy.net/blog/a": {"seo_attempts": [{}, {}]},
        "https://okpy.net/blog/b": {"seo_attempts": [{}]},
    }))
    cache = tmp_path / "cache.json"
    row = lambda u, md=True: {"label": u, "has_md": md, "impressions": 100, "ctr": 0.01, "position": 5,
                              "md_files": ["okpy/app/content/posts/python/x.md"]}
    cache.write_text(json.dumps({"cache_day": "2026-10-19", "gsc": {
        "low_ctr": [row("https://okpy.net/blog/a#2"), row("https://okpy.net/blog/b"), row("https://okpy.net/blog/b#3")],
        "low_impression": [row("https://okpy.net/blog/c"), row("https://okpy.net/blog/d", md=False)]}}))
    monkeypatch.setattr(snapshot, "URL_HISTORY", hist)
    monkeypatch.setattr(snapshot, "TARGETS_PATH", tmp_path / "none.json")
    # Real prefs may turn the backlog off; this test only covers row filtering.
    monkeypatch.setattr(workqueue, "search_backlog_on", lambda site_id=None: True)
    out = snapshot._search(cache)
    assert [r["path"] for r in out["rows"]] == ["b", "c"]
    assert [r["pattern"] for r in out["rows"]] == ["low_ctr", "low_impression"]
    assert out["rows"][0]["seo_count"] == 1 and out["rows"][0]["rel"] == "python/x.md"
    assert out["skipped_tries"] == 1


def test_missing_content_dir_counts_as_zero(tmp_path):
    assert snapshot._require_dir(tmp_path / "nope") is False


def test_unreadable_content_dir_is_not_zero(tmp_path, monkeypatch):
    target = tmp_path / "posts"
    target.mkdir()

    def boom(path):
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(snapshot.os, "stat", boom)
    try:
        snapshot._require_dir(target)
    except snapshot.CountError:
        pass
    else:
        raise AssertionError("opening the folder should fail closed, not look empty")


def test_site_block_keeps_posts_when_the_folder_cannot_be_opened(monkeypatch):
    monkeypatch.setattr(snapshot, "_git", lambda: {"dirty": False, "file_count": 0, "ahead": 0})
    monkeypatch.setattr(snapshot, "owner_wip", lambda: [])
    monkeypatch.setattr(snapshot, "_search", lambda path: {"shown_count": 0})
    monkeypatch.setattr(snapshot, "_last_ship", lambda: {})
    monkeypatch.setattr(snapshot, "_seo_last", lambda: {})

    def blocked():
        raise snapshot.CountError("Too many open files")

    monkeypatch.setattr(snapshot, "_content", blocked)
    monkeypatch.setattr(snapshot, "_images", lambda: {"count": 3, "files": []})
    block = snapshot.site_block({"content": {"posts": 937, "sections": {"guide": 173}, "translations": 869, "langs": [], "newest": []}})
    assert block["content"]["posts"] == 937
    assert block["images"]["count"] == 3


def test_unreadable_snapshot_keeps_the_last_copy(monkeypatch, tmp_path):
    saved = {"account": {"ok": True}, "jpcampus": {"content": {"posts": 937}}}
    monkeypatch.setattr(snapshot, "_LAST_SNAP", saved)
    monkeypatch.setattr(snapshot, "SNAPSHOT_PATH", tmp_path / "home.json")

    def boom(self, *args, **kwargs):
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(snapshot.Path, "read_text", boom)
    assert snapshot.read_snapshot()["jpcampus"]["content"]["posts"] == 937


def test_refresh_does_not_write_when_the_file_cannot_be_read(monkeypatch, tmp_path):
    monkeypatch.setattr(snapshot, "_LAST_SNAP", None)
    monkeypatch.setattr(snapshot, "SNAPSHOT_PATH", tmp_path / "home.json")
    wrote = []

    def boom(self, *args, **kwargs):
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(snapshot.Path, "read_text", boom)
    monkeypatch.setattr(snapshot, "write_snapshot", lambda data: wrote.append(data))
    out = snapshot.refresh_snapshot()
    assert out == {}
    assert wrote == []


def test_glance_header_returns_only_the_table():
    from app.routes import app
    r = app.test_client().get("/site/jpcampus", headers={"X-Glance": "1"})
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "glance-wrap" in html
    assert "JP Campus" in html
    assert "지금 · 이벤트" not in html
    assert "<html" not in html.lower()


def test_restart_hold_has_a_start_button(monkeypatch):
    from app.routes import app
    from app import routes
    from app.work import workqueue

    def pulse(site_id=None):
        if site_id != "sitekpi":
            return {"kind": "idle", "label": "", "line": {"step": -1}, "steps": [], "archive": [], "entries": []}
        return {
            "kind": "held", "label": "기다림 1",
            "line": {"step": -1, "note": ""},
            "steps": ["일", "PR", "리뷰", "머지", "배포"],
            "archive": [],
            "entries": [
                {"id": "e764f001", "title": "방문 기록", "who": "Mina", "task": "feature",
                 "label": "기능 만들기", "status": "held", "error": "HQ 재시작으로 끊겼어요",
                 "source": "meeting", "hold": "restart"},
                {"id": "bbbbbbbb", "title": "검색 고치기", "who": "", "task": "search",
                 "label": "검색", "status": "held", "error": "PR 머지 후",
                 "source": "task", "hold": "held"},
            ],
        }

    monkeypatch.setattr(workqueue, "site_pulse", pulse)
    monkeypatch.setattr(routes, "_queue_board", lambda: {
        "health": {"items": []}, "max": 4, "busy": 0, "running": [],
        "waiting": [],
        "held": [
            {"site": "SiteKPI", "site_id": "sitekpi", "id": "e764f001", "hold": "restart",
             "title": "기능 만들기", "why": "HQ 재시작으로 끊겼어요", "at": "12-03 20:42"},
            {"site": "SiteKPI", "site_id": "sitekpi", "id": "bbbbbbbb", "hold": "held",
             "title": "검색", "why": "PR 머지 후", "at": "12-03 20:42"},
        ],
        "paused": [], "stopped": "", "manual_stop": False,
    })
    r = app.test_client().get("/site/sitekpi", headers={"X-Glance": "1"})
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert html.count("지금 시작") == 2
    assert html.count('data-queue-id="e764f001"') == 2
    assert 'data-queue-id="bbbbbbbb"' not in html
    assert "/site/sitekpi/queue/start" in html
