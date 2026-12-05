import * as React from "react";
import { cn } from "@/components/ui/cn";
import { inputVariants } from "@/components/ui/input";
import { Icon } from "@/components/ui/icon";

/**
 * The platform's own select, drawn like the other fields. Its list is the
 * operating system's, so it works by keyboard, touch and screen reader as
 * every other select on the machine does.
 */
function NativeSelect({
  className,
  controlSize = "md",
  ...props
}: Omit<React.ComponentProps<"select">, "size"> & {
  controlSize?: "sm" | "md";
}) {
  return (
    <div
      data-slot="native-select-wrapper"
      className="group/native-select relative min-w-0"
    >
      <select
        data-slot="native-select"
        className={cn(
          inputVariants({ controlSize }),
          "cursor-pointer appearance-none pe-7 enabled:hover:bg-accent",
          className,
        )}
        {...props}
      />
      <Icon
        name="chevronDown"
        size="xs"
        className="pointer-events-none absolute end-2 top-1/2 -translate-y-1/2 text-muted-foreground group-has-disabled/native-select:opacity-50"
      />
    </div>
  );
}

export { NativeSelect };
