(attach-invoices-and-receipts-to-ledger-transactions)=
# Attach invoices and receipts to transactions

Store a supporting document for each invoice or receipt and link it to the transaction it supports. Checks, exports, and year-end reviews can then point at the document behind every number. Stored supporting documents stay encrypted on your computer.

## Before you start

You need:

- An active taxpayer profile. Supporting documents are stored under the active profile; if none is set, the command refuses. See [Set up your taxpayer profile](profile-setup.md).
- Your passphrase. The tool prompts for it the first time it opens your encrypted storage in a session.
- Transactions in your records. If you have none yet, see [Import and manage transactions](import-bank-statements.md) first.
- The invoice or receipt as a PDF or image file. Cadrumo copies the file's bytes into encrypted storage together with the facts you type, plus a content fingerprint and the original location as a record of where it came from. Your original file is never needed again after `add`. Cadrumo does not fetch documents from online accounts: download a document kept in Google Drive or in your email first, then register the downloaded file.

(add-an-evidence-record)=
## Add a supporting document

Record the invoice file and its details, then view the stored record. The file
path is the only required part; every metadata flag is optional. Here
`--iva-rate 21` means 21 %. On `ledger add` and `classify`, write the rate as a
decimal such as `0.21`:

```{cli-sequence} ledger-evidence-add
:verify: Confirm the supporting document record stored the supplier and invoice details.
```

The command prints the supporting document's ID and the 64-character content id of the stored document: `attachment_id` in `--format json` output, `source_sha256` in text output. Note the supporting document's ID down: later commands need it. Add what you know now; update the rest later.

(attach-an-evidence-record-to-a-transaction)=
## Attach a supporting document to a transaction

Attach the supporting document to the transaction it supports. The example starts with one supporting document and one expense, then attaches the document to the expense:

```{cli-sequence} ledger-evidence-attach
:verify: Confirm the purchase invoice attached to the transaction.
```

A transaction carries at most one purchase-invoice supporting document. `attach` does not replace an attached one: it refuses a different one, and refuses re-attaching the same one. To change it, see [Replace a wrongly attached supporting document](#replace-a-wrongly-attached-supporting-document).

Do not reach for `aeat app ledger link` here. `attach` and `link` are different operations on the same transaction: `attach` carries the supporting document, while `link` ties the transaction to an invoice and requires `--invoice-id`. That id comes from an imported, reconciled, or manually added invoice - the id `aeat app ledger invoice add` prints is exactly the one to pass.

For most receipts and invoices, use `--purchase-invoice-evidence-id`; the id comes straight from `evidence add`.

The `attach` command also has an `--attachment-id` option (repeatable) for a generic secure attachment that does not carry the purchase-invoice role. It expects the 64-character content id of a document already in encrypted attachment storage, and it refuses any id that has no stored document (`attachment_ids must reference existing secure attachment manifests and blobs`). The command that stores a document prints that id: `evidence add`, as `attachment_id` in JSON output and as `source_sha256` in text output. The supporting document's ID from `evidence add` is a shorter id and is not accepted here. Inspect a stored attachment with `aeat app ledger evidence attachment-view <attachment-id>`.

To unlink a supplementary attachment without deleting its bytes, run `aeat app ledger detach` with the transaction id and the attachment's `--attachment-id`. Detach does not unlink a purchase-invoice supporting document: given that supporting document's ID, it refuses and names `evidence release`, described in [Replace a wrongly attached supporting document](#replace-a-wrongly-attached-supporting-document).

(replace-a-wrongly-attached-supporting-document)=
## Replace a wrongly attached supporting document

If you attached the wrong purchase-invoice supporting document, for example a payment receipt instead of the supplier's invoice, unlink it first and then attach the right one. `aeat app ledger view <transaction-id>` shows the supporting document's ID the transaction carries and its `modified_at`. Pass both to `evidence release`, so the command refuses if the transaction changed since you looked at it:

```text
aeat app ledger evidence release <transaction-id> --disposition detach --expected-evidence-id <evidence-id> --expected-modified-at <modified-at>
aeat app ledger attach <transaction-id> --purchase-invoice-evidence-id <correct-evidence-id>
```

`--disposition detach` unlinks the supporting document from the transaction and keeps the supporting document itself, so you can attach it elsewhere or remove it with `evidence remove`. `--disposition keep_as_document` unlinks it as the purchase invoice but keeps its document on the transaction as a supplementary attachment, which suits a receipt you want to keep next to the real invoice.

## Invoice records are a separate feature

An invoice *record* - who owes whom, for what amount - is not a stored
document. [Manage business invoices](manage-invoices.md) owns invoice
records: registering issued and received invoices, the reconciliation
catalogue, and linking a catalogue invoice to the transaction that settles
it. This page is about the documents - PDFs and images - you store as supporting documents and link to transactions.

(list-view-update-and-remove-evidence-records)=
## List, view, update, and remove supporting documents

List every stored record, view one in full, update its details, and remove one
you no longer need. The sequence records a supporting document, lists and inspects it, changes the supplier, and confirms the change:

```{cli-sequence} ledger-evidence-manage
:verify: Confirm the supporting document record's supplier was updated.
```

Remove a supporting document you no longer need, addressing it by id:

```{cli-sequence} ledger-evidence-remove
:verify: Confirm the supporting document record no longer appears in the catalogue.
```

Removing applies to supporting documents, not transactions. To fix a transaction row itself, see [Correct mistakes in your records](correct-ledger-entries.md).

(evidence-and-input-iva-deduction)=
## Supporting documents and input VAT deduction

Supporting documents also decide whether input VAT deducts. For a transaction row, declare the deduction kind with `--deduction-kind` on `aeat app ledger add` or `classify`. The transaction deduction kinds are `domestic_current`, `domestic_investment`, `import_current`, `import_investment`, `intra_eu_current`, `intra_eu_investment`, `reagp_compensation`, and `rectification`.

The domestic and intra-EU kinds take their supporting document from the linked purchase-invoice record, so attach it first. For an intra-EU acquisition that document is the supplier's invoice: the row accrues the VAT you self-assess and deducts the same amount, so both reach the same return. `domestic_investment` and `intra_eu_investment` also need `--investment-asset-id`.

The import, REAGP, and rectification kinds need a customs declaration, a REAGP receipt, or proof of the rectification. Cadrumo cannot yet record the required supporting document for those deductions. The VAT calculation holds back the whole affected transaction row, both any VAT it accrues and its deduction. A declaration containing such a row cannot pass verification, so file that period another way.

`investment_goods_regularisation` comes from the bienes de inversión register. Declare and inspect capital goods with `aeat app ledger bienes-inversion declare` and `aeat app ledger bienes-inversion list`. Once the required definitive prorrata facts are available, the register feeds regularisation into Modelo 303 box 43 and Modelo 390 box 63. Entering this kind on a transaction row does not establish that regularisation.

## After you correct a row

If you merge or split transactions, check the new rows and re-attach supporting documents where needed. [Correct mistakes in your records](correct-ledger-entries.md) covers row changes.

(where-evidence-shows-up)=
## Where supporting documents show up

Exports of your records include the link to the supporting document with each transaction. Calculations based on your records carry the trail of supporting documents through to the filing files.

Read [Import, export, and supporting documents](../reference/import-export-and-evidence.md)
for the difference between linked supporting documents, an AEAT upload file,
official filing proof, and an export archive.

## Where to get help

- If a command fails or refuses, see [Troubleshooting](troubleshooting.md).
- If a term is unfamiliar, see the {doc}`Glossary </_generated/glossary>`.
- Before sharing command output with anyone, strip tax identifiers such as your NIF, DNI, or NIE.

## Next steps

- [Import, export, and supporting documents](../reference/import-export-and-evidence.md) - understand how supporting documents take part in calculation, filing, and audit.
- [Import and manage transactions](import-bank-statements.md) - bring more transactions into your records.
- [Correct mistakes in your records](correct-ledger-entries.md) - fix mistakes in transaction rows.
- [Classify transactions](classify-transactions.md) - assign tax categories to your transactions.
- [CLI reference](../cli/index.rst) - the full command surface.
