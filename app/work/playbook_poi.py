"""OK Ramen playbooks (2026-12-16) — the same flow as CompanyDB · JP Campus.

- 가게 추가: search keywords → shop picks → the old engine (poicontent.write_shop: Google Places lookup → the site's
  generator writes English + Korean → Places photo → build_data) → the site's own checks
  (script/content_quality.validate_generated_markdown) → checklist review → commit → photo to the site's GCS
  storage (the site serves /static/images/ from there) → PR → merge → deploy.
- 색인 점검 · 코드 최적화 · 코드 공통화: shared (playbook_campus.run_index, playbook_cdb.run_code).
"""

from __future__ import annotations

from typing import Any

from app import sites
from app.work import playbook as pb
from app.work.playbook_campus import _body_lines, _keywords, _line, _put_back, _site_run
from app.work.playbook_cdb import Run, _guard

SHOP_CHECKLIST = (
    ("english", "본문이 영어인가 (일본어 메뉴 이름·고유명사는 괜찮음)"),
    ("is_ramen_shop", "라멘 가게 한 곳을 다루는 페이지인가 (다른 음식점이나 여러 가게 모음이 아님)"),
    ("consistent", "가게 이름·주소·지역이 제목과 본문 전체에서 서로 맞는가"),
    ("no_placeholder", "오류·빈 값 문구(None, nan, undefined, TODO, [Insert ...], {{ }})가 없는가"),
    ("facts_plausible", "지어낸 것이 뻔한 세부(전화번호, 특정 날짜 행사, 수상 경력 단정)가 없는가"),
)
SHOP_NOTES = (
    "- 'Confirm hours on Google Maps' 같은 영업시간 확인 안내는 사이트 방침이다.\n"
    "- 대략적인 가격대(예: ¥1,000 안팎), 줄 서는 팁, 주문 방법 안내는 정상이다.\n"
    "- 맛 태그(Shio, Tonkotsu, Premium 등)와 YouTube 영상 안내는 사이트 디자인이다.\n"
)

# Runs inside the site folder: the site's own validator on every language page + the photo.
_SHOP_CHECK = r'''
import json, os, sys
sys.path.insert(0, "script")
MARK = "__NEXT_RESULT__"
safe, langs = json.loads(sys.argv[1])
def out(**kw):
    print(MARK + json.dumps(kw, ensure_ascii=False), flush=True)
from content_quality import parse_frontmatter_body, validate_generated_markdown
bad, text, title = [], "", safe
for lang in langs:
    path = os.path.join("app", "content", f"{safe}_{lang}.md")
    if not os.path.isfile(path):
        bad.append(f"{lang} 페이지가 없어요"); continue
    raw = open(path, encoding="utf-8").read()
    ok, errors = validate_generated_markdown(raw, kind="ramen", lang=lang)
    bad += [f"{lang} 품질 규칙: {e}" for e in errors]
    if lang == "en":
        meta, body = parse_frontmatter_body(raw)
        text, title = body, str(meta.get("title") or safe)
        for word in ("Traceback", "undefined", " NaN ", " nan ", " None ", "TODO", "{{", "}}", "[Insert"):
            if word in f" {body} ":
                bad.append(f"오류·빈 값 문구가 있어요 ({word.strip()})")
img = os.path.join("app", "static", "images", safe + ".jpg")
if not os.path.isfile(img) or os.path.getsize(img) < 15000:
    bad.append("가게 사진이 없거나 너무 작아요")
out(ok=True, problems=bad, title=title, text=text)
'''


def _ask(text: str, title: str) -> dict[str, Any]:
    from app.work import workers
    from app.work.playbook_campus import LIMIT
    workers._okadmin_import()
    from llm_claude import MODEL_LIGHT, claude_json
    qs = "".join(f'- "{k}": {q}\n' for k, q in SHOP_CHECKLIST)
    keys = ", ".join(f'"{k}": true' for k, _ in SHOP_CHECKLIST)
    prompt = (
        f"너는 {sites.current().label}(일본 라멘 가게를 여행자에게 소개하는 영어·한국어 사이트)의 리뷰어다. "
        "아래 가게 페이지(영어) 본문만 보고 체크리스트에 답해라.\n"
        "각 항목은 true/false. false면 problems에 '항목: 무엇이 틀렸는지'를 한 줄로. 확실하지 않으면 true.\n"
        f"체크리스트:\n{qs}\n이 사이트의 정상 표기(지적하지 말 것):\n{SHOP_NOTES}\n"
        + f'JSON만: {{{keys}, "problems": []}}\n\n페이지: {title}\n본문:\n{text[:LIMIT]}'
    )
    return claude_json(prompt, timeout_sec=180, model=MODEL_LIGHT) or {}


def review_shop(text: str, title: str) -> list[str]:
    data = _ask(text, title)
    if not isinstance(data, dict) or not data:   # no answer: never ship unreviewed
        return ["리뷰어가 답하지 않았어요 (Claude 한도일 수 있어요) · 다음 실행에서 다시 봐요"]
    failed = [k for k, _ in SHOP_CHECKLIST if data.get(k) is False]
    probs = [str(p) for p in (data.get("problems") or []) if str(p).strip()]
    if failed and not probs:
        probs = [f"{k}: 체크리스트 불통과" for k in failed]
    return probs if failed else []


def check_shop(work, safe: str) -> tuple[str, list[str]]:
    from app.content import poicontent
    c = _site_run(work, _SHOP_CHECK, [safe, list(poicontent.kit().langs)], timeout=120)
    title = str(c.get("title") or safe)
    probs = [str(p) for p in c.get("problems") or []]
    if probs:
        return title, probs
    work.say(f"「{title[:30]}」 리뷰 중")
    return title, review_shop(str(c.get("text") or ""), title)


def _shop_picks(work, n: int) -> list[dict[str, Any]]:
    from app.content import poicontent
    from app.work import workers
    workers._okadmin_import()
    from llm_claude import MODEL_HEAVY, claude_json
    keywords = _keywords(work, poicontent.kit().seed_hint)
    work.say(f"키워드 {len(keywords)}개로 새 {poicontent.kit().noun_ko} 고르는 중")
    data = claude_json(poicontent.research_prompt(keywords, max(4, n * 3)), timeout_sec=300, model=MODEL_HEAVY) or {}
    return [p for p in poicontent.picks_from(data) if p.get("bank") == "shop"]


def run_shop_add(work, n: int = 1, pid: str = "okramen_shop_add") -> str:
    from app import tools
    from app.content import poicontent
    from app.work import workers
    meta = pb.PLAYBOOKS[pid]
    n = max(1, min(int(n or meta["default_n"]), meta["max_n"]))
    run = Run(work, pid, n)

    def body() -> str:
        tools.need("claude")
        run.begin()
        run.row["stage"] = "가게 고르기"
        picks = _shop_picks(work, n)
        if not picks:
            run.leave()
            run.row["stage"] = "끝 (고를 가게 없음)"
            return run.finish("새로 넣을 가게를 찾지 못했어요")
        for i, pick in enumerate(picks, 1):
            if len(run.row["added"]) >= n:
                break
            row = pick["row"]
            run.row["stage"] = f"쓰기 {i}"
            try:
                res = poicontent.write_shop(work, row)
            except RuntimeError as exc:   # not on the map, closed, off-theme, already there, generator gave up
                _put_back(run.repo)
                run.row["skipped"].append({"company": row["name"], "why": str(exc)[:200]})
                continue
            safe = str(res.get("path") or "").removesuffix("_en.md") or poicontent.safe_name(row["name"])
            run.row["stage"] = f"검사 {i}"
            title, probs = check_shop(work, safe)
            if probs:
                _put_back(run.repo)
                run.row["dropped"].append({"company": title, "why": " / ".join(probs)[:300]})
                continue
            run.commit(f"Add ramen shop: {title}")
            note = workers._gcs_push([f"{safe}.jpg"])   # the site shows photos from GCS
            if note and "못 올렸" in note:
                run.row["report"].append(note[:200])
            run.row["added"].append({"company": title, "note": f"{safe} ({res.get('address') or row.get('area') or ''})"[:140]})
        run.ship(f"가게 추가: {len(run.row['added'])}곳", _body_lines(run, meta["title"]), deploy=bool(run.row["added"]))
        return run.finish(_line(run, "곳 추가"))

    return _guard(run, body)
