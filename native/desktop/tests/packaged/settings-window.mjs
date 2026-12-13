// Settings consumer acceptance in the actual packaged host. DOM observations
// establish presentation; Win32 owner/disabled/focus/geometry observations are
// required independently before this module can report native ownership.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { waitFor } from "./session.mjs";
import { PASS } from "./verdicts.mjs";

async function rootStyle(page) {
  return page.evaluate(() => {
    const root = document.documentElement;
    return {
      font: root.dataset.uiFont,
      scale: root.dataset.uiScale,
      scheme: root.dataset.scheme,
      size: getComputedStyle(root).fontSize,
      family: getComputedStyle(document.body).fontFamily,
      color: getComputedStyle(document.body).color,
    };
  });
}

async function metadata(input, hostPid, hwnd) {
  const rows = await input.request("window-metadata", {
    pids: [hostPid],
    hwnds: [hwnd],
  });
  const row = rows?.[0];
  assert(row && !row.diagnosticError, "Win32 window metadata unavailable");
  return row;
}

export async function settingsWindowChecks({
  session,
  input,
  hostPid,
  check,
  words,
  evidence,
  windowState,
}) {
  const page = session.page;
  const opener = page.locator('[data-rail="settings"]');
  const original = await rootStyle(page);
  let view = null;
  let disconnect = null;
  const openFromRail = async () => {
    await opener.focus();
    assert(
      (await input.chord(hostPid, "enter")).sent,
      "Settings activation was sent",
    );
  };
  const open = async (action = openFromRail) => {
    await disconnect?.();
    assert.equal(
      (await input.activate(hostPid)).foreground,
      hostPid,
      "Settings opens from the foreground workspace",
    );
    await action();
    ({ page: view, disconnect } = await session.waitTaskWindow("settings"));
    await view
      .locator(".settings[data-task-window]")
      .waitFor({ state: "visible" });
    return view;
  };
  const mirror = async () => {
    const expected = await rootStyle(page);
    return waitFor(
      async () => {
        const actual = await rootStyle(view);
        return JSON.stringify(actual) === JSON.stringify(expected)
          ? actual
          : null;
      },
      { what: "Settings typography and scheme mirroring" },
    );
  };
  const ownerReleased = async (owner) => {
    await waitFor(
      async () => !(await session.shell(() => document.body.inert)),
      { what: "Settings owner input release" },
    );
    await waitFor(
      async () => {
        const observed = await metadata(input, hostPid, owner);
        return !(observed.style & 0x08000000) && observed.foreground
          ? observed
          : null;
      },
      { what: "the enabled native owner regaining foreground focus" },
    );
    assert(
      await opener.evaluate(
        (node) => node === node.ownerDocument.activeElement,
      ),
      "Settings did not return focus to its rail invoker",
    );
  };
  let owner = null;
  let child = null;
  let owned = false;
  let closed = false;
  let appearance = null;
  try {
    const first = await check(
      "settings-owned-window",
      "Settings uses one named native child, holds its owner, and renders real styles at its requested geometry",
      async () => {
        await open();
        appearance = await view
          .locator(
            '[data-settings-item="theme"] [role="radio"][aria-checked="true"]',
          )
          .getAttribute("data-settings-item");
        assert(appearance, "Settings has no selected appearance choice");
        assert.equal(await page.locator(".settings").count(), 0);
        assert.equal(
          await view.locator('[data-slot="dialog-corner-close"]').count(),
          0,
        );
        assert(!(await session.shell(() => document.body.inert)));
        assert.equal(await view.title(), words["desktop.settings.title"]);
        const windows = await waitFor(
          async () => {
            const found = (await input.windows([hostPid])).filter(
              (window) =>
                window.title === words["desktop.settings.title"] &&
                window.owner,
            );
            return found.length === 1 ? found : null;
          },
          { what: "exactly one native Settings child" },
        );
        child = windows[0].hwnd;
        owner = windows[0].owner;
        const own = await metadata(input, hostPid, owner);
        assert(!(own.style & 0x08000000), "native Settings owner is disabled");
        const native = await waitFor(
          async () => {
            const state = await metadata(input, hostPid, child);
            return state.foreground ? state : null;
          },
          { what: "native Settings foreground focus" },
        );
        assert.equal(native.owner, owner);
        assert(native.style & 0x00080000, "native Settings has no system menu");
        const geometry = await view.evaluate(() => {
          const root = document.documentElement;
          const surface = document.querySelector(".settings");
          const style = getComputedStyle(root);
          return {
            innerWidth,
            innerHeight,
            ratio: devicePixelRatio,
            width: surface.getBoundingClientRect().width,
            expectedWidth:
              parseFloat(style.getPropertyValue("--spacing-dialog-xl")) *
              parseFloat(style.fontSize),
            background: getComputedStyle(surface).backgroundColor,
            sheets: document.styleSheets.length,
            focusedSearch:
              document.activeElement ===
              surface.querySelector('input[role="combobox"]'),
          };
        });
        assert(
          geometry.sheets > 0 && geometry.background !== "rgba(0, 0, 0, 0)",
          "Settings rendered without its real styles",
        );
        assert(geometry.focusedSearch, "fresh Settings did not focus search");
        assert(
          Math.abs(geometry.width - geometry.innerWidth) <= 2,
          "Settings does not fill its native client",
        );
        assert(
          Math.abs(geometry.innerWidth - geometry.expectedWidth) <= 4,
          "native Settings width differs from w-dialog-xl at the current root size",
        );
        assert(
          Math.abs(
            native.clientBounds[2] - geometry.innerWidth * geometry.ratio,
          ) <= 4,
          "native/client CSS width disagreement",
        );
        assert(
          Math.abs(
            native.clientBounds[3] - geometry.innerHeight * geometry.ratio,
          ) <= 4,
          "native/client CSS height disagreement",
        );
        const style = await mirror();
        evidence("settings-owned-window.json", {
          native,
          owner: own,
          geometry,
          style,
        });
        owned = true;
        return {
          verdict: PASS,
          detail:
            "one task-settings document and Win32-owned foreground child; owner enabled, search focused, real styles and token-sized client",
          data: { geometry, native },
        };
      },
    );
    if (first.verdict !== PASS) return;

    await check(
      "settings-live-typography",
      "Settings font, fractional size and scheme apply to its open native window",
      async () => {
        const font = view.locator('[data-settings-item="app-font"]');
        const scale = view.locator('[data-settings-item="app-text-size"]');
        await font.focus();
        await font.selectOption(original.font === "mono" ? "system" : "mono");
        assert(
          await font.evaluate(
            (node) => node === node.ownerDocument.activeElement,
          ),
        );
        await scale.focus();
        await scale.selectOption(original.scale === "112.5" ? "125" : "112.5");
        assert(
          await scale.evaluate(
            (node) => node === node.ownerDocument.activeElement,
          ),
        );
        await view.locator('[data-settings-item="theme:dark"]').click();
        const style = await mirror();
        assert.notEqual(style.font, original.font);
        assert.notEqual(style.scale, original.scale);
        assert.notEqual(style.size, original.size);
        assert.equal(style.scheme, "dark");
        return {
          verdict: PASS,
          detail:
            "real controls retained focus and the open native child mirrors the owner's changed font, root size and scheme",
          data: style,
        };
      },
    );

    const closeCheck = await check(
      "settings-native-close-reopen",
      "native Close releases focus and Show Settings reopens one styled named child",
      async () => {
        const retained = await rootStyle(page);
        assert(
          (await input.post(hostPid, "close", child)).posted,
          "WM_CLOSE was refused by the input helper",
        );
        await waitFor(() => view.isClosed(), { what: "native Settings Close" });
        await ownerReleased(owner);
        await waitFor(
          async () =>
            !(await input.windows([hostPid])).some(
              (window) => window.hwnd === child,
            ),
          { what: "native Settings child destruction" },
        );
        await waitFor(
          () => {
            const saved = JSON.parse(readFileSync(windowState, "utf8"))[
              "task-settings"
            ];
            return saved?.width > 0 && saved?.height > 0;
          },
          { what: "saved placement for the closed native Settings window" },
        );
        await open(async () => {
          await page.keyboard.press("Control+k");
          const palette = page.locator(".palette");
          await palette
            .locator('input[role="combobox"]')
            .fill(words["desktop.settings.show"]);
          await palette
            .getByRole("option", {
              name: new RegExp(
                words["desktop.settings.show"].replace(
                  /[.*+?^${}()|[\]\\]/g,
                  "\\$&",
                ),
              ),
            })
            .click();
        });
        assert.deepEqual(await mirror(), retained);
        assert.equal(await page.locator(".palette").count(), 0);
        const windows = (await input.windows([hostPid])).filter(
          (window) =>
            window.title === words["desktop.settings.title"] &&
            window.owner === owner,
        );
        assert.equal(windows.length, 1);
        child = windows[0].hwnd;
        assert(!((await metadata(input, hostPid, owner)).style & 0x08000000));
        return {
          verdict: PASS,
          detail:
            "WM_CLOSE destroyed the child, enabled/focused its native owner and restored the rail invoker; Show Settings reopened exactly one child with retained typography",
          data: { retained, hwnd: child, owner },
        };
      },
    );
    if (closeCheck.verdict !== PASS) return;
    await check(
      "settings-final-close",
      "Settings Escape also releases its native owner",
      async () => {
        // Preferences belong to this disposable harness profile; restore them so
        // subsequent unchanged packaged checks retain their original conditions.
        await view
          .locator('[data-settings-item="app-font"]')
          .selectOption(original.font);
        await view
          .locator('[data-settings-item="app-text-size"]')
          .selectOption(original.scale);
        await view.locator(`[data-settings-item="${appearance}"]`).click();
        await mirror();
        assert(
          (await input.chord(hostPid, "escape")).sent,
          "native Escape was sent to Settings",
        );
        await waitFor(
          async () => {
            if (!view.isClosed()) return false;
            const [observed] = await input.request(
              "window-metadata",
              { pids: [hostPid], hwnds: [child] },
              1_000,
            );
            return observed?.diagnosticError?.includes(
              "window no longer belongs to supplied process scope",
            );
          },
          {
            timeout: 3_500,
            what: "Settings Escape destroys the WebView and captioned HWND",
          },
        );
        await ownerReleased(owner);
        closed = true;
        return {
          verdict: PASS,
          detail:
            "Escape destroyed the named child and returned focus/input to the native owner",
        };
      },
    );
  } finally {
    // Close only the task child this check observed, never an arbitrary window.
    if (!closed) {
      if (owned && child) {
        await input.post(hostPid, "close", child).catch(() => {});
      } else if (view && !view.isClosed()) {
        await view.close().catch(() => {});
      }
    }
    await disconnect?.();
  }
}
