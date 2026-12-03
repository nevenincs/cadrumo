import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";
import { openModelPicker } from "../support/agent";
import { seedLayout } from "../support/layout";

const settings = (page: Page) => page.locator(".settings");
const search = (page: Page) =>
  settings(page).getByRole("combobox", {
    name: label("desktop.settings.search"),
    exact: true,
  });
const agentSlot = (page: Page) =>
  page.locator('[data-settings-section="agent"]');
const providers = (page: Page) => agentSlot(page).locator(".provider-settings");
const access = (page: Page) => agentSlot(page).locator(".agent-access");
const open = (page: Page) =>
  page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
const openAgent = async (page: Page) => {
  await page
    .locator(".pane-agent")
    .getByRole("button", { name: label("desktop.agent.settings"), exact: true })
    .click();
  await expect(agentSlot(page)).toBeVisible();
};
const close = async (page: Page) => {
  await settings(page)
    .getByRole("button", { name: label("desktop.settings.close"), exact: true })
    .click();
  await expect(settings(page)).toHaveCount(0);
};
let errors: string[];
test.beforeEach(({ page }) => {
  errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
});
test.afterEach(() => {
  expect(errors).toEqual([]);
});

test("Appearance/search stay passive with the Agent hidden; explicit Agent loads the one real owner", async ({
  page,
}) => {
  await seedLayout(page, {
    layout: { agentShown: false, docsShown: true, page: "profile" },
  });
  await open(page);
  const reads = () =>
    page.evaluate(() =>
      (window.__scenarioHostCalls ?? []).filter((call) =>
        /^(agentStatus|agentProviderCatalog|providerStatus|agentAccessList)$/.test(
          call,
        ),
      ),
    );
  // The existing host-notice owner reads status on sign-in. Settings must add
  // no read to that baseline merely by opening Appearance or typing.
  await page.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
      ),
  );
  const before = await reads();
  await page.locator('[data-rail="settings"]').click();
  await expect(
    page.locator('[data-settings-section="appearance"]'),
  ).toBeVisible();
  expect(await reads()).toEqual(before);
  await search(page).fill("provider");
  await page.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
      ),
  );
  expect(await reads()).toEqual(before);
  await search(page).fill("");
  await settings(page)
    .getByRole("button", { name: label("desktop.pane.agent"), exact: true })
    .click();
  await expect(providers(page)).toBeVisible();
  await expect(access(page)).toBeVisible();
  await expect(page.locator(".pane-agent .provider-settings")).toHaveCount(0);
  await expect(page.locator(".provider-settings")).toHaveCount(1);
  expect((await reads()).some((call) => call === "providerStatus")).toBe(true);
  await close(page);
  await expect(page.locator('[data-rail="settings"]')).toBeFocused();
});

test("the provider pane is ready while access is held, and the same gear returns focus", async ({
  page,
}) => {
  await open(page);
  await page.evaluate(() => window.__scenarioAgentAccessHold!.hold());
  await openAgent(page);
  await expect(providers(page)).toBeVisible();
  const group = agentSlot(page)
    .locator("details")
    .filter({ hasText: label("desktop.automation_access.title") });
  await expect(group.locator('[aria-busy="true"]')).toBeVisible();
  await page.evaluate(() => window.__scenarioAgentAccessHold!.release());
  await expect(access(page)).toBeVisible();
  await close(page);
  await expect(
    page.locator(".pane-agent").getByRole("button", {
      name: label("desktop.agent.settings"),
      exact: true,
    }),
  ).toBeFocused();
});

test("access remains usable while provider status is busy, without a duplicate panel", async ({
  page,
}) => {
  await open(page);
  await page.evaluate(() =>
    window.__scenarioProviderSignIn!.holdSettingsBusy(),
  );
  await openAgent(page);
  await expect(access(page)).toBeVisible();
  await expect(
    agentSlot(page)
      .getByText(label("desktop.providers.agent_starting"), { exact: true })
      .first(),
  ).toBeVisible();
  await access(page)
    .locator('[data-settings-item="agent-access:tax-values"]')
    .check();
  await access(page)
    .locator('[data-settings-item="agent-access:issue"]')
    .click();
  await expect(
    access(page).getByText(label("desktop.automation_access.issued_title"), {
      exact: true,
    }),
  ).toBeVisible();
  await access(page)
    .locator('[data-settings-item="agent-access:copy"]')
    .click();
  await expect(
    access(page).getByRole("button", {
      name: label("desktop.automation_access.copied"),
      exact: true,
    }),
  ).toBeVisible();
  await access(page)
    .locator('[data-settings-item="agent-access:done"]')
    .click();
  await expect(
    access(page).locator('[data-settings-item="agent-access:issue"]'),
  ).toBeVisible();
  await page.evaluate(() => {
    window.__scenarioProviderSignIn!.releaseSettingsBusy();
    window.__scenarioAgentPublishStatus?.();
  });
  await expect(providers(page)).toBeVisible();
  await expect(page.locator(".provider-settings")).toHaveCount(1);
});

test("a global provider result expands its real lane and does not save or remove credentials", async ({
  page,
}) => {
  await open(page);
  await openAgent(page);
  const lane = providers(page)
    .locator('li[data-lane][data-auth-kind="api_key"]')
    .first();
  await expect(lane).toBeVisible();
  const name = await lane.locator("h4").textContent();
  const publicName = (name ?? "").split("·")[0]!.trim();
  await search(page).fill(publicName);
  const result = settings(page)
    .getByRole("option")
    .filter({ hasText: publicName })
    .first();
  await result.click();
  await expect(lane.locator('[data-slot="lane-expander"]')).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await expect(search(page)).toHaveValue("");
  expect(
    await page.evaluate(() =>
      (window.__scenarioHostCalls ?? []).filter((call) =>
        /^(providerSet|providerReset|providerSignInStart)/.test(call),
      ),
    ),
  ).toEqual([]);
});

test("a task's choose-reading-model door closes Settings then opens the real picker", async ({
  page,
}) => {
  await page.addInitScript(() => {
    window.__fixtureLocalModelsRead = async () => ({
      unreadable: false,
      models: [],
      reading: null,
      reading_source: "none",
      tasks: [],
      local_lanes: [],
      revision: "0".repeat(64),
    });
  });
  await seedLayout(page, {
    layout: { agentShown: false, docsShown: true, page: "profile" },
  });
  await page.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&reading_default=none",
  );
  await page.locator('[data-rail="settings"]').click();
  await settings(page)
    .getByRole("button", { name: label("desktop.pane.agent"), exact: true })
    .click();
  await expect(
    agentSlot(page).locator('[data-slot="task-model-reading-door"]').first(),
  ).toBeVisible();
  await agentSlot(page)
    .locator('[data-slot="task-model-reading-door"]')
    .first()
    .click();
  await expect(settings(page)).toHaveCount(0);
  await expect(
    page.getByRole("dialog", {
      name: label("desktop.agent.settings_title"),
      exact: true,
    }),
  ).toBeVisible();
  await expect(page.locator(".pane-agent")).toBeVisible();
});

test("reader replacement clears the old credential draft and ignores held old access", async ({
  page,
}) => {
  await open(page);
  await page.evaluate(() => window.__scenarioAgentAccessHold!.hold());
  await openAgent(page);
  const lane = providers(page).locator('[data-lane="kimi_api"]');
  await lane.locator('[data-settings-action="key"]').click();
  await lane.locator('input[type="password"]').fill("FAKE-S03-private-draft");
  await page.evaluate(() =>
    window.__scenarioLanguage!.switchAccount("Other profile", "en"),
  );
  await expect(agentSlot(page)).toHaveCount(0);
  await expect(
    page.locator('[data-settings-section="appearance"]'),
  ).toBeVisible();
  await page.evaluate(() => window.__scenarioAgentAccessHold!.release());
  await expect(settings(page).locator('input[type="password"]')).toHaveCount(0);
  expect(await page.locator("body").textContent()).not.toContain(
    "FAKE-S03-private-draft",
  );
  await settings(page)
    .getByRole("button", { name: label("desktop.pane.agent"), exact: true })
    .click();
  await expect(access(page)).toBeVisible();
  await expect(providers(page).locator('input[type="password"]')).toHaveCount(
    0,
  );
});

test("picker repair closes before Settings targets the actual provider lane", async ({
  page,
}) => {
  await open(page);
  const picker = await openModelPicker(page);
  const step = picker.locator('[data-held-step="sign_in"]').first();
  await expect(step).toBeVisible();
  const way = await step
    .locator("xpath=ancestor::tr[@data-way][1]")
    .getAttribute("data-way");
  expect(way).toBeTruthy();
  await step.click();
  await expect(picker).toHaveCount(0);
  await expect(agentSlot(page)).toBeVisible();
  const lane = providers(page).locator(
    `[data-lane="${way!.replace("/", "_")}"]`,
  );
  await expect(lane.locator('[data-slot="lane-expander"]')).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(
    await page.evaluate(() =>
      (window.__scenarioHostCalls ?? []).filter((call) =>
        call.startsWith("providerSignInStart"),
      ),
    ),
  ).toEqual([]);
  await close(page);
  await expect(
    page
      .locator(".pane-agent")
      .getByRole("button", { name: /^Model:/ })
      .first(),
  ).toBeFocused();
});

test("search activation focuses the access issue action without issuing a key", async ({
  page,
}) => {
  await open(page);
  await openAgent(page);
  await expect(access(page)).toBeVisible();
  await search(page).fill(label("desktop.automation_access.issue_submit"));
  await settings(page)
    .getByRole("option")
    .filter({ hasText: label("desktop.automation_access.issue_submit") })
    .first()
    .click();
  await expect(
    access(page).locator('[data-settings-item="agent-access:issue"]'),
  ).toBeFocused();
  expect(
    await page.evaluate(() =>
      (window.__scenarioHostCalls ?? []).filter((call) =>
        call.startsWith("agentAccessIssue"),
      ),
    ),
  ).toEqual([]);
});
