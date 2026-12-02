import { openPanelTab } from "../support/panel";
import { expect, test, type Page } from "@playwright/test";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import { fixtureMonth, fixtureYear } from "../../src/dev/fixtureDates";
import { BUSY_DAY } from "../support/scenarioCalendar";

// The shell on a small touch screen: a phone-sized viewport with a coarse
// pointer and no hover. Controls grow to finger size through the density
// tokens, nothing overflows sideways, and everything that a mouse reaches
// a tap or a touch drag reaches too.
test.use({
  viewport: { width: 390, height: 844 },
  hasTouch: true,
  isMobile: true,
});

// The smallest side a control may have under a finger.
const FINGER = 44;

const open = async (target: Page, scenario = "signed-in") => {
  await target.goto(`/scenarios.html?scenario=${scenario}&latency=0&bar=off`);
  // Panel interaction tests open it explicitly after each fresh launch.
  await target.keyboard.press("Control+Backquote");
};

const overflowing = (target: Page) =>
  target.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  );

test.beforeEach(async ({ page: target }) => {
  await target.addInitScript(() => {
    if (sessionStorage.getItem("layout-cleared")) return;
    localStorage.clear();
    sessionStorage.setItem("layout-cleared", "1");
  });
});

test("the pointer is coarse and every control is finger sized", async ({
  page: target,
}) => {
  await open(target);
  expect(
    await target.evaluate(() => matchMedia("(pointer: coarse)").matches),
  ).toBe(true);
  await openPanelTab(target, "logs", { touch: true });
  const controls = target.locator(
    ".rail button, .pane-head button, .tabstrip button, .logview button, .logview input, .logview select",
  );
  const count = await controls.count();
  expect(count).toBeGreaterThan(12);
  for (let index = 0; index < count; index++) {
    const control = controls.nth(index);
    if (!(await control.isVisible())) continue;
    const box = await control.boundingBox();
    const name =
      (await control.getAttribute("aria-label")) ??
      (await control.textContent()) ??
      "control";
    expect(box?.height, name).toBeGreaterThanOrEqual(FINGER);
    // A tab is as wide as its name; everything else is at least a finger
    // wide as well.
    if ((await control.getAttribute("role")) !== "tab")
      expect(box?.width, name).toBeGreaterThanOrEqual(FINGER);
  }
});

// In the source language and in the one with the longest words.
for (const language of ["en", "hu"])
  test(`the log keeps room for its records on a small screen (${language})`, async ({
    page: target,
  }) => {
    await target.goto(
      `/scenarios.html?scenario=signed-in&latency=0&bar=off&lang=${language}`,
    );
    await openPanelTab(target, "logs", { touch: true, locale: language });
    const list = target.locator(".logview-list");
    // The newest record: the log follows its end.
    await expect(list.locator(".record").last()).toBeVisible();
    const sizes = await target.evaluate(() => {
      const panel = document.querySelector("section.panel");
      const rows = document.querySelector(".logview-list");
      return {
        panel: panel?.getBoundingClientRect().height ?? 0,
        list: rows?.getBoundingClientRect().height ?? 0,
        bottom: rows?.getBoundingClientRect().bottom ?? 0,
        scrolledBy: document.documentElement.scrollTop,
        tall: document.documentElement.scrollHeight > window.innerHeight,
      };
    });
    // The bars never take more than they leave: a few records stay in view,
    // inside the window, and the window itself does not scroll.
    expect(sizes.list, language).toBeGreaterThanOrEqual(60);
    expect(sizes.bottom, language).toBeLessThanOrEqual(844);
    expect(sizes.tall, language).toBe(false);
    expect(sizes.scrolledBy, language).toBe(0);
  });

// In the source language and in the one with the longest words.
for (const language of ["en", "hu"])
  test(`the filing calendar fits a small screen under a finger (${language})`, async ({
    page: target,
  }) => {
    await target.goto(
      `/scenarios.html?scenario=signed-in&latency=0&bar=off&lang=${language}`,
    );
    // By its own name in the language shown.
    await target
      .getByRole("button", {
        name: label("desktop.calendar.title", {}, language),
        exact: true,
      })
      .tap();
    const page = target.locator(".calendar-page");
    // Each face in turn: the months, where every window is a control, a
    // window of one day among them; then the list.
    const fits = async (face: string) => {
      expect(await overflowing(target), face).toBe(false);
      expect(
        await page.evaluate(
          (element) => element.scrollWidth > element.clientWidth,
        ),
        face,
      ).toBe(false);
      const controls = [
        ...(await page.getByRole("button").all()),
        ...(await page.getByRole("radio").all()),
      ];
      expect(controls.length, face).toBeGreaterThan(2);
      for (const control of controls) {
        const box = await control.boundingBox();
        const name = `${language} ${face}: ${await control.getAttribute("aria-label")}`;
        expect(box?.height, name).toBeGreaterThanOrEqual(FINGER);
        expect(box?.width, name).toBeGreaterThanOrEqual(FINGER);
      }
    };
    await expect(page.locator(".calendar-months")).toBeVisible();
    await expect(
      page.locator(`.calendar-bar[data-entry="349:${fixtureYear}-3T"]`),
    ).toHaveCount(1);
    await fits("months");
    // The choice of face stays in reach wherever the page is scrolled to.
    const list = page.getByRole("radio", {
      name: label("desktop.calendar.view_list", {}, language),
    });
    await expect(list).toBeInViewport();
    // And the way back to today, whose name is two letters in Hungarian.
    await expect(page.locator(".calendar-to-today")).toBeInViewport();
    await list.tap();
    await expect(page.locator(".calendar-list li[data-entry]")).toHaveCount(9);
    await fits("list");
    // Every row keeps its text inside the page.
    const edge = (await page.boundingBox())!;
    for (const row of await page.getByRole("listitem").all()) {
      const box = await row.boundingBox();
      if (!box) continue;
      expect(box.x + box.width, language).toBeLessThanOrEqual(
        edge.x + edge.width + 1,
      );
    }
    // How far off each open obligation is stays on screen at this width:
    // seven of the fixture's nine are not filed.
    await expect(page.locator(".calendar-distance:visible")).toHaveCount(7);
    // A finger scrolls the page: a real drag, sent as touch input.
    const box = (await page.boundingBox())!;
    const client = await target.context().newCDPSession(target);
    const x = box.x + box.width / 2;
    // From well inside the page: a touch that lands on nothing of its own
    // within a fingertip of the line between the panes is given to that
    // line by the browser, and moves it.
    const from = box.y + box.height - 80;
    const before = await page.evaluate((element) => element.scrollTop);
    const touch = (type: "touchStart" | "touchMove" | "touchEnd", y: number) =>
      client.send("Input.dispatchTouchEvent", {
        type,
        touchPoints: type === "touchEnd" ? [] : [{ x, y }],
      });
    await touch("touchStart", from);
    for (let step = 1; step <= 10; step++)
      await touch("touchMove", from - step * 12);
    await touch("touchEnd", from - 120);
    await expect
      .poll(() => page.evaluate((element) => element.scrollTop), {
        message: language,
      })
      .toBeGreaterThan(before + 60);
  });

test("a crowded month's controls fit a finger, and its count opens it", async ({
  page: target,
}) => {
  await target.clock.setFixedTime(BUSY_DAY);
  await target.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&calendar=busy",
  );
  await target
    .getByRole("button", { name: label("desktop.calendar.title"), exact: true })
    .tap();
  const page = target.locator(".calendar-page");
  const january = page.locator(
    `.calendar-month[data-month="${fixtureMonth(1, 1)}"]`,
  );
  const whole = january.locator(".calendar-whole");
  await expect(whole).toBeVisible();
  for (const control of [
    whole,
    january.locator(".calendar-more").first(),
    january.locator(".calendar-bar").first(),
  ]) {
    const box = (await control.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(FINGER);
    expect(box.width).toBeGreaterThanOrEqual(FINGER);
  }
  expect(await overflowing(target)).toBe(false);
  await january.locator(".calendar-more").first().tap();
  await expect(whole).toHaveAttribute("aria-expanded", "true");
  await expect(january.locator(".calendar-more")).toHaveCount(0);
  expect(await overflowing(target)).toBe(false);
});

test("a tap on messages says why there is no count", async ({
  page: target,
}) => {
  // Never synced: under a finger there is no tooltip to say so.
  await open(target, "empty");
  await target
    .locator(`.rail button[aria-label^="${label("desktop.rail.messages")}"]`)
    .tap();
  await expect(target.locator("[data-slot=toast]")).toContainText(
    label("desktop.messages.never"),
  );
});

/** The active tab of `pane`'s header shows `whole`, neither cut by its own
 * ellipsis nor scrolled past the edge of the tab row. */
async function expectWholeTitle(target: Page, pane: string, whole: string) {
  const title = target.locator(
    `[data-dock-header="${pane}"] [aria-selected="true"] [data-dock-title]`,
  );
  await expect(title).toHaveText(whole);
  await expect
    .poll(() =>
      title.evaluate((element) => {
        const row = element
          .closest("[data-dock-tabs]")!
          .getBoundingClientRect();
        const box = element.getBoundingClientRect();
        return (
          element.scrollWidth <= element.clientWidth &&
          box.left >= row.left - 1 &&
          box.right <= row.right + 1
        );
      }),
    )
    .toBe(true);
}

const destination = (target: Page, key: string) =>
  target.getByRole("button", { name: label(key, {}, "es"), exact: true }).tap();

// Spanish has the longest name for the calendar.
test("a narrow header keeps its controls inside it and its whole title in the tab", async ({
  page: target,
}) => {
  await seedLayout(target);
  await target.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&lang=es",
  );
  await target
    .getByRole("button", {
      name: label("desktop.calendar.title", {}, "es"),
      exact: true,
    })
    .tap();
  await expect(target.locator(".calendar-page")).toBeVisible();
  const whole = label("desktop.calendar.title", {}, "es");
  const tab = target.getByRole("tab", { name: whole, exact: true });
  await expect(tab).toHaveAttribute("id", "tab-docs");
  await expect(tab).toHaveAttribute("title", new RegExp(`^${whole}`));
  // The header gives up the controls its arrangement menu repeats before it
  // cuts the title: the title shows whole, and the menu stays.
  await expectWholeTitle(target, "docs", whole);
  await expect(
    target
      .locator('[data-dock-header="docs"]')
      .getByRole("button", { name: label("desktop.dock.arrange", {}, "es") }),
  ).toBeVisible();
  const header = target.locator('[data-dock-header="docs"]');
  const edge = (await header.boundingBox())!;
  for (const button of await header.locator("button:visible").all()) {
    const box = (await button.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(edge.x - 1);
    expect(box.x + box.width).toBeLessThanOrEqual(edge.x + edge.width + 1);
  }
});

test("a header that shares its row with other tabs still shows the active title whole", async ({
  page: target,
}) => {
  // The agent shares the documentation's tab row.
  await seedLayout(target, {
    layout: {
      agentShown: true,
      docsShown: true,
      page: "docs",
      docking: {
        version: 1,
        root: { kind: "tabs", tabs: ["docs", "agent"], active: "docs" },
        floating: [],
        closed: [],
      },
    },
  });
  await target.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&lang=es",
  );
  const group = target.locator("[data-dock-header]:has(#tab-docs)");
  await expect(group.getByRole("tab")).toHaveCount(2);
  await destination(target, "desktop.calendar.title");
  const whole = label("desktop.calendar.title", {}, "es");
  await group.getByRole("tab", { name: whole, exact: true }).tap();
  const pane = await group.getAttribute("data-dock-header");
  await expectWholeTitle(target, pane!, whole);
  // The other tab gives way but stays in the row, named and not selected.
  const other = group.getByRole("tab", {
    name: label("desktop.pane.agent", {}, "es"),
    exact: true,
  });
  await expect(other).toBeVisible();
  await expect(other).toHaveAttribute("aria-selected", "false");
});

test("a header measures a new title afresh instead of keeping the last title's room", async ({
  page: target,
}) => {
  const expand = target
    .locator('[data-dock-header="docs"]')
    .getByRole("button", { name: label("desktop.dock.expand", {}, "es") });
  const visit = async (key: string) => {
    await destination(target, key);
    await expectWholeTitle(target, "docs", label(key, {}, "es"));
  };
  await seedLayout(target, {
    layout: { agentShown: true, docsShown: true, page: "docs" },
  });
  await target.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&lang=es",
  );
  // The profile's title leaves room for the header's own controls.
  await visit("desktop.profile.title");
  await expect(expand).toBeVisible();
  // The calendar's longer one does not: the header gives them up.
  await visit("desktop.calendar.title");
  await expect(expand).toBeHidden();
  // Back on the profile, the header measures that title again and has room.
  await visit("desktop.profile.title");
  await expect(expand).toBeVisible();
});

test("a header next gives up its page's actions, and takes them back when there is room", async ({
  page: target,
}) => {
  // The window's own first arrangement leaves the documentation closed, so
  // the rail's tap opens it; a stored layout that already shows it would
  // have the same tap close it again.
  await target.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&lang=es",
  );
  await target
    .getByRole("navigation", { name: label("desktop.rail.label", {}, "es") })
    .getByRole("button", {
      name: label("desktop.rail.docs", {}, "es"),
      exact: true,
    })
    .tap();
  const header = target.locator('[data-dock-header="docs"]');
  await expect(header).toBeVisible();
  const button = (key: string) =>
    header.getByRole("button", { name: label(key, {}, "es"), exact: true });
  const back = button("desktop.action.docs_back");
  const whole = label("desktop.pane.docs", {}, "es");
  await expect(back).toBeVisible();
  await expectWholeTitle(target, "docs", whole);
  // Narrow the window until the page's actions have to give way.
  let width = 390;
  while ((await back.isVisible()) && width > 240) {
    width -= 10;
    await target.setViewportSize({ width, height: 844 });
    await expectWholeTitle(target, "docs", whole);
  }
  await expect(back).toBeHidden();
  await expect(button("desktop.action.docs_forward")).toBeHidden();
  // Expand and close went first; the arrangement menu still holds them.
  await expect(button("desktop.dock.expand")).toBeHidden();
  await expect(button("desktop.dock.arrange")).toBeVisible();
  await expectWholeTitle(target, "docs", whole);
  await target.setViewportSize({ width: 390, height: 844 });
  await expect(back).toBeVisible();
  await expect(button("desktop.action.docs_forward")).toBeVisible();
  await expectWholeTitle(target, "docs", whole);
});

test("the shell stacks its panes and never scrolls sideways", async ({
  page: target,
}) => {
  // The documentation and the panel side by side.
  await seedLayout(target, {
    layout: {
      agentShown: false,
      docsShown: true,
      page: "docs",
      panelOpen: true,
      tab: "console",
      docking: {
        version: 1,
        root: {
          kind: "split",
          axis: "row",
          ratio: 0.56,
          first: { kind: "tabs", tabs: ["docs"], active: "docs" },
          second: {
            kind: "tabs",
            tabs: ["console", "python", "logs"],
            active: "console",
          },
        },
        floating: [],
        closed: [],
      },
    },
  });
  await open(target);
  // Side by side is the stored arrangement; a phone's width stacks it.
  const docs = (await target.locator('[data-dock-pane="docs"]').boundingBox())!;
  const terminal = (await target
    .locator('[data-dock-pane="console"]')
    .boundingBox())!;
  expect(docs.y + docs.height).toBeLessThanOrEqual(terminal.y + 1);
  expect(docs.width).toBeCloseTo(terminal.width, 0);
  expect(await overflowing(target)).toBe(false);
  // The panel's header keeps every control inside it.
  const header = target.locator("[data-dock-header]:has(#tab-console)");
  const panel = await header.boundingBox();
  const controls = await header.locator("button:visible").all();
  expect(controls.length).toBeGreaterThan(0);
  for (const button of controls) {
    const box = await button.boundingBox();
    expect(box && panel && box.x + box.width <= panel.x + panel.width + 1).toBe(
      true,
    );
  }
});

test("a tap reaches the rail, the tabs and the log filters", async ({
  page: target,
}) => {
  await open(target);
  await openPanelTab(target, "logs", { touch: true });
  await expect(
    target.getByRole("tab", { name: label("desktop.rail.logs") }),
  ).toHaveAttribute("aria-selected", "true");
  const follow = target.getByRole("button", {
    name: label("desktop.logs.follow"),
  });
  await expect(follow).toHaveAttribute("aria-pressed", "true");
  await follow.tap();
  await expect(follow).toHaveAttribute("aria-pressed", "false");
  expect(await overflowing(target)).toBe(false);
});

test("a finger drawn down the log leaves its end, and the controls fit in two rows", async ({
  page: target,
}) => {
  await target.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&records=2000&feed=200",
  );
  await openPanelTab(target, "logs", { touch: true });
  const list = target.locator(".logview-list");
  const follow = target.getByRole("button", {
    name: label("desktop.logs.follow"),
  });
  await expect(list.locator(".record").last()).toBeVisible();
  await expect(follow).toHaveAttribute("aria-pressed", "true");
  // Six finger-sized actions and search use at most two rows without hiding controls.
  const sizes = await target.evaluate(() => {
    const bar = document.querySelector(".logview > div");
    const rows = document.querySelector(".logview-list");
    return {
      bar: bar?.getBoundingClientRect().height ?? 0,
      list: rows?.getBoundingClientRect().height ?? 0,
    };
  });
  expect(sizes.bar).toBeLessThan(110);
  expect(sizes.list).toBeGreaterThanOrEqual(60);
  // A real drag, sent as touch input.
  const box = (await list.boundingBox())!;
  const client = await target.context().newCDPSession(target);
  const x = box.x + box.width / 2;
  const from = box.y + 20;
  const touch = (type: "touchStart" | "touchMove" | "touchEnd", y: number) =>
    client.send("Input.dispatchTouchEvent", {
      type,
      touchPoints: type === "touchEnd" ? [] : [{ x, y }],
    });
  await touch("touchStart", from);
  for (let step = 1; step <= 8; step++)
    await touch("touchMove", from + step * 10);
  await touch("touchEnd", from + 80);
  await expect(follow).toHaveAttribute("aria-pressed", "false");
  // The place holds while records arrive: the same record at the top of
  // the view, where it was, with the end moving away below.
  const place = () =>
    list.evaluate((element) => {
      const edge = element.getBoundingClientRect().top;
      const row = [...element.querySelectorAll<HTMLElement>(".record")].find(
        (candidate) => candidate.getBoundingClientRect().bottom > edge + 1,
      );
      return {
        seq: row?.dataset.seq,
        top: Math.round((row?.getBoundingClientRect().top ?? 0) - edge),
        gap: element.scrollHeight - element.scrollTop - element.clientHeight,
      };
    });
  const before = await place();
  await expect
    .poll(async () => (await place()).gap)
    .toBeGreaterThan(before.gap + 200);
  const after = await place();
  expect(after.seq).toBe(before.seq);
  expect(Math.abs(after.top - before.top)).toBeLessThanOrEqual(2);
  // The way back to the end is on screen, not off the bar's edge.
  const way = (await follow.boundingBox())!;
  expect(way.x).toBeGreaterThanOrEqual(0);
  expect(way.x + way.width).toBeLessThanOrEqual(390);
});

test("a touch drag resizes the panel", async ({ page: target }) => {
  await open(target);
  // The divider above the panel names the panes it parts, the panel's among
  // them.
  const handle = target
    .getByRole("separator")
    .and(target.locator(`[aria-label*="${label("desktop.rail.console")}"]`));
  const panel = target.locator("section.panel");
  const box = await handle.boundingBox();
  if (!box) throw new Error("The panel handle is not on screen.");
  const before = (await panel.boundingBox())!.height;
  const client = await target.context().newCDPSession(target);
  const x = box.x + box.width / 2;
  const y = box.y + box.height / 2;
  const touch = (type: "touchStart" | "touchMove" | "touchEnd", at: number) =>
    client.send("Input.dispatchTouchEvent", {
      type,
      touchPoints: type === "touchEnd" ? [] : [{ x, y: at }],
    });
  await touch("touchStart", y);
  for (let step = 1; step <= 8; step++) await touch("touchMove", y - step * 15);
  await touch("touchEnd", y - 120);
  await expect
    .poll(async () => (await panel.boundingBox())!.height)
    .toBeGreaterThan(before + 60);
});

test("the sign-in dialog fits the screen and takes a tapped password", async ({
  page: target,
}) => {
  await open(target, "signed-out");
  const dialog = target.locator(".sign-in");
  const box = await dialog.boundingBox();
  expect(box && box.x >= 0 && box.x + box.width <= 390).toBe(true);
  expect(box && box.y >= 0 && box.y + box.height <= 844).toBe(true);
  await target.locator("#profile-password").tap();
  await target.keyboard.type("anything");
  await target
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .tap();
  await expect(dialog).toHaveCount(0);
});

test("the palette and settings fit the screen", async ({ page: target }) => {
  await open(target);
  await target
    .getByRole("button", { name: label("desktop.rail.search") })
    .tap();
  const palette = await target.locator(".palette").boundingBox();
  expect(palette && palette.x >= 0 && palette.x + palette.width <= 390).toBe(
    true,
  );
  // Its input and its close control are each a fingertip, once the palette
  // has finished scaling in.
  for (const control of ["input", "button"]) {
    const part = target.locator(`.palette ${control}`).first();
    await expect
      .poll(async () => (await part.boundingBox())?.height, control)
      .toBeGreaterThanOrEqual(FINGER);
    expect((await part.boundingBox())?.width, control).toBeGreaterThanOrEqual(
      FINGER,
    );
  }
  await target.keyboard.press("Escape");
  await target
    .getByRole("button", { name: label("desktop.rail.settings"), exact: true })
    .tap();
  const settings = await target.locator(".settings").boundingBox();
  expect(
    settings && settings.x >= 0 && settings.x + settings.width <= 390,
  ).toBe(true);
  expect(
    settings && settings.y >= 0 && settings.y + settings.height <= 844,
  ).toBe(true);
});

test("the profile choice and the form that creates one fit the screen under a finger", async ({
  page: target,
}) => {
  await open(target, "signed-out");
  const dialog = target.locator(".sign-in");
  // Measured once the dialog has finished arriving: it grows as it opens.
  const settled = () =>
    dialog.evaluate((element) =>
      Promise.all(
        element.getAnimations({ subtree: true }).map((a) => a.finished),
      ).then(() => undefined),
    );
  await settled();
  const tall = async (selector: string) =>
    (await dialog.locator(selector).boundingBox())?.height ?? 0;
  expect(await tall("#profile-choice")).toBeGreaterThanOrEqual(FINGER);
  expect(await tall(".new-profile")).toBeGreaterThanOrEqual(FINGER);
  await dialog.locator("#profile-choice").selectOption({ index: 2 });
  await dialog.locator(".new-profile").tap();

  const form = dialog.locator(".create-profile");
  await expect(form).toBeVisible();
  for (const control of await form.locator("input, button").all()) {
    const box = await control.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(FINGER);
    expect(box && box.x >= 0 && box.x + box.width <= 390).toBe(true);
  }
  const box = await dialog.boundingBox();
  expect(box && box.x >= 0 && box.x + box.width <= 390).toBe(true);
  expect(box && box.y >= 0 && box.y + box.height <= 844).toBe(true);
  expect(await overflowing(target)).toBe(false);

  const fields = form.locator("input");
  await fields.nth(0).tap();
  await target.keyboard.type("Marta Ruiz Ferrer");
  await fields.nth(1).tap();
  await target.keyboard.type("correct horse");
  await fields.nth(2).tap();
  await target.keyboard.type("correct horse");
  await form.locator("button[type=submit]").tap();
  // The submitted passphrase authenticates the created profile.
  await expect(dialog).toHaveCount(0);
  await expect(
    target.locator('.titlebar [title="Marta Ruiz Ferrer"]'),
  ).toBeVisible();
  expect(await overflowing(target)).toBe(false);
});
