import { expect, test, type Page } from "@playwright/test";
import {
  FIXTURE_SETTINGS_LANES,
  FIXTURE_SIGN_IN_PROVIDERS,
} from "../../src/dev/providerSettingsFixture";
import { label } from "../support/strings";

// A dialog the person works in opens as a window of its own, owned by the
// window it was opened over: the desktop host makes it a native window, and
// with `windows=native-close` the scenario host simulates that capability
// with a browser popup. The main window takes no input meanwhile, unless the
// window is a free one such as Settings, and a transient surface stays
// inside the window it opened in.

const NATIVE = "latency=0&bar=off&windows=native-close";
const SETTINGS_OPEN = '[data-rail="settings"]';
const CORNER_CLOSE = '[data-slot="dialog-corner-close"]';

/** Where the screenshots of the windows go, when a run asks for them. */
const SHOTS = process.env.CADRUMO_TASK_WINDOW_SHOTS;

/** Runs `open` and returns the task window it opens, once the dialog has
 * moved into it. */
async function taskWindow(target: Page, open: () => Promise<void>) {
  const [view] = await Promise.all([target.waitForEvent("popup"), open()]);
  await view.waitForFunction(() => document.body.dataset.taskWindow);
  return view;
}

/** A browser popup takes the test's viewport: give it the width the host
 * opens the window at, the width its surface asks for. */
async function sized(view: Page, token: string) {
  const width = await view.evaluate((name) => {
    const value = getComputedStyle(document.documentElement).getPropertyValue(
      `--spacing-${name}`,
    );
    const root = Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    );
    return Math.round(Number.parseFloat(value) * root);
  }, token);
  await view.setViewportSize({ width, height: 760 });
}

async function shot(view: Page, name: string) {
  if (SHOTS) await view.screenshot({ path: `${SHOTS}/${name}.png` });
}

async function held(target: Page) {
  return target.evaluate(() => document.body.inert);
}

async function openFiled130(target: Page) {
  await target.goto(`/scenarios.html?scenario=ledger&modelo=receipt&${NATIVE}`);
  await target.locator("[data-rail=declarations]").click();
  await target
    .locator(".declarations-page")
    .getByRole("grid")
    .locator("[data-kind=data]")
    .filter({ hasText: "Modelo 130" })
    .first()
    .dblclick();
  await expect(
    target.locator(".declarations-workspace").getByRole("heading", {
      level: 1,
    }),
  ).toBeVisible();
}

test("a declaration's correction opens in a window of its own and the main window waits for it", async ({
  page: target,
}) => {
  await openFiled130(target);
  const view = await taskWindow(target, () =>
    target
      .locator(".declarations-workspace")
      .getByRole("button", { name: label("workspace.modelo.correction.title") })
      .first()
      .click(),
  );
  await sized(view, "palette");
  const correction = view.getByRole("dialog", {
    name: label("workspace.modelo.correction.title"),
  });
  await expect(correction).toContainText(
    label("workspace.modelo.correction.lead"),
  );
  await expect(correction.locator(CORNER_CLOSE)).toHaveCount(0);
  // The window is named as its dialog, and the main window holds none.
  await expect(view).toHaveTitle(label("workspace.modelo.correction.title"));
  await expect(target.getByRole("dialog")).toHaveCount(0);
  expect(await held(target)).toBe(true);
  await shot(view, "modelo-correction");

  // The window goes with its dialog.
  const closed = view.waitForEvent("close");
  await correction
    .getByRole("button", { name: label("workspace.modelo.editor.cancel") })
    .click();
  await closed;
  await expect.poll(() => held(target)).toBe(false);
});

test("the invoice editor opens as a window, and closing the window closes the editor", async ({
  page: target,
}) => {
  await target.goto(`/scenarios.html?scenario=ledger&${NATIVE}`);
  await target.locator("[data-rail=ledger]").click();
  await target
    .getByRole("tab", { name: label("desktop.ledger.section.invoices") })
    .click();
  await expect(
    target.locator(".ledger-invoices").getByRole("grid"),
  ).toBeVisible();
  const view = await taskWindow(target, () =>
    target.locator(".pane-docs .pane-head .ledger-add").click(),
  );
  await sized(view, "sheet");
  const editor = view.locator(".ledger-invoice-editor");
  await expect(editor).toBeVisible();
  await expect(
    editor.getByRole("button", {
      name: label("desktop.ledger.invoices.close"),
    }),
  ).toBeVisible();
  // It is the same editor: it opens on its first field, in its own window.
  await expect(editor.getByRole("radio").first()).toBeFocused();
  // Arrow keys move through the group in the window as in the main one.
  await view.keyboard.press("ArrowRight");
  await expect(editor.getByRole("radio").nth(1)).toBeFocused();
  await expect(target.locator(".ledger-invoice-editor")).toHaveCount(0);
  await shot(view, "invoice-editor");

  // The person closes the window: the editor closes with it.
  await view.close({ runBeforeUnload: false });
  await expect.poll(() => held(target)).toBe(false);
  await expect(target.locator(".ledger-invoice-editor")).toHaveCount(0);
});

test("Escape in a task window closes its dialog and the window", async ({
  page: target,
}) => {
  await target.goto(`/scenarios.html?scenario=signed-in&${NATIVE}`);
  const settings = await taskWindow(target, () =>
    target
      .getByRole("button", {
        name: label("desktop.rail.settings"),
        exact: true,
      })
      .click(),
  );
  await sized(settings, "dialog-xl");
  await expect(settings.locator("body")).toHaveAttribute(
    "data-task-window",
    "settings",
  );
  await expect(settings.locator(".settings").locator(CORNER_CLOSE)).toHaveCount(
    0,
  );
  await settings
    .locator(".settings nav")
    .getByRole("button", {
      name: label("desktop.settings.section_workspace"),
      exact: true,
    })
    .click();
  const settingsClosed = settings.waitForEvent("close");
  const view = await taskWindow(target, () =>
    settings.locator(".settings [data-about-open]").click(),
  );
  await settingsClosed;
  await sized(view, "dialog-lg");
  const about = view.getByRole("dialog", {
    name: label("desktop.about.title"),
  });
  await expect(about).toBeVisible();
  await expect(about.locator(CORNER_CLOSE)).toHaveCount(0);
  await shot(view, "about");
  const closed = view.waitForEvent("close");
  await view.keyboard.press("Escape").catch((error: unknown) => {
    // Escape can close the target before Playwright sends its key-up.
    if (!view.isClosed()) throw error;
  });
  await closed;
  await expect.poll(() => held(target)).toBe(false);
});

test("closing a blocking task window closes its named dialog and restores the opener", async ({
  page: target,
}) => {
  await target.goto(`/scenarios.html?scenario=signed-in&${NATIVE}`);
  const opener = target.locator(SETTINGS_OPEN);
  const view = await taskWindow(target, () => opener.click());
  const settings = view.getByRole("dialog", {
    name: label("desktop.settings.title"),
  });
  await expect(settings).toBeVisible();
  await expect(settings.locator(CORNER_CLOSE)).toHaveCount(0);
  await view.close();
  await expect.poll(() => held(target)).toBe(false);
  await expect(opener).toBeFocused();
  const reopened = await taskWindow(target, () => opener.click());
  await expect(
    reopened.getByRole("dialog", { name: label("desktop.settings.title") }),
  ).toBeVisible();
});

test("a refused native task window keeps the inline close and returns focus", async ({
  page: target,
}) => {
  await target.addInitScript(() => {
    window.open = () => null;
  });
  await target.goto(`/scenarios.html?scenario=signed-in&${NATIVE}`);
  const opener = target.locator(SETTINGS_OPEN);
  await opener.click();
  const settings = target.getByRole("dialog", {
    name: label("desktop.settings.title"),
  });
  const close = settings.getByRole("button", {
    name: label("desktop.settings.close"),
    exact: true,
  });
  await expect(close).toBeVisible();
  await close.click();
  await expect(settings).toHaveCount(0);
  await expect(opener).toBeFocused();
});

test("an unpublished task document closes its popup and falls back inline", async ({
  page: target,
}) => {
  await target.addInitScript(() => {
    const open = window.open.bind(window);
    window.open = (...args) => {
      const view = open(...args);
      if (!view) return null;
      return new Proxy(view, {
        get(window, property) {
          if (property === "document")
            throw new DOMException("Document unavailable", "SecurityError");
          if (property === "close") return () => window.close();
          return Reflect.get(window, property);
        },
      });
    };
  });
  await target.goto(`/scenarios.html?scenario=signed-in&${NATIVE}`);
  const opener = target.locator(SETTINGS_OPEN);
  const [view] = await Promise.all([
    target.waitForEvent("popup"),
    opener.click(),
  ]);
  const settings = target.getByRole("dialog", {
    name: label("desktop.settings.title"),
  });
  const close = settings.locator(CORNER_CLOSE);
  await expect(close).toBeVisible();
  await expect.poll(() => view.isClosed()).toBe(true);
  expect(await held(target)).toBe(false);
  await close.click();
  await expect(settings).toHaveCount(0);
  await expect(opener).toBeFocused();
});

test("losing access to a displayed task document releases its owner", async ({
  page: target,
}) => {
  await target.addInitScript(() => {
    const open = window.open.bind(window);
    window.open = (...args) => {
      const view = open(...args);
      if (!view) return null;
      return new Proxy(view, {
        get(view, property) {
          if (
            (property === "document" || property === "removeEventListener") &&
            document.body.dataset.loseTaskWindow
          )
            throw new DOMException("Document unavailable", "SecurityError");
          const value = Reflect.get(view, property, view);
          return typeof value === "function" ? value.bind(view) : value;
        },
      });
    };
  });
  await openFiled130(target);
  const opener = target
    .locator(".declarations-workspace")
    .getByRole("button", { name: label("workspace.modelo.correction.title") })
    .first();
  const view = await taskWindow(target, () => opener.click());
  const name = label("workspace.modelo.correction.title");
  await expect(view.getByRole("dialog", { name })).toBeVisible();
  expect(await held(target)).toBe(true);

  const closed = view.waitForEvent("close");
  await target.evaluate(() => (document.body.dataset.loseTaskWindow = "yes"));
  const inline = target.getByRole("dialog", { name });
  await expect(inline).toBeVisible();
  await closed;
  expect(await held(target)).toBe(false);
  await inline
    .getByRole("button", { name: label("workspace.modelo.editor.cancel") })
    .click();
  await expect(inline).toHaveCount(0);
  expect(await held(target)).toBe(false);
});

test("a refused child opens and closes inside its Settings window", async ({
  page: target,
}) => {
  await target.addInitScript(() => {
    const open = window.open.bind(window);
    window.open = (url, ...args) => {
      if (String(url).startsWith("about:blank#provider-sign-in;"))
        throw new DOMException("Popup denied", "NotAllowedError");
      return open(url, ...args);
    };
  });
  const provider = FIXTURE_SETTINGS_LANES.find(
    (lane) =>
      lane.auth_kind === "provider_sign_in_only" &&
      FIXTURE_SIGN_IN_PROVIDERS.includes(lane.provider),
  )!;
  await target.goto(`/scenarios.html?scenario=signed-in&${NATIVE}`);
  const view = await taskWindow(target, () =>
    target
      .locator(".pane-agent")
      .getByRole("button", { name: label("desktop.agent.settings") })
      .click(),
  );
  const lane = view.locator(`[data-lane="${provider.id}"]`);
  await lane.locator("[data-slot=lane-expander]").click();
  const opener = lane.getByRole("button", {
    name: label("desktop.providers.sign_in_action"),
  });
  await opener.click();
  const signIn = view.getByRole("dialog", {
    name: label("desktop.providers.sign_in_title", {
      provider: provider.display_name,
    }),
  });
  await expect(signIn).toBeVisible();
  await expect(signIn).toContainText(provider.display_name);
  await expect(target.getByRole("dialog")).toHaveCount(0);
  // Settings is a free window: the main window keeps working beside it.
  expect(await held(target)).toBe(false);
  expect(await held(view)).toBe(false);
  await signIn
    .getByRole("button", { name: label("desktop.providers.sign_in_close") })
    .click();
  await expect(signIn).toHaveCount(0);
  await expect(opener).toBeFocused();
});

test("a browser popup keeps the corner close and returns focus", async ({
  page: target,
}) => {
  await target.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&windows=native",
  );
  const opener = target.locator(SETTINGS_OPEN);
  const view = await taskWindow(target, () => opener.click());
  const close = view.getByRole("button", {
    name: label("desktop.settings.close"),
    exact: true,
  });
  const closed = view.waitForEvent("close");
  await close.click();
  await closed;
  await expect(opener).toBeFocused();
});

test("an in-window sign-in layer keeps its dismiss button when native windows are offered", async ({
  page: target,
}) => {
  await target.goto(`/scenarios.html?scenario=signed-out&${NATIVE}`);
  const signIn = target.locator(".sign-in");
  const dismiss = signIn.getByRole("button", {
    name: label("desktop.signin.dismiss"),
    exact: true,
  });
  await expect(dismiss).toBeVisible();
  await dismiss.click();
  await expect(signIn).toHaveCount(0);
});

test("a transient surface stays inside the window it opened in", async ({
  page: target,
}) => {
  await target.goto(`/scenarios.html?scenario=signed-in&${NATIVE}`);
  let opened = false;
  target.on("popup", () => {
    opened = true;
  });
  await target
    .getByRole("button", { name: label("desktop.rail.search") })
    .click();
  await expect(target.locator(".palette")).toBeVisible();
  expect(opened).toBe(false);
  expect(await held(target)).toBe(false);
});
