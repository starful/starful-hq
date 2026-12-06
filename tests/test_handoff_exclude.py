"""Local-only files (visitor log DB, handoff note) never go into a site PR."""
import subprocess

from app.work import handoff


def test_visit_db_is_excluded(tmp_path):
    repo = tmp_path / "site"
    (repo / "data").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "data" / "visitlog.sqlite3").write_bytes(b"x")
    (repo / "data" / "a.json").write_text("{}")
    handoff._exclude(repo)
    handoff._exclude(repo)   # twice: no duplicate lines
    out = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "-uall"], capture_output=True, text=True).stdout
    assert "visitlog" not in out and "a.json" in out
    text = (repo / ".git" / "info" / "exclude").read_text()
    assert text.count("data/visitlog.sqlite3\n") == 1
