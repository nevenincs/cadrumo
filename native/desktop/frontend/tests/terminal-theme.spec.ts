import { openPanelTab } from "./support/panel";
import { expect, test, type Page } from "@playwright/test";
import { label } from "./support/strings";

// Indexed ANSI colors, which the pane's palette (not the sample) resolves.
const sample = "\x1b[2J\x1b[HExisting shell output\r\n\x1b[34mBlue text\x1b[0m";

type Kind = "console" | "python";
type Probe = {
  opens: string[];
  writes: number;
  write(kind: Kind, text: string): void;
};

async function openHost(page: Page) {
  await page.addInitScript(() => {
    const streams = new Map<string, (text: string) => void>();
    const state = {
      opens: [] as string[],
      writes: 0,
      write(kind: string, text: string) {
        streams.get(kind)?.(text);
      },
    };
    let id = 0;
    localStorage.setItem(
      "cadrumo-shell-layout",
      JSON.stringify({
        layout: { tab: "console", page: "docs" },
        prefs: { appearance: "dark", terminals: "match" },
      }),
    );
    Object.assign(window, {
      isTauri: true,
      __themeTest: state,
      __CADRUMO_SHELL__: { token: "a".repeat(64) },
      __TAURI_INTERNALS__: {
        transformCallback: () => ++id,
        unregisterCallback: () => {},
        async invoke(command: string, args: Record<string, unknown>) {
          switch (command) {
            case "manager_status":
              return { state: "ready", failure: null };
            case "manager_subscribe":
              (
                args.updates as { onmessage: (signal: unknown) => void }
              ).onmessage({
                kind: "manager-state",
                revision: 1,
                status: { state: "ready", failure: null },
              });
              return ++id;
            case "manager_unsubscribe":
              return null;
            case "desktop_environment":
              return {
                outputLanguage: "en",
                logLevel: "INFO",
                docs: {
                  state: "bundled",
                  origin: "http://docs.cadrumo.test",
                  languages: [
                    {
                      code: "en",
                      entry: "http://docs.cadrumo.test/index.html",
                    },
                  ],
                },
              };
            case "sign_in_status":
              return {
                supported: true,
                state: "present",
                active_profile: "Fixture",
                runtimeAvailable: true,
                refusal: null,
              };
            case "profile_list":
              return {
                profiles: [{ name: "Fixture", active: true }],
                complete: true,
              };
            case "terminal_open": {
              const kind = String(args.kind);
              state.opens.push(kind);
              const frames = args.frames as {
                onmessage(data: ArrayBuffer): void;
              };
              streams.set(kind, (text) =>
                frames.onmessage(
                  Uint8Array.from([0, ...new TextEncoder().encode(text)])
                    .buffer,
                ),
              );
              return { session: ++id };
            }
            case "terminal_write":
              ++state.writes;
              return {};
            case "logs_subscribe":
              return {
                subscription: 1,
                states: {
                  python: { kind: "missing", detail: "" },
                },
              };
            default:
              return {};
          }
        },
      },
    });
  });
  await page.route("http://docs.cadrumo.test/**", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: "<!doctype html><title>Fixture</title>",
    }),
  );
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await openPanelTab(page, "console");
  await expect(page.locator('[data-terminal="console"] .xterm')).toBeVisible();
  await write(page, "console", sample);
}

async function write(page: Page, kind: Kind, text: string) {
  await page.evaluate(
    ({ kind, text }) => {
      (window as unknown as { __themeTest: Probe }).__themeTest.write(
        kind,
        text,
      );
    },
    { kind, text },
  );
}

async function choose(page: Page, key: string, value: string) {
  await page
    .getByRole("button", { name: label("desktop.rail.settings"), exact: true })
    .click();
  if (key !== "desktop.settings.theme")
    await page
      .locator(".settings nav")
      .getByRole("button", {
        name: label("desktop.settings.section_terminals"),
        exact: true,
      })
      .click();
  await page
    .getByRole("radiogroup", { name: label(key) })
    .getByRole("radio", { name: label(value), exact: true })
    .click();
  await page.keyboard.press("Escape");
}

async function colors(page: Page, kind: Kind): Promise<Record<string, number>> {
  const screenshot = await page
    .locator(`[data-terminal="${kind}"] .xterm-screen`)
    .screenshot();
  await test
    .info()
    .attach(`${kind}-palette`, { body: screenshot, contentType: "image/png" });
  return page.evaluate(
    async (bytes) => {
      const image = await createImageBitmap(
        new Blob([Uint8Array.from(bytes)], { type: "image/png" }),
      );
      const canvas = new OffscreenCanvas(image.width, image.height);
      const context = canvas.getContext("2d")!;
      context.drawImage(image, 0, 0);
      const { data } = context.getImageData(0, 0, image.width, image.height);
      image.close();
      const counts: Record<string, number> = {};
      for (let at = 0; at < data.length; at += 4) {
        const key = [data[at], data[at + 1], data[at + 2]]
          .map((part) => part!.toString(16).padStart(2, "0"))
          .join("");
        counts[key] = (counts[key] ?? 0) + 1;
      }
      return counts;
    },
    [...screenshot],
  );
}

test("live appearance recolors existing shell content without restarting", async ({
  page,
}) => {
  await openHost(page);
  let pixels = await colors(page, "console");
  expect(pixels["1c1a17"]).toBeGreaterThan(1000);
  await choose(page, "desktop.settings.theme", "desktop.settings.light");
  pixels = await colors(page, "console");
  expect(pixels["faf8f4"]).toBeGreaterThan(1000);
  // What is left of the dark background is no more than the cursor's cell,
  // which is drawn in the text color.
  expect(pixels["1c1a17"] ?? 0).toBeLessThan(200);
  await choose(page, "desktop.settings.theme", "desktop.settings.dark");
  expect((await colors(page, "console"))["1c1a17"]).toBeGreaterThan(1000);
  const state = await page.evaluate(() => {
    const { opens, writes } = (window as unknown as { __themeTest: Probe })
      .__themeTest;
    return { opens, writes };
  });
  expect(state.opens).toEqual(["console"]);
  expect(state.writes).toBe(0);
});

test("hidden Python pane adopts the latest palette and explicit dark override remains effective", async ({
  page,
}) => {
  await openHost(page);
  await page
    .getByRole("tab", { name: label("desktop.rail.python"), exact: true })
    .click();
  await expect(page.locator('[data-terminal="python"] .xterm')).toBeVisible();
  await write(page, "python", ">>> retained Python session");
  await page
    .getByRole("tab", { name: label("desktop.rail.console"), exact: true })
    .click();
  await choose(page, "desktop.settings.theme", "desktop.settings.light");
  await page
    .getByRole("tab", { name: label("desktop.rail.python"), exact: true })
    .click();
  expect((await colors(page, "python"))["faf8f4"]).toBeGreaterThan(1000);
  await choose(
    page,
    "desktop.settings.terminals",
    "desktop.settings.always_dark",
  );
  expect((await colors(page, "python"))["1c1a17"]).toBeGreaterThan(1000);
  expect(
    await page.evaluate(
      () =>
        (window as unknown as { __themeTest: Probe }).__themeTest.opens.length,
    ),
  ).toBe(2);
});

test("automatic appearance updates terminals with the DOM renderer too", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const original = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (
      this: HTMLCanvasElement,
      ...args
    ) {
      if (args[0] === "webgl2") return null;
      return original.apply(this, args);
    } as typeof original;
  });
  await page.emulateMedia({ colorScheme: "light" });
  await openHost(page);
  await choose(
    page,
    "desktop.settings.theme",
    "desktop.settings.follow_system",
  );
  expect((await colors(page, "console"))["faf8f4"]).toBeGreaterThan(1000);
  await page.emulateMedia({ colorScheme: "dark" });
  await expect
    .poll(async () => (await colors(page, "console"))["1c1a17"] ?? 0)
    .toBeGreaterThan(1000);
});
