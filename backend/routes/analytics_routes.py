from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database import get_db
from backend import analytics_service as svc
from backend import engagement_service as eng
from backend import insights_service as ins
from backend.response_cache import cached
from backend.models import Email

router = APIRouter(prefix="/api/analytics", tags=["Analytics"])

KIND_PATTERN = "^(all|bulk|single|scheduled)$"


def _days(days: int) -> Optional[int]:
    return days if days > 0 else None


@router.get("/overview")
def overview(
    days: int = Query(30, ge=0, le=3650, description="0 = all time"),
    kind: str = Query("all", pattern=KIND_PATTERN),
    sync: bool = Query(True, description="Check Gmail for new replies/bounces first"),
    force: bool = Query(False, description="Re-check every email now (manual Refresh)"),
    db: Session = Depends(get_db),
):
    sync_result = svc.sync_tracking(force=force) if sync else None
    db.expire_all()
    return {
        "success": True,
        "sync": sync_result,
        **cached("overview", (days, kind), lambda: svc.build_overview(db, _days(days), kind)),
    }


@router.post("/sync")
def sync_now():
    return {"success": True, **svc.sync_tracking(force=True)}


@router.get("/export.csv")
def export_csv(
    report: str = Query("campaigns", pattern="^(campaigns|emails)$"),
    days: int = Query(30, ge=0, le=3650),
    kind: str = Query("all", pattern=KIND_PATTERN),
    db: Session = Depends(get_db),
):
    body = (
        svc.campaigns_csv(db, _days(days), kind)
        if report == "campaigns"
        else svc.emails_csv(db, _days(days), kind)
    )
    name = f"automail-{report}-{datetime.utcnow():%Y%m%d}.csv"
    return Response(
        content="﻿" + body,  # BOM so Excel reads UTF-8
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


RANGE_PATTERN = "^(today|7d|30d|custom)$"


@router.get("/engagement")
def engagement(
    range: str = Query("30d", pattern=RANGE_PATTERN),
    start: Optional[str] = Query(None, max_length=10),
    end: Optional[str] = Query(None, max_length=10),
    tz: str = Query("UTC", max_length=64),
    db: Session = Depends(get_db),
):
    try:
        return cached("engagement", (range, start, end, tz), lambda: eng.build_engagement(db, range, start, end, tz))
    except eng.RangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/engagement/emails")
def engagement_emails(
    metric: str = Query("all"),
    range: str = Query("30d", pattern=RANGE_PATTERN),
    start: Optional[str] = Query(None, max_length=10),
    end: Optional[str] = Query(None, max_length=10),
    tz: str = Query("UTC", max_length=64),
    page: int = Query(1, ge=1, le=1000),
    limit: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    try:
        return cached("eng-emails", (metric, range, start, end, tz, page, limit),
                      lambda: eng.list_metric_emails(db, metric, range, start, end, tz, page, limit))
    except eng.RangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/engagement/stamp")
def engagement_stamp(db: Session = Depends(get_db)):
    return eng.stamp(db)


# ------------------------------------------------------------------ insights

def _window(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except eng.RangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/compare")
def compare(
    range: str = Query("30d", pattern=RANGE_PATTERN),
    start: Optional[str] = Query(None, max_length=10),
    end: Optional[str] = Query(None, max_length=10),
    tz: str = Query("UTC", max_length=64),
    db: Session = Depends(get_db),
):
    return cached("compare", (range, start, end, tz), lambda: _window(ins.compare_periods, db, range, start, end, tz))


@router.get("/unanswered")
def unanswered(
    section: str = Query("awaiting", pattern="^(awaiting|overdue|due|replied)$"),
    range: str = Query("30d", pattern=RANGE_PATTERN),
    start: Optional[str] = Query(None, max_length=10),
    end: Optional[str] = Query(None, max_length=10),
    tz: str = Query("UTC", max_length=64),
    q: str = Query("", max_length=100),
    min_age_days: float = Query(0, ge=0, le=3650),
    page: int = Query(1, ge=1, le=1000),
    limit: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return cached("unanswered", (section, range, start, end, tz, q, min_age_days, page, limit),
                  lambda: _window(ins.unanswered, db, section, range, start, end, tz, q, min_age_days, page, limit))


@router.get("/failures")
def failures(
    range: str = Query("30d", pattern=RANGE_PATTERN),
    start: Optional[str] = Query(None, max_length=10),
    end: Optional[str] = Query(None, max_length=10),
    tz: str = Query("UTC", max_length=64),
    db: Session = Depends(get_db),
):
    return cached("failures", (range, start, end, tz), lambda: _window(ins.failure_analysis, db, range, start, end, tz))


@router.get("/recommendations")
def recommendations(db: Session = Depends(get_db)):
    return ins.recommendations(db)


class AIInsightsRequest(BaseModel):
    range: str = "30d"
    start: Optional[str] = None
    end: Optional[str] = None
    tz: str = "UTC"
    force: bool = False


@router.post("/ai-insights")
def ai_insights(body: AIInsightsRequest, db: Session = Depends(get_db)):
    if body.range not in ("today", "7d", "30d", "custom"):
        raise HTTPException(status_code=422, detail="range must be today, 7d, 30d or custom.")
    try:
        return ins.ai_insights(db, body.range, body.start, body.end, body.tz[:64], body.force)
    except eng.RangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI insights failed: {exc}")


@router.post("/recommendations/{email_id}/follow-up")
def schedule_recommended_followup(email_id: int, db: Session = Depends(get_db)):
    """Turns a recommendation into a real follow-up sequence for that email."""
    from backend.tenancy import scoped
    from backend.models import FollowUpSequence
    from backend.followup_service import create_followup_sequence
    from backend.gmail_auth import ensure_read_access, ReadScopeRequiredError, SenderNotAuthenticatedError

    email = scoped(db, Email).filter(Email.id == email_id).first()
    if not email:
        raise HTTPException(status_code=404, detail="Email not found.")
    if email.status != "sent" or email.bounced_at:
        raise HTTPException(status_code=409, detail="Only delivered-able sent emails can be followed up.")
    if email.replied_at:
        raise HTTPException(status_code=409, detail="This recipient already replied.")
    if not email.thread_id or not email.gmail_message_id:
        raise HTTPException(status_code=409, detail="This email has no Gmail thread to follow up on.")
    existing = scoped(db, FollowUpSequence).filter(
        FollowUpSequence.source_email_id == email.id, FollowUpSequence.status.in_(ins.BLOCKING_FOLLOWUP)).first()
    if existing:
        raise HTTPException(status_code=409, detail="A follow-up already exists for this email.")
    try:
        ensure_read_access()
    except (ReadScopeRequiredError, SenderNotAuthenticatedError) as exc:
        raise HTTPException(status_code=403, detail=str(exc))

    wait_days, _basis, _n = ins._learned_wait(db, email.owner_email)
    sent_at = email.sent_at or email.created_at
    wait_hours = wait_days * 24          # relative to the original send; already past = fires right away
    seq = create_followup_sequence(
        db, source_type="send", source_email_id=email.id, recipient_email=email.recipient_email,
        recipient_name=email.recipient_name or "", subject=email.subject, body=email.body,
        gmail_message_id=email.gmail_message_id, thread_id=email.thread_id, sent_at=sent_at,
        wait_hours=wait_hours, max_follow_ups=2, interval_hours=72)
    return {"success": True, "followup_id": seq.id, "status": seq.status, "next_action_at": seq.next_action_at.isoformat() + "Z"}

