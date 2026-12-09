---
tags:
  - '#audit'
  - '#external-agent-mcp'
date: '2026-12-09'
modified: '2026-12-09'
body_schema: 'body-v2'
body_hash: 'sha256:6386285289e6da162db16d525aa7db44397b16f9ef829b2aa5632d1e4a670ab4'
related:
  - "[[2026-12-08-external-agent-mcp-plan]]"
  - "[[2026-12-08-external-agent-mcp-adr]]"
---

# `external-agent-mcp` audit: `external-agent-mcp P01 close review`

## Scope

The binding phase-close review of `P01` over `0d69ea38d6..ef5892d60f` on `feature/mcp` (`S87` to `S91`, `S01` to `S04`, `S86`), against the accepted record `2026-12-08-external-agent-mcp-adr` and the approved plan `2026-12-08-external-agent-mcp-plan`, together with the per-Step reviews of `S88`, `S89`, `S90`, `S91`, `S01`, `S02`, `S03` and `S86`. Verdict of the close review: approve with changes. No critical or high finding stands at the close, so no Step is reopened. Green set at the close, on Windows: `inside.bundled-agent` (K1) and `legacy.stdio-key` (K3). Discovery ran without semantic search. Nothing of `P01` ran on Linux or macOS.

## Findings

### p01-close-desktop-class | medium | M1: the desktop class is granted on parentage and on the development password path

`src/cadrumo_runtime/host/profile_connection_admission.py:180-183` sets `PeerClass.DESKTOP_APPLICATION` whenever `_verify_desktop_holder` returns, and `src/cadrumo_runtime/host/desktop_holder_identity.py:127-151` returns for the desktop image, for the `desktop-session` hold image whose parent is the desktop image, and for a development-root password sign-in with or without a descriptor. The record's c.4a, c.10 and c.16 rest the desktop-only acts on desktop-window evidence, and a same-account program can start the hold image under the running desktop. Not a regression today: the only desktop-only row is the Sede view. Required change: grant `DESKTOP_APPLICATION` only on `desktop_window_peer` and on the c.8 development form (no descriptors and a marked root); a hold child gets `LOCAL_CLIENT`; a host test shows a hold child of the real desktop image refused a `DESKTOP_PERSONS` act. Must land before `S11`, `S14` or `S15` registers an act. Disposition: carried to `S05`, which owns the file.

### p01-close-ladder-snapshot | medium | M2: the ladder gate read the live worktree that the lanes share

`dev/mcp_eval/door_ladder/service_tree.py:183-193` compares the package with `REPO_ROOT`, the working tree, and harness mode reads its product facts from that tree. With lanes editing one worktree in parallel, a package built from a Step's commit reads as stale and harness rungs are judged on code in no commit. Required change: run every ladder command from a snapshot of the Step's commit (`REPO_ROOT` is file-relative, `dev/paths.py:19`) and record the snapshot's commit in each verify line; no ladder code changes. Disposition: applied as an execution rule of the ladder gate from the first `P02` close on, and written into the plan's Verification section (Ladder, Cadence, Gate) by the commit that adds this audit.

### p01-close-persons-act-source | medium | M3: whose act an operation is has two sources, guarded in one direction only

The runtime decides on the definition's `person_act` declaration (`src/cadrumo/application/operations/person_acts.py:99-105`); the MCP surface, discovery and the agent service's scope ceiling decide on `operation_is_persons_act` (`person_acts.py:42-53`, `src/cadrumo_mcp/mcp/admitted_operations.py:255`, `operation_discovery.py:84`, `dev/packaging/native/service_descriptors.py:36`). `_persons_acts_declared_open` (`src/cadrumo/entrypoints/tests/test_operation_policy_table.py:134-143`) checks only one direction, so a declared desktop act with no ephemeral secret and no id-set entry would be refused by the runtime yet stay in discovery, breaking c.19. Required change: the reverse guard (every definition declared other than none satisfies `operation_is_persons_act`, shown to fail on a planted one), or the public filter derived from the declarations. Must land before `S15`. Disposition: fixed in `953f709f0b` (ledger `c008cb2ffb`) and independently verified: pass. The verification found two low ledger findings, both fixed under `S03`: a note names `person_acts.py` and `test_operation_policy_table.py` as modified by the follow-up (their identical `M` rows already stand from the Step's original work), and a note records that its verify line carries the three earlier `test_command_operation_join.py` failures.

### p01-close-input-desktop | medium | M4: the kept desktop-availability check reads the input desktop, which a locked Windows session refuses

`native/platform/src/desktop.rs:98` (`OpenInputDesktop`), called from `native/desktop/src-tauri/src/launch.rs:18`, `main.rs:46`, `native/manager/src/windows_lifecycle.rs:457` and `native/desktop/src-tauri/src/manager.rs:816`. Behind the lock screen the input desktop is the secure one, so a desktop host or manager started there may read no desktop. Source reading only; no host was locked. Required change: extend the start-during-a-lock case to a desktop host and a manager started while the screen is locked; if it fails, replace the input-desktop read with one a lock does not change. Disposition: carried to `S63` (the case) and `S33` (its verification).

### p01-close-keep-green-off-windows | medium | M5: the keep-green probe runs on Windows only and reports fail elsewhere

`dev/mcp_eval/door_ladder/service_tree.py:254-256`, `:279`, `:502`, `:610`, `:623-626` assume the Windows holder, `.exe` names and the Credential Manager listing; off Windows each raises `DriverMissingError`, which `evaluation.py:123-124` turns into `fail`. Required change: the POSIX holder and K3's identifier-recorded cleanup, each item read back as absent; until a system has its driver, its keep-green rungs report `not_run` naming the harness part, never `fail`. Must land before the ladder first runs with a package on Linux or macOS. Disposition: fixed in `3d0141109c` (ledger `4bf05dad3e`).

### p01-close-first-green | medium | M6: nothing noticed a rung that stays not_reachable past its first-green Step

Parts are detected by name patterns (`dev/mcp_eval/door_ladder/parts.py:96-135`) and the gate checks only rungs already green (`verdicts.py:110-112`), so a capability landing under an unmatched name keeps its rungs `not_reachable` and the Step closes clean. `runtime.door-registration` and `runtime.connection-ticket` are detected from the contract frames of `S01` (`parts.py:106-115`) although the runtime serves them only from `S06`. Required change: a Step named as a rung's first green closes only with that rung `pass` on Windows; and either `S21` ordered after `S06` or those parts detected from the runtime serving the frames (`door_frame_not_served`). Disposition: fixed in `3d0141109c` (ledger `4bf05dad3e`); the first-green rule is also written into the plan's Gate paragraph by `3e24ce0f8f`.

### p01-close-package-refresh | medium | M7: the per-Step package refresh is proportionate, with three adjustments

Any `src/` or `native/` difference correctly makes the package stale, and a stage-only build per Step is acceptable. Adjustments: the planted defect runs only when `dev/mcp_eval/` or service admission changes and at each Phase close; a stale package lock escalates to the coordinator after a stated time instead of waiting without end; one refresh serves every Step closing at the same commit. Disposition: applied as execution rules of the ladder gate, and written into the plan's Verification cadence table and Gate paragraph by the commit that adds this audit.

### p01-close-lock-gate-limit | low | L1: the screen-lock gate's Windows limit is wider than recorded

`dev/quality/tests/test_no_screen_lock_input.py:104-114` does not see `OpenInputDesktop`, a Winlogon or logon-UI process check, or logind's `Lock` and `Unlock` signals; the runtime behaviour tests (`test_receipt_login`, `test_windows_session_notifications`) own the property. Required change: add the input-desktop call outside `native/platform/src/desktop.rs` and the two logind signal names to the interface list, and state in the gate's docstring what it does not see. Disposition: carried to `S55`, which next touches the gate.

### p01-close-refusal-outside-tree | low | L2: the decision record cannot state a refusal outside any service tree

`src/cadrumo_client/contracts/access_refusals.py:196-197` requires an origin and an image for every service-tree decision, so a tool server in no tree (the plain console, the twins of K1 and K2) would be listed as a hosted agent under c.32. Required change: either such a refusal is not a service-tree record, or the origin becomes optional for a refusal; a third origin value would amend c.32. Disposition: carried to `S10`.

### p01-close-sessionless-acts | low | L3: sessionless desktop acts are outside the policy table

`person_acts.py:115-123` admits a person's act only to a `HUMAN` session; the switch off with nobody signed in (c.10) and the count served to the attach (c.34) have no session. Required change: `S07` and `S42` check the verified class of the attach themselves, without being bent into registered operations. Disposition: carried to `S07` and `S42`.

### p01-close-carry-forward | low | L4: carry-forward notes were incomplete

Items to carry: the hold-child path (M1, `S05`); the reverse guard (M3); the lock-time start (M4, `S63`, `S33`); the Step that lands the switch must drive K1's `switch-states` sub-check, which otherwise turns K1 red (`service_tree.py:490-491`); K1 and K3 are driven through `cadrumo-runtime session hold` and the attendance ask (`service_tree.py:254-263`, `:548-566`), both deleted by c.40, so the probe moves to the stand-in's attach in the Step that deletes them; R08's call, R09's twin and the remaining comparisons of R07 and R04 belong to `S28` and `S33`. Disposition: recorded here, each with its owning Step.

### p01-close-plan-prose | low | L5: the plan's prose did not match two rulings

Parallelization still made `P01` wholly serial with `S86` last, against the ordering correction in Branch and merge; the cadence table omitted the package run of K1 and K3. Disposition: fixed in the commit that adds this audit (ledger rows under `S86`): Parallelization now starts `S86` once `S88` is closed, beside the rest of `P01`, and names the correction a sequencing change inside the approved scope; Verification states the snapshot run, the package run of K1 and K3 for Steps changing `src/` or `native/`, the planted-defect cadence and the first-green rule.

### p01-close-k1-scope | low | L6: K1's green says nothing about a real local model

K1 drives the agent with a stand-in at the local-AI address and judges from the session inventory, process ancestry and the tool server's own status (`service_tree.py:330-339`, `:455-497`, `tree_judgement.py`). That is honest evidence for admission but proves no model load and no on-demand start, which c.49's acceptance owns. Disposition: recorded; the green set is not to be read as covering a real model.

### p01-close-article-005 | low | L7: a product document still narrated the removed GNOME observer

`docs/technical/articles/005-local-runtime-clients-and-native-os-bindings.md:52-53` listed the removed GNOME installer and screen-lock observer. Disposition: fixed in the commit that adds this audit (ledger rows under `S90`): the two lines are gone, and the Linux paragraph states that unattended eligibility comes from the logind session alone and that a screen lock is not observed.

### p01-close-no-posix-run | low | L8: nothing of P01 ran on Linux or macOS

The Linux and macOS adapters changed in `S88` (logind eligibility, the removed console reader, interval polling on macOS); their system-only tests were not run, and the record's open confirmations (a lock leaves the login active under logind and on macOS) stand. Required change: run the `S88` adapter tests and the ladder in harness mode on the first host of each system supplied, before any `P02` Step touching system-specific code closes there. Disposition: recorded; each system is reported as not run until then.

### s88-review | low | S88 passed; three low findings and a nit, fixed

Verdict pass. F1 and F2 (stale "unlocked" wording in `installation_door.py:6` and `macos_login.py:114,143-144`), F3 (no per-test disposition list in the ledger) and F4 (no assertion of the logout retirement reason) were fixed in `c33fbbd742` and its ledger rows. Coordination items went to `S90` (documents) and `S89`/`S90` (the manager's "unlocked" comments).

### s89-review | low | S89 passed with no required change

Verdict pass. N1 (a weak no-event wait in `test_receipt_login`) is a nit left as is. O1 (the macOS manager comments still saying "unlocked") was carried to `S90` and fixed in `4fcc1dfc44`.

### s90-review | medium | S90 failed on two required changes, fixed

Verdict fail. F1: article 007 still returned "locked" from an uncertain observation. F2: the macOS manager comments denied the predicate the runtime uses for an active login. F3: `native/manager/src/macos/login.rs:41` still named a lock. All three fixed in `4fcc1dfc44`. Observation O1 (article 174 listing a nonexistent `gnome_login_observer.py` as a live path) is fixed: the coverage entry now reads as a removed observer (ledger rows under `S90`). Open observation: `docs/technical/manifest.json` was not given fresh `body_sha256` values, which nothing reads.

### s91-review | low | S91 passed; three low findings

Verdict pass. F2 (`lock_state` as a string key and `lockState` passing) and F3 (the discard-filter allowance admitting an `else` branch) were fixed in `5b17ad22c7`. F1 (the Windows session-flags read guarded only by the removed names) is recorded as a known limit in the ledger and carried with L1 to `S55`.

### s01-review | medium | S01 failed on one required fix, corrected

Verdict fail on F1: the new refusal texts naming Cadrumo were missing from the product-identity inventory (`dev/locales/tests/test_audit.py` `_PROSE_KEYS`). F2 (low): the door-frame test's verify line overclaimed. Both fixed in `63b34a2c59`; the key-verification expiry was corrected to the key's own optional expiry in `a5e602a022`. O1 (the peer-class set) was settled by the five classes of `S03`; O2 (one code to the door for expired and absent keys, and no switch or door words to an agent) is carried to the Steps that serve door refusals.

### s02-review | medium | S02 failed on one required change, fixed

Verdict fail on F1: the key-session policy compared the whole custody binding, so a password change would retire every key-admitted session, against c.11 and c.15. F2 (low): a year literal in the test. Both fixed in `be3115a88f`: key custody now compares profile, installation, owner and DEK epoch, and a password change is among the facts that change nothing. The open item, a wire field that could not carry a key with no expiry, was corrected under `S01` in `a5e602a022`.

### s03-review | medium | S03 passed with two medium findings, fixed

Verdict pass with findings. F1: the Sede view's row admitted a command-line person; fixed in `ade6899dfb`, which also removed the planning vocabulary of F3. F2: the totality test could not fail and an undeclared act defaulted to open; fixed in `20112a849e` by a required `person_act` declaration on every definition, with the reverse direction carried as M3. F4 (the development-root desktop class) is carried as M1 to `S05`. The native scope mirror observation is carried to `S16`. The frontend-label parity regression the Step introduced was fixed in `923f70d03a`, and two runtime tests were aligned in `6279ecb2fd` and logged in `ef5892d60f`.

### s86-review | high | S86 failed on five high findings, fixed and re-closed

Verdict fail. F1 (only the last `--expect-green` gated), F2 (keep-green rungs green on a package from another tree), F3 (K3 inverting itself when a help option disappears), F4 (every door rung provisioning the switch and two keys), F5 (K3 leaving two native credentials per run), and F6 to F8 (the planted copy left behind, K1 not tied to the mounted tool server, wrong states for harness trouble) were fixed in `2edae742d7` and `fe58e8a6d0`; the two leaked credentials were deleted by exact target. The re-review failed on F2's residual (the tax application missing from the stale set), fixed in `35c5ccc4eb`; the Step was re-closed in `0f19f92518` with K1 and K3 green on a package matching the checkout, and F13's ledger count and verify-line form corrected there. F9's `switch-states` sub-check exists as a placeholder that the Step landing the switch must drive (L4). F10's two required additions are confirmed at `3e24ce0f8f`, introduced in `2edae742d7`: R08's sessionless client lists and calls `status` (`dev/mcp_eval/door_ladder/probe.py:226-231`), and R09 has its no-key listing twin answered 401 (`probe.py:262-264`); its remaining comparisons go to `S28` and `S33`. F11's R20 first green was reconciled in the catalogue. F12 is confirmed fixed, from `2edae742d7`: the runner's configuration directory is made by `mkdtemp` (mode 0700 on POSIX) in the person's own temporary directory, the profile's local `Temp` on Windows, and refused if it lies inside the checkout (`dev/mcp_eval/door_ladder/agent_probe.py:261-280`), with auto-memory and instruction files off in the child (`agent_probe.py:257`); on Windows owner-only rests on that directory's inherited access list, not an explicit one.

## Recommendations

Settle M1 in `S05` and M3 before `S15`, since later desktop-only acts build on both; neither needs a new decision. M4 needs a locked-host run before any change to the availability check. L2 names the one point where a follow-on amendment of c.32 might be needed: whether a refusal outside every service tree is a service-tree record. Record the outcome of the M3 fix's independent verification in its entry.
