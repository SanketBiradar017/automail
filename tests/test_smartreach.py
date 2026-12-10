"""SmartReach AI: parsing, mapping, generation, review, approval-gated send/schedule, isolation, no duplicate sends."""
import base64
import io
import json

import pytest

from backend import smartreach_service as svc
from backend.database import SessionLocal
from backend.models import Email, EmailCampaign, ScheduledEmail, SmartReachRecipient
from .conftest import new_client

CSV = ("Name,Email,Company,Position\n"
       "Rahul,rahul@gmail.com,Infosys,HR Manager\n"
       "Priya,priya@gmail.com,TCS,Recruiter\n"
       "Amit,amit@gmail.com,Deloitte,Technical Lead\n"
       "Dup,RAHUL@gmail.com,Infosys,HR\n"
       "Bad,not-an-email,X,Y\n"
       ",,,\n")


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


@pytest.fixture
def ai(monkeypatch):
    """Fake model: a different email per recipient, built only from the facts in the prompt."""
    calls = []

    def fake(prompt):
        calls.append(prompt)
        facts = json.loads(prompt.split("RECIPIENT (only these facts are known):\n")[1].split("\n")[0])
        who = facts.get("name") or "there"
        co = facts.get("company", "your team")
        angle = len(calls)
        return json.dumps({"subject": f"Idea {angle} for {co}", "body": f"Hi {who},\n\nNote number {angle} about {co}.\n\nBest regards,"})
    monkeypatch.setattr(svc, "_invoke", fake)
    fake.calls = calls
    return fake


def make_campaign(c, objective="I am looking for AI Engineer roles. Mention Python, FastAPI and RAG."):
    parsed = c.post("/api/smartreach/parse", json={"filename": "leads.csv", "content_base64": b64(CSV)}).json()
    r = c.post("/api/smartreach/campaigns", json={
        "name": "AI roles", "rows": parsed["rows"], "mapping": parsed["suggested_mapping"],
        "objective": objective, "tone": "friendly", "length": "short", "sender_info": "Sanket B, AI Engineer"})
    assert r.status_code == 200, r.text
    return r.json()


def generate_all(c, cid):
    for _ in range(10):
        r = c.post(f"/api/smartreach/campaigns/{cid}/generate", json={}).json()
        if not r["remaining"]:
            return r
    raise AssertionError("generation never finished")


# ---------------------------------------------------------------- parsing & mapping

def test_parse_csv_detects_columns_and_mapping():
    c = new_client("sr@x.com")
    d = c.post("/api/smartreach/parse", json={"filename": "a.csv", "content_base64": b64(CSV)}).json()
    assert d["columns"] == ["Name", "Email", "Company", "Position"]
    assert d["suggested_mapping"] == {"email": "Email", "name": "Name", "company": "Company", "position": "Position"}


def test_parse_semicolon_and_headerless_email_column():
    c = new_client("sr@x.com")
    d = c.post("/api/smartreach/parse", json={"filename": "a.csv", "content_base64": b64("Who;Contact\nAnn;ann@x.com\nBob;bob@x.com\n")}).json()
    assert d["suggested_mapping"]["email"] == "Contact"


def test_parse_xlsx_and_xls_and_rejections():
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active
    ws.append(["Name", "E-mail", "Organisation", "Job title"]); ws.append(["Rahul", "rahul@gmail.com", "Infosys", "HR"])
    buf = io.BytesIO(); wb.save(buf)
    c = new_client("sr@x.com")
    d = c.post("/api/smartreach/parse", json={"filename": "a.xlsx", "content_base64": base64.b64encode(buf.getvalue()).decode()}).json()
    assert d["suggested_mapping"] == {"email": "E-mail", "name": "Name", "company": "Organisation", "position": "Job title"}
    assert d["rows"][0]["Organisation"] == "Infosys"
    assert c.post("/api/smartreach/parse", json={"filename": "a.pdf", "content_base64": b64("x")}).status_code == 422
    assert c.post("/api/smartreach/parse", json={"filename": "a.xls", "content_base64": b64("not excel")}).status_code == 422
    assert c.post("/api/smartreach/parse", json={"filename": "a.csv", "content_base64": b64("Name,Email\n")}).status_code == 422


def test_validation_flags_invalid_and_duplicates():
    c = new_client("sr@x.com")
    out = make_campaign(c)
    assert out["campaign"]["counts"]["total"] == 3
    assert out["duplicate_count"] == 1 and out["duplicates"][0]["email"] == "RAHUL@gmail.com"
    assert out["invalid_count"] == 1            # the blank row is dropped silently
    assert c.post("/api/smartreach/campaigns", json={"name": "x", "rows": [{"E": "bad"}], "mapping": {"email": "E"},
                                                      "objective": "long enough objective"}).status_code == 422


# ---------------------------------------------------------------- generation

def test_each_recipient_gets_own_email_from_their_own_facts(ai):
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    generate_all(c, cid)
    rec = c.get(f"/api/smartreach/campaigns/{cid}").json()["recipients"]
    assert len(rec) == 3 and all(r["gen_status"] == "ready" for r in rec)
    assert len({r["subject"] for r in rec}) == 3 and len({r["body"] for r in rec}) == 3
    rahul = next(r for r in rec if r["email"] == "rahul@gmail.com")
    assert "Infosys" in rahul["subject"] and rahul["body"].startswith("Hi Rahul,")
    marker = "RECIPIENT (only these facts are known):\n"
    prompt = next(p for p in ai.calls if "Infosys" in p.split(marker)[1].split("\n")[0])
    assert "Sanket B, AI Engineer" in prompt and "Never invent" in prompt     # sender info + no-invention rule reach the model
    assert "Priya" not in prompt.split(marker)[1].split("\n")[0]   # one recipient's facts only


def test_failed_generation_is_recorded_and_retryable(monkeypatch):
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    monkeypatch.setattr(svc, "_invoke", lambda p: (_ for _ in ()).throw(RuntimeError("quota")))
    r = c.post(f"/api/smartreach/campaigns/{cid}/generate", json={}).json()
    assert r["counts"]["failed"] == 3 and r["results"][0]["gen_error"]
    monkeypatch.setattr(svc, "_invoke", lambda p: json.dumps({"subject": "Hello", "body": "Hi A,\n\ntext\n\nBest regards,"}))
    r = c.post(f"/api/smartreach/campaigns/{cid}/generate", json={}).json()
    assert r["counts"]["ready"] == 3 and r["counts"]["failed"] == 0


def test_placeholder_output_is_rejected(monkeypatch):
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    monkeypatch.setattr(svc, "_invoke", lambda p: json.dumps({"subject": "Hi", "body": "Hi [Name],\n\nBest regards,\n[Your Name]"}))
    assert c.post(f"/api/smartreach/campaigns/{cid}/generate", json={}).json()["counts"]["failed"] == 3


def test_near_duplicate_triggers_one_rewrite(monkeypatch):
    seen = []

    def fake(prompt):
        seen.append(prompt)
        same = "I would love to talk about opportunities with your team and share my background in detail today."
        if "nearly identical" in prompt:
            return json.dumps({"subject": "Different angle", "body": "Hello,\n\nCompletely other words about hiring needs.\n\nBest regards,"})
        return json.dumps({"subject": "S", "body": f"Hi,\n\n{same}\n\nBest regards,"})
    monkeypatch.setattr(svc, "_invoke", fake)
    subj, body = svc.generate_one({"objective": "o" * 20}, {"email": "b@x.com", "name": "B", "fields": {}},
                                  others=["Hi,\n\nI would love to talk about opportunities with your team and share my background in detail today.\n\nBest regards,"])
    assert subj == "Different angle" and len(seen) == 2


def test_regenerate_uses_previous_draft(ai):
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    generate_all(c, cid)
    rid = c.get(f"/api/smartreach/campaigns/{cid}").json()["recipients"][0]["id"]
    old = c.get(f"/api/smartreach/campaigns/{cid}").json()["recipients"][0]["body"]
    new = c.post(f"/api/smartreach/campaigns/{cid}/recipients/{rid}/regenerate").json()["recipient"]
    assert new["body"] != old and "REJECTED THIS EARLIER DRAFT" in ai.calls[-1]


# ---------------------------------------------------------------- review & approval

def test_approval_rules(ai):
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    rid = c.get(f"/api/smartreach/campaigns/{cid}").json()["recipients"][0]["id"]
    url = f"/api/smartreach/campaigns/{cid}/recipients/{rid}"
    assert c.patch(url, json={"approved": True}).status_code == 422                       # nothing generated yet
    generate_all(c, cid)
    assert c.patch(url, json={"approved": True}).json()["recipient"]["approved"] is True
    edited = c.patch(url, json={"subject": "My own subject"}).json()["recipient"]
    assert edited["edited"] and edited["approved"] is False                                # edit voids approval
    c.patch(url, json={"approved": True})
    assert c.patch(url, json={"excluded": True}).json()["recipient"]["approved"] is False  # exclusion voids approval
    assert c.patch(url, json={"approved": True}).status_code == 422
    assert c.post(f"/api/smartreach/campaigns/{cid}/approve-all", json={}).json()["counts"]["approved"] == 2


# ---------------------------------------------------------------- send

def _ready_and_approved(c, ai):
    cid = make_campaign(c)["campaign"]["id"]
    generate_all(c, cid)
    c.post(f"/api/smartreach/campaigns/{cid}/approve-all", json={})
    return cid


def test_send_requires_confirmation_and_approval(ai, fake_gmail):
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    generate_all(c, cid)
    assert c.post(f"/api/smartreach/campaigns/{cid}/send", json={"confirm": True}).status_code == 409   # nothing approved
    c.post(f"/api/smartreach/campaigns/{cid}/approve-all", json={})
    assert c.post(f"/api/smartreach/campaigns/{cid}/send", json={}).status_code == 422                  # no confirm
    assert fake_gmail.sent_as == []


def test_send_sends_each_approved_once_with_own_text(ai, fake_gmail, monkeypatch):
    sent = []
    import backend.routes.email_routes as er
    real = er.send_bulk_emails

    def spy(emails, attachments=None):
        sent.extend(emails)
        return [{"recipient": e["recipient"], "status": "sent", "gmail_message_id": f"m{i}", "thread_id": f"t{i}", "error": None}
                for i, e in enumerate(emails)]
    monkeypatch.setattr(er, "send_bulk_emails", spy)
    c = new_client("sr@x.com")
    cid = _ready_and_approved(c, ai)
    rid = c.get(f"/api/smartreach/campaigns/{cid}").json()["recipients"][2]["id"]
    c.patch(f"/api/smartreach/campaigns/{cid}/recipients/{rid}", json={"excluded": True})   # excluded: must not be sent
    r = c.post(f"/api/smartreach/campaigns/{cid}/send", json={"confirm": True}).json()
    assert r["sent"] == 2 and len(sent) == 2
    assert len({e["subject"] for e in sent}) == 2 and {e["recipient"] for e in sent} == {"rahul@gmail.com", "priya@gmail.com"}
    # second click / second tab: nothing left, nothing re-sent
    assert c.post(f"/api/smartreach/campaigns/{cid}/send", json={"confirm": True}).status_code == 409
    assert len(sent) == 2
    db = SessionLocal()
    camp = db.query(EmailCampaign).filter(EmailCampaign.name.like("Smart Send:%")).one()
    assert db.query(Email).filter_by(campaign_id=camp.id, status="sent").count() == 2        # analytics sees real Email rows
    db.close()
    states = {x["email"]: x["send_status"] for x in c.get(f"/api/smartreach/campaigns/{cid}").json()["recipients"]}
    assert states["rahul@gmail.com"] == "sent" and states["amit@gmail.com"] == "none"


def test_failed_recipient_can_be_retried_without_resending_others(ai, fake_gmail, monkeypatch):
    import backend.routes.email_routes as er
    calls = []

    def flaky(emails, attachments=None):
        calls.append([e["recipient"] for e in emails])
        return [{"recipient": e["recipient"], "status": "failed" if e["recipient"] == "priya@gmail.com" and len(calls) == 1 else "sent",
                 "gmail_message_id": "m", "thread_id": "t", "error": "boom" if e["recipient"] == "priya@gmail.com" else None}
                for e in emails]
    monkeypatch.setattr(er, "send_bulk_emails", flaky)
    c = new_client("sr@x.com")
    cid = _ready_and_approved(c, ai)
    first = c.post(f"/api/smartreach/campaigns/{cid}/send", json={"confirm": True}).json()
    assert first["failed"] == 1
    second = c.post(f"/api/smartreach/campaigns/{cid}/send", json={"confirm": True}).json()
    assert calls[1] == ["priya@gmail.com"] and second["sent"] == 1


def test_send_with_followup_creates_sequences(ai, fake_gmail, monkeypatch):
    import backend.routes.email_routes as er
    monkeypatch.setattr(er, "send_bulk_emails", lambda emails, attachments=None: [
        {"recipient": e["recipient"], "status": "sent", "gmail_message_id": f"m{i}", "thread_id": f"t{i}", "error": None} for i, e in enumerate(emails)])
    monkeypatch.setattr("backend.gmail_auth.ensure_read_access", lambda: None)
    created = []
    monkeypatch.setattr("backend.followup_service.create_followup_sequence", lambda db, **kw: created.append(kw["recipient_email"]))
    c = new_client("sr@x.com")
    cid = _ready_and_approved(c, ai)
    c.post(f"/api/smartreach/campaigns/{cid}/send", json={"confirm": True, "enable_followup": True})
    assert sorted(created) == ["amit@gmail.com", "priya@gmail.com", "rahul@gmail.com"]


def test_schedule_uses_existing_scheduler_once(ai):
    c = new_client("sr@x.com")
    cid = _ready_and_approved(c, ai)
    body = {"confirm": True, "scheduled_at": "2030-01-01T09:00", "timezone": "Asia/Kolkata"}
    assert c.post(f"/api/smartreach/campaigns/{cid}/schedule", json={**body, "confirm": False}).status_code == 422
    assert c.post(f"/api/smartreach/campaigns/{cid}/schedule", json={**body, "timezone": "Mars/Base"}).status_code == 422
    r = c.post(f"/api/smartreach/campaigns/{cid}/schedule", json=body).json()
    assert r["scheduled"] == 3 and r["failed"] == 0
    db = SessionLocal()
    rows = db.query(ScheduledEmail).all()
    assert len(rows) == 3 and {x.status for x in rows} == {"scheduled"} and len({x.subject for x in rows}) == 3
    db.close()
    assert c.post(f"/api/smartreach/campaigns/{cid}/schedule", json=body).status_code == 409


# ---------------------------------------------------------------- isolation

def test_other_users_cannot_see_or_touch_campaigns(ai):
    a, b = new_client("a@x.com"), new_client("b@x.com")
    cid = make_campaign(a)["campaign"]["id"]
    generate_all(a, cid)
    rid = a.get(f"/api/smartreach/campaigns/{cid}").json()["recipients"][0]["id"]
    assert b.get("/api/smartreach/campaigns").json()["campaigns"] == []
    for call in (lambda: b.get(f"/api/smartreach/campaigns/{cid}"), lambda: b.delete(f"/api/smartreach/campaigns/{cid}"),
                 lambda: b.post(f"/api/smartreach/campaigns/{cid}/generate", json={}),
                 lambda: b.post(f"/api/smartreach/campaigns/{cid}/approve-all", json={}),
                 lambda: b.post(f"/api/smartreach/campaigns/{cid}/send", json={"confirm": True}),
                 lambda: b.patch(f"/api/smartreach/campaigns/{cid}/recipients/{rid}", json={"approved": True}),
                 lambda: b.post(f"/api/smartreach/campaigns/{cid}/recipients/{rid}/regenerate")):
        assert call().status_code == 404


def test_requires_sign_in(client):
    assert client.get("/api/smartreach/campaigns").status_code == 401
    assert client.post("/api/smartreach/parse", json={"filename": "a.csv", "content_base64": ""}).status_code == 401


# ---------------------------------------------------------------- pause / continue, editing the brief, attachments

def _orphan(cid, n=2):
    """Simulates a run that died mid-batch: rows stuck at 'generating' with a fresh timestamp."""
    from datetime import datetime
    db = SessionLocal()
    for r in db.query(SmartReachRecipient).filter_by(campaign_id=cid).limit(n).all():
        r.gen_status, r.updated_at = "generating", datetime.utcnow()
    db.commit()
    db.close()


def test_continue_reclaims_rows_orphaned_by_an_interrupted_run(ai):
    import time
    from backend.routes import smartreach_routes as rt
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    _orphan(cid)
    old = rt.GEN_ORPHAN_SECONDS
    rt.GEN_ORPHAN_SECONDS = 0           # nobody in this process is writing them: reclaimable at once
    try:
        time.sleep(0.01)
        r = generate_all(c, cid)
    finally:
        rt.GEN_ORPHAN_SECONDS = old
    assert r["counts"]["ready"] == 3 and r["counts"]["pending"] == 0


def test_rows_being_written_right_now_are_not_taken_twice(ai):
    from backend.routes import smartreach_routes as rt
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    rid = c.get(f"/api/smartreach/campaigns/{cid}").json()["recipients"][0]["id"]
    rt._ACTIVE.add(rid)
    try:
        r = c.post(f"/api/smartreach/campaigns/{cid}/generate", json={}).json()
        assert rid not in [x["id"] for x in r["results"]] and r["busy"] == 1
    finally:
        rt._ACTIVE.discard(rid)
    assert len(ai.calls) == 2


def test_generation_can_be_paused_and_continued(ai):
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    first = c.post(f"/api/smartreach/campaigns/{cid}/generate", json={"limit": 1}).json()      # client stops after one batch = pause
    assert first["counts"]["ready"] == 1 and first["remaining"] == 2
    done = generate_all(c, cid)                                                                # continue
    assert done["counts"]["ready"] == 3 and len(ai.calls) == 3        # nothing written twice


def test_edit_brief_keeps_drafts_and_can_rewrite(ai):
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    generate_all(c, cid)
    c.post(f"/api/smartreach/campaigns/{cid}/approve-all", json={})
    r = c.patch(f"/api/smartreach/campaigns/{cid}", json={"objective": "A brand new goal for this campaign.", "tone": "formal"}).json()
    assert r["brief_changed"] and r["campaign"]["tone"] == "formal"
    assert c.get(f"/api/smartreach/campaigns/{cid}").json()["campaign"]["counts"]["ready"] == 3      # drafts untouched
    assert c.patch(f"/api/smartreach/campaigns/{cid}", json={"tone": "nope"}).status_code == 422
    assert c.patch(f"/api/smartreach/campaigns/{cid}", json={"name": "Renamed"}).json()["brief_changed"] is False
    assert c.post(f"/api/smartreach/campaigns/{cid}/rewrite-all").json()["reset"] == 3
    counts = c.get(f"/api/smartreach/campaigns/{cid}").json()["campaign"]["counts"]
    assert counts["pending"] == 3 and counts["approved"] == 0
    assert generate_all(c, cid)["counts"]["ready"] == 3


def test_rewrite_all_never_touches_sent_emails(ai, fake_gmail, monkeypatch):
    import backend.routes.email_routes as er
    monkeypatch.setattr(er, "send_bulk_emails", lambda emails, attachments=None: [
        {"recipient": e["recipient"], "status": "sent", "gmail_message_id": "m", "thread_id": "t", "error": None} for e in emails])
    c = new_client("sr@x.com")
    cid = _ready_and_approved(c, ai)
    c.post(f"/api/smartreach/campaigns/{cid}/send", json={"confirm": True})
    assert c.post(f"/api/smartreach/campaigns/{cid}/rewrite-all").json()["reset"] == 0


FILE = {"filename": "cv.pdf", "mime_type": "application/pdf", "content_base64": base64.b64encode(b"%PDF-1.4 resume").decode()}


def test_attachments_are_optional_listed_without_content_and_editable(ai):
    c = new_client("sr@x.com")
    assert make_campaign(c)["campaign"]["attachments"] == []                      # optional
    parsed = c.post("/api/smartreach/parse", json={"filename": "l.csv", "content_base64": b64(CSV)}).json()
    r = c.post("/api/smartreach/campaigns", json={"name": "With cv", "rows": parsed["rows"], "mapping": parsed["suggested_mapping"],
                                                  "objective": "Looking for AI Engineer roles please.", "attachments": [FILE]}).json()
    cid = r["campaign"]["id"]
    assert r["campaign"]["attachments"] == [{"filename": "cv.pdf", "size": 15}]
    assert "content_base64" not in json.dumps(c.get(f"/api/smartreach/campaigns/{cid}").json())
    r = c.patch(f"/api/smartreach/campaigns/{cid}", json={"remove_attachments": ["cv.pdf"], "add_attachments": [{**FILE, "filename": "portfolio.pdf"}]}).json()
    assert [a["filename"] for a in r["campaign"]["attachments"]] == ["portfolio.pdf"]


def test_attachment_limits(ai):
    c = new_client("sr@x.com")
    cid = make_campaign(c)["campaign"]["id"]
    many = [{**FILE, "filename": f"f{i}.pdf"} for i in range(6)]
    assert c.patch(f"/api/smartreach/campaigns/{cid}", json={"add_attachments": many}).status_code == 422
    assert c.patch(f"/api/smartreach/campaigns/{cid}", json={"add_attachments": [{**FILE, "content_base64": "!!notbase64"}]}).status_code == 422
    from backend.routes import smartreach_routes as rt
    big = {**FILE, "content_base64": base64.b64encode(b"x" * (rt.MAX_ATTACHMENT_BYTES + 1)).decode()}
    assert c.patch(f"/api/smartreach/campaigns/{cid}", json={"add_attachments": [big]}).status_code == 422


def test_attachments_go_out_with_send_and_schedule(ai, fake_gmail, monkeypatch):
    import backend.routes.email_routes as er
    seen = []

    def spy(emails, attachments=None):
        seen.append(attachments)
        return [{"recipient": e["recipient"], "status": "sent", "gmail_message_id": "m", "thread_id": "t", "error": None} for e in emails]
    monkeypatch.setattr(er, "send_bulk_emails", spy)
    c = new_client("sr@x.com")
    cid = _ready_and_approved(c, ai)
    c.patch(f"/api/smartreach/campaigns/{cid}", json={"add_attachments": [FILE]})
    c.post(f"/api/smartreach/campaigns/{cid}/send", json={"confirm": True})
    assert seen and seen[0][0]["filename"] == "cv.pdf"

    c2 = new_client("sr2@x.com")
    cid2 = _ready_and_approved(c2, ai)
    c2.patch(f"/api/smartreach/campaigns/{cid2}", json={"add_attachments": [FILE]})
    r = c2.post(f"/api/smartreach/campaigns/{cid2}/schedule", json={"confirm": True, "scheduled_at": "2030-01-01T09:00", "timezone": "UTC"}).json()
    assert r["scheduled"] == 3
    db = SessionLocal()
    rows = db.query(ScheduledEmail).filter_by(owner_email="sr2@x.com").all()
    assert rows and all("cv.pdf" in (x.attachment_names or "") for x in rows)
    db.close()


# ---------------------------------------------------------------- awkward real-world files

def test_name_and_angle_brackets_mailto_and_title_row_are_understood():
    d = svc.parse_file("x.csv", b"My contacts\nName,Email\nA,Rahul K <rahul@x.com>\nB,mailto:b@x.com\n,\"Priya P\" <p@x.com>\n")
    assert d["columns"] == ["Name", "Email"]
    b = svc.build_recipients(d["rows"], d["suggested_mapping"], [])
    assert [(v["email"], v["name"]) for v in b["valid"]] == [("rahul@x.com", "A"), ("b@x.com", "B"), ("p@x.com", "Priya P")]
    assert not b["invalid"]


def test_address_only_column_is_found_when_headers_are_unhelpful():
    d = svc.parse_file("x.csv", b"Who,Where\nRahul,Rahul <rahul@x.com>\nPriya,priya@x.com\n")
    assert d["suggested_mapping"]["email"] == "Where"
