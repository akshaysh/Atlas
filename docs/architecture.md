<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Architecture & Concepts

How Atlas works inside, and what it protects. You do not need this to use Atlas; for that, see [Using Atlas](using-atlas.md).

## Core problem Atlas solves

Codebase diagrams typically fail in one of two ways:

1. **Pure static tools** dump raw import graphs and file trees that are useful to developers navigating code, but too noisy for architects or leadership trying to understand system boundaries and runtime flow.
2. **Pure LLM diagram prompts** produce inconsistent aesthetics across models, drift from the real codebase, and cannot be verified deterministically in CI.

Atlas bridges both by separating **semantic code evaluation** (structured JSON data only) from **deterministic AST grounding and visual rendering**.

## The four subsystems

```text
Atlas (CLI & Public API)
 ├── Survey       — Static AST discovery, docstrings, views, Mermaid import, LLM context packet
 ├── Datum        — AST-grounded blueprint validator, density gates, style linter, brief & session
 ├── Folio        — Design language profiles, 6-tab HTML viewer, SVG & 2x PNG/JPEG exports
 └── Cartographer — Standalone dual-backend agent (local CLI subscriptions | AWS Bedrock Strands)
```

### Survey — Discovery & Grounding (`atlas.survey`)
- Parses Python files statically via stdlib `ast` (**never imports or executes target repository code**).
- Respects root and nested `.gitignore` files and skips hidden/virtual-environment folders.
- Extracts module dependencies, strongly connected cycles, HTTP/CLI entrypoints, line counts, and first-line module docstrings.
- Produces a JSON packet of facts for the model (`build_llm_context`), usually 15–25 KB, of which the JSON Schema is about 12 KB. It contains exact valid area names, top connections, entrypoints, external signals, and the blueprint JSON Schema.

### Datum — Validation, Linting & State (`atlas.datum`)
- **`validate_arch_spec`:** Verifies `.atlas-arch.json` blueprints against the real AST before rendering:
  - *Hard errors:* Schema violations, internal nodes referencing unknown area names, orphan nodes, more than one `focal` node, missing `start`/`end` in flow, or `decision` diamonds with fewer than 2 labeled outgoing branches. An omission or guarantee that names an unknown node or location is an error as well, and so is an arrow without a path in a blueprint that has `paths`, or a detail chart that no step opens.
  - *Hard errors of a blueprint with an `omitted` list:* Flow steps that do not say how they fail (`unexplained-failure`), and `GATE`/`REVIEW` nodes or steps of a person that do not say how they can be skipped (`undeclared-bypass`).
  - *Quality warnings (enforced under `--strict`):* Missing return path on external actors, `GATE`/`REVIEW` nodes without verdict/feedback paths, unmapped major areas (>10% of lines), edges between areas that no import connects (`unbacked-edge`; edges of the kind `async` are exempt), overlong titles, subtitles and labels, crowded architecture blueprints (>12 nodes or >4 nodes in one column), no `omitted` list (`undeclared-omissions`), one box for more than 30% of the lines (`oversized-box`), flow charts with more than 16 nodes (`crowded-flow`), an arrow for both a success and a failure (`mixed-outcome`), a `bypass` that starts by denying one (`unclear-bypass`), and, with an `omitted` list, boxes of the automatic area `Other` (`catch-all-area`).
  - *Advice (never makes a blueprint invalid):* More than 1.5 edges per node (`too-many-edges`).
  - [All rules](file-formats.md#what-the-check-reports)
- **`lint_artifact` (`check-style`):** Deterministically audits HTML/SVG/CSS files for external network assets (scripts, images, frames, fonts, CSS URLs), forbidden shadows/filters, and off-palette colors (hex, `rgb()`, named; `hsl()` and similar functions are always reported).
- **`check_layout` (`check-layout`):** Measures the drawn diagrams: boxes that overlap or are out of the frame, lines through boxes, labels that are cut off, text that is too small to read (`small-text`), and arrows of the architecture or of a flow chart that cross more than once per arrow (`many-crossings`).
- **`AtlasBrief` & `AtlasSession`:** Closed 4-field intake (`audience`, `target`, `scope`, `design`) and append-only revision history (`rev-1`, `rev-2`, …) that store declarative refinements instead of patching generated HTML.

### Folio — Editorial Rendering & Design Language (`atlas.folio`)
- **Design Profiles (`.atlas-design.json`):** Semantic token palettes (`paper`, `surface`, `ink`, `muted`, `accent`, `focus`, `structure`, `danger`, and `path_1` to `path_4` for the paths of a blueprint), light/dark modes, typography, and layout rules. Built-in presets are `yggdrasil` (default), `parchment`, `claude-editorial`, and `cool-editorial`. Projects can inherit a company profile via `"extends"` and override only accent colors or project title/subtitle.
- **Six question-driven views:**
  - *Architect & leadership views:* **Architecture** (landscape 5-column left-to-right diagram with zones, role badges, orthogonal pill-labeled edges, and swatch legend) and **Flow** (shape-carries-type flowchart with ovals, rectangles, decision diamonds, and retry/stop branches, with a detail chart for each busy step that has one). If the blueprint names paths, each has its own color and line in both views.
  - *Developer views:* **Code Map** (component-to-code overview with capped Foundations), **Areas** (region view: callers, files + docstrings, dependencies), **Health** (tangles, parse errors, large files, apparently unused files), and **Index** (searchable file and import table).
- **Notes on every export:** Figures and reports say what a diagram leaves out, which approvals can be bypassed, who wrote the blueprint, whether it passed the check, and the commit.
- **Machine-friendly backup:** `report.md` always emits clean, unadorned Mermaid without theme directives so GitHub, editors, and coding agents can consume it directly.

### Cartographer — Standalone Dual-Backend Agent (`atlas.cartographer`)
- Orchestrates the closed loop: `get_context` → LLM blueprint generation → `validate_arch --strict` and a check that the figures can be read (up to `max_repair_rounds` self-repairs) → `build_atlas` → `check_style` → artifact publication → session persistence.
- A figure that stays hard to read gets a notice and does not fail the run. A later blueprint that dropped over a quarter of its failures and bypasses does not replace an earlier one.
- **Local subscription backends (`claude-cli`, `codex-cli`):** Run non-interactively in read-only mode on your existing CLI login while stripping metered API key environment variables.
- **Hosted AWS backend (`bedrock-strands`):** Lazily imports AWS Strands under the optional `[strands]` extra, authenticates via AWS IAM role or `AWS_PROFILE`, and exposes `agentcore_handler` for Amazon Bedrock AgentCore Runtime.

## Security & Trust Boundaries

1. **Static analysis only:** Target repositories are treated as untrusted input—parsed via `ast`, never imported or executed. Git reads the commit, and the snapshots of `atlas diff`, with the filters, hooks and file system monitor of the repository switched off and without the network.
2. **Untrusted text escaping & CSS injection defense:** All repository paths, labels, docstrings, and profile tokens are validated and HTML-escaped.
3. **Secret handling depends on the backend:**
   - *Every backend:* The static context packet, the validation feedback, and `--feedback` text are redacted before they reach a model, and the blueprint and artifacts are redacted again before publishing.
   - *`bedrock-strands`:* The model reads files only through `cartographer.tools.read_repo_file`, which blocks path traversal, symlinks/reparse points, binary files, git-ignored files, and sensitive names (`.env`, `.npmrc`, `.netrc`, `id_rsa`, `*.pem`, `*.key`, `*credentials*`, `secrets.yaml`, `*.tfstate`, and similar), enforces `max_file_reads`, and redacts common key, token, and password formats.
   - *`claude-cli` and `codex-cli`:* The CLI reads files **directly**, so their content is **not redacted**, git-ignored files and paths that the session excludes are not blocked (excluded paths are only left out of the context, the checks and the reports), and `max_file_reads` is only an instruction to the model. Claude Code gets `Read` deny rules for the same sensitive names, which it also applies to its Grep and Glob tools on a best-effort basis (`Grep(path)` rules have no effect). Codex has no such rules, only its read-only sandbox. Do not use these backends on a checkout that holds secrets you would not send to the provider.
   - Redaction matches known patterns and cannot recognize every secret. For example, an unquoted password is only found after an upper-case name, as in `DB_PASSWORD=...`, and not in YAML or as `password=...`, which looks like code.
4. **No static API keys:** Local CLI backends strip metered API key environment variables; the Bedrock backend uses IAM/profiles and refuses `AWS_BEARER_TOKEN_BEDROCK`.
5. **Safe output publishing:** `LocalDirPublisher` refuses symlinked or hard-linked targets, prevents session-file overwrite collisions, and writes atomically via temporary files and replace.
