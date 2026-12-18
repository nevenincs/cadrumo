---
tags:
  - "#adr"
  - "#mcp-purpose-authentication"
date: '2026-09-26'
related:
  - "[[2026-09-26-mcp-purpose-authentication-reference]]"
  - "[[2026-09-26-mcp-purpose-authentication-research]]"
  - "[[2026-08-13-profile-password-custody-rollup-adr]]"
  - "[[2026-08-13-profile-session-lifecycle-successor-adr]]"
  - "[[2026-09-14-registry-authority-artifact-boundary-indexed-storage-adr]]"
  - "[[2026-07-08-mcp-identity-linked-operation-adr]]"
  - "[[2026-07-17-mcp-call-latency-adr]]"
  - "[[2026-07-02-agent-harness-refoundation-adr]]"
  - "[[2026-09-26-mcp-purpose-authentication-profile-access-adr]]"
  - "[[2026-08-11-tui-architecture-adr]]"
  - "[[2026-10-04-runtime-manager-architecture-adr]]"
supersedes:
  - '2026-10-27-mcp-purpose-authentication-worker-loss-recovery-adr'
modified: '2026-12-17'
body_schema: 'body-v2'
body_hash: 'sha256:67a61122d36fec63c23dd17e0c8495caf15a9784bce7de734d697e1a5fc58433'
---
# `mcp-purpose-authentication` adr: local runtime ownership and replacement MCP harness | (**status:** `accepted`)

## Problem Statement

Make MCP the agent entrypoint for Cadrumo's application operations and published tax authority, with enforceable profile binding, concurrent clients and durable work independent of a conversation.

This record owns purpose, runtime/process topology and execution boundaries. Runtime management is explicitly outside its scope and outside the runtime itself: installation, provisioning, health monitoring, administration controls, autostart and restart supervision belong to a later application bundling, building and provisioning design. API keys, custody, session state and CLI/TUI authentication parity have their single home in 2026-09-26-mcp-purpose-authentication-profile-access-adr. The existing simplistic MCP is replaced without compatibility shims.

## Considerations

The operator confirmed local installation and multiple agents under one user's authorization, with independently tracked sessions. Work may span months or years. On 2026-09-26 the operator requested ADRs and a plan, initially stopping after persistence, then instructed continuation after that handoff.

2026-09-26-mcp-purpose-authentication-reference records the actual implementation and the existing application operation supervisor. 2026-09-26-mcp-purpose-authentication-research evaluates local transport, authentication and process-containment boundaries.

## Considered options

- Independent privileged CLI subprocess wrappers: rejected as the target because profile/session admission and revocation lack one local owner.
- Put shared authority in each MCP adapter: rejected because one conversation's lifetime cannot own unrelated sessions and durable work.
- Host an OAuth service remotely: rejected for the confirmed local installation and private-storage boundary.
- One local Cadrumo runtime with client-owned stdio adapters: selected. Application services own access and execution; each host retains a standard MCP connection lifecycle.

## Constraints

Reuse 2026-08-11-tui-architecture-adr for the application-owned operation registry, supervisor, journal, response authority, settlement and public projections. This feature hosts and integrates those services; it does not create another operation platform or duplicate its unfinished canonical roll-up plan. New admission hooks are bounded extensions. Any missing prerequisite from that platform returns to its owning plan.

Reuse 2026-09-14-registry-authority-artifact-boundary-indexed-storage-adr for published authority and pinned operations. Private taxpayer persistence is separate from public tax-authority storage.

The following predecessor clauses are replaced through focused accepted amendments:

| Predecessor | Displaced clause | Preserved authority |
| --- | --- | --- |
| 2026-07-08-mcp-identity-linked-operation-adr | Identity-read observation as an operation admission gate | Explicit identity context and truthful status |
| 2026-07-17-mcp-call-latency-adr | MCP-owned warm execution/process model | Relevant latency measurements and bounded operation behavior where consistent with current authority |
| 2026-07-02-agent-harness-refoundation-adr | CLI-subprocess-only application execution | Applicable data-disclosure and domain/filing boundaries |

Do not supersede these multi-decision records wholesale. The focused amendments preserve unrelated accepted decisions; older process code and naming are not target requirements.

The runtime cannot certify currently unvalidated durable-backend, calculation or filing edges. Ordinary automation does not gain live filing authority. No system-wide daemon, remote network service, pre-OS-login execution or bundled LLM scheduler is in scope.

### 2026-10-10 authorized Windows optional-installation amendment

The user's explicit continuation accepts the revised topology in 2026-10-04-runtime-manager-architecture-adr: optional machine installation owns an automatic SCM lifecycle broker, user installation owns unprivileged login startup, and a running GUI hosts the shared manager core when no installed manager owns its session. This supersedes earlier no-service, mandatory-installation and separate-manager-only statements within Windows product startup. The boot broker launches only verified machine-installed manager workers using genuine per-user logon tokens and owns no taxpayer runtime or credentials as SYSTEM. Native authentication, profile/session binding, runtime supervisor framing, operation custody and connect-only CLI/TUI/MCP remain unchanged. Registered service existence is distinct from running state and authenticated runtime readiness. Actual boot/login/service acceptance must be reported independently from authored metadata and command-only package fallback evidence.

## Implementation

### Purpose and ownership

The MCP lets an agent discover supported operations, query the published authority, inspect authorized persisted work, perform authorized application operations, and obtain results with their provenance. Agents provide reasoning and orchestration. Cadrumo owns deterministic behavior, admission, persistence, domain policy and evidence.

The host in `src/cadrumo_runtime` is the authority for profile-session admission, grant invalidation, isolated execution and process ownership. `src/cadrumo` remains the tax application and AEAT command surface; neither it nor `src/cadrumo_client` imports the runtime host. Frontends use the shared client API in `src/cadrumo_client`, and the host composes the tax application. The `cadrumo-runtime` console binary remains the runtime entrypoint. This ownership refinement is authorized by the operator on 2026-10-14; it preserves the existing admission, custody and effect contracts. It composes the existing application operation services for submission, observation, responses, cancellation, detach and reconciliation. CLI, TUI and MCP use that shared boundary; JSON command envelopes remain frontend projections rather than the internal dispatcher.

```mermaid
flowchart LR
  H["CLI / TUI"] --> R["Local Cadrumo runtime"]
  A["Agent host"] --> M["MCP stdio adapter"]
  B["Other agents"] --> N["Separate adapters / sessions"]
  M --> R
  N --> R
  R --> G["Profile admission and grant custody"]
  R --> O["Application operation services"]
  O --> P["Canonical encrypted profile records"]
  O --> T["Pinned published tax authority"]
```

The runtime is application hosting and local resource management, not a second supervisor. Domain executors retain effect policy and authoritative commit receipts. The operation supervisor retains lifecycle, owner leases, reconciliation and terminal settlement. Authentication access leases and operation ownership leases are different authorities; neither can substitute for the other.

No MCP tool exposes arbitrary shell execution, SQL, raw secure references, DEKs or unregistered executor calls. Recovery-action identity remains with the existing action catalogue; operation-definition identity remains with the operation registry.

### Runtime ownership and connection

One runtime instance owns each OS user and canonical Cadrumo storage root. OS login-session provenance is distinct from application-session identity; multiple login contexts may belong to the same runtime owner. Multiple profiles may be served, with independent bindings and no implicit cross-profile authority, but at most one of them has a live human sign-in at a time. Any other profile is served only to an API key the person issued for it. (Amended 2026-10-12 under `2026-10-12-mcp-parity-agent-inside-the-signed-in-profile-adr`; before that several profiles could be signed in at once.) Separate OS users run separate instances and credential stores.

An MCP host starts a small local stdio adapter. The adapter and CLI/TUI connect to the same owner-controlled runtime through the verified local endpoint. Runtime launch policy belongs to the per-user runtime manager in `2026-10-04-runtime-manager-architecture-adr`. The runtime starts without profiles unlocked. The API-key ADR governs subsequent credential proof and storage access.

Local IPC uses private named pipes on Windows and local-domain sockets on macOS/Linux. Endpoint ACLs, owner verification, peer authentication and endpoint-substitution protection must be proven. Runtime identity and application credentials are both checked; a PID file, process name or listening endpoint is insufficient.

Startup races converge on one owner using an OS-held ownership primitive. Readiness requires an authenticated handshake and compatible current runtime/contract versions. An adapter must not attach to a stale or impersonated endpoint, steal a live lock, or kill a process by name to repair startup. Unknown state returns a typed refusal and non-secret recovery action.

No TCP listener is required. Local stdio does not acquire OAuth semantics from the MCP session ID. A future remote service would need a separate transport and custody decision.

### Local transport and platform contract

Use an OS-protected local byte protocol, not a remote HTTP server or a custom cryptographic handshake. The runtime is authenticated as the current OS owner behind an owner-controlled installed launch and endpoint; application password/API proof separately establishes profile authority. There is no claim of process isolation from arbitrary hostile code under that same OS account.

Windows pipes require an explicit owner-only DACL, local-only rejection of network clients, narrowly selected pipe rights and first-instance ownership. Verify both peer process handles/tokens rather than trusting a reported PID. POSIX sockets reside in an owner-only runtime directory and validate peer credentials with the supported native API; refuse symlinks, foreign owners and ambiguous stale endpoint state. A boot identifier and bounded protocol-version handshake bind subsequent sessions to this runtime instance but are not authentication secrets.

Frames are length-bounded, strict and versioned. Reject unknown fields/types, duplicate JSON keys, oversized frames and unsupported versions before dispatch. Use explicit byte transport, never pickle/object deserialization. Authentication and one-shot secret frames have separate non-recording handling; they cannot be copied into requests, logs, errors or protocol tracing. OS peer validation completes before any password or API secret is transmitted. The local owner boundary permits password login when the optional OS secret store is unavailable; adding a permanent runtime key as a password-login prerequisite is prohibited.

The runtime binds its canonical storage root and current installed cohort, restricts inherited environment and handles, and retains the established worker-containment requirement. Installation and launch policy on each platform belong to `2026-10-04-runtime-manager-architecture-adr`. No runtime-owned OS registration or service administration is part of this contract.

### Human, agent and swarm contexts

The human hot profile belongs to its frontend session. Every operation captures its exact target before execution. Switching a human context never retargets a running agent or background operation.

One agent and a swarm use the same session contract. Multiple connections can share a profile while retaining separate session identities. An LLM host chooses its own worker topology; Cadrumo does not require a vendor, model or agent framework. Distinct authorization principals must have distinguishable credentials or authenticated child-session delegation, not merely names in tool arguments.

Profile execution is isolated. A worker never changes process-global active-profile state while serving another request. While current storage requires process-local custody, workers are profile-bound for their lifetime; a future context-based implementation must prove equivalent isolation before replacing that boundary. Keys stay inside trusted runtime/worker custody.

Concurrent reads use the underlying store's supported semantics. Writes compose existing transactions, conflict scopes, expected revisions and provider-acquisition locks. Human operations participate in the same coordination. Stale writers get explicit conflicts, and retries use canonical operation/idempotency identity.

### Process containment and custody lifetime

Profile-session and admitted-work inspection remain application capabilities. Runtime health monitoring, start/stop/status administration endpoints and CLI/TUI controls, background-mode configuration, service installation and restart supervision are excluded from the runtime transport and from CLI/TUI. The exception is the supervisor contract carried by the launching process's standard streams, OS stop signals and the non-private boot record, defined in `2026-10-04-runtime-manager-architecture-supervisor-contract-adr`. Restart supervision and login registration belong to the per-user manager in `2026-10-04-runtime-manager-architecture-adr`. Connection handshake and typed connection failures establish whether a caller can safely use the runtime; they do not create a health-management surface.

Unattended authorization remains an explicit profile-access grant decision. A running process never establishes that authority. Profile-wide lock/pause and revocation remain security actions governed by the access ADR.

The adapter ends when its MCP client disconnects and releases only its own leases. It must not stop a shared runtime. Admitted work is independent of any one conversation while the runtime runs.

The runtime owns worker, browser, KDF and other child resources through the existing operation resource scopes. Windows uses owned Job Objects with controlled inheritance, kill-on-close and explicit breakaway policy. POSIX uses owned process groups together with supervisor/watchdog containment that handles runtime death; a process group alone is not a parent-death guarantee. Do not rely on a taskkill or immediate-child fallback as proof of descendant containment. Refuse operation classes when their required containment cannot be established. Containment acceptance covers launch/registration races, independent descendant groups, guardian failure, inheritance and actual browsers. Interim refusal does not complete Windows, macOS or Linux platform acceptance; all three remain required.

Last eligible OS logout fences private admission and effects, causes bounded shutdown and releases custody without permanently revoking independent grants or imposing profile-global suspension. Suspend/shutdown preparation is bounded best effort, backed by crash-safe persistence and reconciliation. Shutdown stops admission, requests declared settlement, waits to a bound, records unresolved ownership/effects, terminates and reaps owned descendants, closes storage/authority leases and releases key material best-effort. Revalidate authority before resumed private output or effects, and reconcile possibly committed work before retrying; timeout or process loss never implies rollback. A thread timeout cannot claim execution stopped. SIGKILL/process loss may skip cleanup, so restart recovery cannot depend on graceful callbacks.

Profile worker loss suspends rather than retires. A worker that is positively lost (contained, exited or with a closed channel) suspends every lease of its profile for 120 s from the moment the loss is established. A worker that merely cannot be observed in time is not lost and keeps its leases. A suspended lease grants nothing: no admission, private projection, review response or effect. Its requests are refused with the typed refusal `CUSTODY_RECOVERING`, carrying the remaining window. Frontends present it as reconnecting and the CLI as retryable. A request the worker was already serving when the loss is established is answered the same way, except that a request carrying a change also reports its effect as `UNKNOWN`, naming the operation when the request named one: the change may have committed, so no client presents that refusal as retryable. The DEK stays only in a worker, so custody returns only through a fresh proof:

- A human lease rebinds when the same native connection that held it (boot, peer process, frontend and connection id) presents the profile password or the stored receipt proof, valid for the current sign-in generation and originating OS login. The lease keeps its session id and original deadlines and is not renewed. A receipt is minted only under the post-publication mint rule. The same proof on any other connection is an ordinary sign-in under a new id.
- Attended children present no proof. When their parent rebinds, each child whose own native connection is still open is re-admitted under its existing id, bounded by the parent's scope and remaining expiry. A child whose connection closed retires, and children of a parent that does not rebind retire with it.
- An API-key lease rebinds only when its client presents the API key again on the same native connection within the window. The grant's validity and scope are rechecked at that point; a system screen lock has no bearing on it. The runtime keeps no copy of the key.
- The desktop presents its stored receipt proof automatically, once per loss, when it observes its own human lease suspended. If the receipt is refused, it asks for the password for the rest of the window. The agent service and MCP children never present the receipt; they wait for their parent.

At the end of the window, every lease not rebound retires as `CUSTODY_UNAVAILABLE`. A lease whose own deadline passes during the window retires at that deadline. A second loss of the profile's worker within 10 minutes of a previous loss retires every lease of the profile immediately and opens no window. Sign-out, originating OS logout, revocation and sign-in generation advance apply immediately during a suspension, and nothing rebinds the leases they retire. Rebinding never resumes work that was in flight at the loss; that work stays `UNKNOWN` until reconciled.

Runtime loss invalidates live access leases; a replacement preserves supported durable state and refuses unknown private formats. Current-only schema changes follow the existing no-legacy regime, including zero affected nonterminal operations before breaking operation-contract cutover. They do not silently translate unknown grants or jobs. Bounded resource usage and redacted diagnostics remain runtime obligations. Upgrade orchestration and restart policy belong to the per-user manager in `2026-10-04-runtime-manager-architecture-adr`.

### Durable work and authorization

Long-lived tax work is persisted intent and progress, not one immortal process or session. Compose existing workflow/checkpoint authorities and the operation supervisor; do not introduce a parallel job journal or generic financial-data cache.

The generic operation journal retains only its permitted credential-free lifecycle facts. Confidential operands/results and tax values remain under their established canonical encrypted domain custody. Durable intent refers to exact profile, approved scope, authority generation, input revisions and domain records without copying secrets or financial values into generic checkpoints. Existing transient-financial-operand rules remain intact.

Only definitions proven resumable may resume. A recorded operation may instead reconcile and require a fresh invocation. Waiting for a future period or user input releases access and resources. An authorized agent or an existing configured scheduler can later request continuation; this feature does not invent a tax calendar scheduler.

Admission is rechecked at each queued start, resumed stage, private projection/read and mutation boundary. Revocation semantics come from the access ADR. Observation cannot reconstruct an apply/reject response bearer. Reconnected agents may resume ordinary scoped work; a lost transaction-specific human approval is not recreated from a root API key.

Timeout after a possible effect returns an operation identity and unresolved state for reconciliation. It does not authorize blind replay. The application supervisor and domain receipt determine committed, partial, none or unknown effect. Cancellation, disconnect, shutdown and grant expiry cannot retroactively erase an effect.

### Published authority and AEAT

Tax queries use the canonical published-authority reader. An operation pins the publication generation and relevant modelo/revision/period coordinates; decoding and calculation within it use the same context. Results preserve that provenance. Search excerpts point to evidence, while typed published authority supplies operational facts.

Later workflow stages using a new generation must detect and revalidate stale inputs/results explicitly. No operation silently mixes generations or rewrites historical calculation provenance. Missing or invalid configured authority fails closed, without compiling mutable source or silently substituting another publication.

Capability responses retain distinctions among unsupported, missing, advisory, deferred and complete. Published-authority validity does not make an unvalidated backend or calculation filing-grade.

Local API keys never leave Cadrumo for AEAT. Provider sessions and represented-taxpayer checks remain independently validated. Expired certificates, interactive Cl@ve or other remote requirements produce a needs-user state. A local grant promises neither perpetual provider login nor authority to sign/submit a filing.

### MCP discovery, output and replacement

Use a small stable orientation/status and authorization-request surface, published-authority queries, and operation discovery/execute over the existing catalogues. Optional domain-tool projections may improve discovery but enforce the same registered contracts. Persona selection and tool advertisement cannot change permission.

Every tool path, execute-style call, private resource and operation-result read passes the same admission and disclosure checks. MCP never reconstructs application verdicts from localized CLI text. It reports the existing typed envelope semantics with stable codes and operation references.

Local read permission and consent to send a projection to an agent host are separate. Enrollment names the destination and allowed categories. Source evidence bytes and raw secure payloads do not enter MCP results, as they enter no frontend's ordinary output. Passwords, keys and other secrets do not enter MCP at all, as text or by reference, and an operation that requires one is not served there. An enrolled key reaches the MCP server only through the person's launch configuration, by reference. (Amended 2026-10-12 under `2026-10-12-mcp-parity-agent-inside-the-signed-in-profile-adr`. Earlier that day, under `2026-10-11-mcp-parity-full-parity-adr`, a password or key could enter MCP as a typed secret argument carried to the runtime's protected frame, or named by reference; before that passwords and keys did not enter MCP at all.) Only registered authorized output projections may cross that boundary, and a projection a session may read on the CLI it may read on MCP. Human screen visibility does not authorize off-host transfer.

Delete the displaced identity-flag admission, password-file bootstrap, retained-password forwarding, CLI-wrapper execution path and unsafe timeout/process assumptions as the replacement is integrated. Remove their command/configuration options, tests and generated documentation through owning generators. Do not retain a compatibility mode. Actual code census determines deletions; names such as inprocess are not evidence of behavior.

### Acceptance boundary

The implementation plan must prove CLI/TUI/MCP flows against a running runtime using synthetic encrypted profiles: independent sessions, A/B isolation during hot-profile switches, autonomous reconnect after human timeout, revocation before commit/output, recovery after process loss and child containment on Windows/macOS/Linux. Runtime management and provisioning are excluded from this feature's acceptance boundary.

Use the existing real operation, storage and authority boundaries. Prove idempotent retries, honest uncertain effects and pinned publication changes; keep unsupported executor/provider/filing capability refusals. Passing a mocked host or one OS does not establish the deployment matrix.

### Authenticated local workbench projections

The shared-runtime decision replaces the in-process topology assumption in 2026-09-04-tui-architecture-authenticated-tui-visibility-adr. An exact-profile session may receive a registered owner-workbench projection through the verified local transport. Custody remains in the profile worker. The frontend receives display and navigation data without a DEK, direct repository access or execution authority derived from those values. Any session whose scope holds the operation and its disclosures receives it, an enrolled key's and an agent's included. (Amended 2026-12-17; before that only a password-authenticated human session could.) (Amended 2026-10-12 under `2026-10-11-mcp-parity-full-parity-adr`; before that MCP and other off-host destinations could not request it.)

The projection has an explicit current strict schema and is retained only through canonical encrypted result custody. Its contract may carry the reviewed domain identities needed for profile binding, work-unit/revision/filing/lifecycle joins and truthful amendment display, plus catalogue-declared recovery actions. These are data and addresses, never admission or response capabilities. Existing exclusions in other canonical serializers remain unchanged. Every included excluded field must be individually declared and tested; new excluded fields fail projection conformance until separately reviewed. Credentials, raw secure references, source evidence bytes and response bearers remain absent.

Memory-only search documents and identity bases are not persisted or transported. The frontend rebuilds its search snapshot through the canonical assembler using only the admitted projection; process-local search IDs need not survive that rebuild. Original-session authority, exact profile, result schema and disclosure are rechecked at private result release, including every page. Session loss clears retained private presentation. This amendment is accepted under the operator's authorization to implement shared runtime custody and complete CLI/TUI parity; the grounding and unvalidated implementation status remain in the feature Reference and Audit.

## Rationale

A local owner lets all entrypoints enforce the same live profile and grant state while independent stdio adapters retain conventional host lifetimes. Reusing application supervision avoids a competing lifecycle engine. Durable intent and renewed admission fit tax work spanning years without keeping credentials, processes or agents permanently active.

## Consequences

This is a replacement MCP and an application/runtime integration, with authenticated IPC, isolated custody, concurrency and recovery costs. CLI/TUI execution must participate in that authority. Runtime management will be designed with application bundling, building and provisioning.

Scope amendment accepted 2026-10-03 under the operator's explicit instruction to remove runtime management while preserving the runtime. The earlier service-installation and health-management approach was incorrect and is withdrawn. Remove its implementation, controls, tests and documentation; do not retain unreachable management branches. The runtime's transport, authentication, custody, safe shutdown and worker-containment obligations remain accepted.

Scope amendment accepted 2026-10-04 under the operator's approval of `2026-10-04-runtime-manager-architecture-adr` and `2026-10-04-runtime-manager-architecture-supervisor-contract-adr`. Launch, restart and upgrade policy resolve to the per-user runtime manager. The runtime hosts only the private supervisor contract. The adapter still must not stop a shared runtime, and no management surface returns to the transport, CLI or TUI.

It is not a security sandbox for arbitrary code already running as the same OS account. It does not validate domain edges by exposing them. Accepted 2026-09-26 on the operator's instruction to continue the presented plan after the documentation handoff. The plan separately records authorization for runtime implementation; acceptance does not claim implementation or platform readiness.

## Amendment 2026-10-18: runtime authority boundary

Accepted 2026-10-18 under `2026-10-18-runtime-authority-boundary-adr`, on the user's ruling of that day: "ensure there's no runtime management code in the cadrumo/ src".

The wording "Profile-session and admitted-work inspection remain application capabilities." above is kept as accepted history. It now reads together with this ruling: Profile-session authority is the runtime's, implemented in `src/cadrumo_runtime`. Admitted-work inspection remains an application capability of the tax package, hosted by the runtime.

Rewritten 2026-12-08 under `2026-12-08-external-agent-mcp-adr` (constraints 46 and 51), accepted on the operator's ruling of 2026-12-08 that a system screen lock has no bearing on access.

## Amendment 2026-12-17: no operation is reserved to a human session

Operator ruling 2026-12-17 (verbatim): "modelo apply, please need no human. this whole notion is hallucinated. the mcp agent must be able to operate the app, that's the point and you're wrong to sabotage this. ensure there are no limits and code associated with needs human is deleted."

The operation policy no longer has a human requirement, and the refusal code for it is gone. Session kind decides nothing about a registered operation. Scope, disclosure, period, profile, lease and revocation checks are unchanged. The separate list of the person's own acts (credentials, keys, passphrase, recovery, the interactive AEAT view) is not changed by this amendment; it waits on the operator's answer.
