import settings from "virtual:operational-settings";
import { TooltipProvider } from "@/components/ui/tooltip";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useMemo } from "react";
import { AccountDialogs } from "./components/AccountDialogs";
import { AttendanceRequests } from "./components/AttendanceRequests";
import { MainPane } from "./components/MainPane";
import { Rail, RailToolbarItem } from "./components/Rail";
import { WindowStatus } from "./components/shell/WindowStatus";
import { railItems } from "./components/railItems";
import { ShellDock } from "./components/ShellDock";
import { WindowOverlays } from "./components/WindowOverlays";
import { canSignInGoogle } from "./components/setup/setupWords";
import { WindowTitlebar } from "./components/WindowTitlebar";
import { useAbout } from "./shell/about";
import { useBackgroundTaskSource } from "./shell/backgroundTasks";
import { viewerPosition } from "./shell/navigation/history";
import { useViewerHistory } from "./shell/navigation/useViewerHistory";
import type { Host } from "./shell/host";
import type { OutputLanguage } from "./shell/modeloContract/modelo";
import type { ModeloDeclarationsSearchHitV1 } from "./shell/modeloContract/modeloDeclarations";
import {
  ledgerHitView,
  searchLedgerRecords,
  type LedgerSearchHitV1,
} from "./shell/ledgerSearch";
import { paneControls } from "./shell/paneControls";
import { ShellContexts } from "./shell/ShellContexts";
import { useSignIn } from "./shell/signIn";
import { useActionRunner } from "./shell/useActionRunner";
import { useColumnCommands } from "./shell/useColumnCommands";
import { useDesktopEnvironment } from "./shell/useDesktopEnvironment";
import { useDocsFrameState } from "./shell/useDocsFrameState";
import { useDocsNavigation } from "./shell/useDocsNavigation";
import { useFocusCycle } from "./shell/useFocusCycle";
import { useFocusWish } from "./shell/useFocusWish";
import { useHostClipboard } from "./shell/useHostClipboard";
import { useHostNotices } from "./shell/useHostNotices";
import { useLogControls } from "./shell/useLogControls";
import { useOpenExternal } from "./shell/useOpenExternal";
import { usePageArrival } from "./shell/usePageArrival";
import { usePageMemories } from "./shell/usePageMemories";
import { usePastedLink } from "./shell/usePastedLink";
import { usePersistedLayout } from "./shell/usePersistedLayout";
import { useProfilePageAsks } from "./shell/useProfilePageAsks";
import { useReadingModelPicker } from "./shell/useReadingModelPicker";
import { useShellActions } from "./shell/useShellActions";
import { useAdvancedActions } from "./shell/useAdvancedActions";
import { useShellMenus } from "./shell/useShellMenus";
import { useShellShortcuts } from "./shell/useShellShortcuts";
import { useSignInFlow } from "./shell/useSignInFlow";
import { useTerminalSessions } from "./shell/useTerminalSessions";
import { useToastMessage } from "./shell/useToastMessage";
import { useWebviewRecovery } from "./shell/useWebviewRecovery";
import { useWindowAppearance } from "./shell/useWindowAppearance";
import { useWindowLanguage } from "./shell/useWindowLanguage";
import { useWindowNavigation } from "./shell/useWindowNavigation";
import { useWindowOverlays } from "./shell/useWindowOverlays";
import { useWindowReads } from "./shell/useWindowReads";
import { useWindowSetup } from "./shell/useWindowSetup";
import { useWorkspaceArrangement } from "./shell/useWorkspaceArrangement";
import { useWorkspaceFocus } from "./shell/useWorkspaceFocus";
import { useWorkspaceMetrics } from "./shell/useWorkspaceMetrics";
import { useAeatSyncAsk } from "./shell/useAeatSyncAsk";
import {
  homeTabsOffered,
  useWorkspaceVisibility,
} from "./shell/useWorkspaceVisibility";
import { homeTabShown } from "./shell/layout";
import { windowViewApplication } from "./shell/windowViewApplication";
import { SettingsProvider } from "./shell/SettingsContext";

/** The desktop window: composes the hooks that own its state and behaviour
 * and the components that draw it. Hooks run in call order, and so do their
 * effects: the order below is part of the window's behaviour. */
export function App({ host }: { host: Host }) {
  const { toast, say } = useToastMessage(settings.shell_toast_ms);
  const account = useSignIn(host);
  const environment = useDesktopEnvironment(host);
  const { language, locale, languages, languageControl, t } = useWindowLanguage(
    host,
    environment,
    account,
  );

  const arrangement = useWorkspaceArrangement({
    host,
    phase: account.phase,
    say,
    t,
  });
  const {
    prefs,
    setPrefs,
    layout,
    setLayout,
    layoutNow,
    maximized,
    setMaximized,
    fullscreen,
    patch,
    showPage,
    changeLedgerView,
  } = arrangement;
  const navigation = useWindowNavigation({
    host,
    t,
    say,
    account,
    layoutNow,
    setMaximized,
    patch,
    showPage,
    activatePane: arrangement.activatePane,
  });
  const { nav, guardNavigation, guarded, setPage, closePage } = navigation;
  const { openView, openLink: openViewLink, resolve: resolveView } = nav;
  const pageAsks = useProfilePageAsks({
    page: layout.page,
    layoutNow,
    setLayout,
    guardNavigation,
  });
  const about = useAbout(host);
  const overlays = useWindowOverlays(
    account.phase === "signed-in" || account.phase === "unsupported"
      ? (account.status?.active_profile ?? "")
      : null,
  );
  const { setSettingsOpen } = overlays;
  const docsFrame = useDocsFrameState();
  const { docs } = docsFrame;
  const sessions = useTerminalSessions();
  const { terminals } = sessions;
  const metrics = useWorkspaceMetrics(prefs.fontSize);
  usePersistedLayout(prefs, layout, settings.layout_save_delay_ms);

  const signIn = useSignInFlow({
    host,
    account,
    guardNavigation,
    settingsNavigation: overlays.settings,
  });
  const { phase, signedIn, reader } = signIn;
  const views = host.views;
  const visibility = useWorkspaceVisibility({
    host,
    layout,
    docking: arrangement.docking,
    maximized,
    fullscreenPane: fullscreen.pane,
    signedIn,
    viewportWidth: arrangement.viewportWidth,
    railWidth: metrics.railWidth,
    splitMinA: metrics.splitMinA,
    agentMin: metrics.agentMin,
    docsMin: metrics.docsMin,
    panelMin: metrics.panelMin,
    ledgerFloor: arrangement.ledgerFloor,
  });
  // The AEAT sync is Home's tab: data asked of it from any page or the
  // palette holds while it shows.
  const aeatSyncAsk = useAeatSyncAsk({
    page:
      visibility.homeOn &&
      homeTabShown(layout, homeTabsOffered(host)) === "aeat-sync"
        ? "aeat-sync"
        : layout.page,
    openView,
  });
  const {
    pageOn,
    firstPaneShown,
    activePanes,
    docsVisible,
    homeVisible,
    calendarVisible,
    ledgerVisible,
    referenceVisible,
    operationsVisible,
    declarationsVisible,
    browserVisible,
    panelVisible,
    agentVisible,
  } = visibility;
  const memories = usePageMemories({
    reader,
    phase,
    activeProfile: account.status?.active_profile ?? null,
    browserOn: visibility.browserOn,
    wantsDeclarations: navigation.wantsDeclarations,
  });
  // Back and forward over the places this window has shown, for one
  // sign-in: a page, its Ledger section, the declaration open and its view.
  const history = useViewerHistory({
    reader,
    position: viewerPosition(
      layout.page,
      layout.ledgerView.section,
      memories.openDeclaration,
    ),
    ledgerSection: layout.ledgerView.section,
    guard: guardNavigation,
    show: (place) => {
      if (place.page === "declarations")
        memories.showDeclaration(place.workUnitId, place.view);
      navigation.showPagePlace(place.page, place.section);
    },
  });
  const reads = useWindowReads({
    host,
    reader,
    homeVisible,
    operationsVisible,
    calendarVisible,
    recheckAccount: signIn.recheckAccount,
    locale,
  });
  const { messages } = reads;
  const { showBrowser, showSede } = usePageArrival({
    calendarVisible,
    ledgerVisible,
    declarationsVisible,
    browserVisible,
    firstPaneShown,
    openDeclaration: memories.openDeclaration,
    calendarPage: navigation.calendarPage,
    ledgerPage: navigation.ledgerPage,
    declarationsPage: navigation.declarationsPage,
    browserPage: navigation.browserPage,
    wantsCalendar: navigation.wantsCalendar,
    wantsLedger: navigation.wantsLedger,
    wantsDeclarations: navigation.wantsDeclarations,
    wantsBrowser: navigation.wantsBrowser,
    docs,
    browserMounted: memories.browserMounted,
    setBrowserHome: memories.setBrowserHome,
    setMaximized,
    setPage,
  });
  const { terminalTheme } = useWindowAppearance({
    prefersDark: arrangement.prefersDark,
    prefs,
    locale,
  });

  const { docsEntry, goHome, openDoc, searchDocs } = useDocsNavigation({
    environment,
    locale,
    docs,
    docsSearchReady: docsFrame.docsSearchReady,
    showDocs: navigation.showDocs,
  });
  // The palette's declarations search: only where there is a profile read
  // and a modelo port; the language is the window's.
  const modeloPort = host.modelo;
  const searchDeclarations = useMemo(
    () =>
      modeloPort && reader !== null
        ? (query: string) =>
            modeloPort.search(query, locale as OutputLanguage, 8)
        : null,
    [modeloPort, reader, locale],
  );
  const openDeclarationHit = (hit: ModeloDeclarationsSearchHitV1) =>
    navigation.guarded(() => {
      if (hit.opens_local_work && hit.work_unit_id) {
        memories.openWorkUnit(hit.work_unit_id);
      } else {
        memories.showDeclarationList(
          [hit.modelo_number, hit.period_words].filter(Boolean).join(" "),
        );
      }
      setMaximized((area) => (area === "docs" ? area : null));
      navigation.setPage("declarations");
    });
  const webviewRecovery = useWebviewRecovery(host);
  useHostNotices({
    host,
    manager: account.manager,
    reader,
    signInStatus: account.status,
    say,
    t,
  });
  const openLink = useOpenExternal(host, say, t);
  const { copy, paste } = useHostClipboard({ host, terminals, say, t });
  const setup = useWindowSetup({
    host,
    reader,
    signedIn,
    locale,
    settingsNavigation: overlays.settings,
    say,
    t,
  });
  // The palette's search of the profile's movements, invoices and documents:
  // only where the window has a Ledger and a profile to read.
  const ledgerPort = setup.routedLedger;
  const searchLedger = useMemo(
    () =>
      ledgerPort && reader !== null
        ? (query: string) =>
            searchLedgerRecords(ledgerPort, query, locale as OutputLanguage, 8)
        : null,
    [ledgerPort, reader, locale],
  );
  // A hit opens its record in the Libro, on the period the backend served
  // as holding its day.
  const openLedgerHit = (hit: LedgerSearchHitV1) =>
    navigation.guarded(() => {
      const { view, params, period } = ledgerHitView(hit);
      openView(
        view,
        params,
        null,
        period
          ? {
              opened: () => {
                memories.ledgerMemory.current.period = period;
              },
            }
          : undefined,
      );
    });
  const logs = useLogControls({
    host,
    environment,
    logLevel: layout.logLevel,
    setLayout,
    say,
    t,
  });
  const { grantFocus, focusView, focusRail } = useFocusWish({
    terminals,
  });

  const columns = useColumnCommands({
    layout,
    maximized,
    setMaximized,
    patch,
    focusView,
    guarded,
    showPage,
    showDocs: navigation.showDocs,
    pageOn,
    panelVisible,
    activePanes,
    agentVisible,
    agentFits: visibility.agentFits,
    docsVisible,
    mainOccupied: visibility.mainOccupied,
    wantsAgent: navigation.wantsAgent,
  });
  const { openTab, toggleMaximize } = columns;
  const cycleFocus = useFocusCycle({
    agentVisible,
    firstPaneShown,
    panelVisible,
    activePanes,
    status: sessions.status,
    focusView,
    focusRail,
    profilePage: navigation.profilePage,
    ledgerPage: navigation.ledgerPage,
    declarationsPage: navigation.declarationsPage,
    homePage: navigation.homePage,
    referencePage: navigation.referencePage,
    operationsPage: navigation.operationsPage,
    calendarPage: navigation.calendarPage,
    aeatSyncPage: navigation.aeatSyncPage,
    docs,
    agentBody: navigation.agentBody,
  });

  // The profile's background jobs, shown in the title bar and on the rows
  // of the Ledger they hold.
  const backgroundTasks = useBackgroundTaskSource(
    host.backgroundTasks,
    host.ledger,
    reader,
  );
  const { agentControl, modelList, agentHandoff } = useReadingModelPicker(
    host.agentSession,
    openView,
    overlays.settings,
  );
  const pastedLink = usePastedLink(t, resolveView, openViewLink);
  const advanced = useAdvancedActions({
    host,
    navigation: overlays.settings,
    development: about?.status === "ready" && about.info.build_type === "debug",
    paletteOpen: overlays.paletteOpen,
    reader,
    locale,
    t,
    say,
  });

  const actions = useShellActions({
    advancedActions: advanced.actions,
    askResetLayout: arrangement.askResetLayout,
    t,
    fullscreen,
    enterFullscreen: arrangement.enterFullscreen,
    setPaletteExtra: overlays.setPaletteExtra,
    setPaletteOpen: overlays.setPaletteOpen,
    contributed: overlays.contributed,
    docsSearchReady: docsFrame.docsSearchReady,
    docsHistory: docsFrame.docsHistory,
    docsEntry,
    docs,
    goHome,
    pageOn,
    historyBack: history.back,
    historyForward: history.forward,
    patch,
    layout,
    maximized,
    setMaximized,
    toggleMaximize,
    agentVisible,
    docsVisible,
    firstPaneShown,
    panelVisible,
    activePanes,
    selectLogLevel: logs.selectLogLevel,
    openTab,
    setFilters: logs.setFilters,
    defaultFilters: logs.defaultFilters,
    host,
    revealLogs: logs.revealLogs,
    about,
    settingsNavigation: overlays.settings,
    setAboutOpen: overlays.setAboutOpen,
    setup: setup.setup,
    setupOffered: setup.setupOffered,
    setupSnapshot: setup.setupSnapshot,
    setupLive: setup.setupLive,
    setupRetryable: setup.setupRetryable,
    setupCancellable: setup.setupCancellable,
    openSetup: setup.openSetup,
    calendarVisible,
    ledgerVisible,
    declarationsVisible,
    browserVisible,
    wantsCalendar: navigation.wantsCalendar,
    wantsLedger: navigation.wantsLedger,
    wantsDeclarations: navigation.wantsDeclarations,
    setPage,
    showBrowser,
    toggleColumn: columns.toggleColumn,
    resolveView,
    openView,
    copy,
    views,
    messages,
    say,
    openLink,
    driveUrl: setup.driveUrl,
    mayEnterPassword: signIn.mayEnterPassword,
    askSignIn: signIn.askSignIn,
    canCreateProfile: signIn.canCreateProfile,
    offersProfiles: signIn.offersProfiles,
    askNewProfile: signIn.askNewProfile,
    signedIn,
    signOut: signIn.signOut,
    setSignInDismissed: signIn.setSignInDismissed,
    setManagingProfiles: signIn.setManagingProfiles,
    switchProfile: signIn.switchProfile,
    askAeatSync: aeatSyncAsk.ask,
    cycleFocus,
    terminals,
    paste,
  });
  const { actionsRef, byId, runAction, profileAccountActions } =
    useActionRunner(actions);
  navigation.bindWindow({
    showInWindow: windowViewApplication({
      tab: layout.tab,
      agentFits: visibility.agentFits,
      mainOccupied: visibility.mainOccupied,
      setMaximized,
      patch,
      showPage,
      changeLedgerView,
      askRegistersArea: (area) => {
        memories.ledgerMemory.current.registersArea = area;
      },
      setAeatAsked: pageAsks.setAeatAsked,
      openTab,
      openInstallation: () => overlays.setInstallationOpen(true),
    }),
    askSignIn: signIn.askSignIn,
  });
  const { isShellChord, chords, runShortcut } = useShellShortcuts(
    actions,
    actionsRef,
    overlays.paletteOpen,
    overlays.menu !== null ||
      (signIn.signInAsked &&
        !signIn.signInDismissed &&
        account.status !== null),
  );
  const { docsMenu, aeatMenu, terminalMenu, recordMenu } = useShellMenus({
    actionsRef,
    terminals,
    openMenu: overlays.openMenu,
    t,
    copy,
    copyLogs: logs.copyLogs,
    paste,
    runAction,
    setFilters: logs.setFilters,
    selectLogLevel: logs.selectLogLevel,
  });
  const panelMaximized = useWorkspaceFocus({
    agentVisible,
    firstPaneShown,
    maximized,
    tab: layout.tab,
    focusView,
    focusRail,
    profilePage: navigation.profilePage,
    ledgerPage: navigation.ledgerPage,
    declarationsPage: navigation.declarationsPage,
    homePage: navigation.homePage,
    referencePage: navigation.referencePage,
    operationsPage: navigation.operationsPage,
    calendarPage: navigation.calendarPage,
    aeatSyncPage: navigation.aeatSyncPage,
    docs,
    agentBody: navigation.agentBody,
    wantsAgent: navigation.wantsAgent,
  });

  const { maximizeControl } = paneControls({
    t,
    maximized,
    byId,
    toggleMaximize,
  });
  const { top: railTop, bottom: railBottom } = railItems({
    t,
    byId,
    runAction,
    host,
    views,
    layout,
    setLayout,
    setPage,
    paletteOpen: overlays.paletteOpen,
    settingsOpen: overlays.settingsOpen,
    signedIn,
    phase,
    reader,
    messages,
    agentVisible,
    docsVisible,
    firstPaneShown,
    profileOn: visibility.profileOn,
    homeVisible,
    ledgerVisible,
    referenceVisible,
    operationsVisible,
    declarationsVisible,
    browserVisible,
    panelVisible,
    showSede,
    aeatMenu,
    openMenu: overlays.openMenu,
    shownMenu: overlays.menu,
    driveUrl: setup.driveUrl,
    errorCount: logs.errorCount,
    provisioning: setup.provisioning,
    setupIncomplete: setup.setupIncomplete,
  });

  const docsPane = (
    <MainPane
      host={host}
      reader={reader}
      account={account}
      t={t}
      locale={locale}
      signedIn={signedIn}
      layout={layout}
      prefs={prefs}
      maximized={maximized}
      pageOn={pageOn}
      firstPaneShown={firstPaneShown}
      declarationsOn={visibility.declarationsOn}
      ledgerOn={visibility.ledgerOn}
      browserOn={visibility.browserOn}
      browserMounted={memories.browserMounted}
      browserReader={memories.browserReader}
      profileOn={visibility.profileOn}
      aeatSyncOn={visibility.aeatSyncOn}
      homeOn={visibility.homeOn}
      referenceOn={visibility.referenceOn}
      operationsOn={visibility.operationsOn}
      calendarOn={visibility.calendarOn}
      openDeclaration={memories.openDeclaration}
      openWorkUnit={memories.openWorkUnit}
      showDeclarationView={memories.showDeclarationView}
      guarded={guarded}
      askCenso={pageAsks.askCenso}
      aeatSyncAsk={aeatSyncAsk}
      askProfileStep={pageAsks.askProfileStep}
      askSignIn={signIn.askSignIn}
      runAction={runAction}
      openView={openView}
      openViewLink={openViewLink}
      ledgerMemory={memories.ledgerMemory}
      setPage={setPage}
      showPage={showPage}
      setMaximized={setMaximized}
      openLink={openLink}
      guardLeave={navigation.guardLeave}
      declarationsPage={navigation.declarationsPage}
      ledgerPage={navigation.ledgerPage}
      browserPage={navigation.browserPage}
      profilePage={navigation.profilePage}
      homePage={navigation.homePage}
      referencePage={navigation.referencePage}
      operationsPage={navigation.operationsPage}
      calendarPage={navigation.calendarPage}
      toggleMaximize={toggleMaximize}
      maximizeControl={maximizeControl}
      closePage={closePage}
      routedLedger={setup.routedLedger}
      modelList={modelList}
      agentHandoff={agentHandoff}
      changeLedgerView={changeLedgerView}
      changeProfileView={arrangement.changeProfileView}
      contribute={overlays.contribute}
      setLedgerFloor={arrangement.setLedgerFloor}
      browserHome={memories.browserHome}
      isShellChord={isShellChord}
      setBrowserKeptFor={memories.setBrowserKeptFor}
      byId={byId}
      openMenu={overlays.openMenu}
      profileAccountActions={profileAccountActions}
      copy={copy}
      say={say}
      profileHost={setup.profileHost}
      aeatAsked={pageAsks.aeatAsked}
      aeatHandled={pageAsks.aeatHandled}
      censoAsked={pageAsks.censoAsked}
      censoHandled={pageAsks.censoHandled}
      profileStep={pageAsks.profileStep}
      profileStepHandled={pageAsks.profileStepHandled}
      googleSignIn={
        setup.setupOffered &&
        !setup.setup.pending &&
        canSignInGoogle(setup.setupSnapshot?.google ?? null)
          ? setup.setup.signInGoogle
          : null
      }
      profileReturn={pageAsks.profileReturn}
      home={reads.home}
      reference={reads.reference}
      operations={reads.operations}
      calendar={reads.calendar}
      calendarProfile={reads.calendarProfile}
      calendarMemory={memories.calendarMemory}
      patch={patch}
      environment={environment}
      docsEntry={docsEntry}
      docs={docs}
      languages={languages}
      language={language}
      chords={chords}
      setDocsTheme={docsFrame.setDocsTheme}
      setDocsSearchReady={docsFrame.setDocsSearchReady}
      setDocsHistory={docsFrame.setDocsHistory}
      runShortcut={runShortcut}
      docsMenu={docsMenu}
    />
  );

  const resetConfirmation = (
    <Dialog
      open={arrangement.resetOpen}
      onOpenChange={(open) => {
        if (!open) arrangement.closeReset();
      }}
    >
      <DialogContent
        presentation="layer"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          const opener = arrangement.resetOpener.current;
          if (
            opener?.isConnected &&
            opener !== opener.ownerDocument.body &&
            opener.getClientRects().length
          )
            opener.focus();
          else focusRail();
        }}
      >
        <DialogHeader>
          <DialogTitle>{t("desktop.dock.reset_layout")}</DialogTitle>
          <DialogDescription>
            {t("desktop.dock.reset_layout_description")}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button
            variant="ghost"
            disabled={arrangement.resetPending}
            onClick={arrangement.closeReset}
          >
            {t("desktop.profile.cancel")}
          </Button>
          <Button
            disabled={arrangement.resetPending}
            onClick={() => void arrangement.resetLayout()}
          >
            {t("desktop.dock.reset_layout")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
  const shell = (
    <ShellContexts
      t={t}
      navigation={nav.runtime}
      provisioning={setup.provisioning}
      backgroundTasks={backgroundTasks}
    >
      <TooltipProvider>
        <div className="desktop-window flex h-dvh min-w-0 flex-col bg-chrome">
          <WindowTitlebar
            host={host}
            t={t}
            account={account}
            signIn={signIn}
            setup={setup}
            fullscreen={fullscreen}
            guardNavigation={guardNavigation}
            say={say}
            about={about}
            setSettingsOpen={setSettingsOpen}
            setAboutOpen={overlays.setAboutOpen}
            setPage={setPage}
            setLayout={setLayout}
            recovery={webviewRecovery.recovery}
            dismissRecovery={webviewRecovery.dismiss}
          />
          <div
            ref={arrangement.workspace}
            className="shell grid min-h-0 flex-1 grid-cols-[auto_1fr] grid-rows-[minmax(0,1fr)] bg-chrome"
          >
            <Rail
              label={t("desktop.rail.label")}
              top={railTop}
              bottom={railBottom}
              status={
                fullscreen.fullscreen ? (
                  <WindowStatus
                    reconnecting={account.reconnecting}
                    onSignIn={signIn.askSignIn}
                    recovery={webviewRecovery.recovery}
                    onDismissRecovery={webviewRecovery.dismiss}
                    placement="rail"
                    Item={RailToolbarItem}
                  />
                ) : undefined
              }
            />
            <ShellDock
              settingsNavigation={overlays.settings}
              onChooseReadingModel={modelList?.open}
              cancelDrag={arrangement.resetOpen}
              host={host}
              t={t}
              locale={locale}
              account={account}
              signedIn={signedIn}
              terminalTheme={terminalTheme}
              terminalFontSize={metrics.terminalFontSize}
              status={sessions.status}
              setStatus={sessions.setStatus}
              terminals={terminals}
              isShellChord={isShellChord}
              terminalMenu={terminalMenu}
              recordMenu={recordMenu}
              agentControl={agentControl}
              agentBody={navigation.agentBody}
              openMenu={overlays.openMenu}
              onToolRefused={setup.onToolRefused}
              openLink={openLink}
              openViewLink={openViewLink}
              settledSetups={setup.settledSetups}
              byId={byId}
              runAction={runAction}
              maximizeControl={maximizeControl}
              layout={layout}
              setLayout={setLayout}
              maximized={maximized}
              setMaximized={setMaximized}
              patch={patch}
              docking={arrangement.docking}
              changeDocking={arrangement.changeDocking}
              dockMinimumWidths={visibility.dockMinimumWidths}
              dockBesideWidths={visibility.dockBesideWidths}
              dockMinimumHeights={visibility.dockMinimumHeights}
              dockOffered={visibility.dockOffered}
              expandedPane={visibility.expandedPane}
              fullscreen={fullscreen}
              enterFullscreen={arrangement.enterFullscreen}
              revealPane={arrangement.revealPane}
              grantFocus={grantFocus}
              focusView={focusView}
              focusRail={focusRail}
              toggleMaximize={toggleMaximize}
              closeColumn={columns.closeColumn}
              guarded={guarded}
              showPage={showPage}
              closePage={closePage}
              setBrowserKeptFor={memories.setBrowserKeptFor}
              agentVisible={agentVisible}
              panelVisible={panelVisible}
              activePanes={activePanes}
              pageOn={pageOn}
              profileOn={visibility.profileOn}
              homeOn={visibility.homeOn}
              referenceOn={visibility.referenceOn}
              operationsOn={visibility.operationsOn}
              calendarOn={visibility.calendarOn}
              ledgerOn={visibility.ledgerOn}
              declarationsOn={visibility.declarationsOn}
              browserOn={visibility.browserOn}
              aeatSyncOn={visibility.aeatSyncOn}
              docsEntry={docsEntry}
              setErrorCount={logs.setErrorCount}
              filters={logs.filters}
              defaultFilters={logs.defaultFilters}
              setFilters={logs.setFilters}
              selectLogLevel={logs.selectLogLevel}
              copyLogs={logs.copyLogs}
              exportLogs={logs.exportLogs}
              revealLogs={logs.revealLogs}
              say={say}
              main={docsPane}
            />
            <WindowOverlays
              advanced={advanced}
              host={host}
              t={t}
              locale={locale}
              account={account}
              onSignIn={signIn.askSignInFrom}
              signedIn={signedIn}
              reader={reader}
              overlays={overlays}
              prefs={prefs}
              setPrefs={setPrefs}
              languageControl={languageControl}
              onResetLayout={arrangement.askResetLayout}
              resetConfirmation={resetConfirmation}
              about={about}
              actions={actions}
              pastedLink={pastedLink}
              searchDocs={searchDocs}
              openDoc={openDoc}
              searchDeclarations={searchDeclarations}
              openDeclarationHit={openDeclarationHit}
              searchLedger={searchLedger}
              openLedgerHit={openLedgerHit}
              focusRail={focusRail}
              copy={copy}
              toast={toast}
              prompt={nav.prompt}
              setupOffered={setup.setupOffered}
            />
            <AccountDialogs
              host={host}
              account={account}
              accountRef={signIn.accountRef}
              signInAsked={signIn.signInAsked}
              signInDismissed={signIn.signInDismissed}
              setSignInDismissed={signIn.setSignInDismissed}
              creatingProfile={signIn.creatingProfile}
              setCreatingProfile={signIn.setCreatingProfile}
              managingProfiles={signIn.managingProfiles}
              setManagingProfiles={signIn.setManagingProfiles}
              askNewProfile={signIn.askNewProfile}
              signInOpener={signIn.signInOpener}
              calendarPage={navigation.calendarPage}
              docs={docs}
              grantFocus={grantFocus}
              focusView={focusView}
              focusRail={focusRail}
              panelMaximized={panelMaximized}
              tab={layout.tab}
            />
          </div>
        </div>
        <AttendanceRequests
          attendance={host.attendance}
          profile={signedIn ? (account.status?.active_profile ?? null) : null}
          locale={locale}
        />
      </TooltipProvider>
    </ShellContexts>
  );
  return (
    <SettingsProvider navigation={overlays.settings}>{shell}</SettingsProvider>
  );
}
