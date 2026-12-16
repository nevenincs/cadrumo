import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { cn } from "@/components/ui/cn";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import type { AeatSyncPort, AeatSyncStart } from "../../shell/aeatSync";
import type { AeatSyncPreparePort } from "../../shell/aeatSyncPrepare";
import { censoRequirementKeys, type CensoPort } from "../../shell/profileCenso";
import type {
  AeatSyncBringArea,
  AeatSyncScope,
} from "../../shell/aeatSyncContract";
import { useStrings } from "../../shell/strings";
import type { AeatSyncPreselect } from "../../shell/useAeatSyncAsk";
import { ProfileFloater, type FloaterMessage } from "../profile/ProfileEditor";
import { AeatSyncFlow } from "./AeatSyncFlow";

/** What the person chose: a queue over the chosen areas, or the whole
 * history in one step. */
export type AeatSyncChoice =
  { kind: "queue"; request: AeatSyncStart } | { kind: "whole" };

type Read =
  | { kind: "loading" }
  | { kind: "failed" }
  | { kind: "served"; scope: AeatSyncScope };

/** Where the census's own readiness check stands. `open` is no check to
 * make; a census the check refused, or could not make, is not brought. */
type CensusCheck =
  | { kind: "open" }
  | { kind: "reading" }
  | { kind: "refused"; reasons: string[] }
  | { kind: "failed" };

// The panel keeps one height whatever it holds, so choosing, checking and
// signing in never move its header or its actions.
const PANEL =
  "w-dialog-md h-[min(var(--aeat-sync-panel-h),calc(100dvh-2*var(--overlay-top)))]";

/**
 * One group of choices under its heading, with Select all and Select none
 * beside it. A `bounded` group lists its items in aligned columns and scrolls
 * inside its own height, so a long list of years never grows the panel.
 */
function ChoiceGroup<T extends string>({
  heading,
  items,
  chosen,
  columns,
  bounded = false,
  disabled = false,
  onChange,
}: {
  heading: string;
  /** A `held` item cannot be chosen: it stays unchosen and Select all
   * passes it over. */
  items: { key: T; label: string; held?: boolean }[];
  chosen: ReadonlySet<T>;
  /** The least width of a column, as a Tailwind arbitrary value. */
  columns: string;
  bounded?: boolean;
  disabled?: boolean;
  onChange(next: Set<T>): void;
}) {
  const t = useStrings();
  const id = useId();
  const open = items.filter((item) => !item.held);
  const all = open.every((item) => chosen.has(item.key));
  const none = items.every((item) => !chosen.has(item.key));
  return (
    <fieldset
      aria-labelledby={id}
      disabled={disabled}
      className="aeat-sync-group grid min-w-0 gap-1.5 disabled:opacity-60"
    >
      <div className="flex h-control-xs items-center justify-between gap-2">
        <span
          id={id}
          className="min-w-0 flex-1 truncate text-sm font-medium text-foreground"
        >
          {heading}
        </span>
        <span className="flex shrink-0 items-center gap-1">
          <Button
            size="xs"
            variant="ghost"
            className="aeat-sync-all"
            disabled={all}
            onClick={() => onChange(new Set(open.map((item) => item.key)))}
          >
            {t("desktop.aeat_sync.choose.all")}
          </Button>
          <Button
            size="xs"
            variant="ghost"
            className="aeat-sync-none"
            disabled={none}
            onClick={() => onChange(new Set())}
          >
            {t("desktop.aeat_sync.choose.clear")}
          </Button>
        </span>
      </div>
      <ul
        className={cn(
          "grid gap-x-4",
          columns,
          bounded &&
            "max-h-[calc(4*var(--spacing-control-xs))] overflow-y-auto rounded-md border px-2",
        )}
      >
        {items.map((item) => (
          <li key={item.key} className="min-w-0">
            <label className="flex h-control-xs items-center gap-2 text-sm text-foreground">
              <Checkbox
                checked={chosen.has(item.key)}
                disabled={item.held}
                onChange={(event) => {
                  const next = new Set(chosen);
                  if (event.target.checked) next.add(item.key);
                  else next.delete(item.key);
                  onChange(next);
                }}
              />
              <span className="truncate">{item.label}</span>
            </label>
          </li>
        ))}
      </ul>
    </fieldset>
  );
}

/**
 * The one place that asks what to get from the AEAT: which kinds of data,
 * and for filed declarations which years and modelos, or the whole history
 * in one step. It opens with `preselect` chosen (everything served when
 * absent). Getting the data first checks AEAT access and signs in, here in
 * the panel's own body, and only then calls `onChoose`; without `prepare`
 * it calls `onChoose` at once. The host serves what can be chosen; this only
 * lists it and sends back the keys it was served. Where the choices cannot
 * be read, the areas asked for are brought in full. The census is chosen
 * only once its own readiness check passes: a census the check refuses is
 * left out, with the check's words, so no update begins its pull.
 */
export function AeatSyncPanel({
  port,
  prepare,
  censo,
  profile,
  offered,
  preselect,
  locale,
  onOpenAccess,
  onChoose,
  onClose,
}: {
  port: AeatSyncPort;
  prepare?: AeatSyncPreparePort;
  /** The census's readiness check; absent, the census is offered as any
   * other area. */
  censo?: CensoPort;
  profile: string;
  /** The areas the overview offers to bring, for when no scope is read. */
  offered: readonly AeatSyncBringArea[];
  preselect?: AeatSyncPreselect;
  locale: string;
  /** Opens the existing AEAT access editor in the profile. */
  onOpenAccess(): void;
  onChoose(choice: AeatSyncChoice): void;
  onClose(): void;
}) {
  const t = useStrings();
  const [read, setRead] = useState<Read>({ kind: "loading" });
  const [areas, setAreas] = useState<Set<AeatSyncBringArea>>(new Set());
  const [years, setYears] = useState<Set<string>>(new Set());
  const [forms, setForms] = useState<Set<string>>(new Set());
  const [whole, setWhole] = useState(false);
  const [checking, setChecking] = useState(false);
  const wanted = useRef<AeatSyncChoice>({
    kind: "queue",
    request: { areas: [] },
  });
  // The first choice is made once, from what was served: a later render
  // never puts back what the person took away.
  const [initial] = useState(preselect);
  const checksCensus = !!censo && offered.includes("census");
  const [census, setCensus] = useState<CensusCheck>(
    checksCensus ? { kind: "reading" } : { kind: "open" },
  );
  useEffect(() => {
    if (!censo || !checksCensus) return;
    let alive = true;
    censo.readiness(profile).then(
      (readiness) => {
        if (!alive) return;
        setCensus(
          readiness.ready
            ? { kind: "open" }
            : {
                kind: "refused",
                reasons: readiness.requirements
                  .filter((item) => !item.satisfied)
                  .map((item) => item.reason),
              },
        );
      },
      () => {
        if (alive) setCensus({ kind: "failed" });
      },
    );
    return () => {
      alive = false;
    };
  }, [censo, checksCensus, profile]);
  const censusHeld = census.kind === "refused" || census.kind === "failed";
  const open = (area: AeatSyncBringArea) => area !== "census" || !censusHeld;
  // What is chosen, without a census its check refused.
  const chosenAreas = censusHeld ? new Set([...areas].filter(open)) : areas;
  useEffect(() => {
    let alive = true;
    port.scope(profile).then(
      (scope) => {
        if (!alive) return;
        setRead({ kind: "served", scope });
        setAreas(
          new Set(
            initial
              ? scope.areas.filter((area) => initial.areas.includes(area))
              : scope.areas,
          ),
        );
        setYears(
          new Set(
            scope.filed.years
              .filter((year) => initial?.years?.includes(year.year) ?? true)
              .map((year) => year.key),
          ),
        );
        setForms(
          new Set(
            scope.filed.forms
              .filter((form) => initial?.forms?.includes(form.form) ?? true)
              .map((form) => form.key),
          ),
        );
      },
      () => {
        if (alive) setRead({ kind: "failed" });
      },
    );
    return () => {
      alive = false;
    };
  }, [port, profile, initial]);

  const scope = read.kind === "served" ? read.scope : null;
  const filedChosen = scope !== null && chosenAreas.has("filed");
  // Without both years and modelos served, filed declarations are read as
  // they always were, with nothing to choose.
  const choosable =
    scope !== null &&
    scope.filed.years.length > 0 &&
    scope.filed.forms.length > 0;
  // Unread choices bring the areas asked for, or all the overview offers;
  // a census asked for alone that its check refused brings nothing.
  const unread = (): AeatSyncBringArea[] => {
    const pool = offered.filter(open);
    if (!initial) return pool;
    const asked = pool.filter((area) => initial.areas.includes(area));
    if (asked.length > 0) return asked;
    return initial.areas.some((area) => offered.includes(area)) ? [] : pool;
  };
  const nothing =
    !whole &&
    (scope !== null
      ? chosenAreas.size === 0 ||
        (filedChosen && choosable && (years.size === 0 || forms.size === 0))
      : read.kind === "failed" && unread().length === 0);
  // The census is chosen and its check has not answered yet.
  const waiting =
    !whole &&
    census.kind === "reading" &&
    (scope !== null ? chosenAreas.has("census") : unread().includes("census"));

  const choice = (): AeatSyncChoice => {
    if (whole) return { kind: "whole" };
    if (!scope) return { kind: "queue", request: { areas: unread() } };
    const chosen = scope.areas.filter((area) => chosenAreas.has(area));
    const every =
      years.size === scope.filed.years.length &&
      forms.size === scope.filed.forms.length;
    // Nothing left out asks for exactly what the overview offers.
    if (every && chosen.length === scope.areas.length)
      return { kind: "queue", request: { areas: [...offered] } };
    // Every year and modelo chosen is the full default, which also reads
    // what AEAT lists beyond the modelos served here.
    const filed =
      filedChosen && choosable && !every
        ? {
            years: scope.filed.years
              .filter((year) => years.has(year.key))
              .map((year) => year.key),
            forms: scope.filed.forms
              .filter((form) => forms.has(form.key))
              .map((form) => form.key),
          }
        : undefined;
    return {
      kind: "queue",
      request: filed ? { areas: chosen, filed } : { areas: chosen },
    };
  };
  const submit = () => {
    if (read.kind === "loading" || nothing || waiting || checking) return;
    wanted.current = choice();
    if (prepare) setChecking(true);
    else onChoose(wanted.current);
  };
  const ready = useCallback(() => onChoose(wanted.current), [onChoose]);
  const back = useCallback(() => setChecking(false), []);

  let message: FloaterMessage | null = null;
  // A census its check refused says why, in the check's own words, in the
  // footer's reserved place.
  if (!checking && !whole && censusHeld)
    message = {
      tone: "warning",
      text: [
        t("desktop.profile.censo.blocked"),
        ...(census.kind === "refused" && census.reasons.length > 0
          ? census.reasons
          : ["unavailable"]
        ).map((reason) =>
          t(
            censoRequirementKeys[reason as keyof typeof censoRequirementKeys] ??
              "auth.sync.requirement.unavailable",
          ),
        ),
      ].join(" "),
    };
  else if (!checking && read.kind === "failed")
    message = {
      tone: "warning",
      text: t("desktop.aeat_sync.choose.unavailable"),
    };
  else if (!checking && nothing)
    message = { tone: "warning", text: t("desktop.aeat_sync.choose.none") };

  return (
    <ProfileFloater
      title={t("desktop.aeat_sync.get")}
      description={t("desktop.aeat_sync.confirm")}
      width={cn("aeat-sync-panel", PANEL)}
      busy={false}
      message={message}
      onClose={onClose}
      onSubmit={submit}
      actions={
        <>
          <Button variant="outline" onClick={onClose}>
            {t("desktop.aeat_sync.before.cancel")}
          </Button>
          <Button
            type="submit"
            className="aeat-sync-confirm"
            pending={checking}
            disabled={read.kind === "loading" || nothing || waiting}
          >
            {!checking && <Icon name="sync" size="xs" />}
            {t("desktop.aeat_sync.get")}
          </Button>
        </>
      }
    >
      {checking && prepare ? (
        <div className="aeat-sync-checks grid content-start gap-3">
          <AeatSyncFlow
            port={prepare}
            locale={locale}
            onReady={ready}
            onClose={back}
            onOpenAccess={onOpenAccess}
          />
        </div>
      ) : (
        <div className="aeat-sync-choice grid content-start gap-4">
          {read.kind === "loading" && (
            <div
              role="status"
              className="flex items-center gap-2 text-muted-foreground"
            >
              <Spinner />
              {t("desktop.aeat_sync.loading")}
            </div>
          )}
          {scope && (
            <ChoiceGroup
              heading={t("desktop.aeat_sync.choose.areas")}
              items={scope.areas.map((area) => ({
                key: area,
                label: t(`desktop.aeat_sync.area.${area}.name`),
                held: !open(area),
              }))}
              chosen={chosenAreas}
              columns="grid-cols-[repeat(auto-fill,minmax(var(--aeat-sync-area-min),1fr))]"
              disabled={whole}
              onChange={setAreas}
            />
          )}
          {scope && choosable && (
            <>
              <ChoiceGroup
                heading={t("desktop.aeat_sync.choose.years")}
                items={scope.filed.years.map((year) => ({
                  key: year.key,
                  label: String(year.year),
                }))}
                chosen={years}
                columns="grid-cols-[repeat(auto-fill,minmax(var(--aeat-sync-year-min),1fr))]"
                bounded
                disabled={whole || !filedChosen}
                onChange={setYears}
              />
              <ChoiceGroup
                heading={t("desktop.aeat_sync.choose.forms")}
                items={scope.filed.forms.map((form) => ({
                  key: form.key,
                  label: t("desktop.aeat_sync.choose.form", {
                    form: form.form,
                  }),
                }))}
                chosen={forms}
                columns="grid-cols-[repeat(auto-fill,minmax(var(--aeat-sync-form-min),1fr))]"
                bounded
                disabled={whole || !filedChosen}
                onChange={setForms}
              />
            </>
          )}
          <label className="aeat-sync-whole flex items-start gap-2 rounded-md border p-3 text-sm text-foreground">
            <Checkbox
              className="mt-0.5"
              checked={whole}
              onChange={(event) => setWhole(event.target.checked)}
            />
            <span className="grid gap-0.5">
              <span className="font-medium">
                {t("desktop.aeat_sync.whole.action")}
              </span>
              <span className="text-muted-foreground">
                {t("desktop.aeat_sync.whole.confirm")}
              </span>
            </span>
          </label>
        </div>
      )}
    </ProfileFloater>
  );
}
