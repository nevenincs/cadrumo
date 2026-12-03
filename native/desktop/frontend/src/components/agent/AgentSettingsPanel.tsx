import {
  useEffect,
  useId,
  useRef,
  useState,
  useLayoutEffect,
  type ReactNode,
} from "react";
import { Field, FieldLabel } from "@/components/ui/field";
import { Icon } from "@/components/ui/icon";
import { Input } from "@/components/ui/input";
import type { AgentAccess, useAgentAccess } from "../../shell/agentAccess";
import { offerMatches } from "../../shell/agentOffer";
import { useAgentOffer } from "../../shell/agentOfferContext";
import type { AgentServiceStatus } from "../../shell/agentSession";
import type { LocalModelHost } from "../../shell/localModels";
import {
  settingsAwaitStart,
  type ProviderSettings,
  type useProviderSettings,
} from "../../shell/providerSettings";
import { useStrings } from "../../shell/strings";
import { AgentAccess as AgentAccessSection } from "../settings/AgentAccess";
import { LocalModels } from "../settings/LocalModels";
import {
  ProviderSettings as ProviderSettingsSection,
  ProviderSettingsWaiting,
  type ProviderServiceWait,
} from "../settings/ProviderSettings";
import { TaskAssignments } from "../settings/TaskAssignments";
import { LocalAi } from "../setup/LocalAi";
import { serviceWords } from "./agentRefusalWords";
import { ReadState, SectionFailure } from "./ReadState";
import type { SettingsNavigation } from "../../shell/settingsNavigation";

function SettingsDisclosure({
  title,
  visible,
  searching,
  children,
  item,
}: {
  title: string;
  visible: boolean;
  searching: boolean;
  children: ReactNode;
  item: string;
}) {
  const details = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (searching && visible && details.current) details.current.open = true;
  }, [searching, visible]);
  return (
    <details
      ref={details}
      open
      hidden={!visible}
      className="group/settings rounded-lg bg-card p-3"
    >
      <summary
        data-settings-item={item}
        className="flex min-h-control-lg cursor-pointer items-center justify-between gap-2 rounded-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {title}
        <Icon
          name="chevronDown"
          className="shrink-0 transition-transform group-open/settings:rotate-180"
        />
      </summary>
      <div className="pt-3">{children}</div>
    </details>
  );
}

/**
 * The agent's settings: a search over them, then each section the host
 * offers, shown or saying it failed on its own: provider settings and
 * sign-in, with the local AI and the local model lists, plus keys for agents
 * outside Cadrumo.
 */
export function AgentSettingsPanel({
  query: settingsQuery = "",
  onQuery,
  providerMatches = true,
  onProviderMatch,
  accessMatches = true,
  onAccessMatch,
  providerSettings,
  settings,
  agentAccess,
  access,
  reader,
  locale,
  writeClipboard,
  onSignInTerminal,
  localModelHost,
  localProviderId,
  catalogStatus,
  catalogFailure = null,
  onRetryCatalog,
  onLocalModelRemoved,
  service = null,
  onRetryService,
  onChooseModel,
  navigation,
}: {
  query?: string;
  onQuery?: (query: string) => void;
  providerMatches?: boolean;
  onProviderMatch?: (matches: boolean) => void;
  accessMatches?: boolean;
  onAccessMatch?: (matches: boolean) => void;
  navigation?: SettingsNavigation;
  providerSettings: ProviderSettings | undefined;
  settings: ReturnType<typeof useProviderSettings>;
  agentAccess: AgentAccess | undefined;
  access: ReturnType<typeof useAgentAccess>;
  reader: string | null;
  locale: string;
  writeClipboard?: (text: string) => Promise<void>;
  /** A provider sign-in finished: the revision it left, where read. */
  onSignInTerminal: (
    providerId: string,
    identity: string | null,
  ) => Promise<string | undefined>;
  /** The local model lists, where the agent runs and the host offers them. */
  localModelHost: LocalModelHost | null;
  /** The provider lane on this computer, the local AI. */
  localProviderId: string | undefined;
  catalogStatus: "ready" | "loading" | "failed";
  /** The refusal the catalogue read answered, while it is failed. */
  catalogFailure?: string | null;
  onRetryCatalog: () => void;
  onLocalModelRemoved: () => void;
  /** Where the agent service is, as it last published; null before its
   * first status. */
  service?: AgentServiceStatus | null;
  /** Starts the service again after it published a refusal a new start can
   * move on. */
  onRetryService?: () => void;
  /** Opens the agent's model picker, where the reading model is picked. */
  onChooseModel?: () => void;
}) {
  const t = useStrings();
  const offer = useAgentOffer();
  const searchId = useId();
  const panel = useRef<HTMLDivElement>(null);
  const [revealLane, setRevealLane] = useState<{
    id: string;
    request: number;
  } | null>(null);
  const revealRequest = useRef(0);
  useLayoutEffect(() => {
    if (!navigation || reader === null) return;
    let cancelPending: (() => void) | null = null;
    const unregister = navigation.registerReveal(
      "agent",
      reader,
      (item) =>
        new Promise<HTMLElement | null>((resolve) => {
          cancelPending?.();
          const root = panel.current;
          if (!root) {
            resolve(null);
            return;
          }
          const parts = item.split(":");
          const lane =
            parts[0] === "agent-provider" || parts[0] === "agent-model"
              ? decodeURIComponent(parts[1] ?? "")
              : null;
          if (lane)
            setRevealLane({ id: lane, request: ++revealRequest.current });
          let observer: MutationObserver | null = null;
          let alive = true;
          const cancel = () => {
            alive = false;
            observer?.disconnect();
            resolve(null);
          };
          const finish = (target: HTMLElement | null) => {
            if (!alive) return;
            alive = false;
            observer?.disconnect();
            if (cancelPending === cancel) cancelPending = null;
            resolve(target);
          };
          cancelPending = cancel;
          const attempt = () => {
            if (!alive) return;
            const byAttribute = (
              scope: ParentNode,
              selector: string,
              key: string,
              value: string,
            ) =>
              [...scope.querySelectorAll<HTMLElement>(selector)].find(
                (element) => element.getAttribute(key) === value,
              ) ?? null;
            const group = lane
              ? byAttribute(root, "[data-lane]", "data-lane", lane)
              : null;
            let target = byAttribute(
              root,
              "[data-settings-item]",
              "data-settings-item",
              item,
            );
            if (group && parts[0] === "agent-provider") {
              const action = parts[2] ?? "details";
              target =
                action === "details"
                  ? group.querySelector<HTMLElement>(
                      '[data-slot="lane-expander"]',
                    )
                  : action === "toggle"
                    ? group.querySelector<HTMLElement>('[role="switch"]')
                    : action === "models"
                      ? group.querySelector<HTMLElement>(
                          '[data-slot="local-ai"], [data-slot="local-models"]',
                        )
                      : action === "model-add"
                        ? group.querySelector<HTMLElement>(
                            '[data-slot="local-model-add"] input',
                          )
                        : action === "key" &&
                            group.querySelector('input[type="password"]')
                          ? group.querySelector<HTMLInputElement>(
                              'input[type="password"]',
                            )
                          : byAttribute(
                              group,
                              "[data-settings-action]",
                              "data-settings-action",
                              action,
                            );
            } else if (group && parts[0] === "agent-model") {
              const model = byAttribute(
                group,
                "[data-model]",
                "data-model",
                decodeURIComponent(parts[2] ?? ""),
              );
              target =
                model && parts[3]
                  ? byAttribute(
                      model,
                      "[data-settings-action]",
                      "data-settings-action",
                      parts[3],
                    )
                  : (model?.querySelector<HTMLElement>("h6") ?? null);
              if (target?.matches(":disabled"))
                target = model?.querySelector<HTMLElement>("h6") ?? null;
            } else if (parts[0] === "agent-task") {
              const task = byAttribute(
                root,
                "[data-task-kind]",
                "data-task-kind",
                decodeURIComponent(parts[1] ?? ""),
              );
              target =
                task?.querySelector<HTMLElement>("button:not(:disabled), th") ??
                null;
            }
            if (
              !target &&
              group &&
              parts[0] === "agent-provider" &&
              !["models", "model-add"].includes(parts[2] ?? "") &&
              group.querySelector('[data-slot="lane-details"]')
            )
              target = group.querySelector<HTMLElement>(
                '[data-slot="lane-expander"]',
              );
            if (target?.matches(":disabled"))
              target =
                group?.querySelector<HTMLElement>(
                  '[data-slot="lane-expander"]',
                ) ??
                target
                  .closest("details")
                  ?.querySelector<HTMLElement>("summary") ??
                null;
            if (target) {
              for (
                let details = target.closest("details");
                details;
                details = details.parentElement?.closest("details") ?? null
              )
                if (!details.open) details.open = true;
              if (
                !target.matches(
                  "button, input, select, textarea, summary, [tabindex]",
                )
              )
                target.tabIndex = -1;
              finish(target);
              return;
            }
            const source = navigation
              .getSnapshot()
              .sources.find((source) =>
                source.items.some((entry) => entry.id === item),
              );
            const modelTarget =
              parts[0] === "agent-model" ||
              (parts[0] === "agent-provider" && parts[2] === "model-add");
            const modelUnavailable =
              modelTarget &&
              group?.querySelector(
                '[data-slot="local-models-read"], [data-slot="local-models-lane"], [data-slot="local-models-unreadable"], [data-slot="local-models-lanes"]',
              );
            const taskUnavailable =
              parts[0] === "agent-task" &&
              root.querySelector(
                '[data-slot="task-models-lists"], [data-slot="task-models-catalog"], [data-slot="task-models-unreadable"]',
              );
            const modelSettled =
              modelTarget &&
              group?.querySelector(
                '[data-slot="local-models"][data-settings-read="ready"]',
              );
            const taskSettled =
              parts[0] === "agent-task" &&
              root.querySelector('[data-settings-tasks-read="ready"]');
            if (
              !source ||
              modelUnavailable ||
              taskUnavailable ||
              modelSettled ||
              taskSettled ||
              source.state === "failed" ||
              source.state === "unavailable"
            )
              finish(null);
          };
          observer = new MutationObserver(attempt);
          observer.observe(root, {
            subtree: true,
            childList: true,
            attributes: true,
          });
          attempt();
        }),
    );
    return () => {
      unregister();
      cancelPending?.();
    };
  }, [navigation, reader]);
  // The way on for a lane a task cannot run on yet is in that provider's
  // own settings above: they are opened and brought into view.
  const showProvider = (provider: string) => {
    const group = [
      ...(panel.current?.querySelectorAll<HTMLElement>("li[data-provider]") ??
        []),
    ].find((held) => held.dataset.provider === provider);
    if (!group) return;
    for (
      let open = group.closest("details");
      open;
      open = open.parentElement?.closest("details") ?? null
    )
      open.open = true;
    // The provider's first connection row, with its details opened.
    const expander = group.querySelector<HTMLElement>(
      "[data-slot=lane-expander]",
    );
    if (expander?.getAttribute("aria-expanded") === "false") expander.click();
    group.scrollIntoView({ block: "nearest" });
    expander?.focus();
  };
  const query = settingsQuery.trim().toLocaleLowerCase();
  const titleMatches = (title: string) =>
    Boolean(query) && offerMatches([title], query);
  const providerTitleMatches = titleMatches(t("desktop.providers.title"));
  const accessTitleMatches = titleMatches(t("desktop.automation_access.title"));
  const tasksTitleMatches = titleMatches(
    t("desktop.providers.task_models_title"),
  );
  const tasksOffered = Boolean(localModelHost?.chooseTask);
  const tasksVisible = tasksOffered && (!query || tasksTitleMatches);
  // Each section is drawn as soon as its own read answers, and says on its
  // own while it is read; one that has not answered yet cannot be said not to
  // match a search, so it stays shown.
  const providerVisible =
    Boolean(providerSettings) &&
    (!query ||
      providerTitleMatches ||
      providerMatches ||
      settings.read.kind === "loading");
  // While the settings are unread, where the service stands says why: the host
  // answers busy until it admits the service, the admitted service answers
  // not signed in until it takes up the person's session, and a service that
  // stopped (or never starts) published its reason, which a read then fails
  // on. Only a read that failed otherwise is the section's own failure.
  const stopped =
    service?.state === "refused" || service?.state === "stopped"
      ? service
      : null;
  const read = settings.read;
  const wait: ProviderServiceWait | null =
    read.kind === "ready" || read.kind === "unavailable"
      ? null
      : read.kind === "loading"
        ? service?.state === "ready"
          ? null
          : { state: "starting" }
        : read.code === "busy"
          ? { state: "starting" }
          : stopped
            ? {
                state: "stopped",
                words: serviceWords(t, stopped) ?? "",
                ...(stopped.state === "refused" && onRetryService
                  ? { onRetry: onRetryService }
                  : {}),
              }
            : settingsAwaitStart(read.code)
              ? { state: "starting" }
              : null;
  const accessVisible =
    Boolean(agentAccess) &&
    (!query ||
      accessTitleMatches ||
      accessMatches ||
      access.read.kind === "loading");
  return (
    <div ref={panel} className="grid gap-6 p-3">
      {onQuery && (
        <Field>
          <FieldLabel htmlFor={searchId}>
            {t("desktop.settings.agent_search")}
          </FieldLabel>
          <Input
            id={searchId}
            type="search"
            value={settingsQuery}
            onChange={(event) => onQuery(event.currentTarget.value)}
          />
        </Field>
      )}
      {providerSettings && (
        <SettingsDisclosure
          item="agent-providers"
          title={t("desktop.providers.title")}
          visible={providerVisible}
          searching={Boolean(query)}
        >
          {providerSettings &&
            (settings.read.kind === "ready" ? (
              <ProviderSettingsSection
                revealLane={revealLane}
                query={providerTitleMatches ? "" : query}
                embedded
                onMatch={onProviderMatch}
                providers={settings.read.value.providers}
                signIn={providerSettings.signIn}
                signInProviders={settings.read.value.signInProviders}
                signInMethods={settings.read.value.signInMethods}
                consoleSignInCommand={settings.read.value.consoleSignInCommand}
                revisions={settings.read.value.revisions}
                readsPending={settings.read.value.readsPending}
                identity={reader}
                busyId={settings.busyId}
                outcomes={settings.outcomes}
                onSave={settings.save}
                onTurnOff={settings.turnOff}
                onTurnOn={settings.turnOn}
                onReset={settings.reset}
                onSignOut={settings.signOut}
                onRefresh={settings.refresh}
                onSignInTerminal={onSignInTerminal}
                lanes={offer?.lanes}
                localModels={
                  localModelHost
                    ? (lane) => {
                        const listed =
                          offer?.modelLanes.find(
                            (held) => held.id === lane.id,
                          ) ?? null;
                        // The lane on this computer is the local AI: its
                        // program and its model list together.
                        return lane.id === localProviderId ? (
                          <LocalAi
                            key={lane.id}
                            lanes={listed ? [listed] : []}
                            status={catalogStatus}
                            failure={catalogFailure}
                            onRetry={onRetryCatalog}
                            host={localModelHost}
                            locale={locale}
                            onRemoved={onLocalModelRemoved}
                          />
                        ) : (
                          <LocalModels
                            key={lane.id}
                            lane={listed}
                            laneStatus={catalogStatus}
                            laneFailure={catalogFailure}
                            onRetryLane={onRetryCatalog}
                            host={localModelHost}
                            locale={locale}
                            onRemoved={onLocalModelRemoved}
                          />
                        );
                      }
                    : undefined
                }
              />
            ) : wait ? (
              // The settings are read again on the status the service
              // publishes next: a wait, not a failure to retry.
              <ProviderSettingsWaiting
                embedded
                wait={wait}
                lanes={offer ? [...offer.lanes.values()] : []}
              />
            ) : settings.read.kind === "failed" ? (
              <SectionFailure
                words={t("desktop.providers.load_failed")}
                onRetry={settings.refresh}
              />
            ) : (
              <ReadState read={settings.read} icon="settings" />
            ))}
        </SettingsDisclosure>
      )}
      {agentAccess && (
        <SettingsDisclosure
          item="agent-access"
          title={t("desktop.automation_access.title")}
          visible={accessVisible}
          searching={Boolean(query)}
        >
          {agentAccess &&
            (access.read.kind === "ready" ? (
              <AgentAccessSection
                query={accessTitleMatches ? "" : query}
                embedded
                onMatch={onAccessMatch}
                credentials={access.read.value.credentials}
                locale={locale}
                busyId={access.busyId}
                outcomes={access.outcomes}
                issuing={access.issuing}
                issueRefusal={access.issueRefusal}
                issued={access.issued}
                onIssue={access.issue}
                onCloseIssue={access.closeIssue}
                onRevoke={access.revoke}
                onRefresh={access.refresh}
                onCopy={writeClipboard}
              />
            ) : access.read.kind === "failed" ? (
              <SectionFailure
                words={t("desktop.agent.read_failed")}
                onRetry={access.refresh}
              />
            ) : (
              <ReadState read={access.read} icon="settings" />
            ))}
        </SettingsDisclosure>
      )}
      {localModelHost && tasksOffered && (
        <SettingsDisclosure
          item="agent-tasks"
          title={t("desktop.providers.task_models_title")}
          visible={tasksVisible}
          searching={Boolean(query)}
        >
          <TaskAssignments
            host={localModelHost}
            catalogStatus={catalogStatus}
            catalogFailure={catalogFailure}
            onRetryCatalog={onRetryCatalog}
            onShowProvider={providerSettings ? showProvider : undefined}
            onChooseReadingModel={onChooseModel}
            service={service}
          />
        </SettingsDisclosure>
      )}
      {query && !providerVisible && !accessVisible && !tasksVisible && (
        <p role="status">{t("desktop.settings.agent_search_empty")}</p>
      )}
    </div>
  );
}
