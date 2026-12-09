/* AutoMail account UI: sign in, create account, password reset, Google
 * sign-in, sign out and account deletion. Gmail *sending* authorization is a
 * separate step (continueWithGoogle in app.js -> /api/auth/login). */

function _authMsg(text, ok) {
    const err = document.getElementById("authError");
    const good = document.getElementById("authOk");
    err.style.display = "none"; good.style.display = "none";
    if (!text) return;
    const el = ok ? good : err;
    el.innerText = text;
    el.style.display = "block";
}

async function _post(url, body, method) {
    const response = await fetch(url, {
        method: method || "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {})
    });
    let data = {};
    try { data = await response.json(); } catch (e) { /* non-JSON error page */ }
    return { ok: response.ok, status: response.status, data };
}

function signInWithGoogle() {
    const btn = document.getElementById("googleSignInBtn");
    btn.disabled = true;
    btn.innerText = "Redirecting to Google...";
    window.location.href = "/api/auth/google/login?gmail=1";   // one consent: sign in + allow sending
}

async function signOut() {
    await _post("/api/auth/logout");
    window.location.href = "/";
}

async function deleteMyData() {
    const status = window.__authStatus || {};
    if (!confirm("Permanently delete your AutoMail account and ALL its data (emails, campaigns, schedules, follow-ups, templates) and disconnect Gmail? This cannot be undone.")) {
        return;
    }
    let password;
    if (status.account && status.account.has_password) {
        password = window.prompt("Enter your AutoMail password to confirm:");
        if (password === null) return;
    }
    const r = await _post("/api/auth/account", { password }, "DELETE");
    if (r.ok) {
        toast("Your account and data were deleted.", "success");
        setTimeout(() => { window.location.href = "/"; }, 1200);
    } else {
        toast(r.data.detail || "Failed to delete your account.", "error");
    }
}
