import { useEffect, useMemo, useRef, useState } from "react";
import { LanguageSelect, type LanguageControl } from "./LanguageSelect";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Command,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogTitle,
} from "@/components/ui/dialog";
import { Icon } from "@/components/ui/icon";
import { Kbd } from "@/components/ui/kbd";
import { Spinner } from "@/components/ui/spinner";
import type { IconName } from "@/components/ui/icon";
import type { DocsResultKind, DocsSearchResult } from "../ipc/docsBridge";
import type {
  LedgerSearchHitV1,
  LedgerSearchResultV1,
} from "../shell/ledgerSearch";
import { formatDayFigures } from "../shared/dateFormats";
import { formatAmount } from "../shared/numbers";
import type {
  ModeloDeclarationsSearchHitV1,
  ModeloDeclarationsSearchResultV1,
} from "../shell/modeloContract/modeloDeclarations";
import { primaryChord, scoreAction, type Action } from "../shell/actions";
import { failureCode } from "../errors";
import { useStrings } from "../shell/strings";

/** Docs search provider; null until the documentation can answer queries. */
export type DocsSearch =
  ((query: string) => Promise<DocsSearchResult[]>) | null;

/** Declarations search provider; null where the window has no profile to
 * search. */
export type DeclarationsSearch =
  ((query: string) => Promise<ModeloDeclarationsSearchResultV1>) | null;

/** Ledger records search provider; null where the window has no Ledger or
 * no profile to search. */
export type LedgerSearch =
  ((query: string) => Promise<LedgerSearchResultV1>) | null;

/** What a pasted `cadrumo:` link offers: the one entry that opens it, or,
 * with no `open`, the reason it cannot. */
export type PastedLink = {
  readonly label: string;
  readonly open: (() => void) | null;
};

// Result kinds the shell names; an unknown kind shows without a label.
const KIND_LABELS: Record<string, string> = {
  concept: "desktop.palette.kind_term",
  casilla: "desktop.palette.kind_casilla",
  cli: "desktop.palette.kind_cli",
};

// Documentation results are grouped by kind: terms, casillas, pages, and the
// command-line reference last, because a person searching the window for a
// name or a number is after their records or the guide, not a terminal
// command whose example happens to contain it. The docs search's own
// ranking holds within each group.
const KIND_ORDER = ["concept", "casilla", "page", "cli"];
const kindOrder = (kind: DocsResultKind) => {
  const at = KIND_ORDER.indexOf(kind);
  return at === -1 ? KIND_ORDER.length : at;
};

// A ledger hit's kind: the word on its badge and its icon.
const LEDGER_KIND: Record<
  LedgerSearchHitV1["kind"],
  { label: string; icon: IconName }
> = {
  movement: { label: "desktop.palette.kind_movement", icon: "ledger" },
  invoice: { label: "desktop.palette.kind_invoice", icon: "page" },
  document: { label: "desktop.palette.kind_document", icon: "fileArchive" },
};

const SEARCH_DEBOUNCE_MS = 120;
const MIN_QUERY = 2;
// While a query also searches the documentation, only the best few actions
// share the list with its results. Untyped, every action is listed.
const ACTIONS_WHEN_SEARCHING = 6;
// Documentation yields the list to the actions: only its best few results
// are shown while searching.
const DOCS_WHEN_SEARCHING = 5;

/**
 * A search the backend answers beside the documentation's: debounced, a newer
 * query superseding an older one, and an answer kept only for the query and
 * provider that produced it. A failed search says why, apart from "no
 * matches".
 */
function useServedSearch<Hit>(
  query: string,
  active: boolean,
  provider: ((query: string) => Promise<{ hits: Hit[] }>) | null,
): { hits: Hit[]; failure: string | null } {
  const [answer, setAnswer] = useState<{
    query: string;
    source: unknown;
    hits: Hit[];
    failure: string | null;
  } | null>(null);
  useEffect(() => {
    if (!active || !provider) return;
    let current = true;
    const timer = window.setTimeout(() => {
      const identity = { query, source: provider };
      provider(query)
        .then(
          (result) =>
            current &&
            setAnswer({ ...identity, hits: result.hits, failure: null }),
        )
        .catch(
          (error: unknown) =>
            current &&
            setAnswer({ ...identity, hits: [], failure: failureCode(error) }),
        );
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [query, active, provider]);
  const held =
    active && answer?.query === query && answer.source === provider
      ? answer
      : null;
  return { hits: held?.hits ?? [], failure: held?.failure ?? null };
}

function Highlighted({
  text,
  ranges,
}: {
  text: string;
  ranges: DocsSearchResult["ranges"];
}) {
  const parts: { text: string; mark: boolean }[] = [];
  let at = 0;
  for (const [start, end] of [...ranges].sort((x, y) => x[0] - y[0])) {
    if (start < at || end <= start || end > text.length) continue;
    if (start > at) parts.push({ text: text.slice(at, start), mark: false });
    parts.push({ text: text.slice(start, end), mark: true });
    at = end;
  }
  if (at < text.length) parts.push({ text: text.slice(at), mark: false });
  return (
    <>
      {parts.map((part, index) =>
        part.mark ? (
          <mark
            key={index}
            className="bg-transparent font-semibold text-foreground underline decoration-ring underline-offset-2"
          >
            {part.text}
          </mark>
        ) : (
          <span key={index}>{part.text}</span>
        ),
      )}
    </>
  );
}

const ROW_ICON = "text-faint in-data-[selected=true]:text-brand";

// One palette for the whole window: shell actions plus documentation search.
// It is a modal dialog over a command list: focus stays in the input, the
// arrow keys move the choice, Enter runs it, and closing it returns focus to
// where it was opened from.
export function CommandPalette({
  actions,
  searchDocs,
  openDoc,
  searchDeclarations = null,
  openDeclarationHit,
  searchLedger = null,
  openLedgerHit,
  close,
  fallbackFocus,
  language,
  pastedLink,
}: {
  actions: readonly Action[];
  language?: LanguageControl;
  /** Reads a query as a `cadrumo:` link; null for any other text. */
  pastedLink?: (text: string) => PastedLink | null;
  searchDocs: DocsSearch;
  openDoc: (url: string) => void;
  searchDeclarations?: DeclarationsSearch;
  /** Opens the local work a hit names, or the Declaraciones list at its
   * row. */
  openDeclarationHit?: (hit: ModeloDeclarationsSearchHitV1) => void;
  searchLedger?: LedgerSearch;
  /** Opens the movement, invoice or document a hit names in the Libro. */
  openLedgerHit?: (hit: LedgerSearchHitV1) => void;
  close: () => void;
  /** Where focus goes when what the palette was opened from is gone. */
  fallbackFocus?: () => void;
}) {
  const t = useStrings();
  const locale = t.locale ?? "en";
  // Closing returns focus to where the palette was opened from, which may be
  // the documentation frame.
  const [returnTo] = useState(() => document.activeElement);
  // What was chosen. It runs once the palette has closed and focus is back
  // where it came from, exactly as its chord would have run there; where the
  // action then moves focus, it stays.
  const chosen = useRef<(() => void) | null>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [docs, setDocs] = useState<{
    state: "searching" | "done" | "unavailable";
    results: DocsSearchResult[];
    query: string;
    source: DocsSearch;
  } | null>(null);
  const trimmed = query.trim();
  // A pasted link is the whole answer: neither actions nor the
  // documentation are searched for it.
  const pasted = useMemo(
    () => (trimmed && pastedLink ? pastedLink(trimmed) : null),
    [trimmed, pastedLink],
  );
  const searching =
    pasted === null && trimmed.length >= MIN_QUERY && searchDocs !== null;

  // Debounced; a newer query supersedes an older one.
  useEffect(() => {
    if (!searching || !searchDocs) return;
    let current = true;
    const timer = window.setTimeout(() => {
      const identity = { query: trimmed, source: searchDocs };
      setDocs({ ...identity, state: "searching", results: [] });
      searchDocs(trimmed)
        .then(
          (results) =>
            current && setDocs({ ...identity, state: "done", results }),
        )
        .catch(
          () =>
            current &&
            setDocs({ ...identity, state: "unavailable", results: [] }),
        );
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [trimmed, searching, searchDocs]);
  // The declarations and ledger searches run beside the documentation's. An
  // unavailable provider hides its section; a failed search says why beside
  // the list, apart from "no matches".
  const searchingRecords = pasted === null && trimmed.length >= MIN_QUERY;
  const declarations = useServedSearch(
    trimmed,
    searchingRecords &&
      searchDeclarations !== null &&
      openDeclarationHit !== undefined,
    searchDeclarations,
  );
  const hits = declarations.hits;
  const declarationsFailure = declarations.failure;
  const ledger = useServedSearch(
    trimmed,
    searchingRecords && searchLedger !== null && openLedgerHit !== undefined,
    searchLedger,
  );
  const ledgerHits = ledger.hits;

  // A completed answer belongs to the query and provider that produced it,
  // including the debounce interval before the next request starts.
  const currentDocs =
    docs?.query === trimmed && docs.source === searchDocs ? docs : null;

  const matched = useMemo(() => {
    if (pasted) return [];
    const ranked = actions
      .filter(
        (action) =>
          !action.hidden &&
          (!action.quiet || trimmed) &&
          (!action.enabled || action.enabled()),
      )
      .map((action) => [action, scoreAction(action, query)] as const)
      .filter(([, score]) => score > 0)
      .sort((x, y) => y[1] - x[1])
      .map(([action]) => action);
    return trimmed ? ranked.slice(0, ACTIONS_WHEN_SEARCHING) : ranked;
  }, [actions, query, trimmed, pasted]);
  const found = useMemo(
    () =>
      searching && currentDocs?.state === "done"
        ? currentDocs.results
            .map((result, rank) => ({ result, rank }))
            .sort(
              (x, y) =>
                kindOrder(x.result.kind) - kindOrder(y.result.kind) ||
                x.rank - y.rank,
            )
            .map(({ result }) => result)
            .slice(0, DOCS_WHEN_SEARCHING)
        : [],
    [searching, currentDocs],
  );

  const run = (action: () => void) => {
    chosen.current = action;
    close();
  };
  const kindLabel = (kind: DocsResultKind) => {
    const key = KIND_LABELS[kind];
    return key ? t(key) : null;
  };

  // What the list cannot show as rows is said beside it, outside the listbox:
  // a listbox holds options and nothing else.
  const nothingFound =
    searching &&
    found.length === 0 &&
    hits.length === 0 &&
    ledgerHits.length === 0;
  const awaited =
    nothingFound &&
    currentDocs?.state !== "done" &&
    currentDocs?.state !== "unavailable";
  const note = nothingFound
    ? currentDocs?.state === "unavailable"
      ? t("desktop.palette.unavailable")
      : currentDocs?.state === "done"
        ? t("desktop.palette.no_results", { query: trimmed })
        : t("desktop.palette.searching")
    : !searching && matched.length === 0 && pasted === null
      ? t(
          trimmed && searchDocs === null
            ? "desktop.palette.unavailable"
            : "desktop.palette.type_to_search",
        )
      : null;

  return (
    <Dialog open onOpenChange={(open) => !open && close()}>
      <DialogContent
        presentation="layer"
        placement="top"
        // The palette never holds a navigation: what is chosen in it is
        // a navigation of its own, run once it has closed.
        modalLayer={false}
        className="palette flex w-palette flex-col gap-0 overflow-hidden rounded-2xl p-0"
        aria-describedby={undefined}
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          searchInput.current?.focus();
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          // The palette takes a moment to leave. Focus already put somewhere
          // in that moment, by a surface opened straight after it, is left
          // there: taking it back would leave that surface open and unheld.
          const held = document.activeElement;
          const moved =
            held !== null &&
            held !== document.body &&
            held.closest(".palette") === null;
          if (moved) {
            // Nothing to return.
          } else if (returnTo instanceof HTMLElement && returnTo.isConnected)
            returnTo.focus();
          else fallbackFocus?.();
          const action = chosen.current;
          chosen.current = null;
          action?.();
        }}
      >
        <DialogTitle className="sr-only">
          {t("desktop.palette.label")}
        </DialogTitle>
        {language && (
          <div className="border-b px-4 py-3">
            <LanguageSelect {...language} />
          </div>
        )}
        <Command
          shouldFilter={false}
          loop
          label={t("desktop.palette.label")}
          className="max-h-palette-max"
        >
          <CommandInput
            ref={searchInput}
            value={query}
            onValueChange={setQuery}
            placeholder={t("desktop.palette.placeholder")}
            aria-label={t("desktop.palette.placeholder")}
          >
            {/* The key that closes it is also the control that does. */}
            <DialogClose asChild>
              <Button
                variant="ghost"
                size="xs"
                className="min-w-control-xs px-1"
              >
                <span className="sr-only">{t("desktop.palette.close")}</span>
                <Kbd>Esc</Kbd>
              </Button>
            </DialogClose>
          </CommandInput>
          {declarationsFailure !== null && (
            <p
              className="palette-note flex shrink-0 items-center gap-2 px-4 py-2.5 text-muted-foreground"
              role="alert"
            >
              {t("desktop.palette.declarations_failed", {
                code: declarationsFailure,
              })}
            </p>
          )}
          {ledger.failure !== null && (
            <p
              className="palette-note flex shrink-0 items-center gap-2 px-4 py-2.5 text-muted-foreground"
              role="alert"
            >
              {t("desktop.palette.ledger_failed", { code: ledger.failure })}
            </p>
          )}
          {note && (
            <p
              className="palette-note flex shrink-0 items-center gap-2 px-4 py-2.5 text-muted-foreground"
              role="status"
            >
              {awaited && <Spinner className="size-icon-xs" />}
              {note}
            </p>
          )}
          <CommandList
            hidden={
              found.length +
                matched.length +
                hits.length +
                ledgerHits.length ===
                0 && pasted === null
            }
          >
            <div className="palette-results grid gap-1">
              {pasted && (
                <section>
                  <CommandGroup heading={t("desktop.palette.actions")}>
                    <CommandItem
                      value="link"
                      disabled={pasted.open === null}
                      onSelect={() => pasted.open && run(pasted.open)}
                    >
                      <Icon
                        name={pasted.open ? "link" : "refused"}
                        size="md"
                        className={ROW_ICON}
                      />
                      <span className="palette-title min-w-0 flex-1 truncate font-medium">
                        {pasted.label}
                      </span>
                    </CommandItem>
                  </CommandGroup>
                </section>
              )}
              {hits.length > 0 && openDeclarationHit && (
                <section>
                  <CommandGroup
                    heading={t("workspace.declarations.destination.overview")}
                  >
                    {hits.map((hit) => (
                      <CommandItem
                        key={hit.row_key}
                        value={`declaration:${hit.row_key}`}
                        onSelect={() => run(() => openDeclarationHit(hit))}
                      >
                        <Icon name="page" size="md" className={ROW_ICON} />
                        <span className="grid min-w-0 flex-1 gap-0.5">
                          <span className="palette-title truncate font-medium">
                            {hit.title_words}
                            {hit.period_words && ` · ${hit.period_words}`}
                          </span>
                          <span className="truncate text-xs text-muted-foreground">
                            {hit.state_words}
                          </span>
                        </span>
                      </CommandItem>
                    ))}
                  </CommandGroup>
                </section>
              )}
              {ledgerHits.length > 0 && openLedgerHit && (
                <section>
                  <CommandGroup heading={t("navigation.view.ledger.label")}>
                    {ledgerHits.map((hit) => (
                      <CommandItem
                        key={`${hit.kind}:${hit.record_id}`}
                        value={`ledger:${hit.kind}:${hit.record_id}`}
                        onSelect={() => run(() => openLedgerHit(hit))}
                      >
                        <Icon
                          name={LEDGER_KIND[hit.kind].icon}
                          size="md"
                          className={ROW_ICON}
                        />
                        <span className="grid min-w-0 flex-1 gap-0.5">
                          <span className="palette-title flex items-baseline gap-2 font-medium">
                            <span className="truncate">{hit.title}</span>
                            <Badge>{t(LEDGER_KIND[hit.kind].label)}</Badge>
                          </span>
                          <span className="truncate text-xs text-muted-foreground">
                            {[
                              hit.detail,
                              hit.day && formatDayFigures(locale, hit.day),
                              hit.amount &&
                                formatAmount(locale, hit.amount, {
                                  currency: hit.currency ?? undefined,
                                }),
                            ]
                              .filter(Boolean)
                              .join(" · ")}
                          </span>
                        </span>
                      </CommandItem>
                    ))}
                  </CommandGroup>
                </section>
              )}
              {[
                {
                  heading: "desktop.palette.actions",
                  actions: matched.filter(
                    ({ group }) => group !== "development",
                  ),
                },
                {
                  heading: "desktop.settings.section_development",
                  actions: matched.filter(
                    ({ group }) => group === "development",
                  ),
                },
              ].map(
                ({ heading, actions }) =>
                  actions.length > 0 && (
                    <section key={heading}>
                      <CommandGroup heading={t(heading)}>
                        {actions.map((action) => (
                          <CommandItem
                            key={action.id}
                            value={`action:${action.id}`}
                            onSelect={() => run(action.choose ?? action.run)}
                          >
                            <Icon
                              name={action.icon}
                              size="md"
                              className={ROW_ICON}
                            />
                            <span className="flex min-w-0 flex-1 items-baseline gap-2">
                              <span className="palette-title min-w-0 truncate font-medium">
                                {action.label}
                              </span>
                              {action.context && (
                                <span className="palette-context truncate text-xs text-muted-foreground">
                                  {action.context}
                                </span>
                              )}
                            </span>
                            {primaryChord(action) && (
                              <Kbd className="palette-chord">
                                {primaryChord(action)}
                              </Kbd>
                            )}
                          </CommandItem>
                        ))}
                      </CommandGroup>
                    </section>
                  ),
              )}
              {/* While a query searches the documentation its section is
                  always present, results or not, so the list does not
                  reshuffle as the answer arrives. */}
              {searching && (
                <section>
                  {found.length > 0 && (
                    <CommandGroup heading={t("desktop.palette.documentation")}>
                      {found.map((result, index) => (
                        <CommandItem
                          key={`${result.url}#${index}`}
                          value={`doc:${index}:${result.url}`}
                          onSelect={() => run(() => openDoc(result.url))}
                        >
                          <Icon
                            name={result.kind === "page" ? "page" : "term"}
                            size="md"
                            className={ROW_ICON}
                          />
                          <span className="grid min-w-0 flex-1 gap-0.5">
                            <span className="palette-title flex items-baseline gap-2 font-medium">
                              <span className="truncate">{result.title}</span>
                              {kindLabel(result.kind) && (
                                <Badge>{kindLabel(result.kind)}</Badge>
                              )}
                            </span>
                            {result.crumb && (
                              <span className="truncate text-xs text-muted-foreground">
                                {result.crumb}
                              </span>
                            )}
                            {result.excerpt && (
                              <span className="truncate text-sm text-muted-foreground">
                                <Highlighted
                                  text={result.excerpt}
                                  ranges={result.ranges}
                                />
                              </span>
                            )}
                          </span>
                        </CommandItem>
                      ))}
                    </CommandGroup>
                  )}
                </section>
              )}
            </div>
          </CommandList>
        </Command>
      </DialogContent>
    </Dialog>
  );
}
