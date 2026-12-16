import {
  useCallback,
  useRef,
  type ComponentProps,
  type RefObject,
  type SetStateAction,
} from "react";
import { EmptyState } from "@/components/ui/empty";
import type { DocsLanguage } from "../ipc/environment";
import type { Action } from "../shell/actions";
import { AgentHandoffContext, type AgentHandoff } from "../shell/agentHandoff";
import { ModelListContext, type ModelList } from "../shell/agentModelList";
import {
  GoogleSignInContext,
  type GoogleSignInDoor,
} from "../shell/googleSignInDoor";
import { ProfileStepContext } from "../shell/profileStepDoor";
import { ledgerPeriod } from "../shell/ledgerPeriods";
import type { useFilingCalendar } from "../shell/calendar";
import type { useHome } from "../shell/home";
import type { useOperations } from "../shell/operations";
import type { useReference } from "../shell/reference";
import type { Host } from "../shell/host";
import type { LedgerProfileStep } from "../shell/ledger";
import type { ProfileReturn } from "../shell/useProfilePageAsks";
import { useAeatSyncAsk } from "../shell/useAeatSyncAsk";
import { homeTabsOffered } from "../shell/useWorkspaceVisibility";
import {
  homeTabShown,
  type Layout,
  type LedgerView,
  type Maximized,
  type Prefs,
  type ProfileView,
} from "../shell/layout";
import type { OutputLanguage } from "../shell/modeloContract/modelo";
import type { useNavigator } from "../shell/navigation/useNavigator";
import type { SignInController } from "../shell/signIn";
import type { Translate } from "../shell/strings";
import type { useDesktopEnvironment } from "../shell/useDesktopEnvironment";
import type { useLanguage } from "../shell/useLanguage";
import type { useShellMenus } from "../shell/useShellMenus";
import type { useShellShortcuts } from "../shell/useShellShortcuts";
import type { useUserProfile } from "../shell/userProfile";
import type { useWindowSetup } from "../shell/useWindowSetup";
import { AeatSyncTab } from "./aeatSync/AeatSyncTab";
import { BrowserPage } from "./browser/BrowserPage";
import type { OpenMenu } from "./ContextMenu";
import { DocsFrame, type DocsFrameApi } from "./DocsFrame";
import { FilingCalendarView, type CalendarMemory } from "./FilingCalendar";
import { HomePage, type HomeTabView } from "./home/HomePage";
import type { PastFilingsMemory } from "./home/PastFilings";
import { PastFilingsTab } from "./PastFilingsTab";
import { OperationsPage } from "./operations/OperationsPage";
import { ReferencePage } from "./reference/ReferencePage";
import { WithholdingPage } from "./withholding/WithholdingPage";
import type { LeaveGuard } from "./ledger/editing/LedgerEditing";
import { LedgerPage, type LedgerMemory } from "./ledger/LedgerPage";
import { DeclarationsPane } from "./modelo/declarations/DeclarationsPane";
import type { DeclarationsMemory } from "./modelo/declarations/DeclarationsPage";
import {
  DeclarationsStanding,
  type CalendarStanding,
} from "./calendar/DeclarationsStanding";
import type { WorkspaceView } from "./modelo/workspace/Workspace";
import type { PaneControl } from "./PaneHeader";
import { UserProfilePage } from "./profile/UserProfilePage";
import { SignedOut } from "./SignIn";

type Navigator = ReturnType<typeof useNavigator>;
type PageRef = RefObject<HTMLElement | null>;
type Area = Exclude<Maximized, null>;

/** What the first pane holds: the page of the profile asked for, or the
 * documentation, which stays loaded underneath a page. */
export function MainPane({
  host,
  reader,
  account,
  t,
  locale,
  signedIn,
  layout,
  prefs,
  maximized,
  pageOn,
  firstPaneShown,
  declarationsOn,
  ledgerOn,
  browserOn,
  browserMounted,
  browserReader,
  profileOn,
  aeatSyncOn,
  homeOn,
  withholdingOn,
  referenceOn,
  operationsOn,
  calendarOn,
  openDeclaration,
  openWorkUnit,
  showDeclarationView,
  guarded,
  askCenso,
  askProfileStep,
  askSignIn,
  googleSignIn,
  runAction,
  openView,
  openViewLink,
  ledgerMemory,
  setPage,
  showPage,
  setMaximized,
  openLink,
  guardLeave,
  declarationsPage,
  ledgerPage,
  browserPage,
  profilePage,
  homePage,
  withholdingPage,
  referencePage,
  operationsPage,
  calendarPage,
  toggleMaximize,
  maximizeControl,
  closePage,
  routedLedger,
  modelList,
  agentHandoff = null,
  changeLedgerView,
  changeProfileView,
  contribute,
  setLedgerFloor,
  browserHome,
  isShellChord,
  setBrowserKeptFor,
  byId,
  openMenu,
  profileAccountActions,
  copy,
  say,
  profileHost,
  aeatAsked,
  aeatHandled,
  censoAsked,
  censoHandled,
  profileStep,
  profileStepHandled,
  profileReturn,
  home,
  reference,
  operations,
  calendar,
  calendarProfile,
  calendarMemory,
  patch,
  environment,
  docsEntry,
  docs,
  languages,
  language,
  chords,
  setDocsTheme,
  setDocsSearchReady,
  setDocsHistory,
  runShortcut,
  docsMenu,
}: {
  host: Host;
  reader: string | null;
  account: SignInController;
  t: Translate;
  locale: string;
  signedIn: boolean;
  layout: Layout;
  prefs: Prefs;
  maximized: Maximized;
  pageOn: boolean;
  firstPaneShown: boolean;
  declarationsOn: boolean;
  ledgerOn: boolean;
  browserOn: boolean;
  browserMounted: boolean;
  /** Whose browser page stands: the reader's, or the one kept through a
   * transient account phase; null where it is withheld. */
  browserReader: string | null;
  profileOn: boolean;
  aeatSyncOn: boolean;
  homeOn: boolean;
  withholdingOn: boolean;
  referenceOn: boolean;
  operationsOn: boolean;
  calendarOn: boolean;
  openDeclaration: {
    workUnitId: string | null;
    view: WorkspaceView | null;
    arrival: number;
    memory: { current: DeclarationsMemory };
  };
  openWorkUnit: (workUnitId: string | null) => void;
  showDeclarationView: (view: WorkspaceView) => void;
  guarded: (proceed: () => void) => void;
  askCenso: () => void;
  askProfileStep: (step: LedgerProfileStep, back?: ProfileReturn) => void;
  askSignIn: () => void;
  runAction: (id: string) => void;
  openView: Navigator["openView"];
  openViewLink: Navigator["openLink"];
  ledgerMemory: { current: LedgerMemory };
  setPage: (next: Layout["page"]) => void;
  showPage: (page: Layout["page"]) => void;
  setMaximized: (update: SetStateAction<Maximized>) => void;
  openLink: (url: string) => void;
  guardLeave: (guard: LeaveGuard | null) => void;
  declarationsPage: PageRef;
  ledgerPage: PageRef;
  browserPage: PageRef;
  profilePage: PageRef;
  homePage: PageRef;
  withholdingPage: PageRef;
  referencePage: PageRef;
  operationsPage: PageRef;
  calendarPage: PageRef;
  toggleMaximize: (area: Area) => void;
  maximizeControl: (area: Area, labelKey: string) => PaneControl;
  closePage: () => void;
  routedLedger: ReturnType<typeof useWindowSetup>["routedLedger"];
  modelList: ModelList | null;
  /** The way the Libro hands a movement to the agent column. */
  agentHandoff?: AgentHandoff | null;
  changeLedgerView: (update: (current: LedgerView) => LedgerView) => void;
  changeProfileView: (update: (current: ProfileView) => ProfileView) => void;
  contribute: (actions: (() => Action[]) | null) => void;
  setLedgerFloor: (floor: number | null) => void;
  browserHome: number;
  isShellChord: ReturnType<typeof useShellShortcuts>["isShellChord"];
  setBrowserKeptFor: (reader: string | null) => void;
  byId: (id: string) => Action | undefined;
  openMenu: OpenMenu;
  profileAccountActions: () => Action[];
  copy: (text: string) => void;
  say: (text: string) => void;
  profileHost: ReturnType<typeof useWindowSetup>["profileHost"];
  aeatAsked: boolean;
  aeatHandled: () => void;
  censoAsked: boolean;
  censoHandled: () => void;
  profileStep: LedgerProfileStep | null;
  profileStepHandled: () => void;
  /** The profile's Google sign-in, where a refusal inside a declaration
   * names it and the account can be signed into now; null otherwise. */
  googleSignIn: GoogleSignInDoor | null;
  profileReturn: ProfileReturn | null;
  home: ReturnType<typeof useHome>;
  reference: ReturnType<typeof useReference>;
  operations: ReturnType<typeof useOperations>;
  calendar: ReturnType<typeof useFilingCalendar>;
  calendarProfile: ReturnType<typeof useUserProfile>;
  calendarMemory: { current: CalendarMemory };
  patch: (change: Partial<Layout>) => void;
  environment: ReturnType<typeof useDesktopEnvironment>;
  docsEntry: DocsLanguage | null;
  docs: RefObject<DocsFrameApi | null>;
  languages: ComponentProps<typeof DocsFrame>["languages"];
  language: ReturnType<typeof useLanguage>;
  chords: ReturnType<typeof useShellShortcuts>["chords"];
  setDocsTheme: ComponentProps<typeof DocsFrame>["onTheme"];
  setDocsSearchReady: (ready: boolean) => void;
  setDocsHistory: (can: { back: boolean; forward: boolean }) => void;
  runShortcut: ReturnType<typeof useShellShortcuts>["runShortcut"];
  docsMenu: ReturnType<typeof useShellMenus>["docsMenu"];
}) {
  // The profile page is large: what it is given stays the same object from
  // one render of the window to the next, so it draws only when it changes.
  const toggleProfileMaximized = useCallback(
    () => toggleMaximize("docs"),
    [toggleMaximize],
  );
  const homeTab = homeTabShown(layout, homeTabsOffered(host));
  // The AEAT sync is Home's tab: an update asked of it holds while it shows.
  const aeatSyncAsk = useAeatSyncAsk({
    page: homeOn && homeTab === "aeat-sync" ? "aeat-sync" : layout.page,
    openView,
  });
  const pastFilingsMemory = useRef<PastFilingsMemory>({});
  // The calendar page, with where the profile's returns stand as the
  // declarations list says it, or null where that is not read.
  const calendarView = (standing: CalendarStanding | null) => (
    <FilingCalendarView
      standing={standing}
      page={calendarPage}
      state={calendar.state}
      profile={
        calendarProfile.loading || calendarProfile.error
          ? null
          : calendarProfile.data
      }
      onNavigate={openViewLink}
      attempt={calendar.attempt}
      today={calendar.today}
      memory={calendarMemory}
      defaultView={layout.calendarView}
      onViewChange={(calendarView) => patch({ calendarView })}
      // Withheld, it says what the sign-in dialog says of the account,
      // with the same ways on.
      withheld={
        <SignedOut
          account={account}
          lead={t("desktop.calendar.signed_out")}
          quiet
          onSignIn={askSignIn}
        />
      }
      locale={locale}
      refreshing={calendar.refreshing}
      onRefresh={calendar.refresh}
      year={calendar.year}
      yearFailed={calendar.yearFailed}
      onYearStep={calendar.step}
      onYearCurrent={calendar.current}
    />
  );
  // Home's tabs, as the host offers them: the calendar with where the
  // profile's returns stand, the returns already filed, and the AEAT sync.
  const homeTabs: HomeTabView[] = [
    ...(host.views
      ? [
          {
            id: "calendar" as const,
            width: "full" as const,
            render: () =>
              host.modelo ? (
                // Where things stand is the declarations list's to say: read
                // from the list's own memory, as the declarations page reads
                // it.
                <DeclarationsStanding
                  port={host.modelo}
                  reader={reader}
                  language={locale as OutputLanguage}
                  shown={firstPaneShown && calendarOn}
                  memory={openDeclaration.memory}
                >
                  {(standing) => calendarView(standing)}
                </DeclarationsStanding>
              ) : (
                calendarView(null)
              ),
          },
        ]
      : []),
    ...(host.modelo
      ? [
          {
            id: "past-filings" as const,
            width: "page" as const,
            filters: true,
            render: ({ filters }: { filters: HTMLElement | null }) =>
              host.modelo && (
                // Each return set against the AEAT sync's own results read.
                <PastFilingsTab
                  aeat={host.aeatSync}
                  results={host.aeatSyncResults}
                  onUpdate={
                    signedIn && host.aeatSync
                      ? () => aeatSyncAsk.ask(["filed", "expedientes"])
                      : undefined
                  }
                  port={host.modelo}
                  reader={reader}
                  language={locale as OutputLanguage}
                  shown={firstPaneShown && homeTab === "past-filings"}
                  memory={pastFilingsMemory}
                  filtersPlace={filters}
                  withheld={
                    <SignedOut
                      account={account}
                      lead={t("desktop.home.signed_out")}
                      quiet
                      onSignIn={askSignIn}
                    />
                  }
                  // A filed return opens its declaration, past the guards.
                  onOpen={(workUnitId) =>
                    guarded(() => {
                      openWorkUnit(workUnitId);
                      setPage("declarations");
                    })
                  }
                />
              ),
          },
        ]
      : []),
    ...(host.aeatSync
      ? [
          {
            id: "aeat-sync" as const,
            width: "page" as const,
            render: () =>
              host.aeatSync &&
              (reader !== null ? (
                <AeatSyncTab
                  key={reader}
                  port={host.aeatSync}
                  reader={reader}
                  language={locale}
                  shown={firstPaneShown && aeatSyncOn}
                  results={host.aeatSyncResults}
                  run={host.aeatSyncRun}
                  prepare={host.aeatSyncPrepare}
                  onOpenAccess={() => openView("profile/aeat-access")}
                  onOpenAeat={() => openView("browser")}
                  onOpenExternal={openLink}
                  onReviewCensus={askCenso}
                  asked={aeatSyncAsk.asked}
                  onAskedHandled={aeatSyncAsk.handled}
                />
              ) : (
                <SignedOut
                  account={account}
                  lead={t("desktop.aeat_sync.signed_out")}
                  quiet
                  onSignIn={askSignIn}
                />
              )),
          },
        ]
      : []),
  ];
  return (
    <>
      {declarationsOn && host.modelo ? (
        // The door a refusal inside an open declaration names for the
        // profile, asked through the staged-edit guard before it is left.
        <ProfileStepContext.Provider
          value={
            signedIn && host.userProfile
              ? (step) => guarded(() => askProfileStep(step))
              : null
          }
        >
          <GoogleSignInContext.Provider value={signedIn ? googleSignIn : null}>
            <DeclarationsPane
              key={openDeclaration.arrival}
              port={host.modelo}
              reader={reader}
              workUnitId={openDeclaration.workUnitId}
              view={openDeclaration.view}
              onViewChange={showDeclarationView}
              onOpen={openWorkUnit}
              onOpenWork={(id) => guarded(() => openWorkUnit(id))}
              // The one census flow, as the palette offers it.
              onCensus={
                signedIn && host.censo && host.userProfile
                  ? askCenso
                  : undefined
              }
              // The AEAT sync page's own update of the AEAT's record of what
              // was filed, asked there first, with its checks and its run.
              onAeatSync={
                signedIn && host.aeatSync
                  ? () => aeatSyncAsk.ask(["filed", "expedientes"])
                  : undefined
              }
              // The door a readiness refusal here names; only the window that has
              // a profile page can offer it.
              // A step asked while making a declaration keeps the way back to
              // it: the list comes back with that declaration's choice reopened.
              onProfileStep={
                signedIn && host.userProfile
                  ? (step, reopen) =>
                      askProfileStep(
                        step,
                        reopen && {
                          words: reopen.words,
                          run: () =>
                            guarded(() => {
                              openDeclaration.memory.current.reopen =
                                reopen.start;
                              openWorkUnit(null);
                              setPage("declarations");
                            }),
                        },
                      )
                  : undefined
              }
              // The movement a calculation refusal names; only a window with a
              // Libro can open it. The Libro opens on the period the backend
              // served as showing the movement, where it served one.
              onOpenMovement={
                host.ledger
                  ? (transactionId, period) =>
                      guarded(() =>
                        openView(
                          "ledger/movements",
                          { select: transactionId },
                          null,
                          period
                            ? {
                                opened: () => {
                                  ledgerMemory.current.period =
                                    ledgerPeriod(period);
                                },
                              }
                            : undefined,
                        ),
                      )
                  : undefined
              }
              // The invoice a check line asks a document for, or a ledger hold
              // names: the Libro opens it in its editor, on the period the
              // backend served as showing it, where it served one.
              onOpenInvoice={
                host.ledger
                  ? (invoiceId, period) =>
                      guarded(() =>
                        openView(
                          "ledger/invoices",
                          { select: invoiceId },
                          null,
                          {
                            opened: () => {
                              ledgerMemory.current.invoiceToOpen = invoiceId;
                              if (period)
                                ledgerMemory.current.period =
                                  ledgerPeriod(period);
                            },
                          },
                        ),
                      )
                  : undefined
              }
              // The counterparty a calculation note asks a statement for; the
              // Libro opens Rules › Counterparties on what the way out bound.
              onOpenCounterparty={
                host.ledger
                  ? (ask) =>
                      guarded(() =>
                        openView("ledger/rules", {}, null, {
                          opened: () => {
                            ledgerMemory.current.counterpartyAsk = ask;
                          },
                        }),
                      )
                  : undefined
              }
              onBack={() => guarded(() => openWorkUnit(null))}
              onOpenSurface={(surface) => {
                if (surface === "declarations")
                  guarded(() => openWorkUnit(null));
                else if (surface === "ledger") runAction("view.ledger");
                else if (surface === "withholding")
                  // The Ledger page opens on the area asked for, once shown.
                  openView("ledger/registers", {}, null, {
                    opened: () => {
                      ledgerMemory.current.registersArea = "withholding";
                    },
                  });
                else if (surface === "profile") setPage("profile");
              }}
              // Only an area this window has a page for is linked.
              canOpenSurface={(surface) =>
                surface === "declarations" ||
                (surface === "ledger" && host.ledger !== undefined) ||
                (surface === "withholding" && host.ledger !== undefined) ||
                (surface === "profile" && host.userProfile !== undefined)
              }
              openLink={openLink}
              guardLeave={guardLeave}
              memory={openDeclaration.memory}
              withheld={
                <SignedOut
                  account={account}
                  lead={t("desktop.declarations.signed_out")}
                  quiet
                  onSignIn={askSignIn}
                />
              }
              // The desktop's locales are the read models' output languages.
              language={locale as OutputLanguage}
              locale={locale}
              shown={firstPaneShown}
              page={declarationsPage}
              profileCompanions={
                host.profileCompanions && host.userProfile
                  ? {
                      reads: host.profileCompanions,
                      change: host.userProfile.change,
                    }
                  : undefined
              }
              borrador={host.borrador}
              pane={{
                title: t("workspace.declarations.destination.overview"),
                onToggleMaximize: () => toggleMaximize("docs"),
                controls: [
                  maximizeControl("docs", "desktop.declarations.maximize"),
                  {
                    id: "close",
                    icon: "close",
                    label: t("desktop.declarations.close"),
                    run: closePage,
                  },
                ],
              }}
            />
          </GoogleSignInContext.Provider>
        </ProfileStepContext.Provider>
      ) : ledgerOn && routedLedger ? (
        <ModelListContext.Provider value={modelList}>
          <AgentHandoffContext.Provider value={agentHandoff}>
            {/* The door a refusal here names for the profile, as the declarations
              page offers it: only a window with a profile page, signed in. */}
            <ProfileStepContext.Provider
              value={signedIn && host.userProfile ? askProfileStep : null}
            >
              <LedgerPage
                key={reader ?? ""}
                port={routedLedger}
                reader={reader}
                withheld={
                  <SignedOut
                    account={account}
                    lead={t("desktop.ledger.signed_out")}
                    quiet
                    onSignIn={askSignIn}
                  />
                }
                locale={locale}
                shown={firstPaneShown}
                page={ledgerPage}
                view={layout.ledgerView}
                onViewChange={changeLedgerView}
                memory={ledgerMemory}
                contribute={contribute}
                copy={(text) => host.writeClipboard(text)}
                paste={() => host.readClipboard()}
                onOpenLink={openLink}
                onFloor={setLedgerFloor}
                pane={{
                  title: t("desktop.ledger.title"),
                  onToggleMaximize: () => toggleMaximize("docs"),
                  controls: [
                    maximizeControl("docs", "desktop.ledger.maximize"),
                    {
                      id: "close",
                      icon: "close",
                      label: t("desktop.ledger.close"),
                      run: closePage,
                    },
                  ],
                }}
              />
            </ProfileStepContext.Provider>
          </AgentHandoffContext.Provider>
        </ModelListContext.Provider>
      ) : null}
      {browserMounted && host.sedeView && (
        // A view the runtime refuses for a missing component offers its setup.
        <BrowserPage
          key={browserReader ?? ""}
          port={host.sedeView}
          withheld={
            browserReader === null ? (
              <SignedOut
                account={account}
                lead={t("desktop.browser.failure.not_signed_in")}
                quiet
                onSignIn={askSignIn}
              />
            ) : undefined
          }
          page={browserPage}
          shown={browserOn && firstPaneShown}
          home={browserHome}
          isShellChord={isShellChord}
          pane={{
            title: t("desktop.browser.title"),
            onToggleMaximize: () => toggleMaximize("docs"),
            controls: [
              maximizeControl("docs", "desktop.browser.maximize"),
              {
                id: "close",
                icon: "close",
                label: t("desktop.browser.close"),
                // Closing the page, unlike leaving it, ends the view.
                run: () => {
                  guarded(() => {
                    setBrowserKeptFor(null);
                    showPage("docs");
                  });
                  setMaximized(null);
                },
              },
            ],
          }}
        />
      )}
      {profileOn &&
        (reader !== null ? (
          <UserProfilePage
            maximized={maximized === "docs"}
            onToggleMaximize={toggleProfileMaximized}
            maximizeChord={byId("view.maximize")?.chords?.[0]}
            contribute={contribute}
            openMenu={openMenu}
            accountActions={profileAccountActions}
            onCopy={copy}
            onNotice={say}
            view={layout.profileView}
            onViewChange={changeProfileView}
            page={profilePage}
            key={reader}
            host={profileHost}
            reader={reader}
            sessionEnded={account.sessionEnded}
            language={locale}
            shown={firstPaneShown}
            aeatAsked={aeatAsked}
            onAeatHandled={aeatHandled}
            censoAsked={censoAsked}
            onCensoHandled={censoHandled}
            profileStep={profileStep}
            onProfileStepHandled={profileStepHandled}
            profileReturn={profileReturn}
          />
        ) : (
          <SignedOut
            account={account}
            lead={t("desktop.profile.signed_out")}
            quiet
            onSignIn={askSignIn}
          />
        ))}
      {homeOn && homeTab && (
        <HomePage
          page={homePage}
          tab={homeTab}
          tabs={homeTabs}
          // Every tab stays drawn once shown, so choosing one takes nothing
          // down: it only changes the tab the layout keeps.
          onTab={(homeTab) => patch({ homeTab })}
          state={home.state}
          attempt={home.attempt}
          locale={locale}
          refreshing={home.refreshing}
          onRefresh={home.refresh}
          pane={{
            onToggleMaximize: () => toggleMaximize("docs"),
            controls: [maximizeControl("docs", "desktop.pane.maximize_docs")],
          }}
          // Withheld, it says what the sign-in dialog says of the
          // account, with the same ways on.
          withheld={
            <SignedOut
              account={account}
              lead={t("desktop.home.signed_out")}
              quiet
              onSignIn={askSignIn}
            />
          }
          // A row names a view of the window and opens it as a link does.
          onOpen={(destination) => openView(destination)}
          // A row about one declaration opens it, where its step is offered.
          onOpenDeclaration={(workUnitId) =>
            guarded(() => {
              openWorkUnit(workUnitId);
              setPage("declarations");
            })
          }
        />
      )}
      {withholdingOn && routedLedger && (
        <WithholdingPage
          key={reader ?? ""}
          port={routedLedger}
          reader={reader}
          locale={locale}
          page={withholdingPage}
          pane={{
            onToggleMaximize: () => toggleMaximize("docs"),
            controls: [maximizeControl("docs", "desktop.pane.maximize_docs")],
          }}
          withheld={
            <SignedOut
              account={account}
              lead={t("desktop.withholding.signed_out")}
              quiet
              onSignIn={askSignIn}
            />
          }
          // The certificates are recorded and changed in the Ledger's own
          // register, which opens on the withholding area once shown.
          onOpenLedger={() =>
            openView("ledger/registers", {}, null, {
              opened: () => {
                ledgerMemory.current.registersArea = "withholding";
              },
            })
          }
        />
      )}
      {referenceOn && (
        <ReferencePage
          key={reader ?? ""}
          page={referencePage}
          state={reference.state}
          attempt={reference.attempt}
          pane={{
            onToggleMaximize: () => toggleMaximize("docs"),
            controls: [maximizeControl("docs", "desktop.pane.maximize_docs")],
          }}
          withheld={
            <SignedOut
              account={account}
              lead={t("desktop.reference.signed_out")}
              quiet
              onSignIn={askSignIn}
            />
          }
          onSearch={reference.search}
        />
      )}
      {operationsOn && (
        <OperationsPage
          key={reader ?? ""}
          page={operationsPage}
          state={operations.state}
          attempt={operations.attempt}
          refreshing={operations.refreshing}
          locale={locale}
          pane={{
            onToggleMaximize: () => toggleMaximize("docs"),
            controls: [maximizeControl("docs", "desktop.pane.maximize_docs")],
          }}
          withheld={
            <SignedOut
              account={account}
              lead={t("desktop.operations.signed_out")}
              quiet
              onSignIn={askSignIn}
            />
          }
          filter={operations.filter}
          onFilter={operations.choose}
          onRefresh={operations.refresh}
          onMore={operations.more}
          // A run's page is a view of the window and opens as a link does.
          onOpen={(destination) => openView(destination)}
          onCopy={(text) => host.writeClipboard(text)}
        />
      )}
      {/* Put aside, not unloaded: the page it was on is there on return. */}
      <div className={pageOn ? "hidden" : "contents"}>
        {environment.state === "ready" &&
        environment.value.docs.state === "bundled" &&
        docsEntry ? (
          <DocsFrame
            ref={docs}
            origin={environment.value.docs.origin}
            entry={docsEntry.entry}
            language={docsEntry.code}
            languages={languages}
            onLanguage={(code) => void language.change(code)}
            title={t("desktop.docs.frame_title")}
            chords={chords}
            zoom={layout.zoom}
            appearance={prefs.appearance === "follow" ? null : prefs.appearance}
            onReady={({ theme, features }) => {
              setDocsTheme(theme);
              setDocsSearchReady(features.includes("search"));
            }}
            onTheme={setDocsTheme}
            onShortcut={runShortcut}
            onOpenExternal={openLink}
            onMenu={docsMenu}
            onHistory={setDocsHistory}
          />
        ) : environment.state === "ready" &&
          environment.value.docs.state !== "bundled" ? (
          <EmptyState
            role="status"
            icon="book"
            description={t(
              environment.value.docs.state === "notBundled"
                ? "desktop.docs.not_bundled"
                : "desktop.docs.unavailable",
            )}
          />
        ) : environment.state === "unavailable" ? (
          <EmptyState
            role="status"
            icon="unplug"
            description={t("desktop.host.unavailable")}
          />
        ) : environment.state === "failed" ? (
          <EmptyState
            role="alert"
            icon="alert"
            description={t("desktop.host.failed")}
          />
        ) : (
          <EmptyState
            role="status"
            busy
            description={t("desktop.docs.loading")}
          />
        )}
      </div>
    </>
  );
}
