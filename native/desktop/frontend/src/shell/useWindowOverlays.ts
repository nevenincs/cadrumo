import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type SetStateAction,
} from "react";
import type { MenuAnchor, MenuEntry } from "../components/ContextMenu";
import type { Action } from "./actions";
import { useSettingsNavigation, useSettingsSnapshot } from "./SettingsContext";

/** A context menu the shell draws, where, and what its opener hears once it
 * is no longer shown. */
export type ShownMenu = {
  items: MenuEntry[];
  at: MenuAnchor;
  closed?: () => void;
};

/** What the window lays over the workspace: the palette with what the shown
 * page adds to it, the settings, the About and Instalación dialogs and the
 * context menu. */
export function useWindowOverlays(reader: string | null = null) {
  const [paletteOpen, setPaletteOpen] = useState(false);
  // What the shown page offers the palette besides the window's own actions,
  // read as the palette opens and listed before them.
  const contributed = useRef<(() => Action[]) | null>(null);
  const [paletteExtra, setPaletteExtra] = useState<Action[]>([]);
  const contribute = useCallback((actions: (() => Action[]) | null) => {
    contributed.current = actions;
  }, []);
  const settings = useSettingsNavigation(reader);
  const settingsOpen = useSettingsSnapshot(settings).isOpen;
  const setSettingsOpen = useCallback(
    (update: SetStateAction<boolean>) => {
      const open =
        typeof update === "function"
          ? update(settings.getSnapshot().isOpen)
          : update;
      if (open) settings.open();
      else settings.close();
    },
    [settings],
  );
  const [aboutOpen, showAbout] = useState(false);
  const setAboutOpen = useCallback(
    (update: SetStateAction<boolean>) => {
      const open = typeof update === "function" ? update(aboutOpen) : update;
      if (open) settings.handoff(() => showAbout(true));
      else showAbout(false);
    },
    [settings, aboutOpen],
  );
  const [installationOpen, showInstallation] = useState(false);
  // Instalación opened from Settings goes back to Settings when it is left;
  // opened from anywhere else, it simply closes. Settings is still shown at
  // the moment its row opens Instalación, which is how the origin is read.
  const returnToSettings = useRef(false);
  const setInstallationOpen = useCallback(
    (open: boolean) => {
      if (open && settings.getSnapshot().isOpen) {
        settings.handoff(() => {
          returnToSettings.current = true;
          showInstallation(true);
        });
        return;
      } else if (!open && returnToSettings.current) {
        returnToSettings.current = false;
        settings.open();
      }
      showInstallation(open);
    },
    [settings],
  );
  const [menu, setMenu] = useState<ShownMenu | null>(null);
  // Menus: the shell draws every one, in the Cadrumo theme, whichever host it
  // runs in. The caller places it: at the pointer, or at what holds focus.
  const openMenu = useCallback(
    (items: MenuEntry[], at: MenuAnchor, closed?: () => void) =>
      setMenu({ items, at, closed }),
    [],
  );
  // A menu stops being shown when it is chosen from, put away or replaced by
  // another; each of those tells its opener, which shows it is collapsed.
  useEffect(() => {
    const shown = menu;
    return () => shown?.closed?.();
  }, [menu]);
  return {
    paletteOpen,
    setPaletteOpen,
    contributed,
    paletteExtra,
    setPaletteExtra,
    contribute,
    settingsOpen,
    settings,
    setSettingsOpen,
    aboutOpen,
    setAboutOpen,
    installationOpen,
    setInstallationOpen,
    menu,
    setMenu,
    openMenu,
  };
}
