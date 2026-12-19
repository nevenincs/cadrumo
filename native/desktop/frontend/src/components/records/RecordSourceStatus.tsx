import { useState, type ReactNode } from "react";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { Spinner } from "@/components/ui/spinner";
import type { LogSourceStates } from "@/ipc/contract";
import { labelled } from "@/shell/compose";
import { useStrings } from "@/shell/strings";

type Said = {
  key: string;
  words: string;
  tone: "neutral" | "warning" | "danger";
  className: string;
  source?: string;
  icon: "unplug" | "alert";
  action?: ReactNode;
};

const RANK = { neutral: 0, warning: 1, danger: 2 } as const;

/**
 * How the log's sources stand, as a chip in the log's toolbar whose panel
 * says it: the host out of reach, the log interrupted, a source's file
 * missing or unreadable, records it refused. The toolbar keeps the chip's
 * place while all is well, so neither the toolbar nor the records move when
 * a state comes or goes.
 */
export function RecordSourceStatus({
  sourceStates,
  loading,
  interrupted,
  sourceLabel,
  onRetry,
}: {
  sourceStates: LogSourceStates | "unavailable" | null;
  /** Records arrived before the sources' states did. */
  loading: boolean;
  interrupted: boolean;
  sourceLabel: (source: string) => string;
  onRetry?: () => void;
}) {
  const t = useStrings();
  const [open, setOpen] = useState(false);
  const said: Said[] = [];
  if (sourceStates === "unavailable")
    said.push({
      key: "unavailable",
      words: t("desktop.host.unavailable"),
      tone: "neutral",
      className: "source-banner state-unavailable",
      icon: "unplug",
      action: onRetry && (
        <Button
          size="xs"
          variant="outline"
          onClick={() => {
            setOpen(false);
            onRetry();
          }}
        >
          {t("desktop.logs.reconnect")}
        </Button>
      ),
    });
  if (interrupted)
    said.push({
      key: "interrupted",
      words: t("desktop.logs.interrupted"),
      tone: "warning",
      className: "",
      icon: "alert",
    });
  const states =
    sourceStates && sourceStates !== "unavailable"
      ? Object.entries(sourceStates)
      : [];
  for (const [source, state] of states) {
    if (state.kind === "missing")
      said.push({
        key: `missing:${source}`,
        source,
        words: labelled(
          t,
          sourceLabel(source),
          t("desktop.logs.state_missing_detail"),
        ),
        tone: "warning",
        className: "source-banner state-missing",
        icon: "alert",
      });
    else if (state.kind === "unreadable")
      said.push({
        key: `unreadable:${source}`,
        source,
        words: labelled(
          t,
          sourceLabel(source),
          state.detail
            ? labelled(t, t("desktop.logs.state_unreadable"), state.detail)
            : t("desktop.logs.state_unreadable"),
        ),
        tone: "danger",
        className: "source-banner state-unreadable",
        icon: "alert",
      });
  }
  for (const [source, state] of states)
    if (state.rejected > 0)
      said.push({
        key: `rejected:${source}`,
        source,
        words: labelled(
          t,
          sourceLabel(source),
          t("desktop.logs.rejected", { count: state.rejected }),
        ),
        tone: "warning",
        className: "source-banner state-rejected",
        icon: "alert",
      });
  const tone = said.reduce<Said["tone"]>(
    (worst, item) => (RANK[item.tone] > RANK[worst] ? item.tone : worst),
    "neutral",
  );
  const name = said.map((item) => item.words).join(" · ");
  return (
    <div className="log-source-status flex size-control-sm shrink-0 items-center justify-center">
      {/* Always present, so a state that arrives is heard. */}
      <span role="status" className="sr-only">
        {loading ? t("desktop.logs.loading") : name}
      </span>
      {said.length === 0 ? (
        loading && <Spinner className="size-icon-xs" />
      ) : (
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <Button
              variant="ghost"
              size="icon-sm"
              className="log-source-chip data-[tone=danger]:text-destructive data-[tone=warning]:text-warning"
              data-tone={tone}
              aria-label={name}
              title={name}
            >
              <Icon name={said[0]?.icon ?? "alert"} />
            </Button>
          </PopoverTrigger>
          <PopoverContent
            align="end"
            aria-label={name}
            className="grid w-settings max-w-palette-max gap-2 p-2"
          >
            {said.map((item) => (
              <Alert
                key={item.key}
                data-source={item.source}
                tone={item.tone}
                role="group"
                className={item.className || undefined}
                icon={<Icon name={item.icon} />}
              >
                <AlertTitle className="font-normal">{item.words}</AlertTitle>
                {item.action && <div className="pt-1">{item.action}</div>}
              </Alert>
            ))}
          </PopoverContent>
        </Popover>
      )}
    </div>
  );
}
