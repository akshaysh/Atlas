<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Quickstart

Make your first report in a few minutes. You need Python 3.12 or newer and any Python repository.

## 1. Install Atlas

```bash
git clone https://github.com/akshaysh/Atlas.git
cd Atlas
pip install -e .
atlas --version
```

## 2. Make a report

```bash
atlas path/to/your-repo --out ./atlas-out
```

Atlas only reads your repository. It writes three files to `./atlas-out`:

- `report.html`: the report, one file that works offline
- `report.md`: the same diagrams as Mermaid, for GitHub, editors and coding agents
- `graph.json`: every module, import and entrypoint, for scripts

Open `report.html` in a browser. Click a box in **Architecture** or **Code Map** to see its files and who uses them.

The Architecture diagram is simple at this point, because it is drawn from imports alone. The next step improves it.

## 3. Get a real architecture diagram

A **blueprint** tells Atlas what the parts of your system do. Claude Code or Codex can write one for you. Sign in to its command line first.

> **Privacy:** the command line reads your files directly and sends what it reads to the provider. Secrets in those files are **not** redacted. Do not use this step on a checkout that holds secrets.

```bash
atlas agent path/to/your-repo --out ./atlas-out --backend claude-cli --session-file ./atlas-out/session.json
```

Use `--backend codex-cli` for Codex. API keys in your environment are ignored, so your subscription is used. Atlas checks the blueprint against your code, asks for repairs if needed, and writes the report again.

To write a blueprint yourself, see [File formats](file-formats.md#blueprint-atlas-archjson).

## 4. Ask for a change

Do not edit `report.html`: the next run replaces it. Say what to change instead:

```bash
atlas agent path/to/your-repo --out ./atlas-out --backend claude-cli --session-file ./atlas-out/session.json --feedback "Show the retry loop between review and build"
```

## 5. Keep the blueprint

Copy the finished blueprint into your repository and commit it. From then on, plain `atlas` uses it, with no AI:

```bash
cp ./atlas-out/atlas-arch.json path/to/your-repo/.atlas-arch.json
atlas path/to/your-repo --out ./atlas-out
```

## Next

- [Using Atlas](using-atlas.md): read the report, make images, and keep diagrams up to date
- [How-to guides](how-to-guides.md): company styles, Mermaid import, CI
