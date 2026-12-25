<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/atlas-logo-dark.svg">
    <img src="logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Troubleshooting

Common errors and how to fix them. For any other message of `validate-arch`, see [what the check reports](file-formats.md#what-the-check-reports).

---

## The Architecture tab is too simple, or ignores the agent's blueprint

**Cause:** Without `.atlas-arch.json` in the repository, Atlas draws only what the imports show. `atlas agent` writes its blueprint to the `--out` directory, where plain `atlas` does not look.

**Resolution:** Copy `<out>/atlas-arch.json` to `<repo>/.atlas-arch.json`, or [write a blueprint](file-formats.md#blueprint-atlas-archjson).

---

## `session refine` does not change the report

**Cause:** `--feedback` is only a note there, as no AI is involved.

**Resolution:** Add an option that changes something, such as `--rename`, `--focus`, `--exclude` or `--audience`, or give the feedback to `atlas agent`.

---

## `file ... is in no area of .atlas-areas.json`

**Cause:** A new file is not covered by the areas file, which has to name every file in its scope.

**Resolution:** Add the file, or its folder with a `/` at the end, to the `paths` of an area.

---

## `unknown preset or missing profile file` in CI

**Cause:** `.atlas-design.json` extends a file outside of the repository, which CI does not check out.

**Resolution:** Copy that profile into the repository and change `extends`. See [Use one company style](how-to-guides.md#use-one-company-style).

---

## PNG files are not generated (only `.svg` files appear)

**Symptom:** Running `atlas <repo> --out ./out --target design-doc` or `atlas export-images` creates `architecture.svg` and `flowchart.svg`, with a notice that PNGs were skipped.

**Cause:** Atlas uses locally installed Microsoft Edge or Google Chrome to rasterize SVGs at 2× retina without external Python dependencies. No browser binary was found in standard paths.

**Resolution:**
1. Install Microsoft Edge or Google Chrome, **or** point `ATLAS_BROWSER` to an existing Chromium-based binary:
   ```bash
   export ATLAS_BROWSER=/path/to/chrome           # Bash
   $env:ATLAS_BROWSER = "C:\path\to\chrome.exe"   # PowerShell
   ```
2. Re-run `atlas export-images <repo> --out ./out --format png`.

---

## `validate-arch --strict` fails with `too-many-nodes` or `crowded-column`, or advises `too-many-edges`

**Symptom:** `atlas validate-arch <repo> --strict` exits `1` reporting architecture density or column stacking warnings.

**Cause:** Blueprints with more than 12 nodes or more than 4 nodes stacked in one column shrink typography in landscape layouts. More than 1.5 edges per node can tangle, but `too-many-edges` is only advice: it never makes a blueprint invalid, not with `--strict` either.

**Resolution:**
- Group fine-grained classes into **7–11 logical subsystems** in `Architecture` and move step-by-step details into `flow`.
- Assign explicit integer `"column"` values (`0` through `4`) left-to-right on every architecture node, with at most 4 nodes per column.
- For `too-many-edges`, see whether two edges say the same. Never remove one that shows an approval, a bypass, a failure or a write; keep the advice instead.
- When running `atlas agent`, the agent automatically receives these warnings and self-repairs on the next round.

---

## `check-layout` reports `small-text` or `many-crossings`

**Symptom:** `atlas check-layout <file> --strict` exits `1`, or `atlas agent` ends with a notice such as `hard to read: [small-text] flowchart.svg: ...`.

**Cause:** One chart shows too much. The more boxes it has side by side, the smaller its text gets on a page. On a slide, the height counts too. The message gives the size of the text and of the drawing, or how often the arrows cross.

**Resolution:**
- Move a path into a [detail chart](file-formats.md#detail-charts) that a step of the main chart `opens`. About 8 to 14 boxes in the main chart are easy to read, and at most 8 on a slide.
- For `architecture.svg`, move single steps into the `flow`, and use fewer columns or shorter labels of edges. A figure for `design-doc` is 1200 px wide, which is often too narrow for 5 columns: put a caller in the column of its entry point. If its arrows cross too often, put boxes that exchange the most in neighbouring columns, and join arrows that say the same.
- **Never drop** a failure, an approval, a bypass or a write to get rid of the warning. Move it into a detail chart, or list it in [`omitted`](file-formats.md#what-is-left-out).
- `atlas agent` tries this by itself in its repair rounds. If the notice stays, run it again with `--feedback "Move the repair path into a detail chart"`, or allow more rounds with `max_repair_rounds` in `.atlas-agent.json`.

---

## `atlas agent` kept the blueprint of an earlier round

**Symptom:** A notice says `it has only 6 statements about failures and bypasses, where an earlier one had 12`.

**Cause:** The last blueprint was easier to read, but over a quarter of its ways to a stop, omissions of the kinds `failure` and `bypass`, and `bypass` texts were gone. Atlas does not take that for an improvement, and keeps the earlier one.

**Resolution:** Run the agent again with feedback that names the part to move into a detail chart, or edit the blueprint yourself.

---

## `validate-arch` reports `unknown-area` or `unmapped-area`

**Symptom:** Validation fails because a node's `"area"` is not recognized or a major area is missing.

**Cause:** The repository was refactored (an area was renamed or added), or the blueprint invented an area name that does not exist in the AST map.

**Resolution:**
1. Inspect the exact valid area names:
   ```bash
   atlas context <repo> --json
   ```
2. Update `"area"` values in `.atlas-arch.json` to match `areas[].name` verbatim (and omit `"area"` on `kind: "external"` nodes).

---

## `validate-arch` reports `unbacked-edge`

**Symptom:** A warning (an error exit under `--strict`) says that an edge connects two areas, but neither imports the other.

**Cause:** Static analysis found no import between the two areas, in either direction or through areas that the diagram does not show. The edge may be invented, or a handoff that imports cannot show.

**Resolution:**
- If the code does not back the edge up, remove or correct it.
- If a third part calls both, lead the edge through that part.
- If the code hands over at runtime (subprocess, HTTP request, file, queue, callback), give the edge `"kind": "async"`.

---

## `atlas agent` fails with `claude` / `codex` authentication or missing binary

**Symptom:** `atlas agent --backend claude-cli` (or `codex-cli`) exits non-zero reporting the program is not in `PATH` or not signed in, even though `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` is set.

**Cause:** By design, `LocalCLIBackend` strips metered API key environment variables (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, etc.) so local runs never silently bill a metered API key instead of your CLI subscription.

**Resolution:**
1. Install the `claude` or `codex` CLI on an absolute directory in `PATH`.
2. Sign in to your subscription directly via the CLI (`claude` or `codex`), or pass `--profile <config-dir>` pointing to a signed-in config directory outside the target repository.

---

## `bedrock-strands` fails with `AWS_BEARER_TOKEN_BEDROCK is set` or missing Strands

**Symptom:** `atlas agent --backend bedrock-strands` refuses to run with a static-key or missing-package error.

**Cause:**
- Static Bedrock bearer tokens (`AWS_BEARER_TOKEN_BEDROCK`) are refused; Atlas requires IAM roles or `AWS_PROFILE`.
- The optional Strands dependency is not installed in the active environment.

**Resolution:**
1. Install the optional extra:
   ```bash
   pip install ".[strands]"
   ```
2. Unset `AWS_BEARER_TOKEN_BEDROCK` and authenticate via `aws sso login --profile <name>` (`export AWS_PROFILE=<name>`) locally, or an IAM execution role on AWS compute.

---

## `read_repo_file` or `LocalDirPublisher` refuses a path

**Symptom:** An agent run or export refuses a file or output directory citing symlinks, reparse points, hard links, sensitive filenames, or session collisions.

**Cause:** Atlas enforces strict filesystem boundaries on untrusted repositories and output directories:
- `.env`, `*.pem`, `*.key`, `*credentials*`, binary files, and symlinks/reparse points are never read by the agent.
- `--out` cannot be a symlink or junction, and existing output files cannot be hard-linked outside `--out`.
- `--session-file` cannot point to a generated artifact filename (such as `atlas-arch.json` or `graph.json`) inside `--out`.

**Resolution:** Use a normal directory for `--out` and a distinct filename such as `--session-file ./out/atlas-session.json`.
