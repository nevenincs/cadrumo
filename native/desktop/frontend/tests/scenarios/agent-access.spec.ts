import { expect, test, type Page } from "@playwright/test";
import { TAKEN_PORT } from "../../src/dev/agentAccessFixture";
import { label } from "../support/strings";

// The external-applications section of the settings: one switch, a plain line
// saying who can connect, and the signed-in profile's keys. Where the
// connection listens and on which port are under Advanced. A key's string
// reaches the window only in the answer to an add or a display, and leaves it
// when the person closes the panel that shows it. The fixture host answers as
// the desktop host does.

const settings = (target: Page) => target.locator(".settings");
const section = (target: Page) =>
  target.locator('[data-settings-section="external-applications"]');
const cards = (target: Page) =>
  section(target).locator("[data-agent-key-card]");
const hostCalls = (target: Page) =>
  target.evaluate(() => window.__scenarioHostCalls ?? []);

async function open(target: Page) {
  await target.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await target.locator('[data-rail="settings"]').click();
  await settings(target)
    .getByRole("button", {
      name: label("desktop.external_apps.title"),
      exact: true,
    })
    .click();
  await expect(
    section(target).getByText(label("desktop.external_apps.status_network")),
  ).toBeVisible();
}

test("pressing Add key opens the form, and the new key is shown at once with each application's settings until closed", async ({
  page,
}) => {
  await open(page);
  await expect(cards(page)).toHaveCount(2);
  await section(page)
    .locator('[data-settings-item="external-apps:add"]')
    .click();
  const form = section(page).locator(
    '[data-settings-item="external-apps:add-form"]',
  );
  await expect(form).toBeVisible();
  // Thirty days is chosen until the person picks another.
  await expect(
    form.getByRole("radio", {
      name: label("desktop.external_apps.expiry_days", { count: 30 }),
    }),
  ).toBeChecked();
  await form
    .getByLabel(label("desktop.external_apps.label"), { exact: true })
    .fill("Test laptop");
  await form
    .getByRole("button", { name: label("desktop.external_apps.add_submit") })
    .click();

  const shown = section(page).getByRole("region", {
    name: label("desktop.external_apps.shown_added_title", {
      label: "Test laptop",
    }),
  });
  await expect(shown).toBeVisible();
  const secret = (await shown.locator("[data-agent-key]").textContent()) ?? "";
  expect(secret).toMatch(/^cadrumo-api-v2\.[0-9a-f-]{36}\.[\w-]+$/);
  await expect(shown.locator("pre")).toContainText(`Bearer ${secret}`);
  await shown
    .getByRole("tab", { name: label("desktop.external_apps.client_codex") })
    .click();
  await expect(shown.locator("pre")).toContainText("CADRUMO_MCP_KEY");
  await shown
    .getByRole("button", { name: label("desktop.external_apps.close") })
    .click();
  await expect(shown).toHaveCount(0);
  expect(await page.locator("body").innerHTML()).not.toContain(secret);
  await expect(cards(page)).toHaveCount(3);
  expect(
    (await hostCalls(page)).filter((call) => call === "agentKeyAdd"),
  ).toEqual(["agentKeyAdd"]);
});

test("where applications connect from is under Advanced, closed until opened", async ({
  page,
}) => {
  await open(page);
  const port = section(page).getByLabel(label("desktop.external_apps.port"), {
    exact: true,
  });
  await expect(port).toBeHidden();
  await section(page)
    .locator('[data-settings-item="external-apps:advanced"]')
    .click();
  await expect(port).toBeVisible();
  const warning = section(page).getByText(
    label("desktop.external_apps.network_warning"),
  );
  await expect(warning).toBeVisible();
  await section(page)
    .getByRole("radio", {
      name: label("desktop.external_apps.reach_this_computer"),
    })
    .click();
  await expect(warning).toHaveCount(0);
  await section(page)
    .locator('[data-settings-item="external-apps:advanced-save"]')
    .click();
  await expect(
    section(page).getByText(
      label("desktop.external_apps.status_this_computer"),
    ),
  ).toBeVisible();
  await section(page)
    .getByRole("switch", { name: label("desktop.external_apps.switch") })
    .click();
  await expect(
    section(page).getByText(label("desktop.external_apps.status_off")),
  ).toBeVisible();
});

test("a port another program holds is said where the switch says it is on, until a free one is chosen", async ({
  page,
}) => {
  await open(page);
  await section(page)
    .locator('[data-settings-item="external-apps:advanced"]')
    .click();
  const port = section(page).getByLabel(label("desktop.external_apps.port"), {
    exact: true,
  });
  const save = section(page).locator(
    '[data-settings-item="external-apps:advanced-save"]',
  );
  const taken = section(page).getByText(
    label("desktop.external_apps.status_port_in_use", {
      port: String(TAKEN_PORT),
    }),
  );
  await port.fill(String(TAKEN_PORT));
  await save.click();
  await expect(taken).toBeVisible();
  await port.fill(String(TAKEN_PORT + 1));
  await save.click();
  await expect(
    section(page).getByText(label("desktop.external_apps.status_network")),
  ).toBeVisible();
  await expect(taken).toHaveCount(0);
});

test("the keys are found by name", async ({ page }) => {
  await open(page);
  const search = section(page).getByRole("searchbox", {
    name: label("desktop.external_apps.search"),
  });
  await search.fill("codex");
  await expect(cards(page)).toHaveCount(1);
  await expect(cards(page)).toContainText("Office Codex");
  await search.fill("nothing like it");
  await expect(cards(page)).toHaveCount(0);
  await expect(
    section(page).getByText(
      label("desktop.external_apps.search_none", { query: "nothing like it" }),
    ),
  ).toBeVisible();
});

test("a key is removed only after its confirmation", async ({ page }) => {
  await open(page);
  await expect(cards(page)).toHaveCount(2);
  await cards(page)
    .first()
    .locator('[data-settings-item="external-apps:remove"]')
    .click();
  expect(
    (await hostCalls(page)).some((call) => call.startsWith("agentKeyRemove")),
  ).toBe(false);
  await cards(page)
    .first()
    .getByRole("button", {
      name: label("desktop.external_apps.remove_confirm_action"),
    })
    .click();
  await expect(cards(page)).toHaveCount(1);
});
