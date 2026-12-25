import type { SignInExpiry, SignOutNotice } from "../ipc/signInContract";

/** What a test may have the signed-in profile's runtime do. */
export type RuntimeControls = {
  /** The runtime stops answering, or answers again. */
  lose(): void;
  restore(): void;
  /** The runtime announces a sign-out; the person's input withdraws it. */
  announceSignOut(notice: SignOutNotice): void;
  /** The session ends at the limit the runtime names. */
  expire(expired: SignInExpiry): void;
};

/** The scenario runtime's announced sign-out and the limit that ended its
 * last session, served as the runtime serves them: the first only beside a
 * session, the second only without one. */
export function signedInRuntimeFixture(
  cue: () => void,
  end: () => void,
  answers: (answers: boolean) => void,
) {
  let signOut: SignOutNotice | undefined;
  let expired: SignInExpiry | undefined;
  const controls: RuntimeControls = {
    lose: () => answers(false),
    restore: () => answers(true),
    announceSignOut(notice) {
      signOut = notice;
      cue();
    },
    expire(limit) {
      signOut = undefined;
      expired = limit;
      end();
      cue();
    },
  };
  return {
    controls,
    served: (present: boolean) => (present ? { signOut } : { expired }),
    noteActivity() {
      if (!signOut) return;
      signOut = undefined;
      cue();
    },
    signedIn() {
      expired = undefined;
    },
  };
}
