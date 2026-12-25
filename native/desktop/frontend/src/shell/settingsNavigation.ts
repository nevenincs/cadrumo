import type { InstallationUserSection } from "./installationPresentation.ts";

export type SettingsSectionId =
  | "appearance"
  | "language"
  | "workspace"
  | "agent"
  | "external-applications"
  | "component-setup"
  | InstallationUserSection;

export type SettingsLocation = { section: SettingsSectionId; item?: string };
export type SettingsOpenRequest = SettingsLocation & {
  opener?: HTMLElement | null;
  takeFocus?: boolean;
};
export type SettingsIntent =
  | { kind: "select"; location: SettingsLocation }
  | { kind: "close" }
  | { kind: "handoff"; run: () => void };
export type SettingsGuard = (intent: SettingsIntent) => boolean;
export type SettingsSearchItem = {
  id: string;
  section: SettingsSectionId;
  label: string;
  context: readonly string[];
  aliases: readonly string[];
  order: number;
};
export type SettingsSearchSource = {
  owner: string;
  reader: string | null;
  items: readonly SettingsSearchItem[];
  state: "idle" | "ready" | "loading" | "unavailable" | "failed";
};
export type SettingsSectionMount = {
  node: HTMLElement;
  heading: HTMLElement | null;
};
export type SettingsSnapshot = {
  isOpen: boolean;
  visit: number;
  request: number;
  location: SettingsLocation;
  takeFocus: boolean;
  query: string;
  sources: readonly SettingsSearchSource[];
  mounts: Partial<Record<SettingsSectionId, SettingsSectionMount>>;
};
export type SettingsReveal = (
  item: string,
) => HTMLElement | null | Promise<HTMLElement | null>;

/** Local presentation addresses. This store never performs a settings action
 * or reads a catalogue; owners publish only their public projections. */
export function createSettingsNavigation(initialReader: string | null) {
  let reader = initialReader;
  let snapshot: SettingsSnapshot = {
    isOpen: false,
    visit: 0,
    request: 0,
    location: { section: "appearance" },
    takeFocus: true,
    query: "",
    sources: [],
    mounts: {},
  };
  const listeners = new Set<() => void>();
  const guards = new Map<string, { guard: { current: SettingsGuard } }>();
  const sources = new Map<string, { source: SettingsSearchSource }>();
  const mounts = new Map<SettingsSectionId, object>();
  const reveals = new Map<
    SettingsSectionId,
    { reader: string | null; reveal: SettingsReveal }
  >();
  let opener: HTMLElement | null = null;
  let afterClose: (() => void) | null = null;
  let closing = false;
  let pendingReveal = 0;
  const notify = () => listeners.forEach((listener) => listener());
  const update = (patch: Partial<SettingsSnapshot>) => {
    snapshot = { ...snapshot, ...patch };
    notify();
  };
  const permitted = (intent: SettingsIntent) =>
    [...guards.values()].every(({ guard }) => guard.current(intent));
  const publicSources = () => [...sources.values()].map(({ source }) => source);
  const focus = (element: HTMLElement | null | undefined) => {
    if (!element?.isConnected) return;
    element.scrollIntoView({ block: "nearest" });
    element.focus({ preventScroll: true });
  };
  const usableOpener = (element: HTMLElement | null | undefined) =>
    element?.isConnected &&
    element !== element.ownerDocument.body &&
    element !== element.ownerDocument.documentElement &&
    element.ownerDocument.defaultView?.closed !== true &&
    element.getClientRects().length > 0;
  const revealPending = async () => {
    const { location, visit, request, isOpen, takeFocus } = snapshot;
    if (!isOpen || !location.item || !takeFocus) return;
    const mount = snapshot.mounts[location.section];
    if (!mount) return;
    const token = ++pendingReveal;
    const expectedReader = reader;
    const handler = reveals.get(location.section);
    let target: HTMLElement | null = null;
    try {
      target = handler
        ? await handler.reveal(location.item)
        : ([
            ...mount.node.querySelectorAll<HTMLElement>("[data-settings-item]"),
          ].find((element) => element.dataset.settingsItem === location.item) ??
          null);
    } catch {
      // The public row may have disappeared while its owner was revealing it.
      // The surviving section heading is the presentation fallback.
    }
    if (
      token !== pendingReveal ||
      expectedReader !== reader ||
      (handler && reveals.get(location.section) !== handler) ||
      snapshot.mounts[location.section] !== mount ||
      !snapshot.isOpen ||
      visit !== snapshot.visit ||
      request !== snapshot.request
    )
      return;
    focus(target?.isConnected ? target : mount.heading);
  };
  const select = (
    location: SettingsLocation,
    { takeFocus = true }: { takeFocus?: boolean } = {},
  ) => {
    if (!permitted({ kind: "select", location })) return false;
    ++pendingReveal;
    update({
      location,
      query: "",
      request: snapshot.request + 1,
      takeFocus,
    });
    void revealPending();
    return true;
  };
  const finishClose = () => {
    if (snapshot.isOpen || !closing) return;
    closing = false;
    const run = afterClose;
    afterClose = null;
    if (run) {
      queueMicrotask(run);
      return;
    }
    const fallback = () =>
      document.querySelector<HTMLElement>('[data-rail="settings"]');
    const target = usableOpener(opener) ? opener : fallback();
    opener = null;
    queueMicrotask(() => {
      if (!snapshot.isOpen) focus(usableOpener(target) ? target : fallback());
    });
  };
  return {
    getSnapshot: () => snapshot,
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    /** Called synchronously by the shell before rendering a new reader.
     * Publishing can wait until layout; stale entries are already gone. */
    setReader(next: string | null) {
      if (reader === next) return;
      // Signing out, and in again, keeps the person in the section they were
      // in, less its private row. Another reader in the old one's place is
      // shown nothing the old one left.
      const replaced = reader !== null && next !== null;
      const inAgent = snapshot.location.section === "agent";
      reader = next;
      ++pendingReveal;
      for (const [owner, { source }] of sources)
        if (source.reader !== null) sources.delete(owner);
      for (const [section, entry] of reveals)
        if (entry.reader !== null) reveals.delete(section);
      snapshot = {
        ...snapshot,
        sources: publicSources(),
        location: !inAgent
          ? snapshot.location
          : { section: replaced ? "appearance" : "agent" },
        request: snapshot.request + (inAgent && replaced ? 1 : 0),
        mounts: replaced
          ? Object.fromEntries(
              Object.entries(snapshot.mounts).filter(
                ([section]) => section !== "agent",
              ),
            )
          : snapshot.mounts,
      };
    },
    notify,
    open(request: SettingsOpenRequest = { section: "appearance" }) {
      const location = { section: request.section, item: request.item };
      if (!permitted({ kind: "select", location })) return false;
      if (!snapshot.isOpen) {
        const held = document.activeElement;
        opener =
          request.opener !== undefined
            ? request.opener
            : held && "focus" in held
              ? (held as HTMLElement)
              : null;
        afterClose = null;
      }
      closing = false;
      ++pendingReveal;
      update({
        isOpen: true,
        visit: snapshot.visit + (snapshot.isOpen ? 0 : 1),
        request: snapshot.request + 1,
        location,
        query: "",
        takeFocus: request.takeFocus !== false,
      });
      snapshot.mounts[
        location.section
      ]?.node.ownerDocument.defaultView?.focus();
      void revealPending();
      return true;
    },
    select,
    close() {
      if (!permitted({ kind: "close" })) return false;
      closing = closing || snapshot.isOpen;
      ++pendingReveal;
      update({ isOpen: false, query: "" });
      return true;
    },
    handoff(run: () => void) {
      if (!permitted({ kind: "handoff", run })) return false;
      if (!snapshot.isOpen && !closing) run();
      else {
        closing = true;
        afterClose = run;
        ++pendingReveal;
        update({ isOpen: false, query: "" });
      }
      return true;
    },
    finishClose,
    setQuery(query: string) {
      update({ query });
    },
    registerGuard(owner: string, guard: { current: SettingsGuard }) {
      const entry = { guard };
      guards.set(owner, entry);
      return () => {
        if (guards.get(owner) === entry) guards.delete(owner);
      };
    },
    registerSource(source: SettingsSearchSource) {
      if (source.reader !== null && source.reader !== reader) return () => {};
      const entry = { source };
      sources.set(source.owner, entry);
      update({ sources: publicSources() });
      return () => {
        if (sources.get(source.owner) !== entry) return;
        sources.delete(source.owner);
        update({ sources: publicSources() });
      };
    },
    registerMount(section: SettingsSectionId, mount: SettingsSectionMount) {
      const token = {};
      mounts.set(section, token);
      update({ mounts: { ...snapshot.mounts, [section]: mount } });
      void revealPending();
      return () => {
        if (mounts.get(section) !== token) return;
        mounts.delete(section);
        const remaining = { ...snapshot.mounts };
        delete remaining[section];
        update({ mounts: remaining });
      };
    },
    registerReveal(
      section: SettingsSectionId,
      ownerReader: string | null,
      reveal: SettingsReveal,
    ) {
      if (ownerReader !== null && ownerReader !== reader) return () => {};
      const entry = { reader: ownerReader, reveal };
      reveals.set(section, entry);
      void revealPending();
      return () => {
        if (reveals.get(section) === entry) reveals.delete(section);
      };
    },
  };
}

export type SettingsNavigation = ReturnType<typeof createSettingsNavigation>;
