"""Send-only mode: gmail.send without gmail.readonly."""
from backend.database import SessionLocal
from backend.models import Email
from .conftest import new_client


def test_status_reports_capability():
    assert new_client("a@example.com").get("/api/auth/status").json()["can_read"] is False
    assert new_client("b@example.com", read=True).get("/api/auth/status").json()["can_read"] is True


def test_read_features_return_403_without_read_scope():
    c = new_client("a@example.com")
    for path in ("/api/inbox", "/api/inbox?folder=sent", "/api/replies/inbox"):
        r = c.get(path)
        assert r.status_code == 403, path
        assert r.json()["code"] == "read_scope_required"


def test_sending_works_without_read_scope(fake_gmail):
    c = new_client("a@example.com")
    r = c.post("/api/email/send", json={"recipient": "x@y.com", "subject": "s", "body": "hi"})
    assert r.status_code == 200, r.text
    assert fake_gmail.sent_as == ["a@example.com"]


def test_followups_refused_without_read_scope(fake_gmail):
    c = new_client("a@example.com")
    r = c.post("/api/email/send", json={"recipient": "x@y.com", "subject": "s", "body": "hi", "enable_followup": True})
    assert r.status_code == 403 and r.json()["code"] == "read_scope_required"
    assert fake_gmail.sent_as == []                      # nothing was sent before refusing
    r = c.post("/api/schedule", json={"recipient": "x@y.com", "subject": "s", "body": "b",
                                      "save_as_draft": True, "enable_followup": True})
    assert r.status_code == 403 and r.json()["code"] == "read_scope_required"
    r = c.post("/api/schedule", json={"recipient": "x@y.com", "subject": "s", "body": "b", "save_as_draft": True})
    sid = r.json()["schedule"]["id"] if "schedule" in r.json() else r.json()["id"]
    r = c.put(f"/api/schedule/{sid}", json={"enable_followup": True})
    assert r.status_code == 403


def test_analytics_still_works_and_skips_sync_without_read_scope():
    c = new_client("a@example.com")
    r = c.get("/api/analytics/overview?sync=true")
    assert r.status_code == 200
    assert "send-only" in r.json()["sync"]["skipped"]


def test_tracking_sync_only_touches_users_with_read_access(monkeypatch):
    from backend import analytics_service
    new_client("noread@example.com"); new_client("reader@example.com", read=True)
    synced = []
    monkeypatch.setattr(analytics_service, "_sync_current_user",
                        lambda n: synced.append(analytics_service.current_user()) or {"checked": 1})
    result = analytics_service.sync_tracking()     # scheduler path: no user in context
    assert synced == ["reader@example.com"] and result["users"] == 1


def test_login_requests_read_scope_only_when_enabled(monkeypatch):
    import importlib
    from backend import config
    monkeypatch.setenv("ENABLE_GMAIL_READ", "true")
    importlib.reload(config)
    try:
        assert config.GMAIL_READ_SCOPE in config.OPTIONAL_GOOGLE_SCOPES      # offered, never required
        assert config.GMAIL_READ_SCOPE not in config.GMAIL_SCOPES
    finally:
        monkeypatch.setenv("ENABLE_GMAIL_READ", "false")
        importlib.reload(config)


def test_legacy_env_listing_readonly_keeps_working(monkeypatch):
    import importlib
    from backend import config
    monkeypatch.setenv("GMAIL_SCOPES", "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.readonly openid")
    importlib.reload(config)
    try:
        assert config.ENABLE_GMAIL_READ is True
        assert config.GMAIL_READ_SCOPE not in config.GMAIL_SCOPES            # no longer a hard requirement
    finally:
        monkeypatch.setenv("GMAIL_SCOPES", "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/userinfo.email openid")
        importlib.reload(config)
