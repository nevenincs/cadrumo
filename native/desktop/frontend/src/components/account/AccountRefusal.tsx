import { Alert } from "@/components/ui/alert";
import { Icon, type IconName } from "@/components/ui/icon";
import { Progress } from "@/components/ui/progress";
import type { SignInRefusal } from "../../ipc/account";
import { useStrings } from "../../shell/strings";

type Tone = "neutral" | "warning" | "danger";

// A sign-in that could not finish in time, whichever layer ran out of it.
const BUSY = {
  key: "desktop.signin.refused.busy",
  tone: "warning",
  icon: "clock",
} as const;

// The host cannot supply what key derivation needs: trying again meets the
// same refusal, so the words say what is wrong and send the person to Logs.
const HOST_LIMIT = {
  key: "desktop.signin.refused.host_limit",
  tone: "danger",
  icon: "alert",
} as const;

const MANAGER = {
  key: "desktop.signin.refused.manager",
  tone: "danger",
  icon: "alert",
} as const;

// Typed refusals select product wording; unknown codes use a general refusal.
const REFUSALS: Record<string, { key: string; tone: Tone; icon: IconName }> = {
  RUNTIME_TIMEOUT: {
    key: "desktop.signin.refused.timeout",
    tone: "warning",
    icon: "alert",
  },
  runtime_timeout: {
    key: "desktop.signin.refused.timeout",
    tone: "warning",
    icon: "alert",
  },
  INSTALLATION_UNAVAILABLE: {
    key: "desktop.signin.refused.installation_unavailable",
    tone: "warning",
    icon: "unplug",
  },
  INSTALLATION_REFUSED: {
    key: "desktop.signin.refused.installation_refused",
    tone: "danger",
    icon: "alert",
  },
  INSTALLATION_CANCELLED: {
    key: "desktop.signin.refused.installation_cancelled",
    tone: "neutral",
    icon: "info",
  },
  INSTALLATION_FAILED: {
    key: "desktop.signin.refused.installation_failed",
    tone: "danger",
    icon: "alert",
  },
  INSTALLATION_UNSETTLED: {
    key: "desktop.signin.refused.installation_unsettled",
    tone: "warning",
    icon: "alert",
  },
  // The installed package cannot start the product's programs: only a reinstall
  // repairs it, so trying again would meet the same refusal.
  INSTALLATION_DAMAGED: {
    key: "desktop.signin.refused.installation_damaged",
    tone: "danger",
    icon: "alert",
  },
  CREDENTIAL_REJECTED: {
    key: "desktop.signin.refused.invalid",
    tone: "danger",
    icon: "alert",
  },
  THROTTLED: {
    key: "desktop.signin.refused.throttled",
    tone: "warning",
    icon: "clock",
  },
  PROFILE_LOCKED: {
    key: "desktop.signin.refused.profile_locked",
    tone: "warning",
    icon: "lock",
  },
  KEYRING_UNAVAILABLE: {
    key: "desktop.signin.refused.keyring_unavailable",
    tone: "warning",
    icon: "lock",
  },
  SESSION_NOT_PERSISTED: {
    key: "desktop.signin.refused.keyring_unavailable",
    tone: "warning",
    icon: "lock",
  },
  RUNTIME_UNAVAILABLE: {
    key: "desktop.signin.refused.runtime_unavailable",
    tone: "warning",
    icon: "unplug",
  },
  RECEIPT_ABSENT: {
    key: "desktop.signin.refused.receipt_absent",
    tone: "neutral",
    icon: "info",
  },
  RECEIPT_EXPIRED: {
    key: "desktop.signin.refused.receipt_expired",
    tone: "neutral",
    icon: "info",
  },
  // The profile was removed outside the window, such as from the command line.
  PROFILE_REMOVED: {
    key: "desktop.signin.profile_removed",
    tone: "neutral",
    icon: "info",
  },
  CUSTODY_CHANGED: {
    key: "desktop.signin.refused.custody_changed",
    tone: "neutral",
    icon: "info",
  },
  LOGIN_MISMATCH: {
    key: "desktop.signin.refused.login_mismatch",
    tone: "neutral",
    icon: "info",
  },
  GENERATION_CHANGED: {
    key: "desktop.signin.refused.generation_changed",
    tone: "neutral",
    icon: "info",
  },
  // The password proof could not finish in time: the key derivation's permit,
  // lock, child or derivation was late, or the sign-in helper itself ran out
  // of time. Nothing was wrong with the password, so the person is told to try
  // again.
  UNAVAILABLE: BUSY,
  KDF_RESOURCE_BUSY: BUSY,
  KDF_SUPERVISION_BUSY: BUSY,
  KDF_RESOURCE_LIMIT: HOST_LIMIT,
  SIGN_IN_TIMED_OUT: BUSY,
  // The derivation child cannot be started, contained or verified at all:
  // trying again would meet the same refusal, so the person is sent to Logs.
  KDF_SUPERVISION_UNAVAILABLE: MANAGER,
  SPAWN_FAILED: MANAGER,
  MANAGER_UNAVAILABLE: MANAGER,
  MANAGER_UNSUPPORTED: MANAGER,
  // The window's own login could not be bound to one desktop session, so no
  // runtime can admit it. Each says what the person can change.
  LOGIN_SESSION_NONE: {
    key: "desktop.signin.refused.login_session_none",
    tone: "warning",
    icon: "unplug",
  },
  LOGIN_SESSION_SEVERAL: {
    key: "desktop.signin.refused.login_session_several",
    tone: "warning",
    icon: "unplug",
  },
  LOGIN_SESSION_INACTIVE: {
    key: "desktop.signin.refused.login_session_inactive",
    tone: "warning",
    icon: "unplug",
  },
  LOGIN_SESSION_OUTSIDE: {
    key: "desktop.signin.refused.login_session_outside",
    tone: "warning",
    icon: "unplug",
  },
  LOGIN_SESSION_RESTARTED: {
    key: "desktop.signin.refused.login_session_restarted",
    tone: "neutral",
    icon: "info",
  },
  LOGIN_SESSION_UNREADABLE: {
    key: "desktop.signin.refused.login_session_unreadable",
    tone: "danger",
    icon: "alert",
  },
};

const OTHER = {
  key: "desktop.signin.refused.other",
  tone: "danger",
  icon: "alert",
} as const;

/**
 * A refusal, said in the shell's own words. A throttle shows its wait as it
 * runs down and leaves when the wait is over; the running number is for the
 * eye only, so a screen reader hears the wait once, not every second.
 */
export function AccountRefusal({
  refusal,
  seconds,
  quiet = false,
}: {
  refusal: SignInRefusal | null;
  seconds: number;
  /** A second copy of what another pane already announces: read in place,
   * not announced again. */
  quiet?: boolean;
}) {
  const t = useStrings();
  if (!refusal) return null;
  const code = refusal.code.toUpperCase();
  const entry =
    refusal.operation === "manager"
      ? MANAGER
      : (code && REFUSALS[code]) || OTHER;
  const total = refusal.retryAfterSeconds ?? 0;
  if (code === "THROTTLED") {
    if (seconds <= 0) return null;
    return (
      <Alert tone="warning" icon={<Icon name="clock" />}>
        <span className="sr-only">{t(entry.key, { seconds: total })}</span>
        <span aria-hidden="true">{t(entry.key, { seconds })}</span>
        {total > 0 && (
          <Progress
            className="mt-1.5"
            value={total - seconds}
            max={total}
            aria-hidden="true"
          />
        )}
      </Alert>
    );
  }
  return (
    <Alert
      tone={entry.tone}
      role={quiet ? "note" : entry.tone === "danger" ? "alert" : "status"}
      icon={<Icon name={entry.icon} />}
    >
      {t(entry.key)}
    </Alert>
  );
}
