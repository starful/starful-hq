"""JP Campus playbooks (2026-12-15) — the same flow as CompanyDB's.

up-to-date main → branch → work → machine checks → checklist review (another Claude, page only)
→ commit only what passed → PR → merge → deploy → one record.

- 가이드 추가: topics from search keywords → the site's own writer (English → Korean → cover photo)
- 가이드 다듬기: one guide rewritten to read better → Korean translated again
- 사진 채우기: guides still on a stock (Unsplash) cover → a real Google Places photo
- 색인 점검: the site's own seo_guard.py · the live site · Search Console (report; nothing to ship)
- 코드 최적화 · 코드 공통화: playbook_cdb.run_code (shared by every site)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app import sites, snapshot
from app.work import playbook as pb
from app.work.playbook_cdb import Run, _guard, _inspect, _live_check

GUIDE_CHECKLIST = (
    ("english", "본문이 영어인가 (일본어 용어·고유명사는 괜찮음)"),
    ("on_topic", "제목·설명과 본문이 같은 이야기를 하는가"),
    ("specific", "일본 유학생에게 쓸모 있는 구체적인 내용(금액·절차·장소·서류)이 있고, 뻔한 일반론만 늘어놓지 않는가"),
    ("no_placeholder", "오류·빈 값 문구(None, nan, undefined, TODO, [Insert ...], {{ }})가 없는가"),
    ("facts_plausible", "명백히 틀린 사실(없는 비자·제도 이름, 자릿수가 틀린 금액, 엉뚱한 기관)이 없는가"),
)
GUIDE_NOTES = (
    "- 표, 체크리스트, 다른 가이드로 가는 링크, 제휴(affiliate) 링크 안내는 사이트 디자인이다.\n"
    "- 금액·요금은 '대략'이나 범위로 써도 된다. 연도가 2026 기준인 것도 정상이다.\n"
)

# Runs inside the site folder: the site's own quality rules (scripts/content_quality.py) + the Korean copy.
_GUIDE_CHECK = r'''
import json, os, re, sys
sys.path.insert(0, "scripts")
MARK = "__NEXT_RESULT__"
slug, = json.loads(sys.argv[1])
def out(**kw):
    print(MARK + json.dumps(kw, ensure_ascii=False), flush=True)
def split(path):
    text = open(path, encoding="utf-8").read()
    m = re.match(r"---\s*\n(.*?)\n---\s*\n", text, re.S)
    if not m:
        return {}, text
    head = m.group(1)
    try:
        meta = json.loads(head)
    except Exception:
        meta = {}
        for line in head.splitlines():
            k, _, v = line.partition(":")
            if v:
                meta[k.strip()] = v.strip().strip('"')
    return meta, text[m.end():]
from content_quality import quality_issues
en = os.path.join("app", "content", f"guide_{slug}.md")
kr = os.path.join("app", "content", f"guide_{slug}_kr.md")
bad = []
if not os.path.isfile(en):
    out(ok=True, problems=["영어 글 파일이 없어요"]); sys.exit(0)
meta, body = split(en)
for key in ("title", "description", "category"):
    if not str(meta.get(key) or "").strip():
        bad.append(f"앞부분에 {key}가 없어요")
bad += [f"품질 규칙: {x}" for x in quality_issues(body, kind="guide")]
for word in ("Traceback", "undefined", " NaN ", " nan ", " None ", "TODO", "{{", "}}", "[Insert"):
    if word in f" {body} ":
        bad.append(f"오류·빈 값 문구가 있어요 ({word.strip()})")
letters = [c for c in body if c.isalpha()]
if letters:
    other = sum(1 for c in letters if ord(c) > 0x24F) / len(letters)
    if other > 0.08:
        bad.append(f"영어가 아닌 글자가 많아요 ({other:.0%})")
if not os.path.isfile(kr):
    bad.append("한국어판이 없어요")
else:
    _, kbody = split(kr)
    kl = [c for c in kbody if c.isalpha()]
    hangul = sum(1 for c in kl if "가" <= c <= "힣") / max(1, len(kl))
    if hangul < 0.3:
        bad.append(f"한국어판이 한국어가 아니에요 (한글 {hangul:.0%})")
    if len(kbody.strip()) < len(body.strip()) * 0.3:
        bad.append("한국어판이 너무 짧아요")
out(ok=True, problems=bad, title=str(meta.get("title") or slug), text=body)
'''

_TRANSLATE = r'''
import importlib.util, json, os, sys
sys.path.insert(0, "scripts")
MARK = "__NEXT_RESULT__"
slug, script = json.loads(sys.argv[1])
def out(**kw):
    print(MARK + json.dumps(kw, ensure_ascii=False), flush=True)
spec = importlib.util.spec_from_file_location("site_translate", os.path.join("scripts", script))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
r = mod.translate_file(os.path.join("app", "content", f"guide_{slug}.md"))
if r.get("status") == "error":
    out(ok=False, error="번역 실패: " + str(r.get("msg"))[:200]); sys.exit(0)
out(ok=True, file=r.get("file", ""))
'''

_SEO_GUARD = r'''
import json, sys
sys.path.insert(0, "scripts"); sys.path.insert(0, ".")
MARK = "__NEXT_RESULT__"
def out(**kw):
    print(MARK + json.dumps(kw, ensure_ascii=False), flush=True)
import seo_guard
passed, failed = seo_guard.run_checks()
out(ok=True, passed=len(passed), failed=[f.message for f in failed][:20], domain=seo_guard.DOMAIN)
'''


def _site_run(work, code: str, args: Any, timeout: int = 60 * 10, venv: bool = False) -> dict[str, Any]:
    from app.content import jpcontent
    from app.work import workers
    py = jpcontent._site_python()
    if venv:   # the site's own venv (fastapi etc.) for scripts that load the app
        for d in ("venv", ".venv"):
            cand = Path(sites.current().repo) / d / "bin" / "python"
            if cand.exists():
                py = str(cand)
                break
    return workers._run_okpy(work, work.role, code, args, timeout=timeout, python=py) or {}


def _put_back(repo: Path) -> None:
    """Undo everything not committed, new guide and image files too (begin() refused a dirty folder)."""
    pb._put_back(repo)
    pb._git(repo, "clean", "-fdq", "--", "app/content", "app/static/images")


LIMIT = 20_000   # the whole guide (7–9k chars); a cut ending made the reviewer call every guide unfinished (12-15)


def _ask(text: str, title: str) -> dict[str, Any]:
    from app.work import workers
    workers._okadmin_import()
    from llm_claude import MODEL_LIGHT, claude_json
    qs = "".join(f'- "{k}": {q}\n' for k, q in GUIDE_CHECKLIST)
    keys = ", ".join(f'"{k}": true' for k, _ in GUIDE_CHECKLIST)
    prompt = (
        f"너는 {sites.current().label}(일본 유학생을 위한 영어 가이드 사이트)의 리뷰어다. 아래 가이드 본문만 보고 체크리스트에 답해라.\n"
        "각 항목은 true/false. false면 problems에 '항목: 무엇이 틀렸는지'를 한 줄로. 확실하지 않으면 true.\n"
        f"체크리스트:\n{qs}\n이 사이트의 정상 표기(지적하지 말 것):\n{GUIDE_NOTES}\n"
        + ("- 본문이 너무 길어 끝부분을 잘라서 보여 준다. 마지막 문장·표가 끊긴 것은 지적하지 마라.\n" if len(text) > LIMIT else "")
        + f'JSON만: {{{keys}, "problems": []}}\n\n가이드: {title}\n본문:\n{text[:LIMIT]}'
    )
    return claude_json(prompt, timeout_sec=180, model=MODEL_LIGHT) or {}


def review_guide(text: str, title: str) -> list[str]:
    data = _ask(text, title)
    if not isinstance(data, dict) or not data:   # no answer: never ship unreviewed
        return ["리뷰어가 답하지 않았어요 (Claude 한도일 수 있어요) · 다음 실행에서 다시 봐요"]
    failed = [k for k, _ in GUIDE_CHECKLIST if data.get(k) is False]
    probs = [str(p) for p in (data.get("problems") or []) if str(p).strip()]
    if failed and not probs:
        probs = [f"{k}: 체크리스트 불통과" for k in failed]
    return probs if failed else []


def check_guide(work, slug: str) -> tuple[str, list[str]]:
    """(title, problems): the site's own checks first, the reviewer only when they pass."""
    c = _site_run(work, _GUIDE_CHECK, [slug], timeout=120)
    title = str(c.get("title") or slug)
    probs = [str(p) for p in c.get("problems") or []]
    if probs:
        return title, probs
    work.say(f"「{title[:30]}」 리뷰 중")
    return title, review_guide(str(c.get("text") or ""), title)


def _line(run: Run, what: str) -> str:
    r = run.row
    parts = [f"{len(r['added']) + len(r['done'])}{what}"]
    if r["dropped"]:
        parts.append(f"{len(r['dropped'])}개는 검사·리뷰에서 뺌")
    if r["failed"]:
        parts.append(f"{len(r['failed'])}개는 못 함")
    if r.get("pr") and r["pr"].get("number"):
        parts.append(f"PR #{r['pr']['number']}")
    parts.append("배포까지 끝" if r.get("deployed") else "올릴 것 없음")
    return " · ".join(parts)


def _body_lines(run: Run, title: str) -> str:
    lines = [f"HQ 플레이북 「{title}」", ""]
    for a in run.row["added"] + run.row["done"]:
        lines.append(f"- {a['company']} · {a.get('note') or ''} · 기계 검사·리뷰 통과")
    for d in run.row["dropped"]:
        lines.append(f"- 이번엔 뺌: {d['company']} · {d['why']}")
    return "\n".join(lines)


# ---------- 가이드 추가 ----------

def _keywords(work) -> list[dict[str, Any]]:
    from app.content import jpcontent
    from app.work import workers
    words = workers._search_keywords(10)
    try:
        workers._okadmin_import()
        from trends_topic_ai import load_trends_snapshot
        words += workers._keywords_from_snapshot(load_trends_snapshot(sites.current().oid))
    except Exception:  # noqa: BLE001 - trends are a bonus
        pass
    seeds = [s.strip() for s in jpcontent.kit().seed_hint.split(",") if s.strip()]
    seen = {str(k.get("word") or "").lower() for k in words}
    words += [k for k in workers._keywords_from_seeds(seeds, source="사이트 시드") if k["word"].lower() not in seen]
    return words


def _topics(work, n: int) -> list[dict[str, Any]]:
    from app.content import jpcontent
    from app.work import workers
    workers._okadmin_import()
    from llm_claude import MODEL_HEAVY, claude_json
    keywords = _keywords(work)
    work.say(f"키워드 {len(keywords)}개로 가이드 주제 고르는 중")
    data = claude_json(jpcontent.research_prompt(keywords, max(3, n * 2)), timeout_sec=300, model=MODEL_HEAVY) or {}
    return jpcontent.picks_from(data)


def run_guide_add(work, n: int = 1, pid: str = "jpcampus_guide_add") -> str:
    from app import tools
    from app.content import jpcontent
    meta = pb.PLAYBOOKS[pid]
    n = max(1, min(int(n or meta["default_n"]), meta["max_n"]))
    run = Run(work, pid, n)

    def body() -> str:
        tools.need("claude")
        run.begin()
        run.row["stage"] = "주제 고르기"
        picks = _topics(work, n)
        if not picks:
            run.leave()
            run.row["stage"] = "끝 (주제 없음)"
            return run.finish("새 가이드 주제를 찾지 못했어요")
        for i, pick in enumerate(picks, 1):
            if len(run.row["added"]) >= n:
                break
            row = pick["row"]
            run.row["stage"] = f"쓰기 {i}"
            try:
                jpcontent.write_guide(work, row["category"], row["title"], row=row)
            except RuntimeError as exc:
                _put_back(run.repo)
                run.row["failed"].append({"company": row["title"], "why": str(exc)[:200]})
                continue
            run.row["stage"] = f"검사 {i}"
            title, probs = check_guide(work, row["slug"])
            if probs:
                _put_back(run.repo)
                run.row["dropped"].append({"company": title, "why": " / ".join(probs)[:300]})
                continue
            run.commit(f"Add guide: {title}")
            run.row["added"].append({"company": title, "note": f"guide_{row['slug']} (+한국어판)"})
        run.ship(f"가이드 추가: {len(run.row['added'])}편", _body_lines(run, meta["title"]), deploy=bool(run.row["added"]))
        return run.finish(_line(run, "편 추가"))

    return _guard(run, body)


# ---------- 가이드 다듬기 ----------

POLISH_ASK = ("Keep it a practical guide for international students in Japan: answer the reader's question in the first "
              "section, keep every table, number, link and heading, cut filler and repeated sentences, and make steps concrete.")


def polish_targets(limit: int) -> list[str]:
    """English guides worth polishing: few search impressions first, then the oldest date. Skips guides polished
    recently or too often (marketing's polish history)."""
    from app.content import jpcontent
    from app.work import marketing
    root = Path(snapshot.POSTS_ROOT)
    counts = marketing.polish_counts()
    guides: dict[str, tuple[str, str]] = {}   # slug → (rel, date)
    for path in sorted(root.glob("guide_*.md")):
        if path.stem.endswith(jpcontent.SUFFIXES):
            continue
        rel = snapshot.rel_of(path)
        if counts.get(rel, 0) >= marketing.POLISH_MAX_TRIES or marketing.polished_recently(rel):
            continue
        guides[path.stem[len("guide_"):]] = (rel, str(jpcontent._front(path)[0].get("date") or ""))
    low: list[str] = []
    try:
        site = (snapshot.load_or_refresh() or {}).get(sites.current_id()) or {}
        for row in ((site.get("search") or {}).get("rows") or []):
            m = re.search(r"/guide/([a-z0-9-]+)", str(row.get("url") or row.get("path") or ""))
            if m and row.get("pattern") == "low_impression" and m.group(1) in guides and m.group(1) not in low:
                low.append(m.group(1))
    except Exception:  # noqa: BLE001 - search data is a bonus
        pass
    order = low + [s for s, _ in sorted(guides.items(), key=lambda kv: kv[1][1]) if s not in low]
    return [guides[s][0] for s in order[:limit]]


def run_guide_polish(work, n: int = 1, pid: str = "jpcampus_guide_polish") -> str:
    from app import tools
    from app.content import jpcontent
    from app.work import marketing
    meta = pb.PLAYBOOKS[pid]
    n = max(1, min(int(n or meta["default_n"]), meta["max_n"]))
    run = Run(work, pid, n)

    def body() -> str:
        tools.need("claude")
        run.begin()
        rels = polish_targets(n)
        if not rels:
            run.leave()
            run.row["stage"] = "끝 (다듬을 글 없음)"
            return run.finish("다듬을 가이드가 없어요 (최근에 다듬은 글은 쉬어요)")
        for i, rel in enumerate(rels, 1):
            slug = Path(rel).stem[len("guide_"):]
            run.row["stage"] = f"다듬기 {i}"
            work.say(f"{i}/{len(rels)} 「{slug[:30]}」 다듬는 중")
            try:
                marketing.polish_one(work, rel, POLISH_ASK)
                kr = Path(snapshot.POSTS_ROOT) / f"guide_{slug}{jpcontent.kit().suffix}.md"
                if kr.is_file():
                    kr.unlink()   # the translation follows the new English
                work.say(f"「{slug[:30]}」 {jpcontent.kit().lang_ko}판 다시 번역하는 중")
                _site_run(work, _TRANSLATE, [slug, jpcontent.kit().translate_script], timeout=60 * 20)
            except RuntimeError as exc:
                _put_back(run.repo)
                run.row["failed"].append({"company": slug, "why": str(exc)[:200]})
                continue
            run.row["stage"] = f"검사 {i}"
            title, probs = check_guide(work, slug)
            if probs:
                _put_back(run.repo)
                run.row["dropped"].append({"company": title, "why": " / ".join(probs)[:300]})
                continue
            run.commit(f"Polish guide: {title}")
            run.row["done"].append({"company": title, "note": f"guide_{slug} (+{jpcontent.kit().lang_ko}판 다시 번역)"})
        run.ship(f"가이드 다듬기: {len(run.row['done'])}편", _body_lines(run, meta["title"]), deploy=bool(run.row["done"]))
        return run.finish(_line(run, "편 다듬음"))

    return _guard(run, body)


# ---------- 사진 채우기 ----------

def run_photos(work, n: int = 5, pid: str = "jpcampus_photos") -> str:
    from app.content import jpcontent
    meta = pb.PLAYBOOKS[pid]
    n = max(1, min(int(n or meta["default_n"]), meta["max_n"]))
    run = Run(work, pid, n)

    def body() -> str:
        run.begin()
        todo = jpcontent.stock_cover_slugs()
        if not todo:
            run.leave()
            run.row["stage"] = "끝 (바꿀 사진 없음)"
            return run.finish("스톡 사진을 쓰는 가이드가 없어요")
        run.row["report"].append(f"스톡 사진 가이드 {len(todo)}개")
        for i, slug in enumerate(todo[:n], 1):
            run.row["stage"] = f"사진 {i}"
            work.say(f"{i}/{min(n, len(todo))} 「{slug[:30]}」 실제 사진 찾는 중")
            try:
                r = jpcontent.place_cover(work, slug)
            except Exception as exc:  # noqa: BLE001
                _put_back(run.repo)
                run.row["failed"].append({"company": slug, "why": str(exc)[:200]})
                continue
            if r.get("over"):
                run.row["report"].append(str(r.get("error") or "오늘 Places 상한")[:160])
                break
            if not r.get("ok"):
                _put_back(run.repo)
                run.row["skipped"].append({"company": slug, "why": str(r.get("error") or r.get("why") or "맞는 사진 없음")[:160]})
                continue
            img = Path(snapshot.IMAGES_ROOT) / f"guide_{slug}.jpg"
            if not img.is_file() or img.stat().st_size < 15_000:
                _put_back(run.repo)
                run.row["dropped"].append({"company": slug, "why": "사진 파일이 없거나 너무 작아요"})
                continue
            where = r.get("place") or r.get("school") or ""
            run.commit(f"Real cover photo: guide_{slug}")
            run.row["done"].append({"company": slug, "note": f"{r.get('source')}: {where}"[:120]})
        run.ship(f"사진 채우기: {len(run.row['done'])}개", _body_lines(run, meta["title"]), deploy=bool(run.row["done"]))
        left = len(jpcontent.stock_cover_slugs())
        return run.finish(_line(run, "개 사진 바꿈") + (f" · 남은 {left}개" if left else ""))

    return _guard(run, body)


# ---------- 색인 점검 ----------

def run_index(work, n: int = 20, pid: str = "jpcampus_index") -> str:
    meta = pb.PLAYBOOKS[pid]
    n = max(5, min(int(n or meta["default_n"]), meta["max_n"]))
    run = Run(work, pid, n)

    def body() -> str:
        run.begin()
        run.row["stage"] = "점검"
        work.say("사이트 SEO 점검(seo_guard) 돌리는 중")
        a = _site_run(work, _SEO_GUARD, [], timeout=60 * 10, venv=True)
        failed = [str(x) for x in a.get("failed") or []]
        run.row["report"].append(f"SEO 점검 {a.get('passed', 0)}개 통과 · 실패 {len(failed)}개")
        for f in failed[:8]:
            run.row["failed"].append({"company": "점검", "why": f[:200]})
        _put_back(run.repo)   # a report only: nothing to ship
        run.leave()
        domain = str(a.get("domain") or f"https://{sites.current().domain}").rstrip("/")
        from app.content import jpcontent
        dated = {slug: str(jpcontent._front(Path(snapshot.POSTS_ROOT) / f"guide_{slug}.md")[0].get("date") or "")
                 for slug in jpcontent.existing_guides()}
        guides = sorted(dated, key=lambda s: dated[s])   # oldest → newest
        urls = [f"{domain}/guide/{s}" for s in guides]
        run.row["stage"] = "실제 사이트 확인"
        for p in _live_check(domain, urls[-5:]):
            run.row["failed"].append({"company": "실제 사이트", "why": p})
        run.row["stage"] = "Search Console"
        work.say(f"Search Console에 가이드 {n}개가 어떻게 보이는지 묻는 중")
        pick = urls[-(n // 2):] + urls[: n - n // 2] if len(urls) > n else urls
        g = _inspect(pick, pattern="/guide/")
        if g.get("error"):
            run.row["report"].append(f"Search Console: {g['error'][:160]}")
        if g.get("sitemap"):
            run.row["report"].append(f"사이트맵 제출 {g['sitemap'].get('total_submitted')} · 색인 {g['sitemap'].get('total_sitemap_indexed')}")
        if "company_pages_seen" in g:
            run.row["report"].append(f"가이드 {len(guides)}편 · 최근 28일 검색에 나온 가이드 페이지 {g['company_pages_seen']}개 (영어·한국어)")
        if g.get("inspection"):
            run.row["report"].append("표본 " + " · ".join(f"{k} {v}" for k, v in sorted(g["inspection"].items(), key=lambda kv: -kv[1])))
        run.row["stage"] = "끝"
        return run.finish(" · ".join(run.row["report"][:3])[:300] or "점검 끝")

    return _guard(run, body)

