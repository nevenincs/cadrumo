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
  NotificationRow,
} from "../shell/aeatSyncResults";
import type { NotificationDocumentViewPublicResultV1 } from "../shell/notificationDocumentContract";
import type {
  AeatSyncOutcome,
  FiledRowAction,
  FiledRowActionSettled,
  FiledRowActionState,
  FiledRowActionView,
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

const notifications: NotificationRow[] = [
  {
    subject: "Requerimiento de información sobre el modelo 303",
    received_on: dayAgo(2),
    read: false,
    read_on: null,
    document: null,
  },
  {
    subject: "Aviso de vencimiento de plazo",
    received_on: dayAgo(6),
    read: false,
    read_on: null,
    document: null,
  },
  {
    subject: "Propuesta de liquidación provisional del IRPF",
    received_on: dayAgo(9),
    read: false,
    read_on: null,
    document: null,
  },
  {
    subject: "Comunicación sobre el modelo 130",
    received_on: dayAgo(25),
    read: true,
    read_on: dayAgo(24),
    document: "DEMO0130",
  },
  {
    subject: "Notificación de la resolución del recurso de reposición",
    received_on: dayAgo(41),
    read: true,
    read_on: dayAgo(40),
    document: "DEMO0303",
  },
  {
    subject: "Acuse de recibo de la declaración anual",
    received_on: dayAgo(80),
    read: true,
    read_on: dayAgo(79),
    document: "DEMO0100",
  },
  {
    subject: "Comunicación de inicio de procedimiento de comprobación limitada",
    received_on: dayAgo(130),
    read: true,
    read_on: dayAgo(128),
    document: "DEMO0111",
  },
  {
    subject: "Acuerdo de devolución del modelo 303",
    received_on: dayAgo(170),
    read: true,
    read_on: dayAgo(169),
    document: "DEMO0390",
  },
];

/** The demo documents the profile holds, as the product projects them: one
 * read in full, and one, once brought, whose figures it would not vouch for. */
function storedDocument(
  document: string,
): NotificationDocumentViewPublicResultV1 {
  const base = {
    bucket_id: "demo",
    certificado_id: document,
    attachment_id: "0".repeat(64),
    document_sha256: "0".repeat(64),
    byte_size: 48213,
    source_url: "https://sede.agenciatributaria.gob.es/",
    fetched_at: ago(1),
    mode: "read" as const,
  };
  return document === "DEMO0130"
    ? {
        ...base,
        sancion_parsed: true,
        parse_refusal: null,
        sancion: {
          certificado_id: document,
          clave_liquidacion: "A2860024506000123",
          referencia: "2024GRC71000012K",
          nif: "00000000T",
          objeto_tributario: "sancion",
          base_sancion: "1200.00",
          porcentaje_minimo: "50.00",
          sancion_resultante: "600.00",
          reduccion_conformidad: "180.00",
          reduccion_pronto_pago: "105.00",
          diferencia: null,
          importe_a_ingresar: "315.00",
          document_sha256: "0".repeat(64),
        },
      }
    : {
        ...base,
        sancion_parsed: false,
        sancion: null,
        parse_refusal: "figures_missing",
      };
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
        notifications: [],
      };
    }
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
        notifications,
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
        notifications: notifications.filter((row) => row.read),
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
        notifications: [],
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
        notifications: [],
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
        notifications,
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
  let reads = 0;
  let retries = 0;
  // The demo documents the profile holds; the older one is brought on asking.
  const held = new Set(["DEMO0130"]);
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
      reads += 1;
      if (
        (mode === "refresh_failed" || mode === "retry_unknown") &&
        reads === 2
      )
        return Promise.reject({ code: "unavailable" });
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
    openDocument(_profile, document) {
      say(`aeatSyncResults.openDocument ${document}`);
      const served: NotificationDocumentViewPublicResultV1 | null = held.has(
        document,
      )
        ? storedDocument(document)
        : null;
      return new Promise((resolve) => setTimeout(() => resolve(served), 300));
    },
    captureDocument(_profile, document) {
      say(`aeatSyncResults.captureDocument ${document}`);
      held.add(document);
      const settled: FiledRowActionSettled = {
        outcome: "brought",
        reason: null,
      };
      return new Promise((resolve) => setTimeout(() => resolve(settled), 600));
    },
    retry(_profile, area, part, acknowledgedUnknown) {
      retries += 1;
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
