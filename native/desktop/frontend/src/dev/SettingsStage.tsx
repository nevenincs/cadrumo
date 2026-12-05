import { useEffect, useRef, useState } from "react";
import { App } from "../App";
import { DEFAULT_PREFS, type Prefs } from "../shell/layout";
import type { SettingsSectionId } from "../shell/settingsNavigation";
import { translator, useStrings } from "../shell/strings";
import { scenarioHost } from "./scenarioHost";
import { findScenario } from "./scenarios";
import type { SetupShape } from "./setupFixture";
import type { InstallationMode } from "./installationFixture";
import type { StagedStart } from "./ProvisioningStage";

export type SettingsStageProps = {
  initial?: Prefs;
  locale?: string;
  scenario?: string;
  section?: SettingsSectionId;
  setup?: SetupShape | null;
  installation?: InstallationMode | null;
  latencyMs?: number;
  agentRead?: "ready" | "pending" | "provider-wait" | "failed";
  starts?: readonly StagedStart[];
  installationRun?: "ready" | "pending";
  languageWrite?: "ready" | "pending" | "failed";
};

/** The production App and its one set of owners on the established synthetic Host. */
export function SettingsStage({
  initial = DEFAULT_PREFS,
  locale,
  scenario = "signed-in",
  section = "appearance",
  setup = "ready",
  installation = "ready",
  latencyMs = 0,
  agentRead = "ready",
  starts = [],
  installationRun = "ready",
}: SettingsStageProps) {
  const t = useStrings();
  const language = locale ?? t.locale ?? "en";
  const surface = useRef<HTMLDivElement>(null);
  const [mounted, setMounted] = useState(false);
  const [stage] = useState(() => {
    const origin = window.location.origin;
    const baseHost = scenarioHost(findScenario(scenario), {
      language,
      latencyMs,
      docs: {
        origin,
        languages: ["en", "es", "ca", "hu"].map((code) => ({
          code,
          entry: `${origin}/${code}/index.html`,
        })),
      },
      setup,
      ...(installation ? { installation } : {}),
    });
    const host =
      installationRun === "pending" && baseHost.installation
        ? {
            ...baseHost,
            installation: {
              ...baseHost.installation,
              run: () => new Promise<never>(() => undefined),
            },
          }
        : baseHost;
    if (agentRead === "pending") window.__scenarioAgentReadsHold?.hold();
    if (agentRead === "provider-wait")
      window.__scenarioProviderSignIn?.holdSettingsBusy();
    if (agentRead === "failed")
      window.__scenarioProviderSignIn?.holdSettingsUnavailable();
    const words = translator(language);
    const labels: Record<SettingsSectionId, string> = {
      appearance: words("desktop.settings.section_appearance"),
      language: words("desktop.settings.section_language"),
      workspace: words("desktop.settings.section_workspace"),
      agent: words("desktop.pane.agent"),
      "component-setup": words("desktop.settings.section_component_setup"),
      "data-management": words("desktop.settings.section_data_management"),
      diagnostics: words("desktop.settings.section_diagnostics"),
      development: words("desktop.settings.section_development"),
      "danger-zone": words("desktop.settings.section_danger_zone"),
    };
    return { host, initial, labels };
  });
  useEffect(() => {
    let active = true;
    let restore: (() => void) | undefined;
    queueMicrotask(() => {
      if (!active) return;
      const saved = localStorage.getItem("cadrumo-shell-layout");
      const root = document.documentElement;
      const font = root.dataset.uiFont;
      const scale = root.dataset.uiScale;
      restore = () => {
        if (saved === null) localStorage.removeItem("cadrumo-shell-layout");
        else localStorage.setItem("cadrumo-shell-layout", saved);
        if (font === undefined) delete root.dataset.uiFont;
        else root.dataset.uiFont = font;
        if (scale === undefined) delete root.dataset.uiScale;
        else root.dataset.uiScale = scale;
      };
      localStorage.setItem(
        "cadrumo-shell-layout",
        JSON.stringify({
          prefs: stage.initial,
          layout: { agentShown: true, page: "profile" },
        }),
      );
      setMounted(true);
    });
    return () => {
      active = false;
      restore?.();
    };
  }, [stage]);
  const started = useRef(false);
  useEffect(() => {
    const setup = stage.host.setup;
    if (!setup || !starts.length) return;
    let disposed = false;
    let unsubscribe: (() => void) | undefined;
    const approved = new Set<string>();
    void setup
      .observe((state) => {
        if (disposed || !state.snapshot) return;
        if (!started.current) {
          started.current = true;
          for (const wanted of starts)
            void setup.start(
              wanted.item,
              wanted.download ? { download: wanted.download } : {},
            );
        }
        for (const run of state.snapshot.runs) {
          if (
            run.stage !== "review" ||
            !run.review ||
            approved.has(run.operation_id) ||
            !starts.some((wanted) => wanted.item === run.item && wanted.approve)
          )
            continue;
          approved.add(run.operation_id);
          void setup.answer(run.operation_id, run.review.plan_digest, "apply");
        }
      })
      .then((stop) => {
        if (disposed) stop();
        else unsubscribe = stop;
      });
    return () => {
      disposed = true;
      unsubscribe?.();
    };
  }, [stage, starts]);
  useEffect(() => {
    let opened = false;
    let selected = false;
    const enter = () => {
      if (!opened) {
        const opener = surface.current?.querySelector<HTMLButtonElement>(
          '[data-rail="settings"]',
        );
        if (!opener) return;
        opened = true;
        opener.click();
      }
      const settings = document.querySelector(".settings");
      if (!settings || selected) return;
      if (section === "appearance") {
        selected = true;
        return;
      }
      const button = [
        ...settings.querySelectorAll<HTMLButtonElement>("nav button"),
      ].find(
        (candidate) => candidate.textContent?.trim() === stage.labels[section],
      );
      if (button) {
        selected = true;
        button.click();
      }
    };
    const observer = new MutationObserver(enter);
    observer.observe(document.body, { childList: true, subtree: true });
    enter();
    return () => {
      observer.disconnect();
    };
  }, [stage, section]);
  return (
    <div ref={surface} className="h-dvh">
      {mounted && <App host={stage.host} />}
    </div>
  );
}
