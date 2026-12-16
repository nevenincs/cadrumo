import { useState, type ComponentType, type ReactElement } from "react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { Icon } from "@/components/ui/icon";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import type { Reconnecting } from "../../ipc/account";
import type { WebviewRecovery } from "../../shell/webviewContract";
import { useStrings } from "../../shell/strings";

/**
 * The window's own standing, as the title bar's status: a chip that opens
 * what is to be said and done. It tells two things. The runtime keeps the
 * window's session suspended after the profile's worker was lost: the person
 * is not signed out and the window carries on by itself, unless the saved
 * sign-in could not bring it back and the password is wanted. And the host
 * reloaded the window because its page stopped: it came back, or it stopped
 * again soon after and Cadrumo needs a restart; that stays until dismissed.
 *
 * The title bar keeps this place whether or not there is anything to say, so
 * nothing else in it moves when the chip comes or goes, and nothing is drawn
 * over a page. In full screen, where the title bar is gone, the rail keeps
 * its place instead.
 */
export function WindowStatus({
  reconnecting,
  onSignIn,
  recovery,
  onDismissRecovery,
  placement = "titlebar",
  Item,
}: {
  reconnecting: Reconnecting | null;
  /** Opens the password form, which a person may have put aside. */
  onSignIn: () => void;
  recovery: WebviewRecovery | null;
  onDismissRecovery: () => void;
  /** The title bar's row, or the rail's column in full screen. */
  placement?: "titlebar" | "rail";
  /** Makes the chip one of its bar's items, as the rail's toolbar wants. */
  Item?: ComponentType<{ children: ReactElement }>;
}) {
  const t = useStrings();
  const [open, setOpen] = useState(false);
  const failed = recovery === "failed";
  const recoveryWords = recovery
    ? t(
        failed
          ? "desktop.toast.window_failed"
          : "desktop.toast.window_recovered",
      )
    : null;
  const reconnectingWords = reconnecting
    ? t("desktop.account.reconnecting")
    : null;
  const shown = reconnecting !== null || recovery !== null;
  const name = [reconnectingWords, recoveryWords]
    .filter((words) => words !== null)
    .join(" · ");
  const tone = failed ? "danger" : "warning";
  const rail = placement === "rail";
  const wrap = (trigger: ReactElement) =>
    Item ? <Item>{trigger}</Item> : trigger;
  return (
    <>
      {/* Always present, so a status that arrives is heard. */}
      <span role="status" className="sr-only">
        {failed ? (reconnectingWords ?? "") : name}
      </span>
      <span role="alert" className="sr-only">
        {failed ? recoveryWords : ""}
      </span>
      {shown && (
        <Popover open={open} onOpenChange={setOpen}>
          {wrap(
            <PopoverTrigger asChild>
              <Button
                variant="ghost"
                size={rail ? "icon-lg" : "icon-sm"}
                className={cn(
                  "window-status-chip data-[tone=danger]:text-destructive data-[tone=warning]:text-warning",
                  rail && "rail-compact:size-control-md",
                )}
                data-tone={tone}
                data-placement={placement}
                aria-label={name}
                title={name}
              >
                <Icon
                  name={recovery ? "alert" : "clock"}
                  size={rail ? "lg" : undefined}
                />
              </Button>
            </PopoverTrigger>,
          )}
          <PopoverContent
            side={rail ? "right" : "bottom"}
            align="end"
            aria-label={name}
            className="window-status-panel grid w-settings max-w-palette-max gap-2 p-2"
          >
            {reconnecting && (
              <Alert
                data-slot="reconnecting"
                tone="warning"
                icon={<Icon name="clock" />}
              >
                <AlertTitle>{reconnectingWords}</AlertTitle>
                <AlertDescription>
                  {t("desktop.account.reconnecting_lead")}
                </AlertDescription>
                {reconnecting.passwordRequired && (
                  <div className="pt-1">
                    <Button
                      size="sm"
                      onClick={() => {
                        setOpen(false);
                        onSignIn();
                      }}
                    >
                      {t("desktop.signin.submit")}
                    </Button>
                  </div>
                )}
              </Alert>
            )}
            {recovery && (
              <Alert
                data-slot="window-recovery"
                data-recovery={recovery}
                tone={tone}
                role="group"
                icon={<Icon name="alert" />}
              >
                <span>{recoveryWords}</span>
                <div className="pt-1">
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      if (!reconnecting) setOpen(false);
                      onDismissRecovery();
                    }}
                  >
                    {t("desktop.browser.notice.dismiss")}
                  </Button>
                </div>
              </Alert>
            )}
          </PopoverContent>
        </Popover>
      )}
    </>
  );
}
