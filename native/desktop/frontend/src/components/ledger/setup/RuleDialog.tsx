import {
  isRuleClassification,
  RULE_CLASSIFICATIONS,
} from "../../../shell/ledgerContract";
import {
  ruleMayNameCategory,
  useLedgerClassifications,
} from "../../../shell/ledgerClassifications";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { TextEditor } from "@/components/editors/TextEditor";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Combobox, type ComboboxOption } from "@/components/ui/combobox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field, FieldLabel } from "@/components/ui/field";
import { Icon } from "@/components/ui/icon";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import type { LedgerPort } from "../../../shell/ledger";
import type { RuleSeed } from "../../../shell/ledgerCommands";
import { useLedgerLimits } from "../../../shell/ledgerLimits";
import { useRuleTrial } from "../../../shell/ledgerRuleTrial";
import type { LedgerRuleRowProjection } from "../../../shell/ledgerClassificationContract";
import type { StageEvent } from "../../../shell/ledgerStage";
import { useStrings } from "../../../shell/strings";
import { useVocabulary } from "../suggestions/SuggestionsProvider";
import { landingSettle, useWritePause, WriteHold } from "../WritePause";
import {
  categoryLabel,
  categoryOption,
  classificationLabel,
  vocabularyEmpty,
} from "../movements/movementWords";
import { descriptionWords, listOptions } from "../suggestions/setupSuggestions";
import { EditorField } from "./EditorField";
import { CallLine, ChoiceField, useSetupRead } from "./SetupParts";
import {
  patternWords,
  priorityAt,
  ruleOrder,
  rulePrefill,
  ruleStored,
  setupCall,
  wordsPattern,
  type SetupCall,
} from "./setupModel";
import { ruleName } from "./setupWords";
import type { LedgerTransactionReviewProjection } from "../../../shell/ledgerReadContract";
import type { LedgerPeriod } from "../../../shell/ledgerGrammar";

/** Where the dialog opens from: a selection or a group, a stored rule, or
 * nothing. */
export type RuleDialogTarget =
  | { kind: "seed"; seed: RuleSeed }
  | { kind: "rule"; rule: LedgerRuleRowProjection }
  | { kind: "new" };

let stagedRuleApplies = 0;

/** What the dialog starts from: the stored rule, or what the chosen
 * movements share. */
function firstValues(
  target: RuleDialogTarget,
  rows: ReadonlyMap<string, LedgerTransactionReviewProjection>,
) {
  if (target.kind === "rule") {
    const words = patternWords(target.rule.description_pattern);
    return {
      words: words ?? "",
      expression: words === null ? target.rule.description_pattern : "",
      advanced: words === null,
      classification: target.rule.classification,
      category: target.rule.category_id ?? "",
    };
  }
  const prefill =
    target.kind === "seed"
      ? rulePrefill(target.seed, rows)
      : { words: "", classification: null, categoryId: null };
  return {
    words: prefill.words,
    expression: "",
    advanced: false,
    classification:
      prefill.classification && isRuleClassification(prefill.classification)
        ? prefill.classification
        : "",
    category: prefill.categoryId ?? "",
  };
}

/**
 * Makes a rule, as a dialog over whatever is shown: it matches words in a
 * description, or an expression under Advanced, decides a classification
 * and a category, and runs at a place in the order. It says how many loaded
 * movements it would classify, and can stage running the rules on them.
 * Saving the rule is its own write; running the rules is staged like every
 * other change.
 */
export function RuleDialog({
  port,
  reader,
  target,
  rows,
  period,
  onStage,
  onSaved,
  onClose,
  onClosed,
}: {
  port: LedgerPort;
  reader: string | null;
  target: RuleDialogTarget;
  /** The period `rows` are of, which a staged run of the rules covers;
   * null where the page shows every period. */
  period: LedgerPeriod | null;
  /** The movements loaded on the page, or null where none are. */
  rows: readonly LedgerTransactionReviewProjection[] | null;
  onStage(event: StageEvent): void;
  /** The rule was saved, at `place` in the order the rules run, from 1. */
  onSaved(rule: LedgerRuleRowProjection, place: number): void;
  onClose(): void;
  /** Called as the dialog closes, to hand focus back to where it was
   * opened from. */
  onClosed?: () => void;
}) {
  const t = useStrings();
  const ids = useId();
  const heldWords = useMemo(() => rows && descriptionWords(rows), [rows]);
  const byId = useMemo(
    () =>
      new Map((rows ?? []).map((row) => [row.transaction.transaction_id, row])),
    [rows],
  );
  const [start] = useState(() => firstValues(target, byId));
  const { read } = useSetupRead(port, reader, "ledger.rule.list", {}, "rules");
  const rules = read?.kind === "done" ? read.result.rules : null;
  const [words, setWords] = useState(start.words);
  const [expression, setExpression] = useState(start.expression);
  const [advanced, setAdvanced] = useState(start.advanced);
  const [classification, setClassification] = useState(start.classification);
  const [category, setCategory] = useState(start.category);
  const ordered = useMemo(
    () =>
      ruleOrder(
        (rules ?? []).filter(
          (rule) =>
            target.kind !== "rule" || rule.rule_id !== target.rule.rule_id,
        ),
      ),
    [rules, target],
  );
  const [chosen, setPosition] = useState<number | null>(null);
  // A stored rule keeps its place, a new one goes last, until moved.
  const position =
    chosen ??
    (target.kind === "rule"
      ? Math.max(
          0,
          ruleOrder(rules ?? []).findIndex(
            (rule) => rule.rule_id === target.rule.rule_id,
          ),
        )
      : ordered.length);
  const [classifyNow, setClassifyNow] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<SetupCall<unknown> | null>(null);

  const pattern = advanced ? expression.trim() : wordsPattern(words);
  const trial = useRuleTrial(port, pattern, rows);
  const answered = trial.kind === "answer" && pattern !== "";
  const limits = useLedgerLimits();
  const refusedOutcome = answered ? trial.result.outcome : null;
  const patternRefusal =
    refusedOutcome === "invalid_pattern"
      ? t("desktop.ledger.rules.expression_unread")
      : refusedOutcome === "overrun"
        ? t("desktop.ledger.rules.expression_overrun")
        : refusedOutcome === "too_long"
          ? limits
            ? t("desktop.ledger.rules.expression_too_long", {
                max: limits.rule_pattern_max,
              })
            : t("desktop.ledger.rules.expression_unread")
          : null;
  const found =
    answered && rows && trial.result.outcome === "matched"
      ? trial.result
      : null;
  const hits = found?.hits ?? null;
  const matches = found?.pending ?? null;
  const vocabulary = useVocabulary();
  const categories = useMemo<ComboboxOption[]>(
    () => [
      { value: "", label: t("desktop.ledger.rules.no_category") },
      ...vocabulary.categoryFamilies.flatMap(([family, members]) =>
        members.map((member) => categoryOption(t, family, member)),
      ),
    ],
    [t, vocabulary],
  );
  const priority = priorityAt(ordered, position);
  const changesRule =
    target.kind === "rule" &&
    (pattern !== target.rule.description_pattern ||
      classification !== target.rule.classification ||
      (category || null) !== target.rule.category_id);
  // Drawn again once the backend has served what each classification takes.
  useLedgerClassifications();
  const takesCategory = ruleMayNameCategory(classification) === true;
  const { hold, held } = useWritePause();
  // A save the page settles after this dialog closed says nothing here.
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const ready =
    held === null &&
    rules !== null &&
    pattern !== "" &&
    answered &&
    trial.result.outcome === "matched" &&
    classification !== "" &&
    priority !== null &&
    !saving;

  const save = async () => {
    const decided = RULE_CLASSIFICATIONS.find(
      (value) => value === classification,
    );
    if (!ready || priority === null || !decided) return;
    setSaving(true);
    const sent = {
      description_pattern: pattern,
      classification: decided,
      category_id: takesCategory && category ? category : null,
      priority,
    };
    const call = await setupCall(port, "ledger.rule.add", sent, true);
    setSaving(false);
    setSaved(call);
    // Not seen to settle: every write waits for the page's re-read, and
    // this form never sends the same rule again on its own. The re-read
    // reads the rules: the rule stored as sent closes the dialog as a save
    // does; one not stored leaves the form to send again.
    if (call.kind === "unknown" || call.kind === "saved_unread") {
      const what = t("desktop.ledger.rules.title");
      let stored: LedgerRuleRowProjection | null = null;
      hold({
        what,
        outcome: call.kind,
        settle: landingSettle(t, what, async () => {
          const listed = await setupCall(port, "ledger.rule.list", {}, false);
          if (listed.kind !== "done") return null;
          stored =
            listed.result.rules.find((rule) => ruleStored([rule], sent)) ??
            null;
          return stored ? "saved" : "not_saved";
        }),
        onSettled: () => {
          if (!mounted.current) return;
          setSaved(null);
          if (stored) onSaved(stored, position + 1);
        },
      });
    }
    if (
      call.kind !== "done" ||
      call.result.outcome !== "added" ||
      !call.result.rule
    )
      return;
    if (classifyNow && matches && matches.length > 0) {
      stagedRuleApplies += 1;
      onStage({
        type: "stage_action",
        action: {
          id: `rule-apply-${stagedRuleApplies}`,
          kind: "rule_apply",
          reaffirm: false,
          period,
          transactionIds: matches,
        },
      });
    }
    onSaved(call.result.rule, position + 1);
  };

  const refusal = () => {
    if (saved?.kind !== "refused") return null;
    const code = (saved.detail as { validation_code?: string } | null)
      ?.validation_code;
    return code ? t(`desktop.ledger.rules.refusal.${code}`) : null;
  };
  const positionLabel = (at: number) =>
    at === 0
      ? t("desktop.ledger.rules.order_first")
      : t("desktop.ledger.rules.order_after", {
          rule: ruleName(t, ordered[at - 1]!),
        });

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        windowName="ledger-rule"
        className="ledger-rule-dialog w-dialog-lg"
        closeLabel={t("desktop.ledger.form.close")}
        aria-describedby={`${ids}-what`}
        onCloseAutoFocus={(event) => {
          if (!onClosed) return;
          event.preventDefault();
          onClosed();
        }}
      >
        <DialogHeader>
          <DialogTitle>
            {target.kind === "rule"
              ? t("desktop.ledger.rules.edit_title")
              : t("desktop.ledger.rules.new_title")}
          </DialogTitle>
          <DialogDescription id={`${ids}-what`}>
            {t("desktop.ledger.rules.what")}
          </DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-1 gap-3">
          <div className="flex items-center gap-2">
            <Switch
              id={`${ids}-advanced`}
              checked={advanced}
              onCheckedChange={(next) => {
                setAdvanced(next);
                if (next && expression === "")
                  setExpression(wordsPattern(words));
              }}
            />
            <Label htmlFor={`${ids}-advanced`}>
              {t("desktop.ledger.rules.advanced")}
            </Label>
          </div>
          {advanced ? (
            <EditorField
              label={t("desktop.ledger.rules.expression")}
              hint={t("desktop.ledger.rules.expression_hint")}
              error={patternRefusal}
            >
              {(control) => (
                <TextEditor
                  id={control.id}
                  value={expression}
                  onChange={setExpression}
                  invalid={control.invalid}
                  describedBy={control.describedBy}
                  mono
                  required
                />
              )}
            </EditorField>
          ) : (
            <EditorField
              label={t("desktop.ledger.rules.words")}
              hint={t("desktop.ledger.rules.words_hint")}
              error={patternRefusal}
            >
              {(control) => (
                <TextEditor
                  id={control.id}
                  value={words}
                  onChange={setWords}
                  invalid={control.invalid}
                  describedBy={control.describedBy}
                  suggestions={heldWords && listOptions(heldWords, words, " ")}
                  required
                  autoFocus
                />
              )}
            </EditorField>
          )}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <ChoiceField
              label={t("desktop.ledger.rules.classification")}
              value={classification}
              onValue={setClassification}
              placeholder={t("desktop.ledger.form.choose")}
              options={RULE_CLASSIFICATIONS.map((value) => ({
                value,
                label: classificationLabel(t, value),
              }))}
              className="ledger-rule-classification"
            />
            <Field className="ledger-rule-category">
              <FieldLabel htmlFor={`${ids}-category`}>
                {t("desktop.ledger.rules.category")}
              </FieldLabel>
              <Combobox
                label={t("desktop.ledger.rules.category")}
                value={takesCategory ? category : ""}
                options={categories}
                emptyLabel={vocabularyEmpty(
                  t,
                  vocabulary,
                  t("desktop.ledger.classify.no_category_match"),
                  vocabulary.categories.length,
                )}
                placeholder={t("desktop.ledger.classify.search_category")}
                onCommit={(value) => setCategory(value)}
              >
                <Button
                  id={`${ids}-category`}
                  type="button"
                  variant="outline"
                  disabled={!takesCategory}
                  className="justify-between"
                >
                  <span className="min-w-0 truncate">
                    {takesCategory && category
                      ? categoryLabel(t, category)
                      : t("desktop.ledger.rules.no_category")}
                  </span>
                  <Icon name="chevronDown" size="xs" />
                </Button>
              </Combobox>
            </Field>
          </div>
          <ChoiceField
            label={t("desktop.ledger.rules.order")}
            value={String(position)}
            onValue={(value) => setPosition(Number(value))}
            options={Array.from({ length: ordered.length + 1 }, (_, at) => ({
              value: String(at),
              label: positionLabel(at),
            }))}
            className="ledger-rule-order"
          />
          {priority === null && (
            <Alert tone="warning" icon={<Icon name="alert" />}>
              {t("desktop.ledger.rules.order_full")}
            </Alert>
          )}
          {changesRule && (
            <Alert icon={<Icon name="info" />}>
              {t("desktop.ledger.rules.adds_new")}
            </Alert>
          )}
          <div className="ledger-rule-matches flex flex-wrap items-center gap-3 rounded-md bg-accent px-3 py-2">
            <span className="tabular-nums" aria-live="polite">
              {matches === null || hits === null
                ? t("desktop.ledger.rules.matches_unknown")
                : t("desktop.ledger.rules.matches_split", {
                    count: hits.length,
                    pending: matches.length,
                  })}
            </span>
            <span className="flex items-center gap-2">
              <Checkbox
                id={`${ids}-now`}
                checked={classifyNow}
                disabled={!matches?.length}
                onChange={(event) => setClassifyNow(event.target.checked)}
              />
              <Label htmlFor={`${ids}-now`}>
                {t("desktop.ledger.rules.classify_now")}
              </Label>
            </span>
          </div>
          {trial.kind === "failed" && pattern !== "" && (
            <Alert
              tone="warning"
              role="alert"
              icon={<Icon name="unknown" />}
              className="ledger-rule-trial-failed"
            >
              <span>{t("desktop.ledger.rules.trial_failed")}</span>{" "}
              <Button variant="ghost" onClick={trial.retry}>
                {t("desktop.ledger.rules.trial_retry")}
              </Button>
            </Alert>
          )}
          <CallLine call={saved} refusal={refusal} />
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            {t("desktop.ledger.form.cancel")}
          </Button>
          <WriteHold>
            <Button
              aria-disabled={!ready || undefined}
              onClick={() => void save()}
              className="ledger-rule-save"
            >
              {saving
                ? t("desktop.ledger.form.saving")
                : t("desktop.ledger.rules.save")}
            </Button>
          </WriteHold>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
