import type { ReactNode } from "react";
import { cn } from "@/components/ui/cn";
import { Icon, type IconName } from "@/components/ui/icon";
import { Progress } from "@/components/ui/progress";
import { initials, shownValue } from "../../shell/profileRows";
import { useStrings } from "../../shell/strings";
import type { ProfileField } from "../../shell/userProfile";
import { Unset } from "./ProfileMarks";

/** Who the profile is, its key details, how complete it is, and the page's
 * controls. Its height never changes with what the profile says: the facts
 * keep one line, and before the profile is read its lines are held empty.
 * What needs the person's attention is said in the page's status pane. */
export function ProfileSummaryHeader({
  name,
  full,
  facts,
  missing,
  filled,
  total,
  actions,
}: {
  /** Null until the profile is read. */
  name: string | null;
  full: boolean;
  /** Icon, field and, where it differs from the field's, the value shown. */
  facts: [IconName, ProfileField | undefined, string?][];
  missing: Set<string>;
  filled: number;
  total: number;
  actions: ReactNode;
}) {
  const t = useStrings();
  const pending = name === null;
  const letters = initials(name ?? "");
  return (
    <header
      className={cn(
        "flex items-start gap-3 border-b px-4",
        full ? "gap-4 py-4" : "py-3",
      )}
    >
      <div
        aria-hidden="true"
        className={cn(
          "flex shrink-0 items-center justify-center rounded-full border border-border-strong bg-secondary font-semibold text-foreground select-none",
          full ? "size-16 text-lg" : "size-10 text-base",
        )}
      >
        {letters ||
          (!pending && <Icon name="person" size={full ? "lg" : "md"} />)}
      </div>
      <div className="min-w-0 flex-1">
        <h3
          className={cn(
            "truncate font-semibold text-foreground",
            full ? "text-lg" : "text-md",
          )}
        >
          {pending ? "\u00a0" : name || t("desktop.profile.unnamed")}
        </h3>
        <dl
          className={cn(
            "mt-0.5 flex min-h-lh min-w-0 gap-x-4 overflow-hidden text-sm text-muted-foreground",
            !full && "gap-x-3",
          )}
        >
          {facts.map(([icon, field, shown], at) => {
            if (!field) return null;
            const value = shown || shownValue(field);
            if (!full && at >= 2 && !value) return null;
            return (
              <div
                key={field.path}
                className="flex min-w-0 items-center gap-1.5"
                title={field.label}
              >
                <dt className="flex items-center">
                  <Icon name={icon} />
                  <span className="sr-only">{field.label}</span>
                </dt>
                <dd className="min-w-0 truncate text-foreground">
                  {value ||
                    (missing.has(field.path) ? (
                      <span className="font-medium italic">
                        {t("desktop.profile.missing")}
                      </span>
                    ) : (
                      <Unset />
                    ))}
                </dd>
              </div>
            );
          })}
        </dl>
        <div
          className={cn(
            "mt-2 flex items-center gap-x-3 text-xs text-muted-foreground",
            pending && "invisible",
          )}
        >
          <span className="flex items-center gap-2">
            <Progress
              value={filled}
              max={total || 1}
              aria-label={t("desktop.profile.progress", { filled, total })}
              className="w-24 text-foreground"
            />
            <span className="tabular-nums">
              {t("desktop.profile.progress", { filled, total })}
            </span>
          </span>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1">{actions}</div>
    </header>
  );
}
