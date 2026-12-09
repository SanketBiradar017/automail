"""SmartReach AI: personalised bulk campaigns. Drafts live here; sending and scheduling reuse the existing
bulk-send route function and schedule-creation function, so Gmail, tracking, follow-ups and analytics behave
exactly as they do for normal sends."""
import base64
import binascii
import contextvars
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.orm import Session

from backend import smartreach_service as svc
from backend.database import get_db
from backend.models import Email, ScheduledEmail, SmartReachCampaign, SmartReachRecipient
from backend.tenancy import scoped
from backend.user_context import current_user

router = APIRouter(prefix="/api/smartreach", tags=["Smart Send AI"])

GENERATE_BATCH = 6          # recipients per generate call; the UI keeps calling until none are left
GENERATE_THREADS = 3
STALE_MINUTES = 10          # a send claim older than this belongs to a run that died
GEN_ORPHAN_SECONDS = 20     # a "generating" row nobody in this process is working on, older than this, is reclaimable
MAX_ATTACHMENTS = 5
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024    # total raw size; Gmail's hard limit is 25 MB per message

_ACTIVE: set = set()        # recipient ids this process is generating right now
_ACTIVE_LOCK = threading.Lock()


# ------------------------------------------------------------------ schemas

class ParseRequest(BaseModel):
    filename: str = Field(max_length=255)
    content_base64: str


class AttachmentIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str
    mime_type: Optional[str] = "application/octet-stream"


class CampaignCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    rows: List[Dict[str, str]] = Field(max_length=svc.MAX_ROWS + 50)
    mapping: Dict[str, Optional[str]]
    custom_fields: List[str] = []
    objective: str = Field(min_length=10, max_length=4000)
    tone: str = "professional"
    length: str = "medium"
    instructions: str = Field("", max_length=2000)
    sender_info: str = Field("", max_length=800)
    attachments: List[AttachmentIn] = []


class CampaignUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    objective: Optional[str] = Field(None, min_length=10, max_length=4000)
    tone: Optional[str] = None
    length: Optional[str] = None
    instructions: Optional[str] = Field(None, max_length=2000)
    sender_info: Optional[str] = Field(None, max_length=800)
    add_attachments: List[AttachmentIn] = []
    remove_attachments: List[str] = []


class GenerateRequest(BaseModel):
    limit: int = Field(GENERATE_BATCH, ge=1, le=GENERATE_BATCH)


class RecipientPatch(BaseModel):
    subject: Optional[str] = Field(None, max_length=500)
    body: Optional[str] = Field(None, max_length=20000)
    approved: Optional[bool] = None
    excluded: Optional[bool] = None


class ApproveAll(BaseModel):
    approved: bool = True


class FollowupOpts(BaseModel):
    enable_followup: bool = False
    followup_wait_hours: Optional[int] = 48
    followup_max: Optional[int] = 2
    followup_interval_hours: Optional[int] = 72


class SendRequest(FollowupOpts):
    confirm: bool = False
    track_opens: bool = False


class ScheduleRequest(FollowupOpts):
    confirm: bool = False
    scheduled_at: str
    timezone: str = "UTC"


# ------------------------------------------------------------------ helpers

def _campaign(db: Session, cid: int) -> SmartReachCampaign:
    c = scoped(db, SmartReachCampaign).filter(SmartReachCampaign.id == cid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Campaign not found.")
    return c


def _recipient(db: Session, cid: int, rid: int) -> SmartReachRecipient:
    r = (scoped(db, SmartReachRecipient)
         .filter(SmartReachRecipient.id == rid, SmartReachRecipient.campaign_id == cid).first())
    if not r:
        raise HTTPException(status_code=404, detail="Recipient not found.")
    return r


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.isoformat() + "Z" if d else None


def _settings(c: SmartReachCampaign) -> dict:
    return {"objective": c.objective, "tone": c.tone, "length": c.length,
            "instructions": c.instructions or "", "sender_info": c.sender_info or ""}


def _stored_attachments(c: SmartReachCampaign) -> List[dict]:
    try:
        return json.loads(c.attachments) if c.attachments else []
    except ValueError:
        return []


def _merge_attachments(existing: List[dict], add: List[AttachmentIn], remove: List[str]) -> List[dict]:
    """Optional files sent with every email. Validated here so a bad file fails at save time, not at send time."""
    drop = {n.lower() for n in remove}
    out = [a for a in existing if a["filename"].lower() not in drop]
    for a in add:
        try:
            raw = base64.b64decode(a.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=422, detail=f"Attachment {a.filename} could not be read.")
        if not raw:
            raise HTTPException(status_code=422, detail=f"Attachment {a.filename} is empty.")
        out = [x for x in out if x["filename"].lower() != a.filename.lower()]     # same name replaces
        out.append({"filename": a.filename, "mime_type": a.mime_type or "application/octet-stream",
                    "content_base64": a.content_base64, "size": len(raw)})
    if len(out) > MAX_ATTACHMENTS:
        raise HTTPException(status_code=422, detail=f"At most {MAX_ATTACHMENTS} attachments.")
    if sum(x["size"] for x in out) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(status_code=422, detail=f"Attachments are over {MAX_ATTACHMENT_BYTES // 1024 // 1024} MB in total.")
    return out


def _attachment_items(c: SmartReachCampaign):
    from backend.routes.email_routes import AttachmentItem
    return [AttachmentItem(filename=a["filename"], content_base64=a["content_base64"], mime_type=a.get("mime_type"))
            for a in _stored_attachments(c)] or None


def _recipient_json(r: SmartReachRecipient, sched_status: Optional[str] = None) -> dict:
    send_status = r.send_status
    if send_status == "scheduled" and sched_status in ("sent", "failed", "cancelled"):
        send_status = {"sent": "sent", "failed": "failed", "cancelled": "cancelled"}[sched_status]
    return {
        "id": r.id, "row": r.row_number, "email": r.email, "name": r.name or "",
        "fields": json.loads(r.fields) if r.fields else {},
        "subject": r.subject or "", "body": r.body or "",
        "gen_status": r.gen_status, "gen_error": r.gen_error, "edited": bool(r.edited),
        "approved": bool(r.approved), "excluded": bool(r.excluded),
        "send_status": send_status, "send_error": r.send_error,
    }


def _counts(recipients: List[SmartReachRecipient]) -> dict:
    active = [r for r in recipients if not r.excluded]
    return {
        "total": len(recipients), "excluded": len(recipients) - len(active),
        "pending": sum(1 for r in active if r.gen_status in ("pending", "generating")),
        "ready": sum(1 for r in active if r.gen_status == "ready"),
        "failed": sum(1 for r in active if r.gen_status == "failed"),
        "approved": sum(1 for r in active if r.approved and r.gen_status == "ready"),
        "sent": sum(1 for r in recipients if r.send_status == "sent"),
        "scheduled": sum(1 for r in recipients if r.send_status == "scheduled"),
        "send_failed": sum(1 for r in recipients if r.send_status == "failed"),
    }


def _summary(c: SmartReachCampaign) -> dict:
    return {"id": c.id, "name": c.name, "objective": c.objective, "tone": c.tone, "length": c.length,
            "instructions": c.instructions or "", "sender_info": c.sender_info or "",
            "created_at": _iso(c.created_at), "counts": _counts(c.recipients),
            "attachments": [{"filename": a["filename"], "size": a.get("size", 0)} for a in _stored_attachments(c)]}


def _sched_statuses(db: Session, recipients: List[SmartReachRecipient]) -> Dict[int, str]:
    ids = [r.schedule_id for r in recipients if r.schedule_id]
    if not ids:
        return {}
    return dict(scoped(db, ScheduledEmail).with_entities(ScheduledEmail.id, ScheduledEmail.status)
                .filter(ScheduledEmail.id.in_(ids)).all())


# ------------------------------------------------------------------ 1-2. upload, map, create

@router.post("/parse")
def parse(request: ParseRequest):
    try:
        raw = base64.b64decode(request.content_base64, validate=False)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=422, detail="The file could not be read.")
    try:
        data = svc.parse_file(request.filename, raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"success": True, **data}


@router.post("/campaigns")
def create_campaign(body: CampaignCreate, db: Session = Depends(get_db)):
    if body.tone not in svc.TONES or body.length not in svc.LENGTHS:
        raise HTTPException(status_code=422, detail="Unknown tone or length.")
    try:
        built = svc.build_recipients(body.rows, body.mapping, body.custom_fields)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not built["valid"]:
        raise HTTPException(status_code=422, detail="No valid recipients. Check the email column.")
    if len(built["valid"]) > svc.MAX_ROWS:
        raise HTTPException(status_code=422, detail=f"At most {svc.MAX_ROWS} recipients per campaign.")

    files = _merge_attachments([], body.attachments, [])
    c = SmartReachCampaign(name=body.name.strip(), objective=body.objective.strip(), tone=body.tone, length=body.length,
                           instructions=body.instructions.strip(), sender_info=body.sender_info.strip(),
                           attachments=json.dumps(files) if files else None,
                           field_map=json.dumps({"mapping": body.mapping, "custom": body.custom_fields}))
    db.add(c)
    db.flush()
    for v in built["valid"]:
        db.add(SmartReachRecipient(campaign_id=c.id, row_number=v["row"], email=v["email"], name=v["name"],
                                   fields=json.dumps(v["fields"], ensure_ascii=False)))
    db.commit()
    db.refresh(c)
    return {"success": True, "campaign": _summary(c), "invalid": built["invalid"][:100],
            "invalid_count": len(built["invalid"]), "duplicates": built["duplicates"][:100],
            "duplicate_count": len(built["duplicates"])}


@router.get("/campaigns")
def list_campaigns(db: Session = Depends(get_db)):
    rows = scoped(db, SmartReachCampaign).order_by(SmartReachCampaign.created_at.desc()).limit(50).all()
    return {"success": True, "campaigns": [_summary(c) for c in rows]}


@router.get("/campaigns/{cid}")
def get_campaign(cid: int, db: Session = Depends(get_db)):
    c = _campaign(db, cid)
    stale = datetime.utcnow() - timedelta(minutes=STALE_MINUTES)
    for r in c.recipients:      # a send that died mid-way: never auto-resend, let the user decide
        if r.send_status == "sending" and r.claimed_at and r.claimed_at < stale:
            r.send_status = "failed"
            r.send_error = "Sending was interrupted. Check your Sent folder before retrying."
    db.commit()
    st = _sched_statuses(db, c.recipients)
    return {"success": True, "campaign": _summary(c),
            "recipients": [_recipient_json(r, st.get(r.schedule_id)) for r in c.recipients]}


@router.patch("/campaigns/{cid}")
def update_campaign(cid: int, body: CampaignUpdate, db: Session = Depends(get_db)):
    """Edit the brief after the fact. Existing drafts are NOT rewritten (see rewrite-all); attachments apply at send time."""
    c = _campaign(db, cid)
    if body.tone is not None and body.tone not in svc.TONES or body.length is not None and body.length not in svc.LENGTHS:
        raise HTTPException(status_code=422, detail="Unknown tone or length.")
    changed = False
    for field in ("name", "objective", "tone", "length", "instructions", "sender_info"):
        v = getattr(body, field)
        if v is not None:
            v = v.strip() if isinstance(v, str) else v
            if v != (getattr(c, field) or ""):
                setattr(c, field, v)
                changed = changed or field != "name"
    if body.add_attachments or body.remove_attachments:
        files = _merge_attachments(_stored_attachments(c), body.add_attachments, body.remove_attachments)
        c.attachments = json.dumps(files) if files else None
    db.commit()
    db.refresh(c)
    return {"success": True, "campaign": _summary(c), "brief_changed": changed}


@router.post("/campaigns/{cid}/rewrite-all")
def rewrite_all(cid: int, db: Session = Depends(get_db)):
    """After the brief changed: send every not-yet-sent email back to 'waiting' so it is written again. Approvals are voided."""
    c = _campaign(db, cid)
    res = db.execute(update(SmartReachRecipient).where(
        SmartReachRecipient.campaign_id == c.id, SmartReachRecipient.owner_email == current_user(),
        SmartReachRecipient.send_status.in_(("none", "failed")), SmartReachRecipient.excluded.is_(False))
        .values(gen_status="pending", approved=False, edited=False, gen_error=None)
        .execution_options(synchronize_session=False))
    db.commit()
    return {"success": True, "reset": res.rowcount}


@router.delete("/campaigns/{cid}")
def delete_campaign(cid: int, db: Session = Depends(get_db)):
    c = _campaign(db, cid)
    if any(r.send_status == "sending" and r.claimed_at and datetime.utcnow() - r.claimed_at <= timedelta(minutes=STALE_MINUTES)
           for r in c.recipients):
        raise HTTPException(status_code=409, detail="This campaign is sending right now.")
    db.delete(c)        # drafts only; emails already sent and their analytics stay
    db.commit()
    return {"success": True}


# ------------------------------------------------------------------ 4. generate

def _claim_for_generation(db: Session, ids: List[int], force: bool = False) -> List[int]:
    """Takes recipients one by one so two overlapping calls can never generate the same one twice."""
    orphan = datetime.utcnow() - timedelta(seconds=GEN_ORPHAN_SECONDS)
    claimed = []
    for rid in ids:
        with _ACTIVE_LOCK:
            if rid in _ACTIVE:          # another request in this process is writing it right now
                continue
        cond = [SmartReachRecipient.id == rid, SmartReachRecipient.owner_email == current_user()]
        if not force:
            cond.append((SmartReachRecipient.gen_status.in_(("pending", "failed")))
                        | ((SmartReachRecipient.gen_status == "generating") & (SmartReachRecipient.updated_at < orphan)))
        else:
            cond.append((SmartReachRecipient.gen_status != "generating") | (SmartReachRecipient.updated_at < orphan))
        res = db.execute(update(SmartReachRecipient).where(*cond)
                         .values(gen_status="generating", updated_at=datetime.utcnow(), gen_error=None)
                         .execution_options(synchronize_session=False))
        if res.rowcount == 1:
            with _ACTIVE_LOCK:
                _ACTIVE.add(rid)
            claimed.append(rid)
    db.commit()
    return claimed


def _run_generation(db: Session, c: SmartReachCampaign, ids: List[int], regenerate: bool = False) -> List[dict]:
    try:
        return _run_generation_inner(db, c, ids, regenerate)
    except Exception:
        db.rollback()
        for r in scoped(db, SmartReachRecipient).filter(SmartReachRecipient.id.in_(ids), SmartReachRecipient.gen_status == "generating").all():
            r.gen_status, r.gen_error = "failed", "Writing was interrupted. Try again."
        db.commit()
        raise
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE.difference_update(ids)


def _run_generation_inner(db: Session, c: SmartReachCampaign, ids: List[int], regenerate: bool = False) -> List[dict]:
    settings = _settings(c)
    recs = {r.id: r for r in scoped(db, SmartReachRecipient).filter(SmartReachRecipient.id.in_(ids)).all()}
    others = [r.body for r in c.recipients if r.gen_status == "ready" and r.body and r.id not in ids]
    jobs = {rid: {"email": r.email, "name": r.name or "", "fields": json.loads(r.fields or "{}")} for rid, r in recs.items()}
    previous = {rid: (r.body or "") if regenerate else "" for rid, r in recs.items()}

    def work(rid):
        return rid, svc.generate_one(settings, jobs[rid], previous[rid], others)

    results, errors = {}, {}
    with ThreadPoolExecutor(max_workers=GENERATE_THREADS) as pool:
        futs = {rid: pool.submit(contextvars.copy_context().run, work, rid) for rid in ids}
        for rid, f in futs.items():
            try:
                results[rid] = f.result()[1]
            except Exception as exc:
                errors[rid] = str(exc)[:500]

    out = []
    for rid in ids:
        r = recs[rid]
        r.gen_attempts = (r.gen_attempts or 0) + 1
        if rid in results:
            r.subject, r.body = results[rid]
            r.gen_status, r.gen_error = "ready", None
            r.approved = False            # new text needs a fresh approval
            r.edited = False
        else:
            r.gen_status, r.gen_error = "failed", errors.get(rid, "Generation failed.")
        out.append(_recipient_json(r))
    db.commit()
    return out


@router.post("/campaigns/{cid}/generate")
def generate(cid: int, body: GenerateRequest = GenerateRequest(), db: Session = Depends(get_db)):
    c = _campaign(db, cid)
    orphan = datetime.utcnow() - timedelta(seconds=GEN_ORPHAN_SECONDS)
    with _ACTIVE_LOCK:
        active = set(_ACTIVE)
    todo = [r.id for r in c.recipients if not r.excluded and r.send_status in ("none", "failed") and r.id not in active and (
        r.gen_status in ("pending", "failed") or (r.gen_status == "generating" and (r.updated_at or datetime.min) < orphan))]
    busy = sum(1 for r in c.recipients if not r.excluded and r.id in active)
    claimed = _claim_for_generation(db, todo[:body.limit])
    results = _run_generation(db, c, claimed) if claimed else []
    db.refresh(c)
    return {"success": True, "results": results, "remaining": max(0, len(todo) - len(claimed)), "busy": busy,
            "counts": _counts(c.recipients)}


@router.post("/campaigns/{cid}/recipients/{rid}/regenerate")
def regenerate(cid: int, rid: int, db: Session = Depends(get_db)):
    c = _campaign(db, cid)
    r = _recipient(db, cid, rid)
    if r.send_status not in ("none", "failed"):
        raise HTTPException(status_code=409, detail="This email has already been sent or scheduled.")
    if not _claim_for_generation(db, [rid], force=True):
        raise HTTPException(status_code=409, detail="This email is already being generated.")
    out = _run_generation(db, c, [rid], regenerate=True)[0]
    if out["gen_status"] == "failed":
        raise HTTPException(status_code=502, detail=out["gen_error"] or "Generation failed.")
    return {"success": True, "recipient": out, "counts": _counts(scoped(db, SmartReachRecipient)
            .filter(SmartReachRecipient.campaign_id == cid).all())}


# ------------------------------------------------------------------ 5. review & approve

@router.patch("/campaigns/{cid}/recipients/{rid}")
def update_recipient(cid: int, rid: int, body: RecipientPatch, db: Session = Depends(get_db)):
    c = _campaign(db, cid)
    r = _recipient(db, cid, rid)
    if r.send_status not in ("none", "failed"):
        raise HTTPException(status_code=409, detail="This email has already been sent or scheduled.")

    text_changed = False
    if body.subject is not None and body.subject.strip() != (r.subject or ""):
        r.subject, text_changed = body.subject.strip(), True
    if body.body is not None and body.body.strip() != (r.body or ""):
        r.body, text_changed = body.body.strip(), True
    if text_changed:
        r.edited = True
        r.approved = False                 # edited text must be approved again
        if r.gen_status != "ready" and r.subject and r.body:
            r.gen_status, r.gen_error = "ready", None   # a hand-written email for a failed row is fine
    if body.excluded is not None:
        r.excluded = body.excluded
        if r.excluded:
            r.approved = False
    if body.approved is not None:
        if body.approved:
            if r.excluded:
                raise HTTPException(status_code=422, detail="Include this recipient before approving.")
            if r.gen_status != "ready" or not (r.subject or "").strip() or not (r.body or "").strip():
                raise HTTPException(status_code=422, detail="Only a finished email with a subject and body can be approved.")
        r.approved = body.approved
    db.commit()
    return {"success": True, "recipient": _recipient_json(r), "counts": _counts(c.recipients)}


@router.post("/campaigns/{cid}/approve-all")
def approve_all(cid: int, body: ApproveAll = ApproveAll(), db: Session = Depends(get_db)):
    c = _campaign(db, cid)
    n = 0
    for r in c.recipients:
        if r.send_status not in ("none", "failed") or r.excluded:
            continue
        if body.approved:
            if r.gen_status == "ready" and (r.subject or "").strip() and (r.body or "").strip() and not r.approved:
                r.approved = True
                n += 1
        elif r.approved:
            r.approved = False
            n += 1
    db.commit()
    return {"success": True, "changed": n, "counts": _counts(c.recipients)}


# ------------------------------------------------------------------ 6. send / schedule

def _claim_for_send(db: Session, c: SmartReachCampaign, new_status: str) -> List[SmartReachRecipient]:
    """Atomically takes every approved, unsent recipient. A second click (or a second tab) finds nothing left."""
    now = datetime.utcnow()
    claimed = []
    for r in list(c.recipients):
        if not (r.approved and not r.excluded and r.gen_status == "ready"):
            continue
        res = db.execute(update(SmartReachRecipient).where(
            SmartReachRecipient.id == r.id, SmartReachRecipient.owner_email == current_user(),
            SmartReachRecipient.approved.is_(True), SmartReachRecipient.excluded.is_(False),
            SmartReachRecipient.send_status.in_(("none", "failed")))
            .values(send_status=new_status, claimed_at=now, send_error=None)
            .execution_options(synchronize_session=False))
        if res.rowcount == 1:
            claimed.append(r)
    db.commit()
    for r in claimed:
        db.refresh(r)
    return claimed


def _release(db: Session, recs: List[SmartReachRecipient], status: str, error: Optional[str]):
    for r in recs:
        r.send_status, r.send_error = status, error
    db.commit()


@router.post("/campaigns/{cid}/send")
def send_campaign(cid: int, body: SendRequest, db: Session = Depends(get_db)):
    from backend.routes.email_routes import BulkEmailItem, BulkEmailSendRequest, send_bulk
    from backend.followup_service import create_followup_sequence
    from backend.gmail_auth import ensure_read_access

    c = _campaign(db, cid)
    if not body.confirm:
        raise HTTPException(status_code=422, detail="Confirm the send to continue.")
    if body.enable_followup:
        ensure_read_access()
    recs = _claim_for_send(db, c, "sending")
    if not recs:
        raise HTTPException(status_code=409, detail="No approved emails left to send.")

    try:
        result = send_bulk(BulkEmailSendRequest(
            campaign_name=f"Smart Send: {c.name}"[:255],
            emails=[BulkEmailItem(recipient=r.email, recipient_name=r.name or "", subject=r.subject, body=r.body) for r in recs],
            attachments=_attachment_items(c), track_opens=body.track_opens), db)
    except HTTPException as exc:
        # 401 = nothing was attempted, so it is safe to try again; anything else may have partly sent.
        if exc.status_code == 401:
            _release(db, recs, "none", None)
        else:
            _release(db, recs, "failed", f"Send was interrupted ({exc.detail}). Check your Sent folder before retrying.")
        raise
    except Exception as exc:
        _release(db, recs, "failed", f"Send was interrupted ({exc}). Check your Sent folder before retrying.")
        raise HTTPException(status_code=500, detail=f"Send failed: {exc}")

    emails = (scoped(db, Email).filter(Email.campaign_id == result["campaign_id"]).order_by(Email.id).all())
    c.email_campaign_id = result["campaign_id"]
    for i, (r, res) in enumerate(zip(recs, result["results"])):
        email_row = emails[i] if i < len(emails) else None
        r.email_id = email_row.id if email_row else None
        if res["status"] == "sent":
            r.send_status, r.send_error = "sent", None
            if body.enable_followup and email_row and email_row.thread_id:
                create_followup_sequence(
                    db, source_type="send", source_email_id=email_row.id, source_scheduled_email_id=None,
                    recipient_email=r.email, recipient_name=r.name or "", subject=r.subject, body=r.body,
                    gmail_message_id=email_row.gmail_message_id, thread_id=email_row.thread_id, sent_at=email_row.sent_at,
                    wait_hours=body.followup_wait_hours or 48, max_follow_ups=body.followup_max or 2,
                    interval_hours=body.followup_interval_hours or 72)
        else:
            r.send_status, r.send_error = "failed", res.get("error") or "Gmail rejected this email."
    db.commit()
    return {"success": True, "sent": result["sent"], "failed": result["failed"], "total": result["total_emails"],
            "campaign": _summary(c)}


@router.post("/campaigns/{cid}/schedule")
def schedule_campaign(cid: int, body: ScheduleRequest, db: Session = Depends(get_db)):
    from backend.routes.schedule_routes import ScheduleCreateRequest, create_schedule
    from backend.gmail_auth import ensure_read_access

    c = _campaign(db, cid)
    if not body.confirm:
        raise HTTPException(status_code=422, detail="Confirm the schedule to continue.")
    if body.enable_followup:
        ensure_read_access()
    # validate once, before claiming anything
    try:
        ScheduleCreateRequest(recipient="check@example.com", subject="x", body="x", timezone=body.timezone,
                              scheduled_at=body.scheduled_at)
        datetime.fromisoformat(body.scheduled_at)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Invalid schedule time or timezone: {exc}")

    recs = _claim_for_send(db, c, "sending")
    if not recs:
        raise HTTPException(status_code=409, detail="No approved emails left to schedule.")

    ok = failed = 0
    for r in recs:
        try:
            out = create_schedule(ScheduleCreateRequest(
                recipient=r.email, recipient_name=r.name or "", subject=r.subject, body=r.body,
                timezone=body.timezone, scheduled_at=body.scheduled_at, attachments=_attachment_items(c),
                enable_followup=body.enable_followup, followup_wait_hours=body.followup_wait_hours,
                followup_max=body.followup_max, followup_interval_hours=body.followup_interval_hours), db)
            r.schedule_id, r.send_status, r.send_error = out["schedule"]["id"], "scheduled", None
            ok += 1
        except HTTPException as exc:
            db.rollback()
            r.send_status, r.send_error = "failed", str(exc.detail)
            failed += 1
        except Exception as exc:
            db.rollback()
            r.send_status, r.send_error = "failed", f"Could not schedule: {exc}"
            failed += 1
        db.merge(r)
        db.commit()
    return {"success": True, "scheduled": ok, "failed": failed, "campaign": _summary(c)}
