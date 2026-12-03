import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import {
  expect,
  getDefaultNormalizer,
  userEvent,
  waitFor,
  within,
} from "storybook/test";
import { SettingsStage, type SettingsStageProps } from "../dev/SettingsStage";
import {
  servedInstallation,
  FIXTURE_RECOVERY_CODE,
} from "../dev/installationFixture";
import { DEFAULT_PREFS } from "../shell/layout";
import { translator } from "../shell/strings";
import { LanguageSelect } from "./LanguageSelect";
import { FIXTURE_CATALOG } from "../dev/fixtures/agentCatalog";
import { catalogLanes } from "../shell/agentOffer";

const localLane = catalogLanes(FIXTURE_CATALOG).find(
  (lane) => lane.provider === "zai" && lane.recommended.length > 0,
);
const modelDownload = localLane
  ? { lane: localLane.id, model: localLane.recommended[0] ?? "" }
  : undefined;

const meta = {
  title: "Shell/Settings",
  parameters: { fill: true },
  args: {
    initial: DEFAULT_PREFS,
    section: "appearance",
    setup: "ready",
    installation: "ready",
  },
  render: (args: SettingsStageProps, { globals }) => (
    <SettingsStage
      key={JSON.stringify([args, globals.locale])}
      {...args}
      locale={args.locale ?? String(globals.locale ?? "en")}
    />
  ),
} satisfies Meta<SettingsStageProps>;
export default meta;
type Story = StoryObj<typeof meta>;

function OneLanguageControl() {
  const [language, setLanguage] = useState("en");
  return (
    <div className="p-5">
      <LanguageSelect
        value={language}
        languages={["en"]}
        onChange={setLanguage}
      />
    </div>
  );
}

export const Defaults: Story = {};
export const EveryChoiceChanged: Story = {
  args: {
    initial: {
      ...DEFAULT_PREFS,
      appearance: "dark",
      terminals: "dark",
      fontSize: "x-large",
      uiFont: "serif",
      uiScale: "125",
    },
  },
};
export const OneLanguage: Story = {
  name: "One offered language (control)",
  render: () => <OneLanguageControl />,
};
export const Language: Story = { args: { section: "language" } };
const changeLanguage: NonNullable<Story["play"]> = async ({
  canvasElement,
  args,
}) => {
  const document = canvasElement.ownerDocument;
  const body = within(document.body);
  const locale = document.documentElement.lang;
  const t = translator(locale);
  const select = await body.findByLabelText(t("desktop.settings.language"));
  // The actual App's language observer installs these controls after mount.
  await waitFor(() => {
    const controls = document.defaultView?.__scenarioLanguage;
    if (!controls) throw new Error("The App has not observed its language yet");
    if (args.languageWrite === "pending") controls.deferNextSet();
    if (args.languageWrite === "failed") controls.refuseNextSet();
  });
  await userEvent.selectOptions(select, locale === "es" ? "en" : "es");
  await waitFor(async () => {
    await expect(select).toHaveValue(locale);
    if (args.languageWrite === "pending") await expect(select).toBeDisabled();
    if (args.languageWrite === "failed") {
      await expect(select).toBeEnabled();
      const section = select.closest<HTMLElement>(
        '[data-settings-section="language"]',
      );
      if (!section) throw new Error("The Language section is not mounted");
      await expect(within(section).getByRole("alert")).toHaveTextContent(
        t("desktop.settings.language_failed"),
      );
    }
  });
};
export const LanguagePending: Story = {
  args: { section: "language", languageWrite: "pending" },
  play: changeLanguage,
};
export const LanguageFailed: Story = {
  args: { section: "language", languageWrite: "failed" },
  play: changeLanguage,
};
export const FullWorkspace: Story = { args: { section: "workspace" } };
const agentState =
  (
    state: NonNullable<SettingsStageProps["agentRead"]>,
  ): NonNullable<Story["play"]> =>
  async ({ canvasElement }) => {
    const document = canvasElement.ownerDocument;
    const t = translator(document.documentElement.lang);
    const group = (item: string) =>
      document
        .querySelector(
          `[data-settings-section="agent"] [data-settings-item="${item}"]`,
        )
        ?.closest("details");
    await waitFor(async () => {
      const providers = group("agent-providers");
      const access = group("agent-access");
      await expect(providers).toBeVisible();
      await expect(access).toBeVisible();
      if (!providers || !access) return;
      if (state === "failed") {
        await expect(
          within(providers).getByText(t("desktop.providers.load_failed"), {
            exact: true,
          }),
        ).toBeVisible();
        await expect(
          within(providers).getByRole("button", {
            name: t("desktop.providers.refresh"),
          }),
        ).toBeVisible();
        await expect(
          providers.querySelector('[data-slot="lane-expander"]'),
        ).not.toBeInTheDocument();
      } else if (state === "provider-wait") {
        await expect(
          providers.querySelector('[data-service-state="starting"]'),
        ).toBeVisible();
        await expect(
          within(providers).getByText(t("desktop.providers.agent_starting"), {
            exact: true,
          }),
        ).toBeVisible();
      } else {
        await expect(
          providers.querySelector('[data-slot="lane-expander"]'),
        ).toBeVisible();
      }
      if (state === "pending") {
        await expect(
          access.querySelector('[role="status"][aria-busy="true"]'),
        ).toBeVisible();
        await expect(
          access.querySelector(".agent-access"),
        ).not.toBeInTheDocument();
      } else {
        await expect(access.querySelector(".agent-access")).toBeVisible();
      }
    });
  };
export const Agent: Story = {
  args: { section: "agent" },
  play: agentState("ready"),
};
export const AgentPending: Story = {
  name: "Agent session and access pending",
  args: { section: "agent", agentRead: "pending" },
  play: agentState("pending"),
};
export const AgentProviderWait: Story = {
  args: { section: "agent", agentRead: "provider-wait" },
  play: agentState("provider-wait"),
};
export const AgentFailed: Story = {
  args: { section: "agent", agentRead: "failed" },
  play: agentState("failed"),
};
export const SetUp: Story = {
  args: { section: "component-setup", setup: "ready" },
};
export const NotComplete: Story = {
  args: { section: "component-setup", setup: "fresh" },
};
export const SettingUp: Story = {
  args: {
    section: "component-setup",
    setup: "fresh",
    latencyMs: 900,
    starts: [{ item: "browser", approve: true }],
  },
};
export const SetupReview: Story = {
  args: {
    section: "component-setup",
    setup: "fresh",
    starts: [{ item: "browser" }],
  },
};
export const SetupFailed: Story = {
  args: { section: "component-setup", setup: "partial" },
};
export const SetupRunningWithParts: Story = {
  args: {
    section: "component-setup",
    setup: "fresh",
    latencyMs: 900,
    starts: [{ item: "local_ai", download: modelDownload, approve: true }],
  },
};
export const SetupConcurrentRuns: Story = {
  args: {
    section: "component-setup",
    setup: "fresh",
    latencyMs: 900,
    starts: [
      { item: "browser", approve: true },
      { item: "local_ai", download: modelDownload, approve: true },
    ],
  },
};
export const InstallationSpanish: Story = {
  args: { section: "installation", locale: "es" },
};
export const SetupChecking: Story = {
  args: { section: "component-setup", setup: "unread" },
};
export const Unavailable: Story = {
  args: { section: "component-setup", setup: "unavailable" },
};
export const SetupOffline: Story = {
  args: { section: "component-setup", setup: "offline" },
};
export const SetupHardware: Story = {
  args: { section: "component-setup", setup: "hardware" },
};
export const SetupLowSpace: Story = {
  args: {
    section: "component-setup",
    setup: "low_space",
    starts: [{ item: "browser" }],
  },
};
export const CommonOnly: Story = {
  args: { scenario: "unsupported", setup: null, installation: null },
};
export const Spanish: Story = { args: { locale: "es" } };
export const Catalan: Story = { args: { locale: "ca" } };
export const HungarianMaximum: Story = {
  args: {
    locale: "hu",
    initial: { ...DEFAULT_PREFS, uiFont: "mono", uiScale: "150" },
  },
};
export const Light: Story = {
  args: { initial: { ...DEFAULT_PREFS, appearance: "light" } },
};
export const Dark: Story = {
  args: { initial: { ...DEFAULT_PREFS, appearance: "dark" } },
};

const query =
  (value: string): NonNullable<Story["play"]> =>
  async ({ canvasElement }) => {
    const body = within(canvasElement.ownerDocument.body);
    const t = translator(canvasElement.ownerDocument.documentElement.lang);
    await userEvent.type(
      await body.findByRole("combobox", { name: t("desktop.settings.search") }),
      value,
    );
  };
export const ItemSearch: Story = {
  args: { locale: "es" },
  play: query("tamano terminal"),
};
export const NoResults: Story = { play: query("zz-no-setting-918273") };

export const AdvancedInstallation: Story = {
  args: { section: "installation" },
};
export const InstallationUnavailable: Story = {
  args: { section: "installation", installation: "unavailable" },
};
const installationAction =
  (
    kind: "form" | "preview" | "run" | "handover" | "read-back" | "decline",
  ): NonNullable<Story["play"]> =>
  async ({ canvasElement, args }) => {
    const document = canvasElement.ownerDocument;
    const body = within(document.body);
    const served = servedInstallation(document.documentElement.lang);
    const offers = served.catalogue.families.flatMap((family) => family.acts);
    const handing =
      kind === "handover" || kind === "read-back" || kind === "decline";
    const offer = offers.find((act) =>
      handing
        ? act.delivers_secret
        : kind === "preview"
          ? act.asks_confirmation && !act.takes_passphrase
          : act.reads_only && !act.asks_confirmation,
    );
    if (!offer) throw new Error("The served fixture has no matching act");
    await userEvent.click(
      await body.findByRole("button", { name: offer.label }),
    );
    if (kind === "form") return;
    if (offer.takes_passphrase)
      await userEvent.type(
        await body.findByLabelText(
          getDefaultNormalizer()(served.catalogue.words.passphrase_label),
          { exact: true },
        ),
        "synthetic-story-password",
      );
    await userEvent.click(
      await body.findByRole("button", {
        name: served.catalogue.words.run,
      }),
    );
    if (handing) {
      await expect(
        await body.findByText(FIXTURE_RECOVERY_CODE, { exact: true }),
      ).toBeVisible();
      if (kind === "read-back") {
        const copy = await body.findByLabelText(
          // Testing Library normalizes the rendered label, not this matcher.
          // Served CLI prompts retain their trailing input separator.
          getDefaultNormalizer()(served.catalogue.words.recovery_prompt),
          { exact: true },
        );
        await userEvent.type(copy, FIXTURE_RECOVERY_CODE);
        await waitFor(async () => {
          await expect(copy).toHaveValue(FIXTURE_RECOVERY_CODE);
          await expect(
            body.getByRole("button", {
              name: served.catalogue.words.recovery_confirm,
            }),
          ).toBeEnabled();
        });
        await userEvent.click(
          await body.findByRole("button", {
            name: served.catalogue.words.recovery_confirm,
          }),
        );
      } else if (kind === "decline")
        await userEvent.click(
          await body.findByRole("button", {
            name: served.catalogue.words.recovery_cancel,
          }),
        );
    }
    await waitFor(async () => {
      if (kind === "handover") {
        await expect(
          document.querySelector("[data-installation-handover]"),
        ).toBeVisible();
        return;
      }
      if (kind === "run" && args.installationRun === "pending") {
        await expect(
          body.getByText(served.catalogue.words.progress, { exact: true }),
        ).toBeVisible();
        return;
      }
      const outcome =
        kind === "read-back"
          ? served.outcomes.enrolled
          : kind === "decline"
            ? served.outcomes.failed
            : kind === "preview"
              ? served.outcomes.refused_preview
              : args.installation === "invalid"
                ? served.outcomes.invalid
                : (served.reads[offer.act] ?? served.outcomes.listed);
      const result = document.querySelector<HTMLElement>(
        `[data-installation-outcome="${outcome.stage}"]`,
      );
      await expect(result).toBeVisible();
      if (!result) return;
      await expect(within(result).getByRole("status")).toHaveTextContent(
        outcome.status,
      );
      await expect(
        document.querySelector("[data-installation-handover]"),
      ).not.toBeInTheDocument();
      if (kind === "preview")
        await expect(
          document.querySelector("[data-installation-confirm]"),
        ).toBeVisible();
    });
  };
export const InstallationForm: Story = {
  args: { section: "installation" },
  play: installationAction("form"),
};
export const InstallationPreview: Story = {
  args: { section: "installation" },
  play: installationAction("preview"),
};
export const InstallationRunning: Story = {
  args: { section: "installation", installationRun: "pending" },
  play: installationAction("run"),
};
export const InstallationInvalid: Story = {
  args: { section: "installation", installation: "invalid" },
  play: installationAction("run"),
};
export const InstallationResult: Story = {
  args: { section: "installation" },
  play: installationAction("run"),
};
export const InstallationRecovery: Story = {
  args: { section: "installation" },
  play: installationAction("handover"),
};
export const InstallationReadBack: Story = {
  args: { section: "installation" },
  play: installationAction("read-back"),
};
export const InstallationDeclined: Story = {
  args: { section: "installation" },
  play: installationAction("decline"),
};
