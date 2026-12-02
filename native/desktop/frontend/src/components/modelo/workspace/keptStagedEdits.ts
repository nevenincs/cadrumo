import { useEffect, useMemo, useRef } from "react";
import {
  useProfileStepDoor,
  type ProfileStepDoor,
} from "../../../shell/profileStepDoor";
import type { EditKeeping } from "../form/session";
import type { KeptWorkspaceRead } from "./keptRead";

// The edits staged on a declaration outlive a trip to the profile that a
// refusal of their review sent the person on: the profile step the refusal
// serves keeps them in the page's memory instead of asking to drop them, and
// the declaration stages them again when the person comes back to it.
// Leaving any other way still asks.

/** Keeps the staged edits of the declaration `workUnitId` across a profile
 * step, in `memory`. */
export function useEditKeeping(
  memory: KeptWorkspaceRead,
  workUnitId: string,
): EditKeeping {
  const kept = useRef(
    memory.staged?.workUnitId === workUnitId ? memory.staged : null,
  );
  const keeping = useRef(false);
  useEffect(() => {
    if (kept.current) delete memory.staged;
  }, [memory]);
  const outer = useProfileStepDoor();
  return useMemo<EditKeeping>(() => {
    const door: ProfileStepDoor | null =
      outer === null
        ? null
        : (step) => {
            keeping.current = true;
            outer(step);
          };
    return {
      kept: kept.current,
      door,
      leaving: () => keeping.current,
      put: (edits) => {
        if (keeping.current) memory.staged = { workUnitId, ...edits };
      },
    };
  }, [outer, memory, workUnitId]);
}
