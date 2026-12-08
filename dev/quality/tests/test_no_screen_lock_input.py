"""A system screen lock is never an input to Cadrumo's access.

Access follows only Cadrumo's own sign-in session and the runtime: sign-in,
sign-out, idle and absolute expiry, a switch of profile and the profile
lock-down. The lock of the person's desktop ends, refuses, pauses and replaces
nothing, on Windows, Linux and macOS alike. The contract that carried a lock
observation, and the readers that produced one, have been removed. This gate
keeps both out of the shipped source.

It rejects two kinds of text below ``src/`` and ``native/``:

* the removed contract names, each matched as a whole name in any form (an
  identifier, a string key, a ``getattr`` name or a camelCase field) so that
  kept names built from the same words (``profile_lock_state``, the profile
  lock-down, Cadrumo's own session lock and the manager's instance lock) never
  hit. The AEAT acquisition lock alone may say ``lock_state``: it reports its
  own state under that key, which is not a login context and observes no
  screen;
* each system's screen-lock observation interfaces: the Windows session lock
  and unlock notification codes and session-state flags, the macOS console
  and session screen-lock keys and notifications, and the Linux screen-saver
  and screen-shield bus interfaces and the login manager's locked hint. The
  Windows codes are allowed in exactly one place, the notification filter that
  discards them, and there only in their constant definitions and one
  ``not in`` test that names both codes and has no ``else`` branch.

The Windows reader that took the lock from the ``WTSINFOEX`` session flags is
guarded here only by the removed names; the runtime's behaviour tests own the
property that no session flag ends, refuses or pauses access.

The scan reads source files, as the repository's filesystem inclusion policy
lists them, and skips the test surface: a test posts a lock code to prove the
runtime ignores it, which is evidence of the boundary rather than a breach.
No Git history is read.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

import pytest

from dev.first_party_source import is_test_source
from dev.paths import REPO_ROOT, UTF_8
from dev.source_tree import repository_files

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_SCANNED_ROOTS: Final[tuple[str, ...]] = ("src", "native")
"""The shipped trees: the Python packages and the native host, window and manager."""

_SOURCE_SUFFIXES: Final = frozenset(
    {
        ".py",
        ".pyi",
        ".rs",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".js",
        ".mjs",
        ".cjs",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".m",
        ".mm",
        ".swift",
        ".kt",
        ".ps1",
        ".psm1",
        ".sh",
        ".cmake",
    }
)
_SOURCE_NAMES: Final = frozenset({"CMakeLists.txt"})
_PYTHON_SUFFIXES: Final = frozenset({".py", ".pyi"})

REMOVED_NAMES: Final[tuple[str, ...]] = (
    "OsLockState",
    "OS_LOCKED",
    "os_locked",
    "originating_lock_unknown",
    "lock_state",
    "lockState",
)
"""Removed contract names, matched as whole names wherever they stand."""

REMOVED_NAME_ALLOWANCES: Final[dict[str, frozenset[str]]] = {
    "lock_state": frozenset({"src/cadrumo/application/auth/acquisition_lock.py"}),
}
"""The one module that keeps a removed name for an unrelated meaning: the AEAT acquisition lock's state."""

_WINDOWS_SESSION_CODES: Final = re.compile(r"(?<![A-Za-z0-9])_*WTS_SESSION_(?:UN)?LOCK(?![A-Za-z0-9_])")
_WINDOWS_SESSION_STATES: Final = re.compile(r"(?<![A-Za-z0-9])_*WTS_SESSIONSTATE_(?:UN)?LOCK(?![A-Za-z0-9_])")

SCREEN_LOCK_INTERFACES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("Windows session lock notification code", _WINDOWS_SESSION_CODES),
    ("Windows session lock state flag", _WINDOWS_SESSION_STATES),
    ("macOS session screen-lock key", re.compile(r"\bCGSSessionScreenIsLocked\b")),
    ("macOS console screen-lock key", re.compile(r"\bIOConsoleLocked\b")),
    ("macOS screen-lock notification", re.compile(r"\bcom\.apple\.screenIs(?:Un)?[Ll]ocked\b")),
    ("Linux screen-saver interface", re.compile(r"screen[_-]?saver", re.IGNORECASE)),
    ("Linux screen-shield interface", re.compile(r"screen[_-]?shield", re.IGNORECASE)),
    ("Linux login manager locked hint", re.compile(r"\bLockedHint\b")),
)
"""Each system's screen-lock observation interfaces, by the spelling a reader would use."""

WINDOWS_DISCARD_FILTER: Final = "src/cadrumo_runtime/adapters/windows_session_notifications.py"
"""The one module that names the Windows lock codes, to discard them."""

_DISCARD_FILTER_CODES: Final = frozenset({"_WTS_SESSION_LOCK", "_WTS_SESSION_UNLOCK"})
"""The two codes as the discard filter names them."""


@dataclass(frozen=True, slots=True)
class ScreenLockFinding:
    """One source line that names a removed contract name or reads a screen lock."""

    path: str
    line: int
    reason: str


def _whole_name(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")


_REMOVED_NAME_PATTERNS: Final = tuple((name, _whole_name(name)) for name in REMOVED_NAMES)


def is_scanned_source(relative: str) -> bool:
    """Return whether the gate reads ``relative``: a shipped source file outside the test surface."""
    path = PurePosixPath(relative)
    if path.suffix not in _SOURCE_SUFFIXES and path.name not in _SOURCE_NAMES:
        return False
    return not is_test_source(path)


def _code_names(node: ast.AST) -> list[ast.Name]:
    return [child for child in ast.walk(node) if isinstance(child, ast.Name) and child.id in _DISCARD_FILTER_CODES]


def _is_definition(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in _DISCARD_FILTER_CODES
        and isinstance(node.value, ast.Constant)
        and type(node.value.value) is int
    )


def _is_discarding_test(node: ast.AST) -> bool:
    if not isinstance(node, ast.If) or node.orelse:
        return False
    test = node.test
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.NotIn)):
        return False
    (members,) = test.comparators
    if not isinstance(members, ast.Tuple) or _code_names(test.left):
        return False
    names = [element.id for element in members.elts if isinstance(element, ast.Name)]
    return len(names) == len(members.elts) == 2 and set(names) == _DISCARD_FILTER_CODES


def _discard_filter_allowed_lines(source: str) -> frozenset[int]:
    """Return the lines whose every code reference is a definition or the one discarding ``not in`` test."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return frozenset[int]()
    allowed: set[int] = set()
    for statement in tree.body:
        if _is_definition(statement):
            allowed.update(id(name) for name in _code_names(statement))
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _is_discarding_test(node):
            allowed.update(id(name) for name in _code_names(node.test))
    by_line: dict[int, bool] = {}
    for name in _code_names(tree):
        by_line[name.lineno] = by_line.get(name.lineno, True) and id(name) in allowed
    return frozenset(line for line, every in by_line.items() if every)


_LINE_SENTINELS: Final[tuple[str, ...]] = (
    "oslockstate",
    "lock_state",
    "lockstate",
    "os_locked",
    "originating_lock_unknown",
    "wts_session",
    "cgssessionscreenislocked",
    "ioconsolelocked",
    "com.apple.screenis",
    "saver",
    "shield",
    "lockedhint",
)
"""A lowercase fragment of every line pattern, so a file that holds none is passed over at once."""


def _line_findings(relative: str, source: str) -> list[ScreenLockFinding]:
    findings: list[ScreenLockFinding] = []
    lowered = source.lower()
    if not any(sentinel in lowered for sentinel in _LINE_SENTINELS):
        return findings
    allowed_codes = _discard_filter_allowed_lines(source) if relative == WINDOWS_DISCARD_FILTER else frozenset()
    names = [
        (name, pattern)
        for name, pattern in _REMOVED_NAME_PATTERNS
        if relative not in REMOVED_NAME_ALLOWANCES.get(name, frozenset())
    ]
    for number, text in enumerate(source.splitlines(), start=1):
        findings.extend(
            ScreenLockFinding(relative, number, f"removed contract name {name!r}")
            for name, pattern in names
            if pattern.search(text)
        )
        for label, pattern in SCREEN_LOCK_INTERFACES:
            if not pattern.search(text):
                continue
            if pattern is _WINDOWS_SESSION_CODES and number in allowed_codes:
                continue
            findings.append(ScreenLockFinding(relative, number, f"reads a screen lock: {label}"))
    return findings


def screen_lock_findings(relative: str, source: str) -> tuple[ScreenLockFinding, ...]:
    """Report every line of one source file that names a removed name or a screen-lock interface."""
    return tuple(sorted(_line_findings(relative, source), key=lambda finding: (finding.line, finding.reason)))


def scan_tree(root: Path) -> tuple[tuple[ScreenLockFinding, ...], int]:
    """Scan ``src/`` and ``native/`` below ``root``; return the findings and the number of files read."""
    findings: list[ScreenLockFinding] = []
    read = 0
    for relative in repository_files(root, under=_SCANNED_ROOTS):
        if not is_scanned_source(relative):
            continue
        source = (root / relative).read_text(encoding=UTF_8)
        read += 1
        findings.extend(screen_lock_findings(relative, source))
    return tuple(findings), read


def _reported(findings: tuple[ScreenLockFinding, ...]) -> str:
    return "\n".join(f"{finding.path}:{finding.line}: {finding.reason}" for finding in findings)


def _plant(root: Path, relative: str, source: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding=UTF_8)


_DISCARD_FILTER_SOURCE: Final = (
    "_WM_WTSSESSION_CHANGE = 0x02B1\n"
    "_WTS_SESSION_LOCK = 0x7\n"
    "_WTS_SESSION_UNLOCK = 0x8\n"
    "\n"
    "\n"
    "def procedure(message: int, change: int, changed) -> None:\n"
    "    if message == _WM_WTSSESSION_CHANGE:\n"
    "        if change not in (_WTS_SESSION_LOCK, _WTS_SESSION_UNLOCK):\n"
    "            changed()\n"
)


def test_the_shipped_tree_reads_no_screen_lock() -> None:
    findings, read = scan_tree(REPO_ROOT)

    # A walk that read nothing would pass for a clean tree.
    assert read > 0, "the gate read no source below src/ and native/"
    assert (REPO_ROOT / WINDOWS_DISCARD_FILTER).is_file(), "the one allowed Windows discard filter has moved"
    assert not findings, f"a screen lock is read as an input:\n{_reported(findings)}"


@pytest.mark.parametrize("name", REMOVED_NAMES)
@pytest.mark.parametrize("relative", ["src/cadrumo_runtime/host/login.py", "native/manager/src/login.rs"])
def test_each_removed_name_is_found_in_a_planted_fixture(tmp_path: Path, name: str, relative: str) -> None:
    _plant(tmp_path, relative, f"value = {name}\n")

    findings, read = scan_tree(tmp_path)

    assert read == 1
    assert [finding.reason for finding in findings] == [f"removed contract name {name!r}"]


@pytest.mark.parametrize(
    ("relative", "source"),
    [
        ("src/cadrumo_runtime/host/login.py", "@dataclass\nclass Login:\n    lock_state: str\n"),
        ("src/cadrumo_runtime/host/login.py", "def lock(login) -> bool:\n    return login.lock_state == 'locked'\n"),
        ("native/desktop/src-tauri/src/login.rs", "struct Login { lock_state: u8 }\n"),
        ("src/cadrumo_runtime/host/login.py", "def lock(login: dict) -> str:\n    return login['lock_state']\n"),
        ("src/cadrumo_runtime/host/login.py", "def lock(login) -> str:\n    return getattr(login, 'lock_state')\n"),
        (
            "native/desktop/src/features/login/login.ts",
            "export interface Login {\n  lockState: string;\n}\n",
        ),
    ],
    ids=["python-field", "python-attribute", "rust-field", "python-string-key", "python-getattr", "ts-camel-case"],
)
def test_the_login_context_lock_state_is_found_in_a_planted_fixture(tmp_path: Path, relative: str, source: str) -> None:
    _plant(tmp_path, relative, source)

    findings, _read = scan_tree(tmp_path)

    assert [finding.reason for finding in findings] in (
        ["removed contract name 'lock_state'"],
        ["removed contract name 'lockState'"],
    )


def test_the_acquisition_lock_allowance_is_bound_to_its_module(tmp_path: Path) -> None:
    _plant(tmp_path, "src/cadrumo/application/auth/acquisition_status.py", 'fields = {"lock_state": state}\n')

    findings, _read = scan_tree(tmp_path)

    assert [finding.reason for finding in findings] == ["removed contract name 'lock_state'"]


_INTERFACE_FIXTURES: Final[tuple[tuple[str, str, str], ...]] = (
    (
        "Windows session lock notification code",
        "src/cadrumo_runtime/adapters/session_watch.py",
        "if change == _WTS_SESSION_LOCK:\n    revoke()\n",
    ),
    (
        "Windows session lock notification code",
        "native/manager/src/windows/session.rs",
        "if reason == WTS_SESSION_UNLOCK { resume(); }\n",
    ),
    (
        "Windows session lock state flag",
        "native/manager/src/windows/session.rs",
        "let locked = flags == WTS_SESSIONSTATE_LOCK;\n",
    ),
    (
        "macOS session screen-lock key",
        "native/manager/src/macos/activity.rs",
        'let key = Owned::key(b"CGSSessionScreenIsLocked")?;\n',
    ),
    (
        "macOS console screen-lock key",
        "src/cadrumo_runtime/adapters/macos_console.py",
        'locked = registry["IOConsoleLocked"]\n',
    ),
    (
        "macOS screen-lock notification",
        "native/desktop/src-tauri/src/lock.rs",
        'observe("com.apple.screenIsLocked");\n',
    ),
    (
        "Linux screen-saver interface",
        "src/cadrumo_runtime/adapters/linux_session.py",
        'bus.get("org.freedesktop.ScreenSaver").GetActive()\n',
    ),
    (
        "Linux screen-shield interface",
        "native/manager/src/linux/shell.js",
        "Main.screenShield.connect('locked-changed', changed);\n",
    ),
    (
        "Linux screen-shield interface",
        "src/cadrumo_runtime/adapters/linux_session.py",
        'proxy = bus.get("org.gnome.Shell.ScreenShield")\n',
    ),
    (
        "Linux login manager locked hint",
        "src/cadrumo_runtime/adapters/linux_session.py",
        'locked = session.get_property("LockedHint")\n',
    ),
)


@pytest.mark.parametrize(
    ("label", "relative", "source"),
    _INTERFACE_FIXTURES,
    ids=[f"{label}-{PurePosixPath(relative).suffix[1:]}" for label, relative, _source in _INTERFACE_FIXTURES],
)
def test_each_screen_lock_interface_is_found_in_a_planted_fixture(
    tmp_path: Path, label: str, relative: str, source: str
) -> None:
    _plant(tmp_path, relative, source)

    findings, read = scan_tree(tmp_path)

    assert read == 1
    assert [finding.reason for finding in findings] == [f"reads a screen lock: {label}"]


def test_every_interface_has_a_planted_fixture() -> None:
    planted = {label for label, _relative, _source in _INTERFACE_FIXTURES}

    assert planted == {label for label, _pattern in SCREEN_LOCK_INTERFACES}


def test_the_windows_discard_filter_passes_in_its_one_module(tmp_path: Path) -> None:
    _plant(tmp_path, WINDOWS_DISCARD_FILTER, _DISCARD_FILTER_SOURCE)

    findings, read = scan_tree(tmp_path)

    assert read == 1
    assert not findings, _reported(findings)


def test_the_windows_discard_filter_is_found_in_any_other_module(tmp_path: Path) -> None:
    _plant(tmp_path, "src/cadrumo_runtime/adapters/session_watch.py", _DISCARD_FILTER_SOURCE)

    findings, _read = scan_tree(tmp_path)

    assert {finding.line for finding in findings} == {2, 3, 8}


@pytest.mark.parametrize(
    ("replacement", "line"),
    [
        (
            "        if change not in (_WTS_SESSION_LOCK, _WTS_SESSION_UNLOCK):\n"
            "            changed()\n"
            "        else:\n"
            "            revoke()\n",
            8,
        ),
        (
            "        if change not in (_WTS_SESSION_LOCK, _WTS_SESSION_UNLOCK):\n"
            "            changed()\n"
            "        elif change == 0x7:\n"
            "            revoke()\n",
            8,
        ),
        (
            "        if change not in (_WTS_SESSION_LOCK, _WTS_SESSION_LOCK):\n            changed()\n",
            8,
        ),
        (
            "        if change not in (_WTS_SESSION_LOCK, _WTS_SESSION_UNLOCK) or locked(change):\n"
            "            changed()\n",
            8,
        ),
    ],
    ids=["else-branch", "elif-branch", "one-code-twice", "widened-test"],
)
def test_the_discard_filter_may_not_branch_on_a_code(tmp_path: Path, replacement: str, line: int) -> None:
    head, _sep, _tail = _DISCARD_FILTER_SOURCE.partition("        if change not in")
    _plant(tmp_path, WINDOWS_DISCARD_FILTER, head + replacement)

    findings, _read = scan_tree(tmp_path)

    assert [(finding.line, finding.reason) for finding in findings] == [
        (line, "reads a screen lock: Windows session lock notification code")
    ]


def test_the_discard_filter_module_may_not_read_a_code_beyond_discarding_it(tmp_path: Path) -> None:
    source = _DISCARD_FILTER_SOURCE + "\n\ndef locked(change: int) -> bool:\n    return change == _WTS_SESSION_LOCK\n"
    _plant(tmp_path, WINDOWS_DISCARD_FILTER, source)

    findings, _read = scan_tree(tmp_path)

    assert [(finding.line, finding.reason) for finding in findings] == [
        (13, "reads a screen lock: Windows session lock notification code")
    ]


@pytest.mark.parametrize(
    ("relative", "source"),
    [
        (
            "src/cadrumo/application/user_profile/automation_grant.py",
            "@dataclass\nclass Grant:\n    unattended: bool\n    allow_os_lock: bool\n",
        ),
        (
            "src/cadrumo/adapters/persistence/storage/custody/automation_profile_lock.py",
            "def profile_lock_state(self) -> ProfileGlobalLockState:\n    return self.profile_lock_state_value\n",
        ),
        (
            "src/cadrumo/application/user_profile/lock_down.py",
            "def lock_down(record: ProfileGlobalLockRecord) -> ProfileGlobalLockRecord:\n"
            "    return replace(record, globally_locked=True)\n",
        ),
        (
            "src/cadrumo/application/auth/sessions.py",
            "async def _ensure_authenticated_aeat_session_locked(lock) -> None:\n"
            "    BUCKET_SESSION_UNLOCKED = 'storage.bucket_session.unlocked'\n",
        ),
        (
            "native/manager/src/session/instance.rs",
            "pub struct SessionLock { manager_id: String }\n"
            "fn bind(session_lock: &crate::session::instance::SessionLock) {}\n",
        ),
        (
            "src/cadrumo/application/auth/acquisition_lock.py",
            'fields = {"lock_state": status.state.value}\n',
        ),
    ],
    ids=[
        "stored-allow-os-lock",
        "profile-lock-state",
        "profile-lock-down",
        "own-session-lock",
        "manager-instance-lock",
        "acquisition-lock-key",
    ],
)
def test_kept_lock_names_do_not_hit(tmp_path: Path, relative: str, source: str) -> None:
    _plant(tmp_path, relative, source)

    findings, read = scan_tree(tmp_path)

    assert read == 1
    assert not findings, _reported(findings)


def test_the_test_surface_is_not_read(tmp_path: Path) -> None:
    _plant(
        tmp_path,
        "src/cadrumo_runtime/adapters/tests/test_session_watch.py",
        "_WTS_SESSION_LOCK = 0x7\npost(_WTS_SESSION_LOCK)\n",
    )

    findings, read = scan_tree(tmp_path)

    assert (findings, read) == ((), 0)
