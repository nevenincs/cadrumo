import { useCallback, useState, type RefObject } from "react";
import { Button } from "@/components/ui/button";
import type { ModeloWorkbenchFormProjectionV1 } from "../../../shell/modeloContract/modeloWorkForm";
import type { WindowPlace } from "../../../shell/refusal";
import { ServedStep } from "../../ledger/documents/ServedStep";
import type { HistoryNotice } from "./HistoryView";

// How long what an operation said stands on a declaration's workspace, and
// where the ways out a refusal serves lead from it.

type Said = HistoryNotice | ((said: HistoryNotice) => HistoryNotice);

/**
 * What the last operation said, standing for the calculation it was said on:
 * a later calculation of the declaration, by an apply or a calculate,
 * retires it, since the form read with that calculation says where it
 * stands. A read of the same calculation keeps it. `latest` is the
 * declaration the workspace holds when the words are said.
 */
export function useStandingNotice(
  envelope: ModeloWorkbenchFormProjectionV1,
  latest: RefObject<ModeloWorkbenchFormProjectionV1>,
) {
  const [kept, keep] = useState<{
    notice: HistoryNotice;
    on: string | null;
  } | null>(null);
  const setNotice = useCallback(
    (next: Said) =>
      keep((held) => {
        const notice =
          typeof next === "function" ? next(held?.notice ?? null) : next;
        return notice
          ? { notice, on: latest.current.calculation_revision_id }
          : null;
      }),
    [latest],
  );
  const said =
    kept && kept.on === envelope.calculation_revision_id ? kept.notice : null;
  return [said, setNotice] as const;
}

/** The places a refused apply's served way out can open from the review:
 * the form, where a carry's statements are made, and the correction of the
 * recorded filing. */
const FROM_REVIEW: ReadonlySet<string> = new Set([
  "modelo.edit.apply",
  "modelo.edit.preflight",
  "modelo.work.form",
  "modelo.work.amend",
]);

/** The writes of a declaration's IVA balance, which its Saldo de IVA view
 * holds. */
const IVA_WALLET: ReadonlySet<string> = new Set([
  "modelo.iva-wallet.seed",
  "modelo.iva-wallet.correct",
  "modelo.iva-wallet.override",
]);

/** Whether `place` is a write of the declaration's IVA balance. */
export const opensIvaWallet = (place: WindowPlace) =>
  place.page === "declarations" && IVA_WALLET.has(place.definition);

/** The places the review opens, its Saldo de IVA view among them where the
 * declaration keeps an IVA balance (`wallet`, as the form serves it). */
export const opensFromReview = (wallet: boolean) => (place: WindowPlace) =>
  (place.page === "declarations" && FROM_REVIEW.has(place.definition)) ||
  (wallet && opensIvaWallet(place));

/** Brings into view, once the form is drawn, the entry for `bindingId`
 * among the earlier returns' figures, or that section when the entry is not
 * drawn, and puts the cursor in the entry where it takes one. The figures
 * are among the form's notes, which open from the form's toolbar: they are
 * opened first where they are closed. */
function showStatement(bindingId: string | null) {
  requestAnimationFrame(() => {
    if (!document.querySelector("[data-prior-values]")) {
      const door = document.querySelector<HTMLElement>(
        '[data-form-notes-door][aria-expanded="false"]',
      );
      if (door) {
        door.click();
        requestAnimationFrame(() => focusStatement(bindingId));
        return;
      }
    }
    focusStatement(bindingId);
  });
}

function focusStatement(bindingId: string | null) {
  requestAnimationFrame(() => {
    const entry =
      bindingId === null
        ? null
        : document.querySelector<HTMLElement>(
            `[data-prior-entry="${CSS.escape(bindingId)}"]`,
          );
    const shown =
      entry ?? document.querySelector<HTMLElement>("[data-prior-values]");
    shown?.scrollIntoView({ block: "center" });
    (
      shown?.querySelector<HTMLElement>("input:not([disabled])") ??
      shown?.querySelector<HTMLElement>("button:not([disabled])")
    )?.focus();
  });
}

/** A refusal's further way out that is stated on the declaration's form: it
 * opens the form at the entry it names. */
export function StatementDoor({
  statement,
  onOpenForm,
}: {
  statement: NonNullable<NonNullable<HistoryNotice>["statement"]>;
  onOpenForm: () => void;
}) {
  return (
    <Button
      variant="link"
      className="min-h-control-xs"
      data-refusal-step="state_on_form"
      onClick={() => {
        onOpenForm();
        showStatement(statement.bindingId);
      }}
    >
      {statement.words}
    </Button>
  );
}

/** The ways out a refusal serves that its notice offers beside its words:
 * opening the profile detail it names at its field, and stating a figure on
 * this declaration's form. */
export function NoticeDoors({
  notice,
  onOpenForm,
}: {
  notice: NonNullable<HistoryNotice>;
  onOpenForm: () => void;
}) {
  return (
    <>
      {notice.profileSteps?.map((step) => (
        <ServedStep
          key={step.kind === "open_profile_field" ? step.path : step.kind}
          step={step}
        />
      ))}
      {notice.statement && (
        <StatementDoor statement={notice.statement} onOpenForm={onOpenForm} />
      )}
    </>
  );
}
