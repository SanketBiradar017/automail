/* Multi-user session handling + send-only mode.
 *
 * - A 401 `not_authenticated` from any /api call (session expired, signed out
 *   elsewhere) brings the sign-in screen back instead of a vague error.
 * - A 403 `read_scope_required` explains that the feature needs Gmail read
 *   access, which the user did not grant.
 * - In send-only mode (can_read === false) the features that need
 *   gmail.readonly are hidden: Inbox, Sent, Reply Assistant, follow-ups.
 */
(function () {
    const nativeFetch = window.fetch.bind(window);

    window.fetch = async function (...args) {
        const response = await nativeFetch(...args);
        try {
            const url = typeof args[0] === "string" ? args[0] : (args[0] && args[0].url) || "";
            if ((response.status === 401 || response.status === 403) && url.indexOf("/api/") !== -1
                    && url.indexOf("/api/admin") === -1 && url.indexOf("/api/auth/") === -1) {
                const body = await response.clone().json().catch(() => null);
                if (body && body.code === "not_authenticated" && window.showAuthGate) {
                    window.showAuthGate(true, "Your session ended. Please sign in again.", "account");
                } else if (response.status === 401 && body && /gmail account|reconnect/i.test(String(body.detail))
                           && window.refreshSenderStatus) {
                    window.refreshSenderStatus();   // Gmail connection lost: shows the "Connect Gmail" step
                } else if (body && body.code === "read_scope_required" && window.toast) {
                    window.toast(body.detail, "error", 7000);
                }
            }
        } catch (e) { /* never break the caller */ }
        return response;
    };

    const READ_ONLY_TABS = ["inbox", "inboxanalysis", "sent", "replies"];

    window.applyReadMode = function (status) {
        const sendOnly = !!status && status.connected && !status.can_read;

        READ_ONLY_TABS.forEach(tab => {
            const btn = document.querySelector('.nav-btn[data-tab="' + tab + '"]');
            if (btn) btn.style.display = sendOnly ? "none" : "";
        });

        ["composeFollowupToggle", "scheduleFollowupToggle"].forEach(id => {
            const box = document.getElementById(id);
            if (!box) return;
            box.disabled = sendOnly;
            if (sendOnly) {
                box.checked = false;
                box.title = "Follow-ups need Gmail read access to detect replies.";
                if (typeof toggleFollowupFields === "function") {
                    toggleFollowupFields(id.indexOf("compose") === 0 ? "compose" : "schedule");
                }
            } else {
                box.removeAttribute("title");
            }
        });

        let note = document.getElementById("sendOnlyNote");
        if (sendOnly) {
            if (!note) {
                note = document.createElement("div");
                note.id = "sendOnlyNote";
                note.className = "send-only-note";
                const header = document.querySelector("header");
                header.parentNode.insertBefore(note, header.nextSibling);
            }
            note.innerHTML = "Send-only mode: you can write, send and schedule emails. Inbox, Sent, " +
                "Reply Assistant, follow-ups and reply/bounce tracking are off because Gmail read access " +
                "was not granted." + (status.read_available
                    ? ' <a href="/api/auth/login">Reconnect to enable them</a>' : "");
            note.style.display = "";
            const active = document.querySelector(".nav-btn.active");
            if (active && READ_ONLY_TABS.indexOf(active.dataset.tab) !== -1 && window.switchTab) {
                window.switchTab("home");
            }
        } else if (note) {
            note.style.display = "none";
        }
    };
})();
