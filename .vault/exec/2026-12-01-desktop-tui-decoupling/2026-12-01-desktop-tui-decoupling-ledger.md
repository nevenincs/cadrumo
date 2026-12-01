---
tags:
  - '#exec'
  - '#desktop-tui-decoupling'
date: '2026-12-01'
modified: '2026-12-01'
body_schema: 'body-v2'
body_hash: 'sha256:3eb157e88dda6f04507decfc79919e8749096a207608499fe7d4eacc43752869'
related:
  - "[[2026-12-01-desktop-tui-decoupling-plan]]"
---

<!-- Machine-owned, whole file: `vaultspec-core vault exec log` creates it
     on first use and appends every row; never hand-edit it. Add no
     frontmatter fields. Wiki-links belong in `related:` only.

     ONE ledger per plan, the only execution artifact. Each row's first
     column names its Step. -->

# `desktop-tui-decoupling` ledger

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

- `S01` `R` `src/cadrumo/entrypoints/tui/installation/acts.py` -> `src/cadrumo/entrypoints/installation/acts.py`
- `S01` `R` `src/cadrumo/entrypoints/tui/installation/door.py` -> `src/cadrumo/entrypoints/installation/door.py`
- `S01` `R` `src/cadrumo/entrypoints/tui/installation/rendering.py` -> `src/cadrumo/entrypoints/installation/presentation.py`
- `S01` `R` `src/cadrumo/entrypoints/tui/installation/texts.py` -> `src/cadrumo/entrypoints/installation/texts.py`
- `S01` `A` `src/cadrumo/entrypoints/installation/__init__.py`
- `S01` `M` `src/cadrumo/entrypoints/tui/installation/act_screen.py`
- `S01` `M` `src/cadrumo/entrypoints/tui/installation/destination.py`
- `S01` `M` `src/cadrumo/core/errors/registry/entrypoints.py`
- `S01` `M` `dev/quality/metadata/import_load_targets.json`
- `S01` `verify:` `pytest -m '' installation and TUI installation tests` -> `pass`
- `S01` `verify:` `lint-imports` -> `pass`
- `S01` `verify:` `ty touched files` -> `pass`
- `S01` `by:` `W-148A`

## Notes

- `S01` S01 open: commit d2a7be82bb moves the shared act derivation only; served catalogue, CLI leaves, host commands and the window screen remain, pending the recovery-code channel choice reported to ISSUES
