"""'Write an email for a 2 day leave' -> a finished draft: a proper subject line and a good body.

This is its own fast path. The general planner would first spend one model call deciding to write, then a second one writing, and every
model call can stall. Here the request goes straight to ONE model call that returns both the subject and the body, with a patient
timeout and a second attempt started in parallel if the first one stalls. Nothing is sent: the draft is shown and the user decides.
"""
import contextvars
import json
import queue
import re
import time
from datetime import datetime
from typing import Optional, Tuple
from zoneinfo import ZoneInfo

from backend.assistant import planner
from backend.user_context import current_user

TOTAL_SECONDS = 60          # patience for one draft
SECOND_TRY_AFTER = 15       # nothing back yet: ask again in parallel, first good answer wins

_VERB = r"(?:write|draft|generate|compose|create|make|prepare|type|give me|i need|i want|need|want)"
_NOUN = r"(?:e-?mail|mail|letter|message|application|request)"
_ADJ = r"(?:(?:good|nice|great|best|perfect|professional|formal|polite|short|long|detailed|simple|brief|proper|solid|strong|catchy)\s+)*"
_COMPOSE = re.compile(r"^\s*(?:please\s+|pls\s+|can you\s+|could you\s+|would you\s+|will you\s+)?(?:" + _VERB + r")\s+(?:me\s+)?(?:an?\s+|one\s+|the\s+)?" + _ADJ + r"(?P<pre>(?:[\w'-]+\s+){0,3}?)(?P<noun>" + _NOUN + r")\b(?P<rest>.*)$",
                      re.I | re.S)
_ALSO = re.compile(r"^\s*(?:please\s+)?(?:an?\s+)?" + _ADJ + r"(?:e-?mail|mail|letter)\s+(?:for|about|to|regarding|requesting|asking)\b(.*)$", re.I | re.S)
_LEAD = re.compile(r"^[\s,:;.\-–]*(?:for|about|regarding|on|to|that|which|saying|says|requesting|asking(?: for)?|of)?\s*", re.I)


def match(text: str) -> Optional[str]:
    """The brief ('for 2 days leave') when the user asks to write an email, '' when they gave no topic, None when it is something else."""
    t = (text or "").strip()
    if not t or len(t) > 1500:
        return None
    m = _COMPOSE.match(t)
    if m:
        pre, noun, rest = m.group("pre").strip(), m.group("noun"), m.group("rest").strip()
    else:
        m = _ALSO.match(t)
        if not m:
            return None
        pre, noun, rest = "", "email", m.group(1).strip()
    if re.match(r"^(?:to|for)\s+(?:send|schedule)\b", rest, re.I):          # "write an email to send later" is not a topic
        rest = ""
    rest = rest.strip(" \t\n.,;:")
    if re.search(r"\b(?:about|on|of|for|to|with|in|from|regarding|that|which|how|why|what|using|containing)\b", pre, re.I):
        return None                                                   # "write a haiku about email" is a poem, not an email to write
    pre = re.sub(r"^(?:an?|the|one|new|another|me)\s+", "", pre, flags=re.I).strip()
    topic = (pre + " " + noun if pre else "") + (" " if pre and rest else "") + rest if pre else rest
    topic = topic.strip()
    probe = _LEAD.sub("", topic, count=1).strip(" \t\n.,;:")
    if re.fullmatch(r"(?:now|please|pls|quickly|fast|asap|for me|me|it|one)?", probe, re.I):
        return ""
    return topic


_ADDR = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
_SEND = re.compile(r"^\s*(?:please\s+|pls\s+|can you\s+|could you\s+)?(?:send|mail|email|shoot|drop)\s+(?:an?\s+|one\s+|the\s+)?(?:(?:short|quick|polite|formal)\s+)?(?:e-?mail|mail|message|note)?\s*"
                   r"(?:(?:to|for)\s+)?(?P<to>" + _ADDR + r")\s*[,:;-]?\s*(?P<rest>.*)$", re.I | re.S)


def match_send(text: str) -> Optional[Tuple[str, str]]:
    """'send mail to a@b.com that I am not coming tomorrow' -> (address, what to say). None when no address or no message."""
    m = _SEND.match((text or "").strip())
    if not m:
        return None
    rest = m.group("rest").strip(" \t\n.,;:")
    rest = re.sub(r"^(?:saying|says|that|about|regarding|telling (?:him|her|them)(?: that)?|to say|to tell (?:him|her|them)(?: that)?|with(?: the)? message)\b[\s:,-]*", "", rest, flags=re.I).strip()
    if len(rest) < 3:
        return None
    return m.group("to"), rest


def plain_email(message: str, name: str) -> Tuple[str, str]:
    """No-AI fallback when every model is down: the user's own words in a simple, polite email (they confirm before anything is sent)."""
    msg = re.sub(r"\s+", " ", message).strip(" .")
    first = msg[:1].upper() + msg[1:]
    if re.match(r"(?i)^i\b", msg):
        first = "I" + msg[1:] if msg[:1].lower() == "i" and not msg.startswith("I") else first
    words = msg.split()
    subject = " ".join(words[:8]).capitalize() + ("..." if len(words) > 8 else "")
    body = f"Hi,\n\n{first}.\n\nThanks,\n{name or ''}".rstrip()
    return subject, body


def sender_name(db) -> str:
    """The signed-in user's real name for the sign-off (never someone else's)."""
    from backend.models import GmailAccount, UserAccount
    from backend.tenancy import scoped
    me = current_user() or ""
    name = ""
    try:
        u = db.query(UserAccount).filter(UserAccount.email == me).first()
        name = (u.name or "").strip() if u else ""
        if not name:
            g = scoped(db, GmailAccount).first()
            name = (g.display_name or "").strip() if g else ""
    except Exception:
        db.rollback()
    if not name and me:
        name = re.sub(r"[._\d]+", " ", me.split("@")[0]).strip().title()
    return name


def _prompt(brief: str, name: str, tz: str) -> str:
    today = datetime.now(ZoneInfo(tz)).strftime("%A %d %B %Y")
    return f"""You write emails for a busy person. Write ONE complete, ready-to-send email from the request below.

Request: {brief}
Today is {today}. The sender's name is {name or "(unknown)"}.

Rules:
- Subject: short, specific and professional, naming the actual purpose (for example "Leave Request - 2 Days", "Follow-up on Invoice 1042", "Meeting Request for Thursday"). No quotes, no "Subject:" prefix.
- Body: a polished email with a greeting, 2-3 short paragraphs that cover what was asked (the reason, the dates or amounts, what the sender wants from the reader, and thanks), and a sign-off. Natural, warm and professional. No filler.
- Greeting: if the request says who it is for, use it ("Dear Mr. Rao,", "Hi Priya,", "Dear Manager,"). If not, use "Dear Sir/Madam,".
- Use ONLY facts from the request. For a fact that is needed but not given (exact dates, a person's name, a reason), put a short placeholder in square brackets such as [start date]. Never invent facts.
- End with "Best regards," or "Sincerely," then {name or "[Your name]"}.
- Plain text only, no markdown, no bullet symbols unless the request needs a list.

Reply with ONE JSON object and nothing else: {{"subject": "<subject>", "body": "<body with \\n line breaks>"}}"""


def _parse(text: str) -> Optional[Tuple[str, str]]:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            subject, body = str(d.get("subject", "")).strip(), str(d.get("body", "")).strip()
            if subject and body:
                return subject.strip("\"' "), body
        except ValueError:
            pass
    m = re.search(r"subject\s*[:\-]\s*(.+?)\s*\n+(.*)$", text, re.I | re.S)        # the model ignored the JSON format
    if m and m.group(2).strip():
        return m.group(1).strip("\"' *"), m.group(2).strip()
    return None


def _model_call(prompt: str) -> str:
    return planner._invoke(prompt)


def write_email(brief: str, name: str, tz: str, on_status=None) -> Tuple[str, str]:
    """(subject, body). Raises TimeoutError / RuntimeError when the model cannot answer within TOTAL_SECONDS."""
    prompt = _prompt(brief, name, tz)
    done: "queue.Queue" = queue.Queue()
    base = contextvars.copy_context()                    # the pool thread must see the signed-in user

    def attempt():
        try:
            done.put(("ok", base.copy().run(_model_call, prompt)))
        except Exception as exc:
            done.put(("err", exc))

    t0 = time.time()
    planner._POOL.submit(attempt)
    started, failed, second_at = 1, 0, SECOND_TRY_AFTER
    last_exc: Optional[Exception] = None
    while True:
        left = TOTAL_SECONDS - (time.time() - t0)
        if left <= 0:
            raise TimeoutError("The assistant took too long to write that.")
        wait = left if started > 1 else min(left, max(0.05, second_at - (time.time() - t0)))
        try:
            kind, val = done.get(timeout=wait)
        except queue.Empty:
            if started == 1:
                if on_status:
                    on_status("Still writing")
                planner._POOL.submit(attempt)            # the first request is stuck: ask again in parallel
                started += 1
            continue
        if kind == "ok":
            parsed = _parse(val)
            if parsed:
                return parsed
            last_exc = RuntimeError("The assistant's answer was not an email.")
        else:
            last_exc = val
        failed += 1
        if failed >= started:
            if started >= 2:
                raise last_exc
            planner._POOL.submit(attempt)                # one fast retry after an error or an unusable answer
            started += 1
