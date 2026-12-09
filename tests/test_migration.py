"""Existing single-user databases upgrade in place and keep all their records."""
import sqlite3

from sqlalchemy import create_engine, inspect

from backend import database
from backend.database import SessionLocal
from backend.models import Email, EmailCampaign, FollowUpSequence, GmailAccount, ScheduledEmail
from .conftest import connect_account


def test_adds_owner_columns_to_a_pre_multiuser_database(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE email_campaigns (id INTEGER PRIMARY KEY, name TEXT, subject TEXT, body_template TEXT);
        CREATE TABLE scheduled_emails (id INTEGER PRIMARY KEY, subject TEXT);
        CREATE TABLE followup_sequences (id INTEGER PRIMARY KEY, status TEXT);
        INSERT INTO email_campaigns VALUES (1, 'old', 's', 'b');
        INSERT INTO scheduled_emails VALUES (1, 'old schedule');
        INSERT INTO followup_sequences VALUES (1, 'waiting');
    """); con.commit(); con.close()
    eng = create_engine(f"sqlite:///{path.as_posix()}")
    monkeypatch.setattr(database, "engine", eng)
    database._migrate_add_missing_columns()
    insp = inspect(eng)
    for table in ("email_campaigns", "scheduled_emails", "followup_sequences"):
        assert "owner_email" in {c["name"] for c in insp.get_columns(table)}
    with eng.connect() as c:                       # records survive untouched
        assert c.exec_driver_sql("select name from email_campaigns").scalar() == "old"
        assert c.exec_driver_sql("select subject from scheduled_emails").scalar() == "old schedule"
    database._migrate_add_missing_columns()        # idempotent


def _legacy_rows():
    db = SessionLocal()
    c = EmailCampaign(name="old", subject="s", body_template="", owner_email=None)
    db.add(c); db.flush()
    db.add(Email(campaign_id=c.id, recipient_email="r@x.com", recipient_name="R", subject="s", body="b",
                 status="sent", sender_email=None))
    db.add(ScheduledEmail(recipient_email="r@x.com", subject="s", body="b", timezone="UTC", owner_email=None))
    db.add(FollowUpSequence(recipient_email="r@x.com", original_subject="s", original_body="b", thread_id="t",
                            original_sent_at=__import__("datetime").datetime.utcnow(), owner_email=None))
    db.commit(); db.close()


def _owners():
    db = SessionLocal()
    try:
        return ({r.owner_email for r in db.query(EmailCampaign)}, {r.sender_email for r in db.query(Email)},
                {r.owner_email for r in db.query(ScheduledEmail)}, {r.owner_email for r in db.query(FollowUpSequence)})
    finally:
        db.close()


def test_legacy_rows_go_to_the_single_existing_account():
    connect_account("owner@example.com")
    _legacy_rows()
    database._backfill_owners()
    assert _owners() == ({"owner@example.com"},) * 4
    database._backfill_owners()                    # idempotent
    assert _owners() == ({"owner@example.com"},) * 4


def test_legacy_rows_with_no_account_use_the_sole_historic_sender():
    db = SessionLocal()
    c = EmailCampaign(name="old", subject="s", body_template="")
    db.add(c); db.flush()
    db.add(Email(campaign_id=c.id, recipient_email="r@x.com", recipient_name="R", subject="s", body="b",
                 status="sent", sender_email="hist@example.com"))
    db.add(ScheduledEmail(recipient_email="r@x.com", subject="s", body="b", timezone="UTC", owner_email=None))
    db.commit(); db.close()
    database._backfill_owners()
    db = SessionLocal()
    try:
        assert db.query(ScheduledEmail).one().owner_email == "hist@example.com"
    finally:
        db.close()


def test_ambiguous_legacy_rows_stay_unowned_and_invisible():
    connect_account("a@example.com"); connect_account("b@example.com")
    _legacy_rows()
    database._backfill_owners()
    assert _owners() == ({None}, {None}, {None}, {None})      # never guess between customers
    from .conftest import login
    from fastapi.testclient import TestClient
    from backend.main import app
    for who in ("a@example.com", "b@example.com"):
        c = login(TestClient(app, follow_redirects=False), who)
        assert c.get("/api/email/campaigns").json()["campaigns"] == []
        assert c.get("/api/schedule").json()["schedules"] == [] if "schedules" in c.get("/api/schedule").json() else True
