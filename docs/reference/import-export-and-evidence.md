(import-export-and-evidence)=
# Import, export, and supporting documents

At a high level, the architecture turns your source documents and the
information you enter into a traceable tax position. It deliberately separates
“data we received,” “values we calculated,” “a file prepared for the Agencia
Estatal de Administración Tributaria (AEAT),” and “proof that AEAT actually
received it.”

`source documents → typed financial facts → registry-grounded calculation → AEAT export file → official filing evidence`

## What the data actually represents

| Layer | Actual data | Meaning for you |
| --- | --- | --- |
| Source documents | Taxpayer document bytes, where they came from, and content digests (fingerprints); separately, official source material grounds the tax rules | The original material supporting the tax position and the sources governing its interpretation |
| Your records | Typed transactions, direction, category, amount, dates, and linked supporting documents | The economic events that may participate in a return; the filing period is derived from their dates |
| Other business inputs | Typed invoice catalogues and stock inventories in encrypted repositories; typed foreign-asset observations supplied by the caller | Reusable business facts that remain separate from a filing until an enrolled resolver projects them |
| Tax rules | {term}`modelo` revision, numbered {term}`casilla` fields, formulas, the rules that fill each box, legal references, and export layout | The versioned rulebook used to interpret the facts |
| Saved calculation | Inputs, observations, overrides, calculated boxes (casillas), and where each value came from | A reproducible attempt at calculating one return |
| Filing record | Current or superseded filing state linked to a calculation revision and optionally carrying the external AEAT status | What the application records as filed, and the history behind it |
| AEAT receipt and records | {term}`justificante` (the AEAT receipt), an AEAT record that verifies a filing, or a filed declaration read from AEAT | Proof that comes from AEAT after the filing |

Every calculated box (casilla) can show its formula, its legal reference, and
its source. Your records show which financial facts contributed to it. Review
the values in [Review calculation values](../how-to/review-calculation-values.md),
then follow the full workflow for saved calculations in [Prepare and manage filings](../how-to/filing-spine.md).

A rule that fills a box is a typed projection contract, not a place to attach a
source record. Binary documents follow the encrypted attachment path.
Transactions, invoice catalogues, and stock inventory remain in their owning
typed repositories. Modelo 720 instead accepts typed foreign-asset observations
from the caller. An enrolled resolver projects only the scalar or repeating-row
fields the tax rules request. The encrypted stock `InventoryLedger` is
enrolled for the Modelo 100 2025 revision: it projects boxes 0177, 0181,
and 0182 for each activity with a stock inventory for the filing year.
`--casilla` and `--binding` refuse values for those boxes. Without a
stock inventory for the year, calculation warns and the boxes stay 0.

## What can be imported

- **Bank and financial transactions:**

  - CSV or TXT containing supported delimited bank data
  - XLSX, but not legacy XLS
  - OFX or QFX when the optional OFX dependency is installed
  - PDF statements from any bank, read on your computer by the local language
    model chosen in the Cadrumo agent; only movements whose date and
    amount are printed on one line are kept, and printed balances must add up

  These become normalized transactions in your records, not tax-return values
  directly. File detection also uses content signatures to avoid trusting
  misleading extensions. Importing a row does not infer business use, category,
  taxable base, Impuesto sobre el Valor Añadido (VAT), or Impuesto sobre la
  Renta de las Personas Físicas (IRPF) treatment. See [Import and manage
  transactions](../how-to/import-bank-statements.md).

- **Purchase invoices and receipts:**

  - PDF
  - PNG or JPEG images of supporting documents
  - CSV or XLSX for structured invoice-catalogue rows

  Document bytes are stored as supporting documents and can then be linked to
  your records. Structured invoice rows, supporting documents, and bank
  transactions remain separate records until you link them. These records can
  substantiate a transaction or VAT treatment. Importing an invoice does not
  automatically make it deductible. See [Attach invoices and receipts to transactions](../how-to/ledger-evidence.md) and [Manage business
  invoices](../how-to/manage-invoices.md).

- **AEAT declaration copies:**

  - PDF, but only where the relevant Modelo and revision have an exact extraction
    profile

  These produce observed box values with the document digest and the version
  of the tax rules they came from. They are observations, not automatically
  trusted calculation authority. Box reconciliation currently covers Modelos 100,
  111, 130, 190, 303, and 390.

- **AEAT submitted-data files:**

  - Fixed-width “Diseño de Registros” files
  - XML-dictionary layouts

  These can be parsed into box observations where the tax rules hold a complete
  layout. Support is revision-specific, not universal. This surface parses AEAT
  archive bytes; the submitted-data importer is not a general CSV importer.

- **AEAT receipts (justificantes):**

  - AEAT receipt (justificante) PDF, or a receipt read from AEAT

  The parser extracts receipt metadata such as Modelo, period, taxpayer,
  submission time, verification code, and totals. An AEAT receipt supports the
  claim that AEAT returned specific receipt information. It is not necessarily a
  complete representation of every filed box, and it does not prove that the
  tax answer is correct. See [Reconcile a filed modelo against its AEAT receipt](../how-to/reconcile.md).

- **Google Drive and Sheets:**

  - Drive links and folder pulls acquire supported PDF, PNG, and JPEG bytes through
    the normal encrypted attachment path.
  - Sheets can provide typed edits to user values, to the rules that fill each
    box, and to relations for calculation. Pull can also assemble row-set observations in its output.
  - Sheet-based computation uses the canonical local calculation engine and is
    explicitly non-persistent until another canonical workflow accepts the
    result.

  Google is an optional acquisition and review adapter, not the tax database,
  the authority for your records, the authority for calculations, or the
  recovery system. See [Review calculations with Google
  Sheets](../how-to/review-with-google-sheets.md).

## What each export actually means

| Export | Purpose | What it does not prove |
| --- | --- | --- |
| AEAT file or XML export | Produces the local payload where the selected Modelo revision has a complete export layout in the tax rules: fixed-width fichero-BOE for most modelos, XML for Modelo 100. Files for modelos whose record design reserves a software identity, such as Modelo 303 and 390, carry a development identity that AEAT does not accept; key their values into the portal form | It does not prove submission or acceptance |
| Google Sheet export | Human review, reconciliation, parity checking, and what-if editing | It is not a file for filing or an authoritative calculation record |
| Export archive | A plain ZIP with a readable summary of the calculation in your language and the official filing file for the AEAT | It is not AEAT-issued proof and does not prove submission |
| Sealed custody archive | Backup and full recovery of the secured profile | It is not a readable copy of your records and not an export archive |

The filing exporter explicitly writes a local file and never contacts AEAT. It
refuses to overwrite an existing file unless you pass `--replace`, and refuses
an output path whose parent directory is missing. It can reread the output and detect drift from the approved draft for
boxes the parser covers. It reports any unchecked boxes separately. This
remains a check before filing. Follow
[File your modelo at the AEAT portal](../how-to/file-at-aeat.md) to
complete the filing steps, which you control.

The application labels local exports as
`local_export_not_official_aeat_filing_evidence`. Official proof must come back
from AEAT as an AEAT receipt (justificante), filed-declaration history,
verification record, or a filed copy read from AEAT.

An export archive is a plain ZIP, written with `aeat app modelo export-archive
build`; in the desktop app, use **Archivo de exportación** in the filing view.
It holds two things. The first is a summary text file in your language: the
modelo, the period and the state of the work in words, the taxpayer, when the
archive was prepared, every box with a value, and the movements or invoices
those values rest on. The second is the official filing file for the AEAT. It
carries no checksum manifest, no internal identifiers and no signature. The
archive is not encrypted and not signed. It is yours to keep, to open, or to
send wherever you decide; Cadrumo makes no assumption about where it goes.

No command writes a portable profile bundle or a data-subject right-of-access
response in this version. The commands that produced them were withdrawn when
profile storage moved to the sealed capsule.

The profile manager can still write a portable bundle: run `aeat config profile
edit` with no other arguments to open it, then choose the export action. Do not
use it to move a profile between machines or storage roots. Nothing in this
version reads such a bundle back, because the import half was withdrawn
alongside the command-line verbs, so a bundle written today cannot be loaded by
this version. Treat the file as opaque until an import surface returns.

This is a portability gap, not a recovery one. Backup and recovery are
unaffected and run through `aeat config profile archive export` and
`aeat config profile archive import`, which operate on the sealed profile capsule.
The terminal interface offers inspecting and restoring an archive in
**Installation**; it needs Cadrumo's runtime running and names the archive by its
absolute path. An agent connected through MCP never imports an archive: it takes
the profile passphrase and works outside any one profile.

The sealed custody archive is an encrypted profile backup, not a structured,
readable copy of one profile's records. It excludes recovery material,
process-local state, and derived files that can be recreated. Restore it with the profile
passphrase. A restored profile starts without a recovery code; enable one
again afterwards if you want it.

## Reading the audit trail

`aeat app modelo audit view` shows the records behind a filing, and `aeat app
modelo audit check` reruns the checks on them. Neither contacts AEAT or
recalculates the tax result, and neither writes a file. To keep a readable copy
of a calculation, write an export archive.

To show that a return was actually filed, you need the official AEAT receipt
(justificante) or the captured filed copy. To show what facts, rules and
calculations produced it, use the export archive and your supporting documents.
The archive does not replace the receipt.

## Important limitations

Support is limited to Modelo and revision combinations backed by registered,
authoritative layouts and real evidence. Consequently:

- Import and export support must not be described as universal across all
  Modelos and periods.
- Filed return-PDF extraction requires an exact registered profile.
- A local observation you supplied, local export, Google Sheet, or
  export archive cannot prove AEAT acceptance. A locally held AEAT receipt
  (justificante) can become official proof. Import it through the workflow for
  AEAT receipts.
- Supporting documents are encrypted in normal custody. An export archive is a
  deliberate plaintext export; where it goes afterwards is your choice.
- `audit check` does not reproduce or recalculate the tax decision.

For storage, recovery, and external-access boundaries, see
[Protect access to taxpayer data](../how-to/protect-data-access.md) and
[Filesystem, state, and safety](filesystem-state-and-safety.md).
