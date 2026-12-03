import {
  createContext,
  useContext,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import {
  createSettingsNavigation,
  type SettingsGuard,
  type SettingsNavigation,
  type SettingsSectionId,
} from "./settingsNavigation";

const SettingsContext = createContext<SettingsNavigation | null>(null);

export type SettingsSection = {
  id: SettingsSectionId;
  label: string;
  group: "preferences" | "advanced";
  content?: ReactNode;
};

export function useSettingsNavigation(reader: string | null) {
  const [navigation] = useState(() => createSettingsNavigation(reader));
  navigation.setReader(reader);
  useLayoutEffect(() => navigation.notify(), [navigation, reader]);
  return navigation;
}

export function SettingsProvider({
  navigation,
  children,
}: {
  navigation: SettingsNavigation;
  children: ReactNode;
}) {
  return (
    <SettingsContext.Provider value={navigation}>
      {children}
    </SettingsContext.Provider>
  );
}

export function useSettingsDestination() {
  return useContext(SettingsContext);
}

export function useSettingsSnapshot(navigation: SettingsNavigation) {
  return useSyncExternalStore(navigation.subscribe, navigation.getSnapshot);
}

/** Register once; update the live answer during render, before any effect or
 * event can dispatch an exit against the previous stage. */
export function useSettingsGuard(
  navigation: SettingsNavigation | null,
  owner: string,
  guard: SettingsGuard,
) {
  const live = useRef(guard);
  live.current = guard;
  useLayoutEffect(
    () => navigation?.registerGuard(owner, live),
    [navigation, owner],
  );
}
