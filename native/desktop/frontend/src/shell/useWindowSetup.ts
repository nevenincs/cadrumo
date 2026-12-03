import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useLayoutEffect,
} from "react";
import {
  actionWords,
  itemName,
  outcomeToast,
} from "../components/setup/setupWords";
import { approveLabel } from "../components/setup/SetupPlan";
import type { AgentToolRefusal } from "./agentSession";
import type { Host } from "./host";
import { useLedgerPeriodsReader } from "./ledgerPeriods";
import { useProvisioningStore } from "./provisioning";
import {
  provisionActionOf,
  routeCensoRefusals,
  routeProvisioningRefusals,
} from "./provisioningRecovery";
import { liveRuns, runOf, startOf, useSetup } from "./setup";
import type { Translate } from "./strings";
import { useSettingsSnapshot } from "./SettingsContext";
import type {
  SettingsLocation,
  SettingsNavigation,
  SettingsSearchItem,
  SettingsSearchSource,
} from "./settingsNavigation";

export function useWindowSetup({
  host,
  reader,
  signedIn,
  locale,
  settingsNavigation,
  say,
  t,
}: {
  host: Host;
  reader: string | null;
  signedIn: boolean;
  locale: string;
  settingsNavigation: SettingsNavigation;
  say: (text: string) => void;
  t: Translate;
}) {
  // Component setup, this installation's whether or not anyone is signed
  // in; only the profile's Google account and its person's model list wait
  // for a sign-in. Setup incomplete is a state the rail and Settings show; it
  // never covers the window: the dialog opens when the person asks for it and
  // closes at any time.
  const setup = useSetup(host.setup, reader);
  const setupOffered = setup.offered;
  const setupSnapshot = setup.snapshot;
  const google = signedIn && setupOffered ? setupSnapshot?.google : null;
  const driveFolder = google?.drive_folder_id;
  const driveUrl =
    signedIn &&
    google?.state === "signed_in" &&
    google.stage !== "signing_in" &&
    google.stage !== "signing_out" &&
    driveFolder &&
    /^[A-Za-z0-9_-]{1,256}$/.test(driveFolder)
      ? `https://drive.google.com/drive/folders/${driveFolder}`
      : null;
  const setupRuns = setupSnapshot?.runs;
  const setupLive = useMemo(() => liveRuns(setupSnapshot), [setupSnapshot]);
  // The items the palette sets up again: each whose setup ended short of
  // done, or whose row failed, while it is not setting up now.
  const setupRetryable = useMemo(
    () =>
      (setupSnapshot?.rows ?? []).flatMap((row) => {
        const run = runOf(setupSnapshot, row.item);
        if (run && run.stage !== "settled") return [];
        const ended = run?.outcome ?? null;
        const again =
          ended === "failed" ||
          ended === "interrupted" ||
          ended === "cancelled" ||
          ended === "not_enough_space" ||
          ended === "plan_changed" ||
          row.state === "failed";
        return again
          ? [
              {
                item: row.item,
                // An interrupted setup resumes; any other runs the row's
                // served button.
                start:
                  ended === "interrupted"
                    ? { resume: true }
                    : { ...startOf(row.recovery), resume: false },
              },
            ]
          : [];
      }),
    [setupSnapshot],
  );
  const setupCancellable = useMemo(
    () => setupLive.filter((run) => run.cancellable && !run.cancel_requested),
    [setupLive],
  );
  // Changes whenever another setup settles, so what depends on a component
  // reads again.
  const settledSetups = useMemo(() => {
    const settled = (setupRuns ?? [])
      .filter((run) => run.stage === "settled")
      .map((run) => run.operation_id);
    return settled.length > 0 ? settled.join(" ") : null;
  }, [setupRuns]);
  // The one provisioning store every surface reads, and the one panel it
  // opens: when the person asks for it, and on a recovery of something the
  // person asked for, on the element the recovery names.
  const destination = useSettingsSnapshot(settingsNavigation);
  const returnTo = useRef<SettingsLocation | null>(null);
  const provisioning = useProvisioningStore(
    setup,
    reader,
    (item, options) => {
      const state = settingsNavigation.getSnapshot();
      const origin =
        state.isOpen && state.location.section !== "component-setup"
          ? state.location
          : null;
      const accepted = settingsNavigation.open({
        section: "component-setup",
        ...(item === null
          ? {}
          : { item: `setup:${encodeURIComponent(item)}:row` }),
        takeFocus: options?.takeFocus,
      });
      if (
        accepted &&
        (!state.isOpen || state.location.section !== "component-setup")
      )
        returnTo.current = origin;
      return accepted;
    },
    () => {
      const state = settingsNavigation.getSnapshot();
      if (!state.isOpen || state.location.section !== "component-setup")
        return true;
      const origin = returnTo.current;
      const accepted = origin
        ? settingsNavigation.select(origin)
        : settingsNavigation.close();
      if (accepted) returnTo.current = null;
      return accepted;
    },
  );
  const panelOpen = provisioning.panel.open;
  const closePanel = provisioning.close;
  useEffect(() => {
    if (
      destination.isOpen &&
      destination.location.section === "component-setup"
    )
      return;
    returnTo.current = null;
    if (panelOpen) closePanel();
  }, [destination.isOpen, destination.location.section, panelOpen, closePanel]);

  // Only public, already-owned engine rows are indexed. Search starts no read,
  // local-model service, plan, approval or recovery action.
  const setupSource = useMemo((): SettingsSearchSource => {
    const items: SettingsSearchItem[] = [];
    const add = (id: string, label: string, context: string[]) =>
      items.push({
        id,
        label,
        context,
        aliases: [],
        section: "component-setup",
        order: items.length,
      });
    for (const row of provisioning.rows) {
      const id = `setup:${encodeURIComponent(row.item)}`;
      const context = [
        t("desktop.settings.section_component_setup"),
        itemName(t, row.item),
      ];
      add(`${id}:row`, itemName(t, row.item), [
        t("desktop.settings.section_component_setup"),
      ]);
      const run = provisioning.runOf(row.item);
      if (run?.stage === "planning" || run?.stage === "running")
        add(`${id}:cancel`, t("desktop.setup.cancel"), context);
      else if (run?.stage === "review" && run.review) {
        add(`${id}:reject`, t("desktop.setup.reject"), context);
        add(`${id}:approve`, approveLabel(t, run.review, locale), context);
      } else if (!run || run.stage === "settled") {
        const action = actionWords(t, row.recovery);
        if (action) add(`${id}:act`, action, context);
        for (const removal of row.removals) {
          if (row.item === provisioning.localAiRow?.item) {
            if (removal === "local_ai_program")
              add(
                `${id}:remove_local_ai_program`,
                t("desktop.setup.remove_local_ai_program"),
                context,
              );
            else if (removal === "local_ai" && signedIn)
              add(
                `${id}:remove_local_ai`,
                t("desktop.setup.remove_local_ai"),
                context,
              );
          } else if (row.item === "browser" && removal === "browser")
            add(`${id}:remove`, t("desktop.setup.remove"), context);
        }
      }
    }
    if (provisioning.snapshot?.details)
      add("setup-details", t("desktop.setup.copy_details"), [
        t("desktop.settings.section_component_setup"),
      ]);
    return {
      owner: "setup.components",
      reader: null,
      state:
        setup.read.kind === "loading"
          ? "loading"
          : setup.read.kind === "failed"
            ? "failed"
            : setupSnapshot === null
              ? "unavailable"
              : "ready",
      items,
    };
  }, [provisioning, setup.read.kind, setupSnapshot, signedIn, locale, t]);
  useLayoutEffect(
    () =>
      setupOffered ? settingsNavigation.registerSource(setupSource) : undefined,
    [settingsNavigation, setupSource, setupOffered],
  );
  const setupIncomplete = provisioning.incomplete;
  const openSetup = provisioning.open;
  // One toast for each setup this window watched run, once it settles.
  const setupWatched = useRef(new Set<string>());
  useEffect(() => {
    for (const run of setupRuns ?? []) {
      if (run.stage !== "settled") {
        setupWatched.current.add(run.operation_id);
        continue;
      }
      if (!setupWatched.current.delete(run.operation_id) || !run.outcome)
        continue;
      const text = outcomeToast(t, run.outcome);
      if (text) say(text);
    }
  }, [setupRuns, say, t]);
  // Something the product refused for a component that is not set up opens
  // the panel on that component; an action that is not about setup opens
  // nothing. The refusal's code is never shown.
  const raiseSetup = provisioning.raise;
  // A tool call's refusal opens it once per refusal: each new call that is
  // refused opens it again, and a conversation read again raises none twice.
  const toolRefusalsSeen = useRef(new Set<string>());
  const onToolRefused = useCallback(
    (key: string, refusal: AgentToolRefusal) => {
      if (toolRefusalsSeen.current.has(key)) return;
      toolRefusalsSeen.current.add(key);
      const action = provisionActionOf(refusal);
      if (action !== null) raiseSetup(action);
    },
    [raiseSetup],
  );
  // A ledger operation's refusal opens it once per operation, and the page
  // still shows the refusal itself.
  const routedLedger = useMemo(
    () => host.ledger && routeProvisioningRefusals(host.ledger, raiseSetup),
    [host.ledger, raiseSetup],
  );
  // The filing periods any part of the window shows are read through it.
  useLedgerPeriodsReader(routedLedger, reader, locale);
  // So does a Censo pull that stopped for want of a component.
  const profileHost = useMemo(
    () =>
      host.censo
        ? { ...host, censo: routeCensoRefusals(host.censo, raiseSetup) }
        : host,
    [host, raiseSetup],
  );
  return {
    setup,
    setupOffered,
    setupSnapshot,
    driveUrl,
    setupLive,
    setupRetryable,
    setupCancellable,
    settledSetups,
    provisioning,
    setupIncomplete,
    openSetup,
    onToolRefused,
    routedLedger,
    profileHost,
  };
}
