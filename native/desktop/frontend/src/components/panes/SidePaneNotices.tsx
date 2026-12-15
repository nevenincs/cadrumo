import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";

/** Where a page's notices go: the element they are drawn in, while the page's
 * status pane is shown, and how many notices the page holds now. */
type NoticeTarget = {
  place: HTMLElement | null;
  hold: () => () => void;
};

const NoticeTargetContext = createContext<NoticeTarget | null>(null);

/**
 * The notices of one page: its warnings, support notes, failures and
 * transient status, drawn in the page's status pane rather than above its
 * content, so nothing that comes or goes moves what the person reads. The
 * page's frame renders it around its content and gives it the element in
 * the status pane they go in; `onCount` tells the frame whether there is
 * anything to see while the pane is hidden.
 */
export function SidePaneNoticesProvider({
  place,
  onCount,
  children,
}: {
  /** The element in the status pane the notices are drawn in, or null while
   * the pane is hidden. */
  place: HTMLElement | null;
  onCount?: (count: number) => void;
  children: ReactNode;
}) {
  const [count, setCount] = useState(0);
  useEffect(() => onCount?.(count), [count, onCount]);
  const target = useMemo<NoticeTarget>(
    () => ({
      place,
      hold: () => {
        setCount((held) => held + 1);
        return () => setCount((held) => held - 1);
      },
    }),
    [place],
  );
  return (
    <NoticeTargetContext.Provider value={target}>
      {children}
    </NoticeTargetContext.Provider>
  );
}

/**
 * A notice of the page: inside a page's provider it is drawn in the page's
 * status pane, and counted while that pane is hidden; outside one (a story,
 * a view on its own) it is drawn where it is placed. Render it only while
 * there is something to say: a mounted notice counts as one.
 */
export function SidePaneNotices({ children }: { children: ReactNode }) {
  const target = useContext(NoticeTargetContext);
  const hold = target?.hold;
  useEffect(() => hold?.(), [hold]);
  if (!target) return <>{children}</>;
  return target.place ? createPortal(children, target.place) : null;
}
