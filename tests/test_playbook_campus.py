"""JP Campus playbooks (2026-12-15): same flow as CompanyDB — only what passes checks and review ships."""

from __future__ import annotations

import types

from app import snapshot
from app.content import jpcontent
from app.work import playbook, playbook_campus as pc
from tests.test_playbook import _fake_ship, _git, site  # noqa: F401 - fixture


def _work():
    return types.SimpleNamespace(say=lambda *a, **k: None, role="nari")


def test_jpcampus_has_the_same_six_playbooks():
    ids = {k for k, v in playbook.PLAYBOOKS.items() if v["site"] == "jpcampus"}
    assert ids == {"jpcampus_guide_add", "jpcampus_guide_polish", "jpcampus_photos", "jpcampus_index",
                   "jpcampus_code_tidy", "jpcampus_code_common"}
    assert {playbook.CATEGORY[i] for i in ids} == {"콘텐츠", "검색·데이터", "개발"}
    from app.work import playbook_cdb
    assert playbook_cdb._code_kind("jpcampus_code_common") == "common"
    assert playbook_cdb._code_kind("jpcampus_code_tidy") == "tidy"


def test_review_never_ships_unreviewed(monkeypatch):
    monkeypatch.setattr(pc, "_ask", lambda text, title: {})
    assert pc.review_guide("x", "t")
    ok = {k: True for k, _ in pc.GUIDE_CHECKLIST}
    monkeypatch.setattr(pc, "_ask", lambda text, title: ok)
    assert pc.review_guide("x", "t") == []
    monkeypatch.setattr(pc, "_ask", lambda text, title: {**ok, "facts_plausible": False, "problems": ["facts: 없는 비자"]})
    assert pc.review_guide("x", "t") == ["facts: 없는 비자"]


def test_guide_add_ships_only_guides_that_pass(site, monkeypatch):  # noqa: F811
    gh_calls, deployed = _fake_ship(site, monkeypatch)
    content = site / "app" / "content"
    content.mkdir(parents=True)
    picks = [{"row": {"slug": s, "title": s.title(), "category": "Visa"}} for s in ("good", "bad", "broken")]
    monkeypatch.setattr(pc, "_topics", lambda work, n: picks)

    def write(work, cat, title, row):
        if row["slug"] == "broken":
            (content / "guide_broken.md").write_text("half", encoding="utf-8")
            raise RuntimeError("글을 만들지 못했어요")
        (content / f"guide_{row['slug']}.md").write_text("---\n{}\n---\nbody", encoding="utf-8")
        (content / f"guide_{row['slug']}_kr.md").write_text("---\n{}\n---\n본문", encoding="utf-8")
        return {"ok": True}

    monkeypatch.setattr(jpcontent, "write_guide", write)
    monkeypatch.setattr(pc, "check_guide", lambda work, slug: (slug.title(), [] if slug == "good" else ["품질 규칙: too short"]))
    line = pc.run_guide_add(_work(), 3)
    assert "1편 추가" in line and "배포까지 끝" in line and deployed
    assert (content / "guide_good.md").is_file() and (content / "guide_good_kr.md").is_file()
    assert not (content / "guide_bad.md").exists() and not (content / "guide_broken.md").exists()
    assert _git(site, "status", "--porcelain").stdout.strip() == ""
    rec = playbook.history(1)[0]
    assert [d["company"] for d in rec["dropped"]] == ["Bad"] and rec["failed"][0]["company"] == "Broken"


def test_polish_targets_low_impressions_first_then_oldest(tmp_path, monkeypatch):
    from app.work import marketing
    root = tmp_path / "content"
    root.mkdir()
    for slug, date in (("old", "2025-01-01"), ("new", "2026-11-01"), ("mid", "2026-03-01"), ("done", "2024-01-01")):
        (root / f"guide_{slug}.md").write_text('---\n{"date": "%s"}\n---\nbody' % date, encoding="utf-8")
        (root / f"guide_{slug}_kr.md").write_text("---\n{}\n---\nx", encoding="utf-8")
    monkeypatch.setattr(snapshot, "POSTS_ROOT", root)
    monkeypatch.setattr(snapshot, "rel_of", lambda p: p.name)
    monkeypatch.setattr(jpcontent, "_content_dir", lambda: root)
    monkeypatch.setattr(marketing, "polish_counts", lambda: {})
    monkeypatch.setattr(marketing, "polished_recently", lambda rel, days=0: "2026-12-10" if "done" in rel else "")
    monkeypatch.setattr(snapshot, "load_or_refresh", lambda: {"jpcampus": {"search": {"rows": [
        {"url": "https://jpcampus.net/guide/new", "pattern": "low_impression"}]}}})
    from app import sites
    monkeypatch.setattr(sites, "current_id", lambda: "jpcampus")
    assert pc.polish_targets(3) == ["guide_new.md", "guide_old.md", "guide_mid.md"]


def test_photos_commit_each_real_photo(site, monkeypatch):  # noqa: F811
    gh_calls, deployed = _fake_ship(site, monkeypatch)
    images = site / "app" / "static" / "images"
    images.mkdir(parents=True)
    monkeypatch.setattr(snapshot, "IMAGES_ROOT", images)
    left = ["a", "b", "c"]
    monkeypatch.setattr(jpcontent, "stock_cover_slugs", lambda: list(left))

    def cover(work, slug):
        if slug == "b":
            return {"ok": False, "why": "맞는 사진 없음"}
        (images / f"guide_{slug}.jpg").write_bytes(b"x" * (20_000 if slug == "a" else 10))
        return {"ok": True, "source": "places", "place": "Tokyo"}

    monkeypatch.setattr(jpcontent, "place_cover", cover)
    line = pc.run_photos(_work(), 5)
    assert "1개 사진 바꿈" in line and deployed
    assert (images / "guide_a.jpg").is_file() and not (images / "guide_c.jpg").exists()
    rec = playbook.history(1)[0]
    assert rec["skipped"][0]["company"] == "b" and rec["dropped"][0]["company"] == "c"


def test_reviewer_sees_the_whole_guide(monkeypatch):
    """12-15: the reviewer got the first 7,000 chars and called every guide unfinished."""
    import sys
    from app.work import workers
    seen = []
    fake = types.SimpleNamespace(MODEL_LIGHT="light", claude_json=lambda prompt, **k: seen.append(prompt) or {})
    monkeypatch.setitem(sys.modules, "llm_claude", fake)
    monkeypatch.setattr(workers, "_okadmin_import", lambda: None)
    body = "word " * 1800 + "THE END."
    pc._ask(body, "t")
    assert "THE END." in seen[0] and "잘라서" not in seen[0]
    pc._ask("x" * (pc.LIMIT + 10), "t")
    assert "잘라서" in seen[1]
