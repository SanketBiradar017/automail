import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent  # defaults below do not depend on the working directory


GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")

GEMINI_MODEL = os.getenv(
    "GEMINI_MODEL",
    "gemini-3.6-flash"
)


GMAIL_READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"

# Send-only by default: the baseline needs only `gmail.send` (a *sensitive*
# scope). `gmail.readonly` is a *restricted* scope (extra Google review), so it
# is never required: users who grant it unlock Inbox / Sent / Reply Assistant /
# reply + bounce tracking / follow-ups; users who don't get send-only mode.
DEFAULT_GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.send "
    "https://www.googleapis.com/auth/userinfo.email "
    "openid"
)

_configured_scopes = os.getenv("GMAIL_SCOPES", DEFAULT_GMAIL_SCOPES).split()

# Backward compatible: an existing .env that lists gmail.readonly in GMAIL_SCOPES
# keeps requesting it (now as an optional grant instead of a hard requirement).
ENABLE_GMAIL_READ = (
    os.getenv("ENABLE_GMAIL_READ", "").strip().lower() in ("1", "true", "yes")
    or GMAIL_READ_SCOPE in _configured_scopes
)

# Scopes that must be granted for sign-in to succeed.
GMAIL_SCOPES = [s for s in _configured_scopes if s != GMAIL_READ_SCOPE]


# Optional scopes: requested at sign-in but never enforced in the callback, so
# users can decline them on Google's granular consent screen. Read access and
# the contacts scopes (sender photos in the inbox) are only requested when
# read features are enabled.
_profile_scope = "https://www.googleapis.com/auth/userinfo.profile"
_contact_scopes = (
    "https://www.googleapis.com/auth/contacts.other.readonly "
    "https://www.googleapis.com/auth/contacts.readonly"
)
OPTIONAL_GOOGLE_SCOPES = os.getenv(
    "OPTIONAL_GOOGLE_SCOPES",
    _profile_scope + ((" " + GMAIL_READ_SCOPE + " " + _contact_scopes) if ENABLE_GMAIL_READ else "")
).split()


# Google OAuth *app* credentials only - never a user's Gmail address.
# Falls back to the CLIENT_SECRET_FILE download from Google Cloud Console.
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")

def _abs(path: str) -> str:
    """Relative paths (from .env or defaults) resolve against the project root, not the cwd."""
    p = Path(path).expanduser()
    return str(p if p.is_absolute() else PROJECT_ROOT / p)


CLIENT_SECRET_FILE = _abs(os.getenv("CLIENT_SECRET_FILE", "credentials/client_secret.json"))

# Optional. Defaults to <request origin>/api/auth/callback, which must be an
# authorized redirect URI in the Google Cloud OAuth client.
OAUTH_REDIRECT_URI = os.getenv("OAUTH_REDIRECT_URI")

# Fernet key used to encrypt stored Gmail tokens. If unset, one is generated
# and kept in tokens/.encryption_key (git-ignored).
TOKEN_ENCRYPTION_KEY = os.getenv("TOKEN_ENCRYPTION_KEY")
TOKEN_DIRECTORY = _abs(os.getenv("TOKEN_DIRECTORY", "tokens"))


# Public base URL of this app (e.g. https://mail.example.com). Needed only for
# the OPT-IN open-tracking pixel; without it, "track opens" falls back to a
# read-receipt request only (no pixel is ever added).
TRACKING_BASE_URL = (os.getenv("TRACKING_BASE_URL") or "").rstrip("/")


# Admin panel: AI cost *estimate* = tokens x these rates (USD per 1M tokens).
# Set them to your Gemini model's real pricing; the panel always shows the rates used.
AI_PRICE_INPUT_PER_M = float(os.getenv("AI_PRICE_INPUT_PER_M", "0.30"))
AI_PRICE_OUTPUT_PER_M = float(os.getenv("AI_PRICE_OUTPUT_PER_M", "2.50"))


# --- Sessions -------------------------------------------------------------
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", str(30 * 24 * 3600)))


def _session_secret() -> str:
    explicit = os.getenv("SESSION_SECRET")
    if explicit:
        return explicit
    if TOKEN_ENCRYPTION_KEY:
        return TOKEN_ENCRYPTION_KEY
    # Dev fallback: a random secret persisted next to the token key.
    import secrets as _secrets
    path = Path(TOKEN_DIRECTORY) / ".session_secret"
    try:
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
        path.parent.mkdir(parents=True, exist_ok=True)
        value = _secrets.token_urlsafe(48)
        path.write_text(value, encoding="utf-8")
        return value
    except OSError:
        return _secrets.token_urlsafe(48)  # ephemeral: sessions reset on restart


SESSION_SECRET = _session_secret()


# --- AutoMail accounts (email + password / Google sign-in) ------------------
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()   # "production" enforces stricter behaviour
IS_PRODUCTION = APP_ENV == "production"

# Public base URL, used in emailed links (verification / password reset).
APP_BASE_URL = (os.getenv("APP_BASE_URL") or "http://localhost:8000").rstrip("/")

# Outgoing mail for verification/reset emails. This is the *app's* mailbox,
# never a customer's Gmail.
SMTP_HOST = os.getenv("SMTP_HOST")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")
SMTP_FROM = os.getenv("SMTP_FROM") or SMTP_USER or "no-reply@localhost"
SMTP_STARTTLS = os.getenv("SMTP_STARTTLS", "true").strip().lower() not in ("0", "false", "no")

# Email+password accounts (register / verify / login / reset). Off by default:
# sign-in is Google only. Turn on with ENABLE_PASSWORD_AUTH=true (needs SMTP for emails).
ENABLE_PASSWORD_AUTH = os.getenv("ENABLE_PASSWORD_AUTH", "").strip().lower() in ("1", "true", "yes")

PASSWORD_MIN_LENGTH = int(os.getenv("PASSWORD_MIN_LENGTH", "10"))
VERIFY_TOKEN_TTL_HOURS = int(os.getenv("VERIFY_TOKEN_TTL_HOURS", "24"))
RESET_TOKEN_TTL_MINUTES = int(os.getenv("RESET_TOKEN_TTL_MINUTES", "60"))
LOGIN_MAX_ATTEMPTS = int(os.getenv("LOGIN_MAX_ATTEMPTS", "5"))
LOGIN_LOCKOUT_MINUTES = int(os.getenv("LOGIN_LOCKOUT_MINUTES", "15"))

# Redirect URI for the (optional) Google *sign-in* flow; must also be an
# authorized redirect URI in the Google OAuth client. Defaults to
# <host>/api/auth/google/callback.
GOOGLE_SIGNIN_REDIRECT_URI = os.getenv("GOOGLE_SIGNIN_REDIRECT_URI")


# --- Production safety check --------------------------------------------------
def production_problems() -> list:
    """Misconfigurations that must stop a production start. Empty list = OK."""
    problems = []
    if not os.getenv("SESSION_SECRET"):
        problems.append("SESSION_SECRET is not set (use a long random string).")
    if not TOKEN_ENCRYPTION_KEY:
        problems.append("TOKEN_ENCRYPTION_KEY is not set (Fernet key; it encrypts every user's Gmail token).")
    if not APP_BASE_URL.startswith("https://"):
        problems.append("APP_BASE_URL must be the public https:// URL.")
    for name in ("OAUTH_REDIRECT_URI", "GOOGLE_SIGNIN_REDIRECT_URI"):
        value = os.getenv(name)
        if value and not value.startswith("https://"):
            problems.append(f"{name} must be an https:// URL.")
    if not (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET):
        problems.append("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set (Web application client).")
    if ENABLE_PASSWORD_AUTH and not SMTP_HOST:
        problems.append("SMTP_HOST is not set: verification and password-reset emails cannot be sent.")
    if os.getenv("DATABASE_URL", "sqlite").startswith("sqlite"):
        problems.append("DATABASE_URL is not set to PostgreSQL; SQLite is not for production.")
    return problems
