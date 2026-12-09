"""Multi-tenant data isolation helpers.

Every tenant-owned table is filtered by the signed-in user's email. A row that
belongs to someone else is indistinguishable from a row that does not exist
(callers turn an empty result into 404), so ids cannot be probed.
"""
from typing import Optional

from sqlalchemy import false

from backend.models import Email, GmailAccount
from backend.user_context import current_user


class NotSignedInError(Exception):
    """No user in context where one is required."""


def require_user() -> str:
    user = current_user()
    if not user:
        raise NotSignedInError("Not signed in.")
    return user


def owner_column(model):
    return model.owner_email


def owned(model):
    """SQL condition: row belongs to the current user. With no user in context
    it is always false, never "everything"."""
    user = current_user()
    return owner_column(model) == user if user else false()


def scoped(db, model):
    """db.query(model) restricted to the current user's rows."""
    return db.query(model).filter(owned(model))


def legacy_owner_email(db) -> Optional[str]:
    """Pre-multi-user databases belonged to a single Gmail account. That owner
    is the only connected account, or (if it was disconnected) the one
    distinct sender in the email history. With zero or several candidates
    there is no safe owner and the legacy rows stay unowned (invisible)."""
    rows = db.query(GmailAccount.email).limit(2).all()
    if len(rows) == 1:
        return rows[0][0]
    if rows:
        return None
    senders = db.query(Email.sender_email).filter(Email.sender_email.isnot(None)).distinct().limit(2).all()
    return senders[0][0] if len(senders) == 1 else None
