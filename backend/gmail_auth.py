import json
import logging
import os
import threading
import time
from datetime import datetime
from typing import Optional

import requests as http_requests
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from backend.config import (
    GMAIL_READ_SCOPE,
    GMAIL_SCOPES,
    OPTIONAL_GOOGLE_SCOPES,
    CLIENT_SECRET_FILE,
    GOOGLE_CLIENT_ID,
    GOOGLE_CLIENT_SECRET
)
from backend.database import SessionLocal
from backend.models import GmailAccount, UserAccount
from backend.token_crypto import encrypt, decrypt
from backend.user_context import current_user


USERINFO_ENDPOINT = "https://www.googleapis.com/oauth2/v3/userinfo"
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"

STATE_TTL_SECONDS = 600

logger = logging.getLogger("automail.oauth")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:     [oauth] %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

_SCOPE_ALIASES = {
    "email": "https://www.googleapis.com/auth/userinfo.email",
    "profile": "https://www.googleapis.com/auth/userinfo.profile"
}


def _normalize_scopes(raw) -> set:
    """Google returns the token's `scope` as a space-separated string (or
    oauthlib turns it into a list), and may use short aliases like 'email'.
    Returns a set of canonical scope strings."""

    if not raw:
        return set()

    items = raw.split() if isinstance(raw, str) else list(raw)

    return {_SCOPE_ALIASES.get(item.strip(), item.strip()) for item in items if item.strip()}


class SenderNotAuthenticatedError(Exception):
    """Raised when no Gmail account is connected or its access was revoked."""
    pass


class ReadScopeRequiredError(Exception):
    """The feature needs gmail.readonly, which this user did not grant
    (send-only mode). Mapped to HTTP 403 `read_scope_required`."""

    def __init__(self, message="This feature needs Gmail read access, which was not granted. "
                               "Reconnect and allow 'Read your email' to enable it."):
        super().__init__(message)


class GmailVerificationError(Exception):
    """Raised when the authenticated account's identity can't be verified."""
    pass


# ---------- OAuth client config ----------

def _client_config() -> dict:
    """OAuth client from env (preferred). The JSON file is only a fallback when
    *neither* env var is set, so an id from one source is never paired with a
    secret from another. A Desktop ("installed") file is not accepted: Google
    rejects web redirect URIs for it with redirect_uri_mismatch."""
    client_id = GOOGLE_CLIENT_ID
    client_secret = GOOGLE_CLIENT_SECRET

    if bool(client_id) != bool(client_secret):
        raise FileNotFoundError(
            "Set both GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET (only one is set)."
        )

    if not client_id and os.path.exists(CLIENT_SECRET_FILE):
        with open(CLIENT_SECRET_FILE, encoding="utf-8") as f:
            data = json.load(f)
        info = data.get("web")
        if not info:
            raise FileNotFoundError(
                f"{CLIENT_SECRET_FILE} is a Desktop OAuth client. Create a "
                "'Web application' client and set GOOGLE_CLIENT_ID / "
                "GOOGLE_CLIENT_SECRET in .env."
            )
        client_id = info.get("client_id")
        client_secret = info.get("client_secret")

    if not (client_id and client_secret):
        raise FileNotFoundError(
            "Google OAuth client not configured. Set GOOGLE_CLIENT_ID and "
            "GOOGLE_CLIENT_SECRET in .env."
        )

    return {
        "web": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": AUTH_URI,
            "token_uri": TOKEN_URI
        }
    }


# ---------- Login flow ----------

# state -> (redirect_uri, code_verifier, created_at, purpose, user). In-memory is
# fine: the window between /login and /callback is seconds, and a restart in
# between just means the user clicks the button again. `purpose` keeps the two
# flows apart ("gmail" = connect a sending mailbox, "signin" = identity only),
# and `user` binds a Gmail connection to the account that started it.
_pending = {}
_pending_lock = threading.Lock()

SIGNIN_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]


def build_authorization_url(redirect_uri: str, with_state: bool = False,
                            purpose: str = "gmail", user: Optional[str] = None):
    """purpose: "gmail" (connect sending mailbox for the signed-in user),
    "signin" (identity only) or "signin_gmail" (one Google consent that both
    signs the user in and authorizes Gmail sending)."""
    if purpose == "signin_gmail":
        wanted = SIGNIN_SCOPES + list(GMAIL_SCOPES) + list(OPTIONAL_GOOGLE_SCOPES)
        scopes = list(dict.fromkeys(wanted))
        extra = {"access_type": "offline", "prompt": "consent select_account"}
    elif purpose == "gmail":
        scopes = list(GMAIL_SCOPES) + [s for s in OPTIONAL_GOOGLE_SCOPES if s not in GMAIL_SCOPES]
        extra = {"access_type": "offline", "prompt": "consent select_account"}   # guarantees a refresh token
    else:
        scopes = SIGNIN_SCOPES            # identity only: no Gmail access is ever requested here
        extra = {"prompt": "select_account"}

    flow = Flow.from_client_config(
        _client_config(),
        scopes=scopes,
        redirect_uri=redirect_uri,
        autogenerate_code_verifier=True
    )
    url, state = flow.authorization_url(**extra)

    now = time.time()
    with _pending_lock:
        for key in [k for k, v in _pending.items() if now - v[2] > STATE_TTL_SECONDS]:
            del _pending[key]
        _pending[state] = (redirect_uri, flow.code_verifier, now, purpose, user)

    return (url, state) if with_state else url


def _take_pending(state: str, purpose: str):
    with _pending_lock:
        pending = _pending.pop(state, None)

    if not pending or time.time() - pending[2] > STATE_TTL_SECONDS or pending[3] != purpose:
        raise GmailVerificationError("Sign-in session expired or invalid. Please try again.")
    return pending


def _exchange(code: str, redirect_uri: str, code_verifier: str):
    flow = Flow.from_client_config(
        _client_config(),
        scopes=None,  # accept whatever Google reports; checked by the caller
        redirect_uri=redirect_uri,
        code_verifier=code_verifier
    )
    flow.fetch_token(code=code)
    return flow


def complete_gmail_connection(code: str, state: str) -> str:
    """Exchanges the callback code and stores the Gmail connection for the
    *signed-in AutoMail account that started the flow*. Never creates an
    account or changes who is logged in. Returns the connected Gmail address."""

    owner = current_user()
    if not owner:
        raise GmailVerificationError("Sign in to AutoMail before connecting Gmail.")

    redirect_uri, code_verifier, _, _, started_by = _take_pending(state, "gmail")
    if started_by != owner:
        raise GmailVerificationError("This Gmail connection was started by a different account. Please try again.")

    flow = _exchange(code, redirect_uri, code_verifier)

    # Read the scopes Google actually granted from the raw token response.
    # flow.credentials.scopes is NOT reliable: it is None when the Flow was
    # built without scopes, and echoes the *requested* scopes otherwise.
    token = flow.oauth2session.token
    granted = _normalize_scopes(token.get("scope"))
    required = _normalize_scopes(GMAIL_SCOPES)
    missing = required - granted

    logger.info(
        "Gmail connect callback: requested=%s granted=%s missing=%s "
        "token_response_keys=%s has_refresh_token=%s",
        sorted(required), sorted(granted), sorted(missing),
        sorted(token.keys()), bool(token.get("refresh_token"))
    )

    if missing:
        raise GmailVerificationError(
            "Required Gmail permissions were not granted "
            f"(missing: {', '.join(sorted(missing))}). Please try again "
            "and allow all requested permissions."
        )

    creds = flow.credentials
    creds._scopes = sorted(granted)  # persist what was actually granted

    info = _get_userinfo(creds)
    gmail = info["email"]

    _save_account(gmail, creds, name=info.get("name"), picture=info.get("picture"), owner=owner)
    return gmail


def complete_google_signin(code: str, state: str, with_gmail: bool = False) -> dict:
    """Google sign-in: returns {sub, email, email_verified, name}. Stores nothing.
    With with_gmail=True the dict also carries `creds`, `granted` (scopes) and
    `picture` so the caller can connect Gmail once the account is resolved."""

    redirect_uri, code_verifier, _, _, _ = _take_pending(state, "signin_gmail" if with_gmail else "signin")
    flow = _exchange(code, redirect_uri, code_verifier)

    try:
        response = AuthorizedSession(flow.credentials).get(USERINFO_ENDPOINT, timeout=10)
    except Exception as exc:
        raise GmailVerificationError(f"Could not reach Google's userinfo endpoint: {exc}") from exc
    if response.status_code != 200:
        raise GmailVerificationError(f"Google userinfo request failed ({response.status_code}).")

    payload = response.json()
    email_verified = payload.get("email_verified")
    identity = {
        "sub": str(payload.get("sub") or ""),
        "email": (payload.get("email") or "").strip().lower(),
        "email_verified": email_verified is True or str(email_verified).lower() == "true",
        "name": payload.get("name"),
        "picture": payload.get("picture"),
    }
    if with_gmail:
        granted = _normalize_scopes(flow.oauth2session.token.get("scope"))
        creds = flow.credentials
        creds._scopes = sorted(granted)
        identity.update(creds=creds, granted=granted)
    return identity


def connect_gmail_after_signin(owner: str, identity: dict) -> Optional[str]:
    """Second half of the one-click flow: the account exists, now store the
    Gmail connection it just authorized. Returns None on success, or a
    user-presentable reason. The user stays signed in either way."""

    missing = _normalize_scopes(GMAIL_SCOPES) - identity["granted"]
    if missing:
        return ("Signed in, but sending permission was not granted. "
                "Click 'Connect Gmail' and allow AutoMail to send email.")
    try:
        _save_account(identity["email"], identity["creds"], name=identity.get("name"),
                      picture=identity.get("picture"), owner=owner)
    except GmailVerificationError as exc:
        return str(exc)
    return None


def _get_authenticated_email(creds) -> str:
    return _get_userinfo(creds)["email"]


def _get_userinfo(creds) -> dict:
    # The OpenID userinfo REST endpoint needs no per-project API enablement,
    # unlike the legacy discovery-based oauth2 v2 API.
    try:
        response = AuthorizedSession(creds).get(USERINFO_ENDPOINT, timeout=10)

    except RefreshError:
        raise

    except Exception as exc:
        raise GmailVerificationError(
            f"Could not reach Google's userinfo endpoint: {exc}"
        ) from exc

    if response.status_code != 200:
        raise GmailVerificationError(
            f"Google userinfo request failed ({response.status_code}): {response.text}"
        )

    payload = response.json()
    email = payload.get("email", "")

    if not email:
        raise GmailVerificationError(
            "Google's userinfo response did not include an email address."
        )

    return {
        "email": email.strip().lower(),
        "name": payload.get("name"),
        "picture": payload.get("picture")
    }


# ---------- Storage ----------

def _save_account(email: str, creds, name=None, picture=None, owner: Optional[str] = None):
    """Stores `email`'s (a Gmail address) tokens as the connection of AutoMail
    account `owner`. One Gmail per account, one account per Gmail: connecting a
    different Gmail replaces the account's previous one; a Gmail already
    connected by another account is refused."""

    owner = (owner or current_user() or "").strip().lower()
    if not owner:
        raise GmailVerificationError("Sign in to AutoMail before connecting Gmail.")

    db = SessionLocal()
    try:
        existing = db.query(GmailAccount).filter(GmailAccount.email == email).first()
        if existing and existing.owner_email and existing.owner_email != owner:
            raise GmailVerificationError(
                "This Gmail account is already connected to another AutoMail account. "
                "Disconnect it there first, or use a different Gmail account."
            )

        refresh_token = creds.refresh_token
        if not refresh_token and existing and existing.refresh_token_enc:
            refresh_token = decrypt(existing.refresh_token_enc)

        # Replace this account's previous (different) Gmail, revoking it at Google.
        for old in db.query(GmailAccount).filter(GmailAccount.owner_email == owner,
                                                 GmailAccount.email != email).all():
            _revoke_quietly(old)
            db.delete(old)
        db.flush()

        row = existing or GmailAccount(email=email)
        row.owner_email = owner
        owner_row = db.query(UserAccount.id).filter(UserAccount.email == owner).first()
        row.user_id = owner_row[0] if owner_row else None
        row.access_token_enc = encrypt(creds.token)
        row.refresh_token_enc = encrypt(refresh_token) if refresh_token else None
        row.token_expiry = creds.expiry
        row.scopes = " ".join(creds.scopes or GMAIL_SCOPES)
        if name:
            row.display_name = name
        if picture:
            row.picture_url = picture
        row.connected_at = datetime.utcnow() if not existing else row.connected_at

        db.add(row)
        db.commit()
    finally:
        db.close()


def _revoke_quietly(row: GmailAccount) -> None:
    try:
        token = decrypt(row.refresh_token_enc) if row.refresh_token_enc else decrypt(row.access_token_enc)
        http_requests.post(REVOKE_URI, params={"token": token},
                           headers={"content-type": "application/x-www-form-urlencoded"}, timeout=10)
    except Exception:
        pass  # still remove local access


def _load_account(db) -> Optional[GmailAccount]:
    """The signed-in AutoMail account's connected Gmail (None without a user)."""
    user = current_user()
    if not user:
        return None
    return db.query(GmailAccount).filter(GmailAccount.owner_email == user).first()


def _creds_from_row(row: GmailAccount) -> Credentials:
    config = _client_config()["web"]

    return Credentials(
        token=decrypt(row.access_token_enc),
        refresh_token=decrypt(row.refresh_token_enc) if row.refresh_token_enc else None,
        token_uri=TOKEN_URI,
        client_id=config["client_id"],
        client_secret=config["client_secret"],
        scopes=(row.scopes or "").split() or GMAIL_SCOPES,
        expiry=row.token_expiry
    )


# ---------- Public API ----------

def get_valid_credentials():
    """
    Returns (service, email) for the currently connected Gmail account.
    Expired access tokens are refreshed automatically and persisted.

    Raises SenderNotAuthenticatedError if no account is connected or its
    refresh token was revoked/expired (the stale row is removed so the UI
    falls back to "Continue with Google").
    """

    db = SessionLocal()
    try:
        row = _load_account(db)

        if not row:
            raise SenderNotAuthenticatedError(
                "Not signed in. Please sign in with Google." if not current_user()
                else "No Gmail account connected. Please connect your Gmail account."
            )

        from backend.admin import telemetry as _tel
        if _tel.is_suspended(row.owner_email or row.email):
            raise SenderNotAuthenticatedError("This account has been suspended. Contact support.")

        creds = _creds_from_row(row)

        if not creds.valid:

            if not creds.refresh_token:
                _tel.mark_gmail_disconnected(row.owner_email or row.email, "session expired, no refresh token")
                db.delete(row)
                db.commit()
                raise SenderNotAuthenticatedError(
                    "Gmail session expired. Please reconnect your Gmail account."
                )

            try:
                creds.refresh(Request())

            except RefreshError as exc:
                _tel.mark_gmail_disconnected(row.owner_email or row.email, "access revoked or expired")
                db.delete(row)
                db.commit()
                raise SenderNotAuthenticatedError(
                    f"Gmail access for '{row.email}' was revoked or expired. "
                    f"Please reconnect: {exc}"
                ) from exc

            row.access_token_enc = encrypt(creds.token)
            row.token_expiry = creds.expiry
            db.commit()

        email = row.email

    finally:
        db.close()

    return creds, email


def has_read_scope(scopes) -> bool:
    return GMAIL_READ_SCOPE in _normalize_scopes(scopes)


def get_gmail_service(require_read: bool = False):
    """Returns (service, email); see get_valid_credentials for failure modes.
    With require_read=True, raises ReadScopeRequiredError in send-only mode."""

    creds, email = get_valid_credentials()
    if require_read and not has_read_scope(creds.scopes):
        raise ReadScopeRequiredError()
    service = build("gmail", "v1", credentials=creds, cache_discovery=False)

    return service, email


def get_account_profile() -> Optional[dict]:
    """Cached profile of the connected account (no network unless the photo
    has never been fetched). Never includes tokens."""

    db = SessionLocal()
    try:
        row = _load_account(db)
        if not row:
            return None
        granted = _normalize_scopes(row.scopes)
        return {
            "email": row.email,
            "name": row.display_name,
            "picture": row.picture_url,
            "scopes": granted,
            "can_read": GMAIL_READ_SCOPE in granted
        }
    finally:
        db.close()


def refresh_account_profile() -> Optional[dict]:
    """Re-reads name/photo from Google's userinfo endpoint and stores them."""

    creds, email = get_valid_credentials()
    info = _get_userinfo(creds)

    db = SessionLocal()
    try:
        row = db.query(GmailAccount).filter(GmailAccount.email == email).first()
        if row:
            row.display_name = info.get("name") or row.display_name
            row.picture_url = info.get("picture") or row.picture_url
            db.commit()
    finally:
        db.close()

    return get_account_profile()


def get_connected_email() -> Optional[str]:
    """Read-only: the connected account's email, or None. No network calls."""

    db = SessionLocal()
    try:
        row = _load_account(db)
        return row.email if row else None
    finally:
        db.close()


def ensure_read_access() -> None:
    """Raises ReadScopeRequiredError unless the signed-in user granted gmail.readonly.
    Follow-ups depend on reply detection (so replied contacts are never chased),
    hence they are unavailable in send-only mode."""

    db = SessionLocal()
    try:
        row = _load_account(db)
        if not row:
            raise SenderNotAuthenticatedError("Not signed in. Please sign in with Google.")
        if not has_read_scope(row.scopes):
            raise ReadScopeRequiredError(
                "Follow-ups need Gmail read access to detect replies. Reconnect and allow "
                "'Read your email', or send without follow-ups."
            )
    finally:
        db.close()


def list_connected_accounts() -> list:
    """[(email, can_read)] for every user. For background jobs only: never
    expose this through a request handler."""

    db = SessionLocal()
    try:
        return [(r.owner_email, has_read_scope(r.scopes)) for r in db.query(GmailAccount).all() if r.owner_email]
    finally:
        db.close()


def get_sender_status():
    """Returns (connected: bool, email | None). Refreshes the token if it is
    expired, so a revoked account is reported as disconnected."""

    if not get_connected_email():
        return False, None

    try:
        _, email = get_gmail_service()
        return True, email

    except Exception:
        return False, None


def disconnect_account() -> bool:
    """Revokes the token at Google (best effort) and deletes it locally."""

    db = SessionLocal()
    try:
        row = _load_account(db)

        if not row:
            return False

        token = (
            decrypt(row.refresh_token_enc)
            if row.refresh_token_enc
            else decrypt(row.access_token_enc)
        )

        try:
            http_requests.post(
                REVOKE_URI,
                params={"token": token},
                headers={"content-type": "application/x-www-form-urlencoded"},
                timeout=10
            )
        except Exception:
            pass  # still remove local access

        email = row.owner_email or row.email
        db.delete(row)
        db.commit()
        try:
            from backend.admin import telemetry as _tel
            _tel.mark_gmail_disconnected(email, "user disconnected")
        except Exception:
            pass
        return True

    finally:
        db.close()
