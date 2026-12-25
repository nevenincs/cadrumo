import { useId } from "react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { NativeSelect } from "@/components/ui/native-select";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { Spinner } from "@/components/ui/spinner";
import { DataTable, type TableColumn } from "@/components/ui/data-table";
import { facts, factsGap } from "../../../shell/compose";
import type { PickedFile } from "../../../shell/ledger";
import type {
  LedgerImportPreviewRow,
  LedgerImportResultProjection,
} from "../../../shell/ledgerTransferContract";
import type { InvoiceKind } from "../../../shell/ledgerInvoiceContract";
import type { Translate } from "../../../shell/strings";
import { formatDay } from "../../../shared/dateFormats";
import { formatAmount, formatSize } from "../../../shared/numbers";
import { ReaderRemedy } from "./ReaderRemedy";
import { RefusalFindings } from "./RefusalFindings";
import { FileRow } from "./ImportFileRow";
import {
  NO_ACCOUNT,
  REGISTER_ACCOUNT,
  accountFact,
  type AccountKey,
  type BankFilePreview,
  type OwnAccount,
} from "./importModel";
import { diagnosticText, importRefusal, previewFailure } from "./transferWords";

export type ReadPreview = Extract<BankFilePreview, { kind: "read" }>;

function Counts({ items }: { items: [string, number][] }) {
  return (
    <dl className="ledger-import-counts flex flex-wrap gap-x-4 gap-y-1 text-sm">
      {items.map(([label, value]) => (
        <div key={label} className="flex gap-1.5">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="font-medium tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** A preview's likely duplicates as a glyph and a count, opening what
 * happens to them. The preview names no row of its own, so the comparison
 * with the movement already stored waits for the import. */
function DuplicatesChip({
  t,
  count,
  shown,
}: {
  t: Translate;
  count: number;
  shown: string;
}) {
  const name = t("desktop.ledger.import.duplicates_chip", { count: shown });
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="pill"
          size="xs"
          className="ledger-import-duplicates-chip w-fit tabular-nums"
          aria-label={name}
          data-count={count}
        >
          {/* The grid and the strip mark a likely duplicate with the copy
              glyph; the warning glyph is readiness's. */}
          <Icon name="copy" size="xs" className="text-warning" />
          <span aria-hidden="true">{shown}</span>
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        aria-label={name}
        className="ledger-import-duplicates-note grid w-dialog gap-1"
      >
        <p className="font-medium">{name}</p>
        <p className="text-sm text-muted-foreground">
          {t("desktop.ledger.import.duplicates_note")}
        </p>
      </PopoverContent>
    </Popover>
  );
}

/** The rows a dry run read from one file, as the import would write them:
 * a misread date, amount or sentido shows here before anything is saved.
 * The values are the backend's; this only lays them out. */
function PreviewRows({
  t,
  locale,
  rows,
}: {
  t: Translate;
  locale: string;
  rows: readonly LedgerImportPreviewRow[];
}) {
  const columns: TableColumn<LedgerImportPreviewRow>[] = [
    {
      id: "date",
      header: t("desktop.ledger.column.date"),
      width: 7,
      cell: (row) => (
        <span className="tabular-nums">
          {formatDay(locale, row.booked_date)}
        </span>
      ),
    },
    {
      id: "description",
      header: t("desktop.ledger.column.description"),
      cell: (row) => (
        <span className="[overflow-wrap:anywhere]">
          {row.counterparty
            ? facts(t, [row.description, row.counterparty])
            : row.description}
        </span>
      ),
    },
    {
      id: "direction",
      header: t("desktop.ledger.column.direction"),
      width: 6,
      cell: (row) =>
        t(`desktop.ledger.import.direction.${row.direction.toLowerCase()}`),
    },
    {
      id: "amount",
      header: t("desktop.ledger.column.amount"),
      width: 7,
      align: "end",
      cell: (row) => (
        <span className="tabular-nums">
          {formatAmount(locale, row.amount, { currency: row.currency })}
        </span>
      ),
    },
    {
      id: "outcome",
      header: t("desktop.ledger.import.preview_outcome"),
      width: 8,
      cell: (row) => (
        <span
          className={
            row.outcome === "new" ? undefined : "text-muted-foreground"
          }
        >
          {t(`desktop.ledger.import.row_outcome.${row.outcome}`)}
        </span>
      ),
    },
  ];
  return (
    <div
      className="ledger-import-rows max-h-64 overflow-auto rounded-md border border-border"
      role="group"
      tabIndex={0}
      aria-label={t("desktop.ledger.import.preview_rows")}
    >
      <DataTable
        label={t("desktop.ledger.import.preview_rows")}
        columns={columns}
        rows={rows.map((row, at) => ({
          kind: "data" as const,
          key: String(at),
          data: row,
        }))}
      />
    </div>
  );
}

/** The bank files' preview: each file's counts and the account it imports
 * with, which the person chooses where the file does not say it. */
export function ImportBankPreview({
  t,
  locale,
  count,
  previews,
  progressText,
  accounts,
  accountFacts,
  choices,
  reading,
  onChoose,
  onAddAccount,
  shown,
  nothingNew,
}: {
  t: Translate;
  locale: string;
  count(value: number): string;
  previews: BankFilePreview[];
  progressText: string | null;
  accounts: OwnAccount[];
  accountFacts: Map<string, ReturnType<typeof accountFact>>;
  choices: Record<string, AccountKey>;
  reading: Set<string>;
  onChoose(preview: ReadPreview, account: AccountKey): void;
  /** Leaves the import for the person's own accounts, to add one by hand. */
  onAddAccount(): void;
  shown(preview: ReadPreview): LedgerImportResultProjection;
  nothingNew: boolean;
}) {
  const ids = useId();
  if (previews.length === 0)
    return (
      <p role="status" className="flex items-center gap-2 text-sm">
        <Spinner />
        {progressText ?? t("desktop.ledger.import.reading_start")}
      </p>
    );
  const read = previews.filter(
    (preview): preview is ReadPreview => preview.kind === "read",
  );
  const total = (pick: (result: LedgerImportResultProjection) => number) =>
    read.reduce((sum, preview) => sum + pick(shown(preview)), 0);
  const accountName = (id: string) => {
    const account = accounts.find((held) => held.id === id);
    return account ? facts(t, [account.label, account.masked]) : id;
  };
  return (
    <>
      {nothingNew && (
        <Alert tone="success" icon={<Icon name="check" />}>
          <AlertTitle>{t("desktop.ledger.import.nothing_new")}</AlertTitle>
          <AlertDescription>
            {t("desktop.ledger.import.nothing_new_note")}
          </AlertDescription>
        </Alert>
      )}
      <Counts
        items={[
          [t("desktop.ledger.import.count.rows"), total((r) => r.rows)],
          [t("desktop.ledger.import.count.new"), total((r) => r.imported)],
          [t("desktop.ledger.import.count.skipped"), total((r) => r.skipped)],
          [
            t("desktop.ledger.import.count.duplicates"),
            total((r) => r.likely_duplicates),
          ],
          [
            t("desktop.ledger.import.count.refused"),
            previews.filter((preview) => preview.kind !== "read").length,
          ],
        ].map(([label, value]) => [label as string, value as number])}
      />
      <ul
        aria-label={t("desktop.ledger.import.files")}
        className="ledger-import-preview grid gap-1"
      >
        {previews.map((preview) => {
          if (preview.kind === "refused")
            return (
              <FileRow
                key={preview.file.token}
                name={preview.file.name}
                refused
              >
                <span className="text-sm">
                  {preview.remedy ??
                    importRefusal(
                      t,
                      preview.reason,
                      preview.setup ?? null,
                      preview.step ?? null,
                    )}
                </span>
                <RefusalFindings findings={preview.findings} className="mt-1" />
                <ReaderRemedy
                  setup={preview.setup ?? null}
                  step={preview.step ?? null}
                  className="mt-1"
                />
              </FileRow>
            );
          if (preview.kind === "failed")
            return (
              <FileRow
                key={preview.file.token}
                name={preview.file.name}
                refused
              >
                <span className="text-sm">
                  {t("desktop.ledger.import.preview_failed")}{" "}
                  {previewFailure(t, preview.code)}
                </span>
              </FileRow>
            );
          const result = shown(preview);
          const fact = accountFacts.get(preview.file.token)!;
          const select = `${ids}-${preview.file.token}`;
          return (
            <FileRow key={preview.file.token} name={preview.file.name}>
              <span className="text-sm text-muted-foreground tabular-nums">
                {reading.has(preview.file.token)
                  ? t("desktop.ledger.import.reading_start")
                  : t("desktop.ledger.import.file_counts", {
                      rows: count(result.rows),
                      fresh: count(result.imported),
                      skipped: count(result.skipped),
                    })}
              </span>
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <label htmlFor={select} className="text-muted-foreground">
                  {t("desktop.ledger.import.account")}
                </label>
                {fact.kind === "choose" ||
                fact.kind === "detected" ||
                fact.kind === "register" ? (
                  <NativeSelect
                    id={select}
                    controlSize="sm"
                    required
                    aria-describedby={
                      fact.kind === "detected"
                        ? `${select}-hint`
                        : fact.kind === "register"
                          ? `${select}-names`
                          : undefined
                    }
                    aria-invalid={
                      (fact.kind === "choose" &&
                        choices[preview.file.token] === undefined &&
                        result.imported > 0) ||
                      undefined
                    }
                    // A detected account, and the registration of the one the
                    // statement names, are the choice already made, and stay
                    // changeable.
                    value={
                      choices[preview.file.token] ??
                      (fact.kind === "detected"
                        ? fact.account
                        : fact.kind === "register"
                          ? REGISTER_ACCOUNT
                          : "")
                    }
                    onChange={(event) => onChoose(preview, event.target.value)}
                  >
                    <option value="" disabled>
                      {t("desktop.ledger.import.account_choose")}
                    </option>
                    {fact.kind === "register" && preview.statement && (
                      <option value={REGISTER_ACCOUNT}>
                        {t("desktop.ledger.import.account_register", {
                          account: preview.statement.masked,
                        })}
                      </option>
                    )}
                    {accounts
                      .filter(
                        (account) => !preview.mismatched.includes(account.id),
                      )
                      .map((account) => (
                        <option key={account.id} value={account.id}>
                          {accountName(account.id)}
                        </option>
                      ))}
                    <option value={NO_ACCOUNT}>
                      {t("desktop.ledger.import.no_account")}
                    </option>
                  </NativeSelect>
                ) : (
                  <>
                    <span id={select} className="font-medium">
                      {t("desktop.ledger.import.no_account")}
                      {/* The reason is a fact of its own beside the choice,
                          with the separator facts take, so the two never
                          read as one word. */}
                      <span className="text-xs font-normal text-muted-foreground">
                        {factsGap(t)}
                        {t(`desktop.ledger.import.account_${fact.kind}`)}
                      </span>
                    </span>
                    {/* No registered account can take these rows, and none is
                        needed: they import without one. The door adds one, by
                        hand, among the own accounts. */}
                    <Button
                      variant="link"
                      size="xs"
                      aria-describedby={`${select}-add`}
                      onClick={onAddAccount}
                    >
                      {t("desktop.ledger.import.account_add")}
                    </Button>
                    <span
                      id={`${select}-add`}
                      className="text-xs text-muted-foreground"
                    >
                      {t("desktop.ledger.import.account_add_note")}
                    </span>
                  </>
                )}
                {fact.kind === "detected" && (
                  <span
                    id={`${select}-hint`}
                    className="text-xs text-muted-foreground"
                  >
                    {t("desktop.ledger.import.account_detected")}
                  </span>
                )}
                {preview.statement && (
                  <span
                    id={`${select}-names`}
                    className="text-xs text-muted-foreground"
                  >
                    {t("desktop.ledger.import.account_names", {
                      account: preview.statement.masked,
                    })}
                    {fact.kind === "register" &&
                      (choices[preview.file.token] ?? REGISTER_ACCOUNT) ===
                        REGISTER_ACCOUNT && (
                        <> {t("desktop.ledger.import.account_register_note")}</>
                      )}
                  </span>
                )}
              </div>
              {result.likely_duplicates > 0 && (
                <DuplicatesChip
                  t={t}
                  count={result.likely_duplicates}
                  shown={count(result.likely_duplicates)}
                />
              )}
              {result.diagnostics.map((diagnostic, at) => (
                <span key={at} className="text-sm text-muted-foreground">
                  {diagnosticText(t, diagnostic.message)}
                </span>
              ))}
              {result.mixed_number_formats.map((mixed) => (
                <span
                  key={mixed.file_index}
                  className="text-sm text-muted-foreground"
                >
                  {mixed.words}
                </span>
              ))}
              {!reading.has(preview.file.token) &&
                result.preview_files.map((file) => (
                  <PreviewRows
                    key={file.file_index}
                    t={t}
                    locale={locale}
                    rows={file.rows}
                  />
                ))}
            </FileRow>
          );
        })}
      </ul>
      {progressText && (
        <p role="status" className="flex items-center gap-2 text-sm">
          <Spinner />
          {progressText}
        </p>
      )}
    </>
  );
}

/** The documents' preview, which reads nothing before the import: the files
 * and what they will be added as. */
export function ImportPlainPreview({
  t,
  locale,
  files,
  direction,
}: {
  t: Translate;
  locale: string;
  files: PickedFile[];
  direction: InvoiceKind | null;
}) {
  return (
    <>
      <ul
        aria-label={t("desktop.ledger.import.files")}
        className="ledger-import-preview grid gap-1"
      >
        {files.map((file) => (
          <FileRow key={file.token} name={file.name}>
            {file.bytes !== null && (
              <span className="text-xs text-muted-foreground">
                {formatSize(locale, file.bytes)}
              </span>
            )}
          </FileRow>
        ))}
      </ul>
      <p className="text-sm text-muted-foreground">
        {t("desktop.ledger.import.documents_note", {
          kind: t(`desktop.ledger.import.kind_${direction}`),
        })}
      </p>
    </>
  );
}
