import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { cn } from "@/components/ui/cn";
import { Icon } from "@/components/ui/icon";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import {
  Field,
  FieldDescription,
  FieldError,
  FieldLabel,
} from "@/components/ui/field";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/spinner";
import { useNavigationGuard } from "../../shell/navigation/hooks";
import { useStrings } from "../../shell/strings";
import {
  profileInput,
  savedValue,
  seededValue,
  unreadDate,
} from "../../shell/profileInput";
import { isEmpty } from "../../shell/profileRows";
import { isLongText, ProfileValueEditor } from "./ProfileValueEditor";
import type {
  ProfileEdit,
  ProfileField,
  ProfileSection,
  UserProfile,
} from "../../shell/userProfile";

export type ProfileDraft = {
  base: UserProfile;
  fields: ProfileField[];
  section: ProfileSection;
  kind: "field" | "add_row" | "update_row" | "remove_row";
};

/** What the footer says of the editor's state: a save that failed, or a
 * profile changed under the draft. */
export type FloaterMessage = { tone: "danger" | "warning"; text: string };

/**
 * A profile editor as a floater over the page, not a window of its own: it
 * holds nothing else of the app, and a click beside it does not dismiss it.
 * The title and its close, and the footer with its actions, stay in view; only
 * the body scrolls, top-aligned, so what grows below moves nothing above it.
 * The footer keeps room for its message whether one is shown or not: a save
 * that fails is told there without moving the form.
 */
export function ProfileFloater({
  title,
  description,
  width,
  busy,
  message,
  actions,
  onClose,
  onSubmit,
  children,
}: {
  title: string;
  description: ReactNode;
  /** The width class the editor's content reads well at. */
  width: string;
  busy: boolean;
  message: FloaterMessage | null;
  actions: ReactNode;
  onClose: () => void;
  onSubmit: () => void;
  children: ReactNode;
}) {
  const t = useStrings();
  const [returnFocus] = useState(() => document.activeElement);
  const body = useRef<HTMLDivElement>(null);
  return (
    <Dialog
      open
      modal={false}
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogContent
        presentation="layer"
        placement="top"
        modalLayer={false}
        data-profile-editor=""
        className={width}
        closeLabel={t("desktop.profile.cancel")}
        onInteractOutside={(event) => event.preventDefault()}
        // The floater opens on its first detail. Focus is put there once the
        // opening has been committed, not during it: an editor that settles
        // its text as it takes focus cannot update while React commits.
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          queueMicrotask(() =>
            body.current
              ?.querySelector<HTMLElement>(
                "input:not([disabled]), textarea:not([disabled]), select:not([disabled]), button:not([disabled])",
              )
              ?.focus(),
          );
        }}
        onCloseAutoFocus={(event) => {
          if (returnFocus instanceof HTMLElement && returnFocus.isConnected) {
            event.preventDefault();
            returnFocus.focus();
          }
        }}
      >
        <form
          className="contents"
          onSubmit={(event) => {
            event.preventDefault();
            onSubmit();
          }}
        >
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>{description}</DialogDescription>
          </DialogHeader>
          <DialogBody ref={body} className="@container">
            {children}
          </DialogBody>
          <DialogFooter className="-mx-5 flex-nowrap items-start border-t border-border px-5 pt-3">
            <p
              role={message?.tone === "danger" ? "alert" : "status"}
              title={message?.text}
              className="flex h-[2lh] min-w-0 flex-1 items-start gap-1.5 text-sm text-foreground"
            >
              {message && (
                <Icon
                  name="alert"
                  className={cn(
                    "mt-0.5 size-icon-xs shrink-0",
                    message.tone === "danger"
                      ? "text-destructive"
                      : "text-warning",
                  )}
                />
              )}
              <span className="line-clamp-2 min-w-0 [overflow-wrap:anywhere]">
                {message?.text}
              </span>
            </p>
            <div className="flex shrink-0 items-center gap-2">{actions}</div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** The save button's words. Both are always laid out, one hidden, so the
 * button keeps its width while the save is in flight. */
export function SaveLabel({
  pending,
  label,
}: {
  pending: boolean;
  label: string;
}) {
  const t = useStrings();
  const cell =
    "col-start-1 row-start-1 inline-flex items-center justify-center gap-1.5";
  return (
    <span className="grid">
      <span
        aria-hidden={pending || undefined}
        className={cn(cell, pending && "invisible")}
      >
        {label}
      </span>
      <span
        aria-hidden={!pending || undefined}
        className={cn(cell, !pending && "invisible")}
      >
        <Spinner />
        {t("desktop.profile.saving")}
      </span>
    </span>
  );
}

/** The width the draft's content reads well at: a short value a narrow
 * editor, free or long text a wider one, an entry of several details the
 * widest, laid out in two columns where it fits. */
function widthOf({ kind, fields }: ProfileDraft): string {
  if (kind === "remove_row") return "w-dialog";
  if (kind !== "field")
    return fields.length > 3 ? "w-dialog-lg" : "w-dialog-md";
  const field = fields[0]!;
  if (isLongText(field)) return "w-dialog-lg";
  if (
    field.ejercicio_answer ||
    (field.choices.length && field.multiple) ||
    field.help?.length
  )
    return "w-dialog-md";
  return profileInput(field).kind === "text" &&
    !field.choices.length &&
    !field.country_options?.length
    ? "w-dialog-md"
    : "w-dialog";
}

/** What an input starts as, and what leaving it so leaves of the detail. A
 * masked detail is write-only: it is never shown, so its input starts empty
 * and an empty one keeps what is saved. */
const startOf = (field: ProfileField, kind: ProfileDraft["kind"]) =>
  kind === "add_row" || field.masked
    ? ""
    : seededValue(field, field.value ?? "");

export function ProfileEditor({
  draft,
  busy,
  changed,
  blocked,
  error,
  onRefresh,
  onSave,
  onClose,
  onDraftedChange,
}: {
  draft: ProfileDraft;
  busy: boolean;
  changed: boolean;
  blocked: boolean;
  error: string | null;
  onRefresh: () => void;
  onSave: (edit: ProfileEdit) => Promise<boolean>;
  onClose: () => void;
  /** Told whether the draft differs from what is stored, so the page does not
   * replace an editor holding unsaved work. */
  onDraftedChange?: (drafted: boolean) => void;
}) {
  const t = useStrings(),
    id = useId();
  const [values, setValues] = useState(() =>
    Object.fromEntries(
      draft.fields.map((field) => [field.path, startOf(field, draft.kind)]),
    ),
  );
  // Dates whose unreadable text is told: after the person leaves the field,
  // or tries to save with it.
  const [told, setTold] = useState<ReadonlySet<string>>(new Set());
  const [ejercicio, setEjercicio] = useState("");
  const { fields, section, kind } = draft;
  const unread = (field: ProfileField) =>
    kind === "remove_row" ? null : unreadDate(field, values[field.path] ?? "");
  // A draft that differs from what is stored is asked about before a
  // navigation takes the page down; the editor does not otherwise hold the
  // window as a dialog does. The page itself weighs a save in flight.
  const answer = kind === "field" ? fields[0]!.ejercicio_answer : null;
  const drafted =
    (kind !== "remove_row" &&
      fields.some(
        (field) => (values[field.path] ?? "") !== startOf(field, kind),
      )) ||
    ejercicio !== "";
  useNavigationGuard("profile", drafted ? "dirty" : "clean", {
    discard: onClose,
  });
  useEffect(() => onDraftedChange?.(drafted), [drafted, onDraftedChange]);
  // Several details lay out in two columns where the editor is wide enough.
  const columns = kind !== "field" && fields.length > 3;
  const key = (field: ProfileField) =>
    field.path.slice(
      section.key.length +
        1 +
        (field.row_index === null ? 0 : field.row_index.length + 1),
    );
  const title = kind === "field" ? fields[0]!.label : section.title;
  // A single detail with nothing typed, or left as it was stored, has nothing
  // to save (an empty masked input keeps the saved value); clearing a stored
  // detail is the page's own Clear action.
  const nothing =
    (kind === "field" &&
      !answer &&
      (!drafted || (values[fields[0]!.path] ?? "").trim() === "")) ||
    (Boolean(answer) &&
      (!/^\d{4}$/.test(ejercicio.trim()) || !values[fields[0]!.path]));
  const submit = async () => {
    if (busy || changed || blocked || nothing) return;
    const refused = fields.filter((field) => unread(field) !== null);
    if (refused.length) {
      setTold(new Set(refused.map((field) => field.path)));
      return;
    }
    let edit: ProfileEdit;
    if (answer)
      edit = {
        kind: "ejercicio_answer",
        values: [
          {
            question_id: answer.question_id,
            value: savedValue(fields[0]!, values[fields[0]!.path] ?? ""),
          },
          { question_id: answer.year_question_id, value: ejercicio.trim() },
        ],
      };
    else if (kind === "field")
      edit = {
        kind,
        path: fields[0]!.path,
        value: savedValue(fields[0]!, values[fields[0]!.path] ?? ""),
      };
    else if (kind === "remove_row")
      edit = {
        kind,
        section_key: section.key,
        row_key: fields[0]!.row_index ?? "",
      };
    else {
      const supplied = fields.filter((field) =>
        kind === "add_row"
          ? (values[field.path] ?? "").trim() !== ""
          : (values[field.path] ?? "") !== startOf(field, kind),
      );
      const entries = supplied
        .filter((field) => (values[field.path] ?? "") !== "")
        .map((field) => ({
          field_key: key(field),
          value: savedValue(field, values[field.path] ?? ""),
        }));
      edit =
        kind === "add_row"
          ? { kind, section_key: section.key, values: entries }
          : {
              kind,
              section_key: section.key,
              row_key: fields[0]!.row_index ?? "",
              values: entries,
              clear_fields: supplied
                .filter((field) => (values[field.path] ?? "") === "")
                .map(key),
            };
    }
    if (await onSave(edit)) onClose();
  };
  return (
    <ProfileFloater
      title={title}
      description={
        kind === "remove_row" ? (
          t("desktop.profile.remove_help")
        ) : (
          <span className="sr-only">{title}</span>
        )
      }
      width={widthOf(draft)}
      busy={busy}
      message={
        error
          ? { tone: "danger", text: error }
          : changed
            ? { tone: "warning", text: t("desktop.profile.conflict") }
            : null
      }
      onClose={onClose}
      onSubmit={() => void submit()}
      actions={
        <>
          {blocked && (
            <Button
              type="button"
              variant="outline"
              onClick={onRefresh}
              disabled={busy}
            >
              {t("desktop.profile.refresh")}
            </Button>
          )}
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={onClose}
          >
            {t("desktop.profile.cancel")}
          </Button>
          <Button
            type="submit"
            aria-busy={busy || undefined}
            disabled={busy || changed || blocked || nothing}
          >
            <SaveLabel
              pending={busy}
              label={t(
                kind === "remove_row"
                  ? "desktop.profile.remove"
                  : "desktop.profile.save",
              )}
            />
          </Button>
        </>
      }
    >
      <div
        className={cn(
          "grid min-w-0 items-start gap-4",
          columns && "@xl:grid-cols-2",
        )}
      >
        {kind !== "remove_row" &&
          fields.map((field, index) => {
            const text = unread(field);
            const refusal = text !== null && told.has(field.path) ? text : null;
            const supportHelp =
              field.path === "auth.numero_soporte"
                ? field.help?.join(" ")
                : undefined;
            return (
              <Field
                key={field.path}
                data-invalid={refusal !== null}
                className={cn(
                  ((field.choices.length && field.multiple) ||
                    isLongText(field)) &&
                    "@xl:col-span-2",
                )}
              >
                <FieldLabel htmlFor={`${id}-${index}`}>
                  {field.label}
                  {field.required && <span aria-hidden="true"> *</span>}
                </FieldLabel>
                {supportHelp && (
                  <FieldDescription id={`${id}-${index}-help`}>
                    {supportHelp}
                  </FieldDescription>
                )}
                {field.choices.length && field.multiple ? (
                  <ul
                    id={`${id}-${index}`}
                    role="group"
                    aria-label={field.label}
                    aria-required={field.required}
                    aria-describedby={
                      field.help?.length ? `${id}-${index}-help` : undefined
                    }
                    className="grid gap-2"
                  >
                    {field.choices.map((choice) => {
                      // The field stores the chosen values joined by
                      // commas; the person picks them by their words.
                      const chosen = (values[field.path] ?? "")
                        .split(",")
                        .map((token) => token.trim());
                      return (
                        <li key={choice.value}>
                          <label className="flex items-center gap-2 text-sm text-foreground">
                            <Checkbox
                              checked={chosen.includes(choice.value)}
                              disabled={busy}
                              onChange={(event) =>
                                setValues({
                                  ...values,
                                  [field.path]: field.choices
                                    .filter((item) =>
                                      item.value === choice.value
                                        ? event.target.checked
                                        : chosen.includes(item.value),
                                    )
                                    .map((item) => item.value)
                                    .join(","),
                                })
                              }
                            />
                            {choice.label}
                          </label>
                        </li>
                      );
                    })}
                  </ul>
                ) : field.choices.length ? (
                  <NativeSelect
                    id={`${id}-${index}`}
                    aria-required={field.required}
                    value={values[field.path] ?? ""}
                    disabled={busy}
                    onChange={(event) =>
                      setValues({
                        ...values,
                        [field.path]: event.target.value,
                      })
                    }
                    aria-describedby={
                      field.help?.length ? `${id}-${index}-help` : undefined
                    }
                  >
                    <option value="">{t("desktop.profile.not_set")}</option>
                    {field.choices.map((choice) => (
                      <option key={choice.value} value={choice.value}>
                        {choice.label}
                      </option>
                    ))}
                  </NativeSelect>
                ) : (
                  <ProfileValueEditor
                    field={field}
                    id={`${id}-${index}`}
                    required={field.required}
                    value={values[field.path] ?? ""}
                    disabled={busy}
                    invalid={refusal !== null || undefined}
                    describedBy={
                      [
                        refusal !== null ? `${id}-${index}-refused` : null,
                        field.help?.length ? `${id}-${index}-help` : null,
                      ]
                        .filter(Boolean)
                        .join(" ") || undefined
                    }
                    onBlur={() => setTold(new Set(told).add(field.path))}
                    onChange={(value) => {
                      setTold(
                        new Set([...told].filter((p) => p !== field.path)),
                      );
                      setValues({ ...values, [field.path]: value });
                    }}
                  />
                )}
                {/* A date keeps a line for what it cannot read, so telling
                      it moves nothing below. */}
                {field.field_type === "date" && (
                  <div className="min-h-[1lh] text-sm">
                    <FieldError id={`${id}-${index}-refused`}>
                      {refusal !== null &&
                        t("desktop.editor.date.refused", { raw: refusal })}
                    </FieldError>
                  </div>
                )}
                {field.masked && !isEmpty(field) && (
                  <FieldDescription>
                    {t("desktop.profile.aeat.saved_value")}
                  </FieldDescription>
                )}
                {field.help && !supportHelp && (
                  <details
                    id={`${id}-${index}-help`}
                    className="grid gap-1 text-sm text-muted-foreground"
                  >
                    <summary className="cursor-pointer">
                      {t("desktop.profile.field_help")}
                    </summary>
                    {field.help.filter(Boolean).map((text, i) => (
                      <p key={i}>{text}</p>
                    ))}
                  </details>
                )}
              </Field>
            );
          })}
        {answer && (
          <Field>
            <FieldLabel htmlFor={`${id}-ejercicio`}>
              {t("desktop.profile.ejercicio")}
              <span aria-hidden="true"> *</span>
            </FieldLabel>
            <Input
              id={`${id}-ejercicio`}
              inputMode="numeric"
              aria-required
              value={ejercicio}
              disabled={busy}
              onChange={(event) => setEjercicio(event.target.value)}
            />
            <FieldDescription>
              {t("desktop.profile.ejercicio_help")}
            </FieldDescription>
            {answer.statements.map((statement) => (
              <FieldDescription key={statement.ejercicio}>
                {t("desktop.profile.ejercicio_stated", {
                  ejercicio: String(statement.ejercicio),
                  value:
                    fields[0]!.choices.find(
                      (choice) => choice.value === statement.value,
                    )?.label ?? statement.value,
                })}
              </FieldDescription>
            ))}
          </Field>
        )}
      </div>
    </ProfileFloater>
  );
}
