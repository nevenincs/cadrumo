import assert from "node:assert/strict";
import test from "node:test";
import { servedNextStep } from "../../src/shell/ledger.ts";

// The declaration a wallet refusal names; node resolves no served year, so any
// number stands for one.
const YEAR = 1;

const openingBalance = {
  next_step: {
    kind: "open_iva_wallet_opening_balance",
    modelo: "303",
    filing_year: YEAR,
    period_code: "2T",
    words: "Registra el saldo inicial",
  },
};

test("a wallet refusal's opening-balance step is read as the backend served it", () => {
  assert.deepEqual(servedNextStep(openingBalance), {
    kind: "open_iva_wallet_opening_balance",
    modelo: "303",
    filing_year: YEAR,
    period_code: "2T",
    words: "Registra el saldo inicial",
  });
});

test("an opening-balance step missing part of its address is not read", () => {
  for (const missing of ["modelo", "period_code", "filing_year", "words"]) {
    const step: Record<string, unknown> = { ...openingBalance.next_step };
    delete step[missing];
    assert.equal(
      servedNextStep({ next_step: step }),
      null,
      `a step without ${missing} names no door`,
    );
  }
});

test("a wallet refusal's balance step is read with the work unit it names", () => {
  assert.deepEqual(
    servedNextStep({
      next_step: {
        kind: "open_iva_wallet",
        work_unit_id: "wu-1",
        words: "Abre el Saldo de IVA",
      },
    }),
    {
      kind: "open_iva_wallet",
      work_unit_id: "wu-1",
      words: "Abre el Saldo de IVA",
    },
  );
});

test("a balance step without its work unit is not read", () => {
  assert.equal(
    servedNextStep({
      next_step: { kind: "open_iva_wallet", words: "Abre el Saldo de IVA" },
    }),
    null,
  );
});

test("a step of a kind this window does not run is not read", () => {
  assert.equal(
    servedNextStep({
      next_step: { kind: "open_something_else", words: "x" },
    }),
    null,
  );
});

test("a movement step is read with the Libro period that shows the movement", () => {
  assert.deepEqual(
    servedNextStep({
      next_step: {
        kind: "open_movement",
        transaction_id: "a".repeat(64),
        words: "Abre el movimiento en el Libro",
        period: { filing_year: YEAR, code: "3T" },
      },
    }),
    {
      kind: "open_movement",
      transaction_id: "a".repeat(64),
      words: "Abre el movimiento en el Libro",
      period: { filing_year: YEAR, code: "3T" },
    },
  );
});

test("a movement step served without its period keeps the movement and names no period", () => {
  for (const period of [
    undefined,
    null,
    { filing_year: YEAR },
    { code: "3T" },
  ]) {
    assert.deepEqual(
      servedNextStep({
        next_step: {
          kind: "open_movement",
          transaction_id: "a".repeat(64),
          words: "Abre el movimiento en el Libro",
          ...(period === undefined ? {} : { period }),
        },
      }),
      {
        kind: "open_movement",
        transaction_id: "a".repeat(64),
        words: "Abre el movimiento en el Libro",
        period: null,
      },
    );
  }
});
