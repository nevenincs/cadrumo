import type {
  AeatSyncPrepared,
  AeatSyncPreparePort,
} from "../shell/aeatSyncPrepare";

/** What the scenario's pre-update check finds. */
export type AeatSyncPrepareMode =
  /** Everything is in place and the sign-in is immediate. */
  | "ready"
  /** the browser is not installed. */
  | "browser_missing"
  /** The browser's row needs its own recovery. */
  | "browser_attention"
  /** The profile has no AEAT access yet. */
  | "access_missing"
  /** Neither AEAT access nor the browser is set up yet. */
  | "nothing_set_up"
  /** Sign-in waits for approval on the phone. */
  | "phone"
  /** The sign-in is refused. */
  | "refused";

declare global {
  interface Window {
    /** Approves the sign-in that waits on the phone, as the person would. */
    __scenarioAeatPhone?: {
      approve(): void;
      /** Makes the next cancel of the sign-in fail with `code`. */
      failNextCancel(code: string): void;
    };
  }
}

const MB = 1024 * 1024;

/** A synthetic pre-update check. `browserReady` lets a story that stages the
 * setup report the browser as installed once its setup has finished. */
export function aeatSyncPrepareFixture(
  mode: AeatSyncPrepareMode,
  options: { browserReady?: () => boolean; waitMs?: number } = {},
): AeatSyncPreparePort {
  let cancel: (() => void) | null = null;
  let cancelRefusal: string | null = null;
  return {
    prepare: (): Promise<AeatSyncPrepared> => {
      const installed =
        (mode !== "browser_missing" &&
          mode !== "browser_attention" &&
          mode !== "nothing_set_up") ||
        options.browserReady?.() === true;
      return Promise.resolve({
        browser: installed
          ? { state: "ready" }
          : mode === "browser_attention"
            ? { state: "attention" }
            : { state: "missing", bytes: 180 * MB },
        access:
          mode === "access_missing" || mode === "nothing_set_up"
            ? "needs_access"
            : "ready",
      });
    },
    signIn: (stage) =>
      new Promise<void>((resolve, reject) => {
        if (mode === "refused") return reject({ code: "refused" });
        if (mode !== "phone") return resolve();
        stage("waiting_for_phone");
        const timer = setTimeout(resolve, options.waitMs ?? 60_000);
        const phone = {
          approve: () => {
            clearTimeout(timer);
            resolve();
          },
          failNextCancel: (code: string) => {
            cancelRefusal = code;
          },
        };
        if (typeof window !== "undefined") window.__scenarioAeatPhone = phone;
        cancel = () => {
          clearTimeout(timer);
          reject({ code: "cancelled" });
        };
      }),
    cancelSignIn: () => {
      if (cancelRefusal !== null) {
        const code = cancelRefusal;
        cancelRefusal = null;
        return Promise.reject({ code });
      }
      cancel?.();
      cancel = null;
      return Promise.resolve();
    },
  };
}
