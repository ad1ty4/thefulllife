"""The AWS part of production, for AWS Emulator.

    CloudFront → S3 bucket (Origin Access Control)     frontend files
    DynamoDB table `conversations`                     chat history
    Cognito user pool and app client                   sign-in (hosted UI, code flow)

Three differences from prod, all because the emulator can't do them (see README):

- The backend is not a Lambda. Prod runs the backend image (Lambda Web Adapter) behind a
  Function URL; the emulator can't run container-image Lambdas, so the same image runs as a
  plain container (scripts/up.sh).
- Sign-in is email and password on the user pool's hosted page: prod signs in with Google
  (and Facebook), which the emulator can't federate to. Tokens, issuer, JWKS and the code
  flow are the same.
- CloudFront has no /api/* behaviour. The emulator's CloudFront only forwards to origins the
  emulator serves itself, so the local edge (scripts/up.sh) sends /api/* to the container and
  everything else to this distribution.

Everything is destroyable: the emulator keeps no state across restarts anyway.
"""

from typing import Any

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_s3 as s3
from constructs import Construct


class LocalStack(Stack):
    def __init__(
        self, scope: Construct, construct_id: str, *, app_url: str, **kwargs: Any
    ) -> None:
        """app_url: where the app is served (http://localhost:<port>/), for sign-in redirects."""
        super().__init__(scope, construct_id, **kwargs)

        # Chat history. Same key schema the backend expects (config.py): pk and sk, both String.
        table = dynamodb.Table(
            self,
            "Conversations",
            table_name="conversations",
            partition_key=dynamodb.Attribute(
                name="pk", type=dynamodb.AttributeType.STRING
            ),
            sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Built frontend files. Private: only CloudFront reads them, through OAC.
        # No BucketDeployment or auto_delete_objects: both need custom-resource Lambdas.
        # scripts/up.sh uploads the files; stopping the emulator drops the bucket with the rest.
        site = s3.Bucket(
            self,
            "Site",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
        )

        distribution = cloudfront.Distribution(
            self,
            "Cdn",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(site),
                # Prod redirects to HTTPS. Locally the browser speaks plain HTTP to localhost
                # (the emulator's certificate is new every start and no browser trusts it).
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.ALLOW_ALL,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
            ),
            # Client-side routes (/login, /home) are not objects in the bucket: serve the app
            # for them, as prod does. S3 answers a missing key with 403 (CloudFront may not list
            # the bucket), so both codes. Prod applies these to the whole distribution.
            error_responses=[
                cloudfront.ErrorResponse(
                    http_status=status,
                    response_http_status=200,
                    response_page_path="/index.html",
                )
                for status in (403, 404)
            ],
        )

        # Sign-in. Users are created by scripts/up.sh (no self sign-up), with email as the
        # username; the app reads the email and name claims, as with prod's identity providers.
        pool = cognito.UserPool(
            self,
            "Users",
            user_pool_name="humsafar-local",
            sign_in_aliases=cognito.SignInAliases(email=True),
            self_sign_up_enabled=False,
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(required=True),
                fullname=cognito.StandardAttribute(required=False),
            ),
            removal_policy=RemovalPolicy.DESTROY,
        )
        # As prod's app client: public (no secret), authorization code flow, same scopes, the
        # app's URL for both callback and sign-out.
        client = pool.add_client(
            "Web",
            generate_secret=False,
            supported_identity_providers=[
                cognito.UserPoolClientIdentityProvider.COGNITO
            ],
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[
                    cognito.OAuthScope.OPENID,
                    cognito.OAuthScope.EMAIL,
                    cognito.OAuthScope.PROFILE,
                ],
                callback_urls=[app_url],
                logout_urls=[app_url],
            ),
        )
        # No user pool domain, unlike prod: the emulator serves the sign-in page for the client
        # without one, and the edge's https://localhost:<COGNITO_PORT> stands in for the domain.
        # (AWS Emulator v1.0.1367 also fails AWS::Cognito::UserPoolDomain: it sends the pool ID
        # as the domain name.)

        CfnOutput(self, "UserPoolId", value=pool.user_pool_id)
        CfnOutput(self, "UserPoolClientId", value=client.user_pool_client_id)
        CfnOutput(self, "TableName", value=table.table_name)
        CfnOutput(self, "BucketName", value=site.bucket_name)
        CfnOutput(self, "DistributionId", value=distribution.distribution_id)
        CfnOutput(
            self, "DistributionDomain", value=distribution.distribution_domain_name
        )
