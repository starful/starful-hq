"""Fetch Absorb / TEION / GlowRoom / 동화놀이터 channel status for the B1 music room.

Uses the music project's OAuth tokens (upload scopes). Analytics needs
yt-analytics.readonly — when missing, analytics block reports need_scope.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.paths import DATA

KST = timezone(timedelta(hours=9))
CACHE_PATH = DATA / "music_status_cache.json"
CACHE_TTL_SEC = 300

# Music Drive folder (override with MUSIC_ROOT)
_DEFAULT_MUSIC = Path(
    "/Users/starful/Library/CloudStorage/GoogleDrive-starful0418@gmail.com/내 드라이브/음악"
)
MUSIC_ROOT = Path(os.environ.get("MUSIC_ROOT", str(_DEFAULT_MUSIC)))
YT_DIR = MUSIC_ROOT / "!youtube"

CHANNELS: list[dict[str, str]] = [
    {
        "id": "absorb",
        "name": "Absorb",
        "handle": "@absorb_hiphop",
        "token": "youtube-oauth-token-starful_music.json",
        "studio": "https://studio.youtube.com/channel/UC",  # filled after fetch
        "url": "https://www.youtube.com/@absorb_hiphop",
        "rhythm": "Shorts 목 17:00 · 본편 토 15:00",
    },
    {
        "id": "teion",
        "name": "TEION",
        "handle": "@teion_heya",
        "token": "youtube-oauth-token-teion.json",
        "url": "https://www.youtube.com/@teion_heya",
        "rhythm": "Shorts 목 17:00 · 본편 토 15:00",
    },
    {
        "id": "glowroom",
        "name": "GlowRoom",
        "handle": "@glowroom-d9s",
        "token": "youtube-oauth-token-quiet.json",
        "url": "https://www.youtube.com/@glowroom-d9s",
        "rhythm": "Shorts 목 17:00 · 본편 토 15:00",
    },
    {
        "id": "donghwa",
        "name": "동화놀이터",
        "handle": "@donghwa_yard",
        "token": "youtube-oauth-token-donghwa.json",
        "url": "https://www.youtube.com/@donghwa_yard",
        "rhythm": "Shorts 월 17:00 · 본편 수 15:00",
    },
]

_LOCAL_SCHEDULE_FILES = [
    YT_DIR / "glowroom_upload_batch_1030.txt",
    YT_DIR / "glowroom_upload_6_result.txt",
    MUSIC_ROOT / "Absorb" / "놀이터" / "예약_업로드_결과_동화놀이터.txt",
]

_SCHEDULE_LINE = re.compile(
    r"(?P<title>.+?)\s*(?:→|->)\s*https?://youtu\.be/(?P<video>[A-Za-z0-9_-]{6,})"
)
_DATE_LINE = re.compile(
    r"(?P<kind>Shorts|본편|Full)\s+"
    r"(?P<when>20\d{2}-\d{2}-\d{2}\s+\d{2}:\d{2})(?:\s+KST)?"
    r"(?:\s*[→\-]\s*https?://youtu\.be/(?P<video>[A-Za-z0-9_-]{6,}))?"
)


def list_channels() -> list[dict[str, str]]:
    return [
        {"id": c["id"], "name": c["name"], "handle": c["handle"], "url": c["url"], "rhythm": c["rhythm"]}
        for c in CHANNELS
    ]


def _channel(cid: str) -> dict[str, str] | None:
    for c in CHANNELS:
        if c["id"] == cid:
            return c
    return None


def _load_cache() -> dict[str, Any]:
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_cache(data: dict[str, Any]) -> None:
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _creds(token_name: str):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    path = YT_DIR / token_name
    if not path.is_file():
        raise FileNotFoundError(f"token missing: {token_name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    scopes = data.get("scopes") or [
        "https://www.googleapis.com/auth/youtube",
        "https://www.googleapis.com/auth/youtube.upload",
    ]
    c = Credentials.from_authorized_user_info(data, scopes)
    if c.expired and c.refresh_token:
        c.refresh(Request())
        path.write_text(c.to_json(), encoding="utf-8")
    return c


def _yt(creds):
    from googleapiclient.discovery import build

    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _analytics(creds):
    from googleapiclient.discovery import build

    return build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)


def _has_analytics_scope(creds) -> bool:
    scopes = set(creds.scopes or [])
    return "https://www.googleapis.com/auth/yt-analytics.readonly" in scopes or (
        "https://www.googleapis.com/auth/yt-analytics-monetary.readonly" in scopes
    )


def _parse_local_schedule(channel_id: str) -> list[dict[str, Any]]:
    """Best-effort upcoming rows from known upload result text files."""
    rows: list[dict[str, Any]] = []
    now = datetime.now(KST)
    files = list(_LOCAL_SCHEDULE_FILES)
    # Absorb folder descriptions don't carry dates; TEION descriptions neither.
    # Donghwa + GlowRoom batch files do.
    if channel_id == "donghwa":
        files = [MUSIC_ROOT / "Absorb" / "놀이터" / "예약_업로드_결과_동화놀이터.txt"]
    elif channel_id == "glowroom":
        files = [YT_DIR / "glowroom_upload_batch_1030.txt", YT_DIR / "glowroom_upload_6_result.txt"]
    else:
        return []

    current_title = ""
    for path in files:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith("## "):
                current_title = line[3:].strip()
                # strip trailing notes
                current_title = re.split(r"\s+[—\-–(]", current_title)[0].strip()
                continue
            # table rows: | 心の街 | 2026-11-26 17:00 https://youtu.be/… | …
            if "|" in line and "http" in line and channel_id == "glowroom":
                parts = [p.strip() for p in line.strip("|").split("|")]
                if len(parts) >= 3 and parts[0] and "곡" not in parts[0] and "----" not in parts[0]:
                    title = parts[0]
                    for kind, cell in (("Shorts", parts[1]), ("본편", parts[2])):
                        m = re.search(
                            r"(20\d{2}-\d{2}-\d{2}\s+\d{2}:\d{2}).*?youtu\.be/([A-Za-z0-9_-]+)",
                            cell,
                        )
                        if not m:
                            continue
                        when = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=KST)
                        if when >= now - timedelta(hours=6):
                            rows.append({
                                "title": title,
                                "kind": kind,
                                "when": when.strftime("%Y-%m-%d %H:%M"),
                                "video_id": m.group(2),
                                "url": f"https://youtu.be/{m.group(2)}",
                                "source": "local",
                            })
                continue
            m = _DATE_LINE.search(line)
            if m and current_title:
                when = datetime.strptime(m.group("when"), "%Y-%m-%d %H:%M").replace(tzinfo=KST)
                if when >= now - timedelta(hours=6):
                    vid = m.group("video") or ""
                    rows.append({
                        "title": current_title,
                        "kind": "Shorts" if m.group("kind") in ("Shorts",) else "본편",
                        "when": when.strftime("%Y-%m-%d %H:%M"),
                        "video_id": vid,
                        "url": f"https://youtu.be/{vid}" if vid else "",
                        "source": "local",
                    })
    rows.sort(key=lambda r: r["when"])
    return rows[:24]


def _fetch_live(ch: dict[str, str]) -> dict[str, Any]:
    creds = _creds(ch["token"])
    yt = _yt(creds)
    mine = yt.channels().list(part="snippet,statistics,contentDetails", mine=True).execute()
    items = mine.get("items") or []
    if not items:
        raise RuntimeError("no channel for this token")
    info = items[0]
    cid = info["id"]
    sn = info.get("snippet") or {}
    st = info.get("statistics") or {}
    uploads = ((info.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads") or ""

    recent: list[dict[str, Any]] = []
    upcoming: list[dict[str, Any]] = []
    if uploads:
        pl = yt.playlistItems().list(
            part="snippet,contentDetails", playlistId=uploads, maxResults=30
        ).execute()
        ids = [it["contentDetails"]["videoId"] for it in (pl.get("items") or []) if it.get("contentDetails")]
        if ids:
            vids = yt.videos().list(
                part="snippet,statistics,status,contentDetails", id=",".join(ids)
            ).execute()
            now = datetime.now(timezone.utc)
            for v in vids.get("items") or []:
                vs = v.get("snippet") or {}
                vst = v.get("statistics") or {}
                status = v.get("status") or {}
                title = vs.get("title") or ""
                published = vs.get("publishedAt") or ""
                publish_at = status.get("publishAt") or ""
                privacy = status.get("privacyStatus") or ""
                views = int(vst.get("viewCount") or 0)
                is_short = (
                    "#shorts" in title.lower()
                    or " #Shorts" in title
                    or title.rstrip().endswith(" Short")
                )
                row = {
                    "id": v["id"],
                    "title": title,
                    "description": vs.get("description") or "",
                    "tags": list(vs.get("tags") or []),
                    "snippet": dict(vs),
                    "views": views,
                    "privacy": privacy,
                    "published_at": published,
                    "publish_at": publish_at,
                    "is_short": is_short,
                    "url": f"https://youtu.be/{v['id']}",
                }
                recent.append(row)
                if publish_at:
                    try:
                        when = datetime.fromisoformat(publish_at.replace("Z", "+00:00"))
                    except ValueError:
                        when = None
                    if when and when > now:
                        upcoming.append({
                            "title": title,
                            "kind": "Shorts" if is_short else "본편",
                            "when": when.astimezone(KST).strftime("%Y-%m-%d %H:%M"),
                            "video_id": v["id"],
                            "url": f"https://youtu.be/{v['id']}",
                            "source": "api",
                        })

    upcoming.sort(key=lambda r: r["when"])
    local = _parse_local_schedule(ch["id"])
    # merge: prefer API rows, fill gaps from local
    seen = {(r["video_id"], r["kind"]) for r in upcoming if r.get("video_id")}
    for r in local:
        key = (r.get("video_id") or r["title"], r["kind"])
        if key in seen:
            continue
        upcoming.append(r)
        seen.add(key)
    upcoming.sort(key=lambda r: r["when"])

    analytics: dict[str, Any]
    if _has_analytics_scope(creds):
        try:
            analytics = _fetch_analytics(creds, cid)
        except Exception as exc:  # noqa: BLE001
            analytics = {"ok": False, "error": str(exc)[:240]}
    else:
        analytics = {
            "ok": False,
            "need_scope": True,
            "message": "Studio 통계 권한 없음 · 업로드 토큰만 연결됨",
        }

    created = (sn.get("publishedAt") or "")[:10]
    from app.music import performance as music_perf
    from app.music import seo as music_seo

    seo = music_seo.audit_channel(ch["id"], recent)
    video_an: dict[str, dict[str, Any]] = {}
    if analytics.get("ok") and recent:
        try:
            video_an = _fetch_video_analytics(
                creds, cid, [r["id"] for r in recent if r.get("id")]
            )
        except Exception:  # noqa: BLE001
            video_an = {}
    performance = music_perf.audit_channel_performance(
        ch["id"], recent, analytics_by_id=video_an
    )
    # trim descriptions/snippets from recent payload (seo carries suggestions; full rows stay in cache)
    recent_out = [
        {k: v for k, v in row.items() if k not in ("description", "tags", "snippet")}
        for row in recent[:12]
    ]
    return {
        "ok": True,
        "id": ch["id"],
        "name": ch["name"],
        "handle": ch["handle"],
        "url": ch["url"],
        "rhythm": ch["rhythm"],
        "channel_id": cid,
        "title": sn.get("title") or ch["name"],
        "created": created,
        "studio": f"https://studio.youtube.com/channel/{cid}",
        "stats": {
            "subs": int(st.get("subscriberCount") or 0),
            "views": int(st.get("viewCount") or 0),
            "videos": int(st.get("videoCount") or 0),
            "hidden_subs": bool(st.get("hiddenSubscriberCount")),
        },
        "recent": recent_out,
        "upcoming": upcoming[:16],
        "analytics": analytics,
        "seo": seo,
        "performance": performance,
        "fetched_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "token_ok": True,
        "_videos": recent,
        "_video_an": video_an,
    }


def _fetch_analytics(creds, channel_id: str) -> dict[str, Any]:
    end = date.today()
    start = end - timedelta(days=28)
    ya = _analytics(creds)
    resp = ya.reports().query(
        ids=f"channel=={channel_id}",
        startDate=start.isoformat(),
        endDate=end.isoformat(),
        metrics="views,estimatedMinutesWatched,averageViewDuration,subscribersGained,subscribersLost",
        dimensions="day",
        sort="day",
    ).execute()
    headers = [h["name"] for h in (resp.get("columnHeaders") or [])]
    days = []
    totals = {h: 0.0 for h in headers if h != "day"}
    for row in resp.get("rows") or []:
        item = dict(zip(headers, row))
        days.append(item)
        for k, v in item.items():
            if k == "day":
                continue
            try:
                totals[k] = totals.get(k, 0) + float(v)
            except (TypeError, ValueError):
                pass
    # impressions / CTR often need a separate query and aren't always available
    impressions = None
    ctr = None
    try:
        imp = ya.reports().query(
            ids=f"channel=={channel_id}",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics="impressions,impressionClickThroughRate",
        ).execute()
        ih = [h["name"] for h in (imp.get("columnHeaders") or [])]
        irows = imp.get("rows") or []
        if irows:
            imap = dict(zip(ih, irows[0]))
            impressions = imap.get("impressions")
            ctr = imap.get("impressionClickThroughRate")
    except Exception:  # noqa: BLE001
        pass
    return {
        "ok": True,
        "range": {"start": start.isoformat(), "end": end.isoformat()},
        "totals": {
            "views": int(totals.get("views") or 0),
            "watch_minutes": round(totals.get("estimatedMinutesWatched") or 0),
            "avg_view_duration_sec": round(totals.get("averageViewDuration") or 0),
            "subs_gained": int(totals.get("subscribersGained") or 0),
            "subs_lost": int(totals.get("subscribersLost") or 0),
            "impressions": impressions,
            "ctr": ctr,
        },
        "days": days[-14:],
    }


def _fetch_video_analytics(
    creds, channel_id: str, video_ids: list[str]
) -> dict[str, dict[str, Any]]:
    """Per-video impressions / CTR / views for the last 28 days (id → metrics)."""
    ids = [v for v in video_ids if v][:30]
    if not ids:
        return {}
    end = date.today()
    start = end - timedelta(days=28)
    ya = _analytics(creds)
    out: dict[str, dict[str, Any]] = {}

    # views / watch time by video
    try:
        resp = ya.reports().query(
            ids=f"channel=={channel_id}",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics="views,estimatedMinutesWatched,averageViewDuration",
            dimensions="video",
            filters=f"video=={','.join(ids)}",
            maxResults=30,
            sort="-views",
        ).execute()
        headers = [h["name"] for h in (resp.get("columnHeaders") or [])]
        for row in resp.get("rows") or []:
            item = dict(zip(headers, row))
            vid = str(item.get("video") or "")
            if not vid:
                continue
            out.setdefault(vid, {})
            out[vid]["views"] = int(float(item.get("views") or 0))
            out[vid]["watch_minutes"] = float(item.get("estimatedMinutesWatched") or 0)
            out[vid]["avg_view_duration_sec"] = float(item.get("averageViewDuration") or 0)
    except Exception:  # noqa: BLE001
        pass

    # impressions / CTR by video (may fail on some tokens / regions)
    try:
        imp = ya.reports().query(
            ids=f"channel=={channel_id}",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics="impressions,impressionClickThroughRate",
            dimensions="video",
            filters=f"video=={','.join(ids)}",
            maxResults=30,
            sort="-impressions",
        ).execute()
        ih = [h["name"] for h in (imp.get("columnHeaders") or [])]
        for row in imp.get("rows") or []:
            item = dict(zip(ih, row))
            vid = str(item.get("video") or "")
            if not vid:
                continue
            out.setdefault(vid, {})
            try:
                out[vid]["impressions"] = int(float(item.get("impressions") or 0))
            except (TypeError, ValueError):
                out[vid]["impressions"] = None
            try:
                out[vid]["ctr"] = float(item.get("impressionClickThroughRate") or 0)
            except (TypeError, ValueError):
                out[vid]["ctr"] = None
    except Exception:  # noqa: BLE001
        pass

    return out


def channel_status(channel_id: str, *, force: bool = False) -> dict[str, Any]:
    ch = _channel(channel_id)
    if not ch:
        return {"ok": False, "error": f"unknown channel: {channel_id}"}

    cache = _load_cache()
    hit = (cache.get("channels") or {}).get(channel_id)
    if hit and not force:
        cached_data = hit.get("data")
        if isinstance(cached_data, dict) and cached_data.get("ok"):
            return cached_data
        if (time.time() - float(hit.get("_ts") or 0)) < CACHE_TTL_SEC:
            return cached_data

    videos: list[dict[str, Any]] = []
    video_an: dict[str, dict[str, Any]] = {}
    try:
        raw = _fetch_live(ch)
        videos = raw.pop("_videos", []) if isinstance(raw, dict) else []
        video_an = raw.pop("_video_an", {}) if isinstance(raw, dict) else {}
        data = raw
    except FileNotFoundError as exc:
        data = {
            "ok": False,
            "id": ch["id"],
            "name": ch["name"],
            "handle": ch["handle"],
            "url": ch["url"],
            "rhythm": ch["rhythm"],
            "error": str(exc),
            "upcoming": _parse_local_schedule(ch["id"]),
            "token_ok": False,
        }
    except Exception as exc:  # noqa: BLE001
        data = {
            "ok": False,
            "id": ch["id"],
            "name": ch["name"],
            "handle": ch["handle"],
            "url": ch["url"],
            "rhythm": ch["rhythm"],
            "error": str(exc)[:300],
            "upcoming": _parse_local_schedule(ch["id"]),
            "token_ok": False,
        }

    entry: dict[str, Any] = {"_ts": time.time(), "data": data}
    if videos:
        entry["videos"] = videos
    if video_an:
        entry["video_an"] = video_an
    cache.setdefault("channels", {})[channel_id] = entry
    _save_cache(cache)
    return data


def _bust_channel_cache(channel_id: str) -> None:
    cache = _load_cache()
    if channel_id in (cache.get("channels") or {}):
        del cache["channels"][channel_id]
        _save_cache(cache)


def _cached_videos(channel_id: str) -> list[dict[str, Any]]:
    """Return cached recent videos (with snippet) for a channel; fetch once if not yet cached."""
    cache = _load_cache()
    hit = (cache.get("channels") or {}).get(channel_id)
    if hit and isinstance(hit.get("videos"), list) and hit["videos"]:
        return hit["videos"]
    channel_status(channel_id, force=True)
    cache = _load_cache()
    hit = (cache.get("channels") or {}).get(channel_id)
    if hit and isinstance(hit.get("videos"), list):
        return hit["videos"]
    return []


def _update_cache_after_edit(
    channel_id: str,
    patched_snippets: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Apply snippet edits directly into the local cache and re-audit SEO/performance without API calls."""
    if not patched_snippets:
        return None
    cache = _load_cache()
    hit = (cache.get("channels") or {}).get(channel_id)
    if not hit or not isinstance(hit.get("data"), dict):
        return None
    data = hit["data"]
    videos = hit.get("videos") if isinstance(hit.get("videos"), list) else []
    video_an = hit.get("video_an") if isinstance(hit.get("video_an"), dict) else {}

    for row in videos:
        sn = patched_snippets.get(row.get("id") or "")
        if not sn:
            continue
        row["title"] = sn.get("title") or row.get("title") or ""
        row["description"] = sn.get("description") if sn.get("description") is not None else row.get("description", "")
        if "tags" in sn:
            row["tags"] = list(sn.get("tags") or [])
        row["snippet"] = dict(sn)

    for row in data.get("recent") or []:
        sn = patched_snippets.get(row.get("id") or "")
        if sn and sn.get("title") is not None:
            row["title"] = sn["title"]

    if videos:
        from app.music import performance as music_perf
        from app.music import seo as music_seo

        data["seo"] = music_seo.audit_channel(channel_id, videos)
        data["performance"] = music_perf.audit_channel_performance(
            channel_id, videos, analytics_by_id=video_an
        )

    hit["data"] = data
    hit["videos"] = videos
    _save_cache(cache)
    return data


_APPLY_LOCKS: dict[str, threading.RLock] = {}
_APPLY_LOCKS_GUARD = threading.Lock()


def _apply_lock(channel_id: str) -> threading.RLock:
    """One edit batch per channel at a time (double clicks / two buttons = YouTube 409 conflicts)."""
    with _APPLY_LOCKS_GUARD:
        return _APPLY_LOCKS.setdefault(channel_id, threading.RLock())


def _is_conflict(exc: BaseException) -> bool:
    resp = getattr(exc, "resp", None)
    try:
        return int(getattr(resp, "status", 0) or 0) == 409
    except (TypeError, ValueError):
        return False


def _err_text(exc: BaseException) -> str:
    if _is_conflict(exc):
        return "YouTube가 같은 영상을 동시에 바꾸고 있어요. 잠시 뒤 다시 눌러 주세요."
    return str(exc)[:200] or exc.__class__.__name__


def _update_video(yt: Any, body: dict[str, Any]) -> None:
    """videos.update; one short retry on 409 'conflicting update'."""
    try:
        yt.videos().update(part="snippet", body=body).execute()
    except Exception as exc:  # noqa: BLE001
        if not _is_conflict(exc):
            raise
        time.sleep(1.5)
        yt.videos().update(part="snippet", body=body).execute()


def _apply_seo_fix(
    channel_id: str,
    video_id: str,
    *,
    title: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
    _yt_client: Any = None,
    _cached_row: dict[str, Any] | None = None,
    _defer_cache: bool = False,
) -> dict[str, Any]:
    """Patch video snippet metadata only (title / description / tags). No re-upload."""
    ch = _channel(channel_id)
    if not ch:
        return {"ok": False, "error": f"unknown channel: {channel_id}"}
    if not video_id or not re.match(r"^[\w-]{6,}$", video_id):
        return {"ok": False, "error": "bad video_id"}
    if title is None and description is None and tags is None:
        return {"ok": False, "error": "nothing to update"}

    yt = _yt_client
    if yt is None:
        creds = _creds(ch["token"])
        yt = _yt(creds)

    row = _cached_row
    if row is None:
        row = next((r for r in _cached_videos(channel_id) if r.get("id") == video_id), None)

    sn = dict(row["snippet"]) if (row and isinstance(row.get("snippet"), dict) and row["snippet"].get("categoryId")) else None
    if sn is None:
        cur = yt.videos().list(part="snippet", id=video_id).execute()
        items = cur.get("items") or []
        if not items:
            return {"ok": False, "error": "video not found for this token"}
        sn = dict(items[0].get("snippet") or {})
    if title is not None:
        sn["title"] = title.strip()[:100]
    if description is not None:
        sn["description"] = description
    if tags is not None:
        sn["tags"] = [t.strip() for t in tags if t and t.strip()][:500]

    body = {"id": video_id, "snippet": sn}
    _update_video(yt, body)
    updated_channel = None if _defer_cache else _update_cache_after_edit(channel_id, {video_id: sn})

    out: dict[str, Any] = {
        "ok": True,
        "video_id": video_id,
        "title": sn.get("title"),
        "snippet": sn,
        "studio": f"https://studio.youtube.com/video/{video_id}/edit",
    }
    if updated_channel is not None:
        out["channel"] = updated_channel
    return out


def apply_seo_fix(channel_id: str, video_id: str, **kwargs: Any) -> dict[str, Any]:
    """Public entry: one video patch, serialized per channel."""
    with _apply_lock(channel_id):
        try:
            return _apply_seo_fix(channel_id, video_id, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "video_id": video_id, "error": _err_text(exc)}


def _video_rows_for_seo(ch: dict[str, str]) -> list[dict[str, Any]]:
    """Recent uploads with snippet fields needed for SEO compose."""
    creds = _creds(ch["token"])
    yt = _yt(creds)
    mine = yt.channels().list(part="contentDetails", mine=True).execute()
    items = mine.get("items") or []
    if not items:
        return []
    uploads = ((items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads") or ""
    if not uploads:
        return []
    pl = yt.playlistItems().list(
        part="contentDetails", playlistId=uploads, maxResults=30
    ).execute()
    ids = [it["contentDetails"]["videoId"] for it in (pl.get("items") or []) if it.get("contentDetails")]
    if not ids:
        return []
    vids = yt.videos().list(
        part="snippet,statistics,status", id=",".join(ids)
    ).execute()
    rows: list[dict[str, Any]] = []
    for v in vids.get("items") or []:
        vs = v.get("snippet") or {}
        status = v.get("status") or {}
        title = vs.get("title") or ""
        rows.append({
            "id": v["id"],
            "title": title,
            "description": vs.get("description") or "",
            "tags": list(vs.get("tags") or []),
            "views": int((v.get("statistics") or {}).get("viewCount") or 0),
            "privacy": status.get("privacyStatus") or "",
            "published_at": vs.get("publishedAt") or "",
            "publish_at": status.get("publishAt") or "",
            "is_short": (
                "#shorts" in title.lower()
                or " #Shorts" in title
                or title.rstrip().endswith(" Short")
            ),
            "url": f"https://youtu.be/{v['id']}",
        })
    return rows


def apply_title_hooks(channel_id: str, *, video_id: str | None = None) -> dict[str, Any]:
    with _apply_lock(channel_id):
        return _apply_title_hooks(channel_id, video_id=video_id)


def _apply_title_hooks(
    channel_id: str,
    *,
    video_id: str | None = None,
) -> dict[str, Any]:
    """Apply suggested title hooks for weak performers (one video or all)."""
    from app.music import performance as music_perf

    ch = _channel(channel_id)
    if not ch:
        return {"ok": False, "error": f"unknown channel: {channel_id}"}
    if video_id and not re.match(r"^[\w-]{6,}$", video_id):
        return {"ok": False, "error": "bad video_id"}

    try:
        rows = _cached_videos(channel_id)
    except FileNotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:300]}

    # re-audit to get current title_suggest list
    perf = music_perf.audit_channel_performance(channel_id, rows)
    targets = [
        it
        for it in (perf.get("issues") or [])
        if it.get("title_suggest")
        and (not video_id or it.get("video_id") == video_id)
    ]
    # one patch per video_id (first issue wins)
    seen: set[str] = set()
    patches: list[dict[str, str]] = []
    for it in targets:
        vid = it.get("video_id") or ""
        if not vid or vid in seen:
            continue
        seen.add(vid)
        patches.append({"video_id": vid, "title": it["title_suggest"]})

    if video_id and not patches:
        # still allow direct suggest for that video even if not flagged weak
        row = next((r for r in rows if r["id"] == video_id), None)
        if not row:
            return {"ok": False, "error": "video not in recent uploads"}
        sug = music_perf.suggest_title_hook(
            channel_id, row.get("title") or "", is_short=bool(row.get("is_short"))
        )
        if not sug:
            return {"ok": False, "error": "no title hook suggestion"}
        patches = [{"video_id": video_id, "title": sug}]

    row_by_id = {r["id"]: r for r in rows if r.get("id")}
    try:
        yt = _yt(_creds(ch["token"])) if patches else None
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "scope": "title_hooks", "applied": [], "applied_count": 0,
                "errors": [], "error": _err_text(exc)}
    applied: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    patched_snippets: dict[str, dict[str, Any]] = {}
    for p in patches:
        # one bad video must not stop the rest; successes still reach the cache below
        result = apply_seo_fix(
            channel_id,
            p["video_id"],
            title=p["title"],
            _yt_client=yt,
            _cached_row=row_by_id.get(p["video_id"]),
            _defer_cache=True,
        )
        if result.get("ok"):
            applied.append({
                "video_id": p["video_id"],
                "title": result.get("title"),
            })
            if isinstance(result.get("snippet"), dict):
                patched_snippets[p["video_id"]] = result["snippet"]
        else:
            errors.append({
                "video_id": p["video_id"],
                "error": result.get("error") or "fail",
            })

    updated_channel = _update_cache_after_edit(channel_id, patched_snippets)
    out: dict[str, Any] = {
        "ok": not errors,
        "scope": "title_hooks",
        "applied": applied,
        "applied_count": len(applied),
        "errors": errors,
    }
    if updated_channel is not None:
        out["channel"] = updated_channel
    return out


def apply_seo_scope(channel_id: str, *, video_id: str | None = None) -> dict[str, Any]:
    with _apply_lock(channel_id):
        return _apply_seo_scope(channel_id, video_id=video_id)


def _apply_seo_scope(
    channel_id: str,
    *,
    video_id: str | None = None,
) -> dict[str, Any]:
    """Apply all auto-fixable SEO patches for one video or the whole recent list."""
    from app.music import seo as music_seo

    ch = _channel(channel_id)
    if not ch:
        return {"ok": False, "error": f"unknown channel: {channel_id}"}
    if video_id and not re.match(r"^[\w-]{6,}$", video_id):
        return {"ok": False, "error": "bad video_id"}

    try:
        rows = _cached_videos(channel_id)
    except FileNotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:300]}

    targets = [r for r in rows if not video_id or r["id"] == video_id]
    if video_id and not targets:
        return {"ok": False, "error": "video not in recent uploads"}

    yt = None
    applied: list[dict[str, Any]] = []
    skipped = 0
    errors: list[dict[str, str]] = []
    patched_snippets: dict[str, dict[str, Any]] = {}
    for row in targets:
        patch = music_seo.compose_patch(channel_id, row, all_videos=rows)
        if not patch:
            skipped += 1
            continue
        if yt is None:
            try:
                yt = _yt(_creds(ch["token"]))
            except Exception as exc:  # noqa: BLE001
                errors.append({"video_id": patch["video_id"], "error": _err_text(exc)})
                break
        result = apply_seo_fix(
            channel_id,
            patch["video_id"],
            title=patch.get("title"),
            description=patch.get("description"),
            tags=patch.get("tags"),
            _yt_client=yt,
            _cached_row=row,
            _defer_cache=True,
        )
        if result.get("ok"):
            applied.append({
                "video_id": patch["video_id"],
                "title": result.get("title"),
                "codes": patch.get("codes") or [],
            })
            if isinstance(result.get("snippet"), dict):
                patched_snippets[patch["video_id"]] = result["snippet"]
        else:
            errors.append({
                "video_id": patch["video_id"],
                "error": result.get("error") or "fail",
            })

    updated_channel = _update_cache_after_edit(channel_id, patched_snippets)
    out: dict[str, Any] = {
        "ok": not errors,
        "scope": "video" if video_id else "all",
        "applied": applied,
        "applied_count": len(applied),
        "skipped": skipped,
        "errors": errors,
    }
    if updated_channel is not None:
        out["channel"] = updated_channel
    return out
