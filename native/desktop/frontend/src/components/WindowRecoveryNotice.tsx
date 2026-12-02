import { Alert } from "@/components/ui/alert";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import type { WebviewRecovery } from "../shell/webviewContract";
import { useStrings } from "../shell/strings";

/**
 * Said after the host reloaded the window because its page stopped: that it
 * came back, or, when it stopped again soon after, that Cadrumo needs a
 * restart. It stays until the person dismisses it, since it arrives while the
 * window is still finding its place again.
 */
export function WindowRecoveryNotice({
  recovery,
  onDismiss,
}: {
  recovery: WebviewRecovery | null;
  onDismiss: () => void;
}) {
  const t = useStrings();
  if (!recovery) return null;
  const failed = recovery === "failed";
  return (
    <div
      data-slot="window-recovery"
      data-recovery={recovery}
      className="pointer-events-none fixed inset-x-0 bottom-16 z-(--layer-toast) flex justify-center px-4"
    >
      <Alert
        tone={failed ? "danger" : "warning"}
        role={failed ? "alert" : "status"}
        icon={<Icon name="alert" />}
        className="pointer-events-auto max-w-dialog items-center shadow-overlay"
      >
        <div className="flex items-start gap-2">
          <span className="min-w-0 flex-1">
            {t(
              failed
                ? "desktop.toast.window_failed"
                : "desktop.toast.window_recovered",
            )}
          </span>
          <IconButton
            label={t("desktop.browser.notice.dismiss")}
            onClick={onDismiss}
          >
            <Icon name="close" />
          </IconButton>
        </div>
      </Alert>
    </div>
  );
}
