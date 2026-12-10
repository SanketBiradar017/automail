from sqlalchemy import Column, Integer, String, Text, DateTime, Boolean, ForeignKey, UniqueConstraint
from sqlalchemy.orm import relationship
from datetime import datetime
from backend.database import Base
from backend.user_context import current_user


class EmailCampaign(Base):
    __tablename__ = "email_campaigns"

    id = Column(Integer, primary_key=True, index=True)
    # Tenant that owns this row; filled from the signed-in user (or the job's
    # as_user context) at insert time. See backend/tenancy.py.
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)
    name = Column(String(255), nullable=False)
    subject = Column(String(500), nullable=False)
    body_template = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    is_active = Column(Boolean, default=True)

    emails = relationship("Email", back_populates="campaign", cascade="all, delete-orphan")


class Email(Base):
    __tablename__ = "emails"

    id = Column(Integer, primary_key=True, index=True)
    campaign_id = Column(Integer, ForeignKey("email_campaigns.id"), nullable=False)
    recipient_email = Column(String(255), nullable=False)
    recipient_name = Column(String(255), nullable=False)
    cc = Column(String(1000), nullable=True)
    bcc = Column(String(1000), nullable=True)
    attachment_names = Column(Text, nullable=True)  # JSON list of filenames
    subject = Column(String(500), nullable=False)
    body = Column(Text, nullable=False)
    gmail_message_id = Column(String(255), nullable=True)
    status = Column(String(50), default="pending")  # pending, sent, failed
    sent_at = Column(DateTime, nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    # Analytics tracking (filled by backend/analytics_service.py)
    thread_id = Column(String(255), nullable=True)
    replied_at = Column(DateTime, nullable=True)       # first inbound human reply, UTC
    bounced_at = Column(DateTime, nullable=True)       # delivery-failure notice, UTC
    bounce_reason = Column(Text, nullable=True)
    tracked_at = Column(DateTime, nullable=True)       # last time Gmail was checked

    # Status tracking (backend/email_status.py). A column is only ever set when
    # there is evidence for it; *_source records what that evidence was.
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)  # AutoMail account that owns it
    sender_email = Column(String(255), nullable=True, index=True)   # Gmail address it was sent from
    delivered_at = Column(DateTime, nullable=True)
    delivered_source = Column(String(30), nullable=True)   # dsn | reply | auto_reply | read_receipt | open_pixel
    opened_at = Column(DateTime, nullable=True)
    opened_source = Column(String(30), nullable=True)      # read_receipt | open_pixel
    replied_source = Column(String(30), nullable=True)     # thread_sync
    replied_message_id = Column(String(255), nullable=True)  # Gmail id of the first human reply
    open_tracking = Column(Boolean, default=False)         # sender opted in for this email
    track_token = Column(String(64), nullable=True, index=True)
    status_updated_at = Column(DateTime, nullable=True)

    campaign = relationship("EmailCampaign", back_populates="emails")
    events = relationship("EmailEvent", back_populates="email", cascade="all, delete-orphan")


class EmailEvent(Base):
    """Append-only log of status evidence. (email_id, event_type, external_id)
    is unique, so re-syncing or retrying can never double count an event."""
    __tablename__ = "email_events"
    __table_args__ = (UniqueConstraint("email_id", "event_type", "external_id", name="uq_email_event"),)

    id = Column(Integer, primary_key=True, index=True)
    email_id = Column(Integer, ForeignKey("emails.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type = Column(String(20), nullable=False, index=True)   # sent failed delivered opened replied bounced
    source = Column(String(30), nullable=False)                   # evidence source
    external_id = Column(String(255), nullable=False, default="")  # gmail message id / token hit, for dedupe
    occurred_at = Column(DateTime, nullable=False, index=True)    # naive UTC
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    email = relationship("Email", back_populates="events")


class ScheduledEmail(Base):
    __tablename__ = "scheduled_emails"

    id = Column(Integer, primary_key=True, index=True)
    # Tenant that owns this row; filled from the signed-in user (or the job's
    # as_user context) at insert time. See backend/tenancy.py.
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)

    recipient_email = Column(String(255), nullable=False)
    recipient_name = Column(String(255), nullable=True)
    cc = Column(String(1000), nullable=True)
    bcc = Column(String(1000), nullable=True)
    subject = Column(String(500), nullable=False)
    body = Column(Text, nullable=False)

    attachment_names = Column(Text, nullable=True)   # JSON list of filenames
    attachment_dir = Column(String(500), nullable=True)  # disk path holding attachment files

    timezone = Column(String(100), nullable=False, default="UTC")
    scheduled_at_utc = Column(DateTime, nullable=True)  # next fire time, UTC. Null while draft.

    recurrence_type = Column(String(20), nullable=False, default="none")  # none, daily, weekly, monthly, custom
    recurrence_interval_days = Column(Integer, nullable=True)  # used when recurrence_type == custom
    recurrence_end_at = Column(DateTime, nullable=True)  # UTC, optional
    is_recurring = Column(Boolean, default=False)

    # draft, scheduled, pending, processing, sent, failed, cancelled
    status = Column(String(20), nullable=False, default="draft")

    job_id = Column(String(100), nullable=True)  # APScheduler job id
    send_count = Column(Integer, default=0)
    last_sent_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)
    gmail_message_id = Column(String(255), nullable=True)

    # Follow-up automation, requested at schedule-creation time but only
    # acted on once this scheduled email actually sends (see
    # backend/scheduler.py: execute_scheduled_email -> creates a
    # FollowUpSequence at that point, using the real send's thread/message id).
    enable_followup = Column(Boolean, default=False)
    followup_max = Column(Integer, nullable=True)
    followup_wait_hours = Column(Integer, nullable=True)
    followup_interval_hours = Column(Integer, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class FollowUpSequence(Base):
    __tablename__ = "followup_sequences"

    id = Column(Integer, primary_key=True, index=True)
    # Tenant that owns this row; filled from the signed-in user (or the job's
    # as_user context) at insert time. See backend/tenancy.py.
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)

    # Where this sequence came from - informational only, no FK/cascade since
    # the source email/schedule row can outlive or be deleted independently
    # of the follow-up automation tracking it.
    source_type = Column(String(20), nullable=False, default="send")  # send, scheduled
    source_email_id = Column(Integer, nullable=True)
    source_scheduled_email_id = Column(Integer, nullable=True)

    recipient_email = Column(String(255), nullable=False)
    recipient_name = Column(String(255), nullable=True)
    original_subject = Column(String(500), nullable=False)
    original_body = Column(Text, nullable=False)

    thread_id = Column(String(255), nullable=False)
    original_message_id_header = Column(String(500), nullable=True)  # RFC822 Message-ID, for In-Reply-To/References
    original_sent_at = Column(DateTime, nullable=False)

    wait_hours = Column(Integer, nullable=False, default=48)
    max_follow_ups = Column(Integer, nullable=False, default=2)
    interval_hours = Column(Integer, nullable=False, default=72)

    follow_ups_sent = Column(Integer, default=0)
    previous_followup_bodies = Column(Text, nullable=True)  # JSON list, most recent last

    # waiting, due, sent, replied, stopped, failed, cancelled, paused
    status = Column(String(20), nullable=False, default="waiting")

    job_id = Column(String(100), nullable=True)  # APScheduler job id for the next check/send
    next_action_at = Column(DateTime, nullable=True)  # UTC
    first_followup_at = Column(DateTime, nullable=True)  # when follow-up #1 went out, UTC
    last_checked_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class GmailAccount(Base):
    """One row per signed-in user: their connected Gmail account, keyed by
    email. Disconnecting deletes the row. Tokens are Fernet-encrypted at rest
    (see backend/token_crypto.py)."""
    __tablename__ = "gmail_accounts"

    id = Column(Integer, primary_key=True, index=True)
    # The AutoMail account this Gmail connection belongs to (one connection per
    # account) and the Gmail address itself (one account per Gmail address).
    owner_email = Column(String(255), nullable=True, unique=True, index=True)
    user_id = Column(Integer, nullable=True, index=True)   # user_accounts.id of the owner
    email = Column(String(255), nullable=False, unique=True)
    access_token_enc = Column(Text, nullable=False)
    refresh_token_enc = Column(Text, nullable=True)
    token_expiry = Column(DateTime, nullable=True)  # naive UTC
    scopes = Column(Text, nullable=True)  # space separated
    display_name = Column(String(255), nullable=True)
    picture_url = Column(Text, nullable=True)  # Google profile photo (public URL, not a secret)
    connected_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class EmailTemplate(Base):
    """A user-created template. Built-in templates live in code
    (backend/template_library.py) and are read-only. Ownership is the
    connected Gmail account's address (the app's user identity)."""
    __tablename__ = "email_templates"

    id = Column(Integer, primary_key=True, index=True)
    owner_email = Column(String(255), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    category = Column(String(50), nullable=False, default="Other")
    subject = Column(String(300), nullable=False, default="")
    body = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class TemplateFavorite(Base):
    """Per-user favourite. `ref` is "builtin:<key>" or "custom:<id>"."""
    __tablename__ = "template_favorites"

    id = Column(Integer, primary_key=True, index=True)
    owner_email = Column(String(255), nullable=False, index=True)
    ref = Column(String(100), nullable=False)


class UserAccount(Base):
    """An AutoMail customer. Authentication (this table) is separate from the
    Gmail sending authorization (GmailAccount). Created by email+password
    registration or by Google sign-in; always has a verified email before it
    can use the app."""
    __tablename__ = "user_accounts"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), nullable=False, unique=True, index=True)   # lowercase; also the data-owner key
    name = Column(String(255), nullable=True)
    password_hash = Column(String(300), nullable=True)      # null for Google-only accounts
    google_sub = Column(String(64), nullable=True, unique=True, index=True)
    picture_url = Column(Text, nullable=True)               # Google profile photo (public URL)
    email_verified_at = Column(DateTime, nullable=True)
    session_version = Column(Integer, nullable=False, default=1)   # bump = every session ends
    created_at = Column(DateTime, default=datetime.utcnow)
    last_login_at = Column(DateTime, nullable=True)


class AuthToken(Base):
    """Single-use emailed token. Only the SHA-256 of the token is stored."""
    __tablename__ = "auth_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    purpose = Column(String(20), nullable=False)             # verify | reset
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class SmartReachCampaign(Base):
    """SmartReach AI: a bulk campaign where every recipient gets an individually written subject and body.
    Sending/scheduling reuses the normal pipeline; this only holds the drafts and their review state."""
    __tablename__ = "smartreach_campaigns"

    id = Column(Integer, primary_key=True, index=True)
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)
    name = Column(String(255), nullable=False)
    objective = Column(Text, nullable=False)
    tone = Column(String(20), nullable=False, default="professional")    # professional, friendly, formal, persuasive
    length = Column(String(20), nullable=False, default="medium")        # short, medium, detailed
    instructions = Column(Text, nullable=True)
    sender_info = Column(Text, nullable=True)
    field_map = Column(Text, nullable=True)                              # JSON: how the uploaded columns were mapped
    email_campaign_id = Column(Integer, nullable=True)                   # EmailCampaign created by the immediate send
    attachments = Column(Text, nullable=True)                            # JSON [{filename, mime_type, content_base64}], optional, sent to everyone
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    recipients = relationship("SmartReachRecipient", back_populates="campaign", cascade="all, delete-orphan",
                              order_by="SmartReachRecipient.row_number")


class SmartReachRecipient(Base):
    __tablename__ = "smartreach_recipients"
    __table_args__ = (UniqueConstraint("campaign_id", "email", name="uq_smartreach_recipient"),)

    id = Column(Integer, primary_key=True, index=True)
    campaign_id = Column(Integer, ForeignKey("smartreach_campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)
    row_number = Column(Integer, nullable=False, default=0)
    email = Column(String(255), nullable=False)
    name = Column(String(255), nullable=True)
    fields = Column(Text, nullable=True)           # JSON {label: value}: company, position and custom columns

    subject = Column(String(500), nullable=True)
    body = Column(Text, nullable=True)
    gen_status = Column(String(20), nullable=False, default="pending")   # pending, generating, ready, failed
    gen_error = Column(Text, nullable=True)
    gen_attempts = Column(Integer, default=0)
    edited = Column(Boolean, default=False)

    approved = Column(Boolean, default=False)
    excluded = Column(Boolean, default=False)

    send_status = Column(String(20), nullable=False, default="none")     # none, sending, sent, scheduled, failed
    send_error = Column(Text, nullable=True)
    claimed_at = Column(DateTime, nullable=True)   # when a send/schedule run took this row (stops double sends)
    email_id = Column(Integer, nullable=True)      # emails.id once sent
    schedule_id = Column(Integer, nullable=True)   # scheduled_emails.id when scheduled

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    campaign = relationship("SmartReachCampaign", back_populates="recipients")


class InboxMessage(Base):
    """Inbox Analysis: one incoming Gmail message plus the AI's reading of it. Gmail stays the source of truth;
    the full body is always fetched live when a message is opened."""
    __tablename__ = "inbox_messages"
    __table_args__ = (UniqueConstraint("owner_email", "gmail_message_id", name="uq_inbox_message"),)

    id = Column(Integer, primary_key=True, index=True)
    owner_email = Column(String(255), nullable=False, index=True, default=current_user)
    gmail_message_id = Column(String(64), nullable=False)
    thread_id = Column(String(64), nullable=True, index=True)

    sender_name = Column(String(255), nullable=True)
    sender_email = Column(String(320), nullable=True)
    to_addrs = Column(Text, nullable=True)
    cc_addrs = Column(Text, nullable=True)
    subject = Column(String(1000), nullable=True)
    snippet = Column(Text, nullable=True)
    body_text = Column(Text, nullable=True)        # first part of the plain text: search + AI input only
    received_at = Column(DateTime, nullable=True)  # naive UTC
    is_unread = Column(Boolean, default=False)
    has_attachments = Column(Boolean, default=False)
    labels = Column(String(500), nullable=True)
    in_inbox = Column(Boolean, default=True)
    last_seen_at = Column(DateTime, nullable=True)  # last sync that still listed it in the inbox
    created_at = Column(DateTime, default=datetime.utcnow)

    # AI analysis
    analysis_status = Column(String(12), nullable=False, default="pending")   # pending, analyzing, done, failed
    analysis_attempts = Column(Integer, default=0)
    analysis_claimed_at = Column(DateTime, nullable=True)
    analysis_error = Column(Text, nullable=True)
    analyzed_at = Column(DateTime, nullable=True)
    summary = Column(Text, nullable=True)
    intent = Column(String(40), nullable=True)
    reply_required = Column(Boolean, default=False)
    action_required = Column(Boolean, default=False)
    important = Column(Boolean, default=False)
    low_priority = Column(Boolean, default=False)
    is_meeting = Column(Boolean, default=False)
    meeting_info = Column(Text, nullable=True)      # JSON {"when": ..., "where": ...}
    deadline_at = Column(DateTime, nullable=True)   # naive UTC; urgency is recomputed from this on every read
    deadline_text = Column(String(300), nullable=True)   # the phrase in the email the date came from
    deadline_kind = Column(String(20), nullable=True)    # deadline, reply_by, payment, interview, meeting, event
    deadline_all_day = Column(Boolean, default=False)
    tasks = Column(Text, nullable=True)             # JSON list
    key_points = Column(Text, nullable=True)        # JSON list


class AssistantConversation(Base):
    """AI Copilot chat. Everything the assistant does for a user is stored under their owner_email."""
    __tablename__ = "assistant_conversations"

    id = Column(Integer, primary_key=True, index=True)
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)
    title = Column(String(120), nullable=False, default="New chat")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    messages = relationship("AssistantMessage", back_populates="conversation", cascade="all, delete-orphan",
                            order_by="AssistantMessage.id")


class AssistantMessage(Base):
    __tablename__ = "assistant_messages"

    id = Column(Integer, primary_key=True, index=True)
    conversation_id = Column(Integer, ForeignKey("assistant_conversations.id"), nullable=False, index=True)
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)
    role = Column(String(12), nullable=False)             # user | assistant
    content = Column(Text, nullable=False)
    cards = Column(Text, nullable=True)                   # JSON: tables / stats / drafts / confirmations shown to the user
    ui = Column(Text, nullable=True)                      # JSON: navigate / theme actions for the browser
    refs = Column(Text, nullable=True)                    # JSON: what "the second one" refers to in this message
    action_id = Column(String(40), nullable=True)         # confirmation this message is asking for
    created_at = Column(DateTime, default=datetime.utcnow)

    conversation = relationship("AssistantConversation", back_populates="messages")


class AssistantAction(Base):
    """A consequential step (send, schedule, cancel) prepared by the assistant. Nothing happens until the user
    confirms; the status column is claimed atomically so a double click or a second tab can never run it twice."""
    __tablename__ = "assistant_actions"

    id = Column(String(40), primary_key=True)
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)
    conversation_id = Column(Integer, nullable=True, index=True)
    tool = Column(String(60), nullable=False)
    args = Column(Text, nullable=False)                   # JSON, validated when it was prepared
    summary = Column(Text, nullable=False)
    status = Column(String(12), nullable=False, default="pending")   # pending | running | done | failed | cancelled | expired
    result = Column(Text, nullable=True)                  # JSON, only ever written from what the backend really did
    created_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)


class AssistantDraftSet(Base):
    """Emails the assistant wrote but has not scheduled or sent. Referenced by id from a later confirmed action."""
    __tablename__ = "assistant_draft_sets"

    id = Column(String(40), primary_key=True)
    owner_email = Column(String(255), nullable=True, index=True, default=current_user)
    conversation_id = Column(Integer, nullable=True)
    items = Column(Text, nullable=False)                  # JSON [{email_id, to, name, subject, body}]
    status = Column(String(12), nullable=False, default="draft")     # draft | scheduled
    created_at = Column(DateTime, default=datetime.utcnow)
