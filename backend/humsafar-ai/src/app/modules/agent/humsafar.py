import asyncio
import json
import uuid

MODEL = "claude-opus-5-5"


def _sse(event: dict) -> str:
    """One SSE frame, in the same shape the Anthropic Messages API streams."""
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"


async def event_generator(message: str):
    """Mock stream following the Anthropic Messages API event contract:

    message_start
      content_block_start (index 0)
        ping
        content_block_delta (text_delta) ...
      content_block_stop
    message_delta (stop_reason, final usage)
    message_stop
    """
    reply = (
        f'You said: "{message}". This is a mock Humsafar reply streamed word by word.'
    )
    words = reply.split(" ")

    yield _sse(
        {
            "type": "message_start",
            "message": {
                "id": f"msg_{uuid.uuid4().hex[:24]}",
                "type": "message",
                "role": "assistant",
                "model": MODEL,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": len(message.split()), "output_tokens": 1},
            },
        }
    )

    yield _sse(
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        }
    )

    yield _sse({"type": "ping"})

    for i, word in enumerate(words):
        yield _sse(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": word if i == 0 else " " + word},
            }
        )
        await asyncio.sleep(1)

    yield _sse({"type": "content_block_stop", "index": 0})

    yield _sse(
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": len(words)},
        }
    )

    yield _sse({"type": "message_stop"})


async def run(user: str, message: str, conversation_id: str):
    async for chunk in event_generator(message):
        yield chunk
