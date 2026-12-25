import { DEMO_FILED_YEARS } from "./aeatSyncFixture";
import {
  borradorGuideFixture,
  type BorradorGuideMode,
} from "./borradorGuideFixture";
import {
  SERVED_BORRADOR_IMPORT_YEARS,
  SERVED_RENTA_PAGE,
} from "./servedBorradorGuide";
import type {
  AeatSyncResult,
  AeatSyncResults,
  AeatSyncResultsPort,
  FiledRow,
  AeatMessage,
  AeatMessageAcceptance,
  AeatMessages,
  MessageNotice,
} from "../shell/aeatSyncResults";
import { AEAT_MESSAGE_PDF } from "./fixtures/documentPage";
import { translator } from "../shell/strings";
import { noticeWords } from "../components/aeatSync/messageNotice";
import type {
  AeatSyncOutcome,
  FiledRowAction,
  FiledRowActionSettled,
  FiledRowActionState,
  FiledRowActionView,
  MessageOpened,
} from "../shell/aeatSyncContract";

/** What the scenario's AEAT results are served. */
export type AeatSyncResultsMode =
  /** Every kind of result: news, changes, failures, an unread notification. */
  | "mixed"
  /** Everything read and nothing new anywhere. */
  | "quiet"
  /** Nothing was found at AEAT. */
  | "empty"
  /** The reads failed, each for a different reason. */
  | "failed"
  /** The last read of some data ended without a known answer. */
  | "unknown"
  | "failed_empty"
  | "unknown_empty"
  | "refresh_failed"
  | "retry_unknown"
  | "retry_pending"
  /** AEAT's message list was never read. */
  | "messages_never_read"
  /** AEAT lists more messages than could be read. */
  | "messages_missing"
  /** Opening a message is under way and is not answered. */
  | "message_open_pending"
  /** The results cannot be read. */
  | "unavailable";

const DAY = 24 * 60 * 60 * 1000;
const ago = (days: number) => new Date(Date.now() - days * DAY).toISOString();
const dayAgo = (days: number) => ago(days).slice(0, 10);

function summary(
  area: AeatSyncResult["area"],
  patch: Partial<AeatSyncResult>,
): AeatSyncResult {
  return {
    area,
    outcome: "brought",
    at: ago(0),
    new_count: 0,
    changed_count: 0,
    failed: [],
    not_available: [],
    review_pending: false,
    register_count: area === "expedientes" ? 14 : null,
    ...patch,
  };
}

const idle = (action: FiledRowAction): FiledRowActionView => ({
  action,
  state: "idle",
  reason: null,
});

/** What each demo read of a row comes to: read again brings, earlier
 * sources find nothing, a receipt is refused once and then brought, and the
 * receipt of the declaration that differs ends unknown. */
function demoOutcome(
  row: string,
  action: FiledRowAction,
  attempt: number,
): FiledRowActionSettled {
  if (action === "recapture") return { outcome: "brought", reason: null };
  if (action === "sources") return { outcome: "nothing_found", reason: null };
  if (row === "row-2" && attempt === 1)
    return { outcome: "unknown", reason: null };
  if (attempt === 1) return { outcome: "failed", reason: "refused" };
  return { outcome: "brought", reason: null };
}

const filed: FiledRow[] = [
  {
    form: "303",
    year: DEMO_FILED_YEARS[0]!,
    period: "3T",
    match: "matched",
    record: { status: "marked_filed", on: ago(40) },
    aeat: { seen_on: ago(0) },
    receipt: "confirmed",
    key: "row-0",
    actions: [idle("recapture"), idle("sources")],
    differences: [],
  },
  {
    form: "303",
    year: DEMO_FILED_YEARS[0]!,
    period: "2T",
    match: "matched",
    record: { status: "marked_filed", on: ago(130) },
    aeat: { seen_on: ago(0) },
    receipt: "not_confirmed",
    key: "row-1",
    actions: [idle("recapture"), idle("sources"), idle("receipt")],
    differences: [],
  },
  {
    form: "130",
    year: DEMO_FILED_YEARS[0]!,
    period: "3T",
    match: "differing",
    record: { status: "marked_filed", on: ago(38) },
    aeat: { seen_on: ago(0) },
    receipt: "not_confirmed",
    key: "row-2",
    actions: [idle("recapture"), idle("sources"), idle("receipt")],
    differences: ["status"],
  },
  {
    form: "390",
    year: DEMO_FILED_YEARS[1]!,
    period: null,
    match: "aeat_only",
    record: null,
    aeat: { seen_on: ago(0) },
    receipt: "not_confirmed",
    key: "row-3",
    actions: [idle("recapture"), idle("receipt")],
    differences: [],
  },
  {
    form: "111",
    year: DEMO_FILED_YEARS[1]!,
    period: "4T",
    match: "aeat_only",
    record: null,
    aeat: { seen_on: ago(0) },
    receipt: "not_confirmed",
    key: "row-4",
    actions: [idle("recapture"), idle("receipt")],
    differences: [],
  },
  {
    form: "115",
    year: DEMO_FILED_YEARS[0]!,
    period: "3T",
    match: "local_only",
    record: { status: "marked_filed", on: ago(35) },
    aeat: null,
    receipt: "not_confirmed",
    key: "row-5",
    actions: [idle("recapture")],
    differences: [],
  },
  {
    form: "130",
    year: DEMO_FILED_YEARS[0]!,
    period: "4T",
    match: "aeat_only",
    record: { status: "draft", on: ago(5) },
    aeat: { seen_on: ago(0) },
    receipt: "not_confirmed",
    key: "row-6",
    actions: [idle("recapture"), idle("sources"), idle("receipt")],
    differences: [],
  },
  // The return the declarations fixture shows filed at AEAT and not linked
  // to a record here, so Past filings sets the same return against it.
  {
    form: "130",
    year: DEMO_FILED_YEARS[0]!,
    period: "2T",
    match: "aeat_only",
    record: null,
    aeat: { seen_on: ago(0) },
    receipt: "not_confirmed",
    key: "row-7",
    actions: [idle("recapture")],
    differences: [],
  },
];

const SEDE = "https://sede.agenciatributaria.gob.es/";
const HELD_PDF = {
  pdf_state: "held",
  document_attachment_id: AEAT_MESSAGE_PDF,
  document_byte_size: 48213,
} as const;
const TO_BRING = { pdf_state: "not_downloaded" } as const;

/** One made-up message; what is not named is as for one AEAT shows read. */
function message(
  reference: string,
  subject: string,
  issued: number,
  patch: Partial<AeatMessage> = {},
): AeatMessage {
  return {
    certificado_id: reference,
    tipo: "Notificación",
    subject,
    issued_on: dayAgo(issued),
    notified_on: dayAgo(issued - 1),
    delivery: "Comparecencia en sede",
    read_at_aeat: true,
    notified_not_before: null,
    days_left_at_least: null,
    pdf_state: "not_read_at_aeat",
    document_attachment_id: null,
    document_byte_size: null,
    source_url: SEDE,
    open_notice: null,
    opening: null,
    ...patch,
  };
}

/** One that waits to be opened, for so many days more. */
const waits = (left: number): Partial<AeatMessage> => ({
  notified_on: null,
  delivery: null,
  read_at_aeat: false,
  notified_not_before: dayAgo(-left),
  days_left_at_least: left,
  open_notice: "access",
});

/** An acceptance as it is stored: the notice in the words of its language. */
function acceptance(
  notice: MessageNotice,
  of: Pick<AeatMessage, "tipo" | "notified_on" | "read_at_aeat">,
  language: "es" | "ca" | "en" | "hu",
  outcome: NonNullable<AeatMessage["opening"]>["outcome"],
  at: string,
): NonNullable<AeatMessage["opening"]> {
  const words = noticeWords(translator(language), notice, of);
  return {
    accepted_at: at,
    notice_version: "1",
    language,
    notice_text: [...words.paragraphs, words.acceptance].join("\n"),
    outcome,
  };
}
const WAITED = {
  tipo: "Notificación",
  notified_on: null,
  read_at_aeat: false,
} as const;

/** Made-up messages in every standing. What opening one comes to is told by
 * its reference: see `openingOf`. */
const messages: AeatMessage[] = [
  message(
    "DEMOOPEN",
    "Requerimiento de información sobre el modelo 303",
    2,
    waits(8),
  ),
  message("DEMOPAGE", "*Aviso de vencimiento de plazo", 6, waits(4)),
  message(
    "DEMOLOST",
    "Propuesta de liquidación provisional del IRPF",
    9,
    waits(1),
  ),
  message("DEMOTRIED", "Trámite de audiencia del modelo 390", 11, {
    ...waits(0),
    open_notice: null,
    opening: acceptance("access", WAITED, "es", "unknown", ago(1)),
  }),
  message("DEMOINFO", "Campaña informativa del cuarto trimestre", 14, {
    tipo: "Comunicación",
    notified_on: null,
    delivery: null,
    read_at_aeat: false,
    open_notice: "listed",
  }),
  message("DEMOLATE", "Diligencia de embargo de devolución", 20, {
    notified_on: dayAgo(9),
    delivery: "Transcurso del plazo",
    read_at_aeat: false,
    open_notice: "listed",
  }),
  message("DEMOBARE", "", 22, {
    tipo: "",
    notified_on: null,
    delivery: "",
    read_at_aeat: null,
    open_notice: "listed",
  }),
  message("DEMO0130", "Comunicación sobre el modelo 130", 25, {
    tipo: "Comunicación",
    ...HELD_PDF,
  }),
  message(
    "DEMO0303",
    "Notificación de la resolución del recurso de reposición",
    41,
    {
      ...HELD_PDF,
      opening: acceptance("access", WAITED, "es", "opened", ago(40)),
    },
  ),
  message("DEMO0100", "Acuse de recibo de la declaración anual", 80, TO_BRING),
  message(
    "DEMO0111",
    "Comunicación de inicio de procedimiento de comprobación limitada",
    130,
    TO_BRING,
  ),
  message("DEMO0390", "Acuerdo de devolución del modelo 303", 170, TO_BRING),
];

const listed = (
  rows: readonly AeatMessage[],
  patch: Partial<AeatMessages> = {},
): AeatMessages => ({
  captured_at: ago(0),
  listed_at_aeat: rows.length,
  access_notice_version: "1",
  messages: rows,
  ...patch,
});

/** What opening a made-up message comes to. */
function openingOf(reference: string): MessageOpened | null {
  switch (reference) {
    case "DEMOOPEN":
    case "DEMOLATE":
    case "DEMOINFO":
      return { outcome: "opened", reason: null, document: AEAT_MESSAGE_PDF };
    case "DEMOPAGE":
      return { outcome: "page_not_recognised", reason: null, document: null };
    default:
      return null;
  }
}

function served(mode: AeatSyncResultsMode): AeatSyncResults {
  const years = {
    borrador_years: [...SERVED_BORRADOR_IMPORT_YEARS],
    borrador_page: SERVED_RENTA_PAGE,
  };
  switch (mode) {
    case "failed_empty":
    case "unknown_empty": {
      const outcome = mode === "failed_empty" ? "failed" : "unknown";
      const previous = served(outcome);
      return {
        ...previous,
        areas: previous.areas.map((area) =>
          area.area === "filed" || area.area === "notifications"
            ? { ...area, outcome, new_count: 0, changed_count: 0 }
            : area,
        ),
        filed: [],
        messages: listed([]),
      };
    }
    case "messages_never_read":
      return {
        ...served("mixed"),
        messages: listed([], { captured_at: null, listed_at_aeat: null }),
      };
    case "messages_missing":
      return {
        ...served("mixed"),
        messages: listed(messages, { listed_at_aeat: messages.length + 2 }),
      };
    case "message_open_pending":
    case "mixed":
      return {
        areas: [
          summary("census", { changed_count: 3, review_pending: true }),
          summary("filed", {
            new_count: 2,
            changed_count: 1,
            failed: [
              {
                part: 2,
                year: DEMO_FILED_YEARS[2]!,
                kind: null,
                reason: "unavailable",
              },
            ],
          }),
          summary("notifications", { new_count: 2 }),
          summary("expedientes", {}),
          summary("iva", {
            outcome: "nothing_found",
            not_available: [
              { part: 7, year: null, kind: "wallet", reason: "no_period" },
            ],
          }),
          summary("borrador", { outcome: "nothing_found", at: null }),
          summary("identity", {
            new_count: 1,
            not_available: [
              {
                part: 4,
                year: null,
                kind: "nif_iva",
                reason: "sign_in_method",
              },
            ],
          }),
        ],
        filed,
        messages: listed(messages),
        ...years,
      };
    case "quiet":
      return {
        areas: [
          summary("census", {}),
          summary("filed", {}),
          summary("notifications", {}),
          summary("iva", {}),
          summary("borrador", { outcome: "nothing_found", at: null }),
          summary("identity", {}),
        ],
        filed: filed.filter((row) => row.match === "matched"),
        messages: listed(messages.filter((row) => row.read_at_aeat)),
        ...years,
      };
    case "empty":
      return {
        areas: [
          summary("census", { outcome: "nothing_found" }),
          summary("filed", { outcome: "nothing_found" }),
          summary("notifications", { outcome: "nothing_found" }),
          summary("iva", { outcome: "nothing_found" }),
          summary("borrador", { outcome: "nothing_found", at: null }),
          summary("identity", { outcome: "nothing_found" }),
        ],
        filed: [],
        messages: listed([]),
        ...years,
      };
    case "failed":
    case "refresh_failed":
    case "retry_unknown":
    case "retry_pending":
      return {
        areas: [
          summary("census", {
            outcome: "failed",
            failed: [{ part: 0, year: null, kind: null, reason: "no_access" }],
          }),
          summary("filed", {
            outcome: "failed",
            new_count: 1,
            failed: [
              {
                part: 1,
                year: DEMO_FILED_YEARS[0]!,
                kind: null,
                reason: "session_ended",
              },
              {
                part: 2,
                year: DEMO_FILED_YEARS[1]!,
                kind: null,
                reason: "refused",
              },
              {
                part: 3,
                year: DEMO_FILED_YEARS[2]!,
                kind: null,
                reason: "other",
              },
            ],
          }),
          summary("notifications", {
            outcome: "failed",
            failed: [
              { part: 0, year: null, kind: null, reason: "unavailable" },
            ],
          }),
          summary("iva", {
            outcome: "failed",
            failed: [
              {
                part: 0,
                year: DEMO_FILED_YEARS[0]!,
                kind: null,
                reason: "other",
              },
            ],
          }),
          summary("borrador", { outcome: "nothing_found", at: null }),
          summary("identity", {
            outcome: "failed",
            failed: [
              { part: 0, year: null, kind: null, reason: "session_ended" },
            ],
          }),
        ],
        filed: filed.filter((row) => row.match === "matched"),
        messages: listed([]),
        ...years,
      };
    case "unknown":
      return {
        areas: [
          summary("census", { outcome: "unknown", at: ago(1) }),
          summary("filed", { outcome: "unknown", at: ago(1), new_count: 2 }),
          summary("notifications", { outcome: "brought" }),
          summary("iva", { outcome: "brought" }),
          summary("borrador", { outcome: "nothing_found", at: null }),
          summary("identity", { outcome: "brought" }),
        ],
        filed,
        messages: listed(messages),
        ...years,
      };
    case "unavailable":
      throw new Error("unavailable");
  }
}

/** The results' host port over demo data. A retry or an import is recorded
 * and changes nothing, as no read is behind it here. */
export function aeatSyncResultsFixture(
  mode: AeatSyncResultsMode,
  say: (line: string) => void,
  picked: "file" | "cancelled" = "file",
  importResult: BorradorGuideMode = "captured",
  unowned = 0,
  language = "en",
): AeatSyncResultsPort {
  const guide = borradorGuideFixture({
    mode: importResult,
    language,
    say: () => undefined,
    cancelled: picked === "cancelled",
    unowned,
  });
  // The read that follows the first retry fails, however many readers read
  // the results before it.
  let failNextRead = false;
  let retries = 0;
  // What the demo message list learnt since it was served: the PDFs brought
  // on asking, and the messages opened.
  const learnt = new Map<string, Partial<AeatMessage>>();
  // Where each row's demo reads stand, as the host would keep them.
  const standing = new Map<string, FiledRowActionSettled>();
  const attempts = new Map<string, number>();
  // As the host keeps a settled row read: one neither brought, nothing found
  // nor unknown stands failed, with its reason.
  const rowState = (outcome: AeatSyncOutcome): FiledRowActionState =>
    outcome === "brought" ||
    outcome === "nothing_found" ||
    outcome === "unknown"
      ? outcome
      : "failed";
  const overlaid = (results: AeatSyncResults): AeatSyncResults => ({
    ...results,
    messages: {
      ...results.messages,
      messages: results.messages.messages.map((row) => ({
        ...row,
        ...learnt.get(row.certificado_id),
      })),
    },
    filed: results.filed.map((row) => ({
      ...row,
      actions: row.actions.map((view) => {
        const settled = standing.get(`${row.key}:${view.action}`);
        return settled
          ? {
              ...view,
              state: rowState(settled.outcome),
              reason: settled.reason,
            }
          : view;
      }),
    })),
  });
  return {
    results() {
      if (failNextRead) {
        failNextRead = false;
        return Promise.reject({ code: "unavailable" });
      }
      try {
        return Promise.resolve(overlaid(served(mode)));
      } catch {
        return Promise.reject({ code: "unavailable" });
      }
    },
    rowAction(_profile, row, action, acknowledgedUnknown) {
      say(
        `aeatSyncResults.rowAction ${row} ${action} acknowledged=${acknowledgedUnknown}`,
      );
      const at = `${row}:${action}`;
      if (standing.get(at)?.outcome === "unknown" && !acknowledgedUnknown)
        return Promise.reject({ code: "unknown" });
      const attempt = (attempts.get(at) ?? 0) + 1;
      attempts.set(at, attempt);
      const settled = demoOutcome(row, action, attempt);
      standing.set(at, settled);
      return new Promise((resolve) => setTimeout(() => resolve(settled), 600));
    },
    captureMessage(_profile, reference) {
      say(`aeatSyncResults.captureMessage ${reference}`);
      learnt.set(reference, HELD_PDF);
      const settled: FiledRowActionSettled = {
        outcome: "brought",
        reason: null,
      };
      return new Promise((resolve) => setTimeout(() => resolve(settled), 600));
    },
    openMessage(_profile, accepted: AeatMessageAcceptance) {
      const { message: reference, notice, noticeVersion } = accepted;
      const row = messages.find((each) => each.certificado_id === reference)!;
      say(
        `aeatSyncResults.openMessage ${reference} notice=${notice} version=${noticeVersion} language=${accepted.language} accepted=${accepted.accepted}`,
      );
      if (mode === "message_open_pending")
        return new Promise<MessageOpened>(() => undefined);
      const settled = openingOf(reference);
      const kept = acceptance(
        notice,
        row,
        accepted.language as "es" | "ca" | "en" | "hu",
        settled?.outcome === "opened" ||
          settled?.outcome === "page_not_recognised"
          ? settled.outcome
          : "unknown",
        new Date().toISOString(),
      );
      learnt.set(reference, {
        opening: kept,
        open_notice: kept.outcome === "page_not_recognised" ? notice : null,
        ...(kept.outcome === "opened" ? HELD_PDF : {}),
      });
      return new Promise((resolve, reject) =>
        setTimeout(
          // An answer that never came back is a rejection with no known code.
          () => (settled ? resolve(settled) : reject(new Error("lost"))),
          600,
        ),
      );
    },
    retry(_profile, area, part, acknowledgedUnknown) {
      retries += 1;
      if (retries === 1)
        failNextRead = mode === "refresh_failed" || mode === "retry_unknown";
      say(
        `aeatSyncResults.retry ${area} ${part ?? "all"} acknowledged=${acknowledgedUnknown}`,
      );
      if (mode === "retry_pending") return new Promise<void>(() => undefined);
      if (mode === "retry_unknown" && retries === 1)
        return Promise.reject({ code: "unknown" });
      return Promise.resolve();
    },
    pickBorrador: () => guide.pickBorrador(),
    importBorrador(profile, file, year) {
      say(`aeatSyncResults.importBorrador ${year}`);
      return guide.importBorrador(profile, file, year);
    },
  };
}
