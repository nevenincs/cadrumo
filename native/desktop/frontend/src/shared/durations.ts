/** A length of time in words, in whole hours where it is some, else in
 * minutes, such as "4 hours" or "15 minutes". */
export function formatMinutes(
  locale: string | undefined,
  minutes: number,
): string {
  const hours = minutes >= 60 && minutes % 60 === 0;
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit: hours ? "hour" : "minute",
    unitDisplay: "long",
  }).format(hours ? minutes / 60 : minutes);
}

/** The time left until an instant as minutes and seconds, never below none. */
export function formatCountdown(until: number, now: number): string {
  const seconds = Math.max(0, Math.ceil((until - now) / 1_000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
