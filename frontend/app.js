let generatedEmail = "";
let isSending = false;
let autoReturnTimer = null;
let composeAttachments = [];  // { filename, mime_type, contentBase64 }
let bulkAttachments = [];     // { filename, mime_type, contentBase64 }
let scheduleAttachments = []; // { filename, mime_type, contentBase64 }

const EMAIL_REGEX = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const CONTEXT_MAX_LENGTH = 600;


/* ---------- Toasts ---------- */

function toast(message, type = "info", duration = 4200) {

    const container = document.getElementById("toastContainer");

    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.innerHTML = `<span class="toast-dot"></span><span>${escapeHtml(message)}</span>`;

    container.appendChild(el);

    setTimeout(() => {
        el.classList.add("leaving");
        setTimeout(() => el.remove(), 200);
    }, duration);
}


function escapeHtml(value) {
    const div = document.createElement("div");
    div.innerText = value;
    return div.innerHTML;
}


/* ---------- Screen navigation ---------- */

const SCREEN_IDS = {
    home: "screenHome",
    templates: "screenTemplates",
    inbox: "screenInbox",
    inboxanalysis: "screenInboxAnalysis",
    assistant: "screenAssistant",
    sent: "screenSent",
    replies: "screenReplies",
    analytics: "screenAnalytics",
    form: "screenForm",
    preview: "screenPreview",
    success: "screenSuccess",
    bulk: "screenBulk",
    history: "screenHistory",
    schedule: "screenSchedule",
    followups: "screenFollowups"
};

let bulkEmailsList = [];


const BARE_SCREENS = ["templates", "assistant", "inbox", "inboxanalysis", "sent", "replies", "analytics", "history", "schedule", "followups"];

function showScreen(name) {

    Object.values(SCREEN_IDS).forEach(id => {
        document.getElementById(id).classList.remove("active");
    });

    document.getElementById(SCREEN_IDS[name]).classList.add("active");

    document.body.classList.toggle("tpl-screen", name === "templates");
    document.body.classList.toggle("bare-screen", BARE_SCREENS.includes(name));

    const backBtn = document.getElementById("globalBack");
    if (backBtn) {
        backBtn.style.display = ["home", "preview", "success"].includes(name) ? "none" : "";
    }

    const card = document.getElementById("mainCard");
    if (card) {
        card.style.display = name === "home" ? "none" : "";
        card.classList.toggle(
            "wide-card",
            ["schedule", "followups", "analytics", "history", "replies", "inbox", "sent", "templates"].includes(name)
        );
    }
}


function goBack() {
    const state = window.history.state || {};
    if (state.tab && state.tab !== "home") {
        window.history.back();      // previous tab (popstate restores it)
    } else {
        switchTab("home");
    }
}


function startNewEmail() {
    clearTimeout(autoReturnTimer);
    resetForm();
    showScreen("form");
}


/* ---------- Empty state: still envelope, flap opens and closes ---------- */
window.emptyEnvelope = function (title, desc) {
    return '<div class="empty-state env-empty" role="status">'
        + '<svg class="env-ill" viewBox="0 0 160 136" aria-hidden="true">'
        + '<ellipse class="env-shadow" cx="80" cy="130" rx="48" ry="4.5"/>'
        + '<path class="env-back" d="M20 60h120v58a8 8 0 0 1-8 8H28a8 8 0 0 1-8-8Z"/>'
        + '<path class="env-inside" d="M20 60h120L80 100Z"/>'
        + '<path class="env-front" d="M20 60 80 100 140 60v58a8 8 0 0 1-8 8H28a8 8 0 0 1-8-8Z"/>'
        + '<path class="env-seam" d="M22 121 58 86M138 121 102 86"/>'
        + '<path class="env-flap" d="M20 60h120L80 100Z"/>'
        + '</svg><h3>' + title + '</h3><p>' + desc + '</p></div>';
};

/* ---------- Mail loader (paper plane on a curved dotted path) ---------- */
window.mailLoader = function (text) {
    const mail = '<span class="ml-mail"><svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/></svg></span>';
    return '<div class="mail-loader" role="status" aria-live="polite"><div class="ml-stage">'
        + '<svg class="ml-trail" viewBox="0 0 240 120" aria-hidden="true"><path d="M10 96 C 70 8, 150 136, 230 28"/></svg>'
        + mail + mail + mail + mail
        + '<div class="ml-plane"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg></div>'
        + '</div><div class="ml-text">' + (text || "Fetching your emails…") + '</div></div>';
};

/* ---------- Button loading state ---------- */

function setButtonLoading(button, isLoading, loadingText, idleText) {

    const label = button.querySelector(".btn-label");

    button.disabled = isLoading;
    button.classList.toggle("loading", isLoading);

    if (label) {
        label.innerText = isLoading ? loadingText : idleText;
    }
}


/* ---------- Preview empty state ---------- */

function updatePreviewEmptyState() {

    const preview = document.getElementById("emailPreview");
    const emptyState = document.getElementById("previewEmptyState");

    emptyState.classList.toggle("hidden", preview.value.trim().length > 0);
}


/* ---------- Form reset ---------- */

function resetForm() {

    document.getElementById("recipient").value = "";
    document.getElementById("recipientName").value = "";
    document.getElementById("subject").value = "";
    document.getElementById("context").value = "";
    document.getElementById("ccInput").value = "";
    document.getElementById("bccInput").value = "";
    document.getElementById("ccBccFields").style.display = "none";
    document.getElementById("ccBccToggle").innerText = "+ Add CC / BCC";

    clearRecipientError();
    updateContextCounter();

    const preview = document.getElementById("emailPreview");
    preview.value = "";
    preview.disabled = true;

    generatedEmail = "";

    document.getElementById("copyBtn").disabled = true;
    document.getElementById("sendBtn").disabled = true;

    resetAttachments();

    document.getElementById("composeFollowupToggle").checked = false;
    document.getElementById("composeFollowupFields").style.display = "none";
    document.getElementById("composeFollowupWait").value = "48";
    document.getElementById("composeFollowupWaitUnit").value = "hours";
    document.getElementById("composeFollowupMax").value = "2";
    document.getElementById("composeFollowupInterval").value = "72";
    document.getElementById("composeFollowupIntervalUnit").value = "hours";

    updatePreviewEmptyState();
}


/* ---------- Follow-up config (shared by Compose + Schedule) ---------- */

function toggleFollowupFields(target) {
    const checkbox = document.getElementById(`${target}FollowupToggle`);
    const fields = document.getElementById(`${target}FollowupFields`);
    fields.style.display = checkbox.checked ? "block" : "none";
}


/* ---------- Hours/Days unit conversion for duration fields ---------- */

function durationToHours(inputId, unitId) {
    const value = parseInt(document.getElementById(inputId).value, 10) || 1;
    const unit = document.getElementById(unitId).value;
    return unit === "days" ? value * 24 : value;
}


function setDurationFromHours(inputId, unitId, hours) {
    const safeHours = hours || 1;
    const unitSelect = document.getElementById(unitId);
    const inputEl = document.getElementById(inputId);

    if (safeHours >= 24 && safeHours % 24 === 0) {
        inputEl.value = safeHours / 24;
        unitSelect.value = "days";
    } else {
        inputEl.value = safeHours;
        unitSelect.value = "hours";
    }
}


/* ---------- CC / BCC ---------- */

function toggleCcBcc() {
    const fields = document.getElementById("ccBccFields");
    const toggle = document.getElementById("ccBccToggle");
    const isHidden = fields.style.display === "none";

    fields.style.display = isHidden ? "block" : "none";
    toggle.innerText = isHidden ? "− Hide CC / BCC" : "+ Add CC / BCC";
}


/* ---------- Attachments ---------- */

const ATTACHMENT_TARGETS = {
    compose: { list: () => composeAttachments, inputId: "attachmentsInput", listId: "attachmentsList", extraListIds: ["composeFormAttachmentsList"] },
    bulk: { list: () => bulkAttachments, inputId: "bulkAttachmentsInput", listId: "bulkAttachmentsList" },
    schedule: { list: () => scheduleAttachments, inputId: "scheduleAttachmentsInput", listId: "scheduleAttachmentsList" }
};


function resetAttachments() {
    composeAttachments = [];
    document.getElementById("attachmentsInput").value = "";
    const formInput = document.getElementById("composeFormAttachmentsInput");
    if (formInput) formInput.value = "";
    renderAttachmentsList("compose");
}


function resetBulkAttachments() {
    bulkAttachments = [];
    document.getElementById("bulkAttachmentsInput").value = "";
    renderAttachmentsList("bulk");
}


function renderAttachmentsList(target) {
    const cfg = ATTACHMENT_TARGETS[target];
    const items = cfg.list();

    const html = items.map((att, i) => `
        <div class="attachment-item">
            <span class="attachment-name">📄 ${escapeHtml(att.filename)}</span>
            <button type="button" class="attachment-view" onclick="viewAttachment('${target}', ${i})">View</button>
            <button type="button" class="attachment-remove" onclick="removeAttachment('${target}', ${i})" aria-label="Remove">✕</button>
        </div>
    `).join("");

    // The compose attachments are shown on both the form and the preview screen.
    [cfg.listId, ...(cfg.extraListIds || [])].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.innerHTML = html;
    });
}


/* View a picked file inside the app (modal). Nothing is opened in a new browser tab.
   Images and PDFs are shown directly; text-like files (including HTML/SVG) are shown as plain
   text, never rendered, so a file can't run script in this page. Other types offer a download. */
const TEXT_TYPE = /^(text\/|application\/(json|xml|javascript|x-yaml|sql)|image\/svg\+xml)/i;
const IMAGE_TYPE = /^image\/(png|jpe?g|gif|webp|bmp)$/i;
let attViewUrl = null;

function closeAttachmentViewer() {
    const ov = document.getElementById("attViewOverlay");
    if (ov) ov.remove();
    if (attViewUrl) { URL.revokeObjectURL(attViewUrl); attViewUrl = null; }
    document.removeEventListener("keydown", attViewKey);
}

function attViewKey(e) { if (e.key === "Escape") closeAttachmentViewer(); }

function viewAttachment(target, index) {
    const att = ATTACHMENT_TARGETS[target].list()[index];
    if (!att) return;
    closeAttachmentViewer();

    const mime = (att.mime_type || "").toLowerCase();
    const bytes = Uint8Array.from(atob(att.contentBase64), c => c.charCodeAt(0));
    const size = bytes.length < 1024 ? bytes.length + " B" : bytes.length < 1048576 ? (bytes.length / 1024).toFixed(1) + " KB" : (bytes.length / 1048576).toFixed(1) + " MB";

    const ov = document.createElement("div");
    ov.id = "attViewOverlay";
    ov.className = "att-overlay";
    ov.innerHTML = `
        <div class="att-modal" role="dialog" aria-modal="true" aria-label="Attachment preview">
            <div class="att-head">
                <div class="att-title"><strong></strong><span>${size}</span></div>
                <button type="button" class="att-cancel" id="attViewClose">Cancel</button>
            </div>
            <div class="att-body" id="attViewBody"></div>
        </div>`;
    ov.querySelector(".att-title strong").textContent = att.filename;
    document.body.appendChild(ov);

    const body = ov.querySelector("#attViewBody");
    if (IMAGE_TYPE.test(mime)) {
        attViewUrl = URL.createObjectURL(new Blob([bytes], { type: mime }));
        const img = document.createElement("img");
        img.src = attViewUrl; img.alt = att.filename;
        body.appendChild(img);
    } else if (mime === "application/pdf") {
        attViewUrl = URL.createObjectURL(new Blob([bytes], { type: mime }));
        const frame = document.createElement("iframe");
        frame.src = attViewUrl; frame.title = att.filename;
        body.appendChild(frame);
    } else if (TEXT_TYPE.test(mime) || /\.(txt|csv|md|json|xml|html?|svg|log)$/i.test(att.filename)) {
        const pre = document.createElement("pre");
        pre.textContent = new TextDecoder().decode(bytes.slice(0, 200000)) + (bytes.length > 200000 ? "\n\n… (preview truncated)" : "");
        body.appendChild(pre);
    } else {
        body.innerHTML = '<div class="att-none"><p>This file type can\'t be previewed here.</p><button type="button" class="secondary" id="attViewDl">Download</button></div>';
        body.querySelector("#attViewDl").onclick = () => {
            const url = URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" }));
            const link = document.createElement("a");
            link.href = url; link.download = att.filename;
            document.body.appendChild(link); link.click(); link.remove();
            setTimeout(() => URL.revokeObjectURL(url), 10000);
        };
    }

    ov.querySelector("#attViewClose").onclick = closeAttachmentViewer;
    ov.addEventListener("mousedown", (e) => { if (e.target === ov) closeAttachmentViewer(); });
    document.addEventListener("keydown", attViewKey);
    ov.querySelector("#attViewClose").focus();
}
window.viewAttachment = viewAttachment;
window.closeAttachmentViewer = closeAttachmentViewer;


function removeAttachment(target, index) {
    ATTACHMENT_TARGETS[target].list().splice(index, 1);
    renderAttachmentsList(target);
}


function fileToBase64(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => {
            const result = reader.result;
            const base64 = result.substring(result.indexOf(",") + 1);
            resolve(base64);
        };
        reader.onerror = reject;
        reader.readAsDataURL(file);
    });
}


async function handleAttachmentsChange(inputEl) {
    const input = inputEl || document.getElementById("attachmentsInput");
    const files = Array.from(input.files || []);

    for (const file of files) {
        try {
            const contentBase64 = await fileToBase64(file);
            composeAttachments.push({
                filename: file.name,
                mime_type: file.type || "application/octet-stream",
                contentBase64
            });
        } catch (error) {
            console.error("Attachment read error:", error);
            toast(`Failed to read file: ${file.name}`, "error");
        }
    }

    input.value = "";
    renderAttachmentsList("compose");
}


async function handleBulkAttachmentsChange() {
    const input = document.getElementById("bulkAttachmentsInput");
    const files = Array.from(input.files || []);

    for (const file of files) {
        try {
            const contentBase64 = await fileToBase64(file);
            bulkAttachments.push({
                filename: file.name,
                mime_type: file.type || "application/octet-stream",
                contentBase64
            });
        } catch (error) {
            console.error("Attachment read error:", error);
            toast(`Failed to read file: ${file.name}`, "error");
        }
    }

    input.value = "";
    renderAttachmentsList("bulk");
}


async function handleScheduleAttachmentsChange() {
    const input = document.getElementById("scheduleAttachmentsInput");
    const files = Array.from(input.files || []);

    for (const file of files) {
        try {
            const contentBase64 = await fileToBase64(file);
            scheduleAttachments.push({
                filename: file.name,
                mime_type: file.type || "application/octet-stream",
                contentBase64
            });
        } catch (error) {
            console.error("Attachment read error:", error);
            toast(`Failed to read file: ${file.name}`, "error");
        }
    }

    input.value = "";
    renderAttachmentsList("schedule");
}


function resetScheduleAttachments() {
    scheduleAttachments = [];
    document.getElementById("scheduleAttachmentsInput").value = "";
    renderAttachmentsList("schedule");
}


/* ---------- Field validation ---------- */

function validateRecipientField() {

    const input = document.getElementById("recipient");
    const value = input.value.trim();

    if (value && !EMAIL_REGEX.test(value)) {
        input.classList.add("invalid");
        document.getElementById("recipientHint").innerText = "Enter a valid email address.";
        return false;
    }

    clearRecipientError();
    return true;
}


function clearRecipientError() {
    document.getElementById("recipient").classList.remove("invalid");
    document.getElementById("recipientHint").innerText = "";
}


function updateContextCounter() {

    const context = document.getElementById("context");
    const counter = document.getElementById("contextCounter");

    counter.innerText = `${context.value.length} / ${CONTEXT_MAX_LENGTH}`;
}


/* ---------- Generate ---------- */

async function generateEmail(opts) {

    const regenerate = !!(opts && opts.regenerate);
    const recipient = document.getElementById("recipient").value.trim();
    const recipientName = document.getElementById("recipientName").value.trim();
    const subject = document.getElementById("subject").value.trim();
    const context = document.getElementById("context").value.trim();

    if (!recipient || !subject) {
        toast("Please enter the recipient email and a subject.", "error");
        return;
    }

    if (!validateRecipientField()) {
        toast("Please enter a valid recipient email.", "error");
        return;
    }

    const previousDraft = regenerate ? document.getElementById("emailPreview").value.trim() : "";
    if (regenerate && previousDraft && previousDraft !== (generatedEmail || "").trim()
        && !confirm("You edited this email. Replace your edits with a new version?")) {
        return;
    }

    const button = document.getElementById(regenerate ? "regenBtn" : "generateBtn");
    setButtonLoading(button, true, regenerate ? "Rewriting…" : "Generating… this can take up to a minute",
                     regenerate ? "↻ Regenerate" : "✉ Generate Email");


    try {

        const response = await fetch(
            "/api/email/generate",
            {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    recipient,
                    recipient_name: recipientName,
                    subject,
                    context,
                    previous: previousDraft
                })
            }
        );

        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to generate email."));
        }

        generatedEmail = data.email;

        // Show the name that was used in the greeting (found in your mailbox) if you left it blank.
        if (data.recipient_name && !document.getElementById("recipientName").value.trim()) {
            document.getElementById("recipientName").value = data.recipient_name;
        }

        if (!generatedEmail) {
            throw new Error("Backend did not return generated email.");
        }

        const preview = document.getElementById("emailPreview");
        preview.value = generatedEmail;
        preview.disabled = false;

        document.getElementById("copyBtn").disabled = false;
        document.getElementById("sendBtn").disabled = false;

        updatePreviewEmptyState();

        showScreen("preview");

        toast(regenerate ? "New version ready." : "Email generated. Review or edit it before sending.", "success");


    } catch (error) {

        console.error("Generate email error:", error);
        toast(error.message, "error");

    } finally {

        setButtonLoading(button, false, regenerate ? "Rewriting…" : "Generating...", regenerate ? "↻ Regenerate" : "✉ Generate Email");
    }
}


/* ---------- Send ---------- */

async function sendEmail() {

    if (isSending) {
        return;
    }

    const recipient = document.getElementById("recipient").value.trim();
    const recipientName = document.getElementById("recipientName").value.trim();
    const subject = document.getElementById("subject").value.trim();
    const body = document.getElementById("emailPreview").value.trim();
    const cc = document.getElementById("ccInput").value.trim();
    const bcc = document.getElementById("bccInput").value.trim();
    const enableFollowup = document.getElementById("composeFollowupToggle").checked;

    if (!body) {
        toast("Generate an email first.", "error");
        return;
    }

    if (!recipient || !subject) {
        toast("Recipient and subject are required.", "error");
        return;
    }

    if (!validateRecipientField()) {
        toast("Please enter a valid recipient email.", "error");
        return;
    }

    isSending = true;

    const sendButton = document.getElementById("sendBtn");
    const copyButton = document.getElementById("copyBtn");

    setButtonLoading(sendButton, true, "Sending...", "Send via Gmail");
    copyButton.disabled = true;

    let sent = false;


    try {

        const response = await fetch(
            "/api/email/send",
            {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    recipient,
                    recipient_name: recipientName,
                    subject,
                    body,
                    cc: cc || null,
                    bcc: bcc || null,
                    attachments: composeAttachments.length
                        ? composeAttachments.map(att => ({
                            filename: att.filename,
                            mime_type: att.mime_type,
                            content_base64: att.contentBase64
                        }))
                        : null,
                    track_opens: !!(document.getElementById("composeTrackOpens") || {}).checked,
                    enable_followup: enableFollowup,
                    followup_wait_hours: durationToHours("composeFollowupWait", "composeFollowupWaitUnit"),
                    followup_max: parseInt(document.getElementById("composeFollowupMax").value, 10) || 2,
                    followup_interval_hours: durationToHours("composeFollowupInterval", "composeFollowupIntervalUnit")
                })
            }
        );

        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to send email."));
        }

        sent = true;

        document.getElementById("successSubtitle").innerText = `Sent to ${recipient}.`;

        resetForm();

        showScreen("success");

        clearTimeout(autoReturnTimer);
        autoReturnTimer = setTimeout(() => showScreen("form"), 4000);

        toast("Email sent successfully!", "success");


    } catch (error) {

        console.error("Send email error:", error);
        toast(error.message, "error");

    } finally {

        isSending = false;

        setButtonLoading(sendButton, false, "Sending...", "Send via Gmail");

        // On success, resetForm() already put sendBtn/copyBtn back into
        // their initial disabled state - don't override that here.
        if (!sent) {
            sendButton.disabled = false;
            copyButton.disabled = false;
        }
    }
}


/* ---------- Copy ---------- */

function copyEmail() {

    const body = document.getElementById("emailPreview").value.trim();

    if (!body) {
        toast("Generate an email first.", "error");
        return;
    }

    navigator.clipboard.writeText(body)
        .then(() => toast("Email copied to clipboard!", "success"))
        .catch(() => toast("Failed to copy email.", "error"));
}


/* ---------- Gmail connection ---------- */

function showAuthGate(show, errorMessage, panel) {

    const gate = document.getElementById("authGate");
    const errorEl = document.getElementById("authError");

    gate.style.display = show ? "flex" : "none";

    // panel: "account" (Sign in with Google) or "connect" (Gmail).
    // Omitted = keep the current panel.
    if (panel) {
        document.querySelectorAll(".auth-panel").forEach(p => {
            p.style.display = p.dataset.panel === panel ? "" : "none";
        });
    }
    const okEl = document.getElementById("authOk");
    if (okEl && (errorMessage || panel)) okEl.style.display = "none";

    if (errorMessage) {
        errorEl.innerText = errorMessage;
        errorEl.style.display = "block";
    } else {
        errorEl.style.display = "none";
    }
}


async function refreshSenderStatus() {

    const dot = document.getElementById("senderDot");
    const text = document.getElementById("senderText");
    const disconnectBtn = document.getElementById("disconnectBtn");

    try {

        const response = await fetch("/api/auth/status");
        const data = await response.json();
        window.__authStatus = data;

        const signOutBtn = document.getElementById("signOutBtn");
        if (signOutBtn) {
            signOutBtn.style.display = data.authenticated ? "inline-block" : "none";
            signOutBtn.title = data.authenticated ? ("Signed in as " + data.account.email) : "";
        }
        const connectEmail = document.getElementById("connectAccountEmail");
        if (connectEmail && data.authenticated) connectEmail.innerText = data.account.email;

        const avatarEl = document.getElementById("senderAvatar");
        const nameEl = document.getElementById("senderName");
        const photoLink = document.getElementById("photoLink");

        if (data.connected) {
            dot.classList.remove("disconnected");
            text.innerText = data.email;
            text.title = data.email;
            const shown = data.name || "";
            nameEl.innerText = shown;
            nameEl.style.display = shown ? "" : "none";
            avatarEl.innerHTML = Avatar.html(data.email, "sm", shown);
            Avatar.hydrate(avatarEl);
            photoLink.style.display = data.sender_photos ? "none" : "";
            disconnectBtn.style.display = "inline-block";
            showAuthGate(false);
            if (window.applyReadMode) window.applyReadMode(data);

        } else {
            dot.classList.add("disconnected");
            text.innerText = data.authenticated ? "Gmail not connected" : "Not signed in";
            avatarEl.innerHTML = Avatar.html("", "sm");
            nameEl.style.display = "none";
            photoLink.style.display = "none";
            disconnectBtn.style.display = "none";
            if (window.applyReadMode) window.applyReadMode(data);
            // Not signed in -> account panel; signed in but no Gmail -> connect panel.
            // A reset link in the URL takes priority over both.
            showAuthGate(true, null, data.authenticated ? "connect" : "account");
        }

    } catch (error) {

        console.error("Gmail status error:", error);

        dot.classList.add("disconnected");
        text.innerText = "Unable to check Gmail connection";
    }
}


function continueWithGoogle() {

    const btn = document.getElementById("googleLoginBtn");
    btn.disabled = true;
    btn.innerText = "Redirecting to Google...";

    window.location.href = "/api/auth/login";
}


async function disconnectGmail() {

    if (!confirm("Disconnect this Gmail account? You stay signed in to AutoMail, but scheduled emails and follow-ups will fail until you connect a Gmail account again.")) {
        return;
    }

    try {

        const response = await fetch("/api/auth/gmail/disconnect", { method: "POST" });
        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to disconnect Gmail."));
        }

        toast("Gmail disconnected. Your AutoMail account and data are untouched.", "success");

    } catch (error) {

        console.error("Disconnect error:", error);
        toast(error.message, "error");
    }

    await refreshSenderStatus();
}


async function handleAuthRedirect() {

    const params = new URLSearchParams(window.location.search);
    const result = params.get("auth");

    if (!result) {
        return;
    }

    window.history.replaceState({}, "", window.location.pathname);

    await refreshSenderStatus();

    if (result === "success") {
        toast(`Gmail connected: ${params.get("email")}`, "success");
    } else if (result === "verified") {
        toast("Email verified. Welcome to AutoMail!", "success");
    } else if (result === "signed_in") {
        toast("Signed in.", "success");
    } else {
        showAuthGate(true, params.get("msg") || "Sign-in failed.");
    }
}


/* ---------- Errors ---------- */

function extractErrorMessage(data, fallback) {

    if (Array.isArray(data.detail)) {
        return data.detail.map(error => `${error.loc?.slice(-1)[0]}: ${error.msg}`).join(", ");
    }

    if (typeof data.detail === "string") {
        return data.detail;
    }

    return fallback;
}


/* ---------- Bulk email functions ---------- */

function switchBulkInputMode(mode) {
    try {
        const bulkTabBtns = document.querySelectorAll(".bulk-tab-btn");
        const pasteBtn = bulkTabBtns[0];
        const csvBtn = bulkTabBtns[1];
        const pasteMode = document.getElementById("pasteMode");
        const csvMode = document.getElementById("csvMode");

        if (!pasteBtn || !csvBtn || !pasteMode || !csvMode) {
            console.warn("Bulk input mode elements not found");
            return;
        }

        if (mode === "paste") {
            pasteBtn.classList.add("active");
            csvBtn.classList.remove("active");
            pasteMode.style.display = "block";
            csvMode.style.display = "none";
        } else {
            csvBtn.classList.add("active");
            pasteBtn.classList.remove("active");
            csvMode.style.display = "block";
            pasteMode.style.display = "none";
        }
    } catch (error) {
        console.error("Error switching bulk input mode:", error);
    }
}

function handleCsvUpload() {
    const file = document.getElementById("csvFile").files[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = (e) => {
        const csv = e.target.result;
        const lines = csv.trim().split("\n");
        const emails = [];

        for (let i = 1; i < lines.length; i++) {
            const [email, name] = lines[i].split(",").map(s => s.trim());
            if (email) {
                emails.push({
                    email: email.toLowerCase(),
                    name: name || email.split("@")[0]
                });
            }
        }

        bulkEmailsList = emails;
        updateBulkRecipientCounter();
        toast(`Loaded ${emails.length} emails from CSV`, "success");
    };

    reader.readAsText(file);
}

function parsePastedEmails(text) {
    const lines = text.trim().split("\n");
    const emails = [];

    for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed) continue;

        if (trimmed.includes(",")) {
            const [email, name] = trimmed.split(",").map(s => s.trim());
            if (email && EMAIL_REGEX.test(email)) {
                emails.push({
                    email: email.toLowerCase(),
                    name: name || email.split("@")[0]
                });
            }
        } else if (EMAIL_REGEX.test(trimmed)) {
            emails.push({
                email: trimmed.toLowerCase(),
                name: trimmed.split("@")[0]
            });
        }
    }

    return emails;
}

function updateBulkRecipientCounter() {
    try {
        const counter = document.getElementById("recipientCounter");
        if (counter) {
            counter.innerText = `${bulkEmailsList.length} email${bulkEmailsList.length !== 1 ? "s" : ""}`;
        }
    } catch (error) {
        console.error("Error updating recipient counter:", error);
    }
}

function resetBulkForm() {
    try {
        const campaignName = document.getElementById("campaignName");
        const bulkSubject = document.getElementById("bulkSubject");
        const bulkBody = document.getElementById("bulkBody");
        const emailListInput = document.getElementById("emailListInput");
        const csvFile = document.getElementById("csvFile");
        const bulkResults = document.getElementById("bulkResults");

        if (campaignName) campaignName.value = "";
        if (bulkSubject) bulkSubject.value = "";
        if (bulkBody) bulkBody.value = "";
        if (emailListInput) emailListInput.value = "";
        if (csvFile) csvFile.value = "";

        bulkEmailsList = [];
        updateBulkRecipientCounter();
        resetBulkAttachments();

        if (bulkResults) bulkResults.style.display = "none";
        switchBulkInputMode("paste");
    } catch (error) {
        console.error("Error resetting bulk form:", error);
    }
}

async function generateBulkEmail() {
    const subject = document.getElementById("bulkSubject").value.trim();
    const bodyField = document.getElementById("bulkBody");
    const context = bodyField.value.trim();

    if (!subject) {
        toast("Enter a subject first.", "error");
        return;
    }
    if (!context) {
        toast("Type a quick description in the body field first, then generate.", "error");
        return;
    }

    const button = document.getElementById("bulkGenerateBtn");
    setButtonLoading(button, true, "Generating...", "✉ Generate with AI");

    try {
        const response = await fetch("/api/email/generate", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                recipient: "placeholder@example.com",
                recipient_name: "{name}",
                subject,
                context
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to generate email."));
        }

        bodyField.value = data.email;
        toast("Email generated. Review or edit it before sending.", "success");

    } catch (error) {
        console.error("Generate bulk email error:", error);
        toast(error.message, "error");
    } finally {
        setButtonLoading(button, false, "Generating...", "✉ Generate with AI");
    }
}


function validateBulkEmails() {
    const emailListText = document.getElementById("emailListInput").value.trim();

    if (!emailListText) {
        toast("Please paste or upload an email list", "error");
        return;
    }

    const emails = parsePastedEmails(emailListText);

    if (emails.length === 0) {
        toast("No valid emails found. Check format: email@example.com or email@example.com,Name", "error");
        return;
    }

    if (emails.length > 500) {
        toast("Maximum 500 emails per campaign", "error");
        return;
    }

    bulkEmailsList = emails;
    updateBulkRecipientCounter();

    document.getElementById("sendBulkBtn").disabled = false;

    toast(`✓ Valid: ${emails.length} emails ready to send`, "success");
}

async function sendBulkEmails() {
    const campaignName = document.getElementById("campaignName").value.trim();
    const subject = document.getElementById("bulkSubject").value.trim();
    const bodyTemplate = document.getElementById("bulkBody").value.trim();

    if (!campaignName) {
        toast("Campaign name is required", "error");
        return;
    }

    if (!subject) {
        toast("Subject is required", "error");
        return;
    }

    if (!bodyTemplate) {
        toast("Email body is required", "error");
        return;
    }

    if (bulkEmailsList.length === 0) {
        toast("No emails to send. Click 'Validate' first.", "error");
        return;
    }

    const sendBtn = document.getElementById("sendBulkBtn");
    setButtonLoading(sendBtn, true, "Sending...", "📨 Send All");

    try {
        const emails = bulkEmailsList.map(item => ({
            recipient: item.email,
            recipient_name: item.name,
            subject: subject,
            body: bodyTemplate.replace(/{name}/g, item.name)
        }));

        const response = await fetch(
            "/api/email/send-bulk",
            {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    campaign_name: campaignName,
                    track_opens: !!(document.getElementById("bulkTrackOpens") || {}).checked,
                    emails: emails,
                    attachments: bulkAttachments.length
                        ? bulkAttachments.map(att => ({
                            filename: att.filename,
                            mime_type: att.mime_type,
                            content_base64: att.contentBase64
                        }))
                        : null
                })
            }
        );

        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to send bulk emails."));
        }

        displayBulkResults(data);
        toast(`Bulk send complete: ${data.sent}/${data.total_emails} sent`, "success");

    } catch (error) {
        console.error("Bulk send error:", error);
        toast(error.message, "error");

    } finally {
        setButtonLoading(sendBtn, false, "Sending...", "📨 Send All");
    }
}

function displayBulkResults(data) {
    const resultsDiv = document.getElementById("bulkResults");
    const resultsList = document.getElementById("resultsList");

    let html = `
        <div class="results-summary">
            <div class="result-stat">
                <span class="result-label">Total</span>
                <span class="result-value">${data.total_emails}</span>
            </div>
            <div class="result-stat success">
                <span class="result-label">Sent</span>
                <span class="result-value">${data.sent}</span>
            </div>
            <div class="result-stat ${data.failed > 0 ? 'danger' : ''}">
                <span class="result-label">Failed</span>
                <span class="result-value">${data.failed}</span>
            </div>
        </div>
    `;

    if (data.results && data.results.length > 0) {
        html += `<div class="results-detail">`;
        html += data.results.map(r => `
            <div class="result-item ${r.status}">
                <span class="result-email">${escapeHtml(r.recipient)}</span>
                <span class="result-status ${r.status}">
                    ${r.status === 'sent' ? '✓ Sent' : '✗ Failed'}
                </span>
                ${r.error ? `<span class="result-error">${escapeHtml(r.error)}</span>` : ''}
            </div>
        `).join("");
        html += `</div>`;
    }

    resultsList.innerHTML = html;
    resultsDiv.style.display = "block";
}

/* ---------- Tab switching ---------- */

function switchTab(tab, fromHistory) {
    try {
        document.querySelectorAll(".nav-btn").forEach(btn => {
            const on = btn.dataset.tab === tab;
            btn.classList.toggle("active", on);
            // phones: the tab strip scrolls sideways, so keep the current tab in view
            if (on && window.innerWidth <= 980 && btn.scrollIntoView) btn.scrollIntoView({ inline: "center", block: "nearest", behavior: "smooth" });
        });

        const screens = {
            home: "home", compose: "form", bulk: "bulk", history: "history",
            schedule: "schedule", followups: "followups", analytics: "analytics", replies: "replies", inbox: "inbox", inboxanalysis: "inboxanalysis", sent: "sent", templates: "templates", assistant: "assistant"
        };
        const loaders = {
            home: () => window.refreshHomeStats && window.refreshHomeStats(),
            bulk: resetBulkForm,
            history: loadCampaigns,
            schedule: () => loadSchedules(),
            followups: () => loadFollowups(),
            templates: () => window.loadTemplates && window.loadTemplates(),
            inbox: () => window.loadInbox && window.loadInbox(),
            inboxanalysis: () => window.loadInboxAnalysis && window.loadInboxAnalysis(),
            assistant: () => window.loadAssistant && window.loadAssistant(),
            sent: () => window.loadSent && window.loadSent(),
            replies: () => window.loadReplyInbox && window.loadReplyInbox(),
            analytics: () => window.loadAnalytics && window.loadAnalytics()
        };

        showScreen(screens[tab] || "home");
        window.scrollTo({ top: 0, behavior: "smooth" });

        // Browser Back/Forward: one history entry per tab switch.
        if (!fromHistory && (window.history.state || {}).tab !== tab) {
            window.history.pushState({ tab }, "", window.location.pathname + window.location.search + "#" + tab);
        }

        if (loaders[tab]) {
            try {
                loaders[tab]();
            } catch (e) {
                console.error(`Error loading ${tab}:`, e);
            }
        }
    } catch (error) {
        console.error("Error switching tab:", error);
    }
}


/* ---------- History ---------- */

function renderCampaignList(campaigns) {
    const list = document.getElementById("campaignsList");
    list.innerHTML = campaigns.map(campaign => `
            <div class="campaign-card">
                <div class="campaign-info">
                    <h3>${escapeHtml(campaign.name)}</h3>
                    <p class="campaign-subject">Subject: ${escapeHtml(campaign.subject)}</p>
                    <p class="campaign-meta">
                        <span>${campaign.email_count} emails</span>
                        <span>•</span>
                        <span class="sent-count">${campaign.sent_count} sent</span>
                        ${campaign.failed_count > 0 ? `<span>•</span><span class="failed-count">${campaign.failed_count} failed</span>` : ''}
                    </p>
                    <p class="campaign-date">${formatDate(campaign.created_at)}</p>
                </div>
                <div class="campaign-actions">
                    <button class="btn-expand" onclick="toggleCampaignDetails(${campaign.id})">
                        ▼
                    </button>
                    <button class="btn-delete" onclick="deleteCampaign(${campaign.id}, '${escapeHtml(campaign.name)}')">
                        🗑️
                    </button>
                </div>
                <div class="campaign-details" id="details-${campaign.id}" style="display: none;">
                    <div class="emails-list" id="emails-${campaign.id}">
                        <p>Loading emails...</p>
                    </div>
                </div>
            </div>
        `).join("");
}


async function loadCampaigns() {
    const list = document.getElementById("campaignsList");
    list.innerHTML = window.mailLoader("Loading campaigns…");

    try {
        const response = await fetch("/api/email/campaigns");
        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to load campaigns."));
        }

        if (!data.campaigns || data.campaigns.length === 0) {
            list.innerHTML = window.emptyEnvelope("No campaigns yet", "Emails you send will appear here.");
            return;
        }

        renderCampaignList(data.campaigns);

    } catch (error) {
        console.error("Load campaigns error:", error);
        list.innerHTML = `
            <div class="error-state">
                <p>Error loading campaigns: ${escapeHtml(error.message)}</p>
            </div>
        `;
        toast(error.message, "error");
    }
}


function renderCampaignEmails(campaignId, emails) {
    const emailsList = document.getElementById(`emails-${campaignId}`);
    if (!emailsList) return;
    emailsList.innerHTML = emails.map(email => `
            <div class="email-item ${email.status}">
                <div class="email-row" onclick="toggleEmailContent(${email.id})">
                    <div class="email-info">
                        <p class="email-recipient">${escapeHtml(email.recipient_email)}</p>
                        <p class="email-name">${escapeHtml(email.recipient_name)}</p>
                        <p class="email-status">
                            <span class="status-badge ${email.status}">${email.status.toUpperCase()}</span>
                            ${email.sent_at ? `<span class="email-time">${formatDate(email.sent_at)}</span>` : ''}
                            ${Ticks.html(email.tracking, { label: true })}
                        </p>
                        ${email.error ? `<p class="email-error">Error: ${escapeHtml(email.error)}</p>` : ''}
                    </div>
                    <button class="btn-delete-email" onclick="event.stopPropagation(); deleteEmail(${email.id})">🗑️</button>
                </div>
                <div class="email-content" id="content-${email.id}" style="display: none;">
                    <p class="email-content-subject"><strong>Subject:</strong> ${escapeHtml(email.subject || "(no subject)")}</p>
                    ${email.tracking ? `<p class="email-content-subject"><strong>Status:</strong> ${Ticks.html(email.tracking, { label: true })}</p><pre class="email-content-body tick-detail">${escapeHtml(Ticks.tooltip(email.tracking))}</pre>` : ''}
                    ${email.cc ? `<p class="email-content-subject"><strong>CC:</strong> ${escapeHtml(email.cc)}</p>` : ''}
                    ${email.bcc ? `<p class="email-content-subject"><strong>BCC:</strong> ${escapeHtml(email.bcc)}</p>` : ''}
                    ${email.attachment_names && email.attachment_names.length ? `<p class="email-content-subject"><strong>Attachments:</strong> ${escapeHtml(email.attachment_names.join(", "))}</p>` : ''}
                    <pre class="email-content-body">${escapeHtml(email.body || "(empty body)")}</pre>
                </div>
            </div>
        `).join("");
}


async function toggleCampaignDetails(campaignId) {
    const details = document.getElementById(`details-${campaignId}`);
    const isOpen = details.style.display !== "none";

    if (isOpen) {
        details.style.display = "none";
        return;
    }

    details.style.display = "block";

    try {
        const response = await fetch(`/api/email/campaigns/${campaignId}`);
        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to load campaign details."));
        }

        const emailsList = document.getElementById(`emails-${campaignId}`);
        const emails = data.campaign.emails;

        if (!emails || emails.length === 0) {
            emailsList.innerHTML = "<p>No emails in this campaign.</p>";
            return;
        }

        renderCampaignEmails(campaignId, emails);

    } catch (error) {
        console.error("Load campaign details error:", error);
        const emailsList = document.getElementById(`emails-${campaignId}`);
        emailsList.innerHTML = `<p>Error: ${escapeHtml(error.message)}</p>`;
        toast(error.message, "error");
    }
}


function toggleEmailContent(emailId) {
    const content = document.getElementById(`content-${emailId}`);
    if (!content) return;
    content.style.display = content.style.display === "none" ? "block" : "none";
}


async function deleteCampaign(campaignId, campaignName) {
    if (!confirm(`Delete campaign "${campaignName}" and all its emails?`)) {
        return;
    }

    try {
        const response = await fetch(`/api/email/campaigns/${campaignId}`, {
            method: "DELETE"
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to delete campaign."));
        }

        toast("Campaign deleted successfully", "success");
        loadCampaigns();

    } catch (error) {
        console.error("Delete campaign error:", error);
        toast(error.message, "error");
    }
}


async function deleteEmail(emailId) {
    if (!confirm("Delete this email from history?")) {
        return;
    }

    try {
        const response = await fetch(`/api/email/emails/${emailId}`, {
            method: "DELETE"
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to delete email."));
        }

        toast("Email deleted successfully", "success");
        loadCampaigns();

    } catch (error) {
        console.error("Delete email error:", error);
        toast(error.message, "error");
    }
}


function formatDate(dateString) {
    if (!dateString) return "N/A";

    const date = new Date(dateString);
    const now = new Date();
    const diffMs = now - date;
    const diffMins = Math.floor(diffMs / 60000);
    const diffHours = Math.floor(diffMs / 3600000);
    const diffDays = Math.floor(diffMs / 86400000);

    if (diffMins < 1) return "just now";
    if (diffMins < 60) return `${diffMins}m ago`;
    if (diffHours < 24) return `${diffHours}h ago`;
    if (diffDays < 7) return `${diffDays}d ago`;

    return date.toLocaleDateString("en-US", {
        year: "numeric",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit"
    });
}


/* ---------- Schedule: state ---------- */

let editingScheduleId = null;
let currentScheduleStatusFilter = "";
let currentScheduleView = "list";
let calendarMonthCursor = new Date(new Date().getFullYear(), new Date().getMonth(), 1);
let allSchedulesCache = [];


function populateTimezoneSelect() {
    const select = document.getElementById("scheduleTimezone");
    if (!select) return;

    let zones;
    try {
        zones = Intl.supportedValuesOf("timeZone");
    } catch (e) {
        zones = ["UTC"];
    }

    const browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    if (!zones.includes(browserTz)) zones.unshift(browserTz);

    select.innerHTML = zones.map(z => `<option value="${z}">${z}</option>`).join("");
    select.value = browserTz;
}


/* ---------- Schedule: form panel ---------- */

function toggleScheduleCcBcc() {
    const fields = document.getElementById("scheduleCcBccFields");
    const toggle = document.getElementById("scheduleCcBccToggle");
    const isHidden = fields.style.display === "none";

    fields.style.display = isHidden ? "block" : "none";
    toggle.innerText = isHidden ? "− Hide CC / BCC" : "+ Add CC / BCC";
}


function handleRecurrenceTypeChange() {
    const type = document.getElementById("recurrenceType").value;
    document.getElementById("recurrenceCustomFields").style.display = type === "custom" ? "block" : "none";
    document.getElementById("recurrenceEndFields").style.display = type === "none" ? "none" : "block";
}


async function generateScheduleEmail() {
    const recipient = document.getElementById("scheduleRecipient").value.trim();
    const recipientName = document.getElementById("scheduleRecipientName").value.trim() || "there";
    const subject = document.getElementById("scheduleSubject").value.trim();
    const bodyField = document.getElementById("scheduleBody");
    const context = bodyField.value.trim();

    if (!recipient || !EMAIL_REGEX.test(recipient)) {
        toast("Enter a valid recipient email first.", "error");
        return;
    }
    if (!subject) {
        toast("Enter a subject first.", "error");
        return;
    }
    if (!context) {
        toast("Type a quick description in the body field first, then generate.", "error");
        return;
    }

    const button = document.getElementById("scheduleGenerateBtn");
    setButtonLoading(button, true, "Generating...", "✉ Generate with AI");

    try {
        const response = await fetch("/api/email/generate", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                recipient,
                recipient_name: recipientName,
                subject,
                context
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to generate email."));
        }

        bodyField.value = data.email;
        toast("Email generated. Review or edit it before scheduling.", "success");

    } catch (error) {
        console.error("Generate schedule email error:", error);
        toast(error.message, "error");
    } finally {
        setButtonLoading(button, false, "Generating...", "✉ Generate with AI");
    }
}


function resetScheduleForm() {
    editingScheduleId = null;
    document.getElementById("scheduleFormTitle").innerText = "New Scheduled Email";
    document.getElementById("scheduleRecipient").value = "";
    document.getElementById("scheduleRecipientName").value = "";
    document.getElementById("scheduleCc").value = "";
    document.getElementById("scheduleBcc").value = "";
    document.getElementById("scheduleCcBccFields").style.display = "none";
    document.getElementById("scheduleCcBccToggle").innerText = "+ Add CC / BCC";
    document.getElementById("scheduleSubject").value = "";
    document.getElementById("scheduleBody").value = "";
    document.getElementById("scheduleDateTime").value = "";
    document.getElementById("recurrenceType").value = "none";
    document.getElementById("recurrenceIntervalDays").value = "2";
    document.getElementById("recurrenceEndDate").value = "";
    handleRecurrenceTypeChange();
    resetScheduleAttachments();

    document.getElementById("scheduleFollowupToggle").checked = false;
    document.getElementById("scheduleFollowupFields").style.display = "none";
    document.getElementById("scheduleFollowupWait").value = "48";
    document.getElementById("scheduleFollowupWaitUnit").value = "hours";
    document.getElementById("scheduleFollowupMax").value = "2";
    document.getElementById("scheduleFollowupInterval").value = "72";
    document.getElementById("scheduleFollowupIntervalUnit").value = "hours";

    const browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    const tzSelect = document.getElementById("scheduleTimezone");
    if (tzSelect) tzSelect.value = browserTz;
}


function openScheduleForm(scheduleId = null) {
    resetScheduleForm();

    if (scheduleId) {
        const existing = allSchedulesCache.find(s => s.id === scheduleId);
        if (existing) fillScheduleForm(existing);
    }

    document.getElementById("scheduleFormOverlay").style.display = "flex";
}


function closeScheduleForm() {
    document.getElementById("scheduleFormOverlay").style.display = "none";
}


function fillScheduleForm(s) {
    editingScheduleId = s.id;
    document.getElementById("scheduleFormTitle").innerText = "Edit Scheduled Email";
    document.getElementById("scheduleRecipient").value = s.recipient_email || "";
    document.getElementById("scheduleRecipientName").value = s.recipient_name || "";

    if (s.cc || s.bcc) {
        document.getElementById("scheduleCc").value = s.cc || "";
        document.getElementById("scheduleBcc").value = s.bcc || "";
        document.getElementById("scheduleCcBccFields").style.display = "block";
        document.getElementById("scheduleCcBccToggle").innerText = "− Hide CC / BCC";
    }

    document.getElementById("scheduleSubject").value = s.subject || "";
    document.getElementById("scheduleBody").value = s.body || "";
    document.getElementById("scheduleTimezone").value = s.timezone || "UTC";

    if (s.scheduled_at_utc) {
        document.getElementById("scheduleDateTime").value = utcToLocalInputValue(s.scheduled_at_utc, s.timezone);
    }

    document.getElementById("recurrenceType").value = s.recurrence_type || "none";
    document.getElementById("recurrenceIntervalDays").value = s.recurrence_interval_days || 2;
    if (s.recurrence_end_at) {
        document.getElementById("recurrenceEndDate").value = s.recurrence_end_at.substring(0, 10);
    }
    handleRecurrenceTypeChange();

    document.getElementById("scheduleFollowupToggle").checked = !!s.enable_followup;
    document.getElementById("scheduleFollowupFields").style.display = s.enable_followup ? "block" : "none";
    setDurationFromHours("scheduleFollowupWait", "scheduleFollowupWaitUnit", s.followup_wait_hours || 48);
    document.getElementById("scheduleFollowupMax").value = s.followup_max || 2;
    setDurationFromHours("scheduleFollowupInterval", "scheduleFollowupIntervalUnit", s.followup_interval_hours || 72);

    // Existing attachments are shown as read-only names; re-upload is required
    // to change them since raw file content isn't sent back down from the server.
    if (s.attachment_names && s.attachment_names.length) {
        const list = document.getElementById("scheduleAttachmentsList");
        list.innerHTML = s.attachment_names.map(name => `
            <div class="attachment-item">
                <span class="attachment-name">📄 ${escapeHtml(name)} <em>(existing)</em></span>
            </div>
        `).join("");
    }
}


function utcToLocalInputValue(utcIso, tzName) {
    const date = new Date(utcIso);
    const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: tzName || "UTC",
        year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hour12: false
    }).formatToParts(date);

    const get = type => parts.find(p => p.type === type)?.value;
    return `${get("year")}-${get("month")}-${get("day")}T${get("hour")}:${get("minute")}`;
}


async function saveScheduleForm(asDraft) {
    const recipient = document.getElementById("scheduleRecipient").value.trim();
    const recipientName = document.getElementById("scheduleRecipientName").value.trim();
    const cc = document.getElementById("scheduleCc").value.trim();
    const bcc = document.getElementById("scheduleBcc").value.trim();
    const subject = document.getElementById("scheduleSubject").value.trim();
    const body = document.getElementById("scheduleBody").value.trim();
    const timezone = document.getElementById("scheduleTimezone").value;
    const scheduledAt = document.getElementById("scheduleDateTime").value;
    const recurrenceType = document.getElementById("recurrenceType").value;
    const recurrenceIntervalDays = parseInt(document.getElementById("recurrenceIntervalDays").value, 10) || 1;
    const recurrenceEndDate = document.getElementById("recurrenceEndDate").value;
    const enableFollowup = document.getElementById("scheduleFollowupToggle").checked;
    const followupWaitHours = durationToHours("scheduleFollowupWait", "scheduleFollowupWaitUnit");
    const followupMax = parseInt(document.getElementById("scheduleFollowupMax").value, 10) || 2;
    const followupIntervalHours = durationToHours("scheduleFollowupInterval", "scheduleFollowupIntervalUnit");

    if (!recipient || !EMAIL_REGEX.test(recipient)) {
        toast("Please enter a valid recipient email.", "error");
        return;
    }
    if (!subject || !body) {
        toast("Subject and body are required.", "error");
        return;
    }
    if (!asDraft && !scheduledAt) {
        toast("Please pick a date and time, or save as draft.", "error");
        return;
    }

    const payload = {
        recipient,
        recipient_name: recipientName,
        cc: cc || null,
        bcc: bcc || null,
        subject,
        body,
        timezone,
        scheduled_at: scheduledAt || null,
        recurrence: {
            type: recurrenceType,
            interval_days: recurrenceType === "custom" ? recurrenceIntervalDays : null,
            end_at: recurrenceEndDate ? `${recurrenceEndDate}T23:59:00` : null
        },
        save_as_draft: asDraft,
        enable_followup: enableFollowup,
        followup_wait_hours: followupWaitHours,
        followup_max: followupMax,
        followup_interval_hours: followupIntervalHours
    };

    if (scheduleAttachments.length) {
        payload.attachments = scheduleAttachments.map(att => ({
            filename: att.filename,
            mime_type: att.mime_type,
            content_base64: att.contentBase64
        }));
    }

    const submitBtn = document.getElementById("scheduleSubmitBtn");
    setButtonLoading(submitBtn, true, "Saving...", "🗓 Schedule Email");

    try {
        const url = editingScheduleId ? `/api/schedule/${editingScheduleId}` : "/api/schedule";
        const method = editingScheduleId ? "PUT" : "POST";

        const response = await fetch(url, {
            method,
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to save scheduled email."));
        }

        toast(asDraft ? "Saved as draft." : "Email scheduled!", "success");
        closeScheduleForm();
        loadSchedules(currentScheduleStatusFilter);

    } catch (error) {
        console.error("Save schedule error:", error);
        toast(error.message, "error");
    } finally {
        setButtonLoading(submitBtn, false, "Saving...", "🗓 Schedule Email");
    }
}


/* ---------- Schedule: list ---------- */

async function loadSchedules(status = currentScheduleStatusFilter) {
    currentScheduleStatusFilter = status || "";

    const listEl = document.getElementById("scheduleList");

    try {
        const query = status ? `?status=${encodeURIComponent(status)}` : "";
        const response = await fetch(`/api/schedule${query}`);
        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to load scheduled emails."));
        }

        allSchedulesCache = data.schedules;

        if (currentScheduleView === "list") {
            renderScheduleList(data.schedules);
        } else {
            renderCalendar();
        }

    } catch (error) {
        console.error("Load schedules error:", error);
        if (listEl) listEl.innerHTML = `<p class="error-state">Error: ${escapeHtml(error.message)}</p>`;
    }
}


function renderScheduleList(schedules) {
    const listEl = document.getElementById("scheduleList");

    if (!schedules || schedules.length === 0) {
        listEl.innerHTML = window.emptyEnvelope("No scheduled emails", "Emails you schedule will appear here.");
        return;
    }

    listEl.innerHTML = schedules.map(scheduleCardHtml).join("");
}


function toggleDetails(domId) {
    const el = document.getElementById(domId);
    if (!el) return;
    el.style.display = el.style.display === "none" ? "block" : "none";
}


function scheduleCardHtml(s) {
    const timeLabel = s.scheduled_at_utc
        ? formatScheduleDateTime(s.scheduled_at_utc, s.timezone)
        : "Not scheduled";

    const recurrenceLabel = s.is_recurring
        ? `<span class="recurrence-badge">🔁 ${s.recurrence_type}</span>`
        : "";

    const detailsId = `schedule-details-${s.id}`;

    const actions = [];
    actions.push(`<button class="btn-expand" onclick="toggleDetails('${detailsId}')">View</button>`);
    if (s.status !== "sent" && s.status !== "cancelled") {
        actions.push(`<button class="btn-expand" onclick="openScheduleForm(${s.id})">Edit</button>`);
    }
    if (s.status === "scheduled" || s.status === "draft") {
        actions.push(`<button class="btn-delete" onclick="cancelScheduleItem(${s.id})">Cancel</button>`);
    }
    if (s.status === "failed") {
        actions.push(`<button class="btn-expand" onclick="retryScheduleItem(${s.id})">Retry</button>`);
    }
    actions.push(`<button class="btn-expand" onclick="duplicateScheduleItem(${s.id})">Duplicate</button>`);
    actions.push(`<button class="btn-delete" onclick="deleteScheduleItem(${s.id})">🗑️</button>`);

    return `
        <div class="campaign-card schedule-card">
            <div class="campaign-info">
                <p class="campaign-subject">${escapeHtml(s.subject)} ${recurrenceLabel}</p>
                <p class="campaign-meta">
                    <span class="rp-to"><span class="rp-lbl">To:</span> ${Avatar.html(s.recipient_email, "sm")}${escapeHtml(s.recipient_email)}</span>
                    <span class="status-badge ${s.status}">${s.status.toUpperCase()}</span>
                </p>
                <p class="campaign-date">🕒 ${escapeHtml(timeLabel)} (${escapeHtml(s.timezone)})</p>
                ${s.last_error ? `<p class="email-error">Error: ${escapeHtml(s.last_error)}</p>` : ''}
                <div class="email-content" id="${detailsId}" style="display: none;">
                    ${s.cc ? `<p class="email-content-subject"><strong>CC:</strong> ${escapeHtml(s.cc)}</p>` : ''}
                    ${s.bcc ? `<p class="email-content-subject"><strong>BCC:</strong> ${escapeHtml(s.bcc)}</p>` : ''}
                    ${s.attachment_names && s.attachment_names.length ? `<p class="email-content-subject"><strong>Attachments:</strong> ${escapeHtml(s.attachment_names.join(", "))}</p>` : ''}
                    <pre class="email-content-body">${escapeHtml(s.body || "(empty body)")}</pre>
                </div>
            </div>
            <div class="campaign-actions">${actions.join("")}</div>
        </div>
    `;
}


function formatScheduleDateTime(utcIso, tzName) {
    const date = new Date(utcIso);
    return new Intl.DateTimeFormat("en-US", {
        timeZone: tzName || "UTC",
        dateStyle: "medium",
        timeStyle: "short"
    }).format(date);
}


async function cancelScheduleItem(id) {
    if (!confirm("Cancel this scheduled email?")) return;

    try {
        const response = await fetch(`/api/schedule/${id}/cancel`, { method: "POST" });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to cancel."));

        toast("Schedule cancelled.", "success");
        loadSchedules(currentScheduleStatusFilter);
    } catch (error) {
        console.error("Cancel schedule error:", error);
        toast(error.message, "error");
    }
}


async function retryScheduleItem(id) {
    try {
        const response = await fetch(`/api/schedule/${id}/retry`, { method: "POST" });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to retry."));

        toast(data.schedule.status === "sent" ? "Resent successfully!" : "Retry failed again.", data.schedule.status === "sent" ? "success" : "error");
        loadSchedules(currentScheduleStatusFilter);
    } catch (error) {
        console.error("Retry schedule error:", error);
        toast(error.message, "error");
    }
}


async function duplicateScheduleItem(id) {
    try {
        const response = await fetch(`/api/schedule/${id}/duplicate`, { method: "POST" });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to duplicate."));

        toast("Duplicated as a new draft.", "success");
        loadSchedules(currentScheduleStatusFilter);
    } catch (error) {
        console.error("Duplicate schedule error:", error);
        toast(error.message, "error");
    }
}


async function deleteScheduleItem(id) {
    if (!confirm("Permanently delete this scheduled email?")) return;

    try {
        const response = await fetch(`/api/schedule/${id}`, { method: "DELETE" });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to delete."));

        toast("Deleted.", "success");
        loadSchedules(currentScheduleStatusFilter);
    } catch (error) {
        console.error("Delete schedule error:", error);
        toast(error.message, "error");
    }
}


/* ---------- Schedule: view toggle + calendar ---------- */

function setScheduleView(view) {
    currentScheduleView = view;

    document.getElementById("scheduleViewListBtn").classList.toggle("active", view === "list");
    document.getElementById("scheduleViewCalendarBtn").classList.toggle("active", view === "calendar");
    document.getElementById("scheduleListView").style.display = view === "list" ? "block" : "none";
    document.getElementById("scheduleCalendarView").style.display = view === "calendar" ? "block" : "none";

    if (view === "list") {
        renderScheduleList(allSchedulesCache);
    } else {
        renderCalendar();
    }
}


function shiftCalendarMonth(delta) {
    calendarMonthCursor = new Date(calendarMonthCursor.getFullYear(), calendarMonthCursor.getMonth() + delta, 1);
    renderCalendar();
}


function renderCalendar() {
    const grid = document.getElementById("calendarGrid");
    const label = document.getElementById("calendarMonthLabel");

    const year = calendarMonthCursor.getFullYear();
    const month = calendarMonthCursor.getMonth();

    label.innerText = calendarMonthCursor.toLocaleDateString("en-US", { month: "long", year: "numeric" });

    const firstDay = new Date(year, month, 1);
    const startOffset = firstDay.getDay();
    const daysInMonth = new Date(year, month + 1, 0).getDate();

    const itemsByDate = {};
    allSchedulesCache.forEach(s => {
        if (!s.scheduled_at_utc) return;
        const local = new Date(s.scheduled_at_utc);
        const key = `${local.getFullYear()}-${String(local.getMonth() + 1).padStart(2, "0")}-${String(local.getDate()).padStart(2, "0")}`;
        if (!itemsByDate[key]) itemsByDate[key] = [];
        itemsByDate[key].push(s);
    });

    const dayNames = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
    let html = dayNames.map(d => `<div class="calendar-weekday">${d}</div>`).join("");

    for (let i = 0; i < startOffset; i++) {
        html += `<div class="calendar-cell empty"></div>`;
    }

    for (let day = 1; day <= daysInMonth; day++) {
        const key = `${year}-${String(month + 1).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
        const items = itemsByDate[key] || [];
        const chips = items.slice(0, 3).map(s => `<div class="calendar-chip ${s.status}">${escapeHtml(s.subject)}</div>`).join("");
        const more = items.length > 3 ? `<div class="calendar-more">+${items.length - 3} more</div>` : "";

        html += `
            <div class="calendar-cell" onclick="showCalendarDayDetail('${key}')">
                <div class="calendar-date">${day}</div>
                ${chips}${more}
            </div>
        `;
    }

    grid.innerHTML = html;
    document.getElementById("calendarDayDetail").style.display = "none";
}


function showCalendarDayDetail(dateKey) {
    const items = allSchedulesCache.filter(s => {
        if (!s.scheduled_at_utc) return false;
        const local = new Date(s.scheduled_at_utc);
        const key = `${local.getFullYear()}-${String(local.getMonth() + 1).padStart(2, "0")}-${String(local.getDate()).padStart(2, "0")}`;
        return key === dateKey;
    });

    const detail = document.getElementById("calendarDayDetail");

    if (items.length === 0) {
        detail.style.display = "none";
        return;
    }

    detail.innerHTML = `<h4>${dateKey}</h4>` + items.map(scheduleCardHtml).join("");
    detail.style.display = "block";
}


/* ---------- Follow-ups dashboard ---------- */

let currentFollowupStatusFilter = "";
let editingFollowupId = null;

async function loadFollowups(status = currentFollowupStatusFilter) {
    currentFollowupStatusFilter = status || "";
    const listEl = document.getElementById("followupList");

    try {
        const query = status ? `?status=${encodeURIComponent(status)}` : "";
        const response = await fetch(`/api/followups${query}`);
        const data = await response.json();

        if (!response.ok) {
            throw new Error(extractErrorMessage(data, "Failed to load follow-ups."));
        }

        renderFollowupList(data.followups);

    } catch (error) {
        console.error("Load follow-ups error:", error);
        if (listEl) listEl.innerHTML = `<p class="error-state">Error: ${escapeHtml(error.message)}</p>`;
    }
}


function renderFollowupList(followups) {
    const listEl = document.getElementById("followupList");

    if (!followups || followups.length === 0) {
        listEl.innerHTML = window.emptyEnvelope("No follow-up automations yet", "Enable follow-ups when composing or scheduling an email to see them here.");
        return;
    }

    listEl.innerHTML = followups.map(followupCardHtml).join("");
    followups.filter(f => f.status === "replied").forEach(loadFollowupReply);
}


function followupCardHtml(f) {
    const nextLabel = f.next_action_at
        ? formatScheduleDateTime(f.next_action_at, Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC")
        : null;

    const detailsId = `followup-details-${f.id}`;

    const actions = [];
    actions.push(`<button class="btn-expand" onclick="toggleDetails('${detailsId}')">View</button>`);
    if (f.status === "waiting" || f.status === "due") {
        actions.push(`<button class="btn-expand" onclick="pauseFollowupItem(${f.id})">Pause</button>`);
    }
    if (f.status === "stopped") {
        actions.push(`<button class="btn-expand" onclick="resumeFollowupItem(${f.id})">Resume</button>`);
    }
    if (f.status === "failed") {
        actions.push(`<button class="btn-expand" onclick="retryFollowupItem(${f.id})">Retry</button>`);
    }
    if (f.status !== "cancelled" && f.status !== "replied") {
        actions.push(`<button class="btn-expand" onclick="openFollowupEdit(${f.id})">Edit</button>`);
        actions.push(`<button class="btn-delete" onclick="cancelFollowupItem(${f.id})">Cancel</button>`);
    }
    actions.push(`<button class="btn-delete" onclick="deleteFollowupItem(${f.id})">🗑️</button>`);

    const previousHtml = (f.previous_followup_bodies || []).map((body, i) => `
        <p class="email-content-subject"><strong>Follow-up #${i + 1}:</strong></p>
        <pre class="email-content-body">${escapeHtml(body)}</pre>
    `).join("");

    return `
        <div class="campaign-card schedule-card" id="followup-card-${f.id}">
            <div class="campaign-info">
                <p class="campaign-subject">${escapeHtml(f.original_subject)}</p>
                <p class="campaign-meta">
                    <span class="rp-to"><span class="rp-lbl">To:</span> ${Avatar.html(f.recipient_email, "sm")}${escapeHtml(f.recipient_email)}</span>
                    <span class="status-badge ${f.status}">${f.status.toUpperCase()}</span>
                    ${Ticks.html(f.tracking, { label: true })}
                </p>
                <p class="campaign-date">
                    Follow-up ${f.follow_ups_sent}/${f.max_follow_ups}
                    ${nextLabel && (f.status === "waiting" || f.status === "due") ? ` · Next: ${escapeHtml(nextLabel)}` : ""}
                </p>
                ${f.last_error ? `<p class="email-error">Error: ${escapeHtml(f.last_error)}</p>` : ''}
                ${f.status === "replied" ? `<div class="fu-reply" id="fu-reply-${f.id}"><span class="fu-reply-label">↩ Reply received — follow-ups stopped</span><p class="fu-reply-body muted">Loading reply…</p></div>` : ""}
                <div class="email-content" id="${detailsId}" style="display: none;">
                    <p class="email-content-subject"><strong>Original email:</strong></p>
                    <pre class="email-content-body">${escapeHtml(f.original_body || "(empty body)")}</pre>
                    ${previousHtml}
                </div>
            </div>
            <div class="campaign-actions">${actions.join("")}</div>
        </div>
    `;
}


async function loadFollowupReply(f) {
    const box = document.getElementById(`fu-reply-${f.id}`);
    if (!box) return;
    const body = box.querySelector(".fu-reply-body");
    try {
        const response = await fetch(`/api/followups/${f.id}/reply`);
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Could not load the reply."));
        if (!data.replies.length) {
            body.textContent = "No reply message found in the conversation (it may have been deleted).";
            return;
        }
        box.innerHTML = '<span class="fu-reply-label">↩ Reply received — follow-ups stopped</span>' + data.replies.map(m => `
            <div class="fu-reply-msg">
                <div class="fu-reply-head">${Avatar.html(m.from, "sm")}<strong>${escapeHtml(m.from.replace(/<.*>/, "").replace(/"/g, "").trim() || m.from)}</strong>
                    <span>${escapeHtml(new Date(m.date).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }))}</span></div>
                <pre class="email-content-body">${escapeHtml(m.body || "(empty message)")}</pre>
                ${m.attachments.length ? `<p class="muted">📎 ${m.attachments.map(escapeHtml).join(", ")}</p>` : ""}
            </div>`).join("");
    } catch (error) {
        body.textContent = error.message;
        body.classList.add("error-state");
    }
}


async function pauseFollowupItem(id) {
    try {
        const response = await fetch(`/api/followups/${id}/pause`, { method: "POST" });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to pause."));
        toast("Follow-up paused.", "success");
        loadFollowups(currentFollowupStatusFilter);
    } catch (error) {
        console.error("Pause follow-up error:", error);
        toast(error.message, "error");
    }
}


async function resumeFollowupItem(id) {
    try {
        const response = await fetch(`/api/followups/${id}/resume`, { method: "POST" });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to resume."));
        toast("Follow-up resumed.", "success");
        loadFollowups(currentFollowupStatusFilter);
    } catch (error) {
        console.error("Resume follow-up error:", error);
        toast(error.message, "error");
    }
}


async function retryFollowupItem(id) {
    try {
        const response = await fetch(`/api/followups/${id}/retry`, { method: "POST" });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to retry."));
        toast("Retry attempted.", "success");
        loadFollowups(currentFollowupStatusFilter);
    } catch (error) {
        console.error("Retry follow-up error:", error);
        toast(error.message, "error");
    }
}


async function cancelFollowupItem(id) {
    if (!confirm("Cancel this follow-up automation?")) return;

    try {
        const response = await fetch(`/api/followups/${id}/cancel`, { method: "POST" });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to cancel."));
        toast("Follow-up cancelled.", "success");
        loadFollowups(currentFollowupStatusFilter);
    } catch (error) {
        console.error("Cancel follow-up error:", error);
        toast(error.message, "error");
    }
}


async function deleteFollowupItem(id) {
    if (!confirm("Permanently delete this follow-up automation?")) return;

    try {
        const response = await fetch(`/api/followups/${id}`, { method: "DELETE" });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to delete."));
        toast("Deleted.", "success");
        loadFollowups(currentFollowupStatusFilter);
    } catch (error) {
        console.error("Delete follow-up error:", error);
        toast(error.message, "error");
    }
}


async function openFollowupEdit(id) {
    try {
        const response = await fetch(`/api/followups/${id}`);
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to load follow-up."));

        const f = data.followup;
        editingFollowupId = f.id;
        setDurationFromHours("followupEditWait", "followupEditWaitUnit", f.wait_hours);
        document.getElementById("followupEditMax").value = f.max_follow_ups;
        setDurationFromHours("followupEditInterval", "followupEditIntervalUnit", f.interval_hours);
        document.getElementById("followupEditOverlay").style.display = "flex";

    } catch (error) {
        console.error("Open follow-up edit error:", error);
        toast(error.message, "error");
    }
}


function closeFollowupEdit() {
    editingFollowupId = null;
    document.getElementById("followupEditOverlay").style.display = "none";
}


async function saveFollowupEdit() {
    if (!editingFollowupId) return;

    const waitHours = durationToHours("followupEditWait", "followupEditWaitUnit");
    const maxFollowUps = parseInt(document.getElementById("followupEditMax").value, 10);
    const intervalHours = durationToHours("followupEditInterval", "followupEditIntervalUnit");

    const button = document.getElementById("followupEditSaveBtn");
    setButtonLoading(button, true, "Saving...", "Save Changes");

    try {
        const response = await fetch(`/api/followups/${editingFollowupId}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                wait_hours: waitHours,
                max_follow_ups: maxFollowUps,
                interval_hours: intervalHours
            })
        });

        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Failed to save changes."));

        toast("Follow-up updated.", "success");
        closeFollowupEdit();
        loadFollowups(currentFollowupStatusFilter);

    } catch (error) {
        console.error("Save follow-up edit error:", error);
        toast(error.message, "error");
    } finally {
        setButtonLoading(button, false, "Saving...", "Save Changes");
    }
}



/* ---------- Auto refresh (silent polling) ---------- */

const AUTO_REFRESH_MS = 7000;
const MAIL_REFRESH_MS = 30000;      // Inbox / Sent / Reply Assistant
let lastMailRefresh = 0;
let autoRefreshTimer = null;
let autoRefreshBusy = false;
const autoRefreshSigs = {};

function isOverlayOpen() {
    if (document.getElementById("attViewOverlay")) return true;
    return ["scheduleFormOverlay", "followupEditOverlay"].some(id => {
        const el = document.getElementById(id);
        return el && el.style.display !== "none";
    });
}

function openDetailIds(container) {
    if (!container) return [];
    return Array.from(container.querySelectorAll('[id^="details-"], [id^="content-"], [id^="schedule-details-"], [id^="followup-details-"]'))
        .filter(el => el.style.display === "block")
        .map(el => el.id);
}

function restoreDetailIds(ids) {
    ids.forEach(id => {
        const el = document.getElementById(id);
        if (el) el.style.display = "block";
    });
}

async function silentJson(url) {
    const response = await fetch(url, { cache: "no-store" });
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
}

// Re-render only when data changed; keep expanded rows open.
function applyIfChanged(key, data, container, render) {
    const sig = JSON.stringify(data);
    if (autoRefreshSigs[key] === sig) return false;
    autoRefreshSigs[key] = sig;
    const open = openDetailIds(container);
    render();
    restoreDetailIds(open);
    return true;
}

async function refreshHistorySilently() {
    const list = document.getElementById("campaignsList");
    const data = await silentJson("/api/email/campaigns");
    const campaigns = data.campaigns || [];
    const openCampaignIds = campaigns
        .filter(c => {
            const el = document.getElementById(`details-${c.id}`);
            return el && el.style.display === "block";
        }).map(c => c.id);

    const openContent = openDetailIds(list).filter(id => id.startsWith("content-"));
    const listChanged = applyIfChanged("campaigns", campaigns, list, () => {
        if (campaigns.length === 0) {
            list.innerHTML = window.emptyEnvelope("No campaigns yet", "Emails you send will appear here.");
        } else {
            renderCampaignList(campaigns);
        }
    });
    if (listChanged) {
        // list re-render reset the per-campaign email boxes
        Object.keys(autoRefreshSigs).forEach(k => { if (k.startsWith("campaign-")) delete autoRefreshSigs[k]; });
    }

    for (const id of openCampaignIds) {
        const details = await silentJson(`/api/email/campaigns/${id}`);
        const emails = (details.campaign && details.campaign.emails) || [];
        const box = document.getElementById(`emails-${id}`);
        if (!box) continue;
        applyIfChanged(`campaign-${id}`, emails, box, () => {
            if (emails.length === 0) box.innerHTML = "<p>No emails in this campaign.</p>";
            else renderCampaignEmails(id, emails);
        });
    }
    restoreDetailIds(openContent);
}

async function refreshSchedulesSilently() {
    const query = currentScheduleStatusFilter ? `?status=${encodeURIComponent(currentScheduleStatusFilter)}` : "";
    const data = await silentJson(`/api/schedule${query}`);
    const listEl = document.getElementById("scheduleList");
    applyIfChanged("schedules:" + currentScheduleStatusFilter, data.schedules, listEl, () => {
        allSchedulesCache = data.schedules;
        if (currentScheduleView === "list") renderScheduleList(data.schedules);
        else renderCalendar();
    });
}

async function refreshFollowupsSilently() {
    const query = currentFollowupStatusFilter ? `?status=${encodeURIComponent(currentFollowupStatusFilter)}` : "";
    const data = await silentJson(`/api/followups${query}`);
    const listEl = document.getElementById("followupList");
    applyIfChanged("followups:" + currentFollowupStatusFilter, data.followups, listEl, () => {
        renderFollowupList(data.followups);
    });
}

async function autoRefreshTick() {
    if (autoRefreshBusy || document.hidden || isOverlayOpen()) return;
    autoRefreshBusy = true;
    try {
        const active = (id) => document.getElementById(id)?.classList.contains("active");
        if (active(SCREEN_IDS.history)) await refreshHistorySilently();
        else if (active(SCREEN_IDS.schedule)) await refreshSchedulesSilently();
        else if (active(SCREEN_IDS.followups)) await refreshFollowupsSilently();
        else if (Date.now() - lastMailRefresh >= MAIL_REFRESH_MS) {
            // Mailbox screens hit the Gmail API, so they refresh less often than the local lists.
            if (active(SCREEN_IDS.inbox) && window.refreshInbox) { lastMailRefresh = Date.now(); await window.refreshInbox(); }
            else if (active(SCREEN_IDS.sent) && window.refreshSent) { lastMailRefresh = Date.now(); await window.refreshSent(); }
            else if (active(SCREEN_IDS.replies) && window.loadReplyInbox) { lastMailRefresh = Date.now(); await window.loadReplyInbox({ quiet: true }); }
        }
    } catch (e) {
        // silent; next tick retries
    } finally {
        autoRefreshBusy = false;
    }
}

function startAutoRefresh() {
    if (autoRefreshTimer) return;
    autoRefreshTimer = setInterval(autoRefreshTick, AUTO_REFRESH_MS);
}


/* ---------- Wiring ---------- */

document.addEventListener("DOMContentLoaded", () => {

    refreshSenderStatus().then(handleAuthRedirect).then(() => {
        // Stay on the page the user was on after a refresh (tab is kept in the URL hash).
        const t = tabFromHash();
        if (t && t !== "home") switchTab(t, true);
    });
    startAutoRefresh();
    updateContextCounter();
    updatePreviewEmptyState();

    document.getElementById("recipient").addEventListener("blur", validateRecipientField);
    document.getElementById("recipient").addEventListener("input", clearRecipientError);
    document.getElementById("context").addEventListener("input", updateContextCounter);

    // Attach nav button listeners
    document.querySelectorAll(".nav-btn").forEach(btn => {
        btn.addEventListener("click", (e) => {
            e.preventDefault();
            e.stopPropagation();
            switchTab(btn.dataset.tab);
        });
    });

    populateTimezoneSelect();

    const scheduleTabsContainer = document.getElementById("scheduleStatusTabs");
    if (scheduleTabsContainer) {
        scheduleTabsContainer.querySelectorAll(".status-tab-btn").forEach(btn => {
            btn.addEventListener("click", () => {
                scheduleTabsContainer.querySelectorAll(".status-tab-btn").forEach(b => b.classList.remove("active"));
                btn.classList.add("active");
                loadSchedules(btn.dataset.status || null);
            });
        });
    }

    const followupTabsContainer = document.getElementById("followupStatusTabs");
    if (followupTabsContainer) {
        followupTabsContainer.querySelectorAll(".status-tab-btn").forEach(btn => {
            btn.addEventListener("click", () => {
                followupTabsContainer.querySelectorAll(".status-tab-btn").forEach(b => b.classList.remove("active"));
                btn.classList.add("active");
                loadFollowups(btn.dataset.status || null);
            });
        });
    }
});


/* ---------- Browser Back / Forward ---------- */

const VALID_TABS = ["home", "assistant", "compose", "bulk", "history", "schedule", "followups", "templates", "inbox", "inboxanalysis", "sent", "replies", "analytics"];
function tabFromHash() {
    const t = (window.location.hash || "").replace(/^#/, "");
    return VALID_TABS.includes(t) ? t : null;
}
window.history.replaceState({ tab: tabFromHash() || "home" }, "", window.location.href);
window.addEventListener("popstate", (event) => {
    const tab = (event.state && event.state.tab) || tabFromHash() || "home";
    switchTab(tab, true);
});

/* Account: click the profile to open/close its menu (Disconnect Gmail, Sign out); click elsewhere or pick an action to close it */
document.addEventListener("click", (e) => {
    const st = document.getElementById("senderStatus");
    if (!st) return;
    if (e.target.closest("#acctMenu")) { if (e.target.closest(".connect-btn")) st.classList.remove("open"); return; }
    if (e.target.closest("#senderStatus")) { st.classList.toggle("open"); return; }
    st.classList.remove("open");
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.getElementById("senderStatus")?.classList.remove("open"); });

/* Fill static empty placeholders in the markup with the envelope illustration */
document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".env-static").forEach(el => {
        el.outerHTML = window.emptyEnvelope(el.dataset.title, el.dataset.desc);
    });
});


/* ---------- AI subject suggestion (review + edit before use) ---------- */

async function generateSubject() {
    const btn = document.getElementById("subjectAiBtn");
    const input = document.getElementById("subject");
    const typedSubject = input.value.trim();
    const context = document.getElementById("context").value.trim() || typedSubject;   // a rough subject works as a hint
    const body = document.getElementById("emailPreview").value.trim();
    const recipientName = document.getElementById("recipientName").value.trim();

    if (!context && !body) {
        toast("Type a rough subject or some context first, then ask for a subject.", "error");
        document.getElementById("context").focus();
        return;
    }

    const idle = btn.textContent;
    btn.disabled = true;
    btn.classList.add("busy");
    btn.textContent = "Thinking…";

    try {
        const response = await fetch("/api/email/suggest-subject", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ context, body, recipient_name: recipientName })
        });
        const data = await response.json();
        if (!response.ok) throw new Error(extractErrorMessage(data, "Could not generate a subject."));

        input.value = data.subject;
        input.classList.remove("subject-flash");
        void input.offsetWidth;                    // restart the highlight animation
        input.classList.add("subject-flash");
        input.focus();
        input.select();                            // ready to edit or replace
        toast("Subject suggested. Edit it if you like.", "success");
    } catch (error) {
        toast(error.message || "Could not generate a subject.", "error");
    } finally {
        btn.disabled = false;
        btn.classList.remove("busy");
        btn.textContent = idle;
    }
}
window.generateSubject = generateSubject;


/* ✉ Generate body: writes the email body from the subject (context optional) */
async function generateBodyFromSubject() {
    const btn = document.getElementById("subjectAiBtn");
    if (!document.getElementById("subject").value.trim()) {
        toast("Type a subject first, then I'll write the email body from it.", "error");
        document.getElementById("subject").focus();
        return;
    }
    const idle = btn.textContent;
    btn.disabled = true;
    btn.classList.add("busy");
    btn.textContent = "Writing…";
    try {
        await generateEmail();
    } finally {
        btn.disabled = false;
        btn.classList.remove("busy");
        btn.textContent = idle;
    }
}
window.generateBodyFromSubject = generateBodyFromSubject;
