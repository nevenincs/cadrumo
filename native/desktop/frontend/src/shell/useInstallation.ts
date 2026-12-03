import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type {
  FormValue,
  InstallationActOfferV1,
  InstallationCatalogue,
  InstallationFieldV1,
  InstallationOutcome,
  InstallationResultDoorV1,
} from "./installationContract";
import type {
  InstallationActAnswer,
  InstallationPickedFile,
  InstallationPort,
} from "./installationHostContract";
import { useSettingsGuard } from "./SettingsContext";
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
  chosen: InstallationActOfferV1 | null;
  values: Record<string, FormValue>;
  files: Record<string, InstallationPickedFile>;
  fileFailures: ReadonlySet<string>;
  passphrase: string;
  copy: string;
  stage: InstallationStage;
};

const emptyForm = (): Form => ({
  chosen: null,
  values: {},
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

/** One sessionless installation visit, mounted above the task surface. A
 * refused close can replace its portal without replacing this controller. */
export function useInstallation(
  installation: InstallationPort | null,
  language: string,
  visit: number | null,
  navigation: SettingsNavigation | null = null,
  catalogueVisit: number | null = visit,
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
  const [form, setForm] = useState<Form>(emptyForm);
  const live = useRef(form);
  live.current = form;
  const [formScope, setFormScope] = useState(scope);
  if (formScope !== scope) {
    setFormScope(scope);
    live.current = emptyForm();
    setForm(live.current);
    ++revision.current;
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
  const update = (patch: Partial<Form>) => {
    // Effects and navigation consult the very same state before React commits.
    live.current = { ...live.current, ...patch };
    setForm(live.current);
  };
  const canLeave = () => !protectedStage(live.current.stage);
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
  const deferLanguage =
    protectedStage(form.stage) || form.stage.kind === "preview";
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
        if (
          protectedStage(live.current.stage) ||
          live.current.stage.kind === "preview"
        ) {
          setReading(false);
          return;
        }
        loaded.current = { scope: catalogueScope, language };
        setCatalogue({ kind: "ready", catalogue: served });
        const chosen = live.current.chosen;
        if (chosen) {
          const translated = served.families
            .flatMap((family) => family.acts)
            .find((offer) => offer.act === chosen.act);
          if (translated) update({ chosen: translated });
        }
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
          ? catalogue.catalogue.families
              .flatMap((family) =>
                family.acts.map((offer) => ({
                  id: `installation:${offer.act}`,
                  section: "installation" as const,
                  label: offer.label,
                  context: [
                    catalogue.catalogue.words.title,
                    family.label,
                    offer.summary,
                  ],
                  aliases: [],
                  order: 0,
                })),
              )
              .map((item, order) => ({ ...item, order }))
          : [],
    }),
    [catalogue, reading, catalogueFailed],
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
  const choose = (offer: InstallationActOfferV1) => {
    if (visit === null || !canLeave()) return false;
    ++revision.current;
    update({ ...emptyForm(), chosen: offer, values: initialValues(offer) });
    return true;
  };
  const selectAct = (act: string) => {
    const known = catalogueRef.current;
    const offer =
      known.kind === "ready"
        ? known.catalogue.families
            .flatMap((family) => family.acts)
            .find((offer) => offer.act === act)
        : null;
    return offer ? choose(offer) : false;
  };
  const answered = (answer: InstallationActAnswer) => {
    if (answer.kind === "handover") {
      update({
        passphrase: "",
        copy: "",
        stage: { kind: "handover", code: answer.recoveryCode },
      });
      return;
    }
    const outcome = answer.outcome;
    update({
      ...(outcome.stage !== "preview" ? { passphrase: "" } : {}),
      stage:
        outcome.stage === "preview"
          ? { kind: "preview", outcome }
          : { kind: "settled", outcome },
    });
  };
  const runOffer = (
    offer: InstallationActOfferV1,
    values: Record<string, FormValue>,
    confirmed: boolean,
  ) => {
    if (!installation || visit === null || !canLeave()) return;
    const known = catalogueRef.current;
    if (known.kind !== "ready") return;
    const expectedRevision = ++revision.current;
    const passphrase = live.current.passphrase;
    update({ stage: { kind: "running" } });
    installation
      .run({
        act: offer.act,
        confirmed,
        handsOver: offer.delivers_secret,
        language: known.catalogue.language,
        document: {
          form: JSON.stringify(chosenValues(offer, values)),
          passphrase: offer.takes_passphrase ? passphrase : "",
        },
      })
      .then(
        (answer) => {
          if (current(scope, expectedRevision)) answered(answer);
        },
        () => {
          if (current(scope, expectedRevision))
            update({ passphrase: "", stage: { kind: "failed" } });
        },
      );
  };
  const run = (confirmed = false) => {
    const held = live.current;
    if (held.chosen) runOffer(held.chosen, held.values, confirmed);
  };
  const readBack = (accepted: boolean) => {
    if (
      !installation ||
      visit === null ||
      live.current.stage.kind !== "handover"
    )
      return;
    const expectedRevision = ++revision.current;
    const copy = accepted ? live.current.copy : null;
    update({ copy: "", stage: { kind: "running" } });
    installation.readBack(copy).then(
      (answer) => {
        if (current(scope, expectedRevision)) answered(answer);
      },
      () => {
        if (current(scope, expectedRevision))
          update({ stage: { kind: "failed" } });
      },
    );
  };
  const pick = (field: InstallationFieldV1, folder = false) => {
    const known = catalogueRef.current;
    if (
      !installation ||
      known.kind !== "ready" ||
      visit === null ||
      !canLeave()
    )
      return;
    const expectedRevision = revision.current;
    const fileFailures = new Set(live.current.fileFailures);
    fileFailures.delete(field.name);
    update({ fileFailures });
    const picking = folder
      ? installation.pickFolder()
      : installation.pickFile(
          known.catalogue.words.file_filter,
          field.file_kinds.length > 0 ? field.file_kinds : null,
        );
    picking.then(
      (picked) => {
        if (!picked || !current(scope, expectedRevision) || !canLeave()) return;
        update({
          files: { ...live.current.files, [field.name]: picked },
          values: { ...live.current.values, [field.name]: picked.path },
        });
      },
      () => {
        if (current(scope, expectedRevision) && canLeave())
          update({
            fileFailures: new Set([...live.current.fileFailures, field.name]),
          });
      },
    );
  };
  const openDoor = (door: InstallationResultDoorV1) => {
    if (!installation || !canLeave()) return;
    if (door.kind === "reveal_logs") {
      const expectedRevision = revision.current;
      void installation.revealLogs().catch(() => {
        if (current(scope, expectedRevision))
          update({ stage: { kind: "failed" } });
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
    if (!offer || !choose(offer)) return;
    if (
      offer.reads_only &&
      !offer.takes_passphrase &&
      offer.fields.every((field) => !field.required)
    )
      runOffer(offer, initialValues(offer), false);
  };
  const back = (): "blocked" | "catalogue" | "close" => {
    if (!canLeave()) return "blocked";
    if (!live.current.chosen) return "close";
    ++revision.current;
    update(emptyForm());
    return "catalogue";
  };
  return {
    ...form,
    catalogue,
    catalogueFailed,
    words: catalogue.kind === "ready" ? catalogue.catalogue.words : null,
    busy: form.stage.kind === "running",
    canLeave,
    choose,
    selectAct,
    run,
    readBack,
    pick,
    openDoor,
    back,
    changeValue: (name: string, value: FormValue) => {
      if (canLeave())
        update({ values: { ...live.current.values, [name]: value } });
    },
    setPassphrase: (passphrase: string) => {
      if (canLeave()) update({ passphrase });
    },
    setCopy: (copy: string) => {
      if (live.current.stage.kind === "handover") update({ copy });
    },
    cancelPreview: () => {
      if (live.current.stage.kind === "preview")
        update({ passphrase: "", stage: { kind: "form" } });
    },
  };
}

export type InstallationController = ReturnType<typeof useInstallation>;
