import { useId } from "react";
import { identity } from "virtual:desktop-content";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Field, FieldLabel } from "@/components/ui/field";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Icon } from "@/components/ui/icon";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@/components/ui/segmented-control";
import { LanguageSelect, type LanguageControl } from "../LanguageSelect";
import {
  TERMINAL_FONT_SIZES,
  resetTypography,
  type Prefs,
} from "../../shell/layout";
import { versionLine, type AboutState } from "../../shell/about";
import { terminalFontPx } from "../../shell/metrics";
import { useStrings } from "../../shell/strings";

import { formatPercent } from "../../shared/numbers";

function Choice<T extends string>({
  item,
  label,
  value,
  options,
  onChange,
}: {
  item: string;
  label: string;
  value: T;
  options: readonly (readonly [T, string])[];
  onChange: (value: T) => void;
}) {
  const id = useId();
  return (
    <Field>
      <FieldLabel id={id}>{label}</FieldLabel>
      <SegmentedControl
        data-settings-item={item}
        tabIndex={-1}
        aria-labelledby={id}
        value={value}
        className="h-auto flex-wrap"
        onValueChange={(next) => {
          const chosen = options.find(([key]) => key === next);
          if (chosen) onChange(chosen[0]);
        }}
      >
        {options.map(([key, text]) => (
          <SegmentedControlItem
            data-settings-item={`${item}:${key}`}
            key={key}
            value={key}
            className="h-auto min-h-control-sm py-1 whitespace-normal wrap-anywhere"
          >
            {text}
          </SegmentedControlItem>
        ))}
      </SegmentedControl>
    </Field>
  );
}

function PreferenceMenu<T extends string>({
  item,
  label,
  value,
  options,
  onChange,
}: {
  item: string;
  label: string;
  value: T;
  options: readonly (readonly [T, string])[];
  onChange: (value: T) => void;
}) {
  const id = useId();
  return (
    <Field>
      <FieldLabel id={id} htmlFor={`${id}-trigger`}>
        {label}
      </FieldLabel>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            id={`${id}-trigger`}
            data-settings-item={item}
            aria-labelledby={id}
            aria-describedby={`${id}-value`}
            variant="outline"
            className="h-auto min-h-control-md min-w-0 justify-between py-1 text-start whitespace-normal"
          >
            <span id={`${id}-value`} className="min-w-0 wrap-anywhere">
              {options.find(([key]) => key === value)?.[1]}
            </span>
            <Icon
              name="chevronDown"
              size="xs"
              className="text-muted-foreground"
            />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent
          align="start"
          aria-labelledby={id}
          className="w-(--radix-dropdown-menu-trigger-width) min-w-0"
        >
          <DropdownMenuRadioGroup
            value={value}
            onValueChange={(next) => {
              const chosen = options.find(([key]) => key === next);
              if (chosen) onChange(chosen[0]);
            }}
          >
            {options.map(([key, text]) => (
              <DropdownMenuRadioItem key={key} value={key} closeOnSelect>
                <span className="min-w-0 wrap-anywhere">{text}</span>
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
        </DropdownMenuContent>
      </DropdownMenu>
    </Field>
  );
}

function FontChoice({
  prefs,
  setPrefs,
}: {
  prefs: Prefs;
  setPrefs: (prefs: Prefs) => void;
}) {
  const t = useStrings();
  return (
    <>
      <PreferenceMenu
        item="app-font"
        label={t("desktop.settings.app_font")}
        value={prefs.uiFont}
        options={[
          ["default", t("desktop.settings.font_default")],
          ["system", t("desktop.settings.font_system")],
          ["serif", t("desktop.settings.font_serif")],
          ["mono", t("desktop.settings.font_mono")],
        ]}
        onChange={(uiFont) => setPrefs({ ...prefs, uiFont })}
      />
      <PreferenceMenu
        item="app-text-size"
        label={t("desktop.settings.app_text_size")}
        value={prefs.uiScale}
        options={(["100", "112.5", "125", "150"] as const).map((scale) => [
          scale,
          formatPercent(t.locale ?? "en", scale, {
            unit: "points",
            maxFraction: 1,
          }),
        ])}
        onChange={(uiScale) => setPrefs({ ...prefs, uiScale })}
      />
      <div className="grid gap-2 rounded-md border border-border bg-muted p-3 wrap-anywhere">
        <h3 className="text-lg font-medium">{t("desktop.settings.preview")}</h3>
        <p>{t("desktop.settings.preview_text")}</p>
      </div>
      <Button
        data-settings-item="reset-typography"
        variant="outline"
        className="h-auto min-h-control-md max-w-full justify-self-start text-left whitespace-normal wrap-anywhere"
        onClick={() => setPrefs(resetTypography(prefs))}
      >
        {t("desktop.settings.reset_typography")}
      </Button>
    </>
  );
}

export type PreferenceSectionProps = {
  prefs: Prefs;
  setPrefs: (prefs: Prefs) => void;
  language: LanguageControl;
  onReset: () => void;
  about?: { state: AboutState | null; onOpen: () => void };
};

export function PreferenceSections({
  section,
  prefs,
  setPrefs,
  language,
  onReset,
  about,
}: PreferenceSectionProps & { section: string }) {
  const t = useStrings();
  if (section === "appearance")
    return (
      <>
        <Choice
          item="theme"
          label={t("desktop.settings.theme")}
          value={prefs.appearance}
          options={[
            ["follow", t("desktop.settings.follow_system")],
            ["light", t("desktop.settings.light")],
            ["dark", t("desktop.settings.dark")],
          ]}
          onChange={(appearance) => setPrefs({ ...prefs, appearance })}
        />
        <FontChoice prefs={prefs} setPrefs={setPrefs} />
        <section className="grid gap-3 border-t border-border pt-4">
          <h3 className="text-base font-semibold">
            {t("desktop.settings.section_terminals")}
          </h3>
          <Choice
            item="terminal-colors"
            label={t("desktop.settings.terminals")}
            value={prefs.terminals}
            options={[
              ["match", t("desktop.settings.match_appearance")],
              ["dark", t("desktop.settings.always_dark")],
            ]}
            onChange={(terminals) => setPrefs({ ...prefs, terminals })}
          />
          <Choice
            item="terminal-text-size"
            label={t("desktop.settings.terminal_text")}
            value={prefs.fontSize}
            options={TERMINAL_FONT_SIZES.map(
              (step) =>
                [step, String(Math.round(terminalFontPx(step)))] as const,
            )}
            onChange={(fontSize) => setPrefs({ ...prefs, fontSize })}
          />
        </section>
      </>
    );
  if (section === "language")
    return (
      <>
        <div
          data-settings-item="language"
          tabIndex={-1}
          className="outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <LanguageSelect {...language} />
        </div>
        <p className="text-sm text-muted-foreground">
          {t("desktop.settings.language_help")}
        </p>
      </>
    );
  if (section !== "workspace") return null;
  return (
    <>
      <Button
        data-settings-item="reset-layout"
        variant="outline"
        className="h-auto min-h-control-md max-w-full justify-self-start text-left whitespace-normal wrap-anywhere"
        onClick={onReset}
      >
        {t("desktop.settings.reset_layout")}
      </Button>
      {about && (
        <Button
          variant="ghost"
          size="sm"
          data-about-open
          data-settings-item="about"
          className="h-auto min-h-control-sm min-w-0 justify-between gap-2 py-1 text-left whitespace-normal"
          title={t("desktop.about.settings_hint")}
          onClick={about.onOpen}
        >
          <span className="min-w-0 wrap-anywhere">
            {t("desktop.about.version_row", {
              version:
                (about.state?.status === "ready"
                  ? versionLine(about.state.info)
                  : null) ?? identity.version,
            })}
          </span>
          {about.state?.status === "ready" &&
            about.state.info.build_type === "debug" && (
              <Badge variant="warning">{t("desktop.about.debug_badge")}</Badge>
            )}
        </Button>
      )}
    </>
  );
}
