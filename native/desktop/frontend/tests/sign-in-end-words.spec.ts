import { expect, test } from "@playwright/test";
import type { SignInStatus } from "../src/ipc/account";
import { signInEndWords } from "../src/shell/signInEndWords";
import type { Translate } from "../src/shell/strings";

// A profile removed outside the window, such as from the command line, is
// said as that on the status line, by the end the host reports.

const t = Object.assign((key: string) => key, { locale: "en" }) as Translate;

const signedIn: SignInStatus = {
  supported: true,
  state: "present",
  active_profile: "Profile",
  runtimeAvailable: true,
  refusal: null,
};
const removed: SignInStatus = {
  supported: true,
  state: "absent",
  active_profile: null,
  runtimeAvailable: true,
  refusal: null,
  ended: "profile_removed",
};

test("a profile removed outside the window is said once, as it arrives", () => {
  expect(signInEndWords(t, signedIn, removed)).toBe(
    "desktop.signin.profile_removed",
  );
  expect(signInEndWords(t, null, removed)).toBe(
    "desktop.signin.profile_removed",
  );
  // The same end read again is not said again.
  expect(signInEndWords(t, removed, { ...removed })).toBeNull();
});

test("a selection that changes without a reported end says nothing", () => {
  const signedOut: SignInStatus = { ...removed, ended: undefined };
  expect(signInEndWords(t, signedIn, signedOut)).toBeNull();
  expect(signInEndWords(t, signedIn, null)).toBeNull();
  expect(signInEndWords(t, removed, signedIn)).toBeNull();
});
