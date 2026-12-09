from datetime import datetime, timedelta

from backend import followup_service
from backend.database import SessionLocal
from backend.models import FollowUpSequence


def _seq(status="waiting", due_in_hours=-5):
    db = SessionLocal()
    try:
        s = FollowUpSequence(
            source_type="send", recipient_email="x@y.com", recipient_name="X", original_subject="s",
            original_body="b", thread_id="t", original_message_id_header="<m@x>",
            original_sent_at=datetime.utcnow() - timedelta(days=1), wait_hours=1, max_follow_ups=3,
            interval_hours=1, follow_ups_sent=0, status=status,
            next_action_at=datetime.utcnow() + timedelta(hours=due_in_hours), owner_email="a@example.com")
        db.add(s)
        db.commit()
        return s.id
    finally:
        db.close()


def test_overdue_followup_with_lost_job_is_rearmed(monkeypatch):
    sid = _seq("waiting", due_in_hours=-5)
    registered = {}
    monkeypatch.setattr(followup_service.scheduler, "get_job", lambda jid: None)
    monkeypatch.setattr(followup_service, "register_followup_job",
                        lambda seq: registered.setdefault(seq.id, seq.next_action_at) and f"followup-{seq.id}")
    assert followup_service.recover_followups() >= 1
    assert registered[sid] > datetime.utcnow()                       # overdue -> runs in seconds, not in the past
    db = SessionLocal()
    try:
        assert db.query(FollowUpSequence).get(sid).job_id == f"followup-{sid}"
    finally:
        db.close()


def test_followup_that_still_has_its_job_is_left_alone(monkeypatch):
    sid = _seq("waiting", due_in_hours=2)
    monkeypatch.setattr(followup_service.scheduler, "get_job", lambda jid: object() if jid == f"followup-{sid}" else None)
    seen = []
    monkeypatch.setattr(followup_service, "register_followup_job", lambda seq: seen.append(seq.id) or "x")
    followup_service.recover_followups()
    assert sid not in seen


def test_finished_followups_are_not_rearmed(monkeypatch):
    sid = _seq("replied", due_in_hours=-5)
    monkeypatch.setattr(followup_service.scheduler, "get_job", lambda jid: None)
    seen = []
    monkeypatch.setattr(followup_service, "register_followup_job", lambda seq: seen.append(seq.id) or "x")
    followup_service.recover_followups()
    assert sid not in seen
