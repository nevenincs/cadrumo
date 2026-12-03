import { expect, test } from "@playwright/test";
import {
  engineRefusalWords,
  listRefusalWords,
} from "../src/shell/localModelLanes";

// The words that say why the engine or placement, a model list, the reading
// model or a task's model was not changed.

test("a refusal with a word of its own says it, any other says the change failed", () => {
  const t = (key: string) => key;
  expect(engineRefusalWords(t, "agent_local_models_revision_conflict")).toBe(
    "desktop.providers.local_models_refused_revision_conflict",
  );
  expect(
    engineRefusalWords(t, "agent_local_models_committed_readback_failed"),
  ).toBe("desktop.providers.local_models_refused_committed_readback_failed");
  expect(engineRefusalWords(t, "agent_local_models_catalog_unavailable")).toBe(
    "desktop.providers.local_models_refused_catalog_unavailable",
  );
  expect(engineRefusalWords(t, "agent_local_models_list_unreadable")).toBe(
    "desktop.providers.local_models_unreadable",
  );
  expect(engineRefusalWords(t, "agent_local_models_unknown")).toBe(
    "desktop.providers.local_models_refused_unknown",
  );
  expect(engineRefusalWords(t, "agent_local_engine_unavailable")).toBe(
    "desktop.providers.local_engine_unavailable",
  );
  expect(engineRefusalWords(t, "agent_local_models_full")).toBe(
    "desktop.providers.local_engine_change_failed",
  );
  expect(engineRefusalWords(t, "something_else")).toBe(
    "desktop.providers.local_engine_change_failed",
  );
});

test("each reason the service names for a refused list, reading or task change is said in its own words", () => {
  const t = (key: string) => key;
  const said: [string, string][] = [
    [
      "agent_local_models_model_name_invalid",
      "desktop.providers.local_models_refused_invalid_name",
    ],
    [
      "agent_local_models_lane_not_served",
      "desktop.providers.local_models_refused_lane_not_served",
    ],
    [
      "agent_local_models_model_not_listed",
      "desktop.providers.local_models_refused_model_not_listed",
    ],
    [
      "agent_local_models_task_kind_not_served",
      "desktop.providers.local_models_refused_task_kind_not_served",
    ],
    [
      "agent_local_models_effort_not_offered",
      "desktop.providers.local_models_refused_effort_not_offered",
    ],
    [
      "agent_local_models_list_unreadable",
      "desktop.providers.local_models_unreadable",
    ],
    [
      "agent_local_models_unknown",
      "desktop.providers.local_models_refused_unknown",
    ],
  ];
  for (const [code, words] of said)
    expect(listRefusalWords(t, code), code).toBe(words);
});
