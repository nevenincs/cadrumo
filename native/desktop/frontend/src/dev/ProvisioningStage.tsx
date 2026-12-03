import { useEffect, useMemo, useRef, type ReactNode } from "react";
import type { SetupItemId, SetupModelDownload } from "../ipc/componentSetup";

import {
  ProvisioningContext,
  useProvisioningStore,
} from "../shell/provisioning";
import { useSetup } from "../shell/setup";

import type { FixtureModelPresence } from "./fixtures/agentCatalog";
import { setupFixture, type SetupShape } from "./setupFixture";

// A story's provisioning store over the scenario host's synthetic setup, the
// same store the window keeps: nothing is downloaded, and a setup a story
// starts runs by itself, a step every `latencyMs`. A story names the setups
// it starts once the first status is read, and whether their plans are
// approved, so a state such as two setups running side by side is reached
// the way a person reaches it.

/** One setup a story starts: one item, and the model it downloads. */
export type StagedStart = {
  item: SetupItemId;
  download?: SetupModelDownload;
  /** Approves the plan once it is shown. */
  approve?: boolean;
};

export function ProvisioningStage({
  shape,
  latencyMs,
  starts = [],
  openPanel = false,
  models,
  children,
}: {
  shape: SetupShape;
  latencyMs: number;
  starts?: readonly StagedStart[];
  /** Opens the provisioning panel at once. */
  openPanel?: boolean;
  /** Shared synthetic presence updated when a model download completes. */
  models?: FixtureModelPresence;
  children: ReactNode;
}) {
  const host = useMemo(
    () =>
      setupFixture({
        shape,
        latencyMs,
        say: () => undefined,
        readable: () => true,
        ...(models ? { models } : {}),
      }),
    [shape, latencyMs, models],
  );
  const control = useSetup(host, "Demo profile");
  const store = useProvisioningStore(control, "Demo profile");
  const { snapshot, start, answer } = control;
  const read = snapshot !== null && snapshot.rows.length > 0;
  const { open } = store;
  useEffect(() => {
    if (openPanel) open(null);
  }, [openPanel, open]);
  const started = useRef(false);
  useEffect(() => {
    if (!read || started.current) return;
    started.current = true;
    for (const wanted of starts)
      start(wanted.item, wanted.download ? { download: wanted.download } : {});
  }, [read, starts, start]);
  const approved = useRef(new Set<string>());
  useEffect(() => {
    for (const run of snapshot?.runs ?? []) {
      const wanted = starts.find((held) => held.item === run.item);
      if (
        !wanted?.approve ||
        run.stage !== "review" ||
        approved.current.has(run.operation_id)
      )
        continue;
      approved.current.add(run.operation_id);
      answer(run.item, "apply");
    }
  }, [snapshot, starts, answer]);
  return (
    <ProvisioningContext.Provider value={store}>
      {children}
    </ProvisioningContext.Provider>
  );
}
