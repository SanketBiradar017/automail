"""Permanent deletion of one customer's account and data (required for Google OAuth
verification: users must be able to erase what the app stores about them)."""
import shutil

from backend.database import SessionLocal
from backend.models import (
    AssistantAction, AssistantConversation, AssistantDraftSet, AssistantMessage, AuthToken, Email, EmailCampaign,
    EmailTemplate, FollowUpSequence, InboxMessage, ScheduledEmail, SmartReachCampaign, SmartReachRecipient, TemplateFavorite,
    UserAccount,
)
from backend.scheduler import cancel_job
from backend.user_context import current_user
from backend.gmail_auth import disconnect_account


def delete_current_account_data() -> dict:
    """Revokes the Google token, cancels pending jobs, deletes every row the
    signed-in user owns, then removes the Gmail connection itself."""
    user = current_user()
    if not user:
        raise PermissionError("Not signed in.")

    counts = {}
    db = SessionLocal()
    try:
        for seq in db.query(FollowUpSequence).filter(FollowUpSequence.owner_email == user):
            cancel_job(seq.job_id)
        schedules = db.query(ScheduledEmail).filter(ScheduledEmail.owner_email == user).all()
        for s in schedules:
            cancel_job(s.job_id)
            if s.attachment_dir:
                shutil.rmtree(s.attachment_dir, ignore_errors=True)

        counts["followups"] = db.query(FollowUpSequence).filter(FollowUpSequence.owner_email == user).delete()
        counts["schedules"] = len(schedules)
        db.query(ScheduledEmail).filter(ScheduledEmail.owner_email == user).delete()
        counts["emails"] = db.query(Email).filter(Email.owner_email == user).count()
        for c in db.query(EmailCampaign).filter(EmailCampaign.owner_email == user).all():
            db.delete(c)                      # cascades to its emails and events
        for e in db.query(Email).filter(Email.owner_email == user).all():
            db.delete(e)
        counts["templates"] = db.query(EmailTemplate).filter(EmailTemplate.owner_email == user).delete()
        db.query(TemplateFavorite).filter(TemplateFavorite.owner_email == user).delete()
        counts["inbox_messages"] = db.query(InboxMessage).filter(InboxMessage.owner_email == user).delete()
        db.query(SmartReachRecipient).filter(SmartReachRecipient.owner_email == user).delete()
        counts["smart_send_campaigns"] = db.query(SmartReachCampaign).filter(SmartReachCampaign.owner_email == user).delete()
        db.query(AssistantMessage).filter(AssistantMessage.owner_email == user).delete()
        counts["assistant_chats"] = db.query(AssistantConversation).filter(AssistantConversation.owner_email == user).delete()
        db.query(AssistantAction).filter(AssistantAction.owner_email == user).delete()
        db.query(AssistantDraftSet).filter(AssistantDraftSet.owner_email == user).delete()
        db.commit()
    finally:
        db.close()

    disconnect_account()                      # revokes at Google + deletes the encrypted tokens

    db = SessionLocal()
    try:                                      # finally the login itself
        account = db.query(UserAccount).filter(UserAccount.email == user).first()
        if account:
            db.query(AuthToken).filter(AuthToken.user_id == account.id).delete()
            db.delete(account)
        db.commit()
    finally:
        db.close()
    return counts
