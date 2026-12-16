import type { Dispatch, SetStateAction } from "react";
import type { AboutState } from "../shell/about";
import { ModelListContext, type ModelList } from "../shell/agentModelList";
import type { Host } from "../shell/host";
import type { Layout } from "../shell/layout";
import type { useNavigator } from "../shell/navigation/useNavigator";
import type { SignInController } from "../shell/signIn";
import type { Translate } from "../shell/strings";
import type { useFullscreen } from "../shell/useFullscreen";
import type { useSignInFlow } from "../shell/useSignInFlow";
import type { useWindowSetup } from "../shell/useWindowSetup";
import { AccountMenu } from "./AccountMenu";
import { BackgroundTasks } from "./shell/BackgroundTasks";
import { WindowStatus } from "./shell/WindowStatus";
import type { WebviewRecovery } from "../shell/webviewContract";
import { GoogleAccount } from "./GoogleAccount";
import { Titlebar } from "./Titlebar";

type Flag = Dispatch<SetStateAction<boolean>>;

/** The window's title bar, the window's status, the background tasks and
 * the account menu it carries: signing in, the profile, the Google account,
 * the profiles and About. */
export function WindowTitlebar({
  host,
  t,
  account,
  signIn,
  setup,
  fullscreen,
  guardNavigation,
  say,
  about,
  setSettingsOpen,
  setAboutOpen,
  setPage,
  setLayout,
  modelList,
  recovery,
  dismissRecovery,
}: {
  host: Host;
  t: Translate;
  account: SignInController;
  signIn: ReturnType<typeof useSignInFlow>;
  setup: ReturnType<typeof useWindowSetup>;
  fullscreen: ReturnType<typeof useFullscreen>;
  guardNavigation: ReturnType<typeof useNavigator>["guard"];
  say: (text: string) => void;
  about: AboutState | null;
  setSettingsOpen: Flag;
  setAboutOpen: Flag;
  setPage: (next: Layout["page"]) => void;
  setLayout: Dispatch<SetStateAction<Layout>>;
  /** Where a background task's consent remedy leads to a local model. */
  modelList: ModelList | null;
  /** Why the host reloaded the window, until the person dismisses it. */
  recovery: WebviewRecovery | null;
  dismissRecovery: () => void;
}) {
  const {
    signedIn,
    signInOpener,
    setCreatingProfile,
    setSignInDismissed,
    setManagingProfiles,
    signOut,
    askNewProfile,
    askSignIn,
  } = signIn;
  const { setupOffered, setupSnapshot } = setup;
  return (
    <Titlebar
      host={host}
      onPresentation={fullscreen.observe}
      fullscreen={fullscreen.fullscreen}
      guardClose={(proceed) => guardNavigation({ kind: "close" }, proceed)}
      onFailure={() => say(t("desktop.titlebar.failed"))}
      status={
        // In full screen the title bar is hidden and the rail says it.
        fullscreen.fullscreen ? null : (
          <WindowStatus
            reconnecting={account.reconnecting}
            onSignIn={askSignIn}
            recovery={recovery}
            onDismissRecovery={dismissRecovery}
          />
        )
      }
      tasks={
        <ModelListContext.Provider value={modelList}>
          <BackgroundTasks />
        </ModelListContext.Provider>
      }
    >
      <AccountMenu
        account={account}
        onSignIn={() => {
          setSettingsOpen(false);
          signInOpener.current = null;
          setCreatingProfile(false);
          setSignInDismissed(false);
        }}
        google={
          signedIn && setupOffered && setupSnapshot ? (
            <GoogleAccount
              google={setupSnapshot.google}
              disabled={setup.setup.pending || account.busy}
              refusal={
                setup.setup.refusal?.item === null
                  ? setup.setup.refusal.code
                  : null
              }
              onSignIn={setup.setup.signInGoogle}
              onSignOut={setup.setup.signOutGoogle}
            />
          ) : undefined
        }
        onProfile={
          host.userProfile
            ? () => {
                setPage("profile");
                setLayout((current) => ({
                  ...current,
                  maximized: null,
                }));
              }
            : undefined
        }
        onSignOut={signOut}
        onCreate={askNewProfile}
        onManage={
          host.profiles
            ? () => {
                setSignInDismissed(true);
                setManagingProfiles(true);
              }
            : undefined
        }
        onAbout={
          about
            ? () => {
                setSettingsOpen(false);
                setAboutOpen(true);
              }
            : undefined
        }
      />
    </Titlebar>
  );
}
