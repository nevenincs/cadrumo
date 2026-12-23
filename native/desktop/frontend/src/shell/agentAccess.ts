import { useCallback, useEffect, useRef, useState } from "react";
import { failureCode, failureWords } from "../errors";
import type {
  AgentAccessOutcome,
  AgentAccessPort,
  AgentKey,
  AgentKeyList,
  AgentKeyRequest,
  AgentKeySecret,
  DoorListening,
  DoorSwitch,
  DoorSwitchChange,
} from "./agentAccessContract";
import type { UserProfilePort } from "./userProfile";

// The external-applications section's state around the host's generated
// types (agentAccessContract.ts): the network door's switch and the keys of
// the signed-in profile for applications outside Cadrumo. Every change is one
// act of the person's, submitted once and never retried. A key's string
// reaches the window only in the answer to an add or a display; it is held
// here while its dialog is open and dropped when the dialog closes or the
// section does, and it is never put in a store, a URL or a log.

/** The section's commands, and word that the door's listener changed. */
export type AgentAccessHost = AgentAccessPort & {
  observeDoorListening?(changed: () => void): Promise<() => void>;
};

/** A read the host answers: not answered yet, refused with a code, or its
 * served value. */
export type AgentAccessRead<Value> =
  | { kind: "loading" }
  | { kind: "unavailable"; code: string }
  | { kind: "known"; value: Value };

/** The person's acts in the section. */
export type AgentAccessAct =
  "switch" | "advanced" | "add" | "display" | "remove";

/** How the last act that did not complete ended, and the key it was on. */
export type AgentAccessNotice = {
  act: AgentAccessAct;
  keyId: string | null;
} & (
  { kind: "refused"; code: string; words: string | null } | { kind: "unknown" }
);

/** A key on screen once, with the client configurations that name it. */
export type ShownKey = {
  /** The key was just added, rather than shown again. */
  added: boolean;
  label: string;
  /** The address its configurations reach the door at. */
  address: string;
  secret: AgentKeySecret;
};

/** What a door change sends, against the revision the section read. */
export type DoorChoice = Omit<DoorSwitchChange, "expected_revision">;

/** The address the configurations name where the door is bound to one
 * address; this computer otherwise. */
export const LOOPBACK_ADDRESS = "127.0.0.1";

export function configurationAddress(door: DoorSwitch | null): string {
  return door?.bind === "one_address" && door.address
    ? door.address
    : LOOPBACK_ADDRESS;
}

export type ExternalApplicationsView = {
  door: AgentAccessRead<DoorSwitch>;
  /** What the door last said of its port; null until it is read. */
  listening: DoorListening | null;
  keys: AgentAccessRead<AgentKeyList>;
  /** The act on its way: `switch`, `advanced`, `add`, or
   * `display:<id>`/`remove:<id>`. */
  busy: string | null;
  notice: AgentAccessNotice | null;
  shown: ShownKey | null;
  /** The new-key form is open. */
  adding: boolean;
  setAdding: (open: boolean) => void;
  setDoor: (choice: DoorChoice, act: "switch" | "advanced") => void;
  addKey: (request: AgentKeyRequest) => void;
  displayKey: (key: AgentKey, address: string) => void;
  removeKey: (key: AgentKey) => void;
  closeShown: () => void;
  refresh: () => void;
};

type Held = {
  reader: string | null;
  profile: string | null;
  door: AgentAccessRead<DoorSwitch>;
  keys: AgentAccessRead<AgentKeyList>;
  busy: string | null;
  notice: AgentAccessNotice | null;
  shown: ShownKey | null;
  adding: boolean;
  again: number;
};

const LOADING = { kind: "loading" } as const;

const fresh = (reader: string | null): Held => ({
  reader,
  profile: null,
  door: LOADING,
  keys: LOADING,
  busy: null,
  notice: null,
  shown: null,
  adding: false,
  again: 0,
});

const unavailable = (error: unknown) =>
  ({ kind: "unavailable", code: failureCode(error) }) as const;

/** What the door says of its port, read again each time it says so: a port is
 * taken or freed by other programs, whatever this window does. */
function useDoorListening(
  port: AgentAccessHost | undefined,
): DoorListening | null {
  const [listening, setListening] = useState<DoorListening | null>(null);
  useEffect(() => {
    if (!port) return;
    let current = true;
    let stop: (() => void) | undefined;
    const read = () =>
      void port.doorListening().then(
        (said) => current && setListening(said),
        () => current && setListening(null),
      );
    read();
    void port.observeDoorListening?.(read).then(
      (release) => {
        if (!current) return release();
        stop = release;
        // Whatever it said between the first read and the registration.
        read();
      },
      () => undefined,
    );
    return () => {
      current = false;
      stop?.();
    };
  }, [port]);
  return listening;
}

/**
 * The section for `reader`'s profile while `open`: the profile is named by
 * the id its own read serves, then the switch and the keys are read, again
 * after each act and when asked; never on a timer. With no reader nobody is
 * signed in and nothing is asked. A shown key is dropped when its dialog
 * closes, when the section closes and with the profile.
 */
export function useExternalApplications(
  port: AgentAccessHost | undefined,
  profiles: UserProfilePort | undefined,
  reader: string | null,
  language: string,
  open: boolean,
): ExternalApplicationsView {
  const listening = useDoorListening(open ? port : undefined);
  const [held, setHeld] = useState(() => fresh(reader));
  if (held.reader !== reader) setHeld(fresh(reader));
  else if (!open && (held.shown !== null || held.adding))
    setHeld((state) => ({ ...state, shown: null, adding: false }));

  const live = useRef(held);
  live.current = held;

  useEffect(() => {
    if (!open || !port || !profiles || reader === null) return;
    let current = true;
    const asked = reader;
    const settle = (change: (state: Held) => Held) =>
      current &&
      setHeld((state) => (state.reader === asked ? change(state) : state));
    void (async () => {
      let profile = live.current.profile;
      if (profile === null) {
        try {
          profile = (await profiles.read(language)).profile_id;
        } catch (error) {
          settle((state) => ({
            ...state,
            door: unavailable(error),
            keys: unavailable(error),
          }));
          return;
        }
        const named = profile;
        settle((state) => ({ ...state, profile: named }));
      }
      const [door, keys] = await Promise.allSettled([
        port.doorSwitch(profile),
        port.keys(profile),
      ]);
      settle((state) => ({
        ...state,
        door:
          door.status === "fulfilled"
            ? { kind: "known", value: door.value }
            : unavailable(door.reason),
        keys:
          keys.status === "fulfilled"
            ? { kind: "known", value: keys.value }
            : unavailable(keys.reason),
      }));
    })();
    return () => {
      current = false;
    };
  }, [port, profiles, reader, language, open, held.again]);

  /** Submits one act for the profile that is read, and settles it only for
   * the profile that asked. Whatever the act's end, the section reads again. */
  const act = <Result>(
    busy: string,
    kind: AgentAccessAct,
    keyId: string | null,
    submit: (profile: string) => Promise<AgentAccessOutcome<Result>>,
    completed: (state: Held, result: Result) => Held,
  ) => {
    const { profile, busy: pending, reader: asked } = live.current;
    if (!port || profile === null || pending !== null) return;
    setHeld((state) => ({ ...state, busy, notice: null }));
    const settle = (change: (state: Held) => Held) =>
      setHeld((state) =>
        state.reader === asked
          ? { ...change(state), busy: null, again: state.again + 1 }
          : state,
      );
    submit(profile).then(
      (outcome) =>
        settle((state) =>
          outcome.kind === "completed"
            ? completed(state, outcome.result)
            : outcome.kind === "refused"
              ? {
                  ...state,
                  notice: {
                    act: kind,
                    keyId,
                    kind: "refused",
                    code: outcome.code,
                    words: outcome.words,
                  },
                }
              : { ...state, notice: { act: kind, keyId, kind: "unknown" } },
        ),
      // A rejection is a refusal before anything was submitted.
      (error: unknown) =>
        settle((state) => ({
          ...state,
          notice: {
            act: kind,
            keyId,
            kind: "refused",
            code: failureCode(error),
            words: failureWords(error),
          },
        })),
    );
  };

  const setDoor = (choice: DoorChoice, kind: "switch" | "advanced") => {
    const door = live.current.door;
    if (door.kind !== "known") return;
    act(
      kind,
      kind,
      null,
      (profile) =>
        port!.setDoorSwitch(profile, {
          ...choice,
          expected_revision: door.value.revision,
        }),
      (state, value) => ({ ...state, door: { kind: "known", value } }),
    );
  };

  const addKey = (request: AgentKeyRequest) =>
    act(
      "add",
      "add",
      null,
      (profile) => port!.addKey(profile, request),
      (state, added) => ({
        ...state,
        adding: false,
        shown: {
          added: true,
          label: added.key.label,
          address: request.address,
          secret: added.secret,
        },
      }),
    );

  const displayKey = (key: AgentKey, address: string) =>
    act(
      `display:${key.key_id}`,
      "display",
      key.key_id,
      (profile) => port!.displayKey(profile, key.key_id, address),
      (state, displayed) => ({
        ...state,
        shown: {
          added: false,
          label: key.label,
          address,
          secret: displayed.secret,
        },
      }),
    );

  const removeKey = (key: AgentKey) =>
    act(
      `remove:${key.key_id}`,
      "remove",
      key.key_id,
      (profile) => port!.removeKey(profile, key.key_id, true),
      (state) => state,
    );

  const setAdding = useCallback(
    (adding: boolean) =>
      setHeld((state) => ({
        ...state,
        adding,
        notice: adding ? null : state.notice,
      })),
    [],
  );
  const closeShown = useCallback(
    () => setHeld((state) => ({ ...state, shown: null })),
    [],
  );
  const refresh = useCallback(
    () =>
      setHeld((state) => ({
        ...state,
        notice: null,
        again: state.again + 1,
      })),
    [],
  );
  return {
    door: held.door,
    listening,
    keys: held.keys,
    busy: held.busy,
    notice: held.notice,
    shown: held.shown,
    adding: held.adding,
    setAdding,
    setDoor,
    addKey,
    displayKey,
    removeKey,
    closeShown,
    refresh,
  };
}

/** How turning the door off with nobody signed in ended. */
export type DoorOffState =
  | { kind: "idle" }
  | { kind: "busy" }
  | { kind: "off" }
  | { kind: "refused"; code: string; words: string | null }
  | { kind: "unknown" };

/**
 * Turning the door off on the application's own attach, which is the one
 * change made without a signed-in person: the switch cannot be read then, so
 * only the act and how it ended are shown. Submitted once, never retried.
 */
export function useDoorOff(port: AgentAccessPort | undefined) {
  const [state, setState] = useState<DoorOffState>({ kind: "idle" });
  const live = useRef(state);
  live.current = state;
  const switchOff = useCallback(() => {
    if (!port || live.current.kind === "busy") return;
    setState({ kind: "busy" });
    port.switchDoorOffAttached().then(
      (outcome) =>
        setState(
          outcome.kind === "completed"
            ? { kind: "off" }
            : outcome.kind === "refused"
              ? { kind: "refused", code: outcome.code, words: outcome.words }
              : { kind: "unknown" },
        ),
      (error: unknown) =>
        setState({
          kind: "refused",
          code: failureCode(error),
          words: failureWords(error),
        }),
    );
  }, [port]);
  return { state, switchOff };
}
