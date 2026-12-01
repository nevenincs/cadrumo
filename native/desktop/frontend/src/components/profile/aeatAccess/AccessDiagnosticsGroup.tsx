import { useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio";
import { formatTime } from "../../../shared/dateFormats";
import type {
  AeatRead,
  AuthDiagnosticOutcome,
} from "../../../shell/aeatAccess";
import type {
  AuthDiagnosticPhoneState,
  AuthDiagnosticRow,
} from "../../../shell/aeatAccessContract";
import { SOURCE_LOCALE, useStrings } from "../../../shell/strings";
import { AccessGroup, ReadPending, Refused, Said } from "./AccessParts";

/** The words of each phone state, in the order the person is asked. */
const PHONE_WORDS: Record<AuthDiagnosticPhoneState, string> = {
  app_prompted_and_accepted:
    "desktop.profile.aeat.diagnostics.phone.app_prompted_and_accepted",
  app_prompted_not_accepted:
    "desktop.profile.aeat.diagnostics.phone.app_prompted_not_accepted",
  app_did_not_prompt:
    "desktop.profile.aeat.diagnostics.phone.app_did_not_prompt",
  operator_did_not_check:
    "desktop.profile.aeat.diagnostics.phone.operator_did_not_check",
};

const PHONE_STATES = Object.keys(PHONE_WORDS) as AuthDiagnosticPhoneState[];

function ReportForm({
  pending,
  onReport,
  onCancel,
}: {
  pending: boolean;
  onReport(state: AuthDiagnosticPhoneState): void;
  onCancel(): void;
}) {
  const t = useStrings();
  const askId = useId();
  const [state, setState] = useState<AuthDiagnosticPhoneState | "">("");
  const [told, setTold] = useState(false);
  const send = (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    if (state === "") {
      setTold(true);
      return;
    }
    onReport(state);
  };
  return (
    <form
      className="grid gap-2 rounded-md border bg-chrome px-3 py-3"
      onSubmit={send}
    >
      <p id={askId} className="text-sm font-medium text-foreground">
        {t("desktop.profile.aeat.diagnostics.ask")}
      </p>
      <RadioGroup
        aria-labelledby={askId}
        value={state}
        disabled={pending}
        onValueChange={(value) => {
          setState(value as AuthDiagnosticPhoneState);
          setTold(false);
        }}
      >
        {PHONE_STATES.map((token) => (
          <label key={token} className="flex items-center gap-2 text-sm">
            <RadioGroupItem value={token} />
            {t(PHONE_WORDS[token])}
          </label>
        ))}
      </RadioGroup>
      {told && (
        <p role="alert" className="text-sm text-destructive">
          {t("desktop.profile.aeat.diagnostics.choose")}
        </p>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={pending}
          onClick={onCancel}
        >
          {t("desktop.profile.cancel")}
        </Button>
        <Button type="submit" size="sm" pending={pending}>
          {t("desktop.profile.aeat.diagnostics.record")}
        </Button>
      </div>
    </form>
  );
}

function DiagnosticRow({
  row,
  busy,
  locked,
  outcome,
  onReport,
  onRefresh,
}: {
  row: AuthDiagnosticRow;
  busy: boolean;
  locked: boolean;
  outcome: AuthDiagnosticOutcome | null;
  /** Absent for a record kept without an id, which cannot be reported on. */
  onReport?(state: AuthDiagnosticPhoneState): void;
  onRefresh(): void;
}) {
  const t = useStrings();
  const titleId = useId();
  const [asking, setAsking] = useState(false);
  const locale = t.locale ?? SOURCE_LOCALE;
  const ended = outcome?.outcome;
  return (
    <li
      aria-labelledby={titleId}
      className="grid gap-2 border-b py-3 last:border-b-0"
    >
      <h4 id={titleId} className="font-medium text-foreground">
        {t("desktop.profile.aeat.diagnostics.captured", {
          date: formatTime(locale, row.captured_at),
        })}
      </h4>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 text-sm">
        <dt className="text-muted-foreground">
          {t("desktop.profile.aeat.diagnostics.reason")}
        </dt>
        <dd className="text-foreground">
          {row.reason_words ?? <span className="font-mono">{row.reason}</span>}
        </dd>
        <dt className="text-muted-foreground">
          {t("desktop.profile.aeat.diagnostics.kept")}
        </dt>
        <dd className="text-foreground">
          {t(
            row.html_captured || row.screenshot_captured
              ? "desktop.profile.aeat.diagnostics.kept_page"
              : "desktop.profile.aeat.diagnostics.kept_none",
          )}
        </dd>
        <dt className="text-muted-foreground">
          {t("desktop.profile.aeat.diagnostics.phone_label")}
        </dt>
        <dd className="text-foreground">
          {row.phone_state
            ? t(
                row.phone_state_source === "aeat_authenticated_landing"
                  ? "desktop.profile.aeat.diagnostics.phone_seen"
                  : "desktop.profile.aeat.diagnostics.phone_reported",
                { state: t(PHONE_WORDS[row.phone_state]) },
              )
            : t("desktop.profile.aeat.diagnostics.phone_none")}
        </dd>
      </dl>
      {ended?.kind === "completed" && (
        <Said tone="success">
          {t("desktop.profile.aeat.diagnostics.recorded", {
            state: t(PHONE_WORDS[ended.result.phone_state]),
            date: formatTime(locale, ended.result.reported_at),
          })}
        </Said>
      )}
      {ended?.kind === "refused" && (
        <Refused code={ended.code} words={ended.words} />
      )}
      {ended?.kind === "unknown" && (
        <Said tone="warning" onRefresh={onRefresh}>
          {t("desktop.profile.aeat.access.unknown")}
        </Said>
      )}
      {!onReport ? null : asking ? (
        <ReportForm
          pending={busy}
          onCancel={() => setAsking(false)}
          onReport={(state) => {
            setAsking(false);
            onReport(state);
          }}
        />
      ) : (
        <div>
          <Button
            variant="outline"
            size="sm"
            disabled={locked && !busy}
            pending={busy}
            onClick={() => setAsking(true)}
          >
            {t(
              row.phone_state
                ? "desktop.profile.aeat.diagnostics.report_again"
                : "desktop.profile.aeat.diagnostics.report",
            )}
          </Button>
        </div>
      )}
    </li>
  );
}

/**
 * The records Cadrumo kept of AEAT sign-ins that did not finish, redacted,
 * newest first as served, and the person's way to add what their phone showed
 * to one of them. A record is local: nothing here is sent anywhere.
 */
export function AccessDiagnosticsGroup({
  diagnostics,
  busy = null,
  outcome = null,
  onReport,
  onRefresh,
}: {
  /** `auth.local-read` kind `diagnostics_list`, its rows as served. */
  diagnostics: AeatRead<readonly AuthDiagnosticRow[]>;
  /** The record whose report is awaited. */
  busy?: string | null;
  /** How the last report ended. */
  outcome?: AuthDiagnosticOutcome | null;
  onReport(diagnosticId: string, state: AuthDiagnosticPhoneState): void;
  onRefresh(): void;
}) {
  const t = useStrings();
  const rows = diagnostics.kind === "known" ? diagnostics.value : null;
  return (
    <AccessGroup
      title={t("desktop.profile.aeat.diagnostics.title")}
      lead={t("desktop.profile.aeat.diagnostics.lead")}
    >
      <ReadPending read={diagnostics} onRefresh={onRefresh} />
      {rows &&
        (rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {t("desktop.profile.aeat.diagnostics.empty")}
          </p>
        ) : (
          <ul className="grid">
            {rows.map((row, index) => {
              const id = row.diagnostic_id;
              return (
                <DiagnosticRow
                  key={id ?? `unnamed-${index}`}
                  row={row}
                  busy={id !== null && busy === id}
                  locked={busy !== null}
                  outcome={
                    id !== null && outcome?.diagnostic_id === id
                      ? outcome
                      : null
                  }
                  onReport={
                    id === null ? undefined : (state) => onReport(id, state)
                  }
                  onRefresh={onRefresh}
                />
              );
            })}
          </ul>
        ))}
    </AccessGroup>
  );
}
