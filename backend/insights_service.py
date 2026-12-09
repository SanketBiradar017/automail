"""Analytics insights, computed from real rows only (no invented statuses, reasons or trends).

Everything is scoped to the signed-in account (current_user) and uses the same
cohort/window rules as engagement_service: emails sent inside the selected local
date range, bucketed in the caller's timezone.

Features
  compare_periods     current window vs the equivalent window right before it
  unanswered          awaiting replies / follow-ups overdue / follow-ups due / replied
  failure_analysis    bounce + failure reasons grouped into categories
  recommendations     emails worth a follow-up, with timing learned from the account's own replies
  ai_insights         facts computed here -> Gemini writes the narrative, grounded in those facts
"""

import hashlib
import json
import re
import time
from collections import Counter, OrderedDict, defaultdict
from datetime import date, datetime, timedelta, timezone
from math import ceil
from typing import Dict, List, Optional
from urllib.parse import quote

from sqlalchemy import func
from sqlalchemy.orm import Session, defer

from backend import engagement_service as eng
from backend import email_status
from backend.models import Email, EmailCampaign, FollowUpSequence
from backend.tenancy import scoped
from backend.user_context import current_user

# ---- tunables (documented in the UI) ----
OVERDUE_HOURS = 6              # a follow-up this far past its time counts as "overdue"
RECS_LOOKBACK_DAYS = 45        # recommendations look at emails sent this recently
RECS_MAX_AGE_DAYS = 30         # older than this: too stale to chase
DEFAULT_WAIT_DAYS = 3          # used until the account has enough replies to learn from
MIN_REPLIES_TO_LEARN = 5
MIN_SENT_FOR_INSIGHTS = 10
MIN_LIVE_FOR_CAMPAIGN = 5      # a campaign needs this many delivered-able emails to be judged
ACTIVE_FOLLOWUP = ("waiting", "due", "paused")
BLOCKING_FOLLOWUP = ("waiting", "due", "paused", "sent", "replied", "stopped", "cancelled")


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.isoformat() + "Z" if d else None


def _pct(num: int, den: int) -> Optional[float]:
    return round(100.0 * num / den, 1) if den else None


def _gmail_url(sender: Optional[str], thread_id: Optional[str]) -> Optional[str]:
    if not thread_id:
        return None
    auth = f"?authuser={quote(sender)}" if sender else ""
    return f"https://mail.google.com/mail/{auth}#all/{thread_id}"


# ============================================================ 1. period comparison

def _utc_bounds(first: date, last: date, tz):
    to_utc = lambda d: datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    return to_utc(first), to_utc(last + timedelta(days=1))


def _period_metrics(rows: List[Email]) -> dict:
    sent = [e for e in rows if e.status == "sent"]
    bounced = [e for e in sent if e.bounced_at]
    live = [e for e in sent if not e.bounced_at]
    return {
        "sent": len(sent),
        "delivered": sum(1 for e in live if e.delivered_at),
        "replied": sum(1 for e in live if e.replied_at),
        "bounced": len(bounced),
        "bounce_rate": _pct(len(bounced), len(sent)),
        "reply_rate": _pct(sum(1 for e in live if e.replied_at), len(live)),
    }


def _delta(cur, prev, lower_is_better=False, is_rate=False) -> dict:
    """Relative % change; for rates also the percentage-point change. None when it can't be computed
    honestly (previous period had nothing to compare against)."""
    out = {"current": cur, "previous": prev, "change_pct": None, "change_pts": None, "direction": "flat", "tone": "neutral"}
    if cur is None or prev is None:
        return out
    if is_rate:
        out["change_pts"] = round(cur - prev, 1)
    if prev > 0:
        out["change_pct"] = round(100.0 * (cur - prev) / prev, 1)
    diff = cur - prev
    out["direction"] = "up" if diff > 0 else "down" if diff < 0 else "flat"
    if diff != 0:
        good = (diff < 0) if lower_is_better else (diff > 0)
        out["tone"] = "good" if good else "bad"
    return out


def compare_periods(db: Session, range_key="30d", start=None, end=None, tzname=None) -> dict:
    s_utc, e_utc, first, last, tz = eng.resolve_window(range_key, start, end, tzname)
    span = (last - first).days + 1
    prev_last = first - timedelta(days=1)
    prev_first = prev_last - timedelta(days=span - 1)
    ps_utc, pe_utc = _utc_bounds(prev_first, prev_last, tz)

    account = current_user()
    cur = _period_metrics(eng._cohort(db, s_utc, e_utc, account))
    prev = _period_metrics(eng._cohort(db, ps_utc, pe_utc, account))

    enough = prev["sent"] > 0 and cur["sent"] > 0
    metrics = OrderedDict(
        sent=_delta(cur["sent"], prev["sent"]),
        delivered=_delta(cur["delivered"], prev["delivered"]),
        replied=_delta(cur["replied"], prev["replied"]),
        bounce_rate=_delta(cur["bounce_rate"], prev["bounce_rate"], lower_is_better=True, is_rate=True),
        reply_rate=_delta(cur["reply_rate"], prev["reply_rate"], is_rate=True),
    )
    note = None
    if cur["sent"] == 0 and prev["sent"] == 0:
        note = "No emails were sent in either period."
    elif prev["sent"] == 0:
        note = "No emails were sent in the previous period, so there is nothing to compare against."
    elif cur["sent"] == 0:
        note = "No emails were sent in the current period."
    elif range_key == "today":
        note = "Comparing today so far with yesterday."
    return {
        "success": True,
        "current_range": {"start": first.isoformat(), "end": last.isoformat()},
        "previous_range": {"start": prev_first.isoformat(), "end": prev_last.isoformat()},
        "tz": str(tz),
        "metrics": metrics,
        "comparable": enough,
        "note": note,
        "maturity_note": "Recent emails have had less time to receive replies than older ones, so reply numbers for the "
                         "current period can still rise.",
    }


# ============================================================ 2. unanswered emails

SECTIONS = ("awaiting", "overdue", "due", "replied")


def _sequences(db: Session) -> List[FollowUpSequence]:
    return scoped(db, FollowUpSequence).options(defer(FollowUpSequence.original_body),
                                                defer(FollowUpSequence.previous_followup_bodies)).all()


def _followup_for(seqs_by_email: Dict[int, FollowUpSequence], e: Email) -> Optional[dict]:
    s = seqs_by_email.get(e.id)
    if not s:
        return None
    return {"id": s.id, "status": s.status, "next_action_at": _iso(s.next_action_at), "sent": s.follow_ups_sent,
            "max": s.max_follow_ups}


def _email_item(e: Email, now: datetime, seqs_by_email) -> dict:
    ts = e.sent_at or e.created_at
    return {
        "kind": "email", "id": e.id, "recipient": e.recipient_email, "name": e.recipient_name, "subject": e.subject,
        "sent_at": _iso(ts), "age_days": round((now - ts).total_seconds() / 86400, 1) if ts else None,
        "replied_at": _iso(e.replied_at), "thread_id": e.thread_id,
        "gmail_url": _gmail_url(e.sender_email, e.thread_id),
        "followup": _followup_for(seqs_by_email, e),
    }


def _seq_item(s: FollowUpSequence, now: datetime, sender_by_email: Dict[int, Optional[str]]) -> dict:
    late_h = round((now - s.next_action_at).total_seconds() / 3600, 1) if s.next_action_at else None
    return {
        "kind": "followup", "id": s.id, "email_id": s.source_email_id, "recipient": s.recipient_email,
        "name": s.recipient_name, "subject": s.original_subject, "sent_at": _iso(s.original_sent_at),
        "due_at": _iso(s.next_action_at), "overdue_hours": late_h if late_h and late_h > 0 else 0,
        "status": s.status, "follow_ups_sent": s.follow_ups_sent, "max_follow_ups": s.max_follow_ups,
        "thread_id": s.thread_id, "gmail_url": _gmail_url(sender_by_email.get(s.source_email_id), s.thread_id),
        "last_error": s.last_error,
    }


def unanswered(db: Session, section="awaiting", range_key="30d", start=None, end=None, tzname=None,
               q: str = "", min_age_days: float = 0, page: int = 1, limit: int = 25) -> dict:
    if section not in SECTIONS:
        raise eng.RangeError(f"section must be one of {', '.join(SECTIONS)}.")
    s_utc, e_utc, first, last, tz = eng.resolve_window(range_key, start, end, tzname)
    account = current_user()
    now = datetime.utcnow()

    rows = eng._cohort(db, s_utc, e_utc, account)
    sent = [e for e in rows if e.status == "sent" and not e.bounced_at]
    awaiting = [e for e in sent if not e.replied_at]
    replied = [e for e in sent if e.replied_at]

    seqs = _sequences(db)
    seq_by_email = {s.source_email_id: s for s in seqs if s.source_email_id}
    sender_by_email = {e.id: e.sender_email for e in db.query(Email.id, Email.sender_email)
                       .filter(Email.id.in_([s.source_email_id for s in seqs if s.source_email_id] or [0]))}
    active = [s for s in seqs if s.status in ("waiting", "due") and s.next_action_at]
    due = [s for s in active if s.next_action_at <= now]
    overdue = [s for s in due if (now - s.next_action_at) > timedelta(hours=OVERDUE_HOURS)]

    counts = {"awaiting": len(awaiting), "overdue": len(overdue), "due": len(due), "replied": len(replied)}

    needle = (q or "").strip().lower()
    match = lambda *vals: not needle or any(needle in (v or "").lower() for v in vals)

    if section == "awaiting":
        pool = [e for e in awaiting if match(e.recipient_email, e.subject, e.recipient_name)
                and ((now - (e.sent_at or e.created_at)).total_seconds() / 86400 >= min_age_days)]
        pool.sort(key=lambda e: e.sent_at or e.created_at)                      # oldest waiting first
        make = lambda e: _email_item(e, now, seq_by_email)
    elif section == "replied":
        pool = [e for e in replied if match(e.recipient_email, e.subject, e.recipient_name)]
        pool.sort(key=lambda e: e.replied_at, reverse=True)
        make = lambda e: _email_item(e, now, seq_by_email)
    else:
        src = overdue if section == "overdue" else due
        pool = [s for s in src if match(s.recipient_email, s.original_subject, s.recipient_name)]
        pool.sort(key=lambda s: s.next_action_at)
        make = lambda s: _seq_item(s, now, sender_by_email)

    page = max(1, page)
    items = [make(x) for x in pool[(page - 1) * limit: page * limit]]
    return {
        "success": True, "section": section, "counts": counts, "total": len(pool), "page": page, "limit": limit,
        "items": items,
        "range": {"start": first.isoformat(), "end": last.isoformat(), "tz": str(tz)},
        "overdue_after_hours": OVERDUE_HOURS,
        "note": "Follow-up sections show every active follow-up, whatever the date range; the email sections follow the range.",
    }


# ============================================================ 3. failure & bounce analysis

CATEGORIES = OrderedDict([
    ("invalid_address", "Invalid or unknown address"),
    ("domain_problem", "Domain not found / cannot be reached"),
    ("mailbox_full", "Mailbox full"),
    ("blocked", "Blocked / rejected as spam or by policy"),
    ("message_too_large", "Message or attachment too large"),
    ("rate_limited", "Sending limit reached"),
    ("auth_permission", "Gmail permission / sign-in problem"),
    ("temporary", "Temporary delivery problem"),
    ("other", "Other (reason doesn't match a known category)"),
    ("no_reason", "No reason recorded"),
])

_RULES = [
    ("invalid_address", r"5\.1\.1|user unknown|no such user|unknown user|address not found|does not exist|"
                        r"recipient (address )?rejected|invalid (recipient|address)|mailbox (unavailable|not found)|"
                        r"couldn.?t be found|wasn.?t delivered because the address"),
    ("domain_problem", r"5\.1\.2|domain (not found|does not exist|name not found)|host not found|dns|"
                       r"no mx|unable to resolve|couldn.?t find the domain|nxdomain"),
    ("mailbox_full", r"mailbox (is )?full|over quota|quota exceeded for (the )?(mailbox|recipient)|5\.2\.2|storage"),
    ("blocked", r"spam|blocked|blacklist|blocklist|reputation|5\.7\.\d|policy|rejected as|denied|not authorized to send|"
                r"dmarc|spf|dkim"),
    ("message_too_large", r"too large|message size|5\.3\.4|exceeds (the )?(size|maximum)|attachment.*(limit|large)"),
    ("rate_limited", r"rate limit|ratelimit|too many|429|daily (user )?sending|sending limit|userRateLimitExceeded|"
                     r"quota exceeded"),
    ("auth_permission", r"invalid_grant|unauthori[sz]ed|401|403|insufficient|permission|forbidden|token|credentials|"
                        r"not signed in|reconnect"),
    ("temporary", r"4\.\d\.\d|temporar|try again|timed? ?out|timeout|connection|service unavailable|503|500"),
]
_COMPILED = [(k, re.compile(p, re.I)) for k, p in _RULES]


def classify_reason(text: Optional[str]) -> str:
    t = (text or "").strip()
    if not t:
        return "no_reason"
    for key, rx in _COMPILED:
        if rx.search(t):
            return key
    return "other"


def _normalise_reason(text: str) -> str:
    t = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "<address>", text or "")
    t = re.sub(r"\s+", " ", t).strip()
    return t[:140] or "(no reason recorded)"


def failure_analysis(db: Session, range_key="30d", start=None, end=None, tzname=None) -> dict:
    s_utc, e_utc, first, last, tz = eng.resolve_window(range_key, start, end, tzname)
    rows = eng._cohort(db, s_utc, e_utc, current_user())
    sent = [e for e in rows if e.status == "sent"]
    failed = [e for e in rows if e.status == "failed"]
    bounced = [e for e in sent if e.bounced_at]

    problems = [("failed", e, e.error_message) for e in failed] + [("bounced", e, e.bounce_reason) for e in bounced]
    cat_counts = {k: {"failed": 0, "bounced": 0} for k in CATEGORIES}
    reasons: Counter = Counter()
    reason_cat: Dict[str, str] = {}
    examples = []
    for kind, e, reason in problems:
        c = classify_reason(reason)
        cat_counts[c][kind] += 1
        if (reason or "").strip():
            n = _normalise_reason(reason)
            reasons[(kind, n)] += 1
            reason_cat[(kind, n)] = c
        examples.append({"id": e.id, "kind": kind, "recipient": e.recipient_email, "subject": e.subject,
                         "when": _iso(e.bounced_at if kind == "bounced" else (e.sent_at or e.created_at)),
                         "category": c, "label": CATEGORIES[c], "reason": (reason or "").strip()[:300] or None})
    total = len(problems)
    by_category = [{"key": k, "label": CATEGORIES[k], "count": v["failed"] + v["bounced"], "failed": v["failed"],
                    "bounced": v["bounced"], "pct": _pct(v["failed"] + v["bounced"], total)}
                   for k, v in cat_counts.items() if v["failed"] + v["bounced"]]
    by_category.sort(key=lambda c: c["count"], reverse=True)
    top = [{"kind": k, "reason": r, "count": n, "category": reason_cat[(k, r)], "label": CATEGORIES[reason_cat[(k, r)]],
            "pct": _pct(n, total)} for (k, r), n in reasons.most_common(10)]
    examples.sort(key=lambda x: x["when"] or "", reverse=True)
    return {
        "success": True,
        "range": {"start": first.isoformat(), "end": last.isoformat(), "tz": str(tz)},
        "totals": {"attempted": len(rows), "sent": len(sent), "failed": len(failed), "bounced": len(bounced),
                   "problems": total, "failure_rate": _pct(len(failed), len(rows)),
                   "bounce_rate": _pct(len(bounced), len(sent))},
        "by_category": by_category, "top_reasons": top, "examples": examples[:15],
        "unexplained": cat_counts["no_reason"]["failed"] + cat_counts["no_reason"]["bounced"],
        "note": "Categories come from the reason text Gmail or the receiving server returned. Anything that doesn't match "
                "is shown as Other, and missing reasons as No reason recorded.",
    }


# ============================================================ 4. follow-up recommendations

def _learned_wait(db: Session, account: str):
    """Wait time learned from the account's own replies: the 75th percentile of time-to-reply, in whole days."""
    cutoff = datetime.utcnow() - timedelta(days=180)
    q = scoped(db, Email).filter(Email.status == "sent", Email.replied_at.isnot(None), Email.bounced_at.is_(None),
                                 Email.sent_at.isnot(None), Email.sent_at >= cutoff)
    hours = sorted(max(0.0, (e.replied_at - e.sent_at).total_seconds() / 3600) for e in q.all())
    if len(hours) < MIN_REPLIES_TO_LEARN:
        return DEFAULT_WAIT_DAYS, (f"Default of {DEFAULT_WAIT_DAYS} days: your account needs at least "
                                   f"{MIN_REPLIES_TO_LEARN} replies before timing can be learned "
                                   f"(you have {len(hours)})."), len(hours)
    p75 = hours[min(len(hours) - 1, int(0.75 * len(hours)))]
    days = max(1, min(7, ceil(p75 / 24)))
    return days, f"75% of your replies arrived within {days} day{'s' if days != 1 else ''} (based on {len(hours)} replies).", len(hours)


def _read_access_ok() -> bool:
    try:
        from backend.gmail_auth import ensure_read_access
        ensure_read_access()
        return True
    except Exception:
        return False


def recommendations(db: Session, now: Optional[datetime] = None, check_access: bool = True) -> dict:
    now = now or datetime.utcnow()
    account = current_user()
    wait_days, basis, n_replies = _learned_wait(db, account)

    if check_access and not _read_access_ok():
        return {"success": True, "reliable": False, "recommendations": [], "wait_days": wait_days, "basis": basis,
                "skipped": {}, "message": "Follow-up suggestions need Gmail read access, because AutoMail has to see "
                                          "who has already replied. Reconnect and allow 'Read your email'."}

    since = now - timedelta(days=RECS_LOOKBACK_DAYS)
    when = func.coalesce(Email.sent_at, Email.created_at)
    emails = (scoped(db, Email).options(defer(Email.body), defer(Email.attachment_names)).filter(Email.status == "sent", when >= since).order_by(when.desc()).all())

    # people who replied to anything recently are not chased about something else
    replied_cutoff = now - timedelta(days=90)
    replied_people = {r[0].lower() for r in scoped(db, Email).with_entities(Email.recipient_email)
                      .filter(Email.replied_at.isnot(None), Email.sent_at >= replied_cutoff).all() if r[0]}
    seqs = _sequences(db)
    blocked_email_ids = {s.source_email_id for s in seqs if s.source_email_id and s.status in BLOCKING_FOLLOWUP}
    active_people = {s.recipient_email.lower() for s in seqs if s.status in ACTIVE_FOLLOWUP}
    bounced_people = {(e.recipient_email or "").lower() for e in emails if e.bounced_at}

    skipped = Counter()
    seen_people = set()
    recs = []
    for e in emails:                                   # newest first: first one per person wins
        ts = e.sent_at or e.created_at
        person = (e.recipient_email or "").lower()
        if e.bounced_at:
            skipped["bounced"] += 1
        elif e.replied_at:
            skipped["already_replied"] += 1
        elif e.id in blocked_email_ids or person in active_people:
            skipped["already_has_followup"] += 1
        elif person in replied_people:
            skipped["recipient_replied_elsewhere"] += 1
        elif person in bounced_people:
            skipped["recipient_bounced"] += 1
        elif person in seen_people:
            skipped["newer_email_to_same_person"] += 1
        elif not e.thread_id:
            skipped["no_thread"] += 1
        elif (now - ts) > timedelta(days=RECS_MAX_AGE_DAYS):
            skipped["too_old"] += 1
        else:
            seen_people.add(person)
            ready_at = ts + timedelta(days=wait_days)
            ready = now >= ready_at
            recs.append({
                "email_id": e.id, "recipient": e.recipient_email, "name": e.recipient_name, "subject": e.subject,
                "sent_at": _iso(ts), "age_days": round((now - ts).total_seconds() / 86400, 1),
                "ready_at": _iso(ready_at), "ready_now": ready,
                "reason": (f"No reply after {round((now - ts).total_seconds() / 86400)} day(s)" if ready
                           else f"Too early: suggested after {wait_days} day(s)"),
                "gmail_url": _gmail_url(e.sender_email, e.thread_id),
            })
    recs.sort(key=lambda r: (not r["ready_now"], r["sent_at"]))
    return {
        "success": True, "reliable": True, "wait_days": wait_days, "basis": basis, "learned_from_replies": n_replies,
        "recommendations": recs, "ready_count": sum(1 for r in recs if r["ready_now"]),
        "skipped": dict(skipped), "lookback_days": RECS_LOOKBACK_DAYS, "max_age_days": RECS_MAX_AGE_DAYS,
    }


# ============================================================ 5. AI-powered insights

_AI_CACHE: Dict[tuple, tuple] = {}
_AI_TTL = 15 * 60


def _campaign_stats(rows: List[Email], db: Session) -> List[dict]:
    names = {c.id: c.name for c in scoped(db, EmailCampaign).all()}
    groups = defaultdict(list)
    for e in rows:
        groups[e.campaign_id].append(e)
    out = []
    for cid, es in groups.items():
        m = _period_metrics(es)
        live = m["sent"] - m["bounced"]
        out.append({"campaign": re.sub(r"^(Single|Scheduled): ", "", names.get(cid, f"Campaign {cid}")),
                    "sent": m["sent"], "failed": sum(1 for e in es if e.status == "failed"), "delivered": m["delivered"],
                    "replied": m["replied"], "bounced": m["bounced"], "bounce_rate": m["bounce_rate"],
                    "reply_rate": m["reply_rate"], "judgeable": live >= MIN_LIVE_FOR_CAMPAIGN})
    out.sort(key=lambda c: c["sent"], reverse=True)
    return out


def build_facts(db: Session, range_key="30d", start=None, end=None, tzname=None) -> dict:
    s_utc, e_utc, first, last, tz = eng.resolve_window(range_key, start, end, tzname)
    rows = eng._cohort(db, s_utc, e_utc, current_user())
    totals = _period_metrics(rows)
    totals["failed"] = sum(1 for e in rows if e.status == "failed")
    totals["awaiting_reply"] = sum(1 for e in rows if e.status == "sent" and not e.bounced_at and not e.replied_at)
    cmp_ = compare_periods(db, range_key, start, end, tzname)
    fail = failure_analysis(db, range_key, start, end, tzname)
    campaigns = _campaign_stats(rows, db)

    overall = totals["reply_rate"]
    weak, strong = [], []
    for c in campaigns:
        if not c["judgeable"]:
            continue
        why = []
        if overall and c["reply_rate"] is not None and c["reply_rate"] < overall * 0.5:
            why.append(f"reply rate {c['reply_rate']}% is less than half the overall {overall}%")
        if c["bounce_rate"] is not None and c["bounce_rate"] >= 10:
            why.append(f"bounce rate {c['bounce_rate']}% is high")
        if why:
            weak.append({**c, "why": "; ".join(why)})
        elif overall and c["reply_rate"] is not None and c["reply_rate"] >= overall * 1.5 and c["replied"] > 0:
            strong.append(c)

    # deterministic data checks: plain statements the numbers support, independent of the AI
    checks = []
    if totals["bounce_rate"] is not None and totals["bounce_rate"] >= 5:
        checks.append(f"Bounce rate is {totals['bounce_rate']}% ({totals['bounced']} of {totals['sent']} sent).")
    if totals["failed"]:
        checks.append(f"{totals['failed']} email(s) failed to send in this range.")
    if totals["awaiting_reply"]:
        checks.append(f"{totals['awaiting_reply']} sent email(s) are still waiting for a reply.")
    rr = cmp_["metrics"]["reply_rate"]
    if cmp_["comparable"] and rr["change_pts"] is not None and abs(rr["change_pts"]) >= 5:
        checks.append(f"Reply rate moved {rr['change_pts']:+} points versus the previous period "
                      f"({rr['previous']}% -> {rr['current']}%).")
    if fail["by_category"]:
        top = fail["by_category"][0]
        checks.append(f"The most common problem is '{top['label']}' ({top['count']} of {fail['totals']['problems']}).")

    seqs = _sequences(db)
    seq_summary = Counter(s.status for s in seqs)
    return {
        "range": {"start": first.isoformat(), "end": last.isoformat(), "tz": str(tz)},
        "totals": totals,
        "vs_previous": {k: {"current": v["current"], "previous": v["previous"], "change_pct": v["change_pct"],
                            "change_pts": v["change_pts"]} for k, v in cmp_["metrics"].items()},
        "comparable": cmp_["comparable"],
        "campaigns": campaigns[:15],
        "weak_campaigns": weak,
        "strong_campaigns": strong[:3],
        "failure_categories": [{"label": c["label"], "count": c["count"], "pct": c["pct"]} for c in fail["by_category"]],
        "followups": dict(seq_summary),
        "data_checks": checks,
    }


_SYSTEM = """You are an email-performance analyst for a small sender. You are given FACTS as JSON computed from the
sender's real data. Write a short report that uses ONLY those facts.

Strict rules:
- Never invent numbers, campaigns, causes, trends or statuses. Quote numbers exactly as given.
- If a value is null, or a sample is small (fewer than 5 emails), say there is not enough data instead of guessing.
- Do not claim that something CAUSED a result; you may say it coincided with it.
- Only name campaigns that appear in weak_campaigns when listing weak campaigns.
- Suggestions must be concrete actions the sender can take in AutoMail (follow-ups, subject lines, list hygiene, send timing
  only if the facts support it) and must be tied to a fact.
- Plain language, no hype, no emojis.

Return ONLY JSON in this exact shape:
{"summary": "2-3 sentences",
 "observations": [{"text": "one observation", "evidence": "the exact figures it is based on"}],
 "weak_campaigns": [{"name": "campaign name from weak_campaigns", "reason": "why, from the facts", "suggestion": "one action"}],
 "suggestions": ["actionable suggestion tied to a fact"]}
Use at most 5 observations and 5 suggestions."""


def _parse_ai_json(text: str) -> dict:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.M).strip()
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("The AI did not return a report.")
    return json.loads(t[start:end + 1])


def _clean_ai(raw: dict, facts: dict) -> dict:
    s = lambda v, n=400: str(v or "").strip()[:n]
    allowed = {c["campaign"] for c in facts["weak_campaigns"]}
    weak = [{"name": s(w.get("name"), 120), "reason": s(w.get("reason")), "suggestion": s(w.get("suggestion"))}
            for w in (raw.get("weak_campaigns") or []) if isinstance(w, dict) and s(w.get("name"), 120) in allowed]
    return {
        "summary": s(raw.get("summary"), 700),
        "observations": [{"text": s(o.get("text")), "evidence": s(o.get("evidence"))}
                         for o in (raw.get("observations") or [])[:5] if isinstance(o, dict) and s(o.get("text"))],
        "weak_campaigns": weak,
        "suggestions": [s(x) for x in (raw.get("suggestions") or [])[:5] if s(x)],
    }


def ai_insights(db: Session, range_key="30d", start=None, end=None, tzname=None, force=False) -> dict:
    facts = build_facts(db, range_key, start, end, tzname)
    if facts["totals"]["sent"] < MIN_SENT_FOR_INSIGHTS:
        return {"success": True, "insufficient": True, "facts": facts,
                "message": f"Not enough data yet. AI insights need at least {MIN_SENT_FOR_INSIGHTS} sent emails in the "
                           f"range (you have {facts['totals']['sent']}). Try a longer range."}

    key = (current_user(), hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest())
    hit = _AI_CACHE.get(key)
    if hit and not force and time.time() - hit[0] < _AI_TTL:
        return {**hit[1], "cached": True}

    from backend import gemini_service
    prompt = _SYSTEM + "\n\nFACTS:\n" + json.dumps(facts, default=str)
    response = gemini_service._tracked_invoke("insights", prompt)
    text = response.content if isinstance(response.content, str) else str(response.content)
    report = _clean_ai(_parse_ai_json(text), facts)
    if not report["summary"] and not report["observations"]:
        raise ValueError("The AI returned an empty report.")
    result = {"success": True, "insufficient": False, "facts": facts, "report": report, "cached": False,
              "generated_at": _iso(datetime.utcnow())}
    if len(_AI_CACHE) > 50:
        _AI_CACHE.clear()
    _AI_CACHE[key] = (time.time(), result)
    return result
