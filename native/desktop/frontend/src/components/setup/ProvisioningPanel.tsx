import { useRef, type ComponentProps } from "react";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useProvisioning } from "../../shell/provisioning";
import { useStrings } from "../../shell/strings";
import { ProvisioningContent } from "./ProvisioningContent";

/** Standalone story adapter over the window's one provisioning store/body. */
export function ProvisioningPanel(
  props: ComponentProps<typeof ProvisioningContent>,
) {
  const t = useStrings();
  const store = useProvisioning();
  const content = useRef<HTMLDivElement>(null);
  return (
    <Dialog
      open={store.panel.open}
      onOpenChange={(open) => !open && store.close()}
    >
      <DialogContent
        ref={content}
        placement="top"
        closeLabel={t("desktop.setup.close")}
        className="setup-dialog overflow-y-auto"
        onOpenAutoFocus={(event) => {
          if (!store.panel.takeFocus) {
            event.preventDefault();
            return;
          }
          if (store.panel.focus === null) return;
          const target = content.current?.querySelector<HTMLElement>(
            `[data-setup-element="${CSS.escape(store.panel.focus)}"] button, [data-setup-row="${CSS.escape(store.panel.focus)}"] button`,
          );
          if (target) {
            event.preventDefault();
            target.focus();
          }
        }}
      >
        <DialogHeader>
          <DialogTitle>{t("desktop.setup.title")}</DialogTitle>
        </DialogHeader>
        <ProvisioningContent {...props} />
      </DialogContent>
    </Dialog>
  );
}
