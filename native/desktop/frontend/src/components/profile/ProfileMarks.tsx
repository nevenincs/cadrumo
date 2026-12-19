import type { ReactNode } from "react";
import { Icon } from "@/components/ui/icon";
import { useStrings } from "../../shell/strings";

/** The mark of a required detail or section, said in words to a reader. It
 * looks the same filled or not: what is still missing is said by `Missing`. */
export function RequiredMark() {
  const t = useStrings();
  return (
    <>
      <span aria-hidden="true" className="font-semibold text-muted-foreground">
        {" "}
        *
      </span>
      <span className="sr-only"> ({t("desktop.profile.required")})</span>
    </>
  );
}

/** A detail with no value. */
export function Unset() {
  const t = useStrings();
  return (
    <span className="text-faint" title={t("desktop.profile.not_set")}>
      –<span className="sr-only">{t("desktop.profile.not_set")}</span>
    </span>
  );
}

/** A required detail with no value: the warning a scanning eye stops at. It
 * takes one line, as a value does, so filling it in moves nothing. */
export function Missing({ children }: { children?: ReactNode }) {
  const t = useStrings();
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5 font-medium text-foreground">
      <Icon name="alert" size="xs" className="shrink-0 text-warning" />
      <span className="min-w-0 break-words">
        {children ?? t("desktop.profile.missing")}
      </span>
    </span>
  );
}
