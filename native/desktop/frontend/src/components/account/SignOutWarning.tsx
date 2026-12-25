import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { SignOutNotice } from "../../ipc/signInContract";
import { formatCountdown } from "../../shared/durations";
import { useStrings } from "../../shell/strings";

/** The sign-out the runtime has announced, with the time left until the
 * instant it served. Any input is the person's activity and is reported as
 * such by the window; the runtime then withdraws the announcement, which
 * takes this away. Putting it aside is input like any other. */
export function SignOutWarning({ notice }: { notice: SignOutNotice }) {
  const t = useStrings();
  const [open, setOpen] = useState(true);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!open) return;
    const tick = setInterval(() => setNow(Date.now()), 1_000);
    return () => clearInterval(tick);
  }, [open]);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent presentation="layer" closeLabel={t("desktop.signin.stay")}>
        <DialogHeader>
          <DialogTitle>{t("desktop.signin.ending_title")}</DialogTitle>
          <DialogDescription className="tabular-nums">
            {t(
              notice.reason === "idle"
                ? "desktop.signin.ending_idle"
                : "desktop.signin.ending_limit",
              { time: formatCountdown(Date.parse(notice.deadline), now) },
            )}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button onClick={() => setOpen(false)}>
            {t("desktop.signin.stay")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
