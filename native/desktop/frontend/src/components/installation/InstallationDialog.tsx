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
  FormValue,
  InstallationActOfferV1,
  InstallationCatalogue,
  InstallationFieldV1,
  InstallationOutcome,
  InstallationResultDoorV1,
  InstallationWordsV1,
} from "../../shell/installationContract";
import { useStrings } from "../../shell/strings";
import { InstallationOutcomeView } from "./InstallationOutcome";

/** Where one act stands in the dialog. */
type Stage =
  | { kind: "form" }
  | { kind: "running" }
  | { kind: "preview"; outcome: InstallationOutcome }
  | { kind: "handover"; code: string }
  | { kind: "settled"; outcome: InstallationOutcome }
  | { kind: "failed" };

type Catalogue =
  | { kind: "loading" }
  | { kind: "ready"; catalogue: InstallationCatalogue }
  | { kind: "failed" };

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

/** A file the person chose for a field that reads one: the path the form
 * carries and the name the field shows. */
type ChosenFile = { path: string; name: string };

/** A field whose file the person chooses in the system's dialog; the field
 * shows the chosen file's name, never its path. */
function FileField({
  field,
  words,
  chosen,
  installation,
  onChosen,
}: {
  field: InstallationFieldV1;
  words: InstallationWordsV1;
  chosen: ChosenFile | null;
  installation: InstallationPort;
  onChosen: (file: ChosenFile) => void;
}) {
  const t = useStrings();
  const [failed, setFailed] = useState(false);
  const settle = (picking: Promise<ChosenFile | null>) => {
    setFailed(false);
    picking.then(
      (picked) => picked && onChosen(picked),
      () => setFailed(true),
    );
  };
  const choose = () =>
    settle(
      installation.pickFile(
        words.file_filter,
        field.file_kinds.length > 0 ? field.file_kinds : null,
      ),
    );
  // An act that reads a backup folder as well as a file is offered both choosers.
  const chooseFolder = () => settle(installation.pickFolder());
  return (
    <Field data-installation-field={field.name}>
      <FieldLabel>{field.label}</FieldLabel>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          size="sm"
          variant="outline"
          data-installation-choose-file
          aria-label={`${field.label}: ${chosen ? words.change_file : words.choose_file}`}
          onClick={choose}
        >
          {chosen ? words.change_file : words.choose_file}
        </Button>
        {field.accepts_folder && (
          <Button
            type="button"
            size="sm"
            variant="outline"
            data-installation-choose-folder
            aria-label={`${field.label}: ${words.choose_folder}`}
            onClick={chooseFolder}
          >
            {words.choose_folder}
          </Button>
        )}
        {chosen && <span data-installation-file-name>{chosen.name}</span>}
      </div>
      {failed && (
        <FieldDescription role="alert">
          {t("desktop.host.failed")}
        </FieldDescription>
      )}
    </Field>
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
        value={
          text === "" && !field.empty_choice
            ? (field.choices[0]?.value ?? "")
            : text
        }
        aria-invalid={invalid}
        onChange={(event) => onChange(event.target.value)}
      >
        {field.empty_choice && <option value="">{field.empty_choice}</option>}
        {field.choices.map((choice) => (
          <option key={choice.value} value={choice.value}>
            {choice.label}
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

/** A choice the person left at its first option sends that option: an
 * optional choice offers its empty option only when the catalogue names what
 * leaving it unset means. */
function chosenValues(
  offer: InstallationActOfferV1,
  values: Record<string, FormValue>,
): Record<string, FormValue> {
  const sent = { ...values };
  for (const field of offer.fields)
    if (field.kind === "choice" && !field.empty_choice && !sent[field.name])
      sent[field.name] = field.choices[0]?.value ?? "";
  return sent;
}

/** The runtime's installation acts, as the command line serves them: the
 * list of acts, then one act at a time with its form, its preview, its
 * confirmation and how it settled, all in the served words. "Volver" leads
 * from an act back to the list, and from the list out of the dialog. */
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
  const [files, setFiles] = useState<Record<string, ChosenFile>>({});
  const [passphrase, setPassphrase] = useState("");
  const [copy, setCopy] = useState("");
  const [stage, setStage] = useState<Stage>({ kind: "form" });
  const passphraseId = useId();
  const copyId = useId();

  // Each opening starts at the list: the last act and its outcome belong to
  // the visit that ran it.
  useEffect(() => {
    if (!open) return;
    let current = true;
    setChosen(null);
    setStage({ kind: "form" });
    setPassphrase("");
    setCopy("");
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
    setFiles({});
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

  const run = (
    offer: InstallationActOfferV1,
    form: Record<string, FormValue>,
    confirmed: boolean,
  ) => {
    setStage({ kind: "running" });
    installation
      .run({
        act: offer.act,
        confirmed,
        handsOver: offer.delivers_secret,
        language,
        document: {
          form: JSON.stringify(chosenValues(offer, form)),
          passphrase: offer.takes_passphrase ? passphrase : "",
        },
      })
      .then(answered, () => {
        setPassphrase("");
        setStage({ kind: "failed" });
      });
  };

  const readBack = (accepted: boolean) => {
    setStage({ kind: "running" });
    installation
      .readBack(accepted ? copy : null)
      .then(answered, () => setStage({ kind: "failed" }))
      .finally(() => setCopy(""));
  };

  const offers =
    catalogue.kind === "ready"
      ? catalogue.catalogue.families.flatMap((family) => family.acts)
      : [];
  // A door opens the act it names; a read with nothing to fill in runs at once.
  const openDoor = (door: InstallationResultDoorV1) => {
    if (door.kind === "reveal_logs") {
      void installation.revealLogs().catch(() => setStage({ kind: "failed" }));
      return;
    }
    const offer = offers.find((each) => each.act === door.act);
    if (!offer) return;
    choose(offer);
    if (
      offer.reads_only &&
      !offer.takes_passphrase &&
      offer.fields.every((field) => !field.required)
    )
      run(offer, initialValues(offer), false);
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
  const back = () => {
    if (chosen) {
      setChosen(null);
      setPassphrase("");
      setStage({ kind: "form" });
    } else onOpenChange(false);
  };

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
        windowName="installation"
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
        <div className="grid min-h-0 gap-4 overflow-y-auto pr-1">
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
          {catalogue.kind === "ready" && !chosen && (
            <nav data-installation-list className="grid content-start gap-3">
              {catalogue.catalogue.families.map((family) => (
                <section key={family.family} className="grid gap-1">
                  <h3 className="text-sm font-medium text-muted-foreground">
                    {family.label}
                  </h3>
                  {family.acts.map((offer) => (
                    <Button
                      key={offer.act}
                      data-installation-act={offer.act}
                      variant="ghost"
                      size="sm"
                      className="justify-start"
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
            <section
              data-installation-chosen={chosen.act}
              className="grid content-start gap-3"
            >
              <h3 className="font-medium">{chosen.label}</h3>
              <p className="text-sm text-muted-foreground">{chosen.summary}</p>
              <p className="text-sm text-muted-foreground">{chosen.effect}</p>
              {chosen.fields.map((field) =>
                field.kind === "path" ? (
                  <FileField
                    key={field.name}
                    field={field}
                    words={words}
                    chosen={files[field.name] ?? null}
                    installation={installation}
                    onChosen={(file) => {
                      setFiles((current) => ({
                        ...current,
                        [field.name]: file,
                      }));
                      setValues((current) => ({
                        ...current,
                        [field.name]: file.path,
                      }));
                    }}
                  />
                ) : (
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
                ),
              )}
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
                </Alert>
              )}
              {(stage.kind === "preview" || stage.kind === "settled") && (
                <InstallationOutcomeView
                  outcome={stage.outcome}
                  onDoor={openDoor}
                />
              )}
              {stage.kind === "preview" && (
                <div data-installation-confirm className="grid gap-2">
                  <p className="text-sm font-medium">{chosen.confirm_title}</p>
                  <p className="text-sm">{words.confirm_question}</p>
                  <div className="flex gap-2">
                    <Button
                      size="sm"
                      variant="destructive"
                      onClick={() => run(chosen, values, true)}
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
                onClick={() => run(chosen, values, false)}
              >
                {words.run}
              </Button>
            )}
          <Button
            data-installation-back
            variant="outline"
            size="sm"
            disabled={busy || stage.kind === "handover"}
            onClick={back}
          >
            {words?.close ?? t("desktop.about.close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
