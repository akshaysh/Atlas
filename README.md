<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/atlas-logo-dark.svg">
    <img src="docs/logo/atlas-logo-light.svg" alt="Atlas" width="296">
  </picture>
</h1>

**Turn a Python repository into architecture diagrams you can put in a design doc, and have CI tell you when they go out of date.**

Atlas reads your code without running it and writes one HTML file that works offline: an architecture diagram, a flowchart, a map of the code, and a health report. It can also write the diagrams as SVG and PNG. It needs only Python 3.12 or newer.

![The HTML report of Atlas, open on the Architecture tab](docs/images/report.png)

## Try it

Install from a checkout. Atlas is not on PyPI: the package called `atlas` there is an unrelated project.

```bash
git clone https://github.com/akshaysh/Atlas.git
cd Atlas
pip install -e .

atlas path/to/your-repo
```

Open `atlas-out/report.html`. Atlas writes to `atlas-out` in the current directory unless you give `--out <dir>`; add `atlas-out/` to your `.gitignore` if you run it inside a repository. No AI is involved, and nothing leaves your machine.

## What you get

Imports alone say which parts exist, not what they do. So there are two levels of diagram:

**Without a blueprint**, Atlas draws what the imports show:

![Eight boxes joined by import counts](examples/atlas-no-blueprint/architecture.png)

**With a blueprint**, a small JSON file that you or an AI agent writes, it draws the real architecture:

![Atlas's own architecture, with callers, agent, checks, rendering and outputs](examples/atlas/architecture.png)

Both show this repository. A blueprint can also have any of [seven more diagrams](#optional-more-diagrams). Atlas checks a blueprint against the code before you publish it, and again in CI.

To have Claude Code or Codex write the blueprint, using the subscription you are signed in to:

```bash
atlas agent path/to/your-repo --out ./atlas-out --backend claude-cli
```

> **Privacy:** `atlas agent` sends source code to the model provider. With `claude-cli` and `codex-cli`, files are read directly and secrets in them are **not** redacted. Do not use them on a checkout that holds secrets. [What each backend protects](docs/architecture.md#security--trust-boundaries)

## Who it is for

- **Architects and leads:** diagrams for design docs, slides and reviews, all in one style.
- **Developers:** find who uses a file, import cycles, very large files, and files that nothing seems to use.
- **Platform teams:** one company style for every repository, and a CI check that needs no AI.

## Optional: more diagrams

Besides the architecture and the flow, a blueprint (`.atlas-arch.json`) can describe seven more diagrams, each under a key of its own:

| Diagram | Key | Shows | Main parts | Figure |
| --- | --- | --- | --- | --- |
| Swimlane | `swimlane` | Who does which step, and where work changes hands | `lanes`, `steps`, `edges`, `orientation` | `swimlane.svg` |
| Sequence | `sequence` | The messages between actors over time, with `alt`, `opt` and `loop` | `actors`, `messages`, `fragments` | `sequence.svg` |
| Data Model | `data_model` | Entities, their fields and how they relate | `entities`, `relations` | `data-model.svg` |
| DB Schema | `db_schema` | Tables, columns, indexes and foreign keys | `tables`, `foreign_keys` | `db-schema.svg` |
| State Machine | `state_machine` | The states of one thing, and what moves it between them | `states`, `transitions`, `initial`, `terminals` | `state-machine.svg` |
| Service Blueprint | `service_blueprint` | What a customer does at each stage, and what happens behind it | `stages`, `cells` | `service-blueprint.svg` |
| Layers | `layers` | Parts that build on each other, from top to bottom | `layers`, `direction` | `layers.svg` |

For example, this adds a sequence:

```json
{
  "sequence": {
    "actors": [
      {"id": "cli", "label": "CLI"},
      {"id": "store", "label": "Order store", "focal": true}
    ],
    "messages": [
      {"source": "cli", "target": "store", "label": "save order", "activate": true},
      {"source": "store", "target": "cli", "label": "order id", "kind": "return"}
    ],
    "note": "Retries are left out."
  }
}
```

- Each diagram that is there gets a tab in `report.html`, after Flow, and a figure next to `architecture.svg`, also as PNG or JPEG. Without these keys, reports and exports stay as they are.
- A step, an actor, an entity, a state or a layer can name an `area` of the code, which a click in the report opens.
- `atlas validate-arch` checks them. `atlas agent` adds one if the code calls for it, or if you ask for it with `--feedback "Add a sequence diagram of the checkout"`.

## Optional: a shared design catalog

By default Atlas uses its built-in design, `yggdrasil`, and needs no catalog. A company can keep versioned design profiles in an internal one, a directory or an S3 prefix, and use them by reference:

```bash
atlas catalog validate ./brand --catalog ./catalog
atlas catalog publish ./brand --catalog ./catalog
atlas catalog list --catalog ./catalog
atlas path/to/your-repo --catalog ./catalog --design-ref team-a/brand@1.2.0
atlas catalog block team-a/brand@1.2.0 --catalog ./catalog --status-code WITHDRAWN --status-message "Use 1.2.1"
```

A bundle such as `./brand` holds a `design.json`, which is a [design profile](docs/file-formats.md), and a `manifest.toml`:

```toml
schema_version = "1.0"
id = "team-a/brand"
version = "1.2.0"
kind = "design.system"
# extends = "org/brand@2.0.0"   # optional: another profile of the catalog
```

- `--design-ref` works with plain `atlas`, `export-style`, `check-style` and `agent`, but not together with `--design`. `atlas agent` does not keep it in the session, so give it again each time.
- `ATLAS_CATALOG_SOURCE` stands in for `--catalog`. On its own it changes no report.
- `--expected-design-sha256 <hex>` pins the exact content. `validate` and `publish` print the digest.
- If a profile is missing, blocked or altered, Atlas stops with an error and never uses another design instead.
- A published version never changes, and bundles that seem to hold a secret are refused.

For `s3://<bucket>[/<prefix>]`, install `boto3`, sign in with an AWS SSO profile or an IAM role (static keys are refused), and set `ATLAS_CATALOG_REGION` and `ATLAS_CATALOG_ALLOWED_REGIONS` (separated by commas). `ATLAS_CATALOG_BUCKET_OWNER`, an account id, is optional.

## Optional: a runtime config

A `runtime.toml` outside of any repository says which kind of backend `atlas agent` may use, and what it may do. The repository that you analyze cannot change it. Compass can use the same file.

```toml
schema_version = "1.0"
mode = "bedrock"                 # or "subscription"

[bedrock]
aws_profile = "team-sso"
region = "us-east-1"
allowed_regions = ["us-east-1"]
model_id = "us.anthropic.claude-sonnet-5-6"
allowed_models = ["us.anthropic.claude-sonnet-5-6"]

[permissions]                    # for all tools
require_secret_redaction = true  # the default

[permissions.tools.atlas]        # for Atlas only, replaces the above
max_file_reads = 8
```

Atlas uses the first of these that it finds, and never merges them:

1. The file given with `--runtime-config <path>`, for plain `atlas` or `atlas agent`.
2. The environment, if `RUNEWRIGHT_MODE` is set, with `RUNEWRIGHT_BEDROCK_MODEL`, `RUNEWRIGHT_BEDROCK_ALLOWED_MODELS`, `RUNEWRIGHT_BEDROCK_REGION`, `RUNEWRIGHT_BEDROCK_ALLOWED_REGIONS`, `RUNEWRIGHT_AWS_PROFILE` and `RUNEWRIGHT_PERM_REQUIRE_SECRET_REDACTION`. Lists are separated by commas.
3. `runtime.toml` in `RUNEWRIGHT_CONFIG_DIR`, else in `%LOCALAPPDATA%\runewright` on Windows or `~/.config/runewright` elsewhere.

With a runtime config:

| Mode | Backends | Also needed |
| --- | --- | --- |
| `subscription` | `claude-cli`, `codex-cli` | `require_secret_redaction = false`, because these backends do not redact secrets |
| `bedrock` | `bedrock-strands`, `agentcore` | A model and a region that are allowed. Without a list, only the `model_id` or `region` of the config is |
| `api` | None, reserved | |

- Its Bedrock settings replace those of the environment and of `.atlas-agent.json`.
- `max_file_reads`, `max_repair_rounds` and `timeout_seconds` are upper limits. The defaults are 12, 3 and 300.
- A `.atlas-agent.json` inside a Git repository can only lower these limits. Its other settings are ignored, with a notice.
- `allow_shell` and `allow_repo_write` are always off for the agent. `--write-blueprint` still works, as Atlas itself writes that file. `allow_network` has no effect in Atlas.
- `allow_evidence_tools = false` refuses every run of `atlas agent`, because the agent needs its tools to inspect the repository. Plain `atlas` still works.
- A file in a Git repository (or below any `.git`, even an empty one), with a symbolic link or junction anywhere in its path, with unknown keys, or with a secret is refused.

Without a runtime config, everything works as before. Plain `atlas` prints a one-line notice to stderr.

## Optional: AWS

`atlas agent` can use your subscription, Amazon Bedrock, or a runtime that your company hosts:

| Mode | Backend | Who reads the repository |
| --- | --- | --- |
| Local subscription | `claude-cli`, `codex-cli` | The command line, on your machine |
| Amazon Bedrock | `bedrock-strands` | Atlas, on your machine |
| Amazon Bedrock AgentCore Runtime | `agentcore` | Atlas, on your machine; the runtime gets only facts about the code, and has no access to the repository |

[`deploy/agentcore/`](deploy/agentcore/README.md) has the ARM64 image and least-privilege IAM templates for that runtime. [How to host and use it](docs/HOSTING-AGENTCORE.md#3-agentcore-runtime-without-access-to-the-repository)

## Requirements

- Python 3.12 or newer. Atlas has no other required dependencies.
- For PNG and JPEG images: Microsoft Edge or Google Chrome. SVG needs neither.
- For `atlas agent`: [Claude Code](https://docs.anthropic.com/en/docs/claude-code) or the Codex CLI, signed in; or Amazon Bedrock with `pip install -e ".[strands]"`; or an AgentCore Runtime with `pip install -e ".[agentcore]"`.

Atlas analyzes Python only. [Other languages are planned.](docs/roadmap.md)

## Documentation

| I want to | Read |
| --- | --- |
| Get a first report | [Quickstart](docs/quickstart.md) |
| Learn to use Atlas from first report to CI | [Using Atlas](docs/using-atlas.md) |
| Do one specific task | [How-to guides](docs/how-to-guides.md) |
| Write a blueprint, or name the areas of my code | [File formats](docs/file-formats.md) |
| Look up a command or option | [CLI & API reference](docs/cli-and-api-reference.md) |
| Fix an error | [Troubleshooting](docs/troubleshooting.md) |
| Understand how it works and what is protected | [Architecture & concepts](docs/architecture.md) |
| Run the agent on AWS | [Hosting on Bedrock & AgentCore](docs/HOSTING-AGENTCORE.md) |
| See more output | [Examples](examples/README.md) |

Also: [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md) · [Roadmap](docs/roadmap.md) · [Logo](docs/logo/README.md)

## License

[MIT](LICENSE)
