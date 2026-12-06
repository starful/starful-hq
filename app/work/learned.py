"""Rules each site learned from its reviews (2026-12-06).

A review finding used to be thrown away with the PR, so the next job made the same mistake
(JP Campus #107 「지난 리뷰와 마찬가지로」, SiteKPI #63 → #65). Now every blocking finding is turned
into a short general rule for that site. The rules go to the in-job review, the fixer and the PR review.

Per site: data/sites/<id>/learned_rules.json  [{"rule", "at", "from"}]  (newest last, at most MAX)
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app import sites

_NAME = "learned_rules.json"
MAX = 30


def _path() -> Path:
    return Path(sites.data_path(_NAME))


def rules() -> list[dict[str, Any]]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [r for r in data if isinstance(r, dict) and r.get("rule")] if isinstance(data, list) else []


def prompt_block() -> str:
    """The rules as a prompt section ('' when there are none)."""
    rs = rules()
    if not rs:
        return ""
    return ("이 사이트가 지난 리뷰에서 배운 규칙(꼭 지킬 것):\n" + "".join(f"- {r['rule']}\n" for r in rs) + "\n")


def _save(rs: list[dict[str, Any]]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rs[-MAX:], ensure_ascii=False, indent=1), encoding="utf-8")


def _ask(prompt: str) -> str:
    from app.work import workers
    workers._okadmin_import()
    from llm_claude import MODEL_LIGHT, claude_text
    return claude_text(prompt, timeout_sec=180, model=MODEL_LIGHT) or ""


def learn(findings: list[str], source: str) -> list[str]:
    """Turn review findings into 0–3 new general rules. Returns the rules added."""
    findings = [str(f).strip() for f in findings if str(f).strip()][:12]
    if not findings:
        return []
    have = rules()
    prompt = (
        f"아래는 {sites.current().label} 사이트 변경을 리뷰에서 막은 지적이다. 다음에 글·코드를 쓰는 사람이 같은 실수를 "
        "하지 않게, 일반 규칙으로 0~3개 써라.\n"
        "- 한 줄에 하나, '- '로 시작, 60자 안팎, 특정 파일 이름이나 한 번만 있는 숫자는 빼고 다시 쓸 수 있는 규칙으로.\n"
        "- 이미 있는 규칙과 뜻이 같으면 쓰지 마라. 쓸 게 없으면 '없음' 한 줄.\n\n"
        "이미 있는 규칙:\n" + ("".join(f"- {r['rule']}\n" for r in have) or "(없음)\n")
        + "\n지적:\n" + "".join(f"- {f[:400]}\n" for f in findings)
    )
    try:
        text = _ask(prompt)
    except Exception as exc:  # noqa: BLE001 - learning must never break the job
        print(f"learned rules: {exc}")
        return []
    old = {r["rule"] for r in have}
    new = []
    for ln in text.splitlines():
        rule = ln.strip().lstrip("-•* ").strip()
        if rule and rule != "없음" and not rule.startswith("없음") and rule not in old and len(rule) <= 160:
            new.append(rule)
    new = new[:3]
    if new:
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        _save(have + [{"rule": r, "at": now, "from": source[:80]} for r in new])
        try:
            from app import office
            office.append_event(who="HQ", dept="배운 규칙", state="done",
                                text=f"리뷰에서 규칙 {len(new)}개를 배웠어요 · {new[0][:80]}")
        except Exception:  # noqa: BLE001
            pass
    return new


# ---------- the rules go to the writer too (2026-12-06) ----------
# Page jobs ask Claude through llm_claude.claude_text in many places (HQ and okadmin). While such a job runs,
# its thread carries the site's rules and every claude_text call of that thread gets them appended.

import threading

_LOCAL = threading.local()


def set_for_this_job(on: bool) -> None:
    _LOCAL.note = prompt_block() if on else ""


def _with_rules(fn):
    def wrapped(prompt, *args, **kwargs):
        note = getattr(_LOCAL, "note", "")
        if note and isinstance(prompt, str) and note not in prompt:
            prompt = prompt + "\n\n" + note
        return fn(prompt, *args, **kwargs)
    wrapped._hq_rules = True   # type: ignore[attr-defined]
    return wrapped


def install() -> None:
    """Wrap llm_claude.claude_text once (later imports of it get the wrapped one)."""
    try:
        from app.work import workers
        workers._okadmin_import()
        import llm_claude
    except Exception as exc:  # noqa: BLE001
        print(f"learned install: {exc}")
        return
    fn = getattr(llm_claude, "claude_text", None)
    if fn is not None and not getattr(fn, "_hq_rules", False):
        llm_claude.claude_text = _with_rules(fn)
