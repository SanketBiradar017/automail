"""'Write an email for 2 days leave' gives a finished draft (subject + body) in one patient model call; nothing is sent."""
import json
import threading
import time

import pytest

from backend.assistant import compose, planner
from backend.models import Email
from backend.database import SessionLocal
from .conftest import new_client
from .test_assistant import chat, llm  # noqa: F401

GOOD = json.dumps({"subject": "Leave Request - 2 Days", "body": "Dear Sir/Madam,\n\nI would like to request [start date] and [end date] off.\n\nThank you.\n\nBest regards,\nA"})


@pytest.mark.parametrize("q", ["write a mail for 2days leave", "Write an email to my manager asking for 2 days leave", "generate a good mail for 2 days leave request",
                               "draft a leave application for 2 days", "can you write me a good email about 2 days leave"])
def test_write_an_email_returns_subject_and_body(llm, q):
    c = new_client("w@x.com")
    llm.queue(GOOD)
    r = chat(c, q)
    card = r["message"]["cards"][0]
    assert card["type"] == "drafts" and card["items"][0]["subject"] == "Leave Request - 2 Days" and "Dear Sir/Madam" in card["items"][0]["body"]
    assert "Subject: Leave Request - 2 Days" in r["message"]["content"]
    assert len(llm.prompts) == 1 and "2" in llm.prompts[0] and "leave" in llm.prompts[0].lower()      # ONE model call, with the user's own words
    db = SessionLocal()
    assert db.query(Email).filter(Email.owner_email == "w@x.com").count() == 0                          # nothing was sent
    db.close()


def test_the_signoff_uses_the_signed_in_users_name(llm):
    from backend.models import UserAccount
    c = new_client("priya.shah@x.com")
    db = SessionLocal()
    u = db.query(UserAccount).filter_by(email="priya.shah@x.com").one()
    u.name = "Priya Shah"
    db.commit()
    llm.queue(GOOD)
    chat(c, "write a mail for 2 days leave")
    assert "sender's name is Priya Shah" in llm.prompts[0]
    u.name = None                                                     # no saved name: the address is turned into one, never another user's name
    db.commit()
    db.close()
    llm.queue(GOOD)
    chat(c, "write a mail for 2 days leave")
    assert "sender's name is" in llm.prompts[1] and "Priya" in llm.prompts[1]


def test_no_topic_asks_instead_of_guessing(llm):
    c = new_client("w@x.com")
    r = chat(c, "generate a good mail")
    assert "What is the email about" in r["message"]["content"] and llm.prompts == []


def test_a_recipient_address_is_kept_on_the_draft(llm):
    c = new_client("w@x.com")
    llm.queue(GOOD)
    r = chat(c, "write an email to bob@corp.com asking for 2 days leave")
    assert r["message"]["cards"][0]["items"][0]["to"] == "bob@corp.com"


def test_the_model_sees_the_draft_for_follow_up_requests(llm):
    c = new_client("w@x.com")
    llm.queue(GOOD, json.dumps({"say": "Made it shorter.", "calls": []}))
    r = chat(c, "write a mail for 2 days leave")
    chat(c, "make it shorter", cid=r["conversation_id"])
    assert "[Draft shown to the user]" in llm.prompts[1] and "Leave Request - 2 Days" in llm.prompts[1]


def test_a_stalled_model_is_retried_in_parallel_not_given_up_on(monkeypatch):
    monkeypatch.setattr(compose, "SECOND_TRY_AFTER", 0.2)
    calls = []

    def flaky(prompt):
        calls.append(1)
        if len(calls) == 1:
            time.sleep(3)                         # the first request stalls
        return GOOD
    monkeypatch.setattr(planner, "_invoke", flaky)
    t0 = time.time()
    subject, body = compose.write_email("for 2 days leave", "A", "UTC")
    assert subject == "Leave Request - 2 Days" and time.time() - t0 < 2 and len(calls) == 2


def test_an_unusable_answer_is_retried_once(monkeypatch):
    answers = ["not json at all", GOOD]
    monkeypatch.setattr(planner, "_invoke", lambda p: answers.pop(0))
    assert compose.write_email("x", "A", "UTC")[0] == "Leave Request - 2 Days"


def test_when_the_model_is_really_down_the_user_gets_a_clear_message(llm, monkeypatch):
    def boom(prompt):
        raise RuntimeError("503")
    monkeypatch.setattr(planner, "_invoke", boom)
    c = new_client("w@x.com")
    r = chat(c, "write a mail for 2 days leave")
    assert "couldn't reach the AI service" in r["message"]["content"] and "took too long" not in r["message"]["content"]
    assert r["message"]["cards"] == []


def test_slow_model_message_is_not_the_old_cancel_message(llm, monkeypatch):
    monkeypatch.setattr(compose, "write_email", lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    c = new_client("w@x.com")
    r = chat(c, "write a mail for 2 days leave")
    assert "slow right now" in r["message"]["content"] and "try again" in r["message"]["content"]


@pytest.mark.parametrize("q", ["how do I write an email", "open compose", "send an email to bob about lunch", "email me the report"])
def test_other_requests_are_not_mistaken_for_writing(q):
    assert compose.match(q) is None


def test_a_poem_about_email_is_not_an_email_to_write():
    for q in ("write a haiku about email", "write a poem on mail", "write a story about a message"):
        assert compose.match(q) is None


def test_match_send_with_address():
    from backend.assistant import compose
    assert compose.match_send("send mail to sanketbiradar007@gmail.com that i am not comming tommarow to office") == ("sanketbiradar007@gmail.com", "i am not comming tommarow to office")
    assert compose.match_send("email a@b.com saying hi there")[1] == "hi there"
    assert compose.match_send("send mail to a@b.com") is None
    assert compose.match_send("send mail to sanket") is None


def test_plain_email_fallback():
    from backend.assistant import compose
    subj, body = compose.plain_email("i am not comming tommarow to office", "Sanket")
    assert subj and "not comming" in body and body.endswith("Sanket") and body.startswith("Hi,")
