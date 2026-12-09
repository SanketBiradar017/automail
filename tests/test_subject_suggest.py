from backend.routes import email_routes
from tests.test_send_only import new_client


def test_suggest_subject_returns_ai_subject(monkeypatch):
    seen = {}

    def fake(context, body, name):
        seen.update(context=context, body=body, name=name)
        return "Quick intro and partnership idea"

    monkeypatch.setattr(email_routes, "generate_subject", fake)
    c = new_client("a@example.com")
    r = c.post("/api/email/suggest-subject", json={"context": "intro call", "body": "Hi Alex, ...", "recipient_name": "Alex"})
    assert r.status_code == 200, r.text
    assert r.json() == {"success": True, "subject": "Quick intro and partnership idea"}
    assert seen == {"context": "intro call", "body": "Hi Alex, ...", "name": "Alex"}


def test_suggest_subject_needs_context_or_body(monkeypatch):
    monkeypatch.setattr(email_routes, "generate_subject", lambda *a: "x")
    c = new_client("a@example.com")
    r = c.post("/api/email/suggest-subject", json={"context": "  ", "body": ""})
    assert r.status_code == 422


def test_suggest_subject_ai_failure_is_a_clean_502(monkeypatch):
    def boom(*a):
        raise RuntimeError("quota")
    monkeypatch.setattr(email_routes, "generate_subject", boom)
    c = new_client("a@example.com")
    r = c.post("/api/email/suggest-subject", json={"context": "hello"})
    assert r.status_code == 502 and "subject generation failed" in r.text


def test_suggest_subject_requires_sign_in(client):
    assert client.post("/api/email/suggest-subject", json={"context": "hello"}).status_code in (401, 403)


def test_generate_subject_cleans_model_output(monkeypatch):
    from backend import gemini_service

    class R:  # fake model reply with quotes, a prefix and extra lines
        content = '"Subject: Project kickoff next week"\nHere is why...'

    monkeypatch.setattr(gemini_service, "_tracked_invoke", lambda feature, prompt: R())
    assert gemini_service.generate_subject("kickoff", "") == "Project kickoff next week"


def test_generate_email_works_without_context(monkeypatch):
    seen = {}

    def fake(recipient_name, subject, context, **kw):
        seen.update(subject=subject, context=context)
        return "Hi there,\n\nCongratulations!\n\nBest regards,\nSanket"

    monkeypatch.setattr(email_routes, "generate_email", fake)
    c = new_client("a@example.com")
    r = c.post("/api/email/generate", json={"recipient": "x@y.com", "subject": "congratulation for new car"})
    assert r.status_code == 200, r.text
    assert seen == {"subject": "congratulation for new car", "context": ""}


def test_gemini_prompt_falls_back_to_subject_when_context_empty(monkeypatch):
    from backend import gemini_service
    captured = {}

    class R:
        content = "Hi there,\n\nbody"

    def fake(feature, prompt):
        captured["prompt"] = prompt
        return R()

    monkeypatch.setattr(gemini_service, "_tracked_invoke", fake)
    gemini_service.generate_email("", "congratulation for new car", "")
    assert "congratulation for new car" in captured["prompt"] and "alone" in captured["prompt"]


def test_greeting_name_rules():
    from backend.gemini_service import greeting_name
    assert greeting_name("Alex", "x@y.com") == "Alex"
    assert greeting_name("", "jane.doe@x.com") == "Jane"
    assert greeting_name("", "raj_kumar@x.com") == "Raj"
    assert greeting_name("", "sanket123@x.com") == "there"      # a bare handle is not guessed
    assert greeting_name("", "a.b@x.com") == "there"            # too short to trust


def test_generate_passes_email_and_previous(monkeypatch):
    seen = {}

    def fake(recipient_name, subject, context, previous="", recipient_email=""):
        seen.update(previous=previous, email=recipient_email)
        return "Hi Jane,\n\nbody"

    monkeypatch.setattr(email_routes, "generate_email", fake)
    c = new_client("a@example.com")
    r = c.post("/api/email/generate", json={"recipient": "jane.doe@x.com", "subject": "hello", "previous": "old draft"})
    assert r.status_code == 200
    assert seen == {"previous": "old draft", "email": "jane.doe@x.com"}


def test_regenerate_prompt_asks_for_a_different_version(monkeypatch):
    from backend import gemini_service
    cap = {}

    class R:
        content = "Hi Jane,\n\nnew"

    monkeypatch.setattr(gemini_service, "_tracked_invoke", lambda f, p: cap.setdefault("p", p) and R())
    gemini_service.generate_email("", "hello", "", previous="OLD DRAFT TEXT", recipient_email="jane.doe@x.com")
    assert "OLD DRAFT TEXT" in cap["p"] and "DIFFERENT" in cap["p"] and 'Start with "Hi Jane,"' in cap["p"]


def test_generate_uses_mailbox_name_when_none_typed(monkeypatch):
    seen = {}
    monkeypatch.setattr(email_routes, "lookup_display_name", lambda addr: "Sanket")

    def fake(recipient_name, subject, context, **kw):
        seen["name"] = recipient_name
        return "Hi Sanket,\n\nbody"

    monkeypatch.setattr(email_routes, "generate_email", fake)
    c = new_client("a@example.com")
    r = c.post("/api/email/generate", json={"recipient": "sanketbiradar007@gmail.com", "subject": "hello"})
    assert r.status_code == 200
    assert seen["name"] == "Sanket" and r.json()["recipient_name"] == "Sanket"


def test_typed_name_wins_over_mailbox_lookup(monkeypatch):
    monkeypatch.setattr(email_routes, "lookup_display_name", lambda addr: "Wrong")
    seen = {}
    monkeypatch.setattr(email_routes, "generate_email", lambda recipient_name, subject, context, **kw: seen.setdefault("n", recipient_name) and "Hi")
    c = new_client("a@example.com")
    c.post("/api/email/generate", json={"recipient": "x@y.com", "recipient_name": "Alex", "subject": "hello"})
    assert seen["n"] == "Alex"


def test_prompt_asks_model_to_infer_name_from_address(monkeypatch):
    from backend import gemini_service
    cap = {}

    class R:
        content = "Hi Sanket,\n\nbody"

    monkeypatch.setattr(gemini_service, "_tracked_invoke", lambda f, p: cap.setdefault("p", p) and R())
    gemini_service.generate_email("", "hello", "", recipient_email="sanketbiradar007@gmail.com")
    assert "sanketbiradar007@gmail.com" in cap["p"] and "real first name" in cap["p"]


def test_lookup_display_name_reads_header_and_never_raises(monkeypatch):
    from backend import gmail_inbox

    class Exec:
        def __init__(self, v): self.v = v
        def execute(self): return self.v

    class Msgs:
        def list(self, **kw): return Exec({"messages": [{"id": "1"}]})
        def get(self, **kw): return Exec({"payload": {"headers": [
            {"name": "From", "value": '"Sanket biradar" <sanketbiradar007@gmail.com>'},
            {"name": "To", "value": "me@x.com"}]}})

    class Users:
        def messages(self): return Msgs()

    class Svc:
        def users(self): return Users()

    gmail_inbox._NAME_CACHE.clear()
    monkeypatch.setattr(gmail_inbox, "get_gmail_service", lambda require_read=False: (Svc(), "me@x.com"))
    assert gmail_inbox.lookup_display_name("sanketbiradar007@gmail.com") == "Sanket"

    def boom(**kw): raise RuntimeError("no read scope")
    monkeypatch.setattr(gmail_inbox, "get_gmail_service", boom)
    gmail_inbox._NAME_CACHE.clear()
    assert gmail_inbox.lookup_display_name("x@y.com") == ""
