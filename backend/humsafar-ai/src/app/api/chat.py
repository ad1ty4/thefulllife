from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from ..core.auth import User, current_user
from ..modules.conversations.store import Store

router = APIRouter(prefix="/api")


@router.get("/conversations/{conversation_id}")
def fetch_conversation(
    conversation_id: str, user: Annotated[User, Depends(current_user)]
):
    conversation = Store().get_conversation(user.sub, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="No conversation found")
    return conversation
