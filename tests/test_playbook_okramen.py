"""OK Ramen playbooks (2026-12-16): same flow — only shops that pass checks and review ship, photos go to GCS."""

from __future__ import annotations

import json
import types

from app import sites
from app.content import poicontent
from app.work import playbook, playbook_campus as pc, playbook_poi as pp, workers
from tests.test_playbook import _fake_ship, _git, site  # noqa: F401 - fixture


def test_okramen_has_four_playbooks():
    ids = {k for k, v in playbook.PLAYBOOKS.items() if v["site"] == "okramen"}
    assert ids == {"okramen_shop_add", "okramen_index", "okramen_code_tidy", "okramen_code_common"}
    assert {playbook.CATEGORY[i] for i in ids} == {"콘텐츠", "검색·데이터", "개발"}


def test_shop_review_never_ships_unreviewed(monkeypatch):
    monkeypatch.setattr(pp, "_ask", lambda text, title: {})
    assert pp.review_shop("x", "t")
    ok = {k: True for k, _ in pp.SHOP_CHECKLIST}
    monkeypatch.setattr(pp, "_ask", lambda text, title: ok)
    assert pp.review_shop("x", "t") == []
    monkeypatch.setattr(pp, "_ask", lambda text, title: {**ok, "is_ramen_shop": False, "problems": ["is_ramen_shop: 카레집"]})
    assert pp.review_shop("x", "t") == ["is_ramen_shop: 카레집"]


def test_shop_add_ships_only_shops_that_pass(site, monkeypatch):  # noqa: F811
    gh_calls, deployed = _fake_ship(site, monkeypatch)
    content = site / "app" / "content"
    images = site / "app" / "static" / "images"
    content.mkdir(parents=True)
    images.mkdir(parents=True)
    picks = [{"row": {"name": n, "area": "Tokyo"}, "bank": "shop"} for n in ("Good Ramen", "Bad Ramen", "Closed Ramen")]
    monkeypatch.setattr(pp, "_shop_picks", lambda work, n: picks)

    def write(work, row):
        safe = poicontent.safe_name(row["name"])
        if row["name"] == "Closed Ramen":
            raise RuntimeError("「Closed Ramen」은(는) 문을 닫은 곳이에요")
        for lang in ("en", "ko"):
            (content / f"{safe}_{lang}.md").write_text("---\ntitle: x\n---\nbody", encoding="utf-8")
        (images / f"{safe}.jpg").write_bytes(b"x" * 20_000)
        return {"ok": True, "path": f"{safe}_en.md", "address": "Shinjuku"}

    monkeypatch.setattr(poicontent, "write_shop", write)
    monkeypatch.setattr(pp, "check_shop", lambda work, safe: (safe, [] if safe == "good_ramen" else ["en 품질 규칙: too_short"]))
    pushed = []
    monkeypatch.setattr(workers, "_gcs_push", lambda names: pushed.extend(names) or "")
    line = pp.run_shop_add(types.SimpleNamespace(say=lambda *a, **k: None, role="hina"), 3)
    assert "1곳 추가" in line and "배포까지 끝" in line and deployed
    assert pushed == ["good_ramen.jpg"]
    assert (content / "good_ramen_en.md").is_file() and not (content / "bad_ramen_en.md").exists()
    assert not (images / "bad_ramen.jpg").exists()
    assert _git(site, "status", "--porcelain").stdout.strip() == ""
    rec = playbook.history(1)[0]
    assert rec["dropped"][0]["company"] == "bad_ramen" and rec["skipped"][0]["company"] == "Closed Ramen"


def test_index_pages_for_okramen_are_english_shops_oldest_first(tmp_path, monkeypatch):
    (tmp_path / "app" / "static" / "json").mkdir(parents=True)
    (tmp_path / "app" / "static" / "json" / "ramen_data.json").write_text(json.dumps({"ramens": [
        {"id": "b_en", "lang": "en", "published": "2026-11-01"},
        {"id": "b_ko", "lang": "ko", "published": "2026-11-01"},
        {"id": "a_en", "lang": "en", "published": "2026-01-01", "link": "/ramen/a_en"}]}), encoding="utf-8")
    cur = types.SimpleNamespace(repo=tmp_path, domain="okramen.net")
    monkeypatch.setattr(sites, "current", lambda: cur)
    monkeypatch.setattr(sites, "current_id", lambda: "okramen")
    noun, pattern, urls = pc._index_pages("https://okramen.net")
    assert (noun, pattern) == ("가게", "/ramen/")
    assert urls == ["https://okramen.net/ramen/a_en", "https://okramen.net/ramen/b_en"]


def test_a_stop_before_any_work_is_recorded_and_leaves_the_folder(site, monkeypatch):  # noqa: F811
    from app import tools
    (site / "notes.txt").write_text("owner's work", encoding="utf-8")

    def need(*a):
        raise RuntimeError("Claude CLI: 로그인 안 됨")

    monkeypatch.setattr(tools, "need", need)
    import pytest
    with pytest.raises(RuntimeError):
        pp.run_shop_add(types.SimpleNamespace(say=lambda *a, **k: None, role="hina"), 1)
    rec = playbook.history(1)[0]
    assert "로그인" in rec["error"] and rec["playbook"] == "okramen_shop_add"
    assert (site / "notes.txt").read_text(encoding="utf-8") == "owner's work"
