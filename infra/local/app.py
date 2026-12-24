"""CDK app for the local copy of production, deployed into AWS Emulator.

Never to real AWS: scripts/up.sh points the CDK CLI at the emulator and refuses any other account.
"""

import aws_cdk as cdk

from stacks.local_stack import LocalStack

app = cdk.App(analytics_reporting=False)

LocalStack(
    app,
    "HumsafarLocal",
    # Set by scripts/up.sh from LOCAL_PORT.
    app_url=app.node.try_get_context("appUrl") or "http://localhost:8088/",
    # The emulator serves every Region from one account; use prod's Region so config matches.
    env=cdk.Environment(account="000000000000", region="ap-southeast-2"),
)

app.synth()
