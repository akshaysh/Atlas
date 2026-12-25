<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Hosting Atlas on AWS Bedrock & AgentCore

Run `atlas agent` with your Claude or Codex subscription, with Amazon Bedrock, or hosted on Amazon Bedrock AgentCore Runtime.

The model writes only the [blueprint](file-formats.md#blueprint-atlas-archjson). Atlas checks and draws it the same way for every backend. A blueprint that does not [say what it leaves out](file-formats.md#what-is-left-out) goes back to the model.

> **Privacy:** every mode sends source code, or facts about it, to a model. `bedrock-strands` redacts known kinds of secrets in the files it reads, and `agentcore` in the facts it sends; the local command lines do not. [Details](architecture.md#security--trust-boundaries)

| Mode | Backend | Authentication / Billing | Requirements |
| --- | --- | --- | --- |
| Local subscription | `claude-cli`, `codex-cli` | Logged-in CLI subscription | `claude` or `codex` in `PATH` |
| AWS Bedrock (CLI / local) | `bedrock-strands` | IAM role or `AWS_PROFILE` | `pip install '.[strands]'` |
| AgentCore Runtime, no access to the repository | `agentcore` | Caller: AWS SSO profile or IAM role. Runtime: its execution role | `pip install '.[agentcore]'`, and the image of [`deploy/agentcore/`](../deploy/agentcore/README.md) |
| AgentCore Runtime, with a checkout | `agentcore_handler` | Runtime IAM execution role | `pip install '.[strands]'`, `bedrock-agentcore` |

To host Atlas for a team, prefer the runtime without access to the repository: it needs no Git credentials and keeps nothing.

Core Atlas has zero mandatory runtime dependencies. No mode accepts static API keys.

---

## 1. Local subscription mode

Sign in to Claude Code or Codex once, then run:

```bash
atlas agent path/to/repo --out ./atlas-out --backend claude-cli   # or codex-cli
```

Metered API keys in the environment are stripped automatically so your CLI subscription is used. Keep a session file in the output directory to iterate with feedback:

```bash
atlas agent path/to/repo --out ./atlas-out \
  --session-file ./atlas-out/atlas-session.json \
  --feedback "Show the retry loop between review and build"
```

---

## 2. AWS Bedrock with Strands

```bash
pip install ".[strands]"
aws sso login --profile work
export AWS_PROFILE=work AWS_REGION=us-east-1
atlas agent path/to/repo --out ./atlas-out --backend bedrock-strands --target design-doc
```

On AWS compute, leave `AWS_PROFILE` unset so the instance or runtime execution role is used. Runs are refused if `AWS_BEARER_TOKEN_BEDROCK` is set; avoid long-lived static AWS access keys as well.

### Configuration precedence

`.atlas-agent.json` in the current directory sets defaults; environment variables override it:

| Environment Variable | `.atlas-agent.json` Key | Default |
| --- | --- | --- |
| `ATLAS_BACKEND` | `backend` | `claude-cli` |
| `ATLAS_BEDROCK_MODEL` | `bedrock_model_id` | `us.anthropic.claude-sonnet-5-6` |
| `AWS_REGION` | `aws_region` | AWS profile region, else Strands default |
| `AWS_PROFILE` | `aws_profile` | Default AWS credential chain |

`.atlas-agent.json` can also set `max_file_reads` (default `12`), `max_repair_rounds` (default `3`), and `timeout_seconds` (default `300`), the time for each round. A single request to Bedrock fails after 120 seconds without data, or after `timeout_seconds` if that is shorter.

### Minimal IAM policy

Grant the role or profile invoke access to your enabled model or inference profile:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": [
      "bedrock:InvokeModel",
      "bedrock:InvokeModelWithResponseStream"
    ],
    "Resource": [
      "arn:aws:bedrock:*::foundation-model/anthropic.*",
      "arn:aws:bedrock:*:ACCOUNT_ID:inference-profile/us.anthropic.*"
    ]
  }]
}
```

Narrow `Resource` to the exact model ID you enable. IDs prefixed with `us.` are cross-region inference profiles and require permission on both the inference profile and the underlying foundation model in routed regions.

---

## 3. AgentCore Runtime without access to the repository

A laptop or a CI job analyzes the repository, and sends only the facts of the analysis. The runtime has a model on Bedrock write the blueprint of them. The caller then checks the blueprint against the code and draws it, so the runtime has no checkout, no tools and no Git credentials.

```text
laptop or CI job                      AgentCore Runtime                    Bedrock
analyze, redact   -- facts (IAM) -->  redact again, build the prompt  -->  model
check and draw    <-- blueprint ----  add the provenance              <--  answer
```

### Deploy the runtime

[`deploy/agentcore/`](../deploy/agentcore/README.md) has an ARM64 `Dockerfile`, four least-privilege IAM templates, and the steps. They hold placeholders only; keep filled-in copies out of this repository.

The image runs `python -m atlas.agentcore_http`, a server that needs nothing but the standard library until it calls AWS. It listens on `0.0.0.0:8080`, and serves `GET /ping` and `POST /invocations`. It does not authenticate anyone itself: that is up to the IAM authentication of AgentCore.

The operator decides on the model and the region, with environment variables of the runtime. A request cannot name them:

| Variable | Required |
| --- | --- |
| `ATLAS_BEDROCK_MODEL`, `ATLAS_BEDROCK_REGION` | yes |
| `ATLAS_BEDROCK_ALLOWED_MODELS`, `ATLAS_BEDROCK_ALLOWED_REGIONS` | yes, separated by commas |
| `ATLAS_CATALOG_SOURCE` | no; lets requests name a design of a [catalog](../README.md#optional-a-shared-design-catalog) |
| `ATLAS_CATALOG_ALLOWED_NAMESPACES` | with a catalog, separated by commas |

[All settings](../deploy/agentcore/README.md#runtime-settings), including those of an S3 catalog.

### Use it

```bash
pip install ".[agentcore]"
aws sso login --profile work
export AWS_PROFILE=work
atlas agent path/to/repo --out ./atlas-out --backend agentcore \
  --agentcore-runtime-arn "arn:aws:bedrock-agentcore:<REGION>:<ACCOUNT_ID>:runtime/<RUNTIME_ID>" \
  --agentcore-region "<REGION>" --agentcore-allowed-regions "<REGION>"
```

`ATLAS_AGENTCORE_RUNTIME_ARN`, `ATLAS_AGENTCORE_REGION` and `ATLAS_AGENTCORE_ALLOWED_REGIONS`, or the same keys in lower case without `ATLAS_` in `.atlas-agent.json`, stand in for the options. Static AWS keys and bearer tokens are refused.

### Request and answer

`atlas agent` does this for you. A request of your own is a JSON object of up to 512 KiB:

| Key | Description |
| --- | --- |
| `schema_version` | `"1.0"` (required) |
| `context` | Facts about the repository, from `build_llm_context` (required) |
| `brief`, `user_feedback` | What the diagrams are for, and a wish |
| `previous_spec`, `validation_feedback` | An earlier blueprint, and what the check said about it |
| `design_ref`, `expected_design_sha256` | A design of the catalog, and its digest |
| `trace_id`, `external_ref` | Identifiers for the log |

Any other key, such as `repo_path`, is refused. The answer has the `blueprint`, which you have to check against the code, and its `provenance`: `model_id`, `design_ref` and `design_sha256`.

| Status | Meaning |
| --- | --- |
| 400 | The request is refused, the catalog does not list the design, or the model failed or took too long |
| 403 | The design, or the one that it extends, is blocked |
| 408 | The request did not arrive in time |
| 503 | The catalog cannot be used; the log says why |
| 500 | Unexpected error |

The command line does not send its `--design-ref`, because it draws the design itself. Only `AgentCoreClientConfig` in Python has a `design_ref` for the runtime.

---

## 4. AgentCore Runtime with a checkout

Here the runtime has the repository, reads its files, and returns finished reports. You write the entry point and look after the checkouts and their credentials.

`agentcore_handler` accepts and returns JSON-serializable dicts. Example `app.py`:

```python
from bedrock_agentcore import BedrockAgentCoreApp

from atlas.cartographer.strands_backend import agentcore_handler

app = BedrockAgentCoreApp()
CHECKOUTS = {"payments": "/work/payments"}  # allowlist of mapped checkouts


@app.entrypoint
def invoke(payload):
    repo_key = payload.pop("repo")
    repo_path = CHECKOUTS[repo_key]
    # Clone or refresh the allowlisted repository at repo_path here.
    return agentcore_handler({**payload, "repo_path": repo_path})


if __name__ == "__main__":
    app.run()  # POST /invocations and GET /ping on port 8080
```

> **Security:** Never let untrusted callers pass arbitrary `repo_path` values directly—map a logical repository name to a fixed checkout path on the container. In multi-user deployments, bind persisted `session_id` keys to the authenticated caller identity before loading or writing session state.

### Deployment steps

1. Package `app.py` with `atlas` (`pip install '.[strands]'`), `bedrock-agentcore`, and Python 3.12+ (plus `git` if cloning repositories, and Chromium/Edge if you want 2× PNGs alongside SVGs).
2. Attach the IAM execution role above (plus S3 / AgentCore Memory permissions for persistence) and set `AWS_REGION` and `ATLAS_BEDROCK_MODEL`.
3. Test locally with `python app.py` and:
   ```bash
   curl localhost:8080/invocations -H "Content-Type: application/json" -d '{"repo": "payments"}'
   ```
4. Deploy with the [AgentCore CLI](https://github.com/aws/agentcore-cli) or your infrastructure-as-code pipeline.

### Request payload

| Key | Type | Description |
| --- | --- | --- |
| `repo_path` | string (required) | Directory of the repository checkout |
| `brief` | object | Closed brief (`audience`, `target`, `scope`, `design`) |
| `feedback` | string | Iterative refinement request |
| `session_state` | object | Saved `session_state` from a prior response |
| `design` | string | Preset name or profile JSON path inside the repository |
| `aws_region`, `bedrock_model_id` | string | Per-request overrides |

Unknown keys raise `ValueError`. Failed agent runs raise `AgentRunError`.

### Response payload

| Key | Description |
| --- | --- |
| `session_id`, `rev_id` | Session identifier and sequential revision (`rev-1`, `rev-2`, …) |
| `valid` | `true` (persistent validation errors raise `AgentRunError`) |
| `session_state` | Opaque JSON state (including the last blueprint) to persist for follow-up feedback |
| `summary` | `project`, `brief`, remaining blueprint `warnings`, `omitted` (how many omissions the blueprint lists), and `notices` |
| `artifacts` | Map of filename → `{"encoding": "utf-8" | "base64", "content": "..."}` |

Always includes `graph.json`, `report.md`, `report.html`, and `atlas-arch.json`, plus `architecture.svg`, `flowchart.svg`, and `flowchart-2.svg` and so on for detail charts (and PNGs when Chromium/Edge is present) for `design-doc` and `slides` targets.

### Persisting sessions and artifacts (S3 example)

`agentcore_handler` is stateless. Store `session_state` and artifacts in S3 or AgentCore Memory, scoped by caller identity in multi-user environments:

```python
import base64
import json

import boto3

s3 = boto3.client("s3")


def store(result, bucket, caller_id):
    base = f"{caller_id}/{result['session_id']}"
    rev_prefix = f"{base}/{result['rev_id']}"
    s3.put_object(
        Bucket=bucket,
        Key=f"{base}/session.json",
        Body=json.dumps(result["session_state"]).encode("utf-8"),
    )
    for name, artifact in result["artifacts"].items():
        content = artifact["content"]
        body = (
            base64.b64decode(content)
            if artifact["encoding"] == "base64"
            else content.encode("utf-8")
        )
        s3.put_object(Bucket=bucket, Key=f"{rev_prefix}/{name}", Body=body)
```

For offline integration testing of S3 and session persistence without touching AWS, use [Moto](https://docs.getmoto.org/en/latest/) (`@mock_aws`) alongside a scripted Strands model stub.
