import { useState } from "react";
import { useStrings } from "../../../shell/strings";
import { AccountsPane } from "./AccountsPane";
import { CapitalGoodsPane } from "./CapitalGoodsPane";
import { ProrrataPane } from "./ProrrataPane";
import { SetupTabs } from "./SetupParts";
import type { SetupProps } from "./setupProps";
import { WithholdingPane } from "./WithholdingPane";

const AREAS = ["accounts", "prorrata", "capital", "withholding"] as const;
type Area = (typeof AREAS)[number];
export type RegistersArea = Area;

/**
 * Setup › Registers: the person's own accounts, the prorrata register,
 * bienes de inversión and the withholding payers took. Each change here is
 * its own write, confirmed in its form. The inventory books and the
 * activity's assets are the Assets tab's.
 */
export function RegistersSection(
  props: SetupProps & {
    /** The area to open on, where another part of the window asked for one;
     * a later ask moves the section there. */
    initialArea?: RegistersArea;
    /** The person chose an area, which ends the ask. */
    onAreaChosen?: () => void;
  },
) {
  const { initialArea, onAreaChosen, ...setup } = props;
  const t = useStrings();
  const [area, setArea] = useState<Area>(initialArea ?? "accounts");
  const [asked, setAsked] = useState(initialArea);
  if (asked !== initialArea) {
    setAsked(initialArea);
    if (initialArea) setArea(initialArea);
  }
  return (
    <div className="ledger-setup-registers flex min-h-0 flex-1 flex-col">
      <SetupTabs<Area>
        label={t("desktop.ledger.registers.areas")}
        owner="ledger/registers"
        value={area}
        onValue={(next) => {
          setArea(next);
          onAreaChosen?.();
        }}
        tabs={AREAS.map((value) => ({
          value,
          label: t(`desktop.ledger.registers.area.${value}`),
        }))}
      >
        {area === "accounts" && <AccountsPane {...setup} />}
        {area === "prorrata" && <ProrrataPane {...setup} />}
        {area === "capital" && <CapitalGoodsPane {...setup} />}
        {area === "withholding" && <WithholdingPane {...setup} />}
      </SetupTabs>
    </div>
  );
}
