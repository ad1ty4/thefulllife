from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.modules.agent import humsafar

from ..core.auth import User, current_user
from ..modules.conversations.store import Store

router = APIRouter(prefix="/api")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str = Field(default=None)
    name: str = Field(default=None)


@router.get("/conversations/{conversation_id}")
def fetch_conversation(
    conversation_id: str, user: Annotated[User, Depends(current_user)]
):
    conversation = Store().get_conversation(user.sub, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="No conversation found")
    return conversation


@router.get("conversations")
def list_conversations(user: Annotated[User, Depends(current_user)]):
    conversations = Store().list_conversation(user.sub)
    if conversations is None:
        raise HTTPException(status_code=404, detail="No conversation found")
    return conversations


@router.post("/chat")
def chat(request: ChatRequest, user: Annotated[User, Depends(current_user)]):
    message = request.message.strip()
    if not request.message:
        raise HTTPException(status_code=422)
    events = humsafar.run(user, message, request.conversation_id)
    return StreamingResponse(content=events, media_type="text/event-stream")
