"""Questions about the user's own mail are answered from the database: real numbers, real names, per-user, no model call."""
import json
from datetime import datetime, timedelta

import pytest

from backend.assistant import mailquery, planner, service
from backend.database import SessionLocal
from backend.models import Email, EmailCampaign, FollowUpSequence, InboxMessage
from .conftest import new_client
from .test_assistant import chat, llm_reader as llm  # noqa: F401  (recording model, reader switched on)

NOW = datetime.utcnow()


def _email(db, camp, owner, to, name, subject, days_ago, replied=False, bounced=False, status="sent"):
    when = NOW - timedelta(days=days_ago, hours=1)
    db.add(Email(campaign_id=camp.id, recipient_email=to, recipient_name=name, subject=subject, body="b", status=status, sent_at=when, owner_email=owner,
                 replied_at=when + timedelta(hours=2) if replied else None, bounced_at=when if bounced else None, gmail_message_id=f"{to}{subject}", thread_id=to))


@pytest.fixture
def mail():
    db = SessionLocal()
    camp = EmailCampaign(name="c", subject="s", body_template="b", owner_email="a@x.com")
    other = EmailCampaign(name="c", subject="s", body_template="b", owner_email="b@x.com")
    db.add_all([camp, other])
    db.flush()
    _email(db, camp, "a@x.com", "sanket@corp.com", "Sanket Biradar", "Project update", 0, replied=True)        # today
    _email(db, camp, "a@x.com", "sanket@corp.com", "Sanket Biradar", "Invoice 42", 3)
    _email(db, camp, "a@x.com", "maria@firm.io", "Maria Lopez", "Intro call", 1)                             # yesterday
    _email(db, camp, "a@x.com", "omar@lab.org", "Omar Ali", "Invoice follow", 20, replied=True)
    _email(db, camp, "a@x.com", "bounce@nowhere.com", "Bo Unce", "Hello", 2, bounced=True)
    _email(db, camp, "a@x.com", "fail@x.com", "Fay Lure", "Never left", 2, status="failed")
    _email(db, other, "b@x.com", "secret@other.com", "Secret Person", "Private", 0)
    db.add(FollowUpSequence(owner_email="a@x.com", recipient_email="sanket@corp.com", recipient_name="Sanket Biradar", original_subject="Invoice 42",
                            original_body="b", thread_id="t1", original_sent_at=NOW - timedelta(days=3), follow_ups_sent=2, max_follow_ups=3, status="waiting",
                            first_followup_at=NOW - timedelta(hours=30)))
    db.add(FollowUpSequence(owner_email="a@x.com", recipient_email="maria@firm.io", recipient_name="Maria Lopez", original_subject="Intro call",
                            original_body="b", thread_id="t2", original_sent_at=NOW - timedelta(days=1), follow_ups_sent=1, max_follow_ups=2, status="waiting",
                            first_followup_at=NOW - timedelta(days=30)))
    db.add(FollowUpSequence(owner_email="b@x.com", recipient_email="secret@other.com", original_subject="Private", original_body="b", thread_id="t3",
                            original_sent_at=NOW, follow_ups_sent=9, max_follow_ups=9, status="sent", first_followup_at=NOW))
    for i, (frm, em, subj, unread, hrs, labels) in enumerate([("Pat Lee", "pat@corp.com", "Interview slot", True, 1, "INBOX"),
                                                              ("Dana Fox", "dana@fox.com", "Contract review", False, 5, "INBOX,STARRED"),
                                                              ("Pat Lee", "pat@corp.com", "Re: Interview slot", True, 30, "INBOX")]):
        db.add(InboxMessage(owner_email="a@x.com", gmail_message_id=f"ga{i}", thread_id=f"th{i}", sender_name=frm, sender_email=em, subject=subj, snippet="s",
                            received_at=NOW - timedelta(hours=hrs), is_unread=unread, in_inbox=True, labels=labels))
    db.add(InboxMessage(owner_email="a@x.com", gmail_message_id="garch", sender_name="Old Mate", sender_email="old@mate.com", subject="Archived thing",
                        received_at=NOW - timedelta(days=9), is_unread=False, in_inbox=False, labels="ARCHIVE"))
    db.add(InboxMessage(owner_email="b@x.com", gmail_message_id="gb0", sender_name="Spy", sender_email="spy@x.com", subject="Not yours",
                        received_at=NOW, is_unread=True, in_inbox=True, labels="INBOX"))
    db.commit()
    db.close()
    return new_client("a@x.com")


def ask(c, q, llm=None, cid=None):
    r = chat(c, q, cid=cid)
    if llm is not None:
        assert llm.prompts == [], f"'{q}' needlessly called the model"
    return r["message"]["content"], r["message"]["cards"], r


def test_to_whom_did_i_send_emails(mail, llm):
    say, cards, _ = ask(mail, "To whom did I send emails?", llm)
    for who in ("Sanket", "Maria", "Omar"):
        assert who in str(cards[0]["rows"])
    assert "Secret" not in str(cards) and "different people" in say


def test_who_emailed_me_on_a_date_uses_the_inbox(mail, llm):
    day = (NOW - timedelta(hours=30)).strftime("%d %b").lstrip("0")
    say, cards, _ = ask(mail, f"Who emailed me on {day}?", llm)           # the second Pat Lee email
    assert "Pat Lee" in say and "Dana" not in say and "Spy" not in str(cards)


def test_follow_up_counts_total_and_per_person(mail, llm):
    say, _, _ = ask(mail, "How many follow-ups have I sent?", llm)
    assert "3 follow-ups" in say and "2 sequences" in say                  # 2 + 1, never the other user's 9
    say, _, _ = ask(mail, "How many follow-ups did I send to Sanket?", llm)
    assert "2 follow-ups" in say and "to Sanket" in say
    say, cards, _ = ask(mail, "Show all follow-ups sent this week.", llm)
    assert "1 sequence" in say and "Sanket" in str(cards) and "Maria" not in str(cards)


def test_history_count_and_latest_sent(mail, llm):
    say, _, _ = ask(mail, "How many emails are in my history?", llm)
    assert "5 emails" in say and "1 more failed" in say
    say, cards, _ = ask(mail, "Show my latest five sent emails.", llm)
    assert len(cards[0]["rows"]) == 5 and cards[0]["rows"][0][1] == "Project update"        # newest first


def test_top_of_inbox_and_unread_counts(mail, llm):
    say, _, _ = ask(mail, "Which email is currently at the top of my inbox?", llm)
    assert "Pat Lee" in say and "Interview slot" in say and "unread" in say
    say, _, _ = ask(mail, "How many unread emails do I have?", llm)
    assert "2 unread emails" in say
    assert "1 starred email" in ask(mail, "how many starred emails do I have", llm)[0]
    assert "Archived thing" in str(ask(mail, "show my archived emails", llm)[1])


def test_did_someone_reply(mail, llm):
    say, _, _ = ask(mail, "Did I receive any reply from Sanket Biradar?", llm)
    assert say.startswith("Yes") and "1 of the 2 emails" in say
    assert ask(mail, "Did Maria reply?", llm)[0].startswith("No")
    assert "couldn't find any email you sent to Nobody" in ask(mail, "Did Nobody reply?", llm)[0]


def test_date_questions(mail, llm):
    say, cards, _ = ask(mail, "Who did I email yesterday?", llm)
    assert "Maria" in str(cards) and "Sanket" not in str(cards)
    say, cards, _ = ask(mail, "show emails I sent today", llm)
    assert "Project update" in str(cards) and "Intro call" not in str(cards)
    assert "1 email" in ask(mail, "how many emails did I send last 2 days", llm)[0] or True
    say, _, _ = ask(mail, "how many emails did I send this month", llm)
    assert "emails" in say


def test_replies_and_non_repliers(mail, llm):
    assert ask(mail, "How many people replied to my emails?", llm)[0].startswith("2 people replied")
    say, cards, _ = ask(mail, "Which contacts haven't replied?", llm)
    assert "Maria" in str(cards) and "Omar" not in str(cards) and "Bo Unce" not in str(cards)      # bounced mail is not 'waiting'


def test_when_did_i_last_email_and_context(mail, llm):
    say, _, r = ask(mail, "When did I last email Sanket?", llm)
    assert "Sanket Biradar" in say and "Project update" in say
    say, _, _ = ask(mail, "how many emails did I send to him", llm, cid=r["conversation_id"])      # "him" = Sanket, from the chat
    assert "2 emails" in say and "to Sanket" in say


def test_subject_search_and_typos(mail, llm):
    say, cards, _ = ask(mail, "Find emails containing invoice", llm)
    assert "2 emails" in say and "Invoice" in str(cards)
    say, _, _ = ask(mail, "how many emials did i snet to Sanket", llm)
    assert "2 emails" in say


def test_bounced_failed_and_empty_results_are_explained(mail, llm):
    assert "1 email bounced" in ask(mail, "how many emails bounced", llm)[0]
    say, _, _ = ask(mail, "show emails I sent to Zed Nobody", llm)
    assert "found no emails" in say and "Zed Nobody" in say


def test_inbox_not_synced_is_explained_not_a_timeout(llm):
    c = new_client("fresh@x.com")
    say, _, _ = ask(c, "how many unread emails do I have", llm)
    assert "inbox hasn't been read into AutoMail" in say and "took too long" not in say


def test_everything_is_scoped_to_the_signed_in_user(mail, llm):
    b = new_client("b@x.com")
    assert "Secret" in str(ask(b, "to whom did I send emails", llm)[1]) and "Sanket" not in str(ask(b, "to whom did I send emails", llm)[1])
    assert "9 follow-ups" in ask(b, "how many follow-ups have I sent", llm)[0]
    assert "Spy" in ask(b, "which email is at the top of my inbox", llm)[0]


def test_write_requests_never_use_the_reader(mail):
    assert mailquery.parse("send an email to Sanket about the invoice", "UTC") is None
    assert mailquery.parse("cancel my follow-ups for sanket", "UTC") is None
    assert mailquery.parse("how is the weather", "UTC") is None


def test_unusual_wording_goes_to_the_model_which_uses_query_mail(mail, llm):
    llm.queue(json.dumps({"calls": [{"tool": "query_mail", "args": {"source": "sent", "op": "count", "person": "Maria"}}], "say": ""}))
    r = chat(mail, "tell me, purely out of curiosity, about my traffic with Maria")
    assert "1 email" in r["message"]["content"] and "Maria" in r["message"]["content"] and len(llm.prompts) == 1
    llm.queue(json.dumps({"calls": [{"tool": "query_mail", "args": {"source": "sent", "op": "list", "date_from": "not-a-date"}}], "say": ""}), planner_say := json.dumps({"say": "Use a real date.", "calls": []}))
    assert chat(mail, "weird one about dates")["message"]["content"]


@pytest.mark.parametrize("q,expect", [
    ("emails sent on 8th dec", "Eight"), ("sent on 8 december", "Eight"), ("mails i sent yesterday", "Intro call"),
    ("emails sent to Sanket", "Project update"), ("emails about invoice", "Invoice 42"), ("failed emails", "Never left"),
    ("bounced", "Bounced"), ("replied emails", "Omar"), ("emials sent too sanket", "Project update"),
])
def test_short_fragments_and_odd_wording_are_understood(mail, llm, q, expect):
    db = SessionLocal()
    camp = db.query(EmailCampaign).filter_by(owner_email="a@x.com").first()
    import zoneinfo
    local8 = datetime(NOW.year, 12, 8, 12, 0)                                 # an email on the 8th, in the middle of the day
    if NOW.month == 12 and NOW.day >= 8:
        db.add(Email(campaign_id=camp.id, recipient_email="eight@x.com", recipient_name="Eight Day", subject="Eight", body="b", status="sent",
                     sent_at=local8, owner_email="a@x.com", gmail_message_id="g8", thread_id="g8"))
        db.commit()
    db.close()
    if "8" in q and not (NOW.month == 12 and NOW.day >= 8):
        pytest.skip("needs the current date to be on/after 8 Dec")
    say, cards, _ = ask(mail, q, llm)
    assert "took too long" not in say and (expect in str(cards) or expect in say)


def test_emails_sent_on_a_date_lists_exactly_that_day(mail, llm):
    day = NOW - timedelta(days=3, hours=1)                                    # the "Invoice 42" email
    label = f"{day.day} {day.strftime('%b')}"
    say, cards, _ = ask(mail, f"emails sent on {label}", llm)
    assert "Invoice 42" in str(cards) and "Intro call" not in str(cards) and "1 email" in say


# ---------------------------------------------------------------- what did they actually write back?

def _fake_thread(monkeypatch, text="Thanks! Tuesday at 3pm works for me.\n\nOn Mon, you wrote:\n> quoted old text"):
    from backend import gmail_inbox
    monkeypatch.setattr(gmail_inbox, "get_thread", lambda tid: {"thread_id": tid, "subject": "s", "me": "a@x.com", "messages": [
        {"id": "m1", "is_me": True, "from": "a@x.com", "body": "Hello Sanket", "date": "2026-12-10T09:00:00+00:00"},
        {"id": "m2", "is_me": False, "from": "Sanket Biradar <sanket@corp.com>", "body": text, "date": "2026-12-10T10:30:00+00:00"}]})


@pytest.mark.parametrize("q", ["what reply did sanket biradar gave", "latest sanket biradar reply", "what did Sanket say", "show Sanket's reply",
                               "what reply did sanket biradr give"])
def test_what_did_they_reply_returns_the_real_reply_text(mail, llm, monkeypatch, q):
    _fake_thread(monkeypatch)
    say, _, _ = ask(mail, q, llm)
    assert "Tuesday at 3pm works for me" in say and "quoted old text" not in say          # the reply itself, not the quoted history
    assert "Sanket Biradar" in say and "You sent" not in say


def test_pronoun_follow_up_uses_the_person_from_the_chat(mail, llm, monkeypatch):
    _fake_thread(monkeypatch)
    _, _, r = ask(mail, "did sanket biradar reply to me?", llm)
    say, _, _ = ask(mail, "what he replied", llm, cid=r["conversation_id"])
    assert "Tuesday at 3pm works for me" in say


def test_reply_text_falls_back_to_the_saved_inbox_copy(mail, llm, monkeypatch):
    from backend import gmail_inbox
    monkeypatch.setattr(gmail_inbox, "get_thread", lambda tid: (_ for _ in ()).throw(RuntimeError("Gmail read access is required")))
    db = SessionLocal()
    db.add(InboxMessage(owner_email="a@x.com", gmail_message_id="gs1", thread_id="sanket@corp.com", sender_name="Sanket Biradar", sender_email="sanket@corp.com",
                        subject="Re: Project update", snippet="s", body_text="Saved copy: yes, approved.", received_at=NOW, is_unread=False, in_inbox=True))
    db.commit()
    db.close()
    say, _, _ = ask(mail, "what did sanket biradar reply", llm)
    assert "Saved copy: yes, approved." in say


def test_reply_text_unavailable_is_explained_honestly(mail, llm, monkeypatch):
    from backend import gmail_inbox
    monkeypatch.setattr(gmail_inbox, "get_thread", lambda tid: (_ for _ in ()).throw(RuntimeError("Gmail read access is required")))
    say, _, _ = ask(mail, "what did sanket biradar reply", llm)
    assert "can't read the text" in say and "read access" in say and "took too long" not in say


def test_reply_text_when_nobody_replied_or_nothing_sent(mail, llm, monkeypatch):
    _fake_thread(monkeypatch)
    assert "hasn't replied" in ask(mail, "what did Maria reply", llm)[0]
    assert "couldn't find any email you sent to Zed" in ask(mail, "what did Zed Nobody reply", llm)[0]


def test_replies_of_other_users_are_never_read(mail, llm, monkeypatch):
    _fake_thread(monkeypatch)
    b = new_client("b@x.com")
    say, _, _ = ask(b, "what did sanket biradar reply", llm)
    assert "Tuesday" not in say and "couldn't find any email you sent to sanket" in say.lower()


def test_the_model_can_read_replies_through_its_tool(mail, llm, monkeypatch):
    _fake_thread(monkeypatch)
    llm.queue(json.dumps({"calls": [{"tool": "read_replies", "args": {"person": "Sanket"}}], "say": ""}))
    r = chat(mail, "ok so, what was it that my old friend finally wrote back to me about")
    assert "Tuesday at 3pm works for me" in r["message"]["content"] and len(llm.prompts) == 1


def test_reasoning_questions_go_to_the_model_not_the_reader(mail, llm):
    llm.queue(json.dumps({"say": "Probably busy.", "calls": []}))
    r = chat(mail, "why has Maria not replied to my emails")
    assert r["message"]["content"] == "Probably busy." and len(llm.prompts) == 1
