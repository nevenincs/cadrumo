import { useId, useLayoutEffect, useRef } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { Spinner } from "@/components/ui/spinner";
import { Textarea } from "@/components/ui/textarea";
import type {
  FormValue,
  InstallationFieldV1,
  InstallationWordsV1,
} from "../../shell/installationContract";
import type { InstallationPickedFile } from "../../shell/installationHostContract";
import { useSettingsDestination } from "../../shell/SettingsContext";
import type { SettingsNavigation } from "../../shell/settingsNavigation";
import type { InstallationController } from "../../shell/useInstallation";
import { useStrings } from "../../shell/strings";
import { InstallationOutcomeView } from "./InstallationOutcome";

function FileField({
  field,
  words,
  chosen,
  failed,
  onPick,
}: {
  field: InstallationFieldV1;
  words: InstallationWordsV1;
  chosen: InstallationPickedFile | null;
  failed: boolean;
  onPick: (folder?: boolean) => void;
}) {
  const t = useStrings();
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
          onClick={() => onPick()}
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
            onClick={() => onPick(true)}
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

/** The single installation form body; its controller survives task-surface remounts. */
export function InstallationContent({
  controller,
  onClose,
  navigation: suppliedNavigation,
}: {
  controller: InstallationController;
  onClose: () => void;
  navigation?: SettingsNavigation | null;
}) {
  const t = useStrings();
  const inheritedNavigation = useSettingsDestination();
  const navigation = suppliedNavigation ?? inheritedNavigation;
  const content = useRef<HTMLDivElement>(null);
  const live = useRef(controller);
  live.current = controller;
  const {
    catalogue,
    chosen,
    values,
    files,
    passphrase,
    copy,
    stage,
    words,
    busy,
    choose,
    setPassphrase,
    setCopy,
    readBack,
    openDoor,
  } = controller;
  const passphraseId = useId();
  const copyId = useId();
  const invalid = new Set(
    stage.kind === "settled"
      ? stage.outcome.invalid_fields.map((field) => field.name)
      : [],
  );
  const missingPassphrase =
    chosen !== null && chosen.takes_passphrase && passphrase === "";
  useLayoutEffect(() => {
    if (!navigation) return;
    const pending = new Set<() => void>();
    const unregister = navigation.registerReveal(
      "installation",
      null,
      (item) => {
        const root = content.current;
        const view = root?.ownerDocument.defaultView;
        if (!root || !view || !item.startsWith("installation:")) return null;
        const act = item.slice("installation:".length);
        return new Promise<HTMLElement | null>((resolve) => {
          let selected = false;
          const observer = new view.MutationObserver(check);
          const finish = (target: HTMLElement | null) => {
            observer.disconnect();
            pending.delete(cancel);
            resolve(target);
          };
          const cancel = () => finish(null);
          function check() {
            const held = live.current;
            if (
              held.catalogue.kind === "failed" ||
              held.catalogue.kind === "unavailable"
            )
              return finish(null);
            if (held.catalogue.kind !== "ready") return;
            if (!selected) {
              selected = true;
              if (!held.selectAct(act)) return finish(null);
            }
            const form = [
              ...root!.querySelectorAll<HTMLElement>(
                "[data-installation-chosen]",
              ),
            ].find((node) => node.dataset.installationChosen === act);
            if (form)
              finish(
                form.querySelector<HTMLElement>(
                  "input:not(:disabled), select:not(:disabled), textarea:not(:disabled), button:not(:disabled), h3",
                ) ?? form,
              );
          }
          pending.add(cancel);
          observer.observe(root, {
            childList: true,
            subtree: true,
            attributes: true,
          });
          check();
        });
      },
    );
    return () => {
      unregister();
      for (const cancel of pending) cancel();
    };
  }, [navigation]);
  return (
    <div
      ref={content}
      data-installation
      data-installation-state={catalogue.kind}
      className="installation grid min-h-0 min-w-0 gap-4"
    >
      {words?.intro && (
        <p className="text-sm text-muted-foreground">{words.intro}</p>
      )}
      <div className="grid min-w-0 gap-4">
        {(catalogue.kind === "loading" || catalogue.kind === "idle") && (
          <p role="status" aria-busy="true">
            <Spinner />
          </p>
        )}
        {(controller.catalogueFailed ||
          catalogue.kind === "failed" ||
          catalogue.kind === "unavailable") && (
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
                    className="h-auto min-h-control-sm min-w-0 justify-start py-1 text-left whitespace-normal wrap-anywhere"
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
            <h3 tabIndex={-1} className="font-medium">
              {chosen.label}
            </h3>
            <p className="text-sm text-muted-foreground">{chosen.summary}</p>
            <p className="text-sm text-muted-foreground">{chosen.effect}</p>
            {chosen.fields.map((field) =>
              field.kind === "path" ? (
                <FileField
                  key={field.name}
                  field={field}
                  words={words}
                  chosen={files[field.name] ?? null}
                  failed={controller.fileFailures.has(field.name)}
                  onPick={(folder) => controller.pick(field, folder)}
                />
              ) : (
                <FormField
                  key={field.name}
                  field={field}
                  value={values[field.name] ?? ""}
                  invalid={invalid.has(field.name)}
                  onChange={(value) =>
                    controller.changeValue(field.name, value)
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
                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    variant="destructive"
                    onClick={() => controller.run(true)}
                  >
                    {words.confirm_accept}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={controller.cancelPreview}
                  >
                    {words.confirm_cancel}
                  </Button>
                </div>
              </div>
            )}
            {stage.kind === "handover" && (
              <div data-installation-handover className="grid gap-2">
                <p className="text-sm font-medium">{words.recovery_heading}</p>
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
                <div className="flex flex-wrap gap-2">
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
      <div className="flex flex-wrap justify-end gap-2">
        {words &&
          chosen &&
          stage.kind !== "handover" &&
          stage.kind !== "preview" && (
            <Button
              data-installation-run
              size="sm"
              disabled={busy || missingPassphrase}
              onClick={() => controller.run()}
            >
              {words.run}
            </Button>
          )}
        <Button
          data-installation-back
          variant="outline"
          size="sm"
          disabled={busy || stage.kind === "handover"}
          onClick={() => {
            if (controller.back() === "close") onClose();
          }}
        >
          {words?.close ?? t("desktop.about.close")}
        </Button>
      </div>
    </div>
  );
}
