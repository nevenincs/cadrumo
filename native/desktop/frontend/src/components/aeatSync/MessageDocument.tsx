import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { formatDay } from "../../shared/dateFormats";
import {
  rowActionFailure,
  type AeatMessage,
} from "../../shell/aeatSyncResults";
import type { FiledRowActionSettled } from "../../shell/aeatSyncContract";
import { useStrings, type Translate } from "../../shell/strings";
import { DocumentViewer } from "../ledger/documents/DocumentViewer";
import {
  FIELD_LABELS,
  type MessageDoors,
  type MessageField,
} from "./messageDoors";

/** One of the AEAT's own texts as it stands, or that the AEAT leaves it
 * empty. */
export function stated(t: Translate, text: string | null): string {
  return text === null || text.trim() === ""
    ? t("desktop.aeat_sync.messages.not_stated")
    : text;
}

/** The stored PDF of a message, read from the profile alone. Its frame is
 * the caller's to size. */
export function MessagePdf({
  doors,
  attachment,
  subject,
}: {
  doors: MessageDoors;
  attachment: string;
  subject: string;
}) {
  const t = useStrings();
  return doors.ledger ? (
    <DocumentViewer
      key={attachment}
      port={doors.ledger}
      reader={doors.reader}
      reference={{ kind: "attachment", id: attachment }}
      fileName={stated(t, subject)}
    />
  ) : (
    <p className="text-sm text-foreground">
      {t("desktop.aeat_sync.results.notifications.document.unavailable")}
    </p>
  );
}

/** What one capture came to, in a sentence; nothing once it was brought. */
function captured(t: Translate, settled: FiledRowActionSettled): string | null {
  switch (settled.outcome) {
    case "brought":
      return null;
    case "unknown":
      return t(
        "desktop.aeat_sync.results.notifications.document.capture_unknown",
      );
    default:
      return settled.reason
        ? `${t("desktop.aeat_sync.results.notifications.document.capture_failed")} ${t(`desktop.aeat_sync.results.reason.${settled.reason}`)}`
        : t("desktop.aeat_sync.results.notifications.document.capture_failed");
  }
}

/** The AEAT's own fields of a message, in its own words. */
function MessageFields({
  message,
  language,
}: {
  message: AeatMessage;
  language: string;
}) {
  const t = useStrings();
  const day = (iso: string | null) =>
    iso === null ? null : formatDay(language, iso);
  const rows: [MessageField, string | null][] = [
    ["subject", message.subject],
    ["kind", message.tipo],
    ["issued", day(message.issued_on)],
    ["notified", day(message.notified_on)],
    ["delivery", message.delivery],
    [
      "read",
      message.read_at_aeat === null
        ? null
        : t(
            message.read_at_aeat
              ? "desktop.aeat_sync.messages.yes"
              : "desktop.aeat_sync.messages.no",
          ),
    ],
    ["number", message.certificado_id],
  ];
  return (
    <dl className="aeat-message-fields grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
      {rows.map(([field, value]) => (
        <div key={field} className="contents">
          <dt className="text-muted-foreground">{t(FIELD_LABELS[field])}</dt>
          <dd className="min-w-0 [overflow-wrap:anywhere] text-foreground">
            {stated(t, value)}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * One message opened in the list: the AEAT's fields, and its PDF where the
 * profile holds it, or the door that brings it from AEAT where AEAT shows the
 * message as read. Nothing here reaches AEAT without the person's word.
 */
export function MessageDocument({
  message,
  language,
  doors,
  onChanged,
}: {
  message: AeatMessage;
  language: string;
  doors: MessageDoors;
  /** Told once a capture settled, so the list is read again. */
  onChanged(): void;
}) {
  const t = useStrings();
  const [capturing, setCapturing] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const capture = async () => {
    setCapturing(true);
    setNote(null);
    try {
      setNote(
        captured(
          t,
          await doors.port.captureMessage(
            doors.profile,
            message.certificado_id,
          ),
        ),
      );
    } catch (error) {
      const failure = rowActionFailure(error);
      setNote(
        t(
          failure === "busy"
            ? "desktop.aeat_sync.results.notifications.document.busy"
            : failure === "unknown"
              ? "desktop.aeat_sync.results.notifications.document.capture_unknown"
              : "desktop.aeat_sync.results.notifications.document.capture_failed",
        ),
      );
    } finally {
      setCapturing(false);
      onChanged();
    }
  };
  const attachment = message.document_attachment_id;
  return (
    <div
      role="region"
      aria-label={t("desktop.aeat_sync.results.notifications.document.title")}
      className="aeat-message-document mt-2 flex flex-col gap-3 rounded-md border p-3"
    >
      <MessageFields message={message} language={language} />
      {message.pdf_state === "held" && attachment !== null && (
        <div className="flex h-(--aeat-message-pdf-h) flex-col">
          <MessagePdf
            doors={doors}
            attachment={attachment}
            subject={message.subject}
          />
        </div>
      )}
      {message.pdf_state === "not_downloaded" && (
        <div className="flex flex-col items-start gap-2">
          <p className="text-sm text-foreground">
            {t("desktop.aeat_sync.results.notifications.document.not_captured")}
          </p>
          <Button
            size="xs"
            variant="outline"
            className="aeat-message-capture"
            disabled={doors.blocked}
            pending={capturing}
            onClick={() => void capture()}
          >
            {!capturing && <Icon name="download" size="xs" />}
            {t(
              capturing
                ? "desktop.aeat_sync.results.notifications.document.capturing"
                : "desktop.aeat_sync.results.notifications.document.capture",
            )}
          </Button>
          {/* One line kept whether there is something to say or not. */}
          <p
            role="status"
            className="min-h-[1lh] text-sm text-muted-foreground"
          >
            {doors.blocked
              ? t("desktop.aeat_sync.results.notifications.document.busy")
              : note}
          </p>
        </div>
      )}
    </div>
  );
}
