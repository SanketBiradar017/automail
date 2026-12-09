"""Automatic user records: Google/password sign-in share one user table,
no duplicates, no overwrites, Gmail linked to the user id."""
from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend import account_auth
from backend.database import SessionLocal
from backend.models import GmailAccount, UserAccount


@pytest.fixture
def db():
    s = SessionLocal()
    yield s
    s.close()


def _signin(db, sub="sub-1", email="New@Example.com", name="New User", pic="http://p/1"):
    return account_auth.google_signin(db, sub, email, True, name, pic)


def test_first_google_login_creates_full_record(db):
    before = datetime.utcnow()
    u = _signin(db)
    assert u.id and u.email == "new@example.com" and u.google_sub == "sub-1"
    assert u.name == "New User" and u.picture_url == "http://p/1"
    assert u.created_at and u.last_login_at >= before and u.email_verified_at
    assert u.password_hash is None


def test_repeat_login_no_duplicate_updates_last_login_keeps_data(db):
    first = _signin(db)
    t1, uid = first.last_login_at, first.id
    again = _signin(db, name="Changed", pic="http://p/2")
    assert db.query(UserAccount).count() == 1
    assert again.id == uid and again.last_login_at >= t1
    assert again.name == "New User" and again.picture_url == "http://p/1"   # not overwritten


def test_google_login_links_existing_password_account(db):
    db.add(UserAccount(email="new@example.com", password_hash=account_auth.hash_password("Sup3r-secret-pw!")))
    db.commit()
    u = _signin(db)
    assert db.query(UserAccount).count() == 1
    assert u.google_sub == "sub-1" and u.password_hash and u.picture_url == "http://p/1"


def test_unverified_google_email_creates_nothing(db):
    with pytest.raises(account_auth.InvalidInput):
        account_auth.google_signin(db, "s", "x@example.com", False, "X", None)
    assert db.query(UserAccount).count() == 0


def test_db_constraints_block_duplicates(db):
    db.add(UserAccount(email="a@example.com", google_sub="g1"))
    db.commit()
    for dup in (UserAccount(email="a@example.com"), UserAccount(email="b@example.com", google_sub="g1")):
        db.add(dup)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_concurrent_first_login_race_does_not_duplicate(db, monkeypatch):
    """Another request inserts the row between our lookup and our insert."""
    real_find = db.query
    other = SessionLocal()
    other.add(UserAccount(email="new@example.com", google_sub="sub-1", email_verified_at=datetime.utcnow()))
    other.commit()
    other.close()
    calls = {"n": 0}

    class Blind:
        def __init__(self, q): self.q = q
        def filter(self, *a): return self
        def first(self):
            calls["n"] += 1
            return None if calls["n"] <= 2 else self.q.filter(UserAccount.email == "new@example.com").first()

    monkeypatch.setattr(db, "query", lambda *a: Blind(real_find(*a)) if calls["n"] < 2 else real_find(*a))
    u = _signin(db)
    monkeypatch.undo()
    assert db.query(UserAccount).count() == 1 and u.google_sub == "sub-1"


def test_password_registration_uses_same_table(db, monkeypatch):
    monkeypatch.setattr("backend.account_auth._send_verification", lambda *a, **k: None)
    account_auth.register(db, "pw@example.com", "Sup3r-secret-pw!", "PW")
    u = db.query(UserAccount).filter_by(email="pw@example.com").one()
    assert u.password_hash and "Sup3r" not in u.password_hash and u.email_verified_at is None
    assert u.created_at and u.google_sub is None


def test_gmail_connection_linked_to_user_id(db):
    from backend import gmail_auth
    from types import SimpleNamespace
    u = _signin(db)
    creds = SimpleNamespace(token="access", refresh_token="refresh", expiry=None, scopes=["x"])
    gmail_auth._save_account("sender@gmail.com", creds, owner=u.email)
    row = db.query(GmailAccount).one()
    assert row.user_id == u.id and row.owner_email == u.email
    assert "access" not in (row.access_token_enc or "") and "refresh" not in (row.refresh_token_enc or "")


def test_migration_backfills_user_id_idempotently(db):
    u = _signin(db, sub="s9", email="mig@example.com")
    db.add(GmailAccount(email="mig@gmail.com", owner_email=u.email, access_token_enc="e"))
    db.commit()
    from backend.database import _backfill_owners
    _backfill_owners(); _backfill_owners()
    db.expire_all()
    assert db.query(GmailAccount).filter_by(email="mig@gmail.com").one().user_id == u.id
