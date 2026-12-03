import type { TaskModelChoice } from "../shell/agentSession";
import type { ServedProviderCatalog } from "../shell/agentCatalogContract";
import type { TaskModelEntry } from "../shell/localModelsContract";
import { laneIdOf } from "../shell/agentOffer";

/**
 * The made-up service's setting per task kind, in the order set: only a kind
 * the catalogue serves, on a lane it reports, as the service checks them.
 */
export function fixtureTaskModels(catalog: ServedProviderCatalog) {
  const tasks: TaskModelEntry[] = [];
  return {
    entries: () => tasks.map((entry) => ({ ...entry })),
    clear: () => void tasks.splice(0, tasks.length),
    /** Why the service refuses `taskKind` and `choice`, as the service
     * names it, or null for a kind and lane the catalogue serves. */
    refusal: (
      taskKind: string,
      choice: TaskModelChoice | null,
    ): string | null => {
      if (!catalog.task_kinds.some((kind) => kind.id === taskKind))
        return "agent_local_models_task_kind_not_served";
      if (
        choice &&
        !(catalog.providers ?? []).some(
          (held) => laneIdOf(held.provider_id, held.transport) === choice.lane,
        )
      )
        return "agent_local_models_lane_not_served";
      return null;
    },
    /** Stores `choice` for `taskKind`, or clears it; false when nothing
     * changed. */
    choose: (taskKind: string, choice: TaskModelChoice | null): boolean => {
      const index = tasks.findIndex((entry) => entry.task_kind === taskKind);
      const stored = index < 0 ? null : tasks[index];
      const unchanged = choice
        ? stored?.lane === choice.lane &&
          stored.model === choice.model &&
          stored.effort === choice.effort
        : !stored;
      if (unchanged) return false;
      if (!choice) tasks.splice(index, 1);
      else if (index >= 0) tasks[index] = { task_kind: taskKind, ...choice };
      else tasks.push({ task_kind: taskKind, ...choice });
      return true;
    },
  };
}
