import { expect, test } from "@playwright/test";
import {
  refusalWords,
  serviceWords,
  statusLineWords,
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

test("the status line says a refusal settled outside the window once, by its cause", () => {
  const gitProject = {
    state: "refused",
    code: "agent_hosted_root_in_git_project",
  } as const;
  expect(statusLineWords(t, { state: "starting" }, gitProject)).toBe(
    "desktop.agent.service_hosted_root_in_git_project",
  );
  expect(statusLineWords(t, null, gitProject)).toBe(
    "desktop.agent.service_hosted_root_in_git_project",
  );
  expect(statusLineWords(t, gitProject, gitProject)).toBeNull();
});

test("the status line leaves to the column what the column moves on", () => {
  for (const code of [
    "agent_signed_out",
    "agent_provider_credential_missing",
    "agent_runtime_unavailable",
    "agent_service_failed",
  ] as const)
    expect(
      statusLineWords(t, { state: "starting" }, { state: "refused", code }),
    ).toBeNull();
  expect(
    statusLineWords(t, null, { state: "ready", agent_version: "1" }),
  ).toBeNull();
});
