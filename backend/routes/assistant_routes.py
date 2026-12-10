"""AI Copilot API. Every route needs the signed-in user (the global session middleware); all rows are scoped to them."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.assistant import service, tools
from backend.database import get_db
from backend.models import AssistantAction, AssistantConversation
from backend.tenancy import scoped
from backend.user_context import current_user

router = APIRouter(prefix="/api/assistant", tags=["AI Copilot"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: Optional[int] = None
    tz: str = Field("UTC", max_length=64)
    voice: bool = False
    page: str = Field("", max_length=40)
    request_id: Optional[str] = Field(None, max_length=64)


class ConfirmRequest(BaseModel):
    tz: str = Field("UTC", max_length=64)


@router.post("/chat")
def chat(body: ChatRequest, db: Session = Depends(get_db)):
    if not body.message.strip():
        raise HTTPException(status_code=422, detail="Say or type something first.")
    conv = None
    if body.conversation_id is not None:
        conv = service.get_conversation(db, body.conversation_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found.")
    try:
        service.check_rate(current_user())
    except service.RateLimited:
        raise HTTPException(status_code=429, detail="You're going a bit fast. Wait a few seconds and try again.")
    return {"success": True, **service.chat(db, conv, body.message, body.tz, body.voice, body.page)}


@router.get("/conversations")
def list_conversations(db: Session = Depends(get_db)):
    rows = scoped(db, AssistantConversation).order_by(AssistantConversation.updated_at.desc()).limit(50).all()
    return {"success": True, "conversations": [{"id": c.id, "title": c.title, "updated_at": c.updated_at.isoformat() + "Z"} for c in rows]}


@router.get("/conversations/{cid}")
def get_conversation(cid: int, db: Session = Depends(get_db)):
    c = service.get_conversation(db, cid)
    if not c:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"success": True, "conversation": {"id": c.id, "title": c.title}, "messages": [service.msg_json(m, db) for m in c.messages]}


@router.delete("/conversations/{cid}")
def delete_conversation(cid: int, db: Session = Depends(get_db)):
    c = service.get_conversation(db, cid)
    if not c:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    scoped(db, AssistantAction).filter(AssistantAction.conversation_id == cid, AssistantAction.status == "pending").update(
        {"status": "cancelled"}, synchronize_session=False)
    db.delete(c)
    db.commit()
    return {"success": True}


@router.post("/actions/{action_id}/confirm")
def confirm(action_id: str, body: ConfirmRequest = ConfirmRequest(), db: Session = Depends(get_db)):
    act = scoped(db, AssistantAction).filter(AssistantAction.id == action_id).first()
    if not act:
        raise HTTPException(status_code=404, detail="Action not found.")
    conv_id = act.conversation_id
    result = service.confirm_action(db, action_id, body.tz)
    message = service.record_action_result(db, conv_id, result) if result.get("ran") else None
    return {"success": True, "status": result["status"], "ok": result["ok"], "text": result["message"],
            "conversation_id": conv_id, "message": message}


@router.post("/actions/{action_id}/cancel")
def cancel(action_id: str, db: Session = Depends(get_db)):
    act = scoped(db, AssistantAction).filter(AssistantAction.id == action_id).first()
    if not act:
        raise HTTPException(status_code=404, detail="Action not found.")
    result = service.cancel_action(db, action_id)
    return {"success": True, "status": result["status"], "ok": result["ok"], "text": result["message"]}


_warm = {"at": 0.0, "busy": False}


@router.post("/warmup")
def warmup():
    """An idle model connection goes cold (the first call after a pause took 10 s+). The client pings this when the Copilot is opened and
    every couple of minutes while it is in use; a tiny model call is made only if the last one was more than 100 s ago."""
    now = _time.time()
    if now - _warm["at"] > 100 and not _warm["busy"]:
        _warm["busy"] = True

        def go():
            try:
                from backend.assistant import planner
                planner._invoke('Reply with exactly {"say": "ok", "calls": []}')
                _warm["at"] = _time.time()
            except Exception:
                pass
            finally:
                _warm["busy"] = False
        _threading.Thread(target=go, daemon=True).start()
    return {"success": True}


@router.get("/capabilities")
def capabilities():
    return {"success": True, "tools": tools.capability_list(), "screens": tools.SCREENS}


# ------------------------------------------------------------------ streaming (Voice Agent)
import json as _json
import threading as _threading
import time as _time
from collections import OrderedDict as _OD
from fastapi.responses import StreamingResponse

_SEEN: "_OD[str, float]" = _OD()      # (user, request_id) -> time; a retried/duplicated request must not run twice
_SEEN_LOCK = _threading.Lock()


def _first_time(user: str, rid: Optional[str]) -> bool:
    if not rid:
        return True
    key = f"{user}:{rid}"
    now = _time.time()
    with _SEEN_LOCK:
        while _SEEN and next(iter(_SEEN.values())) < now - 600:
            _SEEN.popitem(last=False)
        if key in _SEEN:
            return False
        _SEEN[key] = now
        return True


@router.post("/chat/stream")
def chat_stream(body: ChatRequest):
    """Same as /chat but newline-delimited JSON events: status, delta (text as it is written), final, error."""
    from backend.database import SessionLocal
    from backend.user_context import as_user
    user = current_user()
    if not body.message.strip():
        raise HTTPException(status_code=422, detail="Say or type something first.")
    if not _first_time(user, body.request_id):
        raise HTTPException(status_code=409, detail="Duplicate request.")
    try:
        service.check_rate(user)
    except service.RateLimited:
        raise HTTPException(status_code=429, detail="You're going a bit fast. Wait a few seconds and try again.")

    import queue
    q: "queue.Queue" = queue.Queue()

    def work():
        db = SessionLocal()
        try:
            with as_user(user):
                conv = service.get_conversation(db, body.conversation_id) if body.conversation_id is not None else None
                if body.conversation_id is not None and not conv:
                    q.put(("error", {"detail": "Conversation not found."}))
                    return
                out = service.chat(db, conv, body.message, body.tz, body.voice, body.page, emit=lambda ev, d: q.put((ev, d)))
                q.put(("final", {"success": True, **out}))
        except Exception:
            q.put(("error", {"detail": "Something went wrong. Please try again."}))
        finally:
            db.close()
            q.put(None)

    _threading.Thread(target=work, daemon=True).start()

    def gen():
        while True:
            try:
                item = q.get(timeout=75)
            except Exception:
                yield _json.dumps({"event": "error", "data": {"detail": "Timed out."}}) + "\n"
                return
            if item is None:
                return
            yield _json.dumps({"event": item[0], "data": item[1]}, default=str) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
