// The development scenarios: named, deterministic host behaviours for
// designing and testing the shell in a browser. Each one is data; the
// scenario host (./scenarioHost.ts) turns it into a `Host`. Titles and
// summaries are tool text for developers, not product chrome, so they are not
// in the locale catalogues.

import type { LedgerShape } from "./ledgerFixture";
import type { CensoMode } from "./censoFixture";
import type { AeatSyncMode } from "./aeatSyncFixture";
import type { AeatSyncPrepareMode } from "./aeatSyncPrepareFixture";
import type { AeatSyncResultsMode } from "./aeatSyncResultsFixture";
import type { AeatSyncRunMode } from "./aeatSyncRunFixture";
import type { SetupShape } from "./setupFixture";
import type { HostErrorCode, HostFailure } from "../ipc/contract";
import type {
  ManagerSignal,
  ManagerStatus,
  SignInSignal,
  SignInStatus,
} from "../ipc/account";

/** What a submitted password meets. */
export type SubmitOutcome =
  | { kind: "accept" }
  /** The host never answers, so the pending presentation stays up. */
  | { kind: "pending" }
  | { kind: "refuse"; code: string; retryAfterSeconds: number | null }
  /** The command itself fails: the call rejects with a host failure. */
  | { kind: "fail"; code: HostErrorCode };

export type Scenario = {
  censo?: CensoMode;
  /** The AEAT data page: left out, some areas were brought and some were
   * not. */
  aeatSync?: AeatSyncMode;
  /** What an update from the AEAT data page meets: the check before it
   * (left out, nothing blocks), where its run ends (left out, everything is
   * brought) and the results afterwards (left out, a mix). */
  aeatUpdate?: {
    before?: AeatSyncPrepareMode;
    run?: AeatSyncRunMode;
    /** Where the whole history in one step ends; left out, partly. */
    wholeRun?: AeatSyncRunMode;
    results?: AeatSyncResultsMode;
  };
  /** The Sede browser: left out, it opens; `browser_missing`, the runtime
   * refuses every view for want of the browser and names its setup. */
  sedeView?: "browser_missing";
  id: string;
  title: string;
  summary: string;
  /** `desktop_environment`: answered, never answered, or refused. */
  environment: "ready" | "pending" | "failed";
  signIn: {
    /** The status every read reports until a submission or sign-out changes it. */
    status: Omit<SignInStatus, "active_profile">;
    /** Status reads never answer. */
    statusPending?: boolean;
    /** Status reads reject with this host failure. */
    statusFailure?: HostErrorCode | HostFailure;
    submit: SubmitOutcome;
    /** Sign-out answers, or rejects with this host failure. */
    signOutFailure?: HostErrorCode;
    /** What the product reports as left standing once sign-out answers: the
     * person's saved automation setting, and whether a key issued for an
     * external agent can still admit. Where it is left out, the setting is on
     * and no issued key can admit. */
    signOutAccess?: {
      automationEnabled: boolean | null;
      automationAccessRemains: boolean | null;
    };
    /** The active profile's name; null when the host knows none. */
    profile?: string | null;
    /** What creating a profile meets. Accepted where it is left out. */
    create?: SubmitOutcome;
    /** The creation is made although its answer fails to arrive. */
    createLands?: boolean;
  };
  /** The profiles the host can list: none, the one fixture profile, several,
   * or a list that cannot be read; or a host with no profile commands at
   * all, as the desktop host is today, where the shell knows only the one
   * profile the status names. */
  profiles:
    | "none"
    | "one"
    | "several"
    /** Several, one of them under a name the host will not pass on. */
    | "odd"
    /** Read once, and unreadable from then on. */
    | "once"
    | "unreadable"
    | "absent";
  /** The log subscription: fixture records, an available but empty source, a
   * missing or unreadable source, or a subscription that never answers. */
  logs: "records" | "empty" | "missing" | "unreadable" | "pending";
  /** The manager source; "absent" is a desktop that hosts supervision itself. */
  managerLog?: "absent" | "unreadable" | "rejected";
  /** Synthetic observation timelines; these never run in a packaged host. */
  supervision?: {
    initial: ManagerStatus;
    submitDelayMs?: number;
    events: {
      afterMs: number;
      manager?: ManagerSignal;
      signIn?: SignInSignal;
      presence?: SignInStatus["state"];
      statusDelayMs?: number;
      statusFailure?: HostErrorCode;
      deliverAfterUnsubscribe?: boolean;
    }[];
  };
  /** Terminal sessions: fixture output, a session that starts and prints
   * nothing, one that starts and then fails, one that fails to start, or one
   * that never starts. */
  terminals: "fixture" | "silent" | "failing" | "failed" | "pending";
  /** How the documentation fixture answers a search. */
  docsSearch: "results" | "empty" | "slow" | "failed";
  /** Clipboard and external-link calls: served from memory, or refused. */
  services: "memory" | "refused";
  /** Explicit manager-start scenarios only; older hosts offer no command. */
  manager?: {
    installResult?: "dispatched" | "pending" | { code: HostErrorCode };
    /** Simulate the native host's automatic dispatch before React mounts. */
    autoDispatched?: boolean;
    result: "dispatched" | "pending" | "unsupported" | { code: HostErrorCode };
    /** Fixed dispatch-answer delay, independent of profile/sign-in latency. */
    delayMs?: number;
    /** Status reads after dispatch before the runtime becomes available. */
    readyAfterReads?: number;
    /** Hold a ready status answer so navigation can happen before it lands. */
    readyReadDelayMs?: number;
    /** Status reads fail after dispatch, following the initial unavailable read. */
    statusFailureAfterDispatch?: HostErrorCode;
  };
  /** The profile views: the fixture calendar and notification counts, a
   * calendar with nothing due and notifications never captured, reads that
   * are refused, or a host that offers no views at all, as the desktop host
   * does today. */
  views: "fixture" | "empty" | "refused" | "none";
  /** The component setup of the made-up computer; left out, the host
   * offers no setup. The `setup` parameter chooses another shape. */
  setup?: SetupShape;
  /** How the made-up ledger answers wherever the views are offered: the
   * fixture, nothing recorded, writes refused, writes whose outcome is
   * unknown, nothing readable, or every answer slow. Left out, the fixture.
   * The `ledger` parameter chooses another shape. */
  ledger?: LedgerShape;
};

const signedOut: Scenario["signIn"]["status"] = {
  supported: true,
  state: "absent",
  runtimeAvailable: true,
  refusal: null,
};

const servicesDown: Scenario["signIn"] = {
  status: { ...signedOut, state: "unknown", runtimeAvailable: false },
  submit: {
    kind: "refuse",
    code: "RUNTIME_UNAVAILABLE",
    retryAfterSeconds: null,
  },
};

const base = {
  environment: "ready",
  logs: "records",
  terminals: "fixture",
  docsSearch: "results",
  services: "memory",
  views: "fixture",
  profiles: "several",
} as const satisfies Partial<Scenario>;

export const SCENARIOS: readonly Scenario[] = [
  {
    ...base,
    id: "censo-ready",
    title: "Censo: Review imported data",
    summary:
      "Open Your profile, then Sync from AEAT. This is a simulation; no AEAT request is sent.",
    censo: "ready",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "censo-running",
    title: "Censo: A pull that keeps going",
    summary:
      "Start a Censo pull from any entry: it keeps reading across page changes until the scenario lets it reach its review. This is a simulation; no AEAT request is sent.",
    censo: "running",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "censo-initial-unknown",
    title: "Censo: Initial status unavailable",
    summary: "Simulates recovery of a known operation without contacting AEAT.",
    censo: "initial_unknown",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "censo-refused",
    title: "Censo: Profile refused",
    summary: "Simulates a profile mismatch without contacting AEAT.",
    censo: "refused",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "censo-browser-missing",
    title: "Censo: Browser not set up",
    summary:
      "Open Your profile, then Sync from AEAT: each pull stops for want of the browser and offers its setup. No AEAT request is sent.",
    censo: "browser_missing",
    setup: "fresh",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "sede-browser-missing",
    title: "Sede: Browser not set up",
    summary:
      "Open the Sede browser: the view stops for want of the browser and offers its setup. No AEAT page is opened.",
    sedeView: "browser_missing",
    setup: "fresh",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "censo-nie",
    title: "Censo: Missing NIE support number",
    summary:
      "Open Your profile, then Sync from AEAT. This is a simulation; no AEAT request is sent.",
    censo: "nie",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "censo-uncertain",
    title: "Censo: Interrupted retrieval",
    summary:
      "Open Your profile, then Sync from AEAT. This is a simulation; no AEAT request is sent.",
    censo: "uncertain",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },

  {
    ...base,
    id: "user-profile",
    title: "User profile: edit and filter",
    summary:
      "Open Your profile in the rail: search saved details, select sections, fill the missing tax ID, and add, edit or remove partners. All changes are in-memory demo data.",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync",
    title: "AEAT data: what was brought and when",
    summary:
      "Open AEAT data from the palette: six areas, each with its state, its date and the counts it serves. Bringing data is recorded and changes nothing.",
    censo: "ready",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-running",
    title: "AEAT data: an update that keeps going",
    summary:
      "Update from AEAT: the page follows the run, which keeps going until it is stopped.",
    aeatUpdate: { run: "running" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-browser",
    title: "AEAT data: the browser is not installed",
    summary:
      "Update from AEAT stops for the missing browser, installs it, and goes on by itself.",
    aeatUpdate: { before: "browser_missing" },
    setup: "fresh",
    censo: "ready",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-browser-blocked",
    title: "AEAT data: the browser cannot be downloaded",
    summary:
      "Update from AEAT stops for the missing browser; its install finds the download host unreachable, says why and offers another try.",
    aeatUpdate: { before: "browser_missing" },
    setup: "unreachable",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-phone",
    title: "AEAT data: AEAT waits for approval on the phone",
    summary:
      "Update from AEAT waits for the Cl@ve approval on the phone; approving carries the update on, and cancelling leaves it.",
    aeatUpdate: { before: "phone" },
    censo: "ready",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-access",
    title: "AEAT data: AEAT access not set up",
    summary:
      "Update from AEAT stops for want of AEAT access and leads to the access editor in the profile.",
    aeatUpdate: { before: "access_missing" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-unset",
    title: "AEAT data: neither AEAT access nor the browser is set up",
    summary:
      "Update from AEAT says first that AEAT access is not set up and leads to the access editor, before any browser download is offered.",
    aeatUpdate: { before: "nothing_set_up" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-timeout",
    title: "AEAT data: the AEAT session times out",
    summary:
      "An update pauses when AEAT ends the session; signing in again carries it on.",
    aeatUpdate: { run: "paused" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-documents",
    title: "AEAT data: documents brought and reads not offered skipped",
    summary:
      "An update brings read notifications' documents and skips the reads AEAT does not offer for the sign-in method.",
    aeatUpdate: { run: "documents_and_skipped", results: "mixed" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-partial",
    title: "AEAT data: some parts could not be updated",
    summary: "An update ends with a failed year and a failed area.",
    aeatUpdate: { run: "partial_failure", results: "failed" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-unknown",
    title: "AEAT data: an outcome that could not be confirmed",
    summary:
      "An update ends with parts whose outcome is unknown; reading them again is warned first.",
    aeatUpdate: { run: "unknown", results: "unknown" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-failed-empty",
    title: "AEAT data: unavailable empty results",
    summary: "Failed reads provide no declaration or notification rows.",
    aeatUpdate: { run: "partial_failure", results: "failed_empty" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-unknown-empty",
    title: "AEAT data: unknown empty results",
    summary: "Unconfirmed reads provide no declaration or notification rows.",
    aeatUpdate: { run: "unknown", results: "unknown_empty" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-refresh-failed",
    title: "AEAT data: a saved-results refresh fails",
    summary:
      "The local read after a retry fails; reloading recovers the saved results.",
    aeatUpdate: { run: "partial_failure", results: "refresh_failed" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-retry-unknown",
    title: "AEAT data: retry outcome is unknown",
    summary:
      "The host requires retry acknowledgement and the saved-result read fails.",
    aeatUpdate: { run: "partial_failure", results: "retry_unknown" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-retry-pending",
    title: "AEAT data: a retry request is pending",
    summary: "The host has not yet answered the retry request.",
    aeatUpdate: { run: "partial_failure", results: "retry_pending" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-empty",
    title: "AEAT data: confirmed empty results",
    summary: "Completed reads found no declarations or notifications.",
    aeatUpdate: { run: "nothing_found", results: "empty" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-quiet",
    title: "AEAT data: nothing new",
    summary: "An update ends and AEAT had nothing new.",
    aeatUpdate: { run: "nothing_found", results: "quiet" },
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-inside-horizon",
    title: "AEAT data: brought a day inside each horizon",
    summary:
      "Each area was last brought one day before it would count as possibly out of date, so each says it is up to date.",
    aeatSync: "inside_horizon",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-past-horizon",
    title: "AEAT data: brought a day past each horizon",
    summary:
      "Each area was last downloaded one day after it counts as possibly out of date; each still says only the day it was downloaded.",
    aeatSync: "past_horizon",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-census-running",
    title: "AEAT data: a census pull is going on",
    summary:
      "The census pull keeps reading. Review it from the results: the profile page takes over the same pull.",
    censo: "running",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-never",
    title: "AEAT data: nothing brought yet",
    summary: "Every area shows that it was never brought.",
    aeatSync: "never",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-sync-unavailable",
    title: "AEAT data: cannot be read",
    summary: "The page says it cannot be shown and offers to try again.",
    aeatSync: "unavailable",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "Ana Soler",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "aeat-setup",
    title: "AEAT setup handoff",
    summary:
      "A conversation's setup link opens the AEAT sign-in editor on the profile page, in the window.",
    signIn: {
      status: { ...signedOut, state: "present" },
      profile: "5aa00000-0000-4000-8000-0000000000aa",
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "account-duplicate-observation",
    title: "Duplicate account observation",
    summary:
      "Matching observations preserve a pending profile list; changed refusals still refresh it.",
    signIn: {
      status: signedOut,
      profile: null,
      submit: { kind: "accept" },
    },
    profiles: "none",
    supervision: {
      initial: { state: "ready", failure: null },
      events: [
        ...[100, 1500].map((afterMs, index) => ({
          afterMs,
          signIn: {
            kind: "sign-in-state" as const,
            revision: index + 1,
            status: { ...signedOut, active_profile: null },
          },
        })),
        {
          afterMs: 2500,
          signIn: {
            kind: "sign-in-state",
            revision: 3,
            status: {
              ...signedOut,
              active_profile: null,
              refusal: { code: "THROTTLED", retryAfterSeconds: 10 },
            },
          },
        },
      ],
    },
  },
  {
    ...base,
    id: "manager-observed-recovery",
    title: "Observed supervisor recovery",
    summary:
      "A signed-in view is withheld on supervision loss; ready still waits for fresh authentication.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    supervision: {
      initial: { state: "ready", failure: null },
      events: [
        {
          afterMs: 1000,
          manager: {
            kind: "manager-state",
            revision: 2,
            status: { state: "recovering", failure: null },
          },
        },
        {
          afterMs: 2000,
          manager: {
            kind: "manager-state",
            revision: 1,
            status: { state: "ready", failure: null },
          },
        },
        {
          afterMs: 3000,
          presence: "absent",
          statusDelayMs: 2000,
          manager: {
            kind: "manager-state",
            revision: 3,
            status: { state: "ready", failure: null },
          },
        },
      ],
    },
  },
  {
    ...base,
    id: "manager-observation-failed",
    title: "Supervisor observation failed",
    summary:
      "A public observation failure withholds stale signed-in views and displays only safe failure metadata.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    supervision: {
      initial: { state: "ready", failure: null },
      events: [
        {
          afterMs: 1000,
          manager: {
            kind: "manager-observation-failed",
            revision: 1,
            error: {
              code: "read_failed",
              operation: "manager",
              message: "private supervisor path and exception payload",
            },
          },
        },
      ],
    },
  },
  {
    ...base,
    id: "manager-auth-read-retry",
    title: "Fresh authentication read retries",
    summary:
      "A transient fresh read fails after manager recovery; a later account observation re-arms the canonical read.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    supervision: {
      initial: { state: "ready", failure: null },
      events: [
        {
          afterMs: 1000,
          manager: {
            kind: "manager-state",
            revision: 1,
            status: { state: "recovering", failure: null },
          },
        },
        {
          afterMs: 2000,
          presence: "absent",
          statusFailure: "read_failed",
          manager: {
            kind: "manager-state",
            revision: 2,
            status: { state: "ready", failure: null },
          },
        },
        {
          afterMs: 3000,
          signIn: {
            kind: "sign-in-state",
            revision: 1,
            status: {
              ...signedOut,
              state: "present",
              active_profile: "Old queued profile",
            },
          },
        },
      ],
    },
  },
  {
    ...base,
    id: "manager-late-submission",
    title: "Late sign-in acknowledgement",
    summary:
      "A sign-in answer arrives after supervision loss; it cannot restore the old authentication presentation.",
    signIn: { status: signedOut, submit: { kind: "accept" } },
    supervision: {
      initial: { state: "ready", failure: null },
      submitDelayMs: 4000,
      events: [
        {
          afterMs: 1000,
          manager: {
            kind: "manager-state",
            revision: 1,
            status: { state: "recovering", failure: null },
          },
        },
      ],
    },
  },
  {
    ...base,
    id: "manager-late-host",
    title: "Old host observation",
    summary:
      "A retired scenario host delivers a late manager event; the new host must ignore it.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    supervision: {
      initial: { state: "ready", failure: null },
      events: [
        {
          afterMs: 3000,
          deliverAfterUnsubscribe: true,
          manager: {
            kind: "manager-observation-failed",
            revision: 1,
            error: {
              code: "spawn_failed",
              operation: "manager",
              message: "old host",
            },
          },
        },
      ],
    },
  },
  {
    ...base,
    id: "signed-out",
    title: "Signed out",
    summary:
      "No live sign-in. Any password is accepted after a short, fixed delay.",
    signIn: { status: signedOut, submit: { kind: "accept" } },
  },
  {
    ...base,
    id: "signing-in",
    title: "Signing in",
    summary:
      "Submit any password: the host never answers, so the pending state stays up.",
    signIn: { status: signedOut, submit: { kind: "pending" } },
  },
  {
    ...base,
    id: "signed-in",
    title: "Signed in",
    summary:
      "A live sign-in is present; the terminals run their fixture sessions.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "reconnecting",
    title: "Reconnecting",
    summary:
      "The window's session was suspended after the profile's worker was lost and waits for the saved sign-in. The person is not signed out.",
    signIn: {
      status: {
        ...signedOut,
        state: "present",
        reconnecting: { passwordRequired: false },
      },
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "reconnecting-password",
    title: "Reconnecting, password needed",
    summary:
      "The saved sign-in could not bring the session back: the password form opens, and any password brings it back on the same session.",
    signIn: {
      status: {
        ...signedOut,
        state: "present",
        reconnecting: { passwordRequired: true },
      },
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "reconnecting-wrong-password",
    title: "Reconnecting, wrong password",
    summary:
      "The session waits for the password; every submission is refused with CREDENTIAL_REJECTED, and the session keeps waiting.",
    signIn: {
      status: {
        ...signedOut,
        state: "present",
        reconnecting: { passwordRequired: true },
      },
      submit: {
        kind: "refuse",
        code: "CREDENTIAL_REJECTED",
        retryAfterSeconds: null,
      },
    },
  },
  {
    ...base,
    id: "signed-in-keys-issued",
    title: "Signed in, keys issued",
    summary:
      "A live sign-in is present and a key issued for an external agent can still admit; signing out reports that, since keys do not follow the sign-in.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
      signOutAccess: { automationEnabled: true, automationAccessRemains: true },
    },
  },
  {
    ...base,
    id: "wrong-password",
    title: "Wrong password",
    summary: "Every submission is refused with CREDENTIAL_REJECTED.",
    signIn: {
      status: signedOut,
      submit: {
        kind: "refuse",
        code: "CREDENTIAL_REJECTED",
        retryAfterSeconds: null,
      },
    },
  },
  {
    ...base,
    id: "throttled",
    title: "Throttled",
    summary: "Every submission is refused with THROTTLED and a 30 second wait.",
    signIn: {
      status: signedOut,
      submit: { kind: "refuse", code: "THROTTLED", retryAfterSeconds: 30 },
    },
  },
  {
    ...base,
    id: "profile-locked",
    title: "Profile locked",
    summary:
      "Status carries PROFILE_LOCKED: the refusal shows beside the sign-in form, which stays offered and signs in as ever.",
    signIn: {
      status: {
        ...signedOut,
        refusal: { code: "PROFILE_LOCKED", retryAfterSeconds: null },
      },
      submit: {
        kind: "refuse",
        code: "PROFILE_LOCKED",
        retryAfterSeconds: null,
      },
    },
  },
  {
    ...base,
    id: "no-profile",
    title: "No active profile, no profile commands",
    summary:
      "A host that cannot list or create profiles, as the desktop host is today, and names none: the dialog and the menu say there is no profile, and offer no sign-in.",
    signIn: { status: signedOut, submit: { kind: "accept" }, profile: null },
    profiles: "absent",
  },
  {
    ...base,
    id: "first-run",
    title: "First run",
    summary:
      "No profile exists on this computer: the dialog is the form that creates one. Any name and password are accepted.",
    signIn: { status: signedOut, submit: { kind: "accept" }, profile: null },
    profiles: "none",
  },
  {
    ...base,
    id: "create-refused",
    title: "Profile creation refused",
    summary:
      "No profile exists, and every attempt to create one is refused by the product.",
    signIn: {
      status: signedOut,
      submit: { kind: "accept" },
      profile: null,
      create: {
        kind: "refuse",
        code: "profile_already_exists",
        retryAfterSeconds: null,
      },
    },
    profiles: "none",
  },
  {
    ...base,
    id: "creating-profile",
    title: "Creating a profile",
    summary:
      "No profile exists; submit the form and the host never answers, so the wait stays up.",
    signIn: {
      status: signedOut,
      submit: { kind: "accept" },
      profile: null,
      create: { kind: "pending" },
    },
    profiles: "none",
  },
  {
    ...base,
    id: "create-unanswered",
    title: "Profile creation unanswered",
    summary:
      "No profile exists, and a creation gets no answer and makes nothing: its outcome is not known.",
    signIn: {
      status: signedOut,
      submit: { kind: "accept" },
      profile: null,
      create: { kind: "fail", code: "timed_out" },
    },
    profiles: "none",
  },
  {
    ...base,
    id: "create-lands-unanswered",
    title: "Profile created, answer lost",
    summary:
      "No profile exists; a creation gets no answer, and the profile is there all the same.",
    signIn: {
      status: signedOut,
      submit: { kind: "accept" },
      profile: null,
      create: { kind: "fail", code: "timed_out" },
      createLands: true,
    },
    profiles: "none",
  },
  {
    ...base,
    id: "create-refused-other",
    title: "Profile creation refused for another reason",
    summary:
      "No profile exists, and every creation is refused with a code the shell does not name.",
    signIn: {
      status: signedOut,
      submit: { kind: "accept" },
      profile: null,
      create: {
        kind: "refuse",
        code: "REFUSED_PROFILE_REGISTRATION",
        retryAfterSeconds: null,
      },
    },
    profiles: "none",
  },
  {
    ...base,
    id: "profiles-read-once",
    title: "Profiles readable once",
    summary:
      "Several profiles, listed by the first read and unreadable afterwards.",
    signIn: { status: signedOut, submit: { kind: "accept" } },
    profiles: "once",
  },
  {
    ...base,
    id: "odd-names",
    title: "A profile under a name a command line would rewrite",
    summary:
      "Several profiles, one under a name the product's command line would rewrite: it is listed, signed in to and deleted like any other.",
    signIn: { status: signedOut, submit: { kind: "accept" } },
    profiles: "odd",
  },
  {
    ...base,
    id: "choose-profile",
    title: "Several profiles, none selected",
    summary:
      "Profiles exist and the product has none selected: the person chooses one before a password can be sent.",
    signIn: { status: signedOut, submit: { kind: "accept" }, profile: null },
  },
  {
    ...base,
    id: "one-profile",
    title: "One profile",
    summary:
      "The only profile on this computer: it is named, with nothing to choose.",
    signIn: { status: signedOut, submit: { kind: "accept" } },
    profiles: "one",
  },
  {
    ...base,
    id: "profiles-unreadable",
    title: "Profiles unreadable",
    summary:
      "The status names a profile but the list of profiles cannot be read: sign-in goes to the named one.",
    signIn: { status: signedOut, submit: { kind: "accept" } },
    profiles: "unreadable",
  },
  {
    ...base,
    id: "runtime-unavailable",
    title: "Runtime unavailable",
    summary:
      "Status reports unknown presence with no runtime to ask; submission is disabled.",
    signIn: {
      status: { ...signedOut, state: "unknown", runtimeAvailable: false },
      submit: {
        kind: "refuse",
        code: "RUNTIME_UNAVAILABLE",
        retryAfterSeconds: null,
      },
      profile: null,
    },
    terminals: "silent",
  },
  {
    ...base,
    id: "manager-installation-failed",
    title: "Manager installation failed",
    summary:
      "Automatic startup reports its installation failure and safe OS classification.",
    signIn: {
      ...servicesDown,
      statusFailure: {
        code: "package_unavailable",
        operation: "manager",
        ioKind: "NotFound",
        osCode: 2,
        message: "private installation path and exception payload",
      },
    },
    profiles: "one",
    terminals: "silent",
    manager: { result: "dispatched", autoDispatched: true },
  },
  {
    ...base,
    id: "runtime-starting",
    title: "Runtime starting in background",
    summary:
      "The desktop stays usable while the automatically launched runtime prepares services.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: { result: "dispatched", autoDispatched: true, readyAfterReads: 5 },
    supervision: {
      initial: { state: "starting", failure: null },
      events: [
        {
          afterMs: 5_000,
          manager: {
            kind: "manager-state",
            revision: 1,
            status: { state: "ready", failure: null },
          },
          presence: "absent",
        },
      ],
    },
  },
  {
    ...base,
    id: "runtime-startup-failed",
    title: "Runtime startup status failed",
    summary:
      "The native readiness read fails rather than confirming a ready runtime.",
    signIn: { ...servicesDown, statusFailure: "timed_out" },
    profiles: "one",
    terminals: "silent",
    manager: { result: "dispatched", autoDispatched: true },
  },
  {
    ...base,
    id: "runtime-startup-stalled",
    title: "Runtime startup status stalled",
    summary:
      "The initial availability read never answers; the startup deadline exposes recovery.",
    signIn: { ...servicesDown, statusPending: true },
    profiles: "one",
    terminals: "silent",
    manager: { result: "dispatched", autoDispatched: true },
  },
  {
    ...base,
    id: "manager-recovers",
    title: "Manager restores services",
    summary:
      "Services are down. Starting the manager waits four seconds; later status reads restore the sign-in form.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: {
      result: "dispatched",
      delayMs: 4_000,
      readyAfterReads: 3,
      installResult: "dispatched",
    },
  },
  {
    ...base,
    id: "manager-pending",
    title: "Manager dispatch pending",
    summary:
      "The manager-start request never answers; its pending button stays up while availability reads continue.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: { result: "pending" },
  },
  {
    ...base,
    id: "manager-failed",
    title: "Manager dispatch failed",
    summary:
      "The manager-start request fails with the host's typed spawn_failed refusal.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: { result: { code: "spawn_failed" } },
  },
  {
    ...base,
    id: "manager-unmanaged",
    title: "Manager unavailable in an invalid package",
    summary:
      "The manager-start request refuses an invalid package; services remain down.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: { result: { code: "manager_unavailable" } },
  },
  {
    ...base,
    id: "manager-unsupported",
    title: "Manager dispatch unsupported",
    summary:
      "The manager-start request reports an unsupported platform; services remain down.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: { result: "unsupported" },
  },
  {
    ...base,
    id: "manager-still-down",
    title: "Manager dispatched, services remain down",
    summary:
      "The manager-start request is dispatched but availability reads keep reporting services down through the bounded wait.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: { result: "dispatched" },
  },
  {
    ...base,
    id: "manager-readiness-delayed",
    title: "Manager readiness answer delayed",
    summary:
      "Services are down. Dispatch succeeds, but the ready status answer arrives five seconds later.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: {
      result: "dispatched",
      readyAfterReads: 1,
      readyReadDelayMs: 5_000,
    },
  },
  {
    ...base,
    id: "manager-retry-delayed",
    title: "Manager retry answer delayed",
    summary:
      "Each dispatch fails after four seconds, so a repeated retry can be exercised while its answer is pending.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: { result: { code: "spawn_failed" }, delayMs: 4_000 },
  },
  {
    ...base,
    id: "manager-status-rejected",
    title: "Manager status read rejected",
    summary:
      "Services are initially down. Dispatch succeeds, but subsequent availability reads fail with timed_out.",
    signIn: servicesDown,
    profiles: "one",
    terminals: "silent",
    manager: {
      result: "dispatched",
      statusFailureAfterDispatch: "timed_out",
    },
  },
  {
    ...base,
    id: "unsupported",
    title: "Sign-in unsupported",
    summary:
      "The platform has no lock observer: no sign-in view and no Account section.",
    signIn: {
      status: { ...signedOut, supported: false, state: "unknown" },
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "loading",
    title: "Loading",
    summary:
      "The environment, sign-in status, log subscription and sessions never answer.",
    environment: "pending",
    signIn: {
      status: signedOut,
      statusPending: true,
      submit: { kind: "pending" },
    },
    logs: "pending",
    terminals: "pending",
    docsSearch: "slow",
  },
  {
    ...base,
    id: "empty",
    title: "Empty",
    summary:
      "Signed in with nothing to show: no log records, silent sessions, no search results.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    logs: "empty",
    terminals: "silent",
    docsSearch: "empty",
    views: "empty",
  },
  {
    ...base,
    id: "error",
    title: "Error",
    summary:
      "The environment and status reads are refused, the log source is unreadable, sessions fail to start and shell services refuse.",
    environment: "failed",
    signIn: {
      status: { ...signedOut, state: "unknown" },
      statusFailure: "timed_out",
      submit: { kind: "fail", code: "timed_out" },
    },
    logs: "unreadable",
    terminals: "failed",
    docsSearch: "failed",
    services: "refused",
  },
  {
    ...base,
    id: "logs-missing",
    title: "Log file missing",
    summary:
      "Signed in; the log source reports missing, which is not an empty log.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    logs: "missing",
  },
  {
    ...base,
    id: "manager-log-absent",
    title: "No standalone manager log",
    summary:
      "The desktop hosts supervision, so no manager source is reported and none is flagged.",
    managerLog: "absent",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "manager-log-unreadable",
    title: "Manager log unreadable",
    summary:
      "Python records remain available while the manager log cannot be read.",
    managerLog: "unreadable",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "manager-log-rejected",
    title: "Manager log rows rejected",
    summary:
      "The manager log reports refused diagnostic rows without revealing their content.",
    managerLog: "rejected",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "sign-out-refused",
    title: "Sign-out refused",
    summary:
      "Signed in; the sign-out command fails, so the sign-in stays and the failure shows.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
      signOutFailure: "timed_out",
    },
  },
  {
    ...base,
    id: "session-failure",
    title: "Session failure",
    summary:
      "Signed in; each session starts, prints a line, then fails and exits.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    terminals: "failing",
  },
  {
    ...base,
    id: "terminals-unavailable",
    title: "Terminals cannot start",
    summary:
      "Signed out, and every terminal session fails to start: sign-in is still offered, and a terminal says its session could not start.",
    signIn: { status: signedOut, submit: { kind: "accept" } },
    terminals: "failed",
  },
  {
    ...base,
    id: "views-refused",
    title: "Profile views refused",
    summary:
      "Signed in; every read of a profile view fails, which is not an empty calendar.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    views: "refused",
  },
  {
    ...base,
    id: "setup-first-run",
    title: "Components not set up",
    summary:
      "Signed in on a computer where nothing is set up yet: the provisioning panel opens once with one row per component, each with its own action and progress; the browser and the local AI can run at the same time, the local AI opens to its program and models, the rail's Settings button shows a spinner while a run is live, and Settings' one section opens the panel again.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    setup: "fresh",
  },
  {
    ...base,
    id: "setup-partial",
    title: "One component needs attention",
    summary:
      "Signed in; the browser is ready but the local AI's download arrived damaged and can be tried again. The Google account is signed in, on its own line in Settings.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    setup: "partial",
  },
  {
    ...base,
    id: "google-account",
    title: "Google account not signed in",
    summary:
      "Signed in with everything set up, so Settings shows no setup line; the profile's Google account is not signed in, and Settings and Cmd+K offer to sign in to Google.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    setup: "google_signed_out",
  },
  {
    ...base,
    id: "ledger",
    title: "Ledger",
    summary:
      "Signed in with a made-up 2026 ledger of a design studio: about 350 movements, 60 invoices, receipts, rules and two accounts, and a few movements in earlier years. Add ?ledger=empty, refused, unknown, unavailable or slow for its other answers.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
  },
  {
    ...base,
    id: "no-views",
    title: "No profile views",
    summary:
      "Signed in on a host that offers no profile views, as the desktop host does today: nothing leads to one.",
    signIn: {
      status: { ...signedOut, state: "present" },
      submit: { kind: "accept" },
    },
    views: "none",
  },
];

export const DEFAULT_SCENARIO = "signed-out";

export function findScenario(id: string | null): Scenario {
  const found = SCENARIOS.find((scenario) => scenario.id === id);
  if (found) return found;
  const fallback = SCENARIOS.find(
    (scenario) => scenario.id === DEFAULT_SCENARIO,
  );
  if (!fallback) throw new Error("The default scenario is not declared.");
  return fallback;
}
