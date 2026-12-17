import type { OverviewCalendarSupport } from "../../shell/calendarContract";
import type { FilingCalendarServed } from "../../shell/calendarContract";
import { fixtureYear } from "../fixtureDates";
import { FIXTURE_CALENDAR } from "./calendar";

// The fixture calendar served under each filing-year envelope state the
// product reports. The bounds stand a whole number of years from the
// fixture's horizon. Every year is answered, so each shape carries rows.

const support = (
  state: OverviewCalendarSupport["state"],
  bounds: Pick<OverviewCalendarSupport, "floor" | "horizon" | "hard_ceiling">,
): OverviewCalendarSupport => ({ ...bounds, state });

/** Years the envelope reaches back from the fixture's year. */
const BACK = 2;

/** The envelope the supported and projected shapes are served under. */
export const SUPPORT_OPEN: Pick<
  OverviewCalendarSupport,
  "floor" | "horizon" | "hard_ceiling"
> = { floor: fixtureYear - BACK, horizon: fixtureYear, hard_ceiling: null };

export const SUPPORTED_CALENDAR: FilingCalendarServed = {
  ...FIXTURE_CALENDAR,
  support: support("supported", SUPPORT_OPEN),
};

/** The bounds a projected read serves: the horizon stands behind the day. */
export const SUPPORT_PROJECTED: Pick<
  OverviewCalendarSupport,
  "floor" | "horizon" | "hard_ceiling"
> = { ...SUPPORT_OPEN, horizon: fixtureYear - 1 };

export const PROJECTED_CALENDAR: FilingCalendarServed = {
  ...FIXTURE_CALENDAR,
  support: support("projected", SUPPORT_PROJECTED),
};
