---
tags:
  - '#adr'
  - '#export-parity'
date: '2026-12-01'
modified: '2026-12-01'
body_schema: 'body-v2'
body_hash: 'sha256:7520ebd7c387bff1bc81ae6820040a8a7175f41f40e9b39411aabbc863353838'
related:
  - "[[2026-09-26-export-parity-calculation-report-adr]]"
  - "[[2026-09-26-export-parity-calculation-summary-pdf-adr]]"
  - "[[2026-09-26-export-parity-calculation-summary-pdf-research]]"
  - "[[2026-06-03-modelo-export-visual-design-adr]]"
---

# `export-parity` adr: `readable calculation report v2` | (**status:** `proposed`)

## Problem Statement

The operator ruled on 2026-12-01 07:31: "Yes, absolutely exports must be verified, both google and file exports. those must be all human readable! no internal ids or anything technical. raise level to critical because unreadable data exports are critical." A data export a person cannot read, or one that carries internal ids or technical tokens, is now a critical defect (tier C).

The calculation report CSV and summary PDF built under `2026-09-26-export-parity-calculation-report-adr` and `2026-09-26-export-parity-calculation-summary-pdf-adr` fail that bar by design, not only by defect. A synthetic 303 3T driver run showed: 21 `#` header lines of internal ids and `software_identity_grade: development_mock`; English technical columns (`casilla_id`, `row_role`, `semantic_role`, `declared_input_kind`, `formula_id`, `realised_kind` with `LITERAL`/`INHERITED`/`COMPUTED`, legal-reference slugs); rows out of casilla order. On the PDF: bases and cuotas (casillas 01-22) only on page 14, after the result; registry shorthand labels; `0` beside `0,00`; export time in UTC; pages 17-18 of 64-hex identifiers; a revision-id prefix in every footer; tipo boxes printed `0` where the official design prints a constant rate (FS-105).

Several accepted sentences require the technical content. This record proposes a v2 report content and the amendments to both accepted records. Accepted text stays in force until this proposal is approved.

## Considerations

- Every PDF already issued must keep verifying (`2026-09-26-export-parity-calculation-summary-pdf-adr`, Problem Statement).
- The statement already names its versions: `cadrumo.calculation-report/1` and `cadrumo.calculation-summary-pdf/1` (`src/cadrumo/application/modelo/calculation_report_certification.py:74`, `:77`). The verifier refuses any other `content_version` (`src/cadrumo/application/modelo/calculation_report_verification.py:311`).
- The verifier re-derives the embedded CSV from the report JSON (`calculation_report_verification.py:802`) and requires the page text to show the report digest, CSV digest and key fingerprint (`calculation_report_verification.py:393`).
- The signed statement, XMP mirror and report JSON attachment already carry every identifier the page trace section repeats (summary PDF ADR, Traceability identifiers).
- Casilla labels come from the registry and are not translated (`src/cadrumo/application/modelo/calculation_report.py:32`); row order is registry section order (`calculation_report.py:363`).
- Each edition carries generated `form_layouts` (`src/cadrumo/_data/registry/aeat/modelos/303/revisions/2026-y-siguientes/form_layouts`), a candidate source for printed order.
- Constant rates are `design_constant` bindings (`src/cadrumo/domain/calculations/registry/binding_provider_registration.py:297`).
- Surfaces render backend facts only; order, labels and formatted values are served, never computed by a frontend (`.claude/rules/14-tax-calculation-domain.md`).

## Considered options

**Compatibility.**

- Change v1 in place: rejected; every issued PDF would fail `csv_not_derived_from_report` and `text_layer_mismatch`.
- Versioned content v2, with the verifier dispatching on the statement's report schema and render profile: chosen.

**CSV.**

- Keep the technical CSV and add a second readable one: rejected; it keeps a tier-C export in the product.
- Readable v2 CSV, still byte-identical between the CSV destination and the PDF supplement: chosen. Trade-off: the CSV is no longer a machine-complete carrier. Software that needs ids reads the report JSON attachment.

**Key trust.**

- (A) One labelled line on the last page with the signing-key fingerprint in a short, grouped, human-checkable form: recommended. Trade-off: one technical token stays on the page. It needs the operator's explicit yes, because it is an exception to the ruling.
- (B) Fingerprint only through `report-verify`: no token on the page. Trade-off: a recipient without Cadrumo cannot pin the key, so a consistent forgery under another key is undetectable to them.

**Order.**

- Registry section order: rejected where it differs from the printed form; it put the result before the bases.
- The official form's printed sequence: chosen.

## Constraints

- v1 rules stay frozen for verification: the v1 CSV serialiser, v1 presentation and v1 text-layer check remain the verifier's v1 path, and the store-layer rebuild of a v1 file uses the v1 builder. Removing v1 needs a separate decision with a stated support window.
- v2 CSV and v2 page carry no internal id, digest, slug, enum token, software-identity grade token or English technical column. The local-calculation notice and the development-mock disclosure stay, in words.
- The CSV destination and the PDF supplement remain byte-identical for the same report. One serialiser produces both.
- Machine identity lives only in the report JSON attachment, the signed statement and the XMP mirror. `report-verify` reads it there.
- Order, labels, rates and formatted values are produced by the backend builder. Serialisers and frontends add none.
- Absent, zero and not applicable stay distinct in words.

## Implementation

We will introduce report content v2 (`cadrumo.calculation-report/2`, `cadrumo.calculation-summary-pdf/2`) for every new CSV and PDF, and keep v1 verifiable.

- **Verifier dispatch.** The verifier selects the rule set by the statement's report schema and render profile. v1 files keep every v1 check. v2 files use the v2 CSV derivation and a v2 text-layer check that requires casilla numbers, labels, values and the taxpayer identity, and no digests. Unknown versions refuse with `unsupported_statement_schema`.
- **v2 CSV.** Headings in the report language from the locale catalogue. Roles, value states and input kinds as words (for example `Calculado`, `Introducido a mano`, `Heredado del periodo anterior`). Rows in printed form order. One money format per locale with two decimals, including zero. Export time in Europe/Madrid local time. No `#` comment lines, ids, digests, formula ids or legal slugs; a legal reference, where shown, is its citation wording.
- **v2 page.** No `Trazabilidad e integridad` section of ids and digests. Footers carry the local-calculation notice and `n de N` only. A closing paragraph states in plain words what the integrity signature means and that `report-verify` checks the file. Ids and digests live in the statement, XMP and JSON attachment.
- **Key trust.** Recommended (A): the closing paragraph carries one labelled line worded for a gestor, for example `Huella de la firma de Cadrumo (compárela con la que le envió su cliente): 4F2A 91C0 7B3E 55D1`, a grouped prefix of the existing fingerprint. The prefix length is an implementation hypothesis. Under (B) the line is omitted and the user documentation directs recipients to `report-verify --trusted-key`. Pending the operator's answer.
- **Order.** Rows follow the official model's printed sequence from the edition's form layout: sections as the form prints them, bases and cuotas before the result. Registry section order applies only where the edition has no form layout. Hypothesis: `form_layouts` carries enough sequence for every enrolled modelo; a modelo without it reports its order source in the JSON.
- **Labels and rates.** Labels are the served casilla labels the workbench shows, not registry shorthand. A tipo box backed by a `design_constant` binding prints the design's rate (FS-105).

**Amendments to accepted records, applied only on approval:**

- `2026-09-26-export-parity-calculation-report-adr`, Constraints: replace "Row order follows the registry's section order and casilla numbering" with "Row order follows the official form's printed sequence for the edition; registry section order applies only where no form layout exists". Implementation: append "Content v2 is human readable as decided in `2026-12-01-export-parity-readable-calculation-report-adr`; machine fields travel only in the report JSON."
- `2026-09-26-export-parity-calculation-summary-pdf-adr`, Artefact: replace "One H2 per registry section follows in registry order" with "One H2 per printed form section follows in printed order"; replace the `Trazabilidad e integridad` sentence with "A closing paragraph states what the integrity signature means", plus the key-trust line under (A); delete "and a revision-id prefix" from the footer sentence. Traceability identifiers: replace "and the trace section of the page" with "(v1 pages also printed them in a trace section)". Verification and trace: replace "Key trust comes from the fingerprint printed on the page, compared with one received out of band" with the (A) or (B) wording chosen. Metadata privacy: replace "The page body, JSON and CSV carry exactly what the report carries" with "The JSON carries everything the report carries; the page body and CSV carry its readable projection". Certification: add "Statement schema and render profile are versioned; the verifier keeps every issued version's rules."
- Unchanged: the CSV supplement "is byte-identical to the CSV destination's output", and "every PDF already issued must keep verifying".

## Rationale

The statement already versions report schema and render profile, so dispatch is one switch and keeps the promise that issued PDFs verify. Keeping CSV parity preserves the single-serialiser guarantee and its verifier check; moving identity to the signed JSON loses no machine capability, because the JSON was already authoritative. Printed form order and served labels are the only order and wording a gestor can compare with the official model. Option (A) is the only way a recipient without Cadrumo can pin the key, and a short grouped fingerprint is the usual form for out-of-band comparison.

## Consequences

- New exports become readable by a taxpayer or gestor; tier-C findings on the report close.
- The CSV is no longer a complete machine carrier; integrations read the JSON attachment.
- The verifier carries two rule sets until a decision retires v1.
- A modelo without a usable form layout falls back to registry order and needs its own layout work.
- Under (B), document-only verification by a recipient without Cadrumo cannot detect a forgery under another key.
- Reconsider if a supported consumer needs ids in the CSV.
- Open evidence: the driver observations are not persisted in a Research, Reference or Audit record; persist them with their FS ids before acceptance, or record the operator ruling as the sole basis.
