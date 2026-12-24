use super::admitted::{ADMITTED, Kind};
use super::*;
use serde_json::json;
use std::collections::{BTreeMap, BTreeSet};

/// A file of the repository checkout, found from the crate upward: the host
/// tests run in a snapshot of the sources under the build tree, which sits
/// inside the checkout.
fn checkout(relative: &str) -> String {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .map(|directory| directory.join(relative))
        .find(|candidate| candidate.is_file())
        .unwrap_or_else(|| panic!("{relative} is above the crate"));
    std::fs::read_to_string(path).unwrap()
}

/// The shipped operation contract manifest.
fn manifest() -> String {
    checkout("src/cadrumo/_data/operations/contract_manifest.json")
}

/// Each shipped definition's contract, by id.
fn contracts() -> BTreeMap<String, Value> {
    let manifest: Value = serde_json::from_str(&manifest()).unwrap();
    manifest["operations"]
        .as_array()
        .unwrap()
        .iter()
        .map(|entry| {
            let contract = entry["contract"].clone();
            (
                contract["definition_id"].as_str().unwrap().to_owned(),
                contract,
            )
        })
        .collect()
}
fn strings(value: &Value) -> BTreeSet<&str> {
    value
        .as_array()
        .unwrap()
        .iter()
        .map(|item| item.as_str().unwrap())
        .collect()
}

#[test]
fn the_admitted_list_is_sorted_and_names_each_definition_once() {
    let ids: Vec<&str> = ADMITTED.iter().map(|(id, _)| *id).collect();
    let mut sorted = ids.clone();
    sorted.sort_unstable();
    sorted.dedup();
    assert_eq!(ids, sorted);
}

#[test]
fn every_admitted_definition_is_a_shipped_contract() {
    let contracts = contracts();
    for (id, _) in ADMITTED.iter().copied() {
        assert!(contracts.contains_key(id), "{id} is not in the manifest");
    }
}

#[test]
fn a_read_declares_no_effect_that_changes_records() {
    let contracts = contracts();
    for (id, kind) in ADMITTED.iter().copied() {
        let effects = strings(&contracts[id]["permitted_effects"]);
        let changes = effects.iter().any(|e| matches!(*e, "updated" | "partial"));
        assert_eq!(changes, kind != Kind::Read, "{id}: {effects:?}");
    }
}

#[test]
fn no_admitted_definition_pauses_for_the_person_and_only_filed_returns_can_be_stopped() {
    let contracts = contracts();
    // These ask AEAT once per form and year, and can stop between two requests.
    let expected = [
        "live.expedientes.capture.bulk",
        "live.filed-discover",
        "live.filed-history.pull",
    ];
    let stoppable: Vec<&str> = ADMITTED
        .iter()
        .map(|(id, _)| *id)
        .filter(|id| contracts[*id]["cancellation"] != "unsupported")
        .collect();
    assert_eq!(stoppable, expected);
    for (id, _) in ADMITTED.iter().copied() {
        assert_eq!(contracts[id]["interaction_kinds"], json!([]), "{id}");
    }
}

#[test]
fn the_list_holds_only_reads_of_aeat_or_the_profile() {
    for (id, _) in ADMITTED {
        assert!(
            id.starts_with("live.") || ["auth.local-read", "auth.session.acquire"].contains(id),
            "{id} is outside the live reads"
        );
        assert!(
            !["submit", "filing", "present", "write"]
                .iter()
                .any(|word| id.contains(word)),
            "{id}"
        );
    }
}

#[test]
fn the_areas_submit_only_admitted_definitions_and_leave_none_unused() {
    let mut named: BTreeSet<&str> = BTreeSet::from([
        "auth.local-read",
        "auth.session.acquire",
        "live.borrador.100.compare",
        "live.borrador.100.import",
        "live.borrador.100.query",
        "live.borrador.100.read",
        "live.expedientes.latest",
        "live.expedientes.show",
        "live.justificante.list",
        "live.justificante.show",
        "live.notifications.document.history",
        "live.notifications.document.view",
        "live.notifications.latest",
        "live.notifications.show",
        "live.sync.status",
        admitted::WHOLE_HISTORY,
    ]);
    for area in Area::ORDER {
        named.extend(area.definitions());
    }
    named.extend(RowAction::ALL.map(RowAction::definition));
    let admitted: BTreeSet<&str> = ADMITTED.iter().map(|(id, _)| *id).collect();
    assert_eq!(named, admitted);
}

#[test]
fn areas_run_in_the_fixed_order() {
    assert_eq!(
        Area::ORDER,
        [
            Area::Census,
            Area::Identity,
            Area::Notifications,
            Area::Iva,
            Area::Filed,
            Area::Expedientes
        ]
    );
}

/// The session the selection tests start for.
fn ours() -> Value {
    json!({"profile_id": "a", "session_id": "1"})
}

/// The plan of `value` for a session that was served `book`'s scopes.
fn chosen(value: Value, book: &scope::Book) -> Result<Plan> {
    serde_json::from_value::<Selection>(value)
        .map_err(|_| invalid())?
        .admit(book, &ours())
}

/// The plan of `value` for a session no scope was served to yet.
fn selection(value: Value) -> Result<Plan> {
    chosen(value, &scope::Book::default())
}

#[test]
fn a_selection_runs_each_area_once_in_the_fixed_order() {
    let plan = selection(json!({"areas": ["filed", "census", "filed", "iva"]})).unwrap();
    assert_eq!(plan.areas, [Area::Census, Area::Iva, Area::Filed]);
    for area in [
        "census",
        "identity",
        "notifications",
        "iva",
        "filed",
        "expedientes",
    ] {
        assert!(selection(json!({"areas": [area]})).is_ok(), "{area}");
    }
}

#[test]
fn a_selection_refuses_what_the_window_may_not_name() {
    // Years, forms and a dry run are not the window's to choose: every area
    // reads every year the backend serves, and every read keeps what it read.
    for refused in [
        json!({"areas": []}),
        json!({"areas": ["borrador"]}),
        json!({"areas": ["census"], "output_root": "C:\\"}),
        json!({"areas": ["census"], "nif": "00000000T"}),
        json!({"areas": ["filed"], "years": [2025]}),
        json!({"areas": ["filed"], "forms": ["303"]}),
        json!({"areas": ["filed"], "dry_run": false}),
        // A choice of years and forms names keys of a served scope, never the
        // values, and none was served yet.
        json!({"areas": ["filed"], "filed": {"years": [2025], "forms": ["303"]}}),
        json!({"areas": ["filed"], "filed": {"years": ["year-0"], "forms": ["form-0"]}}),
    ] {
        assert!(selection(refused.clone()).is_err(), "{refused}");
    }
}

/// A status read serving `areas`, `years` and `forms` as its scope.
fn scoped(areas: &[&str], years: &[u16], forms: &[&str]) -> Value {
    json!({"status": {"filed_declaration_years": years,
        "selection_scope": {"areas": areas, "filed_declaration_modelos": forms}}})
}

fn every_area() -> Vec<&'static str> {
    vec![
        "census",
        "identity_checks",
        "notifications",
        "iva_wallet",
        "filed_declarations",
        "expedientes",
    ]
}

/// A book that served `status` to [`ours`], with the scope it answered.
fn served_book(status: &Value) -> (scope::Book, scope::Scope) {
    let mut book = scope::Book::default();
    let served = scope::served(status).expect("the status serves a scope");
    let answered = book.publish(&ours(), served).unwrap();
    (book, answered)
}

#[test]
fn the_scope_is_read_from_the_status_and_refused_where_it_does_not_read_as_one() {
    let served = scope::served(&scoped(&every_area(), &[2024, 2025], &["130", "303"])).unwrap();
    assert_eq!(served.areas, Area::ORDER);
    assert_eq!(served.years, [2024, 2025]);
    assert_eq!(served.forms, ["130", "303"]);
    for refused in [
        scoped(&["borrador_100"], &[2025], &["303"]),
        scoped(&["census", "census"], &[2025], &["303"]),
        scoped(&["census"], &[2025, 2025], &["303"]),
        scoped(&["census"], &[2025], &["303", "303"]),
        scoped(&["census"], &[2025], &["../x"]),
        scoped(&["census"], &[2025], &[""]),
        json!({"status": {"filed_declaration_years": [2025]}}),
        json!({}),
    ] {
        assert!(scope::served(&refused).is_none(), "{refused}");
    }
}

#[test]
fn the_window_is_served_each_year_and_form_under_a_key_stable_for_the_session() {
    let (mut book, first) = served_book(&scoped(&every_area(), &[2024, 2025], &["130", "303"]));
    let answered = serde_json::to_value(&first).unwrap();
    assert_eq!(
        answered,
        json!({"areas": ["census", "identity", "notifications", "iva", "filed", "expedientes"],
            "filed": {"years": [{"key": "year-0", "year": 2024}, {"key": "year-1", "year": 2025}],
                "forms": [{"key": "form-0", "form": "130"}, {"key": "form-1", "form": "303"}]}})
    );
    // A later scope keeps the keys of what it still serves.
    let later = scope::served(&scoped(&every_area(), &[2025], &["303", "111"])).unwrap();
    let again = serde_json::to_value(book.publish(&ours(), later).unwrap()).unwrap();
    assert_eq!(
        again["filed"],
        json!({"years": [{"key": "year-1", "year": 2025}],
            "forms": [{"key": "form-1", "form": "303"}, {"key": "form-2", "form": "111"}]})
    );
}

#[test]
fn a_choice_is_resolved_from_the_keys_of_the_latest_scope_served() {
    let (book, _) = served_book(&scoped(&every_area(), &[2024, 2025], &["130", "303"]));
    let plan = chosen(
        json!({"areas": ["filed", "iva"], "filed": {"years": ["year-1"], "forms": ["form-1"]}}),
        &book,
    )
    .unwrap();
    assert_eq!(plan.areas, [Area::Iva, Area::Filed]);
    let choice = plan.filed.unwrap();
    assert_eq!(choice.years, Set::from([2025]));
    assert_eq!(choice.forms, Set::from(["303".to_owned()]));
    for refused in [
        // A key the session was never served, or of the other kind.
        json!({"areas": ["filed"], "filed": {"years": ["year-9"], "forms": ["form-0"]}}),
        json!({"areas": ["filed"], "filed": {"years": ["form-0"], "forms": ["form-0"]}}),
        json!({"areas": ["filed"], "filed": {"years": ["year-00x"], "forms": ["form-0"]}}),
        // A choice that names nothing, or names years for no filed read.
        json!({"areas": ["filed"], "filed": {"years": [], "forms": ["form-0"]}}),
        json!({"areas": ["filed"], "filed": {"years": ["year-0"], "forms": []}}),
        json!({"areas": ["iva"], "filed": {"years": ["year-0"], "forms": ["form-0"]}}),
        json!({"areas": ["filed"], "filed": {"years": ["year-0"]}}),
    ] {
        assert!(chosen(refused.clone(), &book).is_err(), "{refused}");
    }
    // Another session is never resolved against this one's keys.
    let other = json!({"profile_id": "a", "session_id": "2"});
    let request = json!({"areas": ["filed"], "filed": {"years": ["year-0"], "forms": ["form-0"]}});
    assert!(
        serde_json::from_value::<Selection>(request)
            .unwrap()
            .admit(&book, &other)
            .is_err()
    );
}

#[test]
fn a_key_the_latest_scope_no_longer_serves_and_an_area_outside_it_are_refused() {
    let (mut book, _) = served_book(&scoped(&every_area(), &[2024, 2025], &["130", "303"]));
    let narrower = scope::served(&scoped(&["filed_declarations"], &[2025], &["303"])).unwrap();
    book.publish(&ours(), narrower).unwrap();
    let stale = json!({"areas": ["filed"], "filed": {"years": ["year-0"], "forms": ["form-1"]}});
    assert!(chosen(stale, &book).is_err(), "2024 is not served any more");
    let current = json!({"areas": ["filed"], "filed": {"years": ["year-1"], "forms": ["form-1"]}});
    assert!(chosen(current, &book).is_ok());
    assert!(chosen(json!({"areas": ["iva", "filed"]}), &book).is_err());
}

#[tokio::test]
async fn no_choice_keeps_the_full_default_queue_whatever_scope_was_served() {
    let (book, _) = served_book(&scoped(&every_area(), &[2025], &["303"]));
    let request =
        json!({"areas": ["expedientes", "filed", "iva", "notifications", "identity", "census"]});
    let served = chosen(request, &book).unwrap();
    assert_eq!(served, everything());
    assert_eq!(served.filed, None);
    let (_, unchosen) = follow(&everything(), Scripted::new(brought)).await;
    let (_, after_scope) = follow(&served, Scripted::new(brought)).await;
    assert_eq!(after_scope.ran(), unchosen.ran());
    assert_eq!(
        format!("{:?}", after_scope.ran()),
        format!("{:?}", unchosen.ran())
    );
}

#[tokio::test]
async fn a_choice_reads_only_the_chosen_years_and_forms_the_discovery_finds() {
    let (book, _) = served_book(&scoped(&every_area(), &[2024, 2025], &["130", "303"]));
    let request = json!({"areas": ["filed"], "filed": {"years": ["year-0"], "forms": ["form-0"]}});
    let (run, driver) = follow(&chosen(request, &book).unwrap(), Scripted::new(brought)).await;
    assert_eq!(driver.ran(), [Step::Discover, filed(2024, &["130"])]);
    assert_eq!(
        states(&run),
        [(Area::Filed, Some(2024), ItemState::Brought)]
    );
    // A chosen year whose chosen forms were not found reads nothing.
    let request = json!({"areas": ["filed"], "filed": {"years": ["year-1"], "forms": ["form-0"]}});
    let (run, driver) = follow(&chosen(request, &book).unwrap(), Scripted::new(brought)).await;
    assert_eq!(driver.ran(), [Step::Discover]);
    assert_eq!(
        states(&run),
        [(Area::Filed, Some(2025), ItemState::NothingFound)]
    );
}

#[tokio::test]
async fn the_whole_history_is_one_step_that_cannot_be_stopped() {
    let mut driver = Scripted::new(|_, _| Settled::of(Outcome::Partial));
    driver.during = Box::new(|step, run| {
        assert_eq!(*step, Step::History);
        queue::lock(run).stop();
        assert_eq!(queue::lock(run).state, RunState::Running);
    });
    let (run, driver) = follow(&Plan::whole_history(), driver).await;
    assert_eq!(driver.ran(), [Step::History]);
    let snapshot = queue::lock(&run).snapshot();
    assert!(!snapshot.stoppable);
    assert_eq!(snapshot.state, RunState::Done);
    assert_eq!(snapshot.areas.len(), 1);
    assert_eq!(snapshot.areas[0].area, Area::Filed);
    assert_eq!(
        snapshot.areas[0].outcome,
        Some(crate::shell::aeat_sync::outcome::Word::Partial)
    );
    let item = &snapshot.areas[0].items[0];
    assert_eq!(
        (item.year, item.part, item.state),
        (None, Some(queue::Part::WholeHistory), ItemState::Partial)
    );
    assert!(Run::new(&everything()).snapshot().stoppable);
}

#[tokio::test]
async fn a_whole_history_whose_session_ended_may_be_stopped_while_paused() {
    let driver = Scripted::new(|_, _| session_ended("none"));
    let (run, _) = follow(&Plan::whole_history(), driver).await;
    assert_eq!(queue::lock(&run).state, RunState::Paused);
    queue::lock(&run).stop();
    assert_eq!(queue::lock(&run).state, RunState::Stopped);
}

#[test]
fn the_whole_history_and_the_queue_never_run_together() {
    let sync = SyncHost::default();
    let queue_run = sync.begin(&ours(), &everything()).unwrap();
    assert!(sync.begin(&ours(), &Plan::whole_history()).is_none());
    assert!(Arc::ptr_eq(&sync.current(&ours()).unwrap(), &queue_run));
    let sync = SyncHost::default();
    let history = sync.begin(&ours(), &Plan::whole_history()).unwrap();
    assert!(sync.begin(&ours(), &everything()).is_none());
    assert!(Arc::ptr_eq(&sync.current(&ours()).unwrap(), &history));
}

// The run model, followed by a scripted driver: the queue is tested without a
// relay, and the relay side is the outcome table tested below.

use super::outcome::{self as table, Counts, Outcome, Reason};
use super::run::{self as queue, ItemState, Run, RunState, Settled, Step};
use std::collections::BTreeSet as Set;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

type Answer = Box<dyn Fn(&Step, usize) -> Settled + Send + Sync>;
type During = Box<dyn Fn(&Step, &Mutex<Run>) + Send + Sync>;

/// Answers each step from `answer`, records what ran, and may act on the run
/// while a step is in flight, as the person would from the window.
struct Scripted {
    ran: Mutex<Vec<Step>>,
    answer: Answer,
    during: During,
    run: Mutex<Option<Arc<Mutex<Run>>>>,
    signed_in: AtomicBool,
    cues: AtomicUsize,
}
impl Scripted {
    fn new(answer: impl Fn(&Step, usize) -> Settled + Send + Sync + 'static) -> Self {
        Self {
            ran: Mutex::new(Vec::new()),
            answer: Box::new(answer),
            during: Box::new(|_, _| {}),
            run: Mutex::new(None),
            signed_in: AtomicBool::new(true),
            cues: AtomicUsize::new(0),
        }
    }
    fn ran(&self) -> Vec<Step> {
        lock(&self.ran).clone()
    }
}
impl queue::Driver for Scripted {
    async fn run(&self, step: Step) -> Settled {
        let times = {
            let mut ran = lock(&self.ran);
            ran.push(step.clone());
            ran.iter().filter(|s| **s == step).count()
        };
        let run = lock(&self.run).clone();
        if let Some(run) = run {
            (self.during)(&step, &run);
        }
        (self.answer)(&step, times)
    }
    async fn current(&self) -> bool {
        self.signed_in.load(Ordering::SeqCst)
    }
    fn changed(&self) {
        self.cues.fetch_add(1, Ordering::SeqCst);
    }
}

fn found(pairs: &[(u16, &[&str])]) -> Settled {
    Settled {
        outcome: Outcome::Brought,
        discovered: Some(
            pairs
                .iter()
                .map(|(year, forms)| (*year, forms.iter().map(|f| (*f).to_owned()).collect()))
                .collect(),
        ),
        ..Settled::default()
    }
}
fn brought(step: &Step, _: usize) -> Settled {
    if matches!(step, Step::Discover) {
        found(&[(2024, &["130", "303"]), (2025, &["303"])])
    } else {
        Settled::of(Outcome::Brought)
    }
}

fn plan(value: Value) -> Plan {
    selection(value).unwrap()
}
fn everything() -> Plan {
    plan(json!({"areas": ["expedientes", "filed", "iva", "notifications", "identity", "census"]}))
}

/// Starts `plan` and follows it with `driver` until the driver loop ends.
async fn follow(plan: &Plan, driver: Scripted) -> (Arc<Mutex<Run>>, Arc<Scripted>) {
    let run = Arc::new(Mutex::new(Run::new(plan)));
    assert!(queue::lock(&run).claim());
    *lock(&driver.run) = Some(run.clone());
    let driver = Arc::new(driver);
    queue::drive(run.clone(), driver.clone()).await;
    (run, driver)
}
async fn again(run: &Arc<Mutex<Run>>, driver: &Arc<Scripted>) {
    queue::drive(run.clone(), driver.clone()).await;
}

fn states(run: &Mutex<Run>) -> Vec<(Area, Option<u16>, ItemState)> {
    queue::lock(run)
        .snapshot()
        .areas
        .into_iter()
        .flat_map(|area| {
            let name = area.area;
            area.items
                .into_iter()
                .map(move |item| (name, item.year, item.state))
        })
        .collect()
}

fn filed(year: u16, forms: &[&str]) -> Step {
    Step::Filed {
        year,
        forms: forms.iter().map(|f| (*f).to_owned()).collect(),
    }
}

#[tokio::test]
async fn a_run_brings_the_areas_in_the_fixed_order_and_filed_declarations_year_by_year() {
    let (run, driver) = follow(&everything(), Scripted::new(brought)).await;
    assert_eq!(
        driver.ran(),
        [
            Step::Census,
            Step::Verify("live.verify.nif-iva"),
            Step::Verify("live.verify.tgvi"),
            Step::Notifications,
            Step::Iva,
            Step::Wallet,
            Step::Discover,
            filed(2024, &["130", "303"]),
            filed(2025, &["303"]),
            Step::Expedientes,
        ]
    );
    assert_eq!(queue::lock(&run).state, RunState::Done);
    assert!(
        states(&run)
            .iter()
            .all(|(_, _, s)| *s == ItemState::Brought)
    );
    let years: Vec<_> = states(&run)
        .into_iter()
        .filter(|(area, _, _)| *area == Area::Filed)
        .map(|(_, year, _)| year)
        .collect();
    assert_eq!(years, [Some(2024), Some(2025)]);
    assert!(driver.cues.load(Ordering::SeqCst) > 0, "the window is cued");
}

#[tokio::test]
async fn filed_declarations_read_every_year_the_discovery_finds_with_its_forms() {
    let (run, driver) = follow(&plan(json!({"areas": ["filed"]})), Scripted::new(brought)).await;
    assert_eq!(
        driver.ran(),
        [
            Step::Discover,
            filed(2024, &["130", "303"]),
            filed(2025, &["303"])
        ]
    );
    assert_eq!(
        states(&run),
        [
            (Area::Filed, Some(2024), ItemState::Brought),
            (Area::Filed, Some(2025), ItemState::Brought),
        ]
    );
}

#[test]
fn the_filed_parts_are_unknown_to_the_window_until_the_discovery_settles() {
    let run = Run::new(&plan(json!({"areas": ["filed"]})));
    let snapshot = run.snapshot();
    assert!(snapshot.areas[0].items.is_empty());
    assert_eq!(snapshot.areas[0].state, queue::AreaState::Waiting);
}

#[tokio::test]
async fn a_failed_discovery_is_one_part_the_person_can_read_again() {
    let driver = Scripted::new(|step, times| match step {
        Step::Discover if times == 1 => Settled::of(Outcome::Failed(Reason::Unavailable)),
        _ => brought(step, times),
    });
    let (run, driver) = follow(&plan(json!({"areas": ["filed"]})), driver).await;
    assert_eq!(states(&run), [(Area::Filed, None, ItemState::Failed)]);
    let item = queue::lock(&run).snapshot().areas[0].items[0].item;
    assert_eq!(
        queue::lock(&run).retry(Area::Filed, Some(item), false),
        Ok(true)
    );
    again(&run, &driver).await;
    assert_eq!(
        states(&run),
        [
            (Area::Filed, Some(2024), ItemState::Brought),
            (Area::Filed, Some(2025), ItemState::Brought)
        ]
    );
}

#[tokio::test]
async fn stop_lets_the_item_in_flight_settle_and_starts_nothing_further() {
    let mut driver = Scripted::new(brought);
    driver.during = Box::new(|step, run| {
        if *step == Step::Notifications {
            queue::lock(run).stop();
            assert_eq!(queue::lock(run).snapshot().state, RunState::Stopping);
        }
    });
    let (run, driver) = follow(&everything(), driver).await;
    assert_eq!(driver.ran().last(), Some(&Step::Notifications));
    assert_eq!(queue::lock(&run).state, RunState::Stopped);
    let shown = states(&run);
    assert!(shown.contains(&(Area::Notifications, None, ItemState::Brought)));
    assert!(shown.contains(&(Area::Iva, None, ItemState::NotStarted)));
    assert!(shown.contains(&(Area::Filed, None, ItemState::NotStarted)));
    let snapshot = queue::lock(&run).snapshot();
    assert_eq!(snapshot.areas[4].state, queue::AreaState::NotStarted);
    assert_eq!(snapshot.areas[0].state, queue::AreaState::Finished);
}

/// The item the terminal projection of a capture whose AEAT session ended
/// with `effect` settles, read as the relay driver reads it.
fn session_ended(effect: &str) -> Settled {
    unsucceeded(&projection("refused", effect, Some(table::SESSION_ENDED))).unwrap()
}

#[tokio::test]
async fn an_ended_session_pauses_and_resume_starts_from_the_first_item_not_brought() {
    let driver = Scripted::new(|step, times| match step {
        Step::Notifications => Settled::of(Outcome::Unknown),
        Step::Discover if times == 1 => session_ended("none"),
        _ => brought(step, times),
    });
    let (run, driver) = follow(&everything(), driver).await;
    assert_eq!(queue::lock(&run).state, RunState::Paused);
    let shown = states(&run);
    assert!(shown.contains(&(Area::Iva, None, ItemState::Brought)));
    assert!(shown.contains(&(Area::Filed, None, ItemState::Failed)));
    let paused = queue::lock(&run).snapshot();
    assert_eq!(paused.areas[4].items[0].reason, Some(Reason::SessionEnded));
    // A paused run is carried on, not read again part by part.
    assert_eq!(
        queue::lock(&run).retry(Area::Filed, None, true),
        Err(queue::Refusal::Refused)
    );
    assert_eq!(queue::lock(&run).resume(), Ok(true));
    again(&run, &driver).await;
    let ran = driver.ran();
    assert_eq!(
        ran[7..],
        [
            Step::Discover,
            filed(2024, &["130", "303"]),
            filed(2025, &["303"]),
            Step::Expedientes,
        ]
    );
    assert_eq!(ran.iter().filter(|s| **s == Step::Census).count(), 1);
    assert_eq!(
        ran.iter().filter(|s| **s == Step::Notifications).count(),
        1,
        "an unknown item is never run again by itself"
    );
    assert_eq!(queue::lock(&run).state, RunState::Done);
    assert!(states(&run).contains(&(Area::Notifications, None, ItemState::Unknown)));
}

#[tokio::test]
async fn an_ended_session_pauses_whatever_the_capture_reported_and_resume_reads_again_only_what_kept_nothing()
 {
    // Each admitted capture's effect when its session ends: the VAT history
    // and filed declaration captures may write, so they report unknown before
    // they read; the checks, notifications and discovery report none until
    // they write, and unknown or updated after.
    let cases = [
        (Step::Verify("live.verify.nif-iva"), "none"),
        (Step::Verify("live.verify.tgvi"), "none"),
        (Step::Verify("live.verify.tgvi"), "unknown"),
        (Step::Notifications, "none"),
        (Step::Notifications, "unknown"),
        (Step::Iva, "unknown"),
        (Step::Wallet, "unknown"),
        (Step::Expedientes, "unknown"),
        (Step::Discover, "none"),
        (Step::Discover, "unknown"),
        (Step::Discover, "updated"),
        (filed(2024, &["130", "303"]), "unknown"),
        (filed(2024, &["130", "303"]), "partial"),
    ];
    for (ends, effect) in cases {
        let case = format!("{ends:?} {effect}");
        let target = ends.clone();
        let driver = Scripted::new(move |step, times| {
            if *step == target && times == 1 {
                session_ended(effect)
            } else {
                brought(step, times)
            }
        });
        let (run, driver) = follow(&everything(), driver).await;
        assert_eq!(queue::lock(&run).state, RunState::Paused, "{case}");
        assert_eq!(
            driver.ran().last(),
            Some(&ends),
            "{case}: nothing after it ran"
        );
        assert!(
            states(&run)
                .iter()
                .all(|(_, _, state)| *state != ItemState::Waiting),
            "{case}"
        );
        assert_eq!(queue::lock(&run).resume(), Ok(true), "{case}");
        again(&run, &driver).await;
        assert_eq!(queue::lock(&run).state, RunState::Done, "{case}");
        let kept_nothing = effect == "none";
        let times = driver.ran().iter().filter(|s| **s == ends).count();
        assert_eq!(times, if kept_nothing { 2 } else { 1 }, "{case}");
        let not_brought: Vec<_> = states(&run)
            .into_iter()
            .filter(|(_, _, state)| *state != ItemState::Brought)
            .map(|(_, _, state)| state)
            .collect();
        let expected = if kept_nothing {
            vec![]
        } else {
            vec![ItemState::Unknown]
        };
        assert_eq!(not_brought, expected, "{case}");
        // The resume carried on with every item after it; the years a
        // discovery that may have kept something would find stay unread.
        let later = driver.ran().contains(&filed(2025, &["303"]));
        assert_eq!(
            later,
            kept_nothing || !matches!(ends, Step::Discover),
            "{case}"
        );
    }
}

#[tokio::test]
async fn an_ended_session_pauses_at_the_census_and_resume_reads_it_again_only_if_nothing_was_kept()
{
    // The census session's state at the end: failed where the pull kept
    // nothing, unknown where its effect is not known.
    for (state, kept_nothing) in [("failed", true), ("unknown", false)] {
        let driver = Scripted::new(move |step, times| match step {
            Step::Census if times == 1 => census_outcome(state, true).unwrap(),
            _ => brought(step, times),
        });
        let (run, driver) = follow(&everything(), driver).await;
        assert_eq!(queue::lock(&run).state, RunState::Paused, "{state}");
        assert_eq!(
            driver.ran(),
            [Step::Census],
            "{state}: nothing after it ran"
        );
        let paused = queue::lock(&run).snapshot();
        let census = paused
            .areas
            .iter()
            .find(|a| a.area == Area::Census)
            .unwrap();
        assert_eq!(
            census.items[0].reason,
            kept_nothing.then_some(Reason::SessionEnded),
            "{state}"
        );
        assert_eq!(queue::lock(&run).resume(), Ok(true), "{state}");
        again(&run, &driver).await;
        assert_eq!(queue::lock(&run).state, RunState::Done, "{state}");
        let times = driver.ran().iter().filter(|s| **s == Step::Census).count();
        assert_eq!(times, if kept_nothing { 2 } else { 1 }, "{state}");
    }
}

#[tokio::test]
async fn an_unknown_item_is_read_again_only_once_the_person_was_told() {
    let driver = Scripted::new(|step, times| match step {
        Step::Notifications if times == 1 => Settled::of(Outcome::Unknown),
        Step::Census if times == 1 => Settled::of(Outcome::Failed(Reason::NoAccess)),
        _ => brought(step, times),
    });
    let (run, driver) = follow(&plan(json!({"areas": ["census", "notifications"]})), driver).await;
    assert_eq!(queue::lock(&run).state, RunState::Done);
    let unknown = queue::lock(&run).snapshot().areas[1].items[0].item;
    for item in [Some(unknown), None] {
        let retried = queue::lock(&run).retry(Area::Notifications, item, false);
        assert_eq!(retried, Err(queue::Refusal::Unknown));
    }
    assert_eq!(states(&run)[1].2, ItemState::Unknown);
    // A failed item needs no warning, and one driver follows the queue.
    assert_eq!(queue::lock(&run).retry(Area::Census, None, false), Ok(true));
    assert_eq!(
        queue::lock(&run).retry(Area::Iva, None, true),
        Err(queue::Refusal::Invalid)
    );
    assert_eq!(
        queue::lock(&run).retry(Area::Notifications, Some(999), true),
        Err(queue::Refusal::Invalid)
    );
    assert_eq!(
        queue::lock(&run).retry(Area::Notifications, Some(unknown), true),
        Ok(false)
    );
    again(&run, &driver).await;
    assert_eq!(
        driver.ran(),
        [
            Step::Census,
            Step::Notifications,
            Step::Census,
            Step::Notifications
        ]
    );
    assert_eq!(states(&run)[1].2, ItemState::Brought);
    // What was brought is not read again.
    assert_eq!(
        queue::lock(&run).retry(Area::Notifications, None, true),
        Err(queue::Refusal::Refused)
    );
}

#[tokio::test]
async fn a_sign_out_ends_the_driver_without_running_anything_further() {
    let driver = Scripted::new(brought);
    driver.signed_in.store(false, Ordering::SeqCst);
    let (run, driver) = follow(&everything(), driver).await;
    assert!(driver.ran().is_empty());
    assert!(queue::lock(&run).claim(), "the queue is released");
}

#[test]
fn an_area_is_served_the_worst_of_its_settled_items() {
    let mut run = Run::new(&plan(json!({"areas": ["identity", "notifications"]})));
    let outcome = |run: &Run, index: usize| run.snapshot().areas[index].outcome;
    assert_eq!((outcome(&run, 0), outcome(&run, 1)), (None, None));
    let (first, _) = run.next().unwrap();
    run.settle(first, Settled::of(Outcome::Brought));
    assert_eq!(
        outcome(&run, 0),
        Some(crate::shell::aeat_sync::outcome::Word::Brought)
    );
    let (second, _) = run.next().unwrap();
    run.settle(second, Settled::of(Outcome::Failed(Reason::Unavailable)));
    assert_eq!(
        outcome(&run, 0),
        Some(crate::shell::aeat_sync::outcome::Word::Failed)
    );
    let (third, _) = run.next().unwrap();
    run.settle(third, Settled::of(Outcome::NothingFound));
    assert_eq!(
        outcome(&run, 1),
        Some(crate::shell::aeat_sync::outcome::Word::NothingFound)
    );
}

#[test]
fn a_start_keeps_a_run_that_still_moves_and_replaces_only_a_settled_one() {
    let sync = SyncHost::default();
    let ours = json!({"profile_id": "a", "session_id": "1"});
    let first = sync
        .begin(&ours, &everything())
        .expect("the first start holds a run");
    assert!(Arc::ptr_eq(&sync.current(&ours).unwrap(), &first));
    // A second start, as from a second click racing the first, reattaches.
    assert!(sync.begin(&ours, &everything()).is_none());
    assert!(Arc::ptr_eq(&sync.current(&ours).unwrap(), &first));
    // A stop asked for keeps the run until its driver ends it.
    queue::lock(&first).stop();
    assert!(queue::lock(&first).active());
    assert!(sync.begin(&ours, &everything()).is_none());
    assert!(Arc::ptr_eq(&sync.current(&ours).unwrap(), &first));
    // Once its driver ended a stopped run, a start holds a fresh one.
    assert_eq!(queue::lock(&first).next(), None);
    assert!(!queue::lock(&first).active());
    let second = sync.begin(&ours, &everything()).unwrap();
    assert!(Arc::ptr_eq(&sync.current(&ours).unwrap(), &second));
    // Another session's start replaces this session's run.
    let other = json!({"profile_id": "a", "session_id": "2"});
    assert!(sync.begin(&other, &everything()).is_some());
    assert!(
        lock(&sync.held)
            .as_ref()
            .is_some_and(|h| h.identity == other)
    );
}

#[test]
fn a_start_as_the_last_item_settles_holds_a_fresh_run() {
    let sync = SyncHost::default();
    let ours = json!({"profile_id": "a", "session_id": "1"});
    let notifications = plan(json!({"areas": ["notifications"]}));
    let first = sync.begin(&ours, &notifications).unwrap();
    {
        let mut run = queue::lock(&first);
        let (id, _) = run.next().unwrap();
        run.settle(id, Settled::of(Outcome::Brought));
        // Its driver has not yet asked for the next item, which ends it.
        assert_eq!(run.state, RunState::Running);
        assert!(!run.active());
    }
    let fresh = sync
        .begin(&ours, &notifications)
        .expect("a finished run is not reattached");
    assert!(Arc::ptr_eq(&sync.current(&ours).unwrap(), &fresh));
    assert_eq!(
        queue::lock(&fresh).snapshot().areas[0].items[0].state,
        ItemState::Waiting
    );
    // The replaced run's driver still ends it cleanly.
    assert_eq!(queue::lock(&first).next(), None);
    assert_eq!(queue::lock(&first).state, RunState::Done);
}

/// A driver whose item stays in flight until the test lets it settle.
#[derive(Default)]
struct Gated {
    started: tokio::sync::Notify,
    release: tokio::sync::Notify,
}
impl queue::Driver for Gated {
    async fn run(&self, _: Step) -> Settled {
        self.started.notify_one();
        self.release.notified().await;
        Settled::of(Outcome::Brought)
    }
    async fn current(&self) -> bool {
        true
    }
    fn changed(&self) {}
}

#[tokio::test]
async fn a_retry_racing_a_start_leaves_the_fresh_run_and_its_driver_alone() {
    let sync = SyncHost::default();
    let ours = json!({"profile_id": "a", "session_id": "1"});
    let notifications = plan(json!({"areas": ["notifications"]}));
    let old = sync.begin(&ours, &notifications).unwrap();
    {
        let mut run = queue::lock(&old);
        let (id, _) = run.next().unwrap();
        run.settle(id, Settled::of(Outcome::Unknown));
        assert_eq!(run.next(), None);
    }
    // A start replaces the finished run, and its driver takes the item.
    let fresh = sync.begin(&ours, &notifications).unwrap();
    let gated = Arc::new(Gated::default());
    assert!(sync.follow(&fresh, gated.clone()));
    gated.started.notified().await;
    // A retry that read the old run before the start claims it only now.
    assert_eq!(
        queue::lock(&old).retry(Area::Notifications, None, true),
        Ok(true)
    );
    assert!(!sync.follow(&old, Arc::new(Scripted::new(brought))));
    assert!(queue::lock(&old).claim(), "the replaced run is released");
    // The fresh run's item is still in flight, and settles.
    assert_eq!(
        queue::lock(&fresh).snapshot().areas[0].items[0].state,
        ItemState::Running
    );
    gated.release.notify_one();
    let task = lock(&sync.held).as_mut().unwrap().task.take().unwrap();
    task.await.unwrap();
    assert_eq!(queue::lock(&fresh).state, RunState::Done);
    assert_eq!(
        queue::lock(&fresh).snapshot().areas[0].items[0].state,
        ItemState::Brought
    );
}

#[test]
fn a_run_reattaches_for_its_session_and_is_discarded_for_another() {
    let sync = SyncHost::default();
    let ours = json!({"profile_id": "a", "session_id": "1"});
    let run = Arc::new(Mutex::new(Run::new(&everything())));
    *lock(&sync.held) = Some(Held {
        identity: ours.clone(),
        run: run.clone(),
        task: None,
    });
    // The page may be left and opened again: the same session finds its run.
    for _ in 0..2 {
        assert!(Arc::ptr_eq(&sync.current(&ours).unwrap(), &run));
    }
    assert!(queue::lock(&run).active());
    let other = json!({"profile_id": "a", "session_id": "2"});
    assert!(sync.current(&other).is_none());
    assert!(sync.current(&ours).is_none(), "a signed-out run is gone");
    *lock(&sync.held) = Some(Held {
        identity: ours.clone(),
        run,
        task: None,
    });
    sync.close();
    assert!(sync.current(&ours).is_none());
}

#[test]
fn stop_and_resume_of_a_run_no_driver_follows() {
    let mut run = Run::new(&everything());
    run.stop();
    assert_eq!(run.state, RunState::Stopped);
    assert_eq!(run.resume(), Err(queue::Refusal::Refused));
}

// The closed outcome table.

fn projection(condition: &str, effect: &str, refusal: Option<&str>) -> Value {
    json!({"lifecycle": "terminal", "terminal_condition": condition, "effect": effect,
        "refusal_ref": refusal})
}

#[test]
fn a_terminal_condition_reads_as_one_outcome() {
    assert_eq!(
        table::terminal(&projection("succeeded", "updated", None)),
        None
    );
    for (p, expected) in [
        (
            projection("refused", "none", Some(table::SESSION_ENDED)),
            Outcome::Failed(Reason::SessionEnded),
        ),
        (
            projection("failed", "none", Some(table::SESSION_ENDED)),
            Outcome::Failed(Reason::SessionEnded),
        ),
        // An ended session that may have kept something is never resumed.
        (
            projection("refused", "updated", Some(table::SESSION_ENDED)),
            Outcome::Unknown,
        ),
        (
            projection("refused", "partial", Some(table::SESSION_ENDED)),
            Outcome::Unknown,
        ),
        (
            projection("refused", "unknown", Some(table::SESSION_ENDED)),
            Outcome::Unknown,
        ),
        (
            projection(
                "refused",
                "none",
                Some("REFUSED_AUTH_PROVIDER_NOT_CONFIGURED"),
            ),
            Outcome::Failed(Reason::NoAccess),
        ),
        (
            projection("refused", "none", Some("REFUSED_BROWSER_NOT_READY")),
            Outcome::Failed(Reason::Unavailable),
        ),
        (
            projection("refused", "none", Some("REFUSED_APPLICATION_LIVE_INPUT")),
            Outcome::Failed(Reason::Refused),
        ),
        (
            projection("failed", "none", None),
            Outcome::Failed(Reason::Other),
        ),
        (projection("failed", "updated", None), Outcome::Unknown),
        (projection("failed", "partial", None), Outcome::Unknown),
        (
            projection("refused", "unknown", Some("X")),
            Outcome::Unknown,
        ),
        (
            projection("cancelled", "none", None),
            Outcome::Failed(Reason::Other),
        ),
        (projection("lost", "none", None), Outcome::Unknown),
    ] {
        assert_eq!(table::terminal(&p), Some(expected), "{p}");
        let ended = p["refusal_ref"] == table::SESSION_ENDED;
        assert_eq!(table::session_ended(&p), ended, "{p}");
        assert_eq!(unsucceeded(&p).unwrap().session_ended, ended, "{p}");
    }
    assert!(!table::session_ended(&projection(
        "succeeded",
        "updated",
        Some(table::SESSION_ENDED)
    )));
}

type Row = (&'static str, Value, Outcome, Value, Outcome);

/// A succeeded result for each admitted capture an item submits, with what it
/// reads as when it found something and when it found nothing.
fn results() -> Vec<Row> {
    let bulk = |captured: u64, rows: u64| {
        json!({"captured_count": captured, "failed_count": 0,
            "filing_evidence_conflict_count": 0,
            "pair_outcomes": [{"modelo": "303", "year": 2025, "row_count": rows}]})
    };
    let iva = |captured: u64| {
        json!({"captured_count": captured, "calculation_observation_count": 0,
            "failed_declaration_count": 0})
    };
    vec![
        // A check that got no answer brought nothing.
        (
            "live.verify.nif-iva",
            json!({"verdict": "valid"}),
            Outcome::Brought,
            json!({"verdict": "unknown"}),
            Outcome::Failed(Reason::Unavailable),
        ),
        (
            "live.verify.tgvi",
            json!({"verdict": "invalid"}),
            Outcome::Brought,
            json!({"verdict": "unknown"}),
            Outcome::Failed(Reason::Unavailable),
        ),
        (
            "live.notifications.capture",
            json!({"row_count": 3}),
            Outcome::Brought,
            json!({"row_count": 0}),
            Outcome::NothingFound,
        ),
        (
            "live.iva-wallet.history-capture",
            iva(2),
            Outcome::Brought,
            iva(0),
            Outcome::NothingFound,
        ),
        (
            "live.filed-discover",
            json!({"filed": [{"modelo": "303", "ejercicio": 2025, "declaration_count": 4}],
                "unanswered": []}),
            Outcome::Brought,
            json!({"filed": [], "unanswered": [],
                "pairs": [{"modelo": "303", "ejercicio": 2025}]}),
            Outcome::NothingFound,
        ),
        (
            "live.filed-capture.bulk",
            bulk(2, 2),
            Outcome::Brought,
            bulk(0, 0),
            Outcome::NothingFound,
        ),
        (
            "live.iva-wallet.capture",
            json!({"row_count": 2}),
            Outcome::Brought,
            json!({"row_count": 0}),
            Outcome::NothingFound,
        ),
        (
            "live.expedientes.capture.bulk",
            expedientes(1, 4),
            Outcome::Brought,
            expedientes(1, 0),
            Outcome::NothingFound,
        ),
        // A document is brought once it is held, whether this capture or an
        // earlier one fetched it.
        (
            "live.notifications.document.capture",
            json!({"attachment_id": "a", "already_in_custody": false}),
            Outcome::Brought,
            json!({"attachment_id": "a", "already_in_custody": true}),
            Outcome::Brought,
        ),
    ]
}

fn expedientes(snapshots: u64, declarations: u64) -> Value {
    json!({"captured_snapshot_count": snapshots, "declaration_count": declarations,
        "failed_count": 0})
}

#[test]
fn the_local_reads_the_window_may_open_read_through_the_outcome_table() {
    for (id, some, none) in [
        (
            "live.expedientes.latest",
            json!({"bucket_id": "b", "snapshot_id": "s", "declaration_count": 2}),
            Some(json!({"bucket_id": "b", "snapshot_id": null})),
        ),
        ("live.expedientes.show", json!({"snapshot_id": "s"}), None),
        (
            "live.notifications.document.view",
            json!({"attachment_id": "a"}),
            None,
        ),
        (
            "live.notifications.document.history",
            json!({"count": 1}),
            Some(json!({"count": 0})),
        ),
    ] {
        assert!(
            admitted(id).is_some_and(|(_, kind)| kind == Kind::Read),
            "{id}"
        );
        assert_eq!(table::succeeded(id, &some).0, Outcome::Brought, "{id}");
        if let Some(none) = none {
            assert_eq!(table::succeeded(id, &none).0, Outcome::NothingFound, "{id}");
        }
        assert_eq!(table::succeeded(id, &json!({})).0, Outcome::Unknown, "{id}");
    }
}

#[test]
fn a_register_or_document_read_counts_what_it_kept_and_fails_on_failed_parts() {
    let failed = table::succeeded(
        "live.expedientes.capture.bulk",
        &json!({"captured_snapshot_count": 2, "declaration_count": 3, "failed_count": 1}),
    );
    assert_eq!(failed, (Outcome::Failed(Reason::Other), Counts::default()));
    let fetched = table::succeeded(
        "live.notifications.document.capture",
        &json!({"attachment_id": "a", "already_in_custody": false}),
    );
    assert_eq!(fetched.1, Counts { new: 1, changed: 0 });
    let held = table::succeeded(
        "live.notifications.document.capture",
        &json!({"attachment_id": "a", "already_in_custody": true}),
    );
    assert_eq!(held.1, Counts::default());
}

#[test]
fn the_outcome_table_reads_every_capture_an_item_submits() {
    let rows = results();
    let read: Set<&str> = rows.iter().map(|(id, ..)| *id).collect();
    let submitted: Set<&str> = Area::ORDER
        .into_iter()
        .flat_map(|area| area.definitions())
        .copied()
        .collect();
    assert_eq!(read, submitted);
    for (id, some, with_some, none, with_none) in rows {
        assert_eq!(table::succeeded(id, &some).0, with_some, "{id}");
        assert_eq!(table::succeeded(id, &none).0, with_none, "{id}");
        assert_eq!(table::succeeded(id, &json!({})).0, Outcome::Unknown, "{id}");
        assert!(admitted(id).is_some_and(|(_, kind)| kind == Kind::Capture));
    }
    assert_eq!(
        table::succeeded("live.unlisted", &json!({})).0,
        Outcome::Unknown
    );
}

/// A whole-history result with `pairs`, the IVA balance and notifications
/// stages, and `failures` stage failures.
fn history(pairs: Value, wallet: &str, notices: &str, failures: &[&str]) -> Value {
    let pairs = pairs.as_array().unwrap().clone();
    let captured: u64 = pairs
        .iter()
        .map(|p| p["captured_count"].as_u64().unwrap())
        .sum();
    let reached: u64 = pairs
        .iter()
        .map(|p| p["reached_count"].as_u64().unwrap())
        .sum();
    json!({"dry_run": false, "captured_count": captured, "reached_count": reached,
        "iva_wallet_status": wallet, "notificaciones_status": notices,
        "notificaciones_row_count": u64::from(notices == "captured"),
        "stage_failures": failures, "pairs": pairs})
}
fn pair(rows: u64, captured: u64, refused: bool) -> Value {
    json!({"row_count": rows, "reached_count": captured, "captured_count": captured,
        "refused": refused})
}

#[test]
fn the_whole_history_reads_partial_where_something_was_kept_beside_a_failure() {
    let id = admitted::WHOLE_HISTORY;
    assert!(admitted(id).is_some_and(|(_, kind)| kind == Kind::Capture));
    let read = |document: Value| table::succeeded(id, &document);
    let kept = json!([pair(3, 2, false)]);
    assert_eq!(
        read(history(kept.clone(), "reconciled", "captured", &[])),
        (Outcome::Brought, Counts { new: 2, changed: 0 })
    );
    assert_eq!(
        read(history(kept.clone(), "skipped_no_target", "captured", &[])).0,
        Outcome::Brought,
        "a IVA balance with no period to read is no failure"
    );
    for partly in [
        history(kept.clone(), "failed", "captured", &["iva_wallet: x"]),
        history(kept.clone(), "reconciled", "failed", &["notificaciones: x"]),
        history(
            json!([pair(3, 2, false), pair(0, 0, true)]),
            "reconciled",
            "captured",
            &[],
        ),
        history(
            json!([pair(0, 0, true)]),
            "reconciled",
            "not_attempted",
            &[],
        ),
    ] {
        assert_eq!(read(partly.clone()).0, Outcome::Partial, "{partly}");
    }
    assert_eq!(
        read(history(
            json!([pair(0, 0, true)]),
            "failed",
            "failed",
            &["x"]
        ))
        .0,
        Outcome::Failed(Reason::Other)
    );
    assert_eq!(
        read(history(
            json!([]),
            "not_attempted",
            "not_attempted",
            &["discovery: no modelo/ejercicio pair to walk"]
        ))
        .0,
        Outcome::NothingFound
    );
    assert_eq!(
        read(history(
            json!([pair(0, 0, false)]),
            "skipped_no_target",
            "not_attempted",
            &[]
        ))
        .0,
        Outcome::NothingFound
    );
    let mut dry = history(kept.clone(), "not_attempted", "not_attempted", &[]);
    dry["dry_run"] = json!(true);
    for unknown in [
        dry,
        history(kept.clone(), "blocked", "captured", &[]),
        history(kept, "reconciled", "partly", &[]),
        json!({}),
    ] {
        assert_eq!(read(unknown.clone()).0, Outcome::Unknown, "{unknown}");
    }
    assert_eq!(json!(Outcome::Partial.word()), "partial");
}

#[test]
fn a_capture_with_failed_parts_is_failed_and_counts_what_it_kept() {
    let (outcome, counts) = table::succeeded(
        "live.filed-capture.bulk",
        &json!({"captured_count": 4, "failed_count": 1, "filing_evidence_conflict_count": 2,
            "pair_outcomes": []}),
    );
    assert_eq!(outcome, Outcome::Failed(Reason::Other));
    assert_eq!(counts, Counts { new: 4, changed: 2 });
    let held = table::succeeded(
        "live.filed-capture.bulk",
        &json!({"captured_count": 0, "failed_count": 0, "filing_evidence_conflict_count": 0,
            "pair_outcomes": [{"row_count": 3}]}),
    );
    assert_eq!(held.0, Outcome::Brought, "rows already held are found");
    let iva = table::succeeded(
        "live.iva-wallet.history-capture",
        &json!({"captured_count": 1, "calculation_observation_count": 0,
            "failed_declaration_count": 1}),
    );
    assert_eq!(iva.0, Outcome::Failed(Reason::Other));
}

#[test]
fn a_discovery_reads_its_forms_by_year_and_refuses_what_is_not_a_form() {
    let found = table::discovered(&json!({"filed": [
        {"modelo": "303", "ejercicio": 2025, "declaration_count": 4},
        {"modelo": "303", "ejercicio": 2024, "declaration_count": 1}],
        "unanswered": [{"modelo": "130", "ejercicio": 2025}],
        "pairs": [{"modelo": "390", "ejercicio": 2025}]}))
    .unwrap();
    assert_eq!(
        found[&2025],
        Set::from(["130".to_owned(), "303".to_owned()])
    );
    assert!(
        table::discovered(&json!({"filed": [{"modelo": "../x", "ejercicio": 2025}],
            "unanswered": []}))
        .is_none()
    );
}

#[test]
fn an_area_takes_the_worst_of_its_items() {
    use Outcome::{Brought, Failed, NothingFound, Unknown};
    assert_eq!(table::worst([Brought, NothingFound]), Some(Brought));
    assert_eq!(
        table::worst([Brought, Failed(Reason::Other)]),
        Some(Failed(Reason::Other))
    );
    assert_eq!(
        table::worst([Failed(Reason::Other), Unknown, Brought]),
        Some(Unknown)
    );
    assert_eq!(table::worst([]), None);
    let skipped = Outcome::NotAvailable(Reason::SignInMethod);
    assert_eq!(table::worst([skipped, Brought]), Some(Brought));
    assert_eq!(table::worst([skipped, NothingFound]), Some(NothingFound));
    assert_eq!(table::worst([skipped]), Some(skipped));
    assert_eq!(json!(skipped.word()), "not_available");
    let partly = Outcome::Partial;
    assert_eq!(table::worst([Brought, partly]), Some(partly));
    assert_eq!(
        table::worst([partly, Failed(Reason::Other)]),
        Some(Failed(Reason::Other))
    );
    assert_eq!(table::worst([partly, Unknown]), Some(Unknown));
}

#[test]
fn a_sign_in_reads_as_signed_in_only_when_authenticated() {
    let ok = projection("succeeded", "updated", None);
    assert!(signed_in(&ok, Some(&json!({"result": {"authenticated": true}}))).is_ok());
    let code = |result: Result<()>| result.unwrap_err().code;
    assert_eq!(
        code(signed_in(
            &ok,
            Some(&json!({"result": {"authenticated": false}}))
        )),
        "refused"
    );
    assert_eq!(
        code(signed_in(
            &projection(
                "refused",
                "none",
                Some("REFUSED_CLAVE_CREDENTIALS_INCOMPLETE")
            ),
            None
        )),
        "needs_access"
    );
    assert_eq!(
        code(signed_in(&projection("failed", "updated", None), None)),
        "unavailable"
    );
}

#[test]
fn the_census_session_settles_its_item_once_it_waits_for_review() {
    assert_eq!(census_outcome("reading", false), None);
    assert_eq!(census_outcome("device", false), None);
    let review = census_outcome("review", false).unwrap();
    assert_eq!(review.outcome, Outcome::Brought);
    assert!(review.review_pending);
    assert_eq!(
        census_outcome("unknown", false).unwrap().outcome,
        Outcome::Unknown
    );
    let failed = census_outcome("failed", false).unwrap();
    assert_eq!(failed.outcome, Outcome::Failed(Reason::Other));
    assert!(!failed.session_ended);
}

#[test]
fn a_census_whose_session_ended_pauses_the_run_like_any_capture() {
    assert_eq!(census_outcome("reading", true), None);
    // Nothing kept: the census is read again on resume.
    let none = census_outcome("failed", true).unwrap();
    assert_eq!(none.outcome, Outcome::Failed(Reason::SessionEnded));
    assert!(none.session_ended);
    // An effect that may have kept something is never re-run.
    let kept = census_outcome("unknown", true).unwrap();
    assert_eq!(kept.outcome, Outcome::Unknown);
    assert!(kept.session_ended);
}

// No identifier, code or path reaches the window.

const OPERATION: &str = "abababababababababababababababababababababababababababababababab";

fn leaks(reply: &str) {
    for secret in [
        OPERATION,
        "REFUSED_",
        "aeat_sync.status",
        "live.",
        "auth.",
        "bucket",
        "snapshot",
        "certificado",
        "CERT-1",
        "26991018",
        "4T",
        "https://",
        "11111111-2222",
        "B12345678",
    ] {
        assert!(!reply.contains(secret), "{secret} in {reply}");
    }
}

fn status_area(area: &str, state: &str, brought: Option<&str>) -> Value {
    json!({"area": area, "state": state, "last_brought_at": brought, "stale_after_days": 90,
        "last_attempt_at": null, "last_attempt_succeeded": null, "refusal": null,
        "unread_notification_count": null, "filed_periods": null})
}

#[test]
fn no_identifier_code_or_path_reaches_the_window() {
    let at = Some("2026-10-01T10:00:00Z");
    let mut areas = vec![
        status_area("census", "current", at),
        status_area("identity_checks", "unavailable", None),
        status_area("notifications", "possibly_stale", at),
        status_area("iva_wallet", "never_brought", None),
        status_area("filed_declarations", "current", at),
        status_area("expedientes", "current", at),
        status_area("borrador_100", "never_brought", None),
    ];
    areas[5]["expediente_declaration_count"] = json!(7);
    areas[1]["refusal"] = json!("aeat_sync.status.profile_tax_id_missing");
    areas[2]["unread_notification_count"] = json!(2);
    areas[4]["last_attempt_at"] = json!("2026-10-02T10:00:00Z");
    areas[4]["last_attempt_succeeded"] = json!(false);
    areas[4]["filed_periods"] =
        json!({"matched": 3, "aeat_only": 1, "local_only": 0, "differing": 1});
    let status = json!({"bucket_id": "11111111-2222-4333-8444-555555555555", "status": {
        "contract_version": 1, "observed_at": "2026-10-29T10:00:00Z",
        "filed_declaration_years": [2025], "iva_wallet_years": [2025], "areas": areas,
        "borrador_import_years": [2025],
        "borrador_page_url": "https://renta.example.test/borrador",
        "iva_wallet_target": {"filing_year": 2025, "period": "4T"},
        "identity_checks": [
            {"check": "nif_iva", "unavailable": "certificate_sign_in_required"},
            {"check": "tgvi", "unavailable": null}],
        "notification_documents": [{"certificado_id": "26991018"}]}});
    let served = status_reply("p", &status).unwrap();
    let mut window = serde_json::to_value(&served).unwrap();
    // The official Renta page is the one address the window is served, for the
    // person's own browser; nothing else may carry one.
    assert_eq!(
        window["borrador_page"].take(),
        json!("https://renta.example.test/borrador")
    );
    leaks(&window.to_string());
    let names: Vec<&str> = served.areas.iter().map(|a| a.area).collect();
    assert_eq!(
        names,
        [
            "census",
            "identity",
            "notifications",
            "iva",
            "filed",
            "expedientes",
            "borrador"
        ]
    );
    assert_eq!(served.areas[2].counts[0].value, 2);
    assert_eq!(served.areas[4].counts.len(), 4);
    assert_eq!(
        served.areas[5].counts,
        [CountValue {
            kind: "expediente_declarations",
            value: 7
        }]
    );
    assert_eq!(
        served.areas[4].last_attempt.as_ref().unwrap().outcome,
        "failed"
    );
    assert_eq!(served.areas[6].update, "import");
    let mut unknown_area = status.clone();
    unknown_area["status"]["areas"][0]["area"] = json!("payroll");
    assert!(status_reply("p", &unknown_area).is_err());
    assert_eq!(served.borrador_years, [2025]);

    let mut run = Run::new(&everything());
    while let Some((id, step)) = run.next() {
        let settled = match step {
            Step::Discover => found(&[(2025, &["303"])]),
            Step::Notifications => Settled {
                outcome: Outcome::Brought,
                documents: documents_to_bring(&status),
                ..Settled::default()
            },
            Step::Verify("live.verify.nif-iva") => {
                Settled::of(Outcome::NotAvailable(Reason::SignInMethod))
            }
            Step::Iva => Settled::of(Outcome::Failed(Reason::Refused)),
            Step::Wallet => Settled::of(Outcome::NotAvailable(Reason::NoPeriod)),
            Step::Census => Settled {
                outcome: Outcome::Brought,
                review_pending: true,
                ..Settled::default()
            },
            _ => Settled::of(Outcome::Unknown),
        };
        run.settle(id, settled);
    }
    let snapshot = serde_json::to_string(&run.snapshot()).unwrap();
    leaks(&snapshot);
    assert!(snapshot.contains(r#""reason":"refused""#));
    let results = results_reply(Some(&run), served, filed_rows(&status).unwrap());
    let mut window = serde_json::to_value(&results).unwrap();
    assert_eq!(
        window["borrador_page"].take(),
        json!("https://renta.example.test/borrador")
    );
    leaks(&window.to_string());
    assert_eq!(results.areas[0].at.as_deref(), at);
    assert!(results.areas[0].review_pending);
    let iva = results.areas.iter().find(|a| a.area == Area::Iva).unwrap();
    assert_eq!((json!(iva.outcome), iva.failed.len()), (json!("failed"), 1));
    let register = results
        .areas
        .iter()
        .find(|a| a.area == Area::Expedientes)
        .unwrap();
    assert_eq!(register.register_count, Some(7));
    let identity = results
        .areas
        .iter()
        .find(|a| a.area == Area::Identity)
        .unwrap();
    assert_eq!(identity.not_available.len(), 1);
    assert_eq!(identity.not_available[0].part_kind, Some(Part::NifIva));
    assert_eq!(identity.not_available[0].reason, Reason::SignInMethod);
    let notifications = queue_area(&run, Area::Notifications);
    assert_eq!(
        notifications.len(),
        2,
        "the list and the one served document"
    );

    let row = |certificate: &str, leida: bool, read_on: Option<&str>| {
        json!({"certificado_id": certificate, "tipo": "notificacion", "concepto": "Requerimiento",
            "titular_nif": "B12345678", "titular_nombre": "X", "destinatario_nif": "B12345678",
            "destinatario_nombre": "X", "fecha_emision": "2026-10-01",
            "fecha_notificacion": read_on, "modo_notificacion": null, "leida": leida,
            "source_url": "https://sede.example/y", "mode": "read"})
    };
    let shown = json!({"bucket_id": "11111111-2222-4333-8444-555555555555",
        "snapshot_id": OPERATION, "source_url": "https://sede.example/x", "row_count": 2,
        "rows": [row("CERT-1", false, None), row("CERT-2", true, Some("2026-09-03"))]});
    let rows = notification_rows(&shown).unwrap();
    leaks(&serde_json::to_string(&rows).unwrap());
    assert_eq!((rows[0].read, rows[0].read_on.as_deref()), (false, None));
    assert_eq!(rows[1].read_on.as_deref(), Some("2026-09-03"));

    let prepared = Prepared {
        browser: browser(None),
        access: "ready",
    };
    assert_eq!(
        serde_json::to_value(&prepared).unwrap(),
        json!({"browser": {"state": "attention"}, "access": "ready"})
    );
}

#[test]
fn a_refused_borrador_capture_is_named_by_state_and_count_without_its_tokens() {
    let at = Some("2026-10-01T10:00:00Z");
    let mut refused = status_area("borrador_100", "unavailable", None);
    refused["refusal"] = json!("aeat_sync.status.capture_refused");
    refused["refused_snapshots"] = json!([{"snapshot_id": "abc", "reason": "generation_retired"}]);
    let mut other = status_area("borrador_100", "unavailable", None);
    other["refusal"] = json!("aeat_sync.status.profile_tax_id_missing");
    let mut partial = status_area("borrador_100", "current", at);
    partial["refused_snapshots"] = json!([
        {"snapshot_id": "a", "reason": "generation_retired"},
        {"snapshot_id": "b", "reason": "generation_retired"}
    ]);
    let status = json!({"status": {"areas": [refused, other, partial]}});
    let served = status_reply("p", &status).unwrap();
    assert_eq!(served.areas[0].state, "capture_refused");
    assert!(served.areas[0].counts.is_empty());
    assert_eq!(served.areas[1].state, "unavailable");
    assert_eq!(served.areas[2].state, "current");
    assert_eq!(
        served.areas[2].counts,
        [CountValue {
            kind: "borrador_refused",
            value: 2
        }]
    );
    let text = serde_json::to_string(&served).unwrap();
    assert!(!text.contains("generation_retired"));
    leaks(&text);
}

#[test]
fn a_census_whose_saved_captures_cannot_be_read_is_named_by_state() {
    let mut census = status_area("census", "unavailable", None);
    census["refusal"] = json!("aeat_sync.status.census_history_unreadable");
    let served = status_reply("p", &json!({"status": {"areas": [census]}})).unwrap();
    assert_eq!(served.areas[0].state, "capture_unreadable");
    let text = serde_json::to_string(&served).unwrap();
    assert!(!text.contains("census_history_unreadable"));
}

/// A snapshot summary as the import serves it, with its identity and source
/// the window must never see.
fn served_snapshot(state: &str, bindings: u64, printed: u64) -> Value {
    json!({"snapshot_id": "a".repeat(64), "filing_year": 2025,
        "period": {"filing_year": 2025, "code": "0A"},
        "captured_at": "2026-10-01T10:00:00Z", "binding_count": bindings,
        "printed_observation_count": printed, "state": state,
        "source_url": format!("file-import:sha256:{}", "b".repeat(64))})
}

fn stored(state: &str, bindings: u64, printed: u64) -> BorradorStored {
    BorradorStored {
        filing_year: 2025,
        captured_at: "2026-10-01T10:00:00Z".to_owned(),
        binding_count: bindings,
        printed_observation_count: printed,
        state: serde_json::from_value(json!(state)).unwrap(),
    }
}

#[test]
fn a_borrador_import_passes_the_served_outcome_and_snapshot_through() {
    for (token, state) in [
        ("captured", "active"),
        ("captured_superseded", "superseded"),
        ("already_active", "active"),
        ("resolved_superseded", "superseded"),
        ("resolved_discarded", "discarded"),
    ] {
        let result = json!({"outcome": token, "snapshot": served_snapshot(state, 4, 2),
            "unowned_casillas": ["0001", "0002"]});
        let reply = borrador_import_reply(&result).unwrap();
        assert_eq!(
            reply,
            BorradorImported::Stored {
                outcome: serde_json::from_value(json!(token)).unwrap(),
                unowned: 2,
                snapshot: stored(state, 4, 2)
            }
        );
        let text = serde_json::to_string(&reply).unwrap();
        for withheld in ["snapshot_id", "aaaa", "source_url", "file-import", "period"] {
            assert!(!text.contains(withheld), "{withheld} in {text}");
        }
    }
    let bare_result = json!({"outcome": "captured", "snapshot": served_snapshot("active", 4, 0)});
    assert!(matches!(
        borrador_import_reply(&bare_result).unwrap(),
        BorradorImported::Stored { unowned: 0, .. }
    ));
    let empty = json!({"outcome": "captured", "snapshot": served_snapshot("active", 0, 0),
        "unowned_casillas": ["0001"]});
    let nothing = borrador_import_reply(&empty).unwrap();
    assert_eq!(
        serde_json::to_value(&nothing).unwrap(),
        json!({"outcome": "nothing_found"})
    );
    let printed_only = json!({"outcome": "captured",
        "snapshot": served_snapshot("active", 0, 5), "unowned_casillas": []});
    assert_eq!(
        borrador_import_reply(&printed_only).unwrap(),
        BorradorImported::Stored {
            outcome: BorradorServedOutcome::Captured,
            unowned: 0,
            snapshot: stored("active", 0, 5)
        }
    );
    let mut retired = served_snapshot("active", 4, 0);
    retired["state"] = json!("retired");
    let mut undated = served_snapshot("active", 4, 0);
    undated["captured_at"] = Value::Null;
    for unserved in [
        json!({"snapshot": served_snapshot("active", 4, 0)}),
        json!({"outcome": "imported", "snapshot": served_snapshot("active", 4, 0)}),
        json!({"outcome": "captured"}),
        json!({"outcome": "captured", "snapshot": {"binding_count": 4}}),
        json!({"outcome": "captured", "snapshot": retired}),
        json!({"outcome": "captured", "snapshot": undated}),
    ] {
        assert!(borrador_import_reply(&unserved).is_err(), "{unserved}");
    }
}

#[test]
fn a_refused_borrador_import_carries_the_served_sentence_and_an_unsettled_one_is_unknown() {
    let mut refused = Failure::new("refused");
    refused.refusal_words = Some("The taxpayer ID printed on the PDF differs.".to_owned());
    let reply = borrador_import_failure(refused).unwrap();
    assert_eq!(
        serde_json::to_value(&reply).unwrap(),
        json!({"outcome": "refused", "reason": "The taxpayer ID printed on the PDF differs."})
    );
    for code in ["refused", "unavailable", "not_signed_in"] {
        assert_eq!(
            serde_json::to_value(borrador_import_failure(Failure::new(code)).unwrap()).unwrap(),
            json!({"outcome": "refused", "reason": null}),
            "{code}"
        );
    }
    for code in ["unknown", "saved_unread"] {
        assert_eq!(
            borrador_import_failure(Failure::new(code))
                .unwrap_err()
                .code,
            "unknown"
        );
    }
}

#[test]
fn the_borrador_years_are_only_the_served_import_years() {
    let served = json!({"status": {"borrador_import_years": [2023, 2025, 2024, 2025],
        "filed_declaration_years": [2022]}});
    assert_eq!(borrador_years(&served), [2025, 2024, 2023]);
    for none in [
        json!({"status": {"borrador_import_years": []}}),
        json!({"status": {"filed_declaration_years": [2025]}}),
        json!({"status": {}}),
        json!({"status": {"borrador_import_years": ["2025"]}}),
    ] {
        assert!(borrador_years(&none).is_empty(), "{none}");
    }
    // The years are the backend's: the host keeps any it serves, whatever its digits.
    let short = json!({"status": {"borrador_import_years": [25]}});
    assert_eq!(borrador_years(&short), [25]);
}

#[test]
fn the_borrador_page_is_the_served_address_only_when_a_browser_may_open_it() {
    let page = |url: Value| borrador_page(&json!({"status": {"borrador_page_url": url}}));
    assert_eq!(
        page(json!("https://renta.example.test/borrador")).as_deref(),
        Some("https://renta.example.test/borrador")
    );
    for refused in [
        json!("http://renta.example.test/borrador"),
        json!("https://user@renta.example.test/"),
        json!("javascript:alert(1)"),
        json!(""),
        json!(7),
        Value::Null,
    ] {
        assert_eq!(page(refused.clone()), None, "{refused}");
    }
    assert_eq!(borrador_page(&json!({"status": {}})), None);
}

#[test]
fn the_preflight_reads_access_readiness_through_the_admitted_local_read() {
    assert_eq!(super::admitted::READINESS, "auth.local-read");
    assert_eq!(
        admitted(super::admitted::READINESS),
        Some(("auth.local-read", Kind::Readiness))
    );
    let contract = &contracts()["auth.local-read"];
    assert_eq!(contract["subject_reference"]["kind"], "profile");
    assert_eq!(contract["sensitive_input"], "none");
}

fn filed_status(row: Value) -> Value {
    let mut area = status_area(
        "filed_declarations",
        "current",
        Some("2026-10-01T10:00:00Z"),
    );
    area["filed_periods"] = json!({"matched": 0, "aeat_only": 0, "local_only": 0, "differing": 0});
    area["filed_rows"] = json!([row]);
    json!({"status": {"areas": [area]}})
}

fn served_row() -> Value {
    json!({"modelo": "303", "filing_year": 2025, "period": "1T", "match": "differing",
        "local_record": "draft", "local_record_at": "2026-09-01T10:00:00Z",
        "aeat_shown_at": "2026-10-01T10:00:00Z", "receipt_confirmed": false,
        "differences": ["status"]})
}

#[test]
fn filed_rows_keep_the_record_the_aeat_observation_and_the_receipt_apart() {
    let rows = filed_rows(&filed_status(served_row())).unwrap();
    leaks(&serde_json::to_string(&rows).unwrap());
    assert_eq!(
        serde_json::to_value(&rows).unwrap(),
        json!([{"form": "303", "year": 2025, "period": "1T", "match": "differing",
            "record": {"status": "draft", "on": "2026-09-01T10:00:00Z"},
            "aeat": {"seen_on": "2026-10-01T10:00:00Z"}, "receipt": "not_confirmed",
            "differences": ["status"], "key": null, "actions": []}])
    );
    let mut annual = served_row();
    annual["period"] = Value::Null;
    annual["match"] = json!("aeat_only");
    annual["local_record"] = json!("none");
    annual["local_record_at"] = Value::Null;
    annual["receipt_confirmed"] = json!(true);
    annual["differences"] = json!([]);
    let rows = filed_rows(&filed_status(annual)).unwrap();
    assert_eq!(
        (rows[0].period.as_ref(), rows[0].record.as_ref()),
        (None, None)
    );
    assert_eq!((rows[0].group, rows[0].receipt), ("aeat_only", "confirmed"));
    let never_read =
        json!({"status": {"areas": [status_area("filed_declarations", "never_brought", None)]}});
    assert_eq!(filed_rows(&never_read).unwrap(), Vec::new());
}

#[test]
fn a_filed_row_outside_the_closed_words_is_refused() {
    for (field, value) in [
        ("match", json!("maybe")),
        ("local_record", json!("submitted")),
        ("local_record_at", Value::Null),
        ("differences", json!(["amount"])),
        ("modelo", json!("../303")),
        ("filing_year", json!("2025")),
        ("receipt_confirmed", json!("yes")),
    ] {
        let mut row = served_row();
        row[field] = value;
        assert!(filed_rows(&filed_status(row)).is_err(), "{field}");
    }
    let mut unseen = served_row();
    unseen["aeat_shown_at"] = Value::Null;
    unseen["receipt_confirmed"] = json!(true);
    assert!(filed_rows(&filed_status(unseen)).is_err());
}

// The window's IPC contract: the argument names it sends each command.

/// `text` split at the commas or semicolons outside any bracket.
fn top_level(text: &str, separators: &[char]) -> Vec<String> {
    let (mut parts, mut part, mut depth) = (Vec::new(), String::new(), 0_i32);
    for c in text.chars() {
        match c {
            '(' | '<' | '{' | '[' => depth += 1,
            ')' | '>' | '}' | ']' => depth -= 1,
            c if depth == 0 && separators.contains(&c) => {
                parts.push(std::mem::take(&mut part));
                continue;
            }
            _ => {}
        }
        part.push(c);
    }
    parts.push(part);
    parts
        .into_iter()
        .map(|p| p.trim().to_owned())
        .filter(|p| !p.is_empty())
        .collect()
}

/// The text inside the brackets that open at `text[open]`.
fn bracketed(text: &str, open: usize) -> &str {
    let mut depth = 0;
    for (index, c) in text[open..].char_indices() {
        match c {
            '{' | '(' => depth += 1,
            '}' | ')' => {
                depth -= 1;
                if depth == 0 {
                    return &text[open + 1..open + index];
                }
            }
            _ => {}
        }
    }
    panic!("unbalanced brackets")
}

/// Each `aeat_sync_*` command's parameters the window supplies, by name,
/// with whether it may be left out: the host's own state and window are
/// injected by Tauri.
fn host_arguments() -> BTreeMap<String, BTreeMap<String, bool>> {
    let source = [
        include_str!("mod.rs"),
        include_str!("notification_document.rs"),
    ]
    .concat();
    let mut commands = BTreeMap::new();
    for (at, _) in source.match_indices("#[tauri::command]") {
        let rest = &source[at..];
        let name_at = rest.find("fn ").unwrap() + 3;
        let name: String = rest[name_at..]
            .chars()
            .take_while(|c| c.is_ascii_alphanumeric() || *c == '_')
            .collect();
        let open = name_at + rest[name_at..].find('(').unwrap();
        let parameters = top_level(bracketed(rest, open), &[','])
            .into_iter()
            .filter_map(|parameter| {
                let (name, kind) = parameter.split_once(':').unwrap();
                let kind = kind.trim();
                let injected = kind.starts_with("State<")
                    || kind.starts_with("tauri::WebviewWindow")
                    || kind.starts_with("tauri::AppHandle");
                (!injected).then(|| (name.trim().to_owned(), kind.starts_with("Option<")))
            })
            .collect();
        commands.insert(name, parameters);
    }
    commands
}

/// Each `aeat_sync_*` command's arguments as the window's typed contract
/// sends them, with whether it may leave them out.
fn window_arguments() -> BTreeMap<String, BTreeMap<String, bool>> {
    let contract = checkout("native/desktop/frontend/src/ipc/contract.ts");
    let mut commands = BTreeMap::new();
    for (at, _) in contract.match_indices("\n  aeat_sync_") {
        let rest = &contract[at + 3..];
        let name: String = rest
            .chars()
            .take_while(|c| c.is_ascii_alphanumeric() || *c == '_')
            .collect();
        let args = &rest[rest.find("args:").unwrap() + 5..];
        let args = args.trim_start();
        let mut arguments = BTreeMap::new();
        if args.starts_with('{') {
            let mut body = bracketed(args, 0).to_owned();
            while let Some(start) = body.find("/*") {
                let end = start + body[start..].find("*/").unwrap() + 2;
                body.replace_range(start..end, "");
            }
            for field in top_level(&body, &[';', ',']) {
                let (key, _) = field.split_once(':').unwrap();
                let key = key.trim();
                let optional = key.ends_with('?');
                arguments.insert(key.trim_end_matches('?').to_owned(), optional);
            }
        } else {
            assert!(args.starts_with("Record<"), "{name}: {args:.40}");
        }
        commands.insert(name, arguments);
    }
    commands
}

/// A Rust parameter name as Tauri binds it from the window by default.
fn camel(name: &str) -> String {
    let mut words = name.split('_');
    let mut camel = words.next().unwrap().to_owned();
    for word in words {
        let mut chars = word.chars();
        if let Some(first) = chars.next() {
            camel.extend(first.to_uppercase());
            camel.push_str(chars.as_str());
        }
    }
    camel
}

#[test]
fn the_window_sends_each_command_the_argument_names_tauri_binds() {
    let host = host_arguments();
    let window = window_arguments();
    assert!(host.contains_key("aeat_sync_retry"), "{host:?}");
    assert_eq!(
        host.keys().collect::<Vec<_>>(),
        window.keys().collect::<Vec<_>>(),
        "every command is in the window's contract"
    );
    for (command, parameters) in &host {
        let bound: BTreeMap<String, bool> = parameters
            .iter()
            .map(|(name, optional)| (camel(name), *optional))
            .collect();
        let sent = &window[command];
        assert_eq!(
            bound.keys().collect::<Vec<_>>(),
            sent.keys().collect::<Vec<_>>(),
            "{command}: Tauri binds camelCase argument names"
        );
        for (name, optional) in &bound {
            assert!(
                *optional || !sent[name],
                "{command}: {name} is required by the host"
            );
        }
    }
    assert_eq!(camel("acknowledged_unknown"), "acknowledgedUnknown");
}

// The per-row reads of AEAT on the filed declarations.

fn offering(row: &mut Value, reads: Value, period: &str) {
    row["remote_reads"] = reads;
    row["read_period"] = json!(period);
}

#[test]
fn each_row_action_submits_an_admitted_capture_of_the_manifest() {
    let contracts = contracts();
    let definitions: Vec<&str> = RowAction::ALL.map(RowAction::definition).to_vec();
    assert_eq!(
        definitions,
        [
            "live.filed-capture.single",
            "live.filed-capture.source",
            "live.justificante.capture"
        ]
    );
    for id in definitions {
        assert_eq!(admitted(id), Some((id, Kind::Capture)), "{id}");
        assert_eq!(
            contracts[id]["subject_reference"]["kind"], "profile",
            "{id}"
        );
    }
    for id in ["live.justificante.list", "live.justificante.show"] {
        assert_eq!(admitted(id), Some((id, Kind::Read)), "{id}");
    }
    for action in RowAction::ALL {
        let word = serde_json::to_value(action).unwrap();
        assert_eq!(RowAction::served(word.as_str().unwrap()), Some(action));
    }
}

#[test]
fn the_outcome_table_reads_every_row_action_and_justificante_read() {
    let tally = |captured: u64, reached: u64| {
        json!({"captured_count": captured, "reached_count": reached,
            "calculation_observation_count": 0, "filing_evidence_stamped_count": 0,
            "filing_evidence_conflict_count": 1})
    };
    for id in ["live.filed-capture.single", "live.filed-capture.source"] {
        assert_eq!(
            table::succeeded(id, &tally(2, 2)),
            (Outcome::Brought, Counts { new: 2, changed: 1 }),
            "{id}"
        );
        assert_eq!(
            table::succeeded(id, &tally(0, 1)).0,
            Outcome::Brought,
            "{id}: a declaration already held is found"
        );
        assert_eq!(
            table::succeeded(id, &tally(0, 0)).0,
            Outcome::NothingFound,
            "{id}"
        );
        assert_eq!(table::succeeded(id, &json!({})).0, Outcome::Unknown, "{id}");
    }
    let receipt = json!({"snapshot_id": "a", "filing_evidence_stamped": false});
    assert_eq!(
        table::succeeded("live.justificante.capture", &receipt).0,
        Outcome::Brought
    );
    assert_eq!(
        table::succeeded("live.justificante.capture", &json!({"snapshot_id": "a"})).0,
        Outcome::Unknown
    );
    assert_eq!(
        table::succeeded("live.justificante.list", &json!({"total": 0})).0,
        Outcome::NothingFound
    );
    assert_eq!(
        table::succeeded("live.justificante.list", &json!({"total": 2})).0,
        Outcome::Brought
    );
    assert_eq!(
        table::succeeded("live.justificante.show", &json!({"snapshot_id": "a"})).0,
        Outcome::Brought
    );
    assert_eq!(
        table::succeeded("live.justificante.show", &json!({})).0,
        Outcome::Unknown
    );
}

#[test]
fn a_filed_row_keeps_its_offered_reads_and_their_period_in_the_host() {
    let mut row = served_row();
    offering(&mut row, json!(["recapture", "sources", "receipt"]), "1T");
    let rows = filed_rows(&filed_status(row)).unwrap();
    assert_eq!(
        (rows[0].offered.as_slice(), rows[0].read_period.as_deref()),
        (
            [RowAction::Recapture, RowAction::Sources, RowAction::Receipt].as_slice(),
            Some("1T")
        )
    );
    let reply = serde_json::to_value(&rows).unwrap();
    assert!(reply[0].get("read_period").is_none() && reply[0].get("offered").is_none());

    for (reads, period) in [
        (json!(["submit"]), json!("1T")),
        (json!(["receipt", "recapture"]), json!("1T")),
        (json!(["recapture", "recapture"]), json!("1T")),
        (json!(["recapture"]), Value::Null),
        (json!([]), json!("1T")),
        (json!(["recapture"]), json!("../1T")),
        (json!("recapture"), json!("1T")),
    ] {
        let mut row = served_row();
        row["remote_reads"] = reads.clone();
        row["read_period"] = period.clone();
        assert!(filed_rows(&filed_status(row)).is_err(), "{reads} {period}");
    }
    let mut unseen = served_row();
    unseen["aeat_shown_at"] = Value::Null;
    unseen["match"] = json!("local_only");
    unseen["differences"] = json!([]);
    offering(&mut unseen, json!(["recapture", "receipt"]), "1T");
    assert!(
        filed_rows(&filed_status(unseen)).is_err(),
        "a receipt needs a declaration AEAT showed"
    );
}

fn annual_row() -> Value {
    let mut row = served_row();
    row["modelo"] = json!("100");
    row["period"] = Value::Null;
    offering(&mut row, json!(["recapture", "receipt"]), "0A");
    row
}

#[test]
fn rows_are_served_under_stable_host_keys_with_where_each_action_stands() {
    let identity = json!({"session": 1});
    let mut book = rows::Book::default();
    let mut periodic = served_row();
    offering(
        &mut periodic,
        json!(["recapture", "sources", "receipt"]),
        "1T",
    );
    let status = json!({"status": {"areas": [{
        "area": "filed_declarations", "filed_rows": [periodic, annual_row()]}]}});

    let first = published(&mut book, &identity, filed_rows(&status).unwrap());
    let again = published(&mut book, &identity, filed_rows(&status).unwrap());
    assert_eq!(
        first, again,
        "a key names the same declaration for the session"
    );
    let keys: Vec<_> = first.iter().map(|row| row.key.clone().unwrap()).collect();
    assert_eq!(keys.len(), 2);
    assert_ne!(keys[0], keys[1]);
    let reply = serde_json::to_string(&first).unwrap();
    leaks(&reply);
    assert!(
        !reply.contains("0A"),
        "the period token of an annual read stays in the host"
    );
    assert_eq!(
        serde_json::to_value(&first[1].actions).unwrap(),
        json!([{"action": "recapture", "state": "idle", "reason": null},
            {"action": "receipt", "state": "idle", "reason": null}])
    );

    // The payload is built from the served coordinates only.
    let served = book
        .claim(&identity, &keys[1], RowAction::Receipt, false)
        .unwrap();
    assert_eq!(
        rows::payload("p", &served),
        Some(json!({"profile_id": "p", "modelo": "100", "year": 2025, "period": "0A"}))
    );
    assert_eq!(
        book.claim(&identity, &keys[1], RowAction::Receipt, false),
        Err(rows::Refusal::Busy)
    );
    let running = published(&mut book, &identity, filed_rows(&status).unwrap());
    assert_eq!(running[1].actions[1].state, rows::ActionState::Running);
    book.settle(
        &identity,
        &keys[1],
        RowAction::Receipt,
        Outcome::Failed(Reason::SessionEnded),
    );
    let failed = published(&mut book, &identity, filed_rows(&status).unwrap());
    assert_eq!(
        serde_json::to_value(&failed[1].actions[1]).unwrap(),
        json!({"action": "receipt", "state": "failed", "reason": "session_ended"})
    );

    // Only an offered action of a served row, for the session that was served it.
    assert_eq!(
        book.claim(&identity, &keys[1], RowAction::Sources, false),
        Err(rows::Refusal::Invalid)
    );
    for key in ["row-99", "row-", "row-01x", "303-2025-1T", ""] {
        assert_eq!(
            book.claim(&identity, key, RowAction::Recapture, false),
            Err(rows::Refusal::Invalid),
            "{key}"
        );
    }
    assert_eq!(
        book.claim(
            &json!({"session": 2}),
            &keys[0],
            RowAction::Recapture,
            false
        ),
        Err(rows::Refusal::Invalid)
    );
    let other = published(&mut book, &json!({"session": 2}), Vec::new());
    assert!(other.is_empty());
    assert_eq!(
        book.claim(&identity, &keys[0], RowAction::Recapture, false),
        Err(rows::Refusal::Invalid),
        "another session's book discarded this one"
    );
}

#[test]
fn an_unknown_row_action_runs_again_only_once_the_person_was_told() {
    let identity = json!({"session": 1});
    let mut book = rows::Book::default();
    let status = json!({"status": {"areas": [{
        "area": "filed_declarations", "filed_rows": [annual_row()]}]}});
    let key = published(&mut book, &identity, filed_rows(&status).unwrap())[0]
        .key
        .clone()
        .unwrap();
    book.claim(&identity, &key, RowAction::Recapture, false)
        .unwrap();
    book.settle(&identity, &key, RowAction::Recapture, Outcome::Unknown);
    let shown = published(&mut book, &identity, filed_rows(&status).unwrap());
    assert_eq!(shown[0].actions[0].state, rows::ActionState::Unknown);
    assert_eq!(
        book.claim(&identity, &key, RowAction::Recapture, false),
        Err(rows::Refusal::Unknown)
    );
    assert!(
        book.claim(&identity, &key, RowAction::Recapture, true)
            .is_ok()
    );
}

#[test]
fn a_settled_row_action_reads_as_its_outcome_and_reason() {
    assert_eq!(
        serde_json::to_value(row_settled(Outcome::Failed(Reason::NoAccess))).unwrap(),
        json!({"outcome": "failed", "reason": "no_access"})
    );
    assert_eq!(
        serde_json::to_value(row_settled(Outcome::Unknown)).unwrap(),
        json!({"outcome": "unknown", "reason": null})
    );
    assert_eq!(
        serde_json::to_value(row_settled(Outcome::NothingFound)).unwrap(),
        json!({"outcome": "nothing_found", "reason": null})
    );
}

// The reads that follow the status read's served scope.

fn queue_area(run: &Run, area: Area) -> Vec<queue::ItemView> {
    run.snapshot()
        .areas
        .into_iter()
        .find(|view| view.area == area)
        .map(|view| view.items)
        .unwrap_or_default()
}

fn listed(documents: &[&str]) -> Settled {
    Settled {
        outcome: Outcome::Brought,
        documents: Some(documents.iter().map(|d| (*d).to_owned()).collect()),
        ..Settled::default()
    }
}
fn document(certificado: &str) -> Step {
    Step::Document(certificado.to_owned())
}

#[tokio::test]
async fn the_documents_served_to_bring_run_after_the_notifications_list_once_each() {
    let driver = Scripted::new(|step, times| match step {
        Step::Notifications => listed(&["1001", "1002", "1001"]),
        _ => brought(step, times),
    });
    let (run, driver) = follow(&plan(json!({"areas": ["iva", "notifications"]})), driver).await;
    assert_eq!(
        driver.ran(),
        [
            Step::Notifications,
            document("1001"),
            document("1002"),
            Step::Iva,
            Step::Wallet
        ]
    );
    let snapshot = queue::lock(&run).snapshot();
    let parts: Vec<_> = snapshot.areas[0].items.iter().map(|i| i.part).collect();
    assert_eq!(
        parts,
        [
            Some(queue::Part::List),
            Some(queue::Part::Document),
            Some(queue::Part::Document)
        ]
    );
    assert_eq!(snapshot.areas[1].items[1].part, Some(queue::Part::Wallet));
    // A list read again adds no item for a document the area already holds.
    assert_eq!(
        queue::lock(&run).retry(Area::Notifications, None, true),
        Err(queue::Refusal::Refused)
    );
}

#[tokio::test]
async fn a_notifications_list_that_did_not_settle_asks_for_no_document() {
    for outcome in [Outcome::Unknown, Outcome::Failed(Reason::Other)] {
        let driver = Scripted::new(move |step, _| match step {
            Step::Notifications => Settled {
                outcome,
                ..listed(&["1001"])
            },
            _ => Settled::of(Outcome::Brought),
        });
        let (run, driver) = follow(&plan(json!({"areas": ["notifications"]})), driver).await;
        assert_eq!(driver.ran(), [Step::Notifications]);
        assert_eq!(queue::lock(&run).snapshot().areas[0].items.len(), 1);
    }
}

#[tokio::test]
async fn documents_left_by_a_stop_or_an_ended_session_are_carried_on_by_resume_only() {
    let mut driver = Scripted::new(|step, times| match step {
        Step::Notifications => listed(&["1001", "1002"]),
        Step::Document(id) if id == "1001" && times == 1 => session_ended("none"),
        _ => brought(step, times),
    });
    driver.during = Box::new(|_, _| {});
    let (run, driver) = follow(&plan(json!({"areas": ["notifications"]})), driver).await;
    assert_eq!(queue::lock(&run).state, RunState::Paused);
    assert!(states(&run).contains(&(Area::Notifications, None, ItemState::NotStarted)));
    assert_eq!(queue::lock(&run).resume(), Ok(true));
    again(&run, &driver).await;
    assert_eq!(
        driver.ran(),
        [
            Step::Notifications,
            document("1001"),
            document("1001"),
            document("1002")
        ]
    );
    assert_eq!(queue::lock(&run).state, RunState::Done);

    let mut driver = Scripted::new(|step, _| match step {
        Step::Notifications => listed(&["1001"]),
        _ => Settled::of(Outcome::Brought),
    });
    driver.during = Box::new(|step, run| {
        if *step == Step::Notifications {
            queue::lock(run).stop();
        }
    });
    let (run, driver) = follow(&plan(json!({"areas": ["notifications"]})), driver).await;
    assert_eq!(driver.ran(), [Step::Notifications]);
    assert_eq!(queue::lock(&run).state, RunState::Stopped);
    let items = &queue::lock(&run).snapshot().areas[0].items;
    assert_eq!(items[1].state, ItemState::NotStarted);
}

#[tokio::test]
async fn a_read_served_as_not_available_is_never_resumed_or_retried() {
    let driver = Scripted::new(|step, times| match step {
        Step::Verify("live.verify.nif-iva") => {
            Settled::of(Outcome::NotAvailable(Reason::SignInMethod))
        }
        Step::Wallet => Settled::of(Outcome::NotAvailable(Reason::NoPeriod)),
        _ => brought(step, times),
    });
    let (run, _) = follow(&plan(json!({"areas": ["identity", "iva"]})), driver).await;
    let snapshot = queue::lock(&run).snapshot();
    let identity = &snapshot.areas[0];
    assert_eq!(
        (identity.items[0].state, identity.items[0].reason),
        (ItemState::NotAvailable, Some(Reason::SignInMethod))
    );
    assert_eq!(
        identity.outcome,
        Some(crate::shell::aeat_sync::outcome::Word::Brought)
    );
    assert_eq!(snapshot.areas[1].items[1].reason, Some(Reason::NoPeriod));
    let item = identity.items[0].item;
    assert_eq!(
        queue::lock(&run).retry(Area::Identity, Some(item), true),
        Err(queue::Refusal::Refused)
    );
    assert_eq!(
        queue::lock(&run).retry(Area::Identity, None, true),
        Err(queue::Refusal::Refused)
    );
}

#[test]
fn the_driver_reads_only_the_scope_the_status_read_serves() {
    let status = json!({"status": {
        "identity_checks": [
            {"check": "nif_iva", "unavailable": "certificate_sign_in_required"},
            {"check": "tgvi", "unavailable": null}],
        "iva_wallet_target": {"filing_year": 2025, "period": "4T"},
        "notification_documents": [{"certificado_id": "1001"}, {"certificado_id": "1002"}]}});
    assert_eq!(
        check_unavailable(&status, "live.verify.nif-iva"),
        Some(true)
    );
    assert_eq!(check_unavailable(&status, "live.verify.tgvi"), Some(false));
    assert_eq!(check_unavailable(&status, "live.unlisted"), None);
    assert_eq!(wallet_target(&status), Some(Some((2025, "4T".to_owned()))));
    assert_eq!(
        documents_to_bring(&status),
        Some(vec!["1001".to_owned(), "1002".to_owned()])
    );
    let none = json!({"status": {"iva_wallet_target": null, "notification_documents": []}});
    assert_eq!(wallet_target(&none), Some(None));
    assert_eq!(documents_to_bring(&none), Some(Vec::new()));
    assert_eq!(check_unavailable(&none, "live.verify.tgvi"), None);
    for refused in [
        json!({"status": {"iva_wallet_target": {"filing_year": 2025, "period": "../x"}}}),
        json!({"status": {"iva_wallet_target": {"filing_year": "2025", "period": "4T"}}}),
        json!({}),
    ] {
        assert_eq!(wallet_target(&refused), None, "{refused}");
    }
    let bad = json!({"status": {"notification_documents": [{"certificado_id": "a/b"}]}});
    assert_eq!(documents_to_bring(&bad), None);
}
