import type {
  ComponentProps,
  Dispatch,
  SetStateAction,
  ReactNode,
} from "react";
import { Toast } from "@/components/ui/toast";
import type { AboutState } from "../shell/about";
import type { Action } from "../shell/actions";
import type { Host } from "../shell/host";
import type { Prefs } from "../shell/layout";
import type { NavigatorPrompt } from "../shell/navigation/useNavigator";
import type { SignInController } from "../shell/signIn";
import type { Translate } from "../shell/strings";
import type { useDocsNavigation } from "../shell/useDocsNavigation";
import type { useWindowOverlays } from "../shell/useWindowOverlays";
import { AboutDialog } from "./AboutDialog";
import { CommandPalette } from "./CommandPalette";
import { InstallationDialog } from "./installation/InstallationDialog";
import { ContextMenu, type MenuAction, type MenuEntry } from "./ContextMenu";
import type { LanguageControl } from "./LanguageSelect";
import { NavigationPrompt } from "./NavigationPrompt";
import { ReconnectingNotice } from "./ReconnectingNotice";
import { WindowRecoveryNotice } from "./WindowRecoveryNotice";
import type { WebviewRecovery } from "../shell/webviewContract";
import { Settings } from "./Settings";
import { ProvisioningPanel } from "./setup/ProvisioningPanel";

const isAction = (item: MenuEntry): item is MenuAction => "id" in item;

type Docs = ReturnType<typeof useDocsNavigation>;

/** What the window lays over the workspace: the settings, About, the
 * Instalación dialog, the palette, a context menu, the toast, the reconnection notice, the
 * window's recovery notice, the navigation's question and the setup panel. */
export function WindowOverlays({
  host,
  t,
  locale,
  account,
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
  recovery,
  dismissRecovery,
  askSignIn,
  prompt,
  setupOffered,
}: {
  host: Host;
  t: Translate;
  locale: string;
  account: SignInController;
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
  /** Why the host reloaded the window, until the person dismisses it. */
  recovery: WebviewRecovery | null;
  dismissRecovery: () => void;
  askSignIn: () => void;
  prompt: NavigatorPrompt | null;
  setupOffered: boolean;
}) {
  const {
    settingsOpen,
    aboutOpen,
    setAboutOpen,
    installationOpen,
    setInstallationOpen,
    paletteOpen,
    setPaletteOpen,
    paletteExtra,
    menu,
    setMenu,
  } = overlays;
  const agentSession = host.agentSession;
  return (
    <>
      {settingsOpen && (
        <Settings
          sections={
            signedIn &&
            reader !== null &&
            (host.providerSettings || host.agentAccess)
              ? [
                  {
                    id: "agent",
                    label: t("desktop.pane.agent"),
                    group: "preferences",
                  },
                ]
              : []
          }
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
          installation={
            host.installation
              ? {
                  onOpen: () => {
                    setInstallationOpen(true);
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
      {host.installation && (
        <InstallationDialog
          open={installationOpen}
          onOpenChange={setInstallationOpen}
          installation={host.installation}
          language={locale}
        />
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
      <ReconnectingNotice
        reconnecting={account.reconnecting}
        onSignIn={askSignIn}
      />
      <WindowRecoveryNotice recovery={recovery} onDismiss={dismissRecovery} />
      {prompt && <NavigationPrompt prompt={prompt} />}
      {setupOffered && (
        <ProvisioningPanel
          locale={locale}
          onCopyDetails={copy}
          signedOut={!signedIn}
          localAi={
            signedIn && agentSession && host.providerSettings
              ? {
                  session: agentSession,
                  providerSettings: host.providerSettings,
                  reader,
                }
              : null
          }
        />
      )}
    </>
  );
}
