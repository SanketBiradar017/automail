"""AutoMail account authentication endpoints (separate from Gmail sending
authorization, which lives in auth_routes.py)."""
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from backend import account_auth, config, sessions
from backend.config import GOOGLE_SIGNIN_REDIRECT_URI
from backend.database import SessionLocal
from backend.gmail_auth import (
    GmailVerificationError, build_authorization_url, complete_google_signin, connect_gmail_after_signin, logger,
)
from backend.mailer import MailNotConfiguredError

router = APIRouter(prefix="/api/auth", tags=["Account"])

GENERIC_REGISTER = ("If this email can be registered, we sent a verification link to it. "
                    "Open it to activate your account.")


class RegisterIn(BaseModel):
    email: str = Field(..., max_length=254)
    password: str = Field(..., max_length=200)
    name: Optional[str] = Field(None, max_length=120)


class LoginIn(BaseModel):
    email: str = Field(..., max_length=254)
    password: str = Field(..., max_length=200)


class EmailIn(BaseModel):
    email: str = Field(..., max_length=254)


class ResetIn(BaseModel):
    token: str = Field(..., max_length=200)
    password: str = Field(..., max_length=200)


def _require_password_auth():
    """Email+password sign-in is disabled unless ENABLE_PASSWORD_AUTH=true."""
    if not config.ENABLE_PASSWORD_AUTH:
        raise HTTPException(status_code=404, detail="Not found")


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _error(exc: account_auth.AuthError) -> JSONResponse:
    return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=exc.status)


def _mail_unavailable() -> JSONResponse:
    return JSONResponse({"detail": "Account email is temporarily unavailable. Please try again later.",
                         "code": "mail_unavailable"}, status_code=503)


def _identity(user) -> tuple:
    """(email, session_version) read while the DB session is still open."""
    return user.email, user.session_version or 1


def _signed_in(response, request, identity) -> None:
    sessions.set_session_cookie(response, request, *identity)


@router.post("/register", dependencies=[Depends(_require_password_auth)])
def register(body: RegisterIn):
    db = SessionLocal()
    try:
        account_auth.register(db, body.email, body.password, body.name)
    except account_auth.AuthError as exc:
        return _error(exc)
    except MailNotConfiguredError:
        return _mail_unavailable()
    finally:
        db.close()
    return {"success": True, "message": GENERIC_REGISTER}


@router.post("/resend-verification", dependencies=[Depends(_require_password_auth)])
def resend_verification(body: EmailIn, request: Request):
    db = SessionLocal()
    try:
        account_auth.limiter.check(f"resend:{_ip(request)}", 10, account_auth._window())
        account_auth.limiter.fail(f"resend:{_ip(request)}", account_auth._window())
        account_auth.resend_verification(db, body.email)
    except account_auth.AuthError as exc:
        return _error(exc)
    except MailNotConfiguredError:
        return _mail_unavailable()
    finally:
        db.close()
    return {"success": True, "message": GENERIC_REGISTER}


@router.get("/verify-email", dependencies=[Depends(_require_password_auth)])
def verify_email(request: Request, token: str = ""):
    db = SessionLocal()
    try:
        who = _identity(account_auth.verify_email(db, token))
    except account_auth.AuthError as exc:
        return RedirectResponse("/?" + urlencode({"auth": "error", "msg": str(exc)}))
    finally:
        db.close()
    response = RedirectResponse("/?" + urlencode({"auth": "verified"}))
    _signed_in(response, request, who)        # the link proves control of the mailbox
    return response


@router.post("/login-password", dependencies=[Depends(_require_password_auth)])
def login_password(body: LoginIn, request: Request):
    db = SessionLocal()
    try:
        user = account_auth.authenticate(db, body.email, body.password, _ip(request))
        response = JSONResponse({"success": True, "email": user.email})
        _signed_in(response, request, _identity(user))
        return response
    except account_auth.AuthError as exc:
        return _error(exc)
    finally:
        db.close()


@router.post("/forgot-password", dependencies=[Depends(_require_password_auth)])
def forgot_password(body: EmailIn, request: Request):
    db = SessionLocal()
    try:
        account_auth.forgot_password(db, body.email, _ip(request))
    except account_auth.AuthError as exc:
        return _error(exc)
    except MailNotConfiguredError:
        return _mail_unavailable()
    finally:
        db.close()
    return {"success": True, "message": "If an account exists for that email, we sent a password reset link."}


@router.post("/reset-password", dependencies=[Depends(_require_password_auth)])
def reset_password(body: ResetIn, request: Request):
    db = SessionLocal()
    try:
        user = account_auth.reset_password(db, body.token, body.password)
        response = JSONResponse({"success": True, "message": "Password updated. You are signed in."})
        _signed_in(response, request, _identity(user))     # new session version: all older sessions are dead
        return response
    except account_auth.AuthError as exc:
        return _error(exc)
    finally:
        db.close()


# ----------------------------------------------------- Google sign-in (optional)

@router.get("/google/login")
def google_login(request: Request, gmail: int = 0):
    """Starts "Continue with Google".

    gmail=0 (default): identity only (openid/email/profile), no Gmail access.
    gmail=1: ONE consent screen that signs the user in AND authorizes Gmail
    sending, so a new customer is ready to send after a single click."""
    redirect_uri = GOOGLE_SIGNIN_REDIRECT_URI or str(request.url_for("google_callback"))
    try:
        url, state = build_authorization_url(redirect_uri, with_state=True,
                                             purpose="signin_gmail" if gmail else "signin")
    except FileNotFoundError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=500)

    response = RedirectResponse(url)
    response.set_cookie(sessions.NONCE_COOKIE, state, max_age=600, httponly=True, samesite="lax",
                        secure=sessions.IS_PRODUCTION or request.url.scheme == "https", path="/api/auth")
    return response


def _gmail_states():
    """States of in-flight one-click flows (read-only peek; the real check and
    consumption happen in complete_google_signin)."""
    from backend.gmail_auth import _pending, _pending_lock
    with _pending_lock:
        return {k for k, v in _pending.items() if v[3] == "signin_gmail"}


@router.get("/google/callback", name="google_callback")
def google_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None,
                    error: Optional[str] = None):
    def fail(msg):
        return RedirectResponse("/?" + urlencode({"auth": "error", "msg": msg}))

    if error or not code or not state:
        return fail("Google sign-in was cancelled." if error == "access_denied"
                    else f"Google sign-in failed: {error or 'missing code'}")
    if request.cookies.get(sessions.NONCE_COOKIE) != state:
        logger.warning("Google sign-in rejected: state/browser mismatch")
        return fail("Sign-in session expired or invalid. Please try again.")

    with_gmail = state in _gmail_states()
    gmail_problem = None
    db = SessionLocal()
    try:
        identity = complete_google_signin(code, state, with_gmail=with_gmail)
        who = _identity(account_auth.google_signin(db, identity["sub"], identity["email"],
                                                   identity["email_verified"], identity["name"],
                                                   identity.get("picture")))
        if with_gmail:
            gmail_problem = connect_gmail_after_signin(who[0], identity)
    except (GmailVerificationError, account_auth.AuthError) as exc:
        return fail(str(exc))
    except Exception as exc:
        logger.exception("Google sign-in failed")
        return fail(f"Google sign-in failed: {exc}")
    finally:
        db.close()

    params = {"auth": "signed_in"}
    if with_gmail:
        params = {"auth": "success", "email": identity["email"]} if not gmail_problem else \
                 {"auth": "signed_in", "gmail_error": gmail_problem}
    response = RedirectResponse("/?" + urlencode(params))
    _signed_in(response, request, who)
    response.delete_cookie(sessions.NONCE_COOKIE, path="/api/auth")
    return response
