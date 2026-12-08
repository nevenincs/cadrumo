---
tags:
  - '#exec'
  - '#external-agent-mcp'
date: '2026-12-08'
modified: '2026-12-08'
body_schema: 'body-v2'
body_hash: 'sha256:9e6fc6ce1b0a6eef5a11c2ddfe5a5fc70a322f71deba70cd167281fa2fc856b9'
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
- `S87` `M` `.vault/adr/2026-10-04-runtime-manager-architecture-adr.md`
- `S87` `M` `.vault/adr/2026-10-04-runtime-manager-architecture-supervisor-contract-adr.md`
- `S87` `M` `.vault/adr/2026-10-22-startup-performance-authority-observation-adr.md`
- `S87` `M` `.vault/adr/2026-12-01-desktop-tui-decoupling-adr.md`
- `S87` `M` `.vault/adr/2026-12-08-external-agent-mcp-adr.md`
- `S87` `M` `.vault/plan/2026-12-08-external-agent-mcp-plan.md`
- `S87` `verify:` `correction of the earlier five-record verify row: application-sign-in still let a positive OS lock end authority; rewritten to positive OS logout` -> `pass`
- `S87` `verify:` `c.46 extended to the screen-lock sentences of runtime-manager-architecture, runtime-manager-architecture-supervisor-contract, startup-performance-authority-observation and desktop-tui-decoupling; each rewritten with its dated line` -> `pass`
- `S87` `verify:` `grep of all 565 accepted ADRs and of .vaultspec rules, skills and agents for screen, OS, desktop, WTS, GNOME and logind lock wording: no sentence lets a screen lock end, revoke, pause or refuse anything` -> `pass`
- `S87` `verify:` `verifier note N4: the 2026-10-22 amendment line restored with its measurement (concurrent session, caller-owned runtime with a batch or service owner logon, whole logon inventory re-read per check, about 0.9 s per profile save) and no screen-lock wording; grep of the record shows only the profile custody lock` -> `pass`
