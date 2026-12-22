import pytest
from app.modules.conversations.store import Store, new_conversation_id
from boto3.dynamodb.conditions import Key

from .conftest import PK, SK


def test_table_round_trip(table):
    """Sanity check of the emulator wiring: write items, read them back by prefix."""
    cid = new_conversation_id()
    table.put_item(Item={PK: "USER#u1", SK: f"CONV#{cid}", "title": "Trip"})
    table.put_item(Item={PK: "USER#u2", SK: f"CONV#{cid}", "title": "Not mine"})

    items = table.query(
        KeyConditionExpression=Key(PK).eq("USER#u1") & Key(SK).begins_with("CONV#")
    )["Items"]

    assert [i["title"] for i in items] == ["Trip"]


def test_store_uses_configured_table(table):
    assert Store().table.name == table.name


@pytest.mark.anyio
async def test_list_conversations_empty(table):
    assert await Store().list_conversations("u1") == []


@pytest.mark.anyio
async def test_list_conversations_only_returns_own(table):
    store = Store()
    mine = await store.create_conversation("u1", title="Trip")
    await store.create_conversation("u2", title="Other")

    result = await store.list_conversations("u1")

    assert [c["id"] for c in result] == [mine["id"]]
