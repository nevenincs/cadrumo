import {
  useCallback,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { useEscapeLayer } from "@/components/ui/escapeLayers";
import { taskWindowsOffered } from "@/components/ui/task-window";
import type { SettingsNavigation as Navigation } from "../shell/settingsNavigation";
import {
  useSettingsSnapshot,
  type SettingsSection,
} from "../shell/SettingsContext";
import { useStrings } from "../shell/strings";
import { SettingsNavigation } from "./settings/SettingsNavigation";
import {
  PreferenceSections,
  type PreferenceSectionProps,
} from "./settings/PreferenceSections";
import {
  preferenceSections,
  preferenceSearchItems,
} from "../shell/settingsPreferences";

/** One selected slot hosts common preferences or the actual composed owner. */
export function Settings({
  navigation,
  sections = [],
  confirmation,
  close,
  ...preferences
}: PreferenceSectionProps & {
  close: () => void;
  navigation: Navigation;
  sections?: readonly SettingsSection[];
  confirmation?: ReactNode;
}) {
  const t = useStrings();
  // Settings is a window beside the main one, never a modal over it (see
  // `Dialog`'s `free`): the main window keeps working, and both render from
  // the same state.
  const free = taskWindowsOffered();
  const headingId = useId();
  const state = useSettingsSnapshot(navigation);
  const [slot, setSlot] = useState<HTMLDivElement | null>(null);
  const [surface, setSurface] = useState<HTMLDivElement | null>(null);
  const taskView = useRef<Window | null>(null);
  const holdSurface = useCallback((node: HTMLDivElement | null) => {
    if (node) taskView.current = node.ownerDocument.defaultView;
    setSurface(node);
  }, []);
  const escapeMark = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const previousVisit = useRef(0);
  const clearSearch = () => {
    navigation.setQuery("");
    search.current?.scrollIntoView({ block: "nearest" });
    search.current?.focus();
  };
  // System Close can destroy the child document before its focus-scope cleanup
  // fires. Complete the same idempotent contract for a destroyed document;
  // ordinary closes/handoffs keep the primitive's existing cleanup ordering.
  useLayoutEffect(
    () => () => {
      if (taskView.current?.closed) navigation.finishClose();
    },
    [navigation],
  );
  const { ref: registerEscape } = useEscapeLayer((event) => {
    if (!navigation.getSnapshot().query) return;
    event.preventDefault();
    event.stopPropagation();
    clearSearch();
  });
  // Enrol once after the dialog's own mark. Later child layers retain priority;
  // selecting a different pane does not change this layer's position.
  useLayoutEffect(() => {
    if (!surface || !state.isOpen || !escapeMark.current) return;
    return registerEscape(escapeMark.current);
  }, [surface, state.isOpen, registerEscape]);
  const common = preferenceSections(t);
  const offered = [
    ...common,
    ...sections.filter(
      (section) => !common.some((value) => value.id === section.id),
    ),
  ];
  const selected = offered.find(
    (section) => section.id === state.location.section,
  );
  const selectedId = selected?.id ?? "appearance";
  const isCommon = common.some((section) => section.id === selectedId);
  useLayoutEffect(() => {
    if (state.isOpen && !selected) navigation.select({ section: "appearance" });
  }, [navigation, state.isOpen, selected]);
  useLayoutEffect(() => {
    if (!slot || !state.isOpen) return;
    return navigation.registerMount(selectedId, {
      node: slot,
      heading: heading.current,
    });
  }, [navigation, selectedId, slot, state.isOpen]);
  useLayoutEffect(() => {
    if (
      !slot ||
      !state.isOpen ||
      (!isCommon &&
        (selected?.group !== "advanced" || selectedId === "component-setup"))
    )
      return;
    return navigation.registerReveal(selectedId, null, (item) => {
      const row = [
        ...slot.querySelectorAll<HTMLElement>("[data-settings-item]"),
      ].find((element) => element.dataset.settingsItem === item);
      if (!row) return null;
      const action = row.querySelector<HTMLElement>("[data-settings-focus]");
      if (action)
        return action.matches(":disabled")
          ? (row.querySelector<HTMLElement>(
              "fieldset :is(input, select, textarea, button):not(:disabled)",
            ) ?? row)
          : action;
      const target = row.matches("button, input, select, textarea")
        ? row
        : (row.querySelector<HTMLElement>('button[data-state="checked"]') ??
          row.querySelector<HTMLElement>("button, select, input") ??
          row);
      return target?.matches(":disabled") ? row : target;
    });
  }, [navigation, selectedId, slot, state.isOpen, isCommon, selected?.group]);
  useLayoutEffect(() => {
    if (!state.isOpen || !slot || !state.takeFocus) return;
    const fresh = previousVisit.current !== state.visit;
    previousVisit.current = state.visit;
    // Asked for again from the main window: bring the open window forward.
    const view = taskView.current;
    if (free && view && view !== window && !view.closed) view.focus();
    if (!state.location.item) {
      if (fresh && selectedId === "appearance") search.current?.focus();
      else heading.current?.focus();
    }
  }, [
    state.isOpen,
    state.request,
    state.visit,
    state.location.item,
    state.takeFocus,
    selectedId,
    slot,
    free,
  ]);
  return (
    <Dialog
      free
      open={state.isOpen}
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <DialogContent
        windowName="settings"
        ref={holdSurface}
        aria-describedby={undefined}
        closeLabel={t("desktop.settings.close")}
        className="settings @container/settings flex min-h-0 w-dialog-xl min-w-0 flex-col gap-5 overflow-clip!"
        onInteractOutside={(event) => {
          const target = event.detail.originalEvent.target;
          const element =
            target && "closest" in target
              ? target
              : target && "parentElement" in target
                ? target.parentElement
                : null;
          if (
            element &&
            typeof element === "object" &&
            "closest" in element &&
            typeof element.closest === "function" &&
            element.closest("[data-settings-agent-layer]")
          )
            event.preventDefault();
        }}
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          if (state.takeFocus && !state.location.item) {
            if (state.location.section === "appearance")
              search.current?.focus();
            else heading.current?.focus();
          }
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          if (navigation.getSnapshot().isOpen) return;
          const view = taskView.current;
          if (!view || view === window || view.closed) {
            navigation.finishClose();
            return;
          }
          // About can open as soon as the focus scope is gone. Wait for the
          // Settings window to retire so it cannot become About's owner.
          const deadline = window.performance.now() + 2_000;
          const wait = window.setInterval(() => {
            if (!view.closed && window.performance.now() < deadline) return;
            window.clearInterval(wait);
            navigation.finishClose();
          }, 50);
        }}
        onEscapeKeyDown={(event) => {
          if (event.defaultPrevented) return;
          if (state.query) {
            event.preventDefault();
            clearSearch();
          }
        }}
      >
        <DialogTitle>{t("desktop.settings.title")}</DialogTitle>
        <button
          ref={escapeMark}
          type="button"
          hidden
          tabIndex={-1}
          onClick={close}
        />
        <div
          data-slot="settings-scrollport"
          className="grid min-h-0 min-w-0 grid-cols-[var(--spacing-field)_minmax(0,1fr)] gap-4 overflow-hidden settings-narrow:grid-cols-1 settings-narrow:overflow-y-auto"
        >
          <SettingsNavigation
            navigation={navigation}
            state={state}
            clearSearch={clearSearch}
            sections={offered}
            items={preferenceSearchItems(
              t,
              preferences.language,
              Boolean(preferences.about),
            )}
            searchRef={search}
          />
          <section
            key={selectedId}
            data-slot="settings-page"
            className="grid min-h-0 min-w-0 grid-cols-1 content-start gap-4 overflow-y-auto border-l border-border p-1 pl-4 settings-narrow:overflow-visible settings-narrow:border-t settings-narrow:border-l-0 settings-narrow:pt-4 settings-narrow:pl-1"
            aria-labelledby={headingId}
          >
            <h2
              id={headingId}
              ref={heading}
              tabIndex={-1}
              className="rounded-sm text-lg font-semibold outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {selected?.label ?? t("desktop.settings.section_appearance")}
            </h2>
            {!selected && (
              <p role="status" className="text-sm text-muted-foreground">
                {t("desktop.settings.section_unavailable")}
              </p>
            )}
            <div
              ref={setSlot}
              data-settings-section={selectedId}
              className="grid min-w-0 grid-cols-1 gap-5"
            >
              {isCommon ? (
                <PreferenceSections section={selectedId} {...preferences} />
              ) : (
                selected?.content
              )}
            </div>
          </section>
        </div>
        {confirmation}
      </DialogContent>
    </Dialog>
  );
}
