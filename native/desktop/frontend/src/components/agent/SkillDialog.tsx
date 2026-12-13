import { useEffect, useState, type ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/spinner";
import { failureCode } from "../../errors";
import { formatSize } from "../../shared/numbers";
import type {
  SkillDetailRecord,
  SkillRecord,
  SkillVerificationRecord,
} from "../../shell/agentGatewayContract";
import type { SkillCommand } from "../../shell/agentSkills";
import { listed } from "../../shell/compose";
import { useStrings } from "../../shell/strings";

type Answer =
  | { kind: "loading" }
  | { kind: "failed"; code: string }
  | { kind: "review"; skill: SkillDetailRecord }
  | { kind: "verify"; result: SkillVerificationRecord };

const valueWords = (values: readonly unknown[]) =>
  values.map((value) =>
    typeof value === "string" ? value : JSON.stringify(value),
  );

type ProfileFact = { fact: unknown; match: unknown; values: unknown[] };

/** The profile facts a predicate names, each read as far as it is a record. */
const profileFacts = (value: unknown): ProfileFact[] =>
  Array.isArray(value)
    ? value.flatMap((fact: unknown) => {
        if (typeof fact !== "object" || fact === null) return [];
        const held = fact as Record<string, unknown>;
        return [
          {
            fact: held.fact,
            match: held.match,
            values: Array.isArray(held.values)
              ? (held.values as unknown[])
              : [],
          },
        ];
      })
    : [];

/** When the agent applies the skill on its own, line by line, from what its
 * frontmatter says. Keys it does not know yet are not shown; a skill that
 * declares no predicate is applied only when asked. */
function AppliesWhen({ rule }: { rule: SkillRecord["applies_when"] }) {
  const t = useStrings();
  const lines: ReactNode[] = [];
  const held = rule ?? {};
  if (held.always === true) lines.push(t("desktop.agent.skill_applies_always"));
  const facts = profileFacts(held.profile_facts);
  if (facts.length > 0) {
    lines.push(
      <>
        {held.profile_match === "any"
          ? t("desktop.agent.skill_applies_profile_any")
          : t("desktop.agent.skill_applies_profile_all")}
        <ul className="mt-1 list-disc pl-5 font-mono text-sm">
          {facts.map((fact, index) => (
            <li key={index}>
              {valueWords([fact.fact, fact.match]).join(" ")}{" "}
              {listed(t, valueWords(fact.values), "plain")}
            </li>
          ))}
        </ul>
      </>,
    );
  }
  const phase = held.workflow_phase;
  if (typeof phase === "string" && phase)
    lines.push(t("desktop.agent.skill_applies_phase", { phase }));
  const trigger = held.temporal_trigger;
  if (typeof trigger === "string" && trigger)
    lines.push(t("desktop.agent.skill_applies_time", { trigger }));
  if (lines.length === 0) lines.push(t("desktop.agent.skill_applies_asked"));
  return (
    <ul className="grid gap-1 text-base">
      {lines.map((line, index) => (
        <li key={index}>{line}</li>
      ))}
    </ul>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="grid min-w-0 gap-1.5">
      <h3 className="text-xs font-semibold tracking-wider text-faint uppercase">
        {title}
      </h3>
      {children}
    </section>
  );
}

function Review({
  skill,
  locale,
}: {
  skill: SkillDetailRecord;
  locale: string;
}) {
  const t = useStrings();
  return (
    <>
      <Section title={t("desktop.agent.skill_applies_when")}>
        <AppliesWhen rule={skill.applies_when} />
      </Section>
      <Section title={t("desktop.agent.skill_files")}>
        <ul className="grid gap-0.5 font-mono text-sm">
          {skill.files.map((file) => (
            <li key={file.path} className="flex min-w-0 gap-3">
              <span className="min-w-0 flex-1 wrap-anywhere">{file.path}</span>
              <span className="shrink-0 text-muted-foreground">
                {formatSize(locale, file.bytes)}
              </span>
            </li>
          ))}
        </ul>
      </Section>
      <Section title="SKILL.md">
        <pre
          tabIndex={0}
          aria-label="SKILL.md"
          className="max-h-96 overflow-auto rounded-md bg-accent p-3 font-mono text-sm whitespace-pre-wrap"
        >
          {skill.content}
        </pre>
      </Section>
    </>
  );
}

function Verification({ result }: { result: SkillVerificationRecord }) {
  const t = useStrings();
  return (
    <>
      <p role="status" className="text-base font-medium">
        {result.valid
          ? result.findings.length === 0
            ? t("desktop.agent.skill_verify_clean")
            : t("desktop.agent.skill_verify_warned")
          : t("desktop.agent.skill_verify_failed")}
      </p>
      {result.findings.length > 0 && (
        <ul
          aria-label={t("desktop.agent.skill_findings")}
          className="grid gap-2"
        >
          {result.findings.map((finding, index) => (
            <li key={index} className="grid gap-0.5 rounded-md bg-accent p-2.5">
              <span className="flex flex-wrap items-center gap-2">
                <Badge
                  variant={finding.severity === "error" ? "danger" : "warning"}
                >
                  {finding.severity === "error"
                    ? t("desktop.agent.skill_finding_error")
                    : t("desktop.agent.skill_finding_warning")}
                </Badge>
                {finding.path && (
                  <span className="font-mono text-sm text-muted-foreground">
                    {finding.path}
                  </span>
                )}
              </span>
              <span className="text-base">{finding.message}</span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/**
 * A skill command's answer: the skill in full for a review, or the agent's
 * checks of it for a verification. It reads its answer when it opens.
 */
export function SkillDialog({
  command,
  locale,
  review,
  verify,
  onClose,
}: {
  command: SkillCommand;
  locale: string;
  review?: (name: string) => Promise<SkillDetailRecord>;
  verify?: (name: string) => Promise<SkillVerificationRecord>;
  onClose: () => void;
}) {
  const t = useStrings();
  const [read, setRead] = useState<Answer>({ kind: "loading" });
  // Where the command was written: the focus goes back there on close, as
  // the dialog opened from a key in it rather than from a button.
  const [opener] = useState(() =>
    document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null,
  );
  const { kind, name } = command;
  useEffect(() => {
    let current = true;
    setRead({ kind: "loading" });
    const asked: Promise<Answer> | undefined =
      kind === "review"
        ? review?.(name).then((skill) => ({ kind: "review", skill }))
        : verify?.(name).then((result) => ({ kind: "verify", result }));
    if (!asked) {
      setRead({ kind: "failed", code: "agent_skills_unavailable" });
      return;
    }
    asked.then(
      (answer) => {
        if (current) setRead(answer);
      },
      (error: unknown) => {
        if (current) setRead({ kind: "failed", code: failureCode(error) });
      },
    );
    return () => {
      current = false;
    };
  }, [kind, name, review, verify]);

  const description =
    read.kind === "review" ? read.skill.description : undefined;
  return (
    <Dialog free open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        windowName="agent-skill"
        closeLabel={t("desktop.agent.skill_close")}
        onCloseAutoFocus={(event) => {
          if (!opener?.isConnected) return;
          event.preventDefault();
          opener.focus();
        }}
        placement="top"
        data-slot="skill-dialog"
        className="w-palette overflow-y-auto"
      >
        <DialogHeader>
          <DialogTitle className="font-mono">
            {kind === "review"
              ? t("desktop.agent.skill_review_title", { name })
              : t("desktop.agent.skill_verify_title", { name })}
          </DialogTitle>
          <DialogDescription>
            {description ??
              (kind === "review"
                ? t("desktop.agent.skill_command_review")
                : t("desktop.agent.skill_command_verify"))}
          </DialogDescription>
        </DialogHeader>
        {read.kind === "loading" && (
          <p className="flex items-center gap-2 text-base text-faint">
            <Spinner />
            {t("desktop.agent.skill_loading")}
          </p>
        )}
        {read.kind === "failed" && (
          <p role="alert" className="text-base">
            {read.code === "agent_gateway_skill_not_found"
              ? t("desktop.agent.skill_not_found", { name })
              : t("desktop.agent.skill_failed")}
          </p>
        )}
        {read.kind === "review" && (
          <Review skill={read.skill} locale={locale} />
        )}
        {read.kind === "verify" && <Verification result={read.result} />}
      </DialogContent>
    </Dialog>
  );
}
