"""Conversation storage in a single DynamoDB table.

Every item for a user lives under pk = USER#<cognito sub>, so a query can never
return another user's data:

    sk = CONV#<conversation id>                     conversation metadata
    sk = MSG#<conversation id>#<iso time>#<nonce>    one message

boto3 is synchronous, so each public method is async and runs its boto3 calls on a worker
thread (asyncio.to_thread): a slow DynamoDB call never blocks the event loop and other
requests' streams. Use one Store per request and don't call it concurrently from several
tasks: the boto3 resource it holds is not thread-safe.
"""

import asyncio
import datetime as dt
import functools
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, Concatenate, ParamSpec, TypeVar

import boto3
from boto3.dynamodb.conditions import Key

from app import config

CONVERSATION_ID = re.compile(r"^c[0-9a-f]{16,24}$")
DEFAULT_TITLE = "New conversation"

P = ParamSpec("P")
R = TypeVar("R")


def _now() -> str:
    return (
        dt.datetime.now(dt.UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def new_conversation_id() -> str:
    # Hex millisecond timestamp + random suffix: sortable by creation, unguessable.
    return f"c{int(time.time() * 1000):x}{secrets.token_hex(4)}"


def is_conversation_id(value: str) -> bool:
    return bool(value) and bool(CONVERSATION_ID.match(value))


def _pk(sub: str) -> str:
    return f"USER#{sub}"


def _public_conversation(item: dict) -> dict:
    count = item.get("message_count", 0)
    return {
        "id": item["id"],
        "title": item.get("title") or DEFAULT_TITLE,
        "created_at": item["created_at"],
        "updated_at": item["updated_at"],
        "message_count": int(count) if isinstance(count, (int, Decimal)) else 0,
    }


def _public_message(item: dict) -> dict:
    return {
        "role": item["role"],
        "content": item["content"],
        "created_at": item["created_at"],
    }


def _in_thread(
    fn: Callable[Concatenate["Store", P], R],
) -> Callable[Concatenate["Store", P], Awaitable[R]]:
    """Turn a blocking Store method into an async one that runs on a worker thread."""

    @functools.wraps(fn)
    async def wrapper(self: "Store", *args: P.args, **kwargs: P.kwargs) -> R:
        return await asyncio.to_thread(fn, self, *args, **kwargs)

    return wrapper


class Store:
    def __init__(self, table=None):
        self.table = table or boto3.resource(
            "dynamodb", region_name=config.AWS_REGION
        ).Table(config.TABLE_NAME)

    # ---------- conversations ----------

    @_in_thread
    def create_conversation(self, sub: str, title: str = DEFAULT_TITLE) -> dict:
        cid, now = new_conversation_id(), _now()
        item = {
            "pk": _pk(sub),
            "sk": f"CONV#{cid}",
            "id": cid,
            "title": title,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
        }
        self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(sk)")
        return _public_conversation(item)

    @_in_thread
    def get_conversation_meta(self, sub: str, cid: str) -> dict | None:
        if not is_conversation_id(cid):
            return None
        item = self.table.get_item(Key={"pk": _pk(sub), "sk": f"CONV#{cid}"}).get(
            "Item"
        )
        return _public_conversation(item) if item else None

    @_in_thread
    def list_conversations(self, sub: str, limit: int = 20) -> list[dict]:
        return self._list(sub, limit)

    @_in_thread
    def set_title(self, sub: str, cid: str, title: str) -> None:
        self.table.update_item(
            Key={"pk": _pk(sub), "sk": f"CONV#{cid}"},
            UpdateExpression="SET title = :t",
            ConditionExpression="attribute_exists(sk)",
            ExpressionAttributeValues={":t": title},
        )

    # ---------- messages ----------

    @_in_thread
    def add_message(self, sub: str, cid: str, role: str, content: str) -> None:
        now = _now()
        self.table.put_item(
            Item={
                "pk": _pk(sub),
                "sk": f"MSG#{cid}#{now}#{secrets.token_hex(3)}",
                "conversation_id": cid,
                "role": role,
                "content": content,
                "created_at": now,
            }
        )
        self.table.update_item(
            Key={"pk": _pk(sub), "sk": f"CONV#{cid}"},
            UpdateExpression="SET updated_at = :t ADD message_count :one",
            ConditionExpression="attribute_exists(sk)",
            ExpressionAttributeValues={":t": now, ":one": 1},
        )

    @_in_thread
    def messages(self, sub: str, cid: str) -> list[dict]:
        if not is_conversation_id(cid):
            return []
        return [
            _public_message(i) for i in self._query_prefix(sub, f"MSG#{cid}#", cap=2000)
        ]

    @_in_thread
    def recent_messages(self, sub: str, cid: str, n: int) -> list[dict]:
        resp = self.table.query(
            KeyConditionExpression=Key("pk").eq(_pk(sub))
            & Key("sk").begins_with(f"MSG#{cid}#"),
            ScanIndexForward=False,
            Limit=n,
        )
        return [_public_message(i) for i in reversed(resp.get("Items", []))]

    @_in_thread
    def search(self, sub: str, query: str, limit: int = 5) -> list[dict]:
        """Simple keyword search over titles and message text, newest data first.

        Fine for hundreds of conversations per user; swap for a vector index
        (e.g. AgentCore Memory or OpenSearch) when it needs to be semantic.
        """
        terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 1]
        if not terms:
            return []

        conversations = {c["id"]: c for c in self._list(sub, limit=500)}
        hits: dict[str, dict] = {}

        for cid, conv in conversations.items():
            score = sum(conv["title"].lower().count(t) for t in terms) * 3
            if score:
                hits[cid] = {"score": score, "snippet": ""}

        for item in self._query_prefix(sub, "MSG#", cap=3000):
            text = item["content"]
            lower = text.lower()
            score = sum(lower.count(t) for t in terms)
            if not score:
                continue
            hit = hits.setdefault(item["conversation_id"], {"score": 0, "snippet": ""})
            hit["score"] += score
            if not hit["snippet"]:
                pos = min(lower.find(t) for t in terms if t in lower)
                start = max(0, pos - 60)
                hit["snippet"] = (
                    ("…" if start else "") + text[start : start + 160].strip() + "…"
                )

        ranked = sorted(
            (cid for cid in hits if cid in conversations),
            key=lambda cid: (hits[cid]["score"], conversations[cid]["updated_at"]),
            reverse=True,
        )
        return [
            {**conversations[cid], "snippet": hits[cid]["snippet"]}
            for cid in ranked[:limit]
        ]

    # ---------- helpers (blocking; called from methods already on a worker thread) ----------

    def _list(self, sub: str, limit: int) -> list[dict]:
        items = self._query_prefix(sub, "CONV#", cap=500)
        items.sort(key=lambda i: i["updated_at"], reverse=True)
        return [_public_conversation(i) for i in items[:limit]]

    def _query_prefix(self, sub: str, prefix: str, cap: int) -> list[dict]:
        items: list[dict] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("pk").eq(_pk(sub))
            & Key("sk").begins_with(prefix)
        }
        while len(items) < cap:
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        return items[:cap]
