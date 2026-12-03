import { useMemo, useRef } from "react";
import type { AgentColumnControl } from "../components/AgentColumn";
import type { AgentHandoff } from "./agentHandoff";
import type { ModelList } from "./agentModelList";
import type { Host } from "./host";
import type { useNavigator } from "./navigation/useNavigator";
import type { SettingsNavigation } from "./settingsNavigation";

/** The model documents are read with is picked in the agent column's model
 * picker; a page beside a reading with no model leads to the picker. A page
 * that hands one of its records to a conversation leads to the column too. */
export function useReadingModelPicker(
  agentSession: Host["agentSession"],
  openView: ReturnType<typeof useNavigator>["openView"],
  settingsNavigation?: SettingsNavigation,
) {
  const agentControl = useRef<AgentColumnControl>(null);
  const modelList = useMemo<ModelList | null>(
    () =>
      agentSession?.localModels && agentSession.chooseReadingModel
        ? {
            open: () => {
              const open = () => {
                openView("agent");
                agentControl.current?.openModelPicker();
              };
              if (settingsNavigation) settingsNavigation.handoff(open);
              else open();
            },
          }
        : null,
    [agentSession, openView, settingsNavigation],
  );
  const agentHandoff = useMemo<AgentHandoff | null>(
    () =>
      agentSession?.attachLedgerMovement
        ? {
            openMovement: (transactionId) => {
              openView("agent");
              agentControl.current?.attachMovement(transactionId);
            },
          }
        : null,
    [agentSession, openView],
  );
  return { agentControl, modelList, agentHandoff };
}
