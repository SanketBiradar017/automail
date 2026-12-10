"""Conversation loop: plan -> run allowlisted tools -> answer. Also confirmation of prepared actions."""
import json
import re
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from typing import List, Optional

from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.orm import Session

from backend.assistant import planner, tools
from backend.assistant.tools import ACTION_TTL_MINUTES, Ctx, REGISTRY
from backend.models import AssistantAction, AssistantConversation, AssistantMessage
from backend.tenancy import scoped
from backend.user_context import current_user

MAX_STEPS = 6
RATE_LIMIT = 20            # chat turns per minute per user
_hits = defaultdict(deque)
_lock = threading.Lock()

YES = re.compile(r"^\s*(yes|yep|yeah|yup|confirm(ed)?|go ahead|do it|sure|ok(ay)?|please do|proceed|send it|schedule it|approved?)[\s.!,]*$", re.I)
NO = re.compile(r"^\s*(no|nope|nah|cancel|stop|abort|never ?mind|forget it|don'?t|do not)\b", re.I)   # declining is safe, so it may be looser than YES


def _declines(text: str) -> bool:
    return bool(NO.match(text)) and len(text.split()) <= 6


class RateLimited(Exception):
    pass


def check_rate(user: str) -> None:
    now = time.time()
    with _lock:
        q = _hits[user]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= RATE_LIMIT:
            raise RateLimited()
        q.append(now)


def _j(v) -> Optional[str]:
    return json.dumps(v, ensure_ascii=False) if v else None


def msg_json(m: AssistantMessage, db: Optional[Session] = None) -> dict:
    d = {"id": m.id, "role": m.role, "content": m.content, "cards": json.loads(m.cards) if m.cards else [],
         "ui": json.loads(m.ui) if m.ui else [], "created_at": m.created_at.isoformat() + "Z"}
    if m.action_id and db is not None:
        a = scoped(db, AssistantAction).filter(AssistantAction.id == m.action_id).first()
        if a:
            d["action"] = action_json(a)
    return d


def action_json(a: AssistantAction) -> dict:
    status = a.status
    if status == "pending" and datetime.utcnow() - a.created_at > timedelta(minutes=ACTION_TTL_MINUTES):
        status = "expired"
    return {"id": a.id, "tool": a.tool, "summary": a.summary, "status": status,
            "result": (json.loads(a.result).get("message") if a.result else None)}


def _add(db: Session, conv: AssistantConversation, role: str, content: str, cards=None, ui=None, refs=None, action_id=None) -> AssistantMessage:
    m = AssistantMessage(conversation_id=conv.id, role=role, content=content, cards=_j(cards), ui=_j(ui), refs=_j(refs), action_id=action_id)
    db.add(m)
    conv.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(m)
    return m


def get_conversation(db: Session, cid: int) -> Optional[AssistantConversation]:
    return scoped(db, AssistantConversation).filter(AssistantConversation.id == cid).first()


def _latest_pending(db: Session, conv: AssistantConversation) -> Optional[AssistantAction]:
    a = (scoped(db, AssistantAction).filter(AssistantAction.conversation_id == conv.id, AssistantAction.status == "pending")
         .order_by(AssistantAction.created_at.desc()).first())
    if a and datetime.utcnow() - a.created_at > timedelta(minutes=ACTION_TTL_MINUTES):
        a.status = "expired"
        db.commit()
        return None
    return a


def _draft_text(m: AssistantMessage) -> str:
    """A draft the user was shown must be visible to the model too, or 'make it shorter' / 'send it to Priya' could not work on it."""
    if m.role != "assistant" or not m.cards:
        return ""
    try:
        cards = json.loads(m.cards)
    except ValueError:
        return ""
    out = []
    for c in cards:
        if c.get("type") == "drafts":
            for d in c.get("items", [])[:3]:
                out.append(f'\n[Draft shown to the user] To: {d.get("to") or "(not set)"} | Subject: {d.get("subject")}\n{str(d.get("body", ""))[:2500]}')
    return "".join(out)[:4000]


def _refs_block(msgs: List[AssistantMessage]) -> str:
    out = []
    for m in [m for m in msgs if m.role == "assistant" and m.refs][-3:]:
        for r in json.loads(m.refs):
            items = "; ".join(f'{i["n"]}) id={i["id"]} {i["label"][:80]}' for i in r["items"])
            out.append(f'{r["tool"]}: {items}')
    return "\n".join(out)


def _now_text(tz: str) -> str:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(tz)).strftime("%A %d %B %Y, %H:%M")


def _safe_tz(tz: str) -> str:
    from zoneinfo import ZoneInfo
    try:
        ZoneInfo(tz)
        return tz
    except Exception:
        return "UTC"


# ------------------------------------------------------------------ instant commands (no model call)

_SCREEN_WORDS = {
    "home": "home", "dashboard": "home", "compose": "compose", "new email": "compose", "bulk": "bulk", "bulk campaigns": "bulk",
    "bulk campaign": "bulk", "smart send": "smart_send", "smart send ai": "smart_send", "history": "history", "email history": "history",
    "schedule": "schedule", "scheduled": "schedule", "scheduled emails": "schedule", "follow ups": "followups", "follow-ups": "followups",
    "followups": "followups", "follow up": "followups", "templates": "templates", "template library": "templates", "inbox": "inbox",
    "inbox analysis": "inboxanalysis", "sent": "sent", "sent mail": "sent", "reply assistant": "replies", "replies": "replies",
    "analytics": "analytics", "copilot": "assistant", "pilot": "assistant", "ai pilot": "assistant", "ai copilot": "assistant", "assistant": "assistant", "gmail settings": "gmail_settings", "account": "gmail_settings",
    "settings": "gmail_settings", "account settings": "gmail_settings", "campaigns": "bulk", "scheduled email": "schedule",
}
_NAV = re.compile(r"^\s*(?:please\s+)?(?:open|go to|take me to|show me|switch to|navigate to)\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:page|tab|screen))?\s*[.!]*\s*$", re.I)
_THEME = re.compile(r"^\s*(?:please\s+)?(?:switch|change|turn|set|go)\s*(?:to|on)?\s*(?:the\s+)?(dark|light)(?:\s+(?:mode|theme))?\s*[.!]*\s*$|^\s*(dark|light)\s+(?:mode|theme)\s*[.!]*\s*$", re.I)
_LABEL = {"smart_send": "Smart Send AI", "gmail_settings": "your account menu", "inboxanalysis": "Inbox Analysis", "followups": "Follow-ups"}


_VOCAB = ("email emails mail mails sent send scheduled schedule follow followup followups analytics analysis inbox history templates template "
          "replies replied reply bounced failed delivered opened open show list dark light mode theme campaign campaigns compose bulk many total number "
          "today week month year thanks hello pending recent latest summary summarize assistant settings gmail connected status copilot pilot cancel delete "
          "remove draft write create unread messages message count week days last this have switch navigate what which please take emailed mailed messaged written wrote received whom subject containing starred archived yesterday tomorrow contacts recipients senders people person replied haven hasnt havent didnt").split()
_VOCAB_SET = set(_VOCAB)


def _fix(text: str, keep_names: bool = False) -> str:
    """Repair small spelling slips ('emial', 'scheduld', 'anlytics') so the instant paths still understand the question. Used only to route;
    the model always gets the user's original words. keep_names leaves capitalised words (people's names) alone."""
    import difflib

    def one(m):
        w = m.group(0)
        lw = w.lower()
        if lw in _VOCAB_SET:
            return w
        if keep_names and w[0].isupper() and m.start() > 0 and not w.isupper():
            return w
        hit = [v for v in _VOCAB if len(v) == len(lw) and sorted(v) == sorted(lw)][:1]     # swapped letters ('opne', 'tmeplates')
        if not hit:
            hit = difflib.get_close_matches(lw, _VOCAB, n=1, cutoff=0.8)
        return hit[0] if hit else w
    return re.sub(r"(?<![\w'’])[A-Za-z]{4,}(?![\w'’])", one, text)


def instant(text: str):
    """Plain 'open analytics' / 'dark mode' commands need no AI: answer in milliseconds. Returns (say, ui) or None."""
    t = text.strip()
    m = _THEME.match(t)
    if m:
        v = (m.group(1) or m.group(2)).lower()
        return f"Switched to {v} mode.", [{"type": "theme", "value": v}]
    m = _NAV.match(t)
    if m:
        screen = _SCREEN_WORDS.get(re.sub(r"\s+", " ", m.group(1).strip().lower()))
        if screen:
            return f"Opening {_LABEL.get(screen, screen.title() if screen == 'home' else screen.replace('_', ' '))}.", [{"type": "navigate", "screen": screen}]
    return None


_DIRECT = [   # plain questions with one obvious answer: run the read-only tool and answer from a template, no model call
    (re.compile(r"\b(scheduled|upcoming)\b.*\bemails?\b|\bemails?\b.*\bscheduled\b|^\s*what(?:'s| is) scheduled", re.I), "list_scheduled", {}, "scheduled emails"),
    (re.compile(r"\b(pending|active|waiting|my)\b.*\bfollow[- ]?ups?\b|^\s*(?:show|list)\s+(?:my\s+)?follow[- ]?ups?", re.I), "list_followups", {}, "follow-ups"),
    (re.compile(r"\b(recent|latest|last)\b.*\b(sent|emails?)\b|\bmy sent (emails?|mail)\b", re.I), "list_history", {"limit": 5}, "recent emails"),
    (re.compile(r"\b(active|my|show|list)\b.*\b(smart send|smart)\s+campaigns?\b|^\s*(?:show|list)\s+(?:my\s+)?campaigns?\s*$", re.I), "list_smart_campaigns", {}, "campaigns"),
    (re.compile(r"\b(is|are)\b.*\bgmail\b.*\bconnected\b|\bgmail (status|connection)\b", re.I), "gmail_status", {}, ""),
    (re.compile(r"\binbox summary\b|\bsummari[sz]e my inbox\b|\bwhat needs (a )?repl(y|ies)\b", re.I), "inbox_summary", {}, "inbox"),
    (re.compile(r"\bhow (are|is) my (emails?|campaigns?|outreach) (doing|performing)\b|\banalytics overview\b", re.I), "analytics_overview", {}, "analytics"),
]
_UNSUPPORTED = re.compile(r"\b(pause|stop|resume)\b.*\b(all|every)\b.*\bcampaigns?\b|\b(my|our|change|cancel|update|upgrade|manage|view|pay)\b.*\b(billing|subscriptions?|payments?)\b", re.I)


_WRITE = re.compile(r"\b(cancel|delete|remove|stop|send|schedule|start|pause|resume|create|draft|write|reply|follow up with|compose|make|set up)\b", re.I)


_NOT_DIRECT = re.compile(r"\b(summari[sz]e|summary|from|about|who|why|which|reply|replied|how many|compare|oldest|newest|biggest)\b", re.I)
_CHAT = re.compile(r"^\s*(thanks|thank you|thx|ok|okay|cool|great|got it|that'?s all|that is all|nothing|never ?mind|no thanks|perfect)[\s.!]*$", re.I)
_HELLO = re.compile(r"^\s*(hi|hello|hey|good (morning|afternoon|evening))( there| copilot| pilot)?[\s.!]*$", re.I)
_WHERE = re.compile(r"\bwhat can i do (here|on this (page|screen))\b|\bwhere am i\b|\bwhat(?:'s| is) this (page|screen)\b|\bexplain this (page|screen)\b", re.I)
_HOWTO = re.compile(r"^\s*(?:how (?:do|does|can) (?:i |the |a )?(?:use |set up )?(.+?)(?: work)?|what (?:is|are) (?:the )?(.+?)|explain (?:the )?(.+?)|tell me about (?:the )?(.+?))\s*[?.!]*\s*$", re.I)
_FROM = re.compile(r"^\s*(?:please\s+)?(?:find|show|search(?: for)?|look up|get|list)\s+(?:me\s+)?(?:all\s+)?(?:the\s+)?(?:emails?|mails?|messages?)\s+(?:from|by)\s+(.{2,40}?)\s*[.?!]*\s*$", re.I)


def local_answer(text: str, page: str = ""):
    """Answers that need neither the model nor the database. Returns the sentence, or None."""
    from backend.assistant import knowledge
    t = text.strip()
    if len(t) > 140:
        return None
    if _CHAT.match(t):
        return "You're welcome. Tell me if you need anything else."
    if _HELLO.match(t):
        return "Hi! What would you like to do? I can open a screen, find emails, or prepare follow-ups."
    if _WHERE.search(t) and knowledge.SCREEN_HELP.get((page or "").lower()):
        return knowledge.SCREEN_HELP[page.lower()]
    m = _HOWTO.match(t)
    if m:
        topic = next((g for g in m.groups() if g), "").lower()
        for key, val in knowledge.TOPICS.items():          # only an exact topic name: anything fuzzier goes to the model
            if key == topic or key.rstrip("s") == topic.rstrip("s") or (topic.startswith(key) and len(topic) <= len(key) + 12):
                return val
    return None


_COUNT = re.compile(r"\bhow (?:many|much)\b.*\b(?:emails?|mails?|messages?)\b.*\b(sent|delivered|replied|bounced|failed|opened)\b|"
                    r"\b(?:number|count|total)\b.*\b(?:emails?|mails?)\b.*\b(sent|delivered|replied|bounced|failed|opened)\b|"
                    r"\bhow many (?:emails?|mails?) (?:have |did |has )?(?:i|we) (sent|send)\b", re.I)
_PERIODS = [(re.compile(r"\btoday\b", re.I), 1, "today"), (re.compile(r"\b(this|last|past)\s+week\b|\b7 days\b", re.I), 7, "in the last 7 days"),
            (re.compile(r"\b(this|last|past)\s+month\b|\b30 days\b", re.I), 30, "in the last 30 days"),
            (re.compile(r"\b(this|last|past)\s+year\b|\b(365|12 months)\b", re.I), 365, "in the last year")]


def _count_question(t: str):
    m = _COUNT.search(t)
    if not m:
        return None
    word = next(g for g in m.groups() if g).lower()
    word = "sent" if word == "send" else word
    for rx, days, label in _PERIODS:
        if rx.search(t):
            return "analytics_overview", {"days": days}, f"count:{word}:{days}:{label}"
    return "analytics_overview", {"days": 365}, f"count:{word}:365:in the last year"


def direct(text: str):
    """(tool, args, label) for a plain read-only question, else None."""
    raw = text.strip()
    if len(raw) > 140:
        return None
    m = _FROM.match(raw)                                   # names are matched on the original words, never "corrected"
    if m and not _WRITE.search(raw):
        return "search_inbox", {"query": m.group(1).strip(), "days": 90}, "from " + m.group(1).strip()
    t = _fix(raw)
    if _WRITE.search(t):
        return None
    c = _count_question(t)
    if c:
        return c
    if _NOT_DIRECT.search(t):
        return None
    for rx, tool, args, label in _DIRECT:
        if rx.search(t):
            return tool, args, label
    return None


def _direct_say(label: str, res: "tools.ToolResult") -> str:
    if not res.ok:
        return res.error or "I could not read that."
    if label.startswith("count:"):
        _c, word, days, period = label.split(":", 3)
        tot = (res.data or {}).get("totals", {})
        n = int(tot.get(word, 0) or 0)
        s_ = "" if n == 1 else "s"
        say = {"sent": f"You sent {n} email{s_} {period}.",
               "delivered": f"{n} email{s_} {'was' if n == 1 else 'were'} delivered {period}.",
               "replied": f"{n} email{s_} got a reply {period}.",
               "bounced": f"{n} email{s_} bounced {period}.",
               "failed": f"{n} email{s_} failed to send {period}.",
               "opened": f"{n} email{s_} {'was' if n == 1 else 'were'} opened {period}."}[word]
        if word == "sent" and n:
            say += f" {int(tot.get('delivered', 0) or 0)} delivered, {int(tot.get('replied', 0) or 0)} replied."
        return say
    card = res.card or {}
    rows = card.get("rows")
    if rows is not None and label.startswith("from "):
        n = (res.data or {}).get("total_matching", len(rows))
        return f"I found no emails {label}." if n == 0 else f"I found {n} email{'s' if n != 1 else ''} {label}." + (" The newest is shown below." if n > 1 else "")
    if rows is not None:
        n = len(rows)
        if n == 1 and label.endswith("s"):
            label = label[:-1]                                  # "1 scheduled email", not "1 scheduled emails"
        return f"You have no {label} right now." if n == 0 else f"Here {'is' if n == 1 else 'are'} your {n} {label}." if n < 8 else f"Here are your latest {label}."
    return {"gmail_status": "Here is your Gmail connection status.", "inbox_summary": "Here is your inbox summary.", "analytics_overview": "Here is your analytics overview."}.get(
        "gmail_status" if "gmail" in str(card.get("title", "")).lower() else label and ("inbox_summary" if label == "inbox" else "analytics_overview"), "Here you go.")


# ------------------------------------------------------------------ one chat turn

def chat(db: Session, conv: Optional[AssistantConversation], text: str, tz: str = "UTC", voice: bool = False,
         page: str = "", emit=None) -> dict:
    """emit(event, data) is optional: lets the streaming endpoint tell the client what is happening (status/ui/delta)."""
    emit = emit or (lambda *_a, **_k: None)
    tz = _safe_tz(tz or "UTC")
    if conv is None:
        conv = AssistantConversation(title=text.strip()[:60] or "New chat")
        db.add(conv)
        db.commit()
        db.refresh(conv)
    user_msg = _add(db, conv, "user", text.strip())

    pending = _latest_pending(db, conv)
    if pending and YES.match(text):                  # the confirmation is decided here, never by the model
        res = confirm_action(db, pending.id, tz)
        out = _reply_for_action(db, conv, user_msg, res)
        out["resolved"] = [{"id": pending.id, "status": res["status"], "result": res["message"]}]      # lets the browser retire the card's buttons
        return out
    if pending and _declines(text):
        cancel_action(db, pending.id)
        out = _finish(db, conv, user_msg, "Okay, I cancelled that. Nothing was changed.", [], [], None, None)
        out["resolved"] = [{"id": pending.id, "status": "cancelled", "result": ""}]
        return out

    norm = _fix(text)
    quick = instant(norm)
    if quick:
        return _finish(db, conv, user_msg, quick[0], [], quick[1], None, None)

    if _UNSUPPORTED.search(text) and not re.search(r"\b(emails?|mails?|subject|messages?|sent|inbox)\b", text, re.I):   # "emails about my invoice" is a mail question
        return _finish(db, conv, user_msg, "I can't do that one from here. I can pause or resume a single follow-up, cancel a scheduled email, "
                       "or take you to the right page. Which would you like?", [], [], None, None)
    la = local_answer(norm, page)
    if la:
        return _finish(db, conv, user_msg, la, [], [], None, None)
    from backend.assistant import compose
    sm = compose.match_send(text)
    if sm:                                                                 # "send mail to a@b.com that I'm not coming tomorrow": write it, then ask OK before sending
        emit("status", "Writing your email")
        ai_down = False
        try:
            subject, body = compose.write_email(f"Email to {sm[0]}: {sm[1]}", compose.sender_name(db), tz, lambda st: emit("status", st))
        except Exception:
            db.rollback()
            ai_down = True                                                 # AI busy or out of quota: still do the job with the user's own words
            subject, body = compose.plain_email(sm[1], compose.sender_name(db))
        res = run_tool(Ctx(db=db, tz=tz, conversation_id=conv.id), {"tool": "send_email", "args": {"to": sm[0], "subject": subject, "body": body}})
        if not res.ok or not res.pending_action:
            return _finish(db, conv, user_msg, f"I wrote the email but couldn't prepare it to send: {res.error or 'unknown problem'}.", [{"type": "drafts", "title": "Draft email", "items": [{"to": sm[0], "subject": subject, "body": body}]}], [], None, None)
        a = scoped(db, AssistantAction).filter(AssistantAction.id == res.pending_action).first()
        cards = [{"type": "drafts", "title": "Email to send", "items": [{"to": sm[0], "subject": subject, "body": body}]}, {"type": "confirm", "action_id": a.id, "summary": a.summary}]
        return _finish(db, conv, user_msg, (f"The AI service is unavailable right now, so I used your own words. Subject: {subject}. " if ai_down else f"I wrote it. Subject: {subject}. ") + "Nothing has been sent yet. Confirm below, or say yes, to send it.", cards, [], None, res.pending_action)

    brief = compose.match(text)
    if brief is not None:                                                  # "write an email for 2 days leave": one model call, subject + body
        if not brief:
            return _finish(db, conv, user_msg, "Happy to write it. What is the email about, and who is it for? For example: \u201cwrite an email to my manager "
                           "asking for 2 days leave\u201d.", [], [], None, None)
        emit("status", "Writing your email")
        try:
            subject, body = compose.write_email(brief, compose.sender_name(db), tz, lambda st: emit("status", st))
        except TimeoutError:
            return _finish(db, conv, user_msg, "The AI service is slow right now and didn't finish your email. Nothing was lost: say \u201ctry again\u201d "
                           "or send the same request again.", [], [], None, None)
        except Exception:
            db.rollback()
            return _finish(db, conv, user_msg, "I couldn't reach the AI service just now, so I haven't written the email. Please try again in a moment.", [], [], None, None)
        to = (re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", brief) or [None])[0] if re.search(r"@", brief) else ""
        card = {"type": "drafts", "title": "Draft email", "items": [{"to": to or "", "subject": subject, "body": body}]}
        return _finish(db, conv, user_msg, f"Here's your draft. Subject: {subject}. " + ("Say \u201csend it\u201d to prepare it for your OK, or tell me what to change."
                       if to else "Tell me who to send it to, or what to change."), [card], [], None, None)

    recent = scoped(db, AssistantMessage).filter(AssistantMessage.conversation_id == conv.id, AssistantMessage.id != user_msg.id) \
        .order_by(AssistantMessage.id.desc()).limit(8).all()[::-1]          # bounded: a long chat must not slow every turn

    try:                                                                 # questions about the user's own mail: answered from the database, no model call
        from backend.assistant import mailquery
        mq = mailquery.answer_text(db, text, tz, [m.content for m in recent if m.role == "user"])
    except Exception:
        db.rollback()
        mq = None
    if mq is not None:
        emit("status", "Looking that up")
        return _finish(db, conv, user_msg, mq.say, [mq.card] if mq.card else [], [], [{"tool": "query_mail", "items": mq.refs}] if mq.refs else None, None)

    dq = direct(text)
    if dq:
        emit("status", "Looking that up")
        ctx0 = Ctx(db=db, tz=tz, conversation_id=conv.id)
        res = run_tool(ctx0, {"tool": dq[0], "args": dq[1]})
        return _finish(db, conv, user_msg, _direct_say(dq[2], res), [res.card] if res.ok and res.card else [], list(res.ui) if res.ok else [],
                       [{"tool": dq[0], "items": res.refs}] if res.refs else None, None)

    history = [{"role": m.role, "content": m.content + _draft_text(m)} for m in recent] + [{"role": "user", "content": text.strip()}]
    refs_block = _refs_block(recent)
    note = (f'There is an action waiting for the user\'s confirmation: "{pending.summary}". Do not prepare it again; remind them to confirm if relevant.'
            if pending else "")
    ctx = Ctx(db=db, tz=tz, conversation_id=conv.id)
    scratch, cards, ui, refs, seen = [], [], [], [], set()
    pending_id: Optional[str] = None
    say = ""

    try:
        for _step in range(MAX_STEPS):
            emit("status", "Thinking" if _step == 0 else "Working on it")
            from backend.assistant import knowledge
            plan = planner.plan(planner.build_prompt(history, refs_block, scratch, _now_text(tz), tz, voice, note, knowledge.page_note(page)),
                                on_say=lambda d: emit("delta", d))
            if not plan.calls:
                say = plan.say
                break
            for call in plan.calls:
                sig = json.dumps(call, sort_keys=True, default=str)
                if sig in seen:                              # the model repeating itself must not repeat side effects
                    scratch.append({"tool": call.get("tool"), "error": "You already made this exact call. Use its result."})
                    continue
                seen.add(sig)
                emit("status", "Running " + str(call.get("tool", "")).replace("_", " "))
                res = run_tool(ctx, call)
                scratch.append({"tool": call.get("tool"), **({"result": res.data} if res.ok else {"error": res.error})})
                if res.ok and res.card:
                    cards.append(res.card)
                if res.ok:
                    ui.extend(res.ui)
                if res.refs:
                    refs.append({"tool": call["tool"], "items": res.refs})
                if res.pending_action:
                    pending_id = res.pending_action
            if pending_id:                                   # stop here: the user decides what happens next (no extra model call)
                say = plan.say
                break
            if all(c.get("tool") in ("query_mail", "read_replies") for c in plan.calls) and not any("error" in x for x in scratch[-len(plan.calls):]):
                say = " ".join(str(x["result"].get("answer", "")) for x in scratch[-len(plan.calls):] if "result" in x).strip() or plan.say     # the answer comes from the data
                emit("delta", say)
                break
            if plan.final and cards and plan.say.strip() and all(c.get("tool") in REGISTRY and REGISTRY[c["tool"]].risk == "read" for c in plan.calls) \
                    and not any("error" in x for x in scratch[-len(plan.calls):]):
                n = sum(len(c.get("rows", [])) for c in cards if c.get("rows") is not None)
                say = plan.say.strip() + (f" {n} found." if n else " Nothing matched.")      # the count comes from the data, not the model
                emit("delta", say)
                break
            if plan.say.strip() and all(REGISTRY[c["tool"]].risk == "ui" for c in plan.calls if c.get("tool") in REGISTRY) \
                    and all(c.get("tool") in REGISTRY for c in plan.calls):
                say = plan.say                               # navigation/theme only: nothing to wait for, so answer now
                break
        else:
            say = "That took more steps than I allow in one go. Tell me which part to continue with."
    except TimeoutError:
        return _finish(db, conv, user_msg, "That took too long, so I stopped. Nothing was changed. Please try again, or ask it another way, for example \u201cemails I sent on 8 Dec\u201d or \u201cwho hasn't replied?\u201d.", [], [], None, None)
    except Exception:
        db.rollback()
        return _finish(db, conv, user_msg, "I could not reach the AI service just now, so I did nothing. Please try again in a moment.", [], [], None, None)

    if pending_id:
        a = scoped(db, AssistantAction).filter(AssistantAction.id == pending_id).first()
        say = (say.strip() + "\n\n" if say.strip() else "") + "Nothing has been done yet. Confirm below, or say yes, to go ahead."
        cards.append({"type": "confirm", "action_id": a.id, "summary": a.summary})
    if not say.strip() and not cards and not ui:
        say = "I'm not sure I understood that. Could you say it another way?"          # never answer with nothing
    return _finish(db, conv, user_msg, say.strip() or "Done.", cards, ui, refs, pending_id)


def run_tool(ctx: Ctx, call: dict) -> tools.ToolResult:
    name = call.get("tool")
    try:
        t, args = tools.validate(name, call.get("args") or {})
    except KeyError:
        return tools.ToolResult(ok=False, error=f"There is no tool called '{name}'. Use only the listed tools.")
    except (ValidationError, ValueError, TypeError) as exc:
        msg = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
        loc = ".".join(str(x) for x in exc.errors()[0]["loc"]) if isinstance(exc, ValidationError) and exc.errors() else ""
        return tools.ToolResult(ok=False, error=f"Bad arguments for {name}: {loc} {msg}".strip())
    try:
        return t.run(ctx, args)
    except Exception as exc:
        ctx.db.rollback()
        return tools.ToolResult(ok=False, error=f"{name} failed: {str(exc)[:200]}")


def _finish(db, conv, user_msg, say, cards, ui, refs, action_id) -> dict:
    m = _add(db, conv, "assistant", say, cards=cards, ui=ui, refs=refs, action_id=action_id)
    return {"conversation_id": conv.id, "title": conv.title, "message": msg_json(m, db)}


# ------------------------------------------------------------------ confirmation

def confirm_action(db: Session, action_id: str, tz: str = "UTC") -> dict:
    """Runs a prepared action at most once. Returns {status, ok, message}. Messages come only from what the backend really did."""
    a = scoped(db, AssistantAction).filter(AssistantAction.id == action_id).first()
    if not a:
        return {"status": "missing", "ok": False, "message": "I can't find that action."}
    if a.status in ("done", "failed"):
        r = json.loads(a.result) if a.result else {}
        return {"status": a.status, "ok": a.status == "done", "message": (r.get("message") or "Already handled.") + " (It was already run; it was not repeated.)"}
    if a.status == "cancelled":
        return {"status": "cancelled", "ok": False, "message": "That action was cancelled, so nothing was done."}
    if a.status == "running":
        return {"status": "running", "ok": False, "message": "That action is already running."}
    if datetime.utcnow() - a.created_at > timedelta(minutes=ACTION_TTL_MINUTES):
        a.status = "expired"
        db.commit()
        return {"status": "expired", "ok": False, "message": "That request expired. Ask me again and I'll prepare it afresh."}
    claimed = db.execute(update(AssistantAction).where(AssistantAction.id == a.id, AssistantAction.owner_email == current_user(),
                                                       AssistantAction.status == "pending").values(status="running")
                         .execution_options(synchronize_session=False)).rowcount
    db.commit()
    if claimed != 1:                                          # a second click or tab got there first
        return {"status": "running", "ok": False, "message": "That action is already being handled."}
    ctx = Ctx(db=db, tz=_safe_tz(tz), conversation_id=a.conversation_id)
    t = REGISTRY.get(a.tool)
    try:
        if not t or not t.execute:
            raise RuntimeError("unknown action")
        out = t.execute(ctx, json.loads(a.args))
    except Exception as exc:
        db.rollback()
        out = {"ok": False, "message": f"It failed: {str(exc)[:160]}. Nothing may have been done; check the relevant screen before retrying."}
    a = scoped(db, AssistantAction).filter(AssistantAction.id == action_id).first()
    a.status = "done" if out.get("ok") else "failed"
    a.result = json.dumps(out, ensure_ascii=False, default=str)
    a.resolved_at = datetime.utcnow()
    db.commit()
    return {"status": a.status, "ok": bool(out.get("ok")), "message": out["message"], "ran": True}


def cancel_action(db: Session, action_id: str) -> dict:
    a = scoped(db, AssistantAction).filter(AssistantAction.id == action_id).first()
    if not a:
        return {"status": "missing", "ok": False, "message": "I can't find that action."}
    n = db.execute(update(AssistantAction).where(AssistantAction.id == a.id, AssistantAction.owner_email == current_user(),
                                                 AssistantAction.status == "pending").values(status="cancelled", resolved_at=datetime.utcnow())
                   .execution_options(synchronize_session=False)).rowcount
    db.commit()
    return {"status": "cancelled" if n else a.status, "ok": bool(n), "message": "Cancelled. Nothing was changed." if n else f"That action is already {a.status}."}


def _reply_for_action(db, conv, user_msg, result: dict) -> dict:
    cards = [{"type": "notice", "tone": "ok" if result["ok"] else "warn", "text": result["message"]}]
    return _finish(db, conv, user_msg, result["message"], cards, [], None, None)


def record_action_result(db: Session, conv_id: Optional[int], result: dict) -> Optional[dict]:
    """Button path: store the real outcome in the chat so it survives a reload."""
    conv = get_conversation(db, conv_id) if conv_id else None
    if not conv:
        return None
    cards = [{"type": "notice", "tone": "ok" if result["ok"] else "warn", "text": result["message"]}]
    return msg_json(_add(db, conv, "assistant", result["message"], cards=cards), db)
