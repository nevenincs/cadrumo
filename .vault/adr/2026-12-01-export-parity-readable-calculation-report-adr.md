---
tags:
  - '#adr'
  - '#export-parity'
date: '2026-12-01'
modified: '2026-12-01'
body_schema: 'body-v2'
body_hash: 'sha256:c21861508fca912246bb872935e09eb99cec7700d71f3401f1b4bb9e942b39d3'
related:
  - "[[2026-09-26-export-parity-calculation-report-adr]]"
  - "[[2026-09-26-export-parity-calculation-summary-pdf-adr]]"
  - "[[2026-09-26-export-parity-calculation-summary-pdf-research]]"
  - "[[2026-06-03-modelo-export-visual-design-adr]]"
---

# `export-parity` adr: `readable calculation report v2` | (**status:** `accepted`)

## Problem Statement

The operator ruled on 2026-12-01 07:31: "exports must be verified, both google and file exports. those must be all human readable! no internal ids or anything technical." Later the same day the operator ruled: "no internal mechanics or notations. exports are for humans not machines. internally metadata can contain metadata but not visibly in the exports." and "no backwards compatibility."

The calculation report CSV and summary PDF built under `2026-09-26-export-parity-calculation-report-adr` and `2026-09-26-export-parity-calculation-summary-pdf-adr` fail that bar by design. A synthetic 303 3T driver run showed: 21 `#` header lines of internal ids and `software_identity_grade: development_mock`; English technical columns (`casilla_id`, `row_role`, `semantic_role`, `declared_input_kind`, `formula_id`, `realised_kind`, legal-reference slugs); rows out of printed order. On the PDF: bases and cuotas only after the result; registry shorthand labels; the export time in UTC; pages of 64-hex identifiers; a revision-id prefix in every footer; tipo boxes printed `0` where the official design prints a rate (FS-105); an unexplained empty ledger fingerprint on an invoice-sourced return (FS-108).

## Considerations

- The statement names its versions: `cadrumo.calculation-report/N` and `cadrumo.calculation-summary-pdf/N` (`src/cadrumo/application/modelo/calculation_report_certification.py`). The verifier refuses any other report content version.
- The verifier re-derives the embedded CSV and the page text from the report JSON (`src/cadrumo/application/modelo/calculation_report_verification.py`).
- The signed statement, XMP mirror and report JSON attachment already carry every identifier the page trace section repeated.
- Each edition carries a generated form layout whose pages, sections and blocks follow the official form; the workbench shows boxes in that order with served labels and the design's fixed rates (`src/cadrumo/application/modelo/work_form_layout.py`, `src/cadrumo/application/modelo/work_form_rates.py`).
- Surfaces render backend facts only; order, labels and formatted values are served, never computed by a frontend.

## Considered options

**Compatibility.**

- Version 2 beside a frozen version 1 path in the verifier: rejected by the operator ruling "no backwards compatibility".
- Replace version 1 with version 2: chosen. A version-1 file is refused as an unsupported version.

**CSV.**

- Keep a technical CSV beside a readable one: rejected; it keeps an unreadable export.
- One readable CSV, still byte-identical between the CSV destination and the PDF attachment: chosen. Software that needs identifiers reads the report JSON attachment.

**Key trust.**

- One labelled fingerprint line on the page: rejected; a fingerprint is a technical notation on a visible page.
- No fingerprint on the page: chosen. A recipient pins the key with `report-verify --trusted-key`, or the operator's own installation verifies against the store.

**Order.**

- Registry section order: rejected where it differs from the printed form.
- The official form's printed sequence from the edition's form layout: chosen.

## Constraints

- The visible CSV and every visible page carry no internal id, digest, slug, enum token, registry code, fingerprint or English technical column. The local-calculation notice and the development-mock disclosure stay, in words.
- Machine identity lives only inside the file, where only software reads it: the report JSON attachment, the signed statement, the signature and the XMP document properties.
- The CSV destination and the PDF attachment stay byte-identical for the same report; one serialiser produces both.
- Order, labels, section headings, rates and formatted values are decided by the backend builder; serialisers and frontends add none.
- Absent, zero and not applicable stay distinct in words.

## Implementation

Report content version 2 (`cadrumo.calculation-report/2`, `cadrumo.calculation-summary-pdf/2`) replaces version 1 for every CSV and PDF. The verifier accepts version 2 only.

- **Rows.** Each row carries its served label (the workbench label in the report language), the heading of the printed form section that shows it, and its value already worded through the shared value presentation (money with two places and a euro sign, a rate as a percentage, absent and not applicable in words). Rows follow the form layout's printed sequence; casillas the layout does not place follow in registry order under one heading. A box whose value the official design fixes shows the design's figure, as the workbench does (FS-105).
- **Sources.** The report names what the calculation rests on: the ledger movements by date, description, invoice number, counterparty and amount, or, for an invoice-sourced return, the words that it has no ledger movements and the invoices it was calculated from by date, number, counterparty and total (FS-108). No digest is shown.
- **CSV.** A short block of labelled facts (modelo, period, taxpayer, state, verification, filing, export time in Europe/Madrid local time, the local-calculation notice), then the table with headings in the report language: section, casilla, concept, value and how the figure was obtained, in words. No `#` comment lines, ids, digests, formula ids or legal slugs. Text a spreadsheet would read as a formula is neutralised by the shared spreadsheet text rule.
- **PDF page.** No `Trazabilidad e integridad` section. Footers carry the local-calculation notice and `n de N` only. A closing paragraph states in plain words what the integrity signature means and that Cadrumo's verify command checks the file. Accepted source disagreements are stated by box, accepted value and what each source said, without finding ids.
- **Verification.** The document layer checks signature, digests, metadata, the CSV derivation and that the page shows every casilla number with its worded value and the taxpayer's identity. It no longer requires digests or a fingerprint on the page. Version-1 files are refused.

**Amendments applied to accepted records, authorized by the operator rulings of 2026-12-01:**

- `2026-09-26-export-parity-calculation-report-adr`: row order follows the official form's printed sequence; the CSV is a readable document; machine fields travel only in the report JSON.
- `2026-09-26-export-parity-calculation-summary-pdf-adr`: no trace section, no revision-id footer prefix and no fingerprint on the page; key trust through `report-verify --trusted-key` or the store layer; the CSV attachment is the readable CSV; issued version-1 PDFs need not keep verifying.

## Rationale

Accepted on 2026-12-01 on the operator rulings quoted in the Problem Statement, which are the sole authorization basis; the driver observations are recorded in the filing-smoke issue ledger under FS-103, FS-105 and FS-108. Moving identity to the signed JSON, statement and XMP loses no machine capability, because the JSON was already the authoritative carrier. Keeping CSV parity preserves the single-serialiser guarantee and its verifier check. Printed form order, served labels and the design's rates are the only order and wording a person can compare with the official model.

## Consequences

- New exports are readable by a taxpayer or gestor; the tier-C findings on the report close.
- PDFs exported before version 2 no longer verify; they are refused as an unsupported version.
- The CSV is no longer a machine carrier; integrations read the JSON attachment.
- A recipient without Cadrumo cannot pin the signing key from the page alone; key trust needs `report-verify --trusted-key` with a key received out of band, or the operator's own installation.
- A modelo without a usable form layout shows its boxes in registry order under one heading until its layout exists.
