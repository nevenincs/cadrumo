import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio";
import type {
  AeatRead,
  AeatSessionAction,
  AeatSessionOutcome,
} from "../../../shell/aeatAccess";
import type {
  AeatResetResult,
  AeatSessionRead,
  AeatSessionState,
  AeatTeardownScope,
} from "../../../shell/aeatAccessContract";
import { useStrings, type Translate } from "../../../shell/strings";
import {
  AccessConfirm,
  AccessGroup,
  ReadPending,
  Refused,
  Said,
} from "./AccessParts";

const STATE_WORDS: Record<AeatSessionState, string> = {
  live: "desktop.profile.aeat.session.live",
  expired: "desktop.profile.aeat.session.expired",
  no_session: "desktop.profile.aeat.session.no_session",
  no_provider: "desktop.profile.aeat.session.no_provider",
};

/** The reset's served counts, one line each, where it removed something. */
function resetLines(t: Translate, result: AeatResetResult): string[] {
  return [
    result.removed_sessions > 0 &&
      t("desktop.profile.aeat.session.reset_sessions", {
        count: result.removed_sessions,
      }),
    result.cleared_provider_configuration &&
      t("desktop.profile.aeat.session.reset_method"),
    result.cleared_locks > 0 &&
      t("desktop.profile.aeat.session.reset_locks", {
        count: result.cleared_locks,
      }),
    result.removed_certificate_sources > 0 &&
      t("desktop.profile.aeat.session.reset_certificates", {
        count: result.removed_certificate_sources,
      }),
    result.removed_certificate_secrets > 0 &&
      t("desktop.profile.aeat.session.reset_passwords", {
        count: result.removed_certificate_secrets,
      }),
  ].filter((line): line is string => typeof line === "string");
}

function OutcomeSaid({
  outcome,
  onRefresh,
}: {
  outcome: AeatSessionOutcome;
  onRefresh: () => void;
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
    return <Refused code={ended.code} words={ended.words} />;
  if (outcome.action === "sign_out") {
    const removed =
      outcome.outcome.kind === "completed"
        ? outcome.outcome.result.removed_sessions
        : 0;
    return (
      <Said tone="success">
        {removed > 0
          ? t("desktop.profile.aeat.session.signed_out", { count: removed })
          : t("desktop.profile.aeat.session.signed_out_none")}
      </Said>
    );
  }
  const lines =
    outcome.outcome.kind === "completed"
      ? resetLines(t, outcome.outcome.result)
      : [];
  return (
    <Said tone="success">
      <span className="grid gap-0.5">
        <span>
          {t(
            lines.length > 0
              ? "desktop.profile.aeat.session.reset_done"
              : "desktop.profile.aeat.session.reset_nothing",
          )}
        </span>
        {lines.length > 0 && (
          <ul className="list-disc pl-5 text-sm text-muted-foreground">
            {lines.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        )}
      </span>
    </Said>
  );
}

/**
 * The AEAT session the profile holds on this computer, and the person's ways
 * to end it or to remove the profile's AEAT access whole. The state is the
 * local probe's: nothing here asks the AEAT. Signing out ends stored sessions
 * only; a reset removes more, so it is confirmed first and names what goes.
 */
export function AeatSessionGroup({
  session,
  methodLabel,
  busy = null,
  outcome = null,
  onSignOut,
  onReset,
  onRefresh,
}: {
  session: AeatRead<AeatSessionRead>;
  /** The configured sign-in method, as the profile's `auth.provider`
   * choice names it; empty where none is chosen. */
  methodLabel: string;
  /** The action whose answer is awaited. */
  busy?: AeatSessionAction | null;
  /** How the last action ended. */
  outcome?: AeatSessionOutcome | null;
  onSignOut(scope: AeatTeardownScope): void;
  onReset(scope: AeatTeardownScope): void;
  onRefresh(): void;
}) {
  const t = useStrings();
  const scopeId = useId();
  const [confirming, setConfirming] = useState(false);
  const [scope, setScope] = useState<AeatTeardownScope>("provider");
  const known = session.kind === "known" ? session.value : null;
  const hasMethod =
    known !== null && known.persisted_session_state !== "no_provider";
  const resetScope: AeatTeardownScope = hasMethod ? scope : "all_providers";
  const working = busy !== null;
  return (
    <AccessGroup
      title={t("desktop.profile.aeat.session.title")}
      lead={t("desktop.profile.aeat.session.lead")}
    >
      <ReadPending read={session} onRefresh={onRefresh} />
      {known && (
        <p role="status" className="text-sm text-foreground">
          {t(STATE_WORDS[known.persisted_session_state], {
            method: methodLabel,
          })}
        </p>
      )}
      {outcome && <OutcomeSaid outcome={outcome} onRefresh={onRefresh} />}
      {known && (
        <div className="flex flex-wrap gap-2">
          {hasMethod && (
            <Button
              variant="outline"
              size="sm"
              disabled={working && busy !== "sign_out"}
              pending={busy === "sign_out"}
              onClick={() => onSignOut("provider")}
            >
              {t("desktop.profile.aeat.session.sign_out", {
                method: methodLabel,
              })}
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            disabled={working}
            onClick={() => onSignOut("all_providers")}
          >
            {t("desktop.profile.aeat.session.sign_out_all")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={working && busy !== "reset"}
            pending={busy === "reset"}
            onClick={() => setConfirming(true)}
          >
            {t("desktop.profile.aeat.session.reset")}
          </Button>
        </div>
      )}
      <AccessConfirm
        open={confirming}
        title={t("desktop.profile.aeat.session.reset_title")}
        lead={t("desktop.profile.aeat.session.reset_lead")}
        removes={[
          t("desktop.profile.aeat.session.removes_sessions"),
          t("desktop.profile.aeat.session.removes_method"),
          t("desktop.profile.aeat.session.removes_locks"),
          t("desktop.profile.aeat.session.removes_certificates"),
          t("desktop.profile.aeat.session.removes_passwords"),
          t("desktop.profile.aeat.session.removes_clave_password"),
        ]}
        confirmLabel={t("desktop.profile.aeat.session.reset_confirm")}
        onCancel={() => setConfirming(false)}
        onConfirm={() => {
          setConfirming(false);
          onReset(resetScope);
        }}
      >
        {hasMethod && (
          <div className="grid gap-1.5">
            <p id={scopeId} className="text-sm font-medium text-foreground">
              {t("desktop.profile.aeat.session.reset_scope")}
            </p>
            <RadioGroup
              aria-labelledby={scopeId}
              value={scope}
              onValueChange={(value) => setScope(value as AeatTeardownScope)}
            >
              <label className="flex items-center gap-2 text-sm">
                <RadioGroupItem value="provider" />
                {t("desktop.profile.aeat.session.scope_method", {
                  method: methodLabel,
                })}
              </label>
              <label className="flex items-center gap-2 text-sm">
                <RadioGroupItem value="all_providers" />
                {t("desktop.profile.aeat.session.scope_all")}
              </label>
            </RadioGroup>
          </div>
        )}
      </AccessConfirm>
    </AccessGroup>
  );
}
