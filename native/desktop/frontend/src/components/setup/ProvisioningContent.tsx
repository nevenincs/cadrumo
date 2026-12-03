import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import type { SetupRow } from "../../ipc/componentSetup";
import { useLocalAiLanes, type LocalAiSource } from "../../shell/localAiLanes";
import { useProvisioning } from "../../shell/provisioning";
import { useStrings } from "../../shell/strings";
import { ItemRemoval } from "./ItemRemoval";
import { LocalAi } from "./LocalAi";
import { ProvisioningRow, RowState, SetupReadState } from "./ProvisioningRow";
import { failureWords, itemName, refusalWords } from "./setupWords";

import { useSettingsDestination } from "../../shell/SettingsContext";
import type { SettingsNavigation } from "../../shell/settingsNavigation";

/** The local AI's element: a dropdown holding its program and its model
 * list. Closed, its header says the element's status; open, the program
 * row inside says it instead. */
function LocalAiElement({
  row,
  locale,
  localAi,
  signedOut,
  reveal,
}: {
  row: SetupRow;
  locale: string;
  localAi: LocalAiSource | null;
  signedOut: boolean;
  reveal: { item: string; request: number } | null;
}) {
  const t = useStrings();
  const store = useProvisioning();
  const contentId = useId();
  const run = store.runOf(row.item);
  const live = run !== null && run.stage !== "settled";
  const focused = store.panel.open && store.panel.focus === row.item;
  const [expanded, setExpanded] = useState(focused || live);
  // A plan of its own awaiting an answer, or the panel opened on it, opens
  // it again however it was left.
  const reviewing = run?.stage === "review" ? run.operation_id : null;
  const [opener, setOpener] = useState({
    reviewing,
    request: store.panel.request,
    reveal: reveal?.request,
  });
  if (
    opener.reviewing !== reviewing ||
    opener.request !== store.panel.request ||
    opener.reveal !== reveal?.request
  ) {
    setOpener({
      reviewing,
      request: store.panel.request,
      reveal: reveal?.request,
    });
    if (
      (reviewing !== null && opener.reviewing !== reviewing) ||
      focused ||
      reveal?.item === row.item
    )
      setExpanded(true);
  }
  // A settled setup may have downloaded a model, and a removal took one
  // away: what the catalog says this computer holds is read again.
  const settled = run?.stage === "settled" ? run.operation_id : null;
  const [reads, setReads] = useState({ settled, count: 0 });
  if (reads.settled !== settled) setReads({ settled, count: reads.count + 1 });
  const { lanes, host, status, failure, service, retry } = useLocalAiLanes(
    localAi,
    expanded,
    reads.count,
  );
  return (
    <li
      data-setup-element={row.item}
      data-expanded={expanded || undefined}
      className="grid gap-2 rounded-lg bg-accent p-3"
    >
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={contentId}
        className="group/toggle flex min-w-0 items-center gap-1.5 rounded-md text-left font-medium text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
        onClick={() => setExpanded((open) => !open)}
      >
        <Icon
          name="forward"
          className="shrink-0 text-muted-foreground transition-transform group-aria-expanded/toggle:rotate-90"
        />
        <span className="min-w-0 wrap-anywhere">{itemName(t, row.item)}</span>
      </button>
      {/* The element's status is the program's: the models and whether the
          engine answers are other facts, said where they are listed. */}
      {!expanded && (
        <RowState row={row} fact={t("desktop.setup.part_program")} />
      )}
      {expanded && (
        <div id={contentId}>
          <LocalAi
            lanes={lanes}
            status={status}
            failure={failure}
            service={service}
            onRetry={retry}
            host={host}
            locale={locale}
            signedOut={signedOut}
            onRemoved={() =>
              setReads((held) => ({ ...held, count: held.count + 1 }))
            }
          />
        </div>
      )}
    </li>
  );
}

export function ProvisioningContent({
  locale,
  onCopyDetails,
  localAi = null,
  signedOut = false,
  navigation: suppliedNavigation,
}: {
  locale: string;
  onCopyDetails: (details: string) => void;
  /** Where the local AI's model lists are read from; null where the window
   * offers none. */
  localAi?: LocalAiSource | null;
  /** Nobody is signed in: every element is still set up here, but the local
   * AI's model lists are the person's and wait for a sign-in. */
  signedOut?: boolean;
  navigation?: SettingsNavigation | null;
}) {
  const t = useStrings();
  const inheritedNavigation = useSettingsDestination();
  const navigation = suppliedNavigation ?? inheritedNavigation;
  const [reveal, setReveal] = useState<{
    item: string;
    request: number;
  } | null>(null);
  const store = useProvisioning();
  const { panel, control, snapshot, rows, localAiRow } = store;
  const content = useRef<HTMLDivElement>(null);
  const live = useRef({ store, t });
  live.current = { store, t };
  useLayoutEffect(() => {
    if (!navigation) return;
    const pending = new Set<() => void>();
    const unregister = navigation.registerReveal(
      "component-setup",
      null,
      (id) => {
        const root = content.current;
        const view = root?.ownerDocument.defaultView;
        if (id === "setup-details")
          return (
            root?.querySelector<HTMLElement>(
              '[data-settings-item="setup-details"]',
            ) ?? null
          );
        if (!root || !view || !id.startsWith("setup:")) return null;
        const [encoded = "", action = "row"] = id
          .slice("setup:".length)
          .split(":");
        const item = decodeURIComponent(encoded);
        setReveal((held) => ({ item, request: (held?.request ?? 0) + 1 }));
        return new Promise<HTMLElement | null>((resolve) => {
          const observer = new view.MutationObserver(check);
          const finish = (target: HTMLElement | null) => {
            observer.disconnect();
            pending.delete(cancel);
            resolve(target);
          };
          const cancel = () => finish(null);
          function check() {
            const held = live.current;
            const row = [
              ...root!.querySelectorAll<HTMLElement>("[data-setup-row]"),
            ].find((node) => node.dataset.setupRow === item);
            const element = [
              ...root!.querySelectorAll<HTMLElement>("[data-setup-element]"),
            ].find((node) => node.dataset.setupElement === item);
            if (element && !element.dataset.expanded) return;
            const owner = row ?? element;
            if (!owner) {
              if (held.store.control.read.kind !== "loading") finish(null);
              return;
            }
            const buttons = [
              ...owner.querySelectorAll<HTMLButtonElement>(
                "button:not(:disabled)",
              ),
            ];
            const label =
              action === "cancel"
                ? held.t("desktop.setup.cancel")
                : action === "reject"
                  ? held.t("desktop.setup.reject")
                  : action === "remove"
                    ? held.t("desktop.setup.remove")
                    : action === "remove_local_ai"
                      ? held.t("desktop.setup.remove_local_ai")
                      : action === "remove_local_ai_program"
                        ? held.t("desktop.setup.remove_local_ai_program")
                        : null;
            const target =
              action === "approve"
                ? owner.querySelector<HTMLElement>(
                    "[data-setup-primary]:not(:disabled)",
                  )
                : label
                  ? buttons.find(
                      (button) => button.textContent?.trim() === label,
                    )
                  : buttons[0];
            const heading = owner.querySelector<HTMLElement>("h4") ?? owner;
            if (!target) heading.tabIndex = -1;
            finish(target ?? heading);
          }
          pending.add(cancel);
          observer.observe(root, {
            subtree: true,
            childList: true,
            attributes: true,
          });
          check();
        });
      },
    );
    return () => {
      unregister();
      for (const cancel of pending) cancel();
    };
  }, [navigation]);
  // The element a recovery named is brought into view each time it asks.
  useEffect(() => {
    if (!panel.open || panel.focus === null) return;
    const view = content.current?.ownerDocument.defaultView;
    if (!view) return;
    const frame = view.requestAnimationFrame(() =>
      content.current
        ?.querySelector(
          `[data-setup-element="${CSS.escape(panel.focus ?? "")}"], [data-setup-row="${CSS.escape(panel.focus ?? "")}"]`,
        )
        ?.scrollIntoView({ block: "nearest" }),
    );
    return () => view.cancelAnimationFrame(frame);
  }, [panel.open, panel.focus, panel.request]);
  // A check the engine refused under a category of its own, or refused
  // because the person's selection of local models could not be admitted:
  // it reports no row, so its sentence is the only thing to say.
  const check = snapshot?.check?.stage === "failed" ? snapshot.check : null;
  const reading =
    control.read.kind === "loading" ||
    (rows.length === 0 && snapshot?.check?.stage === "running");
  return (
    <div
      ref={content}
      data-setup-content
      data-setup-read={
        reading
          ? "loading"
          : control.read.kind === "failed"
            ? "failed"
            : snapshot === null
              ? "unavailable"
              : rows.length === 0
                ? "empty"
                : "ready"
      }
      className="grid min-w-0 gap-4"
    >
      <p
        data-settings-provisioning-status
        className="flex items-center gap-2 text-sm text-foreground"
      >
        {store.anyLive ? (
          <>
            <Spinner />
            {t("desktop.setup.rail_busy")}
          </>
        ) : snapshot === null ? (
          control.read.kind === "loading" ? (
            <>
              <Spinner />
              {t("desktop.setup.checking")}
            </>
          ) : (
            t("desktop.setup.unavailable")
          )
        ) : store.incomplete ? (
          t("desktop.setup.rail_incomplete")
        ) : (
          t("desktop.setup.outcome_completed")
        )}
      </p>
      <p className="text-sm text-muted-foreground">
        {t("desktop.setup.panel_lead")}
      </p>

      {check?.failure && (
        <Alert role="alert">{failureWords(t, check.failure)}</Alert>
      )}
      {check?.refusal && (
        <Alert role="alert">{refusalWords(t, check.refusal)}</Alert>
      )}

      {reading || control.read.kind === "failed" || snapshot === null ? (
        <SetupReadState checking={reading} />
      ) : (
        <ul className="setup-components grid gap-2">
          {rows.map((row) =>
            row.item === localAiRow?.item ? (
              <LocalAiElement
                key={row.item}
                row={row}
                locale={locale}
                localAi={localAi}
                signedOut={signedOut}
                reveal={reveal}
              />
            ) : (
              <ProvisioningRow key={row.item} row={row} locale={locale}>
                {row.item === "browser" && (
                  <ItemRemoval row={row} removals={["browser"]} />
                )}
              </ProvisioningRow>
            ),
          )}
        </ul>
      )}

      {control.refusal && (
        <Alert role="alert">{refusalWords(t, control.refusal.code)}</Alert>
      )}

      <div className="flex flex-wrap justify-end gap-2">
        {snapshot?.details && (
          <Button
            data-settings-item="setup-details"
            variant="ghost"
            size="sm"
            className="mr-auto"
            onClick={() => onCopyDetails(snapshot.details)}
          >
            {t("desktop.setup.copy_details")}
          </Button>
        )}
        <Button variant="outline" size="sm" onClick={store.close}>
          {store.incomplete
            ? t("desktop.setup.not_now")
            : t("desktop.setup.close")}
        </Button>
      </div>
    </div>
  );
}
