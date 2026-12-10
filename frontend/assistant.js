/* AI Pilot: chat + voice front end for /api/assistant. One chat instance lives either on the Assistant page or in a docked panel
   (so it stays on screen while the app navigates under it). Everything that changes data is confirmed by the user in the chat. */
(function () {
    const $ = (id) => document.getElementById(id);
    const esc = (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    const synth = window.speechSynthesis;
    const LS = { get: (k, d) => { try { const v = localStorage.getItem("as_" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
                 set: (k, v) => { try { localStorage.setItem("as_" + k, JSON.stringify(v)); } catch (e) { /* private mode */ } } };

    const SAVED = { max: LS.get("max", false), open: LS.get("open", false), peek: LS.get("peek", false), cid: LS.get("cid", undefined) };   // what the panel looked like before a page refresh
    const S = {
        cid: null, convs: [], busy: false, queue: [], state: "idle",          // idle | listening | thinking | executing | speaking
        voiceOn: LS.get("voiceOn", false), muted: false, continuous: false, ptt: false, paused: false,
        voiceURI: LS.get("voiceURI", ""), rate: LS.get("rate", 1), dockOpen: false, built: false, listOpen: false,
        rec: null, spoken: "", slowTimer: null,
        agent: LS.get("agent", false), pin: LS.get("pin", false), peek: SAVED.peek, max: SAVED.max, needGesture: false, noMic: false, hidden: false, lastText: "", lastAt: 0, ctl: null, offline: false,
    };
    const SUGGESTIONS = ["Open analytics", "Show my scheduled emails", "Who hasn't replied this month?", "Switch to dark mode", "How is my inbox looking?"];

    async function api(url, opts = {}) {
        const r = await fetch(url, { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } });
        const d = await r.json().catch(() => ({}));
        if (r.status === 401) agentOff("You were signed out, so the Voice Agent turned off.");
        if (!r.ok) throw new Error((typeof extractErrorMessage === "function" ? extractErrorMessage(d, "") : "") || d.detail || `Request failed (${r.status}).`);
        return d;
    }

    /* ---------------------------------------------------------------- building the UI once */

    function build() {
        if (S.built) return; S.built = true;
        const root = document.createElement("div");
        root.id = "asRoot"; root.className = "as-root";
        root.innerHTML = `
          <aside class="as-list" id="asList" aria-label="Conversations">
            <div class="as-list-head"><strong>Chats</strong><button type="button" class="as-icon" data-as="new" title="New chat" aria-label="New chat">＋</button></div>
            <div class="as-list-body" id="asListBody"></div>
          </aside>
          <section class="as-chat">
            <div class="as-head">
              <button type="button" class="as-icon as-list-btn" data-as="toggle-list" aria-label="Show conversations" title="Conversations">☰</button>
              <div class="as-title"><strong>AI Pilot</strong><span id="asSub">Ask in words or by voice</span></div>
              <button type="button" class="as-agent" id="asAgentBtn" data-as="agent" role="switch" aria-checked="false" title="Voice Agent: hands-free, always listening while ON">
                <span class="as-agent-ico" aria-hidden="true">📮</span><span class="as-agent-lbl">Voice Agent</span><b id="asAgentState">OFF</b></button>
              <button type="button" class="as-agent as-pin" id="asPinBtn" data-as="pin" role="switch" aria-checked="false" title="AI Pilot: ON keeps it on screen; OFF shows it only after Pilot takes you to a feature">
                <span class="as-agent-ico" aria-hidden="true">🧑‍✈️</span><span class="as-agent-lbl">AI Pilot</span><b id="asPinState">OFF</b></button>
              <button type="button" class="as-icon" data-as="settings" aria-label="Voice settings" title="Voice settings">⚙</button>
              <button type="button" class="as-icon as-dock-min" data-as="minimize-dock" aria-label="Minimize to icon" title="Minimize to icon">–</button>
              <button type="button" class="as-icon as-dock-max" id="asMaxBtn" data-as="maximize-dock" aria-label="Maximize to full screen" title="Maximize">⛶</button>
              <button type="button" class="as-icon as-dock-close" data-as="close-dock" aria-label="Close" title="Close">✕</button>
            </div>
            <div class="as-settings" id="asSettings" hidden>
              <label>Voice <select id="asVoice"></select></label>
              <label>Speed <input type="range" id="asRate" min="0.6" max="1.6" step="0.1"><output id="asRateOut"></output></label>
              <p class="as-hint" id="asSupport"></p>
            </div>
            <div class="as-msgs" id="asMsgs" role="log" aria-live="polite" aria-label="Conversation"></div>
            <div class="as-status" id="asState" role="status" aria-live="polite" hidden>
              <span class="as-dot" aria-hidden="true"></span><span id="asStateText"></span>
              <span class="as-ctrls" id="asCtrls">
                <button type="button" class="as-chip" data-as="pause" id="asPauseBtn">Pause</button>
                <button type="button" class="as-chip" data-as="stop">Stop</button>
              </span>
            </div>
            <form class="as-composer" id="asForm" autocomplete="off">
              <textarea id="asInput" rows="1" maxlength="2000" placeholder="Ask anything, e.g. “Show my scheduled emails”" aria-label="Message the assistant"></textarea>
              <div class="as-bar">
                <button type="button" class="as-icon" data-as="mute" id="asMuteBtn" aria-pressed="false" title="Voice replies on/off" aria-label="Voice replies">🔊</button>
                <button type="button" class="as-icon" data-as="ptt" id="asPttBtn" title="Hold to talk (or hold Space)" aria-label="Hold to talk">🎙</button>
                <button type="button" class="as-icon" data-as="talk" id="asTalkBtn" aria-pressed="false" title="Start a voice conversation" aria-label="Voice conversation">◉</button>
                <button type="submit" class="send as-send" id="asSend">Send</button>
              </div>
            </form>
          </section>`;
        S.root = root;
        ($("asDock") || document.body).appendChild(root);          // attached from the start so every control can be found, even while the panel is closed
        root.classList.add("in-dock");
        root.addEventListener("click", onClick);
        root.querySelector("#asForm").addEventListener("submit", (e) => { e.preventDefault(); submitTyped(); });
        const input = root.querySelector("#asInput");
        input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submitTyped(); } });
        input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 140) + "px"; });
        const ptt = root.querySelector("#asPttBtn");
        ["pointerdown"].forEach((t) => ptt.addEventListener(t, (e) => { e.preventDefault(); startPtt(); }));
        ["pointerup", "pointerleave", "pointercancel"].forEach((t) => ptt.addEventListener(t, () => endPtt()));
        root.querySelector("#asVoice").addEventListener("change", (e) => { S.voiceURI = e.target.value; LS.set("voiceURI", S.voiceURI); LS.set("voiceChosen", true); });
        listMics(); navigator.mediaDevices?.addEventListener?.("devicechange", onDeviceChange);
        root.querySelector("#asRate").addEventListener("input", (e) => { S.rate = Number(e.target.value); LS.set("rate", S.rate); root.querySelector("#asRateOut").textContent = S.rate.toFixed(1) + "×"; });
        document.addEventListener("keydown", onGlobalKey);
        document.addEventListener("keyup", (e) => { if (e.code === "Space" && S.ptt) endPtt(); });
        if (synth) { fillVoices(); synth.addEventListener?.("voiceschanged", fillVoices); }
        paintControls();
        showWelcome();
        paintAgent();
    }

    function fillVoices() {
        const sel = $("asVoice"); if (!sel || !synth) return;
        const voices = synth.getVoices();
        if (!S.voiceURI && !LS.get("voiceChosen", false)) {            // default voice until the user picks another: Google UK English Female, speed 1.0x
            const d = voices.find((v) => v.name === "Google UK English Female");
            if (d) S.voiceURI = d.voiceURI;
        }
        const lang = (navigator.language || "en").slice(0, 2);
        const sorted = [...voices].sort((a, b) => (b.lang.startsWith(lang) - a.lang.startsWith(lang)) || a.name.localeCompare(b.name));
        sel.innerHTML = `<option value="">Default voice</option>` + sorted.map((v) => `<option value="${esc(v.voiceURI)}" ${v.voiceURI === S.voiceURI ? "selected" : ""}>${esc(v.name)} (${esc(v.lang)})</option>`).join("");
        $("asRate").value = S.rate; $("asRateOut").textContent = S.rate.toFixed(1) + "×";
        $("asSupport").textContent = (SR ? "" : "Speech recognition isn't available in this browser (use Chrome, Edge or Safari to talk to the assistant). ") +
            (synth ? "" : "Spoken replies aren't available in this browser.") + (SR && synth ? "Voice input uses your browser's speech service (Chrome and Edge send audio to Google to transcribe it). Headphones work best: they stop the assistant hearing itself." : "");
    }

    /* ---------------------------------------------------------------- where the chat lives */

    function syncFab() {          // before the chat is first built only the floating plane needs updating
        const fab = $("asFab"); if (!fab) return;
        const tab = document.querySelector('.nav-btn.active')?.dataset.tab;
        fab.hidden = tab === "home" || tab === "assistant" || !(S.pin || S.peek);
    }
    function place() {
        if (!S.root) return;
        const onPage = document.querySelector('.nav-btn.active')?.dataset.tab === "assistant";
        const onHome = document.querySelector('.nav-btn.active')?.dataset.tab === "home";
        const slot = $("asPageSlot"), dock = $("asDock"), fab = $("asFab");
        if (onPage && slot) { if (S.root.parentElement !== slot) slot.appendChild(S.root); dock.hidden = true; fab.hidden = true; S.root.classList.remove("in-dock"); }
        else { if (S.root.parentElement !== dock) dock.appendChild(S.root); S.root.classList.add("in-dock");   // always attached, so the Voice Agent keeps running with the panel closed
               dock.hidden = !S.dockOpen; fab.hidden = S.dockOpen || onHome || !(S.pin || S.peek); }   // never over the Home page
        dock.classList.toggle("max", !!S.max);
        const mb = $("asMaxBtn"); if (mb) { mb.textContent = S.max ? "❐" : "⛶"; const lbl = S.max ? "Restore size" : "Maximize to full screen"; mb.title = lbl; mb.setAttribute("aria-label", lbl); }
        S.root.classList.toggle("wide", (onPage || (S.max && S.dockOpen)) && window.innerWidth >= 900);
        const inp = $("asInput"); if (inp) inp.placeholder = window.innerWidth < 640 ? "Ask or tell me what to do…" : "Ask anything, e.g. “Show my scheduled emails”";
        LS.set("open", !!S.dockOpen && !onPage); LS.set("peek", !!S.peek); scrollDown(); paintAgent(); paintControls();
    }

    function ensureShell() {
        if ($("asFab")) return;
        const fab = document.createElement("button");
        fab.id = "asFab"; fab.type = "button"; fab.className = "as-fab"; fab.setAttribute("aria-label", "Open AI Pilot"); fab.title = "AI Pilot";
        fab.classList.add("as-fab-plane");
        const B = "/static/brand/final/copilot-plane-";           // the supplied picture: still artwork + a four-blade propeller layer (the only part that moves) + spinner cap
        fab.innerHTML = `<img class="pf-base" src="${B}base.png" alt="" width="382" height="315" decoding="async" draggable="false">
            <img class="pf-prop" src="${B}prop.png" alt="" width="200" height="200" decoding="async" draggable="false">
            <img class="pf-hub" src="${B}hub.png" alt="" width="40" height="40" decoding="async" draggable="false">`;
        fab.addEventListener("click", () => { build(); warm(); warmSpeech(); S.dockOpen = true; S.peek = false; place(); loadList(); $("asInput")?.focus(); });
        const ind = document.createElement("button");
        ind.id = "asAgentInd"; ind.type = "button"; ind.className = "as-agent-ind"; ind.hidden = true;
        ind.innerHTML = `<span class="as-agent-pulse" aria-hidden="true"></span><span class="as-agent-emoji" aria-hidden="true">📮</span><span class="as-agent-tip" id="asAgentTip"></span>`;
        ind.addEventListener("click", openFromIndicator);
        document.body.appendChild(ind);
        const dock = document.createElement("div"); dock.id = "asDock"; dock.className = "as-dock"; dock.hidden = true;
        dock.setAttribute("role", "dialog"); dock.setAttribute("aria-label", "AI Pilot");
        document.body.append(fab, dock);
    }

    /* ---------------------------------------------------------------- rendering */

    function showWelcome() {
        const box = $("asMsgs"); if (!box) return;
        box.innerHTML = `<div class="as-welcome"><div class="as-welcome-ico" aria-hidden="true">✉</div>
            <h3>Your AutoMail Pilot</h3>
            <p>I can open any screen, find who hasn't replied, prepare follow-ups, schedule emails and answer questions about your analytics and inbox.
               I always ask you to confirm before anything is sent, scheduled or cancelled.</p>
            <div class="as-sugg">${SUGGESTIONS.map((s) => `<button type="button" class="as-chip" data-as="suggest" data-text="${esc(s)}">${esc(s)}</button>`).join("")}</div></div>`;
    }

    function cardHtml(c, msg) {
        if (c.type === "table") {
            const head = c.columns.map((h) => `<th>${esc(h)}</th>`).join("");
            const rows = c.rows.length ? c.rows.map((r) => `<tr>${r.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("") : `<tr><td colspan="${c.columns.length}" class="as-empty">Nothing found.</td></tr>`;
            return `<div class="as-card"><div class="as-card-head"><strong>${esc(c.title)}</strong>${c.open ? `<button type="button" class="as-link" data-as="open" data-screen="${esc(c.open)}">Open</button>` : ""}</div>
                <div class="as-scroll"><table class="as-table"><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table></div></div>`;
        }
        if (c.type === "stats") {
            return `<div class="as-card"><div class="as-card-head"><strong>${esc(c.title)}</strong>${c.open ? `<button type="button" class="as-link" data-as="open" data-screen="${esc(c.open)}">Open</button>` : ""}</div>
                <div class="as-stats">${c.items.map((i) => `<div><b>${esc(i.value)}</b><span>${esc(i.label)}</span></div>`).join("")}</div></div>`;
        }
        if (c.type === "drafts") {
            const skipped = (c.skipped || []).length ? `<p class="as-hint">Skipped: ${c.skipped.map((s) => `${esc(s.to || "#" + s.id)} (${esc(s.reason)})`).join(", ")}</p>` : "";
            return `<div class="as-card"><div class="as-card-head"><strong>${esc(c.title)}</strong></div>
                ${c.items.map((d, i) => `<details class="as-draft" ${c.items.length === 1 ? "open" : ""}><summary>${d.to ? `<b>${esc(d.to)}</b> ` : "<b>Subject:</b> "}<span>${esc(d.subject)}</span></summary><pre>${esc(d.body)}</pre></details>`).join("")}${skipped}</div>`;
        }
        if (c.type === "notice") return `<div class="as-notice ${c.tone === "ok" ? "ok" : "warn"}">${esc(c.text)}</div>${(c.skipped || []).length ? `<p class="as-hint">${c.skipped.map((s) => `${esc(s.to || "#" + s.id)}: ${esc(s.reason)}`).join(" · ")}</p>` : ""}`;
        if (c.type === "confirm") {
            const a = msg.action || { id: c.action_id, status: "pending", summary: c.summary };
            return confirmHtml(a, c.summary);
        }
        return "";
    }

    function confirmHtml(a, summary) {
        const label = { done: "Done", failed: "Did not complete", cancelled: "Cancelled", expired: "Expired", running: "Working…" }[a.status];
        return `<div class="as-card as-confirm" data-action="${esc(a.id)}"><div class="as-confirm-text"><strong>Needs your OK</strong><p>${esc(summary || a.summary)}</p></div>
            ${a.status === "pending" ? `<div class="as-row"><button type="button" class="send an-btn" data-as="confirm" data-id="${esc(a.id)}">Confirm</button>
                <button type="button" class="secondary an-btn" data-as="decline" data-id="${esc(a.id)}">Cancel</button></div>`
              : `<p class="as-resolved ${a.status}">${esc(label || a.status)}${a.result ? ": " + esc(a.result) : ""}</p>`}</div>`;
    }

    function addMsg(m, { animate = true } = {}) {
        const box = $("asMsgs"); if (!box) return;
        box.querySelector(".as-welcome")?.remove();
        const el = document.createElement("div");
        el.className = `as-msg ${m.role}${animate ? " in" : ""}`; el.dataset.id = m.id || "";
        el.innerHTML = m.role === "user" ? `<div class="as-bubble">${esc(m.content)}</div>`
            : `<div class="as-bubble">${esc(m.content).replace(/\n/g, "<br>")}</div>${(m.cards || []).map((c) => cardHtml(c, m)).join("")}`;
        box.appendChild(el); scrollDown();
        return el;
    }
    function scrollDown() { const b = $("asMsgs"); if (b) requestAnimationFrame(() => { b.scrollTop = b.querySelector(".as-welcome") ? 0 : b.scrollHeight; }); }

    function typing(on) {
        const box = $("asMsgs"); if (!box) return;
        box.querySelector(".as-typing")?.remove();
        if (on) { const t = document.createElement("div"); t.className = "as-msg assistant as-typing"; t.innerHTML = `<div class="as-bubble"><i></i><i></i><i></i></div>`; box.appendChild(t); scrollDown(); }
    }

    /* ---------------------------------------------------------------- state indicator and voice controls */

    const LABEL = { idle: "", listening: "Listening…", thinking: "Thinking…", executing: "Doing it…", speaking: "Speaking…" };
    function setState(s, label) {
        S.state = s;
        const bar = $("asState"); if (!bar) return;
        bar.hidden = s === "idle"; bar.dataset.state = s;
        $("asStateText").textContent = label || LABEL[s] || "";
        $("asCtrls").hidden = !(s === "speaking" || s === "listening");
        $("asPauseBtn").hidden = s !== "speaking";
        $("asPauseBtn").textContent = S.paused ? "Resume" : "Pause";
        const sub = $("asSub"); if (sub) sub.textContent = label || LABEL[s] || "Ask in words or by voice";
        paintAgent(label);
    }
    const AGENT_TEXT = { idle: "Listening", listening: "Listening", thinking: "Processing", executing: "Processing", speaking: "Speaking", error: "Something went wrong" };
    function paintAgent(label) {
        const btn = $("asAgentBtn"), ind = $("asAgentInd");
        if (btn) { btn.setAttribute("aria-checked", String(S.agent)); btn.classList.toggle("on", S.agent); $("asAgentState").textContent = S.agent ? "ON" : "OFF"; }
        const pb = $("asPinBtn"); if (pb) { pb.setAttribute("aria-checked", String(S.pin)); pb.classList.toggle("on", S.pin); $("asPinState").textContent = S.pin ? "ON" : "OFF"; }
        if (!ind) return;
        const viewing = S.dockOpen || document.querySelector('.nav-btn.active')?.dataset.tab === "assistant";   // the open panel already shows the state
        ind.hidden = !S.agent || viewing;
        if (!S.agent) return;
        let t = S.noMic ? "Waiting for microphone" : S.needGesture ? "Tap to resume" : S.offline ? "Offline" : S.hidden ? "Paused" : (S.state === "listening" || S.state === "idle") ? "Listening" : (AGENT_TEXT[S.state] || "Listening");
        if (S.err) t = "Something went wrong";
        ind.dataset.state = S.noMic || S.needGesture ? "paused" : S.err ? "error" : S.offline || S.hidden ? "paused" : S.state;
        $("asAgentTip").textContent = "Voice Agent · " + t;
        ind.setAttribute("aria-label", "Voice Agent is on. " + t + ". Open Pilot.");
    }
    function paintControls() {
        const mute = $("asMuteBtn"), talk = $("asTalkBtn");
        if (mute) { mute.textContent = S.voiceOn && !S.muted ? "🔊" : "🔇"; mute.setAttribute("aria-pressed", String(S.voiceOn && !S.muted)); mute.classList.toggle("on", S.voiceOn && !S.muted);
                    mute.title = S.voiceOn && !S.muted ? "Spoken replies are on (click to mute)" : "Spoken replies are off (click to turn on)"; }
        if (talk) { talk.setAttribute("aria-pressed", String(S.continuous)); talk.classList.toggle("on", S.continuous); talk.title = S.continuous ? "End voice conversation" : "Start a voice conversation"; }
        const supported = !!SR;
        ["asPttBtn", "asTalkBtn"].forEach((id) => { const b = $(id); if (b) { b.disabled = !supported; if (!supported) b.title = "Speech recognition isn't supported in this browser"; } });
    }

    /* ---------------------------------------------------------------- speech output (always spoken in voice mode) */

    function plainForSpeech(t) {
        return String(t || "").replace(/Nothing has been done yet\. Confirm below, or say yes, to go ahead\./, "Please confirm. Say yes to go ahead, or no to cancel.")
            .replace(/[*_`#>]/g, "").replace(/\bhttps?:\/\/\S+/g, "").replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu, "").replace(/\s+/g, " ").trim();
    }
    function chunks(t) {
        const out = []; (t.match(/[^.!?\n]+[.!?]*/g) || [t]).forEach((s) => { s = s.trim(); while (s.length > 180) { const i = s.lastIndexOf(" ", 180); out.push(s.slice(0, i > 0 ? i : 180)); s = s.slice(i > 0 ? i : 180).trim(); } if (s) out.push(s); });
        return out;
    }
    /* Replies are spoken sentence by sentence AS they stream in, so speech starts before the full answer exists. */
    const SP = { q: [], playing: false, done: true, buf: "", all: "", gen: 0 };
    const canSpeak = () => !!synth && S.voiceOn && !S.muted;
    function speakBegin() { stopSpeech(); SP.done = false; return SP.gen; }
    function enqueue(raw) {
        const plain = plainForSpeech(raw); if (!plain) return;
        chunks(plain).forEach((c) => SP.q.push(c)); S.spoken = (S.spoken + " " + plain).toLowerCase().trim(); pump();
    }
    function speakFeed(d, g) {
        if (g !== SP.gen || !canSpeak()) return;
        SP.all += d; SP.buf += d;
        for (;;) {
            const m = /[.!?](?=\s)|\n/g; let cut = -1, x;
            while ((x = m.exec(SP.buf))) { if (x.index >= 12) { cut = x.index + 1; break; } }
            if (cut < 0 && SP.buf.length > 110) { const i = SP.buf.lastIndexOf(", ", 110); if (i > 30) cut = i + 1; }   // don't wait forever for a full stop
            if (cut < 0) break;
            const part = SP.buf.slice(0, cut); SP.buf = SP.buf.slice(cut); enqueue(part);
        }
    }
    function speakEnd(finalText, g) {
        if (g !== SP.gen) return;
        SP.done = true;
        if (!canSpeak()) { afterSpeech(); return; }
        let rest = SP.buf;
        if (!SP.all) rest = finalText || ""; else if ((finalText || "").startsWith(SP.all)) rest += finalText.slice(SP.all.length);
        SP.buf = ""; enqueue(rest);
        if (!SP.playing && !SP.q.length) finishSpeech();
    }
    function speak(text) { const g = speakBegin(); speakEnd(text, g); }
    function pump() {
        if (SP.playing) return;
        const c = SP.q.shift();
        if (!c) { if (SP.done) finishSpeech(); return; }
        const g = SP.gen; SP.playing = true;
        if (S.agent) stopRec();                                    // the agent never listens while it talks, so it cannot hear itself
        setState("speaking"); S.paused && (S.paused = false);
        const all = synth.getVoices();
        const voice = all.find((v) => v.voiceURI === S.voiceURI) || (!LS.get("voiceChosen", false) ? all.find((v) => v.name === "Google UK English Female") : null);
        const u = new SpeechSynthesisUtterance(c);
        if (voice) { u.voice = voice; u.lang = voice.lang; } else u.lang = navigator.language || "en-US";
        u.rate = S.rate;
        const next = () => { if (g !== SP.gen) return; SP.playing = false; pump(); };
        u.onend = next; u.onerror = next;
        synth.speak(u);
    }
    function finishSpeech() { S.spoken = ""; afterSpeech(); }
    function afterSpeech() {
        if (S.busy) return;
        setState(S.continuous ? "listening" : "idle");
        if (S.continuous) setTimeout(resumeListening, S.agent ? 400 : 0);   // short gap so the tail of the speaker output is not transcribed
    }
    function stopSpeech() { SP.gen++; SP.q = []; SP.playing = false; SP.done = true; SP.buf = ""; SP.all = ""; if (synth) synth.cancel(); S.paused = false; S.spoken = ""; }

    /* ---------------------------------------------------------------- speech input */

    let finalText = "", restarts = [];
    const canListen = () => !!SR && !S.hidden && !S.offline && !S.needGesture && !S.noMic;
    function resumeListening() {
        if (!S.continuous || S.rec || SP.playing || S.state === "speaking" || !canListen()) return;
        startRec(true);
    }
    function micSettingsUrl() { return /Edg\//.test(navigator.userAgent) ? "edge://settings/content/microphone" : /Firefox\//.test(navigator.userAgent) ? "about:preferences#privacy" : "chrome://settings/content/microphone"; }
    function hideMicFix() { document.getElementById("asMicFix")?.remove(); }
    function showMicFix(msg) {                                         // browsers forbid links to their own settings pages, so the button opens it if allowed, else copies the address
        const old = document.getElementById("asMicFix");
        if (old) { if (msg) old.querySelector("#asMicFixMsg").textContent = msg; return; }
        const bar = document.createElement("div"); bar.id = "asMicFix"; bar.className = "as-micfix"; bar.setAttribute("role", "alert");
        bar.innerHTML = `<span id="asMicFixMsg">${msg ? msg.replace(/</g, "&lt;") : "Microphone is blocked for this site."}</span><button type="button" class="btn btn-sm" id="asMicFixGo">Allow microphone</button><button type="button" class="as-micfix-x" aria-label="Dismiss">\u2715</button>`;
        document.body.appendChild(bar);
        bar.querySelector(".as-micfix-x").onclick = hideMicFix;
        bar.querySelector("#asMicFixGo").onclick = async () => {
            const url = micSettingsUrl(); let opened = null;
            try {                                                   // not permanently blocked yet (prompt dismissed)? ask again right here
                const st = await navigator.mediaDevices.getUserMedia({ audio: true }); st.getTracks().forEach((t) => t.stop());
                hideMicFix(); toast("Microphone allowed. You can use voice now.", "info"); if (S.agent) { S.needGesture = false; resumeListening(); } return;
            } catch (e) { /* blocked: the browser will not ask again */ }
            try { opened = window.open(url, "_blank"); } catch (e) { /* blocked */ }
            if (opened) return;
            let copied = false; try { await navigator.clipboard.writeText(url); copied = true; } catch (e) { /* no clipboard */ }
            bar.querySelector("#asMicFixMsg").textContent = (copied ? "Your browser won\u2019t let a page open its settings, so: click the lock icon left of the web address \u2192 Microphone \u2192 Allow, then reload. (Or paste " : "Your browser won\u2019t let a page open its settings, so: click the lock icon left of the web address \u2192 Microphone \u2192 Allow, then reload. (Or open ") + url + (copied ? ", copied for you.)" : ".)");
        };
    }
    /* Any microphone works: laptop built-in, headset, USB, Bluetooth. Plugging one in or out is noticed live. */
    async function listMics() {                                     // devices the browser can use right now (built-in, headset, USB, Bluetooth: whatever is the system default)
        if (!navigator.mediaDevices?.enumerateDevices) return [{}];       // cannot tell: assume yes and let the recognizer try
        try { return (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput"); } catch (e) { return [{}]; }
    }
    async function onDeviceChange() {
        const devs = await listMics();
        if (devs.length) {
            const was = S.noMic; S.noMic = false; if (was) hideMicFix();
            if (S.agent) { if (was) toast("Microphone detected. Voice Agent is listening.", "info"); if (S.rec) stopRec(); setTimeout(resumeListening, 200); paintAgent(); }
        } else if (S.agent && !S.noMic) { S.noMic = true; stopRec(); paintAgent(); showMicFix("Waiting for a microphone. The Voice Agent stays on and starts listening by itself as soon as one is available."); }
    }
    async function diagnoseMic(code) {                              // WHY is it refused? name the real cause instead of a generic "blocked"
        const host = location.host;
        if (!window.isSecureContext) return `This page is open at ${location.protocol}//${host}, which browsers treat as insecure, so they refuse the microphone even when your settings allow it. Open the app at http://localhost:8000 (or over https) instead.`;
        try { const st = await navigator.mediaDevices.getUserMedia({ audio: true }); st.getTracks().forEach((t) => t.stop());
            return `The microphone itself works, but this browser's speech-recognition service refused to start (${code || "error"}). Use Google Chrome or Microsoft Edge: Chromium builds, Brave and some Linux packages do not include Google's speech service.`;
        } catch (e) {
            if (e && e.name === "NotFoundError") return "Waiting for a microphone. The Voice Agent stays on and starts listening by itself as soon as one is available.";
            if (e && (e.name === "NotReadableError" || e.name === "AbortError")) return "The microphone is in use by another app or blocked by the operating system. Close other apps using it, check the system privacy settings, then try again.";
            return "The browser is blocking the microphone for this address. Click the lock icon left of the web address \u2192 Microphone \u2192 Allow, then reload.";
        }
    }
    function micProblem(kind, code) {
        const fail = (off) => diagnoseMic(code).then((m) => { showMicFix(m); if (off) agentOff(m); else toast(m, "error", 9000); });
        if (!S.agent) { S.continuous = false; paintControls(); return fail(false); }
        if (kind === "none") { S.noMic = true; stopRec(); paintAgent(); return diagnoseMic(code).then((m) => showMicFix(m)); }
        const perm = navigator.permissions?.query ? navigator.permissions.query({ name: "microphone" }) : Promise.reject();
        perm.then((r) => {
            if (r.state === "denied" || r.state === "granted") fail(true);       // "granted" yet refused: not a permission problem, the diagnosis says what is
            else { S.needGesture = true; paintAgent(); }            // started without a click after a reload: wait for one tap
        }).catch(() => { if (S.autoStart) { S.needGesture = true; paintAgent(); } else fail(true); });
    }
    function flashError(ms = 3500) { S.err = true; paintAgent(); setTimeout(() => { S.err = false; paintAgent(); }, ms); }
    function startRec(continuous) {
        if (!SR || S.rec) return;                                  // one microphone session at most
        const rec = new SR();
        rec.lang = navigator.language || "en-US"; rec.interimResults = true; rec.continuous = !!continuous;
        finalText = "";
        rec.onresult = (e) => {
            let interim = "";
            for (let i = e.resultIndex; i < e.results.length; i++) {
                const t = e.results[i][0].transcript;
                if (e.results[i].isFinal) finalText += t + " "; else interim += t;
            }
            const live = (finalText + interim).trim();
            if (S.state === "speaking" && live && !echoOfOwnVoice(live)) { stopSpeech(); setState("listening"); }   // barge-in (not used while the agent is ON)
            const input = $("asInput"); if (input && S.state !== "speaking") input.value = live;
            clearTimeout(S.idleT);
            if (S.agent && interim.trim() && !finalText.trim() && S.state !== "speaking") {        // don't wait for the engine's slow end-of-speech: 0.8 s of a steady phrase is enough
                const snap = live;
                S.idleT = setTimeout(() => { if (S.agent && S.rec === rec && snap.split(/\s+/).length >= 2 && !S.busy) { if (input) input.value = ""; stopRec(); submit(snap, true); setTimeout(resumeListening, 60); } }, 800);
            }
            if (S.continuous && !S.ptt && finalText.trim()) { const t = finalText.trim(); finalText = ""; if (input) input.value = ""; submit(t, true); }
        };
        rec.onerror = (e) => {
            if (e.error === "not-allowed" || e.error === "service-not-allowed") micProblem("denied", e.error);
            else if (e.error === "audio-capture") micProblem("none", e.error);
            else if (e.error === "network") { if (S.agent) flashError(); }
        };
        rec.onend = () => {
            S.rec = null;
            if (S.ptt) return;                                     // push-to-talk: endPtt() sends
            if (S.continuous) {
                if (S.needGesture || S.state === "speaking") return;
                const now = Date.now(); restarts = restarts.filter((t) => now - t < 10000); restarts.push(now);
                const delay = restarts.length > 6 ? 4000 : 250;     // back off if the engine keeps ending straight away
                setTimeout(resumeListening, delay); return;
            }
            if (S.state === "listening") setState("idle");
        };
        S.rec = rec;
        rec.onstart = hideMicFix;
        const go = (track) => {
            if (S.rec !== rec) { try { track?.stop(); } catch (e) { /* gone */ } return; }
            try { if (track) { try { rec.start(track); } catch (e2) { rec.start(); } } else rec.start(); S.autoStart = false; if (S.state !== "speaking" && !S.busy) setState("listening"); } catch (e) { S.rec = null; }
        };
        go(null);
    }
    function echoOfOwnVoice(live) {                                 // the mic hearing the speakers must not interrupt the assistant
        const words = live.toLowerCase().split(/\s+/).filter(Boolean);
        return words.length < 2 || (S.spoken && S.spoken.includes(live.toLowerCase().slice(0, 40)));
    }
    function stopRec() { const r = S.rec; S.rec = null; if (r) { r.onend = null; try { r.abort(); } catch (e) { /* already stopped */ } } }

    function startPtt() {
        if (!SR || S.ptt || S.agent) return;                       // the Voice Agent is already hands-free
        enableVoice(); stopSpeech(); stopRec(); S.ptt = true; S.continuous = false; paintControls();
        $("asPttBtn").classList.add("on"); startRec(false);
    }
    function endPtt() {
        if (!S.ptt) return;
        S.ptt = false; $("asPttBtn").classList.remove("on");
        const r = S.rec;
        if (r) { r.onend = () => { S.rec = null; const t = (finalText || $("asInput").value).trim(); finalText = ""; $("asInput").value = ""; if (t) submit(t, true); else setState("idle"); }; try { r.stop(); } catch (e) { setState("idle"); } }
        else setState("idle");
    }
    function onGlobalKey(e) {
        if (e.key === "Escape" && (S.state === "speaking" || S.state === "listening")) { stopAll(); return; }
        if (e.code === "Space" && !e.repeat && S.root?.isConnected && !S.ptt && !/^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(document.activeElement?.tagName || "") && S.root.offsetParent !== null
            && (document.querySelector('.nav-btn.active')?.dataset.tab === "assistant" || S.dockOpen)) { e.preventDefault(); startPtt(); }
    }
    function enableVoice() { if (!S.voiceOn) { S.voiceOn = true; LS.set("voiceOn", true); } S.muted = false; paintControls(); }
    function stopAll() {
        S.ptt = false; stopSpeech(); S.queue = [];
        clearTimeout(S.idleT);
        if (S.agent) { setState(S.busy ? S.state : "listening"); setTimeout(resumeListening, 150); return; }   // Stop/Esc silence the agent but it keeps listening
        S.continuous = false; stopRec(); paintControls(); setState(S.busy ? S.state : "idle");
    }

    /* ---------------------------------------------------------------- Voice Agent: a persistent hands-free mode */

    function warmSpeech() {                                         // the first utterance of a page load is slow to start; get it over with silently
        if (!synth || S.speechWarm) return; S.speechWarm = true;
        try { synth.getVoices(); const u = new SpeechSynthesisUtterance(" "); u.volume = 0; synth.speak(u); } catch (e) { /* optional */ }
    }
    let keepWarm = null;
    function keepModelWarm() {                                      // an idle connection goes cold; one tiny call every 2 minutes while the Pilot is in use keeps replies fast
        if (keepWarm) return;
        keepWarm = setInterval(() => { if (S.agent || S.dockOpen || document.querySelector(".nav-btn.active")?.dataset.tab === "assistant") { if (!document.hidden) { warmed = false; warm(); } } }, 120000);
    }
    function agentOn() {
        if (!SR) return toast("Speech recognition isn't supported in this browser. Try Chrome, Edge or Safari.", "error");
        if (S.agent) return;
        S.agent = true; LS.set("agent", true); S.noMic = false; S.needGesture = false; S.err = false; S.autoStart = false;
        enableVoice(); stopSpeech(); stopRec(); S.continuous = true; paintControls(); startRec(true); paintAgent(); warmSpeech(); warm();
        toast("Voice Agent is on. Just speak. Press Esc or Stop to silence a reply.", "info");
    }
    function agentOff(msg) {
        if (!S.agent && !S.continuous) return;
        const was = S.agent;
        S.agent = false; LS.set("agent", false); S.needGesture = false; S.err = false;
        S.continuous = false; S.ptt = false; stopRec(); stopSpeech(); S.queue = [];
        paintControls(); setState(S.busy ? S.state : "idle"); paintAgent();
        if (was && msg) toast(msg, "info");
    }
    function openFromIndicator() {
        build();
        if (S.needGesture) { S.needGesture = false; resumeListening(); paintAgent(); }
        if (document.querySelector(".nav-btn.active")?.dataset.tab === "assistant") { $("asInput")?.focus(); return; }
        S.dockOpen = true; S.peek = false; place(); loadList(); $("asInput")?.focus();
    }
    function agentLifecycle() {
        document.addEventListener("visibilitychange", () => {      // a hidden tab never keeps the microphone open
            if (!S.agent) return;
            S.hidden = document.hidden;
            if (S.hidden) { stopRec(); stopSpeech(); } else resumeListening();
            paintAgent();
        });
        window.addEventListener("offline", () => { S.offline = true; if (S.agent) { stopRec(); paintAgent(); } });
        window.addEventListener("online", () => { S.offline = false; if (S.agent) { resumeListening(); paintAgent(); } });
        document.addEventListener("pointerdown", () => { if (S.agent && S.needGesture) { S.needGesture = false; resumeListening(); paintAgent(); } }, true);
        const so = window.signOut;
        if (typeof so === "function") window.signOut = function () { agentOff(); return so.apply(this, arguments); };
        keepModelWarm();
        const wake = () => { if (S.agent) { S.hidden = document.hidden; S.offline = !navigator.onLine; keepListening(); } };
        window.addEventListener("focus", wake); window.addEventListener("pageshow", wake);
        document.addEventListener("click", () => { if (S.agent) setTimeout(keepListening, 50); }, true);   // navigation, panel changes: make sure the mic is still live
        setInterval(keepListening, 3000);
        if (S.agent) autostart();
    }
    /* Safety net: once the Voice Agent is ON only the user (OFF switch), a blocked microphone or sign-out may end it.
       Anything else that dropped the recognizer (engine timeout, a failed start, a stuck state) is repaired here. */
    function keepListening() {
        if (!S.agent || S.ptt) return;
        if (!S.continuous) S.continuous = true;
        if (S.noMic) { listMics().then((d) => { if (d.length && S.noMic) onDeviceChange(); }); return; }        // waiting for a microphone to be plugged in
        if (S.rec || S.busy || !canListen()) return;
        if (S.state === "speaking" && !SP.playing && !SP.q.length && !(synth && synth.speaking)) { setState("listening"); }
        resumeListening();
    }
    async function autostart() {
        if (!SR) { S.agent = false; LS.set("agent", false); return; }
        try { const r = await fetch("/api/assistant/capabilities"); if (r.status === 401) { S.agent = false; LS.set("agent", false); return; } } catch (e) { /* offline: stay on, resume when back */ }
        build(); place(); S.hidden = document.hidden; S.offline = !navigator.onLine; S.autoStart = true;
        S.continuous = true; S.voiceOn = true; S.muted = false; paintControls(); paintAgent(); resumeListening(); warm();
    }

    /* ---------------------------------------------------------------- talking to the backend */

    function submitTyped() {
        const input = $("asInput"), t = input.value.trim(); if (!t) return;
        input.value = ""; input.style.height = "auto"; stopSpeech(); submit(t, false);
    }

    const rid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
    function liveBubble(text) {
        const box = $("asMsgs"); if (!box) return;
        if (!S.liveEl || !S.liveEl.isConnected) { typing(false); box.querySelector(".as-welcome")?.remove(); const el = document.createElement("div"); el.className = "as-msg assistant"; el.innerHTML = `<div class="as-bubble"></div>`; box.appendChild(el); S.liveEl = el; }
        S.liveEl.firstChild.innerHTML = esc(text).replace(/\n/g, "<br>"); scrollDown();
    }
    async function postStream(text, g, onStatus) {
        const body = (id) => JSON.stringify({ message: text, conversation_id: S.cid, tz: TZ, voice: S.voiceOn && !S.muted, page: document.querySelector(".nav-btn.active")?.dataset.tab || "", request_id: id });
        let res;
        for (let attempt = 0; ; attempt++) {
            const ctl = new AbortController(); S.ctl = ctl; const to = setTimeout(() => ctl.abort(), 80000);
            try { res = await fetch("/api/assistant/chat/stream", { method: "POST", headers: { "Content-Type": "application/json" }, body: body(rid()), signal: ctl.signal }); clearTimeout(to); break; }
            catch (e) { clearTimeout(to); if (attempt >= 1 || e.name === "AbortError") throw new Error(e.name === "AbortError" ? "That took too long." : "I couldn't reach the server."); await new Promise((r) => setTimeout(r, 700)); }   // one quick retry on a network blip
        }
        if (res.status === 401) { agentOff("You were signed out, so the Voice Agent turned off."); throw new Error("Please sign in again."); }
        if (!res.ok) { const d = await res.json().catch(() => ({})); throw new Error((typeof extractErrorMessage === "function" ? extractErrorMessage(d, "") : "") || d.detail || `Request failed (${res.status}).`); }
        let streamed = "", final = null;
        const handle = (line) => {
            if (!line.trim()) return;
            let ev; try { ev = JSON.parse(line); } catch (e) { return; }
            if (ev.event === "status") onStatus(ev.data);
            else if (ev.event === "delta") { streamed += ev.data; liveBubble(streamed); speakFeed(ev.data, g); }
            else if (ev.event === "final") final = ev.data;
            else if (ev.event === "error") throw new Error(ev.data.detail || "Something went wrong.");
        };
        if (res.body && res.body.getReader) {
            const reader = res.body.getReader(), dec = new TextDecoder(); let buf = "";
            for (;;) { const { value, done } = await reader.read(); if (done) break; buf += dec.decode(value, { stream: true }); const lines = buf.split("\n"); buf = lines.pop(); lines.forEach(handle); }
            handle(buf);
        } else (await res.text()).split("\n").forEach(handle);
        if (!final) throw new Error("The reply was cut off. Please try again.");
        return final;
    }

    async function submit(text, fromVoice) {
        const now = Date.now();
        if (fromVoice && text === S.lastText && now - S.lastAt < 4000) return;   // an echoed/repeated transcript must not run twice (typed messages are always sent)
        S.lastText = text; S.lastAt = now;
        if (S.busy) { if (!S.queue.some((q) => q.text === text)) S.queue.push({ text, fromVoice }); return; }
        S.busy = true; S.err = false;
        const g = speakBegin();
        addMsg({ role: "user", content: text });
        typing(true); setState("thinking");
        clearTimeout(S.slowTimer); S.slowTimer = setTimeout(() => S.state === "thinking" && setState("executing", "Working on it…"), 2500);
        try {
            const d = await postStream(text, g, (label) => { const t = $("asStateText"); if (t && (S.state === "thinking" || S.state === "executing")) t.textContent = label + "…"; });
            S.cid = d.conversation_id; LS.set("cid", S.cid); typing(false); S.liveEl?.remove(); S.liveEl = null;
            (d.resolved || []).forEach(retireCard);                  // a typed or spoken yes/no must also close the card's buttons
            addMsg(d.message, { animate: false }); runUi(d.message.ui || []); loadList();
            S.busy = false; clearTimeout(S.slowTimer);
            speakEnd(d.message.content, g);
        } catch (e) {
            typing(false); S.liveEl?.remove(); S.liveEl = null; clearTimeout(S.slowTimer); S.busy = false;
            const msg = e.message || "Something went wrong.";
            addMsg({ role: "assistant", content: msg, cards: [{ type: "notice", tone: "warn", text: "Nothing was changed." }] });
            if (S.agent) { flashError(); speakEnd("Sorry, " + msg.replace(/^[A-Z]/, (c) => c.toLowerCase()), g); }
            else setState(S.continuous ? "listening" : "idle");
        }
        if (S.queue.length) { const n = S.queue.shift(); submit(n.text, n.fromVoice); }
    }

    function retireCard(r) {
        const card = S.root?.querySelector(`.as-confirm[data-action="${CSS.escape(r.id)}"]`);
        if (card) card.outerHTML = confirmHtml({ id: r.id, status: r.status, result: r.result }, card.querySelector("p")?.textContent);
    }

    async function resolveAction(id, confirm) {
        const card = S.root.querySelector(`.as-confirm[data-action="${CSS.escape(id)}"]`);
        card?.querySelectorAll("button").forEach((b) => { b.disabled = true; });
        if (confirm) setState("executing", "Doing it…");
        try {
            const d = await api(`/api/assistant/actions/${encodeURIComponent(id)}/${confirm ? "confirm" : "cancel"}`, { method: "POST", body: JSON.stringify({ tz: TZ }) });
            if (card) card.outerHTML = confirmHtml({ id, status: d.status, result: d.text }, card.querySelector("p")?.textContent);
            if (d.message) { addMsg(d.message); }
            else if (!d.message && d.text) addMsg({ role: "assistant", content: d.text, cards: [] });
            if (confirm) loadList();
            speak(d.text);
        } catch (e) {
            card?.querySelectorAll("button").forEach((b) => { b.disabled = false; });
            toast(e.message, "error"); setState("idle");
        }
    }

    /* ---------------------------------------------------------------- applying UI actions (allowlisted on the server too) */

    function runUi(actions) {
        for (const a of actions) {
            try {
                if (a.type === "navigate") navigateTo(a);
                else if (a.type === "theme") setTheme(a.value);
            } catch (e) { console.error(e); }
        }
    }
    /* After the Pilot takes you somewhere, the chat gets out of the way: it shrinks to the floating button so the destination is fully
       visible and usable. The conversation, the Voice Agent and any speech in progress carry on untouched; tap the button to continue. */
    function minimize() {
        if (!S.built) return;
        S.dockOpen = false; S.peek = true; place();      // with the plane switched off it still appears now, until the chat is reopened or closed
    }
    function navigateTo(a) {
        if (a.screen === "assistant") { switchTab("assistant"); return true; }
        if (a.screen === "gmail_settings") { document.getElementById("senderStatus")?.classList.add("open"); minimize(); return true; }
        const tab = a.screen === "smart_send" ? "bulk" : a.screen;
        const btn = document.querySelector(`.nav-btn[data-tab="${tab}"]`);
        if (!btn) return false;
        if (btn.style.display === "none") { toast("That screen needs Gmail read access. Reconnect Google and allow “Read your email”.", "error"); return false; }   // failed: stay in the chat
        switchTab(tab);
        if (a.screen === "smart_send") { document.querySelector('#bulkModeTabs [data-mode="smartreach"]')?.click(); if (a.smart_campaign_id && window.smartSendOpen) window.smartSendOpen(a.smart_campaign_id); }
        minimize();
        return true;
    }
    function setTheme(v) {
        const cur = document.documentElement.getAttribute("data-theme") || "light";
        const want = v === "toggle" ? (cur === "dark" ? "light" : "dark") : v;
        if (want !== cur) $("themeToggle")?.click();
    }

    /* ---------------------------------------------------------------- conversations */

    async function loadList() {
        try { const d = await api("/api/assistant/conversations"); S.convs = d.conversations; paintList(); } catch (e) { /* optional */ }
    }
    function paintList() {
        const b = $("asListBody"); if (!b) return;
        b.innerHTML = S.convs.length ? S.convs.map((c) => `<div class="as-conv ${c.id === S.cid ? "active" : ""}"><button type="button" data-as="open-conv" data-id="${c.id}">${esc(c.title)}</button>
            <button type="button" class="as-icon" data-as="del-conv" data-id="${c.id}" aria-label="Delete chat" title="Delete">🗑</button></div>`).join("") : `<p class="as-hint">No chats yet.</p>`;
    }
    async function openConv(id) {
        try {
            const d = await api(`/api/assistant/conversations/${id}`);
            S.cid = id; LS.set("cid", id); $("asMsgs").innerHTML = "";
            d.messages.forEach((m) => addMsg(m, { animate: false }));
            S.root.classList.remove("list-open"); paintList(); scrollDown();
        } catch (e) { toast(e.message, "error"); }
    }
    function newChat() { if (!S.agent) stopAll(); S.cid = null; LS.set("cid", null); showWelcome(); S.root.classList.remove("list-open"); paintList(); $("asInput")?.focus(); }

    /* ---------------------------------------------------------------- clicks */

    async function onClick(e) {
        const t = e.target.closest("[data-as]"); if (!t) return;
        const act = t.dataset.as;
        if (act === "new") newChat();
        else if (act === "toggle-list") S.root.classList.toggle("list-open");
        else if (act === "settings") { const p = $("asSettings"); p.hidden = !p.hidden; fillVoices(); }
        else if (act === "maximize-dock") { S.max = !S.max; LS.set("max", S.max); place(); }   // full-screen chat; press again to restore the small panel
        else if (act === "minimize-dock") minimize();   // chat shrinks to the floating AI Pilot icon (shown even when the AI Pilot switch is OFF); everything keeps running
        else if (act === "close-dock") { if (!S.agent) stopAll(); S.dockOpen = false; S.peek = false; place(); }   // the Voice Agent keeps running with the panel closed
        else if (act === "pin") { S.pin = !S.pin; LS.set("pin", S.pin); S.peek = false; place(); }
        else if (act === "agent") { S.agent ? agentOff("Voice Agent is off. I stopped listening.") : agentOn(); }
        else if (act === "suggest") { stopSpeech(); submit(t.dataset.text, false); }
        else if (act === "open") { const s = t.dataset.screen; navigateTo({ screen: s }); }
        else if (act === "confirm") resolveAction(t.dataset.id, true);
        else if (act === "decline") resolveAction(t.dataset.id, false);
        else if (act === "open-conv") openConv(Number(t.dataset.id));
        else if (act === "del-conv") {
            if (!confirm("Delete this chat?")) return;
            try { await api(`/api/assistant/conversations/${t.dataset.id}`, { method: "DELETE" }); if (S.cid === Number(t.dataset.id)) newChat(); loadList(); } catch (err) { toast(err.message, "error"); }
        }
        else if (act === "mute") {
            if (!S.voiceOn) { enableVoice(); toast("Spoken replies on.", "info"); } else { S.muted = !S.muted; if (S.muted) stopSpeech(); paintControls(); if (S.muted && S.state === "speaking") setState("idle"); }
            if (S.muted === false && S.voiceOn) LS.set("voiceOn", true);
            paintControls();
        }
        else if (act === "talk") {
            if (!SR) return toast("Speech recognition isn't supported in this browser. Try Chrome, Edge or Safari.", "error");
            if (S.agent) return toast("The Voice Agent is on. Switch it off first to use a single voice conversation.", "info");
            if (S.continuous) { stopAll(); setState("idle"); return; }
            enableVoice(); stopSpeech(); stopRec(); S.continuous = true; paintControls(); startRec(true);
        }
        else if (act === "pause") { if (!synth) return; if (S.paused) { synth.resume(); S.paused = false; } else { synth.pause(); S.paused = true; } setState("speaking", S.paused ? "Paused" : ""); }
        else if (act === "stop") { stopAll(); if (!S.agent) setState("idle"); }
    }

    /* ---------------------------------------------------------------- entry points */

    let warmed = false;
    function warm() { if (!warmed) { warmed = true; fetch("/api/assistant/warmup", { method: "POST" }).catch(() => { warmed = false; }); } }
    window.loadAssistant = function () { build(); place(); loadList(); warm(); $("asInput")?.focus({ preventScroll: true }); };
    window.assistantState = () => ({ dockOpen: S.dockOpen, max: S.max, pin: S.pin, peek: S.peek, agent: S.agent, needGesture: S.needGesture, rec: !!S.rec, state: S.state, voiceOn: S.voiceOn, muted: S.muted, continuous: S.continuous, paused: S.paused, cid: S.cid });

    /* After a refresh the panel comes back as it was: still open if it was open, with the same conversation loaded. */
    async function restoreAfterRefresh() {
        if (!SAVED.open || document.querySelector('.nav-btn.active')?.dataset.tab === "assistant") return;
        try {
            const d = await api("/api/assistant/conversations");          // 401 when signed out: stay closed
            build(); S.convs = d.conversations; S.dockOpen = true; S.peek = false; place();
            const keep = SAVED.cid === undefined ? S.convs[0]?.id : SAVED.cid;   // refreshed before the first reply finished: fall back to the latest chat
            if (keep && S.convs.some((c) => c.id === keep)) await openConv(keep); else { S.cid = null; LS.set("cid", null); paintList(); }
            warm();
        } catch (e) { /* not signed in or offline: leave it closed */ }
    }

    document.addEventListener("DOMContentLoaded", () => {
        ensureShell(); syncFab(); restoreAfterRefresh();
        const orig = window.switchTab;
        if (typeof orig === "function") window.switchTab = function () { const r = orig.apply(this, arguments); if (S.built) place(); else syncFab(); return r; };
        window.addEventListener("resize", () => S.built && place());
        agentLifecycle();
    });
})();
