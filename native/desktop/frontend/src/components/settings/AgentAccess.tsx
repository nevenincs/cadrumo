import { useEffect, useId, useState, type FormEvent } from "react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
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
  type AgentAccessPort,
  type AgentAccessRead,
  type DoorChoice,
  type ShownKey,
} from "../../shell/agentAccess";
import type { UserProfilePort } from "../../shell/userProfile";
import type {
  AgentClientConfigurations,
  AgentKey,
  AgentKeyExpiry,
  AgentKeyList,
  AgentKeyRequest,
  DoorBind,
  DoorSwitch,
} from "../../shell/agentAccessContract";
import { useStrings, type Translate } from "../../shell/strings";

// The external-applications section: the network door that lets applications
// outside Cadrumo reach the signed-in profile, and the keys they present at
// it. It renders the switch and the keys as the host serves them; each change
// is one act of the person's, with no password asked again. A key's string is
// shown only in the dialog that an add or a display opens, once.

const BINDS: readonly DoorBind[] = [
  "all_interfaces",
  "one_address",
  "this_computer_only",
];

const EXPIRY_DAYS = [7, 30, 90, 365] as const;
type ExpiryChoice = `days:${(typeof EXPIRY_DAYS)[number]}` | "date" | "none";
const DEFAULT_EXPIRY: ExpiryChoice = "days:30";

const CLIENTS: readonly (keyof AgentClientConfigurations)[] = [
  "claude_code",
  "codex",
  "cursor",
];

/** Why a read gave no answer, in words. */
function readWords(t: Translate, code: string): string {
  return code === "not_signed_in"
    ? t("desktop.external_apps.read_not_signed_in")
    : t("desktop.external_apps.read_failed");
}

function noticeWords(t: Translate, notice: AgentAccessNotice): string {
  if (notice.kind === "unknown") return t("desktop.external_apps.act_unknown");
  if (notice.words) return notice.words;
  switch (notice.code) {
    case "not_signed_in":
      return t("desktop.external_apps.act_not_signed_in");
    case "changed":
      return t("desktop.external_apps.act_changed");
    case "invalid":
      return t("desktop.external_apps.act_invalid");
    default:
      return t("desktop.external_apps.act_refused");
  }
}

function bindWords(t: Translate, bind: DoorBind): string {
  switch (bind) {
    case "all_interfaces":
      return t("desktop.external_apps.bind_all_interfaces");
    case "one_address":
      return t("desktop.external_apps.bind_one_address");
    case "this_computer_only":
      return t("desktop.external_apps.bind_this_computer_only");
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

function Notice({ notice }: { notice: AgentAccessNotice }) {
  const t = useStrings();
  return (
    <p role="alert" className="flex items-start gap-2 text-sm">
      <Icon
        name={notice.kind === "unknown" ? "info" : "alert"}
        className={
          notice.kind === "unknown"
            ? "mt-0.5 text-muted-foreground"
            : "mt-0.5 text-destructive"
        }
      />
      <span>{noticeWords(t, notice)}</span>
    </p>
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

/** The plain-HTTP warning, said whenever the door is bound beyond this
 * computer. */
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

function doorState(t: Translate, door: DoorSwitch): string {
  if (!door.on) return t("desktop.external_apps.door_off");
  switch (door.bind) {
    case "this_computer_only":
      return t("desktop.external_apps.door_listening_this_computer", {
        port: door.port,
      });
    case "all_interfaces":
      return t("desktop.external_apps.door_listening_all", {
        port: door.port,
      });
    case "one_address":
      return t("desktop.external_apps.door_listening_address", {
        address: door.address ?? "",
        port: door.port,
      });
  }
}

/** The door: its switch, where it listens and on which port. The switch acts
 * at once; a bind or port is changed with its own press. */
function DoorGroup({
  door,
  busy,
  notice,
  onChange,
}: {
  door: DoorSwitch;
  busy: boolean;
  notice: AgentAccessNotice | null;
  onChange: (choice: DoorChoice) => void;
}) {
  const t = useStrings();
  const switchId = useId();
  const bindId = useId();
  const addressId = useId();
  const portId = useId();
  const [bind, setBind] = useState(door.bind);
  const [address, setAddress] = useState(door.address ?? "");
  const [port, setPort] = useState(String(door.port));
  // A new revision is what the host now holds: the form starts from it.
  useEffect(() => {
    setBind(door.bind);
    setAddress(door.address ?? "");
    setPort(String(door.port));
  }, [door.revision, door.bind, door.address, door.port]);
  const changed =
    bind !== door.bind ||
    (bind === "one_address" && address.trim() !== (door.address ?? "")) ||
    port !== String(door.port);
  const save = (event: FormEvent) => {
    event.preventDefault();
    if (busy || !changed) return;
    onChange({
      on: door.on,
      bind,
      address: bind === "one_address" ? address.trim() : null,
      port: Number(port),
    });
  };
  return (
    <div className="grid gap-3" data-settings-item="external-apps:door">
      <div className="flex items-start justify-between gap-3">
        <div className="grid gap-0.5">
          <label htmlFor={switchId} className="font-medium text-foreground">
            {t("desktop.external_apps.switch")}
          </label>
          <p role="status" className="text-sm text-muted-foreground">
            {doorState(t, door)}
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
      {door.on && door.bind !== "this_computer_only" && <NetworkWarning />}
      <form className="grid gap-3" onSubmit={save}>
        <fieldset className="grid gap-1.5" disabled={busy}>
          <legend id={bindId} className="mb-1 text-sm font-medium">
            {t("desktop.external_apps.bind")}
          </legend>
          <RadioGroup
            aria-labelledby={bindId}
            value={bind}
            onValueChange={(value) => setBind(value as DoorBind)}
          >
            {BINDS.map((option) => (
              <label key={option} className="flex items-center gap-2 text-sm">
                <RadioGroupItem value={option} />
                {bindWords(t, option)}
              </label>
            ))}
          </RadioGroup>
        </fieldset>
        {bind === "one_address" && (
          <Field>
            <FieldLabel htmlFor={addressId}>
              {t("desktop.external_apps.address")}
            </FieldLabel>
            <Input
              id={addressId}
              value={address}
              disabled={busy}
              spellCheck={false}
              autoComplete="off"
              onChange={(event) => setAddress(event.currentTarget.value)}
            />
          </Field>
        )}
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
        {bind !== door.bind && bind !== "this_computer_only" && (
          <NetworkWarning />
        )}
        {notice?.act === "switch" && <Notice notice={notice} />}
        <div className="flex justify-end">
          <Button
            type="submit"
            variant="outline"
            size="sm"
            pending={busy}
            disabled={!changed}
            data-settings-item="external-apps:door-save"
          >
            {t("desktop.external_apps.door_save")}
          </Button>
        </div>
      </form>
    </div>
  );
}

function KeyRow({
  agentKey,
  locale,
  busy,
  locked,
  notice,
  onDisplay,
  onRemove,
}: {
  agentKey: AgentKey;
  locale: string;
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
  const created = day(locale, agentKey.created_at);
  const expires = agentKey.expires_at ? day(locale, agentKey.expires_at) : null;
  return (
    <li
      aria-labelledby={nameId}
      className="grid gap-2 border-b py-3 last:border-b-0"
    >
      <h4 id={nameId} className="font-medium text-foreground">
        {agentKey.label}
      </h4>
      <ul className="grid gap-0.5 text-sm text-muted-foreground">
        {created && (
          <li>{t("desktop.external_apps.key_created", { date: created })}</li>
        )}
        <li>
          {agentKey.expires_at === null
            ? t("desktop.external_apps.key_never_expires")
            : t("desktop.external_apps.key_expires", { date: expires ?? "" })}
        </li>
        <li>
          {agentKey.all_eligible
            ? t("desktop.external_apps.key_all_operations")
            : t("desktop.external_apps.key_some_operations", {
                count: agentKey.operations.length,
              })}
        </li>
      </ul>
      {notice && <Notice notice={notice} />}
      {confirming ? (
        <div className="grid gap-2">
          <p className="text-sm text-foreground">
            {t("desktop.external_apps.remove_confirm")}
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
            variant="outline"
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

/** The instant at the end of a chosen day, in this computer's time. */
function endOfDay(date: string): string | null {
  const at = new Date(`${date}T23:59:59`);
  return Number.isFinite(at.getTime()) ? at.toISOString() : null;
}

/** A new key: its label, when it stops working, and the address its
 * configurations name. Adding it is the one press. */
function AddDialog({
  open,
  busy,
  notice,
  defaultAddress,
  onOpenChange,
  onAdd,
}: {
  open: boolean;
  busy: boolean;
  notice: AgentAccessNotice | null;
  defaultAddress: string;
  onOpenChange: (open: boolean) => void;
  onAdd: (request: AgentKeyRequest) => void;
}) {
  const t = useStrings();
  const labelId = useId();
  const expiryId = useId();
  const dateId = useId();
  const addressId = useId();
  const [label, setLabel] = useState("");
  const [expiry, setExpiry] = useState<ExpiryChoice>(DEFAULT_EXPIRY);
  const [date, setDate] = useState("");
  const [address, setAddress] = useState(defaultAddress);
  useEffect(() => {
    if (!open) return;
    setLabel("");
    setExpiry(DEFAULT_EXPIRY);
    setDate("");
    setAddress(defaultAddress);
  }, [open, defaultAddress]);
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
    onAdd({
      label: label.trim(),
      expiry: chosen,
      operations: null,
      address: address.trim(),
    });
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
    <Dialog open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <DialogContent
        windowName="external-app-key-add"
        closeLabel={t("desktop.external_apps.cancel")}
        aria-describedby={undefined}
      >
        <DialogHeader>
          <DialogTitle>{t("desktop.external_apps.add_title")}</DialogTitle>
        </DialogHeader>
        <form className="grid gap-4" onSubmit={send}>
          <Alert tone="neutral" icon={<Icon name="info" />}>
            <AlertDescription>
              {t("desktop.external_apps.add_destination")}
            </AlertDescription>
          </Alert>
          <Field>
            <FieldLabel htmlFor={labelId}>
              {t("desktop.external_apps.label")}
            </FieldLabel>
            <Input
              id={labelId}
              value={label}
              disabled={busy}
              autoComplete="off"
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
          <Field>
            <FieldLabel htmlFor={addressId}>
              {t("desktop.external_apps.configuration_address")}
            </FieldLabel>
            <Input
              id={addressId}
              value={address}
              disabled={busy}
              spellCheck={false}
              autoComplete="off"
              onChange={(event) => setAddress(event.currentTarget.value)}
            />
            <FieldDescription>
              {t("desktop.external_apps.configuration_address_note")}
            </FieldDescription>
          </Field>
          {notice?.act === "add" && <Notice notice={notice} />}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => onOpenChange(false)}
            >
              {t("desktop.external_apps.cancel")}
            </Button>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              pending={busy}
              disabled={!ready}
            >
              {t("desktop.external_apps.add_submit")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function CopyButton({
  text,
  onCopy,
}: {
  text: string;
  onCopy: (text: string) => void;
}) {
  const t = useStrings();
  return (
    <Button variant="outline" size="xs" onClick={() => onCopy(text)}>
      <Icon name="copy" />
      {t("desktop.external_apps.copy")}
    </Button>
  );
}

/** A key on screen once: its string and each client's configuration, to
 * copy. Closing the dialog drops them. */
function ShownKeyDialog({
  shown,
  onCopy,
  onClose,
}: {
  shown: ShownKey;
  onCopy: (text: string) => void;
  onClose: () => void;
}) {
  const t = useStrings();
  const keyId = useId();
  const { secret } = shown;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        windowName="external-app-key"
        closeLabel={t("desktop.external_apps.close")}
        aria-describedby={`${keyId}-lead`}
      >
        <DialogHeader>
          <DialogTitle>
            {shown.added
              ? t("desktop.external_apps.shown_added_title", {
                  label: shown.label,
                })
              : t("desktop.external_apps.shown_title", { label: shown.label })}
          </DialogTitle>
          <DialogDescription id={`${keyId}-lead`}>
            {t("desktop.external_apps.shown_lead", {
              address: shown.address,
            })}
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4">
          <Field>
            <FieldLabel htmlFor={keyId}>
              {t("desktop.external_apps.key")}
            </FieldLabel>
            <div className="flex items-center gap-2">
              <Input
                id={keyId}
                readOnly
                spellCheck={false}
                autoComplete="off"
                className="font-mono"
                value={secret.key}
                onFocus={(event) => event.currentTarget.select()}
              />
              <CopyButton text={secret.key} onCopy={onCopy} />
            </div>
          </Field>
          <Tabs defaultValue={CLIENTS[0]}>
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
                <div className="flex justify-end">
                  <CopyButton
                    text={secret.configurations[client]}
                    onCopy={onCopy}
                  />
                </div>
              </TabsContent>
            ))}
          </Tabs>
        </div>
        <DialogFooter>
          <Button variant="primary" size="sm" onClick={onClose}>
            {t("desktop.external_apps.done")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * The network door and the keys of the signed-in profile for applications
 * outside Cadrumo, as the host serves them, with the person's acts on them.
 */
export function ExternalApplications({
  door,
  keys,
  locale,
  busy = null,
  notice = null,
  shown = null,
  adding = false,
  defaultAddress,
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
  keys: AgentAccessRead<AgentKeyList>;
  /** The language dates are written in. */
  locale: string;
  busy?: string | null;
  notice?: AgentAccessNotice | null;
  shown?: ShownKey | null;
  adding?: boolean;
  /** The address a new key's configurations name unless changed. */
  defaultAddress: string;
  onSetDoor: (choice: DoorChoice) => void;
  onAdding: (open: boolean) => void;
  onAdd: (request: AgentKeyRequest) => void;
  onDisplay: (key: AgentKey) => void;
  onRemove: (key: AgentKey) => void;
  onCloseShown: () => void;
  onCopy: (text: string) => void;
  onRefresh: () => void;
}) {
  const t = useStrings();
  const doorTitleId = useId();
  const keysTitleId = useId();
  return (
    <div className="external-apps grid gap-6">
      <p className="text-sm text-muted-foreground">
        {t("desktop.external_apps.lead")}
      </p>
      <section aria-labelledby={doorTitleId} className="grid gap-3">
        <h3 id={doorTitleId} className="font-medium text-foreground">
          {t("desktop.external_apps.door_title")}
        </h3>
        {door.kind === "known" ? (
          <DoorGroup
            door={door.value}
            busy={busy === "switch"}
            notice={notice}
            onChange={onSetDoor}
          />
        ) : door.kind === "unavailable" ? (
          <ReadFailure code={door.code} onRetry={onRefresh} />
        ) : (
          <p role="status" className="text-sm text-muted-foreground">
            {t("desktop.external_apps.reading")}
          </p>
        )}
      </section>
      <section aria-labelledby={keysTitleId} className="grid gap-2">
        <div className="flex items-center justify-between gap-2">
          <h3 id={keysTitleId} className="font-medium text-foreground">
            {t("desktop.external_apps.keys_title")}
          </h3>
          <Button
            variant="primary"
            size="sm"
            disabled={keys.kind !== "known" || busy !== null}
            onClick={() => onAdding(true)}
            data-settings-item="external-apps:add"
          >
            {t("desktop.external_apps.add")}
          </Button>
        </div>
        {keys.kind === "known" ? (
          keys.value.keys.length === 0 ? (
            <p className="py-2 text-sm text-muted-foreground">
              {t("desktop.external_apps.empty")}
            </p>
          ) : (
            <ul className="grid">
              {keys.value.keys.map((agentKey) => {
                const own = busy?.endsWith(`:${agentKey.key_id}`)
                  ? busy.startsWith("display:")
                    ? "display"
                    : "remove"
                  : null;
                return (
                  <KeyRow
                    key={agentKey.key_id}
                    agentKey={agentKey}
                    locale={locale}
                    busy={own}
                    locked={busy !== null}
                    notice={notice?.keyId === agentKey.key_id ? notice : null}
                    onDisplay={() => onDisplay(agentKey)}
                    onRemove={() => onRemove(agentKey)}
                  />
                );
              })}
            </ul>
          )
        ) : keys.kind === "unavailable" ? (
          <ReadFailure code={keys.code} onRetry={onRefresh} />
        ) : (
          <p role="status" className="text-sm text-muted-foreground">
            {t("desktop.external_apps.reading")}
          </p>
        )}
      </section>
      <AddDialog
        open={adding}
        busy={busy === "add"}
        notice={notice}
        defaultAddress={defaultAddress}
        onOpenChange={onAdding}
        onAdd={onAdd}
      />
      {shown && (
        <ShownKeyDialog shown={shown} onCopy={onCopy} onClose={onCloseShown} />
      )}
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
  port: AgentAccessPort;
  profiles: UserProfilePort;
  reader: string;
  locale: string;
  onCopy: (text: string) => void;
}) {
  const view = useExternalApplications(port, profiles, reader, locale, true);
  return (
    <ExternalApplications
      door={view.door}
      keys={view.keys}
      locale={locale}
      busy={view.busy}
      notice={view.notice}
      shown={view.shown}
      adding={view.adding}
      defaultAddress={configurationAddress(
        view.door.kind === "known" ? view.door.value : null,
      )}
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
 * change offered is turning the door off. */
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
export function DoorOffSettings({ port }: { port: AgentAccessPort }) {
  const { state, switchOff } = useDoorOff(port);
  return <DoorOffSignedOut state={state} onSwitchOff={switchOff} />;
}
