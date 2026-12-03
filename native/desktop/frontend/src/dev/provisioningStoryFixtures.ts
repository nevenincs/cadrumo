import type { LocalModelHost } from "../shell/localModels";
import { fixtureAgent } from "./agentFixtureHost";

/** The made-up agent's own local model lists, as the settings read and
 * change them; `added` is on the list already. */
export function stageListHost(lane: string, added?: string): LocalModelHost {
  const { session } = fixtureAgent({
    say: () => undefined,
    wait: () => Promise.resolve(),
    signedIn: () => true,
    readable: () => true,
    empty: true,
    stream: "steady",
    asks: null,
    refused: () => new Error("refused"),
  });
  const { localModels, addLocalModel, removeLocalModel, resetLocalModels } =
    session;
  if (!localModels || !addLocalModel || !removeLocalModel || !resetLocalModels)
    throw new Error("The made-up agent offers no model list.");
  const seeded = added
    ? localModels
        .call(session)
        .then((held) => addLocalModel.call(session, lane, added, held.revision))
    : Promise.resolve();
  return {
    read: async () => {
      await seeded;
      return localModels.call(session);
    },
    add: addLocalModel.bind(session),
    remove: removeLocalModel.bind(session),
    reset: resetLocalModels.bind(session),
  };
}
