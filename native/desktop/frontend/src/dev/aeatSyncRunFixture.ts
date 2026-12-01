import type {
  AeatSyncAreaOutcome,
  AeatSyncItemState,
  AeatSyncRunArea,
  AeatSyncRunPort,
  AeatSyncRunSnapshot,
  AeatSyncRunState,
} from "../shell/aeatSyncRun";
import type { AeatSyncAreaId } from "../shell/aeatSync";
import type {
  AeatSyncReason,
  AeatSyncRunPart,
} from "../shell/aeatSyncContract";

declare global {
  interface Window {
    __scenarioAeatRun?: {
      failReads(fail: boolean): void;
      failObservations(fail: boolean): void;
      failAfterStart(): void;
      publish(mode: AeatSyncRunMode): void;
    };
  }
}

/** What the scenario's update from AEAT is in the middle of. */
export type AeatSyncRunMode =
  /** No update has started. */
  | "idle"
  /** Going on: two areas done, one running, two waiting. */
  | "running"
  /** Done, with a failed year and a failed area beside parts that worked. */
  | "partial_failure"
  /** Done, with a part whose outcome could not be confirmed. */
  | "unknown"
  /** Done, and AEAT had nothing new. */
  | "nothing_found"
  /** A stop is waiting for the step in progress. */
  | "stopping"
  /** Stopped before every area was reached. */
  | "stopped"
  /** The AEAT session ended partway. */
  | "paused"
  /** Done, and everything was brought. */
  | "done"
  /** Done: read notifications' documents brought, and the reads the
   * backend served as not available skipped. */
  | "documents_and_skipped"
  /** The whole history in one step, going on: it cannot be stopped. */
  | "whole_history"
  /** The whole history in one step, done with part of it failed. */
  | "whole_history_partial";

let next = 1;
function part(
  state: AeatSyncItemState,
  year: number | null = null,
  reason: AeatSyncReason | null = null,
  kind: AeatSyncRunPart | null = null,
) {
  return { item: next++, year, part: kind, state, reason };
}

function named(
  kind: AeatSyncRunPart,
  state: AeatSyncItemState,
  reason: AeatSyncReason | null = null,
) {
  return part(state, null, reason, kind);
}

function area(
  id: AeatSyncAreaId,
  state: AeatSyncRunArea["state"],
  items: ReturnType<typeof part>[],
): AeatSyncRunArea {
  return { area: id, state, outcome: null, items };
}

/** Each area's outcome as the host serves it: the worst of its settled
 * parts. The demo stands in for the host's own judgement. */
function served(snapshot: AeatSyncRunSnapshot): AeatSyncRunSnapshot {
  const rank: AeatSyncAreaOutcome[] = [
    "not_available",
    "nothing_found",
    "brought",
    "partial",
    "failed",
    "unknown",
  ];
  return {
    ...snapshot,
    areas: snapshot.areas.map((a) => {
      const settled = a.items
        .map((i) => i.state)
        .filter((s): s is AeatSyncAreaOutcome =>
          (rank as string[]).includes(s),
        );
      const outcome =
        rank[Math.max(-1, ...settled.map((s) => rank.indexOf(s)))] ?? null;
      return { ...a, outcome };
    }),
  };
}

function years(...states: AeatSyncItemState[]) {
  return states.map((state, i) => part(state, 2024 - i));
}

function snapshot(mode: AeatSyncRunMode): AeatSyncRunSnapshot | null {
  next = 1;
  const settled = (
    state: AeatSyncRunState,
    areas: AeatSyncRunArea[],
    stoppable = true,
  ) => ({ state, stoppable, areas });
  switch (mode) {
    case "idle":
      return null;
    case "running":
      return settled("running", [
        area("census", "finished", [part("brought")]),
        area("identity", "finished", [part("nothing_found")]),
        area("notifications", "running", [part("running")]),
        area("iva", "waiting", [part("waiting")]),
        area("filed", "waiting", []),
      ]);
    case "partial_failure":
      return settled("done", [
        area("census", "finished", [part("brought")]),
        area("identity", "finished", [part("failed", null, "unavailable")]),
        area("notifications", "finished", [part("brought")]),
        area("iva", "finished", [part("nothing_found")]),
        area("filed", "finished", [
          part("brought", 2024),
          part("failed", 2023, "refused"),
          part("brought", 2022),
        ]),
      ]);
    case "unknown":
      return settled("done", [
        area("census", "finished", [part("brought")]),
        area("identity", "finished", [part("brought")]),
        area("notifications", "finished", [part("unknown")]),
        area("iva", "finished", [part("brought")]),
        area("filed", "finished", [
          part("brought", 2024),
          part("unknown", 2023),
        ]),
      ]);
    case "nothing_found":
      return settled("done", [
        area("census", "finished", [part("nothing_found")]),
        area("identity", "finished", [part("nothing_found")]),
        area("notifications", "finished", [part("nothing_found")]),
        area("iva", "finished", [part("nothing_found")]),
        area("filed", "finished", [
          part("nothing_found", 2024),
          part("nothing_found", 2023),
        ]),
      ]);
    case "stopping":
      return settled("stopping", [
        area("census", "finished", [part("brought")]),
        area("identity", "finished", [part("brought")]),
        area("notifications", "running", [part("running")]),
        area("iva", "waiting", [part("waiting")]),
        area("filed", "waiting", []),
      ]);
    case "stopped":
      return settled("stopped", [
        area("census", "finished", [part("brought")]),
        area("identity", "finished", [part("brought")]),
        area("notifications", "finished", [part("brought")]),
        area("iva", "not_started", [part("not_started")]),
        area("filed", "not_started", []),
      ]);
    case "paused":
      return settled("paused", [
        area("census", "finished", [part("brought")]),
        area("identity", "finished", [part("brought")]),
        area("notifications", "finished", [part("brought")]),
        area("iva", "finished", [part("nothing_found")]),
        area("filed", "running", [
          ...years("brought", "not_started", "not_started"),
        ]),
      ]);
    case "done":
      return settled("done", [
        area("census", "finished", [part("brought")]),
        area("identity", "finished", [part("brought")]),
        area("notifications", "finished", [part("brought")]),
        area("iva", "finished", [part("brought")]),
        area("filed", "finished", years("brought", "brought", "brought")),
        area("expedientes", "finished", [part("brought")]),
      ]);
    case "documents_and_skipped":
      return settled("done", [
        area("census", "finished", [part("brought")]),
        area("identity", "finished", [
          named("nif_iva", "not_available", "sign_in_method"),
          named("tgvi", "brought"),
        ]),
        area("notifications", "finished", [
          named("list", "brought"),
          named("document", "brought"),
          named("document", "brought"),
        ]),
        area("iva", "finished", [
          named("history", "brought"),
          named("wallet", "not_available", "no_period"),
        ]),
        area("filed", "finished", years("brought", "brought")),
        area("expedientes", "finished", [part("brought")]),
      ]);
    case "whole_history":
      return settled(
        "running",
        [area("filed", "running", [named("whole_history", "running")])],
        false,
      );
    case "whole_history_partial":
      return settled(
        "done",
        [area("filed", "finished", [named("whole_history", "partial")])],
        false,
      );
  }
}

/** The update's host port over demo data. Stop, a retry and a resume move the
 * demo along a step so each state can be followed; nothing is read. `begin`
 * is a start asked of the host: the run goes on for a moment and then
 * reaches `outcome`, where it stays. */
export function aeatSyncRunFixture(
  mode: AeatSyncRunMode,
  say: (line: string) => void,
): AeatSyncRunPort & { begin(outcome: AeatSyncRunMode): void } {
  let current = snapshot(mode);
  const listeners = new Set<() => void>();
  const push = () => listeners.forEach((listener) => listener());
  let failReads = false;
  let failObservations = false;
  let failAfterStart = false;
  if (typeof window !== "undefined")
    window.__scenarioAeatRun = {
      failReads(fail) {
        failReads = fail;
        push();
      },
      failObservations(fail) {
        failObservations = fail;
      },
      failAfterStart() {
        failAfterStart = true;
      },
      publish(mode) {
        current = snapshot(mode);
        push();
      },
    };
  const set = (patch: (s: AeatSyncRunSnapshot) => AeatSyncRunSnapshot) => {
    if (current) current = patch(current);
    push();
  };
  const settle = (item: number, state: AeatSyncItemState) =>
    set((s) => ({
      ...s,
      areas: s.areas.map((a) => ({
        ...a,
        state: a.items.some((i) => i.item === item) ? "finished" : a.state,
        items: a.items.map((i) =>
          i.item === item ? { ...i, state, reason: null } : i,
        ),
      })),
    }));
  return {
    begin(outcome) {
      if (failAfterStart) failReads = true;
      const whole =
        outcome === "whole_history" || outcome === "whole_history_partial";
      current = snapshot(whole ? "whole_history" : "running");
      push();
      if (outcome !== "running" && outcome !== "whole_history")
        setTimeout(() => {
          current = snapshot(outcome);
          push();
        }, 700);
    },
    progress: () => {
      return failReads
        ? Promise.reject(new Error("Progress unavailable"))
        : Promise.resolve(current && served(current));
    },
    observe(changed) {
      if (failObservations)
        return Promise.reject(new Error("Observation unavailable"));
      listeners.add(changed);
      return Promise.resolve(() => listeners.delete(changed));
    },
    stop() {
      say("aeatSyncRun.stop");
      set((s) => ({ ...s, state: "stopping" }));
      setTimeout(
        () =>
          set((s) => ({
            ...s,
            state: "stopped",
            areas: s.areas.map((a) =>
              a.state === "waiting"
                ? {
                    ...a,
                    state: "not_started",
                    items: a.items.map((i) => ({
                      ...i,
                      state: "not_started" as const,
                    })),
                  }
                : a.state === "running"
                  ? {
                      ...a,
                      state: "finished",
                      items: a.items.map((i) =>
                        i.state === "running"
                          ? { ...i, state: "brought" as const }
                          : i,
                      ),
                    }
                  : a,
            ),
          })),
        900,
      );
      return Promise.resolve();
    },
    retry(_profile, area, item, acknowledgedUnknown) {
      say(
        `aeatSyncRun.retry ${area} ${item ?? "all"} acknowledged=${acknowledgedUnknown}`,
      );
      if (item === null) return Promise.resolve();
      settle(item, "running");
      setTimeout(() => settle(item, "brought"), 900);
      return Promise.resolve();
    },
    resume() {
      say("aeatSyncRun.resume");
      set((s) => ({ ...s, state: "running" }));
      setTimeout(
        () =>
          set((s) => ({
            ...s,
            state: "done",
            areas: s.areas.map((a) => ({
              ...a,
              state: "finished",
              items: a.items.map((i) =>
                i.state === "not_started" || i.state === "running"
                  ? { ...i, state: "brought" as const }
                  : i,
              ),
            })),
          })),
        1200,
      );
      return Promise.resolve();
    },
  };
}
