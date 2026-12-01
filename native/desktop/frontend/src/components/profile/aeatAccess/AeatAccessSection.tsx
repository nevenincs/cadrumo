import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Icon } from "@/components/ui/icon";
import type {
  AeatRead,
  AeatSessionAction,
  AeatSessionOutcome,
  ApoderadoAction,
  ApoderadoOutcome,
  AuthDiagnosticOutcome,
  CertificateAction,
  CertificateOutcome,
  ChosenCertificate,
} from "../../../shell/aeatAccess";
import type {
  AeatAccessManagementPort,
  AeatAccessOutcome,
  AeatSessionRead,
  ApoderadoRead,
  AuthDiagnosticRow,
  CertificateSourceList,
} from "../../../shell/aeatAccessContract";
import { useStrings } from "../../../shell/strings";
import { AccessDiagnosticsGroup } from "./AccessDiagnosticsGroup";
import { AeatSessionGroup } from "./AeatSessionGroup";
import { ApoderadoGroup } from "./ApoderadoGroup";
import { CertificateSourcesGroup } from "./CertificateSourcesGroup";

export const AEAT_ACCESS_KEY = "aeat-access";

const LOADING = { kind: "loading" } as const;

/** The code a rejected read carries; anything else is `unavailable`. */
function codeOf(error: unknown): string {
  const code = (error as { code?: unknown } | null)?.code;
  return typeof code === "string" ? code : "unavailable";
}

/** A change the host rejected before it settled: refused by its code, unless
 * the host could not tell whether it was taken. */
function rejected<Result>(error: unknown): AeatAccessOutcome<Result> {
  const code = codeOf(error);
  return code === "unknown"
    ? { kind: "unknown" }
    : { kind: "refused", code, words: null };
}

async function ended<Result>(
  change: Promise<AeatAccessOutcome<Result>>,
): Promise<AeatAccessOutcome<Result>> {
  try {
    return await change;
  } catch (error) {
    return rejected<Result>(error);
  }
}

/** One read the section holds, kept to the latest answer asked for. */
function useAccessRead<Value>(
  read: () => Promise<Value>,
): [AeatRead<Value>, () => Promise<void>] {
  const [value, setValue] = useState<AeatRead<Value>>(LOADING);
  const ticket = useRef(0);
  const alive = useRef(true);
  const load = useCallback(async () => {
    const asked = ++ticket.current;
    try {
      const answer = await read();
      if (alive.current && asked === ticket.current)
        setValue({ kind: "known", value: answer });
    } catch (error) {
      if (alive.current && asked === ticket.current)
        setValue({ kind: "unavailable", code: codeOf(error) });
    }
  }, [read]);
  useEffect(() => {
    alive.current = true;
    setValue(LOADING);
    void load();
    return () => {
      alive.current = false;
      ticket.current += 1;
    };
  }, [load]);
  return [value, load];
}

/**
 * The profile's AEAT access beyond its sign-in method, as a section of the
 * profile page: the session it keeps, its named certificates, the apoderado
 * representation and the sign-in diagnostics. Each group reads what the
 * product serves for exactly this profile and says how each action ended;
 * nothing is retried and nothing here reaches the AEAT.
 */
export function AeatAccessSection({
  profile,
  language,
  methodLabel,
  port,
  pickCertificate,
  collapsed = false,
  onToggle,
  active = null,
  onActive,
}: {
  profile: string;
  language: string;
  /** The configured sign-in method's served label; empty where none is. */
  methodLabel: string;
  port: AeatAccessManagementPort;
  pickCertificate(): Promise<ChosenCertificate | null>;
  collapsed?: boolean;
  onToggle(): void;
  active?: string | null;
  onActive?(key: string): void;
}) {
  const t = useStrings();
  const heading = useId();
  const bodyId = useId();
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const [session, readSession] = useAccessRead<AeatSessionRead>(
    useCallback(() => port.session(profile), [port, profile]),
  );
  const [sources, readSources] = useAccessRead<CertificateSourceList>(
    useCallback(() => port.certificates(profile), [port, profile]),
  );
  const [apoderado, readApoderado] = useAccessRead<ApoderadoRead>(
    useCallback(
      () => port.apoderado(profile, language),
      [port, profile, language],
    ),
  );
  const [diagnostics, readDiagnostics] = useAccessRead<
    readonly AuthDiagnosticRow[]
  >(
    useCallback(
      () => port.diagnostics(profile, language),
      [port, profile, language],
    ),
  );

  const [sessionBusy, setSessionBusy] = useState<AeatSessionAction | null>(
    null,
  );
  const [sessionOutcome, setSessionOutcome] =
    useState<AeatSessionOutcome | null>(null);
  const [certificateBusy, setCertificateBusy] = useState<{
    action: CertificateAction;
    name: string | null;
  } | null>(null);
  const [certificateOutcome, setCertificateOutcome] =
    useState<CertificateOutcome | null>(null);
  const [apoderadoBusy, setApoderadoBusy] = useState<ApoderadoAction | null>(
    null,
  );
  const [apoderadoOutcome, setApoderadoOutcome] =
    useState<ApoderadoOutcome | null>(null);
  const [diagnosticBusy, setDiagnosticBusy] = useState<string | null>(null);
  const [diagnosticOutcome, setDiagnosticOutcome] =
    useState<AuthDiagnosticOutcome | null>(null);

  // A new profile or language starts from what the product serves for it.
  useEffect(() => {
    setSessionOutcome(null);
    setCertificateOutcome(null);
    setApoderadoOutcome(null);
    setDiagnosticOutcome(null);
  }, [profile, language]);

  const signOut = async (scope: "provider" | "all_providers") => {
    if (sessionBusy) return;
    setSessionBusy("sign_out");
    setSessionOutcome(null);
    const outcome = await ended(port.signOut(profile, scope));
    if (!alive.current) return;
    setSessionBusy(null);
    setSessionOutcome({ action: "sign_out", outcome });
    void readSession();
  };
  const reset = async (scope: "provider" | "all_providers") => {
    if (sessionBusy) return;
    setSessionBusy("reset");
    setSessionOutcome(null);
    const outcome = await ended(port.reset(profile, scope, true));
    if (!alive.current) return;
    setSessionBusy(null);
    setSessionOutcome({ action: "reset", outcome });
    // A reset can remove certificates and their passwords too.
    void readSession();
    void readSources();
  };

  const certificateAction = async (
    action: CertificateAction,
    name: string | null,
    run: () => Promise<CertificateOutcome>,
  ) => {
    if (certificateBusy) return;
    setCertificateBusy({ action, name });
    setCertificateOutcome(null);
    const outcome = await run();
    if (!alive.current) return;
    setCertificateBusy(null);
    setCertificateOutcome(outcome);
    if (action !== "check") void readSources();
  };

  const apoderadoAction = async (
    action: ApoderadoAction,
    run: () => Promise<ApoderadoOutcome>,
  ) => {
    if (apoderadoBusy) return;
    setApoderadoBusy(action);
    setApoderadoOutcome(null);
    const outcome = await run();
    if (!alive.current) return;
    setApoderadoBusy(null);
    setApoderadoOutcome(outcome);
    if (action !== "check") void readApoderado();
  };

  const report = async (
    id: string,
    state: Parameters<AeatAccessManagementPort["reportDiagnostic"]>[2],
  ) => {
    if (diagnosticBusy) return;
    setDiagnosticBusy(id);
    setDiagnosticOutcome(null);
    const outcome = await ended(
      port.reportDiagnostic(profile, id, state, language),
    );
    if (!alive.current) return;
    setDiagnosticBusy(null);
    setDiagnosticOutcome({ diagnostic_id: id, outcome });
    void readDiagnostics();
  };

  const status: AeatRead<ApoderadoRead["status"]> =
    apoderado.kind === "known"
      ? { kind: "known", value: apoderado.value.status }
      : apoderado;
  const scopes: AeatRead<ApoderadoRead["scopes"]> =
    apoderado.kind === "known"
      ? { kind: "known", value: apoderado.value.scopes }
      : apoderado;

  return (
    <section
      aria-labelledby={heading}
      data-aeat-access=""
      className="flex flex-col gap-3 rounded-lg border bg-card p-4"
    >
      <h3 className="text-base font-semibold text-foreground">
        <button
          type="button"
          id={heading}
          data-nav={`head:${AEAT_ACCESS_KEY}`}
          data-kind="head"
          tabIndex={active === `head:${AEAT_ACCESS_KEY}` ? 0 : -1}
          onFocus={() => onActive?.(`head:${AEAT_ACCESS_KEY}`)}
          aria-expanded={!collapsed}
          aria-controls={bodyId}
          onClick={onToggle}
          className="flex w-full cursor-pointer items-center gap-1.5 rounded-sm text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <Icon name={collapsed ? "forward" : "chevronDown"} />
          <span className="truncate">
            {t("desktop.profile.aeat.access.title")}
          </span>
        </button>
      </h3>
      <div id={bodyId} hidden={collapsed} className="grid gap-4">
        <AeatSessionGroup
          session={session}
          methodLabel={methodLabel}
          busy={sessionBusy}
          outcome={sessionOutcome}
          onSignOut={(scope) => void signOut(scope)}
          onReset={(scope) => void reset(scope)}
          onRefresh={() => void readSession()}
        />
        <CertificateSourcesGroup
          sources={sources}
          busy={certificateBusy}
          outcome={certificateOutcome}
          onPickFile={pickCertificate}
          onRegister={(registration) =>
            void certificateAction("register", registration.name, async () => ({
              action: "register",
              name: registration.name,
              outcome: await ended(
                port.registerCertificate(profile, registration),
              ),
            }))
          }
          onSelect={(name) =>
            void certificateAction("select", name, async () => ({
              action: "select",
              name,
              outcome: await ended(port.selectCertificate(profile, name)),
            }))
          }
          onCheck={() =>
            void certificateAction("check", null, async () => ({
              action: "check",
              name: null,
              outcome: await ended(port.checkCertificates(profile, language)),
            }))
          }
          onRemove={(name) =>
            void certificateAction("remove", name, async () => ({
              action: "remove",
              name,
              outcome: await ended(port.removeCertificate(profile, name, true)),
            }))
          }
          onSetSecret={(name, secret) =>
            void certificateAction("set_secret", name, async () => ({
              action: "set_secret",
              name,
              outcome: await ended(
                port.setCertificatePassword(profile, name, secret),
              ),
            }))
          }
          onRemoveSecret={(name) =>
            void certificateAction("remove_secret", name, async () => ({
              action: "remove_secret",
              name,
              outcome: await ended(
                port.removeCertificatePassword(profile, name, true),
              ),
            }))
          }
          onRefresh={() => void readSources()}
        />
        <ApoderadoGroup
          status={status}
          scopes={scopes}
          busy={apoderadoBusy}
          outcome={apoderadoOutcome}
          onConfigure={(tokens, nif) =>
            void apoderadoAction("configure", async () => ({
              action: "configure",
              outcome: await ended(
                port.configureApoderado(profile, language, tokens, nif),
              ),
            }))
          }
          onClear={() =>
            void apoderadoAction("clear", async () => ({
              action: "clear",
              outcome: await ended(
                port.clearApoderado(profile, language, true),
              ),
            }))
          }
          onCheck={() =>
            void apoderadoAction("check", async () => ({
              action: "check",
              outcome: await ended(port.checkApoderado(profile, language)),
            }))
          }
          onRefresh={() => void readApoderado()}
        />
        <AccessDiagnosticsGroup
          diagnostics={diagnostics}
          busy={diagnosticBusy}
          outcome={diagnosticOutcome}
          onReport={(id, state) => void report(id, state)}
          onRefresh={() => void readDiagnostics()}
        />
      </div>
    </section>
  );
}
