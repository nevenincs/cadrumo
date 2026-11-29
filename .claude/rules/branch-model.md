---
name: branch-model
trigger: always_on
---

# Branch model: main releases, dev aggregates

## Rule

The repository has exactly two long-lived branches, locally and on the remote: `main` and `dev`. `main` is the release branch and moves only by a manual promotion of `dev`; releases are cut from it by hand. `dev` is the default branch and aggregates all development work. Every other branch is short-lived: cut from `dev`, usually in its own worktree, merged back into `dev` by a pull request or a local merge, then deleted locally and on the remote together with its worktree.

## Why

The operator set this model on 2026-11-29 when the former development branch was retired into `main` as a single summarized commit. Leftover branches and worktrees had repeatedly hidden unlanded work and stale bases.

## How

- Start work from the current `dev` head. Do not branch from `main` and do not commit work to `main` directly.
- Land in `dev` and push it; a landing on `dev` starts no release. Delete the landed branch and its worktree in the same pass, after confirming its content is in `dev`.
- Promote `dev` to `main` only on the operator's instruction. Release mechanics are in `RELEASING.md`; the workflow shape is in `.github/ci-control-plane.md`, and its contract tests under `dev/ci/tests/` name both branches.
- Before finishing, `git branch -a` shows only `main`, `dev` and branches of work still open.
