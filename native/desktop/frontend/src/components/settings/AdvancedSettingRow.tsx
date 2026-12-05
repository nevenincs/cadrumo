import { useId, useState, type ComponentProps, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { useStrings } from "../../shell/strings";

export function AdvancedSettingRow({
  label,
  actions,
  help,
  children,
  ...props
}: ComponentProps<"li"> & {
  label: string;
  actions: ReactNode;
  help?: ReactNode;
  children?: ReactNode;
}) {
  const heading = useId();
  return (
    <li
      aria-labelledby={heading}
      className="grid min-w-0 gap-2 rounded-lg bg-accent p-3"
      {...props}
    >
      <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-3">
        <h4 id={heading} className="min-w-0 font-medium wrap-anywhere">
          {label}
        </h4>
        <div className="flex max-w-full flex-wrap items-center gap-1">
          {help && (
            <AdvancedSettingHelp label={label}>{help}</AdvancedSettingHelp>
          )}
          {actions}
        </div>
      </div>
      {children}
    </li>
  );
}

export function AdvancedSettingHelp({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  const t = useStrings();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={t("desktop.settings.action_help", { name: label })}
        >
          <Icon name="info" />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="end"
        aria-label={label}
        className="w-field text-sm wrap-anywhere"
      >
        {children}
      </PopoverContent>
    </Popover>
  );
}

export function DangerSettingButton({
  label,
  name = label,
  warning,
  disabled,
  pending,
  item,
  onConfirm,
  confirmLabel,
  actionProps,
}: {
  label: string;
  name?: string;
  warning: string;
  disabled?: boolean;
  pending?: boolean;
  item?: string;
  onConfirm: () => void;
  confirmLabel?: string;
  actionProps?: {
    "data-settings-focus"?: boolean;
    "data-installation-act"?: string;
    "data-installation-run"?: boolean;
  };
}) {
  const t = useStrings();
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          variant="destructive"
          size="sm"
          aria-label={name}
          data-settings-item={item}
          {...actionProps}
          disabled={disabled}
          pending={pending}
          className="h-auto min-h-control-sm max-w-full py-1 text-left whitespace-normal wrap-anywhere"
        >
          {label}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" aria-label={name} className="w-field">
        <div className="grid gap-3 text-sm">
          <p>{warning}</p>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="destructive"
              size="sm"
              disabled={disabled}
              onClick={() => {
                setOpen(false);
                onConfirm();
              }}
            >
              {confirmLabel ?? t("desktop.setup.remove_confirm_yes")}
            </Button>
            <Button variant="outline" size="sm" onClick={() => setOpen(false)}>
              {t("desktop.setup.remove_keep")}
            </Button>
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}
