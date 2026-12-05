import type {
  InstallationAct,
  InstallationActOfferV1,
  InstallationResultDoorV1,
  InstallationSettingsSection,
} from "./installationContract";
import type { Translate } from "./strings";

export type InstallationUserSection = Extract<
  InstallationSettingsSection,
  "data-management" | "danger-zone"
>;

const USER_ACTIONS: Partial<
  Record<InstallationAct, { label?: string; help?: string; action?: string }>
> = {
  archive_import: {
    label: "desktop.settings.import_data",
    help: "desktop.settings.import_data_help",
    action: "desktop.settings.import_data",
  },
  archive_inspect: {
    label: "desktop.settings.verify_data_archive",
    help: "desktop.settings.verify_data_archive_help",
    action: "desktop.settings.verify_archive",
  },
  report_verify_document: { action: "desktop.settings.verify_pdf" },
  recovery_enroll: {},
  recovery_disable: {},
  reset_start: {},
  reset_resume: {},
  reset_status: {},
  storage_reclaim: {},
};

const DEVELOPER_BUTTONS: Partial<Record<InstallationAct, string>> = {
  storage_inventory: "desktop.settings.list_storage_areas",
  archive_import_prepare: "desktop.settings.read_backup",
};

const DEVELOPER_ACTIONS: ReadonlySet<InstallationAct> = new Set([
  "storage_inventory",
  "storage_check",
  "storage_init",
  "archive_import_prepare",
  "repair_report",
  "repair_logs",
]);

export const isInstallationUserSection = (
  section: InstallationSettingsSection,
): section is InstallationUserSection =>
  section === "data-management" || section === "danger-zone";

export const isInstallationUserAction = (act: InstallationAct) =>
  Object.hasOwn(USER_ACTIONS, act);

export const isInstallationDeveloperAction = (act: InstallationAct) =>
  DEVELOPER_ACTIONS.has(act);

export function installationUserOffers(offers: InstallationActOfferV1[]) {
  return offers.flatMap((offer) =>
    isInstallationUserSection(offer.settings_section) &&
    isInstallationUserAction(offer.act)
      ? [{ ...offer, settings_section: offer.settings_section }]
      : [],
  );
}

export function installationWords(offer: InstallationActOfferV1, t: Translate) {
  const words = USER_ACTIONS[offer.act];
  const action = words?.action ?? DEVELOPER_BUTTONS[offer.act];
  return {
    label: words?.label ? t(words.label) : offer.label,
    help: words?.help ? t(words.help) : offer.summary,
    action: action ? t(action) : null,
  };
}

export function installationOffersDoor(
  door: InstallationResultDoorV1,
  development: boolean,
) {
  if (door.kind === "reveal_logs") return development;
  return (
    door.act !== null &&
    (development
      ? isInstallationDeveloperAction(door.act)
      : isInstallationUserAction(door.act))
  );
}
