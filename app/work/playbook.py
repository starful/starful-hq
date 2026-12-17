"""Playbooks (2026-12-11): one run owns one job from start to live site.

Why: the old line split a job into meeting → queue → worker → PR → review → merge → deploy, each a
separate Claude call with part of the picture and state handed over in files. Routine work stalled
in 보류. A playbook is what works in chat: one runner with the whole picture, a narrow written job,
machine checks first, an independent checklist review, then PR → merge → deploy, and one report.

First playbook: CompanyDB 「회사 추가」 (담당 Sakura · 리뷰 Seoyeon).
  1. the site must be free (no other file job, no open PR, no unshipped change) and on an up-to-date main
  2. a branch pb/companydb-add-<time>
  3. per company from the add-queue: build its page from the filings (script/build_company_page.py)
     → machine checks → checklist review (another Claude, page only) → pass: commit · fail: put back
     review empty / exception → put back (never ship unreviewed). no filings → 제외 목록 (universe_skip)
  4. anything committed → PR → merge → deploy (same Cloud Build as the line)
  5. one record in data/sites/<id>/playbooks.json and one line in 지금 · 이벤트

Rules (2026-12-12): do not swallow review failures; checkout -b / commit must stop the run on
nonzero exit (a failed -b after a half-run would otherwise commit onto main).
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from app import office, sites

PLAYBOOKS: dict[str, dict[str, Any]] = {
    "companydb_add": {
        "site": "companydb",
        "title": "회사 추가",
        "owner": "subin",   # Sakura
        "reviewer": "seoyeon",
        "what": "대기열의 회사를 공시로 페이지를 만들고, 검사·리뷰를 통과한 회사만 PR → 머지 → 배포",
        "default_n": 3,
        "max_n": 8,
        "n_label": "회사 수",
        "n_choices": [1, 3, 5, 8],
    },
    "companydb_updates": {
        "site": "companydb",
        "title": "공시 업데이트 반영",
        "owner": "subin",
        "reviewer": "seoyeon",
        "what": "더 새 연간 보고서(EDINET·DART·SEC 10-K)가 나온 회사만 다시 만들고, 공시일이 앞으로 갔는지·검사·리뷰를 통과한 것만 배포",
        "default_n": 5,
        "max_n": 20,
        "n_label": "이번에 갱신할 회사",
        "n_choices": [3, 5, 10, 20],
    },
    "companydb_index": {
        "site": "companydb",
        "title": "색인 점검",
        "owner": "subin",
        "reviewer": "seoyeon",
        "what": "사이트맵·canonical·robots·noindex 점검(고칠 수 있으면 고쳐서 배포) → 실제 사이트 확인 → Search Console에 회사 페이지가 어떻게 보이는지 표본 확인",
        "default_n": 20,
        "max_n": 50,
        "n_label": "Search Console 표본",
        "n_choices": [10, 20, 50],
    },
    "companydb_quotes": {
        "site": "companydb",
        "title": "주가·지표 새로고침",
        "owner": "subin",
        "reviewer": "seoyeon",
        "what": "오래 새로고침 안 한 회사부터 저장된 공시로 다시 만들어 오늘 주가·P/E를 반영, 검사 통과한 것만 배포",
        "default_n": 30,
        "max_n": 100,
        "n_label": "회사 수",
        "n_choices": [10, 30, 60, 100],
    },
    "companydb_code_tidy": {
        "site": "companydb",
        "title": "코드 최적화",
        "owner": "hajun",   # Ren
        "reviewer": "daeun",
        "what": "안 쓰는 코드·주석을 정리하고 읽기 쉽게(동작은 그대로). 문법·사이트 테스트·리뷰 통과하면 PR → 머지 → 배포",
        "default_n": 1,
        "max_n": 1,
        "n_choices": [],
    },
    "companydb_code_common": {
        "site": "companydb",
        "title": "코드 공통화",
        "owner": "hyunwoo",
        "reviewer": "daeun",
        "what": "여러 곳에 반복되는 코드·템플릿 조각을 공통 함수·매크로로 묶기(동작은 그대로). 문법·사이트 테스트·리뷰 통과하면 PR → 머지 → 배포",
        "default_n": 1,
        "max_n": 1,
        "n_choices": [],
    },
}
# JP Campus (2026-12-15): 담당 Nari · 리뷰 Seoyeon, 개발 Ren · Hyunwoo · 리뷰 Daeun
PLAYBOOKS.update({
    "jpcampus_guide_add": {"site": "jpcampus", "title": "가이드 추가", "owner": "nari", "reviewer": "seoyeon",
                           "what": "검색 키워드로 새 가이드 주제를 골라 영어로 쓰고 한국어판·실제 사진까지. 검사·리뷰 통과하면 PR → 머지 → 배포",
                           "default_n": 1, "max_n": 3, "n_label": "편 수", "n_choices": [1, 2, 3]},
    "jpcampus_guide_polish": {"site": "jpcampus", "title": "가이드 다듬기", "owner": "nari", "reviewer": "seoyeon",
                              "what": "검색 노출이 적거나 오래된 가이드를 읽기 쉽게 고치고 한국어판을 다시 번역. 검사·리뷰 통과하면 PR → 머지 → 배포",
                              "default_n": 1, "max_n": 3, "n_label": "편 수", "n_choices": [1, 2, 3]},
    "jpcampus_index": {"site": "jpcampus", "title": "색인 점검", "owner": "nari", "reviewer": "seoyeon",
                       "what": "사이트 SEO 점검(seo_guard) · 실제 사이트 응답 · Search Console 색인 상태를 확인해 보고",
                       "default_n": 20, "max_n": 40, "n_label": "확인할 가이드", "n_choices": [10, 20, 40]},
    "jpcampus_code_tidy": {"site": "jpcampus", "title": "코드 최적화", "owner": "hajun", "reviewer": "daeun",
                           "what": "안 쓰는 코드·주석을 정리하고 읽기 쉽게(동작은 그대로). 문법·사이트 테스트·리뷰 통과하면 PR → 머지 → 배포",
                           "default_n": 1, "max_n": 1, "n_choices": []},
    "jpcampus_code_common": {"site": "jpcampus", "title": "코드 공통화", "owner": "hyunwoo", "reviewer": "daeun",
                             "what": "여러 곳에 반복되는 코드·템플릿 조각을 공통 함수·매크로로 묶기(동작은 그대로). 문법·사이트 테스트·리뷰 통과하면 PR → 머지 → 배포",
                             "default_n": 1, "max_n": 1, "n_choices": []},
})
# OK Ramen (2026-12-16): 담당 Hina · 리뷰 Minjae, 개발 Ren · Hyunwoo · 리뷰 Daeun
PLAYBOOKS.update({
    "okramen_shop_add": {"site": "okramen", "title": "가게 추가", "owner": "hina", "reviewer": "minjae",
                         "what": "검색 키워드로 새 라멘 가게를 골라 Google 지도에서 확인하고 영어·한국어 페이지와 실제 사진까지. 검사·리뷰 통과하면 PR → 머지 → 배포",
                         "default_n": 1, "max_n": 3, "n_label": "가게 수", "n_choices": [1, 2, 3]},
    "okramen_index": {"site": "okramen", "title": "색인 점검", "owner": "hina", "reviewer": "minjae",
                      "what": "실제 사이트 응답과 Search Console 색인 상태를 확인해 보고",
                      "default_n": 20, "max_n": 40, "n_label": "확인할 가게", "n_choices": [10, 20, 40]},
    "okramen_code_tidy": {"site": "okramen", "title": "코드 최적화", "owner": "hajun", "reviewer": "daeun",
                          "what": "안 쓰는 코드·주석을 정리하고 읽기 쉽게(동작은 그대로). 문법·사이트 테스트·리뷰 통과하면 PR → 머지 → 배포",
                          "default_n": 1, "max_n": 1, "n_choices": []},
    "okramen_code_common": {"site": "okramen", "title": "코드 공통화", "owner": "hyunwoo", "reviewer": "daeun",
                            "what": "여러 곳에 반복되는 코드·템플릿 조각을 공통 함수·매크로로 묶기(동작은 그대로). 문법·사이트 테스트·리뷰 통과하면 PR → 머지 → 배포",
                            "default_n": 1, "max_n": 1, "n_choices": []},
})
CATEGORY = {"okramen_shop_add": "콘텐츠", "okramen_index": "검색·데이터", "okramen_code_tidy": "개발", "okramen_code_common": "개발",
            "jpcampus_guide_add": "콘텐츠", "jpcampus_guide_polish": "콘텐츠", "jpcampus_index": "검색·데이터", "jpcampus_code_tidy": "개발", "jpcampus_code_common": "개발",
            "companydb_add": "콘텐츠", "companydb_updates": "콘텐츠", "companydb_index": "검색·데이터",
            "companydb_quotes": "검색·데이터", "companydb_code_tidy": "개발", "companydb_code_common": "개발"}

CHECKLIST = (
    ("english", "본문이 모두 영어인가 (회사 고유명사 제외)"),
    ("no_placeholder", "오류·빈 값 문구(None, nan, undefined, Traceback, TODO, {{ }})가 없는가"),
    ("numbers_coherent", "증감 화살표(▲▼)의 방향이 두 해 숫자의 방향과 같은가, 이익률·비율이 대략 맞는가, 단위가 일관된가"),
    ("takeaway_fits", "Takeaway·Action 문장이 숫자와 정반대 말을 하지 않는가"),
)
# What CompanyDB pages do on purpose (2026-12-11: Roblox was turned down for these two).
REVIEW_NOTES = (
    "- '—'는 공시에 없는 값(예: 적자 회사의 P/E, 공시 안 된 EPS)이다. 정상이니 지적하지 마라.\n"
    "- 금액은 $1.2B처럼 반올림해서 보여 주고, 증감 %는 반올림 전 정확한 값으로 계산한다. 반올림된 금액으로 다시 계산한 %와 "
    "다른 것은 정상이다. 화살표 방향이 숫자와 반대이거나, 차이가 반올림으로 설명되지 않을 만큼 클 때(두 배 이상)만 지적해라.\n"
    "- 'Look at next', 'Dig deeper' 같은 짧은 안내 문구는 페이지 디자인이다.\n"
)


# ---------- small helpers ----------

def _git(repo: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
                          capture_output=True, text=True, timeout=timeout)


def _git_err(proc: subprocess.CompletedProcess) -> str:
    return (proc.stderr or proc.stdout or "").strip()[:160]


def _gh(repo: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], cwd=str(repo), capture_output=True, text=True, timeout=timeout)


def _dirty(repo: Path) -> list[str]:
    out = _git(repo, "status", "--porcelain", "--untracked-files=all").stdout
    return [ln[3:].strip().strip('"') for ln in out.splitlines() if ln.strip()]


def _put_back(repo: Path) -> None:
    """Undo everything not committed (the branch holds only what passed)."""
    _git(repo, "checkout", "--", ".")
    _git(repo, "clean", "-fdq", "--", "output", "data")


def merge_pr(repo: Path, branch: str) -> str:
    """Squash-merge the run's PR on GitHub, then bring the folder back to an up-to-date main.

    Returns "" when the PR is merged, else the reason. No --delete-branch: with it gh also
    checks out main locally, and a file the run left changed after its commit (a rebuilt
    .pyc, a regenerated json) made that fail *after* GitHub had merged, so the run stopped
    at 「머지」 and never deployed (OK Ramen #91, 2026-12-17).
    """
    merged = _gh(repo, "pr", "merge", branch, "--squash", timeout=300)
    if merged.returncode != 0 and "already merged" not in (merged.stderr or "").lower():
        state = _gh(repo, "pr", "view", branch, "--json", "state", "-q", ".state")
        if (state.stdout or "").strip() != "MERGED":
            return (merged.stderr or merged.stdout or "").strip()[:160]
    _put_back(repo)   # only leftovers here: everything that passed is in the merged PR
    _git(repo, "checkout", "-q", "main")
    _git(repo, "pull", "-q", "--ff-only", "origin", "main")
    _git(repo, "branch", "-q", "-D", branch)
    _git(repo, "push", "-q", "origin", "--delete", branch, timeout=120)
    return ""


def _history_path() -> Path:
    return Path(sites.data_path("playbooks.json"))


def history(limit: int = 8) -> list[dict[str, Any]]:
    try:
        rows = json.loads(_history_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return list(reversed(rows if isinstance(rows, list) else []))[:limit]


def _record(row: dict[str, Any]) -> None:
    p = _history_path()
    try:
        rows = json.loads(p.read_text(encoding="utf-8"))
        rows = rows if isinstance(rows, list) else []
    except (OSError, json.JSONDecodeError):
        rows = []
    rows.append(row)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rows[-60:], ensure_ascii=False, indent=1), encoding="utf-8")


def for_site(site_id: str | None = None) -> list[dict[str, Any]]:
    sid = site_id or sites.current_id()
    out = []
    for k, v in PLAYBOOKS.items():
        if v["site"] != sid:
            continue
        names = {}
        for who in ("owner", "reviewer"):
            try:
                names[f"{who}_name"] = office.staff_by_role(v[who])["name"]
            except Exception:  # noqa: BLE001
                names[f"{who}_name"] = v[who]
        out.append({"id": k, **v, **names, "category": CATEGORY.get(k, "기타")})
    return out


# ---------- checks ----------

def page_text(html: str) -> str:
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def machine_check(html: str) -> list[str]:
    """Problems a program can see (empty list = pass)."""
    text = page_text(html)
    bad: list[str] = []
    if len(text) < 1200:
        bad.append(f"본문이 너무 짧아요 ({len(text)}자)")
    if "Revenue" not in text and "Sales" not in text:
        bad.append("매출(Revenue) 줄이 없어요")
    if not re.search(r"[$¥₩][\d.,]+\s?[KMBT]?", text):
        bad.append("금액이 하나도 없어요")
    for word in ("Traceback", "undefined", "NaN", " nan ", " None ", "TODO", "{{", "}}"):
        if word in f" {text} ":
            bad.append(f"오류·빈 값 문구가 있어요 ({word.strip()})")
    letters = [c for c in text if c.isalpha()]
    if letters:
        non_latin = sum(1 for c in letters if ord(c) > 0x24F) / len(letters)
        if non_latin > 0.08:
            bad.append(f"영어가 아닌 글자가 많아요 ({non_latin:.0%})")
    return bad


def _ask_review(text: str, title: str) -> dict[str, Any]:
    from app.work import workers
    workers._okadmin_import()
    from llm_claude import MODEL_LIGHT, claude_json
    qs = "".join(f'- "{k}": {q}\n' for k, q in CHECKLIST)
    prompt = (
        "너는 CompanyDB(상장사 공시를 영어로 풀어 쓴 페이지)의 리뷰어다. 아래 한 회사 페이지 본문만 보고 체크리스트에 답해라.\n"
        "각 항목은 true/false. false면 problems에 '항목: 무엇이 틀렸는지'를 한 줄로. 확실하지 않으면 true.\n"
        f"체크리스트:\n{qs}\n이 사이트의 정상 표기(지적하지 말 것):\n{REVIEW_NOTES}\n"
        'JSON만: {"english": true, "no_placeholder": true, "numbers_coherent": true, "takeaway_fits": true, "problems": []}\n\n'
        f"페이지: {title}\n본문:\n{text[:6000]}"
    )
    return claude_json(prompt, timeout_sec=180, model=MODEL_LIGHT) or {}


def review(html: str, title: str) -> list[str]:
    """Checklist review by a separate Claude call that sees only the page. Problems (empty = pass)."""
    data = _ask_review(page_text(html), title)
    if not isinstance(data, dict) or not data:   # no answer (often the Claude limit): don't ship unreviewed
        return ["리뷰어가 답하지 않았어요 (Claude 한도일 수 있어요) · 다음 실행에서 다시 봐요"]
    probs = [str(p) for p in (data.get("problems") or []) if str(p).strip()]
    failed = [k for k, _ in CHECKLIST if data.get(k) is False]
    if failed and not probs:
        probs = [f"{k}: 체크리스트 불통과" for k in failed]
    return probs if failed else []


def unbuildable(err: str) -> bool:
    """No usable filings: put the company on the skip list instead of trying it on every run.
    Adds what CompanyDB's own check misses: SEC foreign filers (20-F, e.g. ARM) have no annual revenue facts."""
    from app.content import cdbcontent as cdb
    low = (err or "").lower()
    return cdb.unbuildable_error(err) or "no annual revenue" in low or "not found in sec" in low


# ---------- the CompanyDB 「회사 추가」 run ----------

def run_companydb_add(work, n: int = 3) -> str:
    from app import tools
    from app.content import cdbcontent as cdb
    from app.work import workers

    pb = PLAYBOOKS["companydb_add"]
    n = max(1, min(int(n or pb["default_n"]), pb["max_n"]))
    repo = Path(sites.current().repo)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    row: dict[str, Any] = {"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "playbook": "companydb_add",
                           "n": n, "added": [], "dropped": [], "skipped": [], "failed": [],
                           "pr": None, "deployed": False, "stage": "start", "error": ""}

    def stop(stage: str, msg: str) -> str:
        row.update(stage=stage, error=msg)
        _record(row)
        raise RuntimeError(f"{msg} (멈춘 단계: {stage})")

    try:
        # 1. the site was free when this started (start() checks it); now an up-to-date main
        tools.need("gh")
        left = [f for f in _dirty(repo)]
        if left:
            return stop("시작 전", f"폴더에 정리 안 된 변경이 있어요 ({left[0]} 등 {len(left)}개)")
        _git(repo, "checkout", "-q", "main")
        pull = _git(repo, "pull", "-q", "--ff-only", "origin", "main")
        if pull.returncode != 0:
            return stop("main 받기", f"main을 받지 못했어요 · {(pull.stderr or pull.stdout).strip()[:160]}")
        branch = f"pb/companydb-add-{stamp}"
        made_br = _git(repo, "checkout", "-q", "-b", branch)
        if made_br.returncode != 0:
            return stop("브랜치", f"브랜치를 만들지 못했어요 · {_git_err(made_br)}")
        found_once = False

        def commit(msg: str, *paths: str, allow_empty: bool = False) -> None:
            """Stage paths (or -A) and commit. Raises via stop when git refuses."""
            add = _git(repo, "add", *(paths or ("-A",)))
            if add.returncode != 0:
                stop("커밋", f"파일을 담지 못했어요 · {_git_err(add)}")
            cm = _git(repo, "-c", "user.name=Starful HQ", "-c", "user.email=hq@starful.local",
                      "commit", "-qm", msg)
            if cm.returncode != 0:
                err = _git_err(cm)
                if allow_empty and "nothing to commit" in err.lower():
                    return
                stop("커밋", f"커밋하지 못했어요 · {err}")

        def find_more() -> bool:
            """Queue more companies (same 회사 찾기 as the 기획 tab), once per run. True when it ran."""
            nonlocal found_once
            if found_once:
                return False
            found_once = True
            row["stage"] = "회사 찾기"
            work.say("대기열에 남은 회사가 없어서 추가할 회사를 찾는 중")
            workers.find_and_queue_companies(work, n=max(6, n * 2))
            # Finder may skip every pick (already covered) → no file change is fine.
            commit("Queue companies to add (HQ playbook)", "data", allow_empty=True)
            return True

        picks = cdb.queue_picks()[: n * 3]   # extra ones fill in for companies that can't be built
        if not picks:
            try:
                find_more()
            except Exception as exc:  # noqa: BLE001
                _put_back(repo)
                _git(repo, "checkout", "-q", "main")
                _git(repo, "branch", "-q", "-D", branch)
                return stop("회사 찾기", f"추가할 회사를 찾지 못했어요 · {str(exc)[:160]}")
            picks = cdb.queue_picks()[: n * 3]
        if not picks:
            _git(repo, "checkout", "-q", "main")
            _git(repo, "branch", "-q", "-D", branch)
            return stop("대기열", "찾은 회사가 모두 이미 있거나 제외 목록이에요")
        row["stage"] = "회사 만들기"

        # 2. one company at a time: build → machine check → review → commit or put back
        tried: set[str] = set()
        i = 0
        while len(row["added"]) < n and i < n * 4:
            pick = next((p for p in picks if p["row"]["ticker"] not in tried), None)
            if pick is None:   # queue used up before n pages: find more once, then stop
                try:
                    if not find_more():
                        break
                except Exception as exc:  # noqa: BLE001
                    _put_back(repo)
                    row["failed"].append({"company": "회사 찾기", "why": str(exc)[:180]})
                    break
                picks = cdb.queue_picks()[: n * 3]
                row["stage"] = "회사 만들기"
                continue
            i += 1
            tried.add(pick["row"]["ticker"])
            r = pick["row"]
            label = f"{r['market']} {r['ticker']} {r.get('name') or ''}".strip()
            work.say(f"{i}번째 {label} 페이지 만드는 중")
            try:
                res = cdb.add_company(work, r["market"], r["ticker"], r)
            except Exception as exc:  # noqa: BLE001
                res = {"ok": False, "error": str(exc)}
            if not res.get("ok"):
                err = str(res.get("error") or "만들지 못했어요")[:180]
                _put_back(repo)
                if unbuildable(err):   # no filings: never try this one again
                    cdb.mark_skipped(r["market"], r["ticker"], reason=err, name=r.get("name") or "")
                    cdb.drop_from_queue(r["market"], r["ticker"])
                    commit(f"Skip {label}: {err[:80]}", "data")
                    row["skipped"].append({"company": label, "why": err})
                else:
                    row["failed"].append({"company": label, "why": err})
                continue
            page = cdb.page_path_for_ticker(str(res.get("ticker") or r["ticker"]))
            html = page.read_text(encoding="utf-8", errors="replace") if page else ""
            work.say(f"{i}번째 {label} 검사·리뷰 중")
            probs = machine_check(html) if html else ["페이지 파일이 없어요"]
            if not probs:
                try:
                    probs = review(html, str(res.get("title") or label))
                except Exception as exc:  # noqa: BLE001
                    # Never ship unreviewed (empty answer already fails inside review()).
                    probs = [f"리뷰어 오류 · {str(exc)[:120]}"]
            if probs:
                _put_back(repo)
                row["dropped"].append({"company": label, "why": " / ".join(probs)[:300]})
                continue
            commit(f"Add {res.get('title') or label} ({r['market']} {r['ticker']})")
            row["added"].append({"company": str(res.get("title") or label), "ticker": r["ticker"], "market": r["market"]})

        # 3. nothing to ship → back to main
        ahead = _git(repo, "rev-list", "--count", "main..HEAD").stdout.strip()
        if ahead in ("", "0"):
            _git(repo, "checkout", "-q", "main")
            _git(repo, "branch", "-q", "-D", branch)
            row["stage"] = "끝 (올릴 것 없음)"
            _record(row)
            return _summary(row)

        # 4. PR → merge → deploy
        row["stage"] = "PR"
        push = _git(repo, "push", "-q", "-u", "origin", branch, timeout=300)
        if push.returncode != 0:
            return stop("PR", f"브랜치를 올리지 못했어요 · {(push.stderr or '').strip()[:160]}")
        body = _pr_body(row)
        title = f"회사 추가: {', '.join(a['ticker'] for a in row['added']) or '대기열 정리'}"
        made = _gh(repo, "pr", "create", "--base", "main", "--head", branch, "--title", title, "--body", body)
        if made.returncode != 0:
            return stop("PR", f"PR을 만들지 못했어요 · {(made.stderr or '').strip()[:160]}")
        url = made.stdout.strip().splitlines()[-1] if made.stdout.strip() else ""
        m = re.search(r"/pull/(\d+)", url)
        row["pr"] = {"number": int(m.group(1)) if m else None, "url": url}
        row["stage"] = "머지"
        err = merge_pr(repo, branch)
        if err:
            return stop("머지", f"머지하지 못했어요 · {err}")
        if row["added"]:
            row["stage"] = "배포"
            workers.deploy(work)
            row.update(deployed=True, stage="끝")
        else:   # only the queue / skip list changed: nothing on the site to put live
            row["stage"] = "끝 (대기열만 정리)"
        _record(row)
        return _summary(row)
    except RuntimeError:
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            _put_back(repo)
            _git(repo, "checkout", "-q", "main")
        except Exception:  # noqa: BLE001
            pass
        return stop(row.get("stage") or "?", f"예상 못 한 오류 · {str(exc)[:160]}")


def _pr_body(row: dict[str, Any]) -> str:
    lines = ["HQ 플레이북 「회사 추가」 (담당 Sakura · 리뷰 Seoyeon)", ""]
    for a in row["added"]:
        lines.append(f"- 추가: {a['company']} ({a['market']} {a['ticker']}) · 기계 검사·체크리스트 리뷰 통과")
    for s in row["skipped"]:
        lines.append(f"- 제외 목록으로: {s['company']} · {s['why']}")
    for d in row["dropped"]:
        lines.append(f"- 이번엔 뺌: {d['company']} · {d['why']}")
    return "\n".join(lines)


def _summary(row: dict[str, Any]) -> str:
    parts = [f"회사 {len(row['added'])}곳 추가"]
    if row["dropped"]:
        parts.append(f"{len(row['dropped'])}곳은 검사·리뷰에서 뺌")
    if row["skipped"]:
        parts.append(f"{len(row['skipped'])}곳은 공시가 없어 제외 목록으로")
    if row["failed"]:
        parts.append(f"{len(row['failed'])}곳은 못 만듦")
    if row.get("pr") and row["pr"].get("number"):
        parts.append(f"PR #{row['pr']['number']}")
    parts.append("배포까지 끝" if row.get("deployed") else ("대기열만 정리" if row.get("pr") else "올릴 것 없음"))
    return " · ".join(parts)


def start(pid: str, n: int | None = None) -> tuple[bool, str]:
    """Start a playbook for the current site. (ok, message)"""
    from app.office import jobs
    pb = PLAYBOOKS.get(pid)
    if not pb or pb["site"] != sites.current_id():
        return False, "이 사이트의 플레이북이 아니에요"
    from app import tools
    why = tools.line_stopped() or jobs.site_slot()
    if why:
        return False, f"지금은 시작하지 않아요 · {why}"
    from app.work import playbook_campus, playbook_cdb, playbook_poi
    runners = {"companydb_add": run_companydb_add, "companydb_updates": playbook_cdb.run_updates,
               "companydb_index": playbook_cdb.run_index, "companydb_quotes": playbook_cdb.run_quotes,
               "companydb_code_tidy": lambda work, n: playbook_cdb.run_code(work, n, "companydb_code_tidy"),
               "companydb_code_common": lambda work, n: playbook_cdb.run_code(work, n, "companydb_code_common"),
               "jpcampus_guide_add": playbook_campus.run_guide_add, "jpcampus_guide_polish": playbook_campus.run_guide_polish,
               "jpcampus_index": playbook_campus.run_index,
               "jpcampus_code_tidy": lambda work, n: playbook_cdb.run_code(work, n, "jpcampus_code_tidy"),
               "jpcampus_code_common": lambda work, n: playbook_cdb.run_code(work, n, "jpcampus_code_common"),
               "okramen_shop_add": playbook_poi.run_shop_add,
               "okramen_index": lambda work, n: playbook_campus.run_index(work, n, "okramen_index"),
               "okramen_code_tidy": lambda work, n: playbook_cdb.run_code(work, n, "okramen_code_tidy"),
               "okramen_code_common": lambda work, n: playbook_cdb.run_code(work, n, "okramen_code_common")}
    fn = runners.get(pid)
    if fn is None:
        return False, "아직 실행할 수 없는 플레이북이에요"
    ok = jobs.start(pb["owner"], f"플레이북 「{pb['title']}」 시작", fn, n or pb["default_n"], _task=f"playbook:{pid}")
    last = pb["title"][-1]
    obj = "을" if "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 else "를"   # 받침 있으면 을
    return (True, f"「{pb['title']}」{obj} 시작했어요 · {office.staff_by_role(pb['owner'])['name']} 담당") if ok \
        else (False, "담당자가 다른 일을 하는 중이거나 동시 작업 한도예요 · 잠시 뒤 다시 눌러 주세요")
