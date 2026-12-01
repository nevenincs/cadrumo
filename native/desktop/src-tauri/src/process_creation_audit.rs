//! Every process the host creates is created inside the process-creation lock.
//!
//! On Windows a pipe end a helper inherits is inheritable only while its own
//! creation holds that lock, so a creation outside it could receive the end.
//! This check reads the host's production sources and fails on a creation
//! call that is not made inside the lock and is not listed below with the
//! reason it cannot receive such an end.
use std::{fs, path::Path};

/// Calls that create a process.
const CREATIONS: [&str; 4] = [".spawn()", ".output()", "opener::open(", "spawn_command("];
/// A creation counts as locked when its statement is passed to one of these.
const LOCKS: [&str; 2] = ["creation::run(", "creation::spawn_within("];
/// Creations outside the lock, each with why it cannot inherit a helper's end.
const OUTSIDE_THE_LOCK: [(&str, &str); 1] = [
    // portable-pty calls CreateProcessW with bInheritHandles FALSE: the child
    // receives the pseudoconsole and no inherited handle.
    ("terminal/session.rs", "spawn_command("),
];

/// The production part of a source file: everything before its first
/// top-level test module.
fn production(text: &str) -> &str {
    let mut offset = 0;
    let mut previous = "";
    for line in text.split_inclusive('\n') {
        let module = line.starts_with("mod ")
            || line.starts_with("pub mod ")
            || line.starts_with("pub(crate) mod ");
        if module && previous.starts_with("#[cfg(") && previous.contains("test") {
            return &text[..offset - previous.len()];
        }
        previous = line;
        offset += line.len();
    }
    text
}

fn is_test_file(path: &Path) -> bool {
    let name = path
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("");
    name == "tests.rs"
        || name.ends_with("_tests.rs")
        || path.components().any(|part| part.as_os_str() == "tests")
        || path.ends_with("process_creation_audit.rs")
}

fn sources(directory: &Path, found: &mut Vec<std::path::PathBuf>) {
    for entry in fs::read_dir(directory).unwrap() {
        let path = entry.unwrap().path();
        if path.is_dir() {
            sources(&path, found);
        } else if path.extension().is_some_and(|extension| extension == "rs") {
            found.push(path);
        }
    }
}

/// Every creation in `text` not made inside the lock, as `line: text`.
fn unlocked(text: &str) -> Vec<(usize, String)> {
    let lines: Vec<&str> = text.lines().collect();
    let mut found = Vec::new();
    for (index, line) in lines.iter().enumerate() {
        let Some(creation) = CREATIONS.iter().find(|creation| line.contains(*creation)) else {
            continue;
        };
        // `.output()` and `.spawn()` also name methods of non-process types;
        // a process creation is built from a command in the same statement.
        // The statement runs from the end of the one before it to this line.
        let before = lines[index.saturating_sub(12)..index].join("\n");
        let start = before.rfind(';').map_or(0, |end| end + 1);
        let statement = format!("{}\n{line}", &before[start..]);
        let process = !matches!(*creation, ".spawn()" | ".output()")
            || statement.contains("command")
            || statement.contains("Command");
        if process && !LOCKS.iter().any(|lock| statement.contains(lock)) {
            found.push((index + 1, line.trim().to_owned()));
        }
    }
    found
}

#[test]
fn every_process_the_host_creates_is_created_inside_the_creation_lock() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
    let mut files = Vec::new();
    sources(&root, &mut files);
    assert!(files.len() > 50, "the host's sources were not found");
    let mut outside = Vec::new();
    let mut used = Vec::new();
    for path in files.iter().filter(|path| !is_test_file(path)) {
        let relative = path
            .strip_prefix(&root)
            .unwrap()
            .to_string_lossy()
            .replace('\\', "/");
        let text = fs::read_to_string(path).unwrap();
        for (line, call) in unlocked(production(&text)) {
            let listed = OUTSIDE_THE_LOCK
                .iter()
                .find(|(file, creation)| relative == *file && call.contains(creation));
            if let Some(listed) = listed {
                used.push(*listed);
            } else {
                outside.push(format!("{relative}:{line}: {call}"));
            }
        }
    }
    assert!(
        outside.is_empty(),
        "create these processes inside cadrumo_application::process::creation::run: {outside:#?}"
    );
    let stale: Vec<_> = OUTSIDE_THE_LOCK
        .iter()
        .filter(|listed| !used.contains(listed))
        .collect();
    assert!(
        stale.is_empty(),
        "these listed creations no longer exist: {stale:?}"
    );
}

#[test]
fn the_check_finds_a_creation_outside_the_lock_and_accepts_one_inside() {
    let outside = "fn start(mut command: Command) {\n    let child = command.spawn();\n}\n";
    assert_eq!(unlocked(outside).len(), 1);
    let inside =
        "fn start(mut command: Command) {\n    let child = creation::run(|| command.spawn());\n}\n";
    assert!(unlocked(inside).is_empty());
    let opened = "fn open(url: &str) {\n    opener::open(url)\n}\n";
    assert_eq!(unlocked(opened).len(), 1);
    let tested = "fn a() {}\n#[cfg(test)]\nmod tests {\n    fn b(c: Command) { c.spawn(); }\n}\n";
    assert!(unlocked(production(tested)).is_empty());
}
