/* Smart Send AI (internal name: smartreach): a second mode inside Bulk Campaigns. Upload -> map -> objective -> generate -> review/approve -> send or
   schedule. All state lives on the server (/api/smartreach); sending and scheduling go through the normal pipeline. */

(function () {
    const $ = (id) => document.getElementById(id);
    // plain HTML escaping (the shared escapeHtml turns newlines into <br>, which would corrupt textarea values)
    const esc = (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    const EMAIL = /^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$/;
    const STEPS = ["Upload", "Map fields", "Objective", "Generate & review", "Send"];
    const S = {
        stage: 1, parsed: null, fileName: "", mapping: {}, custom: new Set(), cid: null, campaign: null, recipients: [],
        filter: "all", open: new Set(), generating: false, stop: false, sendResult: null, busy: false,
        form: null, dirty: false,   // dirty: the file or mapping changed since the campaign was created (so saving makes a new campaign)
    };
    const MAX_ATT = 5, MAX_ATT_BYTES = 15 * 1024 * 1024;
    const fmtSize = (n) => (n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB");
    function resetDraft() {
        Object.assign(S, { stage: 1, parsed: null, fileName: "", mapping: {}, custom: new Set(), cid: null, campaign: null, recipients: [],
            filter: "all", open: new Set(), sendResult: null, form: null, dirty: false });
        if (S.gen) S.gen.stop = true;      // the writing loop of the campaign we are leaving ends after its current batch
        S.gen = null; S.generating = false; S.stop = false;
    }
    // which steps can be revisited from the stepper: always the ones before the current one, and 4/5 once a campaign exists
    function canGo(n) {
        if (n === S.stage) return false;
        if (n === 1) return true;
        if (n === 2) return !!S.parsed;
        if (n === 3) return !!(S.parsed || S.cid);
        return !!S.cid;
    }
    function go(n) {
        if (!canGo(n)) return;
        if (S.stage === 3 && n !== 3 && $("srName")) S.form = { ...S.form, ...readForm() };      // keep what was typed
        S.stage = n; render();
    }

    async function api(url, opts = {}) {
        const r = await fetch(url, { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(extractErrorMessage(d, `Request failed (${r.status}).`));
        return d;
    }
    const post = (url, body) => api(url, { method: "POST", body: JSON.stringify(body ?? {}) });
    const panel = () => $("srPanel");

    /* ---------- mode switch (Standard stays untouched; it is only hidden by CSS) ---------- */

    function setMode(mode) {
        const sr = mode === "smartreach";
        $("screenBulk").classList.toggle("sr-on", sr);
        $("srPanel").hidden = !sr;
        document.querySelectorAll("#bulkModeTabs [data-mode]").forEach((b) => {
            const on = b.dataset.mode === mode;
            b.classList.toggle("active", on); b.setAttribute("aria-selected", on);
        });
        if (sr) { history.replaceState(null, "", "#bulk"); render(); }
    }

    /* ---------- chrome ---------- */

    function stepper() {
        return `<ol class="sr-steps" aria-label="Progress">${STEPS.map((t, i) => {
            const n = i + 1, cls = n === S.stage ? "current" : n < S.stage ? "done" : "";
            const inner = `<span>${n < S.stage ? "✓" : n}</span>${t}`;
            return `<li class="${cls}">${canGo(n) ? `<button type="button" class="sr-step-btn" data-go="${n}" aria-label="Go to step ${n}: ${t}">${inner}</button>` : inner}</li>`;
        }).join("")}</ol>`;
    }
    function frame(inner, title, sub) {
        panel().innerHTML = `<div class="sr-head"><div class="sr-head-row"><h2>Smart Send AI <em>new</em></h2>
              <button type="button" class="secondary an-btn sr-demo-btn" data-act="demo"><span aria-hidden="true">▶</span> See an example</button></div>
            <p class="subtitle">${esc(sub || "A different, personalised email for every recipient, written from your file and your goal.")}</p></div>
            ${stepper()}<h3 class="sr-title">${esc(title)}</h3>${inner}`;
    }
    const busyBtn = (b, on, label) => { if (!b) return; b.disabled = on; if (label) b.dataset.label = b.dataset.label || b.textContent; b.textContent = on ? (label || "Working…") : (b.dataset.label || b.textContent); };

    function render() {
        ({ 1: stage1, 2: stage2, 3: stage3, 4: stage4, 5: stage5 })[S.stage]();
    }

    /* ---------- 1. upload ---------- */

    async function stage1() {
        frame(`<div class="sr-drop" id="srDrop" tabindex="0" role="button" aria-label="Choose a recipient file">
                <input type="file" id="srFile" accept=".csv,.xlsx,.xls,.txt" hidden>
                <div class="sr-drop-ico" aria-hidden="true">⬆</div>
                <strong>Drop a CSV, XLSX or XLS file here, or click to choose</strong>
                <span>Up to 100 recipients · first row must be column names · only the Email column is required</span>
                <table class="sr-sample"><tr><th>Name</th><th>Email</th><th>Company</th><th>Position</th></tr>
                <tr><td>Rahul</td><td>rahul@gmail.com</td><td>Infosys</td><td>HR Manager</td></tr></table></div>
            ${S.parsed ? `<p class="sr-note ok">Using <strong>${esc(S.fileName)}</strong> (${S.parsed.total_rows} rows). Choose a different file above to replace it, or
              <button type="button" class="secondary an-btn" data-act="to2">continue with this file</button></p>` : ""}
            <div id="srDrafts"></div>`, "Upload your recipients");
        const drop = $("srDrop"), file = $("srFile");
        drop.addEventListener("click", () => file.click());
        drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); file.click(); } });
        ["dragover", "dragenter"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
        ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
        drop.addEventListener("drop", (e) => { e.preventDefault(); if (e.dataTransfer.files[0]) upload(e.dataTransfer.files[0]); });
        file.addEventListener("change", () => file.files[0] && upload(file.files[0]));
        loadDrafts();
    }

    function toBase64(file) {
        return new Promise((res, rej) => {
            const fr = new FileReader();
            fr.onload = () => res(String(fr.result).split(",")[1] || "");
            fr.onerror = () => rej(new Error("Could not read the file."));
            fr.readAsDataURL(file);
        });
    }

    async function upload(file) {
        if (file.size > 5 * 1024 * 1024) { toast("That file is over 5 MB.", "error"); return; }
        const drop = $("srDrop");
        drop.classList.add("loading");
        try {
            const d = await post("/api/smartreach/parse", { filename: file.name, content_base64: await toBase64(file) });
            S.parsed = d; S.fileName = file.name; S.mapping = { ...d.suggested_mapping }; S.custom = new Set(); S.dirty = true;
            if (d.truncated) toast(`Only the first 100 of ${d.total_rows} rows will be used.`, "info");
            S.stage = 2; render();
        } catch (e) { toast(e.message, "error"); drop.classList.remove("loading"); }
    }

    async function loadDrafts() {
        const box = $("srDrafts"); if (!box) return;
        try {
            const d = await api("/api/smartreach/campaigns");
            if (!d.campaigns.length) return;
            box.innerHTML = `<h4 class="sr-sub">Your Smart Send campaigns</h4><ul class="sr-drafts">${d.campaigns.map((c) => `
                <li><div><strong>${esc(c.name)}</strong><span>${c.counts.total} recipients · ${c.counts.ready} written · ${c.counts.approved} approved · ${c.counts.sent} sent${c.counts.scheduled ? ` · ${c.counts.scheduled} scheduled` : ""}</span></div>
                <div class="sr-row"><button type="button" class="secondary an-btn" data-act="open" data-id="${c.id}">Open</button>
                <button type="button" class="secondary an-btn" data-act="delete" data-id="${c.id}" aria-label="Delete ${esc(c.name)}">Delete</button></div></li>`).join("")}</ul>`;
        } catch (e) { /* the list is optional */ }
    }

    async function openCampaign(id) {
        try {
            const d = await api(`/api/smartreach/campaigns/${id}`);
            resetDraft();
            S.cid = id; S.campaign = d.campaign; S.recipients = d.recipients;
            S.form = formFromCampaign(d.campaign);
            S.stage = 4; render();
        } catch (e) { toast(e.message, "error"); }
    }

    /* ---------- 2. map fields ---------- */

    function stage2() {
        const cols = S.parsed.columns;
        const opt = (field) => `<option value="">— none —</option>${cols.map((c) => `<option value="${esc(c)}" ${S.mapping[field] === c ? "selected" : ""}>${esc(c)}</option>`).join("")}`;
        const mapped = new Set(Object.values(S.mapping).filter(Boolean));
        const extra = cols.filter((c) => !mapped.has(c));
        frame(`<p class="sr-hint">${esc(S.fileName)} · ${S.parsed.total_rows} rows. We matched the columns automatically. Check them, and tick any extra columns you want the AI to use.</p>
            <div class="sr-grid">
              ${[["email", "Email *"], ["name", "Name"], ["company", "Company"], ["position", "Position"]].map(([f, l]) =>
                `<label>${l}<select data-map="${f}">${opt(f)}</select></label>`).join("")}
            </div>
            ${extra.length ? `<h4 class="sr-sub">Extra columns to use</h4><div class="sr-checks">${extra.map((c) =>
                `<label class="sr-check"><input type="checkbox" data-custom="${esc(c)}" ${S.custom.has(c) ? "checked" : ""}> ${esc(c)}</label>`).join("")}</div>` : ""}
            <div id="srCheck" class="sr-checkbox"></div>
            <div class="sr-scroll"><table class="an-table sr-preview"><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>
              ${S.parsed.rows.slice(0, 5).map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
            <div class="sr-actions"><button type="button" class="secondary an-btn" data-act="back">Back</button>
              <button type="button" class="send an-btn" data-act="to3" id="srTo3">Continue</button></div>`, "Map your fields");
        checkMapping();
    }

    // "Rahul <rahul@x.com>" and "mailto:rahul@x.com" are accepted (the server does the same)
    function cleanAddr(v) {
        v = String(v || "").trim().replace(/^mailto:/i, "").trim();
        const m = v.match(/^"?[^"<>]*?"?\s*<\s*([^<>\s]+)\s*>$/);
        return m ? m[1] : v;
    }

    function checkMapping() {
        const col = S.mapping.email, box = $("srCheck"), btn = $("srTo3");
        if (!col) { box.innerHTML = `<span class="sr-bad">Choose the column that holds email addresses.</span>`; btn.disabled = true; return; }
        let ok = 0, bad = 0, dup = 0; const seen = new Set();
        for (const r of S.parsed.rows) {
            const v = cleanAddr(r[col]);
            if (!v || !EMAIL.test(v)) { if (r[col] && r[col].trim()) bad++; continue; }
            if (seen.has(v.toLowerCase())) dup++; else { seen.add(v.toLowerCase()); ok++; }
        }
        box.innerHTML = `<span class="sr-good">${ok} valid</span>${bad ? ` · <span class="sr-bad">${bad} invalid (skipped)</span>` : ""}${dup ? ` · <span class="sr-warn">${dup} duplicate${dup > 1 ? "s" : ""} (skipped)</span>` : ""}`;
        btn.disabled = ok === 0;
    }

    /* ---------- 3. objective ---------- */

    function formFromCampaign(c) {
        return { name: c.name, objective: c.objective, tone: c.tone, length: c.length, sender_info: c.sender_info, instructions: c.instructions,
                 attachments: (c.attachments || []).map((a) => ({ filename: a.filename, size: a.size, saved: true })), removed: [] };
    }

    function attList() {
        const box = $("srAttList"); if (!box) return;
        const list = (S.form && S.form.attachments) || [];
        box.innerHTML = list.map((a, i) => `<li><span>📎 ${esc(a.filename)} <small>${fmtSize(a.size)}</small></span>
            <button type="button" class="attachment-remove" data-att-remove="${i}" aria-label="Remove ${esc(a.filename)}">✕</button></li>`).join("");
    }

    async function addFiles(files) {
        const f = S.form;
        for (const file of files) {
            if (f.attachments.length >= MAX_ATT) { toast(`At most ${MAX_ATT} attachments.`, "error"); break; }
            const total = f.attachments.reduce((n, a) => n + a.size, 0) + file.size;
            if (total > MAX_ATT_BYTES) { toast("Attachments are limited to 15 MB in total.", "error"); break; }
            try {
                const content_base64 = await toBase64(file);
                f.attachments = f.attachments.filter((a) => a.filename.toLowerCase() !== file.name.toLowerCase());
                f.attachments.push({ filename: file.name, mime_type: file.type || "application/octet-stream", content_base64, size: file.size });
            } catch (e) { toast(`Could not read ${file.name}.`, "error"); }
        }
        attList();
    }

    function stage3() {
        const f = S.form = S.form || { attachments: [], removed: [] };
        const editing = !!S.cid && !S.dirty;
        frame(`<div class="sr-form">
            <label>Campaign name<input id="srName" type="text" maxlength="120" value="${esc(f.name || S.fileName.replace(/\.[^.]+$/, ""))}"></label>
            <label>What do you want to achieve?
              <textarea id="srObjective" rows="5" maxlength="4000" placeholder="I am looking for Software Engineer opportunities. Introduce my experience in Python, FastAPI, LLMs and RAG applications. Ask whether they have relevant openings.">${esc(f.objective || "")}</textarea></label>
            <div class="sr-grid">
              <label>Tone<select id="srTone">${["professional", "friendly", "formal", "persuasive"].map((t) => `<option value="${t}" ${(f.tone || "professional") === t ? "selected" : ""}>${t[0].toUpperCase() + t.slice(1)}</option>`).join("")}</select></label>
              <label>Length<select id="srLength">${[["short", "Short (~80 words)"], ["medium", "Medium (~130 words)"], ["detailed", "Detailed (~200 words)"]].map(([v, l]) => `<option value="${v}" ${(f.length || "medium") === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
            </div>
            <label>Sender information <small>(used for the sign-off; nothing else about you is invented)</small>
              <textarea id="srSender" rows="3" maxlength="800" placeholder="Raj&#10;Software Engineer · raj@example.com">${esc(f.sender_info || "")}</textarea></label>
            <label>Additional instructions <small>(optional)</small>
              <textarea id="srInstr" rows="2" maxlength="2000" placeholder="Keep it under 5 sentences. Don't mention salary.">${esc(f.instructions || "")}</textarea></label>
            <div class="sr-att"><div class="sr-att-top"><span>Attachments <small>(optional, sent with every email · up to 5 files, 15 MB total)</small></span>
              <button type="button" class="secondary an-btn" data-act="att-pick">Add files</button></div>
              <input type="file" id="srAttInput" multiple hidden>
              <ul id="srAttList" class="sr-att-list"></ul></div>
          </div>
          ${editing ? `<p class="sr-hint">You are editing an existing campaign. Saving keeps your drafts; you can then choose whether to rewrite them with the new brief.</p>` : ""}
          <div class="sr-actions"><button type="button" class="secondary an-btn" data-act="back">Back</button>
            <button type="button" class="send an-btn" data-act="create" id="srCreate">${editing ? "Save changes" : "Create campaign &amp; write emails"}</button></div>`, "Describe your campaign");
        attList();
        $("srAttInput").addEventListener("change", (e) => { addFiles(Array.from(e.target.files)); e.target.value = ""; });
    }

    function readForm() {
        return { name: $("srName").value.trim(), objective: $("srObjective").value.trim(), tone: $("srTone").value, length: $("srLength").value,
                 sender_info: $("srSender").value.trim(), instructions: $("srInstr").value.trim() };
    }

    const newFiles = (f) => f.attachments.filter((a) => !a.saved).map(({ filename, mime_type, content_base64 }) => ({ filename, mime_type, content_base64 }));

    async function saveCampaign() {
        const f = S.form = { ...S.form, ...readForm() };
        if (!f.name) return toast("Give the campaign a name.", "error");
        if (f.objective.length < 10) return toast("Describe your goal in a sentence or two.", "error");
        const btn = $("srCreate"); busyBtn(btn, true, "Saving…");
        try {
            const { name, objective, tone, length, sender_info, instructions } = f;
            const d = await api(`/api/smartreach/campaigns/${S.cid}`, { method: "PATCH", body: JSON.stringify({
                name, objective, tone, length, sender_info, instructions, add_attachments: newFiles(f),
                remove_attachments: f.removed || [] }) });
            S.campaign = d.campaign; S.form = formFromCampaign(d.campaign);
            const full = await api(`/api/smartreach/campaigns/${S.cid}`);
            S.recipients = full.recipients;
            const written = counts().written;
            if (d.brief_changed && written && confirm(`Your brief changed. Rewrite the ${written} email${written === 1 ? "" : "s"} already written so they match it?\n\nOK = rewrite them (approvals are cleared)\nCancel = keep the current drafts`)) {
                await post(`/api/smartreach/campaigns/${S.cid}/rewrite-all`);
                const again = await api(`/api/smartreach/campaigns/${S.cid}`);
                S.recipients = again.recipients; S.stage = 4; render(); generateLoop(); return;
            }
            toast("Changes saved.", "success");
            S.stage = 4; render();
        } catch (e) { toast(e.message, "error"); busyBtn(btn, false); }
    }

    async function createCampaign() {
        if (S.cid && !S.dirty) return saveCampaign();
        const f = S.form = { ...S.form, ...readForm() };
        if (!f.name) return toast("Give the campaign a name.", "error");
        if (f.objective.length < 10) return toast("Describe your goal in a sentence or two.", "error");
        const btn = $("srCreate"); busyBtn(btn, true, "Creating…");
        try {
            const { name, objective, tone, length, sender_info, instructions } = f;
            const d = await post("/api/smartreach/campaigns", { name, objective, tone, length, sender_info, instructions, attachments: newFiles(f),
                rows: S.parsed.rows, mapping: S.mapping, custom_fields: [...S.custom] });
            S.dirty = false;
            S.cid = d.campaign.id; S.campaign = d.campaign; S.filter = "all"; S.open = new Set(); S.sendResult = null;
            S.form = formFromCampaign(d.campaign);
            const skipped = d.invalid_count + d.duplicate_count;
            if (skipped) toast(`${d.campaign.counts.total} recipients added. Skipped ${d.invalid_count} invalid and ${d.duplicate_count} duplicate.`, "info");
            const full = await api(`/api/smartreach/campaigns/${S.cid}`);
            S.recipients = full.recipients; S.stage = 4; render(); generateLoop();
        } catch (e) { toast(e.message, "error"); busyBtn(btn, false); }
    }

    /* ---------- 4. generate & review ---------- */

    const chip = (cls, text) => `<span class="sr-chip ${cls}">${text}</span>`;
    function statusChips(r) {
        const out = [];
        if (r.send_status === "sent") out.push(chip("ok", "Sent"));
        else if (r.send_status === "scheduled") out.push(chip("info", "Scheduled"));
        else if (r.send_status === "sending") out.push(chip("info", "Sending…"));
        else if (r.send_status === "failed" || r.send_status === "cancelled") out.push(chip("bad", r.send_status === "failed" ? "Send failed" : "Cancelled"));
        if (r.excluded) out.push(chip("mute", "Excluded"));
        else if (r.gen_status === "generating" && S.generating) out.push(chip("info", "Writing…"));
        else if (r.gen_status === "generating") out.push(chip("mute", "Waiting"));
        else if (r.gen_status === "pending") out.push(chip("mute", "Waiting"));
        else if (r.gen_status === "failed") out.push(chip("bad", "Failed"));
        else if (r.approved) out.push(chip("ok", "Approved"));
        else out.push(chip("warn", "Needs review"));
        if (r.edited) out.push(chip("mute", "Edited"));
        return out.join("");
    }

    function matches(r) {
        switch (S.filter) {
            case "attention": return !r.excluded && (r.gen_status === "failed" || r.send_status === "failed");
            case "unapproved": return !r.excluded && r.gen_status === "ready" && !r.approved && r.send_status === "none";
            case "approved": return r.approved && !r.excluded;
            case "excluded": return r.excluded;
            default: return true;
        }
    }

    function card(r) {
        const locked = !["none", "failed"].includes(r.send_status);
        const open = S.open.has(r.id);
        const facts = Object.entries(r.fields || {}).map(([k, v]) => `${esc(k)}: ${esc(v)}`).join(" · ");
        let body = "";
        if (open) {
            body = `<div class="sr-card-body">
                ${r.gen_error ? `<p class="sr-bad">${esc(r.gen_error)}</p>` : ""}${r.send_error ? `<p class="sr-bad">${esc(r.send_error)}</p>` : ""}
                <label>Subject<input type="text" data-field="subject" value="${esc(r.subject)}" maxlength="500" ${locked ? "disabled" : ""}></label>
                <label>Body<textarea data-field="body" rows="9" ${locked ? "disabled" : ""}>${esc(r.body)}</textarea></label>
                ${locked ? "" : `<div class="sr-row">
                  <button type="button" class="${r.approved ? "secondary" : "send"} an-btn" data-act="approve" data-id="${r.id}" ${r.gen_status !== "ready" || r.excluded ? "disabled" : ""}>${r.approved ? "Approved ✓ (undo)" : "Approve"}</button>
                  <button type="button" class="secondary an-btn" data-act="regen" data-id="${r.id}" ${r.excluded ? "disabled" : ""}>${r.gen_status === "failed" ? "Try again" : "Regenerate"}</button>
                  <button type="button" class="secondary an-btn" data-act="exclude" data-id="${r.id}">${r.excluded ? "Include" : "Exclude"}</button></div>`}</div>`;
        }
        return `<article class="sr-card${r.excluded ? " off" : ""}" data-rid="${r.id}">
            <button type="button" class="sr-card-head" data-act="toggle" data-id="${r.id}" aria-expanded="${open}">
              <span class="sr-who"><strong>${esc(r.name || r.email)}</strong><small>${esc(r.name ? r.email : "")}${facts ? (r.name ? " · " : "") + facts : ""}</small></span>
              <span class="sr-subj">${esc(r.subject || (r.gen_status === "failed" ? "—" : "…"))}</span>
              <span class="sr-chips">${statusChips(r)}</span></button>${body}</article>`;
    }

    function counts() {
        const rs = S.recipients, act = rs.filter((r) => !r.excluded);
        return {
            total: rs.length, excluded: rs.length - act.length,
            written: act.filter((r) => r.gen_status === "ready").length,
            waiting: act.filter((r) => r.gen_status === "pending" || r.gen_status === "generating").length,
            failed: act.filter((r) => r.gen_status === "failed").length,
            approved: act.filter((r) => r.approved && r.gen_status === "ready" && ["none", "failed"].includes(r.send_status)).length,
            sent: rs.filter((r) => r.send_status === "sent").length, scheduled: rs.filter((r) => r.send_status === "scheduled").length,
        };
    }

    function stage4() {
        const c = counts();
        frame(`<div id="srProgress"></div>
            <div class="sr-toolbar"><div class="sr-chips-row" id="srFilters">${[["all", "All"], ["unapproved", "Needs review"], ["approved", "Approved"], ["attention", "Failed"], ["excluded", "Excluded"]]
                .map(([k, l]) => `<button type="button" class="sr-fchip ${S.filter === k ? "active" : ""}" data-filter="${k}">${l}</button>`).join("")}</div>
              <div class="sr-row"><button type="button" class="secondary an-btn" data-act="approve-all">Approve all</button>
              <button type="button" class="secondary an-btn" data-act="unapprove-all">Clear approvals</button></div></div>
            <div id="srList" class="sr-list"></div>
            <div class="sr-actions"><div class="sr-row"><button type="button" class="secondary an-btn" data-act="back">Back: edit brief</button>
              <button type="button" class="secondary an-btn" data-act="home">All campaigns</button></div>
              <button type="button" class="send an-btn" data-act="to5" id="srTo5">Continue to send (${c.approved})</button></div>`, S.campaign?.name || "Review emails",
            "Nothing is sent until you approve it and confirm on the next step.");
        paintList(); paintProgress();
    }

    function paintList() {
        const list = $("srList"); if (!list) return;
        const rows = S.recipients.filter(matches);
        list.innerHTML = rows.length ? rows.map(card).join("") : `<div class="an-empty ins-state"><strong>${S.filter === "all" ? "No recipients" : "Nothing in this view"}</strong></div>`;
        const c = counts(), b = $("srTo5");
        if (b) { b.disabled = c.approved === 0; b.textContent = `Continue to send (${c.approved})`; }
    }

    function paintProgress() {
        const box = $("srProgress"); if (!box) return;
        const c = counts(), done = c.written + c.failed, total = c.total - c.excluded;
        const pct = total ? Math.round(100 * done / total) : 100;
        const pausing = S.generating && S.stop;
        box.innerHTML = `<div class="sr-prog"><div class="sr-prog-top"><strong>${pausing ? "Pausing…" : S.generating ? "Writing emails…" : c.waiting ? "Paused" : c.failed ? "Some emails failed" : "All emails written"}</strong>
            <span>${c.written} written${c.failed ? ` · <span class="sr-bad">${c.failed} failed</span>` : ""}${c.waiting ? ` · ${c.waiting} waiting` : ""} · ${c.approved} approved${c.excluded ? ` · ${c.excluded} excluded` : ""}</span></div>
            <div class="sr-meter"><i style="width:${pct}%"></i></div>
            <div class="sr-row">${S.generating ? `<button type="button" class="secondary an-btn" data-act="stop" ${pausing ? "disabled" : ""}>${pausing ? "Pausing…" : "Pause"}</button>`
                : c.waiting || c.failed ? `<button type="button" class="send an-btn" data-act="gen">${c.waiting ? "Continue writing" : "Retry failed"}</button>` : ""}</div></div>`;
    }

    function merge(list) {
        for (const n of list) { const i = S.recipients.findIndex((r) => r.id === n.id); if (i >= 0) S.recipients[i] = n; }
    }

    async function refreshFromServer() {
        const cid = S.cid; if (!cid) return;
        const d = await api(`/api/smartreach/campaigns/${cid}`);
        if (S.cid !== cid) return;
        S.campaign = d.campaign; S.recipients = d.recipients;
    }

    // Writes in small server batches so Pause is honoured within one batch. Safe to call again at any time: the server only hands out
    // recipients nobody is writing, and rows orphaned by an interrupted run are picked up again right away.
    async function generateLoop() {
        if (!S.cid || (S.gen && S.gen.cid === S.cid)) return;
        const cid = S.cid, me = S.gen = { cid, stop: false };
        S.generating = true; S.stop = false;
        try { await refreshFromServer(); } catch (e) { /* the loop below reports real problems */ }
        if (S.stage === 4) { paintList(); paintProgress(); }
        let idle = 0;
        try {
            for (let guard = 0; guard < 400 && !me.stop && S.gen === me; guard++) {
                const d = await post(`/api/smartreach/campaigns/${cid}/generate`, {});
                if (S.gen !== me) break;
                merge(d.results);
                if (S.stage === 4) { paintList(); paintProgress(); }
                if (!d.remaining && !d.busy) break;
                if (!d.results.length) {                   // others are mid-write (another tab): wait, then re-read the truth
                    if (++idle > 15 || me.stop) break;
                    await new Promise((r) => setTimeout(r, 2000));
                    await refreshFromServer();
                    if (S.stage === 4) { paintList(); paintProgress(); }
                } else idle = 0;
            }
        } catch (e) { toast(e.message, "error"); }
        if (S.gen === me) { S.gen = null; S.generating = false; S.stop = false; }
        if (S.cid === cid) { try { await refreshFromServer(); } catch (e) { /* keep what we have */ } }
        if (S.stage === 4) { paintList(); paintProgress(); }
    }

    function pauseLoop() { if (!S.gen) return; S.gen.stop = true; S.stop = true; paintProgress(); }

    async function patch(rid, body) {
        const d = await api(`/api/smartreach/campaigns/${S.cid}/recipients/${rid}`, { method: "PATCH", body: JSON.stringify(body) });
        merge([d.recipient]); return d.recipient;
    }

    function repaintCard(rid) {
        const el = document.querySelector(`.sr-card[data-rid="${rid}"]`), r = S.recipients.find((x) => x.id === rid);
        if (!el || !r) return paintList();
        if (!matches(r)) { paintList(); } else { el.outerHTML = card(r); }
        const c = counts(), b = $("srTo5"); if (b) { b.disabled = c.approved === 0; b.textContent = `Continue to send (${c.approved})`; }
        paintProgress();
    }

    async function onListClick(e) {
        const t = e.target.closest("[data-act]"); if (!t) return;
        const rid = Number(t.dataset.id), r = S.recipients.find((x) => x.id === rid);
        try {
            if (t.dataset.act === "toggle") { S.open.has(rid) ? S.open.delete(rid) : S.open.add(rid); repaintCard(rid); }
            else if (t.dataset.act === "approve") { await flushEdits(rid); await patch(rid, { approved: !r.approved }); repaintCard(rid); }
            else if (t.dataset.act === "exclude") { await patch(rid, { excluded: !r.excluded }); repaintCard(rid); }
            else if (t.dataset.act === "regen") {
                t.disabled = true; t.textContent = "Writing…";
                const d = await post(`/api/smartreach/campaigns/${S.cid}/recipients/${rid}/regenerate`);
                merge([d.recipient]); repaintCard(rid); toast("New version written. Approve it when you're happy.", "success");
            }
        } catch (err) { toast(err.message, "error"); repaintCard(rid); }
    }

    // Edits are saved when a field loses focus; an edit voids the approval, so the user must approve again.
    const pending = new Map();
    async function flushEdits(rid) {
        const el = document.querySelector(`.sr-card[data-rid="${rid}"]`); if (!el) return;
        const r = S.recipients.find((x) => x.id === rid);
        const subject = el.querySelector('[data-field="subject"]'), body = el.querySelector('[data-field="body"]');
        if (!subject || !body) return;
        const change = {};
        if (subject.value.trim() !== r.subject) change.subject = subject.value;
        if (body.value.trim() !== r.body) change.body = body.value;
        if (Object.keys(change).length) await patch(rid, change);
    }
    async function onListFocusOut(e) {
        const f = e.target.closest("[data-field]"); if (!f) return;
        const rid = Number(f.closest(".sr-card").dataset.rid);
        try { await flushEdits(rid); repaintCardKeepFocus(rid); } catch (err) { toast(err.message, "error"); }
    }
    function repaintCardKeepFocus(rid) {
        const r = S.recipients.find((x) => x.id === rid), el = document.querySelector(`.sr-card[data-rid="${rid}"]`);
        if (!el || !r) return;
        el.querySelector(".sr-chips").innerHTML = statusChips(r);
        const approve = el.querySelector('[data-act="approve"]');
        if (approve) { approve.className = `${r.approved ? "secondary" : "send"} an-btn`; approve.textContent = r.approved ? "Approved ✓ (undo)" : "Approve"; }
        const subj = el.querySelector(".sr-subj"); if (subj) subj.textContent = r.subject || "…";
        const c = counts(), b = $("srTo5"); if (b) { b.disabled = c.approved === 0; b.textContent = `Continue to send (${c.approved})`; }
        paintProgress();
    }

    async function bulkApprove(approved) {
        try {
            const d = await post(`/api/smartreach/campaigns/${S.cid}/approve-all`, { approved });
            const full = await api(`/api/smartreach/campaigns/${S.cid}`);
            S.recipients = full.recipients; paintList(); paintProgress();
            toast(approved ? `${d.changed} email${d.changed === 1 ? "" : "s"} approved.` : "Approvals cleared.", "success");
        } catch (e) { toast(e.message, "error"); }
    }

    /* ---------- 5. send or schedule ---------- */

    function stage5() {
        const c = counts();
        const notApproved = c.written - c.approved - c.sent - c.scheduled;
        const soon = new Date(Date.now() + 3600e3); soon.setMinutes(0, 0, 0);
        const local = new Date(soon - soon.getTimezoneOffset() * 6e4).toISOString().slice(0, 16);
        const done = S.sendResult;
        frame(`<div class="sr-summary">
              <div><b>${c.approved}</b><span>approved, ready to go</span></div>
              <div><b>${Math.max(0, notApproved)}</b><span>written but not approved (won't be sent)</span></div>
              <div><b>${c.excluded}</b><span>excluded</span></div>
              ${c.sent || c.scheduled ? `<div><b>${c.sent + c.scheduled}</b><span>already sent or scheduled</span></div>` : ""}</div>
            ${done ? `<p class="sr-note ${done.failed ? "warn" : "ok"}">${esc(done.text)}</p>` : ""}
            <div class="sr-form"><label class="sr-check"><input type="checkbox" id="srTrack"> Track opens (opt-in read receipt / pixel)</label>
              <label class="sr-check"><input type="checkbox" id="srFollow"> Add automatic follow-ups if they don't reply</label>
              <div class="sr-grid" id="srFollowOpts" hidden>
                <label>Wait (hours)<input type="number" id="srWait" min="1" value="48"></label>
                <label>Max follow-ups<input type="number" id="srMax" min="1" max="5" value="2"></label>
                <label>Between (hours)<input type="number" id="srGap" min="1" value="72"></label></div></div>
            <div class="sr-two">
              <div class="sr-box"><h4>Send now</h4><p>Sends the ${c.approved} approved email${c.approved === 1 ? "" : "s"} immediately, one by one.</p>
                <button type="button" class="send an-btn" data-act="send-now" ${c.approved ? "" : "disabled"}>Send ${c.approved} now</button></div>
              <div class="sr-box"><h4>Schedule</h4><label>Send at (${esc(TZ)})<input type="datetime-local" id="srWhen" value="${local}"></label>
                <button type="button" class="secondary an-btn" data-act="schedule" ${c.approved ? "" : "disabled"}>Schedule ${c.approved}</button></div></div>
            <div class="sr-actions"><button type="button" class="secondary an-btn" data-act="to4">Back to review</button></div>`,
            "Send or schedule", "Only approved emails are sent. Scheduled emails appear under Schedule and can be edited or cancelled there.");
        $("srFollow").addEventListener("change", (e) => { $("srFollowOpts").hidden = !e.target.checked; });
    }

    function followOpts() {
        const on = $("srFollow").checked;
        return { enable_followup: on, followup_wait_hours: Number($("srWait").value) || 48, followup_max: Number($("srMax").value) || 2,
                 followup_interval_hours: Number($("srGap").value) || 72 };
    }

    async function sendNow(btn) {
        const n = counts().approved;
        if (!confirm(`Send ${n} personalised email${n === 1 ? "" : "s"} now? This can't be undone.`)) return;
        busyBtn(btn, true, "Sending…");
        try {
            const d = await post(`/api/smartreach/campaigns/${S.cid}/send`, { confirm: true, track_opens: $("srTrack").checked, ...followOpts() });
            S.sendResult = { failed: d.failed, text: `Sent ${d.sent} of ${d.total}.${d.failed ? ` ${d.failed} failed. Go back to review to retry them.` : ""}` };
            toast(S.sendResult.text, d.failed ? "error" : "success");
        } catch (e) { toast(e.message, "error"); }
        await reloadAndShow(5);
    }

    async function scheduleNow(btn) {
        const when = $("srWhen").value;
        if (!when) return toast("Pick a date and time.", "error");
        if (new Date(when) <= new Date()) return toast("Pick a time in the future.", "error");
        const n = counts().approved;
        if (!confirm(`Schedule ${n} personalised email${n === 1 ? "" : "s"} for ${new Date(when).toLocaleString()}?`)) return;
        busyBtn(btn, true, "Scheduling…");
        try {
            const d = await post(`/api/smartreach/campaigns/${S.cid}/schedule`, { confirm: true, scheduled_at: when, timezone: TZ, ...followOpts() });
            S.sendResult = { failed: d.failed, text: `Scheduled ${d.scheduled} email${d.scheduled === 1 ? "" : "s"} for ${new Date(when).toLocaleString()}.${d.failed ? ` ${d.failed} could not be scheduled.` : ""}` };
            toast(S.sendResult.text, d.failed ? "error" : "success");
        } catch (e) { toast(e.message, "error"); }
        await reloadAndShow(5);
    }

    async function reloadAndShow(stage) {
        try { const d = await api(`/api/smartreach/campaigns/${S.cid}`); S.campaign = d.campaign; S.recipients = d.recipients; } catch (e) { /* keep old */ }
        S.stage = stage; render();
    }


    /* ---------- "See an example": a guided walkthrough with a realistic sample (nothing is sent or saved) ---------- */

    const SAMPLE_CSV = "Name,Email,Company,Position\nRahul,rahul@example.com,Infosys,HR Manager\nPriya,priya@example.com,TCS,Recruiter\nAmit,amit@example.com,Deloitte,Technical Lead\n";
    const DEMO = {
        goal: "I am looking for Software Engineer opportunities. Introduce my experience in Python, FastAPI, LLMs and RAG applications. Ask recipients whether they have relevant openings.",
        sender: "Raj\nSoftware Engineer · raj@example.com",
        rows: [["Rahul", "rahul@example.com", "Infosys", "HR Manager"], ["Priya", "priya@example.com", "TCS", "Recruiter"], ["Amit", "amit@example.com", "Deloitte", "Technical Lead"]],
        mails: [
            { who: "Rahul · Infosys · HR Manager", subject: "Software Engineering roles at Infosys: quick question",
              body: "Hi Rahul,\n\nI'm a software engineer working with Python, FastAPI and RAG-based applications, and I'm exploring roles at Infosys. As someone in HR, you'd know better than anyone whether there are openings that fit.\n\nCould you point me to the right person or role if there are?\n\nBest regards,\nRaj\nSoftware Engineer · raj@example.com" },
            { who: "Priya · TCS · Recruiter", subject: "Python / LLM engineer looking at TCS",
              body: "Hi Priya,\n\nI build LLM applications in Python and FastAPI, including retrieval-augmented generation, and TCS is on my shortlist. I'd be grateful if you could tell me whether you're hiring for anything similar.\n\nHappy to send a short summary of my projects.\n\nBest regards,\nRaj\nSoftware Engineer · raj@example.com" },
            { who: "Amit · Deloitte · Technical Lead", subject: "RAG and LLM experience: relevant to your team at Deloitte?",
              body: "Hi Amit,\n\nAs a technical lead you probably see what engineering teams need. I've shipped RAG applications with FastAPI and LLMs, and I'm looking for a software engineering role at Deloitte.\n\nIf your team has an opening, I'd welcome a short conversation.\n\nBest regards,\nRaj\nSoftware Engineer · raj@example.com" },
        ],
    };
    const DEMO_STEPS = [
        { t: "1. Upload your recipients", d: "Drop a CSV, XLSX or XLS file. Only the Email column is required; add Name, Company, Position or anything else the AI can use.",
          v: () => `<div class="sr-scroll"><table class="an-table"><thead><tr><th>Name</th><th>Email</th><th>Company</th><th>Position</th></tr></thead><tbody>${DEMO.rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
                 <p class="sr-good">✓ 3 valid recipients</p><p class="sr-hint">Invalid addresses and duplicates are skipped and counted for you.</p>` },
        { t: "2. Check the column mapping", d: "Columns are matched automatically. You can change any of them and tick extra columns for the AI to use.",
          v: () => `<div class="sr-demo-map">${[["Email", "Email"], ["Name", "Name"], ["Company", "Company"], ["Position", "Position"]].map(([a, b]) => `<div><small>${a}</small><b>${b}</b></div>`).join("")}</div>
                 <p class="sr-hint">The AI is only ever given these fields for each person, so it can't make up anything else about them.</p>` },
        { t: "3. Say what you want", d: "Describe your goal in plain words, choose a tone and a length, and add your sign-off.",
          v: () => `<div class="sr-demo-box"><small>Goal</small><p>${esc(DEMO.goal)}</p></div>
                 <div class="sr-chips-row"><span class="sr-chip info">Tone: Friendly</span><span class="sr-chip info">Length: Short</span></div>
                 <div class="sr-demo-box"><small>Sender information (sign-off)</small><p style="white-space:pre-line">${esc(DEMO.sender)}</p></div>` },
        { t: "4. A different email for every person", d: "Each email is written separately from that person's own details and your goal. Look at how the three differ in angle and wording, not just in names.",
          v: () => `<div class="sr-demo-tabs" role="tablist">${DEMO.mails.map((m, i) => `<button type="button" role="tab" class="sr-fchip ${i === demo.mail ? "active" : ""}" data-dmail="${i}">${esc(m.who.split(" · ")[0])}</button>`).join("")}</div>
                 <div class="sr-demo-mail"><small>${esc(DEMO.mails[demo.mail].who)}</small><b>${esc(DEMO.mails[demo.mail].subject)}</b><pre>${esc(DEMO.mails[demo.mail].body)}</pre></div>` },
        { t: "5. Review, edit and approve", d: "Nothing is sent until you approve it. Edit the text, regenerate one email, exclude someone, or approve everything at once.",
          v: () => `<div class="sr-list">${DEMO.mails.map((m, i) => `<article class="sr-card${i === 2 ? " off" : ""}"><div class="sr-card-head" style="cursor:default"><span class="sr-who"><strong>${esc(m.who.split(" · ")[0])}</strong><small>${esc(m.who.split(" · ").slice(1).join(" · "))}</small></span>
                   <span class="sr-subj">${esc(m.subject)}</span><span class="sr-chips">${i === 0 ? `<span class="sr-chip ok">Approved</span>` : i === 1 ? `<span class="sr-chip warn">Needs review</span>` : `<span class="sr-chip mute">Excluded</span>`}</span></div></article>`).join("")}</div>
                 <div class="sr-row"><span class="secondary an-btn sr-fake">Approve</span><span class="secondary an-btn sr-fake">Regenerate</span><span class="secondary an-btn sr-fake">Exclude</span></div>
                 <p class="sr-hint">Editing an email cancels its approval, so what you approve is exactly what gets sent.</p>` },
        { t: "6. Send now or schedule", d: "Only approved emails go out, after one last confirmation. You can also add automatic follow-ups for people who don't reply.",
          v: () => `<div class="sr-summary"><div><b>1</b><span>approved, ready to go</span></div><div><b>1</b><span>written but not approved (won't be sent)</span></div><div><b>1</b><span>excluded</span></div></div>
                 <div class="sr-two"><div class="sr-box"><h4>Send now</h4><p>Sends the approved emails one by one.</p></div><div class="sr-box"><h4>Schedule</h4><p>Pick a date and time. Scheduled emails appear under Schedule.</p></div></div>
                 <p class="sr-hint">Results flow into History, Follow-ups and Analytics like any other campaign.</p>` },
    ];
    const demo = { step: 0, mail: 0, opener: null };

    function demoHtml() {
        const st = DEMO_STEPS[demo.step], last = demo.step === DEMO_STEPS.length - 1;
        return `<div class="sr-modal-card" role="dialog" aria-modal="true" aria-labelledby="srDemoTitle" tabindex="-1">
            <div class="sr-modal-top"><span class="sr-demo-tag">Example · nothing is sent or saved</span>
              <button type="button" class="secondary an-btn" data-demo="close" aria-label="Close example">✕</button></div>
            <ol class="sr-dots" aria-label="Steps">${DEMO_STEPS.map((_, i) => `<li><button type="button" class="${i === demo.step ? "on" : i < demo.step ? "done" : ""}" data-demo-go="${i}" aria-label="Step ${i + 1}" ${i === demo.step ? 'aria-current="step"' : ""}></button></li>`).join("")}</ol>
            <h3 id="srDemoTitle">${esc(st.t)}</h3><p class="sr-hint">${esc(st.d)}</p>
            <div class="sr-demo-view">${st.v()}</div>
            <div class="sr-actions"><div class="sr-row"><button type="button" class="secondary an-btn" data-demo="prev" ${demo.step ? "" : "disabled"}>Back</button>
              <button type="button" class="secondary an-btn" data-demo="csv">Download sample file</button></div>
              ${last ? `<button type="button" class="send an-btn" data-demo="start">Start with my own file</button>` : `<button type="button" class="send an-btn" data-demo="next">Next</button>`}</div></div>`;
    }

    function paintDemo() {
        const m = $("srDemo"); if (!m) return;
        m.innerHTML = demoHtml();
        const card = m.querySelector(".sr-modal-card");
        const focused = document.activeElement && m.contains(document.activeElement);
        if (!focused) card.focus();
    }

    function closeDemo(toUpload) {
        const m = $("srDemo"); if (!m) return;
        m.remove(); document.removeEventListener("keydown", demoKeys);
        document.body.classList.remove("sr-modal-open");
        if (toUpload) { S.stage = 1; render(); const d = $("srDrop"); if (d) d.focus(); }
        else if (demo.opener && document.contains(demo.opener)) demo.opener.focus();
    }

    function demoKeys(e) {
        const m = $("srDemo"); if (!m) return;
        if (e.key === "Escape") { e.preventDefault(); closeDemo(false); }
        else if (e.key === "ArrowRight" && demo.step < DEMO_STEPS.length - 1) { demo.step++; paintDemo(); }
        else if (e.key === "ArrowLeft" && demo.step > 0) { demo.step--; paintDemo(); }
        else if (e.key === "Tab") {                      // keep focus inside the dialog
            const f = [...m.querySelectorAll("button:not([disabled])")]; if (!f.length) return;
            const first = f[0], last = f[f.length - 1];
            if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
            else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
        }
    }

    function openDemo() {
        if ($("srDemo")) return;
        demo.step = 0; demo.mail = 0; demo.opener = document.activeElement;
        const m = document.createElement("div");
        m.id = "srDemo"; m.className = "sr-modal enter";
        setTimeout(() => m.classList.remove("enter"), 300);   // animate on open only, not on every step
        m.addEventListener("click", (e) => {
            if (e.target === m) return closeDemo(false);
            const b = e.target.closest("button"); if (!b) return;
            if (b.dataset.demoGo !== undefined) { demo.step = Number(b.dataset.demoGo); paintDemo(); }
            else if (b.dataset.dmail !== undefined) { demo.mail = Number(b.dataset.dmail); paintDemo(); }
            else if (b.dataset.demo === "next") { demo.step++; paintDemo(); }
            else if (b.dataset.demo === "prev") { demo.step--; paintDemo(); }
            else if (b.dataset.demo === "close") closeDemo(false);
            else if (b.dataset.demo === "start") closeDemo(true);
            else if (b.dataset.demo === "csv") {
                const a = document.createElement("a");
                a.href = URL.createObjectURL(new Blob([SAMPLE_CSV], { type: "text/csv" })); a.download = "smart-send-sample.csv";
                a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
            }
        });
        document.body.appendChild(m); document.body.classList.add("sr-modal-open");
        document.addEventListener("keydown", demoKeys);
        paintDemo();
    }

    /* ---------- wiring ---------- */

    function init() {
        const tabs = $("bulkModeTabs"), p = panel();
        if (!tabs || !p) return;
        tabs.addEventListener("click", (e) => { const b = e.target.closest("[data-mode]"); if (b) setMode(b.dataset.mode); });
        p.addEventListener("click", async (e) => {
            if (e.target.closest("#srList")) return onListClick(e);
            const g = e.target.closest("[data-go]");
            if (g) return go(Number(g.dataset.go));
            const ar = e.target.closest("[data-att-remove]");
            if (ar) { const a = S.form.attachments.splice(Number(ar.dataset.attRemove), 1)[0]; if (a && a.saved) (S.form.removed = S.form.removed || []).push(a.filename); return attList(); }
            const f = e.target.closest("[data-filter]");
            if (f) { S.filter = f.dataset.filter; p.querySelectorAll("[data-filter]").forEach((b) => b.classList.toggle("active", b === f)); return paintList(); }
            const t = e.target.closest("[data-act]"); if (!t) return;
            const act = t.dataset.act;
            if (act === "demo") openDemo();
            else if (act === "back") go(S.stage === 3 && !S.parsed ? 1 : Math.max(1, S.stage - 1));
            else if (act === "to2") go(2);
            else if (act === "to3") go(3);
            else if (act === "att-pick") $("srAttInput").click();
            else if (act === "create") createCampaign();
            else if (act === "open") openCampaign(Number(t.dataset.id));
            else if (act === "delete") {
                if (!confirm("Delete this Smart Send campaign and its drafts? Emails already sent stay in your history.")) return;
                try { await api(`/api/smartreach/campaigns/${t.dataset.id}`, { method: "DELETE" }); loadDrafts(); } catch (err) { toast(err.message, "error"); }
            }
            else if (act === "home") { resetDraft(); render(); }
            else if (act === "gen") generateLoop();
            else if (act === "stop") pauseLoop();
            else if (act === "approve-all") bulkApprove(true);
            else if (act === "unapprove-all") bulkApprove(false);
            else if (act === "to5") { S.sendResult = null; go(5); }
            else if (act === "to4") go(4);
            else if (act === "send-now") sendNow(t);
            else if (act === "schedule") scheduleNow(t);
        });
        p.addEventListener("change", (e) => {
            const m = e.target.closest("[data-map]");
            if (m) { S.mapping[m.dataset.map] = m.value || null; S.dirty = true; if (S.stage === 2) { stage2(); } return; }
            const c = e.target.closest("[data-custom]");
            if (c) { c.checked ? S.custom.add(c.dataset.custom) : S.custom.delete(c.dataset.custom); S.dirty = true; }
        });
        p.addEventListener("focusout", (e) => { if (e.target.closest("#srList")) onListFocusOut(e); });
    }

    window.smartSendOpen = (id) => openCampaign(Number(id));      // used by the AI Copilot ("open my campaign")
    document.addEventListener("DOMContentLoaded", init);
})();
