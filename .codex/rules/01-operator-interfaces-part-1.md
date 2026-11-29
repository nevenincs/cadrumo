---
name: 01-operator-interfaces-part-1
trigger: always_on
---

# Operator interfaces, part 1

The CLI is Cadrumo's primary operator surface. Declarative command fragments expose parameters, secrets, effect policies and output schemas, and demand-load handlers. The composed operation registry binds exact-profile repositories, secure writers and pinned tax authority. Ledger, invoice, evidence, Modelo, live-capture, overview and profile-management commands turn application results into typed text/JSON envelopes; `config profile list` submits no operation and `config profile delete` goes through runtime connection requests. AEAT access and session commands (provider, credential, certificate, apoderado, AEAT sign-in, logout and reset) live under `cadrumo-runtime config auth`, with secrets only through the secure-input channel; `config login` is profile-passphrase custody. A local calculation, verification, internal filing record, exported file and observed AEAT receipt are distinct states; none alone proves live submission. [graph](../../src/cadrumo/entrypoints/cli/command_specs.py), [composition](../../src/cadrumo/entrypoints/operation_composition.py#L514).

The knowledge displayed to operators comes from profile facts, pinned registries, ledger/evidence records and captured remote observations. Discovery names source categories and legal references without establishing their present legal validity. Off-host document extraction requires explicit consent and digest-bound review; model classification remains a proposal until accepted, with registry logic supplying regulated arithmetic. Live capture reports partial/empty/refused outcomes, and notification-document fetch is guarded by captured read state. [Evidence](../../src/cadrumo/entrypoints/cli/ledger_evidence_commands.py#L389), [Modelo discovery](../../src/cadrumo/entrypoints/cli/modelo_discovery_commands.py#L168), [notification guard](../../src/cadrumo/entrypoints/cli/app_live_notifications_commands.py#L366).

The strongest visible controls are exact-profile preflight, secret channels, request/result correlation, typed envelopes, explicit confirmation and local-versus-official provenance. A confirmed `bucket_id != bucket_id` predicate makes the locked-other-profile calendar collection empty. The IVA capture count validator permits a positive failure count with an empty list. Lower-level IVA composition and consent metadata reads have local profile-scope gaps whose reachability depends on worker and repository paths. [Calendar](../../src/cadrumo/entrypoints/overview_read_composition.py#L447).

These scoped interface findings do not establish that a calendar omission changes filing state or that a consent read grants permission for an off-host dispatch.

## Command and documentation invariants

Keep the root families `config` and `app`, stable untranslated protocol tokens, and one canonical spelling per command. Subjects remain positional where the hierarchy establishes them; options express modifiers. Parse and normalize at the boundary, then call the shared application service. Keep notices and diagnostics out of structured result channels. Test live registration, refusal, output shape and promised idempotency.

Generate help and CLI/API references from their owning sources rather than hand-maintaining inventories. Documentation uses Cadrumo and canonical domain terms, states prerequisites and observable outcomes, and keeps examples free of private data and machine-specific paths. Distinguish installed source, validated candidate, published authority and runtime adoption in completion claims.
