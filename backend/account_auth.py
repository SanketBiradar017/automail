"""AutoMail account authentication: registration, email verification, password
login, password reset and Google sign-in identity linking.

Completely separate from Gmail *sending* authorization (backend/gmail_auth.py):
nothing here touches Gmail tokens, and a Gmail connection never creates or
logs in an account.
"""
import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from sqlalchemy.exc import IntegrityError
from datetime import datetime, timedelta
from typing import Optional

from backend import config, mailer
from backend.models import AuthToken, UserAccount

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")

_COMMON_PASSWORDS = {
    "password", "password1", "password12", "password123", "1234567890", "12345678910", "qwertyuiop",
    "iloveyou12", "letmein123", "welcome123", "admin12345", "abcdefghij", "0123456789", "1q2w3e4r5t",
}


class AuthError(Exception):
    """Base for expected, user-presentable authentication failures."""
    status = 400
    code = "auth_error"


class InvalidInput(AuthError):
    status = 422
    code = "invalid_input"


class InvalidCredentials(AuthError):
    status = 401
    code = "invalid_credentials"


class EmailNotVerified(AuthError):
    status = 403
    code = "email_not_verified"


class AccountSuspended(AuthError):
    status = 403
    code = "account_suspended"


class TooManyAttempts(AuthError):
    status = 429
    code = "too_many_attempts"


class InvalidToken(AuthError):
    status = 400
    code = "invalid_token"


# ------------------------------------------------------------ validation

def normalize_email(value: Optional[str]) -> str:
    email = (value or "").strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise InvalidInput("Enter a valid email address.")
    return email


def validate_password(password: Optional[str], email: str = "") -> str:
    pw = password or ""
    if len(pw) < config.PASSWORD_MIN_LENGTH:
        raise InvalidInput(f"Password must be at least {config.PASSWORD_MIN_LENGTH} characters.")
    if len(pw) > 128:
        raise InvalidInput("Password must be at most 128 characters.")
    if pw.lower() in _COMMON_PASSWORDS or (email and pw.lower() in (email, email.split("@")[0])):
        raise InvalidInput("That password is too easy to guess. Choose a different one.")
    if len(set(pw)) < 4:
        raise InvalidInput("That password is too easy to guess. Choose a different one.")
    return pw


# --------------------------------------------------------------- hashing

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 14, 8, 1


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: Optional[str]) -> bool:
    try:
        scheme, n, r, p, salt, digest = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt),
                                n=int(n), r=int(r), p=int(p), dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


# A real hash to verify against when the account doesn't exist, so response
# time does not reveal whether an email is registered.
_DUMMY_HASH = hash_password("not-a-real-password-for-timing-only")


# ---------------------------------------------------------- rate limiting

class _Limiter:
    """In-memory failed-attempt limiter (single worker, like the rest of the
    in-process state). Keyed by email and by client IP."""

    def __init__(self):
        self._hits = {}
        self._lock = threading.Lock()

    def _recent(self, key, window):
        now = time.time()
        hits = [t for t in self._hits.get(key, []) if now - t < window]
        self._hits[key] = hits
        return hits

    def check(self, key: str, limit: int, window_seconds: int) -> None:
        with self._lock:
            if len(self._recent(key, window_seconds)) >= limit:
                raise TooManyAttempts("Too many attempts. Please wait a few minutes and try again.")

    def fail(self, key: str, window_seconds: int) -> None:
        with self._lock:
            self._recent(key, window_seconds).append(time.time())

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = _Limiter()


def _window() -> int:
    return config.LOGIN_LOCKOUT_MINUTES * 60


# ---------------------------------------------------------------- tokens

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(db, user: UserAccount, purpose: str, ttl: timedelta) -> str:
    """Creates a single-use token (returned in clear once; only its hash is
    stored). Any earlier unused token for the same purpose stops working."""
    now = datetime.utcnow()
    db.query(AuthToken).filter(AuthToken.user_id == user.id, AuthToken.purpose == purpose,
                               AuthToken.used_at.is_(None)).update({AuthToken.used_at: now})
    token = secrets.token_urlsafe(32)
    db.add(AuthToken(user_id=user.id, purpose=purpose, token_hash=_hash_token(token), expires_at=now + ttl))
    db.commit()
    return token


def consume_token(db, token: Optional[str], purpose: str, burn: bool = True) -> UserAccount:
    """Looks the token up and (unless burn=False) marks it used. Always raises
    the same generic InvalidToken, whatever was wrong with it."""
    if not token or len(token) > 200:
        raise InvalidToken("This link is invalid or has expired.")
    row = db.query(AuthToken).filter(AuthToken.token_hash == _hash_token(token),
                                     AuthToken.purpose == purpose).first()
    if not row or row.used_at is not None or row.expires_at < datetime.utcnow():
        raise InvalidToken("This link is invalid or has expired.")
    user = db.query(UserAccount).filter(UserAccount.id == row.user_id).first()
    if not user:
        raise InvalidToken("This link is invalid or has expired.")
    if burn:
        row.used_at = datetime.utcnow()
        db.commit()
    return user


# --------------------------------------------------------------- emails

def _send_verification(db, user: UserAccount) -> None:
    token = issue_token(db, user, "verify", timedelta(hours=config.VERIFY_TOKEN_TTL_HOURS))
    link = f"{config.APP_BASE_URL}/api/auth/verify-email?token={token}"
    mailer.send_mail(
        user.email, "Confirm your AutoMail AI email address",
        f"Hi{(' ' + user.name) if user.name else ''},\n\nConfirm your email address to finish creating "
        f"your AutoMail AI account:\n\n{link}\n\nThis link works once and expires in "
        f"{config.VERIFY_TOKEN_TTL_HOURS} hours. If you didn't sign up, you can ignore this email.\n")


def _send_reset(db, user: UserAccount) -> None:
    token = issue_token(db, user, "reset", timedelta(minutes=config.RESET_TOKEN_TTL_MINUTES))
    link = f"{config.APP_BASE_URL}/?reset_token={token}"
    mailer.send_mail(
        user.email, "Reset your AutoMail AI password",
        f"We received a request to reset your AutoMail AI password:\n\n{link}\n\nThis link works once and "
        f"expires in {config.RESET_TOKEN_TTL_MINUTES} minutes. If you didn't ask for this, ignore this email; "
        f"your password has not changed.\n")


# --------------------------------------------------------------- flows

def register(db, email: str, password: str, name: Optional[str] = None) -> None:
    """Creates an unverified account and emails a verification link.

    Deliberately returns nothing: the caller shows the same message whether the
    email was new, already waiting for verification, or already registered, so
    the endpoint cannot be used to discover who has an account."""
    email = normalize_email(email)
    validate_password(password, email)
    name = (name or "").strip()[:120] or None

    user = db.query(UserAccount).filter(UserAccount.email == email).first()
    if user and user.email_verified_at:
        return                                           # already registered: say nothing
    if user:                                             # unverified: latest registration wins
        user.password_hash = hash_password(password)
        user.name = name or user.name
    else:
        user = UserAccount(email=email, name=name, password_hash=hash_password(password))
        db.add(user)
    db.commit()
    _send_verification(db, user)


def resend_verification(db, email: str) -> None:
    try:
        email = normalize_email(email)
    except InvalidInput:
        return
    user = db.query(UserAccount).filter(UserAccount.email == email).first()
    if user and not user.email_verified_at:
        _send_verification(db, user)


def verify_email(db, token: str) -> UserAccount:
    user = consume_token(db, token, "verify")
    if not user.email_verified_at:
        user.email_verified_at = datetime.utcnow()
        db.commit()
    return user


def _check_active(user: UserAccount) -> None:
    from backend.admin import telemetry
    if telemetry.is_suspended(user.email):
        raise AccountSuspended("This account has been suspended. Contact support.")


def authenticate(db, email: str, password: str, ip: str = "") -> UserAccount:
    try:
        email = normalize_email(email)
    except InvalidInput:
        raise InvalidCredentials("Invalid email or password.")

    email_key, ip_key = f"login:{email}", f"loginip:{ip}"
    limiter.check(email_key, config.LOGIN_MAX_ATTEMPTS, _window())
    limiter.check(ip_key, config.LOGIN_MAX_ATTEMPTS * 4, _window())

    user = db.query(UserAccount).filter(UserAccount.email == email).first()
    ok = verify_password(password or "", user.password_hash if user and user.password_hash else _DUMMY_HASH)
    if not (user and user.password_hash and ok):
        limiter.fail(email_key, _window())
        limiter.fail(ip_key, _window())
        raise InvalidCredentials("Invalid email or password.")

    if not user.email_verified_at:
        raise EmailNotVerified("Confirm your email address first. Check your inbox for the verification link.")
    _check_active(user)

    limiter.reset(email_key)
    user.last_login_at = datetime.utcnow()
    db.commit()
    _record_login(user)
    return user


def forgot_password(db, email: str, ip: str = "") -> None:
    limiter.check(f"forgot:{ip}", 10, _window())
    limiter.fail(f"forgot:{ip}", _window())
    try:
        email = normalize_email(email)
    except InvalidInput:
        return
    user = db.query(UserAccount).filter(UserAccount.email == email).first()
    if user and user.email_verified_at:
        _send_reset(db, user)


def reset_password(db, token: str, new_password: str) -> UserAccount:
    user = consume_token(db, token, "reset", burn=False)
    validate_password(new_password, user.email)          # a weak password must not burn the link
    consume_token(db, token, "reset")
    user.password_hash = hash_password(new_password)
    user.session_version = (user.session_version or 1) + 1      # signs out every session
    user.email_verified_at = user.email_verified_at or datetime.utcnow()   # they proved mailbox control
    db.commit()
    limiter.reset(f"login:{user.email}")
    return user


def google_signin(db, sub: str, email: str, email_verified: bool, name: Optional[str],
                  picture: Optional[str] = None) -> UserAccount:
    """Find-or-create the account for a Google identity. Google must vouch for
    the email; an existing password account with the same (Google-verified)
    email is linked, not duplicated."""
    if not sub or not email_verified:
        raise InvalidInput("Google did not confirm this email address.")
    email = normalize_email(email)

    def _find():
        user = db.query(UserAccount).filter(UserAccount.google_sub == sub).first()
        if not user:
            user = db.query(UserAccount).filter(UserAccount.email == email).first()
            if user and user.google_sub and user.google_sub != sub:
                raise InvalidInput("This email is linked to a different Google account.")
        return user

    def _apply(user):
        user.google_sub = user.google_sub or sub
        user.email_verified_at = user.email_verified_at or datetime.utcnow()
        user.name = user.name or name
        user.picture_url = user.picture_url or picture or None   # never overwrite existing data
        _check_active(user)
        user.last_login_at = datetime.utcnow()

    user = _find()
    if user:
        _apply(user)
        db.commit()
    else:
        user = UserAccount(email=email, name=(name or None))
        _apply(user)
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            # A concurrent first login created the row: use it, never duplicate.
            db.rollback()
            user = _find()
            if not user:
                raise
            _apply(user)
            db.commit()
    _record_login(user)
    return user


def account_for_session(db, email: str, version: int) -> Optional[UserAccount]:
    """The account a session cookie refers to, only if it is still valid:
    exists, verified, same session version, not suspended."""
    user = db.query(UserAccount).filter(UserAccount.email == email).first()
    if not user or not user.email_verified_at or (user.session_version or 1) != version:
        return None
    from backend.admin import telemetry
    if telemetry.is_suspended(user.email):
        return None
    return user


def end_all_sessions(db, user: UserAccount) -> None:
    user.session_version = (user.session_version or 1) + 1
    db.commit()


def _record_login(user: UserAccount) -> None:
    try:
        from backend.admin import telemetry
        telemetry.upsert_user_on_login(user.email, user.name)
    except Exception:
        pass
