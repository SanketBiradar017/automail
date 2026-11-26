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


DEFAULT_GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.send "
    "https://www.googleapis.com/auth/gmail.readonly "
    "https://www.googleapis.com/auth/userinfo.email "
    "openid"
)

GMAIL_SCOPES = os.getenv(
    "GMAIL_SCOPES",
    DEFAULT_GMAIL_SCOPES
).split()


# Optional scopes: requested at sign-in for profile / sender photos, but the
# app works without them (avatars fall back to initials). Not enforced in
# the callback, so users can decline them on Google's granular consent screen.
OPTIONAL_GOOGLE_SCOPES = os.getenv(
    "OPTIONAL_GOOGLE_SCOPES",
    "https://www.googleapis.com/auth/userinfo.profile "
    "https://www.googleapis.com/auth/contacts.other.readonly "
    "https://www.googleapis.com/auth/contacts.readonly"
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
