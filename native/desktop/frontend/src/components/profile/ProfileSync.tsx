import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import { Spinner } from "@/components/ui/spinner";
import { AeatSyncButton } from "../aeatSync/AeatSyncButton";
import {
  censoRequirementKeys,
  type useCensoSync,
} from "../../shell/profileCenso";
import { useStrings } from "../../shell/strings";
import type { AeatSyncPreselect } from "../../shell/useAeatSyncAsk";

// The census is got from the AEAT like any other data: through the one AEAT
// sync panel, with the census chosen.
const CENSUS: AeatSyncPreselect = { areas: ["census"] };

/**
 * The census from the AEAT as a block of the profile: what getting it still
 * needs, the read in progress, and its review, whose values are shown on the
 * details they would change and listed together in the review dialog. The
 * review is answered as a whole. Getting the census is the one AEAT sync
 * button, which opens the one AEAT sync panel with the census chosen.
 */
export function ProfileSync({
  sync,
  compact,
  onSetup,
  onReview,
  onGet,
}: {
  sync: ReturnType<typeof useCensoSync>;
  compact: boolean;
  /** Opens the one AEAT access configurator, which asks for everything the
   * requirements say is missing, the NIF/NIE included. */
  onSetup(): void;
  onReview(): void;
  /** Opens the AEAT sync panel with what the button chose; absent where the
   * window offers no AEAT sync, which leaves the census without a button. */
  onGet?: (preselect: AeatSyncPreselect | undefined) => void;
}) {
  const t = useStrings();
  const { readiness, snapshot, busy, error, uncertain } = sync;
  const stop = snapshot?.can_cancel && (
    <Button
      size="xs"
      variant="outline"
      disabled={busy}
      onClick={() => void sync.answer("cancel")}
    >
      {t("desktop.profile.censo.cancel")}
    </Button>
  );
  const pull = onGet && (
    <AeatSyncButton
      preselect={CENSUS}
      name={t("desktop.aeat_sync.area.census.name")}
      disabled={busy || uncertain || sync.recovering}
      onAsk={onGet}
    />
  );
  let glyph: ReactNode = <Icon name="sync" />;
  let status: ReactNode;
  let actions: ReactNode = null;
  if (error || snapshot?.state === "unknown") {
    glyph = <Icon name="alert" />;
    status = t(
      uncertain && !snapshot
        ? "desktop.profile.censo.unknown_start"
        : uncertain || snapshot?.state === "unknown"
          ? "desktop.profile.censo.unknown"
          : error === "profile_mismatch"
            ? "desktop.profile.censo.profile_mismatch"
            : error === "subject_busy"
              ? "desktop.profile.censo.subject_busy"
              : error === "refused"
                ? "desktop.profile.censo.refused"
                : error === "conflict"
                  ? "desktop.profile.censo.conflict"
                  : error === "not_signed_in" ||
                      error === "authentication_required" ||
                      error === "session_inactive" ||
                      error === "session_expired"
                    ? "desktop.profile.censo.session"
                    : "desktop.profile.censo.unavailable",
    );
    if (
      error &&
      [
        "profile_mismatch",
        "subject_busy",
        "authentication_required",
        "session_inactive",
        "session_expired",
      ].includes(error)
    ) {
      status = (
        <span>
          {status} ({error})
        </span>
      );
    }
    actions = (
      <Button size="xs" variant="outline" disabled={busy} onClick={sync.retry}>
        {t("desktop.profile.refresh")}
      </Button>
    );
  } else if (!snapshot) {
    if (!readiness) {
      glyph = <Spinner />;
      status = t("desktop.profile.censo.checking");
    } else if (!readiness.ready) {
      glyph = <Icon name="alert" />;
      const missing = readiness.requirements.filter((item) => !item.satisfied);
      status = (
        <span className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
          <span>{t("desktop.profile.censo.blocked")}</span>
          {missing.map((item) => (
            <span
              key={`${item.field}:${item.reason}`}
              className="inline-flex items-center gap-1"
            >
              <Icon name="close" size="xs" />
              {t(
                censoRequirementKeys[
                  item.reason as keyof typeof censoRequirementKeys
                ] ?? "auth.sync.requirement.unavailable",
              )}
            </span>
          ))}
        </span>
      );
      actions = (
        <Button size="xs" variant="outline" onClick={onSetup}>
          {t("desktop.profile.censo.setup")}
        </Button>
      );
    } else {
      status = t("desktop.profile.censo.ready");
      actions = pull;
    }
  } else
    switch (snapshot.state) {
      case "reading":
        glyph = <Spinner />;
        status = t("desktop.profile.censo.reading");
        actions = stop;
        break;
      case "device":
        glyph = <Icon name="device" />;
        status = (
          <span className="font-medium">
            {t("desktop.profile.censo.device")}
          </span>
        );
        actions = stop;
        break;
      case "review":
        glyph = <Icon name="selectAll" />;
        status = (
          <span>
            <button
              type="button"
              className="cursor-pointer font-medium underline underline-offset-2"
              onClick={onReview}
            >
              {t("desktop.profile.censo.review_count", {
                count: snapshot.fields.filter(
                  (field) => field.incoming !== null,
                ).length,
              })}
            </button>
            {!compact && (
              <span className="ml-2 text-muted-foreground">
                {t("desktop.profile.censo.review_hint")}
              </span>
            )}
          </span>
        );
        actions = (
          <>
            <Button
              size="xs"
              variant="outline"
              disabled={busy}
              onClick={() => void sync.answer("reject")}
            >
              {t("desktop.profile.censo.reject")}
            </Button>
            <Button
              size="xs"
              disabled={busy}
              onClick={() => void sync.answer("apply")}
            >
              {busy && <Spinner />}
              {t("desktop.profile.censo.apply")}
            </Button>
          </>
        );
        break;
      case "done":
        glyph = <Icon name="tick" />;
        status = t("desktop.profile.censo.done");
        actions = (
          <IconButton
            size="xs"
            variant="ghost"
            label={t("desktop.profile.dismiss")}
            onClick={sync.dismiss}
          >
            <Icon name="close" size="xs" />
          </IconButton>
        );
        break;
      case "stopped":
        glyph = <Icon name="alert" />;
        status = t("desktop.profile.censo.stopped");
        actions = pull;
        break;
      case "failed":
        glyph = <Icon name="alert" />;
        status = t("desktop.profile.censo.failed");
        actions = pull;
        break;
    }
  return (
    <div
      role="region"
      aria-label={t("desktop.profile.censo.band")}
      className={cn(
        "grid gap-1.5 rounded-md border bg-card p-3 text-sm",
        snapshot?.state === "review" && "border-foreground",
      )}
    >
      <span className="flex items-center gap-2 font-semibold text-foreground">
        {glyph}
        {t("desktop.profile.censo.band")}
      </span>
      <span role="status" className="min-w-0 text-foreground">
        {status}
      </span>
      {actions && (
        <span className="flex flex-wrap items-center gap-1.5">{actions}</span>
      )}
    </div>
  );
}
