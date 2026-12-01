import { useEffect, useId, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import type { AeatSyncPort, AeatSyncStart } from "../../shell/aeatSync";
import { useStrings } from "../../shell/strings";
import type {
  AeatSyncBringArea,
  AeatSyncScope,
} from "../../shell/aeatSyncContract";

/** What the person chose before an update: a queue over the chosen areas,
 * or the whole history in one step. */
export type AeatSyncChoice =
  { kind: "queue"; request: AeatSyncStart } | { kind: "whole" };

type Read =
  | { kind: "loading" }
  | { kind: "failed" }
  | { kind: "served"; scope: AeatSyncScope };

/** One group of choices, each checked or not, under its heading. */
function Choices<T extends string>({
  heading,
  items,
  chosen,
  onChange,
}: {
  heading: string;
  items: { key: T; label: string }[];
  chosen: ReadonlySet<T>;
  onChange(next: Set<T>): void;
}) {
  const id = useId();
  return (
    <fieldset className="flex flex-col gap-1.5" aria-labelledby={id}>
      <legend id={id} className="text-sm font-medium text-foreground">
        {heading}
      </legend>
      <ul className="flex flex-wrap gap-x-4 gap-y-1.5">
        {items.map((item) => (
          <li key={item.key}>
            <label className="flex items-center gap-2 text-sm text-foreground">
              <Checkbox
                checked={chosen.has(item.key)}
                onChange={(event) => {
                  const next = new Set(chosen);
                  if (event.target.checked) next.add(item.key);
                  else next.delete(item.key);
                  onChange(next);
                }}
              />
              {item.label}
            </label>
          </li>
        ))}
      </ul>
    </fieldset>
  );
}

/**
 * The choice before "Update from AEAT": which kinds of data to bring, and
 * for filed declarations which years and modelos, all chosen to begin with.
 * The host serves what can be chosen; this only lists it and sends back the
 * keys it was served. The whole history in one step is offered beside it,
 * and says before it starts that it cannot be stopped. Where the choices
 * cannot be read, everything the page offers is brought.
 */
export function UpdateChoice({
  port,
  profile,
  offered,
  title,
  onChoose,
  onCancel,
}: {
  port: AeatSyncPort;
  profile: string;
  /** The areas the overview offers to bring, for when no scope is read. */
  offered: AeatSyncBringArea[];
  title: string;
  onChoose(choice: AeatSyncChoice): void;
  onCancel(): void;
}) {
  const t = useStrings();
  const [read, setRead] = useState<Read>({ kind: "loading" });
  const [areas, setAreas] = useState<Set<AeatSyncBringArea>>(new Set());
  const [years, setYears] = useState<Set<string>>(new Set());
  const [forms, setForms] = useState<Set<string>>(new Set());
  const [whole, setWhole] = useState(false);
  useEffect(() => {
    let alive = true;
    port.scope(profile).then(
      (scope) => {
        if (!alive) return;
        setRead({ kind: "served", scope });
        setAreas(new Set(scope.areas));
        setYears(new Set(scope.filed.years.map((year) => year.key)));
        setForms(new Set(scope.filed.forms.map((form) => form.key)));
      },
      () => {
        if (alive) setRead({ kind: "failed" });
      },
    );
    return () => {
      alive = false;
    };
  }, [port, profile]);

  if (whole)
    return (
      <>
        <DialogHeader>
          <DialogTitle>{t("desktop.aeat_sync.whole.action")}</DialogTitle>
          <DialogDescription>
            {t("desktop.aeat_sync.whole.confirm")}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={() => setWhole(false)}>
            {t("desktop.aeat_sync.before.cancel")}
          </Button>
          <Button
            className="aeat-sync-whole-confirm"
            onClick={() => onChoose({ kind: "whole" })}
          >
            <Icon name="sync" size="xs" />
            {t("desktop.aeat_sync.update")}
          </Button>
        </DialogFooter>
      </>
    );

  const scope = read.kind === "served" ? read.scope : null;
  const filedChosen = scope !== null && areas.has("filed");
  // Without both years and modelos served, filed declarations are read as
  // they always were, with nothing to choose.
  const choosable =
    scope !== null &&
    scope.filed.years.length > 0 &&
    scope.filed.forms.length > 0;
  const nothing =
    scope !== null &&
    (areas.size === 0 ||
      (filedChosen && choosable && (years.size === 0 || forms.size === 0)));
  const choose = () => {
    if (!scope) {
      onChoose({ kind: "queue", request: { areas: offered } });
      return;
    }
    const chosen = scope.areas.filter((area) => areas.has(area));
    const every =
      years.size === scope.filed.years.length &&
      forms.size === scope.filed.forms.length;
    // Nothing left out asks for exactly what the page asked before there was
    // a choice.
    if (every && chosen.length === scope.areas.length) {
      onChoose({ kind: "queue", request: { areas: offered } });
      return;
    }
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
    onChoose({
      kind: "queue",
      request: filed ? { areas: chosen, filed } : { areas: chosen },
    });
  };
  return (
    <>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>{t("desktop.aeat_sync.confirm")}</DialogDescription>
      </DialogHeader>
      <div className="aeat-sync-choice flex flex-col gap-4">
        {read.kind === "loading" && (
          <div
            role="status"
            className="flex items-center gap-2 text-muted-foreground"
          >
            <Spinner />
            {t("desktop.aeat_sync.loading")}
          </div>
        )}
        {read.kind === "failed" && (
          <Alert tone="warning" icon={<Icon name="alert" />}>
            {t("desktop.aeat_sync.choose.unavailable")}
          </Alert>
        )}
        {scope && (
          <Choices
            heading={t("desktop.aeat_sync.choose.areas")}
            items={scope.areas.map((area) => ({
              key: area,
              label: t(`desktop.aeat_sync.area.${area}.name`),
            }))}
            chosen={areas}
            onChange={setAreas}
          />
        )}
        {filedChosen && choosable && (
          <>
            <Choices
              heading={t("desktop.aeat_sync.choose.years")}
              items={scope.filed.years.map((year) => ({
                key: year.key,
                label: String(year.year),
              }))}
              chosen={years}
              onChange={setYears}
            />
            <Choices
              heading={t("desktop.aeat_sync.choose.forms")}
              items={scope.filed.forms.map((form) => ({
                key: form.key,
                label: t("desktop.aeat_sync.choose.form", { form: form.form }),
              }))}
              chosen={forms}
              onChange={setForms}
            />
          </>
        )}
        {nothing && (
          <p role="status" className="text-sm text-muted-foreground">
            {t("desktop.aeat_sync.choose.none")}
          </p>
        )}
        <div>
          <Button
            size="sm"
            variant="outline"
            className="aeat-sync-whole"
            onClick={() => setWhole(true)}
          >
            {t("desktop.aeat_sync.whole.action")}
          </Button>
        </div>
      </div>
      <DialogFooter>
        <Button variant="outline" onClick={onCancel}>
          {t("desktop.aeat_sync.before.cancel")}
        </Button>
        <Button
          className="aeat-sync-confirm"
          disabled={read.kind === "loading" || nothing}
          onClick={choose}
        >
          <Icon name="sync" size="xs" />
          {t("desktop.aeat_sync.update")}
        </Button>
      </DialogFooter>
    </>
  );
}
