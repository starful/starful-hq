"""New okadmin. Local back office. okpy is the first site.

Work is handed to people (office.ZONES). Each person has their own job slot, so several
can work at once; git work (이슈·머지·올리기) takes turns inside jobs.GIT_LOCK.
"""

from __future__ import annotations
import os
from pathlib import Path

import secrets

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, session, url_for

from app.paths import APP_DIR, HQ_ROOT
from app.work import actions
from app.money import affiliate
from app.money import affsync
from app.work import autodev
from app.office import boss
from app.work import devwork
from app.office import jobs
from app.work import marketing
from app.office import meeting
from app import office
from app.work import planning
from app import sites
from app import snapshot
from app import tools
from app import timing
from app.work import workers

ROOT = HQ_ROOT  # starful-hq/ (data/ · start.sh)
PORT = int(os.environ.get("PORT", "8091"))
STEPS = (
    ("status", "현황"),
    ("meet", "회의"),  # /meetings only — not a tab; open from 현황「회의 결과 보기」
    ("write", "글"),
    ("polish", "다듬기"),
    ("search", "검색"),
    ("images", "이미지"),
    ("ship", "반영"),
)

# Right column tabs. 현황 + teams. 회의 결과는 탭이 아니라 /meetings 페이지.
TEAM_TABS = (
    ("status", "📊", "현황", ("status",)),
    ("plan", "🗂️", "기획", ("write",)),
    ("mkt", "📈", "마케", ("search",)),  # polish lives in the search drawer (write-flow)
    ("design", "🎨", "디자인", ("images",)),
    ("dev", "🛠️", "개발", ("ship",)),
)
# Sites run by playbooks (2026-12-14: CompanyDB): 기획·마케 become one 「운영」 tab.
WORK_TABS = (TEAM_TABS[0], ("work", "📋", "운영", ("work",)), TEAM_TABS[3])   # 개발 = a category in 운영 (12-14)
STEP_TAB = {step: tab for tab, _, _, steps in TEAM_TABS for step in steps}
STEP_TAB["work"] = "work"
STEP_TAB["polish"] = "mkt"  # 직접 고치기 URL · editor only
STEP_TAB["meet"] = ""  # no tab selected on the meetings page

app = Flask(__name__, template_folder=str(APP_DIR / "templates"), static_folder=str(APP_DIR / "static"))
app.config["TEMPLATES_AUTO_RELOAD"] = True  # template edits show without a restart
app.secret_key = boss.secret_key()


# ---------- 사이트: /site/<site>/... — every page and every job works on one site ----------

@app.url_value_preprocessor
def _pick_site(endpoint, values):
    if values and "site" in values:
        sid = values.pop("site")
        site = sites.get(sid)
        if not site:
            abort(404)
        sites.set_current(sid)
        request.site_not_ready = not site.enabled
    else:   # pages without a site in the URL (home, /office, login): the last site you looked at
        sites.set_current(request.args.get("s") or request.cookies.get("okn_site") or sites.DEFAULT_SITE)


@app.url_defaults
def _keep_site(endpoint, values):
    if "site" not in values and app.url_map.is_endpoint_expecting(endpoint, "site"):
        values["site"] = sites.current_id()


_OPEN_BEFORE_CONNECT = {"site_status", "site_costs_card", "site_affiliate_card"}   # not about the site itself


@app.before_request
def _reset_job_result():
    jobs.reset_request()


@app.before_request
def _timing_begin():
    request.environ["hq.t0"] = timing.request_begin()


@app.teardown_request
def _timing_end(exc):
    t0 = request.environ.get("hq.t0")
    if t0 is None:
        return
    # Every request is counted in, so every request must be counted out.
    # Image and script files are quiet unless they themselves are slow.
    path = request.path
    if path.startswith("/static/"):
        timing.request_end(f"{request.method} {path}", t0, min_sec=1.0)
    elif path.startswith("/site/"):
        timing.request_end(f"{request.method} {path}", t0)
    else:
        timing.request_end(f"{request.method} {path}", t0, min_sec=0.5)


@app.before_request
def _glance_fragment():
    """한눈에 refresh asks for the table only (X-Glance: 1). Skip the map, tools, and the full page."""
    if request.method != "GET" or request.headers.get("X-Glance") != "1" or not request.path.startswith("/site/"):
        return None
    snap = snapshot.load_or_refresh()
    return render_template("_glance_wrap.html", glance=_glance(snap), qboard=_queue_board())


@app.before_request
def _site_ready():
    if getattr(request, "site_not_ready", False):
        # A site that isn't connected yet: same page as the others (its floor, people, office map), read-only.
        # Only the status page opens; everything that would touch the repo waits until the site is connected.
        site = sites.current()
        if request.method == "GET" and request.endpoint in _OPEN_BEFORE_CONNECT:
            return None
        if request.method != "GET" and request.headers.get("X-Requested-With") != "fetch":
            return redirect(url_for("site_status"))
        if request.method != "GET" or request.headers.get("X-Requested-With") == "fetch" or request.endpoint == "site_panel":
            return jsonify({"ok": False, "error": f"{site.label}는 아직 연결 전이에요"}), 409
        return redirect(url_for("site_status"))
    return None


@app.after_request
def _remember_site(resp):
    if request.path.startswith("/site/") and not getattr(request, "site_not_ready", False):
        resp.set_cookie("okn_site", sites.current_id(), max_age=60 * 60 * 24 * 365, samesite="Lax")
    return resp


@app.after_request
def _track_usage(resp):
    """Count HQ POSTs (clicks that change something). UI-only clicks use /usage/track."""
    if request.method != "POST" or resp.status_code >= 400:
        return resp
    ep = request.endpoint or ""
    if not ep or ep in ("usage_track", "static"):
        return resp
    try:
        from app.money import usage
        detail = ""
        args = request.view_args or {}
        if ep == "site_run":
            detail = str(args.get("task") or "")
        elif ep == "site_action":
            detail = str(args.get("aid") or "")
        elif ep == "site_meeting":
            detail = str(request.form.get("mode") or "all")
        usage.track(f"post:{ep}" + (f":{detail}" if detail else ""), site=sites.current_id(), detail="")
    except Exception:  # noqa: BLE001
        pass
    return resp


def _flow_now() -> dict:
    try:
        return office.read_flow()
    except Exception:  # noqa: BLE001
        return {}


@app.context_processor
def _site_ctx():
    cur = sites.current()
    from app.work import autoship
    from app import partners as partners_mod
    floor_mail: dict[str, dict] = {}
    for oid in sites.OFFICES:
        sids = partners_mod.floor_site_ids(oid)
        if not sids:
            continue
        ok, why = partners_mod.floor_collect_needed(oid)
        pending = partners_mod.floor_collect_pending(oid)
        from app.work import workqueue
        floor_mail[oid] = {
            "ok": ok,
            "why": why,
            "pending": pending,
            "pending_label": workqueue.pending_label(pending) if pending else "",
            "count": len(sids),
            "per_limit": partners_mod.floor_per_site_limit(len(sids)),
        }
    return {"staff_map": dict(office.ALL_ROSTER), "flow_now": _flow_now(),
            "kind_of": sites.kind_of, "picks_text": sites.picks_text,"cur_site": cur, "cur_office": sites.office_of(cur.id), "offices": sites.OFFICES, "all_sites": sites.SITES,
            "office_sites": [s for s in sites.office_sites(cur.office) if s.enabled],
            "office_autoship": autoship.office_states(),
            "office_partners_mail": floor_mail}


_ICON_COLORS = ("#2f6fd6", "#d9622b", "#2e9e6a", "#8a4fd0", "#c43d6b", "#2a8fa6", "#b08a1e", "#5b6b85")


app.jinja_env.filters["josa"] = sites.josa   # {{ word | josa('을/를') }}


@app.get("/site-icon/<sid>")
def site_icon(sid: str):
    """A site's favicon; a letter badge when it has none (or isn't checked out here)."""
    site = sites.get(sid)
    if site is None:
        abort(404)
    path = site.icon
    if path is not None:
        return send_file(path, max_age=3600)
    color = _ICON_COLORS[sum(map(ord, sid)) % len(_ICON_COLORS)]
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="{color}"/>'
           f'<text x="16" y="22" font-family="sans-serif" font-size="17" font-weight="700" fill="#fff" text-anchor="middle">'
           f'{site.label[:1]}</text></svg>')
    return app.response_class(svg, mimetype="image/svg+xml", headers={"Cache-Control": "max-age=3600"})
app.config["SESSION_COOKIE_NAME"] = "okn_session"   # okadmin (8090) on the same host keeps its own cookie


# ---------- 사장 로그인 (Google) ----------
# Not logging in = the owner on this Mac, as before. Logging in with a boss account adds Taekki.
# Login does not disable any feature.


def is_boss() -> bool:
    return boss.is_boss(session.get("boss_email"))


def _is_loopback() -> bool:
    host = (request.host or "").split(":")[0].lower()
    return host in ("127.0.0.1", "localhost", "::1")


@app.context_processor
def _boss_ctx():
    from app.office import schedule
    me = is_boss()
    st = boss.state(me)
    off = schedule.off_reason()
    # Header echo when boss is in; map banner (hours_notice) shows for everyone after hours.
    off_ask = schedule.hours_notice() if me and off else ""
    return {
        "boss": st,
        "boss_desk": office.BOSS_DESK,
        "boss_off_ask": off_ask,
        "office_off": off,
    }


def _callback_url() -> str:
    return boss.callback_uri(PORT)


def _finish_boss_login(email: str, nxt: str):
    session["boss_email"] = email
    session.permanent = True
    boss.heartbeat()
    return redirect(nxt if str(nxt).startswith("/") else url_for("site_status"))


@app.get("/login")
def login():
    nxt = request.args.get("next") or url_for("site_status")
    force_oauth = request.args.get("oauth") == "1" or os.environ.get("HQ_BOSS_OAUTH") == "1"
    # Mac local HQ: one-click boss login (Google Console only has :8090 URIs by default).
    if not force_oauth and _is_loopback():
        email = boss.default_boss_email()
        if email and boss.is_boss(email):
            return _finish_boss_login(email, nxt)
    cid, sec = boss.oauth_client()
    if not cid or not sec:
        return "Google OAuth 설정이 없어요 (okadmin/.env의 GOOGLE_OAUTH_CLIENT_ID / _SECRET)", 500
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    session["after_login"] = nxt
    cb = _callback_url()
    return redirect(boss.auth_url(cb, state))


@app.get("/oauth/callback")
def oauth_callback():
    if not request.args.get("state") or request.args.get("state") != session.pop("oauth_state", None):
        return "로그인 확인값이 맞지 않아요. 다시 로그인해 주세요.", 400
    if request.args.get("error"):
        err = request.args.get("error")
        hint = ""
        if err == "redirect_uri_mismatch":
            hint = f" Google Cloud Console에 redirect URI를 추가하세요: {_callback_url()}"
        return f"로그인을 못 했어요: {err}.{hint}", 400
    try:
        email = boss.email_from_code(request.args.get("code") or "", _callback_url())
    except Exception as exc:  # noqa: BLE001
        return f"Google 로그인 실패: {exc}", 502
    if not boss.is_boss(email):
        session.pop("boss_email", None)
        return f"{email} 계정은 사장 계정으로 등록되어 있지 않아요 (data/boss.json).", 403
    dest = session.pop("after_login", "") or url_for("site_status")
    return _finish_boss_login(email, dest)


@app.get("/logout")
def logout():
    if is_boss():
        boss.leave()
    session.pop("boss_email", None)
    return redirect(request.args.get("next") or url_for("site_status"))


@app.post("/boss/move")
def boss_move():
    if not is_boss():
        return jsonify({"ok": False}), 403
    data = request.get_json(silent=True) or {}
    try:
        boss.move(float(data.get("x")), float(data.get("y")))
    except (TypeError, ValueError):
        return jsonify({"ok": False}), 400
    return jsonify({"ok": True})


_EMPTY_SITE = {"sentence": "아직 연결 전이에요", "content": {"posts": 0, "sections": {}, "newest": [], "langs": [], "translations": 0},
               "search": {"rows": [], "shown_count": 0}, "images": {"count": 0}, "git": {}, "ship": {}, "seo_last": {}, "refreshed_at": ""}


def _site():
    if not sites.current().enabled:   # not connected yet: never build a snapshot for it
        return snapshot.read_snapshot() or {}, _EMPTY_SITE
    snap = snapshot.load_or_refresh()
    return snap, snapshot.site_data(snap)


def _queue_board() -> dict:
    """한눈에 맨 위 한 줄: 동시 작업 자리(n/MAX) · 대기 · 기다림 · 멈춘 큐 — 눌러서 사이트별 목록."""
    from app.work import workqueue
    staff = office.ALL_ROSTER if isinstance(getattr(office, "ALL_ROSTER", None), dict) else {}
    running = []
    for role, j in jobs.all_jobs().items():
        if not j.get("running"):
            continue
        sid = str(j.get("site") or "")
        name = (staff.get(role) or {}).get("name") or role
        running.append({"who": name, "site": sid, "label": sites.SITES[sid].label if sid in sites.SITES else sid,
                        "line": str(j.get("line") or "")[:80], "meeting": str(j.get("task") or "").startswith("meeting")})
    heavy = sum(1 for r in running if not r["meeting"])
    waiting, held, paused = [], [], []
    for s in sites.enabled():
        with sites.use(s.id):
            for x in workqueue.list_items(s.id, include_done=False):
                row = {"site": s.label, "site_id": s.id, "id": str(x.get("id") or ""),
                       "hold": str(x.get("hold") or ""),
                       "title": str(x.get("label") or x.get("task") or "")
                       + (" · " + str(x.get("title"))[:60] if x.get("title") else ""),
                       "why": str(x.get("error") or "")[:120], "at": str(x.get("at") or "")[5:16]}
                if x.get("status") == workqueue.STATUS_QUEUED:
                    waiting.append(row)
                elif x.get("status") == workqueue.STATUS_HELD:
                    held.append(row)
    from app.work import watchdog
    return {"health": watchdog.status(), "max": jobs.max_concurrent(), "busy": heavy, "running": running,
            "waiting": waiting, "held": held, "paused": paused,
            "stopped": tools.line_stopped(), "manual_stop": bool(tools.manual_stop_info()), "legacy": _legacy_on()}


def _legacy_on() -> bool:
    from app.work import legacy
    return legacy.on()


def _glance(snap: dict) -> list[dict]:
    """한눈에: every enabled site on every floor (snapshot numbers per site)."""
    from app.work import workqueue
    rows = []
    for off in sorted(sites.OFFICES.values(), key=lambda o: o.floor):
        for s in sites.office_sites(off.id):
            if not s.enabled:
                continue
            with sites.use(s.id):
                blk = snap.get(s.id) or {}
                flow = office.read_flow()
                pr = flow.get("pr") if flow.get("pr") and not flow.get("merged") else None
                search_rows = (blk.get("search") or {}).get("rows") or []
                pulse = workqueue.site_pulse(s.id)
                rows.append({
                    "site": s, "ready": bool(blk),
                    "office": off, "floor": off.floor, "floor_label": off.floor_label,
                    "picks": sum(1 for p in (workers.read_research().get("picks") or []) if p.get("status") == "new"),
                    "search": len({str(r.get("url") or "").split("#")[0] for r in search_rows}),
                    "images": (blk.get("images") or {}).get("count") or 0,
                    "posts": (blk.get("content") or {}).get("posts") or 0,
                    "translations": (blk.get("content") or {}).get("translations") or 0,
                    "kinds": snapshot.kinds_of(blk.get("content") or {}),
                    "langs": (blk.get("content") or {}).get("langs") or [],
                    "pr": pr, "review": ("리뷰 OK" if flow.get("verdict_ok") else ("고칠 것 있음" if flow.get("reviewed") else "리뷰 전")) if pr else "",
                    "ship": ((blk.get("ship") or {}).get("when") or "")[5:16],
                    "files": (blk.get("git") or {}).get("file_count") or 0,
                    "pulse": pulse,
                })
    return rows


_UI_TEAM = {"research": "plan", "write": "plan", "queue": "plan", "issue": "plan", "propose": "plan", "search": "mkt", "polish": "mkt",
            "analyze": "mkt", "fix": "mkt", "images": "design", "refactor": "dev", "review": "dev", "push": "dev", "ship": "dev"}


def _next_up() -> dict[str, str]:
    """task → whoever on its team is next in turn (and free, if anyone is): the face shown on that step."""
    out = {}
    for task, team in _UI_TEAM.items():
        members = office.ordered_members(task) or list(office.team_members(team))
        if not members:   # a closed floor (lights off) has nobody on the team
            continue
        out[task] = next((m for m in members if not jobs.running(m)), members[0])
    return out


def _cost_cached():
    """The 💰 card from memory (no BigQuery / Claude read): (data, stale, time) or (None, True, '')."""
    from app.money import costs
    data, stale = costs.cached()
    return {"data": data, "stale": stale, "at": costs.card_age()}


def _ship_stage(site: dict) -> dict:
    from app.work import autoship
    try:
        return autoship.stage(site.get("git") or {})
    except Exception as exc:  # noqa: BLE001
        return {"key": "idle", "label": "", "detail": str(exc)[:120], "auto": False, "url": "", "needs_person": False}


def _render_site(step: str, **extra):
    from app.work import workqueue
    with timing.step(f"render {step}: queue"):
        pending = workqueue.pending_tasks()
        extra.setdefault("queue_pending", pending)
        extra.setdefault("queue_pending_label", workqueue.pending_labels())
    with timing.step(f"render {step}: site data"):
        snap, site = _site()
    all_jobs = jobs.all_jobs()
    flow = office.read_flow()
    from app.work import playbook
    pbs = playbook.for_site()
    if pbs and step == "work":   # 「운영」 탭 (2026-12-14)
        extra.setdefault("playbooks", pbs)
        extra.setdefault("playbook_runs", playbook.history(40))
    with timing.step(f"render {step}: waiting"):
        waiting = office.waiting_work(snap, flow)
    with timing.step(f"render {step}: office map"):
        office_map = office.build_office(snap, all_jobs, flow)  # same map as home, on every step
    with timing.step(f"render {step}: side cards"):
        glance = _glance(snap)
        qboard = _queue_board()
        next_up = _next_up()
        cost_cached = _cost_cached()
        affiliate_sum = affiliate.summary()
        aff_sync_sum = affsync.summary()
    with timing.step(f"render {step}: template"):
        return render_template(
        "site.html",
        step=step,
        steps=STEPS,
        snap=snap,
        site=site,
        jobs=all_jobs,
        flow=flow,
        categories=workers.categories(),
        teams=office.teams_here(),
        team_info=office.TEAM_INFO,
        waiting=waiting,
        office=office_map,  # same map as home, on every step
        tabs=WORK_TABS if pbs else TEAM_TABS,
        new_picks=sum(1 for p in (workers.read_research().get("picks") or []) if p.get("status") == "new"),
        tab=STEP_TAB.get(step, "status"),
        quick=actions.panel(STEP_TAB[step]) if STEP_TAB.get(step) not in (None, "", "status", "meet", "work") else None,
        group_busy=jobs.busy_groups(),
        task_group=office.TASK_GROUP,
        items_busy={t: jobs.busy_items(t) for t in office.ITEM_TASKS},
        affiliate=affiliate_sum,
        aff_sync=aff_sync_sum,
        glance=glance,
        qboard=qboard,
        ship_stage=_ship_stage(site) if step == "status" else None,
        next_up=next_up,
        cost_cached=cost_cached,
        meet_on={m: meeting.running(m) for m in meeting.MODES},
        boss_on=meeting.running("boss"),
        free_team={t: [m for m in office.TEAMS[t] if not jobs.running(m)] for t in office.TEAMS},
        free_people=[p["id"] for p in office.PEOPLE if not jobs.running(p["id"])],
        free_leaders=[m for m in office.company_leaders() if not jobs.running(m)],
        **extra,
    )


def _fetch() -> bool:
    return request.headers.get("X-Requested-With") == "fetch"


def _done_json(ok_msg: str = "") -> Any:
    """Buttons sent with fetch (no page reload): who took the work, or why nobody did."""
    r = jobs.request_result()
    names = [office.staff_by_role(p)["name"] for p in r["who"]]
    if r["tried"] and not names:
        return jsonify({"ok": False, "msg": r["why"] or "지금은 맡길 수 없어요"})
    if names:
        return jsonify({"ok": True, "who": r["who"], "msg": f"{', '.join(names)}에게 맡겼어요"})
    return jsonify({"ok": True, "msg": ok_msg or "했어요"})


def _back(step: str, **args):
    """Back to the step page. Team details open the drawer (#d); 현황·회의는 인라인이라 해시 없음."""
    if _fetch():
        return _done_json("저장했어요" if args.get("saved") else "")
    url = url_for(f"site_{step}", **args)
    if step not in ("status", "meet"):
        url += "#d"
    return redirect(url)


def _meet_kind(p: dict) -> str:
    """Short label: 전사 회의 · 리더 회의 · …"""
    if p.get("meeting"):
        return (p.get("mode_label") or "전사 회의").split(" (")[0]
    return "제안"


def _meet_page_ctx() -> dict:
    """Date chips + that day's meetings for the 회의 tab."""
    hist = planning.history(80)
    days = sorted({str(h.get("at") or "")[:10] for h in hist if h.get("at")}, reverse=True)
    pid = (request.args.get("proposal") or "").strip()
    day = (request.args.get("date") or "").strip()[:10]
    proposal = planning.read(pid) if pid else {}
    if pid and proposal.get("at"):
        day = str(proposal["at"])[:10]
    elif not day and days:
        day = days[0]
    if day and days and day not in days:
        day = days[0]
    day_hist = [h for h in hist if str(h.get("at") or "")[:10] == day]
    day_meetings = [p for p in (planning.read(h["id"]) for h in day_hist) if p]
    if not proposal and day_meetings:
        proposal = day_meetings[0]
    # 큐에 담겼지만 아직 시작 전인 제안도 「담김」으로 (2026-12-06: 「담기」 버튼이 그대로 남아 있었음)
    from app.work import workqueue
    in_queue: dict[tuple[str, int], str] = {}
    for s in sites.enabled():
        for x in workqueue.list_items(s.id, include_done=False):
            if x.get("source") == "meeting" and x.get("pid") and x.get("idx") is not None:
                in_queue[(str(x["pid"]), int(x["idx"]))] = str(x.get("status") or "")
    label = {"queued": "담김 · 대기", "running": "진행 중", "held": "담김 · 보류"}
    for p in day_meetings:
        for i, idea in enumerate(p.get("ideas") or []):
            st = in_queue.get((str(p.get("id")), i))
            if st and not idea.get("started"):
                idea["queued"] = label.get(st, "담김")
    day_i = days.index(day) if day in days else -1
    day_kinds: list[str] = []
    for p in day_meetings:
        k = _meet_kind(p)
        if k not in day_kinds:
            day_kinds.append(k)
    return {
        "proposal": proposal,
        "proposals": hist,
        "viewing_proposal": pid,
        "proposal_days": days,
        "proposal_day": day,
        "proposal_day_newer": days[day_i - 1] if day_i > 0 else "",
        "proposal_day_older": days[day_i + 1] if 0 <= day_i < len(days) - 1 else "",
        "day_meetings": day_meetings,
        "day_kinds": day_kinds,
        "day_counts": {d: sum(1 for h in hist if str(h.get("at") or "")[:10] == d) for d in days[:30]},
    }


@app.get("/")
def home():
    snap = snapshot.load_or_refresh()
    all_jobs = jobs.all_jobs()
    return render_template("home.html", snap=snap, office=office.build_office(snap, all_jobs))


@app.get("/partners/schools")
def partners_schools():
    """옛 북마크 → 제휴 메일 있는 사이트 현황."""
    from app import partners as partners_mod
    sid = sites.current().id
    if sid not in partners_mod.enabled_sites():
        sid = "jpcampus"
    return redirect(url_for("site_status", site=sid))


@app.get("/office")
def office_state():
    # a floor whose sites aren't connected yet (2층 before its first site): never build a snapshot for it
    with timing.step("office poll: snapshot", min_sec=0.5):
        snap = snapshot.load_or_refresh() if sites.current().enabled else (snapshot.read_snapshot() or {})
    all_jobs = jobs.all_jobs()
    me = is_boss()
    if me:
        boss.heartbeat()
    with timing.step("office poll: build office", min_sec=0.5):
        office_map = office.build_office(snap, all_jobs)
    from app.music import activity as music_activity

    return jsonify({"jobs": all_jobs, "office": office_map, "refreshed_at": snap.get("refreshed_at"),
                    "boss": boss.state(me), "music": music_activity.snapshot()})


@app.get("/job")
def job():
    return jsonify(jobs.all_jobs())


@app.get("/staff")
def staff_page():
    """👥 사원: every floor's people and what they're doing now (a small card opened from the header)."""
    from app.office import staffing
    floors = office.staff_directory(jobs.all_jobs())
    if request.args.get("format") == "json":
        return jsonify([{**f, "sites": [s.id for s in f["sites"]]} for f in floors])
    return render_template("_staff_pop.html", floors=floors, here=sites.current().office, staffing=staffing.summary())


@app.post("/staff/hire")
def staff_hire():
    """채용 공고: 사장님이 고른 팀·층 → 후보 제안 (확인은 /staff/approve)."""
    from app.office import staffing
    body = request.get_json(silent=True) or {}
    team = (request.form.get("team") or body.get("team") or "").strip()
    office = (request.form.get("office") or body.get("office") or "").strip()
    why = (request.form.get("why") or body.get("why") or "").strip()
    return jsonify(staffing.propose_hire(team=team, office=office, why=why))


@app.post("/staff/fire")
def staff_fire():
    """해고 제안. who 없으면 자동 후보 · 리더면 successor 필수(없으면 같은 팀 첫 사원)."""
    from app.office import staffing
    who = (request.form.get("who") or (request.get_json(silent=True) or {}).get("who") or "").strip()
    succ = (request.form.get("successor") or (request.get_json(silent=True) or {}).get("successor") or "").strip()
    why = (request.form.get("why") or (request.get_json(silent=True) or {}).get("why") or "").strip()
    if who:
        return jsonify(staffing.propose_fire(who, successor=succ, why=why))
    return jsonify(staffing.propose_fire_auto())


@app.post("/staff/approve")
def staff_approve():
    from app.office import staffing
    body = request.get_json(silent=True) or {}
    pid = (request.form.get("id") or body.get("id") or "").strip()
    succ = (request.form.get("successor") or body.get("successor") or "").strip()
    return jsonify(staffing.approve(pid, successor=succ))


@app.post("/staff/reject")
def staff_reject():
    from app.office import staffing
    body = request.get_json(silent=True) or {}
    pid = (request.form.get("id") or body.get("id") or "").strip()
    return jsonify(staffing.reject(pid))


@app.post("/usage/track")
def usage_track():
    """UI click beacon (data-track). Body: {event, detail?}."""
    from app.money import usage
    body = request.get_json(silent=True) or {}
    event = str(body.get("event") or request.form.get("event") or "").strip()
    detail = str(body.get("detail") or request.form.get("detail") or "").strip()
    if not event.startswith("ui:"):
        return jsonify({"ok": False}), 400
    usage.track(event, site=sites.current_id(), detail=detail)
    return jsonify({"ok": True})


@app.get("/usage")
def usage_card():
    """👆 HQ 클릭 popup (header, next to 사원)."""
    from app.money import usage
    return render_template("_usage_card.html", usage=usage.summary(14))


@app.get("/site/<site>/analytics/card")
def site_analytics_card():
    """GA4 chart + GSC queries for the status tab (async; cache-first).

    First paint uses soft=True (no live GA/GSC refetch). ↻ sets fresh=1 for a full refresh.
    """
    fresh = request.args.get("fresh") == "1"
    try:
        with timing.step(f"analytics card (fresh={fresh})"):
            traffic = marketing.traffic_card(refresh=fresh, soft=not fresh)
    except Exception as exc:  # noqa: BLE001 — shown on the card
        traffic = {
            "days": 28, "period": "최근 28일", "cache_hit": False,
            "site_label": sites.current().label,
            "ga4": {"error": str(exc)[:120], "ok": False, "kpis": [], "rows": [], "prior_rows": [],
                    "start": "", "end": ""},
            "gsc": {"error": str(exc)[:120], "clicks": 0, "impressions": 0, "queries": [],
                    "d_clicks": {}, "d_impressions": {}, "start": "", "end": ""},
        }
    return render_template("_analytics_card.html", traffic=traffic)

def _site_users_html():
    from app import site_users as su
    try:
        days = int(request.args.get("days") or 7)
    except ValueError:
        days = 7
    u = su.fetch(sites.current_id(), days, fresh=request.args.get("fresh") == "1")
    return render_template("_site_users.html", u=u)


@app.get("/site/<site>/users")
def site_users_card():
    """👥 이용자 보기 (현황 버튼 → dialog). SiteKPI=visitlog+설문, 나머지=GA4."""
    return _site_users_html()


@app.get("/site/<site>/urls")
def site_url_stats():
    """📋 URL별 숫자 (이용자 보기 dialog의 탭): GA4 조회·사용자·세션 + GSC 클릭·노출·CTR·순위."""
    from app import url_stats
    try:
        days = int(request.args.get("days") or 7)
    except ValueError:
        days = 7
    s = url_stats.fetch(sites.current_id(), days, fresh=request.args.get("fresh") == "1")
    return render_template("_url_stats.html", s=s)


@app.get("/site/<site>/sitekpi-users")
def site_sitekpi_users():
    """옛 URL → 같은 이용자 dialog."""
    return _site_users_html()


@app.get("/site/<site>/partners")
@app.get("/site/<site>/partners/schools")  # campus 옛 URL
def site_partners():
    """제휴 메일 (현황 버튼 + 팝업). 사이트별 목록 · 시장 고정."""
    from app import partners as partners_mod
    from app.work import workqueue
    sid = sites.current_id()
    c = partners_mod.cfg(sid)
    if not c:
        return ("", 404)
    has_email = (request.args.get("has_email") or "").strip()
    if has_email not in ("", "0", "1"):
        has_email = ""
    pending = workqueue.pending_tasks(sid).get("partner_collect") or ""
    off = sites.office_of()
    floor_sids = partners_mod.floor_site_ids()
    return render_template(
        "_partners_list.html",
        items=partners_mod.items(sid, has_email=has_email),
        summary=partners_mod.summary(sid),
        has_email=has_email,
        from_mail=c["from_mail"],
        market=c["market"],
        noun=c["noun"],
        noun_col=c["noun_col"],
        site_id=sid,
        collect_pending=pending,
        collect_pending_label=workqueue.pending_label(pending) if pending else "",
        floor_label=off.floor_label,
        floor_site_count=len(floor_sids),
        floor_per_limit=partners_mod.floor_per_site_limit(len(floor_sids)),
    )


@app.post("/site/<site>/partners/collect")
def site_partners_collect():
    """제휴 공개 메일 수집 → 실행 큐 (메일 없는 곳 최대 20)."""
    from app import partners as partners_mod
    from app.work import workqueue
    sid = sites.current_id()
    c = partners_mod.cfg(sid)
    if not c:
        abort(404)
    no_mail = len(partners_mod.items(sid, has_email="0"))
    if not no_mail:
        msg = "메일 없는 곳이 없어요"
        return jsonify({"ok": False, "msg": msg}) if _fetch() else redirect(url_for("site_status"))
    label = f"{c['noun']} 공개 메일 수집 (최대 {partners_mod.COLLECT_LIMIT})"
    row = workqueue.enqueue(
        {"source": "task", "task": "partner_collect", "title": label, "label": label, "site": sid}
    )
    if not row:
        msg = workqueue.pending_label(workqueue.pending_tasks(sid).get("partner_collect", "queued"))
        return jsonify({"ok": False, "msg": f"이미 {msg}", "queued": True}) if _fetch() else redirect(url_for("site_status"))
    workqueue.kick(sid)
    msg = f"큐에 담았어요 · 곧 시작 · {label}"
    return jsonify({"ok": True, "msg": msg, "queued": True}) if _fetch() else redirect(url_for("site_status"))


@app.post("/site/<site>/partners/collect-floor")
def site_partners_collect_floor():
    """이 층 제휴 사이트 전부 메일 수집 → 실행 큐 (Places 한도 분배)."""
    from app import partners as partners_mod
    sid = sites.current_id()
    if sid not in partners_mod.enabled_sites():
        abort(404)
    ok, msg, queued = partners_mod.enqueue_floor_collect()
    body = {"ok": ok, "msg": msg, "queued": queued or ok}
    return jsonify(body) if _fetch() else redirect(url_for("site_status"))


@app.post("/office/<office_id>/partners/collect")
def office_partners_collect(office_id: str):
    """층 메뉴에서 제휴 메일 수집 맡기기 (사이트 안 들어가도 됨)."""
    from app import partners as partners_mod
    if office_id not in sites.OFFICES:
        abort(404)
    if not partners_mod.floor_site_ids(office_id):
        abort(404)
    ok, msg, queued = partners_mod.enqueue_floor_collect(office_id)
    body = {"ok": ok, "msg": msg, "queued": queued or ok}
    return jsonify(body) if _fetch() else redirect(request.referrer or url_for("home"))

@app.post("/refresh")
def refresh():
    jobs.refresh_snapshot()
    dest = request.form.get("next") or url_for("home")
    if not str(dest).startswith("/"):
        dest = url_for("home")
    return redirect(dest)


# ---------- 1. 현황 · 회의 ----------

@app.get("/site/<site>")
def site_status():
    """현황: 전체 회의 열기 + 트래픽. 회의 결과는 /meetings."""
    from app.work import workqueue
    # Old bookmarks: ?proposal= / ?date= lived on status drawer → 회의 탭
    if request.args.get("proposal") or request.args.get("date"):
        return redirect(url_for(
            "site_meet",
            proposal=request.args.get("proposal") or None,
            date=request.args.get("date") or None,
        ))
    hist = planning.history(8)
    proposal: dict = {}
    for h in hist:
        if h.get("id"):
            proposal = planning.read(h["id"]) or {}
            if proposal:
                break
    from app.work import workqueue as _wq
    with timing.step("status: tools check (Claude · gh · gcloud · Gemini)"):
        tool_rows = tools.status()
    return _render_site("status", tool_rows=tool_rows, proposal=proposal,
                        queue_paused=False,
                        focus_opts=planning.focus_map(),
                        meeting_on=meeting.running("all"), leaders_on=meeting.running("leaders"),
                        site_prefs=workqueue.prefs())


@app.get("/site/<site>/meetings")
def site_meet():
    """회의 결과 페이지 (탭 아님). 현황「회의 결과 보기」→ 여기 → 「현황으로」."""
    return _render_site("meet", focus_opts=planning.focus_map(), **_meet_page_ctx())

@app.post("/site/<site>/meeting")
def site_meeting():
    if office.is_borrowed():   # legacy borrow floors only
        return _back("status")
    focus = request.form.get("focus") or "all"
    ask = (request.form.get("ask") or "").strip()[:300]
    topic = (request.form.get("topic") or "").strip()[:200]
    mode = request.form.get("mode") or "all"
    if meeting.is_tf() and mode in meeting._TF_BLOCKED:
        if _fetch():
            return jsonify({"ok": False, "msg": "B1 TF는 주제별 스탠드업만 해요 · 다른 층 사원은 부르지 않아요"})
        return _back("status")
    if mode == "all":  # optional aside topic; does not replace the main FOCUS
        topic = (request.form.get("all_topic") or topic or "").strip()[:200]
    people = [p for p in request.form.getlist("people") if p][: meeting.BOSS_MAX]
    # 사장실 호출 can be about another site of this office (the result is kept on that site)
    target = request.form.get("site") or sites.current_id()
    target_site = sites.get(target)
    if target_site is None or not target_site.enabled or target_site.office != sites.current().office:
        target = sites.current_id()
    with sites.use(target):
        came = meeting.start(focus, ask, mode, topic, people)
        if came and mode == "boss":
            boss.move(office.BOSS_TABLE[-1]["x"], office.BOSS_TABLE[-1]["y"], forced=True)   # Taekki takes the last chair
    if _fetch():
        if not came:
            return jsonify({"ok": False, "msg": "지금은 회의를 열 수 없어요 · 다른 회의 중이거나 참석할 사람이 모두 일하는 중이에요"})
        return jsonify({"ok": True, "who": came, "msg": f"회의 시작 · {len(came)}명 모였어요", "site": target})
    return redirect(url_for("site_status", site=target))


def _aff_card(**kw):
    return render_template("_affiliate_card.html", affiliate=affiliate.summary(), aff_sync=affsync.summary(), **kw)


@app.get("/site/<site>/costs")
def site_costs_card():
    """💰 GCP 비용 card (loaded after the page: the billing read can take a few seconds)."""
    from app.money import costs
    cost = costs.summary_cached(fresh=request.args.get("fresh") == "1")
    return render_template("_costs_card.html", cost=cost, cost_at=costs.card_age())


@app.post("/site/<site>/costs/limits")
def site_costs_limits():
    from app.money import costs
    costs.set_limits(**{k: request.form.get(k) for k in costs.DEFAULT_LIMITS})
    html = render_template("_costs_card.html", cost=costs.summary_cached(), cost_at=costs.card_age(), cost_msg="상한을 저장했어요")
    return html if request.headers.get("X-Requested-With") == "fetch" else redirect(url_for("site_status"))


@app.get("/site/<site>/affiliate")
def site_affiliate_card():
    """The 💴 어필리에이트 card alone (it reloads itself while a fetch runs)."""
    return _aff_card()


@app.post("/site/<site>/affiliate/<what>")
def site_affiliate_do(what: str):
    """자동 취득: fetch now · open the login window · one-time browser install."""
    if what == "fetch":
        ok, msg = affsync.fetch_now(), "가져오는 중이에요 (1~2분)"
    elif what == "login":
        ok, msg = affsync.open_login(), "Mac에 로그인 창을 열었어요. 3곳 로그인 후 창을 닫으면 바로 가져와요"
    elif what == "install":
        ok, msg = affsync.install(), "브라우저를 설치하는 중이에요 (몇 분)"
    else:
        abort(404)
    if not ok:
        msg = "지금은 할 수 없어요 (다른 작업 중이거나 준비 전)"
    html = _aff_card(aff_msg=msg, aff_bad=not ok)
    return html if request.headers.get("X-Requested-With") == "fetch" else redirect(url_for("site_status"))


@app.post("/site/<site>/affiliate")
def site_affiliate_save():
    """This month's numbers for each platform → okadmin's affiliate store (same file/history as 8090)."""
    values: dict[str, dict[str, str]] = {}
    for key, val in request.form.items():
        pid, _, field = key.partition(".")
        if field in ("clicks", "orders", "commission"):
            values.setdefault(pid, {})[field] = val
    month = __import__("datetime").datetime.now().strftime("%Y-%m")
    try:
        n = affiliate.save(month, values)
        msg, bad = (f"{n}곳 저장했어요" if n else "바뀐 숫자가 없어요"), False
    except Exception as exc:  # noqa: BLE001 - shown on the card
        msg, bad = f"저장 못 했어요: {str(exc)[:80]}", True
    html = _aff_card(aff_msg=msg, aff_bad=bad)
    if request.headers.get("X-Requested-With") == "fetch":
        return html
    return redirect(url_for("site_status"))


@app.post("/site/<site>/autoship")
@app.post("/office/<office_id>/autoship")
def office_autoship(office_id: str = ""):
    """Floors have no autoship switch any more (2026-11-30): the run queue ships every open floor.
    Use 「전체 멈춤」 (POST /hq/stop) to stop everything."""
    msg = "층별 자동 진행 스위치는 없어졌어요 · 멈추려면 한눈에의 「전체 멈춤」을 눌러 주세요"
    return jsonify({"ok": False, "msg": msg}) if _fetch() else redirect(request.referrer or url_for("home"))


@app.post("/site/<site>/meeting/top")
def site_meeting_top():
    """Enqueue every runnable idea from this meeting (whole result → execution queue)."""
    from app.work import workqueue
    pid = (request.form.get("pid") or "").strip()
    out = actions.proposal_enqueue_all(pid) if pid else {"ok": False, "message": "제안을 찾지 못했어요", "n": 0}
    if not pid:
        # latest meeting on this site
        prop = planning.read()
        if prop.get("meeting") and prop.get("id"):
            out = actions.proposal_enqueue_all(prop["id"])
    return jsonify({"ok": out.get("ok"), "msg": out.get("message"), "n": out.get("n", 0)}) if _fetch() \
        else redirect(url_for("site_meet", proposal=pid or None))


@app.post("/site/<site>/meeting/run")
def site_meeting_run():
    """Enqueue one meeting idea (queue drains when someone is free)."""
    try:
        idx = int(request.form.get("idx") or -1)
    except ValueError:
        idx = -1
    out = actions.proposal_run((request.form.get("pid") or "").strip(), idx)
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"ok": out.get("ok"), "message": out.get("message"), "msg": out.get("message")})
    return _back("meet", proposal=request.form.get("pid") or "")


@app.post("/site/<site>/meeting/exclude")
def site_meeting_exclude():
    """회의 결과: leave one idea out of the approval (or put it back)."""
    try:
        idx = int(request.form.get("idx") or -1)
    except ValueError:
        idx = -1
    pid = (request.form.get("pid") or "").strip()
    out = actions.proposal_exclude(pid, idx, on=request.form.get("on", "1") == "1")
    if _fetch():
        return jsonify({"ok": out.get("ok"), "msg": out.get("message")})
    return _back("meet", proposal=pid)


@app.post("/hq/stop")
@app.post("/site/<site>/queue/pause")
def site_queue_pause(site: str = ""):
    """The one switch: 「전체 멈춤」 (on=1) / 「다시 돌리기」 (on=0)."""
    from app import tools as tools_mod
    on = request.form.get("on") == "1"
    msg = tools_mod.set_manual_stop(on)
    return jsonify({"ok": True, "msg": msg}) if _fetch() else redirect(request.referrer or url_for("home"))


@app.post("/hq/legacy")
def hq_legacy():
    """옛 자동 진행 (팀 줄: 자동 PR → 리뷰 → 고치기 → 머지 → 배포) 켜기 / 끄기. 플레이북 사이트는 늘 꺼져 있다."""
    from app.work import legacy
    msg = legacy.set_on(request.form.get("on") == "1")
    return jsonify({"ok": True, "msg": msg}) if _fetch() else redirect(request.referrer or url_for("home"))


@app.post("/site/<site>/archive/restore")
def site_archive_restore():
    """보관함 「되살리기」: the saved change comes back as uncommitted changes → the line opens a PR."""
    from app.work import archive
    out = archive.restore((request.form.get("id") or "").strip())
    return jsonify(out) if _fetch() else redirect(request.referrer or url_for("site_status"))


@app.post("/site/<site>/queue/start")
def site_queue_start():
    """한눈에 큐 팝업: 한 건 「지금 시작」또는 사이트 대기 한 건 drain."""
    from app.work import workqueue
    item_id = (request.form.get("id") or "").strip()
    if item_id:
        out = workqueue.start_now(item_id, sites.current_id())
    else:
        out = workqueue.drain_now(sites.current_id())
    if _fetch():
        return jsonify(out)
    return redirect(url_for("site_status"))


@app.post("/site/<site>/search/clear")
def site_search_clear():
    from app.work import workqueue
    workqueue.clear_search_targets()
    jobs.refresh_snapshot()
    return jsonify({"ok": True, "msg": "검색 고칠 목록을 비웠어요"}) if _fetch() else redirect(url_for("site_search"))


# ---------- 지도에서 바로 맡기기 (방·책상을 누르면 나오는 패널) ----------

@app.get("/site/<site>/panel/<team>")
def site_panel(team: str):
    return jsonify(actions.panel(team))


@app.post("/site/<site>/action/<aid>")
def site_action(aid: str):
    return jsonify(actions.run(aid))


@app.post("/site/<site>/propose")
def site_propose():
    focus = request.form.get("focus") or "all"
    ask = (request.form.get("ask") or "").strip()[:300]
    fmap = planning.focus_map()
    jobs.start_task("propose", "사업·기능 제안 정리 시작", planning.propose, focus if focus in fmap else "all", ask)
    return _back("status")


@app.get("/site/<site>/proposal/<pid>.md")
def site_proposal_file(pid: str):
    pid = marketing._safe_id(pid)
    path = planning.file_of(pid, ".md") or planning.PROPOSAL_DIR / f"{pid}.md"
    if not pid or not path.is_file():
        abort(404)
    return send_file(path, mimetype="text/markdown", as_attachment=True, download_name=f"{sites.current_id()}-proposal-{pid}.md")


@app.post("/site/<site>/tools/claude-login")
def site_claude_login():
    tools.claude_login()  # okadmin's start_claude_login: opens the browser OAuth
    return _back("status")


@app.post("/site/<site>/tools/check")
def site_tools_check():
    tools.status(refresh=True)
    return _back("status")


# ---------- 2. 글 (서연) ----------

@app.get("/site/<site>/work")
def site_work():
    """운영: 이 사이트의 플레이북 (실행 · 최근 결과). Sites without playbooks go to 기획."""
    from app.work import playbook
    if not playbook.for_site():
        return redirect(url_for("site_write"))
    return _render_site("work")


@app.get("/site/<site>/write")
def site_write():
    from app.work import playbook
    if playbook.for_site():   # 기획 탭 대신 「운영」
        return redirect(url_for("site_work"))
    if request.args.get("path"):  # old links: editing lives in 다듬기 now
        return _back("polish", path=request.args.get("path"))
    workers.ensure_analysis_picks()
    research = workers.read_research()
    return _render_site(
        "write",
        research=research,
        seed_chips=workers.seed_chips(20),
        pick_groups=workers.pick_groups_for_write(research),
        ba_ja_pending=workers.ba_ja_pending(),
    )


@app.post("/site/<site>/playbook/run")
def site_playbook_run():
    """플레이북 하나를 처음부터 배포까지 (2026-12-11)."""
    from app.work import playbook
    try:
        n = int(request.form.get("n") or 0) or None
    except ValueError:
        n = None
    ok, msg = playbook.start((request.form.get("pb") or "").strip(), n)
    return jsonify({"ok": ok, "msg": msg}) if _fetch() else _back("work")


@app.post("/site/<site>/write/research")
def site_write_research():
    if not sites.current().can_research:
        return _back("write")
    seeds = [x.strip() for x in request.form.getlist("seed") if x.strip()][:20]
    extra = (request.form.get("seed_extra") or "").strip()
    if extra:
        seeds = (seeds + [w.strip() for w in extra.split(",") if w.strip()])[:20]
    def num(name: str, low: int, high: int, default: int) -> int:
        try:
            return max(low, min(high, int(request.form.get(name) or default)))
        except ValueError:
            return default

    # OKPy: ≥2 picks per writable category (8×2) so 맡길 목록이 비지 않음.
    default_n = 16 if sites.current().content == "okpy_posts" else 10
    high = 24 if sites.current().content == "okpy_posts" else MAX_BATCH
    n_topics = num("n_topics", 3, high, default_n)
    # no auto-write after research — picks stay on the list for the owner to choose
    jobs.start_task("research", "트렌드 리서치 시작", workers.research, seeds, 0, n_topics)
    return _back("write")


@app.post("/site/<site>/write/queue")
def site_write_queue():
    """CompanyDB: planning finds companies and puts them in universe_extra (owner types nothing)."""
    if sites.current().content != "companydb":
        return jsonify({"ok": False, "msg": "CompanyDB만 회사 찾기를 해요"}) if _fetch() else _back("write")
    n = 10
    try:
        n = max(3, min(MAX_BATCH, int(request.form.get("n") or 10)))
    except ValueError:
        n = 10
    jobs.start_task(
        "queue",
        f"추가할 회사 {n}곳 찾기 시작",
        workers.find_and_queue_companies,
        n,
    )
    return _back("write")


@app.post("/site/<site>/write/picks")
def site_write_picks():
    ids = [x.strip() for x in request.form.getlist("pick") if x.strip()][:MAX_BATCH]
    if ids:
        jobs.start_task_split("write", ids, lambda n: f"{sites.current().words['picks']} {n}{sites.current().words['unit']} {sites.current().words['verb']} 시작", workers.write_picks)
    return _back("write")


@app.post("/site/<site>/write")
def site_write_save():
    rel = (request.form.get("path") or "").strip()
    path = snapshot.safe_post(rel)
    if path is None:
        abort(404)
    path.write_text(request.form.get("body") or "", encoding="utf-8")
    jobs.refresh_snapshot()
    return _back("polish", path=rel, saved=1)


MAX_BATCH = 15


@app.post("/site/<site>/write/new")
def site_write_new():
    """Manual topics, one per line (up to 15), split across the writing team."""
    from app.content import contentkit
    category = (request.form.get("category") or "").strip()
    if category not in workers.categories():
        return _back("write")
    topics = [t.strip()[:200] for t in (request.form.get("topics") or request.form.get("topic") or "").splitlines() if t.strip()]
    items = [[contentkit.resolve_write_category(category, t), t] for t in topics[:MAX_BATCH]]
    jobs.start_task_split("write", items, lambda n: f"직접 고른 {sites.current().words['noun']} {n}{sites.current().words['unit']} {sites.current().words['verb']} 시작", workers.write_topics)
    return _back("write")


# ---------- 3. 다듬기 (마케팀) ----------

@app.get("/site/<site>/polish")
def site_polish():
    """직접 고치기 editor. 목록·맡기기는 검색 상세 플로에 합쳐져 있어요."""
    pick = (request.args.get("pick") or "").strip()
    rel = (request.args.get("path") or "").strip()
    if not rel:
        kw = {"pick": pick} if pick else {}
        return redirect(url_for("site_search", **kw) + ("#polish" if pick else "#d"))
    path = snapshot.safe_post(rel)
    if path is None:
        abort(404)
    post = {"rel": rel, "title": path.stem, "body": path.read_text(encoding="utf-8"),
            "saved": bool(request.args.get("saved"))}
    return _render_site("polish", post=post, pick=pick)


@app.post("/site/<site>/polish")
def site_polish_run():
    from app.work import actions, workqueue
    rels = [r.strip() for r in request.form.getlist("rel") if r.strip() and snapshot.safe_post(r.strip())][:MAX_BATCH]
    ask = (request.form.get("ask") or "").strip()[:400]
    if rels:
        hold = actions.pr_hold_reason("polish")
        if hold:
            workqueue.enqueue({
                "source": "task", "task": "polish", "title": f"글 {len(rels)}편 다듬기",
                "label": hold, "site": sites.current_id(), "hold": True, "hold_reason": hold,
            })
            workqueue.kick(sites.current_id())
        else:
            jobs.start_task_split("polish", rels, lambda n: f"글 {n}편 다듬기 시작", marketing.polish_many, ask)
    return _back("search")


# ---------- 4. 검색 · 분석 · 다듬기 (마케팀) ----------

@app.get("/site/<site>/search")
def site_search():
    from app.work import playbook
    if playbook.for_site():   # 마케 탭 대신 「운영」
        return redirect(url_for("site_work"))
    marketing.import_legacy_analysis()
    analyses = marketing.list_analyses()
    days = []
    seen_days: set[str] = set()
    for h in analyses:
        d = str(h.get("at") or "")[:10]
        if d and d not in seen_days:
            seen_days.add(d)
            days.append(d)
    day = (request.args.get("date") or "").strip()[:10]
    aid = (request.args.get("analysis") or "").strip()
    if day and day in days and not aid:
        aid = next((h["id"] for h in analyses if str(h.get("at") or "").startswith(day)), "")
    elif aid:
        day = next((str(h.get("at") or "")[:10] for h in analyses if h["id"] == aid), day)
    if not day and days:
        day = days[0]
    snap, site = _site()
    # Old snaps may still say backlog_off from the removed toggle — rebuild once.
    if (site.get("search") or {}).get("backlog_off"):
        jobs.refresh_snapshot()
        snap, site = _site()
    analysis = marketing.read_analysis(aid)
    targets = marketing.mkt_targets(site, analysis)
    pick = (request.args.get("pick") or "").strip()
    day_i = days.index(day) if day in days else -1
    return _render_site(
        "search", analysis=analysis, analyses=analyses, viewing=aid, targets=targets, pick=pick,
        analysis_days=days, analysis_day=day,
        analysis_day_newer=days[day_i - 1] if day_i > 0 else "",
        analysis_day_older=days[day_i + 1] if 0 <= day_i < len(days) - 1 else "",
        analysis_day_counts={d: sum(1 for h in analyses if str(h.get("at") or "").startswith(d)) for d in days},
    )


@app.get("/site/<site>/analysis/<aid>.md")
def site_analysis_file(aid: str):
    aid = marketing._safe_id(aid)
    path = marketing.ANALYSIS_DIR / f"{aid}.md"
    if not aid or not path.is_file():
        abort(404)
    return send_file(path, mimetype="text/markdown", as_attachment=True, download_name=f"{sites.current_id()}-analysis-{aid}.md")


@app.post("/site/<site>/search/analyze")
def site_search_analyze():
    jobs.start_task("analyze", "GA4·GSC 분석 시작", marketing.analyze)
    return _back("search")


@app.post("/site/<site>/search")
def site_search_run():
    """One submit from the unified 마케팀 list: split into SEO fix and/or polish automatically."""
    raw = [t for t in request.form.getlist("target") if t][:MAX_BATCH]
    urls: list[str] = []
    rels: list[str] = []
    for item in raw:
        parts = str(item).split("\t")
        url = (parts[0] if len(parts) > 0 else "").strip()
        rel = (parts[1] if len(parts) > 1 else "").strip()
        job_bits = {j.strip() for j in (parts[2] if len(parts) > 2 else "").split(",") if j.strip()}
        if "search" in job_bits and url and url not in urls:
            urls.append(url)
        if "polish" in job_bits and rel and rel not in rels and snapshot.safe_post(rel):
            rels.append(rel)
    if not urls and not rels:
        return _back("search")
    from app.work import actions, workqueue
    _, site = _site()
    if urls:
        hold = actions.pr_hold_reason("search")
        if hold:
            workqueue.enqueue({
                "source": "task", "task": "search", "title": f"글 {len(urls)}편 고치기",
                "label": hold, "site": sites.current_id(), "hold": True, "hold_reason": hold,
            })
            workqueue.kick(sites.current_id())
        else:
            by_url = {r["url"]: r for r in (site.get("search") or {}).get("rows") or []}
            rows = [
                {
                    "url": url,
                    "impressions": (by_url.get(url) or {}).get("impressions") or 0,
                    "ctr": (by_url.get(url) or {}).get("ctr") or 0,
                    "position": (by_url.get(url) or {}).get("position") or 0,
                    "pattern": (by_url.get(url) or {}).get("pattern") or "low_ctr",
                }
                for url in urls
            ]
            jobs.start_task_split("search", urls, lambda n: f"글 {n}편 고치기 시작", workers.search_fix, rows)
    if rels and sites.current().can_polish:
        hold = actions.pr_hold_reason("polish")
        if hold:
            workqueue.enqueue({
                "source": "task", "task": "polish", "title": f"글 {len(rels)}편 다듬기",
                "label": hold, "site": sites.current_id(), "hold": True, "hold_reason": hold,
            })
            workqueue.kick(sites.current_id())
        else:
            jobs.start_task_split("polish", rels, lambda n: f"글 {n}편 다듬기 시작", marketing.polish_many, "")
    return _back("search")


# ---------- 대기 중인 일 → 실행 큐 ----------

@app.post("/site/<site>/run/<task>")
def site_run(task: str):
    """Put waiting work on the execution queue (drains when a seat is free)."""
    from app.work import workqueue
    waiting = office.waiting_work(snapshot.load_or_refresh(), office.read_flow())
    label = waiting.get(task) or task
    if task not in waiting and task not in ("write", "search", "issue", "review", "deploy"):
        msg = "지금 할 일이 없어요"
        return jsonify({"ok": False, "msg": msg}) if _fetch() else redirect(url_for("site_status"))
    from app.work import watchdog
    watchdog.unblock(sites.current_id(), task)   # a person pressed it: one more try
    held = next((x for x in workqueue.list_items(include_done=False)
                 if x.get("task") == task and x.get("status") == workqueue.STATUS_HELD), None)
    if held and held.get("hold") in ("person", "restart"):
        # a person pressed it: that is the 「사람 확인」 the row was waiting for → look at the PR again
        if held.get("hold") == "person":
            office.write_flow(needs_person=False, reviewed=False, review_round=0)
        workqueue.requeue(str(held.get("id")))
        workqueue.kick(sites.current_id())
        msg = f"다시 맡겼어요 · {label} (PR을 처음부터 다시 리뷰해요)" if held.get("hold") == "person" else f"다시 맡겼어요 · {label}"
        return jsonify({"ok": True, "msg": msg, "queued": True, "label": workqueue.pending_label("queued")}) if _fetch() \
            else redirect(request.form.get("next") or url_for("site_status"))
    row = workqueue.enqueue_task(task, label)
    if not row:
        msg = workqueue.pending_labels().get(task) or workqueue.pending_label("queued")
        held = next((x for x in workqueue.list_items(include_done=False)
                     if x.get("task") == task and x.get("status") == workqueue.STATUS_HELD), None)
        if held and held.get("error"):
            msg = f"{msg} · {str(held['error'])[:160]}"
        return jsonify({"ok": False, "msg": f"이미 {msg}", "queued": True}) if _fetch() else redirect(request.form.get("next") or url_for("site_status"))
    msg = f"큐에 담았어요 · 곧 시작 · {label}"
    return jsonify({"ok": True, "msg": msg, "queued": True, "label": workqueue.pending_label("queued")}) if _fetch() \
        else redirect(request.form.get("next") or url_for("site_status"))


# ---------- 5. 이미지 · YouTube (디자인팀) ----------

@app.get("/site/<site>/youtube")
def site_youtube():
    """Old URL → design tab YouTube mode (hq.youtube.enabled sites)."""
    cur = sites.current()
    if not cur.youtube_on:
        abort(404)
    return redirect(url_for("site_images") + "#youtube")


@app.route("/site/<site>/youtube/api/", defaults={"path": ""}, methods=["GET", "POST"])
@app.route("/site/<site>/youtube/api/<path:path>", methods=["GET", "POST"])
def site_youtube_api(path: str = ""):
    """JSON API for the design-team YouTube UI (same capabilities as okadmin /api/youtube)."""
    from app.content import youtube_queue as ytq
    from app.content.youtube_api import YouTubeApiError, youtube_api_key
    from app.money import costs
    cur = sites.current()
    if not cur.youtube_on:
        return jsonify({"error": "이 사이트는 YouTube 연결이 꺼져 있어요 · sites.yaml hq.youtube.enabled"}), 404
    sid = cur.id
    parts = [p for p in (path or "").split("/") if p]
    head = parts[0] if parts else ""

    if head == "status" and request.method == "GET":
        key = youtube_api_key()
        return jsonify({
            "site_id": sid,
            "site_label": ytq.site_label(sid),
            "noun": ytq.site_noun(sid),
            "sites": sorted(ytq.youtube_site_ids()),
            "api_key_configured": bool(key),
            "api_key_prefix": (key[:4] + "…") if key else "",
        })

    if head == "shops" and len(parts) == 1 and request.method == "GET":
        raw_filter = (request.args.get("filter") or "").strip().lower()
        filter_mode = raw_filter if raw_filter in ("missing", "attached", "all") else "missing"
        limit_raw = (request.args.get("limit") or "100").strip()
        limit = int(limit_raw) if limit_raw.isdigit() else 100
        limit = max(1, min(limit, 200))
        shops = ytq.list_shops(site_id=sid, filter_mode=filter_mode, limit=0)
        gsc = ytq.load_shop_gsc(site_id=sid)
        shops = ytq.apply_shop_gsc(shops, gsc)[:limit]
        gsc_out = {
            "days": gsc.get("days"), "start": gsc.get("start"), "end": gsc.get("end"),
            "cache_hit": bool(gsc.get("cache_hit")), "shop_count": gsc.get("shop_count"),
        }
        if gsc.get("error"):
            gsc_out["error"] = gsc["error"]
        return jsonify({
            "site_id": sid, "site_label": ytq.site_label(sid), "noun": ytq.site_noun(sid),
            "filter": filter_mode, "shops": shops, "count": len(shops), "gsc": gsc_out,
        })

    if head == "shops" and len(parts) >= 3:
        base_id = parts[1]
        action = parts[2]
        if action == "candidates" and request.method == "GET":
            entry = ytq.get_cached_candidates(base_id, site_id=sid)
            if not entry:
                return jsonify({"error": "no cached candidates — fetch first", "base_id": base_id}), 404
            return jsonify(entry)
        if action == "fetch" and request.method == "POST":
            body = request.get_json(silent=True) or {}
            query = (body.get("query") or request.args.get("query") or "").strip() or None
            max_raw = body.get("max_results") or request.args.get("max_results") or 5
            try:
                max_results = int(max_raw)
            except (TypeError, ValueError):
                max_results = 5
            max_results = max(3, min(max_results, 5))
            try:
                return jsonify(ytq.fetch_candidates(base_id, site_id=sid, query=query, max_results=max_results))
            except FileNotFoundError as exc:
                return jsonify({"error": str(exc)}), 404
            except costs.OverLimit as exc:
                return jsonify({"error": str(exc)}), 429
            except YouTubeApiError as exc:
                return jsonify({"error": str(exc)}), 502
        if action == "attach" and request.method == "POST":
            body = request.get_json(silent=True) or {}
            video_id = (body.get("video_id") or "").strip()
            if not video_id:
                return jsonify({"error": "video_id required"}), 400
            try:
                return jsonify(ytq.attach_video(base_id, video_id, site_id=sid))
            except (FileNotFoundError, ValueError) as exc:
                return jsonify({"error": str(exc)}), 400
        if action == "clear" and request.method == "POST":
            return jsonify(ytq.clear_video(base_id, site_id=sid))

    if head == "ship" and request.method == "GET":
        return jsonify(ytq.ship_status(sid))
    if head == "ship" and request.method == "POST":
        out = ytq.enqueue_ship(sid)
        code = 200 if out.get("ok") else 409
        return jsonify(out), code

    if head == "default-query" and request.method == "GET":
        shop = (request.args.get("shop_name") or "").strip()
        address = (request.args.get("address") or "").strip()
        activity = (request.args.get("activity") or "").strip()
        return jsonify({
            "query": ytq.default_query(shop, address, site_id=sid, activity=activity),
            "site_id": sid,
        })

    return jsonify({"error": "unknown youtube api path", "path": path}), 404


@app.get("/site/<site>/images")
def site_images():
    from app.content import jpcontent
    from app.content import cdbcontent
    from app.content import poicontent
    campus = jpcontent.is_site()
    poi = poicontent.is_site()
    from app.content import placepick
    from app.content import gcsimage
    snap, site = _site()
    live = snapshot._images() if sites.current().enabled else None   # fresh list: kinds, same-photo marks, names
    pickable = placepick.eligible_names([f.get("name", "") for f in ((live or site.get("images")) or {}).get("files") or []])
    from app.content import contentkit
    can_ai = not bool(contentkit.redraw_blocked())
    return _render_site("images", places=jpcontent.has_places(), campus=campus, cdb=cdbcontent.is_site(), poi=poi, pickable=pickable,
                        live_images=live, gcs=gcsimage.enabled(), can_ai=can_ai,
                        poi_noun=poicontent.kit().noun_ko if poi else "",
                        no_photo=len(poicontent.shops_without_photo()) if poi else 0,
                        stock_n=len(jpcontent.stock_cover_slugs()) if campus else 0)


@app.post("/site/<site>/images/covers")
def site_image_covers():
    """Campus sites: guides still on Unsplash → Google Places / school photo covers (40 per run)."""
    jobs.start_task("images", "가이드 커버를 실제 사진으로 바꾸기 시작", workers.images_replace_stock)
    return _back("images")


@app.post("/site/<site>/images/logos")
def site_image_logos():
    """companydb: fill company logos (the site's own logo step)."""
    jobs.start_task("images", "회사 로고 채우기 시작", workers.images_fill_logos)
    return _back("images")


@app.post("/site/<site>/images/cleanup")
def site_image_cleanup():
    """Delete images nothing uses (pages, templates, data, other sites) — locally and in GCS."""
    from app.content import imagecleanup
    jobs.start_task("images", "안 쓰는 이미지 정리 시작", imagecleanup.clean)
    return _back("images")


@app.post("/site/<site>/images/sync")
def site_image_sync():
    """Send photos that differ from the site's GCS copy (okadmin's upload), e.g. ones replaced before uploads existed."""
    from app.content import gcsimage
    jobs.start_task("images", "바뀐 사진 사이트 저장소에 올리기 시작", gcsimage.sync)
    return _back("images")


@app.post("/site/<site>/images/places")
def site_image_places():
    """krcampus: fetch Google Places photos for school/university pages that have none."""
    jobs.start_task("images", "빠진 학교·대학 사진 받기 시작", workers.images_places_missing)
    return _back("images")


@app.get("/site/<site>/images/candidates")
def site_image_candidates():
    """Google Places candidate photos for one selected image (the owner picks the right one)."""
    from app.money import costs
    from app.content import placepick
    name = request.args.get("name") or ""
    if snapshot.safe_image(name) is None or not placepick.eligible(name):
        return jsonify({"ok": False, "msg": "이 이미지는 Places 후보를 고를 수 없어요"})
    try:
        out = placepick.candidates(name, request.args.get("q") or "")
    except costs.OverLimit as exc:
        return jsonify({"ok": False, "msg": str(exc)})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"ok": False, "msg": f"후보를 찾지 못했어요 · {str(exc)[:120]}"})
    return jsonify({"ok": True, **out})


@app.get("/site/<site>/images/candidate")
def site_image_candidate():
    from app.content import placepick
    try:
        raw = placepick.thumb(request.args.get("ref") or "")
    except Exception:  # noqa: BLE001 - over the limit / gone: an empty tile
        abort(404)
    resp = app.response_class(raw, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


@app.post("/site/<site>/images/pick")
def site_image_pick():
    from app.content import placepick
    name = request.form.get("name") or ""
    try:
        msg = placepick.apply(name, request.form.get("ref") or "")
    except Exception as exc:  # noqa: BLE001
        return jsonify({"ok": False, "msg": str(exc)[:200]})
    jobs.refresh_snapshot()
    return jsonify({"ok": True, "msg": msg, "name": name})


@app.get("/site/<site>/images/file/<name>")
def site_image_file(name: str):
    path = snapshot.safe_image(name)
    if path is None:
        abort(404)
    return send_file(path, max_age=0)


@app.post("/site/<site>/images")
def site_image_replace():
    name = request.form.get("name") or ""
    path = snapshot.safe_image(name)
    upload = request.files.get("file")
    if path is None or upload is None or not upload.filename:
        abort(400)
    upload.save(path)
    note = workers._gcs_push([path.name])
    jobs.refresh_snapshot()
    if _fetch():
        return jsonify({"ok": True, "msg": f"{path.name}을 내 파일로 바꿨어요" + (f" · {note}" if note else "")})
    return _back("images")


@app.post("/site/<site>/images/redraw")
def site_image_redraw():
    name = request.form.get("name") or ""
    if snapshot.safe_image(name) is None:
        abort(400)
    hint = (request.form.get("hint") or "").strip()[:300]
    jobs.start_task("images", f"{name} AI로 그리기 시작", workers.images_redraw, name, hint)
    return _back("images")


# ---------- 6. 반영 (개발팀) ----------

@app.get("/site/<site>/ship")
def site_ship():
    from app.work import playbook
    if playbook.for_site():   # 개발 탭 대신 「운영」의 개발 플레이북
        return redirect(url_for("site_work"))
    return _render_site("ship", refactor_kinds={k: devwork.KINDS[k] for k in devwork.UI_KINDS}, refactor_areas=devwork.AREAS,
                        refactor_last=devwork.last_result())


@app.post("/site/<site>/ship/issue")
def site_ship_issue():
    hint = (request.form.get("hint") or "").strip()[:300]
    jobs.start_task("issue", "이슈·PR 만들기 시작", workers.issue_pr, hint)
    return _back("ship")


@app.post("/site/<site>/ship/review")
def site_ship_review():
    jobs.start_task("review", "PR 리뷰·머지 시작", workers.review_and_merge)
    return _back("ship")


@app.post("/site/<site>/ship/fix")
def site_ship_fix():
    workers.start_fix_for_review()
    return _back("ship")


@app.post("/site/<site>/ship/push")
def site_ship_push():
    jobs.start_task("push", "PR 브랜치에 푸시 시작", workers.push_fixes)
    return _back("ship")


@app.post("/site/<site>/ship/merge")
def site_ship_merge():
    # after a "고칠 게 있어요" verdict: merge anyway, still 다은
    jobs.start_task("review", "그래도 머지 시작", workers.review_and_merge, True)
    return _back("ship")


@app.post("/site/<site>/ship/refactor")
def site_ship_refactor():
    kind = request.form.get("kind") or "tidy"
    area = request.form.get("area") or "back"
    ask = (request.form.get("ask") or "").strip()[:400]
    hand_off = bool(request.form.get("hand_off"))
    if kind == "optimize":
        jobs.start_task("optimize", "최적화 시작", devwork.optimize, ask, hand_off)
        return _back("ship")
    label = devwork.KINDS.get(kind, ("소스정리",))[0]
    jobs.start_task(devwork.area_task(area), f"{label} 시작", devwork.refactor, kind, area, ask, hand_off)
    return _back("ship")


@app.post("/site/<site>/ship")
def site_ship_run():
    jobs.start_task("deploy", "사이트 올리기 시작", workers.deploy)
    return _back("ship")


@app.post("/site/<site>/tools/restart")
def site_restart():
    """Restart 8091 via start.sh (it stops this server first). Refused while someone is working."""
    import subprocess

    if jobs.any_running():
        return _back("status")
    # WERKZEUG_* would make the new server think it is this server's reloader child (bad fd)
    env = {k: v for k, v in os.environ.items() if not k.startswith("WERKZEUG_")}
    subprocess.Popen(
        ["bash", "-c", f"sleep 1; exec ./start.sh {PORT} >> data/logs/server.log 2>&1"],
        cwd=str(ROOT), start_new_session=True, env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return "<meta http-equiv='refresh' content='4;url=" + url_for("site_status") + "'><p style='font-family:sans-serif'>다시 켜는 중… 4초 뒤에 돌아가요.</p>"


@app.get("/healthz")
def healthz():
    return "ok", 200


# ---------- B1 음악실 (map hotspot → overlay; not a site) ----------

app.config["MUSIC_READY"] = True   # _music_pop.html renders only once these routes are loaded


@app.get("/music/api")
@app.get("/music/api/<channel_id>")
def music_api(channel_id: str = ""):
    """JSON status for one music YouTube channel (calendar · stats · analytics)."""
    from app import music as music_mod

    if not channel_id:
        return jsonify({"channels": music_mod.list_channels()})
    force = request.args.get("force") in ("1", "true", "yes")
    return jsonify(music_mod.channel_status(channel_id, force=force))


def _music_apply_label(channel_id: str, scope: str, video_id: str) -> str:
    from app import music as music_mod

    name = next((c["name"] for c in music_mod.list_channels() if c["id"] == channel_id), channel_id)
    if scope == "title_hooks" or scope == "title_hook":
        what = "제목 훅 " + ("1곡" if video_id else "전체")
    elif scope == "all":
        what = "SEO 전체"
    elif scope == "video":
        what = "SEO 1곡"
    else:
        what = "제목 적용"
    return f"음악실 · {name} · {what}"


def _music_apply_run(channel_id: str, body: dict) -> tuple[dict, int]:
    """Batch or single apply. Returns (result, http_code); the caller wraps JSON + activity line."""
    from app import music as music_mod

    scope = (body.get("scope") or "").strip()  # "video" | "all" | "title_hooks"
    video_id = (body.get("video_id") or "").strip()

    # batch: song unit or whole channel recent list
    if scope in ("video", "all"):
        if scope == "video" and not video_id:
            return {"ok": False, "error": "video_id required"}, 400
        result = music_mod.apply_seo_scope(
            channel_id,
            video_id=video_id if scope == "video" else None,
        )
        return result, (200 if result.get("ok") else 400)

    # title hooks for weak performers
    if scope in ("title_hooks", "title_hook"):
        result = music_mod.apply_title_hooks(
            channel_id,
            video_id=video_id or None,
        )
        return result, (200 if result.get("ok") else 400)

    title = body.get("title")
    description = body.get("description")
    tags = body.get("tags")
    if tags is not None and not isinstance(tags, list):
        return {"ok": False, "error": "tags must be a list"}, 400
    result = music_mod.apply_seo_fix(
        channel_id,
        video_id,
        title=title if isinstance(title, str) else None,
        description=description if isinstance(description, str) else None,
        tags=tags,
    )
    return result, (200 if result.get("ok") else 400)


@app.route("/music/api/<channel_id>/seo/apply", methods=["POST"])
def music_seo_apply(channel_id: str):
    """Apply title/description/tags patch — one field, one video, or scope batch.

    Shows up in 「지금 · 이벤트」 while it runs; an unexpected error comes back as JSON (500), not HTML.
    """
    from app.music import activity as music_activity

    body = request.get_json(silent=True) or {}
    scope = (body.get("scope") or "").strip()
    video_id = (body.get("video_id") or "").strip()
    label = _music_apply_label(channel_id, scope, video_id)
    key = music_activity.begin(label)
    try:
        result, code = _music_apply_run(channel_id, body)
    except Exception as exc:  # noqa: BLE001
        app.logger.exception("music apply failed: %s %s", channel_id, scope)
        music_activity.end(key, f"{label} · 실패: {str(exc)[:80]}", "wait")
        return jsonify({"ok": False, "error": "음악실 적용 중 오류가 났어요. 잠시 뒤 다시 눌러 주세요."}), 500

    failed = len(result.get("errors") or [])
    if result.get("ok") or result.get("applied_count"):
        if "applied_count" in result:
            tail = f"적용 {int(result.get('applied_count') or 0)}곡" + (f" · 실패 {failed}" if failed else "")
        else:
            tail = "완료"
        music_activity.end(key, f"{label} 끝 · {tail}", "done" if not failed else "wait")
    else:
        music_activity.end(key, f"{label} 실패 · {result.get('error') or '적용 없음'}"[:120], "wait")
    return jsonify(result), code


@app.context_processor
def _music_globals():
    from app.music.status import list_channels

    return {"music_channels": list_channels()}



# 자동 공통화·소스정리: only in the serving process (the reloader's parent only watches files).
if os.environ.get("WERKZEUG_RUN_MAIN") == "true" or os.environ.get("NEXT_AUTODEV") == "1":
    autodev.start_loop()
    affsync.start_loop()   # 어필리에이트: every few hours
    from app.work import autoship
    from app.work import workqueue
    autoship.start_loop()  # 자동 진행: PR → review → merge → deploy
    workqueue.start_loop()  # 실행 큐: 회의·할 일 순서대로 시작
    from app.work import watchdog
    watchdog.start_loop()   # 자가 점검: 멈춘 루프 다시 띄우기 · 같은 실패 반복 차단
