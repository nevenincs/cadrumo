import type { ReactNode, RefObject } from "react";
import { PaneHeader, type PaneControl } from "../../PaneHeader";
import type { LeaveGuard } from "../../ledger/editing/LedgerEditing";
import type { OpenableSurface } from "../details/Details";
import type { BorradorPort } from "../../../shell/borrador";
import type { CounterpartyAsk } from "../../../shell/counterpartyAsk";
import type { LedgerProfileStep } from "../../../shell/ledger";
import type { PublicPeriod } from "../../../shell/ledgerInvoiceContract";
import type { ProfileCompanionKit } from "../workspace/ProfileCompanions";
import type { WorkspaceView } from "../workspace/Workspace";
import { WorkspaceScreen } from "../workspace/WorkspaceScreen";
import type { ModeloPort } from "../../../shell/modelo";
import { modeloWritesFor } from "../../../shell/modeloWriteHolds";
import type { OutputLanguage } from "../../../shell/modeloContract/modelo";
import { DeclarationsPage, type DeclarationsMemory } from "./DeclarationsPage";
import type { DeclarationReturn } from "./NewDeclarationDialog";

/**
 * The first pane while it shows declarations: the list, or the one
 * declaration the shell holds open, under the pane's own header. What either
 * reads lives in its memory only and goes with the profile.
 */
export function DeclarationsPane({
  port,
  reader,
  workUnitId,
  view,
  onViewChange,
  onOpen,
  onOpenWork,
  onCensus,
  onAeatSync,
  onProfileStep,
  onOpenMovement,
  onOpenInvoice,
  onOpenCounterparty,
  onBack,
  onOpenSurface,
  canOpenSurface,
  openLink,
  guardLeave,
  memory,
  withheld,
  language,
  locale,
  shown,
  page,
  pane,
  profileCompanions,
  borrador,
}: {
  port: ModeloPort;
  /** Whose declarations, or null while the account withholds them. */
  reader: string | null;
  /** The declaration open, or null for the list. */
  workUnitId: string | null;
  /** The open declaration's view as the window holds it; null for the one
   * it opens on. */
  view?: WorkspaceView | null;
  /** Told when the viewer moves to another view of the declaration. */
  onViewChange?: (view: WorkspaceView) => void;
  onOpen(workUnitId: string): void;
  /** Switching an open workspace must honor its staged-edit guard. */
  onOpenWork?: (workUnitId: string) => void;
  /** Asks for the window's one census flow, where it has one. */
  onCensus?: () => void;
  /** Asks the window's AEAT sync page to update what the AEAT has as
   * filed, where it has one. */
  onAeatSync?: () => void;
  /** Takes the profile step a refusal here served to the profile page, where
   * the window has one. */
  onProfileStep?: (step: LedgerProfileStep, back?: DeclarationReturn) => void;
  /** Back to the list; the shell asks first where edits are staged. */
  onBack(): void;
  onOpenSurface(surface: OpenableSurface): void;
  /** Whether the window has a page for the area; only those are linked. */
  canOpenSurface(surface: OpenableSurface): boolean;
  openLink(url: string): void;
  /** Opens one ledger movement in the Libro, where the window has one. */
  onOpenMovement?: (
    transactionId: string,
    period?: PublicPeriod | null,
  ) => void;
  /** Opens one invoice in the Libro, on the period that shows it where one
   * is known. */
  onOpenInvoice?: (invoiceId: string, period?: PublicPeriod | null) => void;
  /** Opens the counterparty journey a calculation note's way out asks for. */
  onOpenCounterparty?: (ask: CounterpartyAsk) => void;
  /** Hands the shell the guard that asks before staged edits are dropped. */
  guardLeave(guard: LeaveGuard | null): void;
  /** What the list keeps of itself while a declaration is open, for one
   * profile. */
  memory: RefObject<DeclarationsMemory>;
  withheld: ReactNode;
  language: OutputLanguage;
  locale: string;
  shown: boolean;
  page: RefObject<HTMLElement | null>;
  /** The profile's reads and write door for the open declaration's profile
   * elements; none are offered without it. */
  profileCompanions?: ProfileCompanionKit;
  /** The profile's AEAT drafts, for the open declaration's comparison; none
   * is offered without it. */
  borrador?: BorradorPort;
  pane: {
    title: string;
    controls: PaneControl[];
    onToggleMaximize(): void;
  };
}) {
  const ownedMemory = memory.current;
  if (workUnitId === null || reader === null)
    return (
      <DeclarationsPage
        port={port}
        reader={reader}
        withheld={withheld}
        language={language}
        shown={shown}
        page={page}
        pane={pane}
        memory={memory}
        onOpen={onOpen}
        onCensus={onCensus}
        onAeatSync={onAeatSync}
        onProfileStep={onProfileStep}
      />
    );
  return (
    <>
      <PaneHeader
        title={pane.title}
        controls={pane.controls}
        onToggleMaximize={pane.onToggleMaximize}
      />
      <section
        ref={page}
        tabIndex={-1}
        aria-label={pane.title}
        className="declarations-workspace flex min-h-0 flex-1 flex-col overflow-hidden bg-background focus-visible:-outline-offset-2"
      >
        <WorkspaceScreen
          key={workUnitId}
          port={port}
          workUnitId={workUnitId}
          view={view}
          onViewChange={onViewChange}
          holds={modeloWritesFor(ownedMemory)}
          kept={ownedMemory}
          language={language}
          locale={locale}
          onBack={onBack}
          onOpenWork={onOpenWork}
          onOpenMovement={onOpenMovement}
          onOpenInvoice={onOpenInvoice}
          onOpenCounterparty={onOpenCounterparty}
          onOpenSurface={onOpenSurface}
          canOpenSurface={canOpenSurface}
          openLink={openLink}
          onLeaveGuard={guardLeave}
          profileCompanions={profileCompanions}
          borrador={borrador}
          // The list is read again on return only after a write.
          onWritten={() => {
            ownedMemory.stale = true;
          }}
        />
      </section>
    </>
  );
}
