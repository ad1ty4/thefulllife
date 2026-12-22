"""Tools Humsafar can call.

The model only chooses tool *arguments* (filters, search terms, ids). Whose data is
read always comes from the verified user passed in by the server, never from the
model, so a prompt can't make Humsafar read another person's conversations.

execute() returns:
    result  - JSON sent back to the model
    ui      - optional ACTIVITY_SNAPSHOT event the browser renders (e.g. a clickable list), or None
    ok      - False marks the tool result as an error for the model
"""

from collections.abc import AsyncIterator

from app.modules.agent import events
from app.modules.agent.core import RunContext, Tool, ToolOutcome
from app.modules.conversations.store import Store, is_conversation_id
from app.modules.models import ToolCall, ToolSpec

# Provider-neutral tool specs; adapters add their own options. execute() validates every argument itself.
_TOOL_DEFS = [
    {
        "name": "list_conversations",
        "description": "List the person's most recent past conversations with Humsafar, newest first. "
        "Use when they ask to see, show or browse old or previous chats. "
        "The list is also shown to them on screen as clickable items.",
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": "How many to return (default 8).",
                }
            },
        },
    },
    {
        "name": "search_conversations",
        "description": "Find past conversations about a topic by keyword, e.g. 'meditation', 'job switch', "
        "'my father'. Use when they ask about a specific earlier discussion. "
        "Matching conversations are shown to them on screen.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A few keywords."}
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_conversation",
        "description": "Read the messages of one past conversation (by id from list or search results), "
        "to recall what was said before.",
        "input_schema": {
            "type": "object",
            "properties": {"conversation_id": {"type": "string"}},
            "required": ["conversation_id"],
        },
    },
]


class ConversationTool(Tool):
    """One of the tools below, in the framework's Tool interface. The user always comes from the
    run context (the verified caller), never from the model."""

    def __init__(self, spec: ToolSpec):
        self.spec = spec

    async def run(
        self, call: ToolCall, ctx: RunContext
    ) -> AsyncIterator[dict | ToolOutcome]:
        result, ui, ok = await execute(
            call.name, call.input, ctx.user.sub, ctx.store, ctx.thread_id
        )
        if ui:
            yield ui
        yield ToolOutcome(result, ok)


TOOLS: list[Tool] = [
    ConversationTool(ToolSpec(t["name"], t["description"], t["input_schema"]))
    for t in _TOOL_DEFS
]


def _list_ui(conversations: list[dict], heading: str) -> dict:
    # Status labels ("Searching your past conversations…") are owned by the UI, keyed by tool name.
    return events.activity_snapshot(
        events.new_id("m"),
        "conversation_list",
        {"heading": heading, "conversations": conversations},
    )


async def execute(
    name: str, args: dict, sub: str, store: Store, current_id: str
) -> tuple[dict, dict | None, bool]:
    args = args if isinstance(args, dict) else {}

    if name == "list_conversations":
        try:
            limit = max(1, min(20, int(args.get("limit") or 8)))
        except (TypeError, ValueError):
            limit = 8
        convs = [
            c
            for c in await store.list_conversations(sub, limit=limit + 1)
            if c["id"] != current_id
        ][:limit]
        result = {
            "conversations": [
                {"id": c["id"], "title": c["title"], "updated_at": c["updated_at"]}
                for c in convs
            ],
            "note": "These are shown to the person as a clickable list."
            if convs
            else "No past conversations yet.",
        }
        return (
            result,
            (_list_ui(convs, "Your recent conversations") if convs else None),
            True,
        )

    if name == "search_conversations":
        query = str(args.get("query") or "").strip()[:200]
        if not query:
            return {"error": "query is required"}, None, False
        found = [
            c for c in await store.search(sub, query, limit=6) if c["id"] != current_id
        ][:5]
        result = {
            "query": query,
            "matches": [
                {
                    "id": c["id"],
                    "title": c["title"],
                    "updated_at": c["updated_at"],
                    "snippet": c["snippet"],
                }
                for c in found
            ],
            "note": "Matches are shown to the person as a clickable list."
            if found
            else "Nothing matched.",
        }
        return (
            result,
            (_list_ui(found, f"Conversations about “{query}”") if found else None),
            True,
        )

    if name == "get_conversation":
        cid = str(args.get("conversation_id") or "")
        meta = (
            await store.get_conversation_meta(sub, cid)
            if is_conversation_id(cid)
            else None
        )
        if not meta:
            return {"error": "No conversation with that id."}, None, False
        msgs = (await store.messages(sub, cid))[-30:]
        return (
            {
                "id": cid,
                "title": meta["title"],
                "updated_at": meta["updated_at"],
                "messages": [
                    {"role": m["role"], "content": m["content"][:1500]} for m in msgs
                ],
            },
            None,
            True,
        )

    return {"error": f"Unknown tool {name}"}, None, False
