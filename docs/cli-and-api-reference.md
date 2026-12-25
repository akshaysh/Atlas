<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# CLI & API Reference

Every command, option, environment variable and Python function. For guidance, see [Using Atlas](using-atlas.md). The `atlas` command runs `atlas.cli:main`.

---

## CLI Commands

### `atlas <target_repo> [--out <dir>]`
Analyze a Python repository and write `graph.json`, `report.md`, and `report.html` (plus `architecture.svg`, `flowchart.svg`, `flowchart-2.svg` and so on for detail charts, and PNGs when `--target` is `design-doc` or `slides`).

| Option | Values / Type | Default | Description |
| --- | --- | --- | --- |
| `--out DIR` | path | `./atlas-out` | Output directory for generated artifacts, relative to the current directory |
| `--audience` | `executive`, `architect`, `maintainer` | brief or `architect` | Controls visible tabs and detail density |
| `--target` | `web`, `design-doc`, `slides`, `agent` | brief or `web` | Target medium and figure dimensions |
| `--scope` | `package`, `full-repo`, `area:<name>` | brief or `package` | Limits primary views to main package, full repo, or one area |
| `--design` | preset or JSON path | brief → `.atlas-design.json` → `yggdrasil` | Built-in preset (`yggdrasil`, `parchment`, `claude-editorial`, `cool-editorial`) or profile JSON (conflicts with `--design-ref`) |
| `--catalog SOURCE` | dir or `s3://...` | `ATLAS_CATALOG_SOURCE` | Optional internal artifact catalog (local directory or S3 prefix) shared with Compass |
| `--design-ref REF` | `ns/name@x.y.z` | none | Resolve a versioned `design.system` profile from `--catalog` (fails closed; never falls back to `yggdrasil`) |
| `--expected-design-sha256 HEX` | 64-hex SHA-256 | none | Pin the exact bundle digest of `--design-ref` |
| `--brief PATH` | JSON path | `<repo>/.atlas-brief.json` | Closed 4-field brief file |
| `--max-depth N` | integer ≥ 0 | `4` | Max call-trace depth for flow discovery |
| `--detail` | `overview`, `standard` | `overview` | File listing level on Code Map cards |
| `--expand AREA` | area name (repeatable) | `[]` | Expand all files of named area(s) on Code Map |
| `--version` | flag | — | Print the version and exit |

---

### `atlas agent <target_repo> [--out <dir>]`
Have an AI agent write the blueprint. It sends source code to the model provider; see [what each backend protects](architecture.md#security--trust-boundaries). The command builds the facts about the repository, has the model read key files and write a blueprint, checks and repairs it, renders the reports, checks their style, writes them, and then saves the session. The blueprint has to list [what it leaves out](file-formats.md#what-is-left-out), and always gets `"written_by": "agent"`. The command prints the number of omissions, which is `summary.omitted` with `--json`.

Each round, the figures are drawn in memory for the target, or as for `design-doc` if it has none. `small-text` and `many-crossings` of [`check-layout`](#atlas-check-layout-file---strict---json) and `crowded-flow` go back to the agent with the other warnings, within the same number of rounds. They never fail a run: a figure that stays hard to read gets a notice with the rule and its file name (`summary.notices`). A later blueprint that dropped over a quarter of its statements about failures and bypasses does not replace an earlier one.

| Option | Values / Type | Default | Description |
| --- | --- | --- | --- |
| `--out DIR` | path | `./atlas-out` | Output directory (must not be a symlink/junction) |
| `--backend` | `claude-cli`, `codex-cli`, `bedrock-strands` | config/env or `claude-cli` | LLM backend runtime |
| `--profile DIR` | path | config/env | Login folder of the Claude or Codex CLI (`CLAUDE_CONFIG_DIR` / `CODEX_HOME`), outside the repository. Not a design profile: that is `--design`. |
| `--audience`, `--target`, `--scope`, `--design` | same as main command | session → brief → defaults | Closed brief overrides |
| `--session-file PATH` | JSON path | none | Persists/resumes `AtlasSession` revisions (must not collide with output artifact names) |
| `--feedback TEXT` | string | none | Refinement instructions applied to the blueprint/session |
| `--write-blueprint` | flag | off | Also write the validated blueprint to `<target_repo>/.atlas-arch.json` |
| `--json` | flag | off | Print structured `AgentRunResult` JSON to stdout |

---

### `atlas context <target_repo> [--json]`
Print the facts for writing a blueprint: the project, area names, top connections, entrypoints and external signals. `--json` prints more detail and the JSON Schema of the blueprint.

### `atlas validate-arch <target_repo> [--arch FILE] [--strict] [--json]`
Validate an `.atlas-arch.json` blueprint against the code. Exits `0` if valid, `1` if invalid.
- `--arch FILE`: Blueprint file to check (default: `<target_repo>/.atlas-arch.json`).
- `--strict`: Exit `1` for warnings too. [All rules and how to fix them](file-formats.md#what-the-check-reports)

### `atlas export-images <target_repo> [--out <dir>]`
Export standalone `architecture.svg`, `flowchart.svg`, and `flowchart-2.svg` and so on for detail charts (and 2× PNG or JPEG images when Edge or Chrome is installed).
- `--format`: `svg`, `png`, or `jpeg`
- `--target`: `design-doc` (`1200px` wide) or `slides` (`1600×900`, `16:9`)
- `--theme`: `light` *(default)* or `dark`
- `--scale`: `2` *(default)* for sharp PNG or JPEG images, or `1` for small previews
- `--design`: preset name or profile JSON path

### `atlas init-profile <path> [--name NAME] [--extends PRESET|PATH]`
Write a starter `.atlas-design.json` profile extending a built-in preset or company profile.

### `atlas export-style [--out <dir>] [--design PRESET|PATH] [--catalog SOURCE --design-ref REF]`
Write a model-agnostic style kit (`tokens.css`, `STYLE-GUIDE.md`, `profile.json`) for the selected profile or catalog `design.system` artifact.

### `atlas check-style <file> [--design PRESET|PATH] [--catalog SOURCE --design-ref REF] [--json]`
Audit an HTML, SVG, or CSS file against a design profile (`no-external-assets`, `no-shadows`, `palette-compliance`). The default profile is `yggdrasil`, not the `.atlas-design.json` of a repository: pass that with `--design`, or use `--catalog` + `--design-ref`. Exits `0` on 0 violations, `1` otherwise.

### `atlas catalog <validate|publish|block|list>`
Manage versioned `design.system` bundles in an optional shared internal catalog (local directory or `s3://<bucket>[/<prefix>]`, compatible with Compass's catalog format):
- `atlas catalog validate <dir> [--catalog SOURCE]`: validate `manifest.toml`, `design.json`, secret hygiene, and parent `extends` chain; print canonical SHA-256.
- `atlas catalog publish <dir> --catalog SOURCE`: resumable upload of immutable bundle files (`If-None-Match: *` on S3) followed by conditional `index.json` commit (`If-Match` ETag).
- `atlas catalog block <ref> --catalog SOURCE --status-code CODE --status-message MSG`: mark `<ref>` `blocked` in `index.json` and list any active dependants.
- `atlas catalog list --catalog SOURCE [--kind KIND] [--include-blocked]`: list catalog entries.

Catalog environment variables: `ATLAS_CATALOG_SOURCE` (fallback for `--catalog`), `ATLAS_CATALOG_REGION` and `ATLAS_CATALOG_ALLOWED_REGIONS` (required for S3), and optional `ATLAS_CATALOG_BUCKET_OWNER` (12-digit AWS account ID).

### `atlas check-layout <file> [--strict] [--json]`
Check the diagrams in a `report.html` or an SVG file for boxes that overlap, lines through boxes, text that does not fit or is too small to read, and arrows in a tangle. Exits `1` for errors, and with `--strict` for warnings too.

| Rule | Level | Found when |
| --- | --- | --- |
| `box-overlap`, `out-of-frame` | error | A box lies on another one, or something is outside of the drawing |
| `edge-crosses-node`, `pill-overlap`, `label-overflow` | warning | A line runs through a box, a label lies on something, or a text is cut off or does not fit |
| `small-text` | warning | The smallest text is under 7.5 px high when the figure is shown 1600 px wide, or at its own size if it is narrower. On a slide, it is the size on the slide. An SVG for `design-doc` is 1200 px wide. |
| `many-crossings` | warning | The arrows of a flow chart or of the architecture cross each other more than once per arrow on average. Arrows that only touch or share an end do not count. |

`--json` also has `lines`: the number of `arrows` and of `crossings` of each diagram but the Code Map. [How to fix `small-text` and `many-crossings`](troubleshooting.md#check-layout-reports-small-text-or-many-crossings)

### `atlas diff <repo> <base_ref> [head_ref]`
Compare the architecture at two Git commits, branches or tags: areas, modules, imports between areas, and import cycles. Without `head_ref`, the base is compared with your working tree. The repository is only read. Git filters and downloads of missing files are switched off, because the settings of a repository could use them to run programs. This needs Git 2.31 or newer.
- `--format`: `md` *(default, with a Mermaid diagram)*, `html`, or `json` (also `--json`)
- `--out FILE`: write the report to a file instead of printing it
- `--scope`: `package` *(default)*, or `full-repo` to include tests and docs
- `--design`: preset name or profile JSON path, for `html` only
- `--fail-on-new-cycles`: exit `1` if the head has import cycles that the base does not have

### `atlas import-mermaid <file.mmd> [--out PATH] [--mode auto|arch|flow]`
Convert a standard Mermaid `flowchart` / `graph` file into a blueprint. The boxes are not connected to areas of the code yet; [how to do that](how-to-guides.md#import-a-mermaid-flowchart).

### `atlas session <start|refine|export>`
Change a report step by step, without AI. `--feedback` is only kept as a note; the other options change the report. For the targets `design-doc` and `slides`, `start` and `refine` also write the figures:
- `atlas session start <repo> [--out <dir>] [--session-file PATH] [--audience ...] [--target ...] [--scope ...] [--design ...]`
- `atlas session refine <session_file> --feedback TEXT [--out <dir>] [--audience ...] [--target ...] [--scope ...] [--design ...] [--exclude PATH] [--rename OLD=NEW] [--focus AREA]`
- `atlas session export <session_file> --repo <dir>`

---

## Repository & Working-Directory Configuration Files

All files are optional. [File formats](file-formats.md) explains each, with examples. The first five are auto-discovered at the target repository root; `.atlas-agent.json` is auto-discovered in the **current working directory**:

| File | Location | Purpose |
| --- | --- | --- |
| `.atlas-brief.json` | Target repo root | Default closed brief (`audience`, `target`, `scope`, `design`) |
| `.atlas-design.json` | Target repo root | Project or company visual design profile (supports `"extends"`) |
| `.atlas-arch.json` | Target repo root | Architecture (`zones`, `nodes`, `edges`) and `flow` blueprint |
| `.atlas-areas.json` | Target repo root | Optional manual grouping of repository paths into named Code Map areas |
| `.atlas-story.json` | Target repo root | Title, one-sentence summary, the rows and roles on the Code Map, and simple steps for the Flow tab |
| `.atlas-agent.json` | Current working directory | Default Cartographer agent settings (`backend`, `profile`, `bedrock_model_id`, `aws_region`, `aws_profile`, `max_repair_rounds`, `max_file_reads`, `timeout_seconds`) |

---

## Environment Variables

| Variable | Used By | Purpose |
| --- | --- | --- |
| `ATLAS_BACKEND` | `atlas agent` | Overrides `backend` (`claude-cli`, `codex-cli`, `bedrock-strands`) |
| `ATLAS_PROFILE` | `atlas agent` | Overrides local CLI config directory (`CLAUDE_CONFIG_DIR` / `CODEX_HOME`) |
| `ATLAS_BEDROCK_MODEL` | `atlas agent` | Overrides Amazon Bedrock model / inference profile ID |
| `AWS_REGION` | `atlas agent` | AWS region for `bedrock-strands` |
| `AWS_PROFILE` | `atlas agent` | Local AWS profile for `bedrock-strands` (leave unset on AWS compute) |
| `ATLAS_BROWSER` | PNG and JPEG images | Explicit path to Microsoft Edge or Google Chrome binary for PNG rasterization |

---

## Python Facade APIs

Import from these four modules. They never print, ask for input or exit. [What each one does](architecture.md#the-four-subsystems)

```python
from atlas.folio import build_atlas

files = build_atlas("path/to/repo")  # {"graph.json": ..., "report.md": ..., "report.html": ...}
```


| Facade | Key Exports |
| --- | --- |
| `atlas.survey` | `analyze_repo`, `RepoGraph`, `build_map`, `SystemMap`, `build_atlas_views`, `build_llm_context`, `import_mermaid`, `diff_repo_refs`, `ArchDiff`, `AreaDelta`, `render_diff_markdown`, `render_diff_html` |
| `atlas.datum` | `validate_arch_spec`, `ArchValidationResult`, `ArchValidationIssue`, `check_layout`, `LayoutReport`, `LayoutIssue`, `AtlasBrief`, `load_brief`, `AtlasSession`, `create_session`, `refine_session`, `save_session`, `load_session`, `export_repo_config`, `lint_artifact`, `lint_file`, `StyleViolation` |
| `atlas.folio` | `DesignProfile`, `load_profile`, `BUILTIN_PRESETS`, `DEFAULT_PRESET`, `render_tokens_css`, `render_style_guide_md`, `build_architecture_diagram`, `render_architecture_panel`, `build_flowchart`, `render_flowchart_panel`, `render_html`, `render_markdown`, `build_atlas`, `export_static_artifacts`, `resolve_svg_standalone` |
| `atlas.cartographer` | `AgentConfig`, `load_agent_config`, `AtlasToolset`, `read_repo_file`, `redact_secrets`, `LocalCLIBackend`, `InMemoryPublisher`, `LocalDirPublisher`, `run_atlas_agent`, `AgentRunResult`, `AgentRunError`, `AgentAnswerError`, and the protocols `AgentBackend` and `ArtifactPublisher` (`StrandsBedrockBackend` and `agentcore_handler` in `atlas.cartographer.strands_backend`) |
