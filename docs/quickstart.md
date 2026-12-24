<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Quickstart

Generate a 6-tab interactive architecture atlas and 2× PNG figures for any Python repository in a few minutes.

## Before you begin

- Install **Python 3.12+**.
- Clone or check out Atlas locally.
- *(Optional)* For standalone AI blueprint generation (`atlas agent`), sign in to the `claude` or `codex` CLI locally, or configure an AWS profile for Bedrock.

## 1. Install Atlas

From the root of the Atlas repository:

```bash
pip install -e .
```

Verify the installation:

```bash
atlas --version
```

## 2. Generate a zero-config atlas

Point Atlas at any Python repository:

```bash
atlas path/to/your-repo --out ./atlas-out
```

Atlas writes three files to `./atlas-out`:

- `report.html` — self-contained offline 6-tab viewer (`Architecture`, `Flow`, `Code Map`, `Areas`, `Health`, `Index`)
- `report.md` — clean, unadorned Mermaid diagrams for Markdown viewers and coding agents
- `graph.json` — deterministic static AST graph

Open `./atlas-out/report.html` in a browser. Click any internal card in **Architecture** or **Code Map** to jump directly to its files and callers in **Areas**.

## 3. Generate executive Architecture and Flow diagrams with the agent

Static AST analysis captures imports and file structure, while the standalone agent (**Hesperia**) reads key files to capture external actors, isolation boundaries, decision gates, and retry loops.

Run the agent using your local Claude or Codex subscription (API keys in your environment are stripped automatically):

```bash
atlas agent path/to/your-repo \
  --out ./atlas-out \
  --backend claude-cli \
  --target design-doc \
  --session-file ./atlas-out/session.json
```

Atlas automatically:
1. Builds a compact AST grounding packet (`Calypso`).
2. Evaluates key files and drafts a structured JSON blueprint (`Hesperia`).
3. Validates AST grounding, density limits, and decision branches (`Dione`), self-repairing if needed.
4. Renders `report.html`, `report.md`, `architecture.svg`, `flowchart.svg`, and 2× `architecture.png` / `flowchart.png` (`Maia`).
5. Verifies zero design-language violations (`check-style`).

## 4. Refine the output with feedback

Never edit `report.html` directly. Pass feedback to the saved session so Atlas updates the declarative blueprint and re-renders cleanly:

```bash
atlas agent path/to/your-repo \
  --out ./atlas-out \
  --backend claude-cli \
  --target design-doc \
  --session-file ./atlas-out/session.json \
  --feedback "Show the retry loop between review and build"
```

## 5. Verify style compliance

Check any generated HTML or SVG artifact against a design profile. The default is `yggdrasil`; if the report uses another one, name it with `--design`:

```bash
atlas check-style ./atlas-out/report.html
```

A clean artifact exits with status `0`.

## Next steps

- Create a shared company or project visual profile: [How-To Guides](how-to-guides.md#standardize-diagrams-with-a-design-profile).
- Learn how the four subsystems work together: [Architecture & Concepts](architecture.md).
- Deploy Atlas on AWS Bedrock and AgentCore: [Hosting on AWS Bedrock & AgentCore](HOSTING-AGENTCORE.md).
