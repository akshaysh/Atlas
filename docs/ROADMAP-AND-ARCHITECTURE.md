# Repo Atlas — Product Direction, Architecture & Roadmap

**Date:** 2026-12-23  
**Baseline:** `repo-atlas` @ `a1d6a1a` (`SPEC-ATLAS-01` through `SPEC-ATLAS-05`)  
**Status:** Design direction agreed; ready for Phase 1 (`SPEC-ATLAS-06`) specification.

---

## 1. Critique of Current Output (`demo-maps/`)

Reviewing the generated reports in `demo-maps/` (`runewright-overview`, `runewright-standard`, `runewright-expand-parchment`, `runewright-partial`, `atlas-overview`, `atlas-standard`) surfaced why the page currently feels like two different products bolted together:

| Area | Current Problem |
| --- | --- |
| **Header & metrics** | Competing headers (`Repo Atlas: rwc` + 5 large metric cards vs. System Map's own header) with contradictory counts (`56 modules / 0 cycles / 22 entrypoints` including `tests/` and `docs/` right above `8 areas, 37 files` showing a red `Tangled` box). |
| **Automatic mode** | Without hand-written `areas`/`story` files, `atlas-overview` becomes a 6-level vertical tower (`Level 2`–`Level 6`, one file per row) with zero descriptions and half the edges hidden in a dense `"Left out"` footnote. |
| **Request Flow tab** | Dumps 22 rows (14 tests, 3 docs scripts); `main()` is last and stretches into a `40,216 px` wide flat BFS chain of 94 functions that misleads readers about call order. |
| **Module Dependencies tab** | A wall of parallel lines polluted by `tests/test_*.py` imports that runs off the page. |
| **Details tab** | Columns crush narrow words into single letters while dumping 1,500-word call strings into a single cell. |
| **Interactivity** | Expanding an area requires re-running the CLI with `--expand` instead of clicking a card on the page; fixed `1440px` canvas forces horizontal scrolling on laptops. |

**Root cause:** Tabs 2–4 dump everything the analyzer found instead of answering a reader's questions.

---

## 2. Target Information Architecture (One Question per Tab)

Replace the 5 large metric boxes and duplicate header with **one concise fact line** for the *mapped package* (excluding `tests/` and `docs/` by default so counts always match the map), moving the Map up above the fold.

| Tab | Reader's Question | Content |
| --- | --- | --- |
| **1. Map** | *What is this system?* | Layered System Map. **Cards are clickable** (opening that area in `Areas`). In automatic mode (no `story.json`), extract 1-line descriptions from `pyproject.toml`, `README`, and module/package docstrings, and cap depth at 3–4 bands. |
| **2. Main route** | *What happens when I run it?* | **With `story.json`:** Up to 8 named steps showing where execution can stop (gates/errors) and where it loops back (repairs/retries). **Without `story.json`:** Never invent step names — show the ordered **areas** a real production entrypoint passes through (with a selector when >1 entrypoint/route exists). |
| **3. Areas** | *What's inside this part?* | Focused region view per area (opened by clicking a Map card): **Who uses it** (incoming areas) → **Files inside** (line counts + docstring summaries) → **What it needs** (outgoing areas + foundations). Removes the need for dense `"Left out"` footnotes on the Map. |
| **4. Health** | *What should I worry about?* | Single triage view: **Tangles** (distinguishing area-level mutual dependencies from file-level import cycles), **Unreadable / parse-error files**, **Large files** (e.g. >400 lines), and **Apparently unused files** (non-entrypoint files nothing imports, caveated for dynamic imports). |
| **5. Index** | *Where exactly is it?* | Searchable, filterable table of files (path, area, lines, imports, imported-by) with a toggle to include/exclude `tests/` and `docs/`. Replaces both the dependency wall-of-lines SVG and the `Details` tab. |

> **Machine-friendly backup:** `report.md` (clean, unadorned Mermaid) and `graph.json` remain unchanged for agentic workflows and downstream tooling.

---

## 3. Closed, Deterministic Intake (`AtlasBrief`)

Rather than an open-ended interview, intake is a **closed 4-field contract** where every field has an explicit enum and a sensible default (so running with zero flags still produces a good document):

| # | Field / CLI Flag | Closed Choices | Default | Deterministic Effect |
| --- | --- | --- | --- | --- |
| 1 | `--audience` | `executive` \| `architect` \| `maintainer` | `architect` | Controls density, jargon, and visible sections/tabs |
| 2 | `--target` | `web` \| `design-doc` \| `slides` \| `agent` | `web` | Controls output format, canvas size/aspect, and light-mode lock |
| 3 | `--scope` | `package` \| `full-repo` \| `area:<name>` | `package` | Excludes `tests/` & `docs/` by default (`package`), or full repo, or one area |
| 4 | `--design` | `<preset>` \| `<profile.json>` | auto (`.atlas-design.json` → default) | Applies personal or company visual design language |

### Target Format & Canvas Defaults

| `--target` | Output Format | Default Size | Layout Adaptation |
| --- | --- | --- | --- |
| `web` | Single-file `report.html` | Fluid (`max 1280px`) | 5 interactive tabs, click-to-drill-down `Areas`, searchable `Index`, light/dark toggle |
| `design-doc` | `svg` / `png` (1 figure per view) | `1200px` wide × auto (2× retina) | Light mode by default (for Notion/Confluence/Google Docs/RFCs), `≥14px` text, zero hover-only content |
| `slides` | `png` / `jpeg` | `1600×900` (`16:9`, 2× retina) | Strict density cap (≤8 cards, `≥18px` display text, no long footnotes) |
| `agent` | `report.md` + `graph.json` | N/A | Clean Mermaid + structured JSON, zero visual overhead |

---

## 4. Iterative Refinement (`AtlasSession`)

Users should be able to iterate on generated artifacts with feedback **without ever patching rendered HTML/SVG/PNG directly** (which drifts from code and breaks on regeneration).

```
Live Code (AST)  +  AtlasSession (brief + overrides + story)  ──▶  Deterministic Render (rev-1, rev-2, ...)
```

- **`AtlasSession` stores (pure JSON):**
  1. `session_id`, `repo_root`, `base_commit`
  2. Current `brief` (the 4 closed flags)
  3. Declarative `overrides` & `story` (excluded paths, area renames/regroupings, pinned focus area, optional 1-sentence summary & named `Main route` steps)
  4. Append-only `revisions[]` (`rev-1`, `rev-2`, … with feedback note, applied patch, and artifact hashes for rollback/comparison)
- **Truthful by construction:** Feedback refines *framing, grouping, naming, audience, and target*, but can never fabricate fake imports or functions because the graph always comes from static AST analysis.
- **Promote to repo:** `export-config` writes the finalized `.atlas-brief.json` and `.atlas-story.json` into the repo so future CI / SDLC runs preserve refinements automatically.

---

## 5. Two-Layer Architecture: Local Setup → Hosted Work SDLC

To work both as a **local personal agent** and later as a **hosted tool in a work SDLC harness (AWS Strands + Bedrock AgentCore)** with zero rewrite, keep a strict boundary between the deterministic engine and the host wrapper:

```
┌────────────────────────────────────────────────────────────────────┐
│  Layer 2: Thin Host / Agent Adapter (swappable)                    │
│  - Local:  SKILL.md (Antigravity / Claude / Codex) or CLI flags    │
│  - Hosted: AWS Strands Agent (@tool / MCP) on AgentCore Runtime    │
│            + AgentCore Gateway + AgentCore Memory / S3 publisher   │
└───────────────────────────────┬────────────────────────────────────┘
                                │ strict JSON contracts (AtlasBrief, AtlasSession)
                                ▼
┌────────────────────────────────────────────────────────────────────┐
│  Layer 1: Deterministic Engine (`repo-atlas` Python package)       │
│  - Zero LLM calls, zero network, zero external Python runtime deps │
│  - Air-gap & CI friendly; passes enterprise security review        │
└────────────────────────────────────────────────────────────────────┘
```

### Three Architectural Seams to Preserve Today
1. **Pure Python API behind the CLI:** Core logic (`analyze_repo`, `build_atlas`, `refine_session`, `lint_artifact`) never calls `input()`, `print()`, or `sys.exit()`. Wrapping it as Strands `@tool`s takes ~15 lines.
2. **Exportable JSON Schemas:** `AtlasBrief.json_schema()` and `AtlasSession` patch schemas are data, not prompt prose — usable directly by local skills, CLI validation, Strands tool schemas, and AgentCore Gateway MCP tools.
3. **In-memory artifact return (`dict[str, str | bytes]`):** Core functions return rendered artifacts in memory; the CLI writes them to `--out <dir>`, while a hosted AgentCore wrapper can publish the exact same bytes to S3, Confluence, or PR comments.

---

## 6. Phased Roadmap

### Immediate Goals (Local Setup — Build with `rw2`)

- **Phase 1 (`SPEC-ATLAS-06`) — Question-Driven Content & Core Seams**
  1. **5-tab HTML overhaul:** Single compact fact line, `Map` (clickable cards, automatic docstring summaries, ≤4 bands), `Main route` (area path automatically; ≤8 named steps with stop/loop markers from `story.json`), `Areas` (region view), `Health` (tangles, parse errors, large files, apparently unused files), and `Index` (searchable file/import table). Exclude `tests/` & `docs/` by default.
  2. **`AtlasBrief` + `AtlasSession` pure Python API:** Closed 4-flag contract (`--audience`, `--target`, `--scope`, `--design`), in-memory `build_atlas()` return, declarative `overrides`, append-only `revisions[]`, and `export-config`.

- **Phase 2 (`SPEC-ATLAS-07`) — Static Image Export & Local Agent Adapter**
  1. **Native `svg` + 2× retina `png`/`jpeg` export** sized for `design-doc` (`1200px` wide, light mode) and `slides` (`1600×900`, `16:9`) using local headless Edge/Chrome (zero pip dependencies, graceful fallback if no browser binary is available).
  2. **Optional closed `--interactive` intake** (4 enum choices only) + portable local `SKILL.md` that runs the intake, invokes `repo-atlas`, supports session refinement iterations, and verifies output with `check-style`.

### Long-Term Goals (Hosted / Work SDLC Extension — Out of Scope for Now)

- **Phase 3 — MCP Bridge & Enterprise SDLC Harness (Strands + AgentCore)**
  1. **Thin stdlib MCP server** (~40–60 lines) exposing `get_brief_schema`, `build_atlas`, `refine_session`, and `check_style` — usable both locally and via **AgentCore Gateway**.
  2. **AWS Strands Agent on AgentCore Runtime:** Translates user/PR context into validated `AtlasBrief` + `AtlasSession` patches, stores session state in **AgentCore Memory / S3**, applies company `.atlas-design.json`, and publishes artifacts to Confluence / Notion / GitHub/GitLab PRs.
  3. **Multi-language analyzers (as needed):** Extend `analyzer.py` beyond Python (e.g. TypeScript/Java/Go) behind the same `RepoGraph` contract without changing the rendering, design-profile, session, or Strands layers.
