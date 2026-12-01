"""The Humsafar agent loop: Claude via the Anthropic API (streaming Messages API) + tools.

run() is a generator of events that main.py streams to the browser as
server-sent events:

    {"type": "conversation", "id": ..., "new": bool}   which conversation this is
    {"type": "status", "text": ...}                    what Humsafar is doing
    {"type": "ui", "component": ..., "data": ...}      something to render
    {"type": "text", "delta": ...}                     reply text, in pieces
    {"type": "error", "message": ...}                  something went wrong
    {"type": "done", "conversation_id": ..., "title": ...}
"""
import json
import logging
import os
from collections.abc import Iterator
from functools import lru_cache

import anthropic
import boto3

from .. import config
from ..auth import User
from ..store import DEFAULT_TITLE, Store
from . import tools
from .prompt import PERSONA, session_context

log = logging.getLogger("humsafar")

FALLBACK_BETA = "server-side-fallback-2026-07-01"
DECLINED = "That’s something I can’t help with here. Is there another way I can be with you on this?"


def _aws_identity_token() -> str:
    """A short-lived JWT from AWS STS naming this Lambda's IAM role, addressed to Anthropic.

    Called by the SDK each time it needs a new Anthropic access token.
    """
    return boto3.client("sts", region_name=config.AWS_REGION).get_web_identity_token(
        Audience=[config.ANTHROPIC_AUDIENCE],
        SigningAlgorithm="RS256",
        DurationSeconds=900,
    )["WebIdentityToken"]


@lru_cache
def claude() -> anthropic.Anthropic:
    """Anthropic client.

    - Lambda: Workload Identity Federation. The Lambda's IAM role is exchanged for
      short-lived Anthropic tokens, so there is no API key anywhere.
    - Local dev: ANTHROPIC_API_KEY, or an `ant auth login` profile, via the SDK's defaults.
    """
    kwargs = {"timeout": 300.0, "max_retries": 2}
    if config.ANTHROPIC_FEDERATION_RULE_ID and not os.environ.get("ANTHROPIC_API_KEY"):
        credentials = anthropic.WorkloadIdentityCredentials(
            identity_token_provider=_aws_identity_token,
            federation_rule_id=config.ANTHROPIC_FEDERATION_RULE_ID,
            organization_id=config.ANTHROPIC_ORGANIZATION_ID,
            service_account_id=config.ANTHROPIC_SERVICE_ACCOUNT_ID or None,
            workspace_id=config.ANTHROPIC_WORKSPACE_ID or None,
        )
        return anthropic.Anthropic(credentials=credentials, **kwargs)
    return anthropic.Anthropic(**kwargs)


def _to_model_messages(history: list[dict], new_message: str) -> list[dict]:
    """Stored messages -> API messages: start with a user turn, alternate roles."""
    turns: list[dict] = []
    for m in history + [{"role": "user", "content": new_message}]:
        text = (m["content"] or "").strip()
        if not text or m["role"] not in ("user", "assistant"):
            continue
        if turns and turns[-1]["role"] == m["role"]:
            turns[-1]["content"] += "\n\n" + text
        else:
            turns.append({"role": m["role"], "content": text})
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    return turns


def _echo_content(content: list) -> list:
    """Assistant content to send back on the next request.

    After a server-side fallback, blocks of the declined attempt that appear before
    the last `fallback` block must not be echoed, except text (the fallback block
    itself stays exactly where it was).
    """
    last = max((i for i, b in enumerate(content) if b.type == "fallback"), default=-1)
    return [b for i, b in enumerate(content) if i >= last or b.type in ("text", "fallback")]


def _system(name: str | None) -> list[dict]:
    # Stable persona first (cached); the per-person, per-day context after it.
    return [
        {"type": "text", "text": PERSONA, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": session_context(name)},
    ]


def _stream_round(messages: list[dict], system: list[dict]) -> Iterator[tuple[str, object]]:
    """One model call. Yields ("text", delta) / ("thinking", None) while streaming,
    then ("end", final_message)."""
    with claude().beta.messages.stream(
        model=config.CHAT_MODEL_ID,
        max_tokens=config.MAX_OUTPUT_TOKENS,
        system=system,
        tools=tools.TOOLS,
        messages=messages,
        output_config={"effort": config.CHAT_EFFORT},
        cache_control={"type": "ephemeral"},
        betas=[FALLBACK_BETA],
        fallbacks="default",   # if a safety classifier declines, Anthropic retries on a fallback model
    ) as stream:
        for event in stream:
            if event.type == "text":
                yield "text", event.text
            elif event.type == "content_block_start" and event.content_block.type == "thinking":
                yield "thinking", None
        yield "end", stream.get_final_message()


def _make_title(first_message: str, reply: str) -> str:
    fallback = " ".join(first_message.split()[:6])[:60] or DEFAULT_TITLE
    try:
        resp = claude().messages.create(
            model=config.LIGHT_MODEL_ID,
            max_tokens=64,
            thinking={"type": "disabled"},
            output_config={"effort": "low"},
            system="Write a short, warm title (2 to 6 words) for this conversation. "
                   "Reply with the title only, no quotes or punctuation at the end.",
            messages=[{"role": "user", "content": f"Person: {first_message[:1000]}\n\nHumsafar: {reply[:1000]}"}],
        )
        if resp.stop_reason == "refusal":
            return fallback
        text = next((b.text for b in resp.content if b.type == "text"), "")
        return text.strip().strip('"“”.').strip()[:60] or fallback
    except anthropic.APIError:
        log.exception("title generation failed")
        return fallback


def run(user: User, conversation_id: str | None, message: str, name: str | None,
        store: Store | None = None) -> Iterator[dict]:
    store = store or Store()

    is_new = conversation_id is None
    if is_new:
        conversation_id = store.create_conversation(user.sub)["id"]
        history: list[dict] = []
    else:
        history = store.recent_messages(user.sub, conversation_id, config.HISTORY_MESSAGES)
    # Title after the first successful reply (retried on later turns if that one failed).
    needs_title = not any(m["role"] == "assistant" for m in history)
    yield {"type": "conversation", "id": conversation_id, "new": is_new}

    store.add_message(user.sub, conversation_id, "user", message)
    messages = _to_model_messages(history, message)
    system = _system(name)

    reply_parts: list[str] = []
    try:
        for round_no in range(config.MAX_TOOL_ROUNDS + 1):
            round_start = len(reply_parts)
            round_text, thinking_shown, final = False, False, None
            for kind, value in _stream_round(messages, system):
                if kind == "text":
                    if not round_text and reply_parts:
                        yield {"type": "text", "delta": "\n\n"}   # separate from an earlier round's text
                    round_text = True
                    reply_parts.append(value)
                    yield {"type": "text", "delta": value}
                elif kind == "thinking" and not thinking_shown and not reply_parts:
                    thinking_shown = True
                    yield {"type": "status", "text": "Reflecting…"}
                elif kind == "end":
                    final = value

            if final.stop_reason == "refusal":
                # The whole fallback chain declined. Keep earlier rounds' text; drop this
                # round's partial (already shown, but not saved as Humsafar's words).
                log.info("refusal for %s: %s", conversation_id, getattr(final, "stop_details", None))
                separator = "\n\n" if round_start else ""
                reply_parts = reply_parts[:round_start] + [separator + DECLINED]
                yield {"type": "text", "delta": ("\n\n" if round_text or round_start else "") + DECLINED}
                break

            uses = [b for b in final.content if b.type == "tool_use"]
            if not uses:
                break
            if final.stop_reason == "max_tokens" or round_no == config.MAX_TOOL_ROUNDS:
                log.warning("stopping tool loop for %s (stop=%s)", conversation_id, final.stop_reason)
                break

            messages.append({"role": "assistant", "content": _echo_content(final.content)})
            results = []
            for use in uses:
                yield {"type": "status", "text": tools.STATUS.get(use.name, "Working on it…")}
                result, ui, ok = tools.execute(use.name, use.input, user.sub, store, conversation_id)
                if ui:
                    yield ui
                results.append({"type": "tool_result", "tool_use_id": use.id,
                                "content": json.dumps(result, ensure_ascii=False), "is_error": not ok})
            messages.append({"role": "user", "content": results})

    except (anthropic.APIError, ValueError):
        # APIError: HTTP/connection failures. ValueError: tool input the SDK couldn't parse.
        log.exception("model call failed for %s", conversation_id)
        yield {"type": "error", "message": "Humsafar couldn’t respond just now. Please try again."}

    reply = "".join(reply_parts).strip()
    title = None
    if reply:
        store.add_message(user.sub, conversation_id, "assistant", reply)
        if needs_title:
            title = _make_title(message, reply)
            store.set_title(user.sub, conversation_id, title)

    yield {"type": "done", "conversation_id": conversation_id, "title": title}
