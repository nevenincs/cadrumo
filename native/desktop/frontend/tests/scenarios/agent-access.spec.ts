import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";

// The external-applications section of the settings: the network door's
// switch, where it listens and on which port, and the signed-in profile's
// keys for applications outside Cadrumo. A key's string reaches the window
// only in the answer to an add or a display, and leaves it with the dialog.
// The fixture host answers as the desktop host does.

const settings = (target: Page) => target.locator(".settings");
const section = (target: Page) =>
  target.locator('[data-settings-section="external-applications"]');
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
    section(target).getByText(label("desktop.external_apps.door_off")),
  ).toBeVisible();
}

test("a key is added once, shown with its configurations, and leaves the window with the dialog", async ({
  page,
}) => {
  await open(page);
  const keys = section(page).locator("li[aria-labelledby]");
  await expect(keys).toHaveCount(2);
  await section(page)
    .locator('[data-settings-item="external-apps:add"]')
    .click();
  const form = page.getByRole("dialog", {
    name: label("desktop.external_apps.add_title"),
  });
  await expect(
    form.getByText(label("desktop.external_apps.add_destination")),
  ).toBeVisible();
  // Thirty days is chosen until the person picks another stop.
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

  const shown = page.getByRole("dialog", {
    name: label("desktop.external_apps.shown_added_title", {
      label: "Test laptop",
    }),
  });
  const key = shown.getByLabel(label("desktop.external_apps.key"), {
    exact: true,
  });
  const secret = await key.inputValue();
  expect(secret.length).toBeGreaterThan(0);
  await expect(shown.locator("pre")).toContainText(`Bearer ${secret}`);
  await shown
    .getByRole("tab", { name: label("desktop.external_apps.client_codex") })
    .click();
  await expect(shown.locator("pre")).toContainText("CADRUMO_MCP_KEY");
  await expect(
    shown.getByText(label("desktop.external_apps.codex_note")),
  ).toBeVisible();
  await shown
    .getByRole("button", { name: label("desktop.external_apps.done") })
    .click();
  await expect(shown).toHaveCount(0);
  expect(await page.locator("body").innerHTML()).not.toContain(secret);
  await expect(keys).toHaveCount(3);
  expect(
    (await hostCalls(page)).filter((call) => call === "agentKeyAdd"),
  ).toEqual(["agentKeyAdd"]);
});

test("the switch listens on all interfaces with the plain-HTTP warning, which leaves on this computer only", async ({
  page,
}) => {
  await open(page);
  const warning = section(page).getByText(
    label("desktop.external_apps.network_warning"),
  );
  await section(page)
    .getByRole("switch", { name: label("desktop.external_apps.switch") })
    .click();
  await expect(
    section(page).getByText(
      label("desktop.external_apps.door_listening_all", { port: 23745 }),
    ),
  ).toBeVisible();
  await expect(warning).toBeVisible();
  await section(page)
    .getByRole("radio", {
      name: label("desktop.external_apps.bind_this_computer_only"),
    })
    .click();
  await section(page)
    .locator('[data-settings-item="external-apps:door-save"]')
    .click();
  await expect(
    section(page).getByText(
      label("desktop.external_apps.door_listening_this_computer", {
        port: 23745,
      }),
    ),
  ).toBeVisible();
  await expect(warning).toHaveCount(0);
});

test("a key is removed only after its confirmation", async ({ page }) => {
  await open(page);
  const keys = section(page).locator("li[aria-labelledby]");
  await expect(keys).toHaveCount(2);
  await keys
    .first()
    .locator('[data-settings-item="external-apps:remove"]')
    .click();
  expect(
    (await hostCalls(page)).some((call) => call.startsWith("agentKeyRemove")),
  ).toBe(false);
  await keys
    .first()
    .getByRole("button", {
      name: label("desktop.external_apps.remove_confirm_action"),
    })
    .click();
  await expect(keys).toHaveCount(1);
});
