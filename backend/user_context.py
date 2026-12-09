"""Who is making this request / running this job.

The current user is held in a ContextVar so the existing helpers that used to
mean "the one connected Gmail account" (get_connected_email, get_gmail_service,
...) now resolve to *the signed-in user* without changing their signatures.

* HTTP requests: set by backend.sessions.SessionMiddleware from the signed
  session cookie (Starlette copies the context into its worker threads).
* Background jobs: wrap the work in `as_user(owner_email)`.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

_current: ContextVar[Optional[str]] = ContextVar("automail_current_user", default=None)


def current_user() -> Optional[str]:
    return _current.get()


def set_current_user(email: Optional[str]):
    return _current.set(email.strip().lower() if email else None)


def reset_current_user(token) -> None:
    _current.reset(token)


@contextmanager
def as_user(email: Optional[str]):
    token = set_current_user(email)
    try:
        yield
    finally:
        reset_current_user(token)
