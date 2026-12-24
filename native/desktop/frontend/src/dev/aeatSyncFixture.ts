import type {
  AeatSyncArea,
  AeatSyncPort,
  AeatSyncStart,
  AeatSyncStatus,
} from "../shell/aeatSync";
import {
  SERVED_BORRADOR_IMPORT_YEARS,
  SERVED_RENTA_PAGE,
} from "./servedBorradorGuide";
import { servedFilingYears } from "./servedYearAuthority";
import type { AeatSyncScope } from "../shell/aeatSyncContract";

/** What the scenario's AEAT data page is served. */
export type AeatSyncMode =
  /** Nothing was ever brought. */
  | "never"
  /** Every state the page words, with counts. */
  | "mixed"
  /** Each area was last brought one day inside its horizon. */
  | "inside_horizon"
  /** Each area was last brought one day past its horizon. */
  | "past_horizon"
  /** The saved Borrador cannot be used, with the count the host serves. */
  | "capture_refused"
  /** The saved census cannot be read. */
  | "capture_unreadable"
  /** The status read fails. */
  | "unavailable";

const DAY = 24 * 60 * 60 * 1000;

/** The filing years the demo declarations were filed for: the three before
 * the newest filing year, newest first. */
export const DEMO_FILED_YEARS: readonly number[] = servedFilingYears
  .slice(-4, -1)
  .reverse();

function captureRefused(now: number): AeatSyncArea[] {
  const refused: AeatSyncArea = {
    area: "borrador",
    state: "capture_refused",
    captured_at: new Date(now - 4 * DAY).toISOString(),
    last_attempt: null,
    counts: [{ kind: "borrador_refused", value: 2 }],
    update: "import",
  };
  return mixed(now).map((area) => (area.area === "borrador" ? refused : area));
}

function captureUnreadable(now: number): AeatSyncArea[] {
  return mixed(now).map((area) =>
    area.area === "census"
      ? {
          ...area,
          state: "capture_unreadable",
          captured_at: null,
          last_attempt: null,
        }
      : area,
  );
}

function mixed(now: number): AeatSyncArea[] {
  const ago = (days: number) => new Date(now - days * DAY).toISOString();
  return [
    {
      area: "census",
      state: "current",
      captured_at: ago(12),
      last_attempt: { at: ago(12), outcome: "brought" },
      counts: [],
      update: "bring",
    },
    {
      area: "filed",
      state: "possibly_stale",
      captured_at: ago(130),
      last_attempt: { at: ago(3), outcome: "failed" },
      counts: [
        { kind: "filed_matched", value: 9 },
        { kind: "filed_aeat_only", value: 2 },
        { kind: "filed_local_only", value: 1 },
        { kind: "filed_differing", value: 1 },
      ],
      update: "bring",
    },
    {
      area: "expedientes",
      state: "current",
      captured_at: ago(5),
      last_attempt: { at: ago(5), outcome: "brought" },
      counts: [{ kind: "expediente_declarations", value: 14 }],
      update: "bring",
    },
    {
      area: "notifications",
      state: "possibly_stale",
      captured_at: ago(20),
      last_attempt: { at: ago(1), outcome: "unknown" },
      counts: [{ kind: "unread_notifications", value: 3 }],
      update: "bring",
    },
    {
      area: "iva",
      state: "never_brought",
      captured_at: null,
      last_attempt: null,
      counts: [],
      update: "bring",
    },
    {
      area: "borrador",
      state: "unavailable",
      captured_at: null,
      last_attempt: null,
      counts: [],
      update: "import",
    },
    {
      area: "identity",
      state: "current",
      captured_at: ago(40),
      last_attempt: { at: ago(2), outcome: "nothing_found" },
      counts: [],
      update: "bring",
    },
  ];
}

/** The days after which the backend serves each area as possibly out of
 * date. The page is told the state, never the number. */
const HORIZON_DAYS = {
  notifications: 7,
  iva: 30,
  census: 90,
  filed: 90,
  expedientes: 90,
  identity: 90,
} as const;

/** What the backend serves for areas last brought a day either side of
 * their horizon. */
function horizon(now: number, beyond: boolean): AeatSyncArea[] {
  const areas = (
    [
      "census",
      "filed",
      "expedientes",
      "notifications",
      "iva",
      "identity",
    ] as const
  ).map((area): AeatSyncArea => {
    const at = new Date(
      now - (HORIZON_DAYS[area] + (beyond ? 1 : -1)) * DAY,
    ).toISOString();
    return {
      area,
      state: beyond ? "possibly_stale" : "current",
      captured_at: at,
      last_attempt: { at, outcome: "brought" },
      counts: [],
      update: "bring",
    };
  });
  return [
    ...areas,
    {
      area: "borrador",
      state: "never_brought",
      captured_at: null,
      last_attempt: null,
      counts: [],
      update: "import",
    },
  ];
}

function never(): AeatSyncArea[] {
  return (
    [
      "census",
      "filed",
      "expedientes",
      "notifications",
      "iva",
      "borrador",
      "identity",
    ] as const
  ).map((area) => ({
    area,
    state: "never_brought",
    captured_at: null,
    last_attempt: null,
    counts: [],
    update: area === "borrador" ? "import" : "bring",
  }));
}

/** The modelos the demo host offers a choice of for filed declarations, in
 * the registry's order. */
export const DEMO_FILED_FORMS: readonly string[] = ["100", "130", "303", "390"];

/** What the demo host serves to choose from: every area an update reads,
 * the last four supported filing years and the demo modelos, each under a
 * key as the host mints them. */
export function demoAeatSyncScope(): AeatSyncScope {
  return {
    areas: [
      "census",
      "identity",
      "notifications",
      "iva",
      "filed",
      "expedientes",
    ],
    filed: {
      years: servedFilingYears
        .slice(-4)
        .map((year, index) => ({ key: `year-${index}`, year })),
      forms: DEMO_FILED_FORMS.map((form, index) => ({
        key: `form-${index}`,
        form,
      })),
    },
  };
}

/** The AEAT data page's host port over demo data. A start is recorded and
 * tells `started`, which stands for the run the host would begin, with the
 * areas asked, and the whole history in one step tells `startedWhole`. */
export function aeatSyncFixture(
  mode: AeatSyncMode,
  say: (line: string) => void,
  started: (areas: readonly string[]) => void = () => undefined,
  startedWhole: () => void = () => started([]),
  /** The profile the status names, as the host names the active one. */
  profileId: () => string = () => "demo",
): AeatSyncPort {
  const listeners = new Set<() => void>();
  return {
    status() {
      if (mode === "unavailable")
        return Promise.reject({ code: "unavailable" });
      const status: AeatSyncStatus = {
        profile_id: profileId(),
        borrador_years: [...SERVED_BORRADOR_IMPORT_YEARS],
        borrador_page: SERVED_RENTA_PAGE,
        areas:
          mode === "never"
            ? never()
            : mode === "inside_horizon" || mode === "past_horizon"
              ? horizon(Date.now(), mode === "past_horizon")
              : mode === "capture_refused"
                ? captureRefused(Date.now())
                : mode === "capture_unreadable"
                  ? captureUnreadable(Date.now())
                  : mixed(Date.now()),
      };
      return Promise.resolve(status);
    },
    observe(changed) {
      listeners.add(changed);
      return Promise.resolve(() => listeners.delete(changed));
    },
    start(_profile: string, request: AeatSyncStart) {
      const chosen = request.filed
        ? ` years=${request.filed.years.join(",")} forms=${request.filed.forms.join(",")}`
        : "";
      say(`aeatSync.start ${request.areas.join(",")}${chosen}`);
      started(request.areas);
      listeners.forEach((listener) => listener());
      return Promise.resolve();
    },
    scope() {
      if (mode === "unavailable")
        return Promise.reject({ code: "unavailable" });
      return Promise.resolve(demoAeatSyncScope());
    },
    startWholeHistory() {
      say("aeatSync.startWholeHistory");
      startedWhole();
      listeners.forEach((listener) => listener());
      return Promise.resolve();
    },
  };
}
