/* Feature Guide: a sidebar of every AutoMail feature; each opens an animated, step-by-step walkthrough with a realistic example.
   Scenes are plain data (see SCENE ITEMS below) so adding or editing a lesson never touches layout code. Pure front-end: no API calls. */
(function () {
    "use strict";
    const $ = (id) => document.getElementById(id);
    const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    const REDUCED = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
    const LS = { get: (k, d) => { try { const v = localStorage.getItem("gd_" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
                 set: (k, v) => { try { localStorage.setItem("gd_" + k, JSON.stringify(v)); } catch (e) { /* private mode */ } } };

    /* SCENE ITEMS (each becomes one animated element, staggered in order)
       ["field", label, text]        a form field; the text is typed in
       ["area", label, text]         a multi-line field; typed in
       ["btn", label, {press}]       a button; with press a cursor clicks it
       ["chat", "user"|"bot", text]  a chat bubble (user text is typed in)
       ["row", icon, title, meta, badge, tone]   a list row; tone = ok|warn|bad|info
       ["bars", [numbers], [labels]] a growing bar chart
       ["stat", value, label]        a big number tile (use several in a row: they sit side by side)
       ["chips", [texts]]            small pills
       ["toggle", label, on]         a switch that flips on
       ["note", text]                a highlighted tip */

    const GROUPS = [
        { name: "Get started", items: ["start"] },
        { name: "Write & send", items: ["pilot", "compose", "smart", "bulk", "templates"] },
        { name: "Automate", items: ["schedule", "followups"] },
        { name: "Your inbox", items: ["inbox", "analysis", "replies", "sent"] },
        { name: "Track results", items: ["history", "analytics"] },
        { name: "Voice", items: ["voice"] },
    ];

    const F = {
        start: { icon: "🚀", name: "Getting started", tab: "compose", tryText: "Compose your first email", blurb: "Connect Gmail and send your first email in under two minutes.", steps: [
            { title: "Sign in with Google", text: "AutoMail uses your own Gmail account, so emails come from your address and replies land in your inbox. You sign in once.", tip: "Your Google tokens are encrypted and never shared.",
              scene: [["btn", "Continue with Google", { press: true }], ["row", "✅", "Gmail connected", "you@gmail.com", "Connected", "ok"]] },
            { title: "Pick what you want to do", text: "The top menu is your toolbox: Compose for one email, Bulk for many, Schedule to send later, Inbox to read and reply.",
              scene: [["chips", ["Compose", "Bulk", "Schedule", "Follow-ups", "Inbox", "Analytics"]], ["note", "Not sure where to start? Press Compose."]] },
            { title: "Write with AI", text: "Describe the email in a sentence and AI writes a clean draft with a subject and body. You can edit anything.",
              scene: [["field", "What is it about?", "Ask my manager for 2 days leave"], ["btn", "Generate Email", { press: true }], ["chat", "bot", "Subject: Leave Request – 2 Days. Dear Manager, I would like to request leave on…"]] },
            { title: "Review, then send", text: "You always see a preview first. Nothing leaves your account until you press Send.",
              scene: [["row", "✉️", "Leave Request – 2 Days", "To: manager@company.com", "Preview", "info"], ["btn", "Send", { press: true }], ["row", "✅", "Sent", "Just now", "Delivered", "ok"]] },
        ] },

        pilot: { icon: "🧑‍✈️", name: "AI Pilot", tab: "assistant", tryText: "Open AI Pilot", blurb: "Just ask. It opens screens, answers questions about your mail and writes emails.", steps: [
            { title: "Open the Pilot", text: "Tap the Pilot tab, or the floating plane icon if you switched the 🧑‍✈️ AI Pilot toggle on. Minimize it with “–” and it shrinks to an icon.",
              scene: [["toggle", "AI Pilot (always visible)", true], ["chips", ["Open analytics", "Who hasn't replied?", "How is my inbox looking?"]]] },
            { title: "Ask about your mail", text: "Ask in plain words, typos included. Answers come from your real data in an instant.",
              scene: [["chat", "user", "how many mails i have sent"], ["chat", "bot", "You have sent 18 emails. 11 were replied to."]] },
            { title: "Ask it to do things", text: "“Open the schedule page”, “switch to dark mode”, “show who hasn't replied this month”. It takes you there.",
              scene: [["chat", "user", "who hasn't replied this month?"], ["row", "👤", "Priya Sharma", "Sent 12 Dec · no reply", "Waiting", "warn"], ["row", "👤", "Rahul Verma", "Sent 9 Dec · no reply", "Waiting", "warn"]] },
            { title: "It asks before acting", text: "Sending, scheduling and cancelling always show an OK card first. Say “yes” or press Confirm.",
              scene: [["chat", "user", "send mail to sam@acme.com that I am on leave tomorrow"], ["row", "✉️", "Send “Leave tomorrow” to sam@acme.com", "Needs your OK", "Confirm?", "warn"], ["btn", "Confirm", { press: true }]] },
        ] },

        compose: { icon: "✉️", name: "AI compose", tab: "compose", tryText: "Write an email", blurb: "Describe an email in a sentence. AI writes the subject and body.", steps: [
            { title: "Fill in who and why", text: "Add the recipient and a short description of what you want to say.",
              scene: [["field", "To", "anita@bluepeak.io"], ["field", "Topic", "Follow up on yesterday's demo and share pricing"]] },
            { title: "Generate", text: "One click and AI drafts a subject and a polished body. Use “Generate body” if you already wrote a subject.",
              scene: [["btn", "Generate Email", { press: true }], ["field", "Subject", "Following up on yesterday's demo"], ["area", "Body", "Hi Anita,\nThank you for your time yesterday. As promised, here is our pricing…"]] },
            { title: "Attach and tweak", text: "Edit any word, attach files and choose the tone. It is your email; AI just gives you a head start.",
              scene: [["btn", "📎 Attach files"], ["chips", ["Professional", "Friendly", "Short"]]] },
            { title: "Preview and send", text: "Check the preview, then send now or schedule it for later.",
              scene: [["btn", "Send", { press: true }], ["row", "✅", "Following up on yesterday's demo", "anita@bluepeak.io", "Sent", "ok"]] },
        ] },

        smart: { icon: "🎯", name: "Smart Send AI", tab: "bulk", mode: "smartreach", tryText: "Open Smart Send AI", blurb: "A different, personal email for every person on your list.", steps: [
            { title: "Upload your list", text: "Add a CSV with names, emails and anything useful (company, role). More details give better personalisation.",
              scene: [["btn", "Upload CSV", { press: true }], ["row", "👤", "Priya · Acme · Designer", "priya@acme.com", "", "info"], ["row", "👤", "Rahul · Zeta · Founder", "rahul@zeta.io", "", "info"]] },
            { title: "Say what you want", text: "Write one instruction for the whole list, for example what you offer and the tone.",
              scene: [["area", "Instruction", "Invite them to a 15 minute demo of our design tool. Keep it warm and short."]] },
            { title: "AI writes each one", text: "Every person gets their own email, mentioning what is relevant to them.",
              scene: [["chat", "bot", "Hi Priya, as a designer at Acme you might like how our tool…"], ["chat", "bot", "Hi Rahul, building Zeta takes focus, so our 15 minute demo…"]] },
            { title: "Approve before sending", text: "Read, edit or remove any email. Only the ones you approve are sent.",
              scene: [["row", "✅", "Priya Sharma", "Approved", "Ready", "ok"], ["row", "✏️", "Rahul Verma", "Edited", "Ready", "ok"], ["btn", "Send approved", { press: true }]] },
        ] },

        bulk: { icon: "📨", name: "Bulk campaigns", tab: "bulk", tryText: "Open Bulk", blurb: "Send one email to hundreds of people at once.", steps: [
            { title: "Add recipients", text: "Paste emails or upload a CSV. Up to 500 per campaign.",
              scene: [["btn", "Upload CSV or paste emails", { press: true }], ["stat", "120", "Recipients"], ["stat", "0", "Duplicates"]] },
            { title: "Write once", text: "Use placeholders such as {name} and each person sees their own name.",
              scene: [["field", "Subject", "Hello {name}, a quick update"], ["area", "Body", "Hi {name},\nHere is what is new this month…"]] },
            { title: "Name your campaign", text: "A clear name makes it easy to find in History later.",
              scene: [["field", "Campaign name", "December product update"]] },
            { title: "Send and watch", text: "Progress updates live. Failed addresses are listed so you can fix them.",
              scene: [["bars", [20, 55, 80, 100], ["25%", "50%", "75%", "100%"]], ["row", "✅", "December product update", "118 sent · 2 failed", "Done", "ok"]] },
        ] },

        templates: { icon: "📑", name: "Templates", tab: "templates", tryText: "Open Templates", blurb: "Ready-made emails you can personalise or save for reuse.", steps: [
            { title: "Browse the library", text: "Start from ready-made templates for introductions, follow-ups, invitations and more.",
              scene: [["row", "📑", "Introduction", "Cold outreach", "Use", "info"], ["row", "📑", "Meeting request", "Scheduling", "Use", "info"], ["row", "📑", "Thank you", "After a call", "Use", "info"]] },
            { title: "Open one", text: "Pick a template and it fills the compose screen for you.",
              scene: [["btn", "Use template", { press: true }], ["field", "Subject", "Quick introduction"], ["area", "Body", "Hi {name},\nI am reaching out because…"]] },
            { title: "Personalise with AI", text: "Ask AI to adapt it to a person or company in one click.",
              scene: [["btn", "✨ Personalise with AI", { press: true }], ["chat", "bot", "Hi Anita, I saw Bluepeak just launched…"]] },
            { title: "Save your own", text: "Wrote something great? Save it as a template and reuse it any time.",
              scene: [["btn", "Save as template", { press: true }], ["row", "✅", "My demo follow-up", "Saved", "New", "ok"]] },
        ] },

        schedule: { icon: "🗓", name: "Smart scheduling", tab: "schedule", tryText: "Open Schedule", blurb: "Send at the perfect time, even while you sleep.", steps: [
            { title: "Write the email", text: "Compose as usual, then choose Schedule instead of Send.",
              scene: [["field", "Subject", "Monday check-in"], ["btn", "Schedule", { press: true }]] },
            { title: "Pick date, time and zone", text: "Choose a time zone so it lands at 9am for your reader, not for you.",
              scene: [["field", "Date", "Mon 15 Dec"], ["field", "Time", "09:00"], ["field", "Time zone", "Asia/Kolkata"]] },
            { title: "Repeat if you like", text: "Make it daily, weekly or monthly for newsletters and reminders.",
              scene: [["chips", ["Once", "Daily", "Weekly", "Monthly"]], ["toggle", "Repeat every week", true]] },
            { title: "See it on the calendar", text: "Every scheduled email shows on the calendar. Cancel or edit any time before it goes.",
              scene: [["row", "🗓", "Monday check-in", "Mon 15 Dec · 09:00", "Scheduled", "info"], ["btn", "Cancel", {}]] },
        ] },

        followups: { icon: "🔁", name: "Auto follow-ups", tab: "followups", tryText: "Open Follow-ups", blurb: "Polite nudges that stop the moment someone replies.", steps: [
            { title: "Choose an email", text: "Pick a sent email you want to follow up on if there is no answer.",
              scene: [["row", "✉️", "Proposal for Q1", "To: anita@bluepeak.io", "Sent", "info"]] },
            { title: "Set the rhythm", text: "Say how many days to wait and how many nudges to send.",
              scene: [["field", "Wait", "3 days"], ["field", "Nudges", "2"], ["toggle", "Stop when they reply", true]] },
            { title: "Threaded and gentle", text: "Follow-ups go in the same thread so it reads as a natural reminder.",
              scene: [["chat", "bot", "Hi Anita, just checking you saw my note on the proposal. Happy to answer questions."]] },
            { title: "It stops by itself", text: "When the recipient replies, the follow-up is cancelled automatically. You can also pause or resume any one.",
              scene: [["row", "⏸", "Proposal for Q1", "Reply received", "Stopped", "ok"], ["row", "⏳", "Pricing question", "Next nudge in 2 days", "Active", "warn"]] },
        ] },

        inbox: { icon: "📥", name: "Gmail inbox", tab: "inbox", tryText: "Open Inbox", blurb: "Read and open your Gmail conversations without leaving AutoMail.", steps: [
            { title: "Your mail, one place", text: "Your recent Gmail messages show up here, no switching tabs.",
              scene: [["row", "📩", "Anita Rao", "Re: Proposal for Q1", "New", "info"], ["row", "📩", "Sam Lee", "Meeting on Thursday", "", "info"]] },
            { title: "Open a conversation", text: "Click any message to read the whole thread.",
              scene: [["btn", "Open", { press: true }], ["chat", "bot", "Anita: Thanks, the proposal looks good. Can we talk Thursday?"]] },
            { title: "Reply in a click", text: "Jump to Reply Assistant to get a draft reply written for you.",
              scene: [["btn", "Reply with AI", { press: true }]] },
            { title: "Read-only by default", text: "AutoMail only reads your inbox when you allow it, and never changes your mail without asking.", tip: "You can disconnect Gmail any time from the account menu.",
              scene: [["toggle", "Allow reading my inbox", true]] },
        ] },

        analysis: { icon: "🧠", name: "Inbox Analysis", tab: "inboxanalysis", tryText: "Analyse my inbox", blurb: "AI sorts your inbox by what needs you, Critical to Low.", steps: [
            { title: "Run the analysis", text: "One click and AI reads your latest messages.",
              scene: [["btn", "Analyse inbox", { press: true }], ["stat", "50", "Messages read"]] },
            { title: "Everything is ranked", text: "Replies due, tasks, meetings and deadlines, sorted by importance.",
              scene: [["row", "🔴", "Invoice due tomorrow", "Finance", "Critical", "bad"], ["row", "🟠", "Reply to Anita", "Waiting 2 days", "High", "warn"], ["row", "🟢", "Newsletter", "Read later", "Low", "ok"]] },
            { title: "Know the next step", text: "Each item says what to do, such as reply, attend or pay.",
              scene: [["note", "Reply to Anita: she asked about Thursday. Suggested: confirm 3pm."]] },
            { title: "Act on it", text: "Open the message or draft a reply straight from the list.",
              scene: [["btn", "Draft reply", { press: true }]] },
        ] },

        replies: { icon: "💬", name: "Reply Assistant", tab: "replies", tryText: "Open Reply Assistant", blurb: "Read the thread, get a ready-to-send draft reply.", steps: [
            { title: "Pick a conversation", text: "Choose any thread that needs an answer.",
              scene: [["row", "💬", "Anita Rao", "Can we talk Thursday?", "Needs reply", "warn"]] },
            { title: "AI reads it for you", text: "It summarises the thread and spots what is being asked.",
              scene: [["note", "She asks to meet Thursday and wants the pricing sheet."]] },
            { title: "Get a draft", text: "A friendly draft appears. Change the tone or edit freely.",
              scene: [["btn", "Draft reply", { press: true }], ["area", "Draft", "Hi Anita,\nThursday works. I will send the pricing sheet before then."]] },
            { title: "You press Send", text: "Nothing is sent until you click Send.",
              scene: [["btn", "Send reply", { press: true }], ["row", "✅", "Reply to Anita", "Just now", "Sent", "ok"]] },
        ] },

        sent: { icon: "📤", name: "Sent", tab: "sent", tryText: "Open Sent", blurb: "Everything you have sent, searchable, with reply status.", steps: [
            { title: "All sent emails", text: "A clean list of what went out, newest first.",
              scene: [["row", "✉️", "Proposal for Q1", "anita@bluepeak.io", "Replied", "ok"], ["row", "✉️", "Monday check-in", "team@company.com", "Sent", "info"]] },
            { title: "Search", text: "Search by person, subject or date to find anything quickly.",
              scene: [["field", "Search", "proposal"]] },
            { title: "See who replied", text: "Badges show replies and bounces at a glance.",
              scene: [["chips", ["Replied", "No reply", "Bounced"]]] },
            { title: "Open the thread", text: "Click a row to read what you sent and any answer.",
              scene: [["btn", "Open thread", { press: true }]] },
        ] },

        history: { icon: "🕘", name: "History", tab: "history", tryText: "Open History", blurb: "Every campaign you have sent, with its results.", steps: [
            { title: "Your campaigns", text: "Each bulk or Smart Send run is saved here with its name and counts.",
              scene: [["row", "📨", "December product update", "120 emails", "118 sent", "ok"], ["row", "📨", "Webinar invite", "60 emails", "60 sent", "ok"]] },
            { title: "Open one", text: "See exactly who received it and who didn't.",
              scene: [["btn", "View details", { press: true }]] },
            { title: "Retry failures", text: "Fix a mistyped address and send to just the failed ones.",
              scene: [["row", "⚠️", "jon@acme.cm", "Invalid domain", "Failed", "bad"], ["btn", "Retry failed", { press: true }]] },
            { title: "Reuse", text: "Open a past campaign as the starting point for the next one.",
              scene: [["btn", "Duplicate campaign"]] },
        ] },

        analytics: { icon: "📊", name: "Analytics & insights", tab: "analytics", tryText: "Open Analytics", blurb: "Reply rates, bounces, unanswered emails and AI insights.", steps: [
            { title: "The big numbers", text: "Sent, replied and bounced at the top, so you know how you are doing.",
              scene: [["stat", "18", "Sent"], ["stat", "11", "Replied"], ["stat", "1", "Bounced"]] },
            { title: "Trends", text: "Charts show how replies change over time.",
              scene: [["bars", [30, 45, 40, 70, 85], ["Mon", "Tue", "Wed", "Thu", "Fri"]]] },
            { title: "Who needs a nudge", text: "Unanswered emails are listed, with a suggestion for each.",
              scene: [["row", "👤", "Priya Sharma", "No reply in 5 days", "Follow up", "warn"]] },
            { title: "AI insights", text: "Plain-English advice, like the best day and time to send.",
              scene: [["note", "Your emails sent on Tuesday mornings get 2× more replies."]] },
        ] },

        voice: { icon: "🎙", name: "Voice Agent", tab: "assistant", tryText: "Try the Voice Agent", blurb: "Hands-free: speak and the Pilot listens, answers and acts.", steps: [
            { title: "Switch it on", text: "In the Pilot header flip the 📮 Voice Agent switch to ON. Allow the microphone when your browser asks.",
              scene: [["toggle", "📮 Voice Agent", true], ["note", "It uses your device's built-in microphone, no setup."]] },
            { title: "Just speak", text: "Say what you want, like “show my scheduled emails”. It stays on, listening, until you turn it OFF.",
              scene: [["chat", "user", "show my scheduled emails"], ["chat", "bot", "Opening your schedule. You have 2 emails scheduled."]] },
            { title: "It answers out loud", text: "Replies are spoken. Say something or press Esc to cut it off.",
              scene: [["chips", ["🔊 Speaking…", "Esc to silence"]]] },
            { title: "Stays on while you work", text: "Move between pages, minimize the Pilot: it keeps listening until you turn it OFF.",
              scene: [["row", "🎙", "Listening", "Across every page", "ON", "ok"]] },
        ] },
    };

    const ORDER = GROUPS.flatMap((g) => g.items);
    const S = { key: LS.get("key", "start"), step: 0, auto: LS.get("auto", true), timer: null, built: false, gen: 0, q: "" };
    const STEP_MS = 7500;

    /* ------------------------------------------------------------ rendering */

    function sceneHtml(scene) {
        const html = []; let statRun = [];
        const flush = () => { if (statRun.length) { html.push(`<div class="gd-stats">${statRun.join("")}</div>`); statRun = []; } };
        scene.forEach((it, i) => {
            const [kind, a, b, c, d, e] = it, st = `style="--i:${i}"`;
            if (kind === "stat") { statRun.push(`<div class="gd-stat gd-in" ${st}><b data-count="${esc(a)}">${esc(a)}</b><span>${esc(b)}</span></div>`); return; }
            flush();
            if (kind === "field") html.push(`<div class="gd-field gd-in" ${st}><label>${esc(a)}</label><div class="gd-input"><span class="gd-type" data-type="${esc(b)}"></span><i class="gd-caret"></i></div></div>`);
            else if (kind === "area") html.push(`<div class="gd-field gd-in" ${st}><label>${esc(a)}</label><div class="gd-input gd-area"><span class="gd-type" data-type="${esc(b)}"></span><i class="gd-caret"></i></div></div>`);
            else if (kind === "btn") html.push(`<div class="gd-btnwrap gd-in" ${st}><button type="button" class="gd-btn ${b && b.press ? "gd-press" : ""}" tabindex="-1">${esc(a)}</button>${b && b.press ? `<span class="gd-cursor" aria-hidden="true">${CURSOR}</span>` : ""}</div>`);
            else if (kind === "chat") html.push(`<div class="gd-chat ${a === "user" ? "user" : "bot"} gd-in" ${st}><div class="gd-bubble ${a === "user" ? "gd-typewrite" : ""}" ${a === "user" ? `data-type="${esc(b)}"` : ""}>${a === "user" ? "" : esc(b)}</div></div>`);
            else if (kind === "row") html.push(`<div class="gd-row gd-in" ${st}><span class="gd-ico">${esc(a)}</span><div class="gd-rowt"><b>${esc(b)}</b><small>${esc(c)}</small></div>${d ? `<span class="gd-badge ${esc(e || "info")}">${esc(d)}</span>` : ""}</div>`);
            else if (kind === "bars") html.push(`<div class="gd-bars gd-in" ${st}>${a.map((v, k) => `<div class="gd-bar"><i style="--h:${Number(v)}%;--k:${k}"></i><small>${esc((b || [])[k] || "")}</small></div>`).join("")}</div>`);
            else if (kind === "chips") html.push(`<div class="gd-chips gd-in" ${st}>${a.map((t, k) => `<span style="--k:${k}">${esc(t)}</span>`).join("")}</div>`);
            else if (kind === "toggle") html.push(`<div class="gd-togrow gd-in" ${st}><span>${esc(a)}</span><span class="gd-tog" data-on="${b ? 1 : 0}"><i></i></span></div>`);
            else if (kind === "note") html.push(`<div class="gd-note gd-in" ${st}>💡 ${esc(a)}</div>`);
        });
        flush();
        return html.join("");
    }
    const CURSOR = `<svg viewBox="0 0 24 24" width="22" height="22"><path d="M5 3l14 8-6 2-2 6z" fill="currentColor" stroke="#fff" stroke-width="1.4" stroke-linejoin="round"/></svg>`;

    function type(el, text, speed, then) {
        if (REDUCED) { el.textContent = text; then && then(); return; }
        let i = 0; const g = S.gen;
        (function tick() { if (g !== S.gen || !el.isConnected) return; i = Math.min(text.length, i + 1); el.textContent = text.slice(0, i); if (i < text.length) setTimeout(tick, speed); else then && then(); })();
    }
    function animateStage(stage) {
        const g = S.gen, nodes = [...stage.querySelectorAll("[data-type]")];
        nodes.forEach((n, k) => { const t = n.dataset.type; setTimeout(() => { if (g === S.gen) { n.closest(".gd-input")?.classList.add("typing"); type(n, t, t.length > 60 ? 12 : 26, () => n.closest(".gd-input")?.classList.remove("typing")); } }, 350 + k * 650); });
        stage.querySelectorAll(".gd-tog[data-on=\"1\"]").forEach((n) => setTimeout(() => { if (g === S.gen) n.classList.add("on"); }, REDUCED ? 0 : 1000));
        stage.querySelectorAll("[data-count]").forEach((n) => {
            const raw = n.dataset.count, num = parseFloat(raw); if (REDUCED || isNaN(num) || !/^\d+$/.test(raw)) return;
            const t0 = performance.now(), dur = 900; n.textContent = "0";
            (function f(now) { if (g !== S.gen || !n.isConnected) return; const p = Math.min(1, (now - t0) / dur); n.textContent = Math.round(num * (1 - Math.pow(1 - p, 3))); if (p < 1) requestAnimationFrame(f); })(t0);
        });
    }

    function sidebarHtml() {
        const q = S.q.trim().toLowerCase();
        return GROUPS.map((g) => {
            const items = g.items.filter((k) => !q || (F[k].name + " " + F[k].blurb).toLowerCase().includes(q));
            if (!items.length) return "";
            return `<div class="gd-group"><div class="gd-gname">${esc(g.name)}</div>${items.map((k) => `<button type="button" class="gd-item ${k === S.key ? "active" : ""}" data-key="${k}" aria-current="${k === S.key}"><span class="gd-iico">${F[k].icon}</span><span class="gd-itext"><b>${esc(F[k].name)}</b><small>${esc(F[k].blurb)}</small></span></button>`).join("")}</div>`;
        }).join("") || `<p class="gd-empty">No feature matches “${esc(S.q)}”.</p>`;
    }

    function build() {
        const root = $("guideRoot"); if (!root || S.built) return; S.built = true;
        root.innerHTML = `
          <aside class="gd-side" id="gdSide" aria-label="AutoMail features">
            <div class="gd-search"><input id="gdSearch" type="search" placeholder="Search features" autocomplete="off" aria-label="Search features"></div>
            <div class="gd-list" id="gdList"></div>
          </aside>
          <section class="gd-main" id="gdMain" aria-live="polite"></section>`;
        $("gdList").innerHTML = sidebarHtml();
        $("gdList").addEventListener("click", (e) => { const b = e.target.closest(".gd-item"); if (b) open(b.dataset.key); });
        $("gdSearch").addEventListener("input", (e) => { S.q = e.target.value; $("gdList").innerHTML = sidebarHtml(); });
        $("gdMain").addEventListener("click", (e) => {
            const a = e.target.closest("[data-gd]"); if (!a) return;
            const v = a.dataset.gd;
            if (v === "next") go(S.step + 1, true); else if (v === "prev") go(S.step - 1, true);
            else if (v === "auto") { S.auto = !S.auto; LS.set("auto", S.auto); paintAuto(); schedule(); }
            else if (v === "dot") go(Number(a.dataset.i), true);
            else if (v === "replay") go(S.step, true);
            else if (v === "try") tryIt();
            else if (v === "nextf") open(ORDER[(ORDER.indexOf(S.key) + 1) % ORDER.length]);
        });
        root.addEventListener("keydown", (e) => { if (/INPUT/.test(e.target.tagName)) return; if (e.key === "ArrowRight") go(S.step + 1, true); if (e.key === "ArrowLeft") go(S.step - 1, true); });
        root.addEventListener("mouseenter", () => { S.hover = true; clearTimeout(S.timer); });
        root.addEventListener("mouseleave", () => { S.hover = false; schedule(); });
        open(F[S.key] ? S.key : "start", true);
    }

    function open(key, silent) {
        if (!F[key]) key = "start";
        S.key = key; S.step = 0; LS.set("key", key);
        document.querySelectorAll("#gdList .gd-item").forEach((b) => { const on = b.dataset.key === key; b.classList.toggle("active", on); b.setAttribute("aria-current", on); if (on && !silent) b.scrollIntoView({ block: "nearest", behavior: "smooth" }); });
        const f = F[key], main = $("gdMain");
        main.innerHTML = `
          <header class="gd-head gd-swap"><span class="gd-hico">${f.icon}</span><div><h2>${esc(f.name)}</h2><p>${esc(f.blurb)}</p></div>
            <button type="button" class="gd-try" data-gd="try">${esc(f.tryText)} →</button></header>
          <div class="gd-prog" id="gdProg" role="tablist" aria-label="Steps">${f.steps.map((s, i) => `<button type="button" role="tab" data-gd="dot" data-i="${i}" aria-label="Step ${i + 1}: ${esc(s.title)}"><span></span></button>`).join("")}</div>
          <div class="gd-card">
            <div class="gd-copy" id="gdCopy"></div>
            <div class="gd-window" aria-hidden="true"><div class="gd-wbar"><i></i><i></i><i></i><span>AutoMail · ${esc(f.name)}</span></div><div class="gd-stage" id="gdStage"></div></div>
          </div>
          <footer class="gd-foot">
            <button type="button" class="gd-nav" data-gd="prev" id="gdPrev">← Back</button>
            <button type="button" class="gd-auto" data-gd="auto" id="gdAuto"></button>
            <button type="button" class="gd-nav" data-gd="replay" title="Replay this step">↻ Replay</button>
            <button type="button" class="gd-nav primary" data-gd="next" id="gdNext">Next →</button>
          </footer>`;
        paintAuto(); go(0, false);
    }

    function paintAuto() { const b = $("gdAuto"); if (b) { b.textContent = S.auto ? "⏸ Auto-play on" : "▶ Auto-play off"; b.setAttribute("aria-pressed", S.auto); } }

    function go(i, manual) {
        const f = F[S.key], n = f.steps.length;
        if (i >= n) return finish();
        if (i < 0) i = 0;
        S.step = i; S.gen++;
        const st = f.steps[i], copy = $("gdCopy"), stage = $("gdStage"); if (!copy || !stage) return;
        copy.innerHTML = `<div class="gd-stepno">Step ${i + 1} of ${n}</div><h3>${esc(st.title)}</h3><p>${esc(st.text)}</p>${st.tip ? `<div class="gd-tip">💡 ${esc(st.tip)}</div>` : ""}`;
        copy.classList.remove("gd-swap"); void copy.offsetWidth; copy.classList.add("gd-swap");
        stage.innerHTML = sceneHtml(st.scene); stage.classList.remove("gd-go"); void stage.offsetWidth; stage.classList.add("gd-go");
        animateStage(stage);
        document.querySelectorAll("#gdProg button").forEach((b, k) => { b.classList.toggle("done", k < i); b.classList.toggle("on", k === i); b.setAttribute("aria-selected", k === i); });
        $("gdPrev").disabled = i === 0; $("gdNext").textContent = i === n - 1 ? "Finish ✓" : "Next →";
        schedule();
    }
    function schedule() {
        clearTimeout(S.timer);
        const bar = document.querySelector("#gdProg .on span"); if (bar) { bar.style.animation = "none"; void bar.offsetWidth; bar.style.animation = S.auto && !REDUCED ? `gdFill ${STEP_MS}ms linear forwards` : "none"; }
        if (S.auto && !S.hover && document.getElementById("screenGuide")?.classList.contains("active")) S.timer = setTimeout(() => go(S.step + 1, false), STEP_MS);
    }
    function finish() {
        clearTimeout(S.timer);
        const f = F[S.key], next = F[ORDER[(ORDER.indexOf(S.key) + 1) % ORDER.length]];
        $("gdCopy").innerHTML = `<div class="gd-stepno">All done 🎉</div><h3>You know ${esc(f.name)}</h3><p>Ready to try it for real? Or keep exploring.</p><div class="gd-finish"><button type="button" class="gd-try" data-gd="try">${esc(f.tryText)} →</button><button type="button" class="gd-nav" data-gd="nextf">Next: ${esc(next.name)} →</button></div>`;
        $("gdStage").innerHTML = `<div class="gd-done gd-in" style="--i:0">✅</div>`;
        document.querySelectorAll("#gdProg button").forEach((b) => { b.classList.add("done"); b.classList.remove("on"); });
    }
    function tryIt() {
        const f = F[S.key]; if (typeof window.switchTab !== "function") return;
        window.switchTab(f.tab);
        if (f.mode) setTimeout(() => document.querySelector(`.status-tab-btn[data-mode="${f.mode}"]`)?.click(), 60);
    }

    window.loadGuide = function () { build(); schedule(); };
    document.addEventListener("visibilitychange", () => { if (document.hidden) clearTimeout(S.timer); else schedule(); });
})();
