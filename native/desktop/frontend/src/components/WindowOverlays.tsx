import {
  type ComponentProps,
  type Dispatch,
  type SetStateAction,
  type ReactNode,
} from "react";
import type { SettingsSection } from "../shell/SettingsContext";
import type { InstallationUserSection } from "../shell/installationPresentation";
import type { useAdvancedActions } from "../shell/useAdvancedActions";
import { Alert } from "@/components/ui/alert";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { Icon } from "@/components/ui/icon";
import { Toast } from "@/components/ui/toast";
import type { AboutState } from "../shell/about";
import type { Action } from "../shell/actions";
import type { Host } from "../shell/host";
import type { Prefs } from "../shell/layout";
import type { SignInController } from "../shell/signIn";
import type { NavigatorPrompt } from "../shell/navigation/useNavigator";
import type { Translate } from "../shell/strings";
import type { useDocsNavigation } from "../shell/useDocsNavigation";
import type { useWindowOverlays } from "../shell/useWindowOverlays";
import { AboutDialog } from "./AboutDialog";
import { CommandPalette } from "./CommandPalette";
import { InstallationContent } from "./installation/InstallationContent";
import { ContextMenu, type MenuAction, type MenuEntry } from "./ContextMenu";
import type { LanguageControl } from "./LanguageSelect";
import { NavigationPrompt } from "./NavigationPrompt";
import { Settings } from "./Settings";
import { SignedOut } from "./SignIn";
import type { SignInResume } from "./AccountDialogs";
import {
  DoorOffSettings,
  ExternalApplicationsSettings,
} from "./settings/AgentAccess";
import {
  LocalAiSettingsRows,
  ProvisioningContent,
} from "./setup/ProvisioningContent";
import { ComponentRemovalRows } from "./setup/ItemRemoval";

const isAction = (item: MenuEntry): item is MenuAction => "id" in item;

const advancedPages = [
  ["data-management", "desktop.settings.section_data_management"],
  ["danger-zone", "desktop.settings.section_danger_zone"],
] as const satisfies readonly [InstallationUserSection, string][];

type Docs = ReturnType<typeof useDocsNavigation>;

/** The shared Settings destination, About and the shell's transient surfaces. */
export function WindowOverlays({
  advanced,
  host,
  t,
  locale,
  account,
  onSignIn,
  signedIn,
  reader,
  overlays,
  prefs,
  setPrefs,
  onResetLayout,
  resetConfirmation,
  languageControl,
  about,
  actions,
  pastedLink,
  searchDocs,
  openDoc,
  searchDeclarations,
  openDeclarationHit,
  searchLedger,
  openLedgerHit,
  focusRail,
  copy,
  toast,
  prompt,
  setupOffered,
}: {
  advanced: ReturnType<typeof useAdvancedActions>;
  host: Host;
  t: Translate;
  locale: string;
  account: SignInController;
  onSignIn: (resume: SignInResume) => void;
  signedIn: boolean;
  reader: string | null;
  overlays: ReturnType<typeof useWindowOverlays>;
  prefs: Prefs;
  setPrefs: Dispatch<SetStateAction<Prefs>>;
  onResetLayout: (opener?: HTMLElement | null) => void;
  resetConfirmation: ReactNode;
  languageControl: LanguageControl;
  about: AboutState | null;
  actions: Action[];
  pastedLink: ComponentProps<typeof CommandPalette>["pastedLink"];
  searchDocs: Docs["searchDocs"];
  openDoc: Docs["openDoc"];
  searchDeclarations: ComponentProps<
    typeof CommandPalette
  >["searchDeclarations"];
  openDeclarationHit: ComponentProps<
    typeof CommandPalette
  >["openDeclarationHit"];
  searchLedger: ComponentProps<typeof CommandPalette>["searchLedger"];
  openLedgerHit: ComponentProps<typeof CommandPalette>["openLedgerHit"];
  focusRail: () => void;
  copy: (text: string) => void;
  toast: string | null;
  prompt: NavigatorPrompt | null;
  setupOffered: boolean;
}) {
  const {
    settingsOpen,
    aboutOpen,
    setAboutOpen,
    paletteOpen,
    setPaletteOpen,
    paletteExtra,
    menu,
    setMenu,
  } = overlays;
  const agentSession = host.agentSession;
  const { installation } = advanced;
  const localAi =
    signedIn && agentSession && host.providerSettings
      ? {
          session: agentSession,
          providerSettings: host.providerSettings,
          reader,
        }
      : null;
  const sections: SettingsSection[] = [];
  if (host.providerSettings && ((signedIn && reader !== null) || account.gated))
    sections.push({
      id: "agent",
      label: t("desktop.pane.agent"),
      group: "preferences",
      // Signed in, the agent's own column fills the section.
      content: account.gated ? (
        <SignedOut
          account={account}
          lead={t("desktop.settings.agent_signed_out")}
          onSignIn={() =>
            onSignIn(() => {
              if (!overlays.settings.getSnapshot().isOpen) return false;
              return overlays.settings.open({ section: "agent" });
            })
          }
        />
      ) : undefined,
    });
  if (host.agentAccess)
    sections.push({
      id: "external-applications",
      label: t("desktop.external_apps.title"),
      group: "preferences",
      content:
        signedIn && reader !== null && host.userProfile ? (
          <ExternalApplicationsSettings
            port={host.agentAccess}
            profiles={host.userProfile}
            reader={reader}
            locale={locale}
            onCopy={copy}
          />
        ) : (
          <DoorOffSettings port={host.agentAccess} />
        ),
    });
  if (setupOffered)
    sections.push({
      id: "component-setup",
      label: t("desktop.settings.section_component_setup"),
      group: "advanced",
      content: (
        <ProvisioningContent
          locale={locale}
          onCopyDetails={copy}
          signedOut={!signedIn}
          navigation={overlays.settings}
          localAi={localAi}
        />
      ),
    });
  for (const [id, label] of advancedPages) {
    const danger = id === "danger-zone";
    if (!host.installation && !(danger && setupOffered)) continue;
    sections.push({
      id,
      label: t(label),
      group: "advanced",
      content: (
        <>
          {danger && (
            <Alert tone="danger" icon={<Icon name="alert" />}>
              {t("desktop.settings.danger_warning")}
            </Alert>
          )}
          {host.installation && (
            <InstallationContent
              controller={installation}
              section={id}
              archiveExport={
                id === "data-management" ? advanced.archiveExport : null
              }
            />
          )}
          {danger && setupOffered && (
            <ComponentRemovalRows signedOut={!signedIn} />
          )}
          {danger && setupOffered && localAi && (
            <ul className="grid gap-2">
              <LocalAiSettingsRows localAi={localAi} locale={locale} removals />
            </ul>
          )}
        </>
      ),
    });
  }
  return (
    <>
      {settingsOpen && (
        <Settings
          sections={sections}
          navigation={overlays.settings}
          prefs={prefs}
          setPrefs={setPrefs}
          language={languageControl}
          close={() => {
            overlays.settings.close();
          }}
          confirmation={resetConfirmation}
          about={
            about
              ? {
                  state: about,
                  onOpen: () => {
                    overlays.settings.handoff(() => setAboutOpen(true));
                  },
                }
              : undefined
          }
          onReset={() => {
            const state = overlays.settings.getSnapshot();
            const held =
              state.mounts[state.location.section]?.node.ownerDocument
                .activeElement;
            onResetLayout(
              held && "focus" in held ? (held as HTMLElement) : null,
            );
          }}
        />
      )}
      {!settingsOpen && resetConfirmation}
      <AboutDialog
        open={aboutOpen && about !== null}
        onOpenChange={setAboutOpen}
        state={about}
        onCopy={copy}
      />
      {advanced.developerOpen && (
        <Dialog
          open
          onOpenChange={(open) => !open && advanced.closeDeveloper()}
        >
          <DialogContent
            presentation="layer"
            className="max-h-[85dvh] w-field-wide overflow-y-auto"
            aria-describedby={undefined}
            closeLabel={t("desktop.settings.close")}
          >
            <DialogTitle>{t("desktop.settings.developer_tools")}</DialogTitle>
            <InstallationContent
              controller={installation}
              section="development"
            />
          </DialogContent>
        </Dialog>
      )}
      {paletteOpen && (
        <CommandPalette
          actions={[...paletteExtra, ...actions]}
          pastedLink={pastedLink}
          language={languageControl}
          searchDocs={searchDocs}
          openDoc={openDoc}
          searchDeclarations={searchDeclarations}
          openDeclarationHit={openDeclarationHit}
          searchLedger={searchLedger}
          openLedgerHit={openLedgerHit}
          close={() => setPaletteOpen(false)}
          fallbackFocus={focusRail}
        />
      )}
      {menu && (
        <ContextMenu
          // Each menu is its own: it remembers where its own focus came
          // from.
          key={`${menu.at.x}:${menu.at.y}`}
          label={t("desktop.palette.actions")}
          items={menu.items}
          at={menu.at}
          choose={(id) => {
            const items = menu.items;
            setMenu(null);
            items
              .find(
                (item): item is MenuAction => isAction(item) && item.id === id,
              )
              ?.run?.();
          }}
        />
      )}
      <Toast>{toast}</Toast>
      {prompt && <NavigationPrompt prompt={prompt} />}
    </>
  );
}
