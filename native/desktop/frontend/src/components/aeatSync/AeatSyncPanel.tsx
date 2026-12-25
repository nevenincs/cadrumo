import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/components/ui/cn";
import { Icon } from "@/components/ui/icon";
import { NativeSelect } from "@/components/ui/native-select";
import { Spinner } from "@/components/ui/spinner";
import { Switch } from "@/components/ui/switch";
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

/** One question of the panel: its label on the left, its controls on the
 * right, in a row of one fixed height whatever it holds. */
function Row({
  label,
  labelId,
  disabled = false,
  children,
}: {
  label: string;
  labelId: string;
  disabled?: boolean;
  children: ReactNode;
}) {
  return (
    <div
      role="group"
      aria-labelledby={labelId}
      aria-disabled={disabled || undefined}
      className="aeat-sync-row contents"
    >
      <span
        id={labelId}
        className={cn(
          "flex min-h-control-sm items-center text-sm font-medium text-foreground",
          disabled && "opacity-60",
        )}
      >
        {label}
      </span>
      <div className="flex min-h-control-sm min-w-0 items-center gap-2">
        {children}
      </div>
    </div>
  );
}

/** Choose all of a list, or none, at the end of its row. */
function AllNone({
  all,
  none,
  disabled,
  onAll,
  onNone,
}: {
  all: boolean;
  none: boolean;
  disabled: boolean;
  onAll(): void;
  onNone(): void;
}) {
  const t = useStrings();
  return (
    <span className="ms-auto flex shrink-0 items-center gap-1 self-start">
      <Button
        size="xs"
        variant="ghost"
        className="aeat-sync-all"
        disabled={disabled || all}
        onClick={onAll}
      >
        {t("desktop.aeat_sync.choose.all")}
      </Button>
      <Button
        size="xs"
        variant="ghost"
        className="aeat-sync-none"
        disabled={disabled || none}
        onClick={onNone}
      >
        {t("desktop.aeat_sync.choose.clear")}
      </Button>
    </span>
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
  resume = false,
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
  /** Opens on signing in again, for an update paused because its AEAT
   * session ended; `onChoose` then goes on with it. */
  resume?: boolean;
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
  const [checking, setChecking] = useState(resume);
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
  const back = useCallback(
    () => (resume ? onClose() : setChecking(false)),
    [resume, onClose],
  );

  // Years are one range, oldest first; the chosen years are the served ones
  // inside it.
  const sortedYears = [...(scope?.filed.years ?? [])].sort(
    (a, b) => a.year - b.year,
  );
  const chosenYears = sortedYears.filter((year) => years.has(year.key));
  const first = chosenYears.at(0);
  const last = chosenYears.at(-1);
  const range = first && last ? { from: first.year, to: last.year } : null;
  const pickRange = (from: number | undefined, to: number | undefined) => {
    const low = Math.min(from ?? to ?? 0, to ?? from ?? 0);
    const high = Math.max(from ?? to ?? 0, to ?? from ?? 0);
    setYears(
      new Set(
        sortedYears
          .filter((year) => year.year >= low && year.year <= high)
          .map((year) => year.key),
      ),
    );
  };
  const filedOff = whole || !filedChosen || !choosable;
  const allForms = scope !== null && forms.size === scope.filed.forms.length;
  const formsLabel = allForms
    ? t("desktop.aeat_sync.choose.forms_all")
    : t("desktop.aeat_sync.choose.forms_some", {
        count: forms.size,
        total: scope?.filed.forms.length ?? 0,
      });
  const ids = useId();

  let message: FloaterMessage | null = null;
  // Nothing chosen is why the download cannot start, so it is said first,
  // unless what is left out is the census alone.
  const unchosen =
    nothing && scope !== null && (chosenAreas.size > 0 || !areas.has("census"));
  // A census its check refused says why, in the check's own words, in the
  // footer's reserved place.
  if (!checking && !whole && censusHeld && !unchosen)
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
      title={t("desktop.aeat_sync.get_from")}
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
            {!checking && <Icon name="download" size="xs" />}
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
            reason={resume ? "session_ended" : "start"}
            onReady={ready}
            onClose={back}
            onOpenAccess={onOpenAccess}
          />
        </div>
      ) : (
        <div className="aeat-sync-choice grid grid-cols-[auto_minmax(0,1fr)] content-start items-start gap-x-4 gap-y-3">
          <Row
            label={t("desktop.aeat_sync.choose.areas")}
            labelId={`${ids}-areas`}
            disabled={whole}
          >
            {/* Three lines are kept for the six kinds, so loading and
                wrapping move nothing below. */}
            <div className="flex min-h-(--aeat-sync-areas-h) min-w-0 flex-1 items-start gap-2">
              {scope ? (
                <ul className="flex min-w-0 flex-1 flex-wrap gap-1.5">
                  {scope.areas.map((area) => (
                    <li key={area}>
                      <Button
                        size="xs"
                        variant="pill"
                        className="aeat-sync-area"
                        data-area={area}
                        aria-pressed={chosenAreas.has(area)}
                        disabled={whole || !open(area)}
                        onClick={() => {
                          const next = new Set(areas);
                          if (next.has(area)) next.delete(area);
                          else next.add(area);
                          setAreas(next);
                        }}
                      >
                        {t(`desktop.aeat_sync.area.${area}.name`)}
                      </Button>
                    </li>
                  ))}
                </ul>
              ) : (
                <span
                  role="status"
                  className="flex h-control-xs flex-1 items-center gap-2 text-sm text-muted-foreground"
                >
                  {read.kind === "loading" && (
                    <>
                      <Spinner />
                      {t("desktop.aeat_sync.loading")}
                    </>
                  )}
                </span>
              )}
              <AllNone
                all={
                  scope !== null &&
                  scope.areas.filter(open).every((area) => areas.has(area))
                }
                none={chosenAreas.size === 0}
                disabled={whole || scope === null}
                onAll={() =>
                  scope && setAreas(new Set(scope.areas.filter(open)))
                }
                onNone={() => setAreas(new Set())}
              />
            </div>
          </Row>
          <Row
            label={t("desktop.aeat_sync.choose.years")}
            labelId={`${ids}-years`}
            disabled={filedOff}
          >
            <span className="text-sm text-muted-foreground">
              {t("desktop.aeat_sync.choose.year_from")}
            </span>
            <NativeSelect
              controlSize="sm"
              className="aeat-sync-year-from w-[var(--aeat-sync-year-w)]"
              aria-label={`${t("desktop.aeat_sync.choose.years")}: ${t("desktop.aeat_sync.choose.year_from")}`}
              disabled={filedOff}
              value={range?.from ?? ""}
              onChange={(event) =>
                pickRange(Number(event.target.value), range?.to)
              }
            >
              {sortedYears.length === 0 && <option value="">—</option>}
              {sortedYears.map((year) => (
                <option key={year.key} value={year.year}>
                  {year.year}
                </option>
              ))}
            </NativeSelect>
            <span className="text-sm text-muted-foreground">
              {t("desktop.aeat_sync.choose.year_to")}
            </span>
            <NativeSelect
              controlSize="sm"
              className="aeat-sync-year-to w-[var(--aeat-sync-year-w)]"
              aria-label={`${t("desktop.aeat_sync.choose.years")}: ${t("desktop.aeat_sync.choose.year_to")}`}
              disabled={filedOff}
              value={range?.to ?? ""}
              onChange={(event) =>
                pickRange(range?.from, Number(event.target.value))
              }
            >
              {sortedYears.length === 0 && <option value="">—</option>}
              {sortedYears.map((year) => (
                <option key={year.key} value={year.year}>
                  {year.year}
                </option>
              ))}
            </NativeSelect>
          </Row>
          <Row
            label={t("desktop.aeat_sync.choose.forms")}
            labelId={`${ids}-forms`}
            disabled={filedOff}
          >
            <DropdownMenu>
              <DropdownMenuTrigger asChild disabled={filedOff}>
                <Button
                  size="sm"
                  variant="outline"
                  className="aeat-sync-forms min-w-[var(--aeat-sync-forms-w)] justify-between"
                >
                  {formsLabel}
                  <Icon name="chevronDown" size="xs" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="start"
                className="aeat-sync-forms-menu"
              >
                <DropdownMenuItem
                  disabled={allForms}
                  onSelect={(event) => {
                    event.preventDefault();
                    if (scope)
                      setForms(
                        new Set(scope.filed.forms.map((form) => form.key)),
                      );
                  }}
                >
                  {t("desktop.aeat_sync.choose.all")}
                </DropdownMenuItem>
                <DropdownMenuItem
                  disabled={forms.size === 0}
                  onSelect={(event) => {
                    event.preventDefault();
                    setForms(new Set());
                  }}
                >
                  {t("desktop.aeat_sync.choose.clear")}
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <div className="max-h-[var(--aeat-sync-forms-h)] overflow-y-auto">
                  {(scope?.filed.forms ?? []).map((form) => (
                    <DropdownMenuCheckboxItem
                      key={form.key}
                      checked={forms.has(form.key)}
                      onCheckedChange={(checked) => {
                        const next = new Set(forms);
                        if (checked) next.add(form.key);
                        else next.delete(form.key);
                        setForms(next);
                      }}
                    >
                      {t("desktop.aeat_sync.choose.form", { form: form.form })}
                    </DropdownMenuCheckboxItem>
                  ))}
                </div>
              </DropdownMenuContent>
            </DropdownMenu>
          </Row>
          <label className="aeat-sync-whole col-span-2 flex items-start gap-3 rounded-md border p-3 text-sm text-foreground">
            <Switch
              className="mt-0.5"
              checked={whole}
              onCheckedChange={setWhole}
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
