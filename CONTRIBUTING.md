<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/atlas-logo-dark.svg">
    <img src="docs/logo/atlas-logo-light.svg" alt="Atlas" width="148">
  </picture>
</p>

# Contributing to Atlas

Thank you for contributing to **Atlas**. This guide outlines the development setup, Python coding standards, and automated checks used in this repository.

## Development setup

Atlas requires **Python 3.12+** and has **zero mandatory runtime dependencies**. Install the package in editable mode with developer tooling (`ruff`, `black`, `mypy`):

```bash
pip install -e ".[dev]"
```

If you are also working on the optional AWS Bedrock / Strands backend:

```bash
pip install -e ".[strands,dev]"
```

## Where things are

| In `src/atlas/` | What it holds |
| --- | --- |
| `cli.py` | The `atlas` command |
| `survey.py`, `datum.py`, `folio.py` | The documented Python API; import from here, as other modules may move |
| `analysis/` | Reading a repository: modules, calls, entrypoints, areas, what changed between commits |
| `blueprint/` | The format of `.atlas-arch.json`, checking it, importing Mermaid |
| `project/` | The brief, sessions, and the content that all reports share |
| `output/` | Design profiles, diagrams, reports, figures, the style and layout checks |
| `cartographer/` | The agent and its backends; the package itself is also part of the documented API |
| `common/` | Safe file access, checks of JSON data, text measuring; imports no other part of Atlas |

Tests share their setup in `tests/helpers.py`.

## Python coding style guide

All Python code in `src/` and `tests/` follows these references, in order of precedence:

1. **[Google Python Style Guide](https://google.github.io/styleguide/pyguide.html)** — naming, imports, formatting, error handling, and clean module structure.
2. **[Stanford CS Python Style Basics](https://cs.stanford.edu/people/nick/py/python-style-basics.html)** — readable, decomposed functions with clear variable names and minimal nesting.
3. **[PEP 484 — Type Hints](https://peps.python.org/pep-0484/)** — explicit type annotations on public APIs, function signatures, and return values (using Python 3.12+ built-in generics and `X | Y` unions).
4. **[PEP 257 — Docstring Conventions](https://peps.python.org/pep-0257/)** — imperative summary line, blank line before body on multi-line docstrings, and clear documentation of behavior and exceptions on modules and public functions.

### Repository-specific rules

- **Zero mandatory runtime dependencies:** Core modules under `src/atlas/` must use only the Python standard library. Optional integrations (such as AWS Strands) must be lazy-imported behind an optional extra in `pyproject.toml`.
- **Pure library facades:** Never call `print()`, `input()`, or `sys.exit()` outside `cli.py` and `__main__.py`.
- **Static analysis only:** Never import or execute code from a target repository; parse source files statically via `ast`.
- **Immutable data models:** Prefer `@dataclass(frozen=True)` and tuples over mutable shared state.
- **Untrusted input boundaries:** Escape all repository text before emitting HTML/SVG/Markdown, validate paths against traversal and symlinks/reparse points, and never accept static API keys in config files or CLI flags.

## Automated checks

Run all checks locally before opening a pull request. The same checks run in GitHub Actions (`.github/workflows/ci.yml`):

```bash
# Lint (imports, bugbear, pyupgrade, PEP 257 docstrings, style)
ruff check src tests

# Format check (line length 100)
black --check src tests

# Static type checking (PEP 484)
mypy src

# Full unit test suite
python -B -m unittest discover -s tests -t .

# Check the blueprint of this repository against its code
atlas validate-arch . --strict

# Verify sample diagrams conform to the design language
atlas check-style examples/atlas/architecture.svg
atlas check-style examples/atlas/flowchart.svg
atlas check-style examples/atlas/flowchart-2.svg
```

To auto-format and apply safe lint fixes locally:

```bash
ruff check --fix src tests
black src tests
```

## Pull request checklist

- [ ] Tests added or updated for any new behavior or bug fix (`python -B -m unittest discover -s tests -t .` passes).
- [ ] `ruff check`, `black --check`, and `mypy src` pass with zero errors.
- [ ] New top-level modules are listed in `.atlas-areas.json`, and `atlas validate-arch . --strict` passes. If the diagrams change, `examples/atlas/` is made again.
- [ ] Documentation updated when CLI flags, configuration files, or public APIs change.
- [ ] No local paths, credentials, tokens, or generated scratch artifacts committed.
