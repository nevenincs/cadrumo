import { expect, test } from "@playwright/test";
import {
  refusalWords,
  serviceWords,
} from "../src/components/agent/agentRefusalWords";
import type { Translate } from "../src/shell/strings";

// A service that refused to start for a cause the launcher names is worded by
// that cause, not by the general failure.

const t = Object.assign((key: string) => key, { locale: "en" }) as Translate;

test("an agent root inside a git project is worded by its own cause", () => {
  expect(refusalWords(t, "agent_hosted_root_in_git_project")).toBe(
    "desktop.agent.service_hosted_root_in_git_project",
  );
  expect(
    serviceWords(t, {
      state: "refused",
      code: "agent_hosted_root_in_git_project",
    }),
  ).toBe("desktop.agent.service_hosted_root_in_git_project");
});

test("a failure the launcher does not name keeps the general words", () => {
  expect(refusalWords(t, "agent_service_failed")).toBe(
    "desktop.agent.service_failed",
  );
});
