"""Tiny per-user cache for heavy, read-only analytics responses.

An entry is reused only while (a) no Email / EmailEvent / EmailCampaign / FollowUpSequence row has been
written by this process since it was stored and (b) it is younger than TTL seconds. (a) means a send, a
sync result or an edit shows up immediately; (b) bounds staleness of "now"-relative values (ages, overdue)
and of writes made by another process.
"""
import threading
import time
from typing import Any, Callable, Dict, Tuple

from sqlalchemy import event
from sqlalchemy.orm import Session

from backend.models import Email, EmailCampaign, EmailEvent, FollowUpSequence
from backend.user_context import current_user

TTL = 30.0
MAX_ENTRIES = 500
_WATCHED = (Email, EmailEvent, EmailCampaign, FollowUpSequence)

_lock = threading.Lock()
_epoch = 0
_store: Dict[Tuple, Tuple[float, int, Any]] = {}


def bump() -> None:
    global _epoch
    with _lock:
        _epoch += 1


def clear() -> None:
    with _lock:
        _store.clear()
    bump()


@event.listens_for(Session, "after_flush")
def _on_flush(session, _ctx):
    if any(isinstance(o, _WATCHED) for group in (session.new, session.dirty, session.deleted) for o in group):
        bump()


@event.listens_for(Session, "after_bulk_update")
@event.listens_for(Session, "after_bulk_delete")
def _on_bulk(ctx):
    if ctx.mapper and ctx.mapper.class_ in _WATCHED:
        bump()


def cached(name: str, key: tuple, compute: Callable[[], Any]) -> Any:
    k = (current_user(), name, key)
    now = time.monotonic()
    with _lock:
        hit = _store.get(k)
        epoch = _epoch
    if hit and hit[1] == epoch and now - hit[0] < TTL:
        return hit[2]
    value = compute()                      # exceptions propagate and are never cached
    with _lock:
        if len(_store) >= MAX_ENTRIES:
            _store.clear()
        _store[k] = (now, epoch, value)
    return value
