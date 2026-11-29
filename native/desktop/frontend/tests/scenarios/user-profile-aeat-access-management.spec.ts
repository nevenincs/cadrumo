import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";
import { open } from "../support/userProfilePage";

// The profile page's stored AEAT access: the session the profile keeps, its
// named certificates, the apoderado representation and the sign-in
// diagnostics, each read and changed through the host's own commands. The
// scenario profile signs in with Cl@ve Móvil; nothing reaches the AEAT.

const METHOD = "Cl@ve Móvil";
const CHECK_UNAVAILABLE =
  "The live check of representatives is unavailable, or contact with the AEAT failed.";
const INVALID_NIF =
  "The represented party's tax identifier is not a valid NIF, NIE, or CIF.";
const CLEANUP_WORDS =
  "An authentication logout or reset is still being recovered for this profile.";

async function section(page: Page) {
  await open(page, "censo-ready");
  const found = page.locator("[data-aeat-access]");
  await expect(
    found.getByRole("button", {
      name: label("desktop.profile.aeat.access.title"),
      exact: true,
    }),
  ).toBeVisible();
  await expect(found).toContainText(
    label("desktop.profile.aeat.session.live", { method: METHOD }),
  );
  return found;
}

const calls = (page: Page) =>
  page.evaluate(() => window.__scenarioAeatAccess?.calls() ?? []);

const button = (scope: ReturnType<Page["locator"]>, key: string, values = {}) =>
  scope.getByRole("button", { name: label(key, values), exact: true });

test("the section reads what the profile keeps, in the window's language", async ({
  page,
}) => {
  const access = await section(page);
  await expect(access).toContainText("Workshop representative");
  await expect(access).toContainText(
    label("desktop.profile.aeat.certificates.has_password"),
  );
  await expect(access).toContainText(
    label("desktop.profile.aeat.apoderado.none"),
  );
  // Why a sign-in stopped is said in the product's words, not its token.
  await expect(access).toContainText(
    "The Cl@ve page never reached the step where it waits for your phone.",
  );
  await expect(access).not.toContainText("push-wait-state-not-reached");
  const asked = await calls(page);
  expect(asked).toContain("apoderado:en");
  expect(asked).toContain("diagnostics:en");
});

test("a reset is asked first, names what goes, and covers only the method chosen", async ({
  page,
}) => {
  const access = await section(page);
  await button(access, "desktop.profile.aeat.session.reset").click();
  const dialog = page.getByRole("dialog", {
    name: label("desktop.profile.aeat.session.reset_title"),
    exact: true,
  });
  for (const key of [
    "desktop.profile.aeat.session.removes_sessions",
    "desktop.profile.aeat.session.removes_certificates",
    "desktop.profile.aeat.session.removes_passwords",
    "desktop.profile.aeat.session.removes_clave_password",
  ])
    await expect(dialog).toContainText(label(key));
  await button(dialog, "desktop.profile.cancel").first().click();
  await expect(dialog).toHaveCount(0);
  expect(await calls(page)).not.toContain("reset");

  await button(access, "desktop.profile.aeat.session.reset").click();
  await dialog
    .getByRole("radio", {
      name: label("desktop.profile.aeat.session.scope_method", {
        method: METHOD,
      }),
    })
    .check();
  await button(dialog, "desktop.profile.aeat.session.reset_confirm").click();
  await expect(access).toContainText(
    label("desktop.profile.aeat.session.reset_done"),
  );
  await expect(access).toContainText(
    label("desktop.profile.aeat.session.reset_sessions", { count: 1 }),
  );
  // Only Cl@ve Móvil was reset: the certificates stay.
  await expect(access).toContainText("Workshop representative");
  expect((await calls(page)).filter((call) => call === "reset")).toHaveLength(
    1,
  );
});

test("a certificate password goes to the host and is never shown", async ({
  page,
}) => {
  const access = await section(page);
  const row = access.getByRole("listitem", {
    name: "Workshop representative",
  });
  await button(row, "desktop.profile.aeat.certificates.password_set").click();
  await row
    .getByLabel(
      label("desktop.profile.aeat.certificates.password_label", {
        name: "Workshop representative",
      }),
      { exact: true },
    )
    .fill("made-up-passphrase");
  await button(row, "desktop.profile.aeat.certificates.password_save").click();
  await expect(access).toContainText(
    label("desktop.profile.aeat.certificates.password_stored", {
      name: "Workshop representative",
    }),
  );
  await expect(row).toContainText(
    label("desktop.profile.aeat.certificates.has_password"),
  );
  await expect(page.locator("body")).not.toContainText("made-up-passphrase");
  expect(
    await page.evaluate(() => window.__scenarioAeatAccess?.secretsSent()),
  ).toBe(1);
});

test("the representation shows only the redacted NIF and the AEAT check is information", async ({
  page,
}) => {
  const access = await section(page);
  const setUp = async (nif: string) => {
    await button(access, "desktop.profile.aeat.apoderado.configure").click();
    const form = access.getByRole("form", {
      name: label("desktop.profile.aeat.apoderado.configure"),
    });
    await form
      .getByLabel(label("desktop.profile.aeat.apoderado.nif"), { exact: true })
      .fill(nif);
    await form
      .getByRole("checkbox", {
        name: "IVA periodic and annual returns (modelo 303, 390)",
      })
      .check();
    await button(form, "desktop.profile.aeat.apoderado.save").click();
  };
  // The product refuses a NIF that is not one, in its own words.
  await setUp("123");
  await expect(access.getByRole("alert")).toContainText(INVALID_NIF);
  await setUp("12345678Z");
  await expect(access).toContainText(
    label("desktop.profile.aeat.apoderado.configured"),
  );
  await expect(access).toContainText("····678Z");
  await expect(page.locator("body")).not.toContainText("12345678Z");
  await button(access, "desktop.profile.aeat.apoderado.check").click();
  const said = access
    .getByRole("status")
    .filter({ hasText: CHECK_UNAVAILABLE });
  await expect(said).toBeVisible();
});

test("a refused change says the served words and an unknown one is never retried", async ({
  page,
}) => {
  const access = await section(page);
  await page.evaluate(
    (words) =>
      window.__scenarioAeatAccess?.refuseNext(
        "LOCKED_AUTH_CLEANUP_IN_PROGRESS",
        words,
      ),
    CLEANUP_WORDS,
  );
  await button(access, "desktop.profile.aeat.session.sign_out_all").click();
  await expect(access.getByRole("alert")).toContainText(CLEANUP_WORDS);

  await page.evaluate(() => window.__scenarioAeatAccess?.unknownNext());
  await button(access, "desktop.profile.aeat.session.sign_out_all").click();
  await expect(access).toContainText(
    label("desktop.profile.aeat.access.unknown"),
  );
  expect((await calls(page)).filter((call) => call === "signOut")).toHaveLength(
    2,
  );
});

test("what the phone showed is recorded on the kept sign-in record", async ({
  page,
}) => {
  const access = await section(page);
  await button(access, "desktop.profile.aeat.diagnostics.report").click();
  await access
    .getByRole("radio", {
      name: label("desktop.profile.aeat.diagnostics.phone.app_did_not_prompt"),
    })
    .check();
  await button(access, "desktop.profile.aeat.diagnostics.record").click();
  await expect(access).toContainText(
    label("desktop.profile.aeat.diagnostics.phone_reported", {
      state: label("desktop.profile.aeat.diagnostics.phone.app_did_not_prompt"),
    }),
  );
  expect(await calls(page)).toContain("reportDiagnostic:en");
});
