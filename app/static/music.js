/* B1 music room overlay — channel tabs + month calendar / stats / analytics */
(function () {
  const API = window.MUSIC_API || "/music/api";
  let cur = (window.MUSIC_CHANNELS && window.MUSIC_CHANNELS[0] && window.MUSIC_CHANNELS[0].id) || "absorb";
  let cache = {};
  let loading = false;
  let bound = false;
  let calYear = null;
  let calMonth = null; // 0-11
  let lastData = null;

  const DOW = ["월", "화", "수", "목", "금", "토", "일"]; // Monday-first

  function el(id) {
    return document.getElementById(id);
  }

  function open() {
    const pop = el("music-pop");
    if (!pop) return;
    if (pop.parentElement !== document.body) document.body.appendChild(pop);
    pop.hidden = false;
    document.body.classList.add("music-pop-open");
    load(cur);
  }
  function close() {
    const pop = el("music-pop");
    if (!pop) return;
    pop.hidden = true;
    document.body.classList.remove("music-pop-open");
  }

  function fmt(n) {
    if (n == null || n === "") return "—";
    const x = Number(n);
    if (Number.isNaN(x)) return String(n);
    return x.toLocaleString("ko-KR");
  }
  function pct(v) {
    if (v == null) return "—";
    const x = Number(v);
    if (Number.isNaN(x)) return "—";
    return (x * 100).toFixed(2) + "%";
  }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function shortTitle(title) {
    return String(title || "")
      .replace(/\s*[|｜].*$/, "")
      .replace(/\s*#Shorts.*$/i, "")
      .replace(/\s*Short$/i, "")
      .trim();
  }

  function parseWhen(when) {
    // "2026-11-28 15:00"
    const m = String(when || "").match(/(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2})/);
    if (!m) return null;
    return {
      y: +m[1],
      mo: +m[2] - 1,
      d: +m[3],
      hm: `${m[4]}:${m[5]}`,
      key: `${m[1]}-${m[2]}-${m[3]}`,
    };
  }

  function ensureCalMonth(rows) {
    if (calYear != null && calMonth != null) return;
    const now = new Date();
    let y = now.getFullYear();
    let m = now.getMonth();
    for (const r of rows || []) {
      const p = parseWhen(r.when);
      if (p) {
        y = p.y;
        m = p.mo;
        break;
      }
    }
    calYear = y;
    calMonth = m;
  }

  function shiftMonth(delta) {
    if (calYear == null) return;
    calMonth += delta;
    while (calMonth < 0) {
      calMonth += 12;
      calYear -= 1;
    }
    while (calMonth > 11) {
      calMonth -= 12;
      calYear += 1;
    }
    if (lastData) render(lastData);
  }

  function buildCalendar(rows) {
    ensureCalMonth(rows);
    const y = calYear;
    const m = calMonth;
    const byDay = {};
    for (const r of rows || []) {
      const p = parseWhen(r.when);
      if (!p || p.y !== y || p.mo !== m) continue;
      (byDay[p.d] || (byDay[p.d] = [])).push({ ...r, hm: p.hm });
    }
    Object.keys(byDay).forEach((d) => byDay[d].sort((a, b) => a.hm.localeCompare(b.hm)));

    const first = new Date(y, m, 1);
    // JS getDay(): 0=Sun … convert to Mon=0
    let start = (first.getDay() + 6) % 7;
    const daysInMonth = new Date(y, m + 1, 0).getDate();
    const today = new Date();
    const todayKey =
      today.getFullYear() === y && today.getMonth() === m ? today.getDate() : -1;

    const head =
      `<div class="mcal-head">` +
      `<button type="button" class="mcal-nav" data-mcal="-1" aria-label="이전 달">‹</button>` +
      `<b>${y}년 ${m + 1}월</b>` +
      `<button type="button" class="mcal-nav" data-mcal="1" aria-label="다음 달">›</button>` +
      `</div>` +
      `<div class="mcal-dow">${DOW.map((d) => `<span>${d}</span>`).join("")}</div>`;

    const cells = [];
    for (let i = 0; i < start; i++) cells.push(`<div class="mcal-day empty"></div>`);
    for (let d = 1; d <= daysInMonth; d++) {
      const items = byDay[d] || [];
      const chips = items
        .map((it) => {
          const cls = it.kind === "Shorts" ? "short" : "full";
          const tip = `${it.kind} ${it.hm} · ${it.title}`;
          const label = `${it.kind === "Shorts" ? "S" : "본"} ${it.hm}`;
          const inner = `<span class="mcal-chip ${cls}" title="${esc(tip)}">${esc(label)}<em>${esc(shortTitle(it.title))}</em></span>`;
          return it.url
            ? `<a class="mcal-chip-a" href="${esc(it.url)}" target="_blank" rel="noopener">${inner}</a>`
            : inner;
        })
        .join("");
      const on = d === todayKey ? " today" : "";
      const has = items.length ? " has" : "";
      cells.push(
        `<div class="mcal-day${on}${has}"><span class="mcal-num">${d}</span><div class="mcal-items">${chips}</div></div>`
      );
    }
    while (cells.length % 7) cells.push(`<div class="mcal-day empty"></div>`);

    const count = Object.values(byDay).reduce((n, a) => n + a.length, 0);
    const foot = count
      ? `<p class="hint mcal-foot">이달 예약 ${count}건 · S=Shorts · 본=본편 · 클릭하면 영상</p>`
      : `<p class="hint mcal-foot">이달에 잡힌 예약이 없어요. 옆 달로 넘겨 보세요.</p>`;

    return (
      `<div class="mcal" data-mcal-root>` +
      head +
      `<div class="mcal-grid">${cells.join("")}</div>` +
      foot +
      `</div>`
    );
  }

  function wireCalendar() {
    const root = document.querySelector("[data-mcal-root]");
    if (!root) return;
    root.querySelectorAll("[data-mcal]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.preventDefault();
        shiftMonth(Number(btn.getAttribute("data-mcal")) || 0);
      });
    });
  }

  function buildPerformance(perf) {
    if (!perf || !perf.ok) return "";
    const n = perf.issue_count || 0;
    const zero = perf.zero_views || 0;
    const hookable = perf.hookable || 0;
    if (!n) {
      return (
        `<section class="music-sec" id="music-perf">` +
        `<h3>조회 · 노출</h3>` +
        `<p class="hint">공개 ${perf.checked || 0}개 점검 · 약한 영상 없음` +
        (zero ? ` · 조회 0 ${zero}개는 공개 직후라 아직 안 넣음` : "") +
        `</p>` +
        `<p class="hint">${esc(perf.note || "")}</p></section>`
      );
    }
    const seen = {};
    const rows = (perf.issues || [])
      .map((it, idx) => {
        const kind = it.is_short ? "S" : "본";
        const kindCls = it.is_short ? "short" : "full";
        const name = it.short_title || shortTitle(it.title) || it.title || it.video_id;
        const sev = it.severity === "warn" ? "warn" : "info";
        const metrics = [];
        metrics.push(`조회 ${fmt(it.views)}`);
        if (it.impressions != null) metrics.push(`노출 ${fmt(it.impressions)}`);
        if (it.ctr != null) metrics.push(`CTR ${(Number(it.ctr) * 100).toFixed(1)}%`);
        if (it.age_days != null) metrics.push(`${it.age_days}일`);
        const sug = (it.title_suggest || "").trim();
        // one apply control per video
        const firstForVid = sug && !seen[it.video_id];
        if (firstForVid) seen[it.video_id] = 1;
        const sugBlock = sug
          ? `<div class="mpf-sug"><code>${esc(sug)}</code>` +
            (firstForVid
              ? `<button type="button" class="mse-apply mpf-apply" data-perf="${idx}">제목 적용</button>`
              : "") +
            `</div>`
          : "";
        return (
          `<article class="mpf-vid ${sev}">` +
          `<header>` +
          `<span class="mk ${kindCls}">${kind}</span>` +
          `<a href="${esc(it.url)}" target="_blank" rel="noopener" title="${esc(it.title)}">${esc(name)}</a>` +
          `<span class="mpf-meta">${esc(metrics.join(" · "))}</span>` +
          (it.studio
            ? `<a class="mpf-studio" href="${esc(it.studio)}" target="_blank" rel="noopener">편집</a>`
            : "") +
          (it.analytics_studio
            ? `<a class="mpf-studio" href="${esc(it.analytics_studio)}" target="_blank" rel="noopener">통계</a>`
            : "") +
          `</header>` +
          `<p class="mpf-msg">${esc(it.message)}</p>` +
          (it.tip ? `<p class="mpf-tip">${esc(it.tip)}</p>` : "") +
          sugBlock +
          `</article>`
        );
      })
      .join("");
    return (
      `<section class="music-sec" id="music-perf">` +
      `<div class="mse-top">` +
      `<h3>조회 · 노출 약한 영상 <em class="mse-badge">${n}</em></h3>` +
      (hookable
        ? `<button type="button" class="mse-all" id="music-perf-all">제목 훅 전체 적용 (${hookable})</button>`
        : "") +
      `</div>` +
      `<p class="hint">곡명 유지 · 분위기 태그만 추가 · 썸네일은 Studio · 재생성 없음</p>` +
      `<p class="hint mse-status" id="music-perf-status"></p>` +
      `<div class="mpf-wrap">${rows}</div>` +
      `</section>`
    );
  }

  function setPerfBusy(on, label) {
    const root = el("music-perf");
    if (!root) return;
    root.querySelectorAll("button").forEach((b) => {
      b.disabled = !!on;
    });
    const st = el("music-perf-status");
    if (st) st.textContent = on ? label || "적용 중…" : "";
  }

  function wirePerformance() {
    const root = el("music-perf");
    if (!root) return;

    async function afterOk(data) {
      if (data && data.channel) {
        cache[cur] = data.channel;
        render(data.channel);
        return;
      }
      delete cache[cur];
      await load(cur, false);
    }

    root.querySelectorAll(".mpf-apply").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.getAttribute("data-perf"));
        const it =
          lastData && lastData.performance && lastData.performance.issues
            ? lastData.performance.issues[idx]
            : null;
        if (!it || !it.video_id || !it.title_suggest) return;
        if (!confirm(`제목을 이렇게 바꿀까요?\n\n${it.title_suggest}`)) return;
        setPerfBusy(true, "제목 적용 중…");
        try {
          const data = await postSeoApply({
            scope: "title_hooks",
            video_id: it.video_id,
          });
          if (!data.ok && !(data.applied_count > 0)) {
            alert(data.error || "적용 실패");
            setPerfBusy(false);
            return;
          }
          await afterOk(data);
        } catch (e) {
          alert((e && e.message) || "네트워크 오류");
          setPerfBusy(false);
        }
      });
    });

    const allBtn = el("music-perf-all");
    if (allBtn) {
      allBtn.addEventListener("click", async () => {
        if (!confirm("약한 영상 제목 훅을 전부 적용할까요? (곡명 유지 · 분위기 태그만)")) return;
        setPerfBusy(true, "제목 훅 전체 적용 중…");
        try {
          const data = await postSeoApply({ scope: "title_hooks" });
          if (!data.ok && !(data.applied_count > 0)) {
            alert(data.error || "적용 실패");
            setPerfBusy(false);
            return;
          }
          setPerfBusy(true, `적용 ${data.applied_count || 0}곡`);
          await afterOk(data);
        } catch (e) {
          alert((e && e.message) || "네트워크 오류");
          setPerfBusy(false);
        }
      });
    }
  }

  const SEO_APPLY_CODES = {
    title_starful: 1,
    title_channel: 1,
    title_shorts_tag: 1,
    short_no_full_link: 1,
    desc_no_channel: 1,
    no_tags: 1,
  };

  function seoCanApply(it) {
    return !!(it && it.suggest && SEO_APPLY_CODES[it.code]);
  }

  async function postSeoApply(payload) {
    const res = await fetch(`${API}/${encodeURIComponent(cur)}/seo/apply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    return res.json();
  }

  function setSeoBusy(on, label) {
    const root = el("music-seo");
    if (!root) return;
    root.querySelectorAll("button").forEach((b) => {
      b.disabled = !!on;
    });
    const st = el("music-seo-status");
    if (st) st.textContent = on ? label || "적용 중…" : "";
  }

  function buildSeo(seo) {
    if (!seo || !seo.ok) return "";
    const n = seo.issue_count || 0;
    const issues = seo.issues || [];
    if (!n) {
      return (
        `<section class="music-sec"><h3>SEO · 고칠 영상</h3>` +
        `<p class="hint">최근 ${seo.checked || 0}개 점검 · 고칠 것 없음</p>` +
        `<p class="hint">${esc(seo.note || "")}</p></section>`
      );
    }
    // group by video_id
    const groups = {};
    const order = [];
    for (const it of issues) {
      const id = it.video_id || "_";
      if (!groups[id]) {
        groups[id] = { meta: it, items: [] };
        order.push(id);
      }
      groups[id].items.push(it);
    }
    const songCount = order.length;
    const rows = order
      .map((id) => {
        const g = groups[id];
        const m = g.meta;
        const kind = m.is_short ? "S" : "본";
        const kindCls = m.is_short ? "short" : "full";
        const name = shortTitle(m.title) || m.title || id;
        const fixable = g.items.some(seoCanApply);
        const lis = g.items
          .map((it) => {
            const sev = it.severity === "warn" ? "warn" : "info";
            const suggest = (it.suggest || "").trim();
            const globalIdx = issues.indexOf(it);
            const applyBtn = seoCanApply(it)
              ? `<button type="button" class="mse-apply" data-issue="${globalIdx}">적용</button>`
              : "";
            const sugBlock = suggest
              ? `<div class="mse-sug"><code>${esc(suggest.length > 180 ? suggest.slice(0, 180) + "…" : suggest)}</code>${applyBtn}</div>`
              : "";
            return (
              `<li class="mse-item ${sev}">` +
              `<span class="mse-msg">${esc(it.message)}</span>` +
              sugBlock +
              `</li>`
            );
          })
          .join("");
        return (
          `<article class="mse-vid">` +
          `<header>` +
          `<span class="mk ${kindCls}">${kind}</span>` +
          `<a href="${esc(m.url)}" target="_blank" rel="noopener" title="${esc(m.title)}">${esc(name)}</a>` +
          `<span class="mse-views">${fmt(m.views)}</span>` +
          (fixable
            ? `<button type="button" class="mse-song" data-vid="${esc(id)}">이 곡 적용</button>`
            : "") +
          (m.studio
            ? `<a class="mse-studio" href="${esc(m.studio)}" target="_blank" rel="noopener">Studio</a>`
            : "") +
          `</header>` +
          `<ul class="mse-list">${lis}</ul>` +
          `</article>`
        );
      })
      .join("");
    return (
      `<section class="music-sec" id="music-seo">` +
      `<div class="mse-top">` +
      `<h3>SEO · 고칠 영상 <em class="mse-badge">${n}</em></h3>` +
      `<button type="button" class="mse-all" id="music-seo-all">전체 적용 (${songCount}곡)</button>` +
      `</div>` +
      `<p class="hint">메타(제목·설명·태그)만 · 음원/영상 재생성 없음 · 곡/전체는 합쳐서 한 번에 수정</p>` +
      `<p class="hint mse-status" id="music-seo-status"></p>` +
      `<div class="mse-wrap">${rows}</div>` +
      `</section>`
    );
  }

  function wireSeo() {
    const root = el("music-seo");
    if (!root) return;

    async function afterOk(data) {
      if (data && data.channel) {
        cache[cur] = data.channel;
        render(data.channel);
        return;
      }
      delete cache[cur];
      await load(cur, false);
    }

    root.querySelectorAll(".mse-apply").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.getAttribute("data-issue"));
        const it =
          lastData && lastData.seo && lastData.seo.issues
            ? lastData.seo.issues[idx]
            : null;
        if (!it || !seoCanApply(it)) return;
        const label =
          it.field === "title" ? "제목" : it.field === "tags" ? "태그" : "설명";
        if (!confirm(`이 영상 ${label}을 제안대로 고칠까요?`)) return;
        setSeoBusy(true, "적용 중…");
        try {
          const payload = { video_id: it.video_id };
          if (it.field === "title") payload.title = it.suggest;
          if (it.field === "description") payload.description = it.suggest;
          if (it.field === "tags") {
            payload.tags = Array.isArray(it.suggest_tags)
              ? it.suggest_tags
              : String(it.suggest || "")
                  .split(",")
                  .map((s) => s.trim())
                  .filter(Boolean);
          }
          const data = await postSeoApply(payload);
          if (!data.ok) {
            alert(data.error || "적용 실패");
            setSeoBusy(false);
            return;
          }
          await afterOk(data);
        } catch (e) {
          alert((e && e.message) || "네트워크 오류");
          setSeoBusy(false);
        }
      });
    });

    root.querySelectorAll(".mse-song").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const vid = btn.getAttribute("data-vid");
        if (!vid) return;
        if (!confirm("이 곡의 고칠 메타를 모두 적용할까요?")) return;
        setSeoBusy(true, "이 곡 적용 중…");
        try {
          const data = await postSeoApply({ scope: "video", video_id: vid });
          if (!data.ok && !(data.applied_count > 0)) {
            alert((data.errors && data.errors[0] && data.errors[0].error) || data.error || "적용 실패");
            setSeoBusy(false);
            return;
          }
          await afterOk(data);
        } catch (e) {
          alert((e && e.message) || "네트워크 오류");
          setSeoBusy(false);
        }
      });
    });

    const allBtn = el("music-seo-all");
    if (allBtn) {
      allBtn.addEventListener("click", async () => {
        if (!confirm("이 채널 최근 목록에서 고칠 메타를 전부 적용할까요?")) return;
        setSeoBusy(true, "전체 적용 중…");
        try {
          const data = await postSeoApply({ scope: "all" });
          if (!data.ok && !(data.applied_count > 0)) {
            alert(data.error || "적용 실패");
            setSeoBusy(false);
            return;
          }
          const msg =
            `적용 ${data.applied_count || 0}곡` +
            (data.skipped ? ` · 건너뜀 ${data.skipped}` : "") +
            ((data.errors || []).length ? ` · 실패 ${(data.errors || []).length}` : "");
          setSeoBusy(true, msg);
          await afterOk(data);
        } catch (e) {
          alert((e && e.message) || "네트워크 오류");
          setSeoBusy(false);
        }
      });
    }
  }

  function buildViewsTable(rows) {
    const list = (rows || [])
      .slice()
      .sort((a, b) => (b.views || 0) - (a.views || 0))
      .slice(0, 12);
    if (!list.length) return '<p class="hint">영상 없음</p>';
    const max = Math.max(...list.map((r) => r.views || 0), 1);
    const body = list
      .map((r, i) => {
        const views = r.views || 0;
        const pctBar = Math.max(4, Math.round((views / max) * 100));
        const kind = r.is_short ? "S" : "본";
        const kindCls = r.is_short ? "short" : "full";
        const name = shortTitle(r.title) || r.title || "(제목 없음)";
        return (
          `<tr>` +
          `<td class="mv-rank">${i + 1}</td>` +
          `<td class="mv-kind"><span class="mk ${kindCls}">${kind}</span></td>` +
          `<td class="mv-title"><a href="${esc(r.url)}" target="_blank" rel="noopener" title="${esc(r.title)}">${esc(name)}</a>` +
          `<div class="mv-bar" aria-hidden="true"><i style="width:${pctBar}%"></i></div></td>` +
          `<td class="mv-views">${fmt(views)}</td>` +
          `</tr>`
        );
      })
      .join("");
    return (
      `<div class="mv-wrap">` +
      `<table class="mv-table">` +
      `<thead><tr><th>#</th><th></th><th>제목</th><th>조회</th></tr></thead>` +
      `<tbody>${body}</tbody>` +
      `</table>` +
      `<p class="hint">업로드 목록 기준 · 조회 많은 순 · S=Shorts</p>` +
      `</div>`
    );
  }

  function render(data) {
    const body = el("music-pop-body");
    const meta = el("music-pop-meta");
    if (!body) return;
    lastData = data;
    if (!data) {
      body.innerHTML = '<p class="hint warn">불러오지 못했어요.</p>';
      return;
    }
    if (!data.ok) {
      body.innerHTML =
        `<p class="hint warn">${esc(data.error || "토큰·API 오류")}</p>` +
        (data.upcoming && data.upcoming.length
          ? `<section class="music-sec"><h3>운영 달력</h3>${buildCalendar(data.upcoming)}</section>`
          : "") +
        (data.url
          ? `<p class="music-links"><a href="${esc(data.url)}" target="_blank" rel="noopener">채널 열기</a></p>`
          : "");
      if (meta) meta.textContent = `${data.name || cur} · 오류`;
      wireCalendar();
      return;
    }

    if (meta) meta.textContent = `${data.name} ${data.handle || ""} · ${data.fetched_at || ""}`;
    const st = data.stats || {};
    const an = data.analytics || {};
    const totals = an.totals || {};

    const recentHtml = buildViewsTable(data.recent || []);

    let analyticsHtml;
    if (an.ok) {
      analyticsHtml =
        `<div class="music-stats">` +
        `<div><dt>28일 조회</dt><dd>${fmt(totals.views)}</dd></div>` +
        `<div><dt>시청(분)</dt><dd>${fmt(totals.watch_minutes)}</dd></div>` +
        `<div><dt>평균 시청(초)</dt><dd>${fmt(totals.avg_view_duration_sec)}</dd></div>` +
        `<div><dt>구독 +/-</dt><dd>+${fmt(totals.subs_gained)} / −${fmt(totals.subs_lost)}</dd></div>` +
        `<div><dt>노출</dt><dd>${fmt(totals.impressions)}</dd></div>` +
        `<div><dt>CTR</dt><dd>${pct(totals.ctr)}</dd></div>` +
        `</div>` +
        `<p class="hint">${esc((an.range && an.range.start) || "")} ~ ${esc((an.range && an.range.end) || "")}</p>`;
    } else if (an.need_scope) {
      analyticsHtml =
        `<p class="hint">Studio 통계(노출·CTR·시청시간)는 <b>별도 권한</b>이 필요해요.</p>` +
        `<p class="hint">지금 토큰은 업로드·목록용이라 구독·조회·예약만 보여요. 통계까지 보려면 YouTube에 한 번 더 로그인해서 권한을 열어 주면 됩니다.</p>`;
    } else {
      analyticsHtml = `<p class="hint warn">${esc(an.error || "Analytics를 못 받았어요")}</p>`;
    }

    body.innerHTML =
      `<section class="music-sec"><h3>채널</h3>` +
      `<div class="music-stats">` +
      `<div><dt>구독</dt><dd>${fmt(st.subs)}</dd></div>` +
      `<div><dt>총 조회</dt><dd>${fmt(st.views)}</dd></div>` +
      `<div><dt>영상</dt><dd>${fmt(st.videos)}</dd></div>` +
      `<div><dt>개설</dt><dd>${esc(data.created || "—")}</dd></div>` +
      `</div>` +
      `<p class="hint">${esc(data.rhythm || "")}</p></section>` +
      `<section class="music-sec"><h3>운영 달력</h3>${buildCalendar(data.upcoming)}</section>` +
      `<section class="music-sec"><h3>Analytics (28일)</h3>${analyticsHtml}</section>` +
      `<section class="music-sec"><h3>영상 조회수</h3>${recentHtml}</section>` +
      buildPerformance(data.performance) +
      buildSeo(data.seo) +
      `<p class="music-links">` +
      (data.studio
        ? `<a href="${esc(data.studio)}" target="_blank" rel="noopener">YouTube Studio</a>`
        : "") +
      (data.url ? ` · <a href="${esc(data.url)}" target="_blank" rel="noopener">채널</a>` : "") +
      ` · <button type="button" class="linkish" id="music-refresh">다시 불러오기</button>` +
      `</p>`;

    const ref = el("music-refresh");
    if (ref) ref.onclick = () => load(cur, true);
    wireCalendar();
    wirePerformance();
    wireSeo();
  }

  async function load(id, force) {
    cur = id;
    // reset month so first upcoming month of this channel shows
    calYear = null;
    calMonth = null;
    document.querySelectorAll(".music-tab").forEach((b) => {
      const on = b.dataset.musicCh === id;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    if (!force && cache[id]) {
      render(cache[id]);
      return;
    }
    if (loading) return;
    loading = true;
    const body = el("music-pop-body");
    if (body) body.innerHTML = '<p class="hint">불러오는 중…</p>';
    try {
      const q = force ? "?force=1" : "";
      const res = await fetch(`${API}/${encodeURIComponent(id)}${q}`);
      const data = await res.json();
      cache[id] = data;
      render(data);
    } catch (e) {
      if (body) body.innerHTML = `<p class="hint warn">네트워크 오류 · ${esc(e && e.message)}</p>`;
    } finally {
      loading = false;
    }
  }

  function bind() {
    if (bound) return;
    const pop = el("music-pop");
    if (!pop) return;
    bound = true;

    document.addEventListener("click", (ev) => {
      const hot = ev.target.closest("#music-room-hot");
      if (!hot) return;
      ev.preventDefault();
      ev.stopPropagation();
      open();
    });

    const xBtn = el("music-pop-x");
    if (xBtn) xBtn.addEventListener("click", close);
    pop.addEventListener("click", (ev) => {
      if (ev.target === pop) close();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !pop.hidden) close();
    });
    pop.querySelectorAll(".music-tab").forEach((b) => {
      b.addEventListener("click", () => load(b.dataset.musicCh));
    });

    try {
      const u = new URL(location.href);
      const m = u.searchParams.get("music");
      if (m) {
        cur = m;
        open();
      }
    } catch (_) {}
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})();
