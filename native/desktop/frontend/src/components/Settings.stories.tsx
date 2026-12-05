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
  name: "Advanced · Datos y perfiles",
  args: { section: "data-management", locale: "es" },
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

export const AdvancedDataAndProfiles: Story = {
  name: "Advanced · Data and profiles",
  args: { section: "data-management" },
};
export const AdvancedComponentSetup: Story = {
  name: "Advanced · Component setup",
  args: { section: "component-setup" },
};
export const AdvancedDangerZoneExpanded: Story = {
  name: "Advanced · Danger zone expanded",
  args: { section: "danger-zone" },
  play: async ({ canvasElement }) => {
    const document = canvasElement.ownerDocument;
    const body = within(document.body);
    const locale = document.documentElement.lang;
    const offer = servedInstallation(locale)
      .catalogue.families.flatMap((family) => family.acts)
      .find((act) => act.act === "reset_status");
    if (!offer) throw new Error("The served fixture has no reset status");
    const chevron = await body.findByRole("button", {
      name: translator(locale)("desktop.settings.result_details", {
        name: offer.label,
      }),
    });
    await userEvent.click(chevron);
    await expect(chevron).toHaveAttribute("aria-expanded", "true");
  },
};
export const DeveloperTools: Story = {
  play: async ({ canvasElement }) => {
    const document = canvasElement.ownerDocument;
    const body = within(document.body);
    const t = translator(document.documentElement.lang);
    await waitFor(() =>
      expect(document.querySelector(".settings")).toBeVisible(),
    );
    await userEvent.keyboard("{Control>}k{/Control}");
    const label = t("desktop.settings.developer_tools");
    await userEvent.click(await body.findByRole("option", { name: label }));
    await expect(
      await body.findByRole("dialog", { name: label }),
    ).toBeVisible();
  },
};
export const AdvancedDangerZone: Story = {
  name: "Advanced · Danger zone",
  args: { section: "danger-zone" },
};
export const InstallationUnavailable: Story = {
  args: { section: "data-management", installation: "unavailable" },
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
          ? act.act === "storage_reclaim"
          : act.act === "report_verify_document",
    );
    if (!offer) throw new Error("The served fixture has no matching act");
    const row = await body.findByRole("listitem", { name: offer.label });
    const inRow = within(row);
    if (kind === "form") {
      await expect(
        inRow.getByRole("group", { name: offer.label }),
      ).toBeVisible();
      return;
    }
    if (offer.takes_passphrase)
      await userEvent.type(
        await inRow.findByLabelText(
          getDefaultNormalizer()(served.catalogue.words.passphrase_label),
          { exact: true },
        ),
        "synthetic-story-password",
      );
    if (offer.act === "report_verify_document")
      await userEvent.click(
        inRow.getByRole("button", {
          name: (name) => name.endsWith(served.catalogue.words.choose_file),
        }),
      );
    await userEvent.click(
      await inRow.findByRole("button", {
        name: (name) =>
          name === offer.label || name.endsWith(`: ${offer.label}`),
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
  name: "Advanced · Inline form",
  args: { section: "data-management" },
  play: installationAction("form"),
};
export const InstallationPreview: Story = {
  name: "Advanced · Destructive preview",
  args: { section: "danger-zone" },
  play: installationAction("preview"),
};
export const InstallationRunning: Story = {
  args: { section: "data-management", installationRun: "pending" },
  play: installationAction("run"),
};
export const InstallationInvalid: Story = {
  args: { section: "data-management", installation: "invalid" },
  play: installationAction("run"),
};
export const InstallationResult: Story = {
  args: { section: "data-management" },
  play: installationAction("run"),
};
export const InstallationRecovery: Story = {
  args: { section: "data-management" },
  play: installationAction("handover"),
};
export const InstallationReadBack: Story = {
  args: { section: "data-management" },
  play: installationAction("read-back"),
};
export const InstallationDeclined: Story = {
  args: { section: "data-management" },
  play: installationAction("decline"),
};
