import { useId, useRef, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Field,
  FieldDescription,
  FieldError,
  FieldLabel,
} from "@/components/ui/field";
import { PasswordInput } from "@/components/ui/password-input";
import { formatInstantDay } from "../../../shared/dateFormats";
import type {
  AeatRead,
  ApoderadoAction,
  ApoderadoOutcome,
} from "../../../shell/aeatAccess";
import type {
  ApoderadoScopeCatalogue,
  ApoderadoStatus,
} from "../../../shell/aeatAccessContract";
import { APODERADO_CHECK_UNAVAILABLE } from "../../../shell/aeatAccess";
import { SOURCE_LOCALE, useStrings } from "../../../shell/strings";
import {
  AccessConfirm,
  AccessGroup,
  ReadPending,
  Refused,
  Said,
} from "./AccessParts";

function OutcomeSaid({
  outcome,
  onRefresh,
}: {
  outcome: ApoderadoOutcome;
  onRefresh(): void;
}) {
  const t = useStrings();
  const ended = outcome.outcome;
  if (ended.kind === "unknown")
    return (
      <Said tone="warning" onRefresh={onRefresh}>
        {t("desktop.profile.aeat.access.unknown")}
      </Said>
    );
  if (ended.kind === "refused")
    // The live check is refused because the product does not offer it yet,
    // not because of anything the person did: it is said as information.
    return (
      <Refused
        code={ended.code}
        words={ended.words}
        tone={ended.code === APODERADO_CHECK_UNAVAILABLE ? "info" : "danger"}
      />
    );
  if (outcome.action === "clear")
    return (
      <Said tone="success">
        {t(
          outcome.outcome.kind === "completed" && outcome.outcome.result.cleared
            ? "desktop.profile.aeat.apoderado.cleared"
            : "desktop.profile.aeat.apoderado.cleared_none",
        )}
      </Said>
    );
  return (
    <Said tone="success">{t("desktop.profile.aeat.apoderado.configured")}</Said>
  );
}

/** The form that sets up the representation. The represented taxpayer's NIF
 * is read from its masked input when the form is sent and cleared there; no
 * state holds it, and it is asked again for every change. */
function ConfigureForm({
  catalogue,
  granted,
  pending,
  onConfigure,
  onCancel,
}: {
  catalogue: ApoderadoScopeCatalogue;
  granted: readonly string[];
  pending: boolean;
  onConfigure(scopeTokens: string[], representedNif: string): void;
  onCancel(): void;
}) {
  const t = useStrings();
  const id = useId();
  const nif = useRef<HTMLInputElement>(null);
  const [revealed, setRevealed] = useState(false);
  const [chosen, setChosen] = useState<ReadonlySet<string>>(
    () => new Set(granted),
  );
  const [told, setTold] = useState<"nif" | "scope" | null>(null);
  const send = (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const typed = nif.current?.value ?? "";
    if (nif.current) nif.current.value = "";
    setRevealed(false);
    if (typed.trim() === "") {
      setTold("nif");
      return;
    }
    if (chosen.size === 0) {
      setTold("scope");
      return;
    }
    // In the catalogue's own order.
    onConfigure(
      catalogue.scopes
        .map((scope) => scope.code)
        .filter((code) => chosen.has(code)),
      typed,
    );
  };
  return (
    <form
      aria-label={t("desktop.profile.aeat.apoderado.configure")}
      className="grid gap-3 rounded-md border bg-chrome px-3 py-3"
      onSubmit={send}
    >
      <Field data-invalid={told === "nif"}>
        <FieldLabel htmlFor={`${id}-nif`}>
          {t("desktop.profile.aeat.apoderado.nif")}
        </FieldLabel>
        <PasswordInput
          ref={nif}
          id={`${id}-nif`}
          name="represented-nif"
          autoComplete="off"
          spellCheck={false}
          revealed={revealed}
          onRevealedChange={setRevealed}
          showLabel={t("desktop.profile.aeat.apoderado.nif_show")}
          hideLabel={t("desktop.profile.aeat.apoderado.nif_hide")}
          disabled={pending}
          aria-invalid={told === "nif" || undefined}
          aria-describedby={`${id}-nif-help`}
          onChange={() => setTold(null)}
        />
        <FieldError>
          {told === "nif" && t("desktop.profile.aeat.apoderado.nif_missing")}
        </FieldError>
        <FieldDescription id={`${id}-nif-help`}>
          {t("desktop.profile.aeat.apoderado.nif_help")}
        </FieldDescription>
      </Field>
      <fieldset className="grid gap-1.5" disabled={pending}>
        <legend className="mb-1 text-sm font-medium text-foreground">
          {t("desktop.profile.aeat.apoderado.scopes")}
        </legend>
        {catalogue.scopes.map((scope) => (
          <label key={scope.code} className="flex items-start gap-2 text-sm">
            <Checkbox
              className="mt-0.5"
              checked={chosen.has(scope.code)}
              onChange={(event) => {
                const next = new Set(chosen);
                if (event.currentTarget.checked) next.add(scope.code);
                else next.delete(scope.code);
                setChosen(next);
                setTold(null);
              }}
            />
            <span>{scope.label}</span>
          </label>
        ))}
        {told === "scope" && (
          <p role="alert" className="text-sm text-destructive">
            {t("desktop.profile.aeat.apoderado.scope_missing")}
          </p>
        )}
      </fieldset>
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
          {t("desktop.profile.aeat.apoderado.save")}
        </Button>
      </div>
    </form>
  );
}

/**
 * The representation this profile files under as someone's apoderado: who is
 * represented and for what, as stored on this computer; the person's ways to
 * set it up, change it, check it and remove it. Setting it up changes nothing
 * at the AEAT. The check with the AEAT is refused today, and the group says
 * so as information rather than as a failure.
 */
export function ApoderadoGroup({
  status,
  scopes,
  busy = null,
  outcome = null,
  onConfigure,
  onClear,
  onCheck,
  onRefresh,
}: {
  status: AeatRead<ApoderadoStatus>;
  /** The published scope catalogue, labelled in the window's language. */
  scopes: AeatRead<ApoderadoScopeCatalogue>;
  busy?: ApoderadoAction | null;
  outcome?: ApoderadoOutcome | null;
  /** The NIF goes to the host's secret frame, never into the request. */
  onConfigure(scopeTokens: string[], representedNif: string): void;
  onClear(): void;
  onCheck(): void;
  onRefresh(): void;
}) {
  const t = useStrings();
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const known = status.kind === "known" ? status.value : null;
  const catalogue = scopes.kind === "known" ? scopes.value : null;
  const locale = t.locale ?? SOURCE_LOCALE;
  const scopeLabel = (code: string) =>
    catalogue?.scopes.find((scope) => scope.code === code)?.label ?? code;
  const working = busy !== null;
  return (
    <AccessGroup
      title={t("desktop.profile.aeat.apoderado.title")}
      lead={t("desktop.profile.aeat.apoderado.lead")}
    >
      <ReadPending read={status} onRefresh={onRefresh} />
      {known &&
        (known.configured ? (
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-muted-foreground">
              {t("desktop.profile.aeat.apoderado.represented")}
            </dt>
            <dd className="font-mono text-foreground">
              {known.represented_nif_display ??
                t("desktop.profile.aeat.apoderado.represented_hidden")}
            </dd>
            <dt className="text-muted-foreground">
              {t("desktop.profile.aeat.apoderado.scopes")}
            </dt>
            <dd className="text-foreground">
              <ul className="grid gap-0.5">
                {known.granted_scopes.map((code) => (
                  <li key={code}>{scopeLabel(code)}</li>
                ))}
              </ul>
            </dd>
            {known.configured_at && (
              <>
                <dt className="text-muted-foreground">
                  {t("desktop.profile.aeat.apoderado.since")}
                </dt>
                <dd className="text-foreground">
                  {formatInstantDay(locale, known.configured_at)}
                </dd>
              </>
            )}
          </dl>
        ) : (
          <p className="text-sm text-muted-foreground">
            {t("desktop.profile.aeat.apoderado.none")}
          </p>
        ))}
      {outcome && <OutcomeSaid outcome={outcome} onRefresh={onRefresh} />}
      {known && editing && (
        <>
          <ReadPending read={scopes} onRefresh={onRefresh} />
          {catalogue && (
            <ConfigureForm
              catalogue={catalogue}
              granted={known.granted_scopes}
              pending={busy === "configure"}
              onCancel={() => setEditing(false)}
              onConfigure={(tokens, nif) => {
                setEditing(false);
                onConfigure(tokens, nif);
              }}
            />
          )}
        </>
      )}
      {known && !editing && (
        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={working && busy !== "configure"}
            pending={busy === "configure"}
            onClick={() => setEditing(true)}
          >
            {t(
              known.configured
                ? "desktop.profile.aeat.apoderado.change"
                : "desktop.profile.aeat.apoderado.configure",
            )}
          </Button>
          {known.configured && (
            <>
              <Button
                variant="outline"
                size="sm"
                disabled={working && busy !== "check"}
                pending={busy === "check"}
                onClick={onCheck}
              >
                {t("desktop.profile.aeat.apoderado.check")}
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={working && busy !== "clear"}
                pending={busy === "clear"}
                onClick={() => setConfirming(true)}
              >
                {t("desktop.profile.aeat.apoderado.clear")}
              </Button>
            </>
          )}
        </div>
      )}
      <AccessConfirm
        open={confirming}
        title={t("desktop.profile.aeat.apoderado.clear_title")}
        lead={t("desktop.profile.aeat.apoderado.clear_lead")}
        removes={[
          t("desktop.profile.aeat.apoderado.removes_represented"),
          t("desktop.profile.aeat.apoderado.removes_scopes"),
        ]}
        confirmLabel={t("desktop.profile.aeat.apoderado.clear")}
        onCancel={() => setConfirming(false)}
        onConfirm={() => {
          setConfirming(false);
          onClear();
        }}
      />
    </AccessGroup>
  );
}
