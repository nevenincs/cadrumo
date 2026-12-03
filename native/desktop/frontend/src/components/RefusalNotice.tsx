import { useId } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import {
  refusalControls,
  refusalSentences,
  type RefusalIntent,
  type ServedRefusal,
  type WindowPlace,
} from "../shell/refusal";
import { routeAction } from "../shell/refusalRoute";
import type { OperationNextStepV1 } from "../shell/ledgerDocumentContract";
import { useStrings } from "../shell/strings";
import { ServedStep, useAnswersStep } from "./ledger/documents/ServedStep";

/**
 * One refusal, as served: the refusal words, then the primary way out as the
 * primary control and the further ways out after it in served order, or the
 * sentence saying there is none. An action the backend served no words for
 * gets no control. An action routed, in served order, by its served
 * operations to no place the window admits, or to one this host cannot open
 * (`opens`), is shown with its words, disabled, beside one generic reason. The
 * notice never submits: each control hands `onAction` the intent to open its
 * destination; without `onAction` no control is live. A `step` the refusal
 * served that this window answers, such as opening the profile detail it
 * names, is its way out: it is offered first, and a served action with no
 * place here is then left out rather than shown disabled. Where the host
 * shows only doors that work (`hidesClosed`), a served action it cannot
 * open is always left out.
 */
export function RefusalNotice({
  refusal,
  onAction,
  opens,
  step,
  hidesClosed = false,
}: {
  refusal: ServedRefusal;
  onAction?: (intent: RefusalIntent) => void;
  opens?: (place: WindowPlace) => boolean;
  step?: OperationNextStepV1 | null;
  hidesClosed?: boolean;
}) {
  const t = useStrings();
  const reason = useId();
  const answered = useAnswersStep(step);
  const sentences = refusalSentences(refusal);
  const controls = refusalControls(refusal.verdict, routeAction)
    .map((control) =>
      control.intent !== null &&
      onAction !== undefined &&
      (opens?.(control.intent.place) ?? true)
        ? control
        : { ...control, intent: null },
    )
    .filter((control) => !(answered || hidesClosed) || control.intent !== null);
  const unroutable = controls.some((control) => control.intent === null);
  const outcome = refusal.verdict?.no_recovery_outcome ?? undefined;
  if (
    !sentences.refusal &&
    !sentences.noRecovery &&
    controls.length === 0 &&
    !answered
  )
    return null;
  return (
    <Alert
      tone="warning"
      role="alert"
      icon={<Icon name="refused" />}
      data-slot="refusal-notice"
      data-no-recovery={outcome}
    >
      {sentences.refusal && (
        <p lang={sentences.refusal.language ?? undefined}>
          {sentences.refusal.words}
        </p>
      )}
      {sentences.noRecovery && (
        <p lang={sentences.noRecovery.language ?? undefined}>
          {sentences.noRecovery.words}
        </p>
      )}
      {(controls.length > 0 || answered) && (
        <div className="flex flex-wrap gap-2 pt-1">
          {answered && <ServedStep step={step} />}
          {controls.map((control, index) => {
            const intent = control.intent;
            return (
              <Button
                key={`${control.role}-${index}`}
                size="sm"
                variant={control.role === "primary" ? "primary" : "outline"}
                lang={control.language ?? undefined}
                data-role={control.role}
                data-conditional={control.conditional || undefined}
                aria-disabled={intent === null || undefined}
                aria-describedby={intent === null ? reason : undefined}
                data-target-operation={intent?.place.definition}
                onClick={
                  intent === null || onAction === undefined
                    ? undefined
                    : () => onAction(intent)
                }
              >
                {control.words}
                {control.conditional && <Icon name="more" />}
              </Button>
            );
          })}
        </div>
      )}
      {unroutable && (
        <p id={reason} className="text-sm text-muted-foreground">
          {t("desktop.refusal.action_unroutable")}
        </p>
      )}
    </Alert>
  );
}
