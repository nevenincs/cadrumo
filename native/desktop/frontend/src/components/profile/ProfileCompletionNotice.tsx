import { useId, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { formatViewLink } from "../../shell/navigation/links";
import { NAVIGATION } from "../../shell/navigation/projection";
import { useStrings } from "../../shell/strings";
import type { UserProfile } from "../../shell/userProfile";

/** One sentence a served surface says about the profile, with the profile
 * field whose answer settles it where one does. */
export type ProfileEvidence = { text: string; path: string | null };

/** The profile's own completion state and independently reported calendar
 * evidence, kept compact until the person asks to read the details.
 * `evidence` is the calendar's own sentences about what it had to assume,
 * each opening its field where the calendar names one; `missingPaths` the
 * profile facts a served surface still waits for, named with the profile's
 * own missing details in one list. */
export function ProfileCompletionNotice({
  profile,
  evidence = [],
  missingPaths = [],
  onNavigate,
  actions = {},
  className,
}: {
  profile: UserProfile | null;
  evidence?: readonly ProfileEvidence[];
  missingPaths?: readonly string[];
  onNavigate?: (url: string) => void;
  /** Doors this surface can open, keyed by the catalogue action a served
   * notice names; a notice whose action has no door here shows text only. */
  actions?: Partial<Record<string, { label: string; run: () => void }>>;
  className?: string;
}) {
  const t = useStrings();
  const detailsId = useId();
  const [expanded, setExpanded] = useState(false);
  const incomplete = profile?.setup_state === "incomplete";
  const missing = new Set([
    ...(profile?.missing_required ?? []),
    ...missingPaths,
  ]);
  const attention = profile !== null && (!profile.valid || missing.size > 0);
  const profileAttention = attention || (profile?.notices.length ?? 0) > 0;
  // Each missing detail by its served path, so its link opens that field.
  const labels =
    profile?.sections.flatMap((section) =>
      section.fields
        .filter((field) => missing.has(field.path))
        .map((field) => ({ path: field.path, label: field.label })),
    ) ?? [];
  // A sentence links its field only where the profile shows that field.
  const shown = new Set(
    profile?.sections.flatMap((section) =>
      section.fields.map((field) => field.path),
    ) ?? [],
  );
  const messages = [
    ...new Map(
      [
        ...(profile?.notices.map((notice) => ({
          text: notice.message,
          path: null,
        })) ?? []),
        ...evidence.map(({ text, path }) => ({
          text,
          path: path !== null && shown.has(path) ? path : null,
        })),
      ].map((message) => [message.text, message] as const),
    ).values(),
  ];
  const offered = [
    ...new Set(
      (profile?.notices ?? []).flatMap((notice) =>
        notice.action ? [notice.action.action_id] : [],
      ),
    ),
  ].flatMap((id) => {
    const door = actions[id];
    return door ? [{ id, ...door }] : [];
  });
  if (!incomplete && !attention && messages.length === 0) return null;
  const hasDetails = labels.length > 0 || messages.length > 0;
  const href = formatViewLink(NAVIGATION, "profile");
  return (
    <Alert tone="warning" icon={<Icon name="alert" />} className={className}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-medium">
          {t(
            incomplete
              ? "desktop.profile.notice.incomplete"
              : profileAttention
                ? "desktop.profile.notice.attention"
                : "desktop.calendar.notice.attention",
          )}
        </span>
        {hasDetails && (
          <Button
            variant="link"
            className="min-h-control-xs"
            aria-expanded={expanded}
            aria-controls={expanded ? detailsId : undefined}
            onClick={() => setExpanded(!expanded)}
          >
            {t(
              expanded
                ? "desktop.profile.notice.hide_details"
                : "desktop.profile.notice.show_details",
            )}
          </Button>
        )}
        {offered.map((door) => (
          <Button
            key={door.id}
            variant="link"
            className="min-h-control-xs"
            onClick={door.run}
          >
            {door.label}
          </Button>
        ))}
        {onNavigate && (
          <Button variant="link" className="min-h-control-xs" asChild>
            <a
              href={href}
              onClick={(event) => {
                event.preventDefault();
                onNavigate(href);
              }}
              onAuxClick={(event) => event.preventDefault()}
            >
              {t("desktop.profile.notice.open_profile")}
            </a>
          </Button>
        )}
      </div>
      {hasDetails && expanded && (
        <div id={detailsId} className="mt-1 grid gap-1 text-sm">
          {labels.length > 0 && (
            <div>
              <p>{t("desktop.profile.notice.missing_fields")}</p>
              <ul className="list-inside list-disc">
                {labels.map(({ path, label }) => (
                  <li key={path}>
                    {onNavigate ? (
                      <FieldLink
                        path={path}
                        label={label}
                        onNavigate={onNavigate}
                      />
                    ) : (
                      label
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {messages.length > 0 && (
            <ul className="grid gap-0.5">
              {messages.map(({ text, path }) => (
                <li key={text}>
                  {path !== null && onNavigate ? (
                    <FieldLink
                      path={path}
                      label={text}
                      onNavigate={onNavigate}
                      sentence
                    />
                  ) : (
                    text
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Alert>
  );
}

/** A missing detail named as a link that opens the profile at that field.
 * A `sentence` already says what it is about, so it is its own name. */
function FieldLink({
  path,
  label,
  onNavigate,
  sentence = false,
}: {
  path: string;
  label: string;
  onNavigate: (url: string) => void;
  sentence?: boolean;
}) {
  const t = useStrings();
  const href = formatViewLink(NAVIGATION, "profile", { field: path });
  return (
    <a
      href={href}
      data-profile-field={path}
      aria-label={
        sentence
          ? undefined
          : t("desktop.profile.notice.open_field", { field: label })
      }
      className="underline underline-offset-2 hover:text-foreground focus-visible:outline-(length:--focus-ring) focus-visible:outline-offset-(length:--focus-ring) focus-visible:outline-solid"
      onClick={(event) => {
        event.preventDefault();
        onNavigate(href);
      }}
      onAuxClick={(event) => event.preventDefault()}
    >
      {label}
    </a>
  );
}
