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

![Three boxes joined by import counts](examples/atlas-no-blueprint/architecture.png)

**With a blueprint**, a small JSON file that you or an AI agent writes, it draws the real architecture:

![Atlas's own architecture, with callers, agent, checks, rendering and outputs](examples/atlas/architecture.png)

Both show this repository. Atlas checks a blueprint against the code before you publish it, and again in CI.

To have Claude Code or Codex write the blueprint, using the subscription you are signed in to:

```bash
atlas agent path/to/your-repo --out ./atlas-out --backend claude-cli
```

> **Privacy:** `atlas agent` sends source code to the model provider. With `claude-cli` and `codex-cli`, files are read directly and secrets in them are **not** redacted. Do not use them on a checkout that holds secrets. [What each backend protects](docs/architecture.md#security--trust-boundaries)

## Who it is for

- **Architects and leads:** diagrams for design docs, slides and reviews, all in one style.
- **Developers:** find who uses a file, import cycles, very large files, and files that nothing seems to use.
- **Platform teams:** one company style for every repository, and a CI check that needs no AI.

## Requirements

- Python 3.12 or newer. Atlas has no other required dependencies.
- For PNG and JPEG images: Microsoft Edge or Google Chrome. SVG needs neither.
- For `atlas agent`: [Claude Code](https://docs.anthropic.com/en/docs/claude-code) or the Codex CLI, signed in; or Amazon Bedrock with `pip install -e ".[strands]"`.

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
