# Changelog

## 0.1.0

The first version.

- **Analysis:** reads Python repositories without running them. Finds modules, imports, cycles, HTTP and command-line entrypoints, and respects `.gitignore`.
- **Report:** one offline HTML file with the tabs Architecture, Flow, Code Map, Areas, Health and Index; also Mermaid and JSON.
- **Blueprints:** `.atlas-arch.json` describes the architecture and the flow. `validate-arch` checks it against the code, and `import-mermaid` makes one from a flowchart.
- **Architecture diff:** `atlas diff` compares two commits, or a commit and the working tree.
- **Output folder:** commands that write a folder use `atlas-out` in the current directory, unless `--out` names another.
- **Images:** SVG, PNG and JPEG for documents and slides.
- **Design profiles:** four presets, company profiles, `check-style`, and `check-layout` for the geometry of the diagrams.
- **Sessions:** refine a report step by step without editing it.
- **Agent:** has Claude Code, Codex or Amazon Bedrock write the blueprint, then checks and repairs it. It can run on Bedrock AgentCore.
