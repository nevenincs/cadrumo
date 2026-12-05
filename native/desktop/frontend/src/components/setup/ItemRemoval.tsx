import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { SetupRemoval, SetupRow } from "../../ipc/componentSetup";
import { useProvisioning } from "../../shell/provisioning";
import { useStrings } from "../../shell/strings";
import { refusalWords } from "./setupWords";
import {
  AdvancedSettingRow,
  DangerSettingButton,
} from "../settings/AdvancedSettingRow";

// An item row's removals: a person who no longer wants the browser for the
// tax agency website, or the local AI, on this computer deletes it here,
// after saying so twice. The engine serves which removals a row offers: the
// browser's one; the local AI's two, all of it with the models on the
// person's lists, or its program alone with every model kept; and none where
// removing would repair nothing. The engine refuses while the item sets up,
// and a later check or setup puts it back.

const WORDS = {
  browser: {
    ask: "desktop.setup.remove",
    confirm: "desktop.setup.remove_confirm",
  },
  local_ai: {
    ask: "desktop.setup.remove_local_ai",
    confirm: "desktop.setup.remove_local_ai_confirm",
  },
  local_ai_program: {
    ask: "desktop.setup.remove_local_ai_program",
    confirm: "desktop.setup.remove_local_ai_program_confirm",
  },
} as const;

type ItemRemovalProps = {
  row: SetupRow;
  /** Of the removals the row serves, those this place lists; signed out, the
   * local AI has no person's model list for a removal to take. */
  removals: readonly SetupRemoval[];
  /** Told once a removal is made, for what else shows what it took away. */
  onRemoved?: () => void;
};

// The question and the answer to it belong to a stretch in which the row has
// something to remove. The offer is mounted only for that stretch, so a row
// that stops having it -- the removal itself, a setup under way -- takes the
// question with it, and a row that has it again starts without one.
export function ItemRemoval(props: ItemRemovalProps) {
  const store = useProvisioning();
  const live = store.runOf(props.row.item)?.stage;
  const removals = props.row.removals.filter((removal) =>
    props.removals.includes(removal),
  );
  if (removals.length === 0 || (live !== undefined && live !== "settled"))
    return null;
  return <ItemRemovalOffer {...props} removals={removals} />;
}

function ItemRemovalOffer({ row, removals, onRemoved }: ItemRemovalProps) {
  const t = useStrings();
  const store = useProvisioning();
  const [asking, setAsking] = useState<SetupRemoval | null>(null);
  const [removing, setRemoving] = useState(false);
  const [refusal, setRefusal] = useState<string | null>(null);

  const remove = (removal: SetupRemoval) => {
    setRemoving(true);
    store.control.remove(removal).then((code) => {
      setRemoving(false);
      setRefusal(code);
      // Asked and answered, refused or done: the question is not asked again.
      setAsking(null);
      if (code === null) onRemoved?.();
    });
  };

  const confirmation =
    asking === null ? null : (
      <>
        <Alert tone="danger">{t(WORDS[asking].confirm)}</Alert>
        <div className="flex flex-wrap gap-2">
          <Button
            variant="destructive"
            size="sm"
            pending={removing}
            onClick={() => remove(asking)}
          >
            {t("desktop.setup.remove_confirm_yes")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={removing}
            onClick={() => setAsking(null)}
          >
            {t("desktop.setup.remove_keep")}
          </Button>
        </div>
      </>
    );
  const complaint = refusal !== null && (
    <Alert role="alert">{refusalWords(t, refusal)}</Alert>
  );
  return (
    <div className="grid gap-1.5" data-setup-removal={row.item}>
      {complaint}
      {asking !== null ? (
        confirmation
      ) : (
        <div className="flex flex-wrap gap-2">
          {removals.map((removal) => (
            <Button
              key={removal}
              variant="ghost"
              size="xs"
              disabled={store.control.busy(row.item)}
              onClick={() => {
                setRefusal(null);
                setAsking(removal);
              }}
            >
              {t(WORDS[removal].ask)}
            </Button>
          ))}
        </div>
      )}
    </div>
  );
}

function ComponentRemovalRow({
  row,
  removal,
}: {
  row: SetupRow;
  removal: SetupRemoval;
}) {
  const t = useStrings();
  const store = useProvisioning();
  const [removing, setRemoving] = useState(false);
  const [refusal, setRefusal] = useState<string | null>(null);
  const label =
    removal === "browser"
      ? t("desktop.settings.remove_browser")
      : t(WORDS[removal].ask);
  return (
    <AdvancedSettingRow
      label={label}
      actions={
        <>
          <Badge variant="danger">
            {t("desktop.settings.destructive_action")}
          </Badge>
          <DangerSettingButton
            label={t("desktop.setup.remove")}
            name={label}
            item={`setup:remove:${removal}`}
            warning={t(WORDS[removal].confirm)}
            disabled={removing || store.control.busy(row.item)}
            onConfirm={() => {
              setRemoving(true);
              store.control.remove(removal).then((code) => {
                setRefusal(code);
                setRemoving(false);
              });
            }}
          />
        </>
      }
    >
      {refusal && <Alert role="alert">{refusalWords(t, refusal)}</Alert>}
    </AdvancedSettingRow>
  );
}

export function ComponentRemovalRows({ signedOut }: { signedOut: boolean }) {
  const t = useStrings();
  const store = useProvisioning();
  const offers = store.rows.flatMap((row) => {
    const stage = store.runOf(row.item)?.stage;
    if (stage && stage !== "settled") return [];
    return row.removals
      .filter((removal) => removal !== "local_ai" || !signedOut)
      .map((removal) => ({ row, removal }));
  });
  if (offers.length === 0) return null;
  return (
    <section className="grid min-w-0 gap-2">
      <h3 className="text-sm font-medium text-muted-foreground">
        {t("desktop.settings.section_component_setup")}
      </h3>
      <ul className="grid min-w-0 gap-2">
        {offers.map(({ row, removal }) => (
          <ComponentRemovalRow key={removal} row={row} removal={removal} />
        ))}
      </ul>
    </section>
  );
}
