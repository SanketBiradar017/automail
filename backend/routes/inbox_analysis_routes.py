"""Inbox Analysis API. Uses the signed-in user's existing Gmail connection (read access) and nothing else."""
import contextvars
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from googleapiclient.errors import HttpError
from pydantic import BaseModel, Field
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from backend import inbox_analysis_service as svc
from backend.database import get_db
from backend.gmail_auth import SenderNotAuthenticatedError
from backend.models import InboxMessage
from backend.user_context import current_user

router = APIRouter(prefix="/api/inbox-analysis", tags=["Inbox Analysis"])

ANALYZE_BATCH = 8
ANALYZE_THREADS = 4
STALE_MINUTES = 10
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SyncRequest(BaseModel):
    days: int = Field(30, ge=1, le=365)
    page_token: Optional[str] = Field(None, max_length=500)
    started_at: Optional[str] = Field(None, max_length=40)     # echoed back by the client across the pages of one run


class AnalyzeRequest(BaseModel):
    tz: str = Field("UTC", max_length=64)
    limit: int = Field(ANALYZE_BATCH, ge=1, le=ANALYZE_BATCH)


def _owner() -> str:
    u = current_user()
    if not u:
        raise HTTPException(status_code=401, detail="Not signed in.")
    return u


def _row(db: Session, rid: int) -> InboxMessage:
    r = db.query(InboxMessage).filter(InboxMessage.id == rid, InboxMessage.owner_email == _owner()).first()
    if not r:
        raise HTTPException(status_code=404, detail="Email not found.")
    return r


def _gmail_error(exc: Exception) -> HTTPException:
    if isinstance(exc, SenderNotAuthenticatedError):
        return HTTPException(status_code=401, detail=str(exc))
    if isinstance(exc, HttpError):
        return HTTPException(status_code=502, detail=f"Gmail returned an error ({getattr(exc.resp, 'status', '?')}). Try again in a moment.")
    return HTTPException(status_code=502, detail=f"Could not reach Gmail: {exc}")


# ------------------------------------------------------------------ sync

@router.post("/sync")
def sync(body: SyncRequest, db: Session = Depends(get_db)):
    owner = _owner()
    started = datetime.utcnow()
    if body.started_at:
        try:
            started = datetime.fromisoformat(body.started_at.rstrip("Z"))
        except ValueError:
            raise HTTPException(status_code=422, detail="Bad started_at.")
    try:
        out = svc.sync_page(db, owner, body.days, body.page_token, started)
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        if exc.__class__.__name__ == "ReadScopeRequiredError":
            raise
        raise _gmail_error(exc)
    return {"success": True, "started_at": started.isoformat() + "Z", **out}


# ------------------------------------------------------------------ analysis

@router.post("/analyze")
def analyze(body: AnalyzeRequest, db: Session = Depends(get_db)):
    owner = _owner()
    tz = svc.tz_of(body.tz)
    stale = datetime.utcnow() - timedelta(minutes=STALE_MINUTES)
    M = InboxMessage
    candidates = (db.query(M.id).filter(
        M.owner_email == owner, M.in_inbox.is_(True),
        or_(M.analysis_status == "pending",
            (M.analysis_status == "failed") & (M.analysis_attempts < svc.MAX_ATTEMPTS),
            (M.analysis_status == "analyzing") & (M.analysis_claimed_at < stale)))     # stale claims from a dead run
        .order_by(M.received_at.desc()).all())
    ids = [i for (i,) in candidates]

    claimed = []
    for rid in ids[:body.limit]:
        res = db.execute(update(M).where(M.id == rid, M.owner_email == owner,
                                         M.analysis_status.in_(("pending", "failed", "analyzing")))
                         .values(analysis_status="analyzing", analysis_claimed_at=datetime.utcnow()).execution_options(synchronize_session=False))
        if res.rowcount == 1:
            claimed.append(rid)
    db.commit()

    rows = {r.id: r for r in db.query(M).filter(M.id.in_(claimed or [0]), M.owner_email == owner).all()}

    def work(rid):
        r = rows[rid]
        sender = f"{r.sender_name} <{r.sender_email}>".strip()
        return svc.analyze_text(r.subject, sender, r.labels, r.body_text or r.snippet or "", r.received_at, tz)

    results, errors = {}, {}
    with ThreadPoolExecutor(max_workers=ANALYZE_THREADS) as pool:
        futs = {rid: pool.submit(contextvars.copy_context().run, work, rid) for rid in claimed}
        for rid, f in futs.items():
            try:
                results[rid] = f.result()
            except Exception as exc:
                errors[rid] = str(exc)[:300]
    for rid in claimed:
        r = rows[rid]
        r.analysis_attempts = (r.analysis_attempts or 0) + 1
        if rid in results:
            svc.apply_analysis(r, results[rid])
        else:
            r.analysis_status, r.analysis_error = "failed", errors.get(rid, "Analysis failed.")
    db.commit()
    remaining = max(0, len(ids) - len(claimed))
    return {"success": True, "analyzed": len(results), "failed": len(errors), "remaining": remaining,
            "first_error": next(iter(errors.values()), None)}


# ------------------------------------------------------------------ dashboard + lists

@router.get("/summary")
def summary(days: int = Query(30, ge=1, le=365), tz: str = Query("UTC", max_length=64), db: Session = Depends(get_db)):
    owner = _owner()
    rows = svc.load_rows(db, owner, days)
    last = db.query(InboxMessage.created_at).filter(InboxMessage.owner_email == owner).order_by(
        InboxMessage.created_at.desc()).first()
    return {"success": True, "days": days, "tz": tz, **svc.summarize(rows, datetime.utcnow(), svc.tz_of(tz)),
            "last_new_message_at": svc.iso(last[0]) if last else None}


def _local_day_bounds(value: Optional[str], tz, end: bool) -> Optional[datetime]:
    if not value:
        return None
    if not _DATE.match(value):
        raise HTTPException(status_code=422, detail="Dates must look like 2026-12-31.")
    d = date.fromisoformat(value) + (timedelta(days=1) if end else timedelta(0))
    return svc.local_to_utc(datetime(d.year, d.month, d.day), tz)


@router.get("/emails")
def list_emails(
    category: str = Query("all", pattern="^(all|urgent|important|needs_reply|meetings|action|low_priority)$"),
    urgency: Optional[str] = Query(None, pattern="^(critical|high|medium|low)$"),
    q: str = Query("", max_length=200),
    start: Optional[str] = Query(None, max_length=10),
    end: Optional[str] = Query(None, max_length=10),
    read: str = Query("all", pattern="^(all|unread|read)$"),
    sort: str = Query("newest", pattern="^(newest|oldest|priority)$"),
    days: int = Query(30, ge=1, le=365),
    tz: str = Query("UTC", max_length=64),
    page: int = Query(1, ge=1, le=1000),
    limit: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    owner = _owner()
    zone = svc.tz_of(tz)
    now = datetime.utcnow()
    M = InboxMessage
    query = db.query(M).filter(M.owner_email == owner, M.in_inbox.is_(True))
    lo, hi = _local_day_bounds(start, zone, False), _local_day_bounds(end, zone, True)
    if lo or hi:
        if lo:
            query = query.filter(M.received_at >= lo)
        if hi:
            query = query.filter(M.received_at < hi)
    else:
        query = query.filter(M.received_at >= now - timedelta(days=days))
    if read != "all":
        query = query.filter(M.is_unread.is_(read == "unread"))
    needle = q.strip()
    if needle:
        like = "%" + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.filter(or_(*(c.ilike(like, escape="\\") for c in
                                   (M.subject, M.sender_name, M.sender_email, M.body_text, M.snippet))))
    from sqlalchemy.orm import defer
    rows = query.options(defer(M.body_text)).all()

    items = []
    for r in rows:
        u = svc.urgency(r, now, zone)
        if category != "all" and category not in svc.memberships(r, u):
            continue
        if urgency and u["level"] != urgency:
            continue
        items.append((r, u))

    if sort == "oldest":
        items.sort(key=lambda x: x[0].received_at or datetime.min)
    elif sort == "priority":
        items.sort(key=lambda x: (svc.RANK.get(x[1]["level"], 4), x[0].deadline_at or datetime.max,
                                  -(x[0].received_at or datetime.min).timestamp()))
    else:
        items.sort(key=lambda x: x[0].received_at or datetime.min, reverse=True)

    total = len(items)
    page_items = items[(page - 1) * limit: page * limit]
    return {"success": True, "category": category, "total": total, "page": page, "limit": limit,
            "emails": [svc.item_json(r, now, zone) for r, _u in page_items]}


# ------------------------------------------------------------------ one email

def _live_message(row: InboxMessage) -> Optional[dict]:
    service = svc._service()
    try:
        m = service.users().messages().get(userId="me", id=row.gmail_message_id, format="full").execute()
    except HttpError as exc:
        if getattr(exc.resp, "status", None) == 404:
            return None
        raise
    return svc.parse_message(m)


@router.get("/emails/{rid}")
def get_email(rid: int, tz: str = Query("UTC", max_length=64), db: Session = Depends(get_db)):
    row = _row(db, rid)
    zone = svc.tz_of(tz)
    try:
        live = _live_message(row)
    except Exception as exc:
        if exc.__class__.__name__ == "ReadScopeRequiredError":
            raise
        raise _gmail_error(exc)

    analysis_error = None
    if row.analysis_status != "done":              # opened before the background pass reached it
        try:
            text = live["text"] if live else (row.body_text or row.snippet or "")
            apply = svc.analyze_text(row.subject, f"{row.sender_name} <{row.sender_email}>", row.labels, text,
                                     row.received_at, zone)
            row.analysis_attempts = (row.analysis_attempts or 0) + 1
            svc.apply_analysis(row, apply)
            db.commit()
        except Exception as exc:
            db.rollback()
            analysis_error = f"AI analysis is unavailable right now: {str(exc)[:200]}"

    now = datetime.utcnow()
    item = svc.item_json(row, now, zone)
    src = live or {"to": row.to_addrs or "", "cc": row.cc_addrs or "", "reply_to": "", "text": row.body_text or row.snippet or "",
                   "html": None, "attachments": [], "received_at": row.received_at, "labels": []}
    return {
        "success": True, "email": {
            **item, "gmail_message_id": row.gmail_message_id,
            "to": src["to"], "cc": src["cc"], "reply_to": src["reply_to"],
            "received_at": svc.iso(src["received_at"] or row.received_at),
            "text": src["text"], "html": svc.sanitize_html(src["html"]) if src.get("html") else None,
            "attachments": [{"index": i, "filename": a["filename"], "mime_type": a["mime_type"], "size": a["size"]}
                            for i, a in enumerate(src["attachments"])],
            "gmail_unavailable": live is None,
            "analysis": {
                "summary": row.summary, "intent": row.intent, "reply_required": bool(row.reply_required),
                "action_required": bool(row.action_required), "important": bool(row.important),
                "low_priority": bool(row.low_priority), "is_meeting": bool(row.is_meeting),
                "meeting": json.loads(row.meeting_info) if row.meeting_info else None,
                "tasks": json.loads(row.tasks) if row.tasks else [],
                "key_points": json.loads(row.key_points) if row.key_points else [],
            } if row.analysis_status == "done" else None,
            "analysis_error": analysis_error,
            "gmail_url": f"https://mail.google.com/mail/?authuser={quote(row.owner_email)}#inbox/{row.gmail_message_id}",
        }}


@router.get("/emails/{rid}/attachments/{index}")
def download_attachment(rid: int, index: int, db: Session = Depends(get_db)):
    row = _row(db, rid)
    try:
        live = _live_message(row)
        if not live or not (0 <= index < len(live["attachments"])):
            raise HTTPException(status_code=404, detail="Attachment not found.")
        att = live["attachments"][index]
        data = svc._service().users().messages().attachments().get(
            userId="me", messageId=row.gmail_message_id, id=att["id"]).execute().get("data", "")
    except HTTPException:
        raise
    except Exception as exc:
        if exc.__class__.__name__ == "ReadScopeRequiredError":
            raise
        raise _gmail_error(exc)
    name = re.sub(r'[^\w.\- ]', "_", att["filename"]) or "attachment"
    return Response(content=svc._b64(data), media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(att['filename'])}",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
