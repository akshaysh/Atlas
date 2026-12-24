# Security

## Report a vulnerability

Please do not open a public issue. Use **[Report a vulnerability](https://github.com/akshaysh/Atlas/security/advisories/new)** on GitHub, which only the maintainers can read. Say which version you use, what happens, and how to reproduce it.

If that page is not available, open an issue that only asks for a private contact, without any details.

Fixes are made on the `main` branch.

## What counts

Atlas is meant to be safe to run on a repository that you do not trust. Please report it if a repository can make Atlas:

- run code from that repository
- read or write files outside of the repository and the `--out` directory
- put a script or an outside link into a report
- send control characters to your terminal

## What to know before you use the agent

`atlas agent` sends source code to a model provider. The backends `claude-cli` and `codex-cli` read files directly and do **not** redact secrets in them. The other commands send nothing. [Details for each backend](docs/architecture.md#security--trust-boundaries)
