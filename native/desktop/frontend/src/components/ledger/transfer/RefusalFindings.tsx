import { cn } from "@/components/ui/cn";
import { useStrings } from "../../../shell/strings";

/** Beside a refused file: each line or problem the backend named it refused
 * over, in the words it served. Nothing is drawn when it named none. */
export function RefusalFindings({
  findings,
  className,
}: {
  findings: readonly string[] | undefined;
  className?: string;
}) {
  const t = useStrings();
  if (!findings || findings.length === 0) return null;
  return (
    <ul
      aria-label={t("desktop.ledger.import.refusal_findings")}
      className={cn(
        "ledger-import-refusal-findings list-disc pl-5 text-sm",
        className,
      )}
    >
      {findings.map((words) => (
        <li key={words}>{words}</li>
      ))}
    </ul>
  );
}
