use super::*;
use crate::window_fixtures::window_fixture;

const PROFILE_ID: &str = "11111111-1111-4111-8111-111111111111";

fn definition(id: &str) -> Definition {
    admitted(id).unwrap()
}
fn object(value: Value) -> Map<String, Value> {
    value.as_object().unwrap().clone()
}
fn hex(digit: char) -> String {
    digit.to_string().repeat(64)
}

#[test]
fn the_window_names_no_profile_and_no_edit_amounts_in_a_plain_payload() {
    for (id, payload) in [
        ("modelo.work.list", json!({"profile_id":"another"})),
        ("modelo.quickfile", json!({"bucket_id":"another"})),
        ("modelo.edit.preflight", json!({"work_unit_id":hex('a')})),
        ("modelo.edit.apply", json!({})),
    ] {
        assert_eq!(
            admit_fields(definition(id), &object(payload.clone()))
                .unwrap_err()
                .code,
            "invalid",
            "{id} {payload}"
        );
    }
    assert!(admit_fields(definition("modelo.work.list"), &object(json!({}))).is_ok());
}

#[test]
fn the_subject_is_the_one_the_contract_declares() {
    let unit = hex('a');
    let cases = [
        (
            "modelo.work.list",
            json!({}),
            None,
            Ok(format!("profile:{PROFILE_ID}")),
        ),
        (
            "modelo.work.form",
            json!({"work_unit_id":unit}),
            None,
            Ok(unit.clone()),
        ),
        (
            "modelo.work.discard",
            json!({"baseline":{"work_unit_id":unit}}),
            None,
            Ok(unit.clone()),
        ),
        (
            "modelo.work.m303_attestation",
            json!({"work_unit_id":null}),
            None,
            Ok(format!("profile:{PROFILE_ID}")),
        ),
        (
            "modelo.work.m303_attestation",
            json!({"work_unit_id":unit}),
            None,
            Ok(unit.clone()),
        ),
        (
            "modelo.export",
            json!({"calculation_revision_id":"r"}),
            Some(unit.as_str()),
            Ok(unit.clone()),
        ),
        // A stored record's work unit comes from the window, and only there.
        ("modelo.export", json!({}), None, Err("invalid")),
        (
            "modelo.export",
            json!({}),
            Some("not-a-unit"),
            Err("invalid"),
        ),
        (
            "modelo.work.list",
            json!({}),
            Some(unit.as_str()),
            Err("invalid"),
        ),
        ("modelo.work.form", json!({}), None, Err("invalid")),
        (
            "modelo.work.form",
            json!({"work_unit_id":" "}),
            None,
            Err("invalid"),
        ),
        (
            "modelo.work.discard",
            json!({"baseline":7}),
            None,
            Err("invalid"),
        ),
    ];
    for (id, payload, work_unit, expected) in cases {
        let found = subject(
            definition(id),
            PROFILE_ID,
            &object(payload.clone()),
            work_unit,
        )
        .map_err(|failure| failure.code);
        assert_eq!(found, expected, "{id} {payload}");
    }
}

#[test]
fn the_profile_is_filled_only_where_the_request_names_it() {
    let unit = hex('b');
    let (request, subject) = plain_submission(
        definition("modelo.work.calculate"),
        PROFILE_ID,
        Wiped(json!({"work_unit_id":unit, "actor":"desktop"})),
        None,
    )
    .unwrap();
    assert_eq!(subject, unit);
    assert!(request.0["payload"].get("profile_id").is_none());
    assert_eq!(request.0["action"], "operation_submit");
    assert_eq!(request.0["subject_ref"], unit);
    let (request, _) = plain_submission(
        definition("modelo.work.list"),
        PROFILE_ID,
        Wiped(json!({})),
        None,
    )
    .unwrap();
    assert_eq!(request.0["payload"]["profile_id"], PROFILE_ID);
    let refused = plain_submission(
        definition("modelo.work.rename"),
        PROFILE_ID,
        Wiped(json!({"work_unit_id":unit, "label":"a".repeat(relay::PAYLOAD_LIMIT)})),
        None,
    )
    .unwrap_err();
    assert_eq!(refused.code, "too_large");
}

#[test]
fn every_request_field_that_names_a_file_takes_a_token() {
    let contracts = admitted::tests::contracts();
    for (id, facts) in contracts["operations"].as_object().unwrap() {
        let shipped: Vec<(&str, &str)> = facts["file_fields"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(field, shape)| (field.as_str(), shape.as_str().unwrap()))
            .collect();
        let mut host: Vec<(&str, &str)> = PATH_FIELDS
            .iter()
            .filter(|field| field.definition == id)
            .map(|field| {
                let shape = match field.shape {
                    Shape::One => "one",
                    Shape::Optional => "optional",
                };
                (field.field, shape)
            })
            .collect();
        host.sort_unstable();
        assert_eq!(host, shipped, "{id}");
    }
    for field in PATH_FIELDS {
        assert!(admitted(field.definition).is_some(), "{}", field.definition);
        let writes = matches!(field.file, FileUse::Write(formats) if !formats.is_empty());
        assert!(
            writes || matches!(field.file, FileUse::Read(_)) || field.definition == EXPORT,
            "{} {} names how it is written",
            field.definition,
            field.field
        );
    }
}

/// A scratch folder with one file of each kind the purposes read.
fn scratch(name: &str) -> std::path::PathBuf {
    let root = std::env::temp_dir().join(format!(
        "cadrumo-modelo-tokens-{name}-{}",
        std::process::id()
    ));
    let _ = std::fs::remove_dir_all(&root);
    std::fs::create_dir_all(&root).unwrap();
    for file in ["justificante.pdf", "review.zip", "review.sig"] {
        std::fs::write(root.join(file), b"x").unwrap();
    }
    root
}
fn token(files: &Files, identity: &Value, purpose: Purpose, path: std::path::PathBuf) -> Value {
    let picks =
        serde_json::to_value(files.issue_all(identity, purpose, vec![path]).unwrap()).unwrap();
    picks["files"][0]["token"].clone()
}
fn saved(files: &Files, identity: &Value, format: Format, path: std::path::PathBuf) -> Value {
    let picks = serde_json::to_value(
        files
            .issue_save(identity, Purpose::ModeloExport, format.extension(), path)
            .unwrap(),
    )
    .unwrap();
    picks["files"][0]["token"].clone()
}

#[test]
fn file_tokens_become_paths_only_where_the_definition_reads_or_writes_a_file() {
    let root = scratch("substitute");
    let files = Files::default();
    let session = json!({"session_id":"one"});
    let text = |path: std::path::PathBuf| json!(path.to_str().unwrap());
    let justificante = token(
        &files,
        &session,
        Purpose::ModeloEvidence,
        root.join("justificante.pdf"),
    );
    let package = token(
        &files,
        &session,
        Purpose::ModeloPackage,
        root.join("review.zip"),
    );
    let signature = token(
        &files,
        &session,
        Purpose::ModeloSignature,
        root.join("review.sig"),
    );
    let out_sig = saved(&files, &session, Format::Sig, root.join("counter.sig"));
    let fichero = saved(&files, &session, Format::Boe, root.join("modelo-303.boe"));
    let dictionary = saved(&files, &session, Format::Xml, root.join("modelo-200.xml"));
    let text_file = saved(&files, &session, Format::Csv, root.join("modelo-303.csv"));
    let report = saved(&files, &session, Format::Pdf, root.join("report.pdf"));
    let sheet = saved(&files, &session, Format::Xlsx, root.join("review.xlsx"));

    let mut import = object(json!({"work_unit_id":hex('a'), "source_path":justificante}));
    substitute(
        &files,
        &session,
        definition("modelo.filing_record.import"),
        &mut import,
    )
    .unwrap();
    assert_eq!(import["source_path"], text(root.join("justificante.pdf")));
    let mut unattached = object(json!({"source_path":null}));
    substitute(
        &files,
        &session,
        definition("modelo.filing_record.import"),
        &mut unattached,
    )
    .unwrap();
    assert_eq!(unattached["source_path"], Value::Null);

    let mut sign = object(json!({"package":package, "signature":signature, "output":out_sig}));
    substitute(
        &files,
        &session,
        definition("modelo.review_package.counter_sign"),
        &mut sign,
    )
    .unwrap();
    assert_eq!(sign["package"], text(root.join("review.zip")));
    assert_eq!(sign["signature"], text(root.join("review.sig")));
    assert_eq!(sign["output"], text(root.join("counter.sig")));

    let mut export = object(json!({"calculation_revision_id":"r", "output_path":fichero}));
    substitute(&files, &session, definition("modelo.export"), &mut export).unwrap();
    assert_eq!(export["output_path"], text(root.join("modelo-303.boe")));
    let mut xml = object(json!({"output_path":dictionary, "artefact":"fichero_boe"}));
    substitute(&files, &session, definition("modelo.export"), &mut xml).unwrap();
    assert_eq!(xml["output_path"], text(root.join("modelo-200.xml")));
    let mut quickfile = object(json!({"output_path":fichero.clone()}));
    substitute(
        &files,
        &session,
        definition("modelo.quickfile"),
        &mut quickfile,
    )
    .unwrap();
    assert_eq!(quickfile["output_path"], text(root.join("modelo-303.boe")));
    let mut pdf = object(json!({"output_path":report, "artefact":"calculation_report_pdf"}));
    substitute(&files, &session, definition("modelo.export"), &mut pdf).unwrap();
    assert_eq!(pdf["output_path"], text(root.join("report.pdf")));
    let mut review = object(json!({"calculation_revision_id":"r", "output_path":sheet.clone()}));
    substitute(
        &files,
        &session,
        definition("export.calculation-review-xlsx"),
        &mut review,
    )
    .unwrap();
    assert_eq!(review["output_path"], text(root.join("review.xlsx")));

    for (id, payload) in [
        // A path, not a token.
        (
            "modelo.reconcile.import",
            json!({"source_path":root.join("justificante.pdf").to_str().unwrap()}),
        ),
        // A token picked for another purpose.
        (
            "modelo.review_package.sign",
            json!({"package":signature.clone(), "output":out_sig.clone()}),
        ),
        // A file to read where one is written, and the other way round.
        (
            "modelo.review_package.sign",
            json!({"package":package.clone(), "output":package.clone()}),
        ),
        (
            "modelo.reconcile.import",
            json!({"source_path":fichero.clone()}),
        ),
        // Saved as a format the field does not take.
        (
            "modelo.spreadsheet.export",
            json!({"output_path":fichero.clone()}),
        ),
        // The spreadsheet for review is written by its own definition only.
        (
            "modelo.export",
            json!({"output_path":sheet.clone(), "artefact":"calculation_review_xlsx"}),
        ),
        (
            "export.calculation-review-xlsx",
            json!({"output_path":fichero.clone()}),
        ),
        (
            "modelo.export",
            json!({"output_path":fichero.clone(), "artefact":"unknown"}),
        ),
        // A filing file is the layout's own: never another kind of file.
        ("modelo.export", json!({"output_path":text_file.clone()})),
        ("modelo.quickfile", json!({"output_path":text_file.clone()})),
        // Not a file at all.
        ("modelo.work.report_verify", json!({"source_path":7})),
    ] {
        let mut payload = object(payload);
        assert_eq!(
            substitute(&files, &session, definition(id), &mut payload)
                .unwrap_err()
                .code,
            "invalid",
            "{id} {payload:?}"
        );
    }
    std::fs::remove_dir_all(root).unwrap();
}

fn edit_input(bucket: &str, work_unit: &str) -> String {
    json!({"input_version":2, "submission":{"edit_contract_version":1,
        "baseline":{"bucket_id":bucket, "work_unit_id":work_unit, "baseline_id":hex('e')},
        "mutation_family":"scalar", "scalar_intents":[{"value":"1234.56"}]}})
    .to_string()
}

#[test]
fn an_edits_amounts_come_only_as_a_raw_input_for_this_profiles_baseline() {
    let unit = hex('a');
    let body = InvokeBody::Raw(edit_input(PROFILE_ID, &unit).into_bytes());
    let (input, work_unit) = financial_body(&body, PROFILE_ID).unwrap();
    assert_eq!(work_unit, unit);
    assert_eq!(
        input.0["submission"]["scalar_intents"][0]["value"],
        "1234.56"
    );
    assert_eq!(format!("{input:?}"), "Wiped(..)", "it never prints");
    let request = financial_submission("modelo.edit.preflight", &work_unit, input).unwrap();
    assert_eq!(
        request.0["action"], "operation_financial_submit",
        "the operand never travels as a plain payload"
    );
    assert_eq!(request.0["definition_id"], "modelo.edit.preflight");
    assert_eq!(request.0["subject_ref"], unit);
    assert!(request.0.get("payload").is_none());
    assert_eq!(
        request.0["input"]["submission"]["baseline"]["bucket_id"],
        PROFILE_ID
    );
    let mut with_profile: Value = serde_json::from_str(&edit_input(PROFILE_ID, &unit)).unwrap();
    with_profile["profile_id"] = json!(PROFILE_ID);
    let mut versionless: Value = serde_json::from_str(&edit_input(PROFILE_ID, &unit)).unwrap();
    versionless.as_object_mut().unwrap().remove("input_version");
    for refused in [
        InvokeBody::Json(serde_json::from_str(&edit_input(PROFILE_ID, &unit)).unwrap()),
        InvokeBody::Raw(edit_input("22222222-2222-4222-8222-222222222222", &unit).into_bytes()),
        InvokeBody::Raw(edit_input(PROFILE_ID, "short").into_bytes()),
        InvokeBody::Raw(with_profile.to_string().into_bytes()),
        InvokeBody::Raw(versionless.to_string().into_bytes()),
        InvokeBody::Raw(b"[]".to_vec()),
        InvokeBody::Raw(vec![b' '; relay::PAYLOAD_LIMIT + 1]),
    ] {
        assert_eq!(
            financial_body(&refused, PROFILE_ID).unwrap_err().code,
            "invalid"
        );
    }
    let mut large: Value = serde_json::from_str(&edit_input(PROFILE_ID, &unit)).unwrap();
    large["submission"]["scalar_intents"][0]["value"] = json!("1".repeat(person::REQUEST_LIMIT));
    assert_eq!(
        financial_submission("modelo.edit.apply", &unit, Wiped(large))
            .unwrap_err()
            .code,
        "too_large"
    );
}

#[test]
fn a_real_baseline_is_admitted_whole_for_preflight_renewal_and_apply() {
    for name in [
        "modelo/modelo-303-1T-en.json",
        "modelo/modelo-347-0A-en.json",
    ] {
        let read: Value = serde_json::from_str(&window_fixture(name)).unwrap();
        let baseline = read["admitted_baseline"].clone();
        let unit = baseline["work_unit_id"].as_str().unwrap().to_owned();
        let profile = baseline["bucket_id"].as_str().unwrap().to_owned();
        let input = json!({"input_version":2, "submission":{"edit_contract_version":1,
            "baseline":baseline, "mutation_family":"scalar",
            "scalar_intents":[{"value":"1234.56"}]}})
        .to_string();
        for edit in ["modelo.edit.preflight", "modelo.edit.apply"] {
            let body = InvokeBody::Raw(input.clone().into_bytes());
            let (operand, work_unit) = financial_body(&body, &profile).unwrap();
            assert_eq!(work_unit, unit);
            let request = financial_submission(edit, &work_unit, operand).unwrap();
            assert_eq!(request.0["input"]["submission"]["baseline"], baseline);
        }
        let (request, subject) = plain_submission(
            definition("modelo.edit.renew"),
            &profile,
            Wiped(json!({"baseline":baseline, "output_language":"en"})),
            None,
        )
        .unwrap();
        assert_eq!(subject, unit);
        assert_eq!(request.0["payload"]["baseline"], baseline);
    }
}

/// Puts every file a document names under one of the host's path keys back
/// in `folder`, as the worker named it before the host reduced it.
fn placed(value: &mut Value, folder: &str, named: &mut usize) {
    match value {
        Value::Object(fields) => {
            for (key, field) in fields.iter_mut() {
                match field {
                    Value::String(text) if RESULT_PATH_KEYS.contains(&key.as_str()) => {
                        *text = format!(r"{folder}\{text}");
                        *named += 1;
                    }
                    other => placed(other, folder, named),
                }
            }
        }
        Value::Array(items) => items
            .iter_mut()
            .for_each(|item| placed(item, folder, named)),
        _ => {}
    }
}

/// The generated write envelopes equal what the host hands the window, up to
/// the opaque ids the generator names stably because a run mints them afresh,
/// such as calculation revisions, the baselines and events derived from them,
/// and stored answers' revisions: each is named by what its own row states,
/// and the same name wherever the id recurs. The window treats every such id
/// as opaque. This compares the host's reduction of file places only, which
/// none of them takes part in.
#[test]
fn the_generated_write_envelopes_are_what_the_host_hands_the_window_up_to_normalised_opaque_ids() {
    let folder = r"C:\Users\alba\Modelos 2026";
    for name in [
        "modelo/export-130.json",
        "modelo/export-165-unverified.json",
        "modelo/reconcile-130.json",
    ] {
        let committed: Value = serde_json::from_str(&window_fixture(name)).unwrap();
        // Nothing in it is still a place the host would reduce.
        assert_eq!(
            super::super::settle::reduced(&committed, &RESULT_PATH_KEYS, &[]),
            committed
        );
        // Each file it names, back in a folder of the person's, is shown as
        // the very name committed, and nothing else changes.
        let mut worker = committed.clone();
        let mut named = 0;
        placed(&mut worker, folder, &mut named);
        assert!(named > 0, "a write envelope names its file");
        assert_eq!(
            super::super::settle::reduced(&worker, &RESULT_PATH_KEYS, &[folder.to_owned()]),
            committed
        );
    }
}

#[test]
fn a_named_read_is_passed_on_only_for_this_profile_declaration_and_language() {
    let unit = hex('a');
    let form = json!({"result_version":1, "profile_id":PROFILE_ID, "work_unit_id":unit,
        "form":{"form":{"sections":[]}}, "registry_revision_id":"303-2026"});
    assert_eq!(
        read_answer(form.clone(), PROFILE_ID, Some(&unit), None).unwrap(),
        form,
        "the read model reaches the window unchanged"
    );
    let list = json!({"result_version":1, "profile_id":PROFILE_ID, "output_language":"es",
        "rows":[]});
    assert!(read_answer(list.clone(), PROFILE_ID, None, Some("es")).is_ok());
    assert!(read_answer(list, PROFILE_ID, None, Some("ca")).is_err());
    assert!(read_answer(form.clone(), PROFILE_ID, Some(&hex('b')), None).is_err());
    assert!(
        read_answer(
            form.clone(),
            "22222222-2222-4222-8222-222222222222",
            Some(&unit),
            None
        )
        .is_err()
    );
    let mut future = form;
    future["result_version"] = json!(2);
    assert!(read_answer(future, PROFILE_ID, Some(&unit), None).is_err());
}

#[test]
fn read_references_and_work_units_are_bounded() {
    assert!(reference_admitted("01"));
    assert!(!reference_admitted(" "));
    assert!(!reference_admitted(&"a".repeat(REFERENCE_LIMIT + 1)));
    assert!(work_unit_admitted(&hex('a')));
    assert!(!work_unit_admitted("a"));
}

#[cfg(windows)]
mod relayed {
    use super::super::super::scripted::{OPERATION, PROFILE, holder, observed, resulted, step};
    use super::*;

    #[tokio::test]
    async fn a_profile_less_request_is_submitted_on_its_work_unit_and_settles() {
        let unit = hex('a');
        let held = holder(|_| {
            vec![
                step(
                    "operation_submit",
                    json!([
                        ["definition_id", "modelo.work.calculate"],
                        ["subject_ref", unit.clone()],
                        ["payload.work_unit_id", unit.clone()],
                        ["payload.profile_id", ""]
                    ]),
                    json!({"kind":"operation_submitted","operation_id":OPERATION}),
                    false,
                ),
                step(
                    "operation_observe",
                    json!([["operation_id", OPERATION]]),
                    observed(
                        "modelo.work.calculate",
                        &unit,
                        "terminal",
                        json!({"terminal_condition":"succeeded","effect":"updated","revision":2}),
                    ),
                    false,
                ),
                step(
                    "operation_result",
                    json!([]),
                    resulted(
                        "modelo.work.calculate",
                        json!({"calculation_revision_id":"r-1"}),
                    ),
                    false,
                ),
            ]
        });
        let definition = definition("modelo.work.calculate");
        let (request, subject) = plain_submission(
            definition,
            PROFILE,
            Wiped(json!({"work_unit_id":unit, "actor":"desktop"})),
            None,
        )
        .unwrap();
        let operations = Operations::default();
        let mut events = held.events.subscribe();
        let outcome = submit_on(
            &operations,
            &held.person,
            held.identity.clone(),
            &mut events,
            definition,
            subject,
            request,
        )
        .await
        .unwrap();
        assert_eq!(
            outcome,
            Outcome::Settled {
                operation_id: OPERATION.into(),
                revision: 2,
                result: json!({"calculation_revision_id":"r-1"}),
            }
        );
        assert_eq!(operations.find(OPERATION).unwrap().subject, unit);
    }

    #[tokio::test]
    async fn an_edits_amounts_reach_the_relay_only_as_its_financial_operand() {
        let unit = hex('a');
        let held = holder(|_| {
            vec![
                step(
                    "operation_financial_submit",
                    json!([
                        ["definition_id", "modelo.edit.preflight"],
                        ["subject_ref", unit.clone()],
                        ["input.input_version", 2],
                        ["input.submission.baseline.bucket_id", PROFILE],
                        ["input.submission.scalar_intents.value", "1234.56"],
                        ["payload", ""]
                    ]),
                    json!({"kind":"operation_submitted","operation_id":OPERATION}),
                    false,
                ),
                step(
                    "operation_observe",
                    json!([]),
                    observed(
                        "modelo.edit.preflight",
                        &unit,
                        "terminal",
                        json!({"terminal_condition":"succeeded"}),
                    ),
                    false,
                ),
                step(
                    "operation_result",
                    json!([]),
                    resulted(
                        "modelo.edit.preflight",
                        json!({"result_version":1,"profile_id":PROFILE,"work_unit_id":unit,
                            "outcome":{"outcome":"evaluated"}}),
                    ),
                    false,
                ),
            ]
        });
        let body = InvokeBody::Raw(edit_input(PROFILE, &unit).into_bytes());
        let (input, work_unit) = financial_body(&body, PROFILE).unwrap();
        let definition = definition("modelo.edit.preflight");
        let request = financial_submission(definition.id, &work_unit, input).unwrap();
        let operations = Operations::default();
        let mut events = held.events.subscribe();
        let outcome = submit_on(
            &operations,
            &held.person,
            held.identity.clone(),
            &mut events,
            definition,
            work_unit,
            request,
        )
        .await
        .unwrap();
        let Outcome::Settled { result, .. } = outcome else {
            panic!("the preflight settled");
        };
        assert!(
            !result.to_string().contains("1234.56"),
            "the window's amounts are not echoed back here"
        );
    }

    #[tokio::test]
    async fn a_refused_apply_relays_its_served_words_and_way_out_unchanged() {
        let unit = hex('a');
        let detail = json!({"detail_version":1,"kind":"registered_error",
            "error_code":"REFUSED_MODELO_IVA_WALLET_RECONCILIATION_BLOCKED",
            "message_key":null,"context":[],"context_entries_omitted":0,
            "precondition_verdict_json":"{\"failed_condition_id\":\"synthetic.condition\"}",
            "refusal_words":"Synthetic refusal sentence.","refusal_words_language":"en",
            "next_step":{"kind":"open_iva_wallet","work_unit_id":unit,"words":"Synthetic way out."}});
        let script = detail.clone();
        let held = holder(move |_| {
            vec![
                step(
                    "operation_financial_submit",
                    json!([["definition_id", "modelo.edit.apply"]]),
                    json!({"kind":"operation_submitted","operation_id":OPERATION}),
                    false,
                ),
                step(
                    "operation_observe",
                    json!([]),
                    observed(
                        "modelo.edit.apply",
                        &hex('a'),
                        "terminal",
                        json!({"terminal_condition":"refused","effect":"none",
                            "refusal_ref":"REFUSED_MODELO_IVA_WALLET_RECONCILIATION_BLOCKED"}),
                    ),
                    false,
                ),
                step(
                    "operation_result",
                    json!([]),
                    resulted("modelo.edit.apply", script.clone()),
                    false,
                ),
            ]
        });
        let body = InvokeBody::Raw(edit_input(PROFILE, &unit).into_bytes());
        let (input, work_unit) = financial_body(&body, PROFILE).unwrap();
        let definition = definition("modelo.edit.apply");
        let request = financial_submission(definition.id, &work_unit, input).unwrap();
        let operations = Operations::default();
        let mut events = held.events.subscribe();
        let outcome = submit_on(
            &operations,
            &held.person,
            held.identity.clone(),
            &mut events,
            definition,
            work_unit,
            request,
        )
        .await
        .unwrap();
        let Outcome::Refused {
            reason,
            detail: relayed,
            ..
        } = outcome
        else {
            panic!("the apply settled refused");
        };
        assert_eq!(
            reason.as_deref(),
            Some("REFUSED_MODELO_IVA_WALLET_RECONCILIATION_BLOCKED")
        );
        assert_eq!(relayed, Some(detail));
    }

    #[tokio::test]
    async fn a_refused_submission_keeps_its_code_and_tracks_nothing() {
        let held = holder(|_| {
            vec![step(
                "operation_submit",
                json!([["subject_ref", hex('c')]]),
                json!({"kind":"operation_refused","code":"subject_busy","holder_operation_id":null}),
                false,
            )]
        });
        let definition = definition("modelo.export");
        let (request, subject) = plain_submission(
            definition,
            PROFILE,
            Wiped(json!({"calculation_revision_id":"r-1"})),
            Some(&hex('c')),
        )
        .unwrap();
        let operations = Operations::default();
        let mut events = held.events.subscribe();
        let refused = submit_on(
            &operations,
            &held.person,
            held.identity.clone(),
            &mut events,
            definition,
            subject,
            request,
        )
        .await
        .unwrap_err();
        assert_eq!(refused.code, "refused");
        assert_eq!(refused.reason.as_deref(), Some("subject_busy"));
        assert!(operations.find(OPERATION).is_err());
    }

    #[tokio::test]
    async fn a_submission_the_window_could_not_follow_is_refused_before_it_is_sent() {
        // The relay answers nothing: a request that reached it would be lost.
        let held = holder(|_| Vec::new());
        let operations = Operations::default();
        for at in 0..settle::FOLLOWED_CEILING {
            let write = Tracked::new(
                format!("{at:064x}"),
                definition("modelo.work.calculate").settling(),
                hex('a'),
                held.identity.clone(),
                Vec::new(),
            );
            operations.track(write.clone());
            if at % 2 == 0 {
                write.record(&Ok(Outcome::Review {
                    operation_id: write.operation.clone(),
                    revision: 2,
                    cancellable: true,
                }));
            }
        }
        let mut events = held.events.subscribe();
        let export = definition("modelo.export");
        let (request, subject) = plain_submission(
            export,
            PROFILE,
            Wiped(json!({"calculation_revision_id":"r-1"})),
            Some(&hex('c')),
        )
        .unwrap();
        let plain = submit_on(
            &operations,
            &held.person,
            held.identity.clone(),
            &mut events,
            export,
            subject,
            request,
        )
        .await
        .unwrap_err();
        let body = InvokeBody::Raw(edit_input(PROFILE, &hex('a')).into_bytes());
        let (input, work_unit) = financial_body(&body, PROFILE).unwrap();
        let preflight = definition("modelo.edit.preflight");
        let request = financial_submission(preflight.id, &work_unit, input).unwrap();
        let financial = submit_on(
            &operations,
            &held.person,
            held.identity.clone(),
            &mut events,
            preflight,
            work_unit,
            request,
        )
        .await
        .unwrap_err();
        for refused in [plain, financial] {
            assert_eq!((refused.code, refused.operation_id), ("unavailable", None));
        }
        assert!(
            held.person.lock().unwrap().is_open(),
            "nothing reached the relay"
        );
        assert!(operations.find(&format!("{:064x}", 0)).is_ok());
    }
}

#[test]
fn a_refused_read_keeps_the_served_sentence_and_step() {
    let step = json!({"kind":"open_profile_field","path":"identity.tax_id","words":"Corrige NIF"});
    let refused = refused_read(
        Some("REFUSED_PROFILE_FACT_UNREADABLE_FIELD".into()),
        Some(json!({"refusal_words":" El NIF no es válido. ","next_step":step.clone()})),
    );
    assert_eq!(refused.code, "refused");
    assert_eq!(
        refused.reason.as_deref(),
        Some("REFUSED_PROFILE_FACT_UNREADABLE_FIELD")
    );
    assert_eq!(
        refused.refusal_words.as_deref(),
        Some("El NIF no es válido.")
    );
    assert_eq!(refused.next_step, Some(step));

    let bare = refused_read(None, Some(json!({"refusal_words":"","next_step":null})));
    assert_eq!(bare.refusal_words, None);
    assert_eq!(bare.next_step, None);
    let shown = serde_json::to_value(&bare).unwrap();
    assert!(shown.get("next_step").is_none() && shown.get("refusal_words").is_none());
}
