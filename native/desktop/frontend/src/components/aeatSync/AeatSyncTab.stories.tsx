import type { Meta, StoryObj } from "@storybook/react-vite";
import { useEffect, useMemo, useState } from "react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { aeatSyncFixture, type AeatSyncMode } from "@/dev/aeatSyncFixture";
import {
  aeatSyncPrepareFixture,
  type AeatSyncPrepareMode,
} from "@/dev/aeatSyncPrepareFixture";
import {
  aeatSyncResultsFixture,
  type AeatSyncResultsMode,
} from "@/dev/aeatSyncResultsFixture";
import {
  aeatSyncRunFixture,
  type AeatSyncRunMode,
} from "@/dev/aeatSyncRunFixture";
import { inHomeTab } from "@/dev/catalogue/HomeFrame";
import { STORY_READER, useLedgerPort } from "@/dev/LedgerStage";
import { ProvisioningStage } from "@/dev/ProvisioningStage";
import type { SetupShape } from "@/dev/setupFixture";
import type { AeatSyncPort } from "../../shell/aeatSync";
import type { AeatSyncPreselect } from "../../shell/useAeatSyncAsk";
import { useProvisioning } from "../../shell/provisioning";
import { translator } from "../../shell/strings";
import { AeatSyncTab } from "./AeatSyncTab";

// The AEAT sync tab of Home over synthetic ports: the overview, its panel
// and the checks that block (the browser, AEAT access) or
// straight on, the update as it goes, and its results. Nothing is read from
// AEAT; each story names where the update ends. Each is drawn in Home, in
// the tab's place, so its notices land in Home's status pane as they do in
// the application.

type Args = {
  /** What the status read serves. */
  status: AeatSyncMode;
  /** What the check before the update finds. */
  before: AeatSyncPrepareMode;
  /** Where the update ends. */
  run: AeatSyncRunMode;
  results: AeatSyncResultsMode;
  shape: SetupShape;
  /** What the panel offers: as served, or a long history of years and
   * modelos. */
  choices: "served" | "many";
  /** Data another page asked for, which opens the panel with it chosen. */
  asked?: AeatSyncPreselect;
};

// Modelo forms enough to fill the panel's bounded columns.
const MANY_FORMS = [
  "100",
  "111",
  "115",
  "123",
  "130",
  "131",
  "180",
  "190",
  "193",
  "200",
  "202",
  "303",
  "347",
  "349",
  "390",
];

/** The served choices stretched to a long history: fifteen years back from
 * the newest served year, and many modelos. */
function manyChoices(port: AeatSyncPort): AeatSyncPort {
  return {
    ...port,
    scope: (profile) =>
      port.scope(profile).then((scope) => {
        const newest = Math.max(...scope.filed.years.map((y) => y.year));
        const years = Array.from({ length: 15 }, (_, back) => newest - back);
        return {
          ...scope,
          filed: {
            years: years.map((year) => ({ key: String(year), year })),
            forms: MANY_FORMS.map((form) => ({ key: form, form })),
          },
        };
      }),
  };
}

const noop = () => undefined;

/** Tells the synthetic check when the staged setup has made the browser
 * ready, as the host's own check reads it. */
function Reader({ ready }: { ready: { current: boolean } }) {
  const store = useProvisioning();
  const state = store.rows.find((row) => row.kind === "browser")?.state;
  useEffect(() => {
    ready.current = state === "ready";
  }, [ready, state]);
  return null;
}

function Screen({
  status,
  before,
  run,
  results,
  shape,
  choices,
  asked: askedFirst,
  language,
}: Args & { language: string }) {
  const [asked, setAsked] = useState(askedFirst ?? null);
  const ready = useMemo(() => ({ current: false }), []);
  const ledger = useLedgerPort("fixture", true, language);
  const ports = useMemo(() => {
    const running = aeatSyncRunFixture("idle", noop);
    const served = aeatSyncFixture(
      status,
      noop,
      () => running.begin(run),
      () => running.begin("whole_history_partial"),
    );
    return {
      status: choices === "many" ? manyChoices(served) : served,
      running,
      results: aeatSyncResultsFixture(results, noop),
      prepare: aeatSyncPrepareFixture(before, {
        browserReady: () => ready.current,
      }),
    };
  }, [status, before, run, results, ready, choices]);
  const starts = useMemo(() => [{ item: "browser", approve: true }], []);
  return (
    <ProvisioningStage
      shape={shape}
      latencyMs={1500}
      starts={before === "browser_missing" ? starts : []}
    >
      <Reader ready={ready} />
      <AeatSyncTab
        port={ports.status}
        results={ports.results}
        run={ports.running}
        prepare={ports.prepare}
        ledger={ledger}
        reader={STORY_READER}
        language={language}
        shown
        onOpenAccess={noop}
        onOpenExternal={noop}
        onReviewCensus={noop}
        asked={asked}
        onAskedHandled={() => setAsked(null)}
      />
    </ProvisioningStage>
  );
}

const meta: Meta<Args> = {
  title: "Pages/Home/AEAT sync",
  id: "aeat-data-sync-tab",
  decorators: [inHomeTab("aeat-sync")],
  args: {
    status: "mixed",
    before: "ready",
    run: "done",
    results: "mixed",
    shape: "ready",
    choices: "served",
  },
  render: (args, { globals }) => (
    <Screen
      key={`${args.status}${args.before}${args.run}${args.results}${args.shape}${args.choices}`}
      {...args}
      language={String(globals.locale ?? "en")}
    />
  ),
  parameters: { fill: true, layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<Args>;

/** Opens the AEAT sync panel with its own button. */
const choose: NonNullable<Story["play"]> = async ({
  canvasElement,
  globals,
}) => {
  const words = translator(String(globals.locale ?? "en"));
  const canvas = within(canvasElement);
  const button = await canvas.findByRole("button", {
    name: words("desktop.aeat_sync.get"),
  });
  await waitFor(() => expect(button).toBeEnabled());
  await userEvent.click(button);
};

/** The panel, once it is open. */
const panel = async (canvasElement: HTMLElement) =>
  within(await within(canvasElement.ownerDocument.body).findByRole("dialog"));

const update: NonNullable<Story["play"]> = async (context) => {
  await choose(context);
  const words = translator(String(context.globals.locale ?? "en"));
  // The update signs in to the AEAT, so it starts on the person's word.
  const confirm = await (
    await panel(context.canvasElement)
  ).findByRole("button", { name: words("desktop.aeat_sync.get") });
  await waitFor(() => expect(confirm).toBeEnabled());
  await userEvent.click(confirm);
};

/** Everything in one step, switched on in the panel beside its line that
 * it cannot be stopped. */
const wholeHistory: NonNullable<Story["play"]> = async (context) => {
  await choose(context);
  const words = translator(String(context.globals.locale ?? "en"));
  const body = await panel(context.canvasElement);
  await userEvent.click(
    await body.findByRole("switch", {
      name: new RegExp(words("desktop.aeat_sync.whole.action")),
    }),
  );
  const confirm = await body.findByRole("button", {
    name: words("desktop.aeat_sync.get"),
  });
  await waitFor(() => expect(confirm).toBeEnabled());
  await userEvent.click(confirm);
};

/** What was brought and when, with the AEAT sync button. The captured
 * notifications are listed first, unread above read, as the rail's Messages
 * button opens them. */
export const Overview: Story = {};

type Play = NonNullable<Story["play"]>;
type PlayContext = Parameters<Play>[0];

/** One message's row, by its subject. */
const messageRow = async ({ canvasElement }: PlayContext, subject: string) => {
  const found = await within(canvasElement).findByText(subject);
  return within(found.closest<HTMLElement>("li.aeat-message")!);
};
const WAITING = "Requerimiento de información sobre el modelo 303";
const UNEXPECTED_PAGE = "*Aviso de vencimiento de plazo";
const LOST_ANSWER = "Propuesta de liquidación provisional del IRPF";

/** Opens one message's own fields and PDF in the list. */
const showing =
  (subject: string, key: string): Play =>
  async (context) => {
    const words = translator(String(context.globals.locale ?? "en"));
    const row = await messageRow(context, subject);
    await userEvent.click(await row.findByRole("button", { name: words(key) }));
  };

/** The legal notice of one message that waits to be opened. */
const notice =
  (subject: string): Play =>
  async (context) => {
    const words = translator(String(context.globals.locale ?? "en"));
    const row = await messageRow(context, subject);
    const open = await row.findByRole("button", {
      name: words("desktop.aeat_sync.messages.open.action"),
    });
    await waitFor(() => expect(open).toBeEnabled());
    await userEvent.click(open);
  };

const ticked =
  (subject: string): Play =>
  async (context) => {
    await notice(subject)(context);
    const body = await panel(context.canvasElement);
    await userEvent.click(await body.findByRole("checkbox"));
  };

/** The notice accepted and confirmed, up to the step it comes to. */
const accept =
  (subject: string, step: string): Play =>
  async (context) => {
    await ticked(subject)(context);
    const words = translator(String(context.globals.locale ?? "en"));
    const body = await panel(context.canvasElement);
    await userEvent.click(
      await body.findByRole("button", {
        name: words("desktop.aeat_sync.messages.open.confirm"),
      }),
    );
    const { ownerDocument } = context.canvasElement;
    await waitFor(
      () =>
        expect(
          ownerDocument.querySelector(
            `.aeat-message-opening[data-step="${step}"]`,
          ),
        ).not.toBeNull(),
      { timeout: 5000 },
    );
  };

/** One message's stored PDF and AEAT's own fields, opened in its row. */
export const MessageDocument: Story = {
  play: showing(
    "Comunicación sobre el modelo 130",
    "desktop.aeat_sync.results.notifications.document.open",
  ),
};
/** A message AEAT shows as read whose PDF is still to be downloaded. */
export const MessageNotDownloaded: Story = {
  play: showing(
    "Acuse de recibo de la declaración anual",
    "desktop.aeat_sync.results.notifications.document.open",
  ),
};
/** A message AEAT leaves almost every column of empty. */
export const MessageNotStated: Story = {
  play: async (context) => {
    const { canvasElement } = context;
    const row = await waitFor(() => {
      const found = canvasElement.querySelector<HTMLElement>(
        '[data-group="unstated"] li.aeat-message .aeat-message-view',
      );
      expect(found).not.toBeNull();
      return found!;
    });
    await userEvent.click(row);
  },
};
/** The legal notice before anything is opened: the tick is empty. */
export const MessageNotice: Story = { play: notice(WAITING) };
/** The notice of a letter AEAT lists as already notified. */
export const MessageListedNotice: Story = {
  play: notice("Diligencia de embargo de devolución"),
};
/** The notice of a letter of another kind, with no notification date. */
export const MessageListedNoticeUndated: Story = {
  play: notice("Campaña informativa del cuarto trimestre"),
};
/** The notice accepted: only now can the message be opened. */
export const MessageNoticeAccepted: Story = { play: ticked(WAITING) };
/** The sign-in waits for approval on the phone before the message opens. */
export const MessageSigningIn: Story = {
  args: { before: "phone" },
  play: accept(WAITING, "signing_in"),
};
/** The message is being opened at AEAT. */
export const MessageOpeningRunning: Story = {
  args: { results: "message_open_pending" },
  play: accept(WAITING, "running"),
};
/** The message is open and its PDF is shown at once. */
export const MessageOpened: Story = { play: accept(WAITING, "opened") };
/** The AEAT page was not the expected one: nothing was pressed. */
export const MessagePageNotRecognised: Story = {
  play: accept(UNEXPECTED_PAGE, "page_not_recognised"),
};
/** Nobody saw what came of it: no second try, only a download to check. */
export const MessageOutcomeUnknown: Story = {
  play: accept(LOST_ANSWER, "unknown"),
};
/** What the person accepted for a message they opened, in its words. */
export const MessageAcceptedNotice: Story = {
  play: showing(
    "Notificación de la resolución del recurso de reposición",
    "desktop.aeat_sync.messages.accepted.show",
  ),
};
/** AEAT lists more messages than could be read. */
export const MessagesMissing: Story = {
  args: { results: "messages_missing" },
};
/** The messages were never downloaded, though AEAT's list has a standing. */
export const MessagesNeverRead: Story = {
  args: { results: "messages_never_read" },
};
/** AEAT's list was read and holds no message. */
export const MessagesEmpty: Story = {
  args: { status: "inside_horizon", results: "empty" },
};
/** The stored messages cannot be read: the failure is in the notices pane,
 * the area keeps its standing. */
export const MessagesUnreadable: Story = { args: { results: "unavailable" } };
/** Nothing was ever brought, notifications included: no list, only the
 * standing. */
export const NeverBrought: Story = { args: { status: "never" } };
/** The saved Borrador cannot be used: its standing and the count of what
 * the host refused. */
export const BorradorCaptureRefused: Story = {
  args: { status: "capture_refused" },
};
/** The saved census cannot be read: its standing asks to download it again. */
export const CensusCaptureUnreadable: Story = {
  args: { status: "capture_unreadable" },
};
/** The status cannot be read: the failure is in the notices pane and the
 * tab's content does not move. */
export const Unavailable: Story = { args: { status: "unavailable" } };
/** The choice before the update: areas, then the years and modelos of filed
 * declarations, everything chosen to begin with. */
export const Choose: Story = { play: choose };
/** The whole history in one step: it has no stop and ends partly. */
export const WholeHistory: Story = { play: wholeHistory };
/** Getting data from AEAT: nothing blocks, the update goes on in view and ends in
 * its results. */
export const UpdateToResults: Story = { play: update };
/** The update goes on until it is stopped. */
export const Running: Story = { args: { run: "running" }, play: update };
/** the browser is missing: it is installed and the update goes on. */
export const BrowserMissing: Story = {
  args: { before: "browser_missing", shape: "fresh" },
  play: update,
};
/** AEAT access is not set up in the profile. */
export const AccessNotSetUp: Story = {
  args: { before: "access_missing" },
  play: update,
};
/** AEAT ends the session part-way: sign in again to carry on. */
export const SessionTimedOut: Story = {
  args: { run: "paused" },
  play: update,
};
/** Some parts could not be updated. */
export const PartialFailure: Story = {
  args: { run: "partial_failure", results: "failed" },
  play: update,
};
/** A part whose outcome could not be confirmed. */
export const UnknownOutcome: Story = {
  args: { run: "unknown", results: "unknown" },
  play: update,
};
/** AEAT had nothing new. */
export const NothingNew: Story = {
  args: { run: "nothing_found", results: "quiet" },
  play: update,
};
/** The panel over a long history: the years are one From–to range and the
 * modelos one menu, so the panel keeps its size and rows. */
export const ManyYears: Story = { args: { choices: "many" }, play: choose };
/** Nothing chosen: the panel says so in its footer and cannot start. */
export const NoneSelected: Story = {
  play: async (context) => {
    await choose(context);
    const words = translator(String(context.globals.locale ?? "en"));
    const body = await panel(context.canvasElement);
    const clear = await body.findAllByRole("button", {
      name: words("desktop.aeat_sync.choose.clear"),
    });
    const areas = clear[0];
    if (areas) await userEvent.click(areas);
    await body.findByText(words("desktop.aeat_sync.choose.none"));
  },
};
/** Asked from the profile: the panel opens with only the census chosen. */
export const CensusPreselected: Story = {
  args: { asked: { areas: ["census"] } },
};
/** The sign-in waits for approval on the phone, inside the panel. */
export const SigningIn: Story = { args: { before: "phone" }, play: update };
