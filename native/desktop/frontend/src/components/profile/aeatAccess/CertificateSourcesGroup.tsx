import { useId, useRef, useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Field,
  FieldDescription,
  FieldError,
  FieldLabel,
} from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { PasswordInput } from "@/components/ui/password-input";
import type {
  AeatRead,
  CertificateAction,
  CertificateOutcome,
  ChosenCertificate,
} from "../../../shell/aeatAccess";
import type {
  CertificateCheckEntry,
  CertificateProbeResult,
  CertificateRegistration,
  CertificateSource,
  CertificateSourceList,
} from "../../../shell/aeatAccessContract";
import { useStrings, type Translate } from "../../../shell/strings";
import {
  AccessConfirm,
  AccessGroup,
  ReadPending,
  Refused,
  Said,
} from "./AccessParts";

const PROBE_WORDS: Record<CertificateProbeResult, string> = {
  ok: "desktop.profile.aeat.certificates.probe.ok",
  expiring: "desktop.profile.aeat.certificates.probe.expiring",
  expired: "desktop.profile.aeat.certificates.probe.expired",
  corrupt: "desktop.profile.aeat.certificates.probe.corrupt",
  unreadable: "desktop.profile.aeat.certificates.probe.unreadable",
  file_missing: "desktop.profile.aeat.certificates.probe.file_missing",
  no_path_set: "desktop.profile.aeat.certificates.probe.no_path_set",
};

const PROBE_LOOK: Record<
  CertificateProbeResult,
  "success" | "warning" | "danger"
> = {
  ok: "success",
  expiring: "warning",
  expired: "danger",
  corrupt: "danger",
  unreadable: "danger",
  file_missing: "danger",
  no_path_set: "danger",
};

/** A source is called by its label where it has one, else by its name. */
const labelOf = (source: CertificateSource) =>
  source.friendly_name || source.name;

/** What a completed action did, calling its source as the list does: by
 * `call`, which gives a listed source's label. */
function completedWords(
  t: Translate,
  outcome: CertificateOutcome,
  call: (name: string) => string,
): string {
  if (outcome.outcome.kind !== "completed") return "";
  const name = call(outcome.name ?? "");
  switch (outcome.action) {
    case "register":
      return t("desktop.profile.aeat.certificates.added", { name });
    case "select":
      return t("desktop.profile.aeat.certificates.selected", { name });
    case "remove":
      return t(
        outcome.outcome.result.removed
          ? "desktop.profile.aeat.certificates.removed"
          : "desktop.profile.aeat.certificates.removed_none",
        { name },
      );
    case "set_secret":
      return t(
        outcome.outcome.result.rotated
          ? "desktop.profile.aeat.certificates.password_replaced"
          : "desktop.profile.aeat.certificates.password_stored",
        { name },
      );
    case "remove_secret":
      return t(
        outcome.outcome.result.removed
          ? "desktop.profile.aeat.certificates.password_removed"
          : "desktop.profile.aeat.certificates.password_removed_none",
        { name },
      );
    case "check":
      return t(
        outcome.outcome.result.has_warnings
          ? "desktop.profile.aeat.certificates.checked_warnings"
          : "desktop.profile.aeat.certificates.checked",
      );
  }
}

/** The form that sets or replaces one source's password. The password is read
 * from its input when the form is sent and cleared there; no state holds it. */
function PasswordForm({
  source,
  onSubmit,
  onCancel,
}: {
  source: CertificateSource;
  onSubmit(secret: string): void;
  onCancel(): void;
}) {
  const t = useStrings();
  const id = useId();
  const secret = useRef<HTMLInputElement>(null);
  const [revealed, setRevealed] = useState(false);
  const [empty, setEmpty] = useState(false);
  const send = (event: FormEvent) => {
    event.preventDefault();
    const typed = secret.current?.value ?? "";
    if (secret.current) secret.current.value = "";
    setRevealed(false);
    if (typed === "") {
      setEmpty(true);
      return;
    }
    onSubmit(typed);
  };
  return (
    <form className="grid gap-2" onSubmit={send}>
      <Field data-invalid={empty}>
        <FieldLabel htmlFor={`${id}-secret`}>
          {t("desktop.profile.aeat.certificates.password_label", {
            name: labelOf(source),
          })}
        </FieldLabel>
        <PasswordInput
          ref={secret}
          id={`${id}-secret`}
          name="certificate-password"
          autoComplete="new-password"
          autoFocus
          revealed={revealed}
          onRevealedChange={setRevealed}
          showLabel={t("desktop.signin.show_password")}
          hideLabel={t("desktop.signin.hide_password")}
          aria-invalid={empty || undefined}
          aria-describedby={`${id}-help${empty ? ` ${id}-empty` : ""}`}
          onChange={() => setEmpty(false)}
        />
        <FieldError id={`${id}-empty`}>
          {empty && t("desktop.profile.aeat.certificates.password_empty")}
        </FieldError>
        <FieldDescription id={`${id}-help`}>
          {t("desktop.profile.aeat.certificates.password_help")}
        </FieldDescription>
      </Field>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" onClick={onCancel}>
          {t("desktop.profile.cancel")}
        </Button>
        <Button type="submit" size="sm">
          {t("desktop.profile.aeat.certificates.password_save")}
        </Button>
      </div>
    </form>
  );
}

function SourceRow({
  source,
  checked,
  busy,
  locked,
  onSelect,
  onRemove,
  onSetSecret,
  onRemoveSecret,
}: {
  source: CertificateSource;
  /** This source's entry of the last check, when one was served. */
  checked: CertificateCheckEntry | undefined;
  /** The action on this source whose answer is awaited. */
  busy: CertificateAction | null;
  /** Another action is awaited, so this row starts none. */
  locked: boolean;
  onSelect(): void;
  onRemove(): void;
  onSetSecret(secret: string): void;
  onRemoveSecret(): void;
}) {
  const t = useStrings();
  const nameId = useId();
  const [typing, setTyping] = useState(false);
  const [confirming, setConfirming] = useState<"source" | "secret" | null>(
    null,
  );
  const label = labelOf(source);
  const idle = busy === null && !locked;
  return (
    <li
      aria-labelledby={nameId}
      className="grid gap-2 border-b py-3 last:border-b-0"
    >
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <h4 id={nameId} className="font-medium text-foreground">
            {label}
          </h4>
          <p className="truncate text-sm text-muted-foreground">
            {source.certificate_path}
          </p>
        </div>
        <div className="flex flex-wrap gap-1">
          {source.active && (
            <Badge variant="inverse">
              {t("desktop.profile.aeat.certificates.in_use")}
            </Badge>
          )}
          {checked && (
            <Badge variant={PROBE_LOOK[checked.result]}>
              {t(PROBE_WORDS[checked.result])}
            </Badge>
          )}
        </div>
      </div>
      <p className="text-sm text-muted-foreground">
        {t(
          source.has_secret
            ? "desktop.profile.aeat.certificates.has_password"
            : "desktop.profile.aeat.certificates.no_password",
        )}
      </p>
      {checked && checked.summary && (
        <p className="text-sm text-foreground">{checked.summary}</p>
      )}
      {typing ? (
        <PasswordForm
          source={source}
          onCancel={() => setTyping(false)}
          onSubmit={(secret) => {
            setTyping(false);
            onSetSecret(secret);
          }}
        />
      ) : (
        <div className="flex flex-wrap gap-2">
          {!source.active && (
            <Button
              variant="outline"
              size="sm"
              disabled={!idle && busy !== "select"}
              pending={busy === "select"}
              onClick={onSelect}
            >
              {t("desktop.profile.aeat.certificates.use")}
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            disabled={!idle && busy !== "set_secret"}
            pending={busy === "set_secret"}
            onClick={() => setTyping(true)}
          >
            {t(
              source.has_secret
                ? "desktop.profile.aeat.certificates.password_replace"
                : "desktop.profile.aeat.certificates.password_set",
            )}
          </Button>
          {source.has_secret && (
            <Button
              variant="outline"
              size="sm"
              disabled={!idle && busy !== "remove_secret"}
              pending={busy === "remove_secret"}
              onClick={() => setConfirming("secret")}
            >
              {t("desktop.profile.aeat.certificates.password_remove")}
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            disabled={!idle && busy !== "remove"}
            pending={busy === "remove"}
            onClick={() => setConfirming("source")}
          >
            {t("desktop.profile.aeat.certificates.remove")}
          </Button>
        </div>
      )}
      <AccessConfirm
        open={confirming === "source"}
        title={t("desktop.profile.aeat.certificates.remove_title", {
          name: label,
        })}
        lead={t("desktop.profile.aeat.certificates.remove_lead")}
        removes={[
          t("desktop.profile.aeat.certificates.removes_source", {
            name: label,
          }),
          ...(source.has_secret
            ? [
                t("desktop.profile.aeat.certificates.removes_password", {
                  name: label,
                }),
              ]
            : []),
        ]}
        confirmLabel={t("desktop.profile.aeat.certificates.remove")}
        onCancel={() => setConfirming(null)}
        onConfirm={() => {
          setConfirming(null);
          onRemove();
        }}
      />
      <AccessConfirm
        open={confirming === "secret"}
        title={t("desktop.profile.aeat.certificates.password_remove_title", {
          name: label,
        })}
        lead={t("desktop.profile.aeat.certificates.password_remove_lead")}
        removes={[
          t("desktop.profile.aeat.certificates.removes_password", {
            name: label,
          }),
        ]}
        confirmLabel={t("desktop.profile.aeat.certificates.password_remove")}
        onCancel={() => setConfirming(null)}
        onConfirm={() => {
          setConfirming(null);
          onRemoveSecret();
        }}
      />
    </li>
  );
}

/** The form that adds a certificate file under a name of the person's. */
function AddForm({
  pending,
  onPickFile,
  onRegister,
  onCancel,
}: {
  pending: boolean;
  onPickFile(): Promise<ChosenCertificate | null>;
  onRegister(registration: CertificateRegistration): void;
  onCancel(): void;
}) {
  const t = useStrings();
  const id = useId();
  const [name, setName] = useState("");
  const [label, setLabel] = useState("");
  const [file, setFile] = useState<ChosenCertificate | null>(null);
  const [told, setTold] = useState(false);
  const [picker, setPicker] = useState<"invalid" | "failed" | null>(null);
  const nameMissing = name.trim() === "";
  const choose = async () => {
    try {
      const picked = await onPickFile();
      if (picked) {
        setFile(picked);
        setPicker(null);
      }
    } catch (failure) {
      setPicker(
        (failure as { code?: unknown } | null)?.code === "invalid"
          ? "invalid"
          : "failed",
      );
    }
  };
  const send = (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    if (nameMissing || !file) {
      setTold(true);
      return;
    }
    onRegister({
      name: name.trim(),
      friendly_name: label.trim() || null,
      certificate: file.token,
    });
  };
  return (
    <form
      aria-label={t("desktop.profile.aeat.certificates.add")}
      className="grid gap-3 rounded-md border bg-chrome px-3 py-3"
      onSubmit={send}
    >
      <Field>
        <FieldLabel id={`${id}-file-label`}>
          {t("desktop.profile.aeat.certificate")}
        </FieldLabel>
        <div className="flex min-w-0 items-center gap-2">
          <span
            id={`${id}-file`}
            className="min-w-0 flex-1 truncate text-sm text-muted-foreground"
          >
            {file?.name ?? t("desktop.profile.aeat.certificate_none")}
          </span>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={pending}
            aria-describedby={`${id}-file-label ${id}-file`}
            onClick={() => void choose()}
          >
            {t(
              file
                ? "desktop.profile.aeat.certificate_replace"
                : "desktop.profile.aeat.certificate_choose",
            )}
          </Button>
        </div>
        <FieldError>
          {picker === "invalid"
            ? t("auth.sync.requirement.certificate_file_required")
            : picker === "failed"
              ? t("desktop.profile.aeat.certificate_failed")
              : told && !file
                ? t("desktop.profile.aeat.certificates.file_missing")
                : null}
        </FieldError>
      </Field>
      <Field data-invalid={told && nameMissing}>
        <FieldLabel htmlFor={`${id}-name`}>
          {t("desktop.profile.aeat.certificates.name")}
        </FieldLabel>
        <Input
          id={`${id}-name`}
          value={name}
          disabled={pending}
          spellCheck={false}
          autoComplete="off"
          aria-invalid={(told && nameMissing) || undefined}
          aria-describedby={`${id}-name-help`}
          onChange={(event) => setName(event.currentTarget.value)}
        />
        <FieldError>
          {told &&
            nameMissing &&
            t("desktop.profile.aeat.certificates.name_missing")}
        </FieldError>
        <FieldDescription id={`${id}-name-help`}>
          {t("desktop.profile.aeat.certificates.name_help")}
        </FieldDescription>
      </Field>
      <Field>
        <FieldLabel htmlFor={`${id}-label`}>
          {t("desktop.profile.aeat.certificates.label")}
        </FieldLabel>
        <Input
          id={`${id}-label`}
          value={label}
          disabled={pending}
          autoComplete="off"
          onChange={(event) => setLabel(event.currentTarget.value)}
        />
      </Field>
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
          {t("desktop.profile.aeat.certificates.add_submit")}
        </Button>
      </div>
    </form>
  );
}

/**
 * The certificate files the profile can sign in to the AEAT with, each under
 * its own name, with the one in use marked; the person's ways to add one, use
 * one, check them, store or remove a password, and remove one. The check is
 * local: it reads the files, not the AEAT. Removals are confirmed first.
 */
export function CertificateSourcesGroup({
  sources,
  busy = null,
  outcome = null,
  onPickFile,
  onRegister,
  onSelect,
  onCheck,
  onRemove,
  onSetSecret,
  onRemoveSecret,
  onRefresh,
}: {
  sources: AeatRead<CertificateSourceList>;
  /** The action whose answer is awaited, and the source it names. */
  busy?: { action: CertificateAction; name: string | null } | null;
  /** How the last action ended. */
  outcome?: CertificateOutcome | null;
  /** Asks the host for a certificate file; rejects with `{ code: "invalid" }`
   * for a file that is not a PKCS#12 certificate. */
  onPickFile(): Promise<ChosenCertificate | null>;
  onRegister(registration: CertificateRegistration): void;
  onSelect(name: string): void;
  onCheck(): void;
  onRemove(name: string): void;
  /** The password goes to the host's secret frame and is not kept here. */
  onSetSecret(name: string, secret: string): void;
  onRemoveSecret(name: string): void;
  onRefresh(): void;
}) {
  const t = useStrings();
  const [adding, setAdding] = useState(false);
  const list = sources.kind === "known" ? sources.value.sources : null;
  const checked =
    outcome?.action === "check" && outcome.outcome.kind === "completed"
      ? outcome.outcome.result.entries
      : [];
  const ended = outcome?.outcome;
  return (
    <AccessGroup
      title={t("desktop.profile.aeat.certificates.title")}
      lead={t("desktop.profile.aeat.certificates.lead")}
    >
      <ReadPending read={sources} onRefresh={onRefresh} />
      {outcome && ended?.kind === "completed" && (
        <Said
          tone={
            outcome.action === "check" &&
            outcome.outcome.kind === "completed" &&
            outcome.outcome.result.has_warnings
              ? "warning"
              : "success"
          }
        >
          {completedWords(t, outcome, (name) => {
            const listed = list?.find((source) => source.name === name);
            return listed ? labelOf(listed) : name;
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
      {list &&
        (list.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {t("desktop.profile.aeat.certificates.empty")}
          </p>
        ) : (
          <ul className="grid">
            {list.map((source) => (
              <SourceRow
                key={source.name}
                source={source}
                checked={checked.find((entry) => entry.name === source.name)}
                busy={busy?.name === source.name ? busy.action : null}
                locked={busy !== null}
                onSelect={() => onSelect(source.name)}
                onRemove={() => onRemove(source.name)}
                onSetSecret={(secret) => onSetSecret(source.name, secret)}
                onRemoveSecret={() => onRemoveSecret(source.name)}
              />
            ))}
          </ul>
        ))}
      {list && adding && (
        <AddForm
          pending={busy?.action === "register"}
          onPickFile={onPickFile}
          onCancel={() => setAdding(false)}
          onRegister={(registration) => {
            setAdding(false);
            onRegister(registration);
          }}
        />
      )}
      {list && !adding && (
        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={busy !== null && busy.action !== "register"}
            pending={busy?.action === "register"}
            onClick={() => setAdding(true)}
          >
            {t("desktop.profile.aeat.certificates.add")}
          </Button>
          {list.length > 0 && (
            <Button
              variant="outline"
              size="sm"
              disabled={busy !== null && busy.action !== "check"}
              pending={busy?.action === "check"}
              onClick={onCheck}
            >
              {t("desktop.profile.aeat.certificates.check")}
            </Button>
          )}
        </div>
      )}
    </AccessGroup>
  );
}
