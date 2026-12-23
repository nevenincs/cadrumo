import type { AgentAccessHost } from "../shell/agentAccess";
import type {
  AgentClientConfigurations,
  AgentKey,
  AgentKeyExpiry,
  AgentKeySecret,
  DoorSwitch,
} from "../shell/agentAccessContract";

// The scenario host's network door and its keys for applications outside
// Cadrumo, answering as the desktop host does: a read rejects with `{ code }`,
// a change resolves with how it ended, and a key's string is in the answer to
// an add or a display only. The keys and configurations are made up; the
// configuration texts follow the product's renderer.

const DAY = 24 * 60 * 60 * 1000;
const DOOR_PATH = "/mcp";
const SERVER_NAME = "cadrumo";
const CODEX_KEY_VARIABLE = "CADRUMO_MCP_KEY";
/** The door's port before the person chooses one. */
export const DOOR_DEFAULT_PORT = 23745;

const coded = (code: string) => Object.assign(new Error(code), { code });

/** The configuration texts the product renders for `key` at the door. */
export function clientConfigurations(
  key: string,
  address: string,
  port: number,
): AgentClientConfigurations {
  const host = address.includes(":") ? `[${address}]` : address;
  const url = `http://${host}:${port}${DOOR_PATH}`;
  const bearer = { Authorization: `Bearer ${key}` };
  const json = (entry: object) =>
    `${JSON.stringify({ mcpServers: { [SERVER_NAME]: entry } }, null, 2)}\n`;
  return {
    claude_code: json({ type: "http", url, headers: bearer }),
    codex:
      `[mcp_servers.${SERVER_NAME}]\n` +
      `url = ${JSON.stringify(url)}\n` +
      `bearer_token_env_var = ${JSON.stringify(CODEX_KEY_VARIABLE)}\n`,
    cursor: json({ url, headers: bearer }),
  };
}

/** A made-up key in the form the product serves: `cadrumo-api-v2`, the key
 * id, and 32 random bytes in unpadded URL-safe base64. Never a real one. */
function madeUpKey(keyId: string): string {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  const secret = btoa(String.fromCharCode(...bytes))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "");
  return `cadrumo-api-v2.${keyId}.${secret}`;
}

/** The port another program holds on the scenario host's computer. */
export const TAKEN_PORT = 23999;

export type AgentAccessFixtureSeed = {
  door?: Partial<DoorSwitch>;
  keys?: "some" | "none";
};

export function agentAccessFixture({
  say,
  wait,
  readable,
  profile,
  seed = {},
  now = () => new Date(),
}: {
  say: (call: string) => void;
  wait: () => Promise<void>;
  /** A profile is signed in whose keys these are. */
  readable: () => boolean;
  /** The signed-in profile's id, which every act must name. */
  profile: () => string;
  seed?: AgentAccessFixtureSeed;
  now?: () => Date;
}): AgentAccessHost {
  const iso = (days: number) =>
    new Date(now().getTime() + days * DAY).toISOString();
  let door: DoorSwitch = {
    on: true,
    bind: "all_interfaces",
    address: null,
    port: DOOR_DEFAULT_PORT,
    revision: 0,
    ...seed.door,
  };
  const observers = new Set<() => void>();
  const keys = new Map<string, { summary: AgentKey; key: string }>();
  const keep = (summary: AgentKey) =>
    keys.set(summary.key_id, { summary, key: madeUpKey(summary.key_id) });
  if (seed.keys !== "none") {
    keep({
      key_id: "3f9a1c2e-71b4-4d58-a9c0-6e2d8b14f7a3",
      label: "Laptop Claude Code",
      created_at: iso(-12),
      expires_at: iso(18),
      all_eligible: true,
      operations: [],
    });
    keep({
      key_id: "b7c4e2d9-0a13-4f6b-8e75-1c9d3a5f2b60",
      label: "Office Codex",
      created_at: iso(-40),
      expires_at: null,
      all_eligible: true,
      operations: [],
    });
  }

  /** As the host: a profile other than the signed-in one is not signed in. */
  const admit = async (asked: string | null) => {
    await wait();
    if (!readable() || (asked !== null && asked !== profile()))
      throw coded("not_signed_in");
  };
  const secret = (id: string, address: string): AgentKeySecret => {
    const held = keys.get(id)!;
    return {
      configurations: clientConfigurations(held.key, address, door.port),
      key: held.key,
      key_id: id,
      kind: "api_key",
    };
  };
  const expiresAt = (expiry: AgentKeyExpiry): string | null =>
    expiry.kind === "none"
      ? null
      : expiry.kind === "days"
        ? iso(expiry.days)
        : expiry.expires_at;

  return {
    async keys(asked) {
      say("agentKeysList");
      await admit(asked);
      return {
        keys: [...keys.values()].map(({ summary }) => ({ ...summary })),
      };
    },
    async addKey(asked, request) {
      say("agentKeyAdd");
      await admit(asked);
      const label = request.label.trim();
      if (!label)
        return { kind: "refused", code: "invalid", words: null } as const;
      const summary: AgentKey = {
        key_id: crypto.randomUUID(),
        label,
        created_at: iso(0),
        expires_at: expiresAt(request.expiry),
        all_eligible: request.operations === null,
        operations: request.operations ?? [],
      };
      keep(summary);
      return {
        kind: "completed",
        result: {
          key: summary,
          secret: secret(summary.key_id, request.address),
        },
      } as const;
    },
    async displayKey(asked, keyId, address) {
      say(`agentKeyDisplay ${keyId.slice(0, 8)}`);
      await admit(asked);
      if (!keys.has(keyId))
        return { kind: "refused", code: "not_found", words: null };
      return {
        kind: "completed",
        result: { displayed_at: iso(0), secret: secret(keyId, address) },
      };
    },
    async removeKey(asked, keyId) {
      say(`agentKeyRemove ${keyId.slice(0, 8)}`);
      await admit(asked);
      const removed = keys.delete(keyId);
      return { kind: "completed", result: { key_id: keyId, removed } };
    },
    async doorSwitch(asked) {
      say("doorSwitchRead");
      await admit(asked);
      return { ...door };
    },
    async setDoorSwitch(asked, change) {
      say("doorSwitchSet");
      await admit(asked);
      if (change.expected_revision !== door.revision)
        return { kind: "refused", code: "changed", words: null };
      if ((change.bind === "one_address") !== (change.address !== null))
        throw coded("invalid");
      door = {
        on: change.on,
        bind: change.bind,
        address: change.address,
        port: change.port,
        revision: door.revision + 1,
      };
      observers.forEach((changed) => changed());
      return { kind: "completed", result: { ...door } };
    },
    async doorListening() {
      return {
        state: !door.on
          ? "closed"
          : door.port === TAKEN_PORT
            ? "port_in_use"
            : "listening",
        port: door.on ? door.port : null,
      };
    },
    async observeDoorListening(changed) {
      observers.add(changed);
      return () => observers.delete(changed);
    },
    async switchDoorOffAttached() {
      say("doorSwitchOffAttached");
      await wait();
      door = { ...door, on: false, revision: door.revision + 1 };
      return { kind: "completed", result: { ...door } };
    },
  };
}
