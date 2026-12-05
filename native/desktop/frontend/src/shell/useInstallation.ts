import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type {
  FormValue,
  InstallationAct,
  InstallationActOfferV1,
  InstallationCatalogue,
  InstallationFieldV1,
  InstallationOutcome,
  InstallationResultDoorV1,
  InstallationSettingsSection,
} from "./installationContract";
import type {
  InstallationActAnswer,
  InstallationPickedFile,
  InstallationPort,
} from "./installationHostContract";
import { useSettingsGuard } from "./SettingsContext";
import {
  installationOffersDoor,
  installationUserOffers,
  installationWords,
  isInstallationUserSection,
} from "./installationPresentation";
import type { Translate } from "./strings";
import type {
  SettingsNavigation,
  SettingsSearchSource,
} from "./settingsNavigation";

export type InstallationStage =
  | { kind: "form" }
  | { kind: "running" }
  | { kind: "preview"; outcome: InstallationOutcome }
  | { kind: "handover"; code: string }
  | { kind: "settled"; outcome: InstallationOutcome }
  | { kind: "failed" };

type Catalogue =
  | { kind: "idle" | "loading" | "failed" | "unavailable" }
  | { kind: "ready"; catalogue: InstallationCatalogue };

type Form = {
  section: InstallationSettingsSection;
  values: Record<string, FormValue>;
  files: Record<string, InstallationPickedFile>;
  fileFailures: ReadonlySet<string>;
  passphrase: string;
  copy: string;
  stage: InstallationStage;
};

const emptyForm = (offer: InstallationActOfferV1): Form => ({
  section: offer.settings_section,
  values: initialValues(offer),
  files: {},
  fileFailures: new Set(),
  passphrase: "",
  copy: "",
  stage: { kind: "form" },
});

function initialValues(
  offer: InstallationActOfferV1,
): Record<string, FormValue> {
  return Object.fromEntries(
    offer.fields.map((field) => [
      field.name,
      field.kind === "boolean"
        ? field.default === true
        : field.default === null
          ? ""
          : String(field.default),
    ]),
  );
}

function chosenValues(
  offer: InstallationActOfferV1,
  values: Record<string, FormValue>,
) {
  const sent = { ...values };
  for (const field of offer.fields)
    if (field.kind === "choice" && !field.empty_choice && !sent[field.name])
      sent[field.name] = field.choices[0]?.value ?? "";
  return sent;
}

const protectedStage = (stage: InstallationStage) =>
  stage.kind === "running" || stage.kind === "handover";

type Forms = ReadonlyMap<InstallationAct, Form>;

const defersLanguage = (forms: Forms) =>
  [...forms.values()].some(
    ({ stage }) => protectedStage(stage) || stage.kind === "preview",
  );

/** One sessionless installation visit, mounted above the task surface. A
 * refused close can replace its portal without replacing this controller. */
export function useInstallation(
  installation: InstallationPort | null,
  language: string,
  visit: number | null,
  navigation: SettingsNavigation | null = null,
  catalogueVisit: number | null = visit,
  section: InstallationSettingsSection | null = null,
  t?: Translate,
) {
  const scope = useMemo(() => ({ installation, visit }), [installation, visit]);
  const currentScope = useRef(scope);
  currentScope.current = scope;
  const catalogueScope = useMemo(
    () => ({ installation, visit: catalogueVisit }),
    [installation, catalogueVisit],
  );
  const currentCatalogueScope = useRef(catalogueScope);
  currentCatalogueScope.current = catalogueScope;
  const mounted = useRef(true);
  const revision = useRef(0);
  const [forms, setForms] = useState<Forms>(() => new Map());
  const live = useRef(forms);
  live.current = forms;
  const [formScope, setFormScope] = useState(scope);
  const [formSection, setFormSection] = useState(section);
  if (formScope !== scope || formSection !== section) {
    setFormScope(scope);
    setFormSection(section);
    // Result links can submit in the destination section as it mounts.
    const retained =
      formScope === scope
        ? new Map([...forms].filter(([, form]) => form.section === section))
        : new Map<InstallationAct, Form>();
    if (![...retained.values()].some(({ stage }) => protectedStage(stage)))
      ++revision.current;
    live.current = retained;
    setForms(retained);
  }
  const [catalogue, setCatalogue] = useState<Catalogue>({ kind: "idle" });
  const catalogueRef = useRef(catalogue);
  catalogueRef.current = catalogue;
  const [reading, setReading] = useState(false);
  const [catalogueFailed, setCatalogueFailed] = useState(false);
  const loaded = useRef<{
    scope: typeof catalogueScope;
    language: string;
  } | null>(null);
  const formFor = (offer: InstallationActOfferV1) =>
    live.current.get(offer.act) ?? emptyForm(offer);
  const update = (offer: InstallationActOfferV1, patch: Partial<Form>) => {
    const next = new Map(live.current);
    next.set(offer.act, {
      ...formFor(offer),
      ...(section === "development" ? { section } : {}),
      ...patch,
    });
    live.current = next;
    setForms(next);
  };
  const canLeave = () =>
    ![...live.current.values()].some(({ stage }) => protectedStage(stage));
  const canEdit = (offer: InstallationActOfferV1) =>
    canLeave() && formFor(offer).stage.kind !== "preview";
  useSettingsGuard(navigation, "installation", canLeave);

  useLayoutEffect(() => {
    mounted.current = true;
    ++revision.current;
    return () => {
      mounted.current = false;
    };
  }, [scope]);

  // Keep the served operation language through preview, execution and code
  // handover. A locale change refreshes public wording after settlement.
  const deferLanguage = defersLanguage(forms);
  useEffect(() => {
    if (!installation) {
      setCatalogue({ kind: "unavailable" });
      setReading(false);
      setCatalogueFailed(false);
      return;
    }
    if (
      deferLanguage ||
      (catalogueVisit === null &&
        (catalogueRef.current.kind !== "ready" ||
          catalogueRef.current.catalogue.language === language))
    ) {
      setReading(false);
      if (catalogueRef.current.kind === "loading")
        setCatalogue({ kind: "idle" });
      return;
    }
    if (
      loaded.current?.scope === catalogueScope &&
      loaded.current.language === language
    )
      return;
    let current = true;
    setReading(true);
    setCatalogueFailed(false);
    if (catalogueRef.current.kind !== "ready")
      setCatalogue({ kind: "loading" });
    installation.catalogue(language).then(
      (served) => {
        if (!current || currentCatalogueScope.current !== catalogueScope)
          return;
        if (defersLanguage(live.current)) {
          setReading(false);
          return;
        }
        loaded.current = { scope: catalogueScope, language };
        setCatalogue({ kind: "ready", catalogue: served });
        setReading(false);
      },
      () => {
        if (!current || currentCatalogueScope.current !== catalogueScope)
          return;
        if (catalogueRef.current.kind !== "ready")
          setCatalogue({ kind: "failed" });
        setCatalogueFailed(true);
        setReading(false);
      },
    );
    return () => {
      current = false;
    };
  }, [installation, language, catalogueVisit, catalogueScope, deferLanguage]);

  const source = useMemo(
    (): SettingsSearchSource => ({
      owner: "installation.catalogue",
      reader: null,
      state: reading
        ? "loading"
        : catalogueFailed
          ? "failed"
          : catalogue.kind === "ready"
            ? "ready"
            : catalogue.kind,
      items:
        catalogue.kind === "ready"
          ? installationUserOffers(
              catalogue.catalogue.families.flatMap((family) => family.acts),
            ).map((offer, order) => {
              const words = t ? installationWords(offer, t) : null;
              return {
                id: `installation:${offer.act}`,
                section: offer.settings_section,
                label: words?.label ?? offer.label,
                context: [words?.help ?? offer.summary],
                aliases: [],
                order,
              };
            })
          : [],
    }),
    [catalogue, reading, catalogueFailed, t],
  );
  useLayoutEffect(
    () => (installation ? navigation?.registerSource(source) : undefined),
    [navigation, source, installation],
  );

  const current = (expectedScope: typeof scope, expectedRevision: number) =>
    mounted.current &&
    currentScope.current === expectedScope &&
    revision.current === expectedRevision &&
    expectedScope.visit !== null;
  const answered = (
    offer: InstallationActOfferV1,
    answer: InstallationActAnswer,
  ) => {
    if (answer.kind === "handover") {
      update(offer, {
        passphrase: "",
        copy: "",
        stage: { kind: "handover", code: answer.recoveryCode },
      });
      return;
    }
    const outcome = answer.outcome;
    update(offer, {
      ...(outcome.stage !== "preview" ? { passphrase: "" } : {}),
      stage:
        outcome.stage === "preview"
          ? { kind: "preview", outcome }
          : { kind: "settled", outcome },
    });
  };
  const run = (offer: InstallationActOfferV1, confirmed = false) => {
    if (!installation || visit === null || !canLeave()) return;
    const known = catalogueRef.current;
    if (known.kind !== "ready") return;
    const form = formFor(offer);
    if ((form.stage.kind === "preview") !== confirmed) return;
    if (offer.takes_passphrase && !form.passphrase) return;
    const expectedRevision = ++revision.current;
    update(offer, { stage: { kind: "running" } });
    installation
      .run({
        act: offer.act,
        confirmed,
        handsOver: offer.delivers_secret,
        language: known.catalogue.language,
        document: {
          form: JSON.stringify(chosenValues(offer, form.values)),
          passphrase: offer.takes_passphrase ? form.passphrase : "",
        },
      })
      .then(
        (answer) => {
          if (current(scope, expectedRevision)) answered(offer, answer);
        },
        () => {
          if (current(scope, expectedRevision))
            update(offer, { passphrase: "", stage: { kind: "failed" } });
        },
      );
  };
  const readBack = (offer: InstallationActOfferV1, accepted: boolean) => {
    const form = formFor(offer);
    if (!installation || visit === null || form.stage.kind !== "handover")
      return;
    const expectedRevision = ++revision.current;
    update(offer, { copy: "", stage: { kind: "running" } });
    installation.readBack(accepted ? form.copy : null).then(
      (answer) => {
        if (current(scope, expectedRevision)) answered(offer, answer);
      },
      () => {
        if (current(scope, expectedRevision))
          update(offer, { stage: { kind: "failed" } });
      },
    );
  };
  const pick = (
    offer: InstallationActOfferV1,
    field: InstallationFieldV1,
    folder = false,
  ) => {
    const known = catalogueRef.current;
    if (
      !installation ||
      known.kind !== "ready" ||
      visit === null ||
      !canEdit(offer)
    )
      return;
    const expectedRevision = ++revision.current;
    const fileFailures = new Set(formFor(offer).fileFailures);
    fileFailures.delete(field.name);
    update(offer, { fileFailures });
    const picking = folder
      ? installation.pickFolder()
      : installation.pickFile(
          known.catalogue.words.file_filter,
          field.file_kinds.length > 0 ? field.file_kinds : null,
        );
    picking.then(
      (picked) => {
        if (!picked || !current(scope, expectedRevision) || !canEdit(offer))
          return;
        const form = formFor(offer);
        update(offer, {
          files: { ...form.files, [field.name]: picked },
          values: { ...form.values, [field.name]: picked.path },
        });
      },
      () => {
        if (current(scope, expectedRevision) && canEdit(offer))
          update(offer, {
            fileFailures: new Set([...formFor(offer).fileFailures, field.name]),
          });
      },
    );
  };
  const openDoor = (
    source: InstallationActOfferV1,
    door: InstallationResultDoorV1,
  ) => {
    if (
      !installation ||
      !canLeave() ||
      !installationOffersDoor(door, section === "development")
    )
      return;
    if (door.kind === "reveal_logs") {
      const expectedRevision = revision.current;
      void installation.revealLogs().catch(() => {
        if (current(scope, expectedRevision))
          update(source, { stage: { kind: "failed" } });
      });
      return;
    }
    const known = catalogueRef.current;
    const offer =
      known.kind === "ready"
        ? known.catalogue.families
            .flatMap((family) => family.acts)
            .find((offer) => offer.act === door.act)
        : null;
    if (!offer) return;
    if (
      navigation &&
      section !== "development" &&
      isInstallationUserSection(offer.settings_section) &&
      offer.settings_section !== section &&
      !navigation.select({
        section: offer.settings_section,
        item: `installation:${offer.act}`,
      })
    )
      return;
    if (
      offer.reads_only &&
      !offer.takes_passphrase &&
      offer.fields.every((field) => !field.required)
    )
      run(offer);
  };

  return {
    catalogue,
    catalogueFailed,
    words: catalogue.kind === "ready" ? catalogue.catalogue.words : null,
    formFor,
    blocked: !canLeave(),
    run,
    readBack,
    pick,
    openDoor,
    changeValue: (
      offer: InstallationActOfferV1,
      name: string,
      value: FormValue,
    ) => {
      if (canEdit(offer))
        update(offer, { values: { ...formFor(offer).values, [name]: value } });
    },
    setPassphrase: (offer: InstallationActOfferV1, passphrase: string) => {
      if (canEdit(offer)) update(offer, { passphrase });
    },
    setCopy: (offer: InstallationActOfferV1, copy: string) => {
      if (formFor(offer).stage.kind === "handover") update(offer, { copy });
    },
    cancelPreview: (offer: InstallationActOfferV1) => {
      if (canLeave() && formFor(offer).stage.kind === "preview")
        update(offer, { passphrase: "", stage: { kind: "form" } });
    },
  };
}

export type InstallationController = ReturnType<typeof useInstallation>;
