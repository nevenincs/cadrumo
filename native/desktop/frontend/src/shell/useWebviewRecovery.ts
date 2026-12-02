import { useCallback, useEffect, useRef, useState } from "react";
import type { Host } from "./host";
import type { WebviewRecovery } from "./webviewContract";

/** Why the host reloaded this window, kept until the person dismisses it.
 * The host gives the answer only once, so it is asked only once. */
export function useWebviewRecovery(host: Host): {
  recovery: WebviewRecovery | null;
  dismiss: () => void;
} {
  const webviewRecovery = host.webviewRecovery;
  const asked = useRef(false);
  const [recovery, setRecovery] = useState<WebviewRecovery | null>(null);
  useEffect(() => {
    if (!webviewRecovery || asked.current) return;
    asked.current = true;
    webviewRecovery().then(setRecovery, () => undefined);
  }, [webviewRecovery]);
  const dismiss = useCallback(() => setRecovery(null), []);
  return { recovery, dismiss };
}
