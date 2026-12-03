import {
  createContext,
  useContext,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { cn } from "@/components/ui/cn";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import { useStrings } from "../../../shell/strings";

/** What the declaration's workspace says about the form while it is shown:
 * why it cannot be changed, and what the last operation answered. */
export const FormStatusContext = createContext<ReactNode>(null);

/**
 * Where the form's statuses are said: a place of fixed height in the form's
 * toolbar, so a status coming, going or changing never moves the boxes or
 * takes height from them. It shows what fits of the status; one control
 * opens the whole of it over the pages, and folds it again.
 */
export function FormStatus() {
  const t = useStrings();
  const status = useContext(FormStatusContext);
  const held = useRef<HTMLDivElement>(null);
  const [more, setMore] = useState(false);
  const [open, setOpen] = useState(false);
  const panel = useId();
  useLayoutEffect(() => {
    const element = held.current;
    if (!element) return;
    const measure = () =>
      setMore(element.scrollHeight > element.clientHeight + 1);
    const resized = new ResizeObserver(measure);
    resized.observe(element);
    const changed = new MutationObserver(measure);
    changed.observe(element, {
      childList: true,
      subtree: true,
      characterData: true,
    });
    measure();
    return () => {
      resized.disconnect();
      changed.disconnect();
    };
  }, []);
  const fold = (event: KeyboardEvent<HTMLDivElement>) => {
    if (open && event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
    }
  };
  return (
    <div
      data-form-status=""
      onKeyDown={fold}
      className="relative flex h-control-sm min-w-0 flex-1 basis-0 items-start gap-1"
    >
      <div
        ref={held}
        id={panel}
        data-open={open || undefined}
        className={cn(
          "flex min-w-0 flex-1 flex-col gap-2 [&_[data-slot=alert]]:py-1",
          open
            ? "absolute top-0 right-9 left-0 z-(--layer-popover) max-h-[60vh] overflow-y-auto rounded-md bg-popover p-2 shadow-overlay"
            : "h-full overflow-hidden",
        )}
      >
        {status}
      </div>
      {(more || open) && (
        <IconButton
          label={t(
            open ? "desktop.modelo.status.less" : "desktop.modelo.status.more",
          )}
          size="sm"
          className="ml-auto"
          aria-expanded={open}
          aria-controls={panel}
          data-form-status-more=""
          onClick={() => setOpen(!open)}
        >
          <Icon name={open ? "chevronUp" : "chevronDown"} />
        </IconButton>
      )}
    </div>
  );
}
