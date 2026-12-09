"""Signed, HttpOnly session cookie + ASGI middleware.

The cookie carries the AutoMail account's email, its session version and an
expiry, HMAC-signed. It is not a bearer of Gmail credentials: those stay
encrypted in the database. On every request the middleware re-checks the
account server-side (exists, verified, not suspended, same session version),
so a password reset or "sign out everywhere" ends all sessions immediately.
"""
import base64
import hashlib
import hmac
import json
import os
import time
from typing import Optional

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from backend.config import IS_PRODUCTION, SESSION_SECRET, SESSION_TTL_SECONDS
from backend.user_context import set_current_user, reset_current_user

COOKIE = "automail_session"
NONCE_COOKIE = "automail_oauth"

# Paths that never require a signed-in user. Everything else under /api/ does.
# Admin routes have their own authentication (backend/admin/security.py).
PUBLIC_API_PREFIXES = (
    "/api/auth/login",
    "/api/auth/callback",
    "/api/auth/status",
    "/api/auth/logout",
    "/api/auth/register",
    "/api/auth/login-password",
    "/api/auth/verify-email",
    "/api/auth/resend-verification",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
    "/api/auth/google",
    "/api/admin",
)


def _key() -> bytes:
    return hashlib.sha256(("automail-session:" + SESSION_SECRET).encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_session(email: str, version: int = 1, now: Optional[float] = None) -> str:
    payload = json.dumps({"e": email.strip().lower(), "s": int(version),
                          "x": int((now or time.time()) + SESSION_TTL_SECONDS)},
                         separators=(",", ":")).encode()
    sig = hmac.new(_key(), payload, hashlib.sha256).digest()
    return f"{_b64(payload)}.{_b64(sig)}"


def read_session(token: Optional[str], now: Optional[float] = None):
    """Returns (email, version) for a valid, unexpired, untampered token, else None."""
    if not token or token.count(".") != 1:
        return None
    try:
        raw_payload, raw_sig = token.split(".")
        payload = _unb64(raw_payload)
        if not hmac.compare_digest(hmac.new(_key(), payload, hashlib.sha256).digest(), _unb64(raw_sig)):
            return None
        data = json.loads(payload)
        if int(data["x"]) < (now or time.time()):
            return None
        email = str(data["e"])
        return (email, int(data["s"])) if "@" in email else None
    except Exception:
        return None


def _cookie_from_scope(scope) -> Optional[str]:
    for name, value in scope.get("headers", []):
        if name == b"cookie":
            for part in value.decode("latin-1").split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE:
                    return v
    return None


def set_session_cookie(response, request, email: str, version: int = 1) -> None:
    response.set_cookie(
        COOKIE, make_session(email, version), max_age=SESSION_TTL_SECONDS, httponly=True,
        samesite="lax", secure=IS_PRODUCTION or request.url.scheme == "https", path="/",
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(COOKIE, path="/")


def new_nonce() -> str:
    return _b64(os.urandom(18))


def _valid_account_email(email: str, version: int) -> Optional[str]:
    from backend.account_auth import account_for_session
    from backend.database import SessionLocal

    db = SessionLocal()
    try:
        user = account_for_session(db, email, version)
        return user.email if user else None
    finally:
        db.close()


class SessionMiddleware:
    """Pure ASGI (not BaseHTTPMiddleware) so the ContextVar set here is the one
    the route code, including threadpool-run sync routes, sees."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        path = scope.get("path", "")
        email = None
        session = read_session(_cookie_from_scope(scope))
        if session and path.startswith("/api/"):
            email = await run_in_threadpool(_valid_account_email, *session)

        if (not email and path.startswith("/api/")
                and not path.startswith(PUBLIC_API_PREFIXES)):
            response = JSONResponse({"detail": "Not signed in. Please sign in to AutoMail.",
                                     "code": "not_authenticated"}, status_code=401)
            return await response(scope, receive, send)

        token = set_current_user(email)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_current_user(token)
