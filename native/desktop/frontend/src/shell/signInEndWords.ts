import type { SignInStatus } from "../ipc/account";
import type { Translate } from "./strings";

/** What the status line says when the host reports why the profile the
 * window showed is no longer selected: once, as the end arrives. */
export function signInEndWords(
  t: Translate,
  previous: SignInStatus | null,
  current: SignInStatus | null,
): string | null {
  const ended = current?.ended;
  if (!ended || previous?.ended === ended) return null;
  switch (ended) {
    case "profile_removed":
      return t("desktop.signin.profile_removed");
  }
}
