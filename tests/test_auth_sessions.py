import time

from fastapi.testclient import TestClient

from backend.main import app
from urllib.parse import urlparse, parse_qs

from backend import sessions
from .conftest import connect_account, login, new_client, SEND, READ


def test_protected_api_requires_session(client):
    for path in ("/api/email/campaigns", "/api/schedule", "/api/followups", "/api/templates",
                 "/api/analytics/overview", "/api/inbox", "/api/replies/inbox"):
        r = client.get(path)
        assert r.status_code == 401, path
        assert r.json()["code"] == "not_authenticated"


def test_public_endpoints_stay_public(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/").status_code == 200
    r = client.get("/api/auth/status")
    assert r.status_code == 200 and r.json()["connected"] is False
    assert client.get("/t/doesnotexist123456.gif").status_code == 200  # tracking pixel


def test_tampered_and_expired_cookies_rejected(client):
    good = sessions.make_session("a@example.com")
    payload, sig = good.split(".")
    for bad in (payload + "." + sig[:-2] + "AA", "x." + sig, "garbage", good + "x"):
        client.cookies.set(sessions.COOKIE, bad)
        assert client.get("/api/email/campaigns").status_code == 401
    expired = sessions.make_session("a@example.com", now=time.time() - 10 * 365 * 24 * 3600)
    client.cookies.set(sessions.COOKIE, expired)
    assert client.get("/api/email/campaigns").status_code == 401
    assert sessions.read_session(good) == ("a@example.com", 1)


def test_valid_cookie_for_unknown_account_is_rejected(client):
    client.cookies.set(sessions.COOKIE, sessions.make_session("ghost@example.com"))   # correctly signed, no such account
    assert client.get("/api/email/campaigns").status_code == 401
    assert client.get("/api/auth/status").json()["authenticated"] is False


def test_signed_in_account_without_gmail_is_authenticated_but_not_connected():
    from .conftest import make_account
    make_account("solo@example.com")
    c = login(TestClient(app, follow_redirects=False), "solo@example.com")
    st = c.get("/api/auth/status").json()
    assert st["authenticated"] is True and st["connected"] is False and st["account"]["email"] == "solo@example.com"
    assert c.get("/api/email/campaigns").json()["campaigns"] == []


def test_gmail_connect_requires_signed_in_account(client):
    r = client.get("/api/auth/login")
    assert r.status_code == 307 and "auth=error" in r.headers["location"]
    assert "accounts.google.com" not in r.headers["location"]


def test_login_redirect_uses_pkce_offline_and_send_only_scopes():
    from .conftest import make_account
    make_account("a@example.com")
    client = login(TestClient(app, follow_redirects=False), "a@example.com")
    r = client.get("/api/auth/login")
    assert r.status_code == 307
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
    scope = q["scope"][0].split()
    assert SEND in scope
    assert READ not in scope                      # send-only: never requested by default
    assert "automail_oauth" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]


def test_callback_rejects_unbound_or_unknown_state():
    from .conftest import make_account
    make_account("a@example.com")
    client = login(TestClient(app, follow_redirects=False), "a@example.com")
    r = client.get("/api/auth/callback?code=abc&state=nope")
    assert "auth=error" in r.headers["location"]
    r = client.get("/api/auth/login")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    other = login(TestClient(app, follow_redirects=False), "a@example.com")   # right account, other browser: no nonce cookie
    r = other.get(f"/api/auth/callback?code=abc&state={state}")
    assert "auth=error" in r.headers["location"]


def test_two_customers_connect_independently(client):
    a = new_client("a@example.com")
    b = new_client("b@example.com")
    assert a.get("/api/auth/status").json()["email"] == "a@example.com"
    assert b.get("/api/auth/status").json()["email"] == "b@example.com"
    # B signing in did NOT replace A (the old single-account behaviour)
    assert a.get("/api/auth/status").json()["connected"] is True


def test_gmail_disconnect_affects_only_that_account_and_keeps_the_login(monkeypatch):
    monkeypatch.setattr("backend.gmail_auth.http_requests.post", lambda *a, **k: None)
    a = new_client("a@example.com")
    b = new_client("b@example.com")
    r = a.post("/api/auth/gmail/disconnect")
    assert r.status_code == 200
    st = a.get("/api/auth/status").json()
    assert st["authenticated"] is True and st["connected"] is False       # still signed in to AutoMail
    assert b.get("/api/auth/status").json()["connected"] is True


def test_logout_ends_the_session_but_keeps_the_gmail_connection():
    a = new_client("a@example.com")
    r = a.post("/api/auth/logout")
    assert r.status_code == 200 and "automail_session" in r.headers["set-cookie"]
    from backend.database import SessionLocal
    from backend.models import GmailAccount
    db = SessionLocal()
    try:
        assert db.query(GmailAccount).filter_by(owner_email="a@example.com").count() == 1
    finally:
        db.close()


def test_tokens_are_encrypted_per_user():
    from backend.database import SessionLocal
    from backend.models import GmailAccount
    from backend.token_crypto import decrypt
    connect_account("a@example.com")
    connect_account("b@example.com")
    db = SessionLocal()
    try:
        rows = {r.email: r for r in db.query(GmailAccount).all()}
        assert set(rows) == {"a@example.com", "b@example.com"}
        for email, row in rows.items():
            assert "access-" not in row.access_token_enc and "refresh-" not in row.refresh_token_enc
            assert decrypt(row.access_token_enc) == f"access-{email}"
            assert decrypt(row.refresh_token_enc) == f"refresh-{email}"
    finally:
        db.close()


def test_refresh_token_survives_reconnect_without_new_one():
    from types import SimpleNamespace
    from datetime import datetime, timedelta
    from backend import gmail_auth
    from backend.database import SessionLocal
    from backend.models import GmailAccount
    from backend.token_crypto import decrypt
    connect_account("a@example.com")
    again = SimpleNamespace(token="new-access", refresh_token=None, scopes=[SEND],
                            expiry=datetime.utcnow() + timedelta(hours=1))
    gmail_auth._save_account("a@example.com", again, owner="a@example.com")   # Google omitted refresh_token
    db = SessionLocal()
    try:
        row = db.query(GmailAccount).filter_by(email="a@example.com").one()
        assert decrypt(row.refresh_token_enc) == "refresh-a@example.com"
        assert decrypt(row.access_token_enc) == "new-access"
    finally:
        db.close()


def test_expired_access_token_is_refreshed_with_users_own_refresh_token(monkeypatch):
    from datetime import datetime, timedelta
    from backend import gmail_auth
    from backend.database import SessionLocal
    from backend.models import GmailAccount
    from backend.user_context import as_user
    from backend.token_crypto import decrypt
    connect_account("a@example.com")
    db = SessionLocal()
    row = db.query(GmailAccount).filter_by(email="a@example.com").one()
    row.token_expiry = datetime.utcnow() - timedelta(minutes=5)
    db.commit(); db.close()

    seen = {}

    def fake_refresh(self, request):
        seen["refresh_token"] = self.refresh_token
        self.token = "refreshed-token"
        self.expiry = datetime.utcnow() + timedelta(hours=1)

    monkeypatch.setattr("google.oauth2.credentials.Credentials.refresh", fake_refresh)
    with as_user("a@example.com"):
        creds, email = gmail_auth.get_valid_credentials()
    assert email == "a@example.com" and creds.token == "refreshed-token"
    assert seen["refresh_token"] == "refresh-a@example.com"
    db = SessionLocal()
    try:
        assert decrypt(db.query(GmailAccount).filter_by(email="a@example.com").one().access_token_enc) == "refreshed-token"
    finally:
        db.close()


def test_legal_pages_are_public_and_state_limited_use(client):
    for path in ("/privacy", "/terms"):
        assert client.get(path).status_code == 200
    page = client.get("/privacy").text
    assert "Limited Use" in page and "gmail.send" in page and "myaccount.google.com/permissions" in page


def test_frontend_links_legal_pages_on_signin_screen(client):
    html = client.get("/").text
    assert 'href="/privacy"' in html and 'href="/terms"' in html and "session.js" in html
