"""OAuth client configuration: env credentials, file fallback, redirect URIs."""
import json
from urllib.parse import parse_qs, urlparse

import pytest

from backend import gmail_auth


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    def set_(cid=None, secret=None, file=None):
        monkeypatch.setattr(gmail_auth, "GOOGLE_CLIENT_ID", cid)
        monkeypatch.setattr(gmail_auth, "GOOGLE_CLIENT_SECRET", secret)
        path = tmp_path / "cs.json"
        if file is not None:
            path.write_text(json.dumps(file))
        monkeypatch.setattr(gmail_auth, "CLIENT_SECRET_FILE", str(path))
    return set_


def test_env_credentials_used_and_file_ignored(cfg, tmp_path):
    cfg("env-id", "env-secret", file={"installed": {"client_id": "x", "client_secret": "y"}})
    web = gmail_auth._client_config()["web"]
    assert (web["client_id"], web["client_secret"]) == ("env-id", "env-secret")


def test_env_works_without_any_file(cfg):
    cfg("env-id", "env-secret")
    assert gmail_auth._client_config()["web"]["client_id"] == "env-id"


def test_partial_env_not_mixed_with_file(cfg):
    cfg("env-id", None, file={"web": {"client_id": "f", "client_secret": "fs"}})
    with pytest.raises(FileNotFoundError):
        gmail_auth._client_config()


def test_web_file_fallback(cfg):
    cfg(file={"web": {"client_id": "f", "client_secret": "fs"}})
    assert gmail_auth._client_config()["web"]["client_id"] == "f"


def test_desktop_file_rejected(cfg):
    cfg(file={"installed": {"client_id": "f", "client_secret": "fs"}})
    with pytest.raises(FileNotFoundError, match="Desktop"):
        gmail_auth._client_config()


def test_nothing_configured(cfg):
    cfg()
    with pytest.raises(FileNotFoundError):
        gmail_auth._client_config()


@pytest.mark.parametrize("base", ["http://localhost:8000", "https://app.example.com"])
def test_google_signin_redirect_matches_route(client, monkeypatch, base):
    """The redirect_uri sent to Google must be the real callback route."""
    from backend.routes import account_routes
    monkeypatch.setattr(account_routes, "GOOGLE_SIGNIN_REDIRECT_URI", f"{base}/api/auth/google/callback")
    r = client.get("/api/auth/google/login", follow_redirects=False)
    assert r.status_code in (302, 307)
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["redirect_uri"] == [f"{base}/api/auth/google/callback"]
    assert q["client_id"] == ["test-client-id.apps.googleusercontent.com"]


def test_default_redirect_uris_are_the_registered_routes():
    from backend.main import app
    assert str(app.url_path_for("auth_callback")) == "/api/auth/callback"
    assert str(app.url_path_for("google_callback")) == "/api/auth/google/callback"


# ---- production start-up checks ----------------------------------------------

def test_production_problems_lists_every_gap(monkeypatch):
    from backend import config
    for k in ("SESSION_SECRET", "OAUTH_REDIRECT_URI", "GOOGLE_SIGNIN_REDIRECT_URI", "DATABASE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "TOKEN_ENCRYPTION_KEY", None)
    monkeypatch.setattr(config, "APP_BASE_URL", "http://localhost:8000")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", None)
    monkeypatch.setattr(config, "SMTP_HOST", None)
    text = " ".join(config.production_problems())
    for needle in ("SESSION_SECRET", "TOKEN_ENCRYPTION_KEY", "https://", "GOOGLE_CLIENT_ID", "SMTP_HOST", "PostgreSQL"):
        assert needle in text


def test_production_problems_empty_when_configured(monkeypatch):
    from backend import config
    monkeypatch.setenv("SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg2://u:p@db/automail")
    monkeypatch.setenv("OAUTH_REDIRECT_URI", "https://app.example.com/api/auth/callback")
    monkeypatch.setenv("GOOGLE_SIGNIN_REDIRECT_URI", "https://app.example.com/api/auth/google/callback")
    monkeypatch.setattr(config, "TOKEN_ENCRYPTION_KEY", "k")
    monkeypatch.setattr(config, "APP_BASE_URL", "https://app.example.com")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "s")
    monkeypatch.setattr(config, "SMTP_HOST", "smtp.example.com")
    assert config.production_problems() == []


def test_http_redirect_uri_rejected_in_production(monkeypatch):
    from backend import config
    monkeypatch.setenv("OAUTH_REDIRECT_URI", "http://app.example.com/api/auth/callback")
    assert any("OAUTH_REDIRECT_URI" in p for p in config.production_problems())


def test_security_headers_present(client):
    r = client.get("/healthz")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "referrer-policy" in r.headers


# ---- Google-only mode (password auth off by default) -------------------------

def test_password_routes_are_404_when_password_auth_is_off(client, monkeypatch):
    from backend import config
    monkeypatch.setattr(config, "ENABLE_PASSWORD_AUTH", False)
    for method, path in (("post", "/api/auth/register"), ("post", "/api/auth/login-password"),
                         ("post", "/api/auth/forgot-password"), ("post", "/api/auth/reset-password"),
                         ("post", "/api/auth/resend-verification"), ("get", "/api/auth/verify-email")):
        r = getattr(client, method)(path, json={"email": "a@b.com", "password": "x" * 12, "token": "t"}) \
            if method == "post" else client.get(path)
        assert r.status_code == 404, path


def test_google_login_still_available_when_password_auth_is_off(client, monkeypatch):
    from backend import config
    monkeypatch.setattr(config, "ENABLE_PASSWORD_AUTH", False)
    assert client.get("/api/auth/google/login", follow_redirects=False).status_code in (302, 307)


def test_smtp_not_required_for_google_only_production(monkeypatch):
    from backend import config
    monkeypatch.setattr(config, "ENABLE_PASSWORD_AUTH", False)
    monkeypatch.setattr(config, "SMTP_HOST", None)
    assert not any("SMTP_HOST" in p for p in config.production_problems())
