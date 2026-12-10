"""Questions about the user's own mail, answered straight from the database.

One engine, two doors:
  * `answer_text()` reads an ordinary English question (typos tolerated, dates like "yesterday" / "on the 8th" / "last week",
    names, counts, "this person" from earlier in the chat) and answers it with no AI call at all, in milliseconds.
  * the `query_mail` tool (backend/assistant/tools.py) lets the model fill in the same structured question when the wording is
    too unusual for the reader, still answered by this engine.

Everything runs through `scoped()`, so a question can only ever see the signed-in user's rows. Nothing here writes data and
nothing is invented: when there is no data, the answer says so and says why.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from backend.models import Email, FollowUpSequence, InboxMessage
from backend.tenancy import scoped

MAX_ROWS = 25
DEFAULT_ROWS = 10


@dataclass
class Spec:
    source: str = "sent"                    # sent | received | followups
    op: str = "list"                        # list | count | group | last | reply_check
    person: str = ""                        # name or address fragment (recipient for sent, sender for received)
    subject: str = ""
    start: Optional[datetime] = None        # naive UTC, inclusive
    end: Optional[datetime] = None          # naive UTC, exclusive
    period: str = ""                        # words for the answer: "yesterday", "on 8 Dec", ...
    replied: Optional[bool] = None
    bounced: Optional[bool] = None
    failed: Optional[bool] = None
    opened: Optional[bool] = None
    unread: Optional[bool] = None
    starred: Optional[bool] = None
    archived: Optional[bool] = None
    distinct: bool = False                  # count people, not messages
    limit: int = DEFAULT_ROWS
    offset: int = 0


@dataclass
class Answer:
    say: str
    card: Optional[dict] = None
    data: dict = field(default_factory=dict)
    refs: Optional[List[dict]] = None


# ------------------------------------------------------------------ reading the question

_NUM = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        "fifteen": 15, "twenty": 20}
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_MON_RX = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

_STOP = set("""history list summary activity stats address log i we im ive id u me my mine you your us our them they him her he she it its anyone anybody everyone everybody someone somebody people person persons whom who what
which this that these those the a an any all each every there here contacts contact recipients recipient senders sender emails email mails mail messages message
follow followup followups ups up today yesterday tomorrow last past next week weeks month months year years day days on in at since before after from to by with
about for of and or not no yet ever again also still just only more less than then so if when where why how did does do has have had is are was were be been
been will would can could should may might replied reply replies replying respond responded answer answered sent send sending emailed mailed""".split()) | set(_WEEKDAYS) | set(_MONTHS)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PREP = re.compile(r"\b(?:to|from|with|by|for|emailed|mailed|messaged|contacted|email|mail)\s+((?:[\w.'’-]+\s*){1,4})", re.I)
_DID = re.compile(r"\b(?:did|has|have|does|do|is|was)\s+((?:[\w.'’-]+\s+){1,3}?)(?:ever\s+|already\s+|yet\s+)?(?:repl(?:y|ied)|respond(?:ed)?|answer(?:ed)?|write|wrote|email|get back|got back|reach|get|got|receive|received|give|gave|given|send|sent|say|said|tell|told|mention|mentioned)\b", re.I)
_PRONOUN = re.compile(r"\b(?:this|that|the same)\s+(?:person|contact|guy|sender|one|recipient)\b|\b(?:him|her|them|he|she|they|his|their)\b", re.I)
_POSS = [re.compile(r"\b(?:latest|last|recent|newest|the|his|her)?\s*((?:[\w.'’-]+\s+){0,2}?[\w.'’-]+)(?:'s|’s)\s+(?:latest\s+|last\s+|recent\s+)?(?:repl|respon|messag|email|mail)", re.I),
         re.compile(r"\b(?:latest|last|recent|newest)\s+((?:[\w.'’-]+\s+){1,2}?)(?:repl|respon)", re.I)]
_SUBJECT = [re.compile(r"[\"“'‘]([^\"”'’]{2,80})[\"”'’]"),
            re.compile(r"\b(?:subject|titled|called|named)\s*(?:is\s+|of\s+|:)?\s*(?:containing\s+|like\s+)?(.{2,60}?)\s*[?.!]*$", re.I),
            re.compile(r"\b(?:containing|contains|mentioning|mentions|regarding|about|matching)\s+(?:the\s+(?:word|subject|text)\s+)?(.{2,60}?)\s*[?.!]*$", re.I)]
_WRITE_START = re.compile(r"^\s*(?:please\s+|can you\s+|could you\s+)?(?:send|schedule|cancel|delete|remove|draft|write|compose|reply|create|start|stop|pause|resume|set up|forward)\b|^\s*(?:please\s+)?(?:email|mail|message|ping|text|ask|tell)\s+(?!history\b|list\b|summary\b|count\b|log\b|activity\b|stats\b|sent\b|received\b)\S", re.I)
_QUESTIONISH = re.compile(r"\b(how many|how much|who|whom|whose|which|what|when|did|do i|have i|has|have|show|list|find|any|is there|are there|count|number of|latest|last|top|recent|tell me|give me|display|check)\b", re.I)
_REASONING = re.compile(r"\bwhy\b|\bexplain\b|\bsummari[sz]e\b|\bcompare\b|\bdifference\b|\bsuggest|\brecommend|\bshould i\b|\banaly[sz]e\b|\binsights?\b|\badvice\b", re.I)
_REPLY_TEXT = re.compile(r"\bwhat\b.*\b(?:repl\w*|respon\w*|said|say|wrote|write|written|mention\w*|told|tell)\b|\b(?:repl(?:y|ies)|response|answer)\b.*\b(?:say|said|contain|text|content|mean|was)\b|"
                        r"\b(?:latest|last|recent|newest|first)\b.*\brepl(?:y|ies)\b(?!.*\b(?:count|how many)\b)|\bthe repl(?:y|ies)\b|\b(?:his|her|their) repl|\bshow\b.*\brepl(?:y|ies)\b|"
                        r"\bread\b.*\brepl", re.I)
_OTHER_TOPIC = re.compile(r"\bscheduled\b|\bgmail\b|\bsummari[sz]e|\bsummary\b|\banalytics\b|\bperform|\bdoing\b|\bneeds? (?:a )?repl|\btemplates?\b|\bcampaigns?\b|\bhow (?:do|does|can|to)\b", re.I)
_PERIOD_HINT = re.compile(r"\b(today|yesterday|this (?:week|month|year)|last (?:week|month|\d+ days)|on \d|\d{1,2}(?:st|nd|rd|th)|"
                          r"\d{1,2}\s*(?:" + _MON_RX + r")|(?:" + _MON_RX + r")\s*\d{1,2})\b", re.I)
_FRAGMENT = re.compile(r"^\s*(?:emails?|mails?|messages?|sent|unread|starred|archived|replies|replied|bounced|failed|follow[- ]?ups?|history|inbox|recipients?|contacts?)\b", re.I)
_MAILISH = re.compile(r"\b(emails?|e-mails?|emailed|mailed|messaged|wrote|written|bounced|failed|mails?|messages?|recipients?|contacts?|people|persons?|senders?|sent|history|inbox|repl(?:y|ied|ies)|follow[- ]?ups?|unread|starred|archived|thread|conversation)\b", re.I)


_LEAD = set("show list find get see read open view display give tell check what whats the latest last recent newest first".split())


def _clean_name(chunk: str, skip_lead: bool = False) -> str:
    out = []
    for tok in re.findall(r"[\w.'’+-]+", chunk):
        low = tok.lower().strip(".'’-")
        if skip_lead and not out and low in _LEAD:
            continue
        if not low or low in _STOP or low.isdigit() or re.fullmatch(r"\d+(st|nd|rd|th)", low):
            break
        out.append(tok.strip(".,"))
        if len(out) == 3:
            break
    return " ".join(out)


def extract_person(raw: str) -> str:
    m = _EMAIL.search(raw)
    if m:
        return m.group(0).lower()
    m = _DID.search(raw)
    if m:
        n = _clean_name(m.group(1))
        if n:
            return n
    for m in _PREP.finditer(raw):
        n = _clean_name(m.group(1))
        if n:
            return n
    for rx in _POSS:
        m = rx.search(raw)
        if m:
            n = _clean_name(m.group(1), skip_lead=True)
            if n:
                return n
    return ""


def extract_subject(raw: str) -> str:
    for rx in _SUBJECT:
        m = rx.search(raw)
        if m:
            s = m.group(1).strip(" \"'“”‘’.?!,")
            if s and s.lower() not in _STOP:
                return s
    return ""


def _month_num(word: str) -> int:
    return _MONTHS.index(word[:3].lower()) + 1


def _utc(dt_local: datetime) -> datetime:
    return dt_local.astimezone(timezone.utc).replace(tzinfo=None)


def parse_period(t: str, now: datetime) -> Optional[Tuple[datetime, datetime, str]]:
    """(start_utc, end_utc, words) for the date in the question, in the user's own time zone."""
    t = t.lower()
    d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day = timedelta(days=1)

    def span(a: datetime, b: datetime, label: str):
        return _utc(a), _utc(b), label

    def one_day(y: int, mo: int, d: int):
        try:
            a = datetime(y, mo, d, tzinfo=now.tzinfo)
        except ValueError:
            return None
        lab = "on " + a.strftime("%d %b %Y").lstrip("0")
        return span(a, a + day, lab)

    if re.search(r"\bday before yesterday\b", t):
        return span(d0 - 2 * day, d0 - day, "the day before yesterday")
    if re.search(r"\byesterday\b", t):
        return span(d0 - day, d0, "yesterday")
    if re.search(r"\btoday\b|\bso far today\b", t):
        return span(d0, d0 + day, "today")
    if re.search(r"\bthis week\b", t):
        mon = d0 - timedelta(days=d0.weekday())
        return span(mon, mon + 7 * day, "this week")
    if re.search(r"\blast week\b", t):
        mon = d0 - timedelta(days=d0.weekday())
        return span(mon - 7 * day, mon, "last week")
    if re.search(r"\bthis month\b", t):
        a = d0.replace(day=1)
        b = (a + timedelta(days=32)).replace(day=1)
        return span(a, b, "this month")
    if re.search(r"\blast month\b", t):
        b = d0.replace(day=1)
        a = (b - day).replace(day=1)
        return span(a, b, "last month")
    if re.search(r"\bthis year\b", t):
        return span(d0.replace(month=1, day=1), d0.replace(year=d0.year + 1, month=1, day=1), "this year")
    m = re.search(r"\b(?:last|past|previous)\s+(\d{1,3}|" + "|".join(_NUM) + r")\s+(day|week|month)s?\b", t)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _NUM[m.group(1)]
        days = n * {"day": 1, "week": 7, "month": 30}[m.group(2)]
        return span(d0 - (days - 1) * day, d0 + day, f"in the last {n} {m.group(2)}{'s' if n != 1 else ''}")
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        r = one_day(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if r:
            return r
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(" + _MON_RX + r")\b(?:\s+(\d{4}))?", t) or None
    if m:
        r = one_day(int(m.group(3) or d0.year), _month_num(m.group(2)), int(m.group(1)))
        if r:
            return r
    m = re.search(r"\b(" + _MON_RX + r")\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?", t)
    if m:
        r = one_day(int(m.group(3) or d0.year), _month_num(m.group(1)), int(m.group(2)))
        if r:
            return r
    m = re.search(r"\b(?:on\s+)?(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\b", t)
    if m:                                                    # "on the 8th": this month, or last month if that day has not happened yet
        n = int(m.group(1))
        y, mo = d0.year, d0.month
        if n > d0.day:
            mo, y = (12, y - 1) if mo == 1 else (mo - 1, y)
        r = one_day(y, mo, n)
        if r:
            return r
    for i, wd in enumerate(_WEEKDAYS):
        if re.search(r"\b(?:on\s+|last\s+)" + wd + r"\b", t):
            back = (d0.weekday() - i) % 7 or 7
            a = d0 - back * day
            return span(a, a + day, "on " + a.strftime("%A %d %b").replace(" 0", " "))
    m = re.search(r"\bin\s+(" + _MON_RX + r")\b(?:\s+(\d{4}))?", t)
    if m:
        mo = _month_num(m.group(1))
        y = int(m.group(2)) if m.group(2) else (d0.year if mo <= d0.month else d0.year - 1)
        a = datetime(y, mo, 1, tzinfo=now.tzinfo)
        b = (a + timedelta(days=32)).replace(day=1)
        return span(a, b, "in " + a.strftime("%B %Y"))
    return None


def _limit(t: str) -> Optional[int]:
    words = "|".join(_NUM)
    m = re.search(r"\b(?:latest|last|recent|top|first|newest|most recent)\s+(\d{1,2}|" + words + r")\b(?!\s+(?:day|week|month|year))", t) or \
        re.search(r"\b(\d{1,2}|" + words + r")\s+(?:latest|recent|newest|last)\b", t)
    if not m:
        return None
    n = m.group(1)
    return min(int(n) if n.isdigit() else _NUM[n], MAX_ROWS)


def parse(raw: str, tz: str, context_person: str = "", now: Optional[datetime] = None) -> Optional[Spec]:
    """The question as a Spec, or None when this is not a question about the user's mail."""
    raw = raw.strip()
    if not raw or len(raw) > 220 or _WRITE_START.match(raw):
        return None
    t = raw.lower()
    if _REASONING.search(t):                                         # reasoning over mail is for the AI, which then reads the data with its tools
        return None
    if not (_MAILISH.search(t) or _REPLY_TEXT.search(t)) or _OTHER_TOPIC.search(t):          # fragments such as "emails sent on 8th dec" are questions too
        return None
    if not _QUESTIONISH.search(t) and not (_PERIOD_HINT.search(t) or _FRAGMENT.search(t) or _REPLY_TEXT.search(t)):
        return None
    now = now or datetime.now(ZoneInfo(tz))
    sp = Spec()

    sp.person = extract_person(raw)
    if not sp.person and _PRONOUN.search(raw) and context_person:
        sp.person = context_person
    sp.subject = extract_subject(raw)
    if sp.subject and sp.person and sp.subject.lower().startswith(sp.person.lower()):
        sp.subject = ""
    per = parse_period(t, now)
    if per:
        sp.start, sp.end, sp.period = per

    if _REPLY_TEXT.search(t) and not re.search(r"\bhow many\b|\bwho\b|\bwhich\b|\bcount\b", t):      # "what did Sanket reply" wants the text of the reply
        if not sp.person:
            return None
        sp.source, sp.op = "sent", "reply_text"
        sp.limit = 1
        return sp
    followups = bool(re.search(r"follow[- ]?ups?", t))
    reply_q = bool(re.search(r"\b(did|has|have|does|is|was)\b.*\b(repl(?:y|ied|ies)|respond(?:ed)?|answer(?:ed)?|got back|get back)\b", t)) and bool(sp.person)
    inbound = bool(re.search(
        r"\b(?:emailed|mailed|messaged|wrote|written|sent|send)\s+(?:an?\s+)?(?:email\s+|mail\s+)?(?:to\s+)?me\b|\binbox\b|\bunread\b|\bstarred\b|\barchived\b|"
        r"\bwho (?:has |have |all )?(?:emailed|mailed|written|messaged)\b|\b(?:received|got)\b(?!.*\brepl)|\bemails? (?:i|we) (?:got|have|received)\b|\bdo i have\b.*\bemails?\b", t))
    if followups:
        sp.source = "followups"
    elif reply_q:
        sp.source, sp.op = "sent", "reply_check"
    elif inbound or (sp.person and re.search(r"\b(?:emails?|mails?|messages?)\s+(?:from|by)\b", t)):
        sp.source = "received"
    else:
        sp.source = "sent"

    # filters
    if re.search(r"\bunread\b", t):
        sp.unread = True
    elif re.search(r"\b(?:already\s+)?read\b", t) and sp.source == "received" and not re.search(r"\bunread\b", t) and not re.search(r"\bread (?:my|the)\b", t):
        sp.unread = False
    if re.search(r"\bstarred\b", t):
        sp.starred = True
    if re.search(r"\barchived\b", t):
        sp.archived = True
    if re.search(r"\b(hasn'?t|haven'?t|has not|have not|not yet|didn'?t|did not|no)\b.*\brepl|\bunanswered\b|\bwithout (?:a )?repl|\byet to repl|\bnot (?:been )?replied|\bnever repl", t):
        sp.replied = False
    elif re.search(r"\brepl(?:ied|ies|y)\b", t) and sp.source == "sent" and sp.op != "reply_check":
        sp.replied = True
    if re.search(r"\bbounced?\b", t):
        sp.bounced = True
    if re.search(r"\bfailed\b|\bfailures?\b", t) and sp.source == "sent":
        sp.failed = True
    if re.search(r"\bopened\b", t) and sp.source == "sent":
        sp.opened = True

    # what kind of answer
    count = bool(re.search(r"\bhow many\b|\bnumber of\b|\bcount\b|\btotal\b|\bhow much\b", t))
    group = bool(re.search(r"\bto whom\b|\bwho (?:all |else )?(?:did |have |had )?(?:i|we)\b|\bwho (?:has |have )?(?:emailed|mailed|written|messaged|sent|replied)\b|"
                           r"\bwhich (?:contacts?|people|persons?|recipients?|senders?)\b|\bwho (?:hasn'?t|haven'?t|has not|have not|didn'?t)\b|\brecipients\b|\bwho emailed\b", t))
    last_time = bool(re.search(r"\bwhen did i last\b|\blast time\b|\bwhen was the last\b", t))
    one = bool(re.search(r"\b(?:which|what) (?:email|mail|message)\b.*\b(?:top|latest|newest|last|first|most recent)\b|\b(?:top|newest|latest|most recent) (?:email|mail|message)\b", t)) \
        and not re.search(r"\b(?:emails|mails|messages)\b", t)
    people = bool(re.search(r"\b(?:people|persons?|contacts?|recipients?|senders?)\b", t))

    if sp.op != "reply_check":
        if last_time:
            sp.op, sp.limit = "last", 1
        elif count:
            sp.op, sp.distinct = "count", people
        elif group:
            sp.op = "group"
        elif one:
            sp.op, sp.limit = "last", 1
    n = _limit(t)
    if n and sp.op in ("list", "group"):
        sp.limit = n
    return sp


# ------------------------------------------------------------------ running it

def _name(n: Optional[str], addr: Optional[str]) -> str:
    n, addr = (n or "").strip(), (addr or "").strip()
    return n if n and n != addr else addr or "(unknown)"


def _day(d: Optional[datetime], tz: str) -> str:
    if not d:
        return "-"
    return d.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).strftime("%d %b %Y")


def _when(d: Optional[datetime], tz: str) -> str:
    if not d:
        return "-"
    return d.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).strftime("%d %b %Y, %I:%M %p").lstrip("0")


def _plural(n: int, one: str, many: Optional[str] = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _in(period: str) -> str:
    return f" {period}" if period else ""


def _like(col, needle: str):
    pat = "%" + needle.replace("%", "").replace("_", "") + "%"
    return col.ilike(pat)


def resolve_person(db: Session, person: str, source: str = "sent") -> str:
    """A name with a slip ('sanket biradr') still finds the person: if nothing matches as typed, take the closest name or address on file."""
    person = (person or "").strip()
    if not person or "@" in person:
        return person
    import difflib
    if source == "received":
        probe, cols = scoped(db, InboxMessage), (InboxMessage.sender_name, InboxMessage.sender_email)
    elif source == "followups":
        probe, cols = scoped(db, FollowUpSequence), (FollowUpSequence.recipient_name, FollowUpSequence.recipient_email)
    else:
        probe, cols = scoped(db, Email), (Email.recipient_name, Email.recipient_email)
    if probe.filter(or_(*[_like(c, person) for c in cols])).first() is not None:
        return person
    names = set()
    for n, a in probe.with_entities(*cols).distinct().limit(1000).all():
        for v in (n, (a or "").split("@")[0]):
            if v and v.strip():
                names.add(v.strip())
    low = {n.lower(): n for n in names}
    hit = difflib.get_close_matches(person.lower(), list(low), n=1, cutoff=0.75)
    return low[hit[0]] if hit else person


def _sent_query(db: Session, sp: Spec):
    q = scoped(db, Email)
    if sp.failed:
        q = q.filter(Email.status == "failed")
    else:
        q = q.filter(Email.status == "sent")
    if sp.person:
        q = q.filter(or_(_like(Email.recipient_email, sp.person), _like(Email.recipient_name, sp.person)))
    if sp.subject:
        q = q.filter(_like(Email.subject, sp.subject))
    when = func.coalesce(Email.sent_at, Email.created_at)
    if sp.start:
        q = q.filter(when >= sp.start)
    if sp.end:
        q = q.filter(when < sp.end)
    if sp.replied is True:
        q = q.filter(Email.replied_at.isnot(None))
    elif sp.replied is False:
        q = q.filter(Email.replied_at.is_(None), Email.bounced_at.is_(None))
    if sp.bounced:
        q = q.filter(Email.bounced_at.isnot(None))
    if sp.opened:
        q = q.filter(Email.opened_at.isnot(None))
    return q, when


def _sent_status(e: Email) -> str:
    return "Bounced" if e.bounced_at else "Replied" if e.replied_at else "Failed" if e.status == "failed" else "Sent"


def _who(sp: Spec) -> str:
    return f" to {sp.person}" if sp.person else ""


def _run_sent(db: Session, sp: Spec, tz: str) -> Answer:
    sp.person = resolve_person(db, sp.person, "sent")
    q, when = _sent_query(db, sp)
    total = q.count()
    verb = "failed to send" if sp.failed else "sent"
    if sp.op == "reply_check":
        any_sent = _sent_query(db, Spec(person=sp.person))[0]
        n_sent = any_sent.count()
        if n_sent == 0:
            return Answer(f"I couldn't find any email you sent to {sp.person}, so there is no reply to look for. "
                          f"If they wrote to you first, ask me about your inbox instead.", data={"sent": 0, "replied": 0})
        rq = any_sent.filter(Email.replied_at.isnot(None))
        n_rep = rq.count()
        if n_rep == 0:
            return Answer(f"No. {sp.person} has not replied to any of the {_plural(n_sent, 'email')} you sent them.", data={"sent": n_sent, "replied": 0})
        rows = rq.order_by(Email.replied_at.desc()).limit(sp.limit).all()
        first = rows[0]
        return Answer(f"Yes. {_name(first.recipient_name, first.recipient_email)} replied to {n_rep} of the {_plural(n_sent, 'email')} you sent them. "
                      f"The latest reply was on {_day(first.replied_at, tz)} to \"{first.subject}\".",
                      card=_sent_card(rows, tz, f"Replies from {sp.person} ({n_rep})"), data={"sent": n_sent, "replied": n_rep},
                      refs=_email_refs(rows))
    if total == 0 and sp.op != "count":
        if scoped(db, Email).filter(Email.status == "sent").count() == 0:
            return Answer("Nothing has been sent from this account yet, so there is nothing to look up.", data={"total": 0})
        if sp.replied is False and not (sp.person or sp.subject):
            return Answer(f"Nobody is waiting on a reply{_in(sp.period)}: everyone you emailed has replied or the email bounced.", data={"total": 0})
        what = "emails" if sp.person or sp.subject or sp.replied is not None or sp.bounced or sp.opened else "emails"
        filt = (f" to {sp.person}" if sp.person else "") + (f" with \"{sp.subject}\" in the subject" if sp.subject else "")
        return Answer(f"I found no {what}{filt}{_in(sp.period)}.", data={"total": 0})
    if sp.op == "count":
        if sp.distinct:
            n = q.with_entities(func.count(func.distinct(func.lower(Email.recipient_email)))).scalar() or 0
            what = "people replied to your emails" if sp.replied else "different people you emailed"
            if sp.replied is False:
                what = "people have not replied yet"
            return Answer(f"{n} {what}{_in(sp.period)}{'' if sp.person else ''}.".replace("1 people", "1 person"), data={"count": n, "emails": total})
        if sp.replied is True:
            return Answer(f"{_plural(total, 'of your emails got', 'of your emails got')} a reply{_in(sp.period)}.".replace("1 of your emails got", "1 of your emails got"), data={"count": total})
        if sp.replied is False:
            return Answer(f"{_plural(total, 'email')} {'is' if total == 1 else 'are'} still waiting for a reply{_in(sp.period)}.", data={"count": total})
        if sp.bounced:
            return Answer(f"{_plural(total, 'email')} bounced{_in(sp.period)}.", data={"count": total})
        if sp.opened:
            return Answer(f"{_plural(total, 'email')} {'was' if total == 1 else 'were'} opened{_in(sp.period)}.", data={"count": total})
        extra = ""
        if not (sp.subject or sp.failed) and total:
            replied = q.filter(Email.replied_at.isnot(None)).count()
            extra = f" {replied} {'got' if replied != 1 else 'got'} a reply." if replied else " None has replied yet." if total == 1 else " None have replied yet."
            if not (sp.person or sp.start):
                fails = scoped(db, Email).filter(Email.status == "failed").count()
                extra += f" ({fails} more failed to send.)" if fails else ""
        return Answer(f"You {verb} {_plural(total, 'email')}{_who(sp)}{_in(sp.period)}." + extra, data={"count": total})
    if sp.op == "group":
        sub = q.with_entities(func.lower(Email.recipient_email).label("addr"), func.max(Email.recipient_name).label("name"), func.count(Email.id).label("n"),
                              func.max(when).label("last"), func.max(Email.replied_at).label("rep")).group_by(func.lower(Email.recipient_email))
        groups = sub.order_by(func.max(when).desc()).limit(sp.limit).all()
        n_people = sub.count()
        head = f"You {verb} emails to {_plural(n_people, 'person', 'different people')}{_in(sp.period)}"
        if sp.replied is False:
            head = f"{_plural(n_people, 'person has', 'people have')} not replied to your emails{_in(sp.period)}"
        elif sp.replied is True:
            head = f"{_plural(n_people, 'person', 'people')} replied to your emails{_in(sp.period)}"
        names = ", ".join(_name(g.name, g.addr) for g in groups[:5])
        say = head + (f". Most recent: {names}." if names else ".") + (f" Showing {len(groups)} of {n_people}." if n_people > len(groups) else "")
        card = {"type": "table", "title": f"People ({n_people})", "columns": ["Person", "Email", "Emails", "Last sent", "Replied"],
                "rows": [[_name(g.name, g.addr), g.addr, g.n, _day(g.last, tz), "Yes" if g.rep else "No"] for g in groups], "open": "history"}
        return Answer(say, card=card, data={"people": n_people})
    rows = q.order_by(when.desc()).offset(sp.offset).limit(1 if sp.op == "last" else sp.limit).all()
    if sp.op == "last":
        e = rows[0]
        return Answer(f"You last emailed {_name(e.recipient_name, e.recipient_email)} on {_when(e.sent_at or e.created_at, tz)}: \"{e.subject}\".",
                      card=_sent_card(rows, tz, "Last email"), refs=_email_refs(rows), data={"total": total})
    say = f"You {verb} {_plural(total, 'email')}{_who(sp)}{_in(sp.period)}." + (f" Showing the latest {len(rows)}." if total > len(rows) else "")
    return Answer(say, card=_sent_card(rows, tz, f"Sent emails ({total})"), refs=_email_refs(rows), data={"total": total})


def _sent_card(rows, tz: str, title: str) -> dict:
    return {"type": "table", "title": title, "columns": ["To", "Subject", "Sent", "Status"],
            "rows": [[_name(e.recipient_name, e.recipient_email), e.subject, _day(e.sent_at or e.created_at, tz), _sent_status(e)] for e in rows],
            "ids": [e.id for e in rows], "open": "history"}


def _email_refs(rows) -> List[dict]:
    return [{"n": i + 1, "id": e.id, "label": f"{_name(e.recipient_name, e.recipient_email)} - {e.subject}"} for i, e in enumerate(rows)]


def _run_received(db: Session, sp: Spec, tz: str) -> Answer:
    base = scoped(db, InboxMessage)
    if base.count() == 0:
        return Answer("I can't see any received emails yet because your inbox hasn't been read into AutoMail. Open Inbox Analysis and let it sync, "
                      "then ask me again. (Connect Gmail with read access if it asks.)", data={"synced": False})
    sp.person = resolve_person(db, sp.person, "received")
    q = base.filter(InboxMessage.in_inbox.is_(sp.archived is not True))
    if sp.person:
        q = q.filter(or_(_like(InboxMessage.sender_email, sp.person), _like(InboxMessage.sender_name, sp.person)))
    if sp.subject:
        q = q.filter(_like(InboxMessage.subject, sp.subject))
    if sp.start:
        q = q.filter(InboxMessage.received_at >= sp.start)
    if sp.end:
        q = q.filter(InboxMessage.received_at < sp.end)
    if sp.unread is not None:
        q = q.filter(InboxMessage.is_unread.is_(sp.unread))
    if sp.starred:
        q = q.filter(InboxMessage.labels.ilike("%STARRED%"))
    total = q.count()
    kind = "unread " if sp.unread else "starred " if sp.starred else "archived " if sp.archived else ""
    frm = f" from {sp.person}" if sp.person else ""
    note = " (as of your last inbox sync)"
    if total == 0:
        return Answer(f"I found no {kind}emails{frm}{_in(sp.period)}{note}.", data={"total": 0})
    if sp.op == "count":
        if sp.distinct:
            n = q.with_entities(func.count(func.distinct(func.lower(InboxMessage.sender_email)))).scalar() or 0
            return Answer(f"{_plural(n, 'person', 'different people')} emailed you{_in(sp.period)}{note}.", data={"count": n, "emails": total})
        return Answer(f"You have {_plural(total, kind + 'email')}{frm}{_in(sp.period)}{note}.", data={"count": total})
    if sp.op == "group":
        sub = q.with_entities(func.lower(InboxMessage.sender_email).label("addr"), func.max(InboxMessage.sender_name).label("name"),
                              func.count(InboxMessage.id).label("n"), func.max(InboxMessage.received_at).label("last")).group_by(func.lower(InboxMessage.sender_email))
        groups = sub.order_by(func.max(InboxMessage.received_at).desc()).limit(sp.limit).all()
        n_people = sub.count()
        names = ", ".join(_name(g.name, g.addr) for g in groups[:5])
        say = f"{_plural(n_people, 'person', 'people')} emailed you{_in(sp.period)}: {names}." + (f" Showing {len(groups)} of {n_people}." if n_people > len(groups) else "")
        card = {"type": "table", "title": f"Senders ({n_people})", "columns": ["From", "Email", "Emails", "Latest"],
                "rows": [[_name(g.name, g.addr), g.addr, g.n, _day(g.last, tz)] for g in groups], "open": "inboxanalysis"}
        return Answer(say, card=card, data={"people": n_people})
    rows = q.order_by(InboxMessage.received_at.desc()).offset(sp.offset).limit(1 if sp.op == "last" else sp.limit).all()
    card = {"type": "table", "title": f"Inbox ({total})", "columns": ["From", "Subject", "Received", "Unread"],
            "rows": [[_name(m.sender_name, m.sender_email), m.subject or "(no subject)", _day(m.received_at, tz), "Yes" if m.is_unread else ""] for m in rows],
            "ids": [m.id for m in rows], "open": "inboxanalysis"}
    refs = [{"n": i + 1, "id": m.id, "label": f"{_name(m.sender_name, m.sender_email)} - {m.subject}"} for i, m in enumerate(rows)]
    if sp.op == "last":
        m = rows[0]
        return Answer(f"The newest email is from {_name(m.sender_name, m.sender_email)}: \"{m.subject or '(no subject)'}\", received {_when(m.received_at, tz)}"
                      f"{' and still unread' if m.is_unread else ''}{note}.", card=card, refs=refs, data={"total": total})
    return Answer(f"You have {_plural(total, kind + 'email')}{frm}{_in(sp.period)}{note}." + (f" Showing the latest {len(rows)}." if total > len(rows) else ""),
                  card=card, refs=refs, data={"total": total})


def _run_followups(db: Session, sp: Spec, tz: str) -> Answer:
    sp.person = resolve_person(db, sp.person, "followups")
    q = scoped(db, FollowUpSequence)
    if sp.person:
        q = q.filter(or_(_like(FollowUpSequence.recipient_email, sp.person), _like(FollowUpSequence.recipient_name, sp.person)))
    if sp.subject:
        q = q.filter(_like(FollowUpSequence.original_subject, sp.subject))
    dated = bool(sp.start or sp.end)
    if dated:                       # only the time the FIRST follow-up of a sequence went out is recorded
        q = q.filter(FollowUpSequence.first_followup_at.isnot(None))
        if sp.start:
            q = q.filter(FollowUpSequence.first_followup_at >= sp.start)
        if sp.end:
            q = q.filter(FollowUpSequence.first_followup_at < sp.end)
    seqs = q.order_by(func.coalesce(FollowUpSequence.first_followup_at, FollowUpSequence.created_at).desc()).all()
    sent = sum(s.follow_ups_sent or 0 for s in seqs)
    who = f" to {sp.person}" if sp.person else ""
    if not seqs:
        return Answer(f"I found no follow-ups{who}{_in(sp.period)}." + (" (Follow-up dates are the time each sequence's first follow-up went out.)" if dated else ""),
                      data={"sent": 0})
    basis = " (counted by when each sequence's first follow-up went out)" if dated else ""
    if sp.op == "count" and not (sp.replied is False):
        return Answer(f"You have sent {_plural(sent, 'follow-up')}{who}{_in(sp.period)}, across {_plural(len(seqs), 'sequence')}{basis}.",
                      data={"sent": sent, "sequences": len(seqs)})
    shown = seqs[:sp.limit]
    card = {"type": "table", "title": f"Follow-ups ({len(seqs)})", "columns": ["To", "Subject", "Sent", "Status", "First sent"],
            "rows": [[_name(s.recipient_name, s.recipient_email), s.original_subject, f"{s.follow_ups_sent or 0}/{s.max_follow_ups}", s.status, _day(s.first_followup_at, tz)]
                     for s in shown], "ids": [s.id for s in shown], "open": "followups"}
    refs = [{"n": i + 1, "id": s.id, "label": f"{_name(s.recipient_name, s.recipient_email)} - {s.original_subject}"} for i, s in enumerate(shown)]
    return Answer(f"{_plural(sent, 'follow-up')} sent{who}{_in(sp.period)} across {_plural(len(seqs), 'sequence')}{basis}."
                  + (f" Showing {len(shown)}." if len(seqs) > len(shown) else ""), card=card, refs=refs, data={"sent": sent, "sequences": len(seqs)})


def _clip(text: str, n: int = 700) -> str:
    text = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    return text if len(text) <= n else text[:n].rstrip() + "..."


def _reply_from_gmail(e: Email) -> Optional[Tuple[str, Optional[datetime]]]:
    """The text of the first human reply to this sent email, read live from its Gmail thread (None when Gmail can't be read)."""
    if not e.thread_id:
        return None
    from backend import gmail_inbox
    th = gmail_inbox.get_thread(e.thread_id)
    inbound = [m for m in th["messages"] if not m["is_me"]]
    pick = next((m for m in inbound if m["id"] == e.replied_message_id), None) or (inbound[0] if inbound else None)
    if not pick:
        return None
    when = None
    try:
        when = datetime.fromisoformat(str(pick["date"]).replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
    except Exception:
        pass
    return gmail_inbox.strip_quoted(pick["body"]), when


def _reply_from_inbox(db: Session, e: Email) -> Optional[Tuple[str, Optional[datetime]]]:
    """Fallback: the same reply as saved by Inbox Analysis."""
    q = scoped(db, InboxMessage)
    if e.thread_id:
        m = q.filter(InboxMessage.thread_id == e.thread_id).filter(func.lower(InboxMessage.sender_email) == (e.recipient_email or "").lower()) \
            .order_by(InboxMessage.received_at.asc()).first()
        if m:
            return (m.body_text or m.snippet or ""), m.received_at
    return None


def read_replies(db: Session, person: str, tz: str = "UTC", limit: int = 1) -> Answer:
    """What did this person actually write back? Read from the Gmail thread (or the saved inbox copy), never guessed."""
    person = resolve_person(db, person, "sent")
    base, _when = _sent_query(db, Spec(person=person))
    n_sent = base.count()
    if n_sent == 0:
        return Answer(f"I couldn't find any email you sent to {person}, so there is no reply to read.", data={"sent": 0})
    rows = base.filter(Email.replied_at.isnot(None)).order_by(Email.replied_at.desc()).limit(max(1, min(limit, 5))).all()
    if not rows:
        return Answer(f"{person} hasn't replied to any of the {_plural(n_sent, 'email')} you sent them.", data={"sent": n_sent, "replied": 0})
    parts, items, why = [], [], ""
    for e in rows:
        got = None
        try:
            got = _reply_from_gmail(e)
        except Exception as ex:                                  # not connected with read access, offline, thread gone...
            why = "Gmail isn't connected with read access" if "read" in str(ex).lower() or "connect" in str(ex).lower() else "Gmail couldn't be reached just now"
        if not got:
            got = _reply_from_inbox(db, e)
        who = _name(e.recipient_name, e.recipient_email)
        when = _day((got[1] if got and got[1] else None) or e.replied_at, tz)
        if got and got[0].strip():
            parts.append(f"{who} replied on {when} to \"{e.subject}\":\n\u201c{_clip(got[0])}\u201d")
            items.append([who, when, e.subject, _clip(got[0], 120)])
        else:
            parts.append(f"{who} replied on {when} to \"{e.subject}\", but I can't read the text right now" + (f" ({why})" if why else "") +
                         ". Open Inbox Analysis or Gmail to read it.")
            items.append([who, when, e.subject, "(text unavailable)"])
    card = {"type": "table", "title": "Replies", "columns": ["From", "Date", "Re", "Reply"], "rows": items, "open": "inboxanalysis"}
    return Answer("\n\n".join(parts), card=card if len(items) > 1 else None, data={"replied": len(rows)}, refs=_email_refs(rows))


def run(db: Session, sp: Spec, tz: str = "UTC") -> Answer:
    sp.limit = max(1, min(sp.limit or DEFAULT_ROWS, MAX_ROWS))
    if sp.op == "reply_text":
        return read_replies(db, sp.person, tz, sp.limit)
    if sp.source == "received":
        return _run_received(db, sp, tz)
    if sp.source == "followups":
        return _run_followups(db, sp, tz)
    return _run_sent(db, sp, tz)


# ------------------------------------------------------------------ the front door used by the chat

def _fix_keep_names(text: str) -> str:
    from backend.assistant import service
    return service._fix(text, keep_names=True)


def answer_text(db: Session, text: str, tz: str, prior_user_texts: Optional[List[str]] = None) -> Optional[Answer]:
    """An Answer for a plain question about the user's mail, or None to let the AI handle it."""
    fixed = _fix_keep_names(text)
    ctx = ""
    for old in reversed(prior_user_texts or []):
        ctx = extract_person(old)
        if ctx:
            break
    sp = parse(fixed, tz, ctx)
    if sp is None:
        return None
    return run(db, sp, tz)
