import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useStrings } from "../../../shell/strings";

/** Asks before leaving the workspace drops its staged edits. A short
 * confirmation about this window's own state, so it stays in the window. */
export function LeaveStagedConfirm({
  staged,
  onStay,
  onDiscard,
  onReview,
}: {
  staged: number;
  onStay(): void;
  onDiscard(): void;
  onReview(): void;
}) {
  const t = useStrings();
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onStay();
      }}
    >
      <DialogContent
        presentation="layer"
        className="w-dialog-md"
        closeLabel={t("desktop.ledger.leave.cancel")}
      >
        <DialogHeader>
          <DialogTitle>{t("desktop.ledger.leave.title")}</DialogTitle>
          <DialogDescription>
            {t("desktop.ledger.leave.description", { count: staged })}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="ghost" onClick={onStay}>
            {t("desktop.ledger.leave.cancel")}
          </Button>
          <Button variant="outline" onClick={onDiscard}>
            {t("workspace.modelo.leave.discard")}
          </Button>
          <Button autoFocus onClick={onReview}>
            {t("workspace.modelo.next_button.apply")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Asks before a calculation runs while the operator entries it would keep
 * cannot be read. Stays in the window like other confirmations. */
export function CalculationAtRiskConfirm({
  open,
  onCancel,
  onProceed,
}: {
  open: boolean;
  onCancel(): void;
  onProceed(): void;
}) {
  const t = useStrings();
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) onCancel();
      }}
    >
      <DialogContent
        presentation="layer"
        closeLabel={t("workspace.modelo.key.close")}
      >
        <DialogHeader>
          <DialogTitle>
            {t("workspace.modelo.calculate.at_risk_title")}
          </DialogTitle>
          <DialogDescription>
            {t("workspace.modelo.calculate.operator_entries_unknown")}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="ghost" onClick={onCancel}>
            {t("workspace.modelo.calculate.at_risk_cancel")}
          </Button>
          <Button onClick={onProceed}>
            {t("workspace.modelo.calculate.at_risk_proceed")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
