<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Hosting Atlas on AWS Bedrock & AgentCore

Run `atlas agent` with your Claude or Codex subscription, with Amazon Bedrock, or hosted on Amazon Bedrock AgentCore Runtime.

The model writes only the [blueprint](file-formats.md#blueprint-atlas-archjson). Atlas checks and draws it the same way for every backend. A blueprint that does not [say what it leaves out](file-formats.md#what-is-left-out) goes back to the model.

> **Privacy:** every mode sends source code to a model. Only `bedrock-strands` redacts known kinds of secrets in the files it reads; the local command lines do not. [Details](architecture.md#security--trust-boundaries)

| Mode | Backend | Authentication / Billing | Requirements |
| --- | --- | --- | --- |
| Local subscription | `claude-cli`, `codex-cli` | Logged-in CLI subscription | `claude` or `codex` in `PATH` |
| AWS Bedrock (CLI / local) | `bedrock-strands` | IAM role or `AWS_PROFILE` | `pip install '.[strands]'` |
| AgentCore Runtime (hosted) | `agentcore_handler` | Runtime IAM execution role | `pip install '.[strands]'`, `bedrock-agentcore` |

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

## 3. Deploying on Bedrock AgentCore Runtime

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
