import { useEffect } from "react";
import { visitTaskWindows } from "@/components/ui/task-window";
import type { Host } from "./host";

const ACTIVITY_INTERVAL_MS = 15_000;

/** Only real input extends person activity; rendering and polling do not.
 * Input counts in every window of the application: a task window's events
 * never reach this window, so each one is listened to as it opens. */
export function usePersonActivity(host: Host, signedIn: boolean): void {
  useEffect(() => {
    const noteActivity = host.noteActivity;
    if (!signedIn || !noteActivity) return;
    let lastSent = -Infinity;
    let pending = false;
    const observe = (event: Event) => {
      if (!event.isTrusted || pending) return;
      const now = performance.now();
      if (now - lastSent < ACTIVITY_INTERVAL_MS) return;
      lastSent = now;
      pending = true;
      // The ordinary status observer owns connection/session presentation.
      // A rejected activity report must never become an unhandled rejection.
      void noteActivity()
        .catch(() => {
          // Retry on the next real input after a transient refusal. A failed
          // exchange did not establish a renewed runtime deadline.
          lastSent = -Infinity;
        })
        .finally(() => {
          pending = false;
        });
    };
    const names = [
      "keydown",
      "pointerdown",
      "pointermove",
      "wheel",
      "paste",
      "input",
    ] as const;
    const listen = (target: Window) => {
      names.forEach((name) =>
        // A controlled field must handle its input before an activity report
        // can make the host rerender it with the previous value.
        target.addEventListener(name, observe, {
          capture: name !== "input",
          passive: true,
        }),
      );
      return () =>
        names.forEach((name) =>
          target.removeEventListener(name, observe, name !== "input"),
        );
    };
    const leaveMain = listen(window);
    const leaveTaskWindows = visitTaskWindows((opened) =>
      opened.defaultView ? listen(opened.defaultView) : () => undefined,
    );
    return () => {
      leaveMain();
      leaveTaskWindows();
    };
  }, [host, signedIn]);
}
