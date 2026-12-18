---
name: cadrumo-start
description: You must use this skill whenever you are implementing a new feature or
  orienting yourself in a new session.
---

# Cadrumo start

If you are starting or working on this kind of project, context, efficiency, and limiting the actual session context are absolutely critical.

Read these files if the actual task is relevant to you.

Use the reference indexes to select the files relevant to the actual task: the development workflow references cover how to change, test, regenerate and build; the numbered references cover the Python application; the build references cover CMake, Rust, the Tauri desktop shell, the frontend and the Python build; and two cross-cutting references cover the external agent integration and the process environment contract. Do not preload the entire collection. Follow code-source links only when needed to resolve the task's ownership, implementation or verification questions. Scoped findings describe static inspection and require checking against current code before treating them as current defects.

All rules must be respected when working. Selective reading limits session context; it does not exempt work from applicable rules.

General developer and agent scratch, temporary files, captures and disposable reports belong only under the owning worktree's `.tmp/`, which must be vacated after use. Never create alternate artifact roots or home/other-drive workspaces. Native build artifacts and native build scratch belong only under the selected CMake `build/<preset>/` tree, never under `native/`; see the canonical `worktree-temporary-output` rule.

## Route by task

Pick the row that matches what you are about to do and read that reference before starting. Most tasks need one development workflow reference and one numbered or build reference.

| You are about to | Read first |
|---|---|
| Make any change to the Python backend and prove it | [dev-change-workflow](references/dev-change-workflow.md) |
| Decide which tests to run, write or place a test, read a red lane, or run the full gate | [dev-testing-lanes-and-gate](references/dev-testing-lanes-and-gate.md) |
| Touch registry data, personas or fixture producers, or see tests fail on a missing or stale authority or projection | [dev-authority-and-fixture-staleness](references/dev-authority-and-fixture-staleness.md) |
| Add, move or remove a module, change an operation or a model the frontend mirrors, add a string, or meet a check that says "stale" | [dev-generated-artefacts](references/dev-generated-artefacts.md) |
| Build or run the native application, the frontend or the distributions | [dev-build-loop](references/dev-build-loop.md) |
| Understand which layer owns a behaviour | the numbered references under "Task-relevant references" |
| Change the build systems themselves | the build references under "Build systems" |

The order of work is always narrow to wide: focused test file, owning lane, change-scoped gate, full gate. Derived inputs come first: a stale published authority or stale fixture projections make every later result meaningless.

## Architecture

```mermaid
flowchart TD
  H[Human operator] --> CLI[Typer CLI]
  H --> TUI[Textual workbench]
  H --> DESK[Native desktop: verified person frontend]
  DESK --> AS[Separate agent service]
  AS --> AG[cadrumo-agent]
  AS --> IPC
  DESK --> IPC
  A[Scoped agent client] --> MCP[Separate deterministic MCP service]
  CLI --> IPC[Native local IPC]
  TUI --> IPC
  MCP --> IPC
  IPC --> R[Installed runtime: peer and session authority]
  R --> O[Registered operation supervisor: journal, guard, receipt]
  O --> APP[Application services: ledger, profile, Modelo, overview, live reads]
  APP --> D[Domain and pinned registry: facts, formulas, filing layouts]
  APP --> S[Profile bucket: encrypted secure objects and journals]
  APP --> EXT[Adapters: local files, AEAT read browser, models, Google]
  EXT --> S
  D --> K[Bundled source corpora and declarative registry]
```

## Working rules

The [architecture rule](references/00-architecture.md) uses:

- Import quality: `just check-import-boundaries`, the only contributor-facing import verdict. It preflights the closed classification in `.importlinter`, runs Import Linter (`uv run --no-sync lint-imports --config .importlinter --no-cache` alone is a quick contract check), imports every governed non-test module in isolation and runs the subordinate source checker for relative syntax, canonical defining modules, privacy and static, string and dynamic imports. It also governs `native/`, `packaging/` and the root `conftest.py` as consumer trees. Run `just generate-import-load-targets` after adding, moving or removing non-test modules, and run the gate on a quiet tree because it fails while governed files change under it.
- Dependency, reachability and write-path censuses: `just check-dependency-declarations`, `check-module-reachability`, `check-symbol-usage`, `check-export-consumption`, `check-secure-store-write-paths` and `check-persistence-write-paths`; `just check-code` runs them with the static checks.
- Ruff lint and formatting checks: `just check-style` and `just check-format`.
- Type checking: `ty` across `src`, through `just check-types`.
- Strict type checking: `pyrefly` and `basedpyright` over the configured production subset, through the same type runner.
- Relative imports within the actual module/package boundaries, from defining modules, respecting the configured dependency contracts.

Use the repository's configured check scopes. The current commands and checker configuration live in [justfile](../../../justfile) and [pyproject.toml](../../../pyproject.toml).

The [tax calculation domain rule](references/14-tax-calculation-domain.md) governs supported years, projection and registry work:

- Supported years: declared only in `src/cadrumo/_data/registry/aeat/legal/supported-filing-years.toml` plus each modelo's authored editions and declared inception where one is declared. No consumer, frontend, test or modelo redeclares years; surfaces render the fields the registry resolver serves.
- Projection: every year is calculable. A year without its own edition, inside or outside the envelope, is calculated from the nearest authored edition through `revision_temporal_resolution` (a year outside the envelope pins to the floor or ceiling edition), at calculation grade at most and always with the projection warning. Filing grade needs that year's own edition. No year is refused for lying outside the envelope; only a year before a modelo's declared inception is refused. Rates resolve to the nearest published rate.
- Registry deltas and proof: key an edition override only where the official AEAT design differs; an export layout declared at an early edition (under `export_layouts`) is inherited by later editions, so an edition without an `export/` folder still exports. Prove registry work with `just check-registry`, `just check-registry-gate`, `just check-bindings`, `just report-registry-edition-migration` and `just registry-publish-authority-if-authority-stale`, plus a per-year proof (`just test-registry`) that existing capabilities do not regress at any supported year.

## Build systems

The Python application above is delivered two ways: as wheels and sdists, and as a native package that bundles CPython, the wheel cohort, the separately built cadrumo-agent wheel, the published registry authority, user documentation, a per-user runtime manager and a Tauri desktop shell. CMake orchestrates the native package and delegates to Python build actions, Cargo and Node. [native/CONTRACT.md](../../../native/CONTRACT.md) is the authored contract for the native build and installed layout.

```mermaid
flowchart TD
  J[just recipes] --> CM[CMake presets, one binary directory per preset]
  J --> UV[uv build: wheels and sdists]
  CM --> PY[Python build actions: dev.packaging.native]
  CM --> RS[Cargo crates: platform, application, manager, installer, launch guard, interpreter host]
  CM --> IH[C interpreter hosts and CPython bridge]
  CM --> DK[Desktop project: native/desktop]
  DK --> FE[Frontend: npm, Vite, React]
  DK --> TA[Tauri host crate]
  FE --> TA
  PY --> ST[Staged package tree]
  RS --> ST
  IH --> ST
  TA --> ST
  ST --> PK[ZIP, installers, bundle and package verification]
  UV --> RC[Release cohort and distribution channels]
```

The diagram shows build hand-offs, not runtime authority. At run time the desktop shell presents and relays, the manager supervises the runtime, and authority stays with the installed runtime as the architecture diagram shows.

Build entry points:

- Environment: `just setup` converges Python, tooling, `env/.env`, the published registry authority, the frontend packages and the fixture projections; `just setup-checkout` does only Python, tooling and `env/.env`; `just init` adds browsers and search.
- Native package: configure needs the cache variable `CADRUMO_PACKAGE_AGENT_SOURCE_DIR` naming a local cadrumo-agent project folder (the environment is not read). `just build-native [Release|Debug] [TARGET]` (default target `bundle`), `just test-native-bundle`, `just build-native-package`, `just test-native-package`, `just test-native-release`. Each maps the host to a root preset and builds in `build/<preset>`; other binary directory names are refused.
- Rust: `just check-rust` builds the generated contract and metadata targets and runs the CTest label `rust_quality` (rustfmt, clippy and cargo-deny per crate; the gate set is still being extended). Build one crate target through CMake, for example `just build-native Release rust_manager`. Crates include generated contract sources, so a bare `cargo` invocation does not compile them.
- Desktop shell: it builds inside the repository build, never a tree of its own. Configure `cmake --preset windows-x64` at the repository root, then build targets such as `desktop-host-build`, `desktop-host-test`, `desktop-host-clippy`, `desktop-frontend-test` and `desktop-run` with `cmake --build --preset debug --target <name>`. Packaged-window tests need an interactive desktop session.
- Frontend: `just dev` republishes the registry authority when stale, installs the frontend packages, seeds the fixture projections, then serves the frontend with a simulated host on fixed ports. It compiles no Rust but needs the host preset configured. In `native/desktop/frontend`, `npm run check` then `npm test`.
- Python distributions and docs: `just build-distributions`, `just test-packaging-preflight`, `just docs-build`, `just docs-check`.
- Python gates before finishing: `just check-code`, `just check-registry-gate`, `just test-gate`.
- Tests while developing: run the focused file first (`uv run --no-sync pytest <file> -n 0`, with `-m integration` for an integration file, which the default selection deselects), then the narrowest lane recipe that owns it (`just test-cli`, `test-tui`, `test-calculations`, `test-registry`, `test-test-policy`, `test-repository-contracts`). Lanes are chosen by path, marker and recipe, never by runtime; parallel and serial passes are separate verdicts.
- Full local gate: `just gate-local <head label>` runs every lane and static check once as a graph of concurrent steps under one worker budget and writes a record under `var/gate-runs/`. It needs a quiet machine and a still tree (a source change during the run invalidates it), takes about an hour, and runs in the background. `just gate-local-sequential` is the earlier one-after-another form.
- Regeneration after a change: `just generate-import-load-targets` (module added, moved or removed), `just generate-operation-contract-manifest` (operation schema), `just registry-publish-authority-if-authority-stale` then `just fixtures-seed` (registry data, personas, producers); `just fixtures-status` shows what is stale. The full list is in the generated-artefacts reference.

Minimum tool versions are declared in [native/toolchain.json](../../../native/toolchain.json); configure refuses anything older and admits newer releases. A local build, package or export is a file on disk: it is not a published release, an installed and working product, or a submission to a tax authority.

| Actual task | Build reference |
|---|---|
| Native presets, CMake targets and modules, toolchain pins, bundle, ZIP, installers and their verification | [build-cmake-and-packaging](references/build-cmake-and-packaging.md) |
| Rust crates under `native/` (application, platform, manager, installer, launch guard) and the C interpreter hosts | [build-rust-native-crates](references/build-rust-native-crates.md) |
| Tauri desktop host: build scripts, configuration, commands, docs scheme, logs, terminal, packaged tests | [build-tauri-desktop-shell](references/build-tauri-desktop-shell.md) |
| Desktop web frontend: stack, npm scripts, Host port and IPC contract, design system, scenarios and Playwright | [build-desktop-frontend](references/build-desktop-frontend.md) |
| `pyproject.toml`, `justfile`, wheel and wheelhouse packaging, Python build actions, docs build, CI and release | [build-python-packaging-and-release](references/build-python-packaging-and-release.md) |
| Packaging the separate agent service and cadrumo-agent; verified desktop/service admission, hosting frame, provider credentials, encrypted stores and separate MCP adapter | [agent-integration](references/agent-integration.md) |
| Process environment: `native/application-environment.toml`, launch profiles and invocations, storage-root precedence, build and development variables | [environment-contract](references/environment-contract.md) |

`src/cadrumo` implements the deterministic tax/profile product; `src/cadrumo_runtime` owns generic login/custody/session authority and `src/cadrumo_client` owns neutral client contracts and transport. The sibling `src/cadrumo_agent_service` owns provider catalog consumption, credential interpretation, agent process/store lifecycle and conversation policy, supervises the separately implemented cadrumo-agent, and receives exact-profile opaque custody through verified runtime admission. Native desktop supervises this service. `src/cadrumo_mcp` owns the deterministic `cadrumo-mcp` service and its protocol; it carries no persona, rule or skill content, which belongs to cadrumo-agent. The Textual TUI is `cadrumo.entrypoints.tui` in the tax product, and `cadrumo_runtime` only launches it. Import contracts keep the service a runtime client: `cadrumo_agent_service` imports neither `cadrumo_runtime` nor `cadrumo.entrypoints`, `cadrumo_client` and `cadrumo_mcp` do not import it, and the Windows Job Object launcher they share is `cadrumo_client.transport.windows_process`. Runtime exports no DEK, contains no agent orchestration and grants no authority from declared IDs or JSON PIDs. Tax-domain model extraction remains under its existing consent policy.

The build and development workflow references are orientation written from reading the build, test and tooling sources. They mirror no numbered rule and add no rule authority; where one disagrees with the contract, a CMake refusal or a test, the repository is right. When a build file moves or changes shape, refresh the matching reference and its line anchors.

## Task-relevant references

The numbered references mirror the project rules in [the canonical rules folder](../../rules). When changing a numbered rule, update its matching reference and preserve working source links. These copies are packaged for discovery; they do not create a second rule authority.

| Actual task | Reference |
|---|---|
| Layer placement, cross-layer data flow, authority and code discipline | [00-architecture](references/00-architecture.md) |
| CLI command composition, envelopes and operator-facing policy | [01-operator-interfaces-part-1](references/01-operator-interfaces-part-1.md) |
| CLI-to-worker requests, settlement, secrets and profile edits | [01-operator-interfaces-part-2](references/01-operator-interfaces-part-2.md) |
| Installed runtime, TUI workbench or MCP agent harness | [02-runtime-tui-and-agent-harness](references/02-runtime-tui-and-agent-harness.md) |
| PDF, e-invoice, receipt and financial-file imports | [03-document-and-financial-imports](references/03-document-and-financial-imports.md) |
| Native IPC, AEAT browser, Google or model adapters | [04-external-integrations-and-local-runtime](references/04-external-integrations-and-local-runtime.md) |
| Encrypted persistence, custody, journals and recovery | [05-persistence-and-secure-storage](references/05-persistence-and-secure-storage.md) |
| Application state, diagnostics, provisioning and evidence bundles | [06-application-orchestration-and-diagnostics](references/06-application-orchestration-and-diagnostics.md) |
| Financial aggregation, source resolution and cross-period calculations | [07-aggregation-and-calculation-services](references/07-aggregation-and-calculation-services.md) |
| Authentication sessions, certificates and storage management | [08-authentication-and-storage-management](references/08-authentication-and-storage-management.md) |
| Local filing exports, live capture and receipt promotion | [09-filing-and-live-state](references/09-filing-and-live-state.md) |
| Ledger, invoices, evidence confirmation and prorrata registers | [10-ledger-invoices-and-registers](references/10-ledger-invoices-and-registers.md) |
| Modelo calculation, edits, revisions, export and reconciliation | [11-modelo-work-and-revision-lifecycle-part-1](references/11-modelo-work-and-revision-lifecycle-part-1.md) |
| Modelo addressing, verification, workbench and workspace currentness | [11-modelo-work-and-revision-lifecycle-part-2](references/11-modelo-work-and-revision-lifecycle-part-2.md) |
| Operation supervisor, profiles, read projections and workflows | [12-operations-profiles-and-workflows](references/12-operations-profiles-and-workflows.md) |
| Shared contracts, configuration, provenance and errors | [13-core-authority-and-shared-controls](references/13-core-authority-and-shared-controls.md) |
| Tax registry snapshots, facts, bindings, formulas and layouts; supported years, projection and registry tooling | [14-tax-calculation-domain](references/14-tax-calculation-domain.md) |
| Taxpayer, family, business and financial domain records | [15-business-and-taxpayer-domain](references/15-business-and-taxpayer-domain.md) |
| Bundled knowledge, registry data, year policy and localization | [16-bundled-knowledge-and-localization](references/16-bundled-knowledge-and-localization.md) |
