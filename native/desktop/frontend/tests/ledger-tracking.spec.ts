import { expect, test } from "@playwright/test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { useLedgerRead } from "../src/components/ledger/inspector/useInspectorReads";
import { fakePort } from "./support/ledger";

test("an inspector read without a request is idle rather than an unfinishable spinner", () => {
  const { port } = fakePort(() => {
    throw new Error("no request may be sent");
  });
  function Probe() {
    const read = useLedgerRead(
      port,
      "ledger.track",
      null,
      "removed-draft",
      true,
    );
    return createElement("span", null, read?.kind ?? "idle");
  }
  expect(renderToStaticMarkup(createElement(Probe))).toBe("<span>idle</span>");
});
