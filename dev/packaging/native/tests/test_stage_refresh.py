"""A development stage refresh is one configure's request, and nothing that packages accepts its tree or stage."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from dev.paths import REPO_ROOT

from ...command_execution import run_command

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_MODULE = (REPO_ROOT / "native/cmake/StageRefresh.cmake").as_posix()
_PYTHON = Path(sys.executable).as_posix()
#: Writes the build facts the configure recorded, one per line, into facts.txt.
_FACTS = """
get_property(count GLOBAL PROPERTY CADRUMO_BUILD_FACT_COUNT)
set(facts "")
if(count)
  math(EXPR last "${count} - 1")
  foreach(index RANGE 0 ${last})
    get_property(label GLOBAL PROPERTY "CADRUMO_BUILD_FACT_LABEL_${index}")
    get_property(value GLOBAL PROPERTY "CADRUMO_BUILD_FACT_VALUE_${index}")
    string(APPEND facts "${label}: ${value}\\n")
  endforeach()
endif()
file(WRITE "${CMAKE_BINARY_DIR}/facts.txt" "${facts}")
"""
#: Writes its arguments after the first, as JSON, into the file the first names.
_RECORD = "import json,pathlib,sys; pathlib.Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]))"


def _cmake() -> str:
    cmake = shutil.which("cmake")
    assert cmake is not None
    return cmake


#: A configure check that fails, as the root project's toolchain and stamp checks can.
_EARLY_FAILURE = 'if(FAIL_EARLY)\n  message(FATAL_ERROR "an early configure check failed")\nendif()\n'


def _project(tmp_path: Path, body: str, *, request_first: bool = True) -> tuple[Path, Path]:
    """A project ordered as the root one: take the request, run checks that can fail, then validate it.

    ``request_first=False`` takes the request after those checks instead, as the root project once did.
    """
    take = "cadrumo_stage_refresh_request(CADRUMO_STAGE_REFRESH_ACTIVE)\n"
    source = tmp_path / "source"
    source.mkdir()
    (source / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 4.4)\nproject(StageRefresh LANGUAGES NONE)\n"
        f'include("{_MODULE}")\n'
        + (take + _EARLY_FAILURE if request_first else _EARLY_FAILURE + take)
        + 'file(WRITE "${CMAKE_BINARY_DIR}/active.txt" "${CADRUMO_STAGE_REFRESH_ACTIVE}")\n'
        "cadrumo_stage_refresh_validate()\n" + body + _FACTS,
        encoding="utf-8",
    )
    return source, tmp_path / "build"


def _facts(build: Path) -> str:
    return (build / "facts.txt").read_text(encoding="utf-8")


def _configure(source: Path, build: Path, *definitions: str, extra: tuple[str, ...] = ()) -> tuple[int, str]:
    result = run_command(
        [_cmake(), "-S", str(source), "-B", str(build), "-G", "Ninja", *(f"-D{item}" for item in definitions), *extra],
        cwd=REPO_ROOT,
    )
    return result.returncode, result.stdout + result.stderr


def _build(build: Path, target: str) -> tuple[int, str]:
    result = run_command([_cmake(), "--build", str(build), "--target", target], cwd=REPO_ROOT)
    return result.returncode, result.stdout + result.stderr


def _cached(build: Path, name: str) -> bool:
    return re.search(rf"^{name}:", (build / "CMakeCache.txt").read_text(encoding="utf-8"), re.MULTILINE) is not None


def test_the_request_holds_for_the_configure_that_passes_it_and_the_next_one_restores_the_graph(
    tmp_path: Path,
) -> None:
    source, build = _project(tmp_path, "")

    status, output = _configure(source, build, "CADRUMO_STAGE_REFRESH=ON")
    assert status == 0, output
    assert (build / "active.txt").read_text() == "ON"
    assert _facts(build).startswith("Stage refresh: requested for this configure only")
    assert not _cached(build, "CADRUMO_STAGE_REFRESH")

    status, output = _configure(source, build)
    assert status == 0, output
    assert (build / "active.txt").read_text() == "OFF"
    assert "Stage refresh" not in _facts(build)


def test_a_refresh_configure_that_fails_early_leaves_no_request_for_the_next_plain_configure(
    tmp_path: Path,
) -> None:
    source, build = _project(tmp_path, "")

    status, output = _configure(source, build, "CADRUMO_STAGE_REFRESH=ON", "FAIL_EARLY=ON")

    assert status != 0
    assert "an early configure check failed" in output
    # CMake saved the cache of the failed configure, without the request.
    assert _cached(build, "FAIL_EARLY")
    assert not _cached(build, "CADRUMO_STAGE_REFRESH")
    status, output = _configure(source, build, "FAIL_EARLY=OFF")
    assert status == 0, output
    assert (build / "active.txt").read_text() == "OFF"


def test_the_plain_recipe_configure_drops_a_request_a_failed_configure_left_cached(tmp_path: Path) -> None:
    # Taken after the failing check, the request stays cached when configure fails: the state
    # the plain recipe configure's -UCADRUMO_STAGE_REFRESH protects against as well.
    source, build = _project(tmp_path, "", request_first=False)
    assert _configure(source, build, "CADRUMO_STAGE_REFRESH=ON", "FAIL_EARLY=ON")[0] != 0
    assert _cached(build, "CADRUMO_STAGE_REFRESH")

    status, output = _configure(source, build, "FAIL_EARLY=OFF", extra=("-UCADRUMO_STAGE_REFRESH",))

    assert status == 0, output
    assert (build / "active.txt").read_text() == "OFF"


def test_the_root_project_takes_the_request_before_any_check_that_can_fail() -> None:
    source = (REPO_ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
    taken = source.index("cadrumo_stage_refresh_request(CADRUMO_STAGE_REFRESH_ACTIVE)")
    before = [
        line.strip() for line in source[:taken].splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]
    assert before == [
        "cmake_minimum_required(VERSION 4.4)",
        "include(native/cmake/StageRefresh.cmake)",
    ]
    assert source.count("cadrumo_stage_refresh_request(") == 1
    assert source.index("cadrumo_stage_refresh_validate()") > source.index("include(native/cmake/BuildNumber.cmake)")


@pytest.mark.parametrize("field", ["NUMBER", "ID", "DATE"])
def test_a_refresh_is_refused_with_a_frozen_release_stamp_and_leaves_no_request(tmp_path: Path, field: str) -> None:
    source, build = _project(tmp_path, "")

    status, output = _configure(source, build, "CADRUMO_STAGE_REFRESH=ON", f"CADRUMO_BUILD_{field}=frozen")

    assert status != 0
    assert f"cannot carry the frozen release stamp CADRUMO_BUILD_{field}" in output
    assert not _cached(build, "CADRUMO_STAGE_REFRESH")
    status, output = _configure(source, build, f"CADRUMO_BUILD_{field}=frozen")
    assert status == 0, output
    assert (build / "active.txt").read_text() == "OFF"


def test_a_refresh_is_refused_without_the_payload_targets(tmp_path: Path) -> None:
    source, build = _project(tmp_path, "")

    status, output = _configure(source, build, "CADRUMO_STAGE_REFRESH=ON", "CADRUMO_CONFIGURE_PAYLOAD=OFF")

    assert status != 0
    assert "CADRUMO_CONFIGURE_PAYLOAD=OFF" in output


# A package target with a dependency, an empty argument and one holding a semicolon,
# beside its twin declared by add_custom_target directly.
_PACKAGE_TARGETS = f"""
add_custom_target(dependency COMMAND "${{CMAKE_COMMAND}}" -E touch "${{CMAKE_BINARY_DIR}}/dependency.built")
foreach(kind package plain)
  if(kind STREQUAL package)
    set(declare cadrumo_package_target)
  else()
    set(declare add_custom_target)
  endif()
  cmake_language(CALL ${{declare}} ${{kind}}-target
    COMMAND "{_PYTHON}" -c "{_RECORD}" "${{CMAKE_BINARY_DIR}}/${{kind}}.json" "" "a;b" "$<CONFIG>"
    DEPENDS dependency COMMENT "${{kind}} target" VERBATIM)
endforeach()
add_custom_target(consumer COMMAND "${{CMAKE_COMMAND}}" -E touch "${{CMAKE_BINARY_DIR}}/consumer.built")
cadrumo_package_dependencies(consumer package-target)
"""


def test_without_a_refresh_a_package_target_is_its_declaration_as_given(tmp_path: Path) -> None:
    source, build = _project(tmp_path, _PACKAGE_TARGETS)
    assert _configure(source, build, "CMAKE_BUILD_TYPE=Release")[0] == 0

    for target in ("package-target", "plain-target", "consumer"):
        status, output = _build(build, target)
        assert status == 0, output

    recorded = json.loads((build / "package.json").read_text())
    assert recorded == ["", "a;b", "Release"]
    assert recorded == json.loads((build / "plain.json").read_text())
    assert (build / "dependency.built").is_file()


def test_in_a_refreshed_tree_a_package_target_builds_nothing_and_fails_naming_the_remedy(tmp_path: Path) -> None:
    source, build = _project(tmp_path, _PACKAGE_TARGETS)
    assert _configure(source, build, "CADRUMO_STAGE_REFRESH=ON")[0] == 0

    status, output = _build(build, "package-target")

    assert status != 0
    assert "package-target refuses this build tree" in output
    assert "without CADRUMO_STAGE_REFRESH" in output
    assert not (build / "dependency.built").exists()
    assert not (build / "package.json").exists()
    # A dependency on a package target is dropped, so its consumer builds alone.
    status, output = _build(build, "consumer")
    assert status == 0, output
    assert not (build / "dependency.built").exists()


_USER_DOCS = """
cadrumo_stage_refresh_user_docs(dependencies arguments)
set(selection "{}")
string(JSON selection SET "${selection}" dependencies "\\"${dependencies}\\"")
string(JSON selection SET "${selection}" arguments "\\"${arguments}\\"")
file(WRITE "${CMAKE_BINARY_DIR}/docs.json" "${selection}")
"""


@pytest.mark.parametrize(
    ("refresh", "bundled", "dependencies", "arguments", "fact"),
    [
        ("OFF", "ON", "user_docs;{stage}/ready", "", "bundled in the package"),
        ("OFF", "OFF", "", "--without-user-docs", "not bundled"),
        ("ON", "ON", "", "--stage-refresh", "staged from the earlier documentation build"),
        ("ON", "OFF", "", "--stage-refresh;--without-user-docs", "not bundled"),
    ],
)
def test_the_documentation_selection_reuses_the_earlier_build_only_in_a_refresh(
    tmp_path: Path, refresh: str, bundled: str, dependencies: str, arguments: str, fact: str
) -> None:
    stage = tmp_path / "docs stage"
    stage.mkdir()
    (stage / "ready").write_text("complete\n", encoding="utf-8")
    source, build = _project(tmp_path, _USER_DOCS)

    status, output = _configure(
        source,
        build,
        f"CADRUMO_STAGE_REFRESH={refresh}",
        f"CADRUMO_PACKAGE_USER_DOCS={bundled}",
        f"CADRUMO_PATH_USER_DOCS_STAGE={stage.as_posix()}",
    )

    assert status == 0, output
    assert json.loads((build / "docs.json").read_text()) == {
        "dependencies": dependencies.format(stage=stage.as_posix()),
        "arguments": arguments,
    }
    assert fact in _facts(build)


def test_a_refresh_without_an_earlier_documentation_build_is_refused_naming_the_remedy(tmp_path: Path) -> None:
    stage = tmp_path / "docs stage"
    source, build = _project(tmp_path, _USER_DOCS)

    status, output = _configure(
        source,
        build,
        "CADRUMO_STAGE_REFRESH=ON",
        "CADRUMO_PACKAGE_USER_DOCS=ON",
        f"CADRUMO_PATH_USER_DOCS_STAGE={stage.as_posix()}",
    )

    assert status != 0
    assert "holds none" in output
    assert "user_docs" in output
    assert not (build / "docs.json").exists()


@pytest.mark.parametrize("refreshed", [True, False])
def test_a_package_consumer_refuses_a_manifest_that_states_a_stage_refresh(tmp_path: Path, refreshed: bool) -> None:
    manifest = tmp_path / "package-manifest.json"
    statement = {"user_docs": {"directory": "docs", "bundled": True}}
    if refreshed:
        statement["stage_refresh"] = {"installation_kit": "not built"}
    manifest.write_text(json.dumps(statement), encoding="utf-8")
    script = tmp_path / "consume.cmake"
    script.write_text(
        f'include("{_MODULE}")\ncadrumo_refuse_refreshed_payload("{manifest.as_posix()}" "The fixture consumer")\n',
        encoding="utf-8",
    )

    result = run_command([_cmake(), "-P", str(script)], cwd=REPO_ROOT)

    if refreshed:
        assert result.returncode != 0
        assert "The fixture consumer refuses" in result.stdout + result.stderr
    else:
        assert result.returncode == 0, result.stdout + result.stderr


def _marked_stage(root: Path, *, refreshed: bool) -> Path:
    app = root / "stage" / "Release" / "app"
    (app / "data").mkdir(parents=True)
    statement: dict[str, object] = {"user_docs": {"directory": "docs", "bundled": False}}
    if refreshed:
        statement["stage_refresh"] = {"installation_kit": "not built"}
    (app / "data" / "package-manifest.json").write_text(json.dumps(statement), encoding="utf-8")
    (app / "payload.txt").write_text("payload", encoding="utf-8")
    return app


@pytest.mark.parametrize("refreshed", [True, False])
def test_the_package_archive_of_a_refreshed_stage_is_refused_before_cpack_writes_it(
    tmp_path: Path, refreshed: bool
) -> None:
    app = _marked_stage(tmp_path, refreshed=refreshed)
    packages = tmp_path / "packages"
    source = tmp_path / "source"
    source.mkdir()
    # The real CPack project file, configured as Packaging.cmake configures it.
    (source / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 4.4)\nproject(Archive LANGUAGES NONE)\n"
        f'set(CADRUMO_ARTIFACT_STEM fixture)\nset(CADRUMO_PATH_PACKAGES "{packages.as_posix()}")\n'
        f'set(CADRUMO_PATH_STAGE "{(tmp_path / "stage").as_posix()}")\n'
        "set(CADRUMO_PACKAGE_MANIFEST data/package-manifest.json)\n"
        f'set(PROJECT_SOURCE_DIR "{REPO_ROOT.as_posix()}")\n'
        f'configure_file("{(REPO_ROOT / "native/cmake/CPackProject.cmake.in").as_posix()}" '
        '"${CMAKE_BINARY_DIR}/CPackProject.cmake" @ONLY)\n'
        f'install(DIRECTORY "{app.as_posix()}/" DESTINATION .)\n'
        'set(CPACK_GENERATOR ZIP)\nset(CPACK_PROJECT_CONFIG_FILE "${CMAKE_BINARY_DIR}/CPackProject.cmake")\n'
        "include(CPack)\n",
        encoding="utf-8",
    )
    build = tmp_path / "build"
    assert _configure(source, build)[0] == 0
    cpack = shutil.which("cpack")
    assert cpack is not None

    result = run_command([cpack, "--config", str(build / "CPackConfig.cmake"), "-C", "Release"], cwd=build)

    archives = sorted(path.name for path in packages.rglob("*.zip")) if packages.exists() else []
    if refreshed:
        assert result.returncode != 0
        assert "The package archive refuses" in result.stdout + result.stderr
        assert archives == []
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert (packages / "Release" / "fixture-Release.zip").is_file()


def test_a_consumer_that_already_wrote_its_output_removes_it_when_it_refuses(tmp_path: Path) -> None:
    app = _marked_stage(tmp_path, refreshed=True)
    archive = tmp_path / "fixture.zip"
    archive.write_bytes(b"archive")
    script = tmp_path / "consume.cmake"
    script.write_text(
        f'include("{_MODULE}")\ncadrumo_refuse_refreshed_payload('
        f'"{(app / "data/package-manifest.json").as_posix()}" "The package archive" REMOVE "{archive.as_posix()}")\n',
        encoding="utf-8",
    )

    result = run_command([_cmake(), "-P", str(script)], cwd=REPO_ROOT)

    assert result.returncode != 0
    assert not archive.exists()


# Stage tests in the root and a subdirectory, and a test that asserts no stage.
_STAGE_TESTS = """
include(CTest)
set(passing "${CMAKE_COMMAND}" -E true)
add_test(NAME bundle.python COMMAND ${passing})
add_test(NAME unrelated.rust COMMAND ${passing})
file(WRITE "${CMAKE_SOURCE_DIR}/application/CMakeLists.txt"
  "add_test(NAME application.package COMMAND \\"${CMAKE_COMMAND}\\" -E true)\\n")
add_subdirectory(application)
cadrumo_stage_refresh_refuse_tests()
"""


def _ctest(build: Path, *arguments: str) -> tuple[int, str]:
    ctest = shutil.which("ctest")
    assert ctest is not None
    result = run_command([ctest, "--test-dir", str(build), "--output-on-failure", *arguments], cwd=REPO_ROOT)
    return result.returncode, result.stdout + result.stderr


@pytest.mark.parametrize("selection", [(), ("-R", "^bundle[.]"), ("-R", "^application[.]package$")])
def test_ctest_cannot_pass_the_stage_tests_of_a_refreshed_tree(tmp_path: Path, selection: tuple[str, ...]) -> None:
    source, build = _project(tmp_path, _STAGE_TESTS)
    assert _configure(source, build, "CADRUMO_STAGE_REFRESH=ON")[0] == 0

    status, output = _ctest(build, *selection)

    assert status != 0
    assert "stage-refresh.refused" in output
    assert "configured for a development stage refresh" in output
    # A stage test is never reported as passed.
    assert not re.search(r"(bundle\.python|application\.package) \.+\s+Passed", output), output


def test_ctest_runs_the_tests_that_assert_no_stage_and_every_test_without_a_refresh(tmp_path: Path) -> None:
    source, build = _project(tmp_path, _STAGE_TESTS)
    assert _configure(source, build, "CADRUMO_STAGE_REFRESH=ON")[0] == 0
    status, output = _ctest(build, "-R", "^unrelated[.]")
    assert status == 0, output

    assert _configure(source, build)[0] == 0
    status, output = _ctest(build)
    assert status == 0, output
    assert "stage-refresh.refused" not in output
    assert "100% tests passed out of 3" in output


def test_the_release_graph_refuses_a_refreshed_tree_before_building_its_bundle_or_archive(tmp_path: Path) -> None:
    helper = tmp_path / "action.py"
    helper.write_text(
        "import pathlib,sys\npathlib.Path(sys.argv[1],sys.argv[2]+'.calls').write_text('1')\n", encoding="utf-8"
    )
    action = f'"${{CADRUMO_DEV_PYTHON}}" "{helper.as_posix()}" "${{CMAKE_BINARY_DIR}}"'
    source, build = _project(
        tmp_path,
        f'set(CADRUMO_DEV_PYTHON "{_PYTHON}")\n'
        f"add_custom_target(bundle COMMAND {action} bundle)\n"
        f"add_custom_target(zip COMMAND {action} zip DEPENDS bundle)\n"
        f"add_custom_target(user_docs_verify COMMAND {action} user_docs_verify)\n"
        f"set(CADRUMO_HELPER {action} acceptance)\nset(CADRUMO_PACKAGE_USER_DOCS ON)\n"
        "set(native_verification_targets bundle)\nset(CADRUMO_APPLICATION_ARTIFACT_PROBE_FILE unused)\n"
        f'include("{(REPO_ROOT / "native/cmake/ReleaseVerification.cmake").as_posix()}")\n',
    )
    assert _configure(source, build, "CADRUMO_STAGE_REFRESH=ON")[0] == 0

    for target in ("verify-release", "release"):
        status, output = _build(build, target)
        assert status != 0
        assert f"{target} refuses this build tree" in output
    assert sorted(path.name for path in build.glob("*.calls")) == []


_PACKAGING = REPO_ROOT / "native/cmake/Packaging.cmake"
_DESKTOP = REPO_ROOT / "native/desktop/CMakeLists.txt"
#: Every target that packages, installs or verifies the stage.
_PACKAGE_TARGET_NAMES = {
    _PACKAGING: (
        "agent-install",
        "bundle",
        "app-distro",
        "verify",
        "verify-app-distro",
        "verify-native-live",
        "zip",
        "verify-package",
    ),
    REPO_ROOT / "native/cmake/ReleaseVerification.cmake": ("verify-release", "release"),
    REPO_ROOT / "native/cmake/InstallerFlow.cmake": ("native-installer",),
}


def test_every_package_installer_and_verification_target_is_declared_through_the_refusal() -> None:
    for owner, names in _PACKAGE_TARGET_NAMES.items():
        source = owner.read_text(encoding="utf-8")
        for name in names:
            assert re.search(rf"^\s*cadrumo_package_target\({re.escape(name)}\b", source, re.MULTILINE), (owner, name)
            assert not re.search(rf"add_custom_target\({re.escape(name)}\b", source), (owner, name)
            assert not re.search(rf"add_dependencies\({re.escape(name)}\b", source), (owner, name)
    installer = (REPO_ROOT / "native/cmake/InstallerFlow.cmake").read_text(encoding="utf-8")
    assert "cadrumo_package_dependencies(bundle native-installer)" in installer


def test_the_refreshed_payload_depends_on_no_documentation_fixture_installer_or_delivery_step() -> None:
    source = _PACKAGING.read_text(encoding="utf-8")
    payload = re.search(r"add_custom_target\(app-payload\s(.*?)VERBATIM\)", source, re.DOTALL)
    assert payload is not None
    body = payload.group(1)
    # The documentation dependency is the selection's alone, which a refresh leaves empty.
    assert "${user_docs_dependencies}" in body
    assert "${user_docs_args}" in body
    for name in (
        "user_docs ",
        "user_docs_verify",
        "desktop-window-fixtures",
        "native-installer",
        "desktop_delivery_check",
        "bundle",
    ):
        assert name not in body, name
    assert "cadrumo_stage_refresh_user_docs(user_docs_dependencies user_docs_args)" in source
    desktop = _DESKTOP.read_text(encoding="utf-8")
    assert re.search(r"if\(CADRUMO_STAGE_REFRESH_ACTIVE\)\s*set\(desktop_frontend_build_arguments --product\)", desktop)
