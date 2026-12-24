# Running the Atlas agent: local, Bedrock and AgentCore

The agent only writes the blueprint of a repository. Atlas checks and renders it in the same
way for every backend.

| Mode | Backend | Pays and authenticates with | Needs |
| --- | --- | --- | --- |
| Local subscription | `claude-cli`, `codex-cli` | the login of the command line | `claude` or `codex` in `PATH` |
| AWS Bedrock | `bedrock-strands` | an IAM role or AWS profile | `repo-atlas[strands]` |
| AgentCore Runtime | `agentcore_handler` | the execution role of the runtime | `repo-atlas[strands]`, `bedrock-agentcore` |

`repo-atlas` itself has no runtime dependencies. No mode takes a static API key.

## 1. Local subscription

Install Claude Code or Codex, log in once, and run:

```bash
atlas agent path/to/repo --out atlas-out --backend claude-cli   # or codex-cli
```

API keys in the environment are not passed on, so the subscription is used. To improve a
result, keep a session in the output directory:

```bash
atlas agent path/to/repo --out atlas-out --session-file atlas-out/session.json \
  --feedback "Show the retry loop"
```

## 2. AWS Bedrock with Strands

```bash
pip install 'repo-atlas[strands]'      # from a checkout: pip install '.[strands]'
aws sso login --profile work
export AWS_PROFILE=work AWS_REGION=us-east-1
atlas agent path/to/repo --out atlas-out --backend bedrock-strands
```

On AWS, leave `AWS_PROFILE` unset: the role of the compute is used. The run is refused if
`AWS_BEARER_TOKEN_BEDROCK`, a Bedrock API key, is set. Do not use long-lived access keys either.

| Environment | `.atlas-agent.json` | Default |
| --- | --- | --- |
| `ATLAS_BACKEND` | `backend` | `claude-cli` |
| `ATLAS_BEDROCK_MODEL` | `bedrock_model_id` | `us.anthropic.claude-sonnet-4-20250514-v1:0` |
| `AWS_REGION` | `aws_region` | that of the AWS profile, else the default of Strands |
| `AWS_PROFILE` | `aws_profile` | the default AWS credential chain |

`.atlas-agent.json` is read from the current directory, and the environment overrides it. It can
also set `max_file_reads`, `max_repair_rounds` and `timeout_seconds`, the time for each blueprint.
Set a model that is active and enabled for your account in that region.

The role or profile needs to call that model:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
    "Resource": [
      "arn:aws:bedrock:*::foundation-model/anthropic.*",
      "arn:aws:bedrock:*:ACCOUNT_ID:inference-profile/us.anthropic.*"
    ]
  }]
}
```

Narrow the resources to the model you use. An id that starts with `us.` is an inference profile:
it needs the profile and the foundation model in each region that it routes to.

## 3. AgentCore Runtime

`agentcore_handler` takes and returns JSON-serializable dicts. The entrypoint, `app.py`:

```python
from bedrock_agentcore import BedrockAgentCoreApp

from repo_atlas.hesperia.strands_backend import agentcore_handler

app = BedrockAgentCoreApp()
CHECKOUTS = {"shop": "/work/shop"}  # what callers may ask for


@app.entrypoint
def invoke(payload):
    repo_path = CHECKOUTS[payload.pop("repo")]
    # Clone or update the repository at repo_path here.
    return agentcore_handler({**payload, "repo_path": repo_path})


if __name__ == "__main__":
    app.run()  # POST /invocations and GET /ping on port 8080
```

Do not let callers choose `repo_path`: the agent could then read any directory of the container.

To deploy:

1. Package `app.py` with `repo-atlas[strands]` and `bedrock-agentcore`, and with git if it clones.
   Python 3.12 or newer is required.
2. Give the execution role the policy above, and access to the storage you use. Set `AWS_REGION`
   and `ATLAS_BEDROCK_MODEL` in the environment of the runtime.
3. Test it locally with `python app.py` and
   `curl localhost:8080/invocations -H 'Content-Type: application/json' -d '{"repo": "shop"}'`.
4. Deploy it with the [AgentCore CLI](https://github.com/aws/agentcore-cli) or your own
   infrastructure code.

### Payload

| Key | Type | Meaning |
| --- | --- | --- |
| `repo_path` | string, required | the directory of the checkout |
| `brief` | object | `audience`, `target`, `scope`, `design`; default: that of the session, else of the repository |
| `feedback` | string | what the agent should change |
| `session_state` | object | that of an earlier result |
| `design` | string | a preset, or a profile file in the repository; replaces that of the brief |
| `aws_region`, `bedrock_model_id` | string | replace the settings of the environment |

Other keys are refused. A key that is `null` counts as missing.

### Result

| Key | Meaning |
| --- | --- |
| `session_id`, `rev_id` | the session, and its new revision: `rev-1`, `rev-2`, ... |
| `valid` | always `true`: a blueprint that is still invalid after the repairs raises an error |
| `session_state` | the session with its last blueprint, to be stored |
| `summary` | `project`, `brief`, `warnings` of the blueprint, and `notices` such as missing PNGs |
| `artifacts` | by name, `{"encoding": "utf-8" or "base64", "content": "..."}` |

There are always `graph.json`, `report.md`, `report.html` and `atlas-arch.json`. The targets
`design-doc` and `slides` add SVG figures, and PNG ones if Edge or Chrome is in the container.

`ValueError` stands for an invalid payload, and `AgentRunError` for a failed run.

### Persistence

The handler stores nothing. Keep `session_state` under its `session_id`, in S3 or AgentCore
Memory, and send it back with the next `feedback`. The repository must then be at the same path.

```python
import base64
import json

import boto3

s3 = boto3.client("s3")


def store(result, bucket):
    prefix = f"{result['session_id']}/{result['rev_id']}"
    s3.put_object(Bucket=bucket, Key=f"{result['session_id']}/session.json",
                  Body=json.dumps(result["session_state"]).encode())
    for name, artifact in result["artifacts"].items():
        content = artifact["content"]
        body = (base64.b64decode(content) if artifact["encoding"] == "base64"
                else content.encode("utf-8"))
        s3.put_object(Bucket=bucket, Key=f"{prefix}/{name}", Body=body)
```
