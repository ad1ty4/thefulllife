"""Chat and conversation routes.

POST /api/chat                   talk to Humsafar (streams AG-UI events as SSE, contract v1)
GET  /api/conversations          the person's conversations, newest first
GET  /api/conversations/{id}     one conversation with its messages
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.modules.agent import events
from app.modules.agent.core import run_turn
from app.modules.agent.humsafar import HumsafarAgent

from ..core.auth import CurrentUser
from ..modules.conversations.store import Store, is_conversation_id

router = APIRouter(prefix="/api")


def get_store() -> Store:
    return Store()


StoreDep = Annotated[Store, Depends(get_store)]


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=40)
    name: str | None = Field(
        default=None, max_length=80
    )  # display name, only used for tone


def _display_name(raw: str | None) -> str | None:
    # It goes into the system prompt: one line, printable characters only.
    return (
        " ".join(
            "".join(ch if ch.isprintable() else " " for ch in (raw or "")).split()
        )[:80]
        or None
    )


@router.post("/chat")
async def chat(request: ChatRequest, user: CurrentUser, store: StoreDep):
    message = request.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="Message is empty")
    cid = request.conversation_id
    if cid is not None and (
        not is_conversation_id(cid)
        or not await store.get_conversation_meta(user.sub, cid)
    ):
        raise HTTPException(status_code=404, detail="Conversation not found")

    stream = run_turn(
        HumsafarAgent(), user, cid, message, _display_name(request.name), store
    )  # top-level agent
    return StreamingResponse(
        content=events.to_sse(stream),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            events.CONTRACT_HEADER: events.CONTRACT_VERSION,
        },
    )


@router.get("/conversations")
async def list_conversations(
    user: CurrentUser, store: StoreDep, limit: Annotated[int, Query(ge=1, le=100)] = 30
):
    return {"conversations": await store.list_conversations(user.sub, limit=limit)}


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, user: CurrentUser, store: StoreDep):
    meta = await store.get_conversation_meta(user.sub, conversation_id)
    if not meta:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {**meta, "messages": await store.messages(user.sub, conversation_id)}
