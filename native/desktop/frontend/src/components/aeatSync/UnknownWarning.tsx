import { Alert, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { SidePaneNotices } from "../panes/SidePaneNotices";
import { useStrings } from "../../shell/strings";

/**
 * The warning that guards reading again data whose outcome is unknown: it may
 * already have been brought, so the person is told before it is read again.
 * It is one of the page's notices, so it names what it is about.
 */
export function UnknownWarning({
  subject,
  busy,
  onProceed,
  onCancel,
}: {
  /** What would be read again, as its row names it. */
  subject: string;
  busy: boolean;
  /** The person was told and wants it read again. */
  onProceed(): void;
  onCancel(): void;
}) {
  const t = useStrings();
  const key = "desktop.aeat_sync.progress.";
  return (
    <SidePaneNotices>
      <Alert tone="warning" icon={<Icon name="alert" />}>
        <AlertTitle>{subject}</AlertTitle>
        {t(`${key}warn_unknown`)}
        <span className="mt-1 flex flex-wrap gap-2">
          <Button
            size="xs"
            variant="outline"
            disabled={busy}
            onClick={onProceed}
          >
            {t(`${key}warn_confirm`)}
          </Button>
          <Button size="xs" variant="ghost" onClick={onCancel}>
            {t(`${key}warn_cancel`)}
          </Button>
        </span>
      </Alert>
    </SidePaneNotices>
  );
}
