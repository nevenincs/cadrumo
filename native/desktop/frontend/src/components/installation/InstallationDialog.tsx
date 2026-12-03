import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { InstallationPort } from "../../shell/installationHostContract";
import { useInstallation } from "../../shell/useInstallation";
import { useStrings } from "../../shell/strings";
import { InstallationContent } from "./InstallationContent";

/** Standalone story adapter over the same controller and body as Settings. */
export function InstallationDialog({
  open,
  onOpenChange,
  installation,
  language,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  installation: InstallationPort;
  language: string;
}) {
  const t = useStrings();
  const controller = useInstallation(installation, language, open ? 1 : null);
  const close = () => {
    if (controller.canLeave()) onOpenChange(false);
  };
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => (next ? onOpenChange(true) : close())}
    >
      <DialogContent
        className="installation grid-rows-[auto_minmax(0,1fr)] overflow-hidden"
        closeLabel={controller.words?.close ?? t("desktop.about.close")}
      >
        <DialogHeader>
          <DialogTitle>
            {controller.words?.title ?? t("navigation.view.installation.label")}
          </DialogTitle>
        </DialogHeader>
        <InstallationContent controller={controller} onClose={close} />
      </DialogContent>
    </Dialog>
  );
}
