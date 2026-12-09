"""Analytics insights: period comparison, unanswered, failure analysis, recommendations, AI insights."""
from datetime import datetime, timedelta

import pytest

from backend import insights_service as ins
from backend.database import SessionLocal
from backend.models import Email, EmailCampaign, FollowUpSequence
from .conftest import new_client

NOW = datetime.utcnow()


def _campaign(db, owner, name="Camp"):
    c = EmailCampaign(name=name, subject="s", body_template="", owner_email=owner)
    db.add(c)
    db.flush()
    return c


def add_email(db, camp, owner, days_ago=1, to="x@y.com", status="sent", replied_after_h=None, bounced=False,
              reason=None, error=None, thread="t1", subject="Hello", **kw):
    sent = NOW - timedelta(days=days_ago)
    e = Email(campaign_id=camp.id, recipient_email=to, recipient_name="X", subject=subject, body="b", status=status,
              sent_at=sent, owner_email=owner, sender_email=owner, thread_id=thread, gmail_message_id="m" + to,
              error_message=error, **kw)
    if replied_after_h is not None:
        e.replied_at = sent + timedelta(hours=replied_after_h)
    if bounced:
        e.bounced_at, e.bounce_reason = sent + timedelta(minutes=5), reason
    db.add(e)
    db.flush()
    return e


@pytest.fixture
def db():
    s = SessionLocal()
    yield s
    s.close()


# ---------------------------------------------------------------- 1. comparison

def test_compare_uses_previous_equivalent_range_and_never_divides_by_zero(db):
    o = "cmp@example.com"
    c = _campaign(db, o)
    for i in range(4):                                   # current 7d: 4 sent, 2 replied
        add_email(db, c, o, days_ago=1 + i * 0.5, to=f"c{i}@y.com", thread=f"c{i}", replied_after_h=3 if i < 2 else None)
    for i in range(2):                                   # previous 7d: 2 sent, 0 replied, 1 bounced
        add_email(db, c, o, days_ago=9 + i, to=f"p{i}@y.com", thread=f"p{i}", bounced=(i == 0), reason="x")
    db.commit()
    r = new_client(o).get("/api/analytics/compare?range=7d&tz=UTC").json()
    m = r["metrics"]
    assert m["sent"]["current"] == 4 and m["sent"]["previous"] == 2 and m["sent"]["change_pct"] == 100.0
    assert m["replied"]["previous"] == 0 and m["replied"]["change_pct"] is None      # no invented % from zero
    assert m["bounce_rate"]["previous"] == 50.0 and m["bounce_rate"]["current"] == 0.0
    assert m["bounce_rate"]["tone"] == "good"                                        # lower bounce rate is good
    assert r["comparable"] is True
    assert r["previous_range"]["end"] < r["current_range"]["start"]


def test_compare_with_no_previous_data_says_so(db):
    o = "cmp2@example.com"
    c = _campaign(db, o)
    add_email(db, c, o, days_ago=1)
    db.commit()
    r = new_client(o).get("/api/analytics/compare?range=7d").json()
    assert r["comparable"] is False and "previous period" in r["note"]
    assert r["metrics"]["sent"]["change_pct"] is None


def test_compare_rejects_bad_custom_range():
    c = new_client("cmp3@example.com")
    assert c.get("/api/analytics/compare?range=custom&start=2026-02-01&end=2026-01-01").status_code == 422


# ---------------------------------------------------------------- 2. unanswered

def test_unanswered_sections_and_filters(db):
    o = "un@example.com"
    c = _campaign(db, o)
    old = add_email(db, c, o, days_ago=10, to="old@y.com", thread="t-old", subject="Proposal")
    add_email(db, c, o, days_ago=1, to="new@y.com", thread="t-new", subject="Hi")
    add_email(db, c, o, days_ago=2, to="done@y.com", thread="t-done", replied_after_h=4)
    add_email(db, c, o, days_ago=2, to="bad@y.com", thread="t-bad", bounced=True, reason="x")
    seq = FollowUpSequence(source_type="send", source_email_id=old.id, recipient_email="old@y.com", recipient_name="O",
                           original_subject="Proposal", original_body="b", thread_id="t-old",
                           original_sent_at=NOW - timedelta(days=10), wait_hours=48, max_follow_ups=2, interval_hours=72,
                           status="waiting", next_action_at=NOW - timedelta(hours=30), owner_email=o)
    db.add(seq)
    db.commit()
    cl = new_client(o)
    r = cl.get("/api/analytics/unanswered?section=awaiting&range=30d").json()
    assert r["counts"] == {"awaiting": 2, "overdue": 1, "due": 1, "replied": 1}
    assert [i["recipient"] for i in r["items"]] == ["old@y.com", "new@y.com"]            # oldest first; bounced excluded
    assert r["items"][0]["followup"]["status"] == "waiting"
    assert r["items"][0]["gmail_url"].endswith("#all/t-old")
    assert [i["recipient"] for i in cl.get("/api/analytics/unanswered?min_age_days=5").json()["items"]] == ["old@y.com"]
    assert [i["recipient"] for i in cl.get("/api/analytics/unanswered?q=PROPOS").json()["items"]] == ["old@y.com"]
    od = cl.get("/api/analytics/unanswered?section=overdue").json()["items"]
    assert od[0]["thread_id"] == "t-old" and od[0]["overdue_hours"] >= 29
    assert cl.get("/api/analytics/unanswered?section=replied").json()["items"][0]["recipient"] == "done@y.com"
    assert cl.get("/api/analytics/unanswered?section=bogus").status_code == 422


def test_unanswered_is_isolated_between_users(db):
    c = _campaign(db, "iso-a@example.com")
    add_email(db, c, "iso-a@example.com", days_ago=3, to="secret@y.com")
    db.commit()
    other = new_client("iso-b@example.com").get("/api/analytics/unanswered").json()
    assert other["items"] == [] and other["counts"]["awaiting"] == 0


# ---------------------------------------------------------------- 3. failures

@pytest.mark.parametrize("text,expected", [
    ("550 5.1.1 The email account that you tried to reach does not exist", "invalid_address"),
    ("Domain not found", "domain_problem"),
    ("552 5.2.2 mailbox full", "mailbox_full"),
    ("550 5.7.1 message rejected as spam", "blocked"),
    ("Message size exceeds limit 5.3.4", "message_too_large"),
    ("userRateLimitExceeded", "rate_limited"),
    ("invalid_grant: token expired", "auth_permission"),
    ("421 4.7.0 try again later", "temporary"),
    ("something odd happened", "other"),
    ("", "no_reason"), (None, "no_reason"),
])
def test_reason_classification(text, expected):
    assert ins.classify_reason(text) == expected


def test_failure_analysis_counts_only_real_reasons(db):
    o = "fail@example.com"
    c = _campaign(db, o)
    add_email(db, c, o, to="a@y.com", thread="a", bounced=True, reason="550 5.1.1 user unknown for a@y.com")
    add_email(db, c, o, to="b@y.com", thread="b", bounced=True, reason="550 5.1.1 user unknown for b@y.com")
    add_email(db, c, o, to="c@y.com", thread="c", bounced=True, reason=None)
    add_email(db, c, o, to="d@y.com", thread=None, status="failed", error="userRateLimitExceeded")
    add_email(db, c, o, to="e@y.com", thread="e")
    db.commit()
    r = new_client(o).get("/api/analytics/failures?range=30d").json()
    assert r["totals"]["problems"] == 4 and r["totals"]["bounced"] == 3 and r["totals"]["failed"] == 1
    cats = {c["key"]: c for c in r["by_category"]}
    assert cats["invalid_address"]["count"] == 2 and cats["invalid_address"]["pct"] == 50.0
    assert cats["no_reason"]["count"] == 1 and cats["rate_limited"]["failed"] == 1
    assert r["unexplained"] == 1
    assert r["top_reasons"][0]["count"] == 2 and "<address>" in r["top_reasons"][0]["reason"]   # same reason grouped


def test_failure_analysis_empty_state():
    r = new_client("fail-empty@example.com").get("/api/analytics/failures").json()
    assert r["totals"]["problems"] == 0 and r["by_category"] == [] and r["top_reasons"] == []


# ---------------------------------------------------------------- 4. recommendations

def test_recommendations_exclude_replied_scheduled_bounced_and_duplicates(db):
    o = "rec@example.com"
    c = _campaign(db, o)
    ready = add_email(db, c, o, days_ago=6, to="ready@y.com", thread="r1")
    add_email(db, c, o, days_ago=1, to="early@y.com", thread="r2")                         # not due yet
    add_email(db, c, o, days_ago=6, to="replied@y.com", thread="r3", replied_after_h=5)
    sched = add_email(db, c, o, days_ago=6, to="sched@y.com", thread="r4")
    db.add(FollowUpSequence(source_type="send", source_email_id=sched.id, recipient_email="sched@y.com",
                            recipient_name="S", original_subject="s", original_body="b", thread_id="r4",
                            original_sent_at=NOW - timedelta(days=6), wait_hours=48, max_follow_ups=2,
                            interval_hours=72, status="waiting", next_action_at=NOW + timedelta(days=1), owner_email=o))
    add_email(db, c, o, days_ago=6, to="bounced@y.com", thread="r5", bounced=True, reason="x")
    add_email(db, c, o, days_ago=8, to="dup@y.com", thread="r6a")                          # older to same person ...
    add_email(db, c, o, days_ago=7, to="dup@y.com", thread="r6b")                          # ... newer wins
    add_email(db, c, o, days_ago=9, to="elsewhere@y.com", thread="r7")
    add_email(db, c, o, days_ago=2, to="elsewhere@y.com", thread="r8", replied_after_h=1)  # replied to another email
    add_email(db, c, o, days_ago=40, to="stale@y.com", thread="r9")
    add_email(db, c, o, days_ago=6, to="nothread@y.com", thread=None)
    db.commit()
    from backend.user_context import as_user
    with as_user(o):
        r = ins.recommendations(db, check_access=False)
    people = {x["recipient"]: x for x in r["recommendations"]}
    assert set(people) == {"ready@y.com", "early@y.com", "dup@y.com"}
    assert people["ready@y.com"]["ready_now"] is True and people["early@y.com"]["ready_now"] is False
    assert people["dup@y.com"]["email_id"] > 0
    sk = r["skipped"]
    assert sk["already_replied"] >= 1 and sk["already_has_followup"] == 1 and sk["bounced"] == 1
    assert sk["recipient_replied_elsewhere"] == 1 and sk["too_old"] == 1 and sk["no_thread"] == 1
    assert sk["newer_email_to_same_person"] == 1
    assert r["recommendations"][0]["ready_now"] is True                  # ready ones first
    assert "Default of 3 days" in r["basis"]                             # not enough replies to learn from


def test_recommendation_timing_is_learned_from_own_replies(db):
    o = "learn@example.com"
    c = _campaign(db, o)
    for i in range(6):                                                   # replies after 20h -> 1 day
        add_email(db, c, o, days_ago=10 + i, to=f"l{i}@y.com", thread=f"l{i}", replied_after_h=20)
    db.commit()
    from backend.user_context import as_user
    with as_user(o):
        r = ins.recommendations(db, check_access=False)
    assert r["wait_days"] == 1 and "based on 6 replies" in r["basis"]


def test_recommendations_need_read_access():
    r = new_client("rec-sendonly@example.com").get("/api/analytics/recommendations").json()
    assert r["reliable"] is False and r["recommendations"] == [] and "read access" in r["message"]


def test_schedule_followup_from_recommendation(db, monkeypatch):
    from backend.routes import analytics_routes as ar
    o = "rec-act@example.com"
    c = _campaign(db, o)
    e = add_email(db, c, o, days_ago=5, to="z@y.com", thread="tz")
    done = add_email(db, c, o, days_ago=5, to="r@y.com", thread="tr", replied_after_h=2)
    db.commit()
    made = {}

    class Seq:
        id, status = 99, "waiting"
        next_action_at = NOW

    monkeypatch.setattr("backend.followup_service.create_followup_sequence", lambda db, **kw: made.update(kw) or Seq())
    monkeypatch.setattr("backend.gmail_auth.ensure_read_access", lambda: None)
    cl = new_client(o)
    r = cl.post(f"/api/analytics/recommendations/{e.id}/follow-up")
    assert r.status_code == 200, r.text
    assert made["thread_id"] == "tz" and made["max_follow_ups"] == 2 and made["wait_hours"] == 72
    assert cl.post(f"/api/analytics/recommendations/{done.id}/follow-up").status_code == 409     # already replied
    assert new_client("someone-else@example.com").post(f"/api/analytics/recommendations/{e.id}/follow-up").status_code == 404


# ---------------------------------------------------------------- 5. AI insights

def _seed_enough(db, o, n=12):
    c = _campaign(db, o, "Newsletter")
    for i in range(n):
        add_email(db, c, o, days_ago=1 + i * 0.3, to=f"n{i}@y.com", thread=f"n{i}", replied_after_h=2 if i < 2 else None,
                  bounced=(i in (5, 6)), reason="550 5.1.1 user unknown")
    good = _campaign(db, o, "Good one")
    for i in range(6):
        add_email(db, good, o, days_ago=1 + i * 0.2, to=f"g{i}@y.com", thread=f"g{i}", replied_after_h=1 if i < 5 else None)
    db.commit()


def test_ai_insights_refuses_when_data_is_too_thin(monkeypatch):
    called = []
    monkeypatch.setattr("backend.gemini_service._tracked_invoke", lambda *a: called.append(1))
    r = new_client("ai-thin@example.com").post("/api/analytics/ai-insights", json={"range": "30d"}).json()
    assert r["insufficient"] is True and "at least 10" in r["message"] and called == []     # no AI call, no made-up insights


def test_ai_insights_are_grounded_and_filtered(db, monkeypatch):
    o = "ai-ok@example.com"
    _seed_enough(db, o)

    class R:
        content = '```json\n{"summary":"Replies are concentrated in one campaign.","observations":[{"text":"Newsletter has bounces","evidence":"2 bounced"}],' \
                  '"weak_campaigns":[{"name":"Newsletter","reason":"low replies","suggestion":"clean the list"},' \
                  '{"name":"Invented Campaign","reason":"x","suggestion":"y"}],"suggestions":["Remove invalid addresses"]}\n```'

    prompts = []
    monkeypatch.setattr("backend.gemini_service._tracked_invoke", lambda feature, p: prompts.append(p) or R())
    cl = new_client(o)
    r = cl.post("/api/analytics/ai-insights", json={"range": "30d"}).json()
    assert r["insufficient"] is False
    names = [w["name"] for w in r["report"]["weak_campaigns"]]
    assert "Invented Campaign" not in names                      # the AI can't name campaigns that aren't in the data
    assert "Newsletter" in [w["campaign"] for w in r["facts"]["weak_campaigns"]]
    assert "Good one" not in [w["campaign"] for w in r["facts"]["weak_campaigns"]]
    assert '"weak_campaigns"' in prompts[0] and "Never invent numbers" in prompts[0]
    r2 = cl.post("/api/analytics/ai-insights", json={"range": "30d"}).json()
    assert r2["cached"] is True and len(prompts) == 1             # cached: no second AI call
    assert cl.post("/api/analytics/ai-insights", json={"range": "30d", "force": True}).json()["cached"] is False


def test_ai_failure_is_a_clean_error(db, monkeypatch):
    o = "ai-err@example.com"
    _seed_enough(db, o)
    monkeypatch.setattr("backend.gemini_service._tracked_invoke", lambda *a: (_ for _ in ()).throw(RuntimeError("quota")))
    r = new_client(o).post("/api/analytics/ai-insights", json={"range": "30d", "force": True})
    assert r.status_code == 502 and "AI insights failed" in r.text


def test_facts_data_checks_are_deterministic(db):
    o = "facts@example.com"
    _seed_enough(db, o)
    from backend.user_context import as_user
    with as_user(o):
        f = ins.build_facts(db, "30d", None, None, "UTC")
    assert f["totals"]["sent"] == 18 and f["totals"]["bounced"] == 2
    assert any("Bounce rate is" in c for c in f["data_checks"])


def test_insight_endpoints_require_sign_in(client):
    for path in ("compare", "unanswered", "failures", "recommendations"):
        assert client.get(f"/api/analytics/{path}").status_code in (401, 403), path
    assert client.post("/api/analytics/ai-insights", json={}).status_code in (401, 403)
