"""Test harness: an isolated DB/key/secret set *before* the app is imported,
and a fake Gmail so no test touches the network."""
import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="automail-tests-")
os.environ.update({
    "DATABASE_URL": f"sqlite:///{Path(_tmp, 'test.db').as_posix()}",
    "TOKEN_DIRECTORY": str(Path(_tmp, "tokens")),
    "ATTACHMENTS_ROOT": str(Path(_tmp, "attachments")),
    "TOKEN_ENCRYPTION_KEY": "x3kO0bq0zq0p0cV8c4rW0nJ9m1m3Yb0d6mV2tK1sQ5k=",
    "SESSION_SECRET": "test-session-secret",
    "GOOGLE_CLIENT_ID": "test-client-id.apps.googleusercontent.com",
    "GOOGLE_CLIENT_SECRET": "test-client-secret",
    "GOOGLE_API_KEY": "test",
    "GMAIL_SCOPES": "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/userinfo.email openid",
    "ENABLE_GMAIL_READ": "false",
    "ENABLE_PASSWORD_AUTH": "true",
    "ADMIN_BOOTSTRAP_EMAIL": "",
    "ADMIN_BOOTSTRAP_PASSWORD": "",
})
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import datetime, timedelta  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import gmail_auth, sessions  # noqa: E402
from backend.database import SessionLocal  # noqa: E402
from backend.main import app  # noqa: E402
from backend.user_context import current_user  # noqa: E402

SEND = "https://www.googleapis.com/auth/gmail.send"
READ = "https://www.googleapis.com/auth/gmail.readonly"
BASE_SCOPES = [SEND, "https://www.googleapis.com/auth/userinfo.email", "openid"]


@pytest.fixture(autouse=True)
def clean_db():
    from backend import account_auth
    account_auth.limiter.clear()
    from backend import response_cache
    response_cache.clear()
    from backend.database import Base, engine
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    yield


@pytest.fixture
def client():
    return TestClient(app, follow_redirects=False)


def make_account(email: str, password: str = None, verified: bool = True, name: str = None):
    """An AutoMail account (login identity), independent of any Gmail connection."""
    from backend import account_auth
    from backend.models import UserAccount
    db = SessionLocal()
    try:
        user = db.query(UserAccount).filter_by(email=email).first()
        if not user:
            user = UserAccount(email=email, name=name or email.split("@")[0],
                               password_hash=account_auth.hash_password(password) if password else None,
                               email_verified_at=datetime.utcnow() if verified else None)
            db.add(user)
            db.commit()
        return user.email
    finally:
        db.close()


def connect_account(email: str, read: bool = False, refresh: str = "refresh-", owner: str = None):
    """Connects Gmail address `email` to AutoMail account `owner` (default: the
    same address), exactly as a real Gmail connection does."""
    owner = owner or email
    make_account(owner)
    scopes = BASE_SCOPES + ([READ] if read else [])
    creds = SimpleNamespace(
        token=f"access-{email}", refresh_token=f"{refresh}{email}",
        expiry=datetime.utcnow() + timedelta(hours=1), scopes=scopes,
    )
    gmail_auth._save_account(email, creds, name=email.split("@")[0], owner=owner)
    return email


def login(client: TestClient, email: str) -> TestClient:
    from backend.models import UserAccount
    db = SessionLocal()
    try:
        version = db.query(UserAccount).filter_by(email=email).one().session_version or 1
    finally:
        db.close()
    client.cookies.set(sessions.COOKIE, sessions.make_session(email, version))
    return client


def new_client(email: str, read: bool = False, gmail: str = None) -> TestClient:
    connect_account(gmail or email, read=read, owner=email)
    return login(TestClient(app, follow_redirects=False), email)


class FakeGmail:
    """Stands in for the Gmail API; records which customer each call was made for."""
    def __init__(self):
        self.sent_as = []

    def service_for_current_user(self, require_read=False):
        user = current_user()
        if not user:
            raise gmail_auth.SenderNotAuthenticatedError("Not signed in.")
        db = SessionLocal()
        try:      # same rule as the real get_valid_credentials: no connected account, no access
            row = gmail_auth._load_account(db)
            if not row:
                raise gmail_auth.SenderNotAuthenticatedError("No Gmail account connected.")
            gmail_address = row.email
        finally:
            db.close()
        if require_read:
            gmail_auth.ensure_read_access()
        outer = self

        class _Exec:
            def __init__(self, result): self.result = result
            def execute(self): return self.result

        class _Messages:
            def send(self, userId=None, body=None):
                outer.sent_as.append(user)
                return _Exec({"id": f"msg-{len(outer.sent_as)}", "threadId": f"thr-{len(outer.sent_as)}"})

        class _Users:
            def messages(self): return _Messages()

        class _Service:
            def users(self): return _Users()

        return _Service(), gmail_address


@pytest.fixture
def fake_gmail(monkeypatch):
    fake = FakeGmail()
    monkeypatch.setattr("backend.gmail_sender.get_gmail_service", fake.service_for_current_user)
    monkeypatch.setattr("backend.gmail_auth.get_gmail_service", fake.service_for_current_user)
    return fake
