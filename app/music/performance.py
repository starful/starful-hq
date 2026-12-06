"""Flag low-performing music videos (views / impressions / CTR).

Complements seo.py (metadata rules). This looks at discovery signals —
zero views after publish, low CTR, stalled growth — and suggests a
title-hook rewrite (곡명 유지 + 분위기 태그) applyable via Data API.
Thumbnail remake is still Studio-only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

KST = timezone(timedelta(hours=9))

# published this many days ago → fair to judge views
MIN_AGE_ZERO_VIEWS_DAYS = 2
MIN_AGE_STALLED_DAYS = 5
STALLED_VIEW_CAP = 10
LOW_CTR = 0.02  # 2%
MIN_IMPRESSIONS_FOR_CTR = 80

# 곡명은 유지하고 괄호 분위기만 붙여 CTR 훅 (운영룰: 곡명 | 채널명)
_MOOD_TAGS: dict[str, list[str]] = {
    "absorb": [
        "야간 드라이브",
        "혼자 듣기 좋은",
        "새벽 감성",
        "읽씹 후에",
        "차분한 힙합",
        "공부할 때",
    ],
    "teion": [
        "夜に聴きたい",
        "静かな時間",
        "雨の日に",
        "ひとりの夜",
        "作業用BGM",
    ],
    "glowroom": [
        "밤에 듣기 좋은",
        "잔잔한 팝",
        "비 오는 날",
        "혼자 있을 때",
        "late night",
    ],
    "donghwa": [
        "잠들기 전에",
        "포근한",
        "아이와 함께",
        "자장가 감성",
        "나른한 오후",
    ],
}


def _published_at(video: dict[str, Any]) -> datetime | None:
    raw = video.get("published_at") or ""
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _age_days(video: dict[str, Any], *, now: datetime | None = None) -> float | None:
    pub = _published_at(video)
    if not pub:
        return None
    now = now or datetime.now(timezone.utc)
    if pub.tzinfo is None:
        pub = pub.replace(tzinfo=timezone.utc)
    return max(0.0, (now - pub).total_seconds() / 86400.0)


def _is_public_live(video: dict[str, Any], *, now: datetime | None = None) -> bool:
    """True if already live (public/unlisted) — skip pure drafts / future schedules."""
    privacy = video.get("privacy") or ""
    if privacy == "private" and not video.get("publish_at"):
        return False
    publish_at = video.get("publish_at") or ""
    if publish_at:
        try:
            when = datetime.fromisoformat(publish_at.replace("Z", "+00:00"))
            now = now or datetime.now(timezone.utc)
            if when > now:
                return False  # still scheduled
        except ValueError:
            pass
    return privacy in ("public", "unlisted") or bool(video.get("published_at"))


def _short_title(title: str) -> str:
    t = title or ""
    t = t.split("|")[0].split("｜")[0]
    # strip mood paren + shorts markers for display
    if "(" in t:
        t = t.split("(")[0]
    for mark in (" #Shorts", " #shorts"):
        t = t.replace(mark, "")
    if t.rstrip().endswith(" Short"):
        t = t[: -len(" Short")]
    return t.strip()


def suggest_title_hook(
    channel_id: str,
    title: str,
    *,
    is_short: bool = False,
) -> str:
    """Keep song core · add mood tag · keep `| 채널` · optional #Shorts."""
    from app.music.seo import TITLE_CHANNEL, _song_core

    core = _song_core(title)
    # strip existing mood paren from core
    if "(" in core and core.endswith(")"):
        core = core.rsplit("(", 1)[0].strip()
    elif " (" in core:
        core = core.split(" (", 1)[0].strip()
    if not core:
        return ""

    ch = TITLE_CHANNEL.get(channel_id) or channel_id
    moods = _MOOD_TAGS.get(channel_id) or _MOOD_TAGS["absorb"]
    # stable pick from song name
    idx = sum(ord(c) for c in core) % len(moods)
    mood = moods[idx]
    if mood.lower() in (title or "").lower():
        mood = moods[(idx + 1) % len(moods)]

    hook_core = f"{core} ({mood})"
    out = f"{hook_core} | {ch}"
    if is_short:
        out = out.rstrip() + " #Shorts"
    if len(out) > 100:
        # shrink mood first
        budget = 100 - len(f" | {ch}") - (8 if is_short else 0) - 3
        if budget < 8:
            return ""
        trimmed = core[: max(4, budget - len(mood) - 3)].rstrip()
        out = f"{trimmed} ({mood}) | {ch}"
        if is_short:
            out += " #Shorts"
        out = out[:100]
    # already has this mood packaging
    if out.strip() == (title or "").strip():
        return ""
    return out


def audit_video_performance(
    video: dict[str, Any],
    *,
    channel_id: str = "",
    analytics: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return performance issues for one live video (empty = OK / too new)."""
    if not _is_public_live(video, now=now):
        return []

    age = _age_days(video, now=now)
    if age is None:
        return []

    views = int(video.get("views") or 0)
    vid = video.get("id") or ""
    title = video.get("title") or ""
    is_short = bool(video.get("is_short"))
    an = analytics or {}
    impressions = an.get("impressions")
    ctr = an.get("ctr")
    try:
        impressions_n = int(float(impressions)) if impressions is not None else None
    except (TypeError, ValueError):
        impressions_n = None
    try:
        ctr_n = float(ctr) if ctr is not None else None
    except (TypeError, ValueError):
        ctr_n = None

    title_suggest = suggest_title_hook(channel_id, title, is_short=is_short) if channel_id else ""

    base = {
        "video_id": vid,
        "title": title,
        "short_title": _short_title(title),
        "url": video.get("url") or (f"https://youtu.be/{vid}" if vid else ""),
        # Studio: /edit = details; /analytics = Insights (tab deep-links often 404)
        "studio": f"https://studio.youtube.com/video/{vid}/edit" if vid else "",
        "analytics_studio": (
            f"https://studio.youtube.com/video/{vid}/analytics" if vid else ""
        ),
        "is_short": is_short,
        "views": views,
        "age_days": round(age, 1),
        "impressions": impressions_n,
        "ctr": ctr_n,
        "title_suggest": title_suggest,
        "action": "apply_title_hook" if title_suggest else "studio_packaging",
    }
    issues: list[dict[str, Any]] = []

    # 1) zero views after a couple days
    if views == 0 and age >= MIN_AGE_ZERO_VIEWS_DAYS:
        if impressions_n is not None and impressions_n == 0:
            msg = "공개 후 노출(impressions)이 0이에요 — 추천·검색에 거의 안 나가요"
            tip = "제목 훅을 적용해 보고, 썸네일·Shorts 초반도 Studio에서 손보세요"
            code = "no_impressions"
        elif impressions_n is not None and impressions_n > 0 and (ctr_n is not None and ctr_n < LOW_CTR):
            msg = f"노출은 있는데 클릭이 약해요 (CTR {(ctr_n * 100):.1f}%)"
            tip = "제목 훅 적용으로 CTR을 올려 보세요 (썸네일은 Studio)"
            code = "low_ctr_zero_views"
        else:
            msg = f"공개 {int(age)}일째 · 조회 0"
            tip = "제목 훅을 적용해 보세요 (곡명 유지 · 분위기 태그만)"
            code = "zero_views"
        issues.append({
            **base,
            "code": code,
            "severity": "warn",
            "message": msg,
            "tip": tip,
        })
        return issues  # one primary issue is enough

    # 2) impressions with low CTR (has some views)
    if (
        impressions_n is not None
        and impressions_n >= MIN_IMPRESSIONS_FOR_CTR
        and ctr_n is not None
        and ctr_n < LOW_CTR
    ):
        issues.append({
            **base,
            "code": "low_ctr",
            "severity": "warn",
            "message": f"CTR 약함 {(ctr_n * 100):.1f}% · 노출 {impressions_n:,}",
            "tip": "제목 훅 적용 · 썸네일은 Studio",
        })

    # 3) stalled: live a while, still tiny views
    if views > 0 and views < STALLED_VIEW_CAP and age >= MIN_AGE_STALLED_DAYS:
        issues.append({
            **base,
            "code": "stalled",
            "severity": "info",
            "message": f"공개 {int(age)}일 · 조회 {views} (정체)",
            "tip": "제목 훅 적용 후 Shorts↔본편 링크도 점검",
        })

    return issues


def audit_channel_performance(
    channel_id: str,
    videos: list[dict[str, Any]],
    *,
    analytics_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Summarize weak performers among recent live videos."""
    now = datetime.now(timezone.utc)
    live = [v for v in videos if _is_public_live(v, now=now)]
    analytics_by_id = analytics_by_id or {}
    issues: list[dict[str, Any]] = []
    for v in live:
        issues.extend(
            audit_video_performance(
                v,
                channel_id=channel_id,
                analytics=analytics_by_id.get(v.get("id") or ""),
                now=now,
            )
        )

    rank = {"warn": 0, "info": 1}
    issues.sort(
        key=lambda x: (
            rank.get(x.get("severity") or "info", 9),
            -(x.get("impressions") or 0),
            x.get("views") or 0,
            -(x.get("age_days") or 0),
        )
    )

    by_code: dict[str, int] = {}
    for it in issues:
        by_code[it["code"]] = by_code.get(it["code"], 0) + 1

    zero = sum(1 for v in live if int(v.get("views") or 0) == 0)
    hookable = sum(1 for it in issues if it.get("title_suggest"))
    return {
        "ok": True,
        "checked": len(live),
        "zero_views": zero,
        "issue_count": len(issues),
        "hookable": hookable,
        "by_code": by_code,
        "issues": issues[:30],
        "note": "조회·노출 신호 · 제목 훅=곡명 유지+분위기 태그 · 썸네일은 Studio",
    }
