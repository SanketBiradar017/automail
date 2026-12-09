"""Session state and the *Gmail sending connection*.

Who you are (AutoMail account: password or Google sign-in) lives in
account_routes.py. Here: report the session, connect/disconnect the Gmail used
for sending, sign out, and delete the account. Connecting Gmail never changes
who is signed in.
"""
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from backend import account_auth, avatar_service, sessions
from backend.config import OAUTH_REDIRECT_URI, ENABLE_GMAIL_READ
from backend.database import SessionLocal
from backend.gmail_auth import (
    logger,
    build_authorization_url,
    complete_gmail_connection,
    disconnect_account,
    get_sender_status,
    get_account_profile,
    refresh_account_profile,
    GmailVerificationError
)
from backend.models import UserAccount
from backend.user_context import current_user


CONTACTS_SCOPE = "https://www.googleapis.com/auth/contacts.readonly"
OTHER_CONTACTS_SCOPE = "https://www.googleapis.com/auth/contacts.other.readonly"

router = APIRouter(
    prefix="/api/auth",
    tags=["Auth"]
)


def _account() -> Optional[UserAccount]:
    user = current_user()
    if not user:
        return None
    db = SessionLocal()
    try:
        row = db.query(UserAccount).filter(UserAccount.email == user).first()
        if row:
            db.expunge(row)
        return row
    finally:
        db.close()


@router.get("/status")
def auth_status():
    account = _account()

    if not account:
        return {"authenticated": False, "connected": False, "email": None, "name": None,
                "has_picture": False, "sender_photos": False, "can_read": False,
                "read_available": ENABLE_GMAIL_READ}

    connected, email = get_sender_status()

    profile = None
    if connected:
        profile = get_account_profile() or {}
        if not profile.get("picture"):
            try:  # one-off backfill for accounts connected before avatars existed
                profile = refresh_account_profile() or profile
            except Exception:
                pass

    scopes = (profile or {}).get("scopes") or set()

    return {
        "authenticated": True,
        "account": {
            "email": account.email,
            "name": account.name,
            "has_password": bool(account.password_hash),
            "google_linked": bool(account.google_sub),
        },
        # Gmail sending connection (separate from the account above)
        "connected": connected,
        "email": email,
        "name": (profile or {}).get("name"),
        "has_picture": bool((profile or {}).get("picture")),
        "sender_photos": bool(scopes & {CONTACTS_SCOPE, OTHER_CONTACTS_SCOPE}),
        # False = send-only mode: Inbox, Sent, Reply Assistant, follow-ups and
        # reply/bounce tracking are unavailable until gmail.readonly is granted.
        "can_read": bool((profile or {}).get("can_read")),
        "read_available": ENABLE_GMAIL_READ
    }


@router.get("/login")
def login(request: Request):
    """Connects a Gmail account for sending: redirects to Google's consent
    screen. Requires an AutoMail session; the connection is bound to it."""

    user = current_user()
    if not user:
        return RedirectResponse("/?" + urlencode({"auth": "error", "msg": "Sign in to AutoMail first."}))

    redirect_uri = OAUTH_REDIRECT_URI or str(request.url_for("auth_callback"))

    try:
        url, state = build_authorization_url(redirect_uri, with_state=True, purpose="gmail", user=user)

    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    # Bind this attempt to this browser (CSRF protection): the callback is only
    # accepted from the browser that started it.
    response = RedirectResponse(url)
    response.set_cookie(sessions.NONCE_COOKIE, state, max_age=600, httponly=True, samesite="lax",
                        secure=sessions.IS_PRODUCTION or request.url.scheme == "https", path="/api/auth")
    return response


@router.get("/callback", name="auth_callback")
def callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None
):

    logger.info(
        "Gmail connect callback hit: error=%s has_code=%s has_state=%s",
        error, bool(code), bool(state)
    )

    if error or not code or not state:
        message = "Gmail connection was cancelled." if error == "access_denied" else (
            f"Gmail connection failed: {error or 'missing code'}"
        )
        return RedirectResponse("/?" + urlencode({"auth": "error", "msg": message}))

    if not state or request.cookies.get(sessions.NONCE_COOKIE) != state:
        logger.warning("Gmail connect rejected: state/browser mismatch")
        return RedirectResponse("/?" + urlencode({"auth": "error",
                                                  "msg": "Sign-in session expired or invalid. Please try again."}))

    try:
        email = complete_gmail_connection(code, state)

    except GmailVerificationError as exc:
        logger.warning("Gmail connect rejected: %s", exc)
        return RedirectResponse("/?" + urlencode({"auth": "error", "msg": str(exc)}))

    except Exception as exc:
        logger.exception("Gmail connect failed")
        return RedirectResponse(
            "/?" + urlencode({"auth": "error", "msg": f"Gmail authorization failed: {exc}"})
        )

    response = RedirectResponse("/?" + urlencode({"auth": "success", "email": email}))
    response.delete_cookie(sessions.NONCE_COOKIE, path="/api/auth")
    return response


@router.post("/gmail/disconnect")
def gmail_disconnect():
    """Revokes this account's Gmail access at Google and deletes its stored
    tokens. The AutoMail account, its data and its session are unaffected; the
    user can connect the same or another Gmail again at any time."""

    removed = disconnect_account()
    avatar_service.clear_cache()

    return {
        "success": True,
        "message": "Gmail disconnected" if removed else "No Gmail account was connected"
    }


@router.post("/logout")
def logout():
    """Signs out of AutoMail on this browser. The Gmail connection stays, so
    scheduled emails and follow-ups keep running for this customer."""
    response = JSONResponse({"success": True, "message": "Signed out"})
    sessions.clear_session_cookie(response)
    return response


@router.post("/logout-all")
def logout_all():
    """Ends every session of this account (all browsers/devices)."""
    user = current_user()
    if not user:
        raise HTTPException(status_code=401, detail="Not signed in.")
    db = SessionLocal()
    try:
        row = db.query(UserAccount).filter(UserAccount.email == user).first()
        if row:
            account_auth.end_all_sessions(db, row)
    finally:
        db.close()
    response = JSONResponse({"success": True, "message": "Signed out everywhere"})
    sessions.clear_session_cookie(response)
    return response


class DeleteAccountIn(BaseModel):
    password: Optional[str] = Field(None, max_length=200)


@router.delete("/account")
def delete_account(body: Optional[DeleteAccountIn] = None):
    """Erases the account and everything stored for it, then signs out.
    Password accounts must confirm with their password."""
    from backend.account_service import delete_current_account_data

    account = _account()
    if not account:
        raise HTTPException(status_code=401, detail="Not signed in.")
    if account.password_hash and not account_auth.verify_password((body.password if body else "") or "",
                                                                  account.password_hash):
        return JSONResponse({"detail": "Enter your password to confirm deleting your account.",
                             "code": "password_required"}, status_code=403)

    counts = delete_current_account_data()

    avatar_service.clear_cache()
    response = JSONResponse({"success": True, "deleted": counts})
    sessions.clear_session_cookie(response)
    return response
