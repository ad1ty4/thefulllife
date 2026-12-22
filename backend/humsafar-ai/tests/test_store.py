import pytest
from app.modules.conversations.store import is_conversation_id

pytestmark = pytest.mark.anyio


async def test_conversation_lifecycle(store):
    conv = await store.create_conversation("alice")
    assert is_conversation_id(conv["id"])
    await store.add_message("alice", conv["id"], "user", "Hello")
    await store.add_message("alice", conv["id"], "assistant", "Hi there")
    await store.set_title("alice", conv["id"], "First chat")

    meta = await store.get_conversation_meta("alice", conv["id"])
    assert meta["title"] == "First chat"
    assert meta["message_count"] == 2
    assert [m["role"] for m in await store.messages("alice", conv["id"])] == [
        "user",
        "assistant",
    ]
    assert [
        m["content"] for m in await store.recent_messages("alice", conv["id"], 1)
    ] == ["Hi there"]


async def test_list_is_newest_first(store):
    a = await store.create_conversation("alice")
    b = await store.create_conversation("alice")
    await store.add_message(
        "alice", a["id"], "user", "bump a"
    )  # a becomes most recently updated
    assert [c["id"] for c in await store.list_conversations("alice")] == [
        a["id"],
        b["id"],
    ]


async def test_users_are_isolated(store):
    conv = await store.create_conversation("alice")
    await store.add_message("alice", conv["id"], "user", "secret about meditation")
    assert await store.list_conversations("bob") == []
    assert await store.get_conversation_meta("bob", conv["id"]) is None
    assert await store.messages("bob", conv["id"]) == []
    assert await store.search("bob", "meditation") == []


async def test_search_finds_messages_and_titles(store):
    a = await store.create_conversation("alice", title="Morning routine")
    b = await store.create_conversation("alice")
    await store.add_message(
        "alice", b["id"], "user", "I want to try meditation before work"
    )
    await store.create_conversation("alice", title="Unrelated")

    hits = await store.search("alice", "meditation")
    assert [h["id"] for h in hits] == [b["id"]]
    assert "meditation" in hits[0]["snippet"]
    assert [h["id"] for h in await store.search("alice", "morning")] == [a["id"]]


async def test_rejects_malformed_ids(store):
    assert await store.get_conversation_meta("alice", "../../etc") is None
    assert await store.messages("alice", "CONV#x") == []
