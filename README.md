<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/atlas-logo-dark.svg">
    <img src="docs/logo/atlas-logo-light.svg" alt="Atlas" width="296">
  </picture>
</h1>

**Atlas** analyzes Python repositories and produces consistent, design-language-compliant architecture diagrams, execution flowcharts, interactive code maps, and health reports—offline with zero mandatory runtime dependencies.

Instead of letting AI models hand-draw inconsistent HTML or SVG from scratch, Atlas separates **code understanding** from **deterministic visual rendering**. Static AST analysis establishes ground truth, an optional agent (using your local CLI subscription or AWS Bedrock) authors a validated JSON blueprint, and Atlas renders every artifact in one repeatable design language.

## Who is this for?

- **Architects and leadership:** Get clean, high-level **Architecture** and **Flow** diagrams (plus 2× retina PNG and standalone SVG exports for RFCs, Confluence, Notion, Google Docs, and slides).
- **Developers:** Drill down from architecture nodes directly into **Code Map**, **Areas**, **Health** (tangles, parse errors, large files, apparently unused modules), and a searchable **Index**.
- **Platform and SDLC teams:** Standardize diagrams across repositories with a shared company design profile, catch architecture drift in CI with zero LLM cost, or host Atlas on AWS Bedrock AgentCore using AWS Strands.

## Prerequisites

- **Python 3.12 or newer** (standard library only—zero mandatory runtime dependencies).
- **Optional (for 2× PNG export):** Local Microsoft Edge or Google Chrome. Standalone `.svg` export requires no browser.
- **Optional (for standalone AI blueprint generation):**
  - Local mode: [Claude Code](https://docs.anthropic.com/en/docs/claude-code) or Codex CLI signed in to your subscription (metered API keys are stripped automatically).
  - Hosted AWS mode: `pip install '.[strands]'` with an AWS IAM role or `AWS_PROFILE` authorized for Amazon Bedrock.

## Installation

Install from a local checkout. Atlas is not on PyPI: the package called `atlas` there is an unrelated project.

```bash
git clone https://github.com/akshaysh/Atlas.git
cd Atlas
pip install -e .
```

To enable the optional AWS Strands + Amazon Bedrock backend:

```bash
pip install -e ".[strands]"
```

Both `atlas` and `repo-atlas` console commands are registered.

## Quick example

Generate a complete 6-tab offline HTML atlas and standalone figures for a design document:

```bash
# Deterministic zero-LLM scan + 6-tab HTML + SVG/PNG figures
atlas path/to/repo --out ./atlas-out --target design-doc

# Autonomous agent run (local Claude subscription, self-repairs blueprint, renders HTML + PNG)
atlas agent path/to/repo --out ./atlas-out --backend claude-cli --target design-doc

# Verify design-language compliance (exits 0 on clean artifacts)
atlas check-style ./atlas-out/report.html
```

## Sample output

Generated directly by running Atlas on this repository (`atlas agent . --out ./atlas-out --backend claude-cli --target design-doc`). More samples are collected in **[examples/](examples/README.md)**.

### Architecture diagram

![Atlas Architecture Diagram](examples/atlas/architecture.png)

*Also available as standalone vector SVG: [architecture.svg](examples/atlas/architecture.svg).*

### Execution flowchart

![Atlas Execution Flowchart](examples/atlas/flowchart.png)

*Also available as standalone vector SVG: [flowchart.svg](examples/atlas/flowchart.svg).*

## Subsystems (Children of Atlas)

| Subsystem | Role | Package Surface |
| --- | --- | --- |
| **Calypso** | Static AST discovery, docstrings, views, Mermaid import, and compact LLM grounding packet | `repo_atlas.calypso` |
| **Dione** | Blueprint AST-grounding validation, density gates, style linting, closed `AtlasBrief`, and declarative `AtlasSession` | `repo_atlas.dione` |
| **Maia** | Editorial design profiles (`yggdrasil`, `parchment`, `claude-editorial`, `cool-editorial`, custom), 6-tab HTML, and SVG/PNG exports | `repo_atlas.maia` |
| **Hesperia** | Standalone dual-backend agent (local CLI subscriptions + AWS Bedrock Strands / AgentCore), secret-redacted file reader (Bedrock backend; local CLIs read files directly), and publishers | `repo_atlas.hesperia` |

## Documentation

Structured following [The Good Docs Project](https://www.thegooddocsproject.dev/template) templates:

- **[Examples](examples/README.md):** Sample diagrams and artifacts collected across repositories, profiles, and output targets.
- **[Quickstart](docs/quickstart.md):** Install Atlas and generate your first architecture atlas in under 5 minutes.
- **[Architecture & Concepts](docs/architecture.md):** How Calypso, Dione, Maia, and Hesperia work together, security invariants, and design principles.
- **[How-To Guides](docs/how-to-guides.md):** Task-focused guides for company design profiles, doc/slide image export, session iterations, Mermaid import, and CI drift gates.
- **[CLI & API Reference](docs/cli-and-api-reference.md):** Complete reference for every `atlas` command, flag, repository config file, environment variable, and Python facade.
- **[Hosting on AWS Bedrock & AgentCore](docs/HOSTING-AGENTCORE.md):** Deploy Hesperia with AWS Strands, IAM permissions, and `agentcore_handler`.
- **[Troubleshooting](docs/troubleshooting.md):** Solutions for common validation, browser export, authentication, and path errors.
- **[Roadmap](docs/ROADMAP-AND-ARCHITECTURE.md):** Delivered milestones and planned future extensions (multi-language analyzers, S3/PR publishers).
- **[Contributing & Coding Style](CONTRIBUTING.md):** Python style standards (Google, Stanford, PEP 484, PEP 257) and local `ruff`, `black`, and `mypy` checks.
- **[Brand & Logo Assets](docs/logo/README.md):** Light, dark, small, and one-ink SVG/PNG logo variants and usage rules.

## Running tests

```bash
python -B -m unittest discover -s tests
```
