import { Alert } from "@/components/ui/alert";
import { Icon } from "@/components/ui/icon";
import type { OverviewCalendarSupport } from "../../shell/calendarContract";
import { useStrings } from "../../shell/strings";

/**
 * A line above rows that are shown but not all filing-grade: every year is
 * answered, and those outside the declared span are projected from the
 * nearest edition. Nothing for a supported read or one that says nothing.
 */
export function CalendarSupportNote({
  support,
}: {
  support: OverviewCalendarSupport | null | undefined;
}) {
  const t = useStrings();
  if (!support) return null;
  if (support.state === "projected")
    return (
      <Alert
        data-calendar-support="projected"
        icon={<Icon name="info" />}
        className="mx-4 mt-3 w-auto"
      >
        {t("desktop.calendar.support_projected", { horizon: support.horizon })}
      </Alert>
    );
  return null;
}
