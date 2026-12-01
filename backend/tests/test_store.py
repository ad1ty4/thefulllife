from app.store import is_conversation_id


def test_conversation_lifecycle(store):
    conv = store.create_conversation("alice")
    assert is_conversation_id(conv["id"])
    store.add_message("alice", conv["id"], "user", "Hello")
    store.add_message("alice", conv["id"], "assistant", "Hi there")
    store.set_title("alice", conv["id"], "First chat")

    meta = store.get_conversation_meta("alice", conv["id"])
    assert meta["title"] == "First chat"
    assert meta["message_count"] == 2
    assert [m["role"] for m in store.messages("alice", conv["id"])] == ["user", "assistant"]
    assert [m["content"] for m in store.recent_messages("alice", conv["id"], 1)] == ["Hi there"]


def test_list_is_newest_first(store):
    a = store.create_conversation("alice")
    b = store.create_conversation("alice")
    store.add_message("alice", a["id"], "user", "bump a")   # a becomes most recently updated
    assert [c["id"] for c in store.list_conversations("alice")] == [a["id"], b["id"]]


def test_users_are_isolated(store):
    conv = store.create_conversation("alice")
    store.add_message("alice", conv["id"], "user", "secret about meditation")
    assert store.list_conversations("bob") == []
    assert store.get_conversation_meta("bob", conv["id"]) is None
    assert store.messages("bob", conv["id"]) == []
    assert store.search("bob", "meditation") == []


def test_search_finds_messages_and_titles(store):
    a = store.create_conversation("alice", title="Morning routine")
    b = store.create_conversation("alice")
    store.add_message("alice", b["id"], "user", "I want to try meditation before work")
    store.create_conversation("alice", title="Unrelated")

    hits = store.search("alice", "meditation")
    assert [h["id"] for h in hits] == [b["id"]]
    assert "meditation" in hits[0]["snippet"]
    assert [h["id"] for h in store.search("alice", "morning")] == [a["id"]]


def test_rejects_malformed_ids(store):
    assert store.get_conversation_meta("alice", "../../etc") is None
    assert store.messages("alice", "CONV#x") == []
