import { useId, type ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { useStrings } from "../../../shell/strings";

/**
 * What is said about the whole form, away from its pages: one control in the
 * form's toolbar, counting what it holds, opens the notes over the pages on
 * demand. The pages keep the whole height of the view. The notes are titled
 * and say what they hold in one line, and scroll on their own when they run
 * longer than the window.
 */
export function FormNotes({
  count,
  children,
}: {
  /** How many statements and earlier-return figures the notes hold. */
  count: number;
  children: ReactNode;
}) {
  const t = useStrings();
  const titleId = useId();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          size="sm"
          variant="ghost"
          className="shrink-0"
          data-form-notes-door=""
        >
          <Icon name="bookmark" size="xs" />
          {/* A narrow toolbar draws the control's icon and count; its words
              stay in its name, which is what is drawn followed by the count. */}
          <span className="sr-only @3xl/toolbar:not-sr-only">
            {t("desktop.modelo.band.label")}
          </span>
          <Badge variant="neutral">{count}</Badge>
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="end"
        aria-labelledby={titleId}
        data-form-notes=""
        className="flex w-160 flex-col"
      >
        <div className="flex flex-col gap-0.5 border-b border-border pb-2">
          <p id={titleId} className="text-sm font-semibold">
            {t("desktop.modelo.band.label")}
          </p>
          <p className="text-sm text-muted-foreground">
            {t("desktop.modelo.band.lead")}
          </p>
        </div>
        {children}
      </PopoverContent>
    </Popover>
  );
}
