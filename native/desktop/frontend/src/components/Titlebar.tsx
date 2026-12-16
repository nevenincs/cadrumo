import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import type { WindowAction, WindowPresentation } from "../ipc/contract";
import type { Host } from "../shell/host";
import { useStrings } from "../shell/strings";
import { Logo } from "./Logo";
import { identity } from "virtual:desktop-content";

export function Titlebar({
  host,
  children,
  onFailure,
  guardClose,
  onPresentation,
  tasks,
  status,
  fullscreen = false,
}: {
  host: Host;
  children: ReactNode;
  /** The background tasks, beside the account. */
  tasks?: ReactNode;
  /** The window's own status, before the background tasks. Its place is
   * kept while it has nothing to show, so the items after it never move. */
  status?: ReactNode;
  onFailure: () => void;
  /** Asks first where closing would drop the window's unsaved work. */
  guardClose?: (proceed: () => void) => void;
  onPresentation?: (state: WindowPresentation) => void;
  /** The window is in full screen, as the window's full-screen state
   * observes it: the whole row is hidden, as a full screen hides the
   * system's own title bar. */
  fullscreen?: boolean;
}) {
  const t = useStrings();
  const [state, setState] = useState<WindowPresentation | null>(null);
  const fail = useRef(onFailure);
  fail.current = onFailure;
  const present = useRef(onPresentation);
  present.current = onPresentation;
  const native = host.window;
  useEffect(() => {
    if (!native) return;
    let active = true;
    let stop: (() => void) | undefined;
    void native
      .observe((next) => {
        if (active) {
          setState(next);
          present.current?.(next);
        }
      })
      .then(
        (close) => {
          if (active) stop = close;
          else close();
        },
        () => {
          if (active) fail.current();
        },
      );
    return () => {
      active = false;
      stop?.();
    };
  }, [native]);
  const run = useCallback(
    (action: WindowAction) => {
      if (native) void native.action(action).catch(() => fail.current());
    },
    [native],
  );
  // The system's own controls, when it draws them, replace the page's. Until
  // the host reports, a native window shows neither.
  const chrome = native ? (state?.chrome ?? "pending") : "custom";
  // The host seats its controls in a row of its own measure; the header takes
  // the same row, so the controls and the header's items share one centre.
  const seated = state?.nativeControls;
  const geometry = seated
    ? ({
        "--titlebar-height": `${seated.height}px`,
        "--titlebar-native-controls-inset": `${seated.inset}px`,
      } as React.CSSProperties)
    : undefined;
  const full = fullscreen || (state?.fullscreen ?? false);
  const dragging = (event: React.MouseEvent) => {
    if (event.button !== 0 || (event.target as Element).closest("button"))
      return;
    if (event.detail === 2) {
      if (state && !full) run("toggle_maximize");
    } else run("drag");
  };
  return (
    <header
      className="titlebar"
      data-chrome={chrome}
      data-fullscreen={full ? "" : undefined}
      style={geometry}
      aria-label={t("desktop.titlebar.label")}
    >
      <h1
        className="titlebar-brand"
        aria-label={identity.name}
        onMouseDown={dragging}
      >
        <Logo size={chrome === "native" ? "xs" : "sm"} />
      </h1>
      <div
        className="titlebar-drag-space"
        aria-hidden="true"
        onMouseDown={dragging}
      />
      {status !== undefined && (
        <div className="titlebar-status" onMouseDown={dragging}>
          {status}
        </div>
      )}
      {tasks && <div className="titlebar-tasks">{tasks}</div>}
      <div className="titlebar-account">{children}</div>
      {chrome === "custom" && (
        // A modal dialog hides every other part of the page from assistive
        // technology except what carries `aria-live`. The dialog does not
        // cover the window's controls, so they stay reachable.
        <div className="window-controls" aria-live="off">
          <Button
            variant="ghost"
            size="icon-lg"
            className="window-control"
            disabled={!native}
            aria-label={t("desktop.titlebar.minimize")}
            title={t("desktop.titlebar.minimize")}
            onClick={() => run("minimize")}
          >
            <span className="window-glyph minimize" aria-hidden="true" />
          </Button>
          <Button
            variant="ghost"
            size="icon-lg"
            className="window-control"
            disabled={!native || !state || full}
            aria-label={t(
              state?.maximized
                ? "desktop.titlebar.restore"
                : "desktop.titlebar.maximize",
            )}
            title={t(
              state?.maximized
                ? "desktop.titlebar.restore"
                : "desktop.titlebar.maximize",
            )}
            onClick={() => run("toggle_maximize")}
          >
            <Icon
              name={state?.maximized ? "windowRestore" : "windowMaximize"}
              size="xs"
            />
          </Button>
          <Button
            variant="ghost"
            size="icon-lg"
            className="window-control window-close"
            disabled={!native}
            aria-label={t("desktop.titlebar.close")}
            title={t("desktop.titlebar.close")}
            onClick={() =>
              // Once the page has asked, the close goes through without the
              // host asking the page a second time.
              guardClose ? guardClose(() => run("close_now")) : run("close")
            }
          >
            <Icon name="close" size="xs" />
          </Button>
        </div>
      )}
    </header>
  );
}
