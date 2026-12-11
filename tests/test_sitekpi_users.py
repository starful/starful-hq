"""SiteKPI visitlog helpers (facade tests live in test_site_users.py)."""
import hashlib
import hmac
import urllib.error

from app import sitekpi_users


def test_fetch_caches_and_errors(monkeypatch):
    sitekpi_users.forget()
    monkeypatch.setattr(sitekpi_users, "_token", lambda: "tok")
    calls = []

    def fake(days, token):
        calls.append(days)
        return {"days": days, "funnel": [{"label": "A", "n": 2}, {"label": "B", "n": 1}], "survey": []}

    monkeypatch.setattr(sitekpi_users, "_get", fake)
    a = sitekpi_users.fetch(7)
    b = sitekpi_users.fetch(7)
    assert a["ok"] and not a["cached"] and b["cached"] and calls == [7]
    assert [f["w"] for f in a["funnel"]] == [100, 50]

    sitekpi_users.forget()
    monkeypatch.setattr(sitekpi_users, "_get",
                        lambda d, t: (_ for _ in ()).throw(urllib.error.HTTPError("u", 404, "nf", {}, None)))
    assert "아직 이 창구가 없어요" in sitekpi_users.fetch(30)["error"]


def test_key_matches_sitekpi():
    assert sitekpi_users.derive("abc") == hmac.new(b"abc", b"sitekpi-hq-api-v1", hashlib.sha256).hexdigest()
    assert sitekpi_users.derive("") == ""


def test_sources_and_story_get_bar_widths_and_render(monkeypatch):
    """SiteKPI v0.8+ API extras: 어디서 왔나 · 보드를 어디까지 읽었나 · 메모 (absent on older APIs → no row)."""
    from app import site_users

    sitekpi_users.forget()
    monkeypatch.setattr(sitekpi_users, "_token", lambda: "tok")
    monkeypatch.setattr(sitekpi_users, "_get", lambda d, t: {
        "days": d, "funnel": [], "survey": [],
        "sources": [{"label": "X", "n": 4, "pct": "67%"}, {"label": "직접", "n": 2, "pct": "33%"}],
        "story": [{"step": "q0", "label": "0 総評", "n": 4, "pct": "100%"}, {"step": "q2", "label": "どこで", "n": 1, "pct": "25%"}],
        "feedback": {"total": 1, "up": 0, "down": 1, "by_section": [{"name": "どうする？", "up": 0, "down": 1, "notes": 1}],
                     "notes": [{"at": "12-11 10:00", "screen": "보드", "section": "どうする？", "vote": "down", "text": "対策が一般的",
                                "connected": "live", "lang": "ja"}]},
    })
    data = sitekpi_users.fetch(7)
    assert [r["w"] for r in data["sources"]] == [100, 50] and [r["w"] for r in data["story"]] == [100, 25]

    from app.routes import app as flask_app

    html = flask_app.test_client().get("/site/sitekpi/users?days=7").get_data(as_text=True)
    assert "어디서 왔나" in html and "보드를 어디까지 읽었나" in html and "対策が一般的" in html
    assert 'style="width: 50%"' in html and "25%" in html
    assert site_users  # facade used by the route
