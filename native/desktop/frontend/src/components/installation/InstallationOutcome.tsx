import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import type {
  ActTone,
  InstallationOutcome,
  InstallationResultDoorV1,
  InstallationResultSectionV1,
} from "../../shell/installationContract";

const TONE: Record<ActTone, "success" | "warning" | "danger"> = {
  success: "success",
  warning: "warning",
  error: "danger",
};

/** One part of a served outcome: its heading, sentences, labelled rows,
 * table and ways out, each drawn as served. */
function Section({
  section,
  onDoor,
  offersDoor,
}: {
  section: InstallationResultSectionV1;
  onDoor: (door: InstallationResultDoorV1) => void;
  offersDoor: (door: InstallationResultDoorV1) => boolean;
}) {
  return (
    <section
      data-installation-section
      className="grid min-w-0 gap-2 wrap-anywhere"
    >
      {section.heading && (
        <h4 className="text-sm font-medium">{section.heading}</h4>
      )}
      {section.lines.map((line, index) => (
        <p key={index} className="text-sm">
          {line}
        </p>
      ))}
      {section.rows.length > 0 && (
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-sm">
          {section.rows.map((row, index) => (
            <div key={index} data-installation-row className="contents">
              <dt className="text-muted-foreground">{row.label}</dt>
              <dd data-tone={row.tone ?? undefined}>
                <span className="font-medium">{row.value}</span>
                {row.note && <span className="block">{row.note}</span>}
              </dd>
            </div>
          ))}
        </dl>
      )}
      {section.table && (
        <table className="w-full text-sm wrap-anywhere">
          <thead>
            <tr>
              {section.table.columns.map((column) => (
                <th key={column} className="pr-3 text-left font-medium">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {section.table.rows.map((row, index) => (
              <tr key={index}>
                {row.map((cell, column) => (
                  <td key={column} className="pr-3">
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {section.remedies.map((remedy, index) => (
        <div
          key={index}
          data-installation-remedy
          className="flex flex-wrap items-center gap-2 text-sm"
        >
          <span>{remedy.words}</span>
          {remedy.door && offersDoor(remedy.door) && (
            <Button
              size="sm"
              variant="outline"
              className="h-auto min-h-control-sm max-w-full py-1 text-left whitespace-normal wrap-anywhere"
              data-installation-door={remedy.door.act ?? remedy.door.kind}
              onClick={() => onDoor(remedy.door!)}
            >
              {remedy.door.label}
            </Button>
          )}
        </div>
      ))}
    </section>
  );
}

/** How an act settled or what it would do, in the served words: the status,
 * the refusal's own sentence and the served sections. */
export function InstallationOutcomeView({
  outcome,
  onDoor,
  status = outcome.status,
  showDetails = true,
  offersDoor,
}: {
  outcome: InstallationOutcome;
  onDoor: (door: InstallationResultDoorV1) => void;
  status?: string;
  showDetails?: boolean;
  offersDoor: (door: InstallationResultDoorV1) => boolean;
}) {
  return (
    <div
      data-installation-outcome={outcome.stage}
      className="grid min-w-0 gap-3 wrap-anywhere"
    >
      <Alert tone={TONE[outcome.tone]} role="status">
        {status}
      </Alert>
      {outcome.refusal_words && (
        <p className="text-sm text-foreground">{outcome.refusal_words}</p>
      )}
      {showDetails &&
        outcome.sections.map((section, index) => (
          <Section
            key={index}
            section={section}
            onDoor={onDoor}
            offersDoor={offersDoor}
          />
        ))}
    </div>
  );
}
