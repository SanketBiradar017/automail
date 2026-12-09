/* Analytics insights: period comparison, unanswered emails, failure & bounce analysis,
   follow-up suggestions, AI insights. All data comes from /api/analytics/{compare,unanswered,failures,
   recommendations,ai-insights}; nothing is computed or invented here. */

(function () {
    const $ = (id) => document.getElementById(id);
    const esc = (v) => escapeHtml(String(v ?? ""));
    const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    const S = {
        tab: "unanswered", section: "awaiting", q: "", minAge: 0, page: 1,
        loadId: 0, ai: null, aiBusy: false,
    };
    const SECTIONS = [["awaiting", "Awaiting reply"], ["overdue", "Overdue follow-ups"], ["due", "Follow-ups due"], ["replied", "Replied"]];
    const METRIC_LABELS = { sent: "Sent", delivered: "Delivered", replied: "Replied", bounce_rate: "Bounce rate", reply_rate: "Reply rate" };

    const utc = (iso) => (iso ? new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z") : null);
    const when = (iso) => { const d = utc(iso); return d ? d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—"; };
    const day = (iso) => new Date(iso + "T00:00:00").toLocaleDateString([], { month: "short", day: "numeric" });
    const span = (r) => (r.start === r.end ? day(r.start) : `${day(r.start)} – ${day(r.end)}`);
    const age = (d) => (d === null || d === undefined ? "" : d < 1 ? "today" : `${Math.floor(d)}d ago`);

    function params(extra = {}) {
        const range = document.querySelector("#egRange .active")?.dataset.r || "30d";
        const p = new URLSearchParams({ range, tz: TZ, ...extra });
        if (range === "custom") { p.set("start", $("egStart").value); p.set("end", $("egEnd").value); }
        return p;
    }

    async function api(url, opts) {
        const r = await fetch(url, opts);
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(extractErrorMessage(d, `Request failed (${r.status}).`));
        return d;
    }

    const body = () => $("insBody");
    const loading = (msg = "Loading…") => { body().innerHTML = `<div class="an-empty ins-state"><span class="ins-spin" aria-hidden="true"></span>${esc(msg)}</div>`; };
    const empty = (title, hint = "") => `<div class="an-empty ins-state"><strong>${esc(title)}</strong>${hint ? `<span>${esc(hint)}</span>` : ""}</div>`;
    const errorBox = (msg, retry) => `<div class="an-empty ins-state ins-error" role="alert"><strong>Couldn't load this</strong><span>${esc(msg)}</span>${retry ? `<button type="button" class="secondary an-btn" data-act="${retry}">Try again</button>` : ""}</div>`;

    /* ---------- 1. comparison strip ---------- */

    function fmtVal(k, v) { return v === null || v === undefined ? "—" : k.endsWith("_rate") ? `${v}%` : String(v); }

    function renderCompare(d) {
        const m = d.metrics;
        const cells = Object.keys(METRIC_LABELS).map((k) => {
            const x = m[k];
            let delta;
            if (x.change_pts !== null && (k.endsWith("_rate"))) {
                const pts = x.change_pts;
                delta = pts === 0 ? "no change" : `${pts > 0 ? "+" : ""}${pts} pts`;
                if (x.change_pct !== null && pts !== 0) delta += ` (${x.change_pct > 0 ? "+" : ""}${x.change_pct}%)`;
            } else if (x.change_pct !== null) {
                delta = x.change_pct === 0 ? "no change" : `${x.change_pct > 0 ? "+" : ""}${x.change_pct}%`;
            } else {
                delta = "no earlier data";
            }
            const arrow = x.direction === "up" ? "▲" : x.direction === "down" ? "▼" : "";
            return `<div class="ins-cmp tone-${d.comparable ? x.tone : "neutral"}">
                <span class="ins-cmp-k">${METRIC_LABELS[k]}</span>
                <strong>${fmtVal(k, x.current)}</strong>
                <span class="ins-cmp-d">${d.comparable || x.change_pct !== null ? `${arrow} ` : ""}${esc(delta)}</span>
                <span class="ins-cmp-p">was ${fmtVal(k, x.previous)}</span></div>`;
        }).join("");
        $("insCompare").innerHTML = `<div class="ins-cmp-head"><h4>vs previous period</h4>
            <span class="eg-note">${esc(span(d.current_range))} compared with ${esc(span(d.previous_range))}</span></div>
            <div class="ins-cmp-grid">${cells}</div>
            ${d.note ? `<p class="ins-hint">${esc(d.note)}</p>` : ""}
            <p class="ins-hint">${esc(d.maturity_note)}</p>`;
    }

    async function loadCompare() {
        const box = $("insCompare");
        if (!box) return;
        try { renderCompare(await api(`/api/analytics/compare?${params()}`)); }
        catch (e) { box.innerHTML = `<p class="ins-hint ins-error-text">Comparison unavailable: ${esc(e.message)}</p>`; }
    }

    /* ---------- tab loading ---------- */

    async function loadTab() {
        const id = ++S.loadId;
        const stale = () => id !== S.loadId;
        const t = S.tab;
        if (t === "ai") { renderAi(); return; }
        loading();
        try {
            if (t === "unanswered") {
                const d = await api(`/api/analytics/unanswered?${params({ section: S.section, q: S.q, min_age_days: S.minAge, page: S.page, limit: 25 })}`);
                if (!stale()) renderUnanswered(d);
            } else if (t === "failures") {
                const d = await api(`/api/analytics/failures?${params()}`);
                if (!stale()) renderFailures(d);
            } else if (t === "followups") {
                const d = await api("/api/analytics/recommendations");
                if (!stale()) renderRecs(d);
            }
        } catch (e) {
            if (!stale()) body().innerHTML = errorBox(e.message, "reload");
        }
    }

    function reloadAll() {
        if ($("egRange").querySelector(".active")?.dataset.r === "custom" && (!$("egStart").value || !$("egEnd").value)) return;
        loadCompare(); loadTab();
    }

    /* ---------- 2. unanswered ---------- */

    function followupBadge(f) { return f ? `<span class="ins-pill">Follow-up ${esc(f.status)}</span>` : ""; }
    const gmail = (u) => (u ? `<a class="ins-link" href="${esc(u)}" target="_blank" rel="noopener">Open thread ↗</a>` : "");

    function renderUnanswered(d) {
        const c = d.counts;
        const tabs = SECTIONS.map(([k, label]) => `<button type="button" class="ins-chip${S.section === k ? " active" : ""}" data-sec="${k}">${label} <b>${c[k]}</b></button>`).join("");
        const rows = d.items.map((x) => {
            if (x.kind === "followup") {
                const late = x.overdue_hours > 0 ? `<span class="ins-pill warn">${x.overdue_hours >= 48 ? Math.floor(x.overdue_hours / 24) + "d" : Math.round(x.overdue_hours) + "h"} overdue</span>` : "";
                return `<tr><td><div class="ins-who">${esc(x.name || x.recipient)}</div><div class="ins-sub">${esc(x.recipient)}</div></td>
                    <td>${esc(x.subject)}</td>
                    <td>${when(x.due_at)} ${late}</td>
                    <td>${esc(x.follow_ups_sent)}/${esc(x.max_follow_ups)} sent · ${esc(x.status)}${x.last_error ? `<div class="ins-sub ins-error-text">${esc(x.last_error)}</div>` : ""}</td>
                    <td>${gmail(x.gmail_url)}</td></tr>`;
            }
            const stamp = S.section === "replied" ? `Replied ${when(x.replied_at)}` : `Sent ${when(x.sent_at)} <span class="ins-sub">${age(x.age_days)}</span>`;
            return `<tr><td><div class="ins-who">${esc(x.name || x.recipient)}</div><div class="ins-sub">${esc(x.recipient)}</div></td>
                <td>${esc(x.subject)}</td><td>${stamp}</td><td>${followupBadge(x.followup) || "—"}</td><td>${gmail(x.gmail_url)}</td></tr>`;
        }).join("");
        const isSeq = S.section === "overdue" || S.section === "due";
        const head = isSeq ? ["Recipient", "Subject", "Due", "Progress", ""] : ["Recipient", "Subject", S.section === "replied" ? "Reply" : "Sent", "Follow-up", ""];
        const filters = S.section === "awaiting"
            ? `<select id="insMinAge" aria-label="Minimum age"><option value="0">Any age</option><option value="1">1+ days</option><option value="3">3+ days</option><option value="7">7+ days</option><option value="14">14+ days</option></select>` : "";
        body().innerHTML = `<div class="ins-bar"><div class="ins-chips">${tabs}</div>
            <div class="ins-filters"><input id="insQ" type="search" placeholder="Search recipient or subject" value="${esc(S.q)}" aria-label="Search">${filters}</div></div>
            ${d.items.length ? `<div class="ins-scroll"><table class="an-table ins-table"><thead><tr>${head.map(h => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>
              <div class="ins-foot"><span>${d.total} total${d.total > S.page * d.limit ? ` · showing ${S.page * d.limit}` : ""}</span>
              ${d.total > S.page * d.limit ? `<button type="button" class="secondary an-btn" data-act="more">Show more</button>` : ""}</div>`
            : empty(S.q || S.minAge ? "Nothing matches those filters" : emptyTitle(S.section), emptyHint(S.section))}
            <p class="ins-hint">${esc(d.note)} Overdue means more than ${d.overdue_after_hours}h past the scheduled time.</p>`;
        const q = $("insQ"); if (q) q.addEventListener("input", debounce(() => { S.q = q.value.trim(); S.page = 1; loadTab(); }, 300));
        const m = $("insMinAge"); if (m) { m.value = String(S.minAge); m.addEventListener("change", () => { S.minAge = Number(m.value); S.page = 1; loadTab(); }); }
        const qi = $("insQ"); if (qi && document.activeElement === document.body && S.q) { qi.focus(); qi.setSelectionRange(qi.value.length, qi.value.length); }
    }
    const emptyTitle = (s) => ({ awaiting: "No emails are waiting for a reply", overdue: "No overdue follow-ups", due: "No follow-ups are due", replied: "No replies in this range" }[s]);
    const emptyHint = (s) => ({ awaiting: "Everything sent in this range has been answered or bounced.", overdue: "Scheduled follow-ups are going out on time.", due: "Nothing is scheduled to go out right now.", replied: "Replies show up here once recipients answer." }[s]);
    function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

    /* ---------- 3. failures ---------- */

    function renderFailures(d) {
        const t = d.totals;
        if (!t.problems) {
            body().innerHTML = empty("No failures or bounces in this range", `${t.attempted} email${t.attempted === 1 ? "" : "s"} attempted, all without a recorded failure.`);
            return;
        }
        const max = Math.max(...d.by_category.map(c => c.count));
        const cats = d.by_category.map(c => `<li><div class="ins-bar-row"><span>${esc(c.label)}</span><b>${c.count} · ${c.pct}%</b></div>
            <div class="ins-meter"><i style="width:${Math.max(4, Math.round(100 * c.count / max))}%"></i></div>
            <div class="ins-sub">${c.bounced} bounced · ${c.failed} failed</div></li>`).join("");
        const reasons = d.top_reasons.map(r => `<tr><td>${esc(r.reason)}</td><td>${esc(r.label)}</td><td>${esc(r.kind)}</td><td>${r.count} · ${r.pct}%</td></tr>`).join("");
        const ex = d.examples.map(r => `<tr><td>${esc(r.recipient)}</td><td>${esc(r.subject)}</td><td><span class="ins-pill${r.kind === "failed" ? " warn" : ""}">${esc(r.kind)}</span></td><td>${esc(r.label)}${r.reason ? `<div class="ins-sub">${esc(r.reason)}</div>` : ""}</td><td>${when(r.when)}</td></tr>`).join("");
        body().innerHTML = `<div class="ins-kpis">
            <div><span>Failed</span><b>${t.failed}</b><i>${t.failure_rate === null ? "—" : t.failure_rate + "% of attempts"}</i></div>
            <div><span>Bounced</span><b>${t.bounced}</b><i>${t.bounce_rate === null ? "—" : t.bounce_rate + "% of sent"}</i></div>
            <div><span>No reason recorded</span><b>${d.unexplained}</b><i>shown as its own category</i></div></div>
            <div class="ins-two"><div><h4>By category</h4><ul class="ins-cats">${cats}</ul></div>
            <div><h4>Top reasons</h4>${reasons ? `<div class="ins-scroll"><table class="an-table ins-table"><thead><tr><th>Reason</th><th>Category</th><th>Type</th><th>Count</th></tr></thead><tbody>${reasons}</tbody></table></div>` : `<p class="ins-hint">No reason text was recorded for these.</p>`}</div></div>
            <h4>Recent problem emails</h4><div class="ins-scroll"><table class="an-table ins-table"><thead><tr><th>Recipient</th><th>Subject</th><th>Type</th><th>Category / reason</th><th>When</th></tr></thead><tbody>${ex}</tbody></table></div>
            <p class="ins-hint">${esc(d.note)}</p>`;
    }

    /* ---------- 4. recommendations ---------- */

    const SKIP_LABELS = {
        bounced: "bounced", replied: "already replied", has_followup: "already has a follow-up", recipient_replied: "recipient replied elsewhere",
        recipient_bounced: "recipient bounced earlier", newer_email: "newer email to the same person", no_thread: "no thread to reply in", too_old: "too old",
    };

    function renderRecs(d) {
        if (d.reliable === false) { body().innerHTML = empty("Gmail read access needed", d.message); return; }
        const skipped = Object.entries(d.skipped || {}).filter(([, n]) => n).map(([k, n]) => `${n} ${SKIP_LABELS[k] || k.replace(/_/g, " ")}`).join(" · ");
        const rows = d.recommendations.map(r => `<tr><td><div class="ins-who">${esc(r.name || r.recipient)}</div><div class="ins-sub">${esc(r.recipient)}</div></td>
            <td>${esc(r.subject)}</td><td>${when(r.sent_at)} <span class="ins-sub">${age(r.age_days)}</span></td>
            <td>${r.ready_now ? `<span class="ins-pill good">Ready now</span>` : `<span class="ins-pill">After ${when(r.ready_at)}</span>`}<div class="ins-sub">${esc(r.reason)}</div></td>
            <td class="ins-actions">${gmail(r.gmail_url)} <button type="button" class="secondary an-btn" data-act="schedule" data-id="${r.email_id}" data-who="${esc(r.recipient)}">Schedule follow-up</button></td></tr>`).join("");
        body().innerHTML = `<p class="ins-basis"><strong>Suggested wait: ${d.wait_days} day${d.wait_days === 1 ? "" : "s"}.</strong> ${esc(d.basis)}</p>
            ${d.recommendations.length ? `<div class="ins-scroll"><table class="an-table ins-table"><thead><tr><th>Recipient</th><th>Subject</th><th>Sent</th><th>Timing</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`
                : empty("No follow-up suggestions right now", "Everyone recent has replied, bounced, or already has a follow-up.")}
            <p class="ins-hint">Looked at the last ${d.lookback_days} days${skipped ? `. Left out: ${esc(skipped)}` : ""}. Nothing is sent until you schedule it.</p>`;
    }

    async function schedule(btn) {
        const who = btn.dataset.who;
        if (!confirm(`Schedule a follow-up to ${who}? It will be sent in the original thread at the suggested time and stops if they reply.`)) return;
        btn.disabled = true; const label = btn.textContent; btn.textContent = "Scheduling…";
        try {
            const r = await api(`/api/analytics/recommendations/${btn.dataset.id}/follow-up`, { method: "POST" });
            toast(`Follow-up to ${who} scheduled for ${when(r.next_action_at)}.`, "success");
            loadTab();
        } catch (e) { toast(e.message, "error"); btn.disabled = false; btn.textContent = label; }
    }

    /* ---------- 5. AI insights ---------- */

    function renderAi() {
        const a = S.ai;
        const btn = `<button type="button" class="send an-btn" data-act="ai" ${S.aiBusy ? "disabled" : ""}>${S.aiBusy ? "Analysing…" : a && !a.insufficient ? "Regenerate" : "Generate insights"}</button>`;
        let main;
        if (S.aiBusy) main = `<div class="an-empty ins-state"><span class="ins-spin" aria-hidden="true"></span>Reading your numbers…</div>`;
        else if (!a) main = empty("AI insights are generated on request", "They are written from your real numbers for the selected range, and nothing is sent anywhere until you ask.");
        else if (a.error) main = errorBox(a.error);
        else if (a.insufficient) main = empty("Not enough data yet", a.message);
        else {
            const r = a.report, f = a.facts;
            main = `<p class="ins-summary">${esc(r.summary)}</p>
                ${r.observations.length ? `<h4>Observations</h4><ul class="ins-list">${r.observations.map(o => `<li>${esc(o.text)}${o.evidence ? `<div class="ins-sub">Based on: ${esc(o.evidence)}</div>` : ""}</li>`).join("")}</ul>` : ""}
                ${r.weak_campaigns.length ? `<h4>Weak campaigns</h4><ul class="ins-list">${r.weak_campaigns.map(w => `<li><strong>${esc(w.name)}</strong> — ${esc(w.reason)}<div class="ins-sub">Try: ${esc(w.suggestion)}</div></li>`).join("")}</ul>` : ""}
                ${r.suggestions.length ? `<h4>Suggestions</h4><ul class="ins-list">${r.suggestions.map(s => `<li>${esc(s)}</li>`).join("")}</ul>` : ""}
                ${f.data_checks && f.data_checks.length ? `<p class="ins-hint">Data caveats: ${f.data_checks.map(esc).join(" ")}</p>` : ""}
                <p class="ins-hint">Written by AI from ${f.totals.sent} sent emails (${esc(span(f.range))})${a.cached ? ", saved result" : ""}${a.generated_at ? ` · ${when(a.generated_at)}` : ""}. Check important decisions against the figures above.</p>`;
        }
        body().innerHTML = `<div class="ins-bar"><span class="ins-hint">Uses the selected date range.</span>${btn}</div>${main}`;
    }

    async function generateAi() {
        if (S.aiBusy) return;
        const force = !!(S.ai && !S.ai.insufficient && !S.ai.error);
        S.aiBusy = true; renderAi();
        try {
            S.ai = await api("/api/analytics/ai-insights", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ range: params().get("range"), start: params().get("start"), end: params().get("end"), tz: TZ, force }),
            });
        } catch (e) { S.ai = { error: e.message }; }
        S.aiBusy = false;
        if (S.tab === "ai") renderAi();
    }

    /* ---------- wiring ---------- */

    function init() {
        const tabs = $("insTabs");
        if (!tabs) return;
        tabs.addEventListener("click", (e) => {
            const b = e.target.closest("[data-t]"); if (!b) return;
            S.tab = b.dataset.t; S.page = 1;
            tabs.querySelectorAll("button").forEach(x => { const on = x === b; x.classList.toggle("active", on); x.setAttribute("aria-selected", on); });
            loadTab();
        });
        body().addEventListener("click", (e) => {
            const sec = e.target.closest("[data-sec]");
            if (sec) { S.section = sec.dataset.sec; S.page = 1; loadTab(); return; }
            const a = e.target.closest("[data-act]"); if (!a) return;
            if (a.dataset.act === "more") { S.page++; loadTab(); }
            else if (a.dataset.act === "reload") loadTab();
            else if (a.dataset.act === "schedule") schedule(a);
            else if (a.dataset.act === "ai") generateAi();
        });
        document.addEventListener("analytics:synced", () => reloadAll());
        // Range changes: engagement.js owns the range controls; follow them.
        ["egRange", "egApply"].forEach(id => $(id) && $(id).addEventListener("click", () => setTimeout(() => { S.page = 1; S.ai = null; reloadAll(); }, 0)));
    }

    const orig = window.loadAnalytics;
    if (orig) window.loadAnalytics = async function (o) { try { return await orig.call(this, o); } finally { reloadAll(); } };

    document.addEventListener("DOMContentLoaded", init);
})();
