import json
import re
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, field_validator
from sqlalchemy import case, func
from sqlalchemy.orm import Session
from googleapiclient.errors import HttpError

from backend.tenancy import scoped
from backend.gemini_service import generate_email, generate_subject
from backend.gmail_inbox import lookup_display_name
from backend.gmail_sender import send_email, send_bulk_emails
from backend.gmail_auth import (
    get_connected_email,
    ensure_read_access,
    SenderNotAuthenticatedError,
    GmailVerificationError
)
from backend.database import get_db
from backend.models import EmailCampaign, Email
from backend.followup_service import create_followup_sequence
from backend import email_status
from backend.config import TRACKING_BASE_URL


router = APIRouter(
    prefix="/api/email",
    tags=["Email"]
)


EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_recipient(value: str) -> str:
    if not EMAIL_REGEX.match(value):
        raise ValueError("Invalid recipient email address.")
    return value


def _validate_email_list(value: Optional[str]) -> Optional[str]:
    if not value or not value.strip():
        return None
    addresses = [addr.strip() for addr in value.split(",") if addr.strip()]
    for addr in addresses:
        if not EMAIL_REGEX.match(addr):
            raise ValueError(f"Invalid email address in CC/BCC: {addr}")
    return ", ".join(addresses)


class AttachmentItem(BaseModel):
    filename: str
    content_base64: str
    mime_type: Optional[str] = "application/octet-stream"

    @field_validator("filename")
    @classmethod
    def _safe_filename(cls, v: str) -> str:
        # Strip any directory part (both separators) and characters illegal on
        # Windows, so a name can never escape the attachment directory.
        name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", v.replace("\\", "/").split("/")[-1]).strip(" .")
        if not name:
            raise ValueError("invalid attachment filename")
        return name


# Request for generating an email
class EmailGenerateRequest(BaseModel):
    recipient: str
    recipient_name: Optional[str] = ""
    subject: str
    context: Optional[str] = ""
    previous: Optional[str] = ""      # earlier draft, sent by "Regenerate" so the new one differs

    _validate_recipient = field_validator("recipient")(_validate_recipient)


# Request for sending an already-generated email
class EmailSendRequest(BaseModel):
    recipient: str
    recipient_name: Optional[str] = ""
    cc: Optional[str] = None
    bcc: Optional[str] = None
    subject: str
    body: str
    attachments: Optional[List[AttachmentItem]] = None

    # Opt-in: request a read receipt (+ tracking pixel if TRACKING_BASE_URL is set)
    track_opens: bool = False

    enable_followup: bool = False
    followup_wait_hours: Optional[int] = 48
    followup_max: Optional[int] = 2
    followup_interval_hours: Optional[int] = 72

    _validate_recipient = field_validator("recipient")(_validate_recipient)
    _validate_cc = field_validator("cc")(_validate_email_list)
    _validate_bcc = field_validator("bcc")(_validate_email_list)


# Single email for bulk sending
class BulkEmailItem(BaseModel):
    recipient: str
    recipient_name: str
    subject: str
    body: str

    _validate_recipient = field_validator("recipient")(_validate_recipient)


# Request for bulk email sending
class BulkEmailSendRequest(BaseModel):
    campaign_name: str
    emails: List[BulkEmailItem]
    attachments: Optional[List[AttachmentItem]] = None
    track_opens: bool = False

    @field_validator("emails")
    @classmethod
    def validate_emails(cls, v):
        if not v or len(v) == 0:
            raise ValueError("At least one email must be provided")
        if len(v) > 500:
            raise ValueError("Maximum 500 emails per campaign")
        return v


def _pixel_url(email_record):
    """Opt-in tracking pixel URL, only when the app has a public base URL."""
    if email_record.open_tracking and email_record.track_token and TRACKING_BASE_URL:
        return f"{TRACKING_BASE_URL}/t/{email_record.track_token}.gif"
    return None


@router.post("/generate")
def generate(request: EmailGenerateRequest):

    # No name typed: use the name this person has in the user's own mailbox (needs read access).
    resolved_name = (request.recipient_name or "").strip() or lookup_display_name(request.recipient)

    try:
        email_body = generate_email(
            recipient_name=resolved_name,
            subject=request.subject,
            context=(request.context or "").strip(),
            previous=request.previous or "",
            recipient_email=request.recipient,
        )

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Gemini email generation failed: {exc}"
        )

    if not email_body:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an empty email."
        )

    return {
        "success": True,
        "email": email_body,
        "recipient_name": resolved_name
    }


class SubjectSuggestRequest(BaseModel):
    context: Optional[str] = ""
    body: Optional[str] = ""
    recipient_name: Optional[str] = ""


@router.post("/suggest-subject")
def suggest_subject(request: SubjectSuggestRequest):
    """AI subject line from the email body and/or context. The client lets the user edit it."""
    if not (request.context or "").strip() and not (request.body or "").strip():
        raise HTTPException(
            status_code=422,
            detail="Add some context or generate the email first, then ask for a subject."
        )
    try:
        subject = generate_subject(request.context or "", request.body or "", request.recipient_name or "")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gemini subject generation failed: {exc}")
    if not subject:
        raise HTTPException(status_code=502, detail="Gemini returned an empty subject.")
    return {"success": True, "subject": subject}


@router.post("/send")
def send(request: EmailSendRequest, db: Session = Depends(get_db)):

    if not request.body.strip():
        raise HTTPException(
            status_code=422,
            detail="Email body cannot be empty."
        )

    if not get_connected_email():
        raise HTTPException(
            status_code=401,
            detail="No Gmail account connected. Please connect your Gmail account."
        )

    if getattr(request, "enable_followup", False):
        ensure_read_access()

    campaign = EmailCampaign(
        name=f"Single: {request.subject}"[:255],
        subject=request.subject,
        body_template=""
    )
    db.add(campaign)
    db.flush()

    attachments_payload = (
        [att.model_dump() for att in request.attachments]
        if request.attachments else None
    )

    email_record = Email(
        campaign_id=campaign.id,
        recipient_email=request.recipient,
        recipient_name=request.recipient_name or "",
        cc=request.cc,
        bcc=request.bcc,
        attachment_names=(
            json.dumps([att.filename for att in request.attachments])
            if request.attachments else None
        ),
        subject=request.subject,
        body=request.body,
        status="pending",
        sender_email=get_connected_email(),
        open_tracking=bool(request.track_opens),
        track_token=email_status.new_track_token() if request.track_opens else None
    )
    db.add(email_record)
    db.flush()

    try:
        result = send_email(
            recipient=request.recipient,
            subject=request.subject,
            body=request.body,
            cc=request.cc,
            bcc=request.bcc,
            attachments=attachments_payload,
            pixel_url=_pixel_url(email_record),
            request_receipt=bool(request.track_opens)
        )

    except SenderNotAuthenticatedError as exc:
        db.rollback()
        raise HTTPException(status_code=401, detail=str(exc))

    except GmailVerificationError as exc:
        db.rollback()
        raise HTTPException(status_code=401, detail=str(exc))

    except FileNotFoundError as exc:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Gmail credentials not found: {exc}"
        )

    except HttpError as exc:
        email_status.mark_failed(db, email_record, str(exc))
        email_record.error_message = str(exc)
        db.commit()
        raise HTTPException(
            status_code=502,
            detail=f"Gmail API rejected the request: {exc}"
        )

    except Exception as exc:
        email_status.mark_failed(db, email_record, str(exc))
        email_record.error_message = str(exc)
        db.commit()
        raise HTTPException(
            status_code=500,
            detail=f"Failed to send email: {exc}"
        )

    email_record.gmail_message_id = result.get("id")
    email_record.thread_id = result.get("threadId")
    email_status.mark_sent(db, email_record, datetime.utcnow())
    db.commit()
    db.refresh(email_record)

    if request.enable_followup:
        create_followup_sequence(
            db,
            source_type="send",
            source_email_id=email_record.id,
            source_scheduled_email_id=None,
            recipient_email=request.recipient,
            recipient_name=request.recipient_name or "",
            subject=request.subject,
            body=request.body,
            gmail_message_id=result.get("id"),
            thread_id=result.get("threadId"),
            sent_at=email_record.sent_at,
            wait_hours=request.followup_wait_hours or 48,
            max_follow_ups=request.followup_max or 2,
            interval_hours=request.followup_interval_hours or 72
        )

    return {
        "success": True,
        "message": "Email sent successfully",
        "gmail_message_id": result.get("id")
    }


@router.post("/send-bulk")
def send_bulk(
    request: BulkEmailSendRequest,
    db: Session = Depends(get_db)
):
    if not get_connected_email():
        raise HTTPException(
            status_code=401,
            detail="No Gmail account connected. Please connect your Gmail account."
        )

    if getattr(request, "enable_followup", False):
        ensure_read_access()

    try:
        campaign = EmailCampaign(
            name=request.campaign_name,
            subject=request.emails[0].subject if request.emails else "",
            body_template=""
        )
        db.add(campaign)
        db.flush()

        attachment_names_json = (
            json.dumps([att.filename for att in request.attachments])
            if request.attachments else None
        )
        attachments_payload = (
            [att.model_dump() for att in request.attachments]
            if request.attachments else None
        )

        emails_to_send = []
        email_records = []

        for email_item in request.emails:
            emails_to_send.append({
                "recipient": email_item.recipient,
                "subject": email_item.subject,
                "body": email_item.body,
                "request_receipt": bool(request.track_opens)
            })

            email_record = Email(
                campaign_id=campaign.id,
                recipient_email=email_item.recipient,
                recipient_name=email_item.recipient_name,
                attachment_names=attachment_names_json,
                subject=email_item.subject,
                body=email_item.body,
                status="pending",
                sender_email=get_connected_email(),
                open_tracking=bool(request.track_opens),
                track_token=email_status.new_track_token() if request.track_opens else None
            )
            emails_to_send[-1]["pixel_url"] = _pixel_url(email_record)
            email_records.append(email_record)
            db.add(email_record)

        db.flush()

        results = send_bulk_emails(emails_to_send, attachments=attachments_payload)

        for i, result in enumerate(results):
            email_records[i].gmail_message_id = result["gmail_message_id"]
            email_records[i].thread_id = result.get("thread_id")
            if result["status"] == "sent":
                email_status.mark_sent(db, email_records[i], datetime.utcnow())
            else:
                email_records[i].error_message = result["error"]
                email_status.mark_failed(db, email_records[i], result["error"] or "")

        db.commit()

        sent_count = sum(1 for r in results if r["status"] == "sent")
        failed_count = len(results) - sent_count

        return {
            "success": True,
            "campaign_id": campaign.id,
            "campaign_name": campaign.name,
            "total_emails": len(results),
            "sent": sent_count,
            "failed": failed_count,
            "results": results
        }

    except SenderNotAuthenticatedError as exc:
        db.rollback()
        raise HTTPException(status_code=401, detail=str(exc))

    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Bulk email send failed: {exc}"
        )


@router.get("/campaigns")
def list_campaigns(db: Session = Depends(get_db)):
    campaigns = scoped(db, EmailCampaign).all()
    # One grouped query instead of loading every email of every campaign.
    counts = {cid: (total, sent or 0, failed or 0) for cid, total, sent, failed in
              db.query(Email.campaign_id, func.count(Email.id),
                       func.sum(case((Email.status == "sent", 1), else_=0)),
                       func.sum(case((Email.status == "failed", 1), else_=0)))
              .filter(Email.campaign_id.in_([c.id for c in campaigns] or [0]))
              .group_by(Email.campaign_id)}
    return {
        "success": True,
        "campaigns": [
            {
                "id": c.id,
                "name": c.name,
                "subject": c.subject,
                "created_at": c.created_at,
                "email_count": counts.get(c.id, (0, 0, 0))[0],
                "sent_count": counts.get(c.id, (0, 0, 0))[1],
                "failed_count": counts.get(c.id, (0, 0, 0))[2],
            }
            for c in campaigns
        ]
    }


@router.get("/campaigns/{campaign_id}")
def get_campaign(campaign_id: int, db: Session = Depends(get_db)):
    campaign = scoped(db, EmailCampaign).filter(
        EmailCampaign.id == campaign_id
    ).first()

    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")

    return {
        "success": True,
        "campaign": {
            "id": campaign.id,
            "name": campaign.name,
            "subject": campaign.subject,
            "created_at": campaign.created_at,
            "emails": [
                {
                    "id": e.id,
                    "recipient_email": e.recipient_email,
                    "recipient_name": e.recipient_name,
                    "cc": e.cc,
                    "bcc": e.bcc,
                    "attachment_names": json.loads(e.attachment_names) if e.attachment_names else [],
                    "subject": e.subject,
                    "body": e.body,
                    "status": e.status,
                    "sent_at": e.sent_at,
                    "error": e.error_message,
                    "tracking": email_status.status_payload(e)
                }
                for e in campaign.emails
            ]
        }
    }


@router.delete("/campaigns/{campaign_id}")
def delete_campaign(campaign_id: int, db: Session = Depends(get_db)):
    campaign = scoped(db, EmailCampaign).filter(
        EmailCampaign.id == campaign_id
    ).first()

    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")

    db.delete(campaign)
    db.commit()

    return {
        "success": True,
        "message": f"Campaign '{campaign.name}' deleted successfully"
    }


@router.delete("/emails/{email_id}")
def delete_email(email_id: int, db: Session = Depends(get_db)):
    email = scoped(db, Email).filter(Email.id == email_id).first()

    if not email:
        raise HTTPException(status_code=404, detail="Email not found")

    db.delete(email)
    db.commit()

    return {
        "success": True,
        "message": "Email deleted from history"
    }
