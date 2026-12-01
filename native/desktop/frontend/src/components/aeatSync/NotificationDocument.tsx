import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import { formatInstantDay } from "../../shared/dateFormats";
import { formatDecimal, formatPercent } from "../../shared/numbers";
import {
  rowActionFailure,
  type AeatSyncResultsPort,
} from "../../shell/aeatSyncResults";
import type {
  NotificationParseRefusal,
  NotificationDocumentSancionPublicV1 as Reading,
  NotificationDocumentViewPublicResultV1 as Stored,
} from "../../shell/notificationDocumentContract";
import { useStrings, type Translate } from "../../shell/strings";
import type { FiledRowActionSettled } from "../../shell/aeatSyncContract";

type DocumentPort = Required<
  Pick<AeatSyncResultsPort, "openDocument" | "captureDocument">
>;

type Shown =
  | { state: "loading" }
  | { state: "failed"; busy: boolean }
  /** The stored document, or null while the profile does not hold it. */
  | { state: "served"; stored: Stored | null };

/** The served words for each coded reason the reader gave no reading. */
const REFUSALS: Record<NotificationParseRefusal, string> = {
  document_unreadable:
    "desktop.aeat_sync.results.notifications.document.refusal.document_unreadable",
  figures_missing:
    "desktop.aeat_sync.results.notifications.document.refusal.figures_missing",
  figures_malformed:
    "desktop.aeat_sync.results.notifications.document.refusal.figures_malformed",
  figures_ambiguous:
    "desktop.aeat_sync.results.notifications.document.refusal.figures_ambiguous",
  figures_inconsistent:
    "desktop.aeat_sync.results.notifications.document.refusal.figures_inconsistent",
  reduction_rules_unavailable:
    "desktop.aeat_sync.results.notifications.document.refusal.reduction_rules_unavailable",
  not_recorded:
    "desktop.aeat_sync.results.notifications.document.refusal.not_recorded",
};

/** The reading's figures in the order the document prints them, each under
 * its own words; a figure the document does not carry is left out. */
const FIGURES = [
  [
    "base_sancion",
    "desktop.aeat_sync.results.notifications.document.base_sancion",
  ],
  [
    "porcentaje_minimo",
    "desktop.aeat_sync.results.notifications.document.porcentaje_minimo",
  ],
  [
    "sancion_resultante",
    "desktop.aeat_sync.results.notifications.document.sancion_resultante",
  ],
  [
    "reduccion_conformidad",
    "desktop.aeat_sync.results.notifications.document.reduccion_conformidad",
  ],
  [
    "reduccion_pronto_pago",
    "desktop.aeat_sync.results.notifications.document.reduccion_pronto_pago",
  ],
  ["diferencia", "desktop.aeat_sync.results.notifications.document.diferencia"],
  [
    "importe_a_ingresar",
    "desktop.aeat_sync.results.notifications.document.importe_a_ingresar",
  ],
] as const;

const KINDS = {
  sancion: "desktop.aeat_sync.results.notifications.document.kind_sancion",
  liquidacion:
    "desktop.aeat_sync.results.notifications.document.kind_liquidacion",
} as const;

function figure(
  language: string,
  field: (typeof FIGURES)[number][0],
  value: string,
): string {
  // The document prints its percentage in points ("50,00 %"), and each
  // amount at the scale it printed.
  return field === "porcentaje_minimo"
    ? formatPercent(language, value, { unit: "points" })
    : formatDecimal(language, value);
}

function ReadingList({
  reading,
  language,
  t,
}: {
  reading: Reading;
  language: string;
  t: Translate;
}) {
  const rows: [string, string][] = [
    [
      t("desktop.aeat_sync.results.notifications.document.kind"),
      t(KINDS[reading.objeto_tributario]),
    ],
    [
      t("desktop.aeat_sync.results.notifications.document.referencia"),
      reading.referencia,
    ],
    [
      t("desktop.aeat_sync.results.notifications.document.clave_liquidacion"),
      reading.clave_liquidacion,
    ],
    ...FIGURES.flatMap(([field, key]): [string, string][] => {
      const value = reading[field];
      return value === null ? [] : [[t(key), figure(language, field, value)]];
    }),
  ];
  return (
    <dl className="notification-reading grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
      {rows.map(([term, value]) => (
        <div key={term} className="contents">
          <dt className="text-muted-foreground">{term}</dt>
          <dd className="text-foreground tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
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

/**
 * The document of one notification AEAT shows as read, opened from the list:
 * the product's reading of it, the reason it gave for not reading it, or that
 * the profile does not hold it yet, with the door that brings it from AEAT.
 * Everything shown is what the host served.
 */
export function NotificationDocument({
  port,
  profile,
  document,
  language,
  blocked,
}: {
  port: DocumentPort;
  profile: string;
  document: string;
  language: string;
  /** An update is going on: nothing is brought from AEAT beside it. */
  blocked: boolean;
}) {
  const t = useStrings();
  const [shown, setShown] = useState<Shown>({ state: "loading" });
  const [capturing, setCapturing] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const latest = useRef(0);
  const open = useCallback(async () => {
    const mine = ++latest.current;
    setShown({ state: "loading" });
    try {
      const stored = await port.openDocument(profile, document);
      if (mine === latest.current) setShown({ state: "served", stored });
    } catch (error) {
      if (mine === latest.current)
        setShown({
          state: "failed",
          busy: rowActionFailure(error) === "busy",
        });
    }
  }, [port, profile, document]);
  useEffect(() => {
    void open();
    return () => {
      latest.current += 1;
    };
  }, [open]);
  const capture = async () => {
    setCapturing(true);
    setNote(null);
    try {
      const settled = await port.captureDocument(profile, document);
      setNote(captured(t, settled));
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
    }
    // Whatever the capture came to, the stored document says where it stands.
    await open();
  };

  let body;
  if (shown.state === "loading")
    body = (
      <p role="status" className="flex items-center gap-2 text-sm">
        <Spinner />
        {t("desktop.aeat_sync.results.notifications.document.loading")}
      </p>
    );
  else if (shown.state === "failed")
    body = (
      <p role="alert" className="text-sm text-foreground">
        {t(
          shown.busy
            ? "desktop.aeat_sync.results.notifications.document.busy"
            : "desktop.aeat_sync.results.notifications.document.unavailable",
        )}
      </p>
    );
  else if (shown.stored === null)
    body = (
      <div className="flex flex-col items-start gap-2">
        <p className="text-sm text-foreground">
          {t("desktop.aeat_sync.results.notifications.document.not_captured")}
        </p>
        <Button
          size="xs"
          variant="outline"
          className="notification-document-capture"
          disabled={blocked || capturing}
          onClick={() => void capture()}
        >
          {capturing ? <Spinner /> : <Icon name="download" size="xs" />}
          {t(
            capturing
              ? "desktop.aeat_sync.results.notifications.document.capturing"
              : "desktop.aeat_sync.results.notifications.document.capture",
          )}
        </Button>
        {blocked && (
          <p className="text-sm text-muted-foreground">
            {t("desktop.aeat_sync.results.notifications.document.busy")}
          </p>
        )}
      </div>
    );
  else {
    const view = shown.stored;
    body = (
      <div className="flex flex-col gap-2">
        <p className="text-sm text-muted-foreground">
          {t("desktop.aeat_sync.results.notifications.document.fetched_on", {
            date: formatInstantDay(language, view.fetched_at),
          })}
        </p>
        {view.sancion ? (
          <ReadingList reading={view.sancion} language={language} t={t} />
        ) : (
          <>
            <p className="text-sm text-foreground">
              {t("desktop.aeat_sync.results.notifications.document.unparsed")}
            </p>
            {view.parse_refusal && (
              <p className="notification-document-refusal text-sm text-muted-foreground break-words">
                {t(REFUSALS[view.parse_refusal])}
              </p>
            )}
          </>
        )}
      </div>
    );
  }
  return (
    <div
      role="region"
      aria-label={t("desktop.aeat_sync.results.notifications.document.title")}
      className="notification-document mt-2 flex flex-col gap-2 rounded-md border p-3"
    >
      {body}
      {note && (
        <p role="status" className="text-sm text-foreground">
          {note}
        </p>
      )}
    </div>
  );
}
