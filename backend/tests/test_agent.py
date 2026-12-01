import anthropic
import httpx2

from app.agent import humsafar, tools
from app.auth import User
from tests.conftest import FakeClaude, block, text_turn, tool_turn, turn

ALICE = User("alice")


def run(store, fake, monkeypatch, message, conversation_id=None):
    monkeypatch.setattr(humsafar, "claude", lambda: fake)
    return list(humsafar.run(ALICE, conversation_id, message, "Alice", store))


def test_plain_reply_is_streamed_saved_and_titled(store, monkeypatch):
    fake = FakeClaude([text_turn("Meaning often ", "hides in small things.")])
    events = run(store, fake, monkeypatch, "What makes work meaningful?")

    assert events[0]["type"] == "conversation" and events[0]["new"] is True
    cid = events[0]["id"]
    assert "".join(e["delta"] for e in events if e["type"] == "text") == "Meaning often hides in small things."
    assert events[-1] == {"type": "done", "conversation_id": cid, "title": "Finding meaning at work"}

    saved = store.messages("alice", cid)
    assert [(m["role"], m["content"]) for m in saved] == [
        ("user", "What makes work meaningful?"), ("assistant", "Meaning often hides in small things.")]

    req = fake.calls[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["fallbacks"] == "default" and humsafar.FALLBACK_BETA in req["betas"]
    assert "temperature" not in req
    assert "Alice" in req["system"][1]["text"] and "cache_control" in req["system"][0]


def test_tool_call_shows_list_then_answers(store, monkeypatch):
    old = store.create_conversation("alice", title="Job switch")
    store.add_message("alice", old["id"], "user", "Should I switch jobs?")

    fake = FakeClaude([
        tool_turn("list_conversations", {"limit": 5}, lead_text="Let me look."),
        text_turn("Here are your recent chats."),
    ])
    events = run(store, fake, monkeypatch, "show my old conversations")
    kinds = [e["type"] for e in events]

    assert kinds.index("status") < kinds.index("ui") < len(kinds) - 1
    ui = next(e for e in events if e["type"] == "ui")
    assert ui["component"] == "conversation_list"
    assert [c["id"] for c in ui["data"]["conversations"]] == [old["id"]]   # current chat excluded

    # Second request echoes the assistant turn (thinking included) and answers the tool call
    second = fake.calls[1]["messages"]
    assert [b.type for b in second[-2]["content"]] == ["thinking", "text", "tool_use"]
    result = second[-1]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "t1" and result["is_error"] is False

    reply = "".join(e["delta"] for e in events if e["type"] == "text")
    assert reply == "Let me look.\n\nHere are your recent chats."


def test_refusal_is_answered_gently_and_tools_not_run(store, monkeypatch):
    fake = FakeClaude([turn(block("tool_use", id="t1", name="list_conversations", input={}), stop="refusal")])
    events = run(store, fake, monkeypatch, "something declined")
    assert not any(e["type"] in ("ui", "status") for e in events)
    assert "".join(e["delta"] for e in events if e["type"] == "text") == humsafar.DECLINED
    assert len(fake.calls) == 1


def test_echo_drops_declined_attempt_blocks_before_fallback():
    content = [block("thinking", thinking=""), block("text", text="partial"), block("tool_use", id="x"),
               block("fallback"), block("thinking", thinking=""), block("tool_use", id="y")]
    assert [b.type for b in humsafar._echo_content(content)] == ["text", "fallback", "thinking", "tool_use"]


def test_tools_cannot_read_other_users(store):
    bobs = store.create_conversation("bob", title="Bob private")
    result, ui, ok = tools.execute("get_conversation", {"conversation_id": bobs["id"]}, "alice", store, "cX")
    assert not ok and ui is None and "error" in result


def test_continues_existing_conversation_with_history(store, monkeypatch):
    conv = store.create_conversation("alice")
    store.add_message("alice", conv["id"], "user", "I feel stuck")
    store.add_message("alice", conv["id"], "assistant", "Tell me more")

    fake = FakeClaude([text_turn("I hear you.")])
    events = run(store, fake, monkeypatch, "It's my career", conversation_id=conv["id"])

    sent = fake.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert events[0]["new"] is False and events[-1]["title"] is None


def test_api_error_is_reported(store, monkeypatch):
    class Broken(FakeClaude):
        def _stream(self, **kwargs):
            raise anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com"))

    fake = Broken([])
    fake.beta.messages.stream = fake._stream
    events = run(store, fake, monkeypatch, "hello")
    assert any(e["type"] == "error" for e in events)
    assert events[-1]["type"] == "done"


def test_refusal_after_tool_round_keeps_earlier_text(store, monkeypatch):
    fake = FakeClaude([
        tool_turn("list_conversations", {}, lead_text="Let me look."),
        turn(block("text", text="partial answer"), stop="refusal"),
    ])
    events = run(store, fake, monkeypatch, "show my chats")
    cid = events[0]["id"]
    saved = store.messages("alice", cid)[-1]
    assert saved["role"] == "assistant"
    assert saved["content"] == "Let me look.\n\n" + humsafar.DECLINED   # partial of the refused round not saved


def test_title_retried_when_first_reply_failed(store, monkeypatch):
    conv = store.create_conversation("alice")
    store.add_message("alice", conv["id"], "user", "first try that failed")   # no assistant reply saved

    fake = FakeClaude([text_turn("Here now.")], title="A second chance")
    events = run(store, fake, monkeypatch, "trying again", conversation_id=conv["id"])
    assert events[-1]["title"] == "A second chance"
    assert store.get_conversation_meta("alice", conv["id"])["title"] == "A second chance"
