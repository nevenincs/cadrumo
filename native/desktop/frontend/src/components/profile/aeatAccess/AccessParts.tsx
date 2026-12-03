import { useId, type ReactNode } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import type { AeatRead } from "../../../shell/aeatAccess";
import { useStrings } from "../../../shell/strings";

/** One group of the AEAT access section: its heading, what it is for, and
 * what it holds. */
export function AccessGroup({
  title,
  lead,
  children,
}: {
  title: string;
  lead: string;
  children: ReactNode;
}) {
  const titleId = useId();
  return (
    <section
      aria-labelledby={titleId}
      className="grid gap-3 rounded-md border bg-card px-4 py-3"
    >
      <div className="grid gap-1">
        <h3 id={titleId} className="font-medium text-foreground">
          {title}
        </h3>
        <p className="text-sm text-muted-foreground">{lead}</p>
      </div>
      {children}
    </section>
  );
}

/** What came of an action, said where the action is. `info` is not a
 * failure: something the product does not do yet, said as such. */
export function Said({
  tone,
  children,
  onRefresh,
}: {
  tone: "success" | "info" | "warning" | "danger";
  children: ReactNode;
  /** Offered where the outcome is not known: reading again shows it. */
  onRefresh?: () => void;
}) {
  const t = useStrings();
  const icon =
    tone === "success"
      ? "check"
      : tone === "info"
        ? "info"
        : tone === "warning"
          ? "unknown"
          : "alert";
  return (
    <Alert
      tone={tone === "info" ? "neutral" : tone}
      role={tone === "danger" ? "alert" : "status"}
      icon={<Icon name={icon} />}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-1">{children}</span>
        {onRefresh && (
          <Button type="button" variant="outline" size="xs" onClick={onRefresh}>
            {t("desktop.profile.refresh")}
          </Button>
        )}
      </div>
    </Alert>
  );
}

/** How a refusal or a failed read is worded where the product served no
 * sentence for it, from the host's code alone, as the profile page does. */
const FAILURE_WORDS: Record<string, string> = {
  not_signed_in: "desktop.profile.signed_out",
  conflict: "desktop.profile.conflict",
};

/** A refusal, said in the sentence the product served for it, or else by
 * the host's code. `info` is a refusal of something the product does not do
 * yet, not of anything the person did. */
export function Refused({
  code,
  words,
  tone = "danger",
}: {
  code: string;
  words: string | null;
  tone?: "danger" | "info";
}) {
  const t = useStrings();
  return (
    <Said tone={tone}>
      {words ?? t(FAILURE_WORDS[code] ?? "desktop.profile.aeat.access.refused")}
    </Said>
  );
}

/** A read that has no value to show: still on its way, or refused with the
 * served code and a way to read it again. Null once it is known. */
export function ReadPending<Value>({
  read,
  onRefresh,
}: {
  read: AeatRead<Value>;
  onRefresh: () => void;
}) {
  const t = useStrings();
  if (read.kind === "loading")
    return (
      <p
        role="status"
        className="flex items-center gap-1.5 text-sm text-muted-foreground"
      >
        <Spinner className="size-icon-xs" />
        {t("desktop.profile.aeat.access.reading")}
      </p>
    );
  if (read.kind === "unavailable")
    return (
      <Said tone="danger" onRefresh={onRefresh}>
        {t(
          FAILURE_WORDS[read.code] ?? "desktop.profile.aeat.access.unreadable",
        )}
      </Said>
    );
  return null;
}

/**
 * Asked before an action that removes something, naming exactly what goes.
 * The action runs only from here, as the CLI's `--yes` does there.
 */
export function AccessConfirm({
  open,
  title,
  lead,
  removes,
  confirmLabel,
  children,
  onCancel,
  onConfirm,
}: {
  open: boolean;
  title: string;
  lead: string;
  /** Each thing the action removes, one line each. */
  removes: readonly string[];
  confirmLabel: string;
  /** A choice the action takes, asked in the same dialog. */
  children?: ReactNode;
  onCancel(): void;
  onConfirm(): void;
}) {
  const t = useStrings();
  return (
    <Dialog
      open={open}
      onOpenChange={(value) => {
        if (!value) onCancel();
      }}
    >
      <DialogContent
        presentation="layer"
        closeLabel={t("desktop.profile.cancel")}
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{lead}</DialogDescription>
        </DialogHeader>
        {children}
        {removes.length > 0 && (
          <div className="grid gap-1 text-sm">
            <p className="font-medium text-foreground">
              {t("desktop.profile.aeat.access.removes")}
            </p>
            <ul className="list-disc pl-5 text-foreground">
              {removes.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" autoFocus onClick={onCancel}>
            {t("desktop.profile.cancel")}
          </Button>
          <Button variant="destructive" onClick={onConfirm}>
            <Icon name="trash" size="xs" />
            {confirmLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
