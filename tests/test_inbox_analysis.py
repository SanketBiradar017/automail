"""Inbox Analysis: deadline urgency, sync without duplicates, categories, filters, full-email view, isolation."""
import base64
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend import inbox_analysis_service as svc
from backend.database import SessionLocal
from backend.models import InboxMessage
from .conftest import new_client

NOW = datetime(2026, 12, 9, 10, 0, 0)         # naive UTC "now" for pure urgency tests
UTC = svc.tz_of("UTC")


def row(deadline_in_h=None, kind="deadline", action=True, reply=False, low=False, status="done", all_day=False, text="by EOD"):
    return SimpleNamespace(analysis_status=status, deadline_at=None if deadline_in_h is None else NOW + timedelta(hours=deadline_in_h),
                           deadline_kind=kind, deadline_text=text, deadline_all_day=all_day, action_required=action,
                           reply_required=reply, low_priority=low, important=False, is_meeting=kind in svc.MEETING_KINDS)


# ---------------------------------------------------------------- urgency rules

@pytest.mark.parametrize("hours,expected", [(2, "critical"), (24, "critical"), (25, "high"), (48, "high"), (49, "medium"),
                                            (120, "medium"), (121, "low"), (24 * 20, "low")])
def test_deadline_bands(hours, expected):
    assert svc.urgency(row(hours), NOW, UTC)["level"] == expected


def test_overdue_with_action_is_critical_without_action_is_low():
    assert svc.urgency(row(-30, action=True), NOW, UTC)["level"] == "critical"
    assert svc.urgency(row(-30, reply=True, action=False), NOW, UTC)["level"] == "critical"
    assert svc.urgency(row(-30, action=False), NOW, UTC)["level"] == "low"


def test_no_deadline_is_low_even_if_brand_new():
    u = svc.urgency(row(None, action=True), NOW, UTC)
    assert u["level"] == "low" and "No deadline" in u["reason"] and u["days_remaining"] is None


def test_past_meeting_is_not_critical_and_promo_deadline_is_low():
    assert svc.urgency(row(-5, kind="meeting", action=False), NOW, UTC)["level"] == "low"
    assert svc.urgency(row(10, kind="deadline", action=False, low=True, text="sale ends tonight"), NOW, UTC)["level"] == "low"
    assert svc.urgency(row(10, kind="meeting", action=False), NOW, UTC)["level"] == "critical"   # a meeting in 10h matters


def test_unanalysed_has_no_level():
    assert svc.urgency(row(5, status="pending"), NOW, UTC)["level"] is None


def test_urgency_recalculates_as_time_passes():
    r = row(100)
    assert svc.urgency(r, NOW, UTC)["level"] == "medium"
    assert svc.urgency(r, NOW + timedelta(hours=60), UTC)["level"] == "high"
    assert svc.urgency(r, NOW + timedelta(hours=90), UTC)["level"] == "critical"
    assert svc.urgency(r, NOW + timedelta(hours=110), UTC)["level"] == "critical"   # now overdue and still needs action


def test_days_remaining_uses_users_timezone():
    # 23:30 UTC on the 9th is already the 10th in Kolkata (UTC+5:30) -> deadline at 20:00 UTC on the 10th is the 11th there... compare days
    r = row(None)
    r.deadline_at = datetime(2026, 12, 10, 20, 0)
    now = datetime(2026, 12, 9, 23, 30)
    assert svc.urgency(r, now, UTC)["days_remaining"] == 1
    assert svc.urgency(r, now, svc.tz_of("Asia/Kolkata"))["days_remaining"] == 1        # 10th 01:30 -> 11th 01:30 local
    r.deadline_at = datetime(2026, 12, 10, 1, 0)
    assert svc.urgency(r, now, UTC)["days_remaining"] == 1
    assert svc.urgency(r, now, svc.tz_of("Asia/Kolkata"))["days_remaining"] == 0         # both on the 10th locally


# ---------------------------------------------------------------- analysis cleaning

def test_deadline_must_be_quoted_from_the_email():
    tz = svc.tz_of("UTC")
    raw = {"deadline": {"datetime": "2026-12-10T17:00", "text": "by Thursday 5pm", "kind": "deadline"}}
    ok = svc.clean_analysis(raw, "Report", "Please send it by Thursday 5pm.", tz, NOW)
    assert ok["deadline_at"] == datetime(2026, 12, 10, 17, 0)
    made_up = svc.clean_analysis(raw, "Report", "Please send it when you can.", tz, NOW)
    assert made_up["deadline_at"] is None and made_up["deadline_text"] is None


def test_date_only_means_end_of_local_day_converted_to_utc():
    tz = svc.tz_of("Asia/Kolkata")
    a = svc.clean_analysis({"deadline": {"datetime": "2026-12-12T00:00", "date_only": True, "text": "by 12 Dec", "kind": "payment"}},
                           "Invoice", "Pay by 12 Dec", tz, NOW)
    assert a["deadline_at"] == datetime(2026, 12, 12, 18, 29) and a["deadline_all_day"] and a["deadline_kind"] == "payment"


def test_implausible_or_malformed_deadlines_are_dropped():
    tz = svc.tz_of("UTC")
    for dt in ("2099-01-01T10:00", "not a date", "2020-01-01T10:00"):
        a = svc.clean_analysis({"deadline": {"datetime": dt, "text": "soon"}}, "s", "soon", tz, NOW)
        assert a["deadline_at"] is None


def test_sanitizer_strips_active_content():
    out = svc.sanitize_html('<p onclick="x()">Hi<script>alert(1)</script><a href="javascript:bad()">l</a>'
                            '<iframe src=x></iframe><img src="javascript:x"><div style="background:url(http://e/t)">ok</div>')
    for bad in ("onclick", "<script", "alert", "javascript:", "<iframe", "url("):
        assert bad not in out
    assert "ok" in out and "Hi" in out


# ---------------------------------------------------------------- gmail fakes

def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode()


def msg(mid, subject="Hello", frm="Ann <ann@x.com>", body="Hi there", ms=None, labels=("INBOX",), html=None, attachments=()):
    ms = ms or int(datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc).timestamp() * 1000)
    parts = [{"mimeType": "text/plain", "body": {"data": b64(body)}}]
    if html:
        parts.append({"mimeType": "text/html", "body": {"data": b64(html)}})
    for i, name in enumerate(attachments):
        parts.append({"mimeType": "application/pdf", "filename": name, "body": {"attachmentId": f"att{i}", "size": 10}})
    return {"id": mid, "threadId": "t" + mid, "internalDate": str(ms), "labelIds": list(labels), "snippet": body[:60],
            "payload": {"headers": [{"name": "From", "value": frm}, {"name": "To", "value": "me@x.com"}, {"name": "Subject", "value": subject}],
                        "mimeType": "multipart/alternative", "parts": parts}}


class FakeInbox:
    """What Gmail returns. Pages of 2 ids so pagination is exercised."""
    def __init__(self, messages, unread=()):
        self.messages, self.unread = {m["id"]: m for m in messages}, set(unread)
        for i in self.unread:                       # real Gmail also reports UNREAD in labelIds
            self.messages[i]["labelIds"] = list(self.messages[i]["labelIds"]) + ["UNREAD"]
        self.fetched = []

    def install(self, monkeypatch):
        monkeypatch.setattr(svc, "_service", lambda: object())
        monkeypatch.setattr(svc, "PAGE_SIZE", 2)

        def list_ids(_s, query, token):
            ids = [i for i in self.messages if "is:unread" not in query or i in self.unread]
            start = int(token or 0)
            nxt = str(start + 2) if start + 2 < len(ids) else None
            return ids[start:start + 2], nxt
        monkeypatch.setattr(svc, "_list_ids", list_ids)

        def fetch(_s, ids):
            self.fetched.extend(ids)
            return [self.messages[i] for i in ids if i in self.messages]
        monkeypatch.setattr(svc, "_fetch_full", fetch)
        return self


def sync_all(c, days=30):
    token, started, total_new = None, None, 0
    for _ in range(20):
        r = c.post("/api/inbox-analysis/sync", json={"days": days, "page_token": token, "started_at": started}).json()
        started, token = r["started_at"], r["next_page_token"]
        total_new += r["new"]
        if r["done"]:
            return total_new
    raise AssertionError("sync never finished")


def analyze_all(c):
    for _ in range(10):
        r = c.post("/api/inbox-analysis/analyze", json={"tz": "UTC"}).json()
        if not r["remaining"]:
            return r
    raise AssertionError


def ai_for(table):
    """Fake model keyed on the email subject found in the prompt."""
    def fake(prompt):
        for subject, out in table.items():
            if f"Subject: {subject}\n" in prompt:
                return json.dumps(out)
        return json.dumps({"summary": "Nothing special.", "intent": "other"})
    return fake


RECENT = int((datetime.utcnow() - timedelta(hours=3)).replace(tzinfo=timezone.utc).timestamp() * 1000)


def inbox_fixture(monkeypatch):
    soon = (datetime.utcnow() + timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M")
    later = (datetime.utcnow() + timedelta(days=4)).strftime("%Y-%m-%dT%H:%M")
    msgs = [
        msg("m1", "Send the report", "Boss <boss@x.com>", "Please send the report by end of day today.", RECENT),
        msg("m2", "Team sync", "Cal <cal@x.com>", "Meeting invite: sync on Friday at 3pm in room 4.", RECENT - 1000),
        msg("m3", "Weekly newsletter", "News <news@x.com>", "Ten tips for gardening.", RECENT - 2000),
        msg("m4", "Question about invoice", "Eve <eve@x.com>", "Could you confirm the invoice amount? Reply when you can.", RECENT - 3000),
        msg("m5", "Contract review", "Legal <legal@x.com>", "Review the contract by next Tuesday please.", RECENT - 4000),
    ]
    FakeInbox(msgs, unread={"m1", "m4"}).install(monkeypatch)
    monkeypatch.setattr(svc, "_invoke", ai_for({
        "Send the report": {"summary": "Boss wants the report today.", "intent": "request", "action_required": True, "important": True,
                            "deadline": {"datetime": soon, "text": "by end of day today", "kind": "deadline"},
                            "tasks": [{"task": "Send the report"}]},
        "Team sync": {"summary": "Sync invite.", "intent": "meeting_invite", "meeting": {"is_meeting": True, "when": "Friday 3pm", "where": "room 4"},
                      "important": True, "reply_required": True,
                      "deadline": {"datetime": later, "text": "Friday at 3pm", "kind": "meeting"}},
        "Weekly newsletter": {"summary": "Gardening tips.", "intent": "newsletter", "low_priority": True},
        "Question about invoice": {"summary": "Eve asks about an invoice.", "intent": "question", "reply_required": True},
        "Contract review": {"summary": "Review a contract.", "intent": "task", "action_required": True,
                            "deadline": {"datetime": later, "text": "by next Tuesday", "kind": "deadline"}},
    }))


# ---------------------------------------------------------------- sync

def test_sync_paginates_and_never_duplicates(monkeypatch):
    c = new_client("ia@x.com", read=True)
    fake = FakeInbox([msg(f"m{i}") for i in range(5)]).install(monkeypatch)
    assert sync_all(c) == 5
    assert sync_all(c) == 0                               # second run: nothing re-fetched
    assert len(fake.fetched) == 5
    db = SessionLocal()
    assert db.query(InboxMessage).count() == 5
    first = db.query(InboxMessage).filter_by(gmail_message_id="m0").one()
    assert first.thread_id == "tm0" and first.gmail_message_id == "m0"
    db.close()


def test_sync_tracks_unread_and_removed_from_inbox(monkeypatch):
    c = new_client("ia@x.com", read=True)
    fake = FakeInbox([msg(f"m{i}", ms=RECENT - i) for i in range(4)], unread={"m1"}).install(monkeypatch)
    sync_all(c)
    s = c.get("/api/inbox-analysis/emails?read=unread").json()
    assert [e["subject"] for e in s["emails"]] and s["total"] == 1
    del fake.messages["m3"]; fake.unread = set()          # archived in Gmail, and everything read
    sync_all(c)
    assert c.get("/api/inbox-analysis/emails?read=unread").json()["total"] == 0
    assert c.get("/api/inbox-analysis/emails").json()["total"] == 3


def test_gmail_failure_is_a_clear_502(monkeypatch):
    c = new_client("ia@x.com", read=True)
    monkeypatch.setattr(svc, "_service", lambda: (_ for _ in ()).throw(RuntimeError("network down")))
    r = c.post("/api/inbox-analysis/sync", json={})
    assert r.status_code == 502 and "Could not reach Gmail" in r.json()["detail"]


def test_send_only_account_is_told_to_grant_read_access():
    c = new_client("ia@x.com", read=False)
    r = c.post("/api/inbox-analysis/sync", json={})
    assert r.status_code == 403 and r.json()["code"] == "read_scope_required"


# ---------------------------------------------------------------- analysis + categories

def test_categories_are_unique_counts_and_overlap(monkeypatch):
    c = new_client("ia@x.com", read=True)
    inbox_fixture(monkeypatch)
    sync_all(c)
    before = c.get("/api/inbox-analysis/summary").json()
    assert before["total"] == 5 and before["pending"] == 5 and before["categories"]["urgent"] == 0
    analyze_all(c)
    s = c.get("/api/inbox-analysis/summary").json()
    cat = s["categories"]
    assert s["total"] == 5 and s["analyzed"] == 5 and s["pending"] == 0
    assert cat["urgent"] == 1                  # only "report today" is due within a day
    assert cat["important"] == 2 and cat["needs_reply"] == 2 and cat["meetings"] == 1
    assert cat["action"] == 2 and cat["low_priority"] == 1
    assert sum(s["urgency"].values()) == 5 and s["urgency"]["critical"] == 1 and s["urgency"]["medium"] == 2 and s["urgency"]["low"] == 2
    # every count leads to exactly that many real emails
    for key in ("urgent", "important", "needs_reply", "meetings", "action", "low_priority"):
        r = c.get(f"/api/inbox-analysis/emails?category={key}").json()
        assert r["total"] == cat[key] == len({e["id"] for e in r["emails"]})
    team = next(e for e in c.get("/api/inbox-analysis/emails").json()["emails"] if e["subject"] == "Team sync")
    assert set(team["categories"]) == {"important", "needs_reply", "meetings"}          # one email, several categories


def test_new_mail_without_deadline_is_low_and_not_urgent(monkeypatch):
    c = new_client("ia@x.com", read=True)
    inbox_fixture(monkeypatch)
    sync_all(c); analyze_all(c)
    q = next(e for e in c.get("/api/inbox-analysis/emails").json()["emails"] if e["subject"] == "Question about invoice")
    assert q["urgency"]["level"] == "low" and q["urgency"]["deadline_at"] is None and "No deadline" in q["urgency"]["reason"]


def test_urgency_fields_on_listed_email(monkeypatch):
    c = new_client("ia@x.com", read=True)
    inbox_fixture(monkeypatch)
    sync_all(c); analyze_all(c)
    e = c.get("/api/inbox-analysis/emails?urgency=critical").json()["emails"][0]
    u = e["urgency"]
    assert e["subject"] == "Send the report" and u["level"] == "critical" and u["deadline_text"] == "by end of day today"
    assert u["deadline_at"] and u["hours_remaining"] is not None and u["days_remaining"] in (0, 1) and u["reason"] and u["due_label"]


def test_analysis_failure_is_retried_then_reported(monkeypatch):
    c = new_client("ia@x.com", read=True)
    FakeInbox([msg("m1")]).install(monkeypatch)
    sync_all(c)
    monkeypatch.setattr(svc, "_invoke", lambda p: (_ for _ in ()).throw(RuntimeError("quota")))
    for _ in range(4):
        r = c.post("/api/inbox-analysis/analyze", json={"tz": "UTC"}).json()
    assert r["remaining"] == 0 and c.get("/api/inbox-analysis/summary").json()["failed"] == 1
    monkeypatch.setattr(svc, "_invoke", lambda p: json.dumps({"summary": "ok", "intent": "other"}))
    assert c.get("/api/inbox-analysis/summary").json()["analyzed"] == 0


# ---------------------------------------------------------------- search & filters

def test_search_filter_and_sort(monkeypatch):
    c = new_client("ia@x.com", read=True)
    inbox_fixture(monkeypatch)
    sync_all(c); analyze_all(c)
    g = lambda qs: c.get("/api/inbox-analysis/emails?" + qs).json()
    assert [e["subject"] for e in g("q=gardening")["emails"]] == ["Weekly newsletter"]          # body text
    assert [e["subject"] for e in g("q=legal@x.com")["emails"]] == ["Contract review"]          # sender
    assert g("q=invoice")["total"] == 1 and g("q=zzzzz")["total"] == 0
    assert g("q=100%25")["total"] == 0                                                           # % is literal, not a wildcard
    assert g("read=unread")["total"] == 2 and g("read=read")["total"] == 3
    newest = [e["subject"] for e in g("sort=newest")["emails"]]
    assert newest == [e["subject"] for e in reversed(g("sort=oldest")["emails"])]
    prio = g("sort=priority")["emails"]
    assert prio[0]["subject"] == "Send the report" and prio[0]["urgency"]["level"] == "critical"
    today = datetime.utcnow().date()
    assert g(f"start={today - timedelta(days=1)}&end={today}")["total"] == 5
    assert g(f"start={today - timedelta(days=30)}&end={today - timedelta(days=20)}")["total"] == 0
    assert c.get("/api/inbox-analysis/emails?start=garbage").status_code == 422


# ---------------------------------------------------------------- one email

def _live(monkeypatch, **kw):
    import backend.routes.inbox_analysis_routes as r
    parsed = svc.parse_message(msg("m1", "Send the report", html='<p>Hello <b>world</b><script>x()</script></p>',
                                   attachments=("plan.pdf",), body="Please send the report by end of day today.", ms=RECENT))
    monkeypatch.setattr(r, "_live_message", lambda row: parsed)


def test_open_email_shows_full_details_analysis_and_safe_html(monkeypatch):
    c = new_client("ia@x.com", read=True)
    inbox_fixture(monkeypatch); sync_all(c); analyze_all(c)
    _live(monkeypatch)
    rid = next(e["id"] for e in c.get("/api/inbox-analysis/emails").json()["emails"] if e["subject"] == "Send the report")
    e = c.get(f"/api/inbox-analysis/emails/{rid}?tz=UTC").json()["email"]
    assert e["subject"] == "Send the report" and e["sender_email"] == "boss@x.com" and e["to"] == "me@x.com"
    assert "<b>world</b>" in e["html"] and "<script" not in e["html"] and "x()" not in e["html"]
    assert e["attachments"] == [{"index": 0, "filename": "plan.pdf", "mime_type": "application/pdf", "size": 10}]
    assert e["analysis"]["summary"] == "Boss wants the report today." and e["analysis"]["tasks"][0]["task"] == "Send the report"
    assert e["urgency"]["level"] == "critical" and e["gmail_message_id"] == "m1"


def test_open_email_when_gmail_copy_is_gone_falls_back_to_stored(monkeypatch):
    import backend.routes.inbox_analysis_routes as r
    c = new_client("ia@x.com", read=True)
    inbox_fixture(monkeypatch); sync_all(c); analyze_all(c)
    monkeypatch.setattr(r, "_live_message", lambda row: None)
    rid = c.get("/api/inbox-analysis/emails").json()["emails"][0]["id"]
    e = c.get(f"/api/inbox-analysis/emails/{rid}").json()["email"]
    assert e["gmail_unavailable"] is True and e["text"]


def test_opening_an_unanalysed_email_analyses_it_on_demand(monkeypatch):
    c = new_client("ia@x.com", read=True)
    inbox_fixture(monkeypatch); sync_all(c)
    _live(monkeypatch)
    rid = c.get("/api/inbox-analysis/emails").json()["emails"][0]["id"]
    e = c.get(f"/api/inbox-analysis/emails/{rid}").json()["email"]
    assert e["analysis"] is not None


def test_attachment_download_is_forced_download(monkeypatch):
    import backend.routes.inbox_analysis_routes as r
    c = new_client("ia@x.com", read=True)
    inbox_fixture(monkeypatch); sync_all(c)
    _live(monkeypatch)
    att = SimpleNamespace(get=lambda **kw: SimpleNamespace(execute=lambda: {"data": b64("PDFDATA")}))
    monkeypatch.setattr(svc, "_service", lambda: SimpleNamespace(users=lambda: SimpleNamespace(
        messages=lambda: SimpleNamespace(attachments=lambda: att))))
    rid = c.get("/api/inbox-analysis/emails").json()["emails"][0]["id"]
    res = c.get(f"/api/inbox-analysis/emails/{rid}/attachments/0")
    assert res.content == b"PDFDATA" and res.headers["content-disposition"].startswith("attachment")
    assert c.get(f"/api/inbox-analysis/emails/{rid}/attachments/5").status_code == 404


# ---------------------------------------------------------------- isolation

def test_users_never_see_each_others_mail(monkeypatch):
    a, b = new_client("a@x.com", read=True), new_client("b@x.com", read=True)
    inbox_fixture(monkeypatch); sync_all(a); analyze_all(a)
    assert b.get("/api/inbox-analysis/summary").json()["total"] == 0
    assert b.get("/api/inbox-analysis/emails").json()["total"] == 0
    rid = a.get("/api/inbox-analysis/emails").json()["emails"][0]["id"]
    assert b.get(f"/api/inbox-analysis/emails/{rid}").status_code == 404
    assert b.get(f"/api/inbox-analysis/emails/{rid}/attachments/0").status_code == 404
    assert sync_all(b) == 5                                  # same Gmail ids, separate rows for the other tenant
    assert SessionLocal().query(InboxMessage).count() == 10


def test_requires_sign_in(client):
    for path in ("/api/inbox-analysis/summary", "/api/inbox-analysis/emails"):
        assert client.get(path).status_code == 401
    assert client.post("/api/inbox-analysis/sync", json={}).status_code == 401
