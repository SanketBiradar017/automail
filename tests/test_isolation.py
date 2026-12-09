"""Tenant isolation: a customer can never see or change another's data."""
from datetime import datetime

from backend.database import SessionLocal
from backend.models import Email, EmailCampaign, FollowUpSequence, ScheduledEmail
from backend.user_context import as_user
from .conftest import new_client


def seed_history(owner: str, n: int = 2):
    db = SessionLocal()
    try:
        with as_user(owner):
            c = EmailCampaign(name="Single: hello", subject="hello", body_template="")
            db.add(c); db.flush()
            ids = []
            for i in range(n):
                e = Email(campaign_id=c.id, recipient_email=f"r{i}@x.com", recipient_name="R",
                          subject="hello", body="body", status="sent", sent_at=datetime.utcnow(),
                          sender_email=owner)
                db.add(e); db.flush(); ids.append(e.id)
        db.commit()
        return c.id, ids
    finally:
        db.close()


def test_campaign_and_email_history_isolated():
    a, b = new_client("a@example.com"), new_client("b@example.com")
    cid, eids = seed_history("a@example.com")

    assert [c["id"] for c in a.get("/api/email/campaigns").json()["campaigns"]] == [cid]
    assert b.get("/api/email/campaigns").json()["campaigns"] == []
    assert b.get(f"/api/email/campaigns/{cid}").status_code == 404
    assert b.delete(f"/api/email/campaigns/{cid}").status_code == 404
    assert b.delete(f"/api/email/emails/{eids[0]}").status_code == 404
    assert a.get(f"/api/email/campaigns/{cid}").status_code == 200   # still intact for the owner


def test_analytics_and_engagement_isolated():
    a, b = new_client("a@example.com"), new_client("b@example.com")
    seed_history("a@example.com", n=3)

    ra = a.get("/api/analytics/overview?days=0&sync=false").json()
    rb = b.get("/api/analytics/overview?days=0&sync=false").json()
    assert ra["totals"]["sent"] == 3 and len(ra["campaigns"]) == 1
    assert rb["totals"]["total"] == 0 and rb["campaigns"] == [] and rb["subjects"] == []

    sa = a.get("/api/analytics/engagement/stamp").json()
    sb = b.get("/api/analytics/engagement/stamp").json()
    assert sa["emails"] == 3 and sb["emails"] == 0


def test_templates_isolated():
    a, b = new_client("a@example.com"), new_client("b@example.com")
    r = a.post("/api/templates", json={"name": "Mine", "category": "Other", "subject": "s", "body": "secret body"})
    assert r.status_code == 200, r.text
    tid = r.json().get("template", r.json()).get("id")
    assert "secret body" not in b.get("/api/templates").text
    assert b.put(f"/api/templates/{tid}", json={"name": "x", "category": "Other", "subject": "", "body": "hacked"}).status_code == 404
    assert b.delete(f"/api/templates/{tid}").status_code == 404
    assert "secret body" in a.get("/api/templates").text


def test_schedules_isolated_and_cannot_be_probed():
    a, b = new_client("a@example.com"), new_client("b@example.com")
    r = a.post("/api/schedule", json={"recipient": "x@y.com", "subject": "s", "body": "private", "save_as_draft": True})
    assert r.status_code == 200, r.text
    sid = r.json()["schedule"]["id"] if "schedule" in r.json() else r.json()["id"]

    assert "private" not in b.get("/api/schedule").text
    for call in (lambda: b.get(f"/api/schedule/{sid}"),
                 lambda: b.put(f"/api/schedule/{sid}", json={"body": "hacked"}),
                 lambda: b.post(f"/api/schedule/{sid}/cancel"),
                 lambda: b.post(f"/api/schedule/{sid}/retry"),
                 lambda: b.post(f"/api/schedule/{sid}/duplicate"),
                 lambda: b.delete(f"/api/schedule/{sid}")):
        assert call().status_code == 404
    # identical response to a genuinely missing id: ids cannot be probed
    assert b.get(f"/api/schedule/{sid}").json() == b.get("/api/schedule/999999").json()
    assert a.get(f"/api/schedule/{sid}").status_code == 200


def test_followups_isolated():
    a, b = new_client("a@example.com", read=True), new_client("b@example.com", read=True)
    db = SessionLocal()
    try:
        with as_user("a@example.com"):
            seq = FollowUpSequence(recipient_email="r@x.com", original_subject="s", original_body="b",
                                   thread_id="t1", original_sent_at=datetime.utcnow())
            db.add(seq); db.commit(); sid = seq.id
        assert seq.owner_email == "a@example.com"        # owner stamped automatically
    finally:
        db.close()
    assert [f["id"] for f in a.get("/api/followups").json()["followups"]] == [sid]
    assert b.get("/api/followups").json()["followups"] == []
    for call in (lambda: b.get(f"/api/followups/{sid}"), lambda: b.post(f"/api/followups/{sid}/pause"),
                 lambda: b.post(f"/api/followups/{sid}/cancel"), lambda: b.delete(f"/api/followups/{sid}"),
                 lambda: b.get(f"/api/followups/{sid}/reply")):
        assert call().status_code == 404


def test_owner_is_stamped_on_creation():
    a = new_client("a@example.com")
    a.post("/api/schedule", json={"recipient": "x@y.com", "subject": "s", "body": "b", "save_as_draft": True})
    db = SessionLocal()
    try:
        assert [s.owner_email for s in db.query(ScheduledEmail).all()] == ["a@example.com"]
    finally:
        db.close()


def test_send_records_history_for_sender_only(fake_gmail):
    a, b = new_client("a@example.com"), new_client("b@example.com")
    r = a.post("/api/email/send", json={"recipient": "x@y.com", "subject": "s", "body": "hi"})
    assert r.status_code == 200, r.text
    assert fake_gmail.sent_as == ["a@example.com"]
    assert len(a.get("/api/email/campaigns").json()["campaigns"]) == 1
    assert b.get("/api/email/campaigns").json()["campaigns"] == []
    db = SessionLocal()
    try:
        assert {e.sender_email for e in db.query(Email).all()} == {"a@example.com"}
        assert {c.owner_email for c in db.query(EmailCampaign).all()} == {"a@example.com"}
    finally:
        db.close()


def test_avatar_cache_is_per_user(monkeypatch):
    from backend import avatar_service
    avatar_service.clear_cache()
    with as_user("a@example.com"):
        avatar_service._urls[avatar_service._k("c@x.com")] = ("https://lh3.googleusercontent.com/p", 9e12)
        assert avatar_service.photo_url_for("c@x.com")
    with as_user("b@example.com"):
        assert avatar_service.photo_url_for("c@x.com") is None


def test_account_deletion_erases_only_that_users_data(monkeypatch):
    monkeypatch.setattr("backend.gmail_auth.http_requests.post", lambda *a, **k: None)
    a, b = new_client("a@example.com"), new_client("b@example.com")
    seed_history("a@example.com"); seed_history("b@example.com", n=1)
    a.post("/api/templates", json={"name": "T", "category": "Other", "subject": "s", "body": "b"})
    a.post("/api/schedule", json={"recipient": "x@y.com", "subject": "s", "body": "b", "save_as_draft": True})

    r = a.delete("/api/auth/account")
    assert r.status_code == 200 and r.json()["deleted"]["emails"] == 2
    db = SessionLocal()
    try:
        from backend.models import EmailTemplate, GmailAccount
        assert db.query(Email).filter(Email.sender_email == "a@example.com").count() == 0
        assert db.query(EmailCampaign).filter(EmailCampaign.owner_email == "a@example.com").count() == 0
        assert db.query(ScheduledEmail).filter(ScheduledEmail.owner_email == "a@example.com").count() == 0
        assert db.query(EmailTemplate).filter(EmailTemplate.owner_email == "a@example.com").count() == 0
        assert [g.email for g in db.query(GmailAccount)] == ["b@example.com"]
        assert db.query(Email).filter(Email.sender_email == "b@example.com").count() == 1   # B untouched
    finally:
        db.close()
    assert len(b.get("/api/email/campaigns").json()["campaigns"]) == 1
