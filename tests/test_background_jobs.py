"""Scheduled emails and follow-ups must run with the *owning* customer's credentials."""
from datetime import datetime, timedelta

from backend.database import SessionLocal
from backend.models import Email, EmailCampaign, FollowUpSequence, ScheduledEmail
from backend.scheduler import execute_scheduled_email
from backend.followup_service import process_followup_check
from backend.user_context import as_user, current_user
from .conftest import connect_account


def make_schedule(owner, subject="sched"):
    db = SessionLocal()
    try:
        with as_user(owner):
            s = ScheduledEmail(recipient_email="x@y.com", recipient_name="X", subject=subject, body="b",
                               timezone="UTC", status="scheduled", scheduled_at_utc=datetime.utcnow())
            db.add(s)
            db.flush()      # owner default is evaluated at flush: keep it inside the user context
        db.commit()
        return s.id
    finally:
        db.close()


def make_followup(owner):
    db = SessionLocal()
    try:
        with as_user(owner):
            q = FollowUpSequence(recipient_email="r@x.com", recipient_name="R", original_subject="s",
                                 original_body="b", thread_id="thr", original_sent_at=datetime.utcnow() - timedelta(days=3),
                                 status="waiting", next_action_at=datetime.utcnow())
            db.add(q)
            db.flush()
        db.commit()
        return q.id
    finally:
        db.close()


def test_scheduled_send_uses_owner_credentials_not_whoever_is_connected(fake_gmail):
    connect_account("a@example.com"); connect_account("b@example.com")   # b is the most recent
    sid_a, sid_b = make_schedule("a@example.com", "from a"), make_schedule("b@example.com", "from b")

    assert current_user() is None                     # scheduler thread: no request user
    execute_scheduled_email(sid_a)
    execute_scheduled_email(sid_b)

    assert fake_gmail.sent_as == ["a@example.com", "b@example.com"]
    assert current_user() is None                     # context restored after the job
    db = SessionLocal()
    try:
        assert {s.status for s in db.query(ScheduledEmail).all()} == {"sent"}
        by_subject = {e.subject: e for e in db.query(Email).all()}
        assert by_subject["from a"].sender_email == "a@example.com"
        assert by_subject["from b"].sender_email == "b@example.com"
        camp = {c.name: c.owner_email for c in db.query(EmailCampaign).all()}
        assert camp["Scheduled: from a"] == "a@example.com" and camp["Scheduled: from b"] == "b@example.com"
    finally:
        db.close()


def test_scheduled_send_fails_cleanly_if_owner_disconnected(fake_gmail):
    sid = make_schedule("gone@example.com")           # owner has no connected account
    execute_scheduled_email(sid)
    db = SessionLocal()
    try:
        s = db.query(ScheduledEmail).one()
        assert s.status == "failed" and s.last_error
        assert fake_gmail.sent_as == []
    finally:
        db.close()


def test_unowned_schedule_is_never_sent(fake_gmail):
    connect_account("a@example.com")
    db = SessionLocal()
    s = ScheduledEmail(recipient_email="x@y.com", subject="legacy", body="b", timezone="UTC",
                       status="scheduled", owner_email=None)
    db.add(s); db.commit(); sid = s.id; db.close()
    execute_scheduled_email(sid)
    db = SessionLocal()
    try:
        row = db.query(ScheduledEmail).one()
        assert row.status == "failed" and "no owner" in row.last_error
        assert fake_gmail.sent_as == []
    finally:
        db.close()


def test_followup_is_paused_not_sent_for_send_only_owner(fake_gmail, monkeypatch):
    connect_account("a@example.com", read=False)
    called = []
    monkeypatch.setattr("backend.followup_service.thread_has_reply", lambda *a, **k: called.append(1) or False)
    fid = make_followup("a@example.com")
    process_followup_check(fid)
    db = SessionLocal()
    try:
        seq = db.query(FollowUpSequence).one()
        assert seq.status == "paused" and "read access" in seq.last_error
        assert called == [] and fake_gmail.sent_as == []
    finally:
        db.close()


def test_followup_check_runs_as_owner_and_stops_on_reply(fake_gmail, monkeypatch):
    connect_account("a@example.com", read=True); connect_account("b@example.com", read=True)
    seen = []
    monkeypatch.setattr("backend.followup_service.thread_has_reply",
                        lambda *a, **k: seen.append(current_user()) or True)
    fid = make_followup("a@example.com")
    process_followup_check(fid)
    assert seen == ["a@example.com"]
    db = SessionLocal()
    try:
        assert db.query(FollowUpSequence).one().status == "replied"
    finally:
        db.close()


def test_followup_send_uses_owner_credentials(fake_gmail, monkeypatch):
    connect_account("a@example.com", read=True); connect_account("b@example.com", read=True)
    monkeypatch.setattr("backend.followup_service.thread_has_reply", lambda *a, **k: False)
    monkeypatch.setattr("backend.followup_service.generate_followup_email", lambda **k: "nudge")
    monkeypatch.setattr("backend.followup_service.register_followup_job", lambda seq: f"followup-{seq.id}")
    from backend import gmail_sender
    monkeypatch.setattr(gmail_sender, "get_gmail_service", fake_gmail.service_for_current_user)
    fid = make_followup("b@example.com")
    process_followup_check(fid)
    assert fake_gmail.sent_as == ["b@example.com"]


def test_followup_without_owner_never_sends(fake_gmail):
    db = SessionLocal()
    q = FollowUpSequence(recipient_email="r@x.com", original_subject="s", original_body="b", thread_id="t",
                         original_sent_at=datetime.utcnow(), status="waiting", owner_email=None)
    db.add(q); db.commit(); fid = q.id; db.close()
    process_followup_check(fid)
    db = SessionLocal()
    try:
        assert db.query(FollowUpSequence).one().status == "failed"
        assert fake_gmail.sent_as == []
    finally:
        db.close()
