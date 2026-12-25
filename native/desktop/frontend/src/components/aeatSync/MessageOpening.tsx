import { useCallback, useId, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import { formatDay } from "../../shared/dateFormats";
import {
  messageOpenRefusal,
  type AeatMessage,
  type MessageNotice,
  type MessageOpenRefusal,
} from "../../shell/aeatSyncResults";
import type { AeatSyncReason } from "../../shell/aeatSyncContract";
import { useStrings, type Translate } from "../../shell/strings";
import { AeatSyncFlow } from "./AeatSyncFlow";
import { MessagePdf, stated } from "./MessageDocument";
import type { MessageDoors } from "./messageDoors";
import { noticeWords } from "./messageNotice";

/** Where the panel stands. The first step is the notice; every other one
 * comes after the person accepted it, and none leads back to a second try. */
type Step =
  | { kind: "notice" }
  | { kind: "signing_in" }
  | { kind: "running" }
  | { kind: "opened"; attachment: string }
  | { kind: "page_not_recognised" }
  | { kind: "not_opened"; why: string }
  | { kind: "unknown" };

/** Why nothing was sent to AEAT, in a sentence. */
function refusalWords(
  t: Translate,
  refusal: Exclude<MessageOpenRefusal, "unknown">,
): string {
  switch (refusal) {
    case "busy":
      return t("desktop.aeat_sync.messages.open.busy");
    case "changed":
      return t("desktop.aeat_sync.messages.open.changed");
    default:
      return t(`desktop.aeat_sync.results.reason.${refusal}`);
  }
}

const reasonWords = (t: Translate, reason: AeatSyncReason | null) =>
  reason === null ? "" : t(`desktop.aeat_sync.results.reason.${reason}`);

/**
 * Opens one unread message at AEAT on the person's word. It first shows the
 * legal notice for that message: the tick starts empty, only the tick enables
 * the confirm button, and Enter never presses it. Once accepted it signs in,
 * asks the host once, and shows what came of it. It cannot be closed while
 * the request is under way, and an unknown outcome offers no second try.
 *
 * The caller mounts one for each message, so closing or changing message
 * forgets the tick.
 */
export function MessageOpening({
  message,
  notice,
  noticeVersion,
  language,
  doors,
  onChanged,
  onClose,
}: {
  message: AeatMessage;
  /** The notice the message was served with when the person chose it. */
  notice: MessageNotice;
  /** The version of the notice the list was served with. */
  noticeVersion: string;
  language: string;
  doors: MessageDoors;
  /** Told once the attempt settled, so the list is read again. */
  onChanged(): void;
  onClose(): void;
}) {
  const t = useStrings();
  const tick = useId();
  const [accepted, setAccepted] = useState(false);
  const [step, setStep] = useState<Step>({ kind: "notice" });
  const asked = useRef(false);
  const surface = useRef<HTMLDivElement>(null);
  const { port, profile, prepare } = doors;
  const { certificado_id: reference } = message;

  const open = useCallback(async () => {
    // One acceptance is spent on one request.
    if (asked.current) return;
    asked.current = true;
    setStep({ kind: "running" });
    let settled: Step;
    try {
      const answer = await port.openMessage(profile, {
        message: reference,
        notice,
        noticeVersion,
        language,
        accepted: true,
      });
      if (answer.outcome === "opened" && answer.document !== null)
        settled = { kind: "opened", attachment: answer.document };
      else if (answer.outcome === "page_not_recognised")
        settled = { kind: "page_not_recognised" };
      else if (answer.outcome === "not_opened")
        settled = { kind: "not_opened", why: reasonWords(t, answer.reason) };
      else settled = { kind: "unknown" };
    } catch (error) {
      const refusal = messageOpenRefusal(error);
      settled =
        refusal === "unknown"
          ? { kind: "unknown" }
          : { kind: "not_opened", why: refusalWords(t, refusal) };
    }
    setStep(settled);
    onChanged();
  }, [port, profile, reference, notice, noticeVersion, language, t, onChanged]);

  const confirm = () => {
    if (!accepted || doors.blocked || step.kind !== "notice") return;
    if (prepare) setStep({ kind: "signing_in" });
    else void open();
  };
  // Leaving the sign-in gives the acceptance up: nothing was sent.
  const back = useCallback(() => {
    setAccepted(false);
    setStep({ kind: "notice" });
  }, []);
  const ready = useCallback(() => void open(), [open]);

  const words = noticeWords(t, notice, message);
  let body: ReactNode;
  let actions: ReactNode = (
    <Button onClick={onClose}>
      {t("desktop.aeat_sync.messages.open.close")}
    </Button>
  );
  switch (step.kind) {
    case "notice":
      body = (
        <>
          {words.paragraphs.map((sentence) => (
            <p
              key={sentence}
              className="aeat-message-words text-base text-foreground"
            >
              {sentence}
            </p>
          ))}
          <label
            htmlFor={tick}
            className="flex items-center gap-2 rounded-md border p-3 text-base text-foreground"
          >
            <Checkbox
              id={tick}
              checked={accepted}
              onChange={(event) => setAccepted(event.target.checked)}
            />
            {words.acceptance}
          </label>
        </>
      );
      actions = (
        <>
          <p
            role="status"
            className="min-w-0 flex-1 text-sm text-muted-foreground"
          >
            {doors.blocked
              ? t("desktop.aeat_sync.messages.open.busy")
              : !accepted
                ? t("desktop.aeat_sync.messages.open.tick_first")
                : null}
          </p>
          <Button onClick={onClose}>
            {t("desktop.aeat_sync.messages.open.cancel")}
          </Button>
          <Button
            variant="outline"
            className="aeat-message-confirm"
            disabled={!accepted || doors.blocked}
            // Enter presses a focused button; this one takes only a click or
            // the space bar.
            onKeyDown={(event) => {
              if (event.key === "Enter") event.preventDefault();
            }}
            onClick={confirm}
          >
            {t("desktop.aeat_sync.messages.open.confirm")}
          </Button>
        </>
      );
      break;
    case "signing_in":
      body = prepare && (
        <AeatSyncFlow
          port={prepare}
          locale={language}
          onReady={ready}
          onClose={back}
          onOpenAccess={doors.onOpenAccess}
        />
      );
      actions = null;
      break;
    case "running":
      body = (
        <p role="status" className="flex items-center gap-2 text-base">
          <Spinner />
          {t("desktop.aeat_sync.messages.open.running")}
        </p>
      );
      actions = null;
      break;
    case "opened":
      body = (
        <>
          <p role="status" className="text-base text-foreground">
            {t("desktop.aeat_sync.messages.open.opened")}
          </p>
          <div className="flex min-h-0 flex-col">
            <MessagePdf
              doors={doors}
              attachment={step.attachment}
              subject={message.subject}
            />
          </div>
        </>
      );
      break;
    case "page_not_recognised":
      body = (
        <>
          <p role="status" className="text-base text-foreground">
            {t("desktop.aeat_sync.messages.open.page_not_recognised")}
          </p>
          <div>
            <Button
              variant="outline"
              className="aeat-message-show-page"
              onClick={() => doors.onOpenExternal(message.source_url)}
            >
              <Icon name="external" size="sm" />
              {t("desktop.aeat_sync.messages.open.show_page")}
            </Button>
          </div>
        </>
      );
      break;
    case "not_opened":
      body = (
        <p role="status" className="text-base text-foreground">
          {t("desktop.aeat_sync.messages.open.not_opened")} {step.why}
        </p>
      );
      break;
    case "unknown":
      body = (
        <>
          <p role="status" className="text-base text-foreground">
            {t("desktop.aeat_sync.messages.open.unknown")}
          </p>
          <p className="text-base text-muted-foreground">
            {t("desktop.aeat_sync.messages.open.unknown_check")}
          </p>
          <div>
            <Button
              variant="outline"
              className="aeat-message-download"
              onClick={() => {
                onClose();
                doors.onDownload();
              }}
            >
              <Icon name="download" size="sm" />
              {t("desktop.aeat_sync.messages.open.sync")}
            </Button>
          </div>
        </>
      );
      break;
  }
  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next && step.kind !== "running") onClose();
      }}
    >
      <DialogContent
        ref={surface}
        presentation="layer"
        placement="top"
        data-step={step.kind}
        className="aeat-message-opening h-[min(var(--aeat-message-panel-h),calc(100dvh-2*var(--overlay-top)))] w-dialog-lg"
        closeLabel={
          step.kind === "running"
            ? undefined
            : t(
                step.kind === "notice"
                  ? "desktop.aeat_sync.messages.open.cancel"
                  : "desktop.aeat_sync.messages.open.close",
              )
        }
        onInteractOutside={(event) => event.preventDefault()}
        // The panel itself takes focus: neither the tick nor a button is one
        // key press away before the notice is read.
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          surface.current?.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>
            {t("desktop.aeat_sync.messages.open.title")}
          </DialogTitle>
          <DialogDescription className="[overflow-wrap:anywhere]">
            {t("desktop.aeat_sync.messages.line", {
              label: t("desktop.aeat_sync.messages.field.subject"),
              value: stated(t, message.subject),
            })}
            <br />
            {t("desktop.aeat_sync.messages.line", {
              label: t("desktop.aeat_sync.messages.field.issued"),
              value: formatDay(language, message.issued_on),
            })}
          </DialogDescription>
        </DialogHeader>
        <DialogBody
          className={
            step.kind === "opened" ? "grid-rows-[auto_1fr]" : undefined
          }
        >
          {body}
        </DialogBody>
        <DialogFooter className="-mx-5 border-t border-border px-5 pt-3">
          {/* As tall without a button as with one. */}
          <div className="flex min-h-control-md min-w-0 flex-1 items-center justify-end gap-2">
            {actions}
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
