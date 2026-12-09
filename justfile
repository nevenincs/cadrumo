# ── Platform ─────────────────────────────────────────────────────────────────
# Requires just >= 1.38 (`set working-directory`, native modules, `[doc]`/`[group]`).
#
# This repository is the fleet's ONE pwsh exception, and the reason is quoting.
# Unlike its siblings, several recipe bodies here carry real shell syntax - the
# single-quoted pytest `-m 'unit and not perf'` selectors, `$( )` substitution,
# `bash -c '...'` payloads handed to docker. `cmd.exe` does not treat `'` as a
# quote character at all, so it would split `-m 'unit and not perf'` into five
# argv entries and hand pytest a marker expression it never wrote - selecting a
# different test population, silently, while still reporting green.
#
# pwsh's `-Command` host exits 1 for ANY failing native command instead of
# forwarding its status, which reduced a missing tool (127), a broken tool (7)
# and an empty pytest selection (5) to one generic failure at every `just`
# boundary. Each line therefore runs through `-CommandWithArgs` (pwsh >= 7.4)
# with one check appended after it: when the line's last statement failed, the
# shell exits with that command's own status, else 1 as `-Command` would. Output
# and pass/fail are otherwise identical to `-Command`, and no recipe has to opt
# in; `dev/tests/test_just_exit_forwarding.py` proves it through the real driver.
#
# `-NoProfile` is load bearing: without it every recipe loads the operator's
# personal PowerShell profile, so aliases shadowing `ls`/`curl`, a customised
# `$ErrorActionPreference`, or an altered `PSModulePath` silently change what a
# recipe does from one machine to the next.
set windows-shell := ["pwsh.exe", "-NoLogo", "-NoProfile", "-CommandWithArgs", '''$global:LASTEXITCODE = 0; . ([scriptblock]::Create($args[0] + [Environment]::NewLine + 'if (-not $?) { exit $(if ($LASTEXITCODE) { $LASTEXITCODE } else { 1 }) }'))''']

# ── Shared application and development storage root ─────────────────────────
# The product knows no repository: the development root reaches it through the
# one storage variable, as an absolute path. An operator-supplied value wins; a
# relative one reaches the product unchanged and is refused there.
storage_root_override := trim(env_var_or_default("CADRUMO_STORAGE_ROOT", ""))
export CADRUMO_STORAGE_ROOT := if storage_root_override == "" { justfile_directory() / "var" / "storage" } else { storage_root_override }
docs_build_root_override := trim(env_var_or_default("CADRUMO_DOCS_BUILD_ROOT", ""))
export CADRUMO_DOCS_BUILD_ROOT := if docs_build_root_override == "" { justfile_directory() / "build" / "docs" } else if docs_build_root_override =~ '^(?:[A-Za-z]:[\\/]|/|\\\\)' { docs_build_root_override } else { CADRUMO_STORAGE_ROOT / docs_build_root_override }
# Tool caches and installed tools retain the machine configuration.

# Direct product commands use the same published generation as the developer
# tooling. Blank overrides are unset, as they are in the product settings.
authority_root := trim(env_var_or_default("CADRUMO_AUTHORITY_ROOT", ""))
export CADRUMO_AUTHORITY_ROOT := if authority_root == "" {
    justfile_directory() / ".authority"
} else {
    authority_root
}

# List available recipes.
[group('meta')]
default:
    @just --list

# One entry for the desktop development display, served from the host preset's
# configured build/<preset> directory: the same build every frontend check, build
# and test uses. All fixed listener assignments are owned by
# native/desktop/development-server.json; occupied ports are errors.
[doc('Start the desktop development display on its fixed ports from the configured host build, generating inputs without compiling the desktop.')]
[group('dev')]
dev: (_native-selection "Debug")
    just _fixture-projections
    cmake --build --preset {{native_build_preset_prefix}}debug --target desktop-frontend-dev

# ── Bootstrap / Install ──────────────────────────────────────────────────────

# The locked vaultspec-rag CLI imports `typer.models.TyperPath`, which Typer 0.29
# removed, although the package declares `typer>=0.26.7`. The product needs Typer
# 0.29, so the CLI runs the locked package with an ephemeral Typer overlay that
# leaves the project environment untouched. Library imports and the MCP server
# do not load the CLI and run in the project environment unchanged.
vaultspec_rag_cli := 'uv run --no-sync --with "typer<0.29" vaultspec-rag'

# Complete new-worktree provisioning. The first command owns the locked Python
# sync and default Vaultspec enrollment. Browser provisioning reuses installed
# channels or installs missing resources. RAG then provisions its managed models,
# Qdrant binary, and MCP integration. Authority publication runs so the
# installed application consumes a generation compiled from the final tree, and
# the fixture projections are seeded through it.
[doc('Fully initialize a new worktree: Python, browsers, Vaultspec, RAG, runtime authority, frontend packages and fixture projections.')]
[group('setup')]
init:
    just setup-checkout
    just setup-browser
    {{vaultspec_rag_cli}} install --upgrade --yes
    just _fixture-projections

# Checkout setup for a developer: the minimal checkout setup, then the
# published authority, the frontend packages and the fixture projections, so
# `just fixtures-status` reports fresh afterwards.
[doc('Converge a checkout with Python, tooling, environment configuration, runtime authority, frontend packages and fixture projections.')]
[group('setup')]
setup:
    uv run --isolated --no-project --python 3.13 -- python -m dev.init all
    just _fixture-projections

# Minimal checkout setup, shared by setup, init and CI. It creates the pinned
# Python environment, installs repository tooling, and materializes local
# environment configuration. A CI job that needs the authority, the frontend or
# the projections provisions them in steps of its own, so a lint job never pays
# for a fixture build.
[doc('Converge a checkout with Python, repository tooling, and local environment configuration only.')]
[group('setup')]
setup-checkout:
    uv run --isolated --no-project --python 3.13 -- python -m dev.init all

# The projections are produced through the published authority, and one
# producer runs from the frontend packages, so both come first. Every step
# leaves a current tree unchanged.
[private]
_fixture-projections:
    uv run --no-sync python -m dev.registry.pipeline publish-authority --if-stale
    just setup-desktop-frontend
    just fixtures-seed

[doc('Install repository tooling, including pinned actionlint, after the Python environment is available.')]
[group('setup')]
setup-repository-tools:
    uv run --isolated --no-project --python 3.13 -- python -m dev.init tools

# The same provisioner `just setup` runs. It needs no Node: it reads the
# integrity-pinned tarballs from package-lock.json and verifies each before use.
[doc('Install the pinned Hunspell dictionaries used by check-locales, verified against package-lock.json; needs no Node.')]
[group('setup')]
setup-locale-spelling:
    uv run --isolated --no-project --python 3.13 -- python -m dev.locales.dictionary_provisioning

[doc('Install the desktop frontend packages native builds require; keeps a current tree and serializes with other installs.')]
[group('setup')]
setup-desktop-frontend:
    node native/desktop/scripts/frontend-install.mjs setup

# The window's specs run under the frontend's own locked @playwright/test, whose
# browser build differs from the one the Python Playwright installs.
[doc('Install the Chromium build that the desktop frontend locked Playwright test runner launches.')]
[group('setup')]
setup-desktop-browser: setup-desktop-frontend
    npm --prefix native/desktop/frontend exec --no -- playwright install chromium

[doc('Check checkout setup state without writing a report or changing files.')]
[group('setup')]
setup-check:
    uv run --isolated --no-project --python 3.13 -- python -m dev.init check

# Optional workstation CLI prerequisites for non-Python audit recipes. This is
# deliberately outside the minimal checkout setup.
[doc('Provision optional workstation CLI prerequisites for non-Python audits; mutates workstation tooling only.')]
[group('setup')]
setup-workstation-tools:
    uv run --no-sync python -m dev.env workstation-tools

# ── Environment Setup and Doctor ─────────────────────────────────────────────

# Create env/.env from env/.env.example when missing, then port the values set
# in the main worktree's env/.env. Values this worktree sets are never replaced.
# A key env/.env sets that env/.env.example does not declare is an error: nothing reads it.
[doc('Create env/.env when missing and port the values set in the main worktree; reports undeclared keys as an error and never prints a value.')]
[group('setup')]
setup-env:
    uv run --no-sync python -m dev.env setup

[doc('Verify Python package consistency without modifying the environment.')]
[windows]
doctor-python:
    uv pip check --python .venv/Scripts/python.exe

[doc('Verify Python package consistency without modifying the environment.')]
[unix]
doctor-python:
    uv pip check --python .venv/bin/python

# Provision Playwright's bundled Chromium (the post-install step `uv sync` does
# not perform): it is the only browser AEAT automation and the browser tests
# launch. Verify the result with `just doctor-browser`.

[doc('Provision the Playwright Chromium browser.')]
[group('setup')]
setup-browser:
    uv run --no-sync python -m dev.env.playwright_setup

# Regenerate the browser archive pins (native/component-pins/browser_archives.toml)
# after a Playwright upgrade: the size and SHA-256 of every archive
# `playwright install chromium` downloads, per platform. The product's browser
# setup accepts no other bytes. `--check` compares the table with the locked
# driver without downloading.
[doc('Pin the browser archives the bundled Playwright downloads.')]
[group('setup')]
pin-browser-archives *args:
    uv run --no-sync python -m dev.env.browser_archive_pins {{args}}

# Regenerate the local AI program pins (native/component-pins/local_ai_program.toml):
# the address, format, executable, size and SHA-256 of the official Ollama
# standalone archive per platform of one release, each downloaded once. The
# component engine accepts no other bytes.
# Models are not pinned: the person selects them and the program's server
# verifies each pull by its own manifest. `--version` names the release.
# `--check` validates the committed table and its declared hosts without
# downloading, and fails on drift.
[doc('Pin the Ollama program archives the component engine installs.')]
[group('setup')]
pin-local-ai-program *args:
    uv run --no-sync python -m dev.env.local_ai_pins {{args}}

# Regenerate the llama.cpp program pins (native/llamacpp-pins.json): the address,
# format, backend, executable, size and SHA-256 of the official llama.cpp
# archive per build target of one numbered build tag, each downloaded once. The
# package build stages no other bytes. The program is bundled with the package
# and never provisioned on a machine; models are not bundled.
# `--tag` names the build (default: the newest build with every archive).
# `--check` validates the committed file and its declared hosts without
# downloading, and fails on drift.
[doc('Pin the llama.cpp program archives the package build stages.')]
[group('setup')]
pin-llamacpp-program *args:
    uv run --no-sync python -m dev.env.llamacpp_pins {{args}}

# Verify the managed browser the test lanes share: one headless launch through
# the bundled Playwright driver, whose reported version must match the driver's
# manifest. Prints the exact remediation command on failure.
[doc('Launch the managed browser once through the bundled Playwright, read-only.')]
[group('doctor')]
doctor-browser:
    uv run --no-sync python -m dev.env.playwright_doctor

# One reclamation surface over three families that used to be three commands:
# ignored worktree output, registered build scratch (now under `build/`, with legacy release-build scratch still swept from `var/`), and the temp
# directory's pytest/session/test-run storage. They were split by which module
# happened to own the rules, which is not a split an operator can act on -- the
# largest accrual moves between `var/` and `.tmp/logs/` depending on what has been
# run, so a report covering one at a time never showed where the space went.
#
# ── Blast radius, for whoever or whatever is about to run `clean-apply` ──────
#
# NOT AT RISK, under any flag. Tracked files, staged changes, and untracked
# files that are not gitignored are never enumerated, never sized and never
# removed. So are `.env` and `env/`, every `vault*` tree, `.venv`, `secrets/`,
# `cadrumo-storage/`, and anything named like key material (`*.key`, `*.kdf`,
# `*.pem`, `*.db`). In-flight work is safe; that is the one guarantee here that
# is structural rather than a judgement call.
#
# AT RISK, and the reason this is not a routine command. `clean-apply` deletes
# irreversibly -- no trash, no undo. Inside the worktree it now claims two
# surfaces it used to spare: `.tmp/logs/` in full apart from `test-runs/`, and every
# directory named `cache` or `.cache` at any depth outside a protected tree.
# Both are scratch -- a run writes them and nothing reads back across a run
# boundary -- but `.tmp/logs/` holds captured output and downloaded payloads that
# are not re-fetched automatically, so promote anything you still want into
# `.vault/` before running this. It also REACHES OUTSIDE THIS WORKTREE:
#   * the OS temp directory, including the scratchpads of OTHER Claude Code
#     sessions on this machine. Those carry no owner on disk, so abandonment is
#     INFERRED from 72h of silence on two activity signals, not observed. A
#     colleague or agent whose session has been idle over a long weekend is
#     indistinguishable from an abandoned one, and this command will take it.
#   * test run directories, under BOTH the checkout and the OS temp directory
#     (a pytest controller roots its run outside the checkout). A completed run's
#     directory is reclaimed at ANY age -- it is that invocation's output,
#     nothing reads it back, and there is no retention window. Only a run that
#     may still be writing is spared: its PID must resolve to a live process AND
#     it must have been silent for under 24 hours, because an id gets recycled
#     and would otherwise spare dead output forever. Read a failing run's log
#     before the next clean.
#   * `var/`, where the sweep removes only names matching a REGISTERED scratch
#     family. A name carrying its owner is removed when that process is
#     OBSERVED gone; a name carrying no readable owner is removed on 24h of
#     mtime silence, which is an inference the automatic callers never make and
#     `clean-apply` does. Everything else under `var/` -- the probe and cohort
#     trees kept by hand, tens of gigabytes of them -- is reported as unclaimed
#     and left alone, so this section frees far less than it lists.
#
# So: run `just clean` first and READ IT. The reap set comes from ignore rules,
# a name-based protection list, and each family's own liveness evidence, and a
# protection list is exactly the kind of thing that is wrong once and then wrong
# silently. The KEEP, BLOAT and SPARE lines are how that gets caught before a
# removal rather than after one. `--only <family>` narrows to one section
# (`worktree`, `var-scratch`, `temp`); `--verbose` un-truncates the long tails.
#
# BOTH RECIPES ALWAYS EXIT 0, including `clean-apply`. This is deliberate -- a
# maintenance report has no verdict to fail a build on -- but it means the exit
# status carries NO information about what happened. An automated caller cannot
# use `$?` to tell a clean tree from a tree it just emptied; it has to read the
# output. Do not wire either recipe into a gate, a hook, or a pre-commit step.
# Neither recipe is a dependency of any aggregate.

# READ-ONLY. Report reclaimable disk across worktree output, build scratch (build/ and legacy var/) and temp storage. Deletes nothing, always exits 0.
[group('maintenance')]
clean *ARGS:
    uv run --no-sync python -m dev.env.clean {{ARGS}}

# DESTRUCTIVE AND IRREVERSIBLE. Deletes what `just clean` marked REAP, including outside this worktree (OS temp, other agent sessions, test-run evidence). Run `just clean` and read it first. Always exits 0, so the exit status proves nothing.
[group('maintenance')]
clean-apply *ARGS:
    uv run --no-sync python -m dev.env.clean --apply {{ARGS}}

# ── Static checks (Verify, Read-only) ────────────────────────────────────────

# Verify every implementation language. Native checks require the configured
# toolchain and generated contract; cargo-deny also needs advisory network access.
[doc('Run Python, TypeScript/TSX, CSS and Rust code-quality checks.')]
[group('check')]
check-code:
    @uv run --no-sync python -m dev.quality.suite --all-languages

# The portable deterministic Python subject aggregate remains available alone.
[doc('Run deterministic Python code-quality checks without a native build.')]
[group('check')]
check-python:
    @uv run --no-sync python -m dev.quality.suite

# Verify code style using ruff check. Silent on success; lists violations on failure.
[group('check')]
check-style:
    @uv run --no-sync python -m dev.quality.quiet ruff check .

# Verify code format using ruff format --check. Silent on success; lists drift on failure.
[group('check')]
check-format:
    @uv run --no-sync python -m dev.quality.quiet ruff format --check .

# Verify repository TOML/YAML syntax, lint, and safe textual formatting.
[doc('Check TOML and YAML syntax, YAML lint, UTF-8 encoding, and final newlines.')]
[group('check')]
check-data-format:
    @uv run --no-sync python -m dev.quality.data_files check

# Verify type correctness with ty (full src) and pyrefly / basedpyright (strict production subset).
# Wrapper emits a signal-only summary grouped by rule and file; silent on success.
# Pass --count to emit only the aggregate number of findings.
[doc('Verify type correctness with ty, pyrefly, and basedpyright; pass --count for one integer.')]
[group('check')]
check-types *ARGS:
    @uv run --no-sync python -m dev.quality.types {{ARGS}}

# Refuse tracked identity canaries while retaining the value-free advisory report.
[doc('Verify that tracked content contains no configured identity canary.')]
[group('check')]
check-identity:
    @uv run --no-sync python -m dev.identity

# Verify every locale catalogue against the live code and registry surface.
[doc('Audit locale keys, values, placeholders, and codebase enrolment.')]
[group('check')]
[no-exit-message]
check-locales:
    @uv run --no-sync python -m dev.test_runs.command --family test-runs --label check-locales --signal locales-status -- uv run --no-sync python -m dev.locales status --json --check

# The API stubs are generated at build time and never committed, so this
# re-derives the documented module population independently of the generator.
[doc('Verify that the generated API reference covers every module the declared exclusions admit.')]
[group('check')]
check-docs-api:
    @uv run --no-sync pytest -q -n0 -m unit dev/docs/tests/test_api_stubs.py

# Verify that synonym ratification decisions agree with the shipped vocabulary.
[doc('Verify the terminology synonym ratification queue.')]
[group('check')]
check-docs-synonyms:
    @uv run --no-sync python -m dev.docs.terminology.synonyms validate

# Answer the whole-registry question once. The collector unions validity,
# generated-target currentness, authority currency, runtime loading, and
# oracle bindings; the run wrapper persists detail and prints one bounded JSON
# envelope.
[doc('Verify all registry lifecycle lanes and persist one normalized health report.')]
[group('check')]
[no-exit-message]
check-registry:
    @uv run --no-sync python -m dev.test_runs.command --family test-runs --label check-registry --signal registry-health -- uv run --no-sync python -m dev.registry.analysis.registry_status --check --json

# `--strict` is not decoration: without it the screen returns 0 whatever it
# finds, so the recipe passed unless the tool itself crashed. It fails on any
# actionable error finding, including a filing-grade binding that no bound
# casilla, formula or export consumes. Only the typed consumer census proves
# use; a form input or construct membership is reported as evidence, not use.
[doc('Measure binding declarations, consumers, provider enrollment, temporal coherence, and advisory resolution routes.')]
[group('check')]
[no-exit-message]
check-bindings:
    @uv run --no-sync python -m dev.test_runs.command --family test-runs --label check-bindings --signal binding-signal -- uv run --no-sync python -m dev.registry.bindings --strict

[doc('Prove one named generated registry target is current without publishing it.')]
[group('check')]
check-registry-target-current MODELO REVISION SOURCE_REF FILING_YEAR PERIOD:
    @uv run --no-sync python -m dev.registry.pipeline target-current {{MODELO}} {{REVISION}} {{SOURCE_REF}} {{FILING_YEAR}} {{PERIOD}}

# Validity, runtime-load and integrity all run, every time. Integrity walks the
# full registry, legal-corpus and authority-artifact fail-closed surface, and it
# begins by refusing a published authority that does not record the identity of
# the registry and source evidence as they stand, so it is the check that proves
# the gate's subject. It used to be skipped unless `git diff` since a base ref
# named a path under a hard-coded prefix. A quality gate may not take its
# authority from the Git index, a diff or branch state: the answer depends on
# which base ref the runner chose and on what happens to be committed, not on
# the source tree being verified, and the prefixes silently stopped matching
# when the published authority moved out of the packaged tree. A gate that
# quietly verifies nothing is worse than a slow one.
[doc('Run the registry validity, runtime-load and integrity gates.')]
[group('check')]
check-registry-gate:
    @uv run --no-sync python -m dev.registry.conformance valid
    @uv run --no-sync python -m dev.registry.conformance runtime-load
    @uv run --no-sync python -m dev.registry.conformance integrity

[doc('Fail on a new year-dependent registry declaration or a baseline entry that no longer occurs.')]
[group('check')]
check-registry-year-independence:
    @uv run --no-sync python -m dev.test_runs.command --family test-runs --label check-registry-year-independence -- uv run --no-sync python -m dev.registry.analysis.year_independence_gate --check

# Verify every Sphinx cross-reference in a docstring names a symbol that
# still exists, across every package under src/; a dangling target fails the build.
[doc('Verify every src/ docstring cross-reference resolves to a real symbol.')]
[group('check')]
check-docstring-references:
    @uv run --no-sync python -m dev.quality.docstring_reference_targets

# The operation contract manifest is generated from the eager production
# registry and shipped as package data; contract readers never compose it.
[doc('Regenerate the operation contract manifest from the registered operations.')]
[group('generate')]
generate-operation-contract-manifest:
    @uv run --no-sync python -m dev.operation_contract_manifest.generate

[doc('Verify the shipped operation contract manifest matches the registered operations; read-only and blocking.')]
[group('check')]
check-operation-contract-manifest:
    @uv run --no-sync python -m dev.operation_contract_manifest.generate --check

# ── Generated fixture projections ───────────────────────────────────────────
# Every family is declared once in dev/fixture_projections/registry.py. A digest
# stamp records the content each family's outputs were produced from, so
# freshness never reads a modification time. Test processes never seed. The
# window projections are generated into build/<preset>/fixtures/window of the
# host's own configure preset, the same directory that preset's CMake build
# seeds, binds to the frontend's @fixtures alias and hands to the Rust tests;
# they are never committed.

[doc('Produce the fixture projections that are not fresh, adopting unstamped outputs their check proves; FAMILY narrows to one.')]
[group('generate')]
fixtures-seed FAMILY="":
    @uv run --no-sync python -m dev.fixture_projections seed {{FAMILY}}

[doc('Produce the window projections the desktop frontend imports, into the build tree of the host preset, for a runner with no native build.')]
[group('generate')]
fixtures-seed-window:
    @uv run --no-sync python -m dev.fixture_projections seed --window

[doc('Print the window projections directory of the host preset, where fixtures-seed-window writes.')]
[group('generate')]
fixtures-window-directory:
    @uv run --no-sync python -c "from dev.fixture_projections.location import window_projections; print(window_projections())"

[doc('Produce every fixture projection, or FAMILY, whatever its stamp says.')]
[group('generate')]
fixtures-seed-force FAMILY="":
    @uv run --no-sync python -m dev.fixture_projections seed --force {{FAMILY}}

[doc('Report each fixture projection as fresh, stale with the changed inputs, unstamped or missing; read-only.')]
[group('check')]
fixtures-status FAMILY="":
    @uv run --no-sync python -m dev.fixture_projections status {{FAMILY}}

[doc('Validate the personas and run every fixture producer check; writes no fixture.')]
[group('check')]
fixtures-check FAMILY="":
    @uv run --no-sync python -m dev.fixture_projections check {{FAMILY}}

# A hosted runner starts from a bare checkout, which holds no generated window
# projection for `fixtures-check` to compare. This gate produces the generated
# families whose check compares stored output, then runs every check, so a
# failing producer or a rendering that differs between the two runs still fails.
[doc('Produce the generated fixture projections a bare checkout lacks, then run fixtures-check; the merge gate lane.')]
[group('check')]
fixtures-gate:
    @uv run --no-sync python -m dev.ci.fixture_gate

# A full Modelo envelope build takes many minutes, so the two-build proof runs
# on a schedule or by hand rather than in every fixtures-check.
[doc('Run fixtures-check and also build each producer family twice in .tmp/, comparing the bytes; a family with no such build fails as determinism undeclared.')]
[group('check')]
fixtures-check-determinism FAMILY="":
    @uv run --no-sync python -m dev.fixture_projections check --determinism {{FAMILY}}

[doc('Remove generated fixture projections; refuses families whose outputs are committed.')]
[group('maintenance')]
fixtures-clean FAMILY="":
    @uv run --no-sync python -m dev.fixture_projections clean {{FAMILY}}

# ── Canonical code checks ────────────────────────────────────────────────────

[doc('Regenerate the finite metadata authority used by the import loadability census.')]
[group('generate')]
generate-import-load-targets:
    @uv run --no-sync python -m dev.quality.import_load_probe --compile-targets

[doc('Verify import boundaries and import forms; read-only and blocking.')]
[group('check')]
[no-exit-message]
check-import-boundaries:
    @uv run --no-sync python -m dev.test_runs.command --family test-runs --label check-import-boundaries --signal import-boundaries -- uv run --no-sync python -m dev.quality.import_gate

# Each exclude regex is single-quoted so sh and pwsh both pass it byte-for-byte;
# the dev.quality.suite row carries the same arguments.
[doc('Verify dependency declarations against the source tree; read-only and blocking.')]
[group('check')]
check-dependency-declarations:
    @uv run --no-sync python -m dev.quality.quiet deptry src/cadrumo src/cadrumo_client src/cadrumo_runtime src/cadrumo_mcp src/cadrumo_agent_service dev/registry --known-first-party cadrumo --known-first-party cadrumo_mcp --known-first-party cadrumo_agent_service --known-first-party cadrumo_client --known-first-party cadrumo_runtime --known-first-party dev --non-dev-dependency-groups registry --extend-exclude '(?:^|[\\/])test_.*[.]py$' --extend-exclude '(?:^|[\\/])_test_.*[.]py$' --extend-exclude '.*[\\/]tests[\\/].*' --extend-exclude '(?:^|[\\/])_data[\\/]' --extend-exclude '(?:^|[\\/])conftest[.]py$'

[doc('Verify every src/ package module is reachable from a shipped entrypoint or used by dev/; read-only and blocking.')]
[group('check')]
check-module-reachability:
    @uv run --no-sync python -m dev.quality.unreachable_module_coverage

[doc('Verify every src/ package symbol is used by shipped code or dev/; read-only and blocking.')]
[group('check')]
check-symbol-usage:
    @uv run --no-sync python -m dev.quality.unused_symbol_coverage

[doc('Verify every src/ package export is consumed by production code; read-only and blocking.')]
[group('check')]
check-export-consumption:
    @uv run --no-sync python -m dev.quality.unconsumed_export_coverage

[doc('Verify every src/ secure store has a production write path; read-only and blocking.')]
[group('check')]
check-secure-store-write-paths:
    @uv run --no-sync python -m dev.quality.secure_store_write_path

[doc('Verify every readable live snapshot surface has a writer in any src/ package; read-only and blocking.')]
[group('check')]
check-persistence-write-paths:
    @uv run --no-sync python -m dev.quality.write_path_coverage

# ── Repository/control-plane checks ─────────────────────────────────────────

[doc('Run identity, API-stub, and workflow checks as one read-only repository aggregate.')]
[group('check')]
check-repository:
    @uv run --no-sync python -m dev.identity
    @just check-docs-api
    @uv run --no-sync python -m dev.actionlint

# Verify workflow syntax and shell contracts without changing workflows. If
# actionlint is unavailable, `just setup` installs the pinned version.
[doc('Verify workflow syntax and shell contracts without changing workflows.')]
[group('check')]
check-workflows:
    @uv run --no-sync python -m dev.actionlint

# Static security audit of workflows and actions: credential persistence,
# token scope, template injection, cache poisoning. Offline, so it needs no
# GitHub token.
[doc('Audit workflow and action security without changing workflows.')]
[group('check')]
check-workflow-security:
    @uvx --from zizmor==1.30.1 zizmor --offline --min-severity medium .github/

# Manual replay of the uninstalled prek configuration. `--all-files` is
# mandatory: staged-file replay may use prek's stash/restore isolation.
[doc('Manually replay the uninstalled prek checks over all files; excluded from aggregates.')]
[group('check')]
check-hooks:
    @uv run --no-sync python -m dev.quality.quiet uv run --no-sync prek run --all-files

# Gate on published vulnerability advisories for every pinned dependency. The
# check is read-only but needs network access; it exits 1 for findings and 7
# when advisory data cannot be obtained, so unavailable data is never green.
[doc('Gate on published vulnerability advisories for every pinned dependency; read-only, blocking, network required.')]
[group('check')]
check-dependency-vulnerabilities:
    @uv run --no-sync python -m dev.audit.dependency_audit

[doc('Run the blocking semgrep scan against the full source tree; read-only.')]
[group('check')]
check-security-full:
    @uvx --from semgrep==1.182.1 semgrep --config .semgrep/rules/ --error --strict --no-git-ignore src/cadrumo/

# Cheap dependency-surface preflight: verify pyproject, optional-extra registry,
# and frozen core/all-extras/all-groups exports before any artifact work.
[doc('Run the packaging dependency and lockfile preflight.')]
[group('test')]
test-packaging-dependencies:
    @uv run --no-sync python -m dev.packaging.dependency_surface

# Verify the packaging preflight command contracts. The marker expression is
# stated explicitly and kept equal to the campaign driver's parallel preflight
# pass (`dev.packaging.campaign`), so this local gate and a release leg select
# the same set. `dev/packaging/tests` is mixed-marker: inheriting the default
# `-m 'unit and ...'` expression from pyproject silently deselected every
# integration contract in it -- including the modules named for the
# packaging, Scoop, Homebrew, and Docker workflows the campaign runs this
# preflight ahead of -- and still exited zero.
# The excluded `serial` tests are not dropped silently: every one of them is
# owned by `test-packaging-serial`, and the installed-oracle cohort
# additionally by the narrower `test-installed-oracles`.
# `serial` is excluded by MARKER rather than left to the scheduler: an item
# selected here would be held out of the run by the collection hook behind a
# warning, which is a green summary over a test that never executed. `perf` is
# excluded by its registered policy, which holds it out of every per-push lane.
# The source-data preflight is a first-class packaging preflight concern. It
# stays separate from dependency checks so a caller can report which input
# failed before any cohort or artifact work begins.
[doc('Run the packaging source-data preflight.')]
[group('test')]
test-packaging-source:
    @uv run --no-sync python -m dev.packaging.source_preflight

# Structural packaging tests are the portable, non-serial contract population.
# Every marker is explicit because this directory mixes unit, integration,
# serial, performance, and capability-qualified tests.
# The native packaging tool keeps its own contracts in `tests` packages beside
# its modules, so its whole tree is swept rather than one directory named, and
# `native/tests` holds the smoke scripts the packaged interpreter runs rather
# than pytest modules. A test written into either is collected here instead of
# by nothing.
[doc('Run portable non-serial packaging contract tests with explicit marker boundaries.')]
[group('test')]
test-packaging-contracts:
    @uv run --no-sync pytest -v -n auto --no-loadscope-reorder -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" dev/packaging/tests dev/packaging/native native/tests packaging/homebrew/tests

[doc('Run packaging dependency, source, and contract preflight as independent verdicts.')]
[group('test')]
test-packaging-preflight: test-packaging-dependencies test-packaging-source test-packaging-contracts

# Operator-run: generate the committed AEAT manual PDF corpus-text sidecars
# after a corpus PDF changes. The sidecars are load-bearing for registry
# evidence validation, so re-run this and commit the regenerated JSON.
[doc('Generate the committed AEAT manual PDF corpus-text sidecars after a corpus PDF changes; writes committed derived state.')]
[group('generate')]
generate-corpus-text:
    @uv run --no-sync python -m dev.corpus.extract_manual_corpus_text

# Freshness gate: fail (without writing) when any committed corpus-text sidecar
# is stale or missing against its source PDF.
[doc('Freshness gate: fail when any committed corpus-text sidecar is stale or missing against its source PDF.')]
[group('check')]
check-corpus-text:
    @uv run --no-sync python -m dev.corpus.extract_manual_corpus_text --check

# Operator-run: generate committed normative HTML and record-design workbook
# sidecars after their authoritative corpus sources change.
[doc('Generate committed corpus HTML and workbook sidecars after source changes; writes committed derived state.')]
[group('generate')]
generate-corpus-sidecars:
    @uv run --no-sync python -m dev.corpus.extract_corpus_sidecars

# Freshness gate: compare every enrolled HTML/workbook sidecar with the exact
# current extractor output without writing.
[doc('Freshness gate: fail when committed corpus HTML or workbook sidecars drift from source.')]
[group('check')]
check-corpus-sidecars:
    @uv run --no-sync python -m dev.corpus.extract_corpus_sidecars --check

# Build every distribution the release publishes, then refuse any file the index
# would reject on size. Same two operations the publish workflow performs, in the
# same order, so the local run and the hosted one can disagree only about the host.

[doc('Build exactly the distributions published to users.')]
[group('build')]
build-release: build-distributions

[doc('Build every published distribution and refuse any file over the index cap.')]
[group('build')]
build-distributions: check-operation-contract-manifest
    @uv run --no-sync python -B -m dev.packaging.build_storage --work build/distributions-work -- uv build --out-dir build/distributions .
    @uv run --no-sync python -B -m dev.packaging.build_storage --work build/distributions-work -- uv build --out-dir build/distributions packaging/cadrumo_data_manuals
    @uv run --no-sync python -B -m dev.packaging.build_storage --work build/distributions-work -- uv build --out-dir build/distributions packaging/cadrumo_data_official
    @uv run --no-sync python -B -m dev.packaging.build_storage --work build/distributions-work -- uv build --out-dir build/distributions packaging/cadrumo_data_normatives
    @uv run --no-sync python -B -m dev.packaging.distribution_cap --directory build/distributions

# Run source and binary compatibility probes for every row in the checked-in
# runtime inventory. The release cohort is built once; binary rows consume its
# sealed bytes and never rebuild per runtime. Stable failures are blocking,
# while the inventory's prerelease canary remains visible as advisory evidence.
[doc('Run inventory-driven source and binary compatibility probes for every declared Python runtime.')]
[group('test')]
test-python-compatibility:
    uv run --no-sync python -m dev.ci.python_runtime_sweep

[doc('Construct the temporary Python packaging cohort once for artifact qualification.')]
[group('build')]
build-packaging-cohort: test-packaging-source
    @uv run --no-sync python -B -m dev.packaging.python_cohort build --output build/packaging-smoke-cohort/python

# Own the rest of the serial contracts in this directory. The preflight lane
# selects `not serial` because these must not run concurrently, and the oracle
# lane above names one module, so without this recipe the remaining serial
# tests here have no packaging-scoped owner: reaching them means running the
# tree-wide `test-integration-serial`, and someone verifying packaging alone
# gets a green result that never touched them. Depends on the cohort because
# several of these install the built wheels; the ones that do not are
# unaffected by having it.
# The expression keys on `serial` alone rather than on `integration and serial`:
# two serial contracts here carry `unit`, and the narrower expression left them
# owned by nothing that runs them -- selected by the preflight lane, held out
# of it by the scheduler, and outside this one. Guarded by
# `dev/packaging/tests/test_preflight_recipe_selection.py`.
[doc('Run the portable packaging campaign against one sealed temporary cohort.')]
[group('test')]
test-packaging-portable:
    @uv run --no-sync python -B -m dev.packaging.campaign --profile portable

[doc('Run the CI packaging campaign against one sealed temporary cohort.')]
[group('test')]
test-packaging-ci:
    @uv run --no-sync python -B -m dev.packaging.campaign --profile ci

# The oracle tests that build their own cohort carry `external_tool`: the build
# acquires the lock-selected runtime wheels, which the dependency set does not
# install and the test network guard refuses to fetch. The first line is the
# one path that may reach the index: it warms the runtime wheel cache from
# uv.lock by exact version and SHA-256 and re-verifies every entry. The test
# run is then served from that cache with the network guard still armed.
# The expression does not exclude `external_tool`, so this recipe stays the one
# owner of the whole module, including its cohort-free source check.
# `windows_only` stays with `test-windows`, which drives the development
# environment's installed launchers rather than the sealed cohort.
[doc('Warm the runtime wheel cache from uv.lock (network), then run the installed-oracle cohort tests offline (external_tool marker).')]
[group('test')]
test-installed-oracles:
    @uv run --no-sync python -B -m dev.packaging.runtime_wheelhouse warm-cache
    @uv run --no-sync pytest -v -n0 -m "integration and serial and not windows_only" dev/packaging/tests/test_installed_oracles.py

[doc('Run non-performance serial packaging contracts against the sealed cohort.')]
[group('test')]
test-packaging-serial: build-packaging-cohort
    @uv run --no-sync pytest -v -n0 -m "serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" --ignore=dev/packaging/tests/test_installed_oracles.py dev/packaging/tests

[doc('Run packaging artifact qualification: installed oracles, serial contracts, runtimes, and channels.')]
[group('test')]
test-packaging-artifacts: test-installed-oracles test-packaging-serial test-python-compatibility test-channel-artifacts

# ── Native build ─────────────────────────────────────────────────────────────

# CMake owns the native build graph; these recipes enter it through the host's
# configure preset, which confines generated build outputs to the declared
# binary directory. External tools retain their machine-managed cache locations.
#
# One configure preset per enrolled host. An unenrolled host leaves the
# selection empty and is refused before anything is provisioned. Windows names
# its build presets by configuration alone; every other host prefixes them with
# its configure preset.
native_host := os() + "-" + arch()
native_preset := if native_host == "windows-x86_64" { "windows-x64" } else if native_host == "linux-x86_64" { "linux-x86-64" } else if native_host == "linux-aarch64" { "linux-aarch64" } else if native_host == "macos-aarch64" { "macos-arm64" } else { "" }
native_build_preset_prefix := if os() == "windows" { "" } else { native_preset + "-" }

# Validate the externally provisioned development tools through CMake.
[doc('Validate existing native build tools; never creates a Python environment.')]
[group('setup')]
setup-native-builder: (_native-configure "Release")
    cmake --build --preset {{ if native_host == "windows-x86_64" { "release" } else { native_preset + "-release" } }} --target setup-native-builder

[private]
_native-selection CONFIGURATION:
    @{{ if native_preset == "" { error("No native configure preset is enrolled for host " + native_host) } else if CONFIGURATION =~ '^(Debug|Release)$' { "" } else { error("CONFIGURATION must be Release or Debug, not " + CONFIGURATION) } }}

# CMake validates existing developer tools and owns authority publication.
[private]
_native-configure CONFIGURATION: (_native-selection CONFIGURATION)
    cmake --preset {{native_preset}} -UCADRUMO_STAGE_REFRESH

# Each recipe below names one CMake target and lets CMake build what that
# target depends on: `verify` and `zip` build the bundle first, and
# `verify-package` packages first. CONFIGURATION is `Release` or `Debug`; any
# other value is refused before anything runs.
[doc('Configure the host preset with the existing development interpreter and build a native target, the bundle by default.')]
[group('build')]
build-native CONFIGURATION="Release" TARGET="bundle": (_native-configure CONFIGURATION)
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target {{quote(TARGET)}}

# A development stage refresh: the one configure that requests it builds only
# the staged application, reusing this tree's earlier documentation build and
# skipping the window projections, installers and delivery checks. Its stage
# is marked and refused by every package, installer and verification target;
# the next recipe's configure restores the complete graph.
[doc('Bring the staged application up to date for development, without docs, fixtures, installers or delivery checks.')]
[group('build')]
refresh-native-app CONFIGURATION="Release": (_native-selection CONFIGURATION)
    cmake --preset {{native_preset}} -DCADRUMO_STAGE_REFRESH=ON
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target app-payload

[doc('Build the native bundle and run ordinary CTest verification, excluding the opt-in live lane.')]
[group('test')]
test-native-bundle CONFIGURATION="Release": (_native-configure CONFIGURATION)
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target verify

# These package-stage acceptance tests are deliberately opt-in. They assert
# behavior of the real staged application programs and require an interactive
# Windows credential store; ordinary verification excludes their CTest label.
[doc('Run the opt-in CTest cases that assert the staged native package on Windows.')]
[group('test')]
test-native-live CONFIGURATION="Release": (_native-configure CONFIGURATION)
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target verify-native-live

# The component engine's tests on Linux. CTest's application.rust runs the crate only
# on the host that builds the native package, and ordinary native verification builds
# it on Windows, so Linux behaviour (archive layout, process groups, file modes) is
# proven here: on a Linux host directly, on Windows inside WSL. The second command is
# the transfer fault set against local TLS servers, whose full-disk case needs Linux.
# The tests run against the checkout in place with Cargo's output outside it, on the
# Rust release that `native/toolchain.json` pins; another release is refused before
# anything compiles.
[doc('Run the native component engine (provisioning) tests on Linux: directly on Linux, through WSL on Windows.')]
[group('test')]
[linux]
test-native-provisioning-linux:
    #!/usr/bin/env bash
    set -euo pipefail
    pinned="$(sed -n 's/^ *"rust": *"\([^"]*\)".*/\1/p' native/toolchain.json)"
    actual="$(rustc --version | cut -d' ' -f2)"
    if [[ -z "$pinned" || "$actual" != "$pinned" ]]; then
        echo "rustc $actual is not the pinned Rust toolchain ${pinned:-(unread)} from native/toolchain.json" >&2
        exit 2
    fi
    export CARGO_TARGET_DIR="${CADRUMO_PROVISIONING_CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/cadrumo/native-provisioning-target}"
    cargo test --locked --manifest-path native/application/Cargo.toml --lib provisioning:: -- --test-threads=2
    cargo test --locked --manifest-path native/application/Cargo.toml --features test-support --test provisioning_faults -- --test-threads=2

[doc('Run the native component engine (provisioning) tests on Linux: directly on Linux, through WSL on Windows.')]
[group('test')]
[windows]
test-native-provisioning-linux:
    wsl.exe --cd {{quote(justfile_directory())}} --exec just test-native-provisioning-linux

# CI gets the per-machine agent checkout from a repository variable. It must be
# passed as a CMake cache argument, because CMake deliberately ignores the
# process environment for this selection.
[doc('Configure the native package from the repository agent-source variable and run ordinary native verification.')]
[group('test')]
test-native-ci AGENT_SOURCE_DIR CONFIGURATION="Release": (_native-selection CONFIGURATION)
    @{{ if trim(AGENT_SOURCE_DIR) == "" { error("AGENT_SOURCE_DIR must name the cadrumo-agent project directory") } else { "" } }}
    cmake --preset {{native_preset}} -D{{ if os() == "windows" { "'CADRUMO_PACKAGE_AGENT_SOURCE_DIR=" + replace(AGENT_SOURCE_DIR, "'", "''") + "'" } else { quote("CADRUMO_PACKAGE_AGENT_SOURCE_DIR=" + AGENT_SOURCE_DIR) } }}
    just test-native-bundle {{CONFIGURATION}}

# The merge gate's frontend and Rust job configures the host preset once with
# the runner's agent checkout; the later configures of test-frontend and
# test-native keep that cache value.
[doc('Configure the host preset with the cadrumo-agent project directory as its CMake cache value.')]
[group('setup')]
configure-native-agent AGENT_SOURCE_DIR: (_native-selection "Debug")
    @{{ if trim(AGENT_SOURCE_DIR) == "" { error("AGENT_SOURCE_DIR must name the cadrumo-agent project directory") } else { "" } }}
    cmake --preset {{native_preset}} -D{{ if os() == "windows" { "'CADRUMO_PACKAGE_AGENT_SOURCE_DIR=" + replace(AGENT_SOURCE_DIR, "'", "''") + "'" } else { quote("CADRUMO_PACKAGE_AGENT_SOURCE_DIR=" + AGENT_SOURCE_DIR) } }}

[doc('Build the native bundle and package it as the distributable ZIP.')]
[group('build')]
build-native-package CONFIGURATION="Release": (_native-configure CONFIGURATION)
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target zip

[doc('Package the native bundle and verify the extracted ZIP artifact.')]
[group('test')]
test-native-package CONFIGURATION="Release": (_native-configure CONFIGURATION)
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target verify-package

[doc('Build one bundle and ZIP, then run native and extracted-artifact verification in the same graph.')]
[group('test')]
test-native-release CONFIGURATION="Release": (_native-configure CONFIGURATION)
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target verify-release

# The Rust crates under native/ are gated by CTest tests labelled rust_quality: rustfmt,
# clippy with warnings denied, and cargo-deny against native/deny.toml. The generated
# contract and metadata they compile against are built first; the ordinary native
# verification (test-native-bundle) already selects these tests too.
[doc('Run the native Rust fmt, clippy and cargo-deny CTest gates; read-only apart from build outputs, network required for advisories.')]
[group('check')]
check-rust CONFIGURATION="Debug": (_native-configure CONFIGURATION)
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target native_contract native_metadata
    ctest --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} -L rust_quality --no-tests=error

[doc('Run the desktop frontend type, lint, design-system and formatting checks through CMake.')]
[group('check')]
check-frontend CONFIGURATION="Debug": setup-desktop-frontend fixtures-seed (_native-configure CONFIGURATION)
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target desktop-frontend-check

# The window's specs and type checks read the generated fixture projections, so
# seeding comes first, after the frontend packages one producer runs from; both
# do nothing on a current tree.
[doc('Install the frontend packages, seed the fixture projections, then run the desktop frontend checks and Playwright specs through CMake.')]
[group('test')]
test-frontend CONFIGURATION="Debug": registry-publish-authority-if-authority-stale setup-desktop-frontend fixtures-seed (_native-configure CONFIGURATION)
    cmake --preset {{native_preset}} -DCADRUMO_DESKTOP_FRONTEND_TEST_WORKERS={{frontend_test_workers}}
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target desktop-frontend-check
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target desktop-frontend-test

# The host's Rust unit tests are the CTest cases named `*.rust`, with the launch
# tests of the platform crate and the manager's supervision; the bundle,
# staged-package and external-tool cases stay with test-native-bundle. None of
# them launches a package, so they compile the contract no package embeds, or
# one binding an obviously fake client, and need no publisher provisioning. Of
# the projections they read only the Modelo envelopes, so only that family is
# seeded, into the host's build tree, and CMake names that directory to the
# tests. Its producer runs from the frontend's packages, so they come first.
[doc('Seed the Modelo envelopes, then run the native Rust unit and launch tests without building the bundle or needing publisher provisioning.')]
[group('test')]
test-native CONFIGURATION="Debug": setup-desktop-frontend (fixtures-seed "modelo-envelopes") (_native-configure CONFIGURATION)
    cmake --build --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} --target native_contract_unprovisioned native_contract_synthetic rust_platform_consumer
    ctest --preset {{native_build_preset_prefix}}{{lowercase(CONFIGURATION)}} -R '[.]rust$|^platform[.]resolver$|^manager[.]supervision$' --no-tests=error

[doc('Run the existing frontend and Rust quality gates; requires the configured native toolchain and advisory network access.')]
[group('check')]
check-native-code CONFIGURATION="Debug":
    @uv run --no-sync python -m dev.quality.suite --native-only --configuration {{CONFIGURATION}}

# Drives only the package's own programs on a disposable root: profile, sign-in,
# CLI and MCP reads, stdin-closed stop, and an unchanged installed default root.
# Stored sign-ins need a logon whose native credential store works.
[doc('Accept the caller-owned runtime (cadrumo-runtime --configured-root) of a built package on a disposable storage root.')]
[group('test')]
verify-caller-owned-runtime PACKAGE:
    uv run --no-sync python -m dev.runtime_lifecycle.caller_owned_root --package {{quote(PACKAGE)}}

[doc('Prove a review-gated operation is rejected without changing its row and applied exactly once, through a built package.')]
[group('test')]
verify-reviewed-operation PACKAGE *ARGS:
    uv run --no-sync python -m dev.runtime_lifecycle.reviewed_operation --package {{quote(PACKAGE)}} {{ARGS}}

[doc('Prove the live agent reads and changes a signed-in profile through Cadrumo tools (--package DIR); spends model credit.')]
[group('test')]
verify-agent-live *ARGS:
    uv run --no-sync python -m dev.runtime_lifecycle.agent_live {{ARGS}}

test-agent-service PACKAGE PROVIDER="claude":
    uv run --no-sync pytest -v -s -n0 -m integration dev/runtime_lifecycle/tests/agent_service --lifecycle-package {{quote(PACKAGE)}} --agent-provider-cli {{quote(PROVIDER)}}

[doc('Verify the external agent protocol declarations; requires CADRUMO_DEV_AGENT_CHECKOUT with its installed environment.')]
[group('test')]
test-agent-protocol:
    uv run --no-sync pytest -v -n0 -m external_tool dev/quality/tests/test_agent_prefix_spelling.py

# ── Devcontainer ─────────────────────────────────────────────────────────────

# Two questions about the same artifacts. actionlint asks whether the YAML is
# well-formed and its expressions resolve; the CI contract asks whether a `run:`
# step is calling a recipe or re-implementing one. A workflow can be perfectly
# valid YAML and still install `just` with an unpinned `scoop install`, which
# is what two Windows legs here did.

# ── Code mutations (Write) ──────────────────────────────────────────────────

# Apply bounded repairs only to Python files the caller explicitly owns. The
# wrapper never reads or changes Git state and never broadens an omitted path
# to the repository. Remaining Ruff/ty diagnostics are advisory; operational
# failures still fail the recipe.
[doc('Repair one explicitly named Python file with Ruff, ty, then Ruff format; mutating and never a gate.')]
[group('fix')]
fix-code PATH:
    @uv run --no-sync python -m dev.quality.fixes {{quote(PATH)}}

# Auto-repair every lint violation that carries a safe source fix (ruff check --fix).
[group('fix')]
fix-style:
    @uv run --no-sync ruff check --fix .

# Auto-sort imports only (ruff I-rule safe source fixes).
[group('fix')]
fix-imports:
    @uv run --no-sync ruff check --select I --fix .

# Auto-format Python source files (ruff format).
[group('fix')]
fix-format:
    @uv run --no-sync ruff format .

# Locale operations keep blocking observation, status reporting, generation,
# and curated catalogue mutation separate. The blocking audit is `check-locales`.
[doc('Report the authored, key-echo, blank, absent, and extra state of each locale catalogue; read-only.')]
[group('locale')]
[no-exit-message]
locales-status:
    @uv run --no-sync python -m dev.test_runs.command --family test-runs --label locales-status --signal locales-status -- uv run --no-sync python -m dev.locales status --json

[doc('Generate locale catalogue leaves from the live translation-key surface; writes catalogue source state.')]
[group('locale')]
locales-scaffold:
    uv run --no-sync python -m dev.locales scaffold

[doc('Set one curated locale value through the catalogue authority; mutates the named catalogue.')]
[group('locale')]
locales-set LOCALE KEY VALUE:
    uv run --no-sync python -m dev.locales set {{LOCALE}} {{KEY}} {{quote(VALUE)}}

[doc('Apply a locale value manifest through the catalogue authority; mutates only its named catalogues.')]
[group('locale')]
locales-set-batch MANIFEST:
    uv run --no-sync python -m dev.locales set-batch {{quote(MANIFEST)}}

[doc('Move a locale key subtree through the catalogue authority; refuses conflicts by default.')]
[group('locale')]
locales-move SOURCE *DESTINATIONS:
    uv run --no-sync python -m dev.locales move {{SOURCE}} {{DESTINATIONS}}

[doc('Move Modelo revision locale keys only to registry-declared destinations; refuses conflicts by default.')]
[group('locale')]
locales-move-revision MODELO SOURCE_REVISION *DESTINATION_REVISIONS:
    uv run --no-sync python -m dev.locales move-revision {{MODELO}} {{SOURCE_REVISION}} {{DESTINATION_REVISIONS}}

[doc('Canonicalize product-identity references in locale catalogues; mutates the selected catalogue set.')]
[group('locale')]
locales-canonicalize-product-identity LOCALE="":
    uv run --no-sync python -m dev.locales canonicalize-product-identity {{ if LOCALE == "" { "" } else { "--locale " + LOCALE } }}

[doc('Remove one exact locale key through the catalogue authority; refuses an absent key.')]
[group('locale')]
locales-remove LOCALE KEY:
    uv run --no-sync python -m dev.locales remove {{LOCALE}} {{KEY}}

[doc('Remove a locale key manifest through the catalogue authority; refuses missing keys by default.')]
[group('locale')]
locales-remove-batch MANIFEST:
    uv run --no-sync python -m dev.locales remove-batch {{quote(MANIFEST)}}

# Registry lifecycle mutations keep authority publication, target publication,
# and digest-bound republication as separate operator actions.
[doc('Publish only the validated runtime registry authority artifact.')]
[group('maintenance')]
registry-publish-authority:
    @uv run --no-sync python -m dev.registry.pipeline publish-authority

# The currency question is a content read with no compilation, so asking it
# costs seconds where republishing costs minutes. That is what makes this safe
# to run unconditionally after a registry edit: a current artifact is left
# byte-for-byte alone and the step reports `published=skipped-current`.
[doc('Publish the runtime registry authority only when the published artifact is stale.')]
[group('maintenance')]
registry-publish-authority-if-authority-stale:
    @uv run --no-sync python -m dev.registry.pipeline publish-authority --if-stale

[doc('Publish only one named static generated registry target tree.')]
[group('maintenance')]
registry-publish-target MODELO REVISION SOURCE_REF FILING_YEAR PERIOD:
    @uv run --no-sync python -m dev.registry.pipeline publish-target {{MODELO}} {{REVISION}} {{SOURCE_REF}} {{FILING_YEAR}} {{PERIOD}}

[doc('Republish one named target only with its expected reviewed manifest digest.')]
[group('maintenance')]
registry-republish-target MODELO REVISION SOURCE_REF FILING_YEAR PERIOD EXPECTED_MANIFEST_SHA256:
    @uv run --no-sync python -m dev.registry.pipeline republish-target {{MODELO}} {{REVISION}} {{SOURCE_REF}} {{FILING_YEAR}} {{PERIOD}} {{EXPECTED_MANIFEST_SHA256}}

[doc('Scaffold a new modelo with explicit applicability coordinates.')]
[group('maintenance')]
registry-modelo-scaffold MODELO REVISION VALID_FROM YEAR_FROM PERIOD:
    @uv run --no-sync python -m dev.registry.newmodelo scaffold {{MODELO}} {{REVISION}} --valid-from {{VALID_FROM}} --year-from {{YEAR_FROM}} --period {{PERIOD}}

[doc('Create only a delta revision manifest for an existing modelo; preserves its manifest and declarations.')]
[group('maintenance')]
registry-modelo-new-edition MODELO REVISION VALID_FROM YEAR_FROM PERIOD:
    @uv run --no-sync python -m dev.registry.newmodelo new-edition {{MODELO}} {{REVISION}} --valid-from {{VALID_FROM}} --year-from {{YEAR_FROM}} --period {{PERIOD}}

[doc('Render the registry modelo contributor checklist.')]
[group('maintenance')]
registry-modelo-checklist:
    @uv run --no-sync python -m dev.registry.newmodelo checklist

[doc('Report declared form layouts and casilla placement coverage for every modelo revision.')]
[group('report')]
report-registry-form-layout-coverage:
    @uv run --no-sync python -m dev.registry.form_layout coverage

[doc('Write declared registry governance provenance for one named revision.')]
[group('maintenance')]
registry-governance-stamp REGISTRY_ROOT MODELO REVISION ENGINEERED_BY="" CLEAR_ENGINEERED_BY="false" REVIEW_STATUS="" REVIEWED_BY="" REVIEWED_AT="":
    @uv run --no-sync python -m dev.registry.conformance stamp {{MODELO}} {{REVISION}} --registry-root {{quote(REGISTRY_ROOT)}}{{ if ENGINEERED_BY == "" { "" } else { " --engineered-by " + quote(ENGINEERED_BY) } }}{{ if CLEAR_ENGINEERED_BY == "true" { " --clear-engineered-by" } else { "" } }}{{ if REVIEW_STATUS == "" { "" } else { " --review-status " + quote(REVIEW_STATUS) } }}{{ if REVIEWED_BY == "" { "" } else { " --reviewed-by " + quote(REVIEWED_BY) } }}{{ if REVIEWED_AT == "" { "" } else { " --reviewed-at " + quote(REVIEWED_AT) } }}

[doc('Apply one named modelo edition migration after its round-trip proof; scratch stays under WORK_DIR and the run report under .tmp/logs, which the next clean reclaims.')]
[group('maintenance')]
registry-edition-migrate REGISTRY_ROOT MODELO WORK_DIR:
    @uv run --no-sync python -m dev.registry.edition_delta_migration --registry-root {{quote(REGISTRY_ROOT)}} --modelo {{MODELO}} --work-dir {{quote(WORK_DIR)}} --apply

[doc('Stage one modelo edition migration under WORK_DIR and write its run report under .tmp/logs, which the next clean reclaims; never apply it to the registry.')]
[group('report')]
report-registry-edition-migration REGISTRY_ROOT MODELO WORK_DIR:
    @uv run --no-sync python -m dev.registry.edition_delta_migration --registry-root {{quote(REGISTRY_ROOT)}} --modelo {{MODELO}} --work-dir {{quote(WORK_DIR)}}

# The dev.tui command family is limited to visual-review artefacts: inventory,
# render, snapshot, rasterise, diff, and the foreground review server with its
# notes. It has no service-control or test authority, so one subject wrapper is
# truthful here.
[doc('Run visual-review inventory, rendering, snapshot, rasterisation, diff, review-server, or notes operations.')]
[group('tui')]
tui-review *ARGS:
    @uv run --no-sync python -m dev.tui {{ARGS}}

# The harness command family owns one persistent interactive session: opening,
# replaying, inspecting, and capturing its current walk. It is not a test lane
# and is never an aggregate prerequisite.
[doc('Drive the persistent interactive TUI harness session.')]
[group('tui')]
tui-harness *ARGS:
    @uv run --no-sync python -m dev.tui.harness {{ARGS}}

# ── Testing ──────────────────────────────────────────────────────────────────

pytest_workers := env_var_or_default("CADRUMO_PYTEST_WORKERS", "auto")
# Playwright takes a count, not "auto", and its default saturates a shared host.
frontend_test_workers := env_var_or_default("CADRUMO_FRONTEND_TEST_WORKERS", "4")

# The dedicated harness verdict's members: the ONE declaration of which proofs
# own a child verification pool. Each path is written
# exactly once in this file. The enrolling recipe below runs exactly these, and
# every corpus-walking lane excludes exactly these -- derived with `prepend`,
# never restated, because a member list repeated at five call sites is five
# chances to drift into a lane that silently nests a worker pool inside a pool.
#
# The worker hook sits among hundreds of ordinary unit modules in
# `src/cadrumo/tests`, so naming its directory would drag that whole corpus into
# an outer-serial lane and out of every parallel one; only the file is named.
harness_worker_hook := "src/cadrumo/tests/test_worker_count_hook_harness.py"
harness_sequence_corpus := "dev/docs/tests/test_sequence_corpus.py"
harness_members := harness_worker_hook + " " + harness_sequence_corpus
harness_exclusions := prepend("--ignore=", harness_members)
calculation_exclusions := "--ignore=src/cadrumo/application/calculations --ignore=src/cadrumo/domain/calculations/registry/tests"

[doc('Run the verification harness outside outer worker pools, including the whole sequence corpus.')]
[group('test')]
test-pytest-harness:
    @uv run --no-sync pytest -q -m integration --collect-only -n0 {{harness_worker_hook}}
    @uv run --no-sync pytest -q -m integration --collect-only -n0 {{harness_sequence_corpus}}
    @uv run --no-sync pytest -v -m integration -n0 {{harness_members}}

# Run the unit test suite in parallel, ignoring workbook parity tests. Per-test
# verdicts stream while the lane is running. `durations` is optional and prints
# pytest's slowest-N-tests profile (CI passes a value to keep a rolling
# public log of the suite's heaviest tests; local runs leave it unset).
#
# The reporting flags now live in `[tool.pytest.ini_options]` addopts rather
# than on every lane below, which restated `-rsf --tb=short` thirty-five times.
# `-ra` there supersedes `-rsf`: pytest's default `-r` value is `fE`, so a bare
# `-rs` REPLACES it and the short-summary `FAILED path::test` lines disappear,
# and every triage path this repository documents -- see the background-capture
# rule -- greps the log for `^FAILED`. `a` reports every non-passing outcome, so
# nothing has to be re-added flag by flag. `--tb=short` is there for the same
# reason it always was: a lane with thousands of failures writing a FULL
# traceback each produced a TEN MILLION line log, slower to write than the tests
# were to run and unreadable by any tool.
#
# `-v` stays on the lanes, and is the one reporting flag that does: under `-q` pytest withholds every failure IDENTITY until the
# run completes, so an hour-long lane that is killed, wedged, or simply still
# running tells you nothing at all -- only a growing wall of dots. `-rsf` was
# added earlier for the same class of problem but only helps at the END. Under
# `-v` each worker prints `[gwN] [ NN%] FAILED <nodeid>` the moment the test
# finishes, so `grep -E '^\[gw.*FAILED' suite.log` yields a live fail list
# while the lane is still running. The console is noisier; the capture rule
# already says to redirect to a file, and a greppable file is the point.
[doc('Run the unit test suite in parallel. Streams failure identities as they happen.')]
[group('test')]
test-unit durations="":
    @uv run --no-sync pytest -v -n {{pytest_workers}} --dist=loadfile -m 'unit and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client' {{harness_exclusions}} {{calculation_exclusions}} {{ if durations == "" { "" } else { "--durations=" + durations } }}

# Focused subsystem selectors use the same explicit offline-capability boundary
# as the full lanes. Each runs ordinary tests under xdist and isolation-sensitive
# tests separately at -n0; a focused green therefore cannot hide serial tests.
# The CLI currently has no serial-marked case. Keep the explicit serial pass so a
# future one cannot fall out of the focused selector; pytest exit 5 is accepted
# only for that visible empty selection, never for a collected failure.
[doc('Run all offline CLI tests, splitting parallel and isolation-sensitive serial passes.')]
[group('test')]
[unix]
test-cli:
    #!/usr/bin/env bash
    set -uo pipefail
    failed=0
    uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/entrypoints/cli || failed=1
    uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/entrypoints/cli
    serial_status=$?
    if [[ "$serial_status" -eq 5 ]]; then
        echo "No serial CLI tests are currently declared."
    elif [[ "$serial_status" -ne 0 ]]; then
        failed=1
    fi
    exit "$failed"

[doc('Run all offline CLI tests, splitting parallel and isolation-sensitive serial passes.')]
[group('test')]
[windows]
test-cli:
    #!pwsh
    $ErrorActionPreference = 'Stop'
    $failed = $false
    uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/entrypoints/cli
    if ($LASTEXITCODE -ne 0) { $failed = $true }
    uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/entrypoints/cli
    $serialStatus = $LASTEXITCODE
    if ($serialStatus -eq 5) {
        Write-Host 'No serial CLI tests are currently declared.'
    }
    elseif ($serialStatus -ne 0) {
        $failed = $true
    }
    if ($failed) { exit 1 }

# The TUI currently has no serial-marked case. Keep an explicit serial pass so a
# future one cannot fall out of the focused selector; pytest exit 5 is accepted
# only for that visible empty selection, never for a collected failure.
[doc('Run all offline TUI tests and boundary guards, splitting parallel and serial passes.')]
[group('test')]
[unix]
test-tui:
    #!/usr/bin/env bash
    set -uo pipefail
    failed=0
    uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/entrypoints/tui dev/tui/tests src/cadrumo_runtime/host/tests/frontend/cli/test_tui_launcher.py dev/tests/test_import_quality_gate.py || failed=1
    uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/entrypoints/tui dev/tui/tests src/cadrumo_runtime/host/tests/frontend/cli/test_tui_launcher.py dev/tests/test_import_quality_gate.py
    serial_status=$?
    if [[ "$serial_status" -eq 5 ]]; then
        echo "No serial TUI tests are currently declared."
    elif [[ "$serial_status" -ne 0 ]]; then
        failed=1
    fi
    exit "$failed"

[doc('Run all offline TUI tests and boundary guards, splitting parallel and serial passes.')]
[group('test')]
[windows]
test-tui:
    #!pwsh
    $ErrorActionPreference = 'Stop'
    $failed = $false
    uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/entrypoints/tui dev/tui/tests src/cadrumo_runtime/host/tests/frontend/cli/test_tui_launcher.py dev/tests/test_import_quality_gate.py
    if ($LASTEXITCODE -ne 0) { $failed = $true }
    uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/entrypoints/tui dev/tui/tests src/cadrumo_runtime/host/tests/frontend/cli/test_tui_launcher.py dev/tests/test_import_quality_gate.py
    $serialStatus = $LASTEXITCODE
    if ($serialStatus -eq 5) {
        Write-Host 'No serial TUI tests are currently declared.'
    }
    elseif ($serialStatus -ne 0) {
        $failed = $true
    }
    if ($failed) { exit 1 }

# Calculation coverage is deliberately broader than the application package:
# registry compilation/runtime tests are co-owners of executable tax behavior.
# As with TUI, keep an explicit currently-empty serial pass for future changes.
[doc('Run application calculations plus registry calculation/runtime tests, splitting parallel and serial passes.')]
[group('test')]
[unix]
test-calculations:
    #!/usr/bin/env bash
    set -uo pipefail
    failed=0
    uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/application/calculations src/cadrumo/domain/calculations/registry/tests || failed=1
    uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/application/calculations src/cadrumo/domain/calculations/registry/tests
    serial_status=$?
    if [[ "$serial_status" -eq 5 ]]; then
        echo "No serial calculation tests are currently declared."
    elif [[ "$serial_status" -ne 0 ]]; then
        failed=1
    fi
    exit "$failed"

[doc('Run application calculations plus registry calculation/runtime tests, splitting parallel and serial passes.')]
[group('test')]
[windows]
test-calculations:
    #!pwsh
    $ErrorActionPreference = 'Stop'
    $failed = $false
    uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/application/calculations src/cadrumo/domain/calculations/registry/tests
    if ($LASTEXITCODE -ne 0) { $failed = $true }
    uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/application/calculations src/cadrumo/domain/calculations/registry/tests
    $serialStatus = $LASTEXITCODE
    if ($serialStatus -eq 5) {
        Write-Host 'No serial calculation tests are currently declared.'
    }
    elseif ($serialStatus -ne 0) {
        $failed = $true
    }
    if ($failed) { exit 1 }

# Run the integration test suite in two lanes: the bulk in parallel (xdist,
# excluding serial-marked tests), then the isolation-sensitive `serial`-marked
# tests alone with no workers (-n0). The serial lane exists because a handful of
# tests mutate process-global state (the master-key-provider singleton) and
# flake under `-n auto` interleaving while passing cleanly in isolation.
[doc('Run the integration suite in two lanes: parallel xdist, then the isolation-sensitive serial tests alone.')]
[group('test')]
test-integration: test-integration-parallel test-integration-serial

[doc('Run the pytest harness first, then the portable product unit and integration populations.')]
[group('test')]
test-product: test-pytest-harness test-unit test-integration-parallel test-integration-serial

[private]
_test-registry-collect:
    @uv run --no-sync pytest --collect-only -v -n0 -m "(unit or integration) and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/application/calculations src/cadrumo/domain/calculations/registry/tests dev/registry/tests dev/registry/analysis/tests dev/registry/compiler/tests dev/registry/conformance/tests dev/registry/form_layout/tests dev/registry/aeip/tests dev/registry/newmodelo/tests dev/registry/parity/tests dev/registry/pipeline dev/tests/test_no_casilla_is_routed_to_a_valueless_slot.py dev/tests/test_registry_conformance_gate.py dev/tests/test_registry_identity_enrolment.py

[private]
_test-registry-load:
    @uv run --no-sync python -m dev.registry.conformance source-load

[private]
_test-registry-calculations-parallel:
    @uv run --no-sync pytest -v -n {{ pytest_workers }} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/application/calculations src/cadrumo/domain/calculations/registry/tests

# The serial half of `test-calculations`, so the gate runs a serial-marked
# calculation test the parallel lane excludes. The selection is empty today:
# pytest's exit 5 means none is declared and passes, as in `test-calculations`.
[private]
[unix]
_test-registry-calculations-serial:
    #!/usr/bin/env bash
    set -uo pipefail
    uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/application/calculations src/cadrumo/domain/calculations/registry/tests
    status=$?
    if [ "$status" -ne 0 ] && [ "$status" -ne 5 ]; then
        exit "$status"
    fi

[private]
[windows]
_test-registry-calculations-serial:
    #!pwsh
    $ErrorActionPreference = 'Continue'
    uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" src/cadrumo/application/calculations src/cadrumo/domain/calculations/registry/tests
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 5) { exit $LASTEXITCODE }

# The desktop request tests bundle frontend sources that import the generated
# window projections; test processes never seed, so the lane produces the families
# they read first. A current family is left unchanged.
[private]
_test-registry-seed:
    @uv run --no-sync python -m dev.fixture_projections seed assets-served-words desktop-year-authority assets-register

[private]
_test-registry-conformance: _test-registry-seed
    @uv run --no-sync pytest -v -n {{ pytest_workers }} -m "(unit or integration) and not serial and not perf and not resident_service and not external_tool and not os_keychain and not windows_only and not private_ingest_corpus and not google_publisher_client" dev/registry/tests dev/registry/analysis/tests dev/registry/compiler/tests dev/registry/conformance/tests dev/registry/form_layout/tests dev/registry/aeip/tests dev/registry/newmodelo/tests dev/registry/parity/tests dev/registry/pipeline dev/tests/test_no_casilla_is_routed_to_a_valueless_slot.py dev/tests/test_registry_conformance_gate.py dev/tests/test_registry_identity_enrolment.py

[doc('Collect and load the registry first, then run calculation and conformance populations as one normalized signal.')]
[group('test')]
[no-exit-message]
test-registry: registry-publish-authority-if-authority-stale setup-desktop-frontend
    @uv run --no-sync python -m dev.test_runs.command --family test-runs --label test-registry --signal pytest-summary --expected-lane _test-registry-collect --expected-lane _test-registry-load --expected-lane _test-registry-calculations-parallel --expected-lane _test-registry-calculations-serial --expected-lane _test-registry-conformance -- uv run --no-sync python -m dev.test_runs lanes --json-events --no-evidence --preflight-count 2 --lane-kind _test-registry-collect=collection --lane-kind _test-registry-load=load _test-registry-collect _test-registry-load _test-registry-calculations-parallel _test-registry-calculations-serial _test-registry-conformance

[doc('Run the tooling-owned test-policy, repository-contract, and CI-contract populations.')]
[group('test')]
test-tooling: test-test-policy test-repository-contracts test-ci-contracts

[doc('Run repository test-policy and lane-contract tests, including the lane transport serial population.')]
[group('test')]
test-test-policy:
    @just test-test-policy-parallel
    @just test-test-policy-serial

# The two passes of `test-test-policy` as their own recipes, so the concurrent
# gate can give each its own node and verdict. Each line lives only here.
[doc('Run the parallel pass of the repository test-policy and lane-contract tests.')]
[group('test')]
test-test-policy-parallel:
    @uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" dev/tests dev/test_runs/tests --ignore=dev/tests/test_no_casilla_is_routed_to_a_valueless_slot.py --ignore=dev/tests/test_registry_conformance_gate.py --ignore=dev/tests/test_registry_identity_enrolment.py

[doc('Run the serial pass of the repository test-policy and lane-contract tests, including the lane transport serial population.')]
[group('test')]
test-test-policy-serial:
    @uv run --no-sync pytest -v -n0 -m "integration and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" dev/tests dev/test_runs/tests --ignore=dev/tests/test_no_casilla_is_routed_to_a_valueless_slot.py --ignore=dev/tests/test_registry_conformance_gate.py --ignore=dev/tests/test_registry_identity_enrolment.py

# `docs-check` owns the documentation build's tests. They compile the whole
# site several times over, on the one interpreter that builds it; this lane
# runs once per supported interpreter and would compile it again on each.
[doc('Run repository and developer-tool contract tests outside the registry, packaging, CI, documentation-build, and capability populations.')]
[group('test')]
test-repository-contracts:
    @just test-repository-contracts-parallel
    @just test-repository-contracts-serial

# The desktop live-lane tests evaluate the live Playwright configuration, which
# requires the seeded window projections, so they are seeded first.
[doc('Seed the window projections, then run the parallel pass of the repository and developer-tool contract tests.')]
[group('test')]
test-repository-contracts-parallel: fixtures-seed-window
    @uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not native_package and not resident_service and not private_ingest_corpus and not google_publisher_client" dev/acceptance dev/mcp_eval/tests dev/audit/tests dev/corpus/tests dev/dependency_observation/tests dev/desktop_agent_live/tests dev/docs dev/env/tests dev/fixture_projections/tests dev/identity/tests dev/ingest_harness/tests dev/init/tests dev/locales/tests dev/measure/tests dev/operation_contract_manifest/tests dev/quality/tests dev/readme/tests dev/runtime_lifecycle/tests dev/sanitizer/tests dev/smoke/tests dev/tui/tests dev/tui/harness/tests {{harness_exclusions}} --ignore=dev/docs/tests --ignore=dev/docs/apidocs/tests --ignore=dev/docs/terminology/tests/test_sweep_live_service.py --ignore=dev/quality/tests/test_fixes.py --ignore=dev/quality/tests/test_ty_fix_boundary.py

[doc('Run the serial pass of the repository and developer-tool contract tests.')]
[group('test')]
test-repository-contracts-serial:
    @uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not native_package and not resident_service and not private_ingest_corpus and not google_publisher_client" dev/acceptance dev/mcp_eval/tests dev/runtime_lifecycle/tests/test_installed_linux_refusal_stdio.py

[doc('Run the packaging and container tooling contracts, parallel then serial; the serial pass includes the installed-artifact oracles.')]
[group('test')]
test-release-tooling:
    @uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" dev/packaging/tests dev/packaging/native native/tests packaging/homebrew/tests --ignore=dev/packaging/tests/test_installed_oracles.py
    @uv run --no-sync pytest -v -n0 -m "(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" dev/packaging/tests

# Split into a deterministic half and a `perf` half because the two have
# different host requirements, not because they are separate subjects. The
# `perf` leg asserts thresholds over measured CPU-time, and
# `.github/ci-control-plane.md` records that the one self-hosted Linux X64
# runner is shared with other tenants and other repositories -- so a threshold
# asserted there reports co-residency, not cost. `test-gate` therefore invokes
# only `test-ci-contracts-gate`; the release proof, which owns the machine,
# runs each leg as its own workflow step so a red first leg cannot hide the
# second, and this aggregate is the local convenience. Each leg is called with an explicit
# `just`, never a recipe dependency: `dev.ci.lane_reachability` follows recipe
# bodies, so a dependency-list edge would make these tests read as reachable by
# no CI lane.
[doc('Run CI, repair-safety, deployment, release, and benchmark contracts with independent scheduler verdicts.')]
[group('test')]
test-ci-contracts:
    @just test-ci-contracts-gate
    @just test-ci-perf

[doc('Run the deterministic CI, deployment, and release contracts, holding the CPU-budget gates out.')]
[group('test')]
test-ci-contracts-gate:
    @just test-ci-contracts-parallel
    @just test-ci-contracts-serial

# The deployment contracts read real built pages, so the single-page build
# stays in front of the pass that reads them.
[doc('Build the single-page documentation, then run the parallel pass of the deterministic CI, deployment, and release contracts.')]
[group('test')]
test-ci-contracts-parallel:
    @uv run --no-sync python -m dev.docs.build --single-page docs/index.md
    @uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" dev/ci/tests dev/deploy/tests dev/release/tests dev/quality/tests/test_fixes.py dev/quality/tests/test_ty_fix_boundary.py

# Its own recipe purely to tolerate pytest's exit 5, the way the merge gate's
# serial leg already does. Every serial test these paths held was a CPU budget
# and moved to `test-ci-perf`, so the selection is empty today and a bare
# pytest would fail the lane on an empty collection. The leg stays rather than
# being deleted because the next serial-but-not-perf test to land here would
# otherwise be selected by no lane at all, which
# `dev/tests/test_lane_reachability.py` refuses.
[doc('Run the serial CI, deployment, and release contracts, tolerating an empty selection.')]
[group('test')]
[unix]
test-ci-contracts-serial:
    #!/usr/bin/env bash
    set -uo pipefail
    uv run --no-sync pytest -v -n0 -m 'serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client' dev/ci/tests dev/deploy/tests dev/release/tests
    status=$?
    # Exit 5 means these paths hold no serial test outside the perf lane.
    if [ "$status" -ne 0 ] && [ "$status" -ne 5 ]; then
        exit "$status"
    fi

[doc('Run the serial CI, deployment, and release contracts, tolerating an empty selection.')]
[group('test')]
[windows]
test-ci-contracts-serial:
    #!pwsh
    $ErrorActionPreference = 'Continue'
    uv run --no-sync pytest -v -n0 -m 'serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client' dev/ci/tests dev/deploy/tests dev/release/tests
    # Exit 5 means these paths hold no serial test outside the perf lane.
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 5) { exit $LASTEXITCODE }

[doc('Run the CPU-budget performance gates for the CI, deployment, and release populations.')]
[group('test')]
test-ci-perf:
    @uv run --no-sync pytest -v -n0 -m "perf" dev/ci/tests dev/deploy/tests dev/release/tests dev/quality/tests/test_ty_fix_boundary.py

[doc('Measure one real native Modelo sequence with payload-free phase and process-tree CPU evidence.')]
[group('audit')]
benchmark-modelo-runtime *ARGS:
    @uv run --no-sync python -m dev.ci.modelo_runtime_benchmark {{ARGS}}

# Change-scoped merge gate: `dev.ci.change_scope` selects the pytest targets a
# supplied changed-path list can affect. Without a list, select the full tree. A selection it cannot narrow honestly comes back
# `too_broad`, with `targets` already collapsed to the fixed contract set --
# this recipe prints that as a visible advisory rather than silently narrowing
# further. `ci_contracts` additionally gates the tooling/workflow contract
# population before scoped tests, provisioning their real documentation HTML
# through its owning recipe. This recipe's own last line runs the harness verdict
# unconditionally, on every path through it. That sentence used to cite
# `pr.yml`, which no longer exists; the behaviour outlived the workflow, and
# a reader tracing the dead citation concluded the harness ran nowhere.
[doc('Run the change-scoped merge gate: targeted or contract-only tests, optional CI contracts, and the harness verdict.')]
[group('test')]
[unix]
test-gate changed_files="":
    #!/usr/bin/env bash
    set -euo pipefail
    scope_args=(--json)
    [ -z "{{changed_files}}" ] || scope_args+=(--changed-files "{{changed_files}}")
    scope_json=$(uv run --no-sync python -m dev.ci.change_scope "${scope_args[@]}")
    parsed=$(printf '%s' "$scope_json" | uv run --no-sync python -c '
    import json, sys
    data = json.load(sys.stdin)
    print("true" if data["too_broad"] else "false")
    print("true" if data["ci_contracts"] else "false")
    print(data["reason"] or "")
    for target in data["targets"]:
        print(target)
    ')
    mapfile -t lines <<< "$parsed"
    too_broad="${lines[0]}"
    ci_contracts="${lines[1]}"
    reason="${lines[2]}"
    targets=()
    for target in "${lines[@]:3}"; do
        [ -n "$target" ] && targets+=("$target")
    done
    if [ "$too_broad" = "true" ]; then
        echo "############################################################"
        echo "# CHANGE SCOPE TOO BROAD -- running the fixed contract set only"
        echo "# reason: $reason"
        echo "############################################################"
    fi
    if [ "$ci_contracts" = "true" ]; then
        just test-ci-contracts-gate
    fi
    uv run --no-sync pytest -v -n {{pytest_workers}} --dist=loadfile -m '(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client' {{harness_exclusions}} "${targets[@]}"
    serial_status=0
    uv run --no-sync pytest -v -n0 -m '(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client' {{harness_exclusions}} "${targets[@]}" || serial_status=$?
    # Exit 5 means the scoped targets hold no serial tests.
    if [ "$serial_status" -ne 0 ] && [ "$serial_status" -ne 5 ]; then
        exit "$serial_status"
    fi
    just test-pytest-harness

[doc('Run the change-scoped merge gate: targeted or contract-only tests, optional CI contracts, and the harness verdict.')]
[group('test')]
[windows]
test-gate changed_files="":
    #!pwsh
    $ErrorActionPreference = 'Stop'
    $scopeArgs = @('--json')
    if ('{{changed_files}}') { $scopeArgs += @('--changed-files', '{{changed_files}}') }
    $scopeJson = uv run --no-sync python -m dev.ci.change_scope @scopeArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $scope = $scopeJson | ConvertFrom-Json
    if ($scope.too_broad) {
        Write-Host "############################################################"
        Write-Host "# CHANGE SCOPE TOO BROAD -- running the fixed contract set only"
        Write-Host "# reason: $($scope.reason)"
        Write-Host "############################################################"
    }
    $targets = @($scope.targets)
    if ($scope.ci_contracts) {
        just test-ci-contracts-gate
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    uv run --no-sync pytest -v -n {{pytest_workers}} --dist=loadfile -m '(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client' {{harness_exclusions}} @targets
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    uv run --no-sync pytest -v -n0 -m '(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client' {{harness_exclusions}} @targets
    # Exit 5 means the scoped targets hold no serial tests.
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 5) { exit $LASTEXITCODE }
    just test-pytest-harness
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# The hosted merge gate spreads `test-gate`'s test passes over a job matrix.
# `dev.ci.gate_shards` reads the same change scope, enumerates the test files
# it selects and deals them into shards; the plan recipe prints the matrix as
# workflow step outputs, and each matrix job runs one shard through the two
# passes below, which are `test-gate`'s own. The CI contracts and the harness
# verdict run once per workflow run in jobs of their own, so no shard repeats
# them. The harness members are held out of the file list as well as ignored,
# because pytest collects a file named on its command line. A pass that selects
# nothing exits 5; one empty pass is a shard with no serial test, two are a
# shard that ran nothing and fail.
[doc('Print the merge gate shard matrix for a changed-path list, or the full tree, as workflow step outputs.')]
[group('test')]
test-gate-plan changed_files="":
    @uv run --no-sync python -m dev.ci.gate_shards plan --github-output {{prepend("--exclude=", harness_members)}} {{ if changed_files == "" { "" } else { "--changed-files " + quote(changed_files) } }}

[doc('Run one shard (INDEX/COUNT) of the change-scoped merge gate tests: the parallel pass, then the serial pass.')]
[group('test')]
test-gate-shard shard changed_files="":
    #!/usr/bin/env bash
    set -euo pipefail
    select_args=(--shard "{{shard}}" --output var/ci/shard-files.txt {{prepend("--exclude=", harness_members)}})
    [ -z "{{changed_files}}" ] || select_args+=(--changed-files "{{changed_files}}")
    uv run --no-sync python -m dev.ci.gate_shards select "${select_args[@]}"
    mapfile -t targets < var/ci/shard-files.txt
    parallel_status=0
    uv run --no-sync pytest -v -n {{pytest_workers}} --dist=loadfile -m '(unit or integration) and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client' {{harness_exclusions}} "${targets[@]}" || parallel_status=$?
    # The serial pass runs whatever the parallel pass returned, so a failed
    # shard still reports every test it holds.
    serial_status=0
    uv run --no-sync pytest -v -n0 -m '(unit or integration) and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client' {{harness_exclusions}} "${targets[@]}" || serial_status=$?
    if [ "$parallel_status" -ne 0 ] && [ "$parallel_status" -ne 5 ]; then
        exit "$parallel_status"
    fi
    if [ "$serial_status" -ne 0 ] && [ "$serial_status" -ne 5 ]; then
        exit "$serial_status"
    fi
    if [ "$parallel_status" -eq 5 ] && [ "$serial_status" -eq 5 ]; then
        echo "shard {{shard}} selected no test in either pass" >&2
        exit 1
    fi

# Run the same registry conformance population exposed inside `test-registry`
# as a directly addressable recipe. The registry aggregate guards it with
# collection and artifact-backed runtime-load preflights before execution.
[doc('Run the registry conformance suite (slow: walks every bundled revision).')]
[group('test')]
test-registry-conformance: _test-registry-seed
    @uv run --no-sync pytest -v -n {{pytest_workers}} -m "(unit or integration) and not serial and not perf and not resident_service and not external_tool and not os_keychain and not windows_only and not private_ingest_corpus and not google_publisher_client" dev/registry/tests dev/registry/analysis/tests dev/registry/compiler/tests dev/registry/conformance/tests dev/registry/form_layout/tests dev/registry/aeip/tests dev/registry/newmodelo/tests dev/registry/parity/tests dev/registry/pipeline dev/tests/test_no_casilla_is_routed_to_a_valueless_slot.py dev/tests/test_registry_conformance_gate.py dev/tests/test_registry_identity_enrolment.py

[doc('Run the committed cli-sequence goldens gate for supplied changed paths or the full tree; reuses a recorded clean verdict.')]
[group('test')]
test-sequence-goldens-gate *ARGS:
    uv run --no-sync python -m dev.ci.sequence_goldens_gate {{ARGS}}

[doc('Run only the parallel integration lane, holding the isolation-sensitive serial tests out.')]
[group('test')]
test-integration-parallel:
    @uv run --no-sync pytest -v -n {{pytest_workers}} {{harness_exclusions}} {{calculation_exclusions}} -m "integration and not serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client"

# Run only the serial (isolation-sensitive) integration lane, no xdist workers.
[group('test')]
test-integration-serial:
    @uv run --no-sync pytest -v {{harness_exclusions}} {{calculation_exclusions}} -m "integration and serial and not perf and not external_tool and not os_keychain and not windows_only and not resident_service and not private_ingest_corpus and not google_publisher_client" -n0

# Run the OS-credential-store custody tests. These carry `os_keychain` alongside
# their execution marker, and EVERY lane above excludes it, so this recipe is the
# only way to select them. The capability is a property of the logon session: run
# this from an INTERACTIVE DESKTOP SESSION. A headless CI runner, or an agent
# reaching the host over SSH, holds a network logon that carries no credentials,
# so the store refuses every call and the cases that need it are SKIPPED at an
# explicit precondition, each under a warning naming the missing custody. A green
# run carrying those warnings verified nothing about custody: it is a true report
# of the host, not coverage.
#
# Runs with -n0 deliberately. The OS credential store is MACHINE-global, and these
# cases mint and remove session keys under fixed bucket ids, so xdist workers delete
# each other's keys: under -n auto the logout case fails at its own precondition,
# having had its key removed by a peer worker mid-test. That reads as a custody
# failure and is really a collision. Serial is not a speed compromise here, it is
# the only correct way to exercise a shared external store.
#
# The CLI path names the DIRECTORY, not one module. It named
# `test_profile_session_root_resume.py` alone, and three `os_keychain` custody
# cases in two sibling files were therefore selected by no lane at all -- among
# them "registered profile custody survives logout and reopens on login", which
# is the cross-process resumption contract this lane exists for. The marker
# expression is what scopes the directory, so a future `os_keychain` case added
# beside them is selected the moment it lands rather than silently reading as
# coverage.
[doc('Run Windows-only packaging, registry publication, authentication and native I/O tests.')]
[group('test')]
test-windows:
    #!pwsh
    $ErrorActionPreference = 'Stop'
    cmake --preset windows-tests-x64
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    cmake --build --preset windows-tests-debug --target rust_installer
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $inputs = Get-Content -LiteralPath 'build/windows-tests-x64/generated/installer-test-inputs-Debug.json' -Raw | ConvertFrom-Json
    if ($inputs.schema_version -ne 1 -or $inputs.configuration -ne 'Debug') { throw 'Invalid CMake installer test inputs' }
    foreach ($artifact in @($inputs.adapter, $inputs.runner)) {
        if ([string]::IsNullOrWhiteSpace($artifact) -or !(Test-Path -LiteralPath $artifact -PathType Leaf)) {
            throw 'Build both CMake installer test prerequisites before running Windows tests'
        }
    }
    $env:CADRUMO_TEST_MSI_ADAPTER = $inputs.adapter
    uv run --no-sync pytest -v -n0 -m "windows_only and not os_keychain and not native_package and not google_publisher_client" dev/packaging/tests dev/packaging/native/tests dev/desktop_agent_live/tests dev/registry/tests/test_authority_generation_publication.py dev/mcp_eval/tests dev/tests/test_native_build_recipes.py src/cadrumo/core/tests/test_atomic_write.py src/cadrumo/core/tests/test_log_file_handler.py src/cadrumo_mcp/mcp/tests src/cadrumo/adapters/persistence/storage/custody/tests src/cadrumo/entrypoints src/cadrumo_client/transport/tests src/cadrumo_runtime src/cadrumo_agent_service dev/runtime_lifecycle/tests
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

[doc('Run native macOS and Linux peer, worker containment, and custody tests on their owning host.')]
[group('test')]
test-native-host:
    uv run --no-sync pytest -v -n0 -m "(unit or integration) and not os_keychain" src/cadrumo_runtime/adapters/tests/test_macos_worker_containment.py src/cadrumo_runtime/adapters/tests/test_macos_peer_process_version_native.py src/cadrumo/adapters/persistence/storage/custody/tests/test_atomic_rename_primitives.py src/cadrumo/adapters/persistence/storage/custody/tests/test_kdf_supervision.py src/cadrumo/adapters/persistence/storage/custody/tests/test_native_gnome_collection_suitability.py

# The opt-in native-host cases, which need a facility no runner provides: an
# explicitly selected native macOS peer fixture, and a disposable GNOME Secret
# Service collection on Linux. `test-native-host` above runs them too, as part
# of the whole cohort for one host; this recipe selects ONLY them, so they have
# an owner that selects nothing the portable lanes already run.
[doc('Run the opt-in native macOS peer and Linux GNOME Secret Service cases on their owning host.')]
[group('test')]
test-native-host-facilities:
    uv run --no-sync pytest -v -n0 -m "external_tool and not os_keychain" src/cadrumo_runtime/adapters/tests/test_macos_peer_process_version_native.py src/cadrumo/adapters/persistence/storage/custody/tests/test_native_gnome_collection_suitability.py

[doc('Run the OS-credential-store custody tests (interactive desktop session only).')]
[group('test')]
test-os-keychain:
    uv run --no-sync pytest -v -n0 -m "os_keychain and not native_package" src/cadrumo/application/user_profile/tests src/cadrumo/entrypoints/cli/tests src/cadrumo/entrypoints/cli/config/tests src/cadrumo/adapters/persistence/storage/custody/tests src/cadrumo/adapters/persistence/storage/master_key/tests src/cadrumo/adapters/persistence/storage/tests dev/mcp_eval/tests src/cadrumo_runtime/host/tests/frontend/cli src/cadrumo_runtime/host/tests/test_credential_prune.py dev/runtime_lifecycle/tests

[doc('Test current-source password login and logout against the real runtime (signed-in Windows desktop).')]
[group('test')]
test-runtime-auth:
    uv run --no-sync pytest -v -n0 -m os_keychain src/cadrumo_runtime/host/tests/frontend/cli/config/tests/test_runtime_sign_in_native.py

# The desktop agent lane runs the shared agent specs against the packaged desktop's
# own window, attached over its loopback WebView2 DevTools port, on your own
# signed-in profile and the provider settings stored in it. It handles no key and
# no password, and deletes the conversations it creates. It is opt-in: no default
# lane, workflow or gate calls it. It uses the remote-debugging host `just
# build-native Release desktop-packaged-host` builds, and the package
# `build-native Release bundle` stages. Exit 0 passed, 1 failed, 3 unavailable (no
# test host, no interactive desktop, the desktop already open, no sign-in, or no
# provider lane the agent reports ready). ARGS: --served loads the shell from `just
# dev`, --attach-only runs only the attachment check, and arguments after -- go to
# Playwright.
[doc('Run the shared agent specs against the packaged desktop window on your signed-in profile (signed-in Windows desktop).')]
[group('test')]
desktop-agent-live *ARGS:
    uv run --no-sync python -m dev.desktop_agent_live {{ARGS}}

# The silent-controls audit presses every enabled control on every view of the
# packaged window (a synthetic persona world on a disposable root under
# %LOCALAPPDATA%\Temp) and fails on each press that shows nothing: no page
# change, dialog, notice or file chooser. Controls its register marks
# destructive or remote must open a confirmation instead. It uses the automation
# host `just build-native Release desktop-packaged-host` builds. Exit 0 passed,
# 1 failed, 3 unavailable. ARGS: --build <CMake binary dir> (required),
# --persona, --report <file.md>, --only <rail ids>.
[doc('Press every control of the packaged desktop window and fail on any that shows nothing (signed-in Windows desktop).')]
[group('test')]
desktop-silent-controls *ARGS:
    node native/desktop/tests/ux/run-silent-controls.mjs {{ARGS}}

[doc('List the planned AEAT read flows, or capture them live under an explicit flag (phone in hand).')]
[group('test')]
aeat-request-capture *ARGS:
    uv run --no-sync python -m dev.acceptance.aeat_request_capture {{ARGS}}

[doc('Climb the MCP door ladder against a runtime and write its JSON report (--expect-green gates named rungs).')]
[group('test')]
mcp-door-ladder *ARGS:
    uv run --no-sync python -m dev.mcp_eval.door_ladder {{ARGS}}

[doc('Run, render, diff and ratchet the persona table (run, render, check, diff, baseline); needs a private CADRUMO_AUTHORITY_ROOT.')]
[group('test')]
persona-table *ARGS:
    uv run --no-sync python -m dev.acceptance.persona_table {{ARGS}}

[doc('Run one persona at one horizon through the installed CLI of a snapshot and write the CLI column lines.')]
[group('test')]
persona-table-cli-column *ARGS:
    uv run --no-sync python -m dev.acceptance.persona_table.cli_column {{ARGS}}

[doc('Run catalogue personas end to end through an installed aeat and write one receipt per persona.')]
[group('test')]
persona-catalogue-run *ARGS:
    uv run --no-sync python -m dev.acceptance.personas {{ARGS}}

[doc('Reindex the running resident search service, then run its retrieval contracts.')]
[group('test')]
test-resident-service:
    uv run --no-sync vaultspec-rag index --type code --port 8766
    uv run --no-sync pytest -v -n0 -m resident_service dev/docs/preprocess/tests/test_golden_queries.py dev/docs/terminology/tests/test_sweep_live_service.py

[doc('Run the opt-in registry live-read tests serially outside portable aggregates.')]
[group('test')]
test-registry-live:
    @uv run --no-sync pytest -v -n0 -m aeat_live src/cadrumo dev/corpus/tests src/cadrumo_runtime/host/tests/frontend/cli/test_live_notifications_pull_route.py

[doc('Run the end-to-end smoke journey: the installed CLI calculates, verifies and exports an ordinary Modelo 303 quarter.')]
[group('test')]
test-smoke:
    uv run --no-sync pytest -v -n0 -m integration dev/acceptance/iva/tests/test_cli_journey.py

# Run the LibreOffice workbook parity tests. These carry `external_tool`
# alongside the mandatory `unit` execution marker, so the default
# `unit and not external_tool` selector holds them out until this capability
# lane explicitly selects them.
[doc('Run the LibreOffice workbook parity tests (external_tool marker, outside the default unit lane).')]
[group('test')]
test-workbook-parity:
    uv run --no-sync pytest -v -n0 -m external_tool dev/registry/parity/tests/test_workbook_parity.py

# Validate calculation summary PDFs with veraPDF, an independent archival and
# accessibility validator fetched as a checksum-pinned jar, and run the summary
# tests that need OpenSSL. Both need tools the dependency set does not install
# (Java, OpenSSL), so neither runs in the default lanes.
[doc('Validate calculation summary PDFs with veraPDF (PDF/A-3a, 3u, PDF/UA-1) and run the OpenSSL signature recipe test.')]
[group('test')]
test-calculation-summary-pdf:
    uv run --no-sync python -m dev.acceptance.calculation_summary_pdf.verapdf_conformance
    uv run --no-sync pytest -v -n0 -m external_tool src/cadrumo/adapters/outbound/calculation_summary_pdf/tests

# Run the rendered PowerShell action tokens through a real PowerShell. It carries
# `external_tool` because a Linux host has PowerShell only if someone installed
# `pwsh`; every Windows host has it, which is where the release proof runs it.
[doc('Read rendered PowerShell action tokens back through a real PowerShell (external_tool marker).')]
[group('test')]
test-powershell-literal:
    uv run --no-sync pytest -v -n0 -m external_tool src/cadrumo/entrypoints/cli/tests/test_common_action_resolution.py

# Run the locale orthography tests. These carry `external_tool` because they
# need the full pinned Hunspell dictionaries, which `setup` and
# `setup-locale-spelling` install from the integrity-pinned npm tarballs (no
# Node needed) and which the deliberately fast default lane does not exercise.
# Other locale tests without the marker also read the dictionaries, so a checkout
# that skipped `setup` fails them until the dictionaries are provisioned.
[doc('Run the locale orthography tests against the pinned Hunspell dictionaries (external_tool marker).')]
[group('test')]
test-locale-spelling:
    uv run --no-sync pytest -v -n0 -m external_tool dev/locales/tests

# Run the ingestion-harness gates that score against the external measurement
# corpus. They carry `private_ingest_corpus` because that corpus is read-only
# operator data held outside the checkout, which no CI runner has, and EVERY lane
# above excludes the marker, so this recipe is the only way to select them. Set
# `CADRUMO_INGEST_CORPUS_ROOT`, in the environment or in `env/.env`, to the
# directory holding the corpus's `GROUND_TRUTH.json`. There is no default: an
# unset variable, a root holding no key, or a key that is not the pinned one
# fails these tests rather than skipping them.
[doc('Run the ingestion-harness gates against the external measurement corpus named by CADRUMO_INGEST_CORPUS_ROOT (private_ingest_corpus marker).')]
[group('test')]
test-ingest-corpus:
    uv run --no-sync pytest -v -n0 -m private_ingest_corpus dev/ingest_harness/tests

# Run the tests that read the packaged installation client resource staged from
# the publisher's Google Desktop OAuth client (packaging builds use a synthetic
# client instead). They carry `google_publisher_client` because the client is a
# host secret no CI runner or ordinary checkout holds, and EVERY lane above
# excludes the marker, so this recipe is the only way to select them. Set
# `CADRUMO_GOOGLE_OAUTH_CLIENT_JSON`, in the environment or in `env/.env`; the
# first line stages it into the ignored source resource and refuses, naming the
# variable, when none is configured, so the selection fails rather than skips.
[doc('Stage the publisher Google Desktop OAuth client from CADRUMO_GOOGLE_OAUTH_CLIENT_JSON and run the tests that need it (google_publisher_client marker).')]
[group('test')]
test-google-publisher-client:
    uv run --no-sync python -m dev.env google-publisher-client
    uv run --no-sync pytest -v -n0 -m google_publisher_client src/cadrumo_runtime/host/tests/test_runtime_google_configuration_native.py

# Run the Homebrew/Scoop channel-artifact conformance tests. These bind
# the generated formula and manifest to a real built cohort. Explicit paths
# and -n0, never marker selection alone: a marker-filtered xdist run holds
# serial tests out while still reporting a clean pass. Dispatch-only
# (ci-full.yml) rather than per-push: these tests build real sdists and
# wheels, costing minutes the per-push budget cannot absorb.
[doc('Run the Homebrew/Scoop channel-artifact conformance tests (serial, builds real sdists and wheels).')]
[group('test')]
test-channel-artifacts:
    @uv run --no-sync pytest -v -n0 -m serial packaging/homebrew/tests packaging/scoop/tests

# Run the unit suite with live per-test verdicts, coverage, and fail-under check.
[doc('Run the unit test suite with a coverage report and a fail-under check.')]
[group('test')]
[unix]
test-coverage:
    @uv run --no-sync pytest -v --cov=cadrumo --cov-report=term-missing --cov-fail-under=60

[doc('Run the unit test suite with a coverage report and a fail-under check.')]
[group('test')]
[windows]
test-coverage:
    #!pwsh
    $ErrorActionPreference = 'Stop'
    uv run --no-sync pytest -v --cov=cadrumo --cov-report=term-missing --cov-fail-under=60
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# ── Advisory audits ──────────────────────────────────────────────────────────

# Compose the normalized advisory code scanners. Findings are rendered as
# advisory output and do not fail this aggregate; a scanner that cannot run is
# still reported as unavailable by the owning runner.
[doc('Run normalized advisory code scanners; findings are non-blocking and full results are persisted.')]
[group('audit')]
audit-code *ARGS:
    @uv run --no-sync python -m dev.audit.advisory {{ARGS}}

# List every type diagnostic verbatim (advisory; findings do not fail the audit).
[group('audit')]
audit-types:
    @uv run --no-sync python -m dev.test_runs.command --family audit-runs --label audit-types -- uv run --no-sync python -m dev.quality.types --full

# Run the advisory complexity scanner for production code in every first-party
# root (each src/ package, dev/ and packaging/); `python -m dev.audit.complexity
# --tests` measures the test surface of every src/ package. Findings are
# non-blocking; unavailable scanner data remains visible as a broken audit.
[doc('Run the advisory complexity scanner; findings are non-blocking and unavailable data is reported.')]
[group('audit')]
audit-complexity:
    @uv run --no-sync python -m dev.test_runs.command --family audit-runs --label audit-complexity -- uv run --no-sync python -m dev.audit.complexity

[doc('Reject complexity hotspots and oversized modules or callables across all first-party production roots, including src/ and dev/.')]
[group('check')]
complexity-gate:
    @uv run --no-sync python -m dev.test_runs.command --family audit-runs --label complexity-gate -- uv run --no-sync python -m dev.audit.complexity --gate

[doc('Reject any TypeScript module in the repository over the module bound in physical lines; read-only and blocking.')]
[group('check')]
check-module-size:
    @uv run --no-sync python -m dev.quality.typescript_module_size

[doc('Fail when a branch adds a year literal or complexity finding against its merge-base; takes the merge-base tree, the branch tree and a changed-path manifest prepared outside the tool.')]
[group('check')]
check-branch-gate-delta BASE_TREE HEAD_TREE PATHS_FROM:
    @uv run --no-sync python -m dev.quality.branch_gate_delta --base-tree {{BASE_TREE}} --head-tree {{HEAD_TREE}} --paths-from {{PATHS_FROM}}

[doc('Reject new surface redeclarations (hand-written window wire types, workbench date decisions and precedence tables, duplicated entry-point helpers) against the shrink-only baseline; about ten seconds.')]
[group('check')]
check-surface-redeclaration:
    @uv run --no-sync python -m dev.quality.surface_redeclaration

[doc('Reject any year, edition id or year bound written into Python or TypeScript outside the authority data root; read-only and blocking.')]
[group('check')]
check-year-literals:
    @uv run --no-sync python -m dev.quality.year_literals

[doc('Reject rank E/F callables and modules over the line limit in src test files; dev test files are reported only. Slow: about two minutes.')]
[group('check')]
test-complexity-gate:
    @uv run --no-sync python -m dev.test_runs.command --family audit-runs --label test-complexity-gate -- uv run --no-sync python -m dev.audit.complexity --tests --gate

[doc('Reject test-file duplication above the declared duplicated-line ceiling with the production scan settings. Slow: about two minutes.')]
[group('check')]
test-duplication-gate:
    @uv run --no-sync python -m dev.test_runs.command --family audit-runs --label test-duplication-gate -- uv run --no-sync python -m dev.audit.duplication --tests-gate

# Both scans cover every package under src/ (the tax application, client,
# runtime, MCP harness and agent service), excluding tests and bundled data.
# Scan for dead code. Findings are advisory and unavailable data is reported.
# The whitelist clears individually-justified
# false positives (contract-fixed signature params); see its docstring.
# The runner (dev.audit.dead_code) owns the vulture invocation AND its
# parsing, so this recipe and the advisory code aggregate's dead-code dimension cannot drift
# apart or disagree. Pass --full for the uncapped finding list.
# Scan for copy-paste code duplication. Findings are advisory and unavailable
# data is reported. Aggregate line + capped clone list.
# The runner owns the jscpd invocation AND its parsing, so this recipe and the
# health report's duplication dimension cannot drift apart or disagree.
[doc('Scan for duplication and dead code as one advisory dead-weight signal.')]
[group('audit')]
audit-dead-weight:
    @uv run --no-sync python -m dev.test_runs.command --family test-runs --label audit-dead-weight --signal audit-dead-weight -- uv run --no-sync python -m dev.audit.dead_weight

# Scan every package under src/ with Semgrep's stock security rules;
# .semgrepignore removes their tests and bundled data.
[doc('Scan code security posture with the normalized semgrep runner; advisory and non-blocking.')]
[group('audit')]
audit-code-security:
    @uv run --no-sync python -m dev.audit.security

# ── Explicit reports ─────────────────────────────────────────────────────────

# Finding-bearing product reports retain their scanner exit contracts:
# reachability and persistence reports exit 3 on findings, 1 when analysis is
# unavailable, and 0 only after a clean scan. They are never aggregate members.
[doc('Report unreachable modules and unused symbols across every src/ package and persist run evidence; exit 3 on findings, 1 if unavailable, 0 when clean.')]
[group('report')]
report-product-reachability *ARGS:
    @uv run --no-sync python -m dev.test_runs.command --family audit-runs --label report-product-reachability -- uv run --no-sync python -m dev.audit.unreachable_code {{ARGS}}

[doc('Report product persistence write paths and persist run evidence; exit 3 on findings, 1 if unavailable, 0 when clean.')]
[group('report')]
report-product-write-paths *ARGS:
    @uv run --no-sync python -m dev.test_runs.command --family audit-runs --label report-product-write-paths -- uv run --no-sync python -m dev.audit.write_path_coverage {{ARGS}}

[doc('Render and persist code-health dimensions; exit 1 on RED, 0 on AMBER or GREEN.')]
[group('report')]
report-code-health *ARGS:
    @uv run --no-sync python -m dev.audit.report {{ARGS}}

[doc('Render and persist the uncapped monthly code-health report; exit 1 on RED, 0 otherwise.')]
[group('report')]
report-code-health-monthly:
    @uv run --no-sync python -m dev.audit.report --full

[doc('Print the filesystem census of TS, TSX, CSS and Rust sources with their observed roles as JSON.')]
[group('report')]
report-native-inventory:
    @uv run --no-sync python -m dev.audit.native_health

# Read-only registry reports. These commands disclose their observational
# posture; none publishes, repairs, or regenerates an artifact.
[doc('Report registry conformance observations; always exits zero.')]
[group('report')]
report-registry-conformance:
    @uv run --no-sync python -m dev.registry.conformance report

[doc('Report registry closure observations; always exits zero and never requests the blocking gate.')]
[group('report')]
report-registry-closure:
    @uv run --no-sync python -m dev.registry.conformance closure

[doc('Report the AEIP registry continuity inventory; always exits zero.')]
[group('report')]
report-registry-aeip:
    @uv run --no-sync python -m dev.registry.aeip inventory

# ── Documentation ────────────────────────────────────────────────────────────

# Documentation stays under one discoverable `docs-*` namespace while each
# recipe states whether it checks, generates committed state, writes disposable
# local output, serves locally, provisions infrastructure, or publishes bytes.

# Regenerate committed CLI-sequence goldens through their owning runner.
[doc('Generate committed CLI-sequence goldens through the owning sequence generator; review the resulting diff.')]
[group('docs')]
docs-generate-sequences *ARGS:
    uv run --no-sync python -m dev.docs.sequences refresh {{ARGS}}

# Regenerate committed documentation gettext catalogues through the i18n owner.
[doc('Generate documentation gettext catalogues through the owning i18n generator; writes committed catalogue state.')]
[group('docs')]
docs-generate-catalogs:
    uv run --no-sync python -m dev.docs.i18n

# Apply a validated batch of documentation PO translations through the owning i18n service.
[doc('Apply a schema-v1 documentation PO update manifest; mutates only its validated catalogues.')]
[group('docs')]
docs-locales-set-batch MANIFEST:
    uv run --no-sync python -m dev.docs.i18n set-batch {{quote(MANIFEST)}}

# Preview a documentation PO translation batch without writing any catalogue.
[doc('Validate and preview a documentation PO update manifest without writing catalogues.')]
[group('docs')]
docs-locales-set-batch-dry-run MANIFEST:
    uv run --no-sync python -m dev.docs.i18n set-batch {{quote(MANIFEST)}} --dry-run

# Measure terminology coverage. The report is run output, not committed state:
# it lands in a fresh `.tmp/logs/audit-runs/` directory the next clean reclaims, and
# the command prints the path it wrote.
[doc('Measure terminology coverage and write the report under .tmp/logs, which the next clean reclaims.')]
[group('report')]
report-terminology-coverage:
    uv run --no-sync python -m dev.docs.terminology.coverage report

# Build changed narrative and API reference documents into disposable local output.
[doc('Build the full documentation tree into disposable local output; uploads nothing.')]
[group('docs')]
docs-build:
    uv run --no-sync python -m dev.docs.build docs/conf.py

# Preview one hand-authored page, or every page under a directory, into
# disposable local output. PATH is relative to the repository or to docs/ and a
# page may omit its suffix (`just docs-page how-to/modelo-303`, `just docs-page
# how-to`). The preview renders cli-sequences from committed goldens without
# executing them and keeps its doctree cache under the canonical build/docs root, so a repeat
# run re-reads only changed pages; `docs-build` remains the full build and gate.
[doc('Preview one documentation page or a directory of pages from committed goldens; uploads nothing.')]
[group('docs')]
docs-page PATH:
    uv run --no-sync python -m dev.docs.build --single-page {{quote(PATH)}}

# Serve the default user-scope documentation with live reload on docs/ edits.
# The owning CLI's `--scope full` is required when API/docstring source watching
# is needed. Binds every interface on the docs' canonical port 8788, claimed
# strictly: attaches to a healthy running server, evicts an invalid squatter,
# and errors rather than drifting to another port. The first serve builds
# before opening the browser. Local resident process; its state and build output
# are local only and it is never an aggregate prerequisite.
[doc('Serve documentation with live reload as a local resident process; writes only disposable local state.')]
[group('docs')]
docs-serve PORT="":
    uv run --no-sync python -m dev.docs.serve {{ if PORT == "" { "" } else { "--port " + PORT } }} --open-browser

# Re-execute committed CLI sequences and report divergence without rewriting.
[doc('Run the blocking read-only documentation sequence check; never rewrite goldens.')]
[group('docs')]
docs-sequences-check *ARGS:
    uv run --no-sync python -m dev.docs.sequences check {{ARGS}}

[doc('Report the curated Terminology Handbook health; read-only and observational.')]
[group('docs')]
docs-terminology-report:
    @uv run --no-sync python -m dev.docs.terminology_handbook audit

# Handbook scaffolding is the only mutation exposed here; set, relate,
# remove-term, retire, and seed remain direct owning-CLI operations so a single
# recipe cannot mix observation with unrelated curation verbs.
[doc('Reconcile the Terminology Handbook with live enrolment sources; mutates curated source state.')]
[group('docs')]
docs-terminology-maintain:
    uv run --no-sync python -m dev.docs.terminology_handbook scaffold

[doc('Mine synonym observations into the reviewed queue; mutates the curated synonym source.')]
[group('docs')]
docs-synonyms-maintain OBSERVATIONS:
    uv run --no-sync python -m dev.docs.terminology.synonyms mine {{quote(OBSERVATIONS)}}

# Build the user-scope documentation in one language (es/en/ca/hu) into that
# language's own root, with a Sphinx build of its own. This is the witness's
# build: the documentation tests build one translated language this way and
# require the one compile's root for it to be the same bytes. It is also a way
# to look at a single language; it is not how the languages are produced.
# `--out-dir` is what puts a build in a per-language subdirectory; `--language`
# alone only selects the catalogue, so without it the localized pages render
# into the canonical English root itself, leaving no language root at all and an
# English root full of translated pages.
[doc('Build one localized documentation root with its own Sphinx build into disposable local output; uploads nothing.')]
[group('docs')]
docs-lang LANG:
    uv run --no-sync python -m dev.docs.build --scope user --language {{LANG}} --out-dir "{{CADRUMO_DOCS_BUILD_ROOT}}/html/{{LANG}}"

# Write the user-scope documentation for every language, each into its own root
# under the English one, from ONE compile: the pages are read once however many
# languages there are, and each root is composed from the shared structure and
# that language's text. This is a plain local build and it carries no search
# index: for the deploy-faithful multi-root artefact (strict, record-injected
# index, per-root canonical URLs) use `docs-site-preview`.
[doc('Write every localized documentation root from one compile into disposable local output; uploads nothing.')]
[group('docs')]
docs-langs:
    uv run --no-sync python -m dev.docs.compile_once --html-root "{{CADRUMO_DOCS_BUILD_ROOT}}/html" --build-root "{{CADRUMO_DOCS_BUILD_ROOT}}" --flavor web

# Build every published site root exactly as a publish builds it and run every
# pre-upload validation against the result. It belongs in this group and not in
# `deploy`: it needs no AWS session, writes nothing outward, and its entire
# subject is the built tree. Its value is that the per-root artifact, sitemap
# and record-index checks used to be reachable only through the publish itself,
# so a root that would land incomplete could not be caught before bytes went to
# the live destination.
[doc('Build and validate every published documentation root without uploading; dry-run only.')]
[group('docs')]
docs-site-preview:
    uv run --no-sync python -m dev.deploy.docs_static_site dry-run

# Probe both public documentation mounts over HTTPS with the monitoring
# identity. It needs neither the project environment nor any credential, so it
# runs on the pinned interpreter alone; the availability workflow calls it.
[doc('Probe both public documentation mounts over HTTPS; read-only, network required.')]
[group('docs')]
docs-availability-check:
    uv run --no-project --python 3.13 dev/deploy/docs_health.py

# Run blocking, read-only docstring structure and Sphinx checks with live
# per-test verdicts.
# `workers` bounds the pytest-xdist lane: CI passes 8 (machine-aware sizing,
# .github/ci-control-plane.md — the 24-core box is shared with other
# repositories' runners, and 8 is a working pin, not a derivation); local
# development keeps the `auto` default per the same control plane.
[doc('Run blocking read-only documentation checks; stream failure identities as they happen.')]
[group('docs')]
docs-check workers="auto":
    @just docs-check-tests {{workers}}
    @just test-pytest-harness
    @just docs-check-prose
    @just docs-check-docstring-coverage

# The members of `docs-check` other than the harness, which the concurrent gate
# runs once as its own node rather than a second time inside this aggregate.
# The test selection is declared once in these variables; the gate's split of
# it below is derived from them.
docs_test_paths := "dev/docs/tests dev/docs/apidocs/tests"
docs_test_markers := "docs or unit or (integration and not serial)"
docs_strict_build_test := "dev/docs/tests/test_docs_build_full_scope.py"

[doc('Run the documentation build and docstring structure tests; stream failure identities as they happen.')]
[group('docs')]
docs-check-tests workers=pytest_workers:
    @uv run --no-sync pytest -v -n {{workers}} {{harness_exclusions}} {{docs_test_paths}} -m "{{docs_test_markers}}"

[doc('Check documentation prose with doc8; read-only.')]
[group('docs')]
docs-check-prose:
    @uv run --no-sync doc8 docs

[doc('Check docstring coverage with interrogate; read-only.')]
[group('docs')]
docs-check-docstring-coverage:
    @uv run --no-sync interrogate -c pyproject.toml src/cadrumo

# ── Database migrations ──────────────────────────────────────────────────────

# Source-controlled migration creation and database upgrade are separate
# mutations. Creation changes migration source; upgrade changes only the
# database selected by the local Alembic configuration. Point that
# configuration at an isolated local database before invoking the upgrade.
[doc('Create a source-controlled Alembic migration from the current model; mutates migration source state.')]
[group('database')]
db-migration-create MESSAGE:
    uv run alembic revision --autogenerate -m {{quote(MESSAGE)}}

[doc('Upgrade the database selected by local Alembic configuration to head; mutates database state and requires an isolated local target.')]
[group('database')]
db-upgrade:
    uv run alembic upgrade head

# ── Deployment ───────────────────────────────────────────────────────────────
#
# Its own lane, deliberately. Building documentation is a local
# check-and-balance verification with no bearing on deployment; publishing
# writes bytes to a live public destination. The `docs-build` group therefore holds
# only build and check verbs, and the three recipes below are the only ones in
# this file that reach outward at all. They read the Cloudflare delivery
# credentials from env/.env; CI supplies the same names from the protected
# `docs` environment and calls the publisher directly.
#
# The release group is adjacent but disjoint, and nothing here re-declares
# any of it: every release recipe is read-only (`release-preview` is a dry-run preview,
# `release-rollback-plan` prints a procedure, `release-check` audits), and
# release publication itself lives in CI behind the `pypi` environment
# (`publish.yml`). The release lane deliberately publishes nothing.
#
# These verbs do NOT share an automation posture, and this group must
# not be read as granting one. Each states its own authority below.

[doc('Route both documentation mounts to the Cloudflare Worker; one-time neve.md zone change, local only, explicit confirmation.')]
[group('docs')]
docs-site-provision:
    uv run --no-sync --env-file env/.env python -m dev.deploy.docs_static_site provision --confirm provision-cadrumo-docs

[doc('Build, upload and deploy one documentation release to Cloudflare; separate explicit publication confirmation required.')]
[group('docs')]
docs-publish:
    uv run --no-sync --env-file env/.env python -m dev.deploy.docs_static_site publish --confirm publish-cadrumo-docs

[doc('Serve an earlier, already uploaded documentation release again; uploads nothing, explicit confirmation required.')]
[group('docs')]
docs-rollback RELEASE:
    uv run --no-sync --env-file env/.env python -m dev.deploy.docs_static_site rollback --confirm rollback-cadrumo-docs --release {{quote(RELEASE)}}

# ── Release ──────────────────────────────────────────────────────────────────

# Release preparation is read-only: readiness preserves blocking versus
# advisory findings, preview publishes nothing, and rollback planning prints
# recovery instructions without executing them. Release publication remains
# outside the justfile.
[doc('Check release readiness; blocking invariants fail while external-state findings remain advisory.')]
[group('release')]
release-check *ARGS:
    @uv run --no-sync python -m dev.release.readiness {{ARGS}}

[doc('Preview the next release as a dry run; publishes nothing.')]
[group('release')]
release-preview:
    @uv run --no-sync python -m dev.release preview

[doc('Print recovery instructions for VERSION; performs no rollback or other mutation.')]
[group('release')]
release-rollback-plan VERSION:
    @uv run --no-sync python -m dev.release rollback {{VERSION}}

# Deliberately unwrapped: no `dev.quality.quiet`, no redirection. The release
# workflow pipes this recipe's stdout into `jq` and into `$GITHUB_OUTPUT`, so
# anything that buffers, prefixes or reformats the document breaks the step
# silently. An unknown phase is refused by argparse with a non-zero exit, which
# is the behaviour the workflow wants; there is no second whitelist here.
[doc('Print the GitHub runtime matrix document for a release PHASE (all, next, or smoke).')]
[group('release')]
release-runtime-matrix PHASE:
    @uv run --no-sync python -m dev.ci.python_runtime_matrix --phase {{PHASE}}

# ===========================================================================
#  meta
# ===========================================================================

# The composed pipeline, in the order CI runs it, so a green local run means
# what a green CI run means. The composition is the fleet's, and the two
# rulings inside it are worth stating where they are made:
#
#   `check-dependency-vulnerabilities` and NOTHING else from the audit group. Every other audit
#   dimension is advisory by construction - each finding is a lead to confirm,
#   and a pipeline that fails on a lead teaches people to stop reading it. A
#   published advisory against a pinned version is not a lead, it is a verdict.
#
#   BUILD IS PART OF IT. A break on the release path otherwise surfaces at
#   release, when the tag is already cut and the only remedies are a revert or
#   a hotfix. The gates before it prove the source is well-formed and the tests
#   pass; only this one proves the artifact a user receives can still be
#   produced from it.
#
# `gate-local` runs that composition concurrently: dev/ci/gate-local.toml names
# every member population once as its own node, with the ordering and the
# exclusive resources between them, and the runner shares one worker budget
# among the running nodes. Each run keeps a record under var/gate-runs/, which
# is ignored by the source-tree digest and by every cleaning sweep, and the
# per-file seconds are taken from it even when the gate is red. LABEL names the
# tree under test in that record. `gate-local-sequential` keeps the one-after-
# another composition for comparison.
gate_budget := env_var_or_default("CADRUMO_GATE_BUDGET", "23")
gate_record_dir := justfile_directory() / "var" / "gate-runs" / datetime_utc("%Y%m%dT%H%M%SZ")

[doc('Run the local policy gate concurrently under one worker budget and keep a durable record; LABEL names the tree.')]
[group('meta')]
[unix]
gate-local LABEL="unlabelled":
    #!/usr/bin/env bash
    set -uo pipefail
    gate_status=0
    uv run --no-sync python -m dev.test_runs gate --graph dev/ci/gate-local.toml --budget {{gate_budget}} --record-dir {{quote(gate_record_dir)}} --head-label {{quote(LABEL)}} || gate_status=$?
    timing_status=0
    uv run --no-sync python -m dev.test_runs gate-timing --record-dir {{quote(gate_record_dir)}} || timing_status=$?
    if [ "$gate_status" -ne 0 ]; then
        exit "$gate_status"
    fi
    exit "$timing_status"

[doc('Run the local policy gate concurrently under one worker budget and keep a durable record; LABEL names the tree.')]
[group('meta')]
[windows]
gate-local LABEL="unlabelled":
    #!pwsh
    $ErrorActionPreference = 'Continue'
    uv run --no-sync python -m dev.test_runs gate --graph dev/ci/gate-local.toml --budget {{gate_budget}} --record-dir {{quote(gate_record_dir)}} --head-label {{quote(LABEL)}}
    $gateStatus = $LASTEXITCODE
    uv run --no-sync python -m dev.test_runs gate-timing --record-dir {{quote(gate_record_dir)}}
    $timingStatus = $LASTEXITCODE
    if ($gateStatus -ne 0) { exit $gateStatus }
    exit $timingStatus

# Gate-only members of the graph. The runner gives every node its own
# CADRUMO_CI_REPORTS_DIR, <record>/reports/<node>, so the run's record directory
# is two levels above it and these files land in the record of the run that
# wrote them. That variable is outside the code-quality suite's verdict key,
# so no per-run value reaches the key. The verdict store outlives the runs and
# sits beside them, outside the digested tree.
gate_verdict_dir := justfile_directory() / "var" / "gate-verdicts" / "code-quality"

[private]
_gate-check-code:
    @uv run --no-sync python -m dev.quality.suite --all-languages --jobs 6 --verdict-dir {{quote(gate_verdict_dir)}} --report {{quote(parent_directory(parent_directory(env_var("CADRUMO_CI_REPORTS_DIR"))) / "check-code.json")}}

# The one strict full-scope documentation build of a gate; it writes the record
# the strict-build test reads instead of compiling the site again.
[private]
_gate-docs-build:
    @uv run --no-sync python -m dev.docs.build --strict --isolated-source --record {{quote(parent_directory(parent_directory(env_var("CADRUMO_CI_REPORTS_DIR"))) / "docs-strict-build.json")}}

# `docs-check-tests` without the strict-build test, so the long build is not in
# front of the rest of the documentation tests.
[private]
_gate-docs-tests workers=pytest_workers:
    @uv run --no-sync pytest -v -n {{workers}} {{harness_exclusions}} {{docs_test_paths}} --ignore={{docs_strict_build_test}} -m "{{docs_test_markers}}"

# The strict-build test alone, reading the record `_gate-docs-build` wrote in
# the same run; the parameter is exported to the test as its variable.
[private]
_gate-docs-strict-build-test $CADRUMO_DOCS_STRICT_BUILD_RECORD=(parent_directory(parent_directory(env_var("CADRUMO_CI_REPORTS_DIR"))) / "docs-strict-build.json"):
    @uv run --no-sync pytest -v -n0 {{docs_strict_build_test}} -m "{{docs_test_markers}}"

# Run the local policy gate one recipe after another, including all implementation languages.
[group('meta')]
gate-local-sequential:
    @just check-code
    @just check-registry
    @just fixtures-check
    @just check-repository
    @just check-dependency-vulnerabilities
    @just docs-build
    @just docs-check
    @just test-product
    @just test-registry
    @just test-tooling
    @just build-release
