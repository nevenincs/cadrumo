import { expect, test } from "@playwright/test";
import { label } from "../support/strings";
import {
  open,
  band,
  row,
  save,
  aeatEditor,
  profileAction,
} from "../support/userProfilePage";

// The profile page's AEAT access editor: Cl@ve and certificate setup, masked write-only facts and stale-profile refusal.

/** The profile's NIF/NIE, which Cl@ve signs in with. */
const TAX_ID_LABEL = "Tax ID (NIF/NIE/CIF)";

test("saved Cl@ve setup asks specifically for the NIE support number", async ({
  page,
}) => {
  await open(page, "censo-nie");
  const region = band(page);
  await expect(region).toContainText(
    label("auth.sync.requirement.nie_support_required"),
  );
  await expect(region).not.toContainText(
    label("auth.sync.requirement.profile_tax_id_required"),
  );
  await expect(region).not.toContainText(
    label("auth.sync.requirement.auth_method_required"),
  );
  await region
    .getByRole("button", {
      name: label("desktop.profile.censo.setup"),
      exact: true,
    })
    .click();
  // Setting up AEAT access is the window's own editor, for this profile.
  const editor = aeatEditor(page);
  await expect(editor).toContainText(
    label("auth.sync.requirement.nie_support_required"),
  );
  await editor.getByLabel("Support number", { exact: true }).fill("ABC123456");
  await save(editor).click();
  await expect(editor).toHaveCount(0);
  // The band asks again and finds the prerequisites met.
  await expect(region).not.toContainText(
    label("auth.sync.requirement.nie_support_required"),
  );
  await expect(
    region.getByRole("button", {
      name: label("desktop.aeat_sync.get_area", {
        area: label("desktop.aeat_sync.area.census.name"),
      }),
      exact: true,
    }),
  ).toBeEnabled();
});

test("authentication facts are edited in the page and a masked one is write-only", async ({
  page,
}) => {
  const profile = await open(page);
  const support = row(profile, "auth.numero_soporte");
  await support.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", {
    name: "Support number",
    exact: true,
  });
  const input = dialog.getByLabel("Support number", { exact: true });
  await expect(input).toHaveValue("");
  // Nothing is typed, so there is nothing to save.
  await expect(save(dialog)).toBeDisabled();
  await input.fill("ABC123456");
  await save(dialog).click();
  await expect(dialog).toHaveCount(0);
  await expect(support).toContainText("••••");
  await expect(profile).not.toContainText("ABC123456");
  // Opened again it is empty and says a value is saved; empty keeps it.
  await support.focus();
  await page.keyboard.press("Enter");
  await expect(input).toHaveValue("");
  await expect(dialog).toContainText(label("desktop.profile.aeat.saved_value"));
  await expect(save(dialog)).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(support).toContainText("••••");
  // The ordinary Clear action removes it, as it does any optional detail.
  await support.click({ button: "right" });
  await page
    .getByRole("menuitem", {
      name: label("desktop.profile.action.clear", {
        field: "Support number",
      }),
      exact: true,
    })
    .click();
  await expect(support).not.toContainText("••••");
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(2);
});

test("the method and its route are edited in the window, with the facts each asks for", async ({
  page,
}) => {
  const profile = await open(page);
  await profileAction(page, "desktop.profile.action.aeat_access");
  const editor = aeatEditor(page);
  await expect(editor).toContainText(
    label("auth.sync.requirement.auth_method_required"),
  );
  await expect(save(editor)).toBeDisabled();
  const method = editor.getByLabel("Authentication method", { exact: true });
  // The profile has no NIF/NIE yet, so Cl@ve asks for it once, as the
  // profile's own tax identifier.
  const dni = editor.getByLabel(TAX_ID_LABEL, { exact: true });
  await expect(
    editor.getByLabel("DNI or NIE for Cl@ve", { exact: true }),
  ).toHaveCount(0);
  const supportNumber = editor.getByLabel("Support number", { exact: true });
  const validity = editor.getByLabel("Validity date", { exact: true });
  const route = editor.getByLabel("Cl@ve Móvil route", { exact: true });
  const passphrase = editor.getByLabel(
    label("desktop.profile.aeat.passphrase"),
    { exact: true },
  );
  await method.selectOption("clave_movil");
  await expect(route).toHaveValue("app_request");
  for (const field of [dni, supportNumber, validity])
    await expect(field).toBeVisible();
  await expect(editor).toContainText(
    label("desktop.profile.aeat.document_hint"),
  );
  await route.selectOption("qr");
  await expect(dni).toBeVisible();
  await expect(supportNumber).toHaveCount(0);
  await expect(validity).toHaveCount(0);
  await method.selectOption("certificate");
  await expect(route).toHaveCount(0);
  // Every method signs in as this taxpayer, so the missing NIF/NIE stays asked.
  await expect(dni).toBeVisible();
  await expect(passphrase).toBeVisible();
  await method.selectOption("clave_movil");
  await route.selectOption("app_request");
  await dni.fill("12345678Z");
  await validity.fill("2030-01-31");
  await save(editor).click();
  // Saved whole, the editor closes and the page says so.
  await expect(editor).toHaveCount(0);
  await expect(
    page.getByText(label("desktop.profile.aeat.saved_notice")),
  ).toBeVisible();
  // The facts, then the method: each under the revision the one before left.
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(3);
  await expect(row(profile, "auth.provider")).toContainText("Cl@ve Móvil");
  await expect(row(profile, "auth.clave_movil_route")).toContainText(
    "Request in app",
  );
  await expect(row(profile, "auth.fecha_validez")).toContainText("••••");
  await expect(profile).not.toContainText("2030-01-31");
  // The one NIF/NIE typed is the profile's identification fact.
  await expect(row(profile, "identity.tax_id")).toContainText("12345678Z");
  // The profile states no second Cl@ve identity to fall out of step with it.
  await expect(row(profile, "auth.dni_nie")).toHaveCount(0);
});

test("a NIF/NIE added to the profile is not asked for again when Cl@ve is set up", async ({
  page,
}) => {
  const profile = await open(page);
  const region = band(page);
  // The NIF/NIE recorded on the profile itself, as any detail is.
  await row(profile, "identity.tax_id").focus();
  await page.keyboard.press("Enter");
  const identity = page.getByRole("dialog", {
    name: TAX_ID_LABEL,
    exact: true,
  });
  await identity.getByRole("textbox").fill("X0001500M");
  await save(identity).click();
  await expect(identity).toHaveCount(0);
  await profileAction(page, "desktop.profile.action.aeat_access");
  const editor = aeatEditor(page);
  const method = editor.getByLabel("Authentication method", { exact: true });
  for (const choice of ["clave_movil", "clave_permanente"]) {
    await method.selectOption(choice);
    await expect(editor.getByLabel(TAX_ID_LABEL, { exact: true })).toHaveCount(
      0,
    );
    await expect(
      editor.getByLabel("DNI or NIE for Cl@ve", { exact: true }),
    ).toHaveCount(0);
  }
  await method.selectOption("clave_movil");
  await editor
    .getByLabel("Cl@ve Móvil route", { exact: true })
    .selectOption("qr");
  await save(editor).click();
  await expect(editor).toHaveCount(0);
  // The identity, then only the method: nothing was asked for twice.
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(2);
  await expect(region).toContainText(label("desktop.profile.censo.ready"));
  await expect(region).not.toContainText(
    label("auth.sync.requirement.clave_identity_required"),
  );
  await expect(row(profile, "auth.dni_nie")).toHaveCount(0);
});

test("a certificate is chosen in the native dialog and its passphrase is kept out of the page", async ({
  page,
}) => {
  const profile = await open(page);
  await row(profile, "auth.provider").focus();
  await page.keyboard.press("F2");
  const editor = aeatEditor(page);
  await editor
    .getByLabel("Authentication method", { exact: true })
    .selectOption("certificate");
  await expect(editor).toContainText(
    label("desktop.profile.aeat.certificate_none"),
  );
  const choose = editor.getByRole("button", {
    name: label("desktop.profile.aeat.certificate_choose"),
  });
  // A file that is not a certificate is refused by the dialog's host.
  await page.evaluate(() => window.__scenarioProfile!.failPick());
  await choose.click();
  await expect(editor.getByRole("alert")).toContainText(
    label("auth.sync.requirement.certificate_file_required"),
  );
  await expect(editor).toContainText(
    label("desktop.profile.aeat.certificate_none"),
  );
  await choose.click();
  await expect(editor.getByRole("alert")).toHaveCount(0);
  // Only the file's name comes back to the window.
  await expect(editor).toContainText("firma-ana-soler.p12");
  const secret = editor.getByLabel(label("desktop.profile.aeat.passphrase"), {
    exact: true,
  });
  await expect(secret).toHaveAttribute("type", "password");
  await expect(secret).toHaveAttribute("autocomplete", "new-password");
  await secret.fill("correct horse battery");
  await save(editor).click();
  await expect(editor).toHaveCount(0);
  expect(
    await page.evaluate(() => ({
      saved: window.__scenarioProfile!.credentials(),
      file: window.__scenarioProfile!.certificate(),
    })),
  ).toEqual({ saved: ["certificate"], file: "firma-ana-soler.p12" });
  expect(
    await page.evaluate(() => document.documentElement.outerHTML),
  ).not.toContain("correct horse battery");
  // Opened again, the file is saved, the requirements are met and no
  // passphrase is kept for the next time.
  await row(profile, "auth.provider").focus();
  await page.keyboard.press("Enter");
  await expect(secret).toHaveValue("");
  await expect(editor).toContainText(
    label("desktop.profile.aeat.certificate_saved"),
  );
  await expect(editor).not.toContainText(
    label("auth.sync.requirement.certificate_file_required"),
  );
  await expect(editor).not.toContainText(
    label("auth.sync.requirement.certificate_passphrase_required"),
  );
});

test("a credential that did not reach the runtime or was left unconfirmed is reported and never retried", async ({
  page,
}) => {
  const profile = await open(page);
  await row(profile, "auth.provider").focus();
  await page.keyboard.press("Enter");
  const editor = aeatEditor(page);
  await editor
    .getByLabel("Authentication method", { exact: true })
    .selectOption("clave_permanente");
  await editor.getByLabel(TAX_ID_LABEL, { exact: true }).fill("12345678Z");
  const item = label("desktop.profile.aeat.password", {
    method: "Cl@ve Permanente",
  });
  const secret = editor.getByLabel(item, { exact: true });
  const attempts = () =>
    page.evaluate(() => window.__scenarioProfile!.credentialAttempts());
  const writes = () => page.evaluate(() => window.__scenarioProfile!.writes());
  const credentials = () =>
    page.evaluate(() => window.__scenarioProfile!.credentials());
  // Each way a save can end without being confirmed saved, as the host says it.
  const endings = [
    ["refused", "credential_failed"],
    ["unknown", "credential_unknown"],
    ["saved_unread", "credential_unknown"],
    ["unavailable", "credential_unavailable"],
  ] as const;
  let sent = 0;
  for (const [outcome, key] of endings) {
    await page.evaluate(
      (ending) => window.__scenarioProfile!.failCredential(ending),
      outcome,
    );
    await secret.fill(`try ${sent}`);
    await save(editor).click();
    await expect(editor.getByRole("alert")).toContainText(
      label(`desktop.profile.aeat.${key}`, { item }),
    );
    sent++;
    await expect(secret).toHaveValue("");
    // Nothing is typed, so nothing can be sent again by itself.
    await expect(save(editor)).toBeDisabled();
    expect(await attempts()).toBe(sent);
    expect(await credentials()).toEqual([]);
    // The fact and the method were saved before the secret was sent, once.
    expect(await writes()).toBe(2);
  }
  await expect(editor).toContainText(
    label("auth.sync.requirement.clave_password_required"),
  );
  // The person's own next attempt is the only retry.
  await secret.fill("last try");
  await save(editor).click();
  await expect(editor).toHaveCount(0);
  expect(await attempts()).toBe(sent + 1);
  expect(await credentials()).toEqual(["clave_permanente"]);
  // No profile edit was repeated for it.
  expect(await writes()).toBe(2);
});

test("the AEAT editor does not save over a profile that changed elsewhere", async ({
  page,
}) => {
  const profile = await open(page);
  await row(profile, "auth.provider").focus();
  await page.keyboard.press("Enter");
  const editor = aeatEditor(page);
  await editor
    .getByLabel("Authentication method", { exact: true })
    .selectOption("clave_permanente");
  const taxId = editor.getByLabel(TAX_ID_LABEL, { exact: true });
  await taxId.fill("12345678Z");
  await page.evaluate(() => window.__scenarioProfile!.update("Elsewhere"));
  await expect(editor).toContainText(label("desktop.profile.conflict"));
  await expect(save(editor)).toBeDisabled();
  // The profile read again does not take the NIF/NIE field or its text away.
  await expect(taxId).toHaveValue("12345678Z");
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(0);
});

test("a saved access setup closes the dialog and the band reads what it saved", async ({
  page,
}) => {
  await open(page, "censo-nie");
  const region = band(page);
  await region
    .getByRole("button", {
      name: label("desktop.profile.censo.setup"),
      exact: true,
    })
    .click();
  const editor = aeatEditor(page);
  await editor.getByLabel("Support number", { exact: true }).fill("ABC123456");
  await save(editor).click();
  await expect(editor).toHaveCount(0);
  await expect(region).not.toContainText(
    label("auth.sync.requirement.nie_support_required"),
  );
  await expect(
    region.getByRole("button", {
      name: label("desktop.aeat_sync.get_area", {
        area: label("desktop.aeat_sync.area.census.name"),
      }),
      exact: true,
    }),
  ).toBeEnabled();
});

test("a refused access save is told in the dialog, which stays open", async ({
  page,
}) => {
  await open(page, "censo-nie");
  await band(page)
    .getByRole("button", {
      name: label("desktop.profile.censo.setup"),
      exact: true,
    })
    .click();
  const editor = aeatEditor(page);
  await page.evaluate(() => window.__scenarioProfile!.refuse());
  await editor.getByLabel("Support number", { exact: true }).fill("ABC123456");
  await save(editor).click();
  await expect(editor.getByRole("alert").first()).toBeVisible();
  await expect(editor).toHaveCount(1);
});

test("a requirements check that fails is told with its reason, not hidden", async ({
  page,
}) => {
  await open(page, "censo-nie");
  await page.evaluate(() =>
    window.__scenarioCenso!.failReadiness("not_signed_in"),
  );
  await profileAction(page, "desktop.profile.action.aeat_access");
  const editor = aeatEditor(page);
  await expect(editor).toContainText(
    `${label("desktop.profile.censo.unavailable")} (not_signed_in)`,
  );
});

test("the Censo band offers one configurator that asks for everything missing", async ({
  page,
}) => {
  const profile = await open(page);
  const region = band(page);
  // One way in: the configurator, not a separate NIF/NIE button beside it.
  await expect(region.getByRole("button")).toHaveCount(1);
  await region
    .getByRole("button", {
      name: label("desktop.profile.censo.setup"),
      exact: true,
    })
    .click();
  const editor = aeatEditor(page);
  const taxId = editor.getByLabel(TAX_ID_LABEL, { exact: true });
  const method = editor.getByLabel("Authentication method", { exact: true });
  // The missing NIF/NIE is asked for whatever the method.
  await expect(taxId).toBeVisible();
  await method.selectOption("certificate");
  await expect(taxId).toBeVisible();
  await method.selectOption("clave_movil");
  await editor
    .getByLabel("Cl@ve Móvil route", { exact: true })
    .selectOption("qr");
  await taxId.fill("X0001500M");
  await save(editor).click();
  await expect(editor).toHaveCount(0);
  await expect(row(profile, "identity.tax_id")).toContainText("X0001500M");
  await expect(region).not.toContainText(
    label("auth.sync.requirement.profile_tax_id_required"),
  );
  await expect(region).not.toContainText(
    label("auth.sync.requirement.auth_method_required"),
  );
});
test("the access dialog has one way to cancel and drops the method requirement once one is chosen", async ({
  page,
}) => {
  await open(page);
  await profileAction(page, "desktop.profile.action.aeat_access");
  const editor = aeatEditor(page);
  await expect(
    editor.getByRole("button", {
      name: label("desktop.profile.cancel"),
      exact: true,
    }),
  ).toHaveCount(1);
  await expect(editor).toContainText(
    label("auth.sync.requirement.auth_method_required"),
  );
  await editor
    .getByLabel("Authentication method", { exact: true })
    .selectOption("clave_movil");
  await expect(editor).not.toContainText(
    label("auth.sync.requirement.auth_method_required"),
  );
});

/** The format the product says a NIE support number takes, in English. */
const SUPPORT_FORMAT =
  "Use C for an EU citizen registration certificate. Use E for a foreigner identity card (TIE) or residence permit. Enter the letter and digits. If there are fewer than eight digits, Cadrumo adds zeros immediately after the letter.";

test("the NIE support number shows document and padding guidance before entry", async ({
  page,
}) => {
  await open(page, "censo-nie");
  await band(page)
    .getByRole("button", {
      name: label("desktop.profile.censo.setup"),
      exact: true,
    })
    .click();
  const editor = aeatEditor(page);
  const support = editor.getByLabel("Support number", { exact: true });
  // The format is the input's own description, not a note somewhere in the dialog.
  await expect(support).toHaveAccessibleDescription(SUPPORT_FORMAT);
  await support.fill("E235566");
  await save(editor).click();
  await expect(editor).toHaveCount(0);
  await expect(band(page)).not.toContainText(
    label("auth.sync.requirement.nie_support_required"),
  );
});

test("the support number's own detail says the format it takes", async ({
  page,
}) => {
  const profile = await open(page);
  const support = row(profile, "auth.numero_soporte");
  await support.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", {
    name: "Support number",
    exact: true,
  });
  await expect(dialog.getByText(SUPPORT_FORMAT)).toBeVisible();
  await expect(
    dialog.getByLabel("Support number", { exact: true }),
  ).toHaveAccessibleDescription(SUPPORT_FORMAT);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
});

test("a refused support number is told in the application's words, not a generic failure", async ({
  page,
}) => {
  const served = `Support number was not saved. ${SUPPORT_FORMAT}`;
  await open(page, "censo-nie");
  await band(page)
    .getByRole("button", {
      name: label("desktop.profile.censo.setup"),
      exact: true,
    })
    .click();
  const editor = aeatEditor(page);
  await page.evaluate(
    (words) => window.__scenarioProfile!.refuse(words),
    served,
  );
  await editor.getByLabel("Support number", { exact: true }).fill("235566");
  await save(editor).click();
  const alerts = editor.getByRole("alert");
  await expect(alerts).toHaveCount(1);
  await expect(alerts).toHaveText(served);
  await expect(editor).toHaveCount(1);
});
