---
name: repo-atlas
description: Generate and iteratively refine a question-driven repository architecture atlas (Architecture, Flow, Code Map, Areas, Health, Index) using a closed 4-question intake, code-grounded .atlas-arch.json synthesis, and declarative AtlasSession refinements.
---

# Repo Atlas — Local Agent Skill

Use this skill when the user wants to understand, map, document, or iteratively refine an architecture atlas for a Python repository using `repo-atlas`.

## Core Rules

1. **Closed deterministic intake only — never an open-ended interview.** Ask at most the 4 closed multiple-choice questions below (skipping any the user already specified, or using defaults if the user says "use defaults").
2. **LLM evaluates code & writes structured JSON only — never HTML/CSS/SVG.** To produce accurate, architect-grade `Architecture` and `Flow` diagrams, inspect `graph.json` + key source files and author a concise, code-grounded `.atlas-arch.json` blueprint. Let `repo-atlas` render 100% of the HTML/SVG deterministically in the active `DesignProfile`.
3. **Never edit generated `report.html` or `report.md` directly.** All user feedback must be applied declaratively via `.atlas-arch.json` updates and `repo-atlas session refine` so the atlas stays grounded in live static AST analysis and survives code changes.
4. **Verify style compliance.** Always run `repo-atlas check-style <out>/report.html` after generating or refining and report any violations.

---

## Step 1 — Closed 4-Question Intake (Map 1:1 to CLI Flags)

If the user has not already chosen these, ask concisely with defaults pre-selected:

1. **Audience (`--audience`):**
   - `architect` *(default)* — Full 6-tab atlas (`Architecture`, `Flow` | `Code Map`, `Areas`, `Health`, `Index`)
   - `executive` — High-level overview (`Architecture`, `Flow`, `Health`; hides `Code Map`, `Areas`, and `Index`)
   - `maintainer` — Full detail (module names, full import lists, health hotspots, searchable `Index`)
2. **Target (`--target`):**
   - `web` *(default)* — Interactive offline single-file `report.html`
   - `design-doc` — Intended for design docs / RFCs (Notion, Confluence, Google Docs)
   - `slides` — Intended for slide decks (16:9 presentation framing)
   - `agent` — Machine-friendly `report.md` (clean Mermaid) + `graph.json`
3. **Scope (`--scope`):**
   - `package` *(default)* — Main package only (excludes `tests/` and `docs/` from primary views)
   - `full-repo` — Includes `tests/` and `docs/` in Health, entrypoints, and Index
   - `area:<name>` — Focus on one specific area
4. **Design Profile (`--design`):**
   - Auto *(default: repo's `.atlas-design.json`, else `yggdrasil`)*
   - Or a named preset (`yggdrasil`, `parchment`, `claude-editorial`, `cool-editorial`) or path to a company profile JSON.

---

## Step 2 — Run Baseline AST Scan (`session start`)

Run `repo-atlas` to produce the ground-truth `graph.json` and initial session:

```powershell
python -B -m repo_atlas session start "<target_repo>" `
  --out "<out_dir>" `
  --session-file "<out_dir>/atlas-session.json" `
  --audience <audience> `
  --target <target> `
  --scope <scope> `
  [--design <preset_or_path>]
```

---

## Step 3 — Evaluate Code & Author `.atlas-arch.json` Blueprint

Static AST alone only produces a package-import fallback diagram. To produce an accurate, leadership- and architect-ready `Architecture` + `Flow` diagram:

1. Read `<out_dir>/graph.json`, `pyproject.toml`/`README.md`, and the main entrypoint/orchestrator modules.
2. Author `<target_repo>/.atlas-arch.json` (or confirm with the user before writing inside their repo) using **only** these validated fields:
   - **`zones`**: `[{"id": "exec", "label": "EXECUTION"}]`
   - **`nodes`**: `[{"id": "...", "title": "...", "subtitle": "...", "badge": "EXT|ENTRY|CORE|BUILD|GATE|REVIEW|STORE|SVC", "kind": "external|entry|focal|service|store", "zone": "<zone_id>", "step": "01", "area": "<exact area name from Code Map>", "column": 0}]`
     - Use **one** `kind: "focal"` node for the core orchestrator.
     - Set `"area"` on every internal node to an exact area name present in the Code Map so clicking it opens `Areas`.
     - Omit `"area"` on `kind: "external"` actors.
   - **`edges`**: `[{"source": "<id>", "target": "<id>", "label": "SHORT UPPERCASE", "kind": "primary|secondary|async|change|danger"}]`
   - **`flow`**: `{"note": "...", "nodes": [...], "edges": [...]}`
     - Flow node `kind`: `start | step | decision | end | stop` (optional `subtitle`, `area`).
     - Flow edge `kind`: `happy | branch | loop | stop` (semantic labels like `YES`, `NO`, `RETRY`, `QUOTA`).
3. Re-render via `repo-atlas session refine` (or `repo-atlas <target_repo> --out <out_dir>`) so `repo-atlas` validates and renders the blueprint in the active `DesignProfile`.
4. Verify style compliance:

```powershell
python -B -m repo_atlas check-style "<out_dir>/report.html" [--design <preset_or_path>]
```

Present clickable links to `<out_dir>/report.html` and `<out_dir>/report.md`.

---

## Step 4 — Iterate on User Feedback (`session refine`)

When the user gives feedback (e.g., *"make this executive"*, *"simplify the architecture"*, *"rename `Other` to `Core models`"*, *"add a retry loop on the review gate"*), update `.atlas-arch.json` (for architecture/flow semantics) and/or run `session refine` (for brief/scope/rename/focus changes) — never edit `report.html` directly:

```powershell
python -B -m repo_atlas session refine "<out_dir>/atlas-session.json" `
  --feedback "<short summary of user feedback>" `
  --out "<out_dir>" `
  [--audience <audience>] `
  [--target <target>] `
  [--scope <scope>] `
  [--design <preset_or_path>] `
  [--exclude <path>] `
  [--rename "<OldArea>=<NewArea>"] `
  [--focus "<AreaName>"]
```

Re-run `check-style` after each refinement and report the new revision (`rev-2`, `rev-3`, …).

---

## Step 5 — Promote Approved Refinements (`session export`)

Once the user is satisfied and wants future runs (or CI/SDLC pipelines) to keep the brief/story automatically, export the finalized config into the target repo:

```powershell
python -B -m repo_atlas session export "<out_dir>/atlas-session.json" --repo "<target_repo>"
```
