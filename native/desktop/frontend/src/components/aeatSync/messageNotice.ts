import type { AeatMessage, MessageNotice } from "../../shell/aeatSyncResults";
import type { Translate } from "../../shell/strings";

/** A day as the AEAT's own list writes it, in every language. */
const listedDay = (iso: string) => iso.split("-").reverse().join("-");

/**
 * The words of the notice a message is opened under: its paragraphs in order,
 * and the tick's own words. They are the ones kept with the acceptance, so
 * their text and order are the backend's.
 */
export function noticeWords(
  t: Translate,
  notice: MessageNotice,
  message: Pick<AeatMessage, "tipo" | "notified_on" | "read_at_aeat">,
): { paragraphs: string[]; acceptance: string } {
  if (notice === "access")
    return {
      paragraphs: [
        t("desktop.aeat_sync.messages.notice.act"),
        t("desktop.aeat_sync.messages.notice.effect"),
        t("desktop.aeat_sync.messages.notice.periods"),
      ],
      acceptance: t("desktop.aeat_sync.messages.notice.acceptance"),
    };
  const notStated = t("desktop.aeat_sync.messages.not_stated");
  return {
    paragraphs: [
      t("desktop.aeat_sync.messages.notice.listed.kind", {
        kind: message.tipo.trim() || notStated,
      }),
      t("desktop.aeat_sync.messages.notice.listed.notified", {
        date:
          message.notified_on === null
            ? notStated
            : listedDay(message.notified_on),
      }),
      t(
        message.read_at_aeat === null
          ? "desktop.aeat_sync.messages.state.unstated"
          : "desktop.aeat_sync.messages.state.not_read",
      ),
      t("desktop.aeat_sync.messages.notice.listed.effect"),
    ],
    acceptance: t("desktop.aeat_sync.messages.notice.listed.acceptance"),
  };
}
