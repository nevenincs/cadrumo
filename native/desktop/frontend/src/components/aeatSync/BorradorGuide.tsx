import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { Icon } from "@/components/ui/icon";
import { NativeSelect } from "@/components/ui/native-select";
import { formatInstantDay } from "../../shared/dateFormats";
import { aeatSyncFailure } from "../../shell/aeatSync";
import { SidePaneNotices } from "../panes/SidePaneNotices";
import { useStrings, type Translate } from "../../shell/strings";
import type {
  BorradorFile,
  BorradorGuideImport,
  BorradorGuidePort,
  BorradorImportedSnapshot,
} from "../../shell/borradorGuideContract";

// Two steps to the Renta draft, with no AEAT contact from Cadrumo: the person
// opens the official Renta page in their own browser and saves the draft
// there, then imports the saved PDF here. The page's address and the filing
// years are the host's; the file is chosen in the system dialog and only its
// name reaches the window.

/** Where the import stands: not asked, going, or what it came to. */
type Phase =
  | { kind: "idle" }
  | { kind: "importing"; name: string }
  | { kind: "settled"; name: string; result: BorradorGuideImport }
  | { kind: "unknown"; name: string }
  /** The file dialog did not open. */
  | { kind: "pick_failed" };

function StepMark({ number, done }: { number: number; done: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        "flex size-icon-lg shrink-0 items-center justify-center rounded-full border text-xs font-medium tabular-nums",
        done
          ? "border-success text-success"
          : "border-border-strong text-muted-foreground",
      )}
    >
      {done ? <Icon name="tick" size="xs" /> : number}
    </span>
  );
}

/** The stored draft the import came to, in the served counts. */
function Snapshot({
  snapshot,
  locale,
  t,
}: {
  snapshot: BorradorImportedSnapshot;
  locale: string;
  t: Translate;
}) {
  return (
    <div
      data-borrador-snapshot=""
      data-state={snapshot.state}
      className="flex flex-col gap-1 rounded-md border border-dashed border-border-strong px-3 py-2"
    >
      <span className="flex flex-wrap items-center gap-2 text-sm font-medium text-foreground">
        {t("desktop.aeat_sync.borrador_guide.snapshot.title", {
          year: snapshot.filing_year,
        })}
        <Badge variant={snapshot.state === "active" ? "success" : "neutral"}>
          {t(
            `desktop.aeat_sync.borrador_guide.snapshot.state.${snapshot.state}`,
          )}
        </Badge>
      </span>
      <span className="text-sm text-muted-foreground">
        {t("desktop.aeat_sync.borrador_guide.snapshot.stored_on", {
          date: formatInstantDay(locale, snapshot.captured_at),
        })}
      </span>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
        <li data-binding-count={snapshot.binding_count}>
          {t(
            `desktop.aeat_sync.borrador_guide.snapshot.values.${snapshot.binding_count === 1 ? "one" : "other"}`,
            { count: snapshot.binding_count },
          )}
        </li>
        <li data-printed-count={snapshot.printed_observation_count}>
          {t(
            `desktop.aeat_sync.borrador_guide.snapshot.printed.${snapshot.printed_observation_count === 1 ? "one" : "other"}`,
            { count: snapshot.printed_observation_count },
          )}
        </li>
      </ul>
    </div>
  );
}

/** What the import came to, in the application's outcome and words. */
function Outcome({
  phase,
  locale,
  t,
}: {
  phase: Extract<Phase, { kind: "settled" | "unknown" }>;
  locale: string;
  t: Translate;
}) {
  if (phase.kind === "unknown")
    return (
      <SidePaneNotices>
        <Alert role="alert" tone="danger" icon={<Icon name="alert" />}>
          <p>
            {t("desktop.aeat_sync.results.borrador.unknown", {
              name: phase.name,
            })}
          </p>
        </Alert>
      </SidePaneNotices>
    );
  const { result, name } = phase;
  if (result.outcome === "refused")
    return (
      <SidePaneNotices>
        <Alert role="alert" tone="danger" icon={<Icon name="alert" />}>
          <div className="flex flex-col gap-1">
            <p>{t("desktop.aeat_sync.results.borrador.failed", { name })}</p>
            {result.reason && (
              <p data-borrador-refusal="" className="text-foreground">
                {result.reason}
              </p>
            )}
          </div>
        </Alert>
      </SidePaneNotices>
    );
  if (result.outcome === "nothing_found")
    return (
      <SidePaneNotices>
        <Alert tone="neutral" icon={<Icon name="info" />}>
          <p>
            {t("desktop.aeat_sync.results.borrador.nothing_found", { name })}
          </p>
        </Alert>
      </SidePaneNotices>
    );
  return (
    <div className="flex flex-col gap-2">
      <SidePaneNotices>
        <Alert
          tone={result.outcome === "captured" ? "success" : "neutral"}
          icon={
            <Icon name={result.outcome === "captured" ? "check" : "info"} />
          }
        >
          <div className="flex flex-col gap-1">
            <p>
              {t(`desktop.aeat_sync.results.borrador.${result.outcome}`, {
                name,
              })}
            </p>
            {result.unowned > 0 && (
              <p>
                {t(
                  `desktop.aeat_sync.results.borrador.unowned.${result.unowned === 1 ? "one" : "other"}`,
                  { count: result.unowned },
                )}
              </p>
            )}
          </div>
        </Alert>
      </SidePaneNotices>
      <Snapshot snapshot={result.snapshot} locale={locale} t={t} />
    </div>
  );
}

/**
 * The guided way to the Renta draft. `page` is the official Renta page's
 * address as the host serves it, null where it serves none; `years` are the
 * filing years an import is offered for, latest first, as served.
 * `onImported` runs after an import stored or resolved a draft, so the
 * surface around reads its own state again.
 */
export function BorradorGuide({
  port,
  profile,
  page,
  years,
  locale,
  titled = false,
  onOpenPage,
  onImported,
}: {
  port: BorradorGuidePort;
  profile: string;
  page: string | null;
  years: readonly number[];
  locale: string;
  /** Whether the guide carries its own heading, where the surface around
   * does not already name the draft. */
  titled?: boolean;
  /** Opens `url` in the person's own browser. */
  onOpenPage(url: string): void;
  onImported(): void;
}) {
  const t = useStrings();
  const [opened, setOpened] = useState(false);
  const [picked, setPicked] = useState<number | null>(null);
  // The latest year until the person picks one the host still offers.
  const year = picked !== null && years.includes(picked) ? picked : years[0];
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const importing = phase.kind === "importing";
  const open = () => {
    if (page === null) return;
    onOpenPage(page);
    setOpened(true);
  };
  const choose = async () => {
    if (year === undefined || importing) return;
    let file: BorradorFile | null;
    try {
      file = await port.pickBorrador();
    } catch {
      setPhase({ kind: "pick_failed" });
      return;
    }
    if (!file) return;
    setPhase({ kind: "importing", name: file.name });
    try {
      const result = await port.importBorrador(profile, file.token, year);
      setPhase({ kind: "settled", name: file.name, result });
      if (result.outcome !== "nothing_found" && result.outcome !== "refused")
        onImported();
    } catch (error) {
      setPhase(
        aeatSyncFailure(error) === "unknown"
          ? { kind: "unknown", name: file.name }
          : {
              kind: "settled",
              name: file.name,
              result: { outcome: "refused", reason: null },
            },
      );
    }
  };
  const imported =
    phase.kind === "settled" &&
    phase.result.outcome !== "nothing_found" &&
    phase.result.outcome !== "refused";
  return (
    <div
      data-borrador-guide=""
      data-phase={phase.kind}
      data-opened={opened ? "" : undefined}
      className="flex flex-col gap-3"
    >
      {titled && (
        <h3 className="text-md font-medium">
          {t("desktop.aeat_sync.borrador_guide.title")}
        </h3>
      )}
      <p className="flex items-start gap-2 text-sm text-muted-foreground">
        <Icon name="info" size="xs" className="mt-0.5 shrink-0" />
        {t("desktop.aeat_sync.borrador_guide.lead")}
      </p>
      <ol
        aria-label={t("desktop.aeat_sync.borrador_guide.steps")}
        className="flex flex-col gap-3"
      >
        <li data-guide-step="open" className="flex items-start gap-3">
          <StepMark number={1} done={opened} />
          <div className="flex min-w-0 flex-col gap-2">
            <p className="text-sm text-foreground">
              {t("desktop.aeat_sync.borrador_guide.open.step")}
            </p>
            <div>
              <Button
                size="xs"
                variant={opened ? "outline" : "primary"}
                disabled={page === null}
                data-guide-action="open"
                onClick={open}
              >
                <Icon name="external" size="xs" />
                {t("desktop.aeat_sync.borrador_guide.open.action")}
              </Button>
            </div>
            {page === null && (
              <p className="text-sm text-muted-foreground">
                {t("desktop.aeat_sync.borrador_guide.open.no_page")}
              </p>
            )}
            {opened && (
              <SidePaneNotices>
                <p
                  role="status"
                  className="flex items-start gap-2 text-sm text-muted-foreground"
                >
                  <Icon
                    name="check"
                    size="xs"
                    className="mt-0.5 shrink-0 text-success"
                  />
                  {t("desktop.aeat_sync.borrador_guide.open.opened")}
                </p>
              </SidePaneNotices>
            )}
          </div>
        </li>
        <li data-guide-step="import" className="flex items-start gap-3">
          <StepMark number={2} done={imported} />
          <div className="flex min-w-0 flex-1 flex-col gap-2">
            <p className="text-sm text-foreground">
              {t("desktop.aeat_sync.borrador_guide.import.step")}
            </p>
            <div className="flex flex-wrap items-center gap-3">
              <NativeSelect
                controlSize="sm"
                className="w-24"
                aria-label={t("desktop.aeat_sync.results.borrador.year")}
                value={year ?? ""}
                disabled={importing || year === undefined}
                onChange={(event) => setPicked(Number(event.target.value))}
              >
                {years.map((value) => (
                  <option key={value} value={value}>
                    {value}
                  </option>
                ))}
              </NativeSelect>
              <Button
                size="xs"
                variant={opened && !imported ? "primary" : "outline"}
                pending={importing}
                disabled={year === undefined}
                data-guide-action="import"
                onClick={() => void choose()}
              >
                <Icon name="upload" size="xs" />
                {t("desktop.aeat_sync.borrador_guide.import.action")}
              </Button>
            </div>
            {year === undefined && (
              <p className="text-sm text-muted-foreground">
                {t("desktop.aeat_sync.borrador_guide.import.no_year")}
              </p>
            )}
            {importing && (
              <SidePaneNotices>
                <p role="status" className="text-sm text-muted-foreground">
                  {t("desktop.aeat_sync.borrador_guide.import.importing", {
                    name: phase.name,
                  })}
                </p>
              </SidePaneNotices>
            )}
            {phase.kind === "pick_failed" && (
              <SidePaneNotices>
                <Alert role="alert" tone="danger" icon={<Icon name="alert" />}>
                  {t("desktop.aeat_sync.borrador_guide.import.pick_failed")}
                </Alert>
              </SidePaneNotices>
            )}
            {(phase.kind === "settled" || phase.kind === "unknown") && (
              <Outcome phase={phase} locale={locale} t={t} />
            )}
          </div>
        </li>
      </ol>
    </div>
  );
}
