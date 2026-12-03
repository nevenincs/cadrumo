import { useLayoutEffect, useMemo, useRef, type ComponentProps } from "react";
import { createPortal } from "react-dom";
import { LayerContainer } from "@/components/ui/task-window";
import { useAgentOffer } from "../../shell/agentOfferContext";
import {
  agentOffer,
  groupedByProvider,
  laneModelList,
} from "../../shell/agentOffer";
import type { ServedCatalogAnswer } from "../../shell/agentCatalogContract";
import { connectionWords } from "../../shell/providerConnection";
import { useSettingsSnapshot } from "../../shell/SettingsContext";
import type {
  SettingsNavigation,
  SettingsSearchItem,
  SettingsSearchSource,
} from "../../shell/settingsNavigation";
import { useStrings } from "../../shell/strings";
import { AgentSettingsPanel } from "./AgentSettingsPanel";
import { useProvisioning } from "../../shell/provisioning";
const EMPTY_ITEMS: readonly SettingsSearchItem[] = [];

type Props = ComponentProps<typeof AgentSettingsPanel> & {
  navigation: SettingsNavigation;
  active: boolean;
  requested: boolean;
  providerRequested: boolean;
  providerReading: boolean;
  listsRead: SettingsSearchSource["state"];
  publicCatalog: ServedCatalogAnswer | null;
  modelsOffered: boolean;
  tasksOffered: boolean;
  catalogRead: "ready" | "loading" | "failed" | "unavailable";
};

/** Publishes already-owned public projections even when the pane is absent.
 * It reads no host and creates no second settings controller or form. */
export function AgentSettingsDestination({
  navigation,
  active,
  requested,
  providerRequested,
  providerReading,
  listsRead,
  publicCatalog,
  modelsOffered,
  tasksOffered,
  catalogRead,
  ...props
}: Props) {
  const t = useStrings();
  const liveOffer = useAgentOffer();
  const state = useSettingsSnapshot(navigation);
  const { reader, providerSettings, settings, agentAccess, access } = props;
  const providers = settings.read.kind === "ready" ? settings.read.value : null;
  // Replay only the owner's last served public snapshot through its canonical
  // projector when locale changes while reads are disabled. This never reads
  // the service or creates another controller, and is keyed by reader.
  const known = useRef({ catalog: publicCatalog, offer: liveOffer });
  if (publicCatalog) known.current.catalog = publicCatalog;
  if (liveOffer) known.current.offer = liveOffer;
  const catalog = known.current.catalog;
  const listedOffer = known.current.offer;
  const records = providers?.records ?? null;
  const offer = useMemo(
    () =>
      catalog
        ? agentOffer(t, catalog, null, records ? { providers: records } : null)
        : null,
    [t, catalog, records],
  );
  const providerTitle = t("desktop.providers.title");
  const accessTitle = t("desktop.automation_access.title");
  const taskTitle = t("desktop.providers.task_models_title");
  const removalOffered = useProvisioning().offered;
  const issued = Boolean(access.issued);
  const canCopy = Boolean(props.writeClipboard);
  const canRevoke =
    access.read.kind === "ready" &&
    access.read.value.credentials.some(
      (credential) => credential.standing !== "revoked",
    );
  const providerItems = useMemo((): SettingsSearchItem[] => {
    if (!providerSettings) return [];
    const items: SettingsSearchItem[] = [];
    const add = (id: string, label: string, context: string[]) =>
      items.push({
        id,
        label,
        context,
        aliases: [],
        section: "agent",
        order: items.length,
      });
    add("agent-providers", providerTitle, []);
    for (const lane of providers?.providers ?? []) {
      const base = `agent-provider:${encodeURIComponent(lane.id)}`;
      const context = [providerTitle, lane.name, connectionWords(t, lane)];
      add(`${base}:details`, lane.name, context);
      add(
        `${base}:toggle`,
        t("desktop.providers.use_in_agent", {
          provider: lane.name,
          connection: connectionWords(t, lane),
        }),
        context,
      );
      if (lane.mode === "disabled") continue;
      const keyed =
        lane.authKind !== "none" && lane.authKind !== "provider_sign_in_only";
      if (keyed) {
        const hasKey = lane.mode === "key" || lane.mode === "oauth_token";
        add(
          `${base}:key`,
          t(
            hasKey
              ? "desktop.providers.replace_key"
              : "desktop.providers.add_key",
          ),
          [
            ...context,
            t("desktop.providers.key_label", { provider: lane.name }),
          ],
        );
        if (hasKey)
          add(`${base}:remove`, t("desktop.providers.remove_key"), context);
      }
      if (
        lane.authKind === "provider_sign_in_only" &&
        lane.cliState === "installed_signed_in" &&
        lane.signOutAvailable
      )
        add(
          `${base}:sign-out`,
          t("desktop.providers.sign_out_action"),
          context,
        );
      else if (
        lane.authKind === "provider_sign_in_only" &&
        providerSettings.signIn?.openExternal &&
        providers?.revisions[lane.id] &&
        providers?.signInProviders.includes(lane.provider) &&
        (providers.signInMethods[lane.provider]?.length ?? 0) > 0
      ) {
        if (lane.cliState !== "installed_signed_in")
          add(
            `${base}:sign-in`,
            t("desktop.providers.sign_in_action"),
            context,
          );
      }
    }
    return items;
  }, [providerSettings, providers, providerTitle, t]);
  const accessItems = useMemo((): SettingsSearchItem[] => {
    if (!agentAccess) return [];
    const entries: [string, string][] = [["agent-access", accessTitle]];
    if (issued) {
      if (canCopy)
        entries.push([
          "agent-access:copy",
          t("desktop.automation_access.copy"),
        ]);
      entries.push(["agent-access:done", t("desktop.automation_access.done")]);
    } else
      entries.push(
        ["agent-access:tax-values", t("desktop.automation_access.tax_values")],
        ["agent-access:issue", t("desktop.automation_access.issue_submit")],
      );
    if (canRevoke)
      entries.push([
        "agent-access:revoke",
        t("desktop.automation_access.revoke"),
      ]);
    return entries.map(([id, label], order) => ({
      id,
      label,
      section: "agent",
      context: [accessTitle],
      aliases: [],
      order,
    }));
  }, [agentAccess, accessTitle, t, issued, canCopy, canRevoke]);
  const taskItems = useMemo(
    (): SettingsSearchItem[] =>
      !tasksOffered
        ? []
        : [
            {
              id: "agent-tasks",
              label: taskTitle,
              section: "agent" as const,
              context: [],
              aliases: [],
              order: 0,
            },
            ...(offer?.tasks ?? []).map((task, index) => ({
              id: `agent-task:${encodeURIComponent(task.id)}`,
              label: task.name,
              section: "agent" as const,
              context: [
                taskTitle,
                task.description,
                t("desktop.providers.task_model_change"),
                t("desktop.agent.effort"),
              ],
              aliases: [],
              order: index + 1,
            })),
          ],
    [tasksOffered, offer, taskTitle, t],
  );
  const modelItems = useMemo(
    (): SettingsSearchItem[] =>
      !modelsOffered || !providerSettings
        ? []
        : (offer?.modelLanes ?? [])
            .filter((lane) =>
              providers?.providers.some(
                (record) =>
                  record.id === lane.id &&
                  record.authKind === "none" &&
                  record.mode !== "disabled",
              ),
            )
            .flatMap((lane, index) => [
              {
                id: `agent-provider:${encodeURIComponent(lane.id)}:models`,
                label: lane.name,
                section: "agent" as const,
                context: [providerTitle],
                aliases: [],
                order: index * 1000,
              },
              {
                id: `agent-provider:${encodeURIComponent(lane.id)}:model-add`,
                label: t("desktop.providers.local_model_add_label"),
                section: "agent" as const,
                context: [
                  providerTitle,
                  lane.name,
                  t("desktop.providers.local_model_add"),
                ],
                aliases: [],
                order: 0,
              },
              ...(
                listedOffer?.lanes.get(lane.id)?.listed ??
                laneModelList(lane, []).map(({ model }) => ({
                  ...model,
                  model: model.id,
                }))
              ).flatMap((model) => {
                const id = `agent-model:${encodeURIComponent(lane.id)}:${encodeURIComponent(model.model)}`;
                const context = [providerTitle, lane.name, model.name];
                const item = (
                  suffix: string,
                  label: string,
                ): SettingsSearchItem => ({
                  id: id + suffix,
                  label,
                  section: "agent",
                  context,
                  aliases: [],
                  order: 0,
                });
                return [
                  item("", model.name),
                  ...(model.installed !== true
                    ? [
                        item(
                          ":download",
                          t("desktop.providers.local_model_download"),
                        ),
                      ]
                    : []),
                  ...(!lane.recommended.includes(model.model) ||
                  (model.installed === true && removalOffered)
                    ? [
                        item(
                          ":remove",
                          t("desktop.providers.local_model_remove"),
                        ),
                      ]
                    : []),
                ];
              }),
            ]),
    [
      modelsOffered,
      providerSettings,
      providers,
      offer,
      listedOffer,
      providerTitle,
      t,
      removalOffered,
    ],
  );
  const providerDescriptors = !providerSettings ? EMPTY_ITEMS : providerItems;
  const taskDescriptors = !tasksOffered ? EMPTY_ITEMS : taskItems;
  const modelDescriptors =
    !modelsOffered || !providerSettings ? EMPTY_ITEMS : modelItems;
  const providerState: SettingsSearchSource["state"] = !providerSettings
    ? "unavailable"
    : settings.read.kind === "ready"
      ? providers?.readsPending
        ? "loading"
        : "ready"
      : settings.read.kind === "failed"
        ? "failed"
        : providerRequested &&
            providerReading &&
            settings.read.kind === "loading"
          ? "loading"
          : "idle";
  const accessState: SettingsSearchSource["state"] = !agentAccess
    ? "unavailable"
    : access.read.kind === "ready"
      ? "ready"
      : access.read.kind === "failed"
        ? "failed"
        : requested && active && access.read.kind === "loading"
          ? "loading"
          : "idle";
  const catalogState: SettingsSearchSource["state"] =
    catalogRead === "ready"
      ? liveOffer?.stillReading
        ? "loading"
        : "ready"
      : catalogRead === "failed"
        ? "failed"
        : catalogRead === "loading"
          ? "loading"
          : active && props.service && props.service.state !== "starting"
            ? "unavailable"
            : "idle";
  const sources = useMemo((): SettingsSearchSource[] => {
    const orderedProviders = groupedByProvider(
      providers?.providers ?? [],
      (lane) => lane.provider,
      (lane) => lane.transport,
    ).flat();
    const screenItems = [
      ...providerDescriptors.filter((item) => item.id === "agent-providers"),
      ...orderedProviders.flatMap((lane) => {
        const providerPrefix = `agent-provider:${encodeURIComponent(lane.id)}:`;
        const modelPrefix = `agent-model:${encodeURIComponent(lane.id)}:`;
        const keyStored = lane.mode === "key" || lane.mode === "oauth_token";
        const actionOrder = (item: SettingsSearchItem) =>
          item.id.endsWith(":details")
            ? 0
            : item.id.endsWith(":toggle")
              ? 2
              : item.id.endsWith(":key") && keyStored
                ? 4
                : item.id.endsWith(":remove")
                  ? 5
                  : 1;
        return [
          ...providerDescriptors
            .filter((item) => item.id.startsWith(providerPrefix))
            .sort((a, b) => actionOrder(a) - actionOrder(b)),
          ...modelDescriptors.filter(
            (item) =>
              (item.id.startsWith(providerPrefix) &&
                !item.id.endsWith(":model-add")) ||
              item.id.startsWith(modelPrefix),
          ),
          ...modelDescriptors.filter(
            (item) => item.id === `${providerPrefix}model-add`,
          ),
        ];
      }),
      ...accessItems,
      ...taskDescriptors,
    ];
    const order = new Map(screenItems.map((item, index) => [item.id, index]));
    const ordered = (items: readonly SettingsSearchItem[]) =>
      items
        .map((item) => ({
          ...item,
          order: order.get(item.id) ?? screenItems.length,
        }))
        .sort((a, b) => a.order - b.order);
    return [
      {
        owner: "agent.providers",
        reader,
        items: ordered(providerDescriptors),
        state: providerState,
      },
      {
        owner: "agent.access",
        reader,
        items: ordered(accessItems),
        state: accessState,
      },
      {
        owner: "agent.tasks",
        reader,
        items: ordered(taskDescriptors),
        state: tasksOffered
          ? catalogState === "ready"
            ? listsRead
            : catalogState
          : "unavailable",
      },
      {
        owner: "agent.models",
        reader,
        items: ordered(modelDescriptors),
        state:
          modelsOffered && providerSettings
            ? catalogState === "ready"
              ? listsRead
              : catalogState
            : "unavailable",
      },
    ];
  }, [
    reader,
    providerDescriptors,
    providerState,
    accessItems,
    accessState,
    taskDescriptors,
    tasksOffered,
    modelDescriptors,
    modelsOffered,
    providerSettings,
    catalogState,
    listsRead,
    providers,
  ]);
  useLayoutEffect(() => {
    const cleanups = sources.map((source) => navigation.registerSource(source));
    return () => cleanups.forEach((cleanup) => cleanup());
  }, [navigation, sources]);
  const mount = state.mounts.agent;
  if (!active || reader === null || !mount) return null;
  return createPortal(
    <LayerContainer.Provider value={mount.node.ownerDocument.body}>
      <AgentSettingsPanel {...props} navigation={navigation} />
    </LayerContainer.Provider>,
    mount.node,
  );
}
