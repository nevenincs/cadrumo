import { useEffect, useRef, useState } from "react";
import { failureCode } from "../errors";
import type { Action } from "./actions";
import type { Host } from "./host";
import {
  installationUserOffers,
  installationWords,
} from "./installationPresentation";
import { useSettingsSnapshot } from "./SettingsContext";
import type { SettingsNavigation } from "./settingsNavigation";
import type { Translate } from "./strings";
import { useInstallation } from "./useInstallation";

export function useAdvancedActions({
  host,
  navigation,
  development,
  paletteOpen,
  reader,
  locale,
  t,
  say,
}: {
  host: Host;
  navigation: SettingsNavigation;
  development: boolean;
  paletteOpen: boolean;
  reader: string | null;
  locale: string;
  t: Translate;
  say: (message: string) => void;
}) {
  const settings = useSettingsSnapshot(navigation);
  const [developerOpen, setDeveloperOpen] = useState(false);
  const showDeveloper = development && developerOpen;
  const activeSection = showDeveloper
    ? "development"
    : settings.location.section === "data-management" ||
        settings.location.section === "danger-zone"
      ? settings.location.section
      : null;
  const visit = showDeveloper ? -1 : settings.isOpen ? settings.visit : null;
  // The host reads the installation catalogue once per language and keeps
  // it; asking once here, as the window starts, means opening Settings never
  // waits for that read.
  const installationPort = host.installation ?? null;
  const warmed = useRef<unknown>(null);
  useEffect(() => {
    if (!installationPort || warmed.current === installationPort) return;
    warmed.current = installationPort;
    installationPort.catalogue(locale).catch(() => {
      // Settings asks again when shown, and says so if it still fails.
    });
  }, [installationPort, locale]);
  const installation = useInstallation(
    host.installation ?? null,
    locale,
    activeSection ? visit : null,
    navigation,
    visit ?? (paletteOpen ? 0 : null),
    activeSection,
    t,
  );
  const [exporting, setExporting] = useState(false);
  const exportPending = useRef(false);
  const currentReader = useRef(reader);
  currentReader.current = reader;
  const exportArchive = host.exportProfileArchive;
  const exportLabel = t("desktop.settings.export_data");
  const runExport = async () => {
    if (!exportArchive || reader === null || exportPending.current) return;
    exportPending.current = true;
    setExporting(true);
    try {
      const name = await exportArchive(
        t("desktop.settings.archive_file_filter"),
      );
      if (name && currentReader.current === reader)
        say(t("desktop.settings.export_data_saved", { name }));
    } catch (error) {
      if (currentReader.current === reader) {
        const code = failureCode(error);
        say(
          t(
            code === "unknown" || code === "saved_unread"
              ? "desktop.settings.export_data_unknown"
              : "desktop.settings.export_data_failed",
          ),
        );
      }
    } finally {
      exportPending.current = false;
      setExporting(false);
    }
  };
  const catalogue = installation.catalogue;
  const actions: Action[] =
    host.installation && catalogue.kind === "ready"
      ? installationUserOffers(
          catalogue.catalogue.families.flatMap((family) => family.acts),
        ).map((offer) => ({
          id: `installation:${offer.act}`,
          label: installationWords(offer, t).label,
          group: "advanced",
          icon: offer.settings_section === "danger-zone" ? "alert" : "page",
          quiet: true,
          run: () => {
            navigation.open({
              section: offer.settings_section,
              item: `installation:${offer.act}`,
            });
          },
        }))
      : [];
  if (exportArchive && reader !== null)
    actions.unshift({
      id: "profile.archive.export",
      label: exportLabel,
      group: "advanced",
      icon: "download",
      quiet: true,
      enabled: () => !exportPending.current,
      run: () => void runExport(),
    });
  if (development && host.installation)
    actions.push({
      id: "development.installation",
      label: t("desktop.settings.developer_tools"),
      group: "development",
      icon: "settings",
      run: () => {
        navigation.handoff(() => setDeveloperOpen(true));
      },
    });
  return {
    actions,
    installation,
    developerOpen: showDeveloper,
    closeDeveloper: () => {
      if (!installation.blocked) setDeveloperOpen(false);
    },
    archiveExport:
      exportArchive && reader !== null
        ? { label: exportLabel, pending: exporting, run: runExport }
        : null,
  };
}
