import { useId, useMemo, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { formatDay } from "../../shared/dateFormats";
import type {
  AeatSyncResultsPort,
  NotificationRow,
} from "../../shell/aeatSyncResults";
import { SidePaneNotices } from "../panes/SidePaneNotices";
import { useStrings } from "../../shell/strings";
import { NotificationDocument } from "./NotificationDocument";

/** Where a read notification's document is opened: the host's port and the
 * profile it reads, and whether an update is going on. */
type Documents = {
  port: AeatSyncResultsPort;
  profile: string;
  blocked: boolean;
};

function Row({
  row,
  language,
  documents,
}: {
  row: NotificationRow;
  language: string;
  documents: Documents | null;
}) {
  const t = useStrings();
  const [open, setOpen] = useState(false);
  const panel = useId();
  const received = formatDay(language, row.received_on);
  const readOn = row.read_on ? formatDay(language, row.read_on) : null;
  const { openDocument, captureDocument } = documents?.port ?? {};
  // One door for as long as what it reaches stays the same: the document
  // reads itself again whenever its port changes, and a new port on every
  // draw would read it without end.
  const document = row.document;
  const door = useMemo(
    () =>
      document !== null && openDocument && captureDocument
        ? { document, openDocument, captureDocument }
        : null,
    [document, openDocument, captureDocument],
  );
  return (
    <li
      data-read={row.read}
      className="flex flex-col gap-1 border-t py-2 first:border-t-0"
    >
      <div className="flex items-start gap-2">
        <Icon
          name={row.read ? "eye" : "mail"}
          size="sm"
          className="mt-0.5 shrink-0 text-muted-foreground"
        />
        <span className="min-w-0 flex-1">
          <span
            className={
              row.read
                ? "block text-base text-foreground"
                : "block text-base font-semibold text-foreground"
            }
          >
            {row.subject}
          </span>
          <span className="block text-sm text-muted-foreground">
            {received}
            {readOn && (
              <>
                {" · "}
                {t("desktop.aeat_sync.results.notifications.read_on", {
                  date: readOn,
                })}
              </>
            )}
          </span>
        </span>
        {door && documents && (
          <Button
            size="xs"
            variant="ghost"
            className="notification-document-open shrink-0"
            aria-expanded={open}
            aria-controls={open ? panel : undefined}
            onClick={() => setOpen((was) => !was)}
          >
            <Icon name="page" size="xs" />
            {t(
              open
                ? "desktop.aeat_sync.results.notifications.document.close"
                : "desktop.aeat_sync.results.notifications.document.open",
            )}
          </Button>
        )}
      </div>
      {door && documents && open && (
        <div id={panel} className="pl-6">
          <NotificationDocument
            port={door}
            profile={documents.profile}
            document={door.document}
            language={language}
            blocked={documents.blocked}
          />
        </div>
      )}
    </li>
  );
}

/**
 * The notifications AEAT lists, unread first. An unread one is only listed:
 * its document can be opened once it has been read at AEAT, and opening it
 * there can count as receiving it, so the person goes to AEAT to decide. A
 * read one opens its document here.
 */
export function NotificationResults({
  rows,
  language,
  onOpenAeat,
  documents = null,
}: {
  rows: readonly NotificationRow[];
  language: string;
  onOpenAeat(): void;
  documents?: Documents | null;
}) {
  const t = useStrings();
  const unread = rows.filter((row) => !row.read);
  const read = rows.filter((row) => row.read);
  if (rows.length === 0)
    return (
      <p className="text-sm text-muted-foreground">
        {t("desktop.aeat_sync.results.notifications.empty")}
      </p>
    );
  return (
    <div className="flex flex-col gap-3">
      {unread.length > 0 && (
        <SidePaneNotices>
          <Alert tone="warning" icon={<Icon name="alert" />}>
            {t("desktop.aeat_sync.results.notifications.warning")}
            <span>
              <Button size="xs" variant="outline" onClick={onOpenAeat}>
                <Icon name="external" size="xs" />
                {t("desktop.aeat_sync.results.notifications.open")}
              </Button>
            </span>
          </Alert>
        </SidePaneNotices>
      )}
      {[
        { id: "unread", list: unread },
        { id: "read", list: read },
      ].map(({ id, list }) =>
        list.length === 0 ? null : (
          <section
            key={id}
            data-group={id}
            aria-label={t(
              `desktop.aeat_sync.results.notifications.group.${id}`,
              {
                count: list.length,
              },
            )}
          >
            <h4 className="text-base font-medium text-foreground">
              {t(`desktop.aeat_sync.results.notifications.group.${id}`, {
                count: list.length,
              })}
            </h4>
            <ul>
              {list.map((row) => (
                <Row
                  key={`${row.document ?? ""}:${row.received_on}:${row.subject}`}
                  row={row}
                  language={language}
                  documents={documents}
                />
              ))}
            </ul>
          </section>
        ),
      )}
    </div>
  );
}
