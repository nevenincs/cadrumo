import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { Icon } from "@/components/ui/icon";
import { formatClock, formatDay } from "../../shared/dateFormats";
import type {
  AeatMessage,
  AeatMessages,
  MessageNotice,
} from "../../shell/aeatSyncResults";
import { useStrings, type Translate } from "../../shell/strings";
import { MessageDocument, stated } from "./MessageDocument";
import { MessageOpening } from "./MessageOpening";
import {
  FIELD_LABELS,
  type MessageDoors,
  type MessageField,
} from "./messageDoors";

const STATES = {
  read: "desktop.aeat_sync.messages.state.read",
  opened: "desktop.aeat_sync.messages.state.opened",
  notified: "desktop.aeat_sync.messages.state.notified",
  maybe_opened: "desktop.aeat_sync.messages.state.maybe_opened",
  waiting: "desktop.aeat_sync.messages.state.waiting",
  waiting_undated: "desktop.aeat_sync.messages.state.waiting_undated",
  unstated: "desktop.aeat_sync.messages.state.unstated",
  not_read: "desktop.aeat_sync.messages.state.not_read",
} as const;
/** What an earlier opening from here came to. */
const OPENINGS = {
  opened: "desktop.aeat_sync.messages.opening.opened",
  page_not_recognised: "desktop.aeat_sync.messages.opening.page_not_recognised",
  unknown: "desktop.aeat_sync.messages.opening.unknown",
} as const;

const line = (t: Translate, field: MessageField, value: string) =>
  t("desktop.aeat_sync.messages.line", {
    label: t(FIELD_LABELS[field]),
    value,
  });

/** Whether the message was read: as AEAT states it, or because the person
 * opened it from here since. Null where AEAT does not say. */
const isRead = (message: AeatMessage) =>
  message.opening?.outcome === "opened" ? true : message.read_at_aeat;

/** Where a message stands, in one sentence, from what is served of it. */
function standing(t: Translate, language: string, message: AeatMessage) {
  const say = (state: keyof typeof STATES, date?: string) =>
    t(
      STATES[state],
      date === undefined ? {} : { date: formatDay(language, date) },
    );
  const { opening } = message;
  if (message.read_at_aeat === true) return say("read");
  if (opening?.outcome === "opened") return say("opened");
  // It may be opened again only once a newer reading shows it still unread.
  if (opening?.outcome === "unknown" && message.open_notice === null)
    return say("maybe_opened");
  if (message.notified_on !== null && message.read_at_aeat === false)
    return say("notified", message.notified_on);
  if (message.notified_not_before !== null)
    return say("waiting", message.notified_not_before);
  if (message.open_notice === "access") return say("waiting_undated");
  return say(message.read_at_aeat === null ? "unstated" : "not_read");
}

/** That the person opened the message from here, or tried to, and when; on
 * asking, the notice they accepted, in the words they accepted. */
function Opened({
  opening,
  language,
}: {
  opening: NonNullable<AeatMessage["opening"]>;
  language: string;
}) {
  const t = useStrings();
  const [shown, setShown] = useState(false);
  const panel = useId();
  const when = formatClock(language, opening.accepted_at, { withDay: true });
  return (
    <div className="aeat-message-accepted flex flex-col items-start gap-1">
      <p className="text-sm text-muted-foreground">
        {t(OPENINGS[opening.outcome], { when })}
      </p>
      <Button
        size="xs"
        variant="link"
        className="px-0"
        aria-expanded={shown}
        aria-controls={shown ? panel : undefined}
        onClick={() => setShown((was) => !was)}
      >
        {t(
          shown
            ? "desktop.aeat_sync.messages.accepted.hide"
            : "desktop.aeat_sync.messages.accepted.show",
        )}
      </Button>
      {shown && (
        <div id={panel} className="flex flex-col gap-1 rounded-md border p-3">
          <p
            lang={opening.language}
            className="aeat-message-notice text-sm whitespace-pre-line text-foreground"
          >
            {opening.notice_text}
          </p>
          <p className="text-sm text-muted-foreground">
            {t("desktop.aeat_sync.messages.accepted.version", {
              version: opening.notice_version,
              when,
            })}
          </p>
        </div>
      )}
    </div>
  );
}

function Row({
  message,
  language,
  doors,
  onChanged,
  onOpen,
}: {
  message: AeatMessage;
  language: string;
  doors: MessageDoors;
  onChanged(): void;
  onOpen(message: AeatMessage, notice: MessageNotice): void;
}) {
  const t = useStrings();
  const [shown, setShown] = useState(false);
  const panel = useId();
  const read = isRead(message);
  const { open_notice: notice } = message;
  // The PDF is held, or AEAT gives it out to anyone who asks again.
  const document = message.pdf_state !== "not_read_at_aeat";
  return (
    <li
      data-pdf={message.pdf_state}
      data-read={read ?? undefined}
      className="aeat-message flex flex-col gap-1 border-t py-2 first:border-t-0"
    >
      <div className="flex items-start gap-2">
        <Icon
          name={read === null ? "unknown" : read ? "eye" : "mail"}
          size="sm"
          className="mt-0.5 shrink-0 text-muted-foreground"
        />
        <span className="min-w-0 flex-1">
          <span
            className={cn(
              "block text-base [overflow-wrap:anywhere] text-foreground",
              read === false && "font-semibold",
            )}
          >
            {message.subject.trim() === ""
              ? line(t, "subject", stated(t, message.subject))
              : message.subject}
          </span>
          <span className="block text-sm text-muted-foreground">
            {[
              line(t, "kind", stated(t, message.tipo)),
              line(t, "issued", formatDay(language, message.issued_on)),
              // For one not read, where it stands says it already.
              ...(message.read_at_aeat === false
                ? []
                : [
                    line(
                      t,
                      "notified",
                      stated(
                        t,
                        message.notified_on &&
                          formatDay(language, message.notified_on),
                      ),
                    ),
                  ]),
            ].join(" · ")}
          </span>
          <span className="aeat-message-state block text-sm text-foreground">
            {standing(t, language, message)}
          </span>
          {message.opening && (
            <Opened opening={message.opening} language={language} />
          )}
        </span>
        <span className="flex shrink-0 flex-wrap justify-end gap-1">
          {notice !== null && (
            <Button
              size="xs"
              variant="outline"
              className="aeat-message-open"
              onClick={() => onOpen(message, notice)}
            >
              {t("desktop.aeat_sync.messages.open.action")}
            </Button>
          )}
          <Button
            size="xs"
            variant="ghost"
            className="aeat-message-view"
            aria-expanded={shown}
            aria-controls={shown ? panel : undefined}
            onClick={() => setShown((was) => !was)}
          >
            {document && <Icon name="page" size="xs" />}
            {document
              ? t(
                  shown
                    ? "desktop.aeat_sync.results.notifications.document.close"
                    : "desktop.aeat_sync.results.notifications.document.open",
                )
              : t(
                  shown
                    ? "desktop.aeat_sync.messages.details.hide"
                    : "desktop.aeat_sync.messages.details.show",
                )}
          </Button>
        </span>
      </div>
      {shown && (
        <div id={panel} className="pl-6">
          <MessageDocument
            message={message}
            language={language}
            doors={doors}
            onChanged={onChanged}
          />
        </div>
      )}
    </li>
  );
}

const GROUPS = [
  { id: "unread", read: false },
  { id: "unstated", read: null },
  { id: "read", read: true },
] as const;
const GROUP_KEYS = {
  unread: "desktop.aeat_sync.results.notifications.group.unread",
  unstated: "desktop.aeat_sync.messages.group_unstated",
  read: "desktop.aeat_sync.results.notifications.group.read",
} as const;

/**
 * The messages AEAT lists for the person, the ones not read first, each in
 * the AEAT's own words with where it stands. A stored PDF opens here; one
 * that waits to be opened is opened at AEAT only through its legal notice,
 * one message at a time.
 */
export function MessageResults({
  served,
  language,
  doors,
  onChanged,
}: {
  served: AeatMessages;
  language: string;
  doors: MessageDoors;
  /** Asks for the list again. */
  onChanged(): void;
}) {
  const t = useStrings();
  // The message being opened, as it was listed when the person chose it, and
  // the notice's version then: the list is read again under the panel.
  const [opening, setOpening] = useState<{
    message: AeatMessage;
    notice: MessageNotice;
    version: string;
  } | null>(null);
  const { messages, listed_at_aeat: listed } = served;
  if (served.captured_at === null)
    return (
      <p className="text-sm text-muted-foreground">
        {t("desktop.aeat_sync.messages.never_read")}
      </p>
    );
  const missing = listed === null ? 0 : listed - messages.length;
  return (
    <div className="aeat-messages flex flex-col gap-3">
      {missing > 0 ? (
        <p className="aeat-messages-missing text-sm text-foreground">
          {t(
            missing === 1
              ? "desktop.aeat_sync.messages.missing.one"
              : "desktop.aeat_sync.messages.missing.other",
            { listed: listed ?? 0, count: missing },
          )}
        </p>
      ) : (
        messages.length === 0 && (
          <p className="text-sm text-muted-foreground">
            {t("desktop.aeat_sync.messages.empty")}
          </p>
        )
      )}
      {GROUPS.map(({ id, read }) => {
        const list = messages.filter((message) => isRead(message) === read);
        if (list.length === 0) return null;
        const title = t(GROUP_KEYS[id], { count: list.length });
        return (
          <section key={id} data-group={id} aria-label={title}>
            <h4 className="text-base font-medium text-foreground">{title}</h4>
            <ul>
              {list.map((message) => (
                <Row
                  key={message.certificado_id}
                  message={message}
                  language={language}
                  doors={doors}
                  onChanged={onChanged}
                  onOpen={(chosen, notice) =>
                    setOpening({
                      message: chosen,
                      notice,
                      version: served.access_notice_version,
                    })
                  }
                />
              ))}
            </ul>
          </section>
        );
      })}
      {opening && (
        <MessageOpening
          key={opening.message.certificado_id}
          message={opening.message}
          notice={opening.notice}
          noticeVersion={opening.version}
          language={language}
          doors={doors}
          onChanged={onChanged}
          onClose={() => setOpening(null)}
        />
      )}
    </div>
  );
}
