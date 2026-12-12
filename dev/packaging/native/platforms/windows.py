"""Windows SDK, PE relocation and dependency compatibility operations."""

from __future__ import annotations

import importlib
import io
import json
import os
import re
import shutil
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

import httpx
from PIL import Image

from cadrumo.core.storage_environment import STORAGE_ROOT
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.storage_taxonomy_locations import storage_location
from dev.packaging.playwright_driver import PLAYWRIGHT_BUNDLED_NODE
from dev.paths import REPO_ROOT

from ..build_stamp import BuildStamp, display_version
from ..hashing import digest
from ..identity import DistributionIdentity
from ..stable_output import write_bytes, write_text
from .pe import imports as pe_imports
from .windows_verify import verify as windows_verify

APPLICATION_MANIFESTS = {
    "process": REPO_ROOT / "native/interpreter/windows/host.manifest",
    "desktop": REPO_ROOT / "native/desktop/src-tauri/windows/desktop.manifest",
}
"""Authored manifests of the application images; each embeds its manifest with the package identity added."""


def assemble_native(
    python: Path,
    packages: Path,
    native: Path,
    root: Path,
    contract: dict[str, Any],
    *,
    copy_function: Callable[[Path, Path], object] = shutil.copy2,
) -> dict[str, Any]:
    """Relocate PE modules and apply the reviewed Windows wheel loader patches."""
    modules, relocation = _relocate_modules(python, packages, native, root, copy_function)
    paths = _wheel_paths(packages, root)
    patches = _patch_wheel_loaders(packages, native, root)
    dll_dirs = _validated_dll_directories(native, root, root / contract["paths"]["llama_server"])
    return {
        "modules": modules,
        "dll_directories": dll_dirs,
        "python_paths": paths,
        "relocation": relocation,
        "patches": patches,
    }


def _validated_dll_directories(native: Path, root: Path, program: Path) -> list[str]:
    # Entrypoint hosts run from the native directory: no bundled DLL there may shadow a host import.
    _refuse_shadowed_host_imports(native)
    loader_files = _native_loader_files(native, program)
    imported_pyds = _imported_extensions(loader_files)
    searched_files = [p for p in loader_files if p.suffix.lower() == ".dll" or p.name.casefold() in imported_pyds]
    missing = imported_pyds - {p.name.casefold() for p in searched_files}
    if missing:
        raise ValueError(f"Missing transitive extension libraries: {sorted(missing)}")
    dll_dirs = sorted({p.parent.relative_to(root).as_posix() for p in searched_files})
    _refuse_ambiguous_dlls(searched_files)
    return dll_dirs


def _native_loader_files(native: Path, program: Path) -> list[Path]:
    # The llama-server program runs as its own process and loads its libraries from beside it, so
    # the interpreter's DLL search directories must not include them.
    return [
        path
        for path in native.rglob("*")
        if path.suffix.lower() in {".dll", ".pyd"} and not path.is_relative_to(program)
    ]


def _imported_extensions(loader_files: list[Path]) -> set[str]:
    return {name for path in loader_files for name in pe_imports(path) if name.endswith(".pyd")}


def _refuse_ambiguous_dlls(searched_files: list[Path]) -> None:
    dll_names: dict[str, str] = {}
    for dll in searched_files:
        identity = dll.name.casefold()
        hashed = digest(dll)
        if identity in dll_names and dll_names[identity] != hashed:
            raise ValueError(f"Ambiguous native dependency basename: {dll.name}")
        dll_names[identity] = hashed


def _refuse_shadowed_host_imports(native: Path) -> None:
    bundled = {p.name.casefold() for p in native.glob("*.dll")}
    for host in native.glob("*.exe"):
        shadowed = pe_imports(host) & bundled
        if shadowed:
            raise ValueError(f"Bundled DLLs shadow {host.name} imports: {sorted(shadowed)}")


def _patch_wheel_loaders(packages: Path, native: Path, root: Path) -> list[dict[str, str]]:
    # ctypesgen checks a file relative to bindings.py before loading it. Project
    # its one concrete DLL location; do not replace ctypes or global import policy.
    bindings = packages / "pypdfium2_raw/bindings.py"
    patches: list[dict[str, str]] = []
    if bindings.is_file():
        before = digest(bindings)
        source = bindings.read_text(encoding="utf-8")
        # ctypesgen has written this line with either quote style across pypdfium2 releases.
        loader = re.compile(r"libpaths\s*=\s*\(\s*(['\"])\./\{prefix\}\{name\}\.\{suffix\}\1,?\s*\),")
        relative_dll = (native / "packages/pypdfium2_raw/pdfium.dll").relative_to(root).as_posix()
        new = f"libpaths = (str(pathlib.Path(sys.executable).parent / {relative_dll!r}),),"
        if len(loader.findall(source)) != 1:
            raise ValueError("Unrecognized pypdfium2 ctypesgen loader")
        bindings.write_text(loader.sub(lambda _match: new, source, count=1), encoding="utf-8")
        patches.append(
            {
                "file": bindings.relative_to(root).as_posix(),
                "before": before,
                "after": digest(bindings),
                "reason": "Relocated explicit pdfium DLL path",
            }
        )
    # Playwright starts its Node driver from beside the package; point that default at
    # the relocated executable. Its PLAYWRIGHT_NODEJS_PATH override is read before this
    # default and its missing-Node refusal then checks the relocated file.
    driver = packages / "playwright/_impl/_driver.py"
    if driver.is_file():
        before = digest(driver)
        source = driver.read_text(encoding="utf-8")
        old = PLAYWRIGHT_BUNDLED_NODE
        relative_node = (native / "packages/playwright/driver/node.exe").relative_to(root).as_posix()
        if source.count(old) != 1 or not (root / relative_node).is_file():
            raise ValueError("Unrecognized Playwright driver loader")
        new = f"Path(sys.executable).parent / {relative_node!r}"
        driver.write_text(source.replace(old, new), encoding="utf-8")
        patches.append(
            {
                "file": driver.relative_to(root).as_posix(),
                "before": before,
                "after": digest(driver),
                "reason": "Relocated Playwright Node driver path",
            }
        )
    com_init = packages / "win32com/__init__.py"
    if com_init.is_file():
        before = digest(com_init)
        source = com_init.read_text(encoding="utf-8")
        old = "if not __frozen:\n    SetupEnvironment()"
        # The native host always pins the root variable to the resolved absolute root.
        generated_cache = storage_location(StorageCategory.PYWIN32_GENERATED_CACHE).relative_path().parts
        new = (
            "__path__.append(os.path.abspath(os.path.join(__path__[0], '..', 'win32comext')))\n"
            f"__gen_path__ = os.path.join(os.environ[{STORAGE_ROOT.variable!r}], *{generated_cache!r})"
        )
        if source.count(old) != 1:
            raise ValueError("Unrecognized pywin32 environment initialization")
        com_init.write_text(source.replace(old, new), encoding="utf-8")
        patches.append(
            {
                "file": com_init.relative_to(root).as_posix(),
                "before": before,
                "after": digest(com_init),
                "reason": "Use bundled COM extensions and user-root cache; exclude host Python registry paths",
            }
        )
    return patches


def _wheel_paths(packages: Path, root: Path) -> list[str]:
    paths = [packages.relative_to(root).as_posix()]
    for pth in packages.glob("*.pth"):
        if pth.name != "pywin32.pth":
            raise ValueError(f"Unreviewed .pth file: {pth.name}")
        for line in pth.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line == "import pywin32_bootstrap":
                continue
            resolved = (packages / line).resolve()
            if not resolved.is_relative_to(packages) or not resolved.is_dir():
                raise ValueError(f"Invalid wheel path directive: {line}")
            paths.append(resolved.relative_to(root).as_posix())
        pth.unlink()
    return paths


def _relocate_modules(
    python: Path, packages: Path, native: Path, root: Path, copy_function: Callable[[Path, Path], object]
) -> tuple[dict[str, str], dict[str, str]]:
    modules: dict[str, str] = {}
    for source in [*python.glob("*.dll"), *(python / "DLLs").glob("*.dll"), *(python / "DLLs").glob("*.pyd")]:
        target = native / source.name
        copy_function(source, target)
        if source.suffix.lower() == ".pyd":
            modules[source.stem] = target.relative_to(root).as_posix()
    relocation: dict[str, str] = {}
    for source in sorted(packages.rglob("*")):
        if source.suffix.lower() not in {".pyd", ".dll", ".exe"}:
            continue
        relative = source.relative_to(packages)
        target = native / "packages" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(source, target)
        relocation[source.relative_to(root).as_posix()] = target.relative_to(root).as_posix()
        if source.suffix.lower() == ".pyd":
            parts = list(relative.parts)
            parts[-1] = parts[-1].split(".")[0]
            if parts[0] in {"win32", "pythonwin"}:
                parts = parts[1:]
            modules[".".join(parts)] = target.relative_to(root).as_posix()
            if parts[0] == "win32comext":
                modules[".".join(["win32com", *parts[1:]])] = target.relative_to(root).as_posix()
    # These pywin32 extension DLLs export ordinary Python module initializers.
    for name in ("pywintypes", "pythoncom"):
        target = native / "packages/pywin32_system32" / f"{name}313.dll"
        if target.is_file():
            modules[name] = target.relative_to(root).as_posix()
    return modules, relocation


def external_probe(destination: Path) -> list[str]:
    """Install a harmless real Windows executable to prove an explicit PATH override."""
    name = "cadrumo-override-probe.exe"
    shutil.copy2(Path(os.environ["SYSTEMROOT"]) / "System32/where.exe", destination / name)
    return [name, "/?"]


def provision_sdk(destination: Path, pin: str, tools: dict[str, Any], contract: dict[str, Any]) -> Path:
    """Acquire and hash-check the official Windows NuGet SDK."""
    archive = destination / f"python.{pin}.nupkg"
    url = tools["cpython_source"].format(version=pin)
    if not url.startswith("https://api.nuget.org/"):
        raise ValueError("CPython SDK must come from the pinned HTTPS NuGet origin")
    destination.mkdir(parents=True, exist_ok=True)
    if not archive.exists():
        with httpx.stream("GET", url, timeout=120) as response, archive.open("wb") as output:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                output.write(chunk)
    if digest(archive) != tools["cpython_sha256"]:
        raise ValueError("CPython SDK SHA256 mismatch")
    sdk = destination / Path(contract["sdk"]["root"]).parts[0]
    # Reprovisioning rewrites only files whose bytes differ, so the headers and libraries the
    # native images compile against keep their timestamps and nothing recompiles needlessly.
    expected = _extract_sdk_archive(archive, sdk)
    for path in sorted(sdk.rglob("*"), reverse=True):
        if path.is_file() and path.resolve() not in expected:
            path.unlink()
    return destination / str(contract["sdk"]["root"])


def _extract_sdk_archive(archive: Path, sdk: Path) -> set[Path]:
    expected: set[Path] = set()
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            target = (sdk / member.filename).resolve()
            if not target.is_relative_to(sdk.resolve()):
                raise ValueError("SDK archive contains an escaping path")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            expected.add(target)
            content = package.read(member)
            if not target.is_file() or target.read_bytes() != content:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
    return expected


def resources(
    destination: Path,
    version: str,
    stamp: BuildStamp,
    tools: Path,
    entrypoints: dict[str, str],
    product: DistributionIdentity,
    *,
    shared: Path | None = None,
) -> None:
    """Render the icon and one PE version resource per native executable.

    The version resources carry the build identity and go to ``destination``; the icon
    carries none and goes to ``shared`` (``destination`` when omitted), where
    :func:`unstamped_resources` has written the application manifests.
    """
    shared = destination if shared is None else shared
    if not 0 <= stamp.build_sequence <= 65535:
        raise ValueError("Windows resource build sequence must be between 0 and 65535")
    metadata = json.loads((destination / "build.json").read_text(encoding="utf-8"))
    publisher = _rc_string(metadata["publisher"])
    sys.path.insert(0, str(tools))
    renderer = importlib.import_module("resvg_py")
    png = renderer.svg_to_bytes(
        svg_path=str(REPO_ROOT / "docs/_static/cadrumo-icon.svg"), width=256, height=256, skip_system_fonts=True
    )
    with Image.open(io.BytesIO(png)) as icon:
        output = io.BytesIO()
        icon.save(output, format="ICO", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
        write_bytes(shared / "cadrumo.ico", output.getvalue())
    numeric = ",".join([*version.split(".")[:3], str(stamp.build_sequence)])
    descriptions = {"interpreter": "Cadrumo controlled Python interpreter"} | {
        f"entrypoint-{name}": description for name, description in entrypoints.items()
    }
    for stem, description in descriptions.items():
        resource = version_resource(shared, numeric, version, stamp, publisher, _rc_string(description))
        write_text(destination / f"{stem}.rc", resource)


def unstamped_resources(shared: Path, product: DistributionIdentity) -> None:
    """Render each application image's manifest of both build kinds with the package identity claim."""
    for image, source in APPLICATION_MANIFESTS.items():
        authored = source.read_bytes()
        for build_kind, publisher in (
            ("release", product.windows_package_publisher),
            ("development", product.windows_package_development_publisher),
        ):
            write_bytes(
                shared / application_manifest_name(image, build_kind),
                identity_manifest(
                    authored,
                    package_name=product.windows_package_name,
                    publisher=publisher,
                    application=product.windows_package_application,
                ),
            )


def application_manifest_name(image: str, build_kind: str) -> str:
    """Name the identity-bearing manifest an application image of this build kind embeds."""
    if image not in APPLICATION_MANIFESTS or build_kind not in {"release", "development"}:
        raise ValueError(f"Unknown Windows application manifest: {image} {build_kind}")
    return f"{image}-{build_kind}.manifest"


def identity_manifest(authored: bytes, *, package_name: str, publisher: str, application: str) -> bytes:
    """Add the package identity claim to an authored manifest, keeping every other byte."""
    closing = b"</assembly>"
    body = authored.rstrip()
    if not body.endswith(closing) or authored.count(closing) != 1 or b"urn:schemas-microsoft-com:msix.v1" in authored:
        raise ValueError("An authored application manifest must end with one </assembly> and claim no identity")
    newline = b"\r\n" if b"\r\n" in authored else b"\n"
    claim = (
        f'  <msix xmlns="urn:schemas-microsoft-com:msix.v1" publisher={quoteattr(publisher)}'
        f" packageName={quoteattr(package_name)} applicationId={quoteattr(application)} />"
    ).encode()
    position = len(body) - len(closing)
    return authored[:position] + claim + newline + authored[position:]


def _rc_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)[:-1] + '\\0"'


def version_resource(
    destination: Path, numeric: str, version: str, stamp: BuildStamp, publisher: str, description: str
) -> str:
    """Render one VERSIONINFO; the compiler's ``CADRUMO_BUILD_DEBUG`` selects the build type strings."""
    release = _rc_string(display_version(version, stamp.build_id, "release"))
    debug = _rc_string(display_version(version, stamp.build_id, "debug"))
    return f'''#include <winver.h>
1 ICON "{(destination / "cadrumo.ico").as_posix()}"
1 VERSIONINFO
FILEVERSION {numeric}
PRODUCTVERSION {numeric}
FILEFLAGSMASK VS_FFI_FILEFLAGSMASK
#if CADRUMO_DEVELOPMENT
FILEFLAGS VS_FF_DEBUG
#else
FILEFLAGS 0
#endif
FILEOS VOS_NT_WINDOWS32
FILETYPE VFT_APP
BEGIN
 BLOCK "StringFileInfo"
 BEGIN
  BLOCK "040904b0"
  BEGIN
   VALUE "CompanyName", {publisher}
   VALUE "ProductName", "CADRUMO\\0"
   VALUE "FileDescription", {description}
#if CADRUMO_BUILD_DEBUG
   VALUE "FileVersion", {debug}
   VALUE "BuildType", "debug\\0"
#else
   VALUE "FileVersion", {release}
   VALUE "BuildType", "release\\0"
#endif
   VALUE "ProductVersion", "{version}\\0"
   VALUE "BuildId", "{stamp.build_id}\\0"
   VALUE "BuildDate", "{stamp.build_date}\\0"
  END
 END
 BLOCK "VarFileInfo"
 BEGIN
  VALUE "Translation", 0x0409, 1200
 END
END
'''


def verify(
    package: Path, *, destination: Path | None, product: bool, build_root: Path | None, already_relocated: bool = False
) -> None:
    """Run the Windows hostile-loader acceptance suite."""
    windows_verify(
        package, destination=destination, product=product, build_root=build_root, already_relocated=already_relocated
    )


def analyze_trace(directory: Path, build_root: Path) -> None:
    """Check lossless Windows kernel-file events for the scoped process tree."""
    from .windows_trace_analysis import analyze

    analyze(directory, build_root)
