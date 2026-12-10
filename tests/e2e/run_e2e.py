"""Full-stack E2E: the REAL app (FastAPI + DB + tools + frontend) in a real browser, driven as a text user and as a voice user.
Only three things are replaced: the language model (deterministic rules, so results are repeatable), Gmail (records sends) and the
microphone/speaker (Chromium cannot reach Google's speech service in automation). Run: .venv/bin/python tests/e2e/run_e2e.py
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tests.conftest import FakeGmail, connect_account  # noqa: E402,F401  (also sets the isolated test environment)
from backend import sessions  # noqa: E402
from backend.assistant import planner  # noqa: E402
from backend.database import SessionLocal  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models import Email, FollowUpSequence, ScheduledEmail, UserAccount  # noqa: E402
from backend.user_context import as_user, current_user  # noqa: E402
from tests.test_assistant import seed_emails  # noqa: E402

PORT = int(os.environ.get("E2E_PORT", "8010"))

# ---- fake model: deterministic stand-in for Gemini ---------------------------------------------------------------------------
def respond(prompt: str) -> str:
    last = re.findall(r"^USER: (.*)$", prompt.split("CONVERSATION:")[-1], re.M)[-1]
    has_results = "TOOL RESULTS FROM THIS TURN" in prompt
    low = last.lower()
    if "break the model" in low:
        raise RuntimeError("quota exceeded")
    if "n't replied" in low:
        return json.dumps({"calls": [{"tool": "find_unreplied", "args": {"days": 30}}], "final": True, "say": "Here is what I found."})
    m = re.search(r"send an email to (\S+@\S+?) saying", low)
    if m:
        return json.dumps({"calls": [{"tool": "send_email", "args": {"to": m.group(1), "subject": "Hello", "body": "Hello there"}}], "say": "I've prepared this for your OK."})
    if "cancel the scheduled email" in low:
        if not has_results:
            return json.dumps({"calls": [{"tool": "list_scheduled", "args": {}}], "say": ""})
        db = SessionLocal()
        try:
            sid = db.query(ScheduledEmail).filter(ScheduledEmail.owner_email == current_user(), ScheduledEmail.status == "scheduled").first().id
        finally:
            db.close()
        return json.dumps({"calls": [{"tool": "cancel_scheduled", "args": {"id": sid}}], "say": "Ready to cancel it; please confirm."})
    if "summarise" in low and not has_results:
        return json.dumps({"calls": [{"tool": "search_inbox", "args": {"query": "", "days": 30}}], "say": ""})
    return json.dumps({"calls": [], "say": "Okay, that is done." if has_results else "Sure. I can help with that."})


def fake_stream(prompt):
    out = respond(prompt)
    k = max(1, len(out) // 3)
    for i in range(0, len(out), k):
        yield out[i:i + k]


from backend.assistant import service  # noqa: E402
service.check_rate = lambda user: None      # the 20-turns/minute limit is covered by the unit tests; the benchmark loops would trip it
planner._invoke = respond
planner._stream_text = fake_stream

# ---- fake Gmail + data -----------------------------------------------------------------------------------------------------
fake = FakeGmail()
import backend.gmail_auth as ga  # noqa: E402
import backend.gmail_sender as gs  # noqa: E402
gs.get_gmail_service = fake.service_for_current_user
ga.get_gmail_service = fake.service_for_current_user

from backend.routes.schedule_routes import ScheduleCreateRequest, create_schedule  # noqa: E402
COMBOS = [(1280, "light"), (1280, "dark"), (390, "light"), (390, "dark")]
if os.environ.get("E2E_ONLY"):
    COMBOS = [c for c in COMBOS if f"{c[0]}{c[1]}" == os.environ["E2E_ONLY"]]


def seed(who, tag):
    connect_account(who, read=False, owner=who)
    seed_emails(who, n=3, days_ago=5, subject="Intro")
    for n in ("A", "B"):
        with as_user(who):
            db = SessionLocal()
            create_schedule(ScheduleCreateRequest(recipient="q@y.com", subject=f"My scheduled {n} {tag}", body="b", timezone="UTC", scheduled_at="2099-01-01T09:00"), db)
            db.close()


OTHER = "other@x.com"
seed(OTHER, "SECRET")
seed_emails(OTHER, n=2, days_ago=5, subject="SECRET-OTHER")
for w, t in COMBOS:
    seed(f"u{w}{t}@x.com", f"{w}{t}")


@app.get("/__e2e/state")
def e2e_state(user: str):
    db = SessionLocal()
    try:
        return {"sent_as": fake.sent_as,
                "emails": [e.recipient_email for e in db.query(Email).filter(Email.owner_email == user, Email.subject == "Hello").all()],
                "scheduled": {s.subject: s.status for s in db.query(ScheduledEmail).filter(ScheduledEmail.owner_email == user).all()}}
    finally:
        db.close()


def cookie_for(email):
    db = SessionLocal()
    try:
        v = db.query(UserAccount).filter_by(email=email).one().session_version or 1
    finally:
        db.close()
    return sessions.make_session(email, v)


import uvicorn  # noqa: E402
server = uvicorn.Server(uvicorn.Config(app, port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(100):
    if server.started:
        break
    time.sleep(0.1)

rc = 0
for w, t in COMBOS:
    who = f"u{w}{t}@x.com"
    env = dict(os.environ, E2E_BASE=f"http://127.0.0.1:{PORT}", E2E_COOKIE=cookie_for(who), E2E_COOKIE_NAME=sessions.COOKIE, E2E_ME=who,
               E2E_OTHER_COOKIE=cookie_for(OTHER), E2E_W=str(w), E2E_THEME=t)
    rc |= subprocess.call(["/usr/bin/python3", str(ROOT / "tests/e2e/browser_e2e.py")], env=env)
server.should_exit = True
sys.exit(rc)
