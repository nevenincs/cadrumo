---
tags:
  - "#adr"
  - "#registry-authority-artifact-boundary"
date: '2026-09-14'
related:
  - "[[2026-09-14-registry-authority-artifact-boundary-indexed-storage-research]]"
  - "[[2026-09-14-registry-authority-artifact-boundary-indexed-storage-source-enrollment-reference]]"
  - "[[2026-09-14-registry-authority-artifact-boundary-indexed-storage-readiness-audit]]"
  - "[[2026-09-10-registry-authority-artifact-boundary-adr]]"
  - "[[2026-09-09-facts-registry-governed-fact-catalogue-adr]]"
  - "[[2026-08-04-profile-derived-selectors-adr]]"
  - "[[2026-08-08-profile-requirement-grounding-adr]]"
  - '[[2026-10-24-registry-authority-artifact-boundary-snapshot-publication-proof-adr]]'
  - '[[2026-12-12-local-read-latency-adr]]'
supersedes:
  - '2026-09-10-registry-authority-artifact-boundary-adr'
modified: '2026-12-12'
body_schema: 'body-v2'
body_hash: 'sha256:df2de5ba3fe69fd74efa1ccf79fac043a45f74c6098d2fe6715af44d79c35a87'
---
# `registry-authority-artifact-boundary` adr: indexed authority and complete source enrollment | (**status:** `accepted`)

## Problem Statement

Make the compiled authority a complete, selectively loaded backend for model definitions, governed facts, profile-schema declarations and evidence. The related indexed-storage research and source-enrollment reference establish the source gap and eager-access constraints. This decision replaces the previous physical-format retention decision while preserving one validated authority generation and all applicable legal/domain semantics. The operator delegated the workflow through the implementation-plan boundary on 2026-09-14; implementation is not authorised by completion of this document workflow.

## Considerations

- Source completeness includes the profile-facts schema; governed facts and taxpayer values are different concepts. Grounding: the indexed-storage source-enrollment reference.
- Selective loading requires typed API changes, explicit dependencies and generation ownership. Grounding: the indexed-storage research.
- The current authority package already owns publication-format I/O and composition. A storage adapter migration would add unrelated dependency-injection work. Grounding: the source-enrollment reference.
- Lazy hydration changes the timing of semantic refusal for an unused payload whose unsigned digests were deliberately recomputed. Grounding: the readiness audit.
- Existing profile requiredness, derived-path ownership and secure-record policies remain binding. Related profile ADRs retain those decisions.

## Considered options

- Retain optimised monolithic JSON: operationally established, but retains full typed reconstruction. Rejected as the target backend.
- Replace only the codec with a monolithic binary format: may reduce decoding cost but preserves the access-model problem. Rejected.
- Use indexed SQLite with independently decoded typed components: selected for selective access, inspectability and the existing standard-library dependency surface.
- Use a custom directly addressable binary format: retained as a future alternative only if the measured SQLite implementation fails cutover targets; not implemented in parallel.
- Keep profile-schema TOML as a separate runtime input: rejected because candidate validation, runtime and generation identity can disagree.
- Flatten profile declarations and taxpayer values into governed facts: rejected because they have different semantics, ownership and persistence requirements.
- Add raw-source or previous-format fallback: rejected. Missing or invalid published authority fails closed.

## Constraints

Only complete canonical generations may be published. No retained-component or facts-only publication is introduced. All authoring inputs are explicit and captured together; candidate compilation never consults the currently published authority or an ambient profile schema. Source, compiler/schema, component dependency, logical generation and physical payload identities remain distinct. Identifier constructors remain syntax-only, with membership and scope authority-backed.

The authority contains public declarations and their public source evidence only. Taxpayer records, private evidence and credentials remain behind encrypted persistence. Profile schema ID/version and existing record-version refusal remain explicit; this storage change neither upgrades records silently nor changes requiredness, derived-field ownership, legal rules, export layouts or authority-grade policy.

Runtime selection continues through the canonical temporal and governed-fact resolvers. SQL may narrow candidates and retrieve records; it must not duplicate applicability, precedence, grade admission or fallback rules. Filing requires the actual draft/request coordinate or a valid pinned capture. Latest revision inspection is explicitly non-filing.

The package must ship one referenced database and a small control descriptor, with no JSON runtime twin, authoring TOML, compiler cache or required WAL/SHM sidecar. Normal filesystem wheel and sdist-rebuilt-wheel installs are supported initially. Zip-import support is not claimed by this decision.

## Implementation

### Complete source enrollment

Introduce an explicit typed compiler source set containing the AEAT registry root, profile schema path and source-evidence root. The development entrypoint may resolve bundled defaults once; custom candidates supply their profile schema explicitly. One enrollment mechanism owns input census, parsing, validation, fingerprints, compiler/cache receipts and component dependencies. Capture the profile schema bytes and parse that capture once, then inject its typed value into model contract validation. Remove the validator's ambient fallback.

Keep `ProfileSchemaDefinition` in its canonical user-profile domain module. Compile its complete public declaration as a separate immutable component, including version, fields, sections, sensitivity classifications, selectors and derived-path metadata. Validate the entire TOML envelope and declared legal/reference relationships without assigning new legal meaning. Preserve existing governed-fact families and implement the related facts ADR's recursive subtree and exhaustive-enrollment contract.

### Storage and typed access

Keep publication-format implementation in the established registry authority package. `authority_store.py` defines the typed read contract and SQLite generation reader; SQL and row representations remain private there. `authority_artifact.py` owns versioned manifest/identity and canonical component encoding, with its JSON runtime frame retired at cutover. `ValidatedRegistryAuthority` owns semantic query coordination over the store. This is a domain publication format, not a new taxpayer persistence backend or application registration facade.

Persist a manifest, model/revision directory, typed component descriptors, dependency edges, governed facts, profile schema, runtime catalogue families and evidence. Index point identities and revision selection metadata. Begin with one resolved revision payload, one fact with its resolved variants, one runtime catalogue family and one complete profile schema per component; keep substantial export layouts and evidence separately addressable. Revision metadata contains every field the canonical selector needs. Extract shared selection logic so metadata selection and full compiler validation use the same rules; never synthesize partially populated `ModeloRevision` objects.

Use the existing canonical tagged encoding for individual structured payloads and raw bytes for binary evidence. Preserve exact decimals, dates, enums, absence, ordering and provenance. Component hashes describe canonical logical payloads; SQLite file bytes have a separate digest. Encoding defaults are valid only under the declared codec/schema version. Do not ship arbitrary Python objects, executable payloads, generic untyped fact dictionaries or whole-file compression.

Expose typed metadata lookup, revision-by-context/identity, fact resolution, profile-schema retrieval, runtime catalogue access and evidence lookup. Remove public eager whole-corpus fields and update their consumers in one coordinated cutover. Provide explicit deterministic iterators for bulk diagnostics. Retire the raw runtime profile loader and its duplicate cache; its TOML parser moves to development. Canonical create/decode functions in the profile values module require a typed profile-schema validation context. Creation stamps the supplied schema ID/version; decoding requires stored identity and refuses mismatches. Pydantic validators require that context and perform no I/O; direct construction without context refuses. Record and snapshot factories, repositories and secure deserializers pass the operation-pinned schema explicitly. No ambient fallback or hidden authority lookup remains.

### Layers, dependencies and caching

Admission loads the descriptor and small manifest/directory. Context selection chooses component IDs. Component loaders retrieve the selected revision and dependencies; projections reuse those immutable components; evidence loads only on request. Compilation declares conservative complete validation dependencies, including fact-backed vocabulary and tax-ID bootstrap. Dependency reads remain within one generation scope. Unknown dependencies, cycles or undeclared recursive loads fail explicitly; a trace of one query is not proof of complete dependency enrollment.

Cache keys include logical generation, reader incarnation and full typed query coordinates as appropriate. Same-key concurrent misses share one load; different component loads do not hold a global decode lock. Cache only successful immutable results. Release waiters on failures and refuse cycles promptly. A shared retained-weight budget covers component and projection caches, with accounting that avoids double-charging shared objects; report estimates separately from measured process memory. Oversized components may be returned without retention. Eviction does not invalidate caller-held immutable values. Directory size, active leases and external references are measured separately, so cache budgets are not advertised as a total RSS cap.

Preserve process-incarnation capture semantics in addition to generation identity. A top-level operation pins one reader before profile/fact/model work. Descriptor changes affect subsequent operations; in-flight operations finish on their pinned generation. Existing stale-draft/capture checks remain mandatory before durable filing output.

### Admission and publication

Use a small `authority.current.json` descriptor naming an exact `authority-<physical-sha256>.sqlite3` file, its size, format and logical generation identity. The descriptor carries no registry records. Confine resolution to the authority resource directory, reject unsupported/malformed or dangling references, and never discover a replacement by filename ordering. The database carries its logical manifest, not its own physical file hash.

The publisher holds exclusive publication ownership, validates the complete captured corpus, builds a new database, runs structural and foreign-key checks, then uses a clean reader to traverse and strictly validate every encoded component and semantic relationship. Close/flush the database, compute its physical digest, install it under a new content-addressed path, recheck exact input receipts and atomically switch the descriptor. Failed publication preserves the previous descriptor. Install content-addressed files exclusively. If the target filename already exists, verify its size and complete physical digest and reuse it only when identical; refuse a mismatch without overwriting it. Never replace a file held by readers. Orphan/old-generation cleanup is a separate lease-aware operation; inability to remove an open Windows file must not break cutover.

Runtime opens read-only and, before serving an operation, proves the entire physical file digest against the descriptor and checks the manifest's format and logical generation. A process that proves the digest leaves a per-user admission receipt naming the file's device, file id, size, write time and change time; a later process whose file shows exactly that identity relies on the receipt instead of hashing again, and a rewrite, replacement or restored write time moves the change time and is hashed again. This scans bytes but hydrates no model, fact, profile or evidence payload. Verify file identity around admission and invalidate/refuse changed files; do not cache failures. Use ordinary read-only mode initially, without immutable or memory-mapping shortcuts. Connections have bounded checkout ownership and deterministic closure; a connection is never concurrently used by multiple threads. Resource leases outlive their connections. At every public operation boundary, recheck the descriptor and the referenced database identity, including filesystem change time; bracket uncached component reads with database identity checks and check again before durable filing output. A legitimate descriptor switch permits an existing lease to finish; rewriting or replacing its content-addressed database invalidates that reader and refuses, including cached results. Changed same-size/restored-mtime files and repeated reads after refusal must remain detectable. Require SQLite 3.37 or newer with STRICT metadata tables and a thread-safe build; refuse unsupported libraries explicitly. Use at most four exclusive connection checkouts per reader initially, release each checkout before dependency decoding, and never hold a connection while waiting on another component. Run full integrity, foreign-key and closure checks during publication; runtime admission relies on the physical digest instead of repeating them. The initial shared component/projection cache budget is 64 MiB of accounted retained weight using LRU eviction; adjust only with recorded workload evidence. Retire unleased old readers promptly. Cleanup never removes the current file or a leased generation and safely skips a generation another process still has open.

On first component access, verify its digest and strictly decode it with its declared dependency context before exposing any result. Full-file corruption anywhere is rejected at admission. Deliberately malformed unused component content with all unsigned digests recomputed may be rejected only when that component is accessed; this replaces the old eager semantic-refusal timing explicitly. Publication still refuses it during complete pre-cutover traversal. Digests provide integrity, not authenticated publisher identity. Do not claim that runtime has revalidated the entire typed corpus merely because admission succeeded.

### Engineering acceptance and rollout

The plan establishes paired comparisons using the same captured source generation and at least ten fresh Python processes per backend on the same machine. Include full admission hashing and first selected operation. Separate import time and total process startup. Initial cutover criteria are median post-import admission plus first operation for each of M100, M200 and M303 independently at most half its paired JSON baseline, incremental authority RSS for each of those workloads independently at most half its baseline, and median cached public context lookup at most 1 ms on the reference workstation. Add fact-only, profile-only, evidence and explicit bulk-enumeration workloads and report their costs. These are engineering acceptance targets, not measured gains or a universal product SLO; a failure blocks cutover rather than silently lowering the target.

Quantitative cache tests prove retained accounting stays within 64 MiB after concurrent fills, shared references are charged once, oversized values are not retained, failures release waiters, and eviction preserves caller-held immutable values. Publisher negatives include an unknown profile root table and unknown legal reference, each preserving the previous descriptor.

Correctness gates additionally prove zero domain payload hydration on open; hydration only within the selected request's declared component dependency closure, instrumenting every fact, runtime catalogue, profile, legal/source, layout, evidence and model component; exact semantic parity; schema-only source/cache invalidation; custom-candidate isolation; cycle/concurrency refusal; generation-safe profile record validation; historical filing-context correctness; and real Windows held-reader publication. Installed CLI/MCP and profile/model/evidence paths must work without authoring files and refuse missing/corrupt authority before durable output.

Capture the JSON baseline and its exact public source bundle before retiring its runtime code. Keep the paired benchmark implementation or reproducible isolated baseline runner development-only, so later cutover checks do not depend on a deleted runtime API. Compare equal source semantics, not equal compiler-generation digests across different implementations.

Build the new writer/reader and parity tools as an unshipped development candidate first. The old shipped backend remains until the coordinated consumer/package cutover passes acceptance. Comparison tools may read historical JSON only in development. No compatibility loader or permanent dual authority remains after cutover.

## Rationale

The selected design moves invariant work to compilation while making runtime cost proportional to requested components. The source-enrollment reference establishes why profile schema must enter the same generation before the format changes. SQLite supplies indexed access without requiring a new domain object system; keeping typed records and canonical resolvers limits semantic risk. Explicit validation timing and generation leases make laziness reviewable rather than an implicit weakening of the current boundary. The indexed-storage research owns the comparative evidence.

## Consequences

Cold access and memory are expected to improve, but must pass the comparative gates. Compilation remains full and may become more expensive because it proves the encoded database independently. A small descriptor accompanies the single data file. Runtime now owns connection/resource leases and bounded caches, and callers must use explicit queries rather than eager graph traversal. Profile schema becomes generation-consistent while taxpayer persistence semantics stay separate. The current JSON backend remains the actual shipped implementation until the plan is executed and accepted.

## Amendment 2026-09-23: persisted build identity

Accepted 2026-09-23 under the operator's standing pre-approval of routine work, relayed by the tui-modelo coordinator, which assigned the gap to the calendar lane that found it.

The Constraints section keeps source, compiler/schema, component-dependency and logical-generation identities distinct, but the published database persisted only the logical generation: the publisher builds the three-part `AuthorityBuildIdentity` (`dev/registry/pipeline/authority_publication.py:217`) and the manifest stored `format, logical_generation` only (`dev/registry/compiler/authority_database.py:62`). A generation reported stale against the live receipt could therefore not say which input drifted, and `authority_database_currency` returned no recorded build identity in either branch.

Decision: the manifest persists the source-identity, compiler-identity and component-dependency digests beside the logical generation. The database format advances from `cadrumo-authority-sqlite-v1` to `cadrumo-authority-sqlite-v2`. Admission verifies that the three persisted digests recompute the recorded logical generation and refuses a mismatch; runtime accepts only the current format and never infers missing digests. The development currency check reports the recorded build identity and names each drifted component (source, compiler, dependency). A database of an older format is reported as unreadable by runtime and, to the currency check, as a generation whose build identity is explicitly unknown; it is never coerced, and the remedy is republication through the global publication queue.

## Amendment 2026-09-23: observed compiler closure and descriptor versioning

Accepted 2026-09-23 under the operator's standing pre-approval of routine work, relayed by the tui-modelo coordinator after the first republish that recorded build receipts.

Compiler identity. `authority_compiler_identity` hashed every non-test module under `core/`, `domain/` and `application/`, about 1,460 files, although a complete validation loads 303 product modules: 131 in `core`, 168 in `domain` and 4 in `application`. Any application edit therefore reported compiler drift, and the currency gate stayed stale in a shared worktree. Nothing recorded the broad scope as a decision. Decision: the publisher records the observed closure (every product and registry-tooling source file loaded by the complete compile, with its content digest) in the published database, and the compiler identity is the digest of that closure together with the interpreter and dependency manifests. The currency check re-hashes exactly the recorded closure. A new import can enter the closure only through an edit to a file already in it, and a deleted file is caught as missing, so narrowing cannot produce a false current; edits outside the closure no longer produce false staleness. This changes the published schema, so the database format advances to `cadrumo-authority-sqlite-v3`, under the same refusal and republication rule as v2.

Descriptor versioning. `cadrumo-authority-descriptor-v1` versions the descriptor document's own members (database name, size, digest and logical generation), which neither v2 nor v3 changes. The store format is carried by the database manifest and checked at admission; a runtime that meets a newer store format refuses it. The descriptor format advances only when its own members change.

Launcher independence. A closure read from the publishing process also records whatever its launcher had already imported, so the build hook and the `publish-authority` command recorded different closures, and different logical generations, for identical source. Decision: every publication compiles in one canonical child interpreter (`dev/registry/pipeline/compile_authority_candidate.py`), started from `sys.executable` with the launcher's Python environment variables removed. The child observes its own closure and stages the database; the parent admits it and swaps the descriptor under the publication lock. The closure's environment records the interpreter and the dependency versions the child actually ran with. A build environment whose dependency versions differ from the lock therefore produces a different generation by design: it is a different compiler.

Directory filing schedules. Deadline-window projection hydrated each window-owning revision only to read its filing schedules. Decision: the v3 modelo directory carries each revision's filing schedules beside its deadline windows as a required member, so the projection reads directory metadata alone. A directory without them is refused at decode, never defaulted to an empty schedule set.

## Amendment 2026-09-30: legal identity only

Accepted 2026-09-30 by the operator, who directed that the authority carry no coupling to the software or the development environment that builds it: the authority is the law, not the software version running on the machine.

The 2026-09-23 amendments made the logical generation a digest of the legal inputs together with the observed compiler closure, the interpreter version, the `pyproject.toml` and `uv.lock` digests and the pydantic versions, and persisted all of them in the runtime database. The law an authority encodes could stay unchanged while its identity changed: merging a dependency update for a library the compiler never imports made every local authority stale and refused every docs sequence run. The published runtime artifact also carried development-tool paths and development-environment receipts.

Decision: the authority's identity is the identity of its legal inputs alone, the content-addressed source identity over the registry sources, the source evidence and the profile schema, and the logical generation is that digest. The database records no compiler source closure, interpreter, dependency manifest or library version, and no compiler or component-dependency receipt; the `compiler_sources` and `compiler_environment` tables and those manifest columns leave the schema, and the store format advances to `cadrumo-authority-sqlite-v4` under the same refusal and republication rule as v2 and v3. Currency compares the recorded generation with the live source identity, so only a change to the law's sources makes a generation stale.

A compiler or dependency change that alters the compiled content is a code change. Its tests and the complete publication validation prove it, and it reaches an authority when that authority is republished; a clean checkout, as every release build uses, always compiles. The physical database stays content-addressed by its own bytes, so republishing unchanged sources with a changed compiler installs a new file and switches the descriptor under the same generation. A consumer that depends on the exact compiled content rather than on the law, such as a verdict cache over rendered output, keys on the descriptor's physical digest. Development compile caches keep keying on the compiler source tree; they are development tooling and never enter an artifact.

This replaces the persisted compiler and component-dependency receipts of the first 2026-09-23 amendment and the compiler-identity decision of the second. Publication still compiles in the canonical child interpreter, which keeps the compile isolated from its launcher, but nothing about that interpreter is recorded.

Amended 2026-10-22 under the operator's instruction to fix the root causes of a 40-50 s desktop start (`2026-10-22-startup-performance-request-path-audit`, finding authority-full-hash-per-process): every process hashed the whole 118 MB database before its first read, and a desktop sign-in starts several. The digest is now proved once per file object and recorded in a per-user receipt under the storage root's cache. The admission paragraph also no longer names runtime quick_check, foreign-key and closure scans, which publication performs and admission had already stopped repeating.

## Amendment 2026-10-24: snapshot cross-check proofs

Accepted 2026-10-24 by the operator together with `2026-10-24-registry-authority-artifact-boundary-snapshot-publication-proof-adr`, which owns the decision. This amendment records only its effect on storage and admission.

Publication also proves the registry snapshot cross-checks for the generation's declared selector set. It records the passing cells, the validator closure digest and the fact-date window in the database (amended 2026-11-12: no window). Admission of the physical digest admits those records. Runtime snapshot construction relies on them only inside their recorded contract and otherwise validates in full. This is reliance on a publication proof, not a claim that runtime revalidated the corpus.

The proof tables change the published schema, so the store format advances to `cadrumo-authority-sqlite-v5`. Unlike the v2, v3 and v4 advances, runtime keeps admitting the preceding `cadrumo-authority-sqlite-v4` format. A v4 database carries no proofs, so it is served with full snapshot validation until republication, and no record or digest is inferred for it. Formats older than v4 remain refused. Publication writes only v5. The descriptor format is unchanged.

## Amendment 2026-11-12: dateless proofs and store format v6

Accepted 2026-11-12 by the coordinator, from the proposal `2026-11-12-registry-authority-artifact-boundary-indexed-storage-v6-amendment-adr`, together with the dateless-proof amendment of `2026-10-24-registry-authority-artifact-boundary-snapshot-publication-proof-adr`, which owns the decision. This amendment records only its effect on storage and admission, and replaces the format statements of the 2026-10-24 amendment above.

No snapshot cross-check reads the run date, so publication records no fact-date window: the proof contract table holds the validator digest only. The layout change advances the store format to `cadrumo-authority-sqlite-v6`. Runtime admits v6 and the preceding `cadrumo-authority-sqlite-v5`; a v5 database is read without its proofs, so every request takes full snapshot validation until republication. v4 and older formats are refused with the registered format error, whose words name republication. Publication writes only v6. The descriptor format and the logical generation digest are unchanged; the physical digest changes because the proof tables change.

## Amendment 2026-12-12: published per-generation derived tables and store format v7

Accepted under the operator's 2026-12-12 requirement that every desktop read of local data completes under 0.5 s uncached (`2026-12-12-local-read-latency-adr`); this change implements it. The capture scope has landed (commit `a651c3cffb`); the profile grounding tables are pending in the runtime lane as store format v8.

Some reads asked questions whose answers depend only on the published registry, and re-derived them on every read by hydrating hundreds of components: the AEAT sync status and the profile grounding bindings. Decision: the publication step derives these answers once, through the same runtime reader it uses for the snapshot proofs, and writes them into the database as generated derived tables beside the proofs. Runtime reads them in O(1) by key. Derived tables are public registry facts, never profile data.

- **Capture scope, v7.** The `capture_scope` tables hold the modelos a filed-declaration read can take per supported year, the years a Borrador 100 import can read, and the previous-filing source reads per modelo, year and period. They carry the source-closure digest of the code that derived them, which the physical digest covers. The store format advances to `cadrumo-authority-sqlite-v7`. Runtime admits v7, v6 without a capture scope, and v5 without proofs; a v7 database with scope rows but no scope contract is refused. Publication writes only v7.
- **Currency.** The derivation closure is a product-code input to currency, alongside the legal inputs of the 2026-09-30 amendment: when the recorded closure digest no longer matches the deriving code, the currency check reports `DERIVATIONS_STALE` and republication restores the tables. The logical generation stays the legal-input digest; a derivation change alone does not make a new generation, and a runtime whose deriving code differs from the recorded digest does not rely on the tables.
- **Profile grounding, v8 (pending).** The runtime lane will publish the profile grounding bindings as further derived tables under store format v8, by a further amendment to this record when it lands.
- **Fallback.** A database of an older admitted format, or a table whose digest does not match the running code, is served by in-process derivation memoised per logical generation (never per physical digest), for admitted SQLite readers only, inside a load scope that retains no components so the derivation does not evict other reads' working set. The fallback serves only older authority formats and mismatched code; it is not a second publication path.

Every other ruling of this record stands.
