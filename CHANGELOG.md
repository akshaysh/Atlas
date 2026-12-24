# Changelog

## 0.1.0

The first version.

- **Analysis:** reads Python repositories without running them. Finds modules, imports, cycles, HTTP and command-line entrypoints, and respects `.gitignore`.
- **Report:** one offline HTML file with the tabs Architecture, Flow, Code Map, Areas, Health and Index; also Mermaid and JSON.
- **Blueprints:** `.atlas-arch.json` describes the architecture and the flow. `validate-arch` checks it against the code, and `import-mermaid` makes one from a flowchart.
- **Declared omissions:** a blueprint can state what it leaves out (`omitted`), which rules hold (`guarantees`), how an approval can be skipped (`bypass`), who does a step (`actor`), whether it can fail (`can_fail`) and who wrote it (`written_by`). `validate-arch` warns if there is no `omitted` list. With one, it refuses steps that do not say how they fail and approvals that do not say how they can be skipped. It also warns about a box for over 30% of the code. Blueprints without the new fields still load and render as before, but can get these two new warnings, which fail `--strict`.
- **Paths and detail charts:** a blueprint can name up to four paths through the system (`paths`, and `path` on each arrow), and move what happens in a busy step into a chart of its own (`details` in the `flow`, and `opens` on the step). `validate-arch` checks both, and applies the rules for the flow to each detail chart. It also warns about a flow chart with more than 16 nodes (`crowded-flow`), which can make `--strict` fail for a blueprint without the new fields.
- **Drawn paths:** each path has its own color and line style in all diagrams, a dot where an arrow starts, and its name in the legend. Design profiles can set the colors with `path_1` to `path_4`; Atlas warns about colors that are too weak or too much alike. Detail charts are in the Flow tab of `report.html`, in `flowchart-2.svg` and so on, and in `report.md` and `graph.json`. In the report, pointing at a box fades the arrows that do not touch it.
- **Notes on every export:** `architecture.svg` and `flowchart.svg`, and the images of them, have a legend, what is left out, what can be bypassed (such a box has a `*` after its title), the guarantees, the import loops, the note of the flow, and one line that says who wrote the blueprint, what was checked and for which commit. `report.html` shows the same below each diagram, and `report.md` has the new section "What the diagrams leave out". The legend is always complete. Figures for documents get higher by this; slides keep their size, and leave off bypasses last.
- **Advice:** `too-many-edges` no longer fails `--strict`. It is advice, for more than 1.5 edges per node.
- **Architecture diff:** `atlas diff` compares two commits, or a commit and the working tree.
- **Output folder:** commands that write a folder use `atlas-out` in the current directory, unless `--out` names another.
- **Images:** SVG, PNG and JPEG for documents and slides.
- **Design profiles:** four presets, company profiles, `check-style`, and `check-layout` for the geometry of the diagrams.
- **Sessions:** refine a report step by step without editing it.
- **Agent:** has Claude Code, Codex or Amazon Bedrock write the blueprint, then checks and repairs it. The agent has to account for bypasses, failures and what it leaves out: a blueprint without an `omitted` list, or with an unexplained failure or bypass, goes back for repair, and the run fails if no round gets it right. The result says `"written_by": "agent"`, and the summary has the number of omissions. It can run on Bedrock AgentCore.
