import { useEffect, useId, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { Spinner } from "@/components/ui/spinner";
import { Textarea } from "@/components/ui/textarea";
import type {
  InstallationActAnswer,
  InstallationPort,
} from "../../shell/installationHostContract";
import type {
  ActTone,
  FormValue,
  InstallationActOfferV1,
  InstallationCatalogue,
  InstallationFieldV1,
  InstallationOutcome,
} from "../../shell/installationContract";
import { useStrings } from "../../shell/strings";

/** Where one act stands in the dialog. */
type Stage =
  | { kind: "form" }
  | { kind: "running" }
  | { kind: "preview"; outcome: InstallationOutcome }
  | { kind: "handover"; code: string }
  | { kind: "settled"; outcome: InstallationOutcome }
  | { kind: "failed"; code: string | null };

type Catalogue =
  | { kind: "loading" }
  | { kind: "ready"; catalogue: InstallationCatalogue }
  | { kind: "failed" };

const TONE: Record<ActTone, "success" | "warning" | "danger"> = {
  success: "success",
  warning: "warning",
  error: "danger",
};

function failureCode(error: unknown): string | null {
  return error && typeof error === "object" && "code" in error
    ? String((error as { code: unknown }).code)
    : null;
}

function initialValues(
  offer: InstallationActOfferV1,
): Record<string, FormValue> {
  return Object.fromEntries(
    offer.fields.map((field) => [
      field.name,
      field.kind === "boolean"
        ? field.default === true
        : field.default === null
          ? ""
          : String(field.default),
    ]),
  );
}

/** One member of the act's form, drawn by its served kind. */
function FormField({
  field,
  value,
  invalid,
  onChange,
}: {
  field: InstallationFieldV1;
  value: FormValue;
  invalid: boolean;
  onChange: (value: FormValue) => void;
}) {
  const id = useId();
  const text = typeof value === "string" ? value : "";
  let control;
  if (field.kind === "boolean")
    control = (
      <Checkbox
        id={id}
        checked={value === true}
        onChange={(event) => onChange(event.target.checked)}
      />
    );
  else if (field.kind === "choice")
    control = (
      <NativeSelect
        id={id}
        value={text}
        aria-invalid={invalid}
        onChange={(event) => onChange(event.target.value)}
      >
        {!field.required && <option value="" />}
        {field.choices.map((choice) => (
          <option key={choice} value={choice}>
            {choice}
          </option>
        ))}
      </NativeSelect>
    );
  else if (field.kind === "json")
    control = (
      <Textarea
        id={id}
        value={text}
        aria-invalid={invalid}
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  else
    control = (
      <Input
        id={id}
        value={text}
        inputMode={field.kind === "integer" ? "numeric" : undefined}
        aria-invalid={invalid}
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  return (
    <Field data-installation-field={field.name}>
      <FieldLabel htmlFor={id}>{field.label}</FieldLabel>
      {control}
      {field.hint && <FieldDescription>{field.hint}</FieldDescription>}
    </Field>
  );
}

/** How an act settled or what it would do, in the served words. */
function Outcome({ outcome }: { outcome: InstallationOutcome }) {
  return (
    <div data-installation-outcome={outcome.stage} className="grid gap-2">
      <Alert tone={TONE[outcome.tone]} role="status">
        {outcome.status}
      </Alert>
      {outcome.refusal_words && (
        <p className="text-sm text-foreground">{outcome.refusal_words}</p>
      )}
      {outcome.lines.length > 0 && (
        <ul className="grid gap-1 text-sm">
          {outcome.lines.map((line, index) => (
            <li key={index}>{line}</li>
          ))}
        </ul>
      )}
      {outcome.table && (
        <table className="text-sm">
          <thead>
            <tr>
              {outcome.table.columns.map((column) => (
                <th key={column} className="pr-3 text-left font-medium">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {outcome.table.rows.map((row, index) => (
              <tr key={index}>
                {row.map((cell, column) => (
                  <td key={column} className="pr-3">
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** The runtime's installation acts, as the command line serves them: every
 * act of its table, its form, its preview, its confirmation and how it
 * settled, all in the served words. */
export function InstallationDialog({
  open,
  onOpenChange,
  installation,
  language,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  installation: InstallationPort;
  language: string;
}) {
  const t = useStrings();
  const [catalogue, setCatalogue] = useState<Catalogue>({ kind: "loading" });
  const [chosen, setChosen] = useState<InstallationActOfferV1 | null>(null);
  const [values, setValues] = useState<Record<string, FormValue>>({});
  const [passphrase, setPassphrase] = useState("");
  const [copy, setCopy] = useState("");
  const [stage, setStage] = useState<Stage>({ kind: "form" });
  const passphraseId = useId();
  const copyId = useId();

  useEffect(() => {
    if (!open) return;
    let current = true;
    setCatalogue({ kind: "loading" });
    installation.catalogue(language).then(
      (served) => current && setCatalogue({ kind: "ready", catalogue: served }),
      () => current && setCatalogue({ kind: "failed" }),
    );
    return () => {
      current = false;
    };
  }, [open, installation, language]);

  const choose = (offer: InstallationActOfferV1) => {
    setChosen(offer);
    setValues(initialValues(offer));
    setPassphrase("");
    setCopy("");
    setStage({ kind: "form" });
  };

  const answered = (answer: InstallationActAnswer) => {
    if (answer.kind === "handover") {
      setCopy("");
      setStage({ kind: "handover", code: answer.recoveryCode });
      return;
    }
    const outcome = answer.outcome;
    if (outcome.stage !== "preview") setPassphrase("");
    setStage(
      outcome.stage === "preview"
        ? { kind: "preview", outcome }
        : { kind: "settled", outcome },
    );
  };

  const run = (confirmed: boolean) => {
    if (!chosen) return;
    setStage({ kind: "running" });
    installation
      .run({
        act: chosen.act,
        confirmed,
        handsOver: chosen.delivers_secret,
        language,
        document: {
          form: JSON.stringify(values),
          passphrase: chosen.takes_passphrase ? passphrase : "",
        },
      })
      .then(answered, (error: unknown) => {
        setPassphrase("");
        setStage({ kind: "failed", code: failureCode(error) });
      });
  };

  const readBack = (accepted: boolean) => {
    setStage({ kind: "running" });
    installation
      .readBack(accepted ? copy : null)
      .then(answered, (error: unknown) =>
        setStage({ kind: "failed", code: failureCode(error) }),
      )
      .finally(() => setCopy(""));
  };

  const words = catalogue.kind === "ready" ? catalogue.catalogue.words : null;
  const invalid = new Set(
    stage.kind === "settled"
      ? stage.outcome.invalid_fields.map((field) => field.name)
      : [],
  );
  const busy = stage.kind === "running";
  const missingPassphrase =
    chosen !== null && chosen.takes_passphrase && passphrase === "";

  return (
    // A running act settles first, and a handed-out code is copied or
    // declined first: the helper waits for one of them.
    <Dialog
      open={open}
      onOpenChange={(next) =>
        !busy && stage.kind !== "handover" && onOpenChange(next)
      }
    >
      <DialogContent
        data-installation
        className="installation grid-rows-[auto_minmax(0,1fr)_auto] overflow-hidden"
        closeLabel={words?.close ?? t("desktop.about.close")}
      >
        <DialogHeader>
          <DialogTitle>
            {words?.title ?? t("navigation.view.installation.label")}
          </DialogTitle>
          <DialogDescription>{words?.intro}</DialogDescription>
        </DialogHeader>
        <div className="grid min-h-0 gap-4 overflow-y-auto pr-1 md:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
          {catalogue.kind === "loading" && (
            <p role="status" aria-busy="true">
              <Spinner />
            </p>
          )}
          {catalogue.kind === "failed" && (
            <Alert tone="danger" role="alert">
              {t("desktop.host.failed")}
            </Alert>
          )}
          {catalogue.kind === "ready" && (
            <nav className="grid content-start gap-3">
              {catalogue.catalogue.families.map((family) => (
                <section key={family.family} className="grid gap-1">
                  <h3 className="text-sm font-medium text-muted-foreground">
                    {family.label}
                  </h3>
                  {family.acts.map((offer) => (
                    <Button
                      key={offer.act}
                      data-installation-act={offer.act}
                      variant={
                        chosen?.act === offer.act ? "secondary" : "ghost"
                      }
                      size="sm"
                      className="justify-start"
                      aria-pressed={chosen?.act === offer.act}
                      disabled={busy}
                      title={offer.summary}
                      onClick={() => choose(offer)}
                    >
                      {offer.label}
                    </Button>
                  ))}
                </section>
              ))}
            </nav>
          )}
          {words && chosen && (
            <section className="grid content-start gap-3">
              <h3 className="font-medium">{chosen.label}</h3>
              <p className="text-sm text-muted-foreground">{chosen.summary}</p>
              <p className="text-sm text-muted-foreground">{chosen.effect}</p>
              {chosen.fields.map((field) => (
                <FormField
                  key={field.name}
                  field={field}
                  value={values[field.name] ?? ""}
                  invalid={invalid.has(field.name)}
                  onChange={(value) =>
                    setValues((current) => ({
                      ...current,
                      [field.name]: value,
                    }))
                  }
                />
              ))}
              {chosen.takes_passphrase && (
                <Field>
                  <FieldLabel htmlFor={passphraseId}>
                    {words.passphrase_label}
                  </FieldLabel>
                  <Input
                    id={passphraseId}
                    type="password"
                    autoComplete="current-password"
                    value={passphrase}
                    onChange={(event) => setPassphrase(event.target.value)}
                  />
                  {missingPassphrase && (
                    <FieldDescription>
                      {words.passphrase_required}
                    </FieldDescription>
                  )}
                </Field>
              )}
              {stage.kind === "running" && (
                <p role="status" className="flex items-center gap-2 text-sm">
                  <Spinner />
                  {words.progress}
                </p>
              )}
              {stage.kind === "failed" && (
                <Alert tone="danger" role="alert">
                  {t("desktop.error.internal")}
                  {stage.code && (
                    <code data-installation-failure className="ml-2">
                      {stage.code}
                    </code>
                  )}
                </Alert>
              )}
              {(stage.kind === "preview" || stage.kind === "settled") && (
                <Outcome outcome={stage.outcome} />
              )}
              {stage.kind === "preview" && (
                <div data-installation-confirm className="grid gap-2">
                  <p className="text-sm font-medium">{chosen.confirm_title}</p>
                  <p className="text-sm">{words.confirm_question}</p>
                  <div className="flex gap-2">
                    <Button
                      size="sm"
                      variant="destructive"
                      onClick={() => run(true)}
                    >
                      {words.confirm_accept}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setPassphrase("");
                        setStage({ kind: "form" });
                      }}
                    >
                      {words.confirm_cancel}
                    </Button>
                  </div>
                </div>
              )}
              {stage.kind === "handover" && (
                <div data-installation-handover className="grid gap-2">
                  <p className="text-sm font-medium">
                    {words.recovery_heading}
                  </p>
                  <p
                    data-installation-recovery-code
                    className="font-mono text-base select-all"
                  >
                    {stage.code}
                  </p>
                  <Alert tone="warning">{words.recovery_warning}</Alert>
                  <Field>
                    <FieldLabel htmlFor={copyId}>
                      {words.recovery_prompt}
                    </FieldLabel>
                    <Input
                      id={copyId}
                      autoComplete="off"
                      spellCheck={false}
                      value={copy}
                      onChange={(event) => setCopy(event.target.value)}
                    />
                  </Field>
                  <div className="flex gap-2">
                    <Button
                      size="sm"
                      disabled={copy === ""}
                      onClick={() => readBack(true)}
                    >
                      {words.recovery_confirm}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => readBack(false)}
                    >
                      {words.recovery_cancel}
                    </Button>
                  </div>
                </div>
              )}
            </section>
          )}
        </div>
        <DialogFooter>
          {words &&
            chosen &&
            stage.kind !== "handover" &&
            stage.kind !== "preview" && (
              <Button
                data-installation-run
                size="sm"
                disabled={busy || missingPassphrase}
                onClick={() => run(false)}
              >
                {words.run}
              </Button>
            )}
          <Button
            variant="outline"
            size="sm"
            disabled={busy || stage.kind === "handover"}
            onClick={() => onOpenChange(false)}
          >
            {words?.close ?? t("desktop.about.close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
