"""DynamoDB integration tests against AWS Emulator (never real AWS).

Run with the emulator's env file loaded:

    ( . ~/.aws/emulator/9297.env && uv run pytest tests/integration -v )

Without AWS_ENDPOINT_URL every test here is skipped, and if the endpoint does not
answer as the emulator's account (000000000000) the session stops, so these tests
can never create or delete anything in a real account.
"""

import os
import uuid

import boto3
import pytest
from app import config

EMULATOR_ACCOUNT = "000000000000"

# Key schema of the conversations table (lowercase, as Store writes them). Keep in sync with the real table.
PK, SK = "pk", "sk"


def pytest_collection_modifyitems(items):
    if not os.environ.get("AWS_ENDPOINT_URL"):
        skip = pytest.mark.skip(
            reason="AWS_ENDPOINT_URL not set: load ~/.aws/emulator/9297.env"
        )
        here = os.path.dirname(__file__)
        for item in items:
            if str(item.path).startswith(here):
                item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def emulator_only():
    account = boto3.client("sts").get_caller_identity()["Account"]
    if account != EMULATOR_ACCOUNT:
        pytest.exit(
            f"Refusing to run: endpoint is account {account}, not the emulator",
            returncode=2,
        )


@pytest.fixture
def table(monkeypatch):
    """A fresh, empty table per test, which Store() picks up via config.TABLE_NAME."""
    name = f"conversations-test-{uuid.uuid4().hex[:8]}"
    ddb = boto3.resource("dynamodb", region_name=config.AWS_REGION)
    t = ddb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": PK, "KeyType": "HASH"},
            {"AttributeName": SK, "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": PK, "AttributeType": "S"},
            {"AttributeName": SK, "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    t.wait_until_exists()
    monkeypatch.setattr(config, "TABLE_NAME", name)
    yield t
    t.delete()
