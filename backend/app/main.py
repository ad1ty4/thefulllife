"""Humsafar HTTP API.

    POST /chat                      talk to Humsafar (streams server-sent events)
    GET  /conversations             the person's conversations, newest first
    GET  /conversations/{id}        one conversation with its messages
    GET  /health                    readiness check (no auth)
"""
import json
import logging
from collections.abc import Iterator

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import config
from .agent import humsafar
from .auth import User, current_user
from .store import Store, is_conversation_id

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="Humsafar API", docs_url=None if config.IN_LAMBDA else "/docs", redoc_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
    max_age=600,
)


def get_store() -> Store:
    return Store()


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=40)
    name: str | None = Field(default=None, max_length=80)   # display name, only used for tone


log = logging.getLogger("humsafar.api")


def _sse(events: Iterator[dict]) -> Iterator[str]:
    """Server-sent events. Once streaming has started the status code can't change, so a
    failure (e.g. storage) is reported as error + done events instead of a cut-off stream."""
    def line(event: dict) -> str:
        return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    finished = False
    try:
        for event in events:
            finished = finished or event.get("type") == "done"
            yield line(event)
    except Exception:
        log.exception("chat stream failed")
        if not finished:
            yield line({"type": "error", "message": "Humsafar couldn’t respond just now. Please try again."})
            yield line({"type": "done", "conversation_id": None, "title": None})


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.post("/chat")
def chat(req: ChatRequest, user: User = Depends(current_user), store: Store = Depends(get_store)):
    message = req.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="Message is empty")
    if req.conversation_id is not None:
        if not is_conversation_id(req.conversation_id) or not store.get_conversation_meta(user.sub, req.conversation_id):
            raise HTTPException(status_code=404, detail="Conversation not found")

    # Display name goes into the system prompt: one line, printable characters only.
    name = " ".join("".join(ch if ch.isprintable() else " " for ch in (req.name or "")).split())[:80] or None
    events = humsafar.run(user, req.conversation_id, message, name, store)
    return StreamingResponse(
        _sse(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/conversations")
def list_conversations(limit: int = Query(30, ge=1, le=100),
                       user: User = Depends(current_user), store: Store = Depends(get_store)):
    return {"conversations": store.list_conversations(user.sub, limit=limit)}


@app.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str, user: User = Depends(current_user), store: Store = Depends(get_store)):
    meta = store.get_conversation_meta(user.sub, conversation_id)
    if not meta:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {**meta, "messages": store.messages(user.sub, conversation_id)}
