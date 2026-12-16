"""CompanyDB playbooks 2–4 (2026-12-14): 공시 업데이트 반영 · 색인 점검 · 주가·지표 새로고침.

Same shape as 「회사 추가」 (playbook.py): one run owns the job from an up-to-date main to the live site,
machine checks first, then PR → merge → deploy, and one record in data/sites/companydb/playbooks.json.

- 공시 업데이트 반영: find companies whose newest annual report (EDINET 유가증권보고서 · DART 사업보고서 · SEC 10-K)
  is newer than the one on their page, rebuild only those. A page passes when its filing date moved forward,
  the machine check passes and the checklist review passes. (2026-12-14: all 75 KR pages were FY2024.)
- 색인 점검: the site's own seo_audit (sitemap · canonical · robots · noindex); fixable problems are fixed by
  writing the sitemap/index again and shipped. Then the live site is checked and Search Console is asked how
  Google sees a sample of company pages (URL Inspection, read-only). Indexing API stays off (site rule).
- 주가·지표 새로고침: rebuild pages from the filings already on disk with today's price, oldest-refreshed first.
  Only the price line, P/E and what follows from them may change; the machine check still runs.
"""

from __future__ import annotations

import json
import re
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from app import office, sites
from app.work import playbook as pb

# ---------- code run inside the companydb folder (its venv + .env) ----------

_UPDATES_CHECK = r'''
import json, sys, re, datetime as dt
sys.path.insert(0, "script")
MARK = "__NEXT_RESULT__"
def out(**kw):
    print(MARK + json.dumps(kw, ensure_ascii=False, default=str), flush=True)
import requests
import build_company_page as b
cat = json.load(open("data/catalog.json", encoding="utf-8"))
found, notes = [], []
def newer(new_date, old_date):
    return str(new_date or "")[:10] > str(old_date or "")[:10]
# JP: one EDINET scan for every JP page
jp = [c for c in cat if c.get("market") == "JP"]
try:
    key = b.load_api_key()
except SystemExit:
    key = None
if key and jp:
    metas = b.find_annual_reports_for_secs(key, [c["ticker"] for c in jp])
    for c in jp:
        m = metas.get(b._normalize_sec(c["ticker"]))
        if m and m.get("docID") and m["docID"] != c.get("doc_id") and newer(m.get("date"), c.get("filing_date")):
            found.append({"market": "JP", "ticker": c["ticker"], "name": c.get("company_en"), "old": c.get("filing_date"),
                          "new": m.get("date"), "doc": m["docID"]})
elif jp:
    notes.append("EDINET 키가 없어 JP는 건너뜀")
# KR: newest 사업보고서 per company
kr = [c for c in cat if c.get("market") == "KR"]
try:
    dkey = b.load_opendart_key()
except SystemExit:
    dkey = None
if dkey and kr:
    bgn = (dt.date.today() - dt.timedelta(days=450)).strftime("%Y%m%d")
    end = dt.date.today().strftime("%Y%m%d")
    for c in kr:
        corp = b.resolve_dart_corp_code(c["ticker"])
        if not corp:
            continue
        try:
            r = requests.get(f"{b.DART_API}/list.json", params={"crtfc_key": dkey, "corp_code": corp, "bgn_de": bgn,
                             "end_de": end, "pblntf_detail_ty": "A001", "page_count": 5}, timeout=60)
            rows = (r.json() or {}).get("list") or []
        except Exception as exc:
            notes.append(f"DART {c['ticker']}: {exc}")
            continue
        rows = [x for x in rows if "사업보고서" in (x.get("report_nm") or "")]
        if not rows:
            continue
        x = rows[0]
        d = str(x.get("rcept_dt") or "")
        d = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d
        y = re.search(r"\((\d{4})\.\d{2}\)", x.get("report_nm") or "")
        if x.get("rcept_no") != c.get("doc_id") and newer(d, c.get("filing_date")):
            found.append({"market": "KR", "ticker": c["ticker"], "name": c.get("company_en"), "old": c.get("filing_date"),
                          "new": d, "doc": x.get("rcept_no"), "year": int(y.group(1)) if y else int(d[:4]) - 1})
elif kr:
    notes.append("DART 키가 없어 KR은 건너뜀")
# US: newest 10-K
for c in [c for c in cat if c.get("market") == "US"]:
    try:
        cik = b.resolve_sec_cik(c["ticker"])
        sub = b.sec_fetch_submissions(cik) if cik else {}
    except Exception as exc:
        notes.append(f"SEC {c['ticker']}: {str(exc)[:60]}")
        continue
    rec = (sub.get("filings") or {}).get("recent") or {}
    for form, acc, fd in zip(rec.get("form") or [], rec.get("accessionNumber") or [], rec.get("filingDate") or []):
        if form in ("10-K", "10-K/A"):
            if acc != c.get("doc_id") and newer(fd, c.get("filing_date")):
                found.append({"market": "US", "ticker": c["ticker"], "name": c.get("company_en"), "old": c.get("filing_date"),
                              "new": fd, "doc": acc})
            break
out(ok=True, found=found, notes=notes[:20], checked=len(cat))
'''

_REBUILD = r'''
import json, sys
sys.path.insert(0, "script")
MARK = "__NEXT_RESULT__"
market, ticker, year, quote_only = json.loads(sys.argv[1])
def out(**kw):
    print(MARK + json.dumps(kw, ensure_ascii=False, default=str), flush=True)
import build_company_page as b
def entry():
    for c in json.load(open("data/catalog.json", encoding="utf-8")):
        if str(c.get("ticker")) == str(ticker):
            return c
    return {}
before = entry()
try:
    if market == "JP":
        if quote_only:   # rebuild from the filing already on disk, with today's price
            doc = before.get("doc_id")
            zp = b.RAW_DIR / f"{doc}.zip"
            fp = b.FACTS_DIR / f"{doc}.json"
            if not doc or not zp.exists():
                out(ok=False, error="저장된 공시 파일이 없어요"); sys.exit(0)
            meta = json.loads(fp.read_text(encoding="utf-8"))["meta"] if fp.exists() else {"docID": doc, "secCode": ticker}
            path = b.build_one(meta, zp, update_index=False, fetch_quote=True)
        else:
            key = b.load_api_key()
            metas = b.find_annual_reports_for_secs(key, [ticker])
            if not metas:
                out(ok=False, error="EDINET에서 최근 유가증권보고서를 찾지 못했어요"); sys.exit(0)
            meta = list(metas.values())[0]
            path = b.build_one(meta, b.download_xbrl_zip(key, meta["docID"]), update_index=False)
    elif market == "KR":
        y = int(year or str(before.get("period_end") or "2024")[:4])
        path = b.build_kr_company(ticker, y, update_index=False, force=True)
    else:
        path = b.build_us_company(ticker, update_index=False, force=True)
except SystemExit as exc:
    out(ok=False, error=str(exc)[:180]); sys.exit(0)
except Exception as exc:
    out(ok=False, error=str(exc).splitlines()[0][:180]); sys.exit(0)
b.write_index()
after = entry()
out(ok=True, path=path.name, ticker=path.stem, title=after.get("company_en") or ticker,
    old_date=before.get("filing_date"), new_date=after.get("filing_date"),
    old_price=before.get("price_label"), new_price=after.get("price_label"))
'''

_AUDIT = r'''
import json, sys, re
sys.path.insert(0, "script")
sys.path.insert(0, ".")
MARK = "__NEXT_RESULT__"
fix = json.loads(sys.argv[1])
def out(**kw):
    print(MARK + json.dumps(kw, ensure_ascii=False, default=str), flush=True)
import build_company_page as b
from script.seo_audit import audit
def real(problems):
    # seo_audit only maps /, /compare.html and /companies/ to files: about/contact/privacy exist under output/
    out = []
    for p in problems:
        m = re.match(r"sitemap lists \S+/([a-z]+\.html) but no file serves it", p)
        if m and (b.OUT_DIR.parent / m.group(1)).is_file():
            continue
        out.append(p)
    return out
before = real(audit())
after = before
if before and fix:
    b.write_sitemap()
    b.write_index()
    after = real(audit())
urls = []
no_canon = sum(1 for p in after if "no <link rel=\"canonical\">" in p)
try:
    urls = re.findall(r"<loc>([^<]+)</loc>", b.SITEMAP_PATH.read_text(encoding="utf-8"))
except Exception:
    pass
out(ok=True, before=before[:40], after=after[:40], n_before=len(before), n_after=len(after), no_canonical=no_canon,
    sitemap_urls=len(urls), site=b.SITE_URL, sample=[u for u in urls if "/companies/" in u])
'''


def _run(work, code: str, args: Any, timeout: int = 60 * 30) -> dict[str, Any]:
    from app.content import jpcontent
    from app.work import workers
    return workers._run_okpy(work, work.role, code, args, timeout=timeout, python=jpcontent._site_python()) or {}


# ---------- one run: branch · commits · ship ----------

class Run:
    """Shared steps of a CompanyDB playbook run (up-to-date main → branch → commits → PR → merge → deploy)."""

    def __init__(self, work, pid: str, n: int) -> None:
        self.work, self.pid, self.n = work, pid, n
        self.repo = Path(sites.current().repo)
        self.branch = ""
        self.row: dict[str, Any] = {"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "playbook": pid, "n": n,
                                    "added": [], "done": [], "dropped": [], "skipped": [], "failed": [], "report": [],
                                    "pr": None, "deployed": False, "stage": "start", "error": ""}

    def stop(self, stage: str, msg: str) -> str:
        self.row.update(stage=stage, error=msg)
        self.leave()
        pb._record(self.row)
        self.recorded = True
        raise RuntimeError(f"{msg} (멈춘 단계: {stage})")

    def leave(self) -> None:
        """Back on main, nothing half-done left (the branch keeps what was committed only if it was pushed)."""
        try:
            pb._put_back(self.repo)
            pb._git(self.repo, "checkout", "-q", "main")
            if self.branch and not self.row.get("pr"):
                pb._git(self.repo, "branch", "-q", "-D", self.branch)
        except Exception:  # noqa: BLE001
            pass

    def begin(self) -> None:
        from app import tools
        tools.need("gh")
        left = pb._dirty(self.repo)
        if left:
            self.stop("시작 전", f"폴더에 정리 안 된 변경이 있어요 ({left[0]} 등 {len(left)}개)")
        pb._git(self.repo, "checkout", "-q", "main")
        pull = pb._git(self.repo, "pull", "-q", "--ff-only", "origin", "main")
        if pull.returncode != 0:
            self.stop("main 받기", f"main을 받지 못했어요 · {pb._git_err(pull)}")
        self.branch = f"pb/{self.pid.replace('_', '-')}-{datetime.now().strftime('%Y%m%d-%H%M')}"
        made = pb._git(self.repo, "checkout", "-q", "-b", self.branch)
        if made.returncode != 0:
            self.branch = ""
            self.stop("브랜치", f"브랜치를 만들지 못했어요 · {pb._git_err(made)}")

    def commit(self, msg: str, *paths: str) -> bool:
        add = pb._git(self.repo, "add", *(paths or ("-A",)))
        if add.returncode != 0:
            self.stop("커밋", f"파일을 담지 못했어요 · {pb._git_err(add)}")
        cm = pb._git(self.repo, "-c", "user.name=Starful HQ", "-c", "user.email=hq@starful.local", "commit", "-qm", msg)
        if cm.returncode != 0:
            if "nothing to commit" in pb._git_err(cm).lower():
                return False
            self.stop("커밋", f"커밋하지 못했어요 · {pb._git_err(cm)}")
        return True

    def ship(self, title: str, body: str, deploy: bool) -> None:
        from app.work import workers
        ahead = pb._git(self.repo, "rev-list", "--count", "main..HEAD").stdout.strip()
        if ahead in ("", "0"):
            self.leave()
            self.row["stage"] = "끝 (올릴 것 없음)"
            return
        self.row["stage"] = "PR"
        push = pb._git(self.repo, "push", "-q", "-u", "origin", self.branch, timeout=300)
        if push.returncode != 0:
            self.stop("PR", f"브랜치를 올리지 못했어요 · {pb._git_err(push)}")
        made = pb._gh(self.repo, "pr", "create", "--base", "main", "--head", self.branch, "--title", title, "--body", body)
        if made.returncode != 0:
            self.stop("PR", f"PR을 만들지 못했어요 · {(made.stderr or '').strip()[:160]}")
        url = made.stdout.strip().splitlines()[-1] if made.stdout.strip() else ""
        m = re.search(r"/pull/(\d+)", url)
        self.row["pr"] = {"number": int(m.group(1)) if m else None, "url": url}
        self.row["stage"] = "머지"
        merged = pb._gh(self.repo, "pr", "merge", self.branch, "--squash", "--delete-branch", timeout=300)
        if merged.returncode != 0 and "already merged" not in (merged.stderr or "").lower():
            self.stop("머지", f"머지하지 못했어요 · {(merged.stderr or '').strip()[:160]}")
        pb._git(self.repo, "checkout", "-q", "main")
        pb._git(self.repo, "pull", "-q", "--ff-only", "origin", "main")
        pb._git(self.repo, "branch", "-q", "-D", self.branch)
        if deploy:
            self.row["stage"] = "배포"
            workers.deploy(self.work)
            self.row["deployed"] = True
        self.row["stage"] = "끝"

    def finish(self, summary: str) -> str:
        self.row["summary"] = summary
        pb._record(self.row)
        return summary


def _guard(run: Run, fn) -> str:
    try:
        return fn()
    except RuntimeError as exc:
        # a stop nobody recorded (Claude logged out, a model call failed …): show it on the card too, and get off the
        # run's branch. Before begin() made a branch there is nothing of ours to undo, so the folder is left alone.
        if not getattr(run, "recorded", False):
            run.row.update(stage=run.row.get("stage") or "시작 전", error=str(exc)[:200])
            if run.branch:
                run.leave()
            pb._record(run.row)
            run.recorded = True
        raise
    except Exception as exc:  # noqa: BLE001
        return run.stop(run.row.get("stage") or "?", f"예상 못 한 오류 · {str(exc)[:160]}")


# ---------- 공시 업데이트 반영 ----------

def run_updates(work, n: int = 5) -> str:
    meta = pb.PLAYBOOKS["companydb_updates"]
    n = max(1, min(int(n or meta["default_n"]), meta["max_n"]))
    run = Run(work, "companydb_updates", n)

    def body() -> str:
        run.begin()
        run.row["stage"] = "새 공시 찾기"
        work.say("페이지마다 더 새 연간 보고서가 나왔는지 보는 중 (JP·KR·US)")
        res = _run(work, _UPDATES_CHECK, [], timeout=60 * 40)
        if not res.get("ok"):
            run.stop("새 공시 찾기", f"공시를 확인하지 못했어요 · {res.get('error') or '응답 없음'}")
        found = res.get("found") or []
        run.row["report"] = [f"{res.get('checked', 0)}곳 확인 · 새 연간 보고서 {len(found)}곳"] + list(res.get("notes") or [])[:3]
        # oldest first, so pages that have waited longest go live first; ones dropped in the last 14 days wait
        # (2026-12-14: Rigetti's rebuild cannot move past its 2023 filing and would block every run)
        resting = _resting()
        waiting = [f for f in found if f["ticker"] in resting]
        found = [f for f in found if f["ticker"] not in resting]
        if waiting:
            run.row["report"].append(f"최근 14일 안에 뺀 {len(waiting)}곳은 쉬는 중")
        found.sort(key=lambda f: str(f.get("old") or ""))
        run.row["stage"] = "다시 만들기"
        for i, f in enumerate(found[:n], 1):
            label = f"{f['market']} {f['ticker']} {f.get('name') or ''}".strip()
            work.say(f"{i}/{min(n, len(found))} {label} 새 공시로 다시 만드는 중")
            r = _run(work, _REBUILD, [f["market"], f["ticker"], f.get("year"), False])
            if not r.get("ok"):
                pb._put_back(run.repo)
                run.row["failed"].append({"company": label, "why": str(r.get("error") or "만들지 못했어요")[:180]})
                _rest(f["ticker"])
                continue
            page = run.repo / sites.current().posts_rel / str(r.get("path") or f"{f['ticker']}.html")
            html = page.read_text(encoding="utf-8", errors="replace") if page.is_file() else ""
            probs = pb.machine_check(html) if html else ["페이지 파일이 없어요"]
            if not probs and not str(r.get("new_date") or "") > str(r.get("old_date") or ""):
                probs = [f"공시일이 그대로예요 ({r.get('old_date')} → {r.get('new_date')})"]
            if not probs:
                try:
                    probs = pb.review(html, str(r.get("title") or label))
                except Exception as exc:  # noqa: BLE001
                    probs = [f"리뷰어 오류 · {str(exc)[:120]}"]
            if probs:
                pb._put_back(run.repo)
                run.row["dropped"].append({"company": label, "why": " / ".join(probs)[:300]})
                _rest(f["ticker"])
                continue
            run.commit(f"Update {r.get('title') or label} to the {r.get('new_date')} filing")
            run.row["done"].append({"company": str(r.get("title") or label),
                                    "note": f"{r.get('old_date')} → {r.get('new_date')} 공시"})
        left = max(0, len(found) - n)
        if left:
            run.row["report"].append(f"남은 {left}곳은 다음 실행에서")
        lines = [f"HQ 플레이북 「공시 업데이트 반영」 (담당 Sakura · 리뷰 Seoyeon)", ""]
        lines += [f"- 갱신: {d['company']} · {d['note']}" for d in run.row["done"]]
        lines += [f"- 이번엔 뺌: {d['company']} · {d['why']}" for d in run.row["dropped"]]
        run.ship(f"공시 업데이트: {len(run.row['done'])}곳", "\n".join(lines), deploy=bool(run.row["done"]))
        return run.finish(_line(run, "곳 최신 공시로 갱신"))

    return _guard(run, body)


def _rest_path() -> Path:
    return Path(sites.data_path("update_rest.json"))


def _resting(days: int = 14) -> set[str]:
    try:
        seen = json.loads(_rest_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    from datetime import timedelta
    cut = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    return {t for t, d in seen.items() if str(d) >= cut}


def _rest(ticker: str) -> None:
    p = _rest_path()
    try:
        seen = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        seen = {}
    seen[ticker] = datetime.now().strftime("%Y-%m-%d")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(seen, ensure_ascii=False, indent=0), encoding="utf-8")


# ---------- 주가·지표 새로고침 ----------

def _quote_state_path() -> Path:
    return Path(sites.data_path("quote_refresh.json"))


def _quote_order(catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pages refreshed longest ago (or never) first."""
    try:
        seen = json.loads(_quote_state_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        seen = {}
    def has_canonical(c: dict[str, Any]) -> bool:
        p = Path(sites.current().repo) / sites.current().posts_rel / f"{c.get('ticker')}.html"
        try:
            return 'rel="canonical"' in p.read_text(encoding="utf-8", errors="ignore")[:6000]
        except OSError:
            return True
    # pages built before canonical existed (2026-12-14: 262 of 348) first, then longest since refresh
    return sorted(catalog, key=lambda c: (has_canonical(c), str(seen.get(str(c.get("ticker"))) or ""),
                                          str(c.get("added_at") or "")))


def _quote_mark(tickers: list[str]) -> None:
    p = _quote_state_path()
    try:
        seen = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        seen = {}
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for t in tickers:
        seen[t] = now
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(seen, ensure_ascii=False, indent=0), encoding="utf-8")


def run_quotes(work, n: int = 30) -> str:
    from app.content import cdbcontent as cdb
    meta = pb.PLAYBOOKS["companydb_quotes"]
    n = max(1, min(int(n or meta["default_n"]), meta["max_n"]))
    run = Run(work, "companydb_quotes", n)

    def body() -> str:
        run.begin()
        run.row["stage"] = "주가 새로고침"
        picks = _quote_order(cdb.catalog())[:n]
        tried: list[str] = []
        for i, c in enumerate(picks, 1):
            t, m = str(c.get("ticker")), str(c.get("market"))
            label = f"{m} {t} {c.get('company_en') or ''}".strip()
            work.say(f"{i}/{len(picks)} {label} 주가 새로고침")
            tried.append(t)
            year = int(str(c.get("period_end") or "0")[:4] or 0) or None
            r = _run(work, _REBUILD, [m, t, year, True], timeout=60 * 10)
            if not r.get("ok"):
                pb._put_back(run.repo)
                run.row["failed"].append({"company": label, "why": str(r.get("error") or "새로고침 못 함")[:160]})
                continue
            page = run.repo / sites.current().posts_rel / str(r.get("path") or f"{t}.html")
            html = page.read_text(encoding="utf-8", errors="replace") if page.is_file() else ""
            probs = pb.machine_check(html) if html else ["페이지 파일이 없어요"]
            if not probs and str(r.get("new_date") or "") < str(r.get("old_date") or ""):
                probs = [f"공시가 더 오래된 것으로 바뀌었어요 ({r.get('old_date')} → {r.get('new_date')})"]
            if probs:
                pb._put_back(run.repo)
                run.row["dropped"].append({"company": label, "why": " / ".join(probs)[:200]})
                continue
            if run.commit(f"Refresh price for {label}"):
                run.row["done"].append({"company": label, "note": f"{r.get('old_price') or '—'} → {r.get('new_price') or '—'}"})
        _quote_mark(tried)
        lines = ["HQ 플레이북 「주가·지표 새로고침」 (담당 Sakura)", ""]
        lines += [f"- {d['company']} · {d['note']}" for d in run.row["done"]]
        run.ship(f"주가 새로고침: {len(run.row['done'])}곳", "\n".join(lines), deploy=bool(run.row["done"]))
        return run.finish(_line(run, "곳 주가 새로고침"))

    return _guard(run, body)


# ---------- 색인 점검 ----------

def _live_check(site: str, sample: list[str]) -> list[str]:
    """The live site: sitemap and a few company pages answer 200, self-canonical, no noindex."""
    bad: list[str] = []
    for url in [f"{site}/sitemap.xml"] + sample[:5]:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "StarfulHQ"}), timeout=30) as r:
                html = r.read(400_000).decode("utf-8", "replace")
                code = r.status
        except Exception as exc:  # noqa: BLE001
            bad.append(f"{url} 열리지 않음 ({str(exc)[:60]})")
            continue
        if code != 200:
            bad.append(f"{url} 응답 {code}")
        if url.endswith(".html"):
            m = re.search(r'<link rel="canonical" href="([^"]+)"', html)
            if not m or m.group(1) != url:
                bad.append(f"{url} canonical이 자기 주소가 아님")
            if re.search(r"noindex", html, re.I):
                bad.append(f"{url}에 noindex가 있음")
    return bad


def _inspect(urls: list[str], pattern: str = "/companies/") -> dict[str, Any]:
    """Search Console (read-only): sitemap counts, pages with impressions, URL Inspection of a sample."""
    from app.work import workers
    workers._okadmin_import()
    import analytics_api as aa
    site_url = aa.site_analytics_config(sites.current().oid).get("gsc_site_url") or ""
    if not site_url:
        return {"error": "Search Console 속성이 설정되지 않았어요"}
    out: dict[str, Any] = {"site_url": site_url}
    try:
        idx = aa.fetch_gsc_indexing(site_url) or {}
        out["sitemap"] = {k: idx.get(k) for k in ("total_submitted", "total_sitemap_indexed") if k in idx}
        if idx.get("error"):
            out["error"] = idx["error"]
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)[:160]
    try:
        pages = aa.fetch_gsc_pages(site_url) or {}
        rows = [r for r in pages.get("rows") or [] if pattern in str(r.get("page"))]
        out["company_pages_seen"] = sum(1 for r in rows if int(r.get("impressions") or 0) > 0)
    except Exception as exc:  # noqa: BLE001
        out.setdefault("error", str(exc)[:160])
    states: dict[str, int] = {}
    try:
        creds = aa._gsc_credentials()
        svc = aa._gsc_build_service(creds) if creds else None
        for u in urls:
            if svc is None:
                break
            try:
                res = svc.urlInspection().index().inspect(body={"inspectionUrl": u, "siteUrl": site_url}).execute()
                st = (((res or {}).get("inspectionResult") or {}).get("indexStatusResult") or {}).get("coverageState") or "?"
            except Exception as exc:  # noqa: BLE001
                st = f"확인 실패 ({str(exc)[:40]})"
            states[st] = states.get(st, 0) + 1
    except Exception as exc:  # noqa: BLE001
        out.setdefault("error", str(exc)[:160])
    out["inspection"] = states
    return out


def run_index(work, n: int = 20) -> str:
    meta = pb.PLAYBOOKS["companydb_index"]
    n = max(5, min(int(n or meta["default_n"]), meta["max_n"]))
    run = Run(work, "companydb_index", n)

    def body() -> str:
        run.begin()
        run.row["stage"] = "점검"
        work.say("사이트맵 · canonical · robots · noindex 점검 중")
        a = _run(work, _AUDIT, True, timeout=60 * 10)
        if not a.get("ok"):
            run.stop("점검", f"점검 스크립트가 돌지 않았어요 · {a.get('error') or '응답 없음'}")
        run.row["report"].append(f"사이트맵 {a.get('sitemap_urls', 0)}개 주소 · 문제 {a.get('n_before', 0)}개"
                                 + (f" → 다시 써서 {a.get('n_after', 0)}개" if a.get("n_before") else ""))
        if a.get("no_canonical"):
            run.row["report"].append(f"canonical 없는 회사 페이지 {a['no_canonical']}개 · 「주가·지표 새로고침」이 이 페이지들부터 다시 만들어 채워요")
        for p in [x for x in (a.get("after") or []) if "canonical\">" not in x][:5]:
            run.row["failed"].append({"company": "점검", "why": str(p)[:200]})
        if a.get("n_before") and not a.get("n_after"):
            run.commit("Rewrite sitemap and index (seo_audit problems fixed)")
            run.row["done"].append({"company": "사이트맵·목록", "note": f"문제 {a.get('n_before')}개를 고쳤어요"})
        else:
            pb._put_back(run.repo)   # nothing fixed: don't ship a rewrite for its own sake
        run.ship("색인 점검: 사이트맵·목록 다시 쓰기", "HQ 플레이북 「색인 점검」\n\n"
                 + "\n".join(f"- {d['note']}" for d in run.row["done"]), deploy=bool(run.row["done"]))
        run.row["stage"] = "실제 사이트 확인"
        sample = list(a.get("sample") or [])
        site = str(a.get("site") or "https://companydb.net").rstrip("/")
        for p in _live_check(site, sample[-5:]):
            run.row["failed"].append({"company": "실제 사이트", "why": p})
        run.row["stage"] = "Search Console"
        work.say(f"Search Console에 회사 페이지 {n}개가 어떻게 보이는지 묻는 중")
        # newest pages and a spread of older ones
        pick = sample[-(n // 2):] + sample[: n - n // 2] if len(sample) > n else sample
        g = _inspect(pick)
        if g.get("error"):
            run.row["report"].append(f"Search Console: {g['error'][:160]}")
        if g.get("sitemap"):
            run.row["report"].append(f"사이트맵 제출 {g['sitemap'].get('total_submitted')} · 색인 {g['sitemap'].get('total_sitemap_indexed')}")
        if "company_pages_seen" in g:
            run.row["report"].append(f"최근 28일 검색에 한 번이라도 나온 회사 페이지 {g['company_pages_seen']}개")
        if g.get("inspection"):
            run.row["report"].append("표본 " + " · ".join(f"{k} {v}" for k, v in sorted(g["inspection"].items(), key=lambda kv: -kv[1])))
        run.row["stage"] = "끝"
        return run.finish(" · ".join(run.row["report"][:3])[:300] or "점검 끝")

    return _guard(run, body)


def _line(run: Run, what: str) -> str:
    r = run.row
    parts = [f"{len(r['done'])}{what}"]
    if r["dropped"]:
        parts.append(f"{len(r['dropped'])}곳은 검사·리뷰에서 뺌")
    if r["failed"]:
        parts.append(f"{len(r['failed'])}곳은 못 함")
    if r.get("pr") and r["pr"].get("number"):
        parts.append(f"PR #{r['pr']['number']}")
    parts.append("배포까지 끝" if r.get("deployed") else "올릴 것 없음")
    if r["report"]:
        parts.append(r["report"][0])
    return " · ".join(parts)


# ---------- 개발: 코드 최적화 · 코드 공통화 (2026-12-14) ----------
# Same flow as every playbook: up-to-date main → branch → change → checks → review → PR → merge → deploy.
# The change itself is the 개발 tab's old engine (devwork.refactor: Claude Code edits the code, never
# articles · data · deploy files; compile + the site's own tests, put back on failure).

def _full_files(repo: Path, paths: list[str], limit: int = 60_000) -> str:
    """The changed files as they are now: the reviewer checks a removed name against the whole file instead of
    guessing from the diff (12-15: a safe import clean-up was turned down for 'cannot see the rest of the file')."""
    out, used = [], 0
    for rel in paths:
        p = repo / rel
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if used + len(text) > limit:
            out.append(f"\n===== {rel} (너무 길어 생략) =====\n")
            continue
        used += len(text)
        out.append(f"\n===== {rel} =====\n{text}")
    return "".join(out)


def _code_kind(pid: str) -> str:
    """<site>_code_tidy → tidy · <site>_code_common → common (the same two dev playbooks on every site)."""
    return "common" if pid.endswith("_code_common") else "tidy"


def run_code(work, n: int = 1, pid: str = "companydb_code_tidy") -> str:
    from app.work import devwork, workers
    kind = _code_kind(pid)
    title = pb.PLAYBOOKS[pid]["title"]          # 코드 최적화 · 코드 공통화
    label = title.replace("코드 ", "")
    run = Run(work, pid, 1)

    def body() -> str:
        run.begin()
        run.row["stage"] = label
        msg = devwork.refactor(work, kind, "all", hand_off=False)
        changed = pb._dirty(run.repo)
        if not changed:
            run.row["report"].append(msg)
            run.leave()
            run.row["stage"] = "끝 (고칠 곳 없음)"
            return run.finish(f"{title}: 고칠 곳이 없었어요")
        run.row["stage"] = "리뷰"
        work.say(f"{label} 결과를 리뷰하는 중 ({len(changed)}개 파일)")
        diff = pb._git(run.repo, "diff", "HEAD").stdout
        stat = pb._git(run.repo, "diff", "HEAD", "--stat").stdout
        try:
            text = workers.review_text(diff, stat, again=(
                f"이번 변경은 '{title}'이다. 동작이 바뀌면 안 된다: 공개 URL, 템플릿 변수, 함수의 바깥 동작, 화면에 보이는 결과가 "
                "바뀌었거나 바뀔 수 있으면 그것만 '필수'로 써라. 이름·스타일 취향은 '제안'이다.\n"
                "아래에 바뀐 파일의 전체 내용(바뀐 뒤)을 붙였다. 지운 이름이 아직 쓰이는지 같은 것은 추측하지 말고 여기서 확인해라. "
                "확인해서 문제가 없으면 '필수'로 쓰지 마라.\n" + _full_files(run.repo, changed)))
            required, _ = workers.split_review(text)
            if not text.strip():
                required = ["리뷰어가 답하지 않았어요 (Claude 한도일 수 있어요)"]
        except Exception as exc:  # noqa: BLE001 - never ship unreviewed
            required = [f"리뷰어 오류 · {str(exc)[:120]}"]
        if required:
            pb._put_back(run.repo)
            run.row["dropped"].append({"company": f"{label} {len(changed)}개 파일", "why": " / ".join(required)[:300]})
            run.leave()
            run.row["stage"] = "끝 (리뷰에서 뺌)"
            return run.finish(f"{title}: 리뷰가 막아서 되돌렸어요")
        run.commit(f"{title}: {len(changed)} files (HQ playbook)")
        run.row["done"].append({"company": f"{len(changed)}개 파일", "note": msg.split(":", 1)[-1].strip()[:120]})
        lines = [f"HQ 플레이북 「{title}」", "", msg] + [f"- {p}" for p in changed[:30]]
        run.ship(f"{title}: {len(changed)}개 파일", "\n".join(lines), deploy=True)
        return run.finish(f"{title} · {len(changed)}개 파일 · " + ("배포까지 끝" if run.row["deployed"] else run.row["stage"]))

    return _guard(run, body)
