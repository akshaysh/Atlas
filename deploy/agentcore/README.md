# Hosted blueprint author on Amazon Bedrock AgentCore Runtime

The runtime has a model on Bedrock write the [blueprint](../../docs/file-formats.md) from facts that the caller sends. It has no checkout, no tools and no Git credentials. The caller, a laptop or a CI job, analyzes the repository, checks the blueprint and draws it.

These are templates only. Nothing here has been deployed, and every `<NAME>` is a placeholder. Keep filled-in copies out of this repository.

| File | Purpose |
| --- | --- |
| `Dockerfile` | ARM64 image, non-root, serves `/ping` and `/invocations` on port 8080 |
| `iam-trust-policy.json` | Lets AgentCore in one account assume the execution role |
| `iam-execution-role-policy.json` | What the runtime may do: use one model, write its own logs, pull its own image and, optionally, read a design catalog |
| `iam-caller-policy.json` | Identity policy for the CI role and the developer SSO role |
| `iam-resource-policy.json` | Resource policy of the runtime, which admits only those roles |

## Build and try the image

From the root of the repository:

```bash
docker buildx build --file deploy/agentcore/Dockerfile --tag atlas-agentcore --load .
docker run --rm --platform linux/arm64 -p 127.0.0.1:8080:8080 \
  -e ATLAS_BEDROCK_MODEL="<APPROVED_MODEL_ID>" \
  -e ATLAS_BEDROCK_ALLOWED_MODELS="<APPROVED_MODEL_ID>" \
  -e ATLAS_BEDROCK_REGION="<REGION>" \
  -e ATLAS_BEDROCK_ALLOWED_REGIONS="<REGION>" \
  atlas-agentcore
curl http://localhost:8080/ping   # {"status": "Healthy"}
```

`/ping` needs no AWS credentials; `/invocations` does. The server itself does not authenticate callers, so never expose the port to a network.

## Deploy

1. Push the image to `<ECR_REPOSITORY>`.
2. Create the execution role with `iam-trust-policy.json` and `iam-execution-role-policy.json`. Without an S3 catalog, remove the statement `OptionalReadDesignCatalog`.
3. Create the runtime with that image, that role and the settings below. Use IAM (SigV4) as the only inbound authentication.
4. `<RUNTIME_ID>` is known only now, so complete the policies with it. Attach `iam-resource-policy.json` to the runtime, and `iam-caller-policy.json` to the roles that may call it.

## Runtime settings

Set these environment variables on the runtime. Callers cannot override them. Lists are separated by commas. If a setting is missing or not valid, the server does not start, and the log says why.

| Variable | Required | Meaning |
| --- | --- | --- |
| `ATLAS_BEDROCK_MODEL`, `ATLAS_BEDROCK_REGION` | yes | Model id and region |
| `ATLAS_BEDROCK_ALLOWED_MODELS`, `ATLAS_BEDROCK_ALLOWED_REGIONS` | yes | Allowlists, which must include them |
| `ATLAS_CATALOG_SOURCE` | no | `s3://<CATALOG_BUCKET>/<CATALOG_PREFIX>`, or a directory in the image. Without it, a request with a `design_ref` is refused |
| `ATLAS_CATALOG_ALLOWED_NAMESPACES` | with a catalog | Namespaces that may be used, including those of extended designs |
| `ATLAS_CATALOG_EXPECTED_BUCKET_OWNER` | no | Account id that must own the bucket; recommended for S3 |
| `ATLAS_CATALOG_REGION` | no | Region of the bucket; default: `ATLAS_BEDROCK_REGION` |
| `ATLAS_CATALOG_ALLOWED_REGIONS` | no | Allowlist for that region; default: `ATLAS_BEDROCK_ALLOWED_REGIONS` |
| `ATLAS_CATALOG_AWS_PROFILE` | no | AWS profile for S3; leave it unset to use the execution role |

If the bucket is in a region that Bedrock may not use, set both region variables of the catalog.

## Answers

`POST /invocations` answers with 200 and the `blueprint` and its `provenance`, or with `{"error": "..."}`:

| Status | Meaning |
| --- | --- |
| 400 | The request is refused, the catalog does not list the design, or the model failed or took too long |
| 403 | The design, or the one that it extends, is blocked |
| 408 | The request did not arrive in time |
| 503 | The catalog cannot be read or fails verification, or the namespace is not allowed; the reason is only in the log |
| 500 | Unexpected error; the log has its type only |

The body may have up to 512 KiB, and needs a `Content-Length`. The log has metadata, such as the `trace_id`, the model and the duration, but neither prompts nor blueprints.

## Notes

- If the model needs an inference profile, as ids that start with `us.` do, list the ARNs of that profile and of the models behind it in the execution role. Do not use a wildcard.
- `ecr:GetAuthorizationToken` is the one action with `"Resource": "*"`, because AWS does not support resources for it.
- The resource policy names the runtime. If your setup also attaches one to the endpoint, use the same statements with the ARN of the endpoint.
- For a catalog at the root of a bucket, use `arn:aws:s3:::<CATALOG_BUCKET>/*`.

## Use

```bash
atlas agent path/to/repo --out ./atlas-out --backend agentcore \
  --agentcore-runtime-arn "arn:aws:bedrock-agentcore:<REGION>:<ACCOUNT_ID>:runtime/<RUNTIME_ID>" \
  --agentcore-region "<REGION>" --agentcore-allowed-regions "<REGION>"
```

The caller needs `pip install '.[agentcore]'`, and an AWS SSO profile or an IAM role. A design catalog of the runtime is only for callers that send a `design_ref`, as [`AgentCoreClientConfig`](../../docs/HOSTING-AGENTCORE.md#request-and-answer) can; the command line does not, because it draws the design itself.
