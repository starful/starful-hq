"""YouTube metadata SEO audit for music channels.

Checks existing video title/description/tags — suggests edits only
(no remake / re-upload). Rules follow starful upload conventions.
"""

from __future__ import annotations

import re
from typing import Any

# channel_id → title suffix used in uploads ("곡명 | X")
TITLE_CHANNEL = {
    "absorb": "Absorb",
    "teion": "低音の部屋",
    "glowroom": "GlowRoom",
    "donghwa": "동화놀이터",
}

CHANNEL_HANDLE = {
    "absorb": "absorb_hiphop",
    "teion": "teion_heya",
    "glowroom": "glowroom-d9s",
    "donghwa": "donghwa_yard",
}

DEFAULT_TAGS = {
    "absorb": ["lofi", "hip hop", "chill beats", "Absorb", "study music"],
    "teion": ["lofi", "低音", "chill", "TEION", "勉強用BGM"],
    "glowroom": ["ambient", "chill", "GlowRoom", "relaxing music"],
    "donghwa": ["동화", "자장가", "키즈", "동화놀이터", "수면음악"],
}

_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/))[\w\-]+",
    re.I,
)
_GENERIC_TITLE = re.compile(
    r"^(사랑|이별|행복|꿈|밤|희망|마음|너|나|오늘|내일|Alone|Love|Dream|Hope)$",
    re.I,
)


def _song_core(title: str) -> str:
    t = title or ""
    t = re.sub(r"\s*#Shorts\b", "", t, flags=re.I)
    t = re.split(r"\s*[|｜]\s*", t)[0]
    return t.strip()


def _find_full_for_short(short: dict[str, Any], videos: list[dict[str, Any]]) -> dict[str, Any] | None:
    core = _song_core(short.get("title") or "").lower()
    if not core:
        return None
    for v in videos:
        if v.get("is_short") or v.get("id") == short.get("id"):
            continue
        if _song_core(v.get("title") or "").lower() == core:
            return v
    # partial: short title starts with full core
    for v in videos:
        if v.get("is_short") or v.get("id") == short.get("id"):
            continue
        fc = _song_core(v.get("title") or "").lower()
        if fc and (fc in core or core in fc):
            return v
    return None


def audit_video(
    channel_id: str,
    video: dict[str, Any],
    *,
    all_videos: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return list of SEO issues for one video (empty = OK)."""
    issues: list[dict[str, Any]] = []
    title = video.get("title") or ""
    desc = video.get("description") or ""
    tags = video.get("tags") or []
    is_short = bool(video.get("is_short"))
    vid = video.get("id") or ""
    url = video.get("url") or (f"https://youtu.be/{vid}" if vid else "")
    studio = f"https://studio.youtube.com/video/{vid}/edit" if vid else ""
    ch_label = TITLE_CHANNEL.get(channel_id) or channel_id
    privacy = video.get("privacy") or ""

    if privacy == "private" and not video.get("publish_at"):
        return issues  # skip pure private drafts

    base = {
        "video_id": vid,
        "title": title,
        "url": url,
        "studio": studio,
        "is_short": is_short,
        "views": int(video.get("views") or 0),
    }

    # 1) title should include "| 채널명"
    if ch_label and f"| {ch_label}" not in title and f"|{ch_label}" not in title:
        # TEION sometimes only Japanese channel name
        alt_ok = channel_id == "teion" and ("低音" in title or "TEION" in title.upper())
        if not alt_ok:
            core = _song_core(title) or title
            suggest = f"{core} | {ch_label}" + (" #Shorts" if is_short and "#Shorts" not in core else "")
            if is_short and "#Shorts" not in suggest:
                suggest = suggest.rstrip() + " #Shorts"
            issues.append({
                **base,
                "code": "title_channel",
                "severity": "warn",
                "message": f"제목에 채널명 「| {ch_label}」가 없어요",
                "suggest": suggest,
                "field": "title",
            })

    # 2) Shorts title needs #Shorts
    if is_short and "#shorts" not in title.lower():
        issues.append({
            **base,
            "code": "title_shorts_tag",
            "severity": "warn",
            "message": "Shorts 제목에 #Shorts가 없어요",
            "suggest": (title.rstrip() + " #Shorts").strip(),
            "field": "title",
        })

    # 3) description length
    if len(desc.strip()) < 60:
        issues.append({
            **base,
            "code": "desc_short",
            "severity": "info",
            "message": "설명이 너무 짧아요 (훅·채널 링크를 넣으면 좋아요)",
            "suggest": "",
            "field": "description",
        })

    # 4) Shorts should link to full track
    if is_short:
        has_url = bool(_URL_RE.search(desc))
        has_cta = "full track" in desc.lower() or "본편" in desc or "フル" in desc
        if not has_url:
            full = _find_full_for_short(video, all_videos or [])
            full_url = (full or {}).get("url") or ""
            suggest = ""
            if full_url:
                suggest = (
                    f"{desc.rstrip()}\n\n▶ Full track\n{full_url}\n" if desc.strip()
                    else f"▶ Full track\n{full_url}\n"
                )
            issues.append({
                **base,
                "code": "short_no_full_link",
                "severity": "warn",
                "message": "Shorts 설명에 본편(Full) 링크가 없어요",
                "suggest": suggest,
                "field": "description",
                "pair_full_id": (full or {}).get("id") or "",
            })
        elif not has_cta:
            issues.append({
                **base,
                "code": "short_no_full_cta",
                "severity": "info",
                "message": "링크는 있는데 Full track / 본편 CTA 문구가 약해요",
                "suggest": "",
                "field": "description",
            })

    # 5) channel URL in description (non-donghwa EN/JA multi ok; all should have channel)
    handle = CHANNEL_HANDLE.get(channel_id, "")
    ch_url = f"https://www.youtube.com/@{handle}" if handle else ""
    if handle and handle not in desc and "youtube.com/@" not in desc.lower():
        suggest_desc = (
            f"{desc.rstrip()}\n\n{ch_url}\n" if desc.strip() else f"{ch_url}\n"
        )
        issues.append({
            **base,
            "code": "desc_no_channel",
            "severity": "info",
            "message": "설명에 채널 URL이 없어요",
            "suggest": suggest_desc,
            "field": "description",
        })

    # 6) tags empty
    if not tags:
        defaults = DEFAULT_TAGS.get(channel_id) or []
        issues.append({
            **base,
            "code": "no_tags",
            "severity": "info",
            "message": "태그가 비어 있어요",
            "suggest": ", ".join(defaults),
            "suggest_tags": defaults,
            "field": "tags",
        })

    # 7) overly generic song core
    core = _song_core(title)
    if core and _GENERIC_TITLE.match(core):
        issues.append({
            **base,
            "code": "generic_title",
            "severity": "info",
            "message": "곡명이 너무 일반적인 한 단어예요 (검색·차별화에 불리)",
            "suggest": "",
            "field": "title",
        })

    # 8) display title contains starful (channel branding rule)
    if re.search(r"\bstarful\b", title, re.I):
        issues.append({
            **base,
            "code": "title_starful",
            "severity": "warn",
            "message": "제목에 starful이 있어요 (표시는 채널명만)",
            "suggest": re.sub(r"\s*[|｜]\s*starful\b", f" | {ch_label}", title, flags=re.I)
            if ch_label else title,
            "field": "title",
        })

    return issues


def audit_channel(channel_id: str, videos: list[dict[str, Any]]) -> dict[str, Any]:
    """Audit a channel's recent videos. Returns summary + issue list."""
    public = [v for v in videos if (v.get("privacy") or "") in ("public", "unlisted") or v.get("publish_at")]
    issues: list[dict[str, Any]] = []
    for v in public:
        issues.extend(audit_video(channel_id, v, all_videos=videos))

    # severity order
    rank = {"warn": 0, "info": 1}
    issues.sort(key=lambda x: (rank.get(x.get("severity") or "info", 9), -(x.get("views") or 0)))

    by_code: dict[str, int] = {}
    for it in issues:
        by_code[it["code"]] = by_code.get(it["code"], 0) + 1

    return {
        "ok": True,
        "checked": len(public),
        "issue_count": len(issues),
        "by_code": by_code,
        "issues": issues[:40],
        "note": "메타(제목·설명·태그) 수정 제안 · 음원/영상 재생성 없음",
    }


def compose_patch(
    channel_id: str,
    video: dict[str, Any],
    *,
    all_videos: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Merge auto-fixable SEO issues into one snippet patch (or None)."""
    issues = audit_video(channel_id, video, all_videos=all_videos)
    if not issues:
        return None

    title = video.get("title") or ""
    desc = video.get("description") or ""
    tags = list(video.get("tags") or [])
    is_short = bool(video.get("is_short"))
    ch_label = TITLE_CHANNEL.get(channel_id) or channel_id
    handle = CHANNEL_HANDLE.get(channel_id, "")
    codes = {it["code"] for it in issues}

    new_title = title
    if "title_starful" in codes:
        new_title = re.sub(
            r"\s*[|｜]\s*starful\b",
            f" | {ch_label}",
            new_title,
            flags=re.I,
        )
    if "title_channel" in codes:
        core = _song_core(new_title) or new_title
        new_title = f"{core} | {ch_label}"
        if is_short and "#Shorts" not in new_title:
            new_title = new_title.rstrip() + " #Shorts"
    if "title_shorts_tag" in codes and "#shorts" not in new_title.lower():
        new_title = (new_title.rstrip() + " #Shorts").strip()

    new_desc = desc
    if "short_no_full_link" in codes:
        full = _find_full_for_short(video, all_videos or [])
        full_url = (full or {}).get("url") or ""
        if full_url and not _URL_RE.search(new_desc):
            new_desc = (
                f"{new_desc.rstrip()}\n\n▶ Full track\n{full_url}\n"
                if new_desc.strip()
                else f"▶ Full track\n{full_url}\n"
            )
    if "desc_no_channel" in codes and handle:
        ch_url = f"https://www.youtube.com/@{handle}"
        if handle not in new_desc and "youtube.com/@" not in new_desc.lower():
            new_desc = (
                f"{new_desc.rstrip()}\n\n{ch_url}\n"
                if new_desc.strip()
                else f"{ch_url}\n"
            )

    new_tags = tags
    if "no_tags" in codes and not new_tags:
        new_tags = list(DEFAULT_TAGS.get(channel_id) or [])

    patch: dict[str, Any] = {"video_id": video.get("id") or ""}
    if new_title != title:
        patch["title"] = new_title[:100]
    if new_desc != desc:
        patch["description"] = new_desc
    if new_tags != tags and new_tags:
        patch["tags"] = new_tags

    if len(patch) <= 1:  # only video_id
        return None
    patch["codes"] = sorted(codes & {
        "title_starful",
        "title_channel",
        "title_shorts_tag",
        "short_no_full_link",
        "desc_no_channel",
        "no_tags",
    })
    return patch
