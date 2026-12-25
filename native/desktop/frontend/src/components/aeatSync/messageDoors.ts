import type { AeatSyncPreparePort } from "../../shell/aeatSyncPrepare";
import type { AeatSyncResultsPort } from "../../shell/aeatSyncResults";
import type { LedgerPort } from "../../shell/ledger";

/** What the message list reaches: the host's ports for the profile it reads,
 * and the pages it hands the person on to. */
export type MessageDoors = {
  port: AeatSyncResultsPort;
  profile: string;
  /** Whose stored documents are read. */
  reader: string;
  /** Reads the pages of a stored PDF; without it none is shown. */
  ledger?: LedgerPort;
  /** What signs in to AEAT before a message is opened there. */
  prepare?: AeatSyncPreparePort;
  /** An update is going on: nothing else is asked of AEAT beside it. */
  blocked: boolean;
  /** Opens the AEAT access editor in the profile. */
  onOpenAccess(): void;
  /** Opens an address the host served in the person's own browser. */
  onOpenExternal(url: string): void;
  /** Offers to download the messages from AEAT again. */
  onDownload(): void;
};

/** The name of each of the AEAT's own fields. */
export const FIELD_LABELS = {
  subject: "desktop.aeat_sync.messages.field.subject",
  kind: "desktop.aeat_sync.messages.field.kind",
  issued: "desktop.aeat_sync.messages.field.issued",
  notified: "desktop.aeat_sync.messages.field.notified",
  delivery: "desktop.aeat_sync.messages.field.delivery",
  read: "desktop.aeat_sync.messages.field.read",
  number: "desktop.aeat_sync.messages.field.number",
} as const;
export type MessageField = keyof typeof FIELD_LABELS;
