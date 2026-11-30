"""Page rules in one place (seo_guard.page_check): checked when a job ends, before a PR and at merge."""

from __future__ import annotations

import os
import subprocess
import time

from app.work import seo_guard

SPECS = '''
def kind_from_filename(name, meta):
    return "guide" if name.startswith("guide_") else None

def validate_body(kind, body, allow_too_long=False):
    n = len(body.strip())
    return (n >= 200, "ok" if n >= 200 else f"too short ({n} < 200)")
'''


def _repo(tmp_path):
    r = tmp_path / "site"
    (r / "scripts").mkdir(parents=True)
    (r / "app" / "content").mkdir(parents=True)
    (r / "scripts" / "content_specs.py").write_text(SPECS, encoding="utf-8")
    g = lambda *a: subprocess.run(["git", "-C", str(r), *a], capture_output=True, text=True)
    g("init", "-q")
    (r / "app" / "content" / "guide_card.md").write_text("---\nlang: en\ntitle: Card\n---\n" + "Long English body. " * 20, encoding="utf-8")
    g("add", "-A")
    g("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "base")
    return r


def test_site_rule_comes_from_the_sites_own_specs(tmp_path):
    r = _repo(tmp_path)
    assert seo_guard.site_rule(r, "app/content/guide_card.md", "---\ntitle: x\n---\nshort") .startswith("사이트 배포 검사")
    assert seo_guard.site_rule(r, "app/content/other.md", "---\ntitle: x\n---\nshort") == ""   # not a guide


def test_job_end_screen_reverts_a_page_the_deploy_would_refuse(tmp_path, monkeypatch):
    r = _repo(tmp_path)
    monkeypatch.setattr(seo_guard.sites, "current_id", lambda: "t")
    before = time.time() - 1
    page = r / "app" / "content" / "guide_card.md"
    page.write_text("---\nlang: en\ntitle: Card\n---\nShort English body now.", encoding="utf-8")
    out = seo_guard.screen_worktree(r, since=before)
    assert out and "guide_card.md" in out[0][0]
    assert "Long English body" in page.read_text(encoding="utf-8")   # put back


def test_since_leaves_older_changes_alone(tmp_path, monkeypatch):
    r = _repo(tmp_path)
    monkeypatch.setattr(seo_guard.sites, "current_id", lambda: "t")
    page = r / "app" / "content" / "guide_card.md"
    page.write_text("---\nlang: en\ntitle: Card\n---\nShort.", encoding="utf-8")
    old = time.time() - 600
    os.utime(page, (old, old))
    assert seo_guard.screen_worktree(r, since=time.time() - 5) == []


def test_a_good_edit_passes(tmp_path):
    r = _repo(tmp_path)
    old = (r / "app" / "content" / "guide_card.md").read_text(encoding="utf-8")
    new = old.replace("Long English body.", "Longer English body, clearer.")
    assert seo_guard.page_check(r, "app/content/guide_card.md", old, new) == ""
