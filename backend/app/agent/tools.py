"""Tools Humsafar can call.

The model only chooses tool *arguments* (filters, search terms, ids). Whose data is
read always comes from the verified user passed in by the server, never from the
model, so a prompt can't make Humsafar read another person's conversations.

Each tool returns:
    result  - JSON sent back to the model
    ui      - optional event the browser renders (e.g. a clickable list), or None
    ok      - False marks the tool result as an error for the model
"""
from ..store import Store, is_conversation_id

# eager_input_streaming: tool inputs stream as generated; execute() validates every argument itself.
TOOLS = [
    {
        "name": "list_conversations",
        "description": "List the person's most recent past conversations with Humsafar, newest first. "
                       "Use when they ask to see, show or browse old or previous chats. "
                       "The list is also shown to them on screen as clickable items.",
        "eager_input_streaming": True,
        "input_schema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 20,
                                     "description": "How many to return (default 8)."}},
        },
    },
    {
        "name": "search_conversations",
        "description": "Find past conversations about a topic by keyword, e.g. 'meditation', 'job switch', "
                       "'my father'. Use when they ask about a specific earlier discussion. "
                       "Matching conversations are shown to them on screen.",
        "eager_input_streaming": True,
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "A few keywords."}},
            "required": ["query"],
        },
    },
    {
        "name": "get_conversation",
        "description": "Read the messages of one past conversation (by id from list or search results), "
                       "to recall what was said before.",
        "eager_input_streaming": True,
        "input_schema": {
            "type": "object",
            "properties": {"conversation_id": {"type": "string"}},
            "required": ["conversation_id"],
        },
    },
]

STATUS = {
    "list_conversations": "Looking through your conversations…",
    "search_conversations": "Searching your past conversations…",
    "get_conversation": "Reading that conversation…",
}


def _list_ui(conversations: list[dict], heading: str) -> dict:
    return {"type": "ui", "component": "conversation_list",
            "data": {"heading": heading, "conversations": conversations}}


def execute(name: str, args: dict, sub: str, store: Store, current_id: str) -> tuple[dict, dict | None, bool]:
    args = args if isinstance(args, dict) else {}

    if name == "list_conversations":
        try:
            limit = max(1, min(20, int(args.get("limit") or 8)))
        except (TypeError, ValueError):
            limit = 8
        convs = [c for c in store.list_conversations(sub, limit=limit + 1) if c["id"] != current_id][:limit]
        result = {
            "conversations": [{"id": c["id"], "title": c["title"], "updated_at": c["updated_at"]} for c in convs],
            "note": "These are shown to the person as a clickable list." if convs else "No past conversations yet.",
        }
        return result, (_list_ui(convs, "Your recent conversations") if convs else None), True

    if name == "search_conversations":
        query = str(args.get("query") or "").strip()[:200]
        if not query:
            return {"error": "query is required"}, None, False
        found = [c for c in store.search(sub, query, limit=6) if c["id"] != current_id][:5]
        result = {
            "query": query,
            "matches": [{"id": c["id"], "title": c["title"], "updated_at": c["updated_at"], "snippet": c["snippet"]}
                        for c in found],
            "note": "Matches are shown to the person as a clickable list." if found else "Nothing matched.",
        }
        return result, (_list_ui(found, f"Conversations about “{query}”") if found else None), True

    if name == "get_conversation":
        cid = str(args.get("conversation_id") or "")
        meta = store.get_conversation_meta(sub, cid) if is_conversation_id(cid) else None
        if not meta:
            return {"error": "No conversation with that id."}, None, False
        msgs = store.messages(sub, cid)[-30:]
        return {
            "id": cid, "title": meta["title"], "updated_at": meta["updated_at"],
            "messages": [{"role": m["role"], "content": m["content"][:1500]} for m in msgs],
        }, None, True

    return {"error": f"Unknown tool {name}"}, None, False
