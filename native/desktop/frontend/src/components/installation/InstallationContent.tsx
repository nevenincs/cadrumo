import { useId, useLayoutEffect, useRef, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Icon } from "@/components/ui/icon";
import { NativeSelect } from "@/components/ui/native-select";
import { Spinner } from "@/components/ui/spinner";
import { Textarea } from "@/components/ui/textarea";
import type {
  FormValue,
  InstallationActOfferV1,
  InstallationFieldV1,
  InstallationWordsV1,
} from "../../shell/installationContract";
import {
  installationOffersDoor,
  installationWords,
  isInstallationDeveloperAction,
  isInstallationUserAction,
  type InstallationUserSection,
} from "../../shell/installationPresentation";
import type { InstallationPickedFile } from "../../shell/installationHostContract";
import type {
  InstallationController,
  InstallationStage,
} from "../../shell/useInstallation";
import { useStrings } from "../../shell/strings";
import {
  AdvancedSettingRow,
  DangerSettingButton,
} from "../settings/AdvancedSettingRow";
import { InstallationOutcomeView } from "./InstallationOutcome";

function FileField({
  field,
  label = field.label,
  words,
  chosen,
  failed,
  onPick,
}: {
  field: InstallationFieldV1;
  label?: string;
  words: InstallationWordsV1;
  chosen: InstallationPickedFile | null;
  failed: boolean;
  onPick: (folder?: boolean) => void;
}) {
  const t = useStrings();
  return (
    <Field data-installation-field={field.name}>
      <FieldLabel>{label}</FieldLabel>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          size="sm"
          variant="outline"
          data-installation-choose-file
          aria-label={`${label}: ${chosen ? words.change_file : words.choose_file}`}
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
            aria-label={`${label}: ${words.choose_folder}`}
            onClick={() => onPick(true)}
          >
            {words.choose_folder}
          </Button>
        )}
        {chosen && (
          <span data-installation-file-name className="min-w-0 wrap-anywhere">
            {chosen.name}
          </span>
        )}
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
        required={field.required}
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
        required={field.required}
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
        required={field.required}
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  return (
    <Field data-installation-field={field.name}>
      <FieldLabel htmlFor={id}>{field.label}</FieldLabel>
      {control}
    </Field>
  );
}

function InstallationRow({
  offer,
  controller,
  words,
  development,
}: {
  offer: InstallationActOfferV1;
  controller: InstallationController;
  words: InstallationWordsV1;
  development: boolean;
}) {
  const t = useStrings();
  const { label, help, action: actionLabel } = installationWords(offer, t);
  const { values, files, fileFailures, passphrase, copy, stage } =
    controller.formFor(offer);
  const fieldsId = useId();
  const resultId = useId();
  const passphraseId = useId();
  const copyId = useId();
  const result = useRef<HTMLDivElement>(null);
  const [collapsedStage, setCollapsedStage] =
    useState<InstallationStage | null>(null);
  const destructive =
    offer.settings_section === "danger-zone" && !offer.reads_only;
  const hasFields = offer.fields.length > 0 || offer.takes_passphrase;
  const readsOnExpand = offer.reads_only && !hasFields;
  const expanded = stage.kind !== "form" && collapsedStage !== stage;
  const missingPassphrase = offer.takes_passphrase && passphrase === "";
  const missingInput = offer.fields.some(
    (field) =>
      field.required &&
      values[field.name] === "" &&
      !(field.kind === "choice" && !field.empty_choice && field.choices.length),
  );
  const disabled = controller.blocked || missingPassphrase || missingInput;
  const reviewing = stage.kind === "preview";
  const running = stage.kind === "running";
  const invalid = new Set(
    stage.kind === "settled"
      ? stage.outcome.invalid_fields.map((field) => field.name)
      : [],
  );
  const action = offer.asks_confirmation
    ? t("desktop.settings.review_action")
    : (actionLabel ?? label);
  const toggleResult = () => {
    if (
      readsOnExpand &&
      (stage.kind === "form" || (!expanded && stage.kind === "failed"))
    ) {
      controller.run(offer);
      return;
    }
    setCollapsedStage(expanded ? stage : null);
  };
  useLayoutEffect(() => {
    if (stage.kind !== "preview" && stage.kind !== "handover") return;
    result.current?.focus();
  }, [stage.kind]);

  return (
    <AdvancedSettingRow
      label={label}
      help={
        <div className="grid gap-2">
          <p>{help}</p>
          {offer.fields.some((field) => field.hint) && (
            <dl className="grid gap-2">
              {offer.fields.map((field) =>
                field.hint ? (
                  <div key={field.name}>
                    <dt className="font-medium">{field.label}</dt>
                    <dd>{field.hint}</dd>
                  </div>
                ) : null,
              )}
            </dl>
          )}
        </div>
      }
      data-settings-item={`installation:${offer.act}`}
      data-installation-row={offer.act}
      tabIndex={-1}
      actions={
        <>
          {destructive && (
            <Badge variant="danger">
              {t("desktop.settings.destructive_action")}
            </Badge>
          )}
          {(readsOnExpand || stage.kind === "settled") && (
            <Button
              data-settings-focus={readsOnExpand || undefined}
              data-installation-act={readsOnExpand ? offer.act : undefined}
              variant="ghost"
              size="icon-sm"
              aria-label={t("desktop.settings.result_details", {
                name: label,
              })}
              aria-expanded={expanded}
              aria-controls={resultId}
              pending={readsOnExpand && running}
              disabled={!running && controller.blocked}
              onClick={toggleResult}
            >
              {!running && <Icon name={expanded ? "chevronDown" : "forward"} />}
            </Button>
          )}
          {destructive && !offer.asks_confirmation && (
            <DangerSettingButton
              label={label}
              confirmLabel={label}
              warning={help}
              disabled={disabled}
              pending={running}
              onConfirm={() => controller.run(offer)}
              actionProps={{
                "data-settings-focus": true,
                "data-installation-act": offer.act,
                "data-installation-run": true,
              }}
            />
          )}
          {!readsOnExpand && (!destructive || offer.asks_confirmation) && (
            <Button
              data-settings-focus
              data-installation-act={offer.act}
              data-installation-run
              aria-label={action === label ? action : `${action}: ${label}`}
              aria-controls={
                hasFields && stage.kind !== "handover" ? fieldsId : undefined
              }
              variant={
                destructive && !offer.asks_confirmation
                  ? "destructive"
                  : "outline"
              }
              size="sm"
              pending={running}
              disabled={reviewing || (!running && disabled)}
              onClick={() => controller.run(offer)}
            >
              {action}
            </Button>
          )}
        </>
      }
    >
      {destructive && <p className="text-sm text-muted-foreground">{help}</p>}
      {hasFields && stage.kind !== "handover" && (
        <fieldset
          id={fieldsId}
          aria-label={label}
          className="grid min-w-0 grid-cols-2 gap-3 border-t border-border pt-3 settings-narrow:grid-cols-1"
          disabled={controller.blocked || reviewing}
        >
          {offer.fields.map((field) =>
            field.kind === "path" ? (
              <FileField
                key={field.name}
                field={field}
                label={
                  offer.act === "archive_inspect"
                    ? t("desktop.settings.archive_file_filter")
                    : undefined
                }
                words={words}
                chosen={files[field.name] ?? null}
                failed={fileFailures.has(field.name)}
                onPick={(folder) => controller.pick(offer, field, folder)}
              />
            ) : (
              <FormField
                key={field.name}
                field={field}
                value={values[field.name] ?? ""}
                invalid={invalid.has(field.name)}
                onChange={(value) =>
                  controller.changeValue(offer, field.name, value)
                }
              />
            ),
          )}
          {offer.takes_passphrase && (
            <Field>
              <FieldLabel htmlFor={passphraseId}>
                {words.passphrase_label}
              </FieldLabel>
              <Input
                id={passphraseId}
                type="password"
                autoComplete="current-password"
                required
                value={passphrase}
                onChange={(event) =>
                  controller.setPassphrase(offer, event.target.value)
                }
              />
            </Field>
          )}
        </fieldset>
      )}
      <div
        id={resultId}
        ref={result}
        hidden={!expanded}
        tabIndex={-1}
        data-installation-chosen={stage.kind === "form" ? undefined : offer.act}
        className={
          expanded
            ? "grid min-w-0 gap-3 border-t border-border pt-3"
            : undefined
        }
      >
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
            status={
              offer.act === "archive_inspect" &&
              stage.outcome.tone === "success"
                ? t("desktop.settings.archive_format_verified")
                : undefined
            }
            showDetails={offer.act !== "archive_inspect"}
            offersDoor={(door) => installationOffersDoor(door, development)}
            onDoor={(door) => controller.openDoor(offer, door)}
          />
        )}
        {stage.kind === "preview" && (
          <div data-installation-confirm className="grid gap-2">
            <p className="text-sm font-medium">{offer.confirm_title}</p>
            <p className="text-sm">{words.confirm_question}</p>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                variant={destructive ? "destructive" : "primary"}
                disabled={controller.blocked}
                onClick={() => controller.run(offer, true)}
              >
                {words.confirm_accept}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={controller.blocked}
                onClick={() => controller.cancelPreview(offer)}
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
              <FieldLabel htmlFor={copyId}>{words.recovery_prompt}</FieldLabel>
              <Input
                id={copyId}
                autoComplete="off"
                spellCheck={false}
                value={copy}
                onChange={(event) =>
                  controller.setCopy(offer, event.target.value)
                }
              />
            </Field>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                disabled={copy === ""}
                onClick={() => controller.readBack(offer, true)}
              >
                {words.recovery_confirm}
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => controller.readBack(offer, false)}
              >
                {words.recovery_cancel}
              </Button>
            </div>
          </div>
        )}
      </div>
    </AdvancedSettingRow>
  );
}

export function InstallationContent({
  controller,
  section,
  archiveExport = null,
}: {
  controller: InstallationController;
  section: InstallationUserSection | "development";
  archiveExport?: { label: string; pending: boolean; run: () => void } | null;
}) {
  const t = useStrings();
  const { catalogue, words } = controller;
  const development = section === "development";
  const groups =
    catalogue.kind === "ready"
      ? catalogue.catalogue.families
          .map((family) => ({
            ...family,
            acts: family.acts.filter((offer) =>
              development
                ? isInstallationDeveloperAction(offer.act)
                : offer.settings_section === section &&
                  isInstallationUserAction(offer.act),
            ),
          }))
          .flatMap((family) =>
            section === "data-management" && family.family === "profiles"
              ? [
                  {
                    family: "backups",
                    label: t("desktop.settings.group_backups"),
                    acts: (
                      ["archive_import", "archive_inspect"] as const
                    ).flatMap((act) =>
                      family.acts.filter((offer) => offer.act === act),
                    ),
                  },
                  {
                    family: "recovery",
                    label: t("desktop.settings.group_recovery"),
                    acts: family.acts.filter(
                      ({ act }) => act === "recovery_enroll",
                    ),
                  },
                ]
              : [family],
          )
          .filter(
            (family) =>
              family.acts.length > 0 ||
              (family.family === "backups" && archiveExport),
          )
      : [];
  const exportRow = archiveExport && (
    <AdvancedSettingRow
      label={archiveExport.label}
      help={t("desktop.settings.export_data_help")}
      actions={
        <Button
          variant="outline"
          size="sm"
          pending={archiveExport.pending}
          onClick={archiveExport.run}
        >
          {archiveExport.label}
        </Button>
      }
    />
  );
  return (
    <div
      data-installation
      data-installation-state={catalogue.kind}
      className="grid min-w-0 gap-4"
    >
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
      {exportRow && !groups.some(({ family }) => family === "backups") && (
        <ul className="grid min-w-0 gap-2">{exportRow}</ul>
      )}
      {words && (
        <div data-installation-list className="grid min-w-0 gap-4">
          {groups.map((group) => (
            <section key={group.family} className="grid min-w-0 gap-2">
              <h3 className="text-sm font-medium text-muted-foreground">
                {group.label}
              </h3>
              <ul className="grid min-w-0 gap-2">
                {group.family === "backups" && exportRow}
                {group.acts.map((offer) => (
                  <InstallationRow
                    key={offer.act}
                    offer={offer}
                    controller={controller}
                    words={words}
                    development={development}
                  />
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
