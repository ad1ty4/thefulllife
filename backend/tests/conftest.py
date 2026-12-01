import copy
import os

os.environ.setdefault("AWS_DEFAULT_REGION", "ap-southeast-2")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)

import boto3
import pytest
from moto import mock_aws

from app.store import Store


@pytest.fixture
def store():
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="ap-southeast-2").create_table(
            TableName="humsafar-test",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                  {"AttributeName": "sk", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        yield Store(table)


from types import SimpleNamespace as NS


def block(type_, **kw):
    return NS(type=type_, **kw)


def turn(*blocks, stop="end_turn"):
    """One scripted model response: its content blocks and stop reason."""
    return NS(content=list(blocks), stop_reason=stop, stop_details=None)


def text_turn(*chunks):
    return turn(*[block("text", text=c) for c in chunks])


def tool_turn(name, args, lead_text=None, tool_id="t1"):
    blocks = [block("thinking", thinking="")]
    if lead_text:
        blocks.append(block("text", text=lead_text))
    blocks.append(block("tool_use", id=tool_id, name=name, input=args))
    return turn(*blocks, stop="tool_use")


class _Stream:
    def __init__(self, final):
        self.final = final

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for b in self.final.content:
            yield NS(type="content_block_start", content_block=b)
            if b.type == "text":
                yield NS(type="text", text=b.text)

    def get_final_message(self):
        return self.final


class FakeClaude:
    """Replays scripted turns through the same surface the agent uses and records requests."""

    def __init__(self, turns, title="Finding meaning at work"):
        self.turns = list(turns)
        self.title = title
        self.calls = []
        self.beta = NS(messages=NS(stream=self._stream))
        self.messages = NS(create=self._create)

    def _stream(self, **kwargs):
        # Snapshot like the real client, which serializes the request at call time.
        self.calls.append(copy.deepcopy(kwargs))
        return _Stream(self.turns.pop(0))

    def _create(self, **kwargs):
        return turn(block("text", text=self.title))
