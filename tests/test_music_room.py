"""B1 음악실 — map hotspot + status API (not a site, not design-team YouTube)."""

from app.music import status as music_status
from app.routes import app


def test_music_channels_registry():
    ids = {c["id"] for c in music_status.list_channels()}
    assert ids == {"absorb", "teion", "glowroom", "donghwa"}


def test_music_unknown_channel():
    data = music_status.channel_status("nope")
    assert data["ok"] is False
    assert "unknown" in (data.get("error") or "")


def test_b1_map_shows_music_hotspot():
    c = app.test_client()
    r = c.get("/site/sitekpi")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'id="music-room-hot"' in html
    assert 'id="music-pop"' in html
    assert "music.js" in html


def test_1f_map_hides_music_hotspot():
    c = app.test_client()
    r = c.get("/site/okpy")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'id="music-room-hot"' not in html
    assert 'id="music-pop"' not in html


def test_music_api_lists_channels():
    c = app.test_client()
    r = c.get("/music/api")
    assert r.status_code == 200
    data = r.get_json()
    assert {ch["id"] for ch in data["channels"]} == {"absorb", "teion", "glowroom", "donghwa"}


def test_local_donghwa_schedule_parses():
    from pathlib import Path

    path = Path(music_status.MUSIC_ROOT) / "Absorb" / "놀이터" / "예약_업로드_결과_동화놀이터.txt"
    rows = music_status._parse_local_schedule("donghwa")
    if path.is_file():
        assert len(rows) >= 1
        assert all(r.get("when") and r.get("kind") for r in rows)


def test_seo_audit_flags_missing_channel_suffix():
    from app.music import seo

    issues = seo.audit_video(
        "absorb",
        {
            "id": "vidTEST1",
            "title": "테스트곡",
            "description": "x" * 80,
            "tags": ["hiphop"],
            "is_short": False,
            "privacy": "public",
            "views": 1,
        },
    )
    codes = {i["code"] for i in issues}
    assert "title_channel" in codes
    assert any(i["suggest"] == "테스트곡 | Absorb" for i in issues)


def test_performance_flags_zero_views_after_two_days():
    from datetime import datetime, timedelta, timezone

    from app.music import performance as perf

    old = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    issues = perf.audit_video_performance(
        {
            "id": "vidPERF1",
            "title": "테스트곡 | Absorb",
            "views": 0,
            "privacy": "public",
            "published_at": old,
            "is_short": False,
            "url": "https://youtu.be/vidPERF1",
        },
        channel_id="absorb",
    )
    assert any(i["code"] in ("zero_views", "no_impressions", "low_ctr_zero_views") for i in issues)
    assert any(i.get("title_suggest") and "Absorb" in i["title_suggest"] for i in issues)

    fresh = (datetime.now(timezone.utc) - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert (
        perf.audit_video_performance(
            {
                "id": "vidPERF2",
                "title": "새곡 | Absorb",
                "views": 0,
                "privacy": "public",
                "published_at": fresh,
                "is_short": True,
            },
            channel_id="absorb",
        )
        == []
    )


def test_suggest_title_hook_keeps_core_and_channel():
    from app.music.performance import suggest_title_hook

    out = suggest_title_hook("absorb", "답장 없음 | Absorb #Shorts", is_short=True)
    assert out
    assert "답장 없음" in out
    assert "| Absorb" in out
    assert "#Shorts" in out
    assert "starful" not in out.lower()


def test_seo_compose_patch_merges_title_and_channel_url():
    from app.music import seo

    video = {
        "id": "vidTEST2",
        "title": "이미 많아 | starful #Shorts",
        "description": "short desc",
        "tags": [],
        "is_short": True,
        "privacy": "public",
        "views": 10,
    }
    patch = seo.compose_patch("absorb", video, all_videos=[video])
    assert patch is not None
    assert "Absorb" in (patch.get("title") or "")
    assert "starful" not in (patch.get("title") or "").lower()
    assert "absorb_hiphop" in (patch.get("description") or "")
    assert patch.get("tags")


def test_seo_apply_route_rejects_bad_body():
    c = app.test_client()
    r = c.post("/music/api/absorb/seo/apply", json={})
    assert r.status_code == 400
    assert r.get_json().get("ok") is False


def test_seo_apply_scope_video_requires_id():
    c = app.test_client()
    r = c.post("/music/api/absorb/seo/apply", json={"scope": "video"})
    assert r.status_code == 400
    assert "video_id" in (r.get_json().get("error") or "")


def test_music_channel_fetches_once_and_edits_from_cache(monkeypatch, tmp_path):
    cache_file = tmp_path / "music_cache.json"
    monkeypatch.setattr(music_status, "CACHE_PATH", cache_file)

    fetch_calls = []
    list_calls = []
    update_calls = []

    def fake_fetch(ch):
        fetch_calls.append(ch["id"])
        row = {
            "id": "vidCACHE1",
            "title": "테스트곡",
            "description": "x" * 80,
            "tags": ["hiphop"],
            "snippet": {
                "title": "테스트곡",
                "description": "x" * 80,
                "tags": ["hiphop"],
                "categoryId": "10",
            },
            "views": 10,
            "privacy": "public",
            "published_at": "2026-12-01T00:00:00Z",
            "publish_at": "",
            "is_short": False,
            "url": "https://youtu.be/vidCACHE1",
        }
        return {
            "ok": True,
            "id": ch["id"],
            "name": ch["name"],
            "handle": ch["handle"],
            "url": ch["url"],
            "rhythm": ch["rhythm"],
            "recent": [{"id": "vidCACHE1", "title": "테스트곡", "views": 10}],
            "seo": {"ok": True, "checked": 1, "issue_count": 1, "issues": []},
            "performance": {"ok": True, "checked": 1, "issue_count": 0, "issues": []},
            "_videos": [row],
            "_video_an": {},
        }

    class FakeVideos:
        def list(self, **kw):
            list_calls.append(kw)
            raise AssertionError("videos.list should not be called when snippet is cached")

        def update(self, **kw):
            update_calls.append(kw)
            class _Req:
                def execute(self):
                    return kw["body"]
            return _Req()

    class FakeYT:
        def videos(self):
            return FakeVideos()

    monkeypatch.setattr(music_status, "_fetch_live", fake_fetch)
    monkeypatch.setattr(music_status, "_creds", lambda token: object())
    monkeypatch.setattr(music_status, "_yt", lambda creds: FakeYT())

    # 1. First load calls _fetch_live once; second load uses cache even if old
    first = music_status.channel_status("absorb")
    assert first["ok"] is True
    assert len(fetch_calls) == 1

    # Simulate cache older than CACHE_TTL_SEC — still must not refetch without force=True
    raw_cache = music_status._load_cache()
    raw_cache["channels"]["absorb"]["_ts"] = 0
    music_status._save_cache(raw_cache)
    second = music_status.channel_status("absorb")
    assert second["ok"] is True
    assert len(fetch_calls) == 1

    # 2. Edit uses cached snippet (0 list calls, 1 update call) and updates cache in-place
    res = music_status.apply_seo_fix("absorb", "vidCACHE1", title="테스트곡 | Absorb")
    assert res["ok"] is True
    assert len(list_calls) == 0
    assert len(update_calls) == 1
    assert res["channel"]["recent"][0]["title"] == "테스트곡 | Absorb"
    assert len(fetch_calls) == 1

    # 3. Only explicit force=True refetches
    music_status.channel_status("absorb", force=True)
    assert len(fetch_calls) == 2




class _Conflict(Exception):
    def __init__(self, status: int, msg: str = "conflict"):
        super().__init__(msg)
        self.resp = type("Resp", (), {"status": status})()


def _seed_two_videos(monkeypatch, tmp_path, update_behavior):
    """Two cached videos (absorb); update_behavior(video_id, body) decides each videos.update outcome."""
    monkeypatch.setattr(music_status, "CACHE_PATH", tmp_path / "music_cache.json")

    def row(vid: str) -> dict:
        return {
            "id": vid, "title": f"곡 {vid}", "description": "x" * 80, "tags": ["hiphop"],
            "snippet": {"title": f"곡 {vid}", "description": "x" * 80, "tags": ["hiphop"], "categoryId": "10"},
            "views": 5, "privacy": "public", "published_at": "2026-12-01T00:00:00Z", "publish_at": "",
            "is_short": False, "url": f"https://youtu.be/{vid}",
        }

    def fake_fetch(ch):
        return {
            "ok": True, "id": ch["id"], "name": ch["name"], "handle": ch["handle"], "url": ch["url"],
            "rhythm": ch["rhythm"], "recent": [], "seo": {"ok": True, "checked": 2, "issue_count": 0, "issues": []},
            "performance": {"ok": True, "checked": 2, "issue_count": 0, "issues": []},
            "_videos": [row("vidAAAA01"), row("vidBBBB02")], "_video_an": {},
        }

    class _Req:
        def __init__(self, fn):
            self._fn = fn

        def execute(self):
            return self._fn()

    class FakeVideos:
        def list(self, **kw):
            raise AssertionError("videos.list should not be called when snippet is cached")

        def update(self, **kw):
            vid = kw["body"]["id"]
            return _Req(lambda: update_behavior(vid, kw["body"]))

    class FakeYT:
        def videos(self):
            return FakeVideos()

    def weak_audit(channel_id, videos, analytics_by_id=None):
        issues = [
            {"video_id": r["id"], "title_suggest": f"{r['title']} | 분위기", "is_short": False,
             "url": r["url"], "title": r["title"], "views": 0, "message": "약함"}
            for r in videos
        ]
        return {"ok": True, "checked": len(issues), "issue_count": len(issues), "issues": issues,
                "hookable": len(issues), "zero_views": 0, "note": ""}

    monkeypatch.setattr(music_status, "_fetch_live", fake_fetch)
    monkeypatch.setattr(music_status, "_creds", lambda token: object())
    monkeypatch.setattr(music_status, "_yt", lambda creds: FakeYT())
    from app.music import performance as music_perf
    monkeypatch.setattr(music_perf, "audit_channel_performance", weak_audit)
    music_status.channel_status("absorb")


def test_update_409_retries_once_then_succeeds(monkeypatch, tmp_path):
    attempts = []

    def behavior(vid, body):
        attempts.append(vid)
        if len(attempts) == 1:
            raise _Conflict(409)
        return body

    _seed_two_videos(monkeypatch, tmp_path, behavior)
    monkeypatch.setattr(music_status.time, "sleep", lambda s: None)
    res = music_status.apply_seo_fix("absorb", "vidAAAA01", title="곡 vidAAAA01 | Absorb")
    assert res["ok"] is True
    assert attempts == ["vidAAAA01", "vidAAAA01"]


def test_title_hooks_one_failure_keeps_rest_and_cache(monkeypatch, tmp_path):
    def behavior(vid, body):
        if vid == "vidAAAA01":
            raise RuntimeError("quota exceeded")
        return body

    _seed_two_videos(monkeypatch, tmp_path, behavior)
    res = music_status.apply_title_hooks("absorb")

    assert res["ok"] is False  # one video failed, but the request itself did not crash
    assert res["applied_count"] == 1
    assert [e["video_id"] for e in res["errors"]] == ["vidAAAA01"]
    assert [a["video_id"] for a in res["applied"]] == ["vidBBBB02"]

    cached = music_status._load_cache()["channels"]["absorb"]
    titles = {r["id"]: r["title"] for r in cached["videos"]}
    assert titles["vidBBBB02"] == "곡 vidBBBB02 | 분위기"  # success reached the cache
    assert titles["vidAAAA01"] == "곡 vidAAAA01"  # failed one untouched


def test_title_hooks_409_on_all_gives_message_not_crash(monkeypatch, tmp_path):
    def behavior(vid, body):
        raise _Conflict(409)

    _seed_two_videos(monkeypatch, tmp_path, behavior)
    monkeypatch.setattr(music_status.time, "sleep", lambda s: None)
    res = music_status.apply_title_hooks("absorb")
    assert res["ok"] is False
    assert res["applied_count"] == 0
    assert all("동시에" in e["error"] for e in res["errors"])


def test_music_activity_tracks_running_then_finished():
    from app.music import activity

    key = activity.begin("음악실 · 테스트 · 제목 훅 전체")
    running = [a for a in activity.snapshot() if a["id"] == key]
    assert running and running[0]["running"] is True

    activity.end(key, "음악실 · 테스트 · 제목 훅 전체 끝 · 적용 2곡", "done")
    done = [a for a in activity.snapshot() if a["id"] == key][0]
    assert done["running"] is False
    assert done["state"] == "done"
    assert "적용 2곡" in done["line"]


def test_seo_apply_route_crash_returns_json_and_activity(monkeypatch):
    from app import music as music_mod
    from app.music import activity

    def boom(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(music_mod, "apply_title_hooks", boom)
    c = app.test_client()
    r = c.post("/music/api/absorb/seo/apply", json={"scope": "title_hooks"})
    assert r.status_code == 500
    assert r.is_json and r.get_json().get("ok") is False
    failed = [a for a in activity.snapshot() if "실패" in a["line"] and "제목 훅" in a["label"]]
    assert failed and failed[-1]["running"] is False
