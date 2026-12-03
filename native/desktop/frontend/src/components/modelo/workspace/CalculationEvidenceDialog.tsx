import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ScopedWriteHoldNotice } from "../WriteScope";
import { useStrings } from "../../../shell/strings";
import type { CalculationEvidenceAnswer } from "./calculationEvidence";

/** The filing answers a Modelo 303's first calculation asks: the joint
 * return, and the Modelo 390 confirmation where the served form asks it. */
export function FilingAnswerFields({
  asksModelo390,
  disabled,
  joint,
  observedAt,
  onJoint,
  onObservedAt,
}: {
  asksModelo390: boolean;
  disabled: boolean;
  joint: boolean | null;
  observedAt: string | null;
  onJoint(joint: boolean): void;
  onObservedAt(observedAt: string | null): void;
}) {
  const t = useStrings();
  const name = useId();
  return (
    <fieldset disabled={disabled} className="flex flex-col gap-3">
      <legend className="mb-3 text-sm font-medium">
        {t("workspace.modelo.calculate.evidence.joint_return")}
      </legend>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="radio"
          name={name}
          checked={joint === true}
          onChange={() => onJoint(true)}
        />
        {t("workspace.modelo.calculate.evidence.yes")}
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="radio"
          name={name}
          checked={joint === false}
          onChange={() => onJoint(false)}
        />
        {t("workspace.modelo.calculate.evidence.no")}
      </label>
      {asksModelo390 && (
        <>
          <p className="text-sm text-muted-foreground">
            {t("workspace.modelo.calculate.evidence.modelo_390_hint")}
          </p>
          <label className="flex items-start gap-2 text-sm">
            <Checkbox
              checked={observedAt !== null}
              onChange={(event) =>
                onObservedAt(
                  event.target.checked ? new Date().toISOString() : null,
                )
              }
            />
            {t("workspace.modelo.calculate.evidence.modelo_390_confirm")}
          </label>
        </>
      )}
    </fieldset>
  );
}

export function CalculationEvidenceDialog({
  asksModelo390,
  busy,
  held,
  onCancel,
  onConfirm,
}: {
  asksModelo390: boolean;
  busy: boolean;
  held: boolean;
  onCancel(): void;
  onConfirm(answer: CalculationEvidenceAnswer): void;
}) {
  const t = useStrings();
  const [joint, setJoint] = useState<boolean | null>(null);
  const [observedAt, setObservedAt] = useState<string | null>(null);
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onCancel();
      }}
    >
      <DialogContent
        windowName="calculation-evidence"
        closeLabel={t("workspace.modelo.calculate.evidence.cancel")}
      >
        <DialogHeader>
          <DialogTitle>
            {t("workspace.modelo.calculate.evidence.title")}
          </DialogTitle>
          <DialogDescription>
            {t("workspace.modelo.calculate.evidence.description")}
          </DialogDescription>
        </DialogHeader>
        <FilingAnswerFields
          asksModelo390={asksModelo390}
          disabled={busy || held}
          joint={joint}
          observedAt={observedAt}
          onJoint={setJoint}
          onObservedAt={setObservedAt}
        />
        <p className="text-xs text-muted-foreground">
          {t("workspace.modelo.calculate.evidence.recorded_with_calculation")}
        </p>
        <ScopedWriteHoldNotice />
        <DialogFooter>
          <Button variant="ghost" disabled={busy} onClick={onCancel}>
            {t("workspace.modelo.calculate.evidence.cancel")}
          </Button>
          <Button
            disabled={
              busy ||
              held ||
              joint === null ||
              (asksModelo390 && observedAt === null)
            }
            onClick={() => {
              if (joint !== null) onConfirm({ jointReturn: joint, observedAt });
            }}
          >
            {t("workspace.modelo.calculate.evidence.calculate")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
