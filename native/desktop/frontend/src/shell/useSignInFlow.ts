import { useCallback, useEffect, useRef, useState } from "react";
import type { SignInOpener, SignInResume } from "../components/AccountDialogs";
import type { Host } from "./host";
import type { useNavigator } from "./navigation/useNavigator";
import type { SignInController } from "./signIn";
import { usePersonActivity } from "./usePersonActivity";
import type { SettingsNavigation } from "./settingsNavigation";

/** The window's way through the account: when the sign-in dialog is asked
 * for or put aside, as the sign-in or as the form that creates a profile,
 * signing out and switching profile past the navigation guards, and whose
 * views the window reads. */
export function useSignInFlow({
  host,
  account,
  guardNavigation,
  settingsNavigation,
}: {
  host: Host;
  account: SignInController;
  guardNavigation: ReturnType<typeof useNavigator>["guard"];
  settingsNavigation: SettingsNavigation;
}) {
  // What held focus when the sign-in dialog was asked for, and whether
  // that was in the calendar: the control itself may be gone by the close.
  const signInOpener = useRef<SignInOpener>(null);
  // The sign-in dialog opens by itself whenever the active profile has no
  // live sign-in; a person who dismisses it, or who has just signed out
  // here, reopens it.
  const [signInDismissed, setSignInDismissed] = useState(false);
  // The dialog as the form that creates a profile, where one was asked for.
  const [creatingProfile, setCreatingProfile] = useState(false);
  const [managingProfiles, setManagingProfiles] = useState(false);

  const gated = account.gated;
  const phase = account.phase;
  const signedIn = phase === "signed-in";
  // The sign-in form is asked for by a gate, and by a session the runtime
  // keeps suspended that only the password can bring back.
  const signInAsked = gated || account.reconnecting?.passwordRequired === true;
  usePersonActivity(host, signedIn);
  const accountRef = useRef(account);
  accountRef.current = account;
  const signOut = useCallback(() => {
    guardNavigation({ kind: "sign_out" }, () => {
      // Signing out here is not a reason to ask for the password again.
      setSignInDismissed(true);
      void accountRef.current.signOut();
    });
  }, [guardNavigation]);
  // The palette shortcut enters the same account flow as the header.
  const switchProfile = useCallback(() => {
    guardNavigation({ kind: "switch" }, () => {
      settingsNavigation.handoff(() => {
        signInOpener.current = null;
        setSignInDismissed(false);
        void accountRef.current.signOut();
      });
    });
  }, [guardNavigation, settingsNavigation]);
  useEffect(() => {
    if (signInAsked) return;
    // Admitted: the next time the gate closes, the dialog opens again, and
    // as the sign-in, whatever it was last asked to be.
    setSignInDismissed(false);
    setCreatingProfile(false);
  }, [signInAsked]);
  const signOutFailed = account.signOutFailure !== null;
  useEffect(() => {
    // A sign-out that failed leaves the person signed in: the next time the
    // gate closes it is not by their choice, so the dialog opens.
    if (signOutFailed) setSignInDismissed(false);
  }, [signOutFailed]);
  const mayEnterPassword = account.canSignIn;

  // Whose views are read: the signed-in profile's. Where the host offers no
  // sign-in the shell cannot tell, so it asks and shows the answer.
  const reader =
    signedIn || phase === "unsupported"
      ? (account.status?.active_profile ?? "")
      : null;
  const recheckAccount = useCallback(() => accountRef.current.recheck(), []);
  const openSignIn = useCallback((resume?: SignInResume) => {
    const element = document.activeElement;
    signInOpener.current = {
      element,
      calendar: element?.closest(".calendar-page") != null,
      resume,
    };
    // The dialog is this window's, whichever window asked for it.
    if (resume) window.focus();
    setSignInDismissed(false);
  }, []);
  const askSignIn = useCallback(() => openSignIn(), [openSignIn]);
  const canCreateProfile = account.canCreate;
  // Another profile, or a new one, only while nobody is signed in.
  const offersProfiles = account.offering;
  const askNewProfile = useCallback(() => {
    settingsNavigation.handoff(() => {
      askSignIn();
      setCreatingProfile(true);
    });
  }, [askSignIn, settingsNavigation]);
  return {
    accountRef,
    signInOpener,
    signInDismissed,
    setSignInDismissed,
    creatingProfile,
    setCreatingProfile,
    managingProfiles,
    setManagingProfiles,
    gated,
    phase,
    signedIn,
    signInAsked,
    signOut,
    switchProfile,
    mayEnterPassword,
    reader,
    recheckAccount,
    askSignIn,
    askSignInFrom: openSignIn,
    canCreateProfile,
    offersProfiles,
    askNewProfile,
  };
}
