/* Inbox Analysis: AI reading of the user's Gmail inbox. Dashboard -> category list -> full email.
   Every number comes from /api/inbox-analysis; every count opens the emails behind it. */

(function () {
    const $ = (id) => document.getElementById(id);
    const esc = (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

    const CARDS = [
        ["all", "Total emails", "analysed in this period", "ia-total"],
        ["urgent", "Urgent", "due within 2 days or overdue", "ia-urgent"],
        ["important", "Important", "information worth your attention", "ia-important"],
        ["needs_reply", "Needs reply", "someone is waiting on you", "ia-reply"],
        ["meetings", "Meetings & events", "invites and event details", "ia-meet"],
        ["action", "Action required", "tasks, requests, deadlines", "ia-action"],
        ["low_priority", "Low priority", "newsletters and promotions", "ia-low"],
    ];
    const LEVELS = [
        ["critical", "Critical", "within 24 hours, or overdue and needs action"],
        ["high", "High", "due in 1–2 days"],
        ["medium", "Medium", "due in 3–5 days"],
        ["low", "Low", "later than 5 days, or no deadline"],
    ];
    const TITLES = Object.fromEntries(CARDS.map((c) => [c[0], c[1]]));

    const S = {
        view: "dashboard", days: 30, summary: null, category: "all", urgency: "", q: "", start: "", end: "", read: "all", sort: "newest",
        page: 1, items: [], total: 0, openId: null, current: null, images: false,
        syncing: false, runId: 0, listReq: 0, scrollY: 0, loaded: false,
    };

    /* ---------- helpers ---------- */

    async function api(url, opts = {}) {
        const r = await fetch(url, { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) { const e = new Error(extractErrorMessage(d, `Request failed (${r.status}).`)); e.code = d.code; e.status = r.status; throw e; }
        return d;
    }
    const post = (url, body) => api(url, { method: "POST", body: JSON.stringify(body ?? {}) });
    const utc = (s) => new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? s : s + "Z");
    const when = (s) => (s ? utc(s).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
    const full = (s) => (s ? utc(s).toLocaleString([], { weekday: "short", year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
    const root = () => $("iaBody");

    function skeletonCards() {
        return `<div class="ia-cards">${Array.from({ length: 7 }, () => `<div class="ia-card ia-skel"><i></i><i></i></div>`).join("")}</div>
                <div class="ia-levels">${Array.from({ length: 4 }, () => `<div class="ia-level ia-skel"><i></i><i></i></div>`).join("")}</div>`;
    }
    function skeletonRows(n = 6) { return Array.from({ length: n }, () => `<div class="ia-row ia-skel"><i></i><i></i><i></i></div>`).join(""); }
    const stateBox = (title, text, action = "") => `<div class="an-empty ia-state"><strong>${esc(title)}</strong>${text ? `<span>${esc(text)}</span>` : ""}${action}</div>`;
    function errorState(e, retryAct) {
        if (e.code === "read_scope_required")
            return stateBox("Gmail read access is needed", "Inbox Analysis reads your inbox, but this account was connected for sending only. Reconnect Gmail from the account menu and allow “Read your email”.");
        return stateBox("Something went wrong", e.message, retryAct ? `<button type="button" class="secondary an-btn" data-act="${retryAct}">Try again</button>` : "");
    }

    /* ---------- header status ---------- */

    function setNote(text, busy) {
        const n = $("iaNote"); if (!n) return;
        n.textContent = text || ""; n.classList.toggle("busy", !!busy);
    }

    /* ---------- dashboard ---------- */

    async function loadSummary(quiet) {
        try {
            const d = await api(`/api/inbox-analysis/summary?days=${S.days}&tz=${encodeURIComponent(TZ)}`);
            S.summary = d;
            if (S.view === "dashboard") renderDashboard();
        } catch (e) {
            if (!quiet || !S.summary) { if (S.view === "dashboard") root().innerHTML = errorState(e, "reload"); }
        }
    }

    function renderDashboard() {
        const d = S.summary; if (!d) { root().innerHTML = skeletonCards(); return; }
        if (!d.total && !S.syncing) {
            root().innerHTML = stateBox("No emails to analyse yet", `We found nothing in your inbox from the last ${S.days} days.`,
                `<button type="button" class="secondary an-btn" data-act="sync">Check Gmail now</button>`);
            return;
        }
        const pend = d.pending ? `<p class="ia-progress" role="status">${d.pending} of ${d.total} emails still being analysed. Counts update as the AI reads them.</p>` : "";
        const fail = d.failed ? `<p class="ia-progress warn">${d.failed} email${d.failed > 1 ? "s" : ""} could not be analysed. <button type="button" class="ia-link" data-act="retry-failed">Try again</button></p>` : "";
        root().innerHTML = `${pend}${fail}
            <div class="ia-cards">${CARDS.map(([k, label, sub, cls]) => `
                <button type="button" class="ia-card ${cls}" data-cat="${k}" aria-label="${esc(label)}: ${d.categories[k]} emails. Open list">
                    <span class="ia-card-label">${esc(label)}</span><strong>${d.categories[k]}</strong><span class="ia-card-sub">${esc(sub)}</span></button>`).join("")}</div>
            <h3 class="ia-h">Urgency by deadline <small>${esc(TZ)}</small></h3>
            <div class="ia-levels">${LEVELS.map(([k, label, sub]) => `
                <button type="button" class="ia-level lv-${k}" data-level="${k}" aria-label="${esc(label)} urgency: ${d.urgency[k]} emails. Open list">
                    <span class="ia-dot"></span><span class="ia-level-main"><b>${esc(label)}</b><small>${esc(sub)}</small></span><strong>${d.urgency[k]}</strong></button>`).join("")}</div>
            <p class="ia-hint">An email can sit in several categories, so these numbers overlap. Urgency comes only from deadlines found in the email; being new never makes an email urgent.</p>`;
    }

    /* ---------- list ---------- */

    function openList(cat, level) {
        Object.assign(S, { view: "list", category: cat || "all", urgency: level || "", q: "", start: "", end: "", read: "all", sort: level || cat === "urgent" ? "priority" : "newest", page: 1, items: [], total: 0 });
        renderListShell(); loadList(false);
    }

    function listTitle() {
        const base = S.urgency ? `${LEVELS.find((l) => l[0] === S.urgency)[1]} urgency` : TITLES[S.category];
        return base;
    }

    function renderListShell() {
        root().innerHTML = `
            <div class="ia-listhead"><button type="button" class="ib-back" data-act="to-dash">← Dashboard</button>
              <h3 id="iaListTitle">${esc(listTitle())} <span class="ia-count" id="iaCount"></span></h3></div>
            <div class="ia-filters">
              <input id="iaQ" type="search" placeholder="Search sender, subject or content" aria-label="Search" value="${esc(S.q)}">
              <label>From <input type="date" id="iaStart" value="${esc(S.start)}"></label>
              <label>To <input type="date" id="iaEnd" value="${esc(S.end)}"></label>
              <select id="iaUrg" aria-label="Urgency"><option value="">Any urgency</option>${LEVELS.map(([k, l]) => `<option value="${k}" ${S.urgency === k ? "selected" : ""}>${l}</option>`).join("")}</select>
              <select id="iaRead" aria-label="Read status">${[["all", "Read & unread"], ["unread", "Unread"], ["read", "Read"]].map(([v, l]) => `<option value="${v}" ${S.read === v ? "selected" : ""}>${l}</option>`).join("")}</select>
              <select id="iaSort" aria-label="Sort">${[["newest", "Newest first"], ["oldest", "Oldest first"], ["priority", "Priority"]].map(([v, l]) => `<option value="${v}" ${S.sort === v ? "selected" : ""}>${l}</option>`).join("")}</select>
            </div>
            <div id="iaList" class="ia-list">${skeletonRows()}</div><div id="iaMore"></div>`;
    }

    function listParams() {
        const p = new URLSearchParams({ category: S.category, days: S.days, tz: TZ, read: S.read, sort: S.sort, page: S.page, limit: 25 });
        if (S.urgency) p.set("urgency", S.urgency);
        if (S.q) p.set("q", S.q);
        if (S.start) p.set("start", S.start);
        if (S.end) p.set("end", S.end);
        return p;
    }

    async function loadList(append) {
        const id = ++S.listReq, list = $("iaList");
        if (!append && list) list.innerHTML = skeletonRows();
        try {
            const d = await api(`/api/inbox-analysis/emails?${listParams()}`);
            if (id !== S.listReq || S.view !== "list") return;
            S.items = append ? S.items.concat(d.emails) : d.emails; S.total = d.total;
            paintList();
        } catch (e) {
            if (id === S.listReq && $("iaList")) $("iaList").innerHTML = errorState(e, "reload-list");
        }
    }

    const LV_LABEL = { critical: "Critical", high: "High", medium: "Medium", low: "Low" };
    function chips(it) {
        const u = it.urgency, out = [];
        if (u.level) out.push(`<span class="ia-chip lv-${u.level}">${LV_LABEL[u.level]}</span>`);
        else out.push(`<span class="ia-chip mute">Analysing…</span>`);
        if (u.due_label) out.push(`<span class="ia-chip due ${u.level === "critical" ? "lv-critical" : ""}">${esc(u.due_label)}</span>`);
        if (it.is_unread) out.push(`<span class="ia-chip new">Unread</span>`);
        return out.join("");
    }

    function row(it) {
        const who = it.sender_name || it.sender_email || "Unknown sender";
        const addr = `${it.sender_name || ""} <${it.sender_email}>`;
        return `<button type="button" class="ia-row ${it.is_unread ? "unread" : ""}" data-id="${it.id}">
            ${window.Avatar ? Avatar.html(addr, "md") : ""}
            <span class="ia-main">
              <span class="ia-top"><b>${esc(who)}</b><small>${esc(it.sender_name ? it.sender_email : "")}</small><time>${esc(when(it.received_at))}</time></span>
              <span class="ia-subj">${esc(it.subject)}${it.has_attachments ? " 📎" : ""}</span>
              <span class="ia-prev">${esc(it.preview)}</span>
              <span class="ia-chips">${chips(it)}</span>
            </span></button>`;
    }

    function paintList() {
        const list = $("iaList"), more = $("iaMore"); if (!list) return;
        $("iaCount").textContent = `(${S.total})`;
        if (!S.items.length) {
            const filtered = S.q || S.start || S.end || S.read !== "all" || (S.urgency && S.category !== "all");
            list.innerHTML = window.emptyEnvelope
                ? window.emptyEnvelope(filtered ? "Nothing matches these filters" : `No ${TITLES[S.category].toLowerCase()} emails`, filtered ? "Try clearing a filter or widening the dates." : "Nothing in this category right now.")
                : stateBox("No emails");
            more.innerHTML = ""; return;
        }
        list.innerHTML = S.items.map(row).join("");
        more.innerHTML = S.items.length < S.total ? `<div class="ia-more"><button type="button" class="secondary an-btn" data-act="more">Show more (${S.total - S.items.length} left)</button></div>` : "";
    }

    /* ---------- single email ---------- */

    async function openEmail(id) {
        S.scrollY = window.scrollY; S.openId = id; S.view = "email"; S.images = false;
        root().innerHTML = `<div class="ia-listhead"><button type="button" class="ib-back" data-act="to-list">← Back to ${esc(listTitle())} (${S.total})</button></div>
            <div class="ia-mail">${skeletonRows(3)}</div>`;
        window.scrollTo({ top: 0 });
        try {
            const d = await api(`/api/inbox-analysis/emails/${id}?tz=${encodeURIComponent(TZ)}`);
            if (S.openId !== id || S.view !== "email") return;
            S.current = d.email; renderEmail();
        } catch (e) {
            if (S.view === "email") root().innerHTML = `<div class="ia-listhead"><button type="button" class="ib-back" data-act="to-list">← Back to ${esc(listTitle())} (${S.total})</button></div>${errorState(e, "reload-email")}`;
        }
    }

    function srcdoc(html, images) {
        const csp = `default-src 'none'; img-src data: ${images ? "https: http:" : ""}; style-src 'unsafe-inline'`;
        return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"><base target="_blank">
            <style>body{font:14px/1.55 system-ui,-apple-system,Segoe UI,sans-serif;margin:0;padding:14px;color:#222;background:#fff;overflow-wrap:anywhere}img{max-width:100%;height:auto}table{max-width:100%}pre{white-space:pre-wrap}a{color:#1a56db}</style></head><body>${html}</body></html>`;
    }

    function fmtSize(n) { return n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : n > 1024 ? Math.round(n / 1024) + " KB" : (n || 0) + " B"; }

    function renderEmail() {
        const e = S.current, u = e.urgency, a = e.analysis;
        const list = (arr, fn) => (arr && arr.length ? `<ul>${arr.map(fn).join("")}</ul>` : "");
        const flags = a ? [a.reply_required && "Reply required", a.action_required && "Action required", a.important && "Important", a.is_meeting && "Meeting / event", a.low_priority && "Low priority"].filter(Boolean) : [];
        const body = e.html
            ? `<iframe id="iaFrame" class="ia-frame" title="Email content" sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox" referrerpolicy="no-referrer"></iframe>
               <div class="ia-imgbar"><button type="button" class="ia-link" data-act="images">${S.images ? "Hide remote images" : "Show remote images"}</button><small>Images are blocked by default to protect your privacy.</small></div>`
            : `<pre class="ia-text">${esc(e.text || "(no content)")}</pre>`;
        root().innerHTML = `
            <div class="ia-listhead"><button type="button" class="ib-back" data-act="to-list">← Back to ${esc(listTitle())} (${S.total})</button>
              <a class="ia-link" href="${esc(e.gmail_url)}" target="_blank" rel="noopener">Open in Gmail ↗</a></div>
            <article class="ia-mail">
              <h3 class="ia-msubj">${esc(e.subject)}</h3>
              <dl class="ia-meta">
                <dt>From</dt><dd>${esc(e.sender_name)} ${e.sender_email ? `&lt;${esc(e.sender_email)}&gt;` : ""}</dd>
                <dt>To</dt><dd>${esc(e.to || "—")}</dd>
                ${e.cc ? `<dt>Cc</dt><dd>${esc(e.cc)}</dd>` : ""}
                <dt>Received</dt><dd>${esc(full(e.received_at))}</dd>
              </dl>
              ${e.gmail_unavailable ? `<p class="ia-progress warn">This message is no longer in Gmail. Showing the saved preview.</p>` : ""}
              <section class="ia-urg lv-${u.level || "none"}" aria-label="Urgency">
                <div class="ia-urg-head"><span class="ia-chip lv-${u.level || ""}">${u.level ? LV_LABEL[u.level] : "Not analysed"} urgency</span>${u.due_label ? `<b>${esc(u.due_label)}</b>` : ""}</div>
                <dl class="ia-meta small">
                  <dt>Detected deadline</dt><dd>${u.deadline_at ? `${esc(full(u.deadline_at))}${u.deadline_text ? ` — “${esc(u.deadline_text)}”` : ""}` : "None found"}</dd>
                  <dt>Days remaining</dt><dd>${u.days_remaining === null || u.days_remaining === undefined ? "—" : u.days_remaining < 0 ? `Overdue by ${-u.days_remaining} day(s)` : u.days_remaining === 0 ? "Due today" : u.days_remaining}</dd>
                  <dt>Reason</dt><dd>${esc(u.reason)}</dd>
                </dl></section>
              <section class="ia-ai" aria-label="AI analysis"><h4>AI summary</h4>
                ${a ? `<p>${esc(a.summary || "No summary.")}</p>
                  <div class="ia-chips">${a.intent ? `<span class="ia-chip mute">Intent: ${esc(a.intent.replace(/_/g, " "))}</span>` : ""}${flags.map((f) => `<span class="ia-chip">${esc(f)}</span>`).join("")}</div>
                  ${a.meeting && (a.meeting.when || a.meeting.where) ? `<p class="ia-sub"><b>Meeting:</b> ${esc([a.meeting.when, a.meeting.where].filter(Boolean).join(" · "))}</p>` : ""}
                  ${a.tasks.length ? `<h5>Tasks</h5>${list(a.tasks, (t) => `<li>${esc(t.task)}${t.due ? ` <small>(${esc(t.due)})</small>` : ""}</li>`)}` : ""}
                  ${a.key_points.length ? `<h5>Key information</h5>${list(a.key_points, (k) => `<li>${esc(k)}</li>`)}` : ""}`
                  : `<p class="ia-sub">${esc(e.analysis_error || "This email has not been analysed yet.")}</p>`}
              </section>
              ${e.attachments.length ? `<section class="ia-atts"><h4>Attachments</h4>${e.attachments.map((x) => `<a class="ia-att" href="/api/inbox-analysis/emails/${e.id}/attachments/${x.index}" download>📎 ${esc(x.filename)} <small>${fmtSize(x.size)}</small></a>`).join("")}</section>` : ""}
              <section class="ia-bodywrap"><h4>Message</h4>${body}</section>
            </article>`;
        const fr = $("iaFrame");
        if (fr) {
            fr.addEventListener("load", () => { try { fr.style.height = Math.min(4000, fr.contentDocument.documentElement.scrollHeight + 8) + "px"; } catch (err) { /* keep default height */ } });
            fr.srcdoc = srcdoc(e.html, S.images);
        }
    }

    /* ---------- background pipeline: sync Gmail, then analyse, refreshing counts as it goes ---------- */

    async function pipeline(manual) {
        if (S.syncing) return;
        S.syncing = true; const run = ++S.runId;
        const refreshBtn = $("iaRefresh"); if (refreshBtn) refreshBtn.disabled = true;
        try {
            setNote("Checking Gmail…", true);
            let token = null, started = null, fetched = 0;
            for (let page = 0; page < 5 && run === S.runId; page++) {
                const r = await post("/api/inbox-analysis/sync", { days: S.days, page_token: token, started_at: started });
                started = r.started_at; token = r.next_page_token; fetched += r.new;
                setNote(fetched ? `Fetched ${fetched} new email${fetched > 1 ? "s" : ""}…` : "Checking Gmail…", true);
                if (r.new || page === 0) await loadSummary(true);
                if (r.done) break;
            }
            for (let i = 0; i < 100 && run === S.runId; i++) {
                const r = await post("/api/inbox-analysis/analyze", { tz: TZ });
                if (!r.analyzed && !r.failed) break;
                await loadSummary(true);
                if (S.view === "list" && S.page === 1) refreshListQuietly();
                setNote(r.remaining ? `Analysing… ${r.remaining} to go` : "Finishing…", true);
                if (!r.remaining) break;
            }
            await loadSummary(true);
            setNote(`Updated ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`, false);
        } catch (e) {
            setNote("", false);
            if (e.code === "read_scope_required") { if (S.view === "dashboard") root().innerHTML = errorState(e); }
            else {
                toast(`Gmail sync failed: ${e.message}`, "error", 6000);
                setNote("Sync failed. Showing the last saved results.", false);
            }
        } finally {
            S.syncing = false; if (refreshBtn) refreshBtn.disabled = false;
            if (S.view === "dashboard" && S.summary) renderDashboard();
        }
    }

    async function refreshListQuietly() {
        const id = ++S.listReq;
        try {
            const d = await api(`/api/inbox-analysis/emails?${listParams()}`);
            if (id !== S.listReq || S.view !== "list") return;
            if (S.items.length <= 25) { S.items = d.emails; S.total = d.total; paintList(); }
        } catch (e) { /* the next batch tries again */ }
    }

    /* ---------- wiring ---------- */

    function toDashboard() { S.view = "dashboard"; S.openId = null; renderDashboard(); }
    function toList() { S.view = "list"; S.openId = null; renderListShell(); paintList(); window.scrollTo({ top: S.scrollY }); loadList(false); }

    function init() {
        const body = root(); if (!body) return;
        body.addEventListener("click", (e) => {
            const card = e.target.closest("[data-cat]"); if (card) return openList(card.dataset.cat, "");
            const lv = e.target.closest("[data-level]"); if (lv) return openList("all", lv.dataset.level);
            const rowEl = e.target.closest(".ia-row[data-id]"); if (rowEl) return openEmail(Number(rowEl.dataset.id));
            const t = e.target.closest("[data-act]"); if (!t) return;
            ({
                "to-dash": toDashboard, "to-list": toList,
                more: () => { S.page++; loadList(true); },
                reload: () => { S.summary = null; renderDashboard(); loadSummary(false); },
                "reload-list": () => loadList(false), "reload-email": () => openEmail(S.openId),
                sync: () => pipeline(true),
                "retry-failed": () => pipeline(true),
                images: () => { S.images = !S.images; renderEmail(); },
            })[t.dataset.act]?.();
        });
        const refilter = () => { S.page = 1; loadList(false); };
        let timer;
        body.addEventListener("input", (e) => { if (e.target.id === "iaQ") { clearTimeout(timer); timer = setTimeout(() => { S.q = e.target.value.trim(); refilter(); }, 300); } });
        body.addEventListener("change", (e) => {
            const m = { iaStart: "start", iaEnd: "end", iaRead: "read", iaSort: "sort", iaUrg: "urgency" }[e.target.id];
            if (!m) return;
            S[m] = e.target.value;
            if (m === "urgency") $("iaListTitle").innerHTML = `${esc(listTitle())} <span class="ia-count" id="iaCount">(${S.total})</span>`;
            refilter();
        });
        $("iaPeriod").addEventListener("change", (e) => {
            S.days = Number(e.target.value); S.summary = null;
            if (S.view === "dashboard") { renderDashboard(); loadSummary(false); } else { S.page = 1; loadList(false); loadSummary(true); }
            pipeline(false);
        });
        $("iaRefresh").addEventListener("click", () => pipeline(true));
    }

    window.loadInboxAnalysis = function () {
        // Same screen every visit: keep the user where they were, refresh in the background.
        if (!S.loaded) { S.loaded = true; root().innerHTML = skeletonCards(); }
        if (S.view === "dashboard") loadSummary(false);
        pipeline(false);
    };

    document.addEventListener("DOMContentLoaded", init);
})();
