"""Performance work must not change results: cache invalidation, query counts, indexes, compression."""
from datetime import datetime, timedelta

from sqlalchemy import event, inspect

from backend.database import SessionLocal, engine
from backend.models import Email, EmailCampaign, FollowUpSequence
from .conftest import new_client
from .test_insights import add_email, _campaign

U = "perf@x.com"


def _seed(n_camps=3, per=4):
    db = SessionLocal()
    for c in range(n_camps):
        camp = _campaign(db, U, f"C{c}")
        for i in range(per):
            add_email(db, camp, U, days_ago=1, to=f"p{c}{i}@y.com", status="failed" if i == 0 else "sent", thread=f"t{c}{i}")
    db.commit()
    db.close()


class _Count:
    def __enter__(self):
        self.n = 0
        event.listen(engine, "before_cursor_execute", self._f)
        return self

    def _f(self, *a, **k):
        self.n += 1

    def __exit__(self, *a):
        event.remove(engine, "before_cursor_execute", self._f)


def test_campaign_list_counts_and_constant_queries():
    c = new_client(U)
    _seed(n_camps=6, per=4)
    with _Count() as q:
        data = c.get("/api/email/campaigns").json()["campaigns"]
    assert len(data) == 6
    assert all(x["email_count"] == 4 and x["sent_count"] == 3 and x["failed_count"] == 1 for x in data)
    assert q.n <= 8, "campaign list must not query per campaign"


def test_campaign_list_empty_campaign_is_zero():
    c = new_client(U)
    db = SessionLocal(); _campaign(db, U, "Empty"); db.commit(); db.close()
    x = c.get("/api/email/campaigns").json()["campaigns"][0]
    assert (x["email_count"], x["sent_count"], x["failed_count"]) == (0, 0, 0)


def test_followup_list_uses_constant_queries_and_keeps_tracking():
    c = new_client(U)
    db = SessionLocal()
    camp = _campaign(db, U)
    for i in range(10):
        e = add_email(db, camp, U, to=f"f{i}@y.com", replied_after_h=1 if i == 0 else None)
        db.add(FollowUpSequence(owner_email=U, source_email_id=e.id, recipient_email=e.recipient_email, original_subject="s",
                                original_body="b", thread_id=e.thread_id, original_sent_at=e.sent_at, status="waiting",
                                next_action_at=datetime.utcnow() + timedelta(hours=i)))
    db.commit(); db.close()
    with _Count() as q:
        r = c.get("/api/followups").json()["followups"]
    assert len(r) == 10 and all(f["tracking"] for f in r)
    assert any(f["tracking"]["state"] == "replied" for f in r)
    assert q.n <= 8


def test_analytics_cache_is_invalidated_by_new_data():
    c = new_client(U)
    _seed(1, 4)
    url = "/api/analytics/engagement?range=30d&tz=UTC"
    assert c.get(url).json()["counts"]["sent"] == 3
    assert c.get(url).json()["counts"]["sent"] == 3          # served from cache
    db = SessionLocal()
    camp = db.query(EmailCampaign).first()
    add_email(db, camp, U, to="new@y.com", thread="tn")
    db.commit(); db.close()
    assert c.get(url).json()["counts"]["sent"] == 4          # a write is visible immediately


def test_analytics_cache_hit_skips_database():
    c = new_client(U)
    _seed(1, 4)
    url = "/api/analytics/compare?range=30d&tz=UTC"
    c.get(url)
    with _Count() as q:
        c.get(url)
    assert q.n <= 3                                           # session lookup only, no analytics queries


def test_analytics_cache_never_crosses_users():
    a, b = new_client(U), new_client("other@x.com")
    _seed(1, 4)
    url = "/api/analytics/engagement?range=30d&tz=UTC"
    assert a.get(url).json()["counts"]["sent"] == 3
    assert b.get(url).json()["counts"]["sent"] == 0


def test_indexes_exist():
    names = {i["name"] for t in ("emails", "followup_sequences") for i in inspect(engine).get_indexes(t)}
    assert {"ix_emails_owner_created", "ix_emails_owner_status_sent", "ix_followups_owner_status"} <= names


def test_static_assets_are_compressed_and_cacheable():
    c = new_client(U)
    r = c.get("/static/app.js?v=1", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    assert "max-age" in r.headers["cache-control"]
    assert c.get("/static/app.js").headers["cache-control"] == "no-cache"
