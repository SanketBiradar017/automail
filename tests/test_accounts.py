"""AutoMail accounts: registration, verification, login, reset, Google sign-in,
and the separation between AutoMail login and Gmail sending."""
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from backend import account_auth, sessions
from backend.database import SessionLocal
from backend.main import app
from backend.models import AuthToken, Email, EmailCampaign, GmailAccount, UserAccount
from .conftest import SEND, connect_account, login, make_account, new_client
from .test_isolation import seed_history

PW = "correct horse battery"


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr("backend.mailer.send_mail", lambda to, subject, text: sent.append((to, subject, text)))
    return sent


def link_token(outbox, index=-1):
    return re.search(r"token=([\w-]+)|reset_token=([\w-]+)", outbox[index][2]).group(0).split("=")[1]


def fresh():
    return TestClient(app, follow_redirects=False)


def register(c, email="new@example.com", password=PW, name="New"):
    return c.post("/api/auth/register", json={"email": email, "password": password, "name": name})


def verify(c, outbox):
    return c.get(f"/api/auth/verify-email?token={link_token(outbox)}")


# ------------------------------------------------------------ registration

def test_register_creates_unverified_account_and_sends_link(outbox):
    c = fresh()
    r = register(c)
    assert r.status_code == 200
    assert outbox and outbox[0][0] == "new@example.com" and "verify-email?token=" in outbox[0][2]
    assert sessions.COOKIE not in r.headers.get("set-cookie", "")           # no session before verification
    db = SessionLocal()
    try:
        u = db.query(UserAccount).one()
        assert u.email_verified_at is None
        assert u.password_hash.startswith("scrypt$") and PW not in u.password_hash
        tok = db.query(AuthToken).one()
        assert link_token(outbox) not in tok.token_hash and len(tok.token_hash) == 64   # only a hash is stored
    finally:
        db.close()


def test_registration_does_not_reveal_whether_an_email_exists(outbox):
    make_account("taken@example.com", password=PW)
    a = register(fresh(), "taken@example.com")
    b = register(fresh(), "brandnew@example.com")
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert [m[0] for m in outbox] == ["brandnew@example.com"]               # nothing sent to the existing user


@pytest.mark.parametrize("pw", ["short", "password123", "aaaaaaaaaaaa", "new@example.com"])
def test_weak_passwords_rejected(outbox, pw):
    r = register(fresh(), password=pw)
    assert r.status_code == 422 and r.json()["code"] == "invalid_input" and not outbox


def test_invalid_email_rejected(outbox):
    assert register(fresh(), email="not-an-email").status_code == 422


def test_unverified_account_cannot_sign_in_or_use_the_api(outbox):
    c = fresh()
    register(c)
    r = c.post("/api/auth/login-password", json={"email": "new@example.com", "password": PW})
    assert r.status_code == 403 and r.json()["code"] == "email_not_verified"
    assert sessions.COOKIE not in r.headers.get("set-cookie", "")
    forged = fresh()                                    # even a correctly signed cookie is refused
    forged.cookies.set(sessions.COOKIE, sessions.make_session("new@example.com", 1))
    assert forged.get("/api/email/campaigns").status_code == 401


def test_verification_link_verifies_signs_in_and_is_single_use(outbox):
    c = fresh()
    register(c)
    r = verify(c, outbox)
    assert r.status_code == 307 and "auth=verified" in r.headers["location"]
    assert sessions.COOKIE in r.headers["set-cookie"]
    assert c.get("/api/auth/status").json()["authenticated"] is True
    again = verify(fresh(), outbox)
    assert "auth=error" in again.headers["location"] and sessions.COOKIE not in again.headers.get("set-cookie", "")


def test_expired_and_bogus_verification_tokens_fail(outbox):
    c = fresh()
    register(c)
    db = SessionLocal()
    db.query(AuthToken).update({AuthToken.expires_at: datetime.utcnow() - timedelta(minutes=1)})
    db.commit(); db.close()
    assert "auth=error" in verify(c, outbox).headers["location"]
    assert "auth=error" in c.get("/api/auth/verify-email?token=bogus").headers["location"]
    assert "auth=error" in c.get("/api/auth/verify-email").headers["location"]


def test_resend_verification_invalidates_the_old_link(outbox):
    c = fresh()
    register(c)
    first = link_token(outbox)
    c.post("/api/auth/resend-verification", json={"email": "new@example.com"})
    assert len(outbox) == 2
    assert "auth=error" in c.get(f"/api/auth/verify-email?token={first}").headers["location"]
    assert "auth=verified" in c.get(f"/api/auth/verify-email?token={link_token(outbox)}").headers["location"]


def test_resend_is_silent_for_unknown_and_verified_emails(outbox):
    make_account("v@example.com", password=PW)
    for email in ("v@example.com", "nobody@example.com", "garbage"):
        assert fresh().post("/api/auth/resend-verification", json={"email": email}).status_code == 200
    assert outbox == []


def test_production_without_smtp_refuses_instead_of_logging_links(monkeypatch):
    from backend import config
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setattr(config, "SMTP_HOST", None)
    r = register(fresh())
    assert r.status_code == 503 and r.json()["code"] == "mail_unavailable"


# ------------------------------------------------------------------ login

def test_password_login_success_and_independent_sessions():
    make_account("a@example.com", password=PW); make_account("b@example.com", password="another long pass")
    a, b = fresh(), fresh()
    assert a.post("/api/auth/login-password", json={"email": "A@Example.com", "password": PW}).status_code == 200
    assert b.post("/api/auth/login-password", json={"email": "b@example.com", "password": "another long pass"}).status_code == 200
    assert a.get("/api/auth/status").json()["account"]["email"] == "a@example.com"
    assert b.get("/api/auth/status").json()["account"]["email"] == "b@example.com"
    c = a.cookies.get(sessions.COOKIE)
    assert "HttpOnly" in a.post("/api/auth/login-password", json={"email": "a@example.com", "password": PW}).headers["set-cookie"]
    assert c


def test_wrong_password_and_unknown_email_are_indistinguishable():
    make_account("a@example.com", password=PW)
    r1 = fresh().post("/api/auth/login-password", json={"email": "a@example.com", "password": "wrong-password-1"})
    r2 = fresh().post("/api/auth/login-password", json={"email": "ghost@example.com", "password": "wrong-password-1"})
    assert r1.status_code == r2.status_code == 401 and r1.json() == r2.json()


def test_google_only_account_cannot_password_login():
    make_account("g@example.com", password=None)
    r = fresh().post("/api/auth/login-password", json={"email": "g@example.com", "password": PW})
    assert r.status_code == 401


def test_lockout_after_repeated_failures_even_with_correct_password():
    make_account("a@example.com", password=PW)
    c = fresh()
    for _ in range(5):
        assert c.post("/api/auth/login-password", json={"email": "a@example.com", "password": "bad-password-x"}).status_code == 401
    r = c.post("/api/auth/login-password", json={"email": "a@example.com", "password": PW})
    assert r.status_code == 429 and r.json()["code"] == "too_many_attempts"


def test_suspended_account_cannot_log_in_and_live_sessions_die():
    from backend.admin import telemetry
    from backend.admin.models import AppUser
    make_account("a@example.com", password=PW)
    c = login(fresh(), "a@example.com")
    assert c.get("/api/email/campaigns").status_code == 200
    telemetry.upsert_user_on_login("a@example.com", "A")
    db = SessionLocal(); db.query(AppUser).update({AppUser.status: "suspended"}); db.commit(); db.close()
    assert c.get("/api/email/campaigns").status_code == 401                        # live session ended
    r = fresh().post("/api/auth/login-password", json={"email": "a@example.com", "password": PW})
    assert r.status_code == 403 and r.json()["code"] == "account_suspended"


# --------------------------------------------------------- password reset

def test_forgot_password_is_generic_and_only_mails_real_accounts(outbox):
    make_account("a@example.com", password=PW)
    r1 = fresh().post("/api/auth/forgot-password", json={"email": "a@example.com"})
    r2 = fresh().post("/api/auth/forgot-password", json={"email": "ghost@example.com"})
    assert r1.status_code == r2.status_code == 200 and r1.json() == r2.json()
    assert [m[0] for m in outbox] == ["a@example.com"] and "reset_token=" in outbox[0][2]


def test_reset_changes_password_signs_out_everywhere_and_token_is_single_use(outbox):
    make_account("a@example.com", password=PW)
    old_session = login(fresh(), "a@example.com")
    assert old_session.get("/api/email/campaigns").status_code == 200
    fresh().post("/api/auth/forgot-password", json={"email": "a@example.com"})
    token = link_token(outbox)

    weak = fresh().post("/api/auth/reset-password", json={"token": token, "password": "short"})
    assert weak.status_code == 422                                              # weak password does NOT burn the link
    c = fresh()
    r = c.post("/api/auth/reset-password", json={"token": token, "password": "a brand new passphrase"})
    assert r.status_code == 200 and c.get("/api/auth/status").json()["authenticated"] is True
    assert old_session.get("/api/email/campaigns").status_code == 401           # every older session is dead
    assert fresh().post("/api/auth/login-password", json={"email": "a@example.com", "password": PW}).status_code == 401
    assert fresh().post("/api/auth/login-password", json={"email": "a@example.com", "password": "a brand new passphrase"}).status_code == 200
    assert fresh().post("/api/auth/reset-password", json={"token": token, "password": "yet another passphrase"}).status_code == 400


def test_logout_all_ends_other_sessions():
    make_account("a@example.com", password=PW)
    laptop, phone = login(fresh(), "a@example.com"), login(fresh(), "a@example.com")
    assert laptop.post("/api/auth/logout-all").status_code == 200
    assert phone.get("/api/email/campaigns").status_code == 401


# ---------------------------------------------------------- Google sign-in

def google_flow(monkeypatch, identity):
    monkeypatch.setattr("backend.routes.account_routes.complete_google_signin", lambda code, state, **kw: identity)
    c = fresh()
    r = c.get("/api/auth/google/login")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    return c, state, r


def test_google_signin_requests_identity_scopes_only():
    c = fresh()
    r = c.get("/api/auth/google/login")
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert set(q["scope"][0].split()) == {"openid", "https://www.googleapis.com/auth/userinfo.email",
                                          "https://www.googleapis.com/auth/userinfo.profile"}
    assert q["code_challenge_method"] == ["S256"]


def test_google_signin_creates_verified_account_with_no_gmail_access(monkeypatch):
    c, state, _ = google_flow(monkeypatch, {"sub": "sub-1", "email": "g@example.com", "email_verified": True, "name": "G"})
    r = c.get(f"/api/auth/google/callback?code=x&state={state}")
    assert "auth=signed_in" in r.headers["location"] and sessions.COOKIE in r.headers["set-cookie"]
    st = c.get("/api/auth/status").json()
    assert st["authenticated"] and st["account"]["google_linked"] and st["account"]["has_password"] is False
    assert st["connected"] is False                                  # signing in never connects Gmail
    db = SessionLocal()
    try:
        assert db.query(GmailAccount).count() == 0
    finally:
        db.close()


def test_google_signin_links_existing_password_account_instead_of_duplicating(monkeypatch):
    make_account("a@example.com", password=PW, verified=False)
    c, state, _ = google_flow(monkeypatch, {"sub": "sub-9", "email": "a@example.com", "email_verified": True, "name": "A"})
    c.get(f"/api/auth/google/callback?code=x&state={state}")
    db = SessionLocal()
    try:
        u = db.query(UserAccount).one()
        assert u.google_sub == "sub-9" and u.email_verified_at and u.password_hash   # linked, password kept
    finally:
        db.close()


def test_google_signin_rejects_unverified_google_email_and_bad_state(monkeypatch):
    c, state, _ = google_flow(monkeypatch, {"sub": "s", "email": "g@example.com", "email_verified": False, "name": None})
    assert "auth=error" in c.get(f"/api/auth/google/callback?code=x&state={state}").headers["location"]
    other = fresh()                                                   # different browser: no nonce cookie
    assert "auth=error" in other.get(f"/api/auth/google/callback?code=x&state={state}").headers["location"]
    db = SessionLocal()
    try:
        assert db.query(UserAccount).count() == 0
    finally:
        db.close()


# ------------------------------------------- AutoMail login vs Gmail sending

def fake_gmail_connect(monkeypatch, gmail_email, scopes=None, refresh="rt"):
    scopes = scopes or [SEND, "https://www.googleapis.com/auth/userinfo.email", "openid"]
    flow = SimpleNamespace(
        oauth2session=SimpleNamespace(token={"scope": " ".join(scopes), "refresh_token": refresh}),
        credentials=SimpleNamespace(token="tok", refresh_token=refresh, scopes=scopes,
                                    expiry=datetime.utcnow() + timedelta(hours=1)))
    monkeypatch.setattr("backend.gmail_auth._exchange", lambda *a, **k: flow)
    monkeypatch.setattr("backend.gmail_auth._get_userinfo",
                        lambda creds: {"email": gmail_email, "name": "G", "picture": None})


def connect_via_callback(c, monkeypatch, gmail_email):
    fake_gmail_connect(monkeypatch, gmail_email)
    r = c.get("/api/auth/login")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    return c.get(f"/api/auth/callback?code=x&state={state}")


def test_gmail_can_be_a_different_address_than_the_login(monkeypatch):
    make_account("owner@company.com", password=PW)
    c = login(fresh(), "owner@company.com")
    r = connect_via_callback(c, monkeypatch, "sales@gmail.com")
    assert "auth=success" in r.headers["location"]
    assert sessions.COOKIE not in r.headers.get("set-cookie", "")        # connecting Gmail never changes the login
    st = c.get("/api/auth/status").json()
    assert st["account"]["email"] == "owner@company.com" and st["email"] == "sales@gmail.com"


def test_data_and_sending_follow_the_account_not_the_gmail_address(fake_gmail):
    c = new_client("owner@company.com", gmail="sales@gmail.com")
    assert c.post("/api/email/send", json={"recipient": "x@y.com", "subject": "s", "body": "hi"}).status_code == 200
    db = SessionLocal()
    try:
        e = db.query(Email).one()
        assert e.owner_email == "owner@company.com" and e.sender_email == "sales@gmail.com"
        assert db.query(EmailCampaign).one().owner_email == "owner@company.com"
    finally:
        db.close()
    assert len(c.get("/api/email/campaigns").json()["campaigns"]) == 1


def test_one_gmail_cannot_be_shared_by_two_accounts(monkeypatch):
    make_account("a@example.com"); make_account("b@example.com")
    a, b = login(fresh(), "a@example.com"), login(fresh(), "b@example.com")
    assert "auth=success" in connect_via_callback(a, monkeypatch, "shared@gmail.com").headers["location"]
    r = connect_via_callback(b, monkeypatch, "shared@gmail.com")
    assert "auth=error" in r.headers["location"] and "already+connected" in r.headers["location"]
    assert b.get("/api/auth/status").json()["connected"] is False
    assert a.get("/api/auth/status").json()["email"] == "shared@gmail.com"


def test_gmail_flow_is_bound_to_the_account_that_started_it(monkeypatch):
    make_account("a@example.com"); make_account("b@example.com")
    a = login(fresh(), "a@example.com")
    fake_gmail_connect(monkeypatch, "a@gmail.com")
    state = parse_qs(urlparse(a.get("/api/auth/login").headers["location"]).query)["state"][0]
    b = login(fresh(), "b@example.com")
    b.cookies.set(sessions.NONCE_COOKIE, state)                           # attacker replays A's state
    r = b.get(f"/api/auth/callback?code=x&state={state}")
    assert "auth=error" in r.headers["location"]
    assert b.get("/api/auth/status").json()["connected"] is False


def test_switching_gmail_replaces_the_connection_but_keeps_the_data(monkeypatch):
    monkeypatch.setattr("backend.gmail_auth.http_requests.post", lambda *a, **k: None)
    c = new_client("a@example.com", gmail="old@gmail.com")
    seed_history("a@example.com")
    assert "auth=success" in connect_via_callback(c, monkeypatch, "new@gmail.com").headers["location"]
    db = SessionLocal()
    try:
        assert [g.email for g in db.query(GmailAccount)] == ["new@gmail.com"]
    finally:
        db.close()
    assert len(c.get("/api/email/campaigns").json()["campaigns"]) == 1


def test_disconnect_then_reconnect_keeps_history_and_login(monkeypatch):
    monkeypatch.setattr("backend.gmail_auth.http_requests.post", lambda *a, **k: None)
    c = new_client("a@example.com", gmail="a@gmail.com")
    seed_history("a@example.com")
    c.post("/api/auth/gmail/disconnect")
    st = c.get("/api/auth/status").json()
    assert st["authenticated"] and not st["connected"]
    assert len(c.get("/api/email/campaigns").json()["campaigns"]) == 1       # data survives the disconnect
    send = c.post("/api/email/send", json={"recipient": "x@y.com", "subject": "s", "body": "hi"})
    assert send.status_code == 401                                          # cannot send without Gmail
    assert "auth=success" in connect_via_callback(c, monkeypatch, "a@gmail.com").headers["location"]
    assert c.get("/api/auth/status").json()["connected"] is True


def test_two_customers_never_share_a_mailbox(fake_gmail):
    a = new_client("a@example.com", gmail="a@gmail.com")
    b = new_client("b@example.com", gmail="b@gmail.com")
    a.post("/api/email/send", json={"recipient": "x@y.com", "subject": "s", "body": "hi"})
    b.post("/api/email/send", json={"recipient": "x@y.com", "subject": "s", "body": "hi"})
    assert fake_gmail.sent_as == ["a@example.com", "b@example.com"]
    db = SessionLocal()
    try:
        assert {(e.owner_email, e.sender_email) for e in db.query(Email)} == {
            ("a@example.com", "a@gmail.com"), ("b@example.com", "b@gmail.com")}
    finally:
        db.close()


# ------------------------------------------------------- deletion / legacy

def test_account_deletion_requires_password_then_removes_login_and_gmail(monkeypatch):
    monkeypatch.setattr("backend.gmail_auth.http_requests.post", lambda *a, **k: None)
    make_account("a@example.com", password=PW)
    connect_account("a@gmail.com", owner="a@example.com")
    c = login(fresh(), "a@example.com")
    assert c.delete("/api/auth/account").status_code == 403
    assert c.request("DELETE", "/api/auth/account", json={"password": "wrong-password-1"}).status_code == 403
    assert c.request("DELETE", "/api/auth/account", json={"password": PW}).status_code == 200
    db = SessionLocal()
    try:
        assert db.query(UserAccount).count() == 0 and db.query(GmailAccount).count() == 0
        assert db.query(AuthToken).count() == 0
    finally:
        db.close()
    assert fresh().post("/api/auth/login-password", json={"email": "a@example.com", "password": PW}).status_code == 401


def test_legacy_data_is_claimed_only_by_the_verified_owner_of_that_email(outbox):
    seed_history("legacy@example.com", n=2)                       # data from before accounts existed
    intruder = login(fresh(), make_account("intruder@example.com"))
    assert intruder.get("/api/email/campaigns").json()["campaigns"] == []

    c = fresh()
    register(c, "legacy@example.com")
    assert c.post("/api/auth/login-password", json={"email": "legacy@example.com", "password": PW}).status_code == 403
    verify(c, outbox)                                             # proving the mailbox is what unlocks it
    assert len(c.get("/api/email/campaigns").json()["campaigns"]) == 1


def test_password_hash_helpers():
    h = account_auth.hash_password(PW)
    assert h != account_auth.hash_password(PW)                    # salted
    assert account_auth.verify_password(PW, h) and not account_auth.verify_password("nope", h)
    assert not account_auth.verify_password(PW, None) and not account_auth.verify_password(PW, "garbage")


# ------------------------------------------- one click: sign in + connect Gmail

def one_click(monkeypatch, email="new.user@gmail.com", granted=None, name="New User"):
    granted = granted if granted is not None else [SEND, "https://www.googleapis.com/auth/userinfo.email", "openid"]
    creds = SimpleNamespace(token="tok", refresh_token="rt", scopes=granted, expiry=datetime.utcnow() + timedelta(hours=1))
    ident = {"sub": f"sub-{email}", "email": email, "email_verified": True, "name": name,
             "creds": creds, "granted": set(granted), "picture": None}
    monkeypatch.setattr("backend.routes.account_routes.complete_google_signin", lambda code, state, **kw: ident)
    c = fresh()
    r = c.get("/api/auth/google/login?gmail=1")
    q = parse_qs(urlparse(r.headers["location"]).query)
    return c, q["state"][0], q


def test_one_click_requests_identity_and_send_permission_in_one_consent(monkeypatch):
    _, _, q = one_click(monkeypatch)
    scopes = set(q["scope"][0].split())
    assert {"openid", SEND, "https://www.googleapis.com/auth/userinfo.email"} <= scopes
    assert "https://www.googleapis.com/auth/gmail.readonly" not in scopes          # send-only by default
    assert q["access_type"] == ["offline"] and q["code_challenge_method"] == ["S256"]


def test_one_click_signs_in_and_connects_gmail_for_a_brand_new_user(monkeypatch, fake_gmail):
    c, state, _ = one_click(monkeypatch)
    r = c.get(f"/api/auth/google/callback?code=x&state={state}")
    assert "auth=success" in r.headers["location"] and sessions.COOKIE in r.headers["set-cookie"]
    st = c.get("/api/auth/status").json()
    assert st["authenticated"] and st["connected"] and st["email"] == "new.user@gmail.com"
    assert st["account"]["email"] == "new.user@gmail.com" and st["account"]["has_password"] is False
    # ...and the user can send immediately
    assert c.post("/api/email/send", json={"recipient": "x@y.com", "subject": "s", "body": "hi"}).status_code == 200
    assert fake_gmail.sent_as == ["new.user@gmail.com"]


def test_one_click_for_returning_user_links_the_existing_account(monkeypatch):
    make_account("new.user@gmail.com", password=PW)
    c, state, _ = one_click(monkeypatch)
    c.get(f"/api/auth/google/callback?code=x&state={state}")
    db = SessionLocal()
    try:
        assert db.query(UserAccount).count() == 1 and db.query(GmailAccount).count() == 1
    finally:
        db.close()


def test_one_click_without_send_permission_still_signs_in_but_asks_to_connect(monkeypatch):
    c, state, _ = one_click(monkeypatch, granted=["openid", "https://www.googleapis.com/auth/userinfo.email"])
    r = c.get(f"/api/auth/google/callback?code=x&state={state}")
    assert "auth=signed_in" in r.headers["location"] and "gmail_error" in r.headers["location"]
    st = c.get("/api/auth/status").json()
    assert st["authenticated"] and not st["connected"]


def test_one_click_cannot_steal_a_gmail_connected_to_another_account(monkeypatch):
    connect_account("shared@gmail.com", owner="first@example.com")
    c, state, _ = one_click(monkeypatch, email="shared@gmail.com")
    r = c.get(f"/api/auth/google/callback?code=x&state={state}")
    assert "gmail_error" in r.headers["location"] and "already+connected" in r.headers["location"]
    db = SessionLocal()
    try:
        assert db.query(GmailAccount).one().owner_email == "first@example.com"
    finally:
        db.close()


def test_one_click_state_cannot_be_replayed_from_another_browser(monkeypatch):
    c, state, _ = one_click(monkeypatch)
    other = fresh()
    assert "auth=error" in other.get(f"/api/auth/google/callback?code=x&state={state}").headers["location"]
