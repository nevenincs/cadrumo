import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { Icon } from "@/components/ui/icon";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatInstantDay } from "../../shared/dateFormats";
import {
  configurationAddress,
  useDoorOff,
  useExternalApplications,
  type DoorOffState,
  type AgentAccessNotice,
  type AgentAccessRead,
  type DoorChoice,
  type ShownKey,
} from "../../shell/agentAccess";
import type { Host } from "../../shell/host";
import type { UserProfilePort } from "../../shell/userProfile";
import type {
  AgentClientConfigurations,
  AgentKey,
  AgentKeyExpiry,
  AgentKeyList,
  AgentKeyRequest,
  DoorBind,
  DoorListening,
  DoorSwitch,
} from "../../shell/agentAccessContract";
import { useStrings, type Translate } from "../../shell/strings";

// The external-applications section: one switch that lets applications
// outside Cadrumo connect to the signed-in profile, a plain line saying what
// that means now, and the keys those applications present. Where the
// connection listens, on which port and the address a key's settings name are
// kept under Advanced, closed until opened. Adding a key and showing one
// happen in place: the key and each application's settings stay on screen
// until the person closes them, and leave the window with that close.

const BINDS: readonly DoorBind[] = [
  "this_computer_only",
  "all_interfaces",
  "one_address",
];

const EXPIRY_DAYS = [7, 30, 90, 365] as const;
type ExpiryChoice = `days:${(typeof EXPIRY_DAYS)[number]}` | "date" | "none";
const DEFAULT_EXPIRY: ExpiryChoice = "days:30";

const CLIENTS: readonly (keyof AgentClientConfigurations)[] = [
  "claude_code",
  "codex",
  "cursor",
];

/** A key this close to its end is said to expire soon. */
const EXPIRES_SOON_DAYS = 7;
const DAY_MS = 24 * 60 * 60 * 1000;

/** Why a read gave no answer, in words. */
function readWords(t: Translate, code: string): string {
  return code === "not_signed_in"
    ? t("desktop.external_apps.read_not_signed_in")
    : t("desktop.external_apps.read_failed");
}

function noticeWords(t: Translate, notice: AgentAccessNotice): string {
  if (notice.kind === "unknown")
    return notice.act === "add"
      ? t("desktop.external_apps.act_add_unknown")
      : t("desktop.external_apps.act_unknown");
  if (notice.words) return notice.words;
  switch (notice.code) {
    case "not_signed_in":
      return t("desktop.external_apps.act_not_signed_in");
    case "changed":
      return t("desktop.external_apps.act_changed");
    case "invalid":
      return t("desktop.external_apps.act_invalid");
    case "unavailable":
      return t("desktop.external_apps.act_unavailable");
    default:
      return t("desktop.external_apps.act_refused");
  }
}

function reachWords(t: Translate, bind: DoorBind): string {
  switch (bind) {
    case "all_interfaces":
      return t("desktop.external_apps.reach_network");
    case "one_address":
      return t("desktop.external_apps.reach_one_address");
    case "this_computer_only":
      return t("desktop.external_apps.reach_this_computer");
  }
}

function clientWords(t: Translate, client: keyof AgentClientConfigurations) {
  switch (client) {
    case "claude_code":
      return t("desktop.external_apps.client_claude_code");
    case "codex":
      return t("desktop.external_apps.client_codex");
    case "cursor":
      return t("desktop.external_apps.client_cursor");
  }
}

function day(locale: string, instant: string): string | null {
  return Number.isFinite(new Date(instant).getTime())
    ? formatInstantDay(locale, instant)
    : null;
}

/** A plain line for how the switch stands. */
function statusWords(
  t: Translate,
  door: DoorSwitch,
  listening: DoorListening | null,
): string {
  if (!door.on) return t("desktop.external_apps.status_off");
  // What the door said of another port is about a choice since replaced.
  if (listening?.port === door.port) {
    if (listening.state === "port_in_use")
      return t("desktop.external_apps.status_port_in_use", {
        port: String(door.port),
      });
    if (listening.state === "bind_failed")
      return t("desktop.external_apps.status_not_listening", {
        port: String(door.port),
      });
  }
  return door.bind === "this_computer_only"
    ? t("desktop.external_apps.status_this_computer")
    : t("desktop.external_apps.status_network");
}

/** How an act that did not complete ended, said plainly where it happened. */
function Notice({ notice }: { notice: AgentAccessNotice }) {
  const t = useStrings();
  return (
    <Alert
      role="alert"
      tone={notice.kind === "unknown" ? "warning" : "danger"}
      icon={<Icon name="alert" />}
    >
      <AlertDescription>{noticeWords(t, notice)}</AlertDescription>
    </Alert>
  );
}

function ReadFailure({ code, onRetry }: { code: string; onRetry: () => void }) {
  const t = useStrings();
  return (
    <div className="grid justify-items-start gap-2">
      <p role="alert" className="text-sm">
        {readWords(t, code)}
      </p>
      <Button variant="outline" size="xs" onClick={onRetry}>
        {t("desktop.external_apps.retry")}
      </Button>
    </div>
  );
}

/** The unencrypted-connection warning, said wherever the person lets other
 * computers connect. */
function NetworkWarning() {
  const t = useStrings();
  return (
    <Alert tone="warning" icon={<Icon name="alert" />}>
      <AlertTitle>
        {t("desktop.external_apps.network_warning_title")}
      </AlertTitle>
      <AlertDescription>
        {t("desktop.external_apps.network_warning")}
      </AlertDescription>
    </Alert>
  );
}

/** The one switch and the plain line beside it. */
function SwitchRow({
  door,
  listening,
  busy,
  notice,
  onChange,
}: {
  door: DoorSwitch;
  listening: DoorListening | null;
  busy: boolean;
  notice: AgentAccessNotice | null;
  onChange: (choice: DoorChoice) => void;
}) {
  const t = useStrings();
  const switchId = useId();
  return (
    <div className="grid gap-2" data-settings-item="external-apps:switch">
      <div className="flex items-start justify-between gap-3 rounded-lg bg-accent p-3">
        <div className="grid gap-0.5">
          <label htmlFor={switchId} className="font-medium text-foreground">
            {t("desktop.external_apps.switch")}
          </label>
          <p role="status" className="text-sm text-muted-foreground">
            {statusWords(t, door, listening)}
          </p>
        </div>
        <Switch
          id={switchId}
          data-settings-focus=""
          checked={door.on}
          disabled={busy}
          onCheckedChange={(on) =>
            onChange({
              on,
              bind: door.bind,
              address: door.address,
              port: door.port,
            })
          }
        />
      </div>
      {notice?.act === "switch" && <Notice notice={notice} />}
    </div>
  );
}

/** Where the connection listens, its port and the address a key's settings
 * name: closed until the person opens it. */
function AdvancedGroup({
  door,
  busy,
  notice,
  address,
  defaultOpen,
  onAddress,
  onChange,
}: {
  door: DoorSwitch | null;
  busy: boolean;
  notice: AgentAccessNotice | null;
  address: string;
  defaultOpen: boolean;
  onAddress: (address: string) => void;
  onChange: (choice: DoorChoice) => void;
}) {
  const t = useStrings();
  const reachId = useId();
  const bindAddressId = useId();
  const portId = useId();
  const configurationId = useId();
  const [bind, setBind] = useState<DoorBind>(
    door?.bind ?? "this_computer_only",
  );
  const [bindAddress, setBindAddress] = useState(door?.address ?? "");
  const [port, setPort] = useState(door ? String(door.port) : "");
  // A new revision is what the host now holds: the form starts from it.
  useEffect(() => {
    if (!door) return;
    setBind(door.bind);
    setBindAddress(door.address ?? "");
    setPort(String(door.port));
  }, [door, door?.revision]);
  const changed =
    door !== null &&
    (bind !== door.bind ||
      (bind === "one_address" && bindAddress.trim() !== (door.address ?? "")) ||
      port !== String(door.port));
  const save = (event: FormEvent) => {
    event.preventDefault();
    if (!door || busy || !changed) return;
    onChange({
      on: door.on,
      bind,
      address: bind === "one_address" ? bindAddress.trim() : null,
      port: Number(port),
    });
  };
  return (
    <details
      open={defaultOpen || undefined}
      className="group/advanced rounded-lg border border-border p-3"
    >
      <summary
        data-settings-item="external-apps:advanced"
        className="flex cursor-pointer items-center justify-between gap-2 rounded-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {t("desktop.external_apps.advanced")}
        <Icon
          name="chevronDown"
          className="shrink-0 transition-transform group-open/advanced:rotate-180"
        />
      </summary>
      <div className="grid gap-4 pt-3">
        {door && (
          <form className="grid gap-3" onSubmit={save}>
            <fieldset className="grid gap-1.5" disabled={busy}>
              <legend id={reachId} className="mb-1 text-sm font-medium">
                {t("desktop.external_apps.reach")}
              </legend>
              <RadioGroup
                aria-labelledby={reachId}
                value={bind}
                onValueChange={(value) => setBind(value as DoorBind)}
              >
                {BINDS.map((option) => (
                  <label
                    key={option}
                    className="flex items-center gap-2 text-sm"
                  >
                    <RadioGroupItem value={option} />
                    {reachWords(t, option)}
                  </label>
                ))}
              </RadioGroup>
            </fieldset>
            {bind === "one_address" && (
              <Field>
                <FieldLabel htmlFor={bindAddressId}>
                  {t("desktop.external_apps.address")}
                </FieldLabel>
                <Input
                  id={bindAddressId}
                  value={bindAddress}
                  disabled={busy}
                  spellCheck={false}
                  autoComplete="off"
                  onChange={(event) =>
                    setBindAddress(event.currentTarget.value)
                  }
                />
              </Field>
            )}
            {bind !== "this_computer_only" && <NetworkWarning />}
            <Field>
              <FieldLabel htmlFor={portId}>
                {t("desktop.external_apps.port")}
              </FieldLabel>
              <Input
                id={portId}
                type="number"
                inputMode="numeric"
                min={1024}
                max={65535}
                className="w-32"
                value={port}
                disabled={busy}
                onChange={(event) => setPort(event.currentTarget.value)}
              />
              <FieldDescription>
                {t("desktop.external_apps.port_note")}
              </FieldDescription>
            </Field>
            {notice?.act === "advanced" && <Notice notice={notice} />}
            <div className="flex justify-end">
              <Button
                type="submit"
                variant="outline"
                size="sm"
                pending={busy}
                disabled={!changed}
                data-settings-item="external-apps:advanced-save"
              >
                {t("desktop.external_apps.advanced_save")}
              </Button>
            </div>
          </form>
        )}
        <Field>
          <FieldLabel htmlFor={configurationId}>
            {t("desktop.external_apps.configuration_address")}
          </FieldLabel>
          <Input
            id={configurationId}
            value={address}
            spellCheck={false}
            autoComplete="off"
            onChange={(event) => onAddress(event.currentTarget.value)}
          />
          <FieldDescription>
            {t("desktop.external_apps.configuration_address_note")}
          </FieldDescription>
        </Field>
      </div>
    </details>
  );
}

/** The instant at the end of a chosen day, in this computer's time. */
function endOfDay(date: string): string | null {
  const at = new Date(`${date}T23:59:59`);
  return Number.isFinite(at.getTime()) ? at.toISOString() : null;
}

/** A new key: its name and when it stops working. */
function AddForm({
  busy,
  notice,
  onCancel,
  onAdd,
}: {
  busy: boolean;
  notice: AgentAccessNotice | null;
  onCancel: () => void;
  onAdd: (label: string, expiry: AgentKeyExpiry) => void;
}) {
  const t = useStrings();
  const titleId = useId();
  const labelId = useId();
  const expiryId = useId();
  const dateId = useId();
  const [label, setLabel] = useState("");
  const [expiry, setExpiry] = useState<ExpiryChoice>(DEFAULT_EXPIRY);
  const [date, setDate] = useState("");
  const chosenExpiry = (): AgentKeyExpiry | null => {
    if (expiry === "none") return { kind: "none" };
    if (expiry === "date") {
      const expires_at = endOfDay(date);
      return expires_at ? { kind: "date", expires_at } : null;
    }
    return { kind: "days", days: Number(expiry.slice("days:".length)) };
  };
  const ready = label.trim() !== "" && chosenExpiry() !== null;
  const send = (event: FormEvent) => {
    event.preventDefault();
    const chosen = chosenExpiry();
    if (busy || !chosen || !label.trim()) return;
    onAdd(label.trim(), chosen);
  };
  const expiryWords = (choice: ExpiryChoice) =>
    choice === "none"
      ? t("desktop.external_apps.expiry_none")
      : choice === "date"
        ? t("desktop.external_apps.expiry_date")
        : t("desktop.external_apps.expiry_days", {
            count: Number(choice.slice("days:".length)),
          });
  const choices: readonly ExpiryChoice[] = [
    ...EXPIRY_DAYS.map((days) => `days:${days}` as const),
    "date",
    "none",
  ];
  return (
    <form
      aria-labelledby={titleId}
      className="grid gap-4 rounded-lg border border-border bg-card p-4"
      data-settings-item="external-apps:add-form"
      onSubmit={send}
    >
      <h4 id={titleId} className="font-medium text-foreground">
        {t("desktop.external_apps.add_title")}
      </h4>
      <p className="text-sm text-muted-foreground">
        {t("desktop.external_apps.add_destination")}
      </p>
      <Field>
        <FieldLabel htmlFor={labelId}>
          {t("desktop.external_apps.label")}
        </FieldLabel>
        <Input
          id={labelId}
          value={label}
          disabled={busy}
          autoComplete="off"
          autoFocus
          onChange={(event) => setLabel(event.currentTarget.value)}
        />
        <FieldDescription>
          {t("desktop.external_apps.label_note")}
        </FieldDescription>
      </Field>
      <fieldset className="grid gap-1.5" disabled={busy}>
        <legend id={expiryId} className="mb-1 text-sm font-medium">
          {t("desktop.external_apps.expiry")}
        </legend>
        <RadioGroup
          aria-labelledby={expiryId}
          value={expiry}
          onValueChange={(value) => setExpiry(value as ExpiryChoice)}
          className="flex flex-wrap gap-x-4 gap-y-1.5"
        >
          {choices.map((choice) => (
            <label key={choice} className="flex items-center gap-2 text-sm">
              <RadioGroupItem value={choice} />
              {expiryWords(choice)}
            </label>
          ))}
        </RadioGroup>
      </fieldset>
      {expiry === "date" && (
        <Field>
          <FieldLabel htmlFor={dateId}>
            {t("desktop.external_apps.expiry_date_label")}
          </FieldLabel>
          <Input
            id={dateId}
            type="date"
            className="w-48"
            value={date}
            disabled={busy}
            onChange={(event) => setDate(event.currentTarget.value)}
          />
        </Field>
      )}
      {expiry === "none" && (
        <Alert tone="warning" icon={<Icon name="alert" />}>
          <AlertDescription>
            {t("desktop.external_apps.expiry_none_warning")}
          </AlertDescription>
        </Alert>
      )}
      {notice?.act === "add" && <Notice notice={notice} />}
      <div className="flex flex-wrap justify-end gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={onCancel}
        >
          {t("desktop.external_apps.cancel")}
        </Button>
        <Button
          type="submit"
          variant="primary"
          size="sm"
          pending={busy}
          disabled={!ready}
          data-settings-item="external-apps:add-submit"
        >
          {t("desktop.external_apps.add_submit")}
        </Button>
      </div>
    </form>
  );
}

function CopyButton({
  text,
  label,
  onCopy,
}: {
  text: string;
  label?: string;
  onCopy: (text: string) => void;
}) {
  const t = useStrings();
  return (
    <Button
      variant="outline"
      size="sm"
      aria-label={label}
      onClick={() => onCopy(text)}
    >
      <Icon name="copy" />
      {t("desktop.external_apps.copy")}
    </Button>
  );
}

/** A key on screen: its text, large, and each application's settings beside
 * it, to copy, until the person closes it. */
function ShownKeyPanel({
  shown,
  onCopy,
  onClose,
}: {
  shown: ShownKey;
  onCopy: (text: string) => void;
  onClose: () => void;
}) {
  const t = useStrings();
  const titleId = useId();
  const keyId = useId();
  const panel = useRef<HTMLElement>(null);
  const { secret } = shown;
  useEffect(() => {
    panel.current?.scrollIntoView?.({ block: "nearest" });
    panel.current?.focus({ preventScroll: true });
  }, [secret.key_id]);
  const title = shown.added
    ? t("desktop.external_apps.shown_added_title", { label: shown.label })
    : t("desktop.external_apps.shown_title", { label: shown.label });
  return (
    <section
      ref={panel}
      tabIndex={-1}
      aria-labelledby={titleId}
      data-settings-item="external-apps:shown"
      className="grid gap-4 rounded-lg border-2 border-primary bg-card p-4 outline-none"
    >
      <div className="grid gap-1">
        <h4 id={titleId} className="font-serif text-lg text-foreground">
          {title}
        </h4>
        <p className="text-sm text-muted-foreground">
          {t("desktop.external_apps.shown_lead")}
        </p>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="grid content-start gap-2">
          <p id={keyId} className="text-sm font-medium">
            {t("desktop.external_apps.key")}
          </p>
          <output
            aria-labelledby={keyId}
            data-agent-key=""
            className="block rounded-md border bg-muted p-3 font-mono text-base break-all text-foreground select-all"
          >
            {secret.key}
          </output>
          <div>
            <CopyButton text={secret.key} onCopy={onCopy} />
          </div>
        </div>
        <Tabs defaultValue={CLIENTS[0]} className="min-w-0">
          <TabsList aria-label={t("desktop.external_apps.configurations")}>
            {CLIENTS.map((client) => (
              <TabsTrigger key={client} value={client} className="text-sm">
                {clientWords(t, client)}
              </TabsTrigger>
            ))}
          </TabsList>
          {CLIENTS.map((client) => (
            <TabsContent key={client} value={client} className="grid gap-2">
              {client === "codex" && (
                <p className="text-sm text-muted-foreground">
                  {t("desktop.external_apps.codex_note")}
                </p>
              )}
              <pre className="max-h-64 overflow-auto rounded-md border bg-muted p-3 font-mono text-xs whitespace-pre">
                {secret.configurations[client]}
              </pre>
              <div>
                <CopyButton
                  text={secret.configurations[client]}
                  onCopy={onCopy}
                />
              </div>
            </TabsContent>
          ))}
        </Tabs>
      </div>
      <div className="flex justify-end">
        <Button
          variant="primary"
          size="sm"
          onClick={onClose}
          data-settings-item="external-apps:shown-close"
        >
          {t("desktop.external_apps.close")}
        </Button>
      </div>
    </section>
  );
}

type KeyStanding = "active" | "expiring" | "expired";

function standing(agentKey: AgentKey, now: number): KeyStanding {
  if (agentKey.expires_at === null) return "active";
  const end = new Date(agentKey.expires_at).getTime();
  if (!Number.isFinite(end)) return "active";
  if (end <= now) return "expired";
  return end - now <= EXPIRES_SOON_DAYS * DAY_MS ? "expiring" : "active";
}

function StandingChip({ value }: { value: KeyStanding }) {
  const t = useStrings();
  switch (value) {
    case "active":
      return (
        <Badge variant="success">{t("desktop.external_apps.key_active")}</Badge>
      );
    case "expiring":
      return (
        <Badge variant="warning">
          {t("desktop.external_apps.key_expiring")}
        </Badge>
      );
    case "expired":
      return (
        <Badge variant="danger">{t("desktop.external_apps.key_expired")}</Badge>
      );
  }
}

function KeyCard({
  agentKey,
  locale,
  now,
  busy,
  locked,
  notice,
  onDisplay,
  onRemove,
}: {
  agentKey: AgentKey;
  locale: string;
  now: number;
  /** This key's act is on its way. */
  busy: "display" | "remove" | null;
  /** Another act is on its way. */
  locked: boolean;
  notice: AgentAccessNotice | null;
  onDisplay: () => void;
  onRemove: () => void;
}) {
  const t = useStrings();
  const nameId = useId();
  const [confirming, setConfirming] = useState(false);
  const state = standing(agentKey, now);
  const created = day(locale, agentKey.created_at);
  const expires = agentKey.expires_at ? day(locale, agentKey.expires_at) : null;
  const ends =
    agentKey.expires_at === null
      ? t("desktop.external_apps.key_never_expires")
      : state === "expired"
        ? t("desktop.external_apps.key_expired_on", { date: expires ?? "" })
        : t("desktop.external_apps.key_expires", { date: expires ?? "" });
  return (
    <li
      aria-labelledby={nameId}
      data-agent-key-card=""
      className={cn(
        "grid gap-2 rounded-lg bg-accent p-3",
        state === "expired" && "opacity-80",
      )}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <h4
          id={nameId}
          className="min-w-0 font-medium wrap-anywhere text-foreground"
        >
          {agentKey.label}
        </h4>
        <StandingChip value={state} />
        {!agentKey.all_eligible && (
          <Badge variant="neutral">
            {t("desktop.external_apps.key_limited")}
          </Badge>
        )}
      </div>
      <p className="text-sm text-muted-foreground">
        {created
          ? `${ends} · ${t("desktop.external_apps.key_created", { date: created })}`
          : ends}
      </p>
      {notice && <Notice notice={notice} />}
      {confirming ? (
        <div className="grid gap-2">
          <p className="text-sm text-foreground">
            {t("desktop.external_apps.remove_confirm", {
              label: agentKey.label,
            })}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => setConfirming(false)}
            >
              {t("desktop.external_apps.cancel")}
            </Button>
            <Button
              variant="destructive"
              size="sm"
              onClick={() => {
                setConfirming(false);
                onRemove();
              }}
            >
              {t("desktop.external_apps.remove_confirm_action")}
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            size="sm"
            pending={busy === "display"}
            disabled={locked}
            onClick={onDisplay}
            data-settings-item="external-apps:display"
          >
            {t("desktop.external_apps.display")}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            pending={busy === "remove"}
            disabled={locked}
            onClick={() => setConfirming(true)}
            data-settings-item="external-apps:remove"
          >
            {t("desktop.external_apps.remove")}
          </Button>
        </div>
      )}
    </li>
  );
}

/** The profile's keys, searched by name, in a list that scrolls in place. */
function KeyList({
  keys,
  locale,
  now,
  busy,
  notice,
  onDisplay,
  onRemove,
}: {
  keys: readonly AgentKey[];
  locale: string;
  now: number;
  busy: string | null;
  notice: AgentAccessNotice | null;
  onDisplay: (key: AgentKey) => void;
  onRemove: (key: AgentKey) => void;
}) {
  const t = useStrings();
  const searchId = useId();
  const [query, setQuery] = useState("");
  const wanted = query.trim().toLocaleLowerCase(locale);
  const shown = wanted
    ? keys.filter((agentKey) =>
        agentKey.label.toLocaleLowerCase(locale).includes(wanted),
      )
    : keys;
  return (
    <div className="grid gap-2">
      <Field>
        <FieldLabel htmlFor={searchId} className="sr-only">
          {t("desktop.external_apps.search")}
        </FieldLabel>
        <Input
          id={searchId}
          type="search"
          placeholder={t("desktop.external_apps.search")}
          value={query}
          autoComplete="off"
          data-settings-item="external-apps:search"
          onChange={(event) => setQuery(event.currentTarget.value)}
        />
      </Field>
      {shown.length === 0 ? (
        <p role="status" className="py-2 text-sm text-muted-foreground">
          {t("desktop.external_apps.search_none", { query: query.trim() })}
        </p>
      ) : (
        <ul
          aria-label={t("desktop.external_apps.keys_title")}
          data-agent-key-list=""
          className="grid max-h-96 gap-2 overflow-y-auto pr-1"
        >
          {shown.map((agentKey) => {
            const own = busy?.endsWith(`:${agentKey.key_id}`)
              ? busy.startsWith("display:")
                ? "display"
                : "remove"
              : null;
            return (
              <KeyCard
                key={agentKey.key_id}
                agentKey={agentKey}
                locale={locale}
                now={now}
                busy={own}
                locked={busy !== null}
                notice={notice?.keyId === agentKey.key_id ? notice : null}
                onDisplay={() => onDisplay(agentKey)}
                onRemove={() => onRemove(agentKey)}
              />
            );
          })}
        </ul>
      )}
    </div>
  );
}

/**
 * Applications outside Cadrumo for the signed-in profile, as the host serves
 * them, with the person's acts on them.
 */
export function ExternalApplications({
  door,
  listening = null,
  keys,
  locale,
  busy = null,
  notice = null,
  shown = null,
  adding = false,
  advancedOpen = false,
  now,
  onSetDoor,
  onAdding,
  onAdd,
  onDisplay,
  onRemove,
  onCloseShown,
  onCopy,
  onRefresh,
}: {
  door: AgentAccessRead<DoorSwitch>;
  /** What the door last said of its port. */
  listening?: DoorListening | null;
  keys: AgentAccessRead<AgentKeyList>;
  /** The language dates are written in. */
  locale: string;
  busy?: string | null;
  notice?: AgentAccessNotice | null;
  shown?: ShownKey | null;
  /** The new-key form is open. */
  adding?: boolean;
  /** Advanced starts open. */
  advancedOpen?: boolean;
  /** The instant a key's standing is judged at; the present by default. */
  now?: string;
  onSetDoor: (choice: DoorChoice, act: "switch" | "advanced") => void;
  onAdding: (open: boolean) => void;
  onAdd: (request: AgentKeyRequest) => void;
  onDisplay: (key: AgentKey, address: string) => void;
  onRemove: (key: AgentKey) => void;
  onCloseShown: () => void;
  onCopy: (text: string) => void;
  onRefresh: () => void;
}) {
  const t = useStrings();
  const keysTitleId = useId();
  const served = door.kind === "known" ? door.value : null;
  const servedAddress = configurationAddress(served);
  // The address a key's settings name: this computer, or the one address the
  // connection listens on, until the person writes another under Advanced.
  const [address, setAddress] = useState<string | null>(null);
  const chosenAddress = address?.trim() || servedAddress;
  const at = now ? new Date(now).getTime() : Date.now();
  const addBusy = busy === "add";
  return (
    <div className="external-apps grid gap-5">
      <p className="text-sm text-muted-foreground">
        {t("desktop.external_apps.lead")}
      </p>
      {door.kind === "known" ? (
        <SwitchRow
          door={door.value}
          listening={listening}
          busy={busy === "switch"}
          notice={notice}
          onChange={(choice) => onSetDoor(choice, "switch")}
        />
      ) : door.kind === "unavailable" ? (
        <ReadFailure code={door.code} onRetry={onRefresh} />
      ) : (
        <p role="status" className="text-sm text-muted-foreground">
          {t("desktop.external_apps.reading")}
        </p>
      )}
      <section aria-labelledby={keysTitleId} className="grid gap-3">
        <div className="flex items-center justify-between gap-2">
          <h3 id={keysTitleId} className="font-medium text-foreground">
            {t("desktop.external_apps.keys_title")}
          </h3>
          {!adding && (
            <Button
              variant="primary"
              size="sm"
              disabled={keys.kind !== "known" || busy !== null}
              onClick={() => onAdding(true)}
              data-settings-item="external-apps:add"
            >
              <Icon name="plus" />
              {t("desktop.external_apps.add")}
            </Button>
          )}
        </div>
        {shown && (
          <ShownKeyPanel shown={shown} onCopy={onCopy} onClose={onCloseShown} />
        )}
        {adding && !shown && (
          <AddForm
            busy={addBusy}
            notice={notice}
            onCancel={() => onAdding(false)}
            onAdd={(label, expiry) =>
              onAdd({
                label,
                expiry,
                operations: null,
                address: chosenAddress,
              })
            }
          />
        )}
        {keys.kind === "known" ? (
          keys.value.keys.length === 0 ? (
            !adding && (
              <p className="py-2 text-sm text-muted-foreground">
                {t("desktop.external_apps.empty")}
              </p>
            )
          ) : (
            <KeyList
              keys={keys.value.keys}
              locale={locale}
              now={at}
              busy={busy}
              notice={notice}
              onDisplay={(agentKey) => onDisplay(agentKey, chosenAddress)}
              onRemove={onRemove}
            />
          )
        ) : keys.kind === "unavailable" ? (
          <ReadFailure code={keys.code} onRetry={onRefresh} />
        ) : (
          <p role="status" className="text-sm text-muted-foreground">
            {t("desktop.external_apps.reading")}
          </p>
        )}
      </section>
      <AdvancedGroup
        door={served}
        busy={busy === "advanced"}
        notice={notice}
        address={address ?? servedAddress}
        defaultOpen={advancedOpen}
        onAddress={setAddress}
        onChange={(choice) => onSetDoor(choice, "advanced")}
      />
    </div>
  );
}

/** The section as the settings show it: read from the host while it is on
 * screen, so a key on screen goes with it. */
export function ExternalApplicationsSettings({
  port,
  profiles,
  reader,
  locale,
  onCopy,
}: {
  port: NonNullable<Host["agentAccess"]>;
  profiles: UserProfilePort;
  reader: string;
  locale: string;
  onCopy: (text: string) => void;
}) {
  const view = useExternalApplications(port, profiles, reader, locale, true);
  return (
    <ExternalApplications
      door={view.door}
      listening={view.listening}
      keys={view.keys}
      locale={locale}
      busy={view.busy}
      notice={view.notice}
      shown={view.shown}
      adding={view.adding}
      onSetDoor={view.setDoor}
      onAdding={view.setAdding}
      onAdd={view.addKey}
      onDisplay={view.displayKey}
      onRemove={view.removeKey}
      onCloseShown={view.closeShown}
      onCopy={onCopy}
      onRefresh={view.refresh}
    />
  );
}

/** The section with nobody signed in: the switch cannot be read, and the one
 * change offered is stopping outside connections. */
export function DoorOffSignedOut({
  state,
  onSwitchOff,
}: {
  state: DoorOffState;
  onSwitchOff: () => void;
}) {
  const t = useStrings();
  return (
    <div className="external-apps grid gap-3">
      <p className="text-sm text-muted-foreground">
        {t("desktop.external_apps.signed_out_lead")}
      </p>
      {state.kind === "off" ? (
        <p role="status" className="flex items-start gap-2 text-sm">
          <Icon name="check" className="mt-0.5 text-success" />
          <span>{t("desktop.external_apps.signed_out_off")}</span>
        </p>
      ) : state.kind === "refused" || state.kind === "unknown" ? (
        <Notice
          notice={
            state.kind === "unknown"
              ? { act: "switch", keyId: null, kind: "unknown" }
              : {
                  act: "switch",
                  keyId: null,
                  kind: "refused",
                  code: state.code,
                  words: state.words,
                }
          }
        />
      ) : null}
      <div>
        <Button
          variant="outline"
          size="sm"
          pending={state.kind === "busy"}
          disabled={state.kind === "off"}
          onClick={onSwitchOff}
          data-settings-item="external-apps:switch-off"
        >
          {t("desktop.external_apps.signed_out_switch_off")}
        </Button>
      </div>
    </div>
  );
}

/** The section with nobody signed in, connected to the host. */
export function DoorOffSettings({
  port,
}: {
  port: NonNullable<Host["agentAccess"]>;
}) {
  const { state, switchOff } = useDoorOff(port);
  return <DoorOffSignedOut state={state} onSwitchOff={switchOff} />;
}
