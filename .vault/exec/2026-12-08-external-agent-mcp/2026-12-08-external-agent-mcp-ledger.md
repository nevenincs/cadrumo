---
tags:
  - '#exec'
  - '#external-agent-mcp'
date: '2026-12-08'
modified: '2026-12-08'
body_schema: 'body-v2'
body_hash: 'sha256:3b3d29fc0ed581e385644ddece0c9e72acfa3388e9e4c43983e56f1b20e80ea7'
related:
  - "[[2026-12-08-external-agent-mcp-plan]]"
---

<!-- Machine-owned, whole file: `vaultspec-core vault exec log` creates it
     on first use and appends every row; never hand-edit it. Add no
     frontmatter fields. Wiki-links belong in `related:` only.

     ONE ledger per plan, the only execution artifact. Each row's first
     column names its Step. -->

# `external-agent-mcp` ledger

## Changes

<!-- MECHANICAL LOG, append-only, one row per path touched per Step, written
     by `--row`:
       - `S##` `A` `path`   added
       - `S##` `M` `path`   modified
       - `S##` `D` `path`   deleted
       - `S##` `R` `old` -> `new`   renamed
     Paths are repo-relative, in backticks. No prose: the Step row states the
     intent and the commit carries the diff.

     Optional per-Step rows, written by `--verify` and `--by`:
       - `S##` `verify:` `<command>` -> `pass` | `fail`
       - `S##` `by:` `<persona>`

     Rows are appended in Step order and never rewritten. Only rows in this
     section register a Step as covered. `--note` adds a `## Notes` section
     ONLY on exception (data loss, skipped work, a scaffold left in code, a
     persistent failure), one `S##`-prefixed line each; it is otherwise
     omitted. -->

- `S87` `M` `.vaultspec/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.vaultspec/skills/cadrumo-start/references/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.claude/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.claude/skills/cadrumo-start/references/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.agents/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.agents/skills/cadrumo-start/references/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.codex/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.gemini/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `GEMINI.md`
- `S87` `M` `.vault/adr/2026-09-26-mcp-purpose-authentication-profile-access-adr.md`
- `S87` `M` `.vault/adr/2026-09-26-mcp-purpose-authentication-adr.md`
- `S87` `M` `.vault/adr/2026-10-04-application-sign-in-adr.md`
- `S87` `M` `.vault/adr/2026-12-01-runtime-manager-architecture-linux-session-binding-adr.md`
- `S87` `M` `.vault/adr/2026-10-16-idle-churn-adr.md`
- `S87` `verify:` `vaultspec-core sync --dry-run preview read: 4 rule copies update` -> `pass`
- `S87` `verify:` `no rule or reference copy holds the desktop-locking sentence (grep)` -> `pass`
- `S87` `verify:` `five records read for a surviving screen-lock sentence that ends, revokes or refuses anything` -> `pass`
- `S87` `verify:` `vaultspec-core vault check all: no finding on touched records` -> `pass`
