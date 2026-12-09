"""The application environment declaration validates, refuses malformed files and compiles in parity."""

from __future__ import annotations

import json
import re
import shutil
import sys
import tomllib
from pathlib import Path

import pytest

from cadrumo.core.config_google_client import decode_desktop_client
from cadrumo.core.package_interpreter import ROLE_IMAGE_OPTION, isolated_interpreter_command
from dev.packaging.google_oauth import GOOGLE_OAUTH_ENV
from dev.paths import REPO_ROOT

from ..application_environment import ContractProvisioning, load_for_build, parse
from ..environment_compile import compile_section
from ..environment_declaration_primitives import DECLARATION, ApplicationEnvironmentError
from ..environment_reference import LaunchRefusedError, reference_define, reference_select
from ..generate import generate
from ..layout import load_layout
from ..synthetic_provisioning import SYNTHETIC_CLIENT_ID
from .google_identity import PUBLISHER_CLIENT_JSON

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_SOURCE = (REPO_ROOT / DECLARATION).read_text(encoding="utf-8")


def _declared_kdf_child_module() -> str:
    """Return the module the declaration's POSIX child invocations launch with ``-m``."""
    modules: set[str] = set()
    for invocation in tomllib.loads(_SOURCE)["invocations"]:
        if invocation["profile"] != "kdf-child" or invocation["platform"] != "posix":
            continue
        arguments = invocation["arguments"]
        for position, argument in enumerate(arguments):
            if argument == {"literal": "-m"}:
                module = arguments[position + 1]["literal"]
                assert isinstance(module, str)
                modules.add(module)
    assert len(modules) == 1
    return modules.pop()


def test_hosted_posix_kdf_command_selects_only_the_exact_child_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "_xoptions", {ROLE_IMAGE_OPTION: "/package/cadrumo"}, raising=False)
    command = isolated_interpreter_command()
    assert command == ("/package/cadrumo", "--role", "python", "-S")
    arguments = (
        *command[3:],
        "-m",
        _declared_kdf_child_module(),
        "--request-fd",
        "3",
        "--result-fd",
        "4",
        "--descriptor-bound",
        "1024",
    )
    declaration = load_for_build(REPO_ROOT)
    assert reference_select(declaration, "posix", "python", arguments) == "kdf-child"
    for invalid in (
        (*arguments[:4], "2", *arguments[5:]),
        (*arguments[:6], "3", *arguments[7:]),
        (*arguments[:8], "not-a-number"),
        (*arguments, "--extra"),
    ):
        assert reference_select(declaration, "posix", "python", invalid) == "python"


@pytest.mark.parametrize("family,target", [("windows", "windows-x86-64"), ("posix", "linux-x86-64")])
def test_publisher_identity_is_compiled_for_every_profile_and_ignores_ambient_overrides(
    monkeypatch: pytest.MonkeyPatch, family: str, target: str
) -> None:
    payload = json.dumps(
        {
            "installed": {
                "client_id": "synthetic-publisher.apps.googleusercontent.com",
                "client_secret": "synthetic-public-client-secret",
                "project_id": "synthetic-publisher",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                "redirect_uris": ["http://localhost"],
            }
        }
    )
    name = "CADRUMO_GOOGLE_OAUTH_CLIENT_JSON"
    monkeypatch.setenv(name, payload)
    declaration = load_for_build(REPO_ROOT)
    layout = load_layout(target)
    section = compile_section(declaration, layout)
    assert section["package_fixed"] == {name: payload}
    package = "C:/package" if family == "windows" else "/package"
    root = "C:/state" if family == "windows" else "/state"
    ambient = {
        "SYSTEMROOT": "C:/Windows",
        "HOME": "/home/test",
        name: "ambient-override",
        **{slot.name: root for slot in declaration.profiles["agent-auth"]["slots"] if slot.required},
    }
    if family == "windows":
        ambient[name.lower()] = "case-folded-override"
    for profile in declaration.profiles:
        defined = reference_define(
            declaration,
            family,
            profile,
            ambient,
            package=package,
            root=root,
            layout_paths=layout["paths"],
            suffix=layout["entrypoint_suffix"],
        )
        assert defined[name] == payload
        assert "ambient-override" not in defined.values()
        assert "case-folded-override" not in defined.values()
    # Each admission is planted into a profile that declares no list of that kind yet.
    for profile, admitted in (
        ("cadrumo-mcp", 'pass = ["CADRUMO_GOOGLE_OAUTH_CLIENT_JSON"]'),
        ("cadrumo-runtime", 'slots = [{ name = "CADRUMO_GOOGLE_OAUTH_CLIENT_JSON", required = false }]'),
    ):
        header = f"[profiles.{profile}]\n"
        planted = _SOURCE.replace(header, header + admitted + "\n", 1)
        with pytest.raises(ApplicationEnvironmentError, match="package_fixed"):
            parse(planted)


@pytest.mark.parametrize("family,target", [("windows", "windows-x86-64"), ("posix", "linux-x86-64")])
def test_the_deployments_evidence_posture_reaches_the_programs_that_decide_off_host_reads(
    family: str, target: str
) -> None:
    posture = {"CADRUMO_EVIDENCE_CLOUD_UPLOAD_PERMITTED": "true", "CADRUMO_EVIDENCE_OFF_HOST_BARRED": "true"}
    declaration = load_for_build(REPO_ROOT)
    layout = load_layout(target)
    package = "C:/package" if family == "windows" else "/package"
    root = "C:/state" if family == "windows" else "/state"
    ambient = {"SYSTEMROOT": "C:/Windows", "HOME": "/home/test", **posture}

    def received(profile: str) -> dict[str, str | None]:
        defined = reference_define(
            declaration,
            family,
            profile,
            ambient,
            package=package,
            root=root,
            layout_paths=layout["paths"],
            suffix=layout["entrypoint_suffix"],
        )
        return {name: defined.get(name) for name in posture}

    # The runtime and the agent service start under the deployment's environment, and the runtime's
    # profile workers (the python image) decide every off-host evidence read and grant.
    for profile in ("cadrumo-runtime", "python", "cadrumo-agent-service"):
        assert received(profile) == posture
    for profile in ("aeat", "cadrumo-mcp"):
        assert received(profile) == dict.fromkeys(posture)


def test_build_settings_are_reserved_for_package_fixed_values() -> None:
    planted = _SOURCE.replace(
        "[profiles.python]\n",
        '[profiles.python]\nfixed = [{ name = "CADRUMO_GOOGLE_OAUTH_CLIENT_JSON", build_setting = "publisher" }]\n',
        1,
    )
    with pytest.raises(ApplicationEnvironmentError, match=r"profiles\.python\.fixed\[0\].*exactly one"):
        parse(planted)


@pytest.mark.parametrize("family", ("windows", "posix"))
def test_operator_sign_in_accepts_metadata_but_not_flags_or_paths(family: str) -> None:
    declaration = load_for_build(REPO_ROOT)
    prefix = ("-m", "cadrumo_agent.cli.main", "auth", "login", "--provider")
    assert reference_select(declaration, family, "cadrumo-agent", (*prefix, "example_provider_2")) == "agent-auth"
    for invalid in ("", "--help", "../other", "a/b", "a\\b", "A", "a b", "a=key", "a" * 65):
        with pytest.raises(LaunchRefusedError):
            reference_select(declaration, family, "cadrumo-agent", (*prefix, invalid))
    with pytest.raises(LaunchRefusedError):
        reference_select(declaration, family, "cadrumo-agent", prefix)


@pytest.mark.parametrize("family", ("windows", "posix"))
def test_browser_code_connect_is_exact_and_uses_the_profile_auth_environment(family: str) -> None:
    declaration = load_for_build(REPO_ROOT)
    prefix = ("-m", "cadrumo_agent.cli.main", "auth", "connect", "--provider")
    suffix = ("--method", "browser-code", "--timeout", "300", "--causes")
    assert reference_select(declaration, family, "cadrumo-agent", (*prefix, "antigravity", *suffix)) == "agent-auth"
    for provider in ("", "../other", "--help", "a/b", "A", "a" * 65):
        with pytest.raises(LaunchRefusedError):
            reference_select(declaration, family, "cadrumo-agent", (*prefix, provider, *suffix))
    for bad in (suffix[:-2], (*suffix[:-1], "301"), (*suffix, "--extra"), ("--method", "browser_code", *suffix[2:])):
        with pytest.raises(LaunchRefusedError):
            reference_select(declaration, family, "cadrumo-agent", (*prefix, "antigravity", *bad))


def test_the_declaration_validates_and_covers_every_built_image() -> None:
    declaration = load_for_build(REPO_ROOT)
    for target in ("windows-x86-64", "linux-x86-64", "macos-arm64"):
        section = compile_section(declaration, load_layout(target))
        assert {profile["image"] for profile in section["profiles"]} == set(section["images"])
    windows = compile_section(declaration, load_layout("windows-x86-64"))
    python = next(profile for profile in windows["profiles"] if profile["name"] == "python")
    assert "SYSTEMROOT" in python["base"] and "HOME" not in python["base"]
    assert "CADRUMO_LOG_LEVEL" in python["operator"]
    runtime = next(profile for profile in windows["profiles"] if profile["name"] == "cadrumo-runtime")
    assert runtime["operator"] == [] and runtime["pins"]
    kdf = next(profile for profile in windows["profiles"] if profile["name"] == "kdf-child")
    assert kdf["inherit"] and kdf["invoked"] and not kdf["pins"] and not kdf["package_path"]


def _without(text: str, line: str) -> str:
    assert line in text
    return text.replace(line, "", 1)


_MALFORMED = {
    "not-toml": "schema = = 1\n",
    "schema-two": _SOURCE.replace("schema = 1", "schema = 2", 1),
    "unknown-kind": _SOURCE.replace(
        'CADRUMO_LOG_LEVEL = { kind = "text", role = "operator" }',
        'CADRUMO_LOG_LEVEL = { kind = "secret", role = "operator" }',
    ),
    "lowercase-name": _SOURCE.replace("CADRUMO_LOG_LEVEL = {", "cadrumo_log_level = {", 1),
    "group-undeclared-name": _SOURCE.replace('  "CADRUMO_LOG_LEVEL",\n', '  "CADRUMO_LOG_LEVELS",\n', 1),
    "group-admits-pin": _SOURCE.replace('package = ["CADRUMO_CLI_REVEAL_IDENTIFIERS",', 'package = ["TEMP",', 1),
    "unknown-profile-key": _SOURCE.replace(
        '[profiles.kdf-child]\nimage = "python"\n', '[profiles.kdf-child]\nimage = "python"\nselector = "env"\n', 1
    ),
    "inherit-with-pins": _SOURCE.replace('base = "inherit"\npins = false', 'base = "inherit"\npins = true', 1),
    "two-defaults": _SOURCE
    + '\n[profiles.python-two]\nimage = "python"\nbase = "groups"\nbase_groups = ["system"]\npins = true\n'
    'path = "package"\n',
    "invocation-undeclared-profile": _SOURCE.replace(
        'profile = "kdf-child"\nplatform = "windows"', 'profile = "kdf"\nplatform = "windows"', 1
    ),
    "argument-kind": _SOURCE.replace('{ slot = "request", kind = "handle" }', '{ slot = "request", kind = "pid" }', 1),
    "pair-undeclared-slot": _SOURCE.replace(
        'distinct = [["request", "result"]]\n\n[[invocations]]',
        'distinct = [["request", "bound"]]\n\n[[invocations]]',
        1,
    ),
    "windows-lowercase-base": _SOURCE.replace(
        '[base.windows]\nsystem = [\n  "SYSTEMROOT",', '[base.windows]\nsystem = [\n  "SystemRoot",', 1
    ),
    "missing-section": _without(_SOURCE, 'external = "CADRUMO_EXTERNAL_BIN_DIRS"\n'),
    "external-default-relative-path": _SOURCE.replace(
        'platform = "posix"\npath = "/usr/local/bin"',
        'platform = "posix"\npath = "usr/local/bin"',
        1,
    ),
    "external-default-undeclared-variable": _SOURCE.replace(
        'platform = "posix"\nvariable = "HOME"',
        'platform = "posix"\nvariable = "PATH"',
        1,
    ),
    "external-default-parent-component": _SOURCE.replace(
        'platform = "windows"\nvariable = "USERPROFILE"\nsubpaths = [".local", "bin"]',
        'platform = "windows"\nvariable = "USERPROFILE"\nsubpaths = [".local", ".."]',
        1,
    ),
    "external-default-unknown-platform": _SOURCE.replace(
        'platform = "macos"\npath = "/opt/homebrew/bin"',
        'platform = "darwin"\npath = "/opt/homebrew/bin"',
        1,
    ),
    "external-default-nonstring-platform": _SOURCE.replace(
        'platform = "macos"\npath = "/opt/homebrew/bin"',
        'platform = ["macos"]\npath = "/opt/homebrew/bin"',
        1,
    ),
}

_FROM = '{ option = "--expect-from", slot = "expected_from", kind = "revision" }'
_HEAD = '{ option = "--expect-head", slot = "expected_head", kind = "revision" }'
# Each planted defect in the optional-argument syntax, with the reason the declaration is refused for it.
_MALFORMED_OPTIONS = {
    "option-takes-a-number": (
        _SOURCE.replace(_FROM, _FROM.replace('"revision" }', '"descriptor" }'), 1),
        "option kind",
    ),
    "option-is-not-a-flag": (_SOURCE.replace(_FROM, _FROM.replace("--expect-from", "expect-from"), 1), "double-dash"),
    "option-with-a-minimum": (_SOURCE.replace(_FROM, _FROM.replace(" }", ", minimum = 1 }"), 1), "unknown"),
    "option-flag-repeated": (_SOURCE.replace(_HEAD, _HEAD.replace("--expect-head", "--expect-from"), 1), "distinct"),
    "option-flag-is-a-literal": (
        _SOURCE.replace('{ literal = "migrate" },', '{ literal = "migrate" },\n  { literal = "--expect-from" },', 1),
        "distinct",
    ),
    "argument-after-the-options": (
        _SOURCE.replace(_HEAD + ",", _HEAD + ',\n  { literal = "trailing" },', 1),
        "options must follow",
    ),
    "pair-over-an-option-slot": (
        _SOURCE.replace(_HEAD + ",\n]\n", _HEAD + ',\n]\ndistinct = [["expected_from", "expected_head"]]\n', 1),
        "declared argument slots",
    ),
    "revision-with-a-minimum": (
        _SOURCE + '\n[[invocations]]\nprofile = "agent-gateway"\nplatform = "all"\n'
        'arguments = [{ literal = "-m" }, { slot = "revision", kind = "revision", minimum = 2 }]\n',
        "numeric",
    ),
    "identical-pattern-for-another-profile": (
        _SOURCE + '\n[[invocations]]\nprofile = "agent-worker"\nplatform = "all"\n'
        'arguments = [{ literal = "-m" }, { literal = "cadrumo_agent.cli.main" }, { literal = "serve" }]\n',
        "share one image and argument pattern",
    ),
}


@pytest.mark.parametrize("text", list(_MALFORMED.values()), ids=list(_MALFORMED))
def test_a_malformed_declaration_is_refused(text: str) -> None:
    assert text != _SOURCE
    with pytest.raises(ApplicationEnvironmentError):
        parse(text)


@pytest.mark.parametrize(("text", "reason"), list(_MALFORMED_OPTIONS.values()), ids=list(_MALFORMED_OPTIONS))
def test_a_malformed_optional_argument_is_refused_for_its_reason(text: str, reason: str) -> None:
    assert text != _SOURCE
    with pytest.raises(ApplicationEnvironmentError, match=reason):
        parse(text)


def test_an_image_without_a_profile_is_refused() -> None:
    text = _SOURCE.replace(
        '[profiles.cadrumo-runtime]\nimage = "cadrumo-runtime"', '[profiles.cadrumo-runtime]\nimage = "relay"', 1
    )
    with pytest.raises(ApplicationEnvironmentError, match="built images"):
        compile_section(parse(text), load_layout("windows-x86-64"))


def _source_tree(tmp_path: Path, declaration: str) -> Path:
    root = tmp_path / "source"
    for relative in (
        "pyproject.toml",
        ".python-version",
        "dev/packaging/release-python-version",
        "native/package-layout.json",
        "native/llamacpp-pins.json",
        "native/platforms",
    ):
        source, destination = REPO_ROOT / relative, root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)
    (root / DECLARATION).write_text(declaration, encoding="utf-8")
    return root


def test_generation_fails_on_a_malformed_declaration(tmp_path: Path) -> None:
    good = _source_tree(tmp_path / "good", _SOURCE)
    generate(good, tmp_path / "good-out", target="windows-x86-64")
    assert (tmp_path / "good-out" / "contract.json").is_file()
    bad = _source_tree(tmp_path / "bad", _MALFORMED["unknown-kind"])
    with pytest.raises(ApplicationEnvironmentError):
        generate(bad, tmp_path / "bad-out", target="windows-x86-64")
    assert not (tmp_path / "bad-out" / "contract.rs").exists()


def _package_fixed_line(contract_rs: str) -> str:
    (line,) = (line for line in contract_rs.splitlines() if line.startswith("pub const LAUNCH_PACKAGE_FIXED:"))
    return line


def test_only_the_package_contract_requires_publisher_provisioning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The source tree has no env/.env and no embedded client, and the build environment none.
    monkeypatch.delenv(GOOGLE_OAUTH_ENV, raising=False)
    root = _source_tree(tmp_path, _SOURCE)
    assert not (root / "env/.env").exists()
    unprovisioned = tmp_path / "unprovisioned"
    generate(root, unprovisioned, target="windows-x86-64", provisioning=ContractProvisioning.NONE)
    contract = json.loads((unprovisioned / "contract.json").read_text(encoding="utf-8"))
    assert contract["application_environment"]["package_fixed"] == {}
    rust = (unprovisioned / "contract.rs").read_text(encoding="utf-8")
    assert _package_fixed_line(rust) == "pub const LAUNCH_PACKAGE_FIXED: &[(&str, &str)] = &[];"
    package = tmp_path / "package"
    with pytest.raises(
        ValueError, match=f"Set {GOOGLE_OAUTH_ENV} in the build environment or env/.env before packaging"
    ):
        generate(root, package, target="windows-x86-64")
    assert not package.exists()


def test_the_unprovisioned_contract_binds_no_value_even_where_provisioning_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A source tree of its own, so only the synthetic client can be selected.
    monkeypatch.setenv(GOOGLE_OAUTH_ENV, PUBLISHER_CLIENT_JSON)
    root = _source_tree(tmp_path, _SOURCE)
    unprovisioned, package = tmp_path / "unprovisioned", tmp_path / "package"
    generate(root, unprovisioned, target="windows-x86-64", provisioning=ContractProvisioning.NONE)
    generate(root, package, target="windows-x86-64")
    bound = json.loads((package / "contract.json").read_text(encoding="utf-8"))["application_environment"]
    assert bound["package_fixed"] == {GOOGLE_OAUTH_ENV: PUBLISHER_CLIENT_JSON}
    client_id = json.loads(PUBLISHER_CLIENT_JSON)["installed"]["client_id"]
    assert client_id in (package / "contract.rs").read_text(encoding="utf-8")
    for name in ("contract.json", "contract.rs", "contract_vectors.rs"):
        assert client_id not in (unprovisioned / name).read_text(encoding="utf-8"), name
    assert (unprovisioned / "contract.h").read_bytes() == (package / "contract.h").read_bytes()


def test_the_synthetic_contract_binds_a_fake_client_without_publisher_provisioning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No build environment value, no env/.env and no embedded client: only a release holds one.
    monkeypatch.delenv(GOOGLE_OAUTH_ENV, raising=False)
    root = _source_tree(tmp_path, _SOURCE)
    synthetic, unprovisioned = tmp_path / "synthetic", tmp_path / "unprovisioned"
    generate(root, synthetic, target="windows-x86-64", provisioning=ContractProvisioning.SYNTHETIC)
    generate(root, unprovisioned, target="windows-x86-64", provisioning=ContractProvisioning.NONE)
    bound = json.loads((synthetic / "contract.json").read_text(encoding="utf-8"))["application_environment"]
    declared = {fixed.name for fixed in parse(_SOURCE).package_fixed}
    assert declared and set(bound["package_fixed"]) == declared
    client = decode_desktop_client(bound["package_fixed"][GOOGLE_OAUTH_ENV])
    assert client is not None and client.client_id == SYNTHETIC_CLIENT_ID
    rust = (synthetic / "contract.rs").read_text(encoding="utf-8")
    assert SYNTHETIC_CLIENT_ID in _package_fixed_line(rust)
    # Only the bound values differ from the contract that binds none.
    assert (synthetic / "contract.h").read_bytes() == (unprovisioned / "contract.h").read_bytes()
    with pytest.raises(ValueError, match=f"Set {GOOGLE_OAUTH_ENV} in the build environment or env/.env"):
        generate(root, tmp_path / "package", target="windows-x86-64")


_PROFILE_LINE = re.compile(r'^    LaunchProfile \{ name: "([^"]+)", image: "([^"]+)", (.*) \},$')


@pytest.mark.parametrize("target", ["windows-x86-64", "linux-x86-64", "macos-arm64"])
def test_file_contract_json_and_contract_rs_agree(tmp_path: Path, target: str) -> None:
    generate(REPO_ROOT, tmp_path, target=target)
    section = json.loads((tmp_path / "contract.json").read_text(encoding="utf-8"))["application_environment"]
    generated = (tmp_path / "contract.rs").read_text(encoding="utf-8")
    header = (tmp_path / "contract.h").read_text(encoding="utf-8")

    # The file's own reading, independent of the compiler, fixes the expected content.
    document = tomllib.loads(_SOURCE)
    family = "windows" if target.startswith("windows") else "posix"
    assert section["path"]["entries"] == [
        {"kind": "package", "value": "."},
        {"kind": "external", "value": "CADRUMO_EXTERNAL_BIN_DIRS"},
        {"kind": "package", "value": "bin"},
        {"kind": "external_defaults", "value": "CADRUMO_EXTERNAL_BIN_DIRS"},
        {"kind": "system", "value": ""},
    ]
    assert section["path"]["external_defaults"] == [
        {
            "platform": default["platform"],
            "variable": default.get("variable"),
            "path": default.get("path", ""),
            "subpaths": default.get("subpaths", []),
        }
        for default in document["path"]["external_defaults"]
    ]
    assert "pub const LAUNCH_EXTERNAL_PATH_DEFAULTS" in generated
    assert 'platform: "macos", variable: None, path: "/opt/homebrew/bin"' in generated
    assert section["names"] == {name: document["names"][name] for name in sorted(document["names"])}
    assert [profile["name"] for profile in section["profiles"]] == list(document["profiles"])
    for profile in section["profiles"]:
        declared = document["profiles"][profile["name"]]
        assert profile["image"] == declared["image"]
        expected_base = [name for group in declared.get("base_groups", []) for name in document["base"][family][group]]
        assert profile["base"] == expected_base
        assert profile["operator"] == [
            name for group in declared.get("operator", []) for name in document["groups"][group]
        ]
    expected_invocations = [entry for entry in document["invocations"] if entry["platform"] in {family, "all"}]
    assert [invocation["profile"] for invocation in section["invocations"]] == [
        entry["profile"] for entry in expected_invocations
    ]
    for invocation, entry in zip(section["invocations"], expected_invocations, strict=True):
        assert [argument.get("literal") for argument in invocation["arguments"]] == [
            argument.get("literal") for argument in entry["arguments"]
        ]

    rust_profiles = [match.groups() for match in map(_PROFILE_LINE.match, generated.splitlines()) if match]
    assert [(name, image) for name, image, _ in rust_profiles] == [
        (profile["name"], profile["image"]) for profile in section["profiles"]
    ]
    for (_, _, body), profile in zip(rust_profiles, section["profiles"], strict=True):
        operator = re.search(r"operator: &\[([^\]]*)\]", body)
        assert operator is not None
        assert re.findall(r'"([^"]+)"', operator.group(1)) == profile["operator"]
        base = re.search(r"base: &\[([^\]]*)\]", body)
        assert base is not None
        assert re.findall(r'"([^"]+)"', base.group(1)) == profile["base"]
    assert generated.count("    LaunchInvocation {") == len(section["invocations"])
    for image in section["images"]:
        assert f'"{image}"' in header
