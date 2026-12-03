import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
  type Ref,
} from "react";
import { Button } from "@/components/ui/button";
import { formatViewLink, isCadrumoLink } from "../shell/navigation/links";
import { NAVIGATION } from "../shell/navigation/projection";
import { Icon } from "@/components/ui/icon";
import { failureCode } from "../errors";
import { useAgentAccess, type AgentAccess } from "../shell/agentAccess";
import {
  modelDisplayName,
  providerModelsToDownload,
} from "../shell/agentCatalog";
import { wayIdOf } from "../shell/agentOffer";
import { AgentOfferContext } from "../shell/agentOfferContext";
import { acceptedExtensions, DocumentLister } from "../shell/agentDocuments";
import { useDocumentInventory } from "../shell/agentDocumentInventory";
import { useStagedDocuments } from "../shell/agentStaging";
import {
  MovementNotice,
  movementRefusalWords,
  type HandedMovement,
} from "./agent/MovementNotice";
import { useAgentDrops } from "../shell/agentDrops";
import { DropOverlay } from "./agent/DropOverlay";
import { StagedAttachmentsDialog } from "./agent/StagedAttachmentsDialog";
import {
  newestReply,
  useAgentStatus,
  useLiveConversation,
} from "../shell/agentLive";
import type { AgentSession, AgentToolRefusal } from "../shell/agentSession";
import {
  archivedCount,
  newestRanWith,
  replyFacts,
  useAgentRead,
  useConversationGroups,
  type AgentViews,
} from "../shell/agentViews";
import { queuedWords, runStateWords } from "../shell/agentWords";
import { labelled } from "../shell/compose";
import {
  useProviderSettings,
  type ProviderSettings,
} from "../shell/providerSettings";
import { useStrings } from "../shell/strings";
import type { OpenMenu } from "./ContextMenu";
import { AgentHeader } from "./agent/AgentHeader";
import type { AgentColumnView, Panel } from "./agent/agentColumnView";
import { refusalWords, serviceWords } from "./agent/agentRefusalWords";
import {
  askedAgain,
  modelListState,
  modelListStateWords,
} from "../shell/modelListState";
import { agentSending } from "./agent/agentSending";
import { AgentSettingsDestination } from "./agent/AgentSettingsDestination";
import type {
  SettingsNavigation,
  SettingsSnapshot,
} from "../shell/settingsNavigation";
import { AgentWelcome } from "./agent/AgentWelcome";
import { Composer } from "./agent/Composer";
import { documentSource } from "./agent/DocumentMentions";
import { HistoryList } from "./agent/HistoryList";
import { ReadState } from "./agent/ReadState";
import { ReplyFacts } from "./agent/ReplyFacts";
import { RunPrompts } from "./agent/RunPrompts";
import { useShownTranscript } from "./agent/useShownTranscript";
import { ColumnNotice, type EngineNotice } from "./agent/ColumnNotice";
import { ConversationDocuments } from "./agent/ConversationDocuments";
import { SkillDialog } from "./agent/SkillDialog";
import { useSkillInventory } from "./agent/SlashSuggestions";
import { useAgentCatalog } from "./agent/useAgentCatalog";
import { useLocalModelHosts } from "./agent/useLocalModelHosts";
import type { SkillCommand } from "../shell/agentSkills";
import { Transcript } from "./agent/Transcript";
import { LaneSwitchNotice } from "./agent/LaneSwitchNotice";
import type {
  AgentSelection,
  ModelOption,
  ProviderOption,
} from "./agent/types";

// What the composer is given while nothing serves it: nothing. Sending,
// adding files and choosing a model each say they are not available yet.
const NO_PROVIDERS: ProviderOption[] = [];
const NO_MODELS: Record<string, ModelOption[]> = {};
const NO_SELECTION: AgentSelection = {
  providerId: "",
  wayId: "",
  modelId: "",
};
const CLOSED_SETTINGS: SettingsSnapshot = {
  isOpen: false,
  visit: 0,
  request: 0,
  location: { section: "appearance" },
  takeFocus: false,
  query: "",
  sources: [],
  mounts: {},
};
const noSettingsSubscription = () => () => {};
const closedSettingsSnapshot = () => CLOSED_SETTINGS;
// What a new conversation sets: the column already holding all of it is on a
// new conversation, and starting one there would change nothing.
const NEW_CONVERSATION = {
  panel: "none",
  conversationId: null,
  pending: null,
  sending: false,
  interactionId: null,
  chosen: null,
  carryFrom: null,
  changeAsk: null,
  sendFailure: null,
} as const satisfies Partial<AgentColumnView>;

export type AgentColumnControl = {
  /** Shows the conversation with the model picker open. */
  openModelPicker(): void;
  /** Stages the Libro movement `transactionId` on the next message of the
   * conversation shown, starting one where none is: nothing is sent. */
  attachMovement(transactionId: string): void;
};

/**
 * The agent column's content: its header, the conversation or the history,
 * and the composer; it also owns the portalled settings. What it shows comes from the host's agent
 * views, read as the signed-in profile's, and a conversation is kept up to
 * date from the host's agent session as replies are written. A host that
 * serves neither leaves every one of its doors saying it is not available
 * yet, and so does what the agent does not serve, such as a conversation's
 * documents. Nothing here is made up: the providers, models and what each can
 * do are the agent's own catalog, a conversation's records are what the agent
 * kept of its runs, and only what the person sends is sent.
 */
export function AgentColumn({
  agent,
  session,
  providerSettings,
  agentAccess,
  writeClipboard,
  reader,
  shown,
  locale,
  body,
  trailing,
  onToggleMaximize,
  onMenu,
  onToolRefused,
  onOpenLink,
  onOpenView,
  control,
  setupSettled = null,
  settingsNavigation,
  onChooseReadingModel,
}: {
  agent: AgentViews | undefined;
  /** Sending and the live stream, where the host offers them. */
  session: AgentSession | undefined;
  /** The profile's model providers and their keys, where the host offers
   * them. */
  providerSettings: ProviderSettings | undefined;
  /** The keys the profile issued to agents outside Cadrumo, where the host
   * offers them. */
  agentAccess?: AgentAccess;
  /** Puts text on the clipboard, where the host offers it. */
  writeClipboard?: (text: string) => Promise<void>;
  /** Whose the conversations are: the signed-in profile, or null while the
   * account withholds them. */
  reader: string | null;
  /** The column is on screen: only then is anything read. */
  shown: boolean;
  locale: string;
  /** The area the keyboard is given when the column is. */
  body: Ref<HTMLElement>;
  /** The column's own controls, after the conversation's. */
  trailing: ReactNode;
  onToggleMaximize: () => void;
  /** Opens a context menu, drawn by the shell. */
  onMenu?: OpenMenu;
  /** Told when the conversation shown has a tool call the product refused,
   * keyed by its reply and call. */
  onToolRefused?: (key: string, refusal: AgentToolRefusal) => void;
  /** Opens an address a reply links to, in the system browser. */
  onOpenLink?: (url: string) => void;
  /** Opens a `cadrumo:` link a reply carries, or says why it cannot.
   * `opened` is told the register view that opened, once it is shown. */
  onOpenView?: (url: string, opened?: (view: string) => void) => void;
  /** The last setup that settled, by operation: what this computer holds may
   * have changed, so the catalog is read again. */
  setupSettled?: string | null;
  control?: Ref<AgentColumnControl>;
  settingsNavigation?: SettingsNavigation;
  onChooseReadingModel?: () => void;
}) {
  const t = useStrings();
  const destination = useSyncExternalStore(
    settingsNavigation?.subscribe ?? noSettingsSubscription,
    settingsNavigation?.getSnapshot ?? closedSettingsSnapshot,
  );
  const settingsEligible =
    reader !== null && Boolean(providerSettings || agentAccess);
  const settingsOpen =
    settingsEligible &&
    destination.isOpen &&
    destination.location.section === "agent";
  const [setupCheck, setSetupCheck] = useState<{
    reader: string;
    conversation: string | null;
  } | null>(null);
  const currentReader = useRef(reader);
  currentReader.current = reader;
  // What the column is showing belongs to the profile it was shown for: a
  // new reader starts on a new conversation with nothing open, and nothing
  // asked or chosen for the last one carries over.
  const [view, setView] = useState<AgentColumnView>({
    reader,
    panel: "none",
    archived: false,
    conversationId: null,
    chosen: null,
    carryFrom: null,
    carried: null,
    changeAsk: null,
    sending: false,
    interactionId: null,
    pending: null,
    sendFailure: null,
    sendFit: null,
    archiveFailure: null,
    historyBusy: false,
    draft: { key: 0, text: "" },
    revision: 0,
  });
  if (view.reader !== reader)
    setView({
      reader,
      panel: "none",
      archived: false,
      conversationId: null,
      chosen: null,
      carryFrom: null,
      carried: null,
      changeAsk: null,
      sending: false,
      interactionId: null,
      pending: null,
      sendFailure: null,
      sendFit: null,
      archiveFailure: null,
      historyBusy: false,
      draft: { key: view.draft.key + 1, text: "" },
      revision: 0,
    });
  const { panel, archived, conversationId, revision } = view;
  const promptOwner = useMemo(
    () => ({ reader, conversationId, session }),
    [reader, conversationId, session],
  );
  const currentPromptOwner = useRef(promptOwner);
  currentPromptOwner.current = promptOwner;
  const pendingPrompt = useRef<{
    owner: typeof promptOwner;
    id: string;
  } | null>(null);
  useEffect(
    () => () => {
      const retired = pendingPrompt.current;
      if (retired?.owner !== promptOwner) return;
      pendingPrompt.current = null;
      setView((held) =>
        held.interactionId === retired.id
          ? { ...held, interactionId: null, sending: false }
          : held,
      );
    },
    [promptOwner],
  );
  const currentSend = useRef<string | null>(null);
  currentSend.current = view.pending?.id ?? null;
  const change = (next: Partial<typeof view>) =>
    setView((held) => ({ ...held, ...next }));

  const readable = agent !== undefined && reader !== null && shown;
  const status = useAgentStatus(session, reader, readable || settingsOpen);
  const ready = status?.state === "ready";
  const unsupported =
    status?.state === "refused" && status.code === "agent_platform_unsupported";
  // A service that published a refusal is started again by the person; how
  // that start ends is the next status it publishes.
  const retryService =
    status?.state === "refused" && !unsupported && session?.retry
      ? () => {
          void session
            .retry?.()
            .catch((error: unknown) =>
              change({ sendFailure: failureCode(error) }),
            );
        }
      : undefined;
  // A signed-in profile can precede its agent service. Reopening this gate
  // also refreshes reads after the service has recovered.
  const serviceReadable = readable && (!session || ready);
  // The conversations are read while the history is open, and while one of
  // them is shown or is about to be carried into a new one, for its title.
  // Opening the history asks again, so it is never the list from the last
  // time.
  const historyOpen = panel === "history";
  const documentsOpen = panel === "documents";
  const wanted =
    historyOpen || conversationId !== null || view.carryFrom !== null;
  const readConversations = useMemo(
    () =>
      reader !== null && serviceReadable && agent && (historyOpen || wanted)
        ? () => agent.conversations()
        : null,
    [reader, serviceReadable, agent, historyOpen, wanted],
  );
  // Asked again once a reply has finished, for a title the agent gave.
  const conversations = useAgentRead(readConversations, revision);
  // The conversation shown, read whenever it is shown again and followed
  // while it is.
  const conversationShown = panel === "none" && conversationId !== null;
  const onSettled = useCallback(
    () => setView((held) => ({ ...held, revision: held.revision + 1 })),
    [],
  );
  const live = useLiveConversation({
    views: agent,
    session,
    conversationId,
    enabled: serviceReadable && conversationShown,
    onSettled,
    onToolRefused,
  });
  const pending =
    view.reader === reader && view.pending?.conversationId === conversationId
      ? view.pending
      : null;
  // The conversations the window lists name the earlier one a message was
  // carried from.
  const titles = useMemo(
    () =>
      conversations.kind === "ready"
        ? new Map(
            conversations.value
              .filter((record) => record.title)
              .map((record) => [record.id, record.title] as const),
          )
        : undefined,
    [conversations],
  );
  const history = useShownTranscript(live.read, pending, locale, t, titles);
  // What the agent served of the conversation's replies beside their words: the
  // state of the newest, what they ran with, and the tokens they used.
  const newest =
    live.read.kind === "ready" ? newestReply(live.read.value) : undefined;
  const facts = useMemo(
    () =>
      live.read.kind === "ready"
        ? replyFacts(live.read.value, locale, t)
        : { ranWith: null, usage: null },
    [live.read, locale, t],
  );
  // cadrumo-agent's skills, which `/` lists, and the skill command shown.
  const skills = useSkillInventory(session);
  const reviewSkill = useMemo(() => session?.skill?.bind(session), [session]);
  const verifySkill = useMemo(
    () => session?.verifySkill?.bind(session),
    [session],
  );
  const [skillShown, setSkillShown] = useState<SkillCommand | null>(null);
  const [pickerRequests, setPickerRequests] = useState(0);
  // How many times the model picker opened: each opening reads the catalog.
  const [pickerOpened, setPickerOpened] = useState(0);
  const onPickerOpened = useCallback(
    () => setPickerOpened((count) => count + 1),
    [],
  );
  const openModelPicker = useCallback(() => {
    setView((held) => ({ ...held, panel: "none" }));
    setPickerRequests((count) => count + 1);
  }, []);
  // The movement a page handed over, staged as it is stored; the handle
  // stays the same while what it does follows the column.
  const attachMovementNow = useRef<(transactionId: string) => void>(() => {});
  const attachMovement = useCallback(
    (transactionId: string) => attachMovementNow.current(transactionId),
    [],
  );
  useImperativeHandle(
    control,
    () => ({
      openModelPicker,
      attachMovement,
    }),
    [openModelPicker, attachMovement],
  );
  const { localModelHost, readingHost, listChanges, engineChanges } =
    useLocalModelHosts(session, ready);
  // The agent's settings belong to the signed-in profile, and are read only
  // while they are open: the first time behind one loader, and after that
  // again behind what was read last, each time they open.
  const [opens, setOpens] = useState({
    reader,
    open: false,
    request: 0,
    count: 0,
  });
  const opened =
    opens.reader !== reader
      ? Number(settingsOpen)
      : opens.count +
        Number(
          settingsOpen &&
            (!opens.open || opens.request !== destination.request),
        );
  if (
    opens.reader !== reader ||
    opens.open !== settingsOpen ||
    opens.request !== destination.request
  )
    setOpens({
      reader,
      open: settingsOpen,
      request: destination.request,
      count: opened,
    });
  const needsCredential =
    status?.state === "refused" &&
    status.code === "agent_provider_credential_missing";
  const settings = useProviderSettings(
    providerSettings,
    reader,
    settingsOpen || needsCredential,
    opened,
    status,
  );
  const previousLogins = useRef<{ reader: string; lanes: Set<string> } | null>(
    null,
  );
  useEffect(() => {
    if (reader === null || settings.read.kind !== "ready") {
      previousLogins.current = null;
      return;
    }
    if (settings.read.value.readsPending) return;
    const lanes = new Set(
      settings.read.value.providers
        .filter(
          (lane) =>
            lane.mode !== "disabled" && lane.cliState === "installed_signed_in",
        )
        .map((lane) => lane.id),
    );
    const prior = previousLogins.current;
    previousLogins.current = { reader, lanes };
    if (
      needsCredential &&
      prior?.reader === reader &&
      [...lanes].some((id) => !prior.lanes.has(id))
    ) {
      void session?.retry?.().catch((error: unknown) => {
        if (currentReader.current === reader)
          setView((held) => ({ ...held, sendFailure: failureCode(error) }));
      });
    }
  }, [needsCredential, reader, session, settings.read]);
  // The host cannot read the settings while the service starts the agent, so
  // they are read again each time the service publishes the agent ready. The
  // lanes the agent serves follow the engine it runs under, so they are also
  // read again once an engine is chosen, without the settings being opened
  // again.
  const { refresh: refreshSettings, reread: rereadSettings } = settings;
  const wasReady = useRef(ready);
  useEffect(() => {
    const turnedReady = ready && !wasReady.current;
    wasReady.current = ready;
    if (engineChanges > 0 && ready) refreshSettings();
    else if (turnedReady) rereadSettings();
  }, [engineChanges, ready, refreshSettings, rereadSettings]);
  // The provider settings records as served, which the offer carries per lane.
  const settingsRecords =
    settings.read.kind === "ready" ? settings.read.value.records : null;
  const settingsAnswer = useMemo(
    () => (settingsRecords ? { providers: settingsRecords } : null),
    [settingsRecords],
  );
  const ranWith =
    conversationId !== null && live.read.kind === "ready"
      ? newestRanWith(live.read.value)
      : undefined;
  // A conversation that has run is fixed to the lane it ran on: its next
  // message goes there, and another lane is a new conversation carrying it.
  const fixedWay = ranWith?.provider
    ? wayIdOf(ranWith.provider, ranWith.transport)
    : null;
  const agentCatalog = useAgentCatalog({
    t,
    reader,
    session,
    status,
    readingHost,
    setupSettled,
    settingsChanges: settings.changes,
    settings: settingsAnswer,
    opened,
    listChanges,
    pickerOpened,
    chosen: view.chosen,
    ranWith,
    fixedWay,
  });
  const {
    catalog,
    catalogBusy,
    lists,
    offer,
    selection,
    provider: onProvider,
    remember,
  } = agentCatalog;

  const current =
    conversations.kind === "ready" && conversationId !== null
      ? conversations.value.find((record) => record.id === conversationId)
      : undefined;
  // The conversation a first message is about to carry from.
  const carrySource =
    conversations.kind === "ready" && view.carryFrom !== null
      ? conversations.value.find((record) => record.id === view.carryFrom)
      : undefined;
  // Archiving is the agent's, for the whole chain and for good: the history
  // offers it where the host does, and never an undo.
  const archiveHost = session?.archive ? session : undefined;
  const historyAction = useRef(false);
  const mutateHistory = async (id: string, action: "archive" | "delete") => {
    const perform = session?.[action];
    if (!perform || historyAction.current) return;
    historyAction.current = true;
    change({ archiveFailure: null, historyBusy: true });
    let failure: string | null = null;
    try {
      await perform(id);
    } catch (error: unknown) {
      failure = failureCode(error);
    } finally {
      historyAction.current = false;
    }
    if (currentReader.current !== reader) return;
    setView((held) => {
      const removed =
        action === "delete" &&
        (failure === null ||
          failure === "agent_conversation_delete_incomplete") &&
        held.conversationId === id;
      return {
        ...held,
        historyBusy: false,
        archiveFailure: failure,
        revision: held.revision + 1,
        ...(removed
          ? {
              conversationId: null,
              pending: null,
              sending: false,
              chosen: null,
              carryFrom: null,
              changeAsk: null,
              draft: { key: held.draft.key + 1, text: "" },
            }
          : {}),
      };
    });
  };
  // Renaming is offered where the host renames. A refusal is said where the
  // rename was asked: in the history, or over the composer for the header.
  const renameHost = session?.rename ? session : undefined;
  const rename = (id: string, title: string, where: "history" | "header") => {
    const said = (code: string | null) =>
      change(
        where === "history" ? { archiveFailure: code } : { sendFailure: code },
      );
    said(null);
    renameHost?.rename?.(id, title).then(
      () => setView((held) => ({ ...held, revision: held.revision + 1 })),
      (error: unknown) => said(failureCode(error)),
    );
  };
  const open = useCallback((id: string) => {
    pendingPrompt.current = null;
    setView((held) => ({
      ...held,
      panel: "none",
      conversationId: id,
      pending: null,
      sending: false,
      interactionId: null,
      // A conversation opened runs with its own choice, not the last one's.
      chosen: held.conversationId === id ? held.chosen : null,
      carryFrom: null,
      changeAsk: null,
      sendFailure: null,
      archiveFailure: null,
    }));
  }, []);
  // The conversation a first message starts keeps the choice it was sent
  // with.
  const started = useCallback(
    (id: string) =>
      setView((held) => ({
        ...held,
        panel: "none",
        conversationId: id,
        sendFailure: null,
        archiveFailure: null,
      })),
    [],
  );
  const toggle = (next: Panel) =>
    change({ panel: panel === next ? "none" : next });
  const localProvider =
    settings.read.kind === "ready"
      ? settings.read.value.providers.find((lane) => lane.authKind === "none")
      : undefined;
  const access = useAgentAccess(agentAccess, reader, settingsOpen, opened);
  const refreshProviderAfterSignIn = async (
    providerId: string,
    identity: string | null,
  ) => {
    if (
      identity === null ||
      identity !== reader ||
      currentReader.current !== reader ||
      !providerSettings
    )
      return undefined;
    let revision: string | undefined;
    try {
      const answer = await providerSettings.status();
      if (currentReader.current !== reader || identity !== reader)
        return undefined;
      revision = answer.providers.find(
        (record) => record.id === providerId,
      )?.revision;
      // The settings show this read rather than asking for another.
      settings.accept(answer);
    } catch {
      // A failed direct read must never make retry available with the old
      // revision; the settings are read again instead.
      if (currentReader.current === reader && identity === reader)
        settings.refresh();
    }
    if (currentReader.current !== reader || identity !== reader)
      return undefined;
    return typeof revision === "string" && /^[0-9a-f]{64}$/.test(revision)
      ? revision
      : undefined;
  };
  const openSettings =
    settingsEligible && settingsNavigation
      ? () => {
          settingsNavigation.open({
            section: "agent",
            item: "agent-providers",
          });
        }
      : undefined;
  const openAgentSettings =
    settingsEligible && settingsNavigation
      ? () => {
          settingsNavigation.open({ section: "agent" });
        }
      : undefined;
  const pickerSettings = (models: boolean) =>
    settingsEligible && settingsNavigation
      ? (lane?: { id: string }) => {
          const id = lane?.id ?? (models ? localProvider?.id : undefined);
          settingsNavigation.open({
            section: "agent",
            item: id
              ? `agent-provider:${encodeURIComponent(id)}:${models ? "models" : "details"}`
              : "agent-providers",
          });
        }
      : undefined;
  const openPickerSettings = pickerSettings(false);
  const openModelSettings = pickerSettings(true);

  // The stored documents the next message names: chosen with `@`, or
  // attached and stored first. A send that does not go keeps them.
  const [documentsVersion, setDocumentsVersion] = useState(0);
  const [attachmentsShown, setAttachmentsShown] = useState<{
    reader: string | null;
    conversation: string | null;
  } | null>(null);
  const readAttachmentPolicy = useMemo(
    () =>
      serviceReadable && session?.attachmentPolicy
        ? session.attachmentPolicy.bind(session)
        : null,
    [serviceReadable, session],
  );
  const attachmentPolicy = useAgentRead(readAttachmentPolicy);
  const maxFileBytes =
    attachmentPolicy.kind === "ready"
      ? attachmentPolicy.value.max_file_bytes
      : null;
  const staging = useStagedDocuments({
    reader,
    conversationId,
    session,
    filterLabel: t("desktop.agent.attach_filter"),
    t,
    maxFileBytes,
    onStored: () => setDocumentsVersion((held) => held + 1),
  });
  const documents = useDocumentInventory({
    agent,
    session,
    reader,
    conversationId,
    enabled: serviceReadable,
    version: documentsVersion,
  });
  const removeDocument = async (name: string | null) => {
    if (await documents.remove?.(name))
      staging.remove(name === null ? null : `stored:${name}`);
  };
  const groups = useConversationGroups(conversations, {
    locale,
    archived,
    currentId: conversationId,
    untitled: t("desktop.agent.new_conversation"),
    documentCounts: documents.counts,
  });
  useEffect(() => {
    if (!pending?.conversationId || live.read.kind !== "ready") return;
    const delivered = live.read.value.some(
      (record) =>
        record.kind === "person" &&
        record.text === pending.text &&
        (pending.replyId
          ? record.reply_id === pending.replyId
          : !pending.previousReplies.includes(record.reply_id)),
    );
    if (!delivered) return;
    // Durable history can confirm delivery before its command returns, or
    // after the service recovered from a lost acknowledgement. Never resend
    // it or leave the composer waiting for an answer that may never arrive.
    staging.sent(pending.conversationId);
    setView((held) =>
      held.reader === reader && held.pending?.id === pending.id
        ? { ...held, sending: false, pending: null, sendFailure: null }
        : held,
    );
  }, [pending, live.read, staging, reader]);
  const lister = useMemo(
    () => (agent?.documents ? new DocumentLister(agent.documents) : null),
    [agent],
  );
  const nameDocument = staging.name;
  const mentionSources = useMemo(
    () => [
      documentSource({
        lister: reader !== null ? lister : null,
        conversationId,
        locale,
        t,
        onPick: nameDocument,
      }),
    ],
    [lister, reader, conversationId, locale, t, nameDocument],
  );
  // Files are stored in the conversation's own storage, so a conversation
  // not started yet is reserved first, as its first message would.
  const attach =
    staging.attach && session && reader !== null
      ? async (dropId?: string) => {
          let id = conversationId;
          try {
            if (id === null) {
              id = (await session.startConversation()).id;
              started(id);
              if (documentsOpen) change({ panel: "documents" });
            }
          } catch (error) {
            change({ sendFailure: failureCode(error) });
            return;
          }
          const failure = await staging.attach?.(id, dropId);
          if (failure) change({ sendFailure: failure });
        }
      : undefined;

  // A movement handed over from the Libro: stored in the conversation's own
  // storage and named for its next message, which the person sends or not.
  const [movement, setMovement] = useState<HandedMovement | null>(null);
  attachMovementNow.current = (transactionId: string) => {
    const store = session?.attachLedgerMovement?.bind(session);
    const at = { reader, conversation: conversationId };
    if (!store || !session || reader === null) {
      setMovement({
        ...at,
        kind: "refused",
        words: t("desktop.agent.movement_unavailable"),
      });
      return;
    }
    setMovement({ ...at, kind: "storing" });
    change({ panel: "none", sendFailure: null });
    void (async () => {
      let id = conversationId;
      try {
        if (id === null) {
          id = (await session.startConversation()).id;
          started(id);
        }
      } catch (error) {
        setMovement({
          ...at,
          kind: "refused",
          words: refusalWords(t, failureCode(error)),
        });
        return;
      }
      const into = { reader, conversation: id };
      try {
        const document = await store(id, transactionId);
        staging.nameIn(id, document);
        setDocumentsVersion((held) => held + 1);
        setMovement({ ...into, kind: "staged", name: document.name });
      } catch (error) {
        setMovement({
          ...into,
          kind: "refused",
          words: movementRefusalWords(t, error, maxFileBytes),
        });
      }
    })();
  };
  const movementShown =
    movement !== null &&
    movement.reader === reader &&
    movement.conversation === conversationId &&
    (movement.kind !== "staged" ||
      staging.staged.some((held) => held.id === `stored:${movement.name}`))
      ? movement
      : null;
  // Who reads what is sent: a lane that needs nothing is a server on this
  // computer, any other is its provider's.
  const selectedProvider = offer?.providers.find(
    (provider) => provider.id === selection?.providerId,
  );
  const selectedWay = selectedProvider?.ways.find(
    (way) => way.id === selection?.wayId,
  );
  const sharedWith =
    selectedProvider && selectedWay && selectedWay.authKind !== "none"
      ? selectedProvider.name
      : null;

  const dropping = useAgentDrops({
    session,
    enabled:
      shown &&
      reader !== null &&
      !!attach &&
      !historyOpen &&
      !settingsOpen &&
      status?.state === "ready",
    reader,
    conversationId,
    onDrop: (id) => {
      void attach?.(id);
    },
  });

  const {
    questionnaire,
    answering,
    answer,
    decide,
    send,
    stop,
    confirmChange,
    withdrawChange,
  } = agentSending({
    session,
    reader,
    conversationId,
    carryFrom: view.carryFrom,
    changeAsk: view.changeAsk,
    catalog,
    offer,
    selection,
    newest,
    ready,
    sending: view.sending,
    live,
    staging,
    setView,
    currentReader,
    currentSend,
    promptOwner,
    currentPromptOwner,
    pendingPrompt,
    refreshCatalog: agentCatalog.refresh,
  });

  // No provider the agent can run: a key is missing, or every lane is held
  // back. That is not a failure, and the way to a key is offered.
  const incompatible = offer?.incompatible === true;
  const noProvider =
    !incompatible &&
    ((status?.state === "refused" &&
      status.code === "agent_provider_credential_missing") ||
      (offer !== null &&
        offer.observed &&
        !offer.providers.some((provider) => provider.selectable)));
  // Where no lane can run and some lane only lacks a downloaded model, the
  // way on is downloading one rather than setting up a provider.
  // Where no lane can run and a local engine is the one that does not, the
  // way on is the engine's door rather than setting up a provider or
  // downloading a model.
  const engineNotices: EngineNotice[] = noProvider
    ? (offer?.providers ?? []).flatMap((provider) =>
        provider.ways.flatMap((way) =>
          way.engineNotRunning
            ? [
                {
                  id: way.id,
                  words: labelled(t, provider.name, way.engineNotRunning.words),
                  door: way.engineNotRunning.door,
                },
              ]
            : [],
        ),
      )
    : [];
  const engineHeld = engineNotices.length > 0 && !catalogBusy;
  // Only the local lane has models to download: a hosted provider that holds
  // nothing back is told by its own notice, whatever the local lane lacks.
  const noModelHeld =
    noProvider &&
    !engineHeld &&
    onProvider !== undefined &&
    providerModelsToDownload(onProvider);
  // Some lane can be chosen, so what is asked is a choice, not a setup.
  const laneOffered =
    offer?.providers.some((provider) => provider.selectable) === true;
  const serviceNotice = status ? serviceWords(t, status) : null;
  // A catalog read that did not answer is said, never left blank: where the
  // person's setup stands, with asking again where that is the way on, or a
  // fault with its retry. Either is said with the reference of the service's
  // log line where the refusal carries one.
  const catalogFailed = catalog.kind === "failed" ? catalog : null;
  const catalogState = catalogFailed
    ? modelListState(catalogFailed.code)
    : null;
  const catalogAsked =
    catalogFailed !== null &&
    (catalogState === null || askedAgain(catalogState));
  const notice = incompatible
    ? t("desktop.agent.service_incompatible")
    : catalogState
      ? modelListStateWords(t, catalogState)
      : catalogFailed
        ? refusalWords(t, catalogFailed.code)
        : engineHeld
          ? null
          : noModelHeld
            ? t("desktop.agent.no_installed_model")
            : noProvider
              ? laneOffered
                ? t("desktop.agent.choose_to_start")
                : t("desktop.agent.no_provider")
              : offer !== null && !offer.observed
                ? (serviceNotice ?? t("desktop.agent.lane_not_observed"))
                : serviceNotice;

  return (
    <AgentOfferContext.Provider value={offer}>
      {settingsNavigation && settingsEligible && view.reader === reader && (
        <AgentSettingsDestination
          key={reader}
          navigation={settingsNavigation}
          active={settingsOpen}
          requested={opened > 0}
          modelsOffered={Boolean(
            session?.localModels &&
            session.addLocalModel &&
            session.removeLocalModel &&
            session.resetLocalModels,
          )}
          tasksOffered={Boolean(
            session?.localModels &&
            session.addLocalModel &&
            session.removeLocalModel &&
            session.resetLocalModels &&
            session.chooseTaskModel,
          )}
          providerRequested={opened > 0 || needsCredential}
          providerReading={settingsOpen || needsCredential}
          publicCatalog={catalog.kind === "ready" ? catalog.value : null}
          listsRead={
            !readingHost
              ? "idle"
              : lists.failure || offer?.listsUnreadable
                ? "failed"
                : offer?.listsRevision
                  ? "ready"
                  : "loading"
          }
          providerSettings={providerSettings}
          settings={settings}
          agentAccess={agentAccess}
          access={access}
          reader={reader}
          locale={locale}
          writeClipboard={writeClipboard}
          onSignInTerminal={refreshProviderAfterSignIn}
          localModelHost={localModelHost}
          localProviderId={localProvider?.id}
          catalogStatus={
            catalog.kind === "ready"
              ? "ready"
              : catalog.kind === "loading"
                ? "loading"
                : "failed"
          }
          catalogFailure={catalog.kind === "failed" ? catalog.code : null}
          catalogRead={catalog.kind}
          onRetryCatalog={agentCatalog.retry}
          onLocalModelRemoved={agentCatalog.refresh}
          service={status}
          onRetryService={retryService}
          onChooseModel={onChooseReadingModel}
        />
      )}
      <div
        ref={dropping.target}
        className="relative flex min-h-0 flex-1 flex-col"
      >
        <AgentHeader
          // A conversation keeps the new-conversation heading until the agent
          // serves its title; an availability note is never a title.
          title={current?.title || t("desktop.agent.new_conversation")}
          onRename={
            renameHost && current
              ? (title) => rename(current.id, title, "header")
              : undefined
          }
          onMenu={onMenu}
          historyOpen={historyOpen}
          documentsOpen={documentsOpen}
          documentCount={
            documents.read.kind === "ready" ? documents.read.value.length : 0
          }
          onToggleDocuments={
            serviceReadable && agent?.documents
              ? () => {
                  documents.refresh();
                  toggle("documents");
                }
              : undefined
          }
          onNewConversation={
            agent
              ? () => {
                  pendingPrompt.current = null;
                  change(NEW_CONVERSATION);
                }
              : undefined
          }
          newConversationHeldBy={
            (
              Object.keys(NEW_CONVERSATION) as (keyof typeof NEW_CONVERSATION)[]
            ).every((key) => view[key] === NEW_CONVERSATION[key])
              ? t("desktop.agent.already_new")
              : undefined
          }
          onToggleHistory={agent ? () => toggle("history") : undefined}
          settingsOpen={settingsOpen}
          onToggleSettings={openAgentSettings}
          onToggleMaximize={onToggleMaximize}
          trailing={trailing}
        />
        {status?.lane === "development" && (
          // Said for as long as the lane is in use, whatever the agent's state.
          <p
            role="note"
            className="agent-lane flex shrink-0 items-start gap-2 bg-accent px-3 py-2 text-xs text-foreground"
          >
            <Icon name="alert" size="xs" className="mt-0.5 shrink-0" />
            <span>{t("desktop.agent.lane_notice")}</span>
          </p>
        )}
        <section
          ref={body}
          tabIndex={-1}
          aria-label={t("desktop.pane.agent")}
          className="agent-body flex min-h-0 flex-1 flex-col overflow-y-auto focus-visible:-outline-offset-2"
        >
          {documentsOpen ? (
            <ConversationDocuments
              documents={documents}
              reader={reader}
              conversationId={conversationId}
              session={session}
              locale={locale}
              named={staging
                .namedFor(conversationId)
                .map((document) => document.name)}
              onClose={() => change({ panel: "none" })}
              onAddFiles={attach ? () => void attach() : undefined}
              onName={(name) => {
                const document =
                  documents.read.kind === "ready"
                    ? documents.read.value.find(
                        (document) => document.name === name,
                      )
                    : undefined;
                if (document) staging.name(document);
              }}
              onRemove={
                documents.remove
                  ? (name) => void removeDocument(name)
                  : undefined
              }
            />
          ) : historyOpen ? (
            groups ? (
              <div className="flex min-h-0 flex-1 flex-col">
                {view.archiveFailure !== null && (
                  <p
                    role="alert"
                    className="flex shrink-0 items-start gap-2 px-3 pt-3 text-sm"
                  >
                    <Icon name="alert" className="mt-0.5 text-destructive" />
                    <span>{refusalWords(t, view.archiveFailure)}</span>
                  </p>
                )}
                <HistoryList
                  groups={groups}
                  viewingArchived={archived}
                  archivedCount={
                    conversations.kind === "ready"
                      ? archivedCount(conversations.value)
                      : 0
                  }
                  onToggleArchived={() => change({ archived: !archived })}
                  onOpen={open}
                  busy={view.historyBusy}
                  onArchive={
                    archiveHost
                      ? (id) => void mutateHistory(id, "archive")
                      : undefined
                  }
                  onDelete={
                    session?.delete
                      ? (id) => void mutateHistory(id, "delete")
                      : undefined
                  }
                  onRename={
                    renameHost
                      ? (id, title) => rename(id, title, "history")
                      : undefined
                  }
                  onMenu={onMenu}
                />
              </div>
            ) : (
              <ReadState read={conversations} icon="clock" />
            )
          ) : conversationId === null && !pending ? (
            <AgentWelcome />
          ) : history.kind === "ready" ? (
            // Replying again to a failed turn is the agent's to offer; until
            // a host can, Retry says it is not available.
            <>
              {live.read.kind === "failed" && (
                <p role="alert" className="px-3 py-2 text-sm text-destructive">
                  {t("desktop.agent.read_failed")}
                </p>
              )}
              <Transcript
                items={history.value}
                onOpenProviderSettings={openSettings}
                onChooseModel={openModelPicker}
                onOpenLink={(url) => {
                  // Cadrumo's own addresses never reach the browser.
                  if (!isCadrumoLink(url)) {
                    onOpenLink?.(url);
                    return;
                  }
                  const origin =
                    reader === null
                      ? null
                      : { reader, conversation: conversationId };
                  onOpenView?.(url, (opened) => {
                    // Back from setting up AEAT access, the person can have
                    // the agent check it again.
                    if (origin && opened === "profile/aeat-access")
                      setSetupCheck(origin);
                  });
                }}
              />
            </>
          ) : (
            <ReadState read={history} icon="agent" />
          )}
        </section>
        {/* The history takes the column's whole height, as the
          composer would sit under a list it does not write to. */}
        {!historyOpen && (
          <div className="grid shrink-0 gap-2 p-3 pt-0">
            {setupCheck?.reader === reader &&
              setupCheck?.conversation === conversationId && (
                <Button
                  disabled={!send || !!live.open}
                  onClick={() => {
                    if (!send) return;
                    send(t("desktop.agent.aeat_setup_resume_message"), {
                      skills: [],
                    });
                    setSetupCheck(null);
                  }}
                >
                  {t("desktop.agent.aeat_setup_check")}
                </Button>
              )}
            <RunPrompts
              key={conversationId ?? "new"}
              session={session}
              approvals={live.approvals}
              questionnaire={questionnaire}
              answering={!!answering}
              onDecide={decide}
              onAnswer={(asked, reply) => void answer(asked, reply)}
              onResolved={live.resolved}
              onOpenProfile={
                onOpenView
                  ? () => onOpenView(formatViewLink(NAVIGATION, "profile"))
                  : undefined
              }
            />
            {conversationId !== null && (
              <ReplyFacts
                state={newest?.status ? runStateWords(t, newest.status) : null}
                queued={
                  newest?.queued_messages
                    ? queuedWords(t, newest.queued_messages)
                    : null
                }
                ranWith={facts.ranWith}
                usage={facts.usage}
              />
            )}
            <ColumnNotice
              failure={view.sendFailure}
              fit={view.sendFit}
              notice={notice}
              noticeFault={catalogFailed !== null && catalogState === null}
              logRef={catalogFailed?.logRef}
              engines={engineHeld ? engineNotices : undefined}
              onRetry={catalogAsked ? agentCatalog.retry : retryService}
              onSetUpProviders={
                noProvider && !noModelHeld && !engineHeld && !laneOffered
                  ? openSettings
                  : undefined
              }
              onDownloadModels={noModelHeld ? openModelSettings : undefined}
              onOpenModelSettings={openSettings}
              onOpenProviderSettings={openSettings}
            />
            <LaneSwitchNotice
              changeAsk={view.changeAsk?.facts ?? null}
              carryFrom={
                view.carryFrom !== null
                  ? { title: carrySource?.title || null }
                  : null
              }
              carried={
                view.carried !== null &&
                view.carried.conversationId === conversationId
                  ? view.carried.carry
                  : null
              }
              modelName={(model) =>
                offer ? modelDisplayName(offer, fixedWay, model) : model
              }
              onConfirmChange={confirmChange}
              onWithdrawChange={withdrawChange}
              onBackToSource={() => {
                if (view.carryFrom !== null) open(view.carryFrom);
              }}
            />
            {movementShown && (
              <MovementNotice
                shown={movementShown}
                sharedWith={sharedWith}
                onDismiss={() => setMovement(null)}
              />
            )}
            <Composer
              key={view.draft.key}
              defaultDraft={view.draft.text}
              locale={locale}
              attachments={staging.staged}
              suggestionSources={mentionSources}
              onAddFiles={attach ? () => void attach() : undefined}
              onRemoveAttachment={staging.remove}
              onRemoveAllAttachments={() => staging.remove(null)}
              onShowAllAttachments={() =>
                setAttachmentsShown({ reader, conversation: conversationId })
              }
              providers={offer?.providers ?? NO_PROVIDERS}
              models={offer?.models ?? NO_MODELS}
              selection={selection ?? NO_SELECTION}
              // Questions are answered by a message too, so Send stays.
              running={!questionnaire && (live.working || view.sending)}
              onSend={send}
              onStop={stop}
              skills={skills}
              onSkillCommand={
                reviewSkill || verifySkill ? setSkillShown : undefined
              }
              fixedWayId={fixedWay ?? undefined}
              onSelectionChange={
                offer
                  ? (chosen) => {
                      remember(chosen);
                      // Another lane than the conversation's continues in a
                      // new conversation that carries this one's newest turns.
                      if (
                        fixedWay !== null &&
                        conversationId !== null &&
                        chosen.wayId !== fixedWay
                      ) {
                        pendingPrompt.current = null;
                        change({
                          panel: "none",
                          conversationId: null,
                          carryFrom: conversationId,
                          chosen,
                          pending: null,
                          sending: false,
                          interactionId: null,
                          changeAsk: null,
                          sendFailure: null,
                        });
                        return;
                      }
                      change({ chosen, changeAsk: null });
                    }
                  : undefined
              }
              pickerRequests={pickerRequests}
              onPickerClosed={() => setPickerRequests(0)}
              onPickerOpened={onPickerOpened}
              onDownloadModels={openModelSettings}
              onRetryCatalog={agentCatalog.refresh}
              onSignIn={openPickerSettings}
              listsFailure={lists.failure}
              onRetryLists={lists.retry}
            />
          </div>
        )}
        {skillShown && (
          <SkillDialog
            command={skillShown}
            locale={locale}
            review={reviewSkill}
            verify={verifySkill}
            onClose={() => setSkillShown(null)}
          />
        )}
        {shown &&
          attachmentsShown !== null &&
          attachmentsShown.reader === reader &&
          attachmentsShown.conversation === conversationId && (
            <StagedAttachmentsDialog
              attachments={staging.staged}
              locale={locale}
              onRemove={staging.remove}
              onRemoveAll={() => staging.remove(null)}
              onAddFiles={attach ? () => void attach() : undefined}
              onClose={() => setAttachmentsShown(null)}
              onAfterClose={() =>
                dropping.target.current
                  ?.querySelector<HTMLElement>("textarea")
                  ?.focus()
              }
            />
          )}
        <DropOverlay
          visible={dropping.drag !== null}
          armed={dropping.drag?.armed}
          fileCount={dropping.drag?.count}
          acceptedTypes={
            attachmentPolicy.kind === "ready"
              ? acceptedExtensions(attachmentPolicy.value).map((extension) =>
                  extension.toUpperCase(),
                )
              : undefined
          }
          locale={locale}
        />
      </div>
    </AgentOfferContext.Provider>
  );
}
