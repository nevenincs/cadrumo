# Native distribution contract

## Explicit build target and dependency inputs

`CADRUMO_TARGET` selects a canonical target from
`dev/packaging/runtime_wheelhouse_contract.py`. A configured binary directory
cannot be reused for another target. `windows-x64` remains the Windows physical
mapping spelling; the canonical distribution target is `windows-x86-64`.
The four configure presets declare target identity. Linux/macOS require an
explicit compiler/sysroot toolchain, reviewed SDK pins and matching native
runner; preset existence does not establish support.

For native Linux compiler and library verification, use the target's digest-pinned
manylinux image from `native/toolchain.json` with
`-DCMAKE_TOOLCHAIN_FILE=<source>/native/cmake/ManylinuxToolchain.cmake`.
That toolchain requires glibc 2.28 and the image's GCC toolset; it refuses a newer
host libc instead of silently changing the deployment floor. Supply a target-capable
Rust root at or above the Rust floor and explicit readelf, patchelf and zstd paths as
described below.

The `macos-arm64` preset selects `native/cmake/DarwinToolchain.cmake` on a native
arm64 Mac. Supply `CADRUMO_DARWIN_COMPILER` as an absolute compiler path and
`CADRUMO_DARWIN_COMPILER_IDENTITY` as its reviewed full Apple clang version
header. Supply `CADRUMO_DARWIN_SDK_ROOT` and `CADRUMO_DARWIN_SDK_VERSION` for the
reviewed macOS SDK; its `SDKSettings.json` must agree. Conflicting compiler or SDK
inputs refuse configuration. The toolchain preserves the canonical architecture
and deployment floor and does not change the host's selected developer tools.
Supply an explicit `CADRUMO_RUST_LINKER` carrying that same compiler and SDK;
Cargo does not inherit CMake's sysroot options. Builder receipts bind the selected
files and complete SDK inventory to their bytes. A developer records these
per-machine values once in an ignored `CMakeUserPresets.json` configure preset
that inherits `macos-arm64` (for example from `xcrun -f clang`,
`xcrun --show-sdk-path` and `xcrun --show-sdk-version`), together with
`CADRUMO_RUST_ROOT`, `CADRUMO_ZSTD`, `CADRUMO_INSTALL_NAME_TOOL`,
`CADRUMO_CODESIGN`, `CADRUMO_CARGO_DENY` and the agent source directory. The
binary directory's cache retains them, so the `just` native recipes reuse the
same reviewed inputs. `CADRUMO_NATIVE_SIGNING_IDENTITY` defaults to `-`, the
ad-hoc identity, which is also the signature Cadrumo distributes: the project is
open source, holds no Apple Developer ID or other code-signing certificate, and
its builds are not notarized. Another local identity changes only the seal on
that builder's own images.

`CADRUMO_CONFIGURE_PAYLOAD=OFF` configures native component targets and their tests
without the full product/documentation/desktop assembly graph. It supports backend
bring-up on a native builder. It provides no bundle, installer or package acceptance
result. The option defaults to `ON`; enable it again for full payload builds.

`native/toolchain.json` keeps common tool version floors and a `targets` object with
per-target Rust triples and CPython acquisition pins. The `cmake`, `rust`, `msvc` and
`windows_sdk` values are minimum versions without an upper bound: configure admits
any release at or above each floor and refuses an older one, naming the floor and the
version found. An explicit `CADRUMO_RUST_ROOT` selects Rust; otherwise configure
resolves rustup's active toolchain for the source tree, which must have the target's
standard library installed. On Windows the toolchain file selects the newest installed
x64 MSVC toolset and Windows SDK at or above their floors; `CADRUMO_MSVC_VERSION` and
`CADRUMO_WINDOWS_SDK_VERSION` select another installed release at or above the floor.
These selections are cached per binary directory, and the resolved versions are recorded
under `tool_versions` in `generated/build-toolchain.json` and in the configure build
facts. Windows uses the pinned
official NuGet SDK. Linux x86-64/AArch64 and macOS ARM64 use the reviewed Astral
Python Build Standalone 20251209 full shared-library SDKs for normal-GIL CPython
3.13.11, with exact archive hashes and target/ABI provenance in `native/toolchain.json`.
Missing or mismatched pins refuse provisioning. Acquisition retains provider
metadata and all embedded dependency notices; assembly stages those notices and
the canonical CPython notice through the declared license inventory.

For tar.zst SDKs, configure `CADRUMO_ZSTD` as an explicit absolute builder
executable. Its content hash and canonical source provenance enter
`generated/build-toolchain.json`; the path is not a target SDK pin. Standalone
provisioning accepts `--build-toolchain <file>` with that configured decoder.
Linux assembly requires explicit `CADRUMO_READELF` and `CADRUMO_PATCHELF` tools;
macOS requires `CADRUMO_INSTALL_NAME_TOOL` and `CADRUMO_CODESIGN`, and records
`CADRUMO_NATIVE_SIGNING_IDENTITY`, `-` unless set. Native tools are checked against configured
content identities and are never discovered through the runtime PATH.

The selected host interpreter, compiler, linker, Rust tools, uv and toolchain file
are recorded in the same builder provenance. Explicit sysroots use bounded,
deterministic file inventories in builder sidecars; links may not escape the
SDK or form cycles. Changed configured tool bytes require reconfiguration;
each action invalidates only for the toolchain inputs it consumes. Pure Python
product wheels do not include native compiler or sysroot identities. CMake and
Cargo share the selected linker configuration; cross/sysroot builds require the
reviewed `CADRUMO_RUST_LINKER` wrapper.
Configured provisioning, product and build-tool actions execute the selected,
hashed uv path; standalone commands may supply `--uv`. Native Cargo outputs live
in `cargo/native`, separate from `cargo/desktop`. Each native Cargo target
directory is a direct member of `cargo/native` and none contains another: the
package components build in `cargo/native/components`, and each test, lint or
separately built crate has its own sibling. A changed native toolchain identity
cleans only the admitted target directory under an OS lock, then publishes its
identity after a successful Cargo command. Debug and Release
are the supported profiles; single-configuration generators require an explicit
`CMAKE_BUILD_TYPE`.

Native writer commands require an enrolled repository `build/<configure-preset>`
directory. The build-path manifest and CMake cache must agree with its source and
physical location; linked roots, traversal and external output destinations are
refused before project writes. Configure-time generators can run after the manifest
is emitted and before the cache exists, but their destinations must still belong to
a declared output. Reconfigure older build directories when their manifests describe
obsolete output layouts. Build verification scratch and evidence belong to the same
build owner. Explicit source-authoring and installation commands retain their own
destinations and are not prerequisites that a native build performs implicitly.

Provisioning selects the base dependency closure from the lock with target
markers and wheel ABI/floor checks. It installs exact wheel URLs with required
SHA256 hashes, explicit target and Python version; it never executes the SDK
interpreter. `runtime-inputs.json` records the selected wheel identities. Product
wheel construction uses host CPython at the exact release-builder patch, and
assembly rejects duplicate distributions, mixed cohort versions and target/ABI
metadata disagreement. Optional integrations remain separate capabilities.

Private build-cache schema 3 hashes every regular output and records contained
SDK link text, target identity and target bytes, traversing each directory once.
Escaping links, cycles, and added, missing or changed files refuse reuse,
including changes that preserve size. CMake invokes that validation on every
shared provisioning/product action. Earlier cache schemas rebuild.
Archive extraction rejects links, special files and ambiguous member names and
restores executable permission bits from Unix ZIP entries. Runtime, loader,
relocation and desktop acceptance still require the extracted target artifact.

CMake defines compilation, installation and ZIP packaging. All four target
mappings and native backends are enrolled; final native, relocation, deployment
floor and interactive acceptance remain target-specific gates. Enrollment and
fixture execution alone do not establish a supported complete release.
The existing Python product owns application
behavior. Native code owns bootstrap before Python exists.

## Source and generated ownership

| Concern | Authored owner | Generated output |
| --- | --- | --- |
| C interpreter host and CPython initialization | `native/interpreter/windows/`, `native/interpreter/posix/` and shared bridge | `<binary-dir>/bin/<Config>/` |
| Shared Rust platform implementation and C ABI | `native/platform/` | `<binary-dir>/cargo/native/components/` |
| Rust application library and compatibility probes | `native/application/` | `<binary-dir>/cargo/native/components/<rust-target>/<profile>/` |
| Shared package declarations and physical platform mappings | `native/package-layout.json`, `native/platforms/` | `<binary-dir>/generated/` |
| Every packaged image's process environment: names and kinds, name groups, launch profiles, invocation tables, the storage-root rule and its vectors, package component locations, the native-host exit range | `native/application-environment.toml` | The `application_environment` section of the JSON contract, with matching Rust constants and C definitions |
| Build-time contract projection | `dev/packaging/native/` | C header, Rust constants, JSON contract |
| Build graph and packaging targets | `CMakeLists.txt`, `CMakePresets.json`, `native/cmake/` | Selected CMake binary directory |
| Package assembly operations | `dev/packaging/native/` | `<binary-dir>/stage/<Config>/app/` |
| Product identity, runtime transport and runtime exit reasons | `src/cadrumo/core/product_identity.py`, `connection_transport.py`, `src/cadrumo_client/contracts/contracts.py` | Native identity, transport names and exit-reason table (never an environment input) |
| The command line's settings, built-in default root and member locations | `src/cadrumo/core/config.py`, `storage_environment.py`, `storage_taxonomy_locations.py` | None. They serve runs outside a package; the package-side conformance check holds them to the package declaration |
| Exact Python version | `dev/packaging/release-python-version` | Build input |
| Third-party dependency closure | `pyproject.toml`, `uv.lock`, existing constraint exporter | Installed locked dependencies |
| Python release cohort | `dev/packaging/python_cohort.py` | Existing three-wheel cohort |
| Bundled user documentation | `docs/` and its `dev/docs/` build driver; language set in `native/package-layout.json` | `<binary-dir>/user-docs/` |

Shared packaging owns dependency installation, product wheel assembly, standard-library
ZIP creation, manifests, artifact verification dispatch and cleanup. Physical names
come from the selected `native/platforms/` contract. Windows SDK acquisition, PE
relocation, pywin32 patches, executable resources and hostile-loader tests belong to
`dev/packaging/native/platforms/windows*.py`; its native build belongs to
`native/cmake/platforms/Windows.cmake`. The Windows runtime bootstrap lives under
`native/interpreter/windows/`. POSIX SDK acquisition and shared inventory live in
`dev/packaging/native/platforms/posix.py`; Linux ELF and macOS Mach-O relocation
remain with their respective backend modules. POSIX initialization/bootstrap
lives in `native/interpreter/posix/`. The selected contract's `bootstrap` field
owns the assembly dependency; backend names do not infer a source directory.
No Windows mapping is silently reused for another target.

Generated files never become an alternative authored inventory. Development
generators do not ship. Each assembly starts in a fresh directory. Runtime paths
are resolved from the executable and the storage-root rule that
`native/application-environment.toml` declares, never compiled from the build
machine. Runtime state is separate from the immutable application package.

Both Rust crates use the CMake Cargo command in `native/cmake/Rust.cmake` and
the selected platform adapter's compiler/linker environment. `rust_application`
participates in the default build and `bundle`; Cargo owns its incremental input
tracking, including embedded probe source. Debug and Release map to Cargo's
development and release profiles beneath the selected CMake binary directory.
The application `.rlib` is a build artifact for a Rust consumer, not a Python
extension or a runtime file to install. It does not enter the package manifest.

`verify` includes `application.rust` and `application.package` through CTest.
The package test consumes the selected layout's manifest location, checks its
complete file inventory, probes the delivered interpreter against every declared
distribution version, and checks the original inventory again. The native browser
quick check reads the packaged driver manifest and pins against a disposable empty
browser cache and reports it absent without creating browser data. This checks the staged
package. `verify-package` runs both the Python acceptance suite and the CMake-selected
Rust compatibility probe against the same freshly extracted ZIP. Its result records
the archive hash, manifest hash, extracted root and application-probe outcome; a failed
Rust probe prevents a passing result. The staged-package override does not redirect
this artifact check.
The standalone `application.package` CTest uses `live-package-tests` without a
release expectation; the artifact probe uses `live-release-tests` and receives
the verifier's archive-bound release expectation. Both feature selections are
intentional.
The same test file also runs the local engines' programs: it starts the package's
`llama-server` as the manager does and checks that it answers as the pinned build with
no model loaded, presents the fetched model at the llama.cpp context its pull recorded,
lists it under its alias and generates a counted token;
and it starts a real Ollama program and checks that it lists and generates from the same
model. The model is the one 1.2 MB file the tests pin, fetched by the engine's own Rust
fetcher from Hugging Face, so these tests need that network access. The package carries
no Ollama program, so the Ollama check uses one installed outside Cadrumo, found as the
engine reports one, and fails when there is none.
For a separately extracted or installed artifact, configure the absolute
`CADRUMO_APPLICATION_TEST_PACKAGE_ROOT` and run
`ctest -C Release -R "^application\." --output-on-failure` in that build directory. This verifies that
selected artifact and does not establish a successful fresh `bundle` build.

## Platform mappings

`P` means installed package root; `U` means the effective storage root. The rule
that selects it is declared in `native/application-environment.toml` and applied
by the platform crate to every packaged image. `CADRUMO_STORAGE_ROOT` is the only
variable that places storage; it names an absolute directory and wins in every
image, and a relative value is refused. Without it, every image, whatever
configuration built it, uses the per-user, per-channel default in the mutable-root
row; no build bakes a storage root into an image. Every other location is a
declared path beneath the root. The package manifest beside an image proves that
it belongs to an installed package and locates package files; it never selects a
root, and neither does the working directory or a search for a checkout. The
command line keeps its own
resolver and built-in default for runs outside a package. The package takes nothing
from it; the package-side conformance check only compares the two defaults.
`<name>` is `cadrumo` for the stable channel and `cadrumo-<channel>` for any
other, such as `cadrumo-preview`; the channel comes from the identity projection.

| Location in assembled ZIP | Windows x64 | Linux x86-64/AArch64 | macOS ARM64 |
| --- | --- | --- | --- |
| Executables | `P/python.exe`; application images such as `P/cadrumo.exe` and `P/cadrumo-manager.exe`; console entrypoints such as `P/bin/cadrumo-runtime.exe` and components in `P/bin/` | `P/python`, `P/cadrumo`, `P/cadrumo-manager`; console entrypoints in `P/bin/` | Same declared flat executable placement as Linux |
| Python | `P/python.zip`; dependencies in `P/cadrumo/site-packages/`; controlled `P/cadrumo/python.pth` | `P/python.zip`, `P/lib/cadrumo/site-packages/`, controlled `P/lib/cadrumo/python.pth` | Same declared Python placement as Linux |
| Native modules/libraries | `P/bin/`, qualified extensions beneath `bin/packages/` | `P/bin/`; qualified extension identities retained | `P/bin/`; qualified extensions and relocated install names |
| Immutable resources | `P/data/`, `P/docs/` | `P/data/`, `P/docs/` | `P/data/`, `P/docs/` |
| Mutable root | `%LOCALAPPDATA%\<name>`; a Debug image defaults to its build checkout's `var/storage`; delivered-artifact tests supply an explicit root | `$XDG_DATA_HOME/<name>` when `XDG_DATA_HOME` is absolute, else `$HOME/.local/share/<name>` | `$HOME/Library/Application Support/<name>` |
| Secure state | Existing Settings/taxonomy beneath the selected root | Same logical owner | Same logical owner |
| Transient IPC sockets | Native named pipes | Canonical runtime socket directory | Installed default: private product-family directory beneath the native per-user cache base |
| Loader | Static bootstrap CRT; explicit absolute DLL load with restricted search, then registered bundle directories | Relative ELF RUNPATH for every transitive dependency; audit LD_* and libc floor | Relative install names and rpaths; signing and hardened-runtime validation |

This table describes assembled artifact mappings. Installer/AppImage formats and
the macOS application wrapper have their own distribution definitions and native
acceptance; they do not change the current ZIP map. Linux new outputs use the
reviewed manylinux_2_28 builder, and macOS retains the canonical 14.0 product
floor. SDK enrollment does not prove deployment-floor or signing acceptance.

On macOS, installed runtime and manager sockets use the canonical transient
transport declaration to avoid Unix socket pathname limits. Persistent data
stays under `U`. Storage-root pins do not select the socket directory; explicit
operator socket overrides and development namespaces retain their isolation.
Both Python and Rust retain private directory identities and refuse replacement.
Generic storage materialization, inventory and reclaim exclude this shared
namespace, whose ownership lock files survive socket cleanup. The manager uses
compact channel/owner/session names from the generated contract. Its session
owner and IPC listener share one acquired namespace lock; the final holder
releases it. An exclusive binding permit lasts through socket cleanup and
listener closure. Admission and polling revalidate the lock's owner, private
mode, single link and retained inode without replacing or repairing it. This transport
implementation does not establish installed manager lifecycle acceptance.

Windows relocation passed real package-qualified extensions and transitive-DLL
artifact tests, including public pywin32 COM imports and pikepdf/qpdf.
Library-owned resources retain their wheel locations; assembly projects the
application authority into `data/authority` through its existing setting.

### Bundled llama-server

The package ships the upstream `llama-server` program and builds none of it.
`native/llamacpp-pins.json` pins one release archive per build target by tag, size
and SHA-256, and names the hosts it may come from. The `llama_server` CMake step
fetches the target's archive into `inputs/llama-server/archives/` under the
selected binary directory, never under `native/`, and refuses bytes that differ
from the pin with a typed `ArchiveMismatchError`. A verified archive stays in the
build tree between builds, as the CPython archive does.

The step keeps the launcher, every library it needs inside the archive, and, on
ELF and PE builds, the compute backends ggml opens by scanning its own directory.
The archive's other programs stay behind. Library links are kept as regular
copies under the name a loader asks for, because an installed package holds no
links. A receipt beside the kept files records the pin, each file's SHA-256 and
the libraries the files import that the host must supply. Assembly checks the
receipt, the files and the committed pin again, refuses any difference, and
records the receipt in the package manifest's `inputs`.

The program is staged in the layout's `llama_server` directory, `bin/llama/`,
beside the interpreter's native directory and not among its libraries. The
archive's licence files go to `docs/licenses/llama.cpp/`. Every staged file
enters the package manifest's inventory like any other file, so the exact
inventory check of an installation admits them and refuses a modified one. The
Windows backend leaves the directory out of the interpreter's DLL search
directories, because the program loads its own libraries from beside it.

On Windows the program imports the C++ runtime and loads it from its own
directory, so the package carries app-local copies of `msvcp140.dll`,
`vcruntime140.dll` and `vcruntime140_1.dll` in `bin/llama/`. Configure finds them
in the `VC/Redist/MSVC/<build>/x64/Microsoft.VC*.CRT` folder of the Visual Studio
instance and toolset it selected, using the toolset's `major.minor` line and the
newest redistributable build in it, never the search path. It records the folder
and each file's SHA-256 in the build toolchain, and assembly refuses a file that
is missing or changed. A staging check then reads the import table of every PE
image in `bin/llama/`: each imported library must be an operating-system library
(a fixed list and the `api-ms-win-` and `ext-ms-win-` API sets) or a file in that
directory, or the build fails naming the image and the library. `vulkan-1.dll`
belongs to the graphics driver; only `ggml-vulkan.dll` may import it, because
ggml skips a backend library that fails to load, so a machine without a Vulkan
loader loses that backend and keeps the CPU backends.

The files are staged before native relocation. On Linux the relocation checks
each ELF image against the glibc floor and rewrites its `RUNPATH`; the step also
refuses, before anything is staged, a Linux archive whose files need a newer glibc
than the target's floor, and names the files and versions. On macOS the
relocation rewrites each image's loader paths and seals it, so the application
bundle's seal admits the program's signatures as it does the other nested
images.

## Bootstrap and ABI

The host uses CPython 3.13's full initialization API, not the Limited API.
Headers, import library and runtime must be one exact build. The executable
does not import Python before `main`: it configures DLL lookup and explicitly
loads the bundled runtime. Python initialization lives in a private bridge DLL.
Upstream CPython behavior is retained through `PyConfig` and `Py_RunMain`.

The Rust platform provider is the sole native path/environment policy owner.
Its versioned C ABI uses fixed-width status and length fields, UTF-8 strings,
opaque context pointers, provider-owned buffers and a provider release function.
No Rust object, exception or allocator ownership crosses the ABI. Consumers check
the ABI before creating a context. Both C linkage consumers passed; delivery uses
static linkage so platform loading needs no application DLL before main. Static
copies share code policy, not process state.

### Launch profiles

`native/application-environment.toml` is the package's one declaration of every
packaged image's process environment. The `dev/packaging/native` generator
validates it against its schema (`schema = 1`) with the standard-library TOML
reader, refuses a violation, and compiles it into the `application_environment`
section of `contract.json` and into matching constants in `contract.rs` and
`contract.h`. No TOML parser enters a C host or the platform crate. The file is a
declared input of the contract step in `native/cmake/Contract.cmake`. The
generator validates the publisher's Google Desktop OAuth build provisioning
through its canonical Python owner. It embeds that identity in the native
contract and in the Python distribution's installation data. Its
other inputs from the Python product describe the product or its runtime
protocol, not any process environment: product identity, runtime transport, the
runtime's exit-reason table and the manager's locale strings. A static test holds
that list. The command line reads no packaging file, manifest or contract.

The generator writes the contract in one of three provisioning modes
(`--provisioning`), each into its own directory under the build tree,
`build/<preset>/generated/`. Only the publisher contract (`native_contract`,
directly in `generated/`) binds the publisher's client, and it is the only
contract a package stages or a package image compiles; without the publisher's
provisioning its generation refuses. The unprovisioned contract
(`native_contract_unprovisioned`, `generated/unprovisioned/`) binds no
package-fixed value. The desktop host's unit tests and lints compile it, and so
do the application, manager and launch-guard crates' own tests
(`application.rust`, `manager.rust`, `launch_guard.rust`), the application
crate's lints, and the platform consumer that `platform.rust` runs. The
synthetic contract (`native_contract_synthetic`,
`generated/synthetic-provisioning/`) binds every package-fixed value to an
obviously fake Google Desktop client generated at build time
(`dev/packaging/native/synthetic_provisioning.py`). The platform crate's launch
tests (`platform.resolver`) and the manager's supervision tests
(`manager.supervision`) and its fixture-mode lint compile it, so they prove how
package-fixed values reach every launch without the publisher's client. Neither
test contract is packaged. Each test builds in a Cargo target directory of its
own, so no shipped image is ever compiled from a test contract, and
`just test-native` builds and runs these tests with no publisher provisioning at
all.

The file declares:

- the environment names the package uses, each with a kind and a role (location,
  operator, package, pin, fixed, slot or pass), and the groups of names a profile
  admits from its caller;
- the operating-system name groups (`system`, `session`, `terminal`, `display`,
  `network`) a profile's base takes per platform family;
- the host pins: the temporary variables and the registry authority root;
- the storage root: its variable, the installed default per platform and channel,
  and the conformance vectors every resolver replays;
- the package's own component locations beneath the root (console workspace,
  webview, manager records and log) and the command line's log location, format
  and limits, which the desktop reads without asking Python;
- the name classes that a native parent's strict child filter clears when the
  child runs no interpreter image, such as the manager's dispatch to another
  manager image;
- the `PATH` composition;
- the native-host exit range and refusal codes;
- one launch profile per image or invocation, the invocation table that selects a
  profile, and launch vectors authored by hand.

Each image defines its process environment from its compiled profile before
Python starts. An image's identity is compiled into it: the generic `python`
image, a console entrypoint or a bundled image. No environment value or file
selects a profile at run time. The C hosts call `cadrumo_platform_define`; the
manager and the desktop reach the same `define_environment` function through the
crate, for the runtime image and for the environment they project.

A profile declares its base (the operating-system groups it takes from its
caller, or its caller's whole environment unchanged), its operator-overridable
names, its pass-through names, its pins, its fixed package values, its launch
parameters and its `PATH` policy. An undeclared name does not survive. Later
sources win over earlier ones: base names, operator and pass-through names,
host pins, package fixed values, then validated launch parameters, then `PATH`.
Global `package_fixed` values are applied last to every image and invocation,
including profiles that inherit their caller's environment.
`CADRUMO_GOOGLE_OAUTH_CLIENT_JSON` is one such value: build provisioning selects
the publisher identity once, and the native binary replaces any ambient value.
No profile may expose it as an operator setting, pass-through value or launch
slot. Python settings read the bundled metadata and accept no environment or
dotenv override. Contract caching binds the publisher client's digest without
recording the provisioning contents in its receipt.
The host passes an operator or pass-through name unchanged and does not judge how
a component uses it; the command line validates its own settings as before. The
operator groups are presentation settings, remote-interaction timings and display
settings, and the two package overrides.
No secret, authority, endpoint or consent name is in them. The runtime image's
profile admits no operator group, so the runtime and the workers it starts take no
operator overrides, except the two log capture levels (`CADRUMO_LOG_FILE_LEVEL`
and `CADRUMO_LOG_ROOT_LEVEL`), which it passes through so that its profile workers,
which inherit them, write the DEBUG records a run asks for. The generated environment reference lists each group and which
names each program passes.

- A launch parameter is a name a parent supplies within a slot the profile
  declares by name and kind, never by value. The host checks the kind first: a
  directory is an existing absolute directory, a port is a decimal integer from 0
  to 65535, an executable is an existing absolute file that is not a batch file,
  and a descriptor is a positive integer. Any other kind is non-empty. A missing
  required slot or a malformed slot refuses the launch.
- A profile may take as a slot a package fact that another image fixes and it does
  not. The generic `python` image takes `CADRUMO_PACKAGE_AGENT_EXECUTABLE` this way:
  the runtime, whose profile fixes it, relays it to the profile workers it starts
  on that image, which ask the bundled agent for its provider catalog.
- A profile that pins the root resolves it by the package's rule and sets
  `CADRUMO_STORAGE_ROOT`, the temporary variables to the `tmp` member beneath it
  and the authority root. A profile may instead take the root as a launch parameter
  without pinning it.
- `PATH` is set by the host and by no parent. For a profile whose policy is
  `package`, it holds the directory of the package's interpreter, the existing
  absolute directories of `CADRUMO_EXTERNAL_BIN_DIRS` where the profile admits
  that name, the package's native directory, existing installation directories
  declared in `native/application-environment.toml` for profiles that admit the
  external-directory setting, then the platform's system directory, in the
  order the file declares. Declared installation directories are considered
  only when they resolve to existing absolute directories; missing or relative
  candidates are skipped. The native directory holds the entrypoint images and
  the bundled agent image. A relative or missing explicit external directory
  fails the launch as a platform failure, not as a profile refusal. A profile
  whose policy is `inherit` leaves `PATH` as its caller set it.

An invocation is the exact argument pattern that selects a profile. The host
matches the arguments after the image's own path against the compiled table before
Python starts, left to right with no backtracking. A literal matches exactly. A
typed argument (a Windows handle, a POSIX descriptor, an opaque revision or a metadata identifier) is
validated by its kind, and a handle or descriptor also by its declared ordering. An
option is an optional flag followed by one typed value, present whole or absent.
Options come after every other argument, each at most once and in the declared
order. A revision is 1 to 128 ASCII letters, digits, underscores, dots and hyphens
that starts with a letter, a digit or an underscore, so it cannot read as a flag.
An identifier is 1 to 64 lowercase ASCII letters, digits or underscores, beginning
with a letter. It carries metadata and grants no process authority. The foreground
agent `auth login --provider IDENTIFIER` invocation uses its own profile: the
required hosted root, declared external binary directories and OS terminal/browser
environment, without gateway settings or provider credentials. The agent chooses
the provider's native login command and binds its home under that root. Provider
output belongs to the person's terminal and must not enter diagnostic logs.
The offline `auth providers --json` invocation reports supported operator login
actions separately from credential kinds. Service administration's `sign_in`
action validates that capability and the settings revision, selects sign-in mode,
stops the hosted tree and returns `sign_in_prepared` with a fixed package command
and its profile root. The terminal owner must bind that child to the person's
session lifetime. This preparation neither reads a provider credential nor proves
that authentication succeeded.

Desktop sign-in uses the separate `auth providers --interface gui --json`
capability catalog. The service's authenticated `connect` action checks that
capability and the settings revision, stops the gateway, reserves the profile
root and owns a hidden `auth connect --provider IDENTIFIER --method browser|device
--timeout 300` process. Private JSONL pipes carry a versioned start handshake,
bounded browser actions and terminal outcomes; the provider CLI owns the OAuth
callback and writes credentials directly into its profile-specific home.
`connect_status` and `connect_cancel` correlate one opaque attempt id. The dialog
observes only while open; 15 seconds without observation cancels the helper.
Lease or settings generation changes, service shutdown and explicit cancellation
also retire its Windows job before ownership is released. Browser URLs and device
codes are transient UI data and never diagnostics or persisted settings. A login
success does not certify model readiness or automatically resume a model request.
An unknown flag, a flag without a valid value, a reordered or repeated flag, a
spelling such as `--flag=value` and a trailing argument each leave the invocation
undeclared. A match selects the invocation's profile. The image's profile without an
invocation serves every other invocation; an image with no such default refuses any
invocation its table does not declare.

- The generic `python` image has a default profile and a `kdf-child` invocation
  for each platform family: the exact supervised key-derivation worker pattern,
  which the C hosts no longer recognise in code. The `kdf-child` profile passes its parent-defined environment
  unchanged with no pin or override. Isolated paths and package verification still
  apply to it, as to every profile.
- The `cadrumo-agent` image has no default profile; see Bundled interpreter
  images.

A launch the profile refuses never starts Python. The host writes one JSON object
as the last line on standard error and exits with status 125:
`{"native_refusal":"<code>","subject":"<name>"}`. The code is closed:
`launch_value_missing`, `launch_value_malformed` or `invocation_undeclared`. The
subject is the declared variable name, or the image for an undeclared invocation.
The value is never written. 125 is the last status of the native-host range 120 to
125 that the file declares and the generator emits to the hosts as
`CADRUMO_LAUNCH_PROFILE_REFUSED_EXIT`. The runtime's reserved table equals it,
which the package-side check verifies. The desktop image's role dispatcher also
exits 125 when it cannot host a role at all, such as an unsupported platform. A
supervisor reads 125 as a terminal launch refusal, never as a runtime exit reason:
the same image and arguments would be refused again, so the manager stands down at
once with `launch_refused` instead of restarting, while other launch failures
(1 and 2) keep their bounded backoff. The manager's exit classification does so, and
runtime exit reasons stay in 64 to 73. When the agent gateway or worker exits 125
before its ready line, the runtime ends the launch with its existing closed code
`agent_service_failed`. It reads the last line of the agent's standard error from a
bounded private tail and records the native code and subject in its redacted
diagnostics. The desktop's closed set of launch refusals does not change.

Environment definition is not a process sandbox. A profile decides which names a
process receives and not what the process does with them.

Per-profile vectors authored in the file (an image, its arguments and its caller's
environment in; the selected profile and the exact defined environment, or a
refusal, out) are replayed by the platform crate's tests, run as
`platform.resolver`, and by `dev/packaging/native/tests/test_launch_profile_vectors.py`.
Vectors for the POSIX family are replayed in Rust only on a POSIX build. The C
ABI function `cadrumo_platform_define` is exercised by the C consumers
(`platform.static` and `platform.dll`), including a supervised key-derivation
invocation, and on POSIX `platform.invocation` checks the refusal line the host
writes.

### Console entrypoints

`native/package-layout.json` names the console scripts that ship as native
executables, with their version-resource descriptions. Each name must be a
`[project.scripts]` entry in `pyproject.toml`; the layout loader refuses any
other. The platform mapping supplies the executable suffix. CMake compiles
the same host source once per entrypoint with the script name fixed at
compile time, so `cadrumo-runtime.exe` cannot be redirected to other code by
its arguments. The declared entrypoints are `aeat`, `cadrumo-mcp`,
`cadrumo-mcp-door`, `cadrumo-runtime` and `cadrumo-agent-service`; they ship in
the native directory as `P/bin/aeat.exe`, `P/bin/cadrumo-mcp.exe`,
`P/bin/cadrumo-mcp-door.exe`, `P/bin/cadrumo-runtime.exe` and
`P/bin/cadrumo-agent-service.exe`, without the suffix on Linux and macOS. On
Windows they lie under their version's directory with the rest of the payload;
on macOS each is signed as a nested executable of the bundle. Consumers such as the
desktop locate them through the generated inventory, never a spelled path.
The generated contract lists their file names; the platform library maps a
declared entrypoint image in `P/bin/` back to `P` and
refuses one found anywhere else. Every other image, including `python.exe` and
the desktop `cadrumo.exe`, keeps the package root as its own directory. Because
`P/bin/` also holds the bundled DLLs, every host links with
`/DEPENDENTLOADFLAG:0x800` so its load-time imports resolve from System32, and
assembly refuses a bundled DLL whose name matches a host import.

An entrypoint host applies its own launch profile, then performs the same loader
setup and isolated initialization as `python.exe`, and runs the installed console
script through `_cadrumo_bootstrap.run_entrypoint`. All arguments pass to the
script; the host intercepts none, and an entrypoint's profile has no invocation
table. `sys.executable` remains `python.exe`,
because runtime workers and the supervised KDF child relaunch it with
interpreter arguments. Entrypoint executables are startup files, hashed by the
package bootstrap before application code runs. CTest checks that each staged
entrypoint's help exits successfully. Product ZIP verification requires each
entrypoint's exit status and standard output for help and for an unknown option
to equal `python.exe` running the same console script, refuses a copy displaced
to the package root, then starts `cadrumo-runtime.exe` against an isolated
storage root with hostile Python variables and completes the verified runtime
handshake with the runtime's exact process image. The probe stops the runtime
through its process scope; it registers no service and leaves no process.

The interpreter excludes environment-derived Python paths, virtualenv discovery,
user site and automatic current-directory imports. Normal CPython `site`
initialization supplies the standard interactive helpers and package-local site
customization; `-S` disables that initialization. Necessary wheel path additions
must be generated from inspected package
metadata. `-m`, `-c`, scripts, stdin and child startup use the bundled executable.
The caller's working directory is retained for explicit script/file arguments;
it is not an implicit import root. This is environment isolation, not a sandbox.

### Bundled interpreter images

`bundled_images` in `native/package-layout.json` declares interpreter-host images
for a distribution that the package bundles and that is not one of Cadrumo's
`[project.scripts]`. Each entry carries the `distribution` it runs and the
`description` for its version resource. The layout loader refuses a name that is
not a lowercase hyphenated token or that is also a console entrypoint, and an
entry with other fields. Assembly refuses an image whose distribution the package
does not bundle. CMake compiles the same host source once per image with the image
name fixed at compile time, into the native directory beside the entrypoints. The
package declares one, `cadrumo-agent`, for the bundled agent; it is
`P/bin/cadrumo-agent.exe` on Windows and `P/bin/cadrumo-agent` elsewhere.

A bundled image differs from a console entrypoint in what `sys.executable` is. An
entrypoint host hands `sys.executable` back to `python.exe`. A bundled image stays
`sys.executable` and never sets `sys.frozen`, so a child that the agent starts with
`sys.executable` re-enters the same image and its launch profiles. The package
bootstrap finds the package root from the image's place in the native directory.

The separate `bin/cadrumo-agent-service` image (with the platform executable
suffix) is a C interpreter host compiled to invoke only
`cadrumo_agent_service.main`. Its console script is included in the Python
distribution, but the native host does not resolve that module through mutable
console-script metadata. Native desktop launches `serve --profile-id UUID` and
holds the generic runtime person channel on `cadrumo-runtime session hold
--profile-id UUID`. The service profile alone fixes the packaged agent, MCP relay,
AEAT and Python executable locations; runtime and ordinary profile workers carry
no agent launch parameter.

Assembly emits `data/service-descriptors.json` after native executable relocation.
Each descriptor pins the staged image SHA256, fixed module, explicit registered
operation ceiling and record capabilities. Its own digest covers canonical JSON
excluding `descriptor_digest`. The descriptor file is itself a hashed package
manifest member and a startup member. The `desktop-session` descriptor admits
only the staged native desktop parent image and grants no secret-record
capabilities. The `cadrumo-mcp-door` descriptor names the separate
`bin/cadrumo-mcp-door` image, a host compiled to invoke only
`cadrumo_mcp.mcp.main`, started with `--http` first. Like the holder it names
the staged desktop images of its packaging backend as its only parents, admits
no descendants and carries no operations, actions or record capabilities: the
door only presents keys for the runtime to verify, and the runtime grants its
class on the desktop application's registration of the child it started. A
package without a desktop image stages no door descriptor. The door image is its
own, so that the runtime matches it by exact digest and the process owning the
door's listener is that image alone. The service's provider-settings capability retains the original
encrypted namespace and schema; no encryption key leaves runtime custody. Its
model-role-selections capability keeps the models the person added to a local
lane's model list, and the one model the person picked in the agent's model picker
to read documents with, in a separate encrypted namespace under one fixed record
key, so a change never moves the provider-settings generation the running agent was
started under. Every kind of reading runs with the picked model, on any lane; a
picked model that lacks a capability a reading needs is refused, never replaced.

The agent image has no default profile. It admits the invocations declared in its
invocation table in `native/application-environment.toml`, each selecting its own
profile, and refuses any other module, verb, `-c` or script before Python starts. The
table includes the gateway, which runs the agent's command-line module with `serve`,
the worker, which runs the agent's worker module, store and version
invocations of the command-line module: `preflight` (interface versions and store
state in one read-only process), `stores-state`, `setup`, `migrate` with its
optional `--expect-from` and `--expect-head` revision assertions, and `version --json`,
and the agent's declared provider catalog, `providers --declared --json`.
The store and version invocations run in the gateway's environment, take no port and
no credential and start no gateway, so they select the `agent-gateway` profile
rather than a copy of it. The provider catalog needs no gateway, home, port or
credential and creates and reads no state, so its own profile, `agent-providers`,
takes the operating-system `system` group, the package's `PATH` and nothing else: no
name under the agent's prefix, no launch parameter and no pin. The profiles
`agent-gateway`, `agent-worker` and `agent-providers` name what each receives.

- **The agent's settings.** The agent reads its settings only from its process
  environment. The `agent-gateway` and `agent-worker` profiles admit every name
  under the agent's environment prefix, which the file's `agent` table declares
  with the agent's hosting-contract version, instead of a list of names: the package
  keeps no list of the agent's settings, providers or lanes. The generic `python`
  image and every other profile drop the whole prefix. The `agent` table's
  never-admitted names are dropped by every profile, in any letter case on Windows:
  the agent's settings-file variable and the two retired hosted program-path
  variables. A refusal line names a variable and never carries its value. The host
  does not decide hosted versus non-hosted policy and does not judge which admitted
  name is a credential: the agent's own refusals apply to what the profiles admit,
  including its refusal of a hosted start whose environment names a credential. The
  file names no credential; the agent's credentials and the worker's internal token
  travel on standard input.
- **Launch parameters.** The gateway takes the storage root, the hosted root, the
  gateway and worker ports as optional launch parameters, each checked by its kind;
  the prefix admission never bypasses that check. The worker takes the same
  parameters, and the settings the gateway writes for it (its gateway address,
  host, lifetime identifier and generation) reach it by the prefix. Neither profile
  pins the storage root, so the root a parent hands the gateway reaches the worker,
  and the agent forwards it to the programs and tool servers it starts. Both pin the
  temporary variables and the authority root.
- **What Cadrumo advertises.** The separate service tells the agent what Cadrumo supplies as
  plain variables under the agent's prefix, which the prefix admits and the file
  does not list: the absolute paths of the programs the agent may run
  (`PROGRAM_<NAME>`: `aeat` and the package's `python`), the tool server it may
  mount and that server's arguments as a JSON array (`TOOL_SERVER_<NAME>` and
  `TOOL_SERVER_ARGS_<NAME>`: `cadrumo-mcp`), and the
  names the agent forwards to what it starts (`FORWARD`: the storage root). The
  agent keeps no list of Cadrumo's tools, and Cadrumo keeps none of the agent's
  providers or lanes; trust in a tool comes from the tool server's own
  declarations, not from these variables.
- **Search path.** The gateway and worker profiles take the package's `PATH`
  composition, so the agent finds `aeat`, `cadrumo-mcp` and the bundled `python`
  beside the system directory. They also pass `CADRUMO_EXTERNAL_BIN_DIRS` so
  explicitly configured provider CLI directories survive gateway and worker
  re-execution. Profiles that admit this setting also receive existing
  declaration-owned installation roots such as the user's local executable
  directory and the platform's standard package-manager directories. The
  service forwards the public explicit-directory setting; each native launch
  validates explicit directories and composes its own `PATH`.
- **Runtime start.** The runtime image's profile fixes
  `CADRUMO_PACKAGE_AGENT_EXECUTABLE`, `CADRUMO_PACKAGE_RELAY_EXECUTABLE`,
  `CADRUMO_PACKAGE_AEAT_EXECUTABLE` and `CADRUMO_PACKAGE_PYTHON_EXECUTABLE` as the
  paths of the agent image, of `cadrumo-mcp`, of `aeat` and of the package's
  interpreter. The runtime starts the agent image at the first of them and reads no
  package manifest. Beyond the operating-system names the profile takes from it, it
  supplies only the gateway's declared launch parameters and the advertised names.

The package-side conformance check, registered in CTest as
`bundle.environment-conformance`, runs the assembled package's own interpreter
and compares what the package sets, passes or lets operators override with what the
installed command line, the runtime and the bundled agent declare. It fails on any
disagreement. Its comparisons are:

- each name and kind the package declares for the command line, against the
  command line's settings;
- the agent's prefix and hosting-contract version, each declared agent launch
  parameter, and the never-admitted names, against the bundled agent's settings
  and settings-file variable; that no declared name is one of the agent's
  credentials; and that every setting the gateway writes for its worker reaches
  the worker, by a launch parameter or by the prefix;
- the gateway's launch parameters, against exactly what the runtime's composer
  writes plus its advertised names, which the agent's prefix must admit, and the
  fixed agent, relay, `aeat` and interpreter paths the runtime reads;
- the native-host exit range, the refusal status and the refusal codes, against the
  runtime's reserved table;
- the command line's built-in storage-root rule (its variable and the directory
  names of the `stable` and `preview` channels) and the installed default it
  resolves, against the declared root rule;
- the command line's diagnostic-log directory and file name beneath the root,
  against the declared components.

`bundle.environment-launch` starts the assembled package's agent image the way the
runtime does, through the runtime's own composer, and checks that a launch the
profile does not declare is refused with the closed refusal line, that a hosted
gateway reaches the agent's own refusal `hosted_lane_unproven` (or
`agent_ready` once a proof of the agent's hosted lane exists), that the worker reports the port it
bound, and that the generic `python` image clears every name only the agent image
admits, an unlisted name under the agent's prefix included, sets the declared `PATH`
and pins the root to the command line's default.
The agent's names are read from the contract and from the installed agent, never
spelled in the probe.

`bundle.secret-descriptor` is opt-in (`external_tool`, run by `verify-native-live`). It runs
the staged `aeat` launcher with `config profile create NAME --secrets-fd N` and a
synthetic `{}` secret on an inherited descriptor, and requires the CLI behind the launcher
to refuse it for its missing passphrase fields; the same launch naming a descriptor the
child was never given must be refused for that descriptor.

`bundle.release-image-scan` runs on a Release package only. It refuses a package whose
product-owned files spell a storage variable the declaration retired, the development
`var/storage` default, the path of the checkout the build ran in or the builder's home
directory; the Python standard library, dependencies and the Node runtime are not scanned. A
Release build therefore compiles Rust with the checkout path, the builder's home, the Cargo home
and the toolchain root remapped to neutral prefixes, writes the desktop configuration's icon
paths relative to the checkout, records checkout-relative locations, home-relative (`~/`)
locations and no agent project location in the package manifest, and drops the installer's
`direct_url.json` records of wheels on the build host.

### Application images

The platform mapping's `application_images` list declares the native executables
that are not interpreter hosts. The `entrypoints` map stays reserved for console
scripts. Each entry carries:

| Field | Meaning |
| --- | --- |
| `name` | Image name; the file name adds the mapping's executable suffix, so `cadrumo` is `cadrumo.exe` on Windows |
| `placement` | Package-relative directory; only `.`, the package root, is implemented, and the loader refuses any other |
| `target` | CMake target that builds the image; the stage depends on it |
| `artifact` | CMake variable, defined in the root or `native/` directory scope, holding the image's absolute build path; a generator expression is allowed |
| `desktop` | Marks the one image that receives desktop registration; that image needs the bundled documentation |
| `signed` | The image belongs to the signing inventory; no step consumes the flag, because macOS assembly ad-hoc signs every Mach-O image and Windows images carry no Authenticode signature |
| `startup` | Optional, default false; `true` adds the image to `startup_files` |
| `version_arguments` | Arguments that make the image print the product version |

The loader refuses an unknown or missing field, a duplicate name or artifact
variable, a second desktop image, a name that is a console entrypoint or a bundled
interpreter image, and a file
name that equals, ignoring case, the first component of any declared package path
or file. Configure lists each image and whether it stages. `bundle` depends on
each staged image's target and artifact. Assembly copies each artifact into the
package before the manifest is hashed. It refuses an image without a supplied
artifact, an artifact that is missing or lies outside the CMake binary directory,
and an artifact for an image the package does not stage. The package manifest
hashes each image like any other file. CTest runs each staged image with its
version arguments as `bundle.image.<file>`. Product ZIP verification requires each
staged image to be hashed, its startup membership to match its declaration and its
output to carry the product version.

`cadrumo.exe` comes from `desktop-host-build` through
`CADRUMO_DESKTOP_HOST_EXECUTABLE`, which the desktop project defines, and
`scripts/tauri.mjs` refuses a build whose Cargo binary is another file. It is not a
startup file. It never runs the package bootstrap and checks the interpreter's
digest itself, so hashing it at every interpreter start would refuse Python over a
file Python never loads. `python.exe --check-package`, payload validation and ZIP
verification hash it. With `CADRUMO_PACKAGE_USER_DOCS=OFF` the package omits it,
because the desktop project always builds the documentation and the desktop serves
it; ZIP verification then requires its absence. The source build configures the
desktop project, so configuring it requires `npm` and `node`.

`cadrumo-manager.exe` comes from `rust_manager` through
`CADRUMO_MANAGER_EXECUTABLE`, which `cmake/Manager.cmake` defines in the `native/`
directory scope. It is the per-user runtime manager, not the desktop application,
so every package stages it, with or without the documentation. It is not a
startup file. Its Windows version resource names the manager: `FileDescription`
is the channel's manager name, such as `Cadrumo Background Services`,
`ProductName` is the channel's product name, `FileVersion` and `ProductVersion`
are the release version and `OriginalFilename` is `cadrumo-manager.exe`. The
crate's build script writes that resource and the process manifest without a
resource compiler, from the `CADRUMO_ID_*` identity projection.

### The component engine

The native component engine reports, plans, sets up, checks and removes the browser and
the local AI. The desktop links it in process and is the only surface that provisions;
the command line, the TUI and the MCP service neither provision nor start the engine.
The engine words nothing: its rows, reports and events carry closed codes and
locale-neutral facts (item ids, step and category codes, byte counts, versions,
digests), and the desktop words them from its locale catalogue.

The item ids are `browser` and `local_ai`. A setup that names no item covers every item
whose row offers an action. A quick check reads local files only: no network and no
model load, within 2 s. A full check also runs each item's network preflight, one
headless launch of the browser, and one generated token for each selected local model.
The person's local model selection, as role, model name and size, reaches the engine
from the desktop; a check, verification or general setup selects the local AI program
alone, and only a download names a model.

A setup's approval binds its plan's digest. A setup that carries a digest runs only
while the plan still has that digest and asks for no review, which is how a Resume
after an interruption proceeds without a second review. Without one, the engine asks
its owner to review the plan and computes the plan again after the answer, which must
still match; a plan that changed reports `plan_changed` with the current plan for a new
approval. An offline computer, an unreachable host or too little free space refuses
before any review; the free space must cover the download plus a fifth plus 1 GiB. A
setup stops at its next transfer chunk when it is cancelled, and a cancelled setup's
report names the item it stopped at and the `cancelled` category. A report's outcome is
one closed code; `busy` says that another engine changes the item and this command did
not follow it to its end.

A second setup of an item another engine is already setting up follows that setup
instead of refusing, whether that engine runs in this process or another. It plans
nothing, asks for no review and downloads nothing. It reports a following event for
each item, naming the digest of the plan the other setup was approved under, then that
setup's phase, progress, retry and server-wait events as it reaches them, and ends with
the result that setup reached for the items: completed, or the outcome, item and
failure category of the item it stopped at. A followed setup whose process dies reads
`failed` `interrupted`. The report carries every item's rows and no plan. Cancelling
the follower stops only the following, which ends `busy` while the other setup goes on;
stopping the followed setup itself is the person's act, made by leaving a cancel
request beside each named item's lock, which the setup looks for at every transfer
chunk. An item being removed is not followed and answers `busy`.

The engine coordinates through `components/activity` under the storage root. A setup
takes the writer lock of every item it will change before the first starts, so its
whole run reads as running, and keeps each item's activity record current with the run
id, the approved plan digest, every step reached, the latest byte figure, any retry
and any wait for the local AI server. Before it removes the record it writes the item's
end record, which names how the run ended for that item. A removal takes the same lock
and leaves no record of a run, so it is refused with `busy` while a setup holds the
item. A follower reads the record again when the folder's change notification fires on
Windows, and within 100 ms elsewhere, where no notification source is used yet; it
learns that the setup ended or died by taking the item's lock shared once the kernel
releases it, on a thread of its own, and a follower's cancellation ends its wait at once.

The desktop resolves the installation from its own image: the package's pin tables and
bundled browser driver, and the storage root with its fixed browsers, models and
server-home locations beneath it, by the same rules every other Cadrumo process uses. It honours the
`CADRUMO_PROXY_*` settings. On Windows the desktop places itself in a kill-on-close job
before it starts anything; on Linux and macOS it first starts a guardian process whose
process group every browser check and hardware query it starts is created into, and
the guardian kills that group once the desktop ends. Either way a browser it launches
for a check ends with it, however it ends; on Linux and macOS a process that moves
itself out of the group is not reached. The engine never runs the local AI server: the
runtime manager runs it on the fixed local AI address while the program is set up, and
contains it the same way, in a kill-on-close job on Windows and in a guarded process
group of its own on Linux and macOS, so the server and what it starts end when the
manager ends. The supervised runtime is contained the same way on Linux and macOS: it
starts in a guarded process group of its own, apart from the terminal's job control,
which its guardian kills when the supervising process ends however it ends, and which
the supervisor releases once it has observed the runtime's exit, so a clean drain is
unchanged. A local AI setup installs the program, records it with that address, and
waits up to 35 s for the manager's server before it pulls the models through it;
without a manager the setup fails with `program_not_running`.

## Mutable data and reconciliation

The native bootstrap applies the storage-root rule that
`native/application-environment.toml` declares. Python continues to own bucket
routing, encryption, authorization and member defaults. Without
`CADRUMO_STORAGE_ROOT`, every image uses the per-user, per-channel default of the
platform mappings. A relative `CADRUMO_STORAGE_ROOT` is refused. The command
line's own built-in default is the stable channel's; a native package pins the root
for its own channel before Python starts, and a pinned root is never re-resolved.
The native host is installed when its package root holds the package manifest;
otherwise a host that needs package files refuses. It never reads the working
directory and never looks for a checkout. Windows resolves the
default through `FOLDERID_LocalAppData`, not the environment, and replays the
generated storage-root vectors in the `platform.resolver` test. No
storage is migrated: a tree that an earlier installed build created beneath a
launch directory is neither read nor moved, and an operator who wants it sets
`CADRUMO_STORAGE_ROOT` to it.

The package declares its own names and locations once, in
`native/application-environment.toml`. The command line's taxonomy declares only
the locations the command line creates under a root it is given; it is not an
environment source for the package. The root variable is the one location name the
file declares: no variable relocates a member of the root, so the log, temporary,
component and model locations are fixed paths beneath it. Each launch profile says
which name groups it passes, so an inherited Python variable or any other name no
profile declares never reaches a packaged image. The development tool locations are
declared for no installed profile. Package-owned
`CADRUMO_EXTERNAL_BIN_DIRS` accepts existing absolute directories for external
executables. These directories affect child-process PATH, not DLL search.
`CADRUMO_CLI_REVEAL_IDENTIFIERS` is in the same group, so the installed command
line can show profile and bucket identifiers when the person asks for them; it
reveals no credential. The runtime image takes no operator setting except this
one, which the desktop's profile identity read through it requires. In a package, a setting that no profile passes takes the
command line's default. No development environment template is copied into the
package.

Temporary and cache locations follow the canonical storage declarations. Managed browsers,
model services, WebView profiles, exports and update staging require later owner
integration and write tracing; setting environment variables alone does not prove
their containment. OS-maintained logs, crash dumps and external browsers remain
outside the application's filesystem policy.

## Repeatable Windows commands

Run from the repository using its development environment. `native/toolchain.json`
declares MSVC, SDK, Rust and CMake version floors and pins the SHA256 of the official
CPython NuGet SDK. The
Python version comes from the existing release pin. Provisioning downloads that
SDK and the locked base dependency closure; optional integrations remain outside
this base package. The C host is compiled locally; CPython is the official binary
build, with matching headers and import library. No CPython source patch is applied.

CMake owns configure, build, installation and ZIP packaging. Configuration selects
an existing development interpreter through the system `uv` binary, or accepts
an explicit `CADRUMO_DEV_PYTHON`. Setup validates its version and dependencies;
builds never create or synchronize a Python environment. Compiler, Rust, Node and
uv executables remain host toolchain prerequisites. The `just build-native`,
`just test-native-bundle`, `just build-native-package` and `just test-native-package`
recipes select the host's CMake preset and target; authority publication happens
inside CMake's `registry_authority` step, and no recipe prepares a separate
interpreter before CMake.

```text
cmake --preset windows-x64
cmake --build --preset release
cmake --build --preset release --target verify
cmake --build --preset debug --target python_d
cmake --install build/windows-x64 --config Release
cmake --build --preset package-release
cmake --build --preset release --target verify-package
```

### Build output

`native/cmake/BuildLog.cmake` owns what configure and build print. Configure
reports each toolchain and identity check as it runs, then ends with a summary:
the product, target, channel and selected tools, the payload options, and every
build target grouped by role, with what it produces, where, and whether the
default build includes it. `cmake --preset <name> --log-level=VERBOSE` adds the
output directory layout, the clean targets, the CTest test names and the
builder's `uv` output; `--log-context` prefixes each line with the project that
printed it.

During the build, every step announces itself before its commands run as
`[cadrumo:<target>] <Config>: <what it does> -> <output>`, and prints
`[cadrumo:<target>] <Config>: complete` once its commands succeed. The Python
helpers it runs log under the same `[cadrumo:<step>]` prefix and stream the
commands they start, such as Cargo, uv and CPack, as those commands run.
`CADRUMO_BUILD_LOG_LEVEL` selects their level with CMake's names (`ERROR`,
`WARNING`, `NOTICE`, `STATUS`, `VERBOSE`, `DEBUG`, `TRACE`) and defaults to
`STATUS`: whether a step reuses or rebuilds its output and why, what it
produced, and how long it took. `VERBOSE` adds phase timings and enrolled-input
counts, and a non-empty `VERBOSE` environment variable selects it too. `DEBUG`
adds the full command lines and input fingerprints. Warnings and errors go to
standard error with a `warning:` or `error:` label.

```text
CADRUMO_BUILD_LOG_LEVEL=VERBOSE cmake --build --preset release --target bundle
```

A new custom target is described where it is created, so the summary and the
build output name it:

```cmake
cadrumo_build_step(step_comment my_target GROUP assembly
  SUMMARY "what the target does" OUTPUTS "${CADRUMO_PATH_STAGE}/$<CONFIG>/app")
add_custom_target(my_target ... COMMENT "${step_comment}" VERBATIM)
```

`cadrumo_describe_target` describes an executable or library the same way, and
`cadrumo_build_fact` adds a line to the summary. The configure summary lists any
target left undescribed.

`native/cmake/BuildPaths.cmake` owns build output directories and cleanup
groups. CMake writes `build-paths.json` in the binary directory; Python helpers
consume it without fallback directory definitions. Test fixtures use the test
runner's temporary storage. Every build output must have a declared CMake owner, output path and generation
target or configure operation. Undeclared generation is a build defect. Names
describe artifact function, platform and configuration. Development-status labels
are prohibited. Build directories contain
only declared build products and tool-managed intermediate files.

CMake owns the build graph. Python helpers perform portable filesystem and wheel
operations. Windows package acceptance uses PowerShell only to transport the real
installed lifecycle campaign to an explicitly configured disposable guest; it
does not generate product payloads or install services on the build host. The
default Windows desktop `bundle` fails unless both installed user and machine
campaigns complete in that invocation. Candidate payload and installer targets
remain independently buildable before acceptance. The separate Windows
`platforms/windows_trace.ps1` helper is an OS diagnostics tool. Linux/macOS adapters compile the enrolled native
hosts through explicit target toolchains; actual runner acceptance remains
separately recorded. Windows toolchain selection is scoped by
`native/cmake/WindowsToolchain.cmake`; Cargo gets explicit compiler-library and
linker paths without changing the caller's shell.

### Names, artifacts and targets

`<Config>` is exactly `Debug` or `Release`. The default binary directory is
`build/windows-x64`. Production is `python.exe`; the distinct development host is
always `python_d.exe`. Both use the pinned release CPython ABI and locked wheels.
Debug controls compiler optimization/symbols; `_d` identifies the development host,
not a CPython debug ABI. The `python_d` target always exists and is excluded from
the default build. Set `-DCADRUMO_INCLUDE_DEVELOPMENT_BINARY=ON` at configure time
to include it alongside production in the same package; shipping it is optional.

The standalone project `native/cmake/distribution` carries its own
`CMakePresets.json`. Its binary directory is `build/<configure preset name>` at
the repository root, such as `build/distribution-windows-x64`. CMake reads those
presets from the project's source directory: configure with
`cmake -S <project> --preset <name>` and build with
`cmake --build <binary directory> --config <Config>`. The desktop has no project
or build directory of its own; it is configured, built and tested only inside
the repository build.

Configuration refuses any other binary directory. `native/cmake/BinaryDirectory.cmake`
admits only `build/<name>` at the repository root, where `<name>` is a configure
preset of the project being configured; a directory of another name, or an
enrolled name elsewhere, stops with the enrolled names.

`native/cmake/BuildPaths.cmake` owns the output-directory map. Keys use uppercase
snake case; relative directory segments use lowercase kebab case. Configuration
rejects duplicate keys, duplicate destinations and overlapping directory owners.
Helpers consume the emitted `build-paths.json` rather than inventing output roots.

| Path beneath the binary directory | Contents |
| --- | --- |
| `inputs/python-sdk/` | Verified pinned CPython SDK, independent of runtime wheel changes |
| `inputs/runtime/` | Locked third-party wheels installed for staging |
| `inputs/build-tools/` | Pinned SVG renderer; never shipped |
| `inputs/agent/` | Built agent wheel and content inventory; never used as a runtime import path |
| `product/build/wheels/` | Existing CADRUMO three-wheel cohort built from source |
| `product/dependencies/` | Exact production closure plus those product wheels |
| `generated/` | Native contracts, metadata, icon and resource source |
| `timings/` | Per-action phase timing records, retained after failures until explicit cleanup |
| `bin/<Config>/`, `lib/<Config>/`, `symbols/<Config>/` | Native executables/DLLs, import libraries and symbols |
| `cargo/native/` | Native Rust build products; isolated from `cargo/desktop/` |
| `temporary/` | Preset-scoped compiler and test scratch; cleanup empties it and recreates the preset and CTest directories |
| `stage/<Config>/app/` | Complete application tree used by install and CPack |
| `install/` | Default local install prefix; override with `cmake --install --prefix` |
| `packages/<Config>/` | ZIP artifacts |
| `testing/<Config>/`, `verification/<Config>/` | Test state and extracted-artifact evidence |
| `user-docs/build/`, `user-docs/work/` | The language roots one documentation compile wrote, with its log and private storage |
| `user-docs/stage/` | Shippable documentation subset and its manifest, copied into each staged package |

Build identities move only on real change, and only for what changed
(`dev/packaging/native/build_stamp.py`, `dev/packaging/native/build_fingerprint.py`).
Each component has its own identity:

| Component | Images or outputs | Declared inputs beyond the shared ones |
|---|---|---|
| `interpreter` | `python`, `python_d`, the console entrypoints, bundled images and the CPython bridge | `native/interpreter/` (less its staged Python), the `platform` and `launch_guard` crates with their path dependencies, `native/platforms/`, the layout, `CompilePolicy.cmake`, `LaunchGuard.cmake`, the icon and resource generators; the file-API settings of the host targets |
| `installer` | MSI adapter DLL and maintenance runner | the `installer` crate closure, `manager/version_resource.rs`, `interpreter/windows/host.manifest`, `Installer.cmake` |
| `manager` | `cadrumo-manager` | the `manager` crate closure (with the installer library on Windows), `interpreter/windows/host.manifest`, the embedded desktop dispatcher, `Manager.cmake` |
| `desktop` | `cadrumo` | the `desktop/src-tauri` crate closure, the built frontend bundle, the frontend package and lock files, the desktop CMake and Tauri driver scripts, the C host sources and `build_layout.h` its linked host compiles, and the icon |
| `desktop-test-host` | the remote-debugging `cadrumo` the packaged tests drive | the desktop's inputs plus `tests/packaged/host.mjs`, the `webview2-remote-debugging` feature, and the desktop fingerprint |
| `app-payload` | the product wheels | every input `inputs-product.txt` enrolls, with the selected builder tools |
| `app-agent` | the bundled agent and its Node/ACP runtime | every input `inputs-agent.txt` enrolls from `CADRUMO_PACKAGE_AGENT_SOURCE_DIR`, with the selected builder tools |

Every native component also fingerprints `native/toolchain.json`, `native/CMakeLists.txt`,
`Rust.cmake`, `RustLinker.cmake`, `WindowsToolchain.cmake`, the platform adapters, the
generated `contract.rs`, `contract.h`, `contract.json` and `identity.json`, the selected
toolchain (`generated/build-toolchain.json`: compiler, linker, archiver, Rust and, for the
desktop, Node and npm executables by hash; the tool versions; the target configuration;
the CMake generator), the effective build settings (each host target's per-configuration
compile flags, defines, includes, sources and link fragments from the CMake file API reply,
and the Rust target and compiler environment every Cargo command receives,
`generated/rust-environment.json`), and every checkout file the previous build actually
read for it (Cargo dependency records and MSVC compiler read logs), so an undeclared input
still moves the identity. A fingerprint is a SHA-256 of contents, never timestamps;
`tests/` directories, `target/`, `node_modules/`, bytecode and prose are not inputs, and a
crate linked as a library contributes its library sources, not its own executables
(`src/main.rs`, `src/bin/`, declared `[[bin]]` paths). The `native.identity-coverage` test
fails when the last build compiled a checkout file a component does not declare.

Just before a component compiles, its build step resolves the fingerprint in the build
directory's registry (`generated/build-stamp.json`, shared by Debug and Release, kept by
every clean target): a known fingerprint returns the identity first allocated for it (the
registry remembers the last 64 per component, so reverting an edit returns its earlier
identity), and an unseen one allocates the next. The compile steps read
`generated/component-identity/<Config>/<component>.json`, rewritten only when that identity
changes; each configuration has its own, so Debug and Release built at once from different
sources never compile each other's identity.
The lookup and allocation run under one file lock, so builds that resolve the same inputs at
once (parallel `cmake --build` runs, MSBuild nodes, Debug and Release together) share one
identity. `native_metadata` resolves `interpreter`, the manager and installer Cargo commands
resolve their own component (`cmake_build run --build-identity <component>`), the desktop
targets resolve `desktop`, and the payload producers resolve `app-payload` and `app-agent`
from the identity their completion receipt binds.

- `build_id` is the UTC date of the identity's allocation `YYYYMMDD` plus a per-day
  iteration from `01` (`2026101903`; past 99 it keeps growing, `20261019100`).
- `build_sequence` counts every identity allocated in the directory, 1 to 65535. It is
  the fourth Windows FILEVERSION field and the `build_number`.
- `build_date` is the ISO UTC time of the allocation; `SOURCE_DATE_EPOCH` replaces it.
- `build_type` is `debug` for the Debug configuration, otherwise `release`, and
  `display_version` is `<version>+<build_id>`, with `.debug` appended for debug.

Each image embeds only its own component's identity. The C hosts read it from
`generated/<Config>/build_metadata.h` (over the identity-free `generated/build_layout.h`)
and their version resources in the same directory; the desktop's linked interpreter host
compiles a `build_metadata.h` its build script writes from the desktop's own identity, so
a change to the interpreter hosts alone (the CPython bridge, for example) rebuilds no
desktop. The mixed-build check is unaffected: the CPython bridge of the staged hosts sets
`sys.cadrumo_build`, and the bootstrap compares it with `build.interpreter`. A Cargo command that builds a component's images sets
`CADRUMO_IMAGE_COMPONENT=<component>` and `CADRUMO_<COMPONENT>_BUILD_ID`,
`_BUILD_SEQUENCE` and `_BUILD_DATE` (`CADRUMO_MANAGER_*`, `CADRUMO_INSTALLER_*`,
`CADRUMO_DESKTOP_*`) beside `CADRUMO_ID_VERSION`. The manager and installer build scripts
read their identity only when `CADRUMO_IMAGE_COMPONENT` names their own component, and the
manager's identity constants live in its executable, so the libraries linked into another
image read no identity: an unchanged component recompiles and relinks nothing, and a change
to one binary's sources rebuilds that binary and only what links its changed code. The
interpreter banner and `--version`, the manager's `--version`, the desktop's About entry and
the Windows version resources (`FileVersion` `<display_version>`, `BuildId`, `BuildType`,
FILEVERSION `<major>.<minor>.<patch>.<build_sequence>`) carry the component identity; the
desktop build script restamps Tauri's generated version resource with the sequence and
recompiles it with the selected SDK's `rc.exe`.

Each component also has a build record for readers outside the build,
`generated/build-identity/<component>.json` with its input inventory
`<component>.inputs.json` beside it; `read_record` and `changed_inputs` in
`build_stamp.py` read them. A record opens in state `building` when a build of a new
fingerprint begins, becomes `settled` once the component is built and staged from inputs
that still give that fingerprint, or `unsettled` when they moved while it ran, and lists per
configuration the SHA-256 of every artifact the stage holds for it. Only a step that builds
the images a stage ships opens the record: `native_interpreter_record` before the interpreter
hosts and the CPython bridge compile, `desktop-host-build`, `desktop-packaged-host` for the
test host, and a Cargo `build` of the manager or installer. Steps that only generate, test or
lint (`native_metadata`, `desktop-host-prepare`, the desktop host `test`, `clippy`,
`unit-test` and `unit-clippy` targets, and Cargo `clippy` and `test`) publish the identity
they compile with (`build_stamp --identity-only`) and leave the record describing the
staged bytes; so does a component resolved only because the one being built embeds it.

The package has its own identity, allocated when `app-payload` (or `app-native` /
`app-agent`) stages it, keyed on the logical staged content: every staged file by content
hash, except the native images, which count by the fingerprint of the component that built
them (the service descriptors that bind their bytes are compared the same way), plus the
configuration and the component and payload fingerprints. Restaging the same content,
including relinked but unchanged images, keeps the package identity; it lives only in data,
so it never forces a recompile. `data/build.json` and the manifest's `build` carry the
package's `build_id`, `build_sequence`, `build_number`, `build_date`, `build_type` and
`display_version`, and the interpreter hosts' identity under `build.interpreter`, which the
bootstrap compares with the running host to refuse a mixed build. They also carry
`source_commit`: the full commit hash the builder supplied in `CADRUMO_SOURCE_COMMIT`, or
null when none was supplied. The build never resolves it from version control, and a new
value restages `app-payload`. The manifest lists each
Cadrumo-built binary under `components` (name, role, path, component, version, build id,
sequence, date, type and display version of its own component), the agent's installed
closure under `agent.dependencies`, and the staged agent Node version under `tools.node`.

A release freezes the id, sequence or date of every component and package with
`-DCADRUMO_BUILD_NUMBER=<n>`, `-DCADRUMO_BUILD_ID=<id>` or
`-DCADRUMO_BUILD_DATE=<timestamp>` (written to `generated/build-freeze.json` at
configure time); an empty value allocates by content. ZIP names are
`CADRUMO-<version>-windows-x64-<Config>.zip`, or `CADRUMO-<version>-b<n>-...` with a
frozen number, with one matching top-level folder. A staged package's exact bytes are
identified by the SHA-256 of its `data/package-manifest.json`, which hashes every file.
The version belongs to `pyproject.toml`. The icon derives from the existing
`docs/_static/cadrumo-icon.svg`.

The Windows preset scopes `TEMP`, `TMP` and `TMPDIR` to its build tree before
compiler discovery and builds. The host embeds a long-path-aware Windows manifest
so deeply nested product resources remain readable after Unicode/path relocation.
Both hosts embed `interpreter/windows/host.manifest` directly as process resource
1, including Windows 10 compatibility and `asInvoker` privileges. Linker manifest
generation is disabled; a post-link check rejects any source/resource byte
divergence before staging. ZIP acceptance also checks the reported Windows version.

| Target | Operation |
| --- | --- |
| default / `bundle` | Build the application payload and, for Windows desktop deliveries, its matching background-services installation kit at `stage/<Config>/services` |
| `app-distro` | Compatibility target for the complete `bundle` |
| `agent_project` | Build and inventory the wheel and locked production ACP modules from the local project folder configured with the cache-only variable `-DCADRUMO_PACKAGE_AGENT_SOURCE_DIR=<path>`, resolve the wheel's Python requirements against Cadrumo's and the agent's own `uv.lock`, and acquire the Node runtime the agent pins; no environment variable supplies the source selection and no source SHA pin is involved |
| `agent-install` | Build the complete bundle with the agent installed in `cadrumo/site-packages`; `cmake --install` copies that built payload to the selected prefix |
| `agent-uninstall` | Remove generated product dependencies and the selected staged bundle; the next bundle build reconstructs the complete dependency set |
| `agent-rebuild` | Remove the built agent wheel and dependent payloads, then rebuild the complete bundle from the configured project folder |
| `agent-checksum` | Build or reuse the agent, then check its recorded wheel checksum |
| `app-payload` | Internal payload assembly at `stage/<Config>/app`, including application images, runtime and documentation; a Windows desktop payload alone is not a complete delivery. In a tree configured for a stage refresh it is the only payload target, as below |
| `native-process-quiesce` | Before replacing this build's product images, request shutdown only for verified product processes whose executable images resolve inside this build's `stage`, `cargo` or `bin` trees, including their children; wait 10 seconds, then terminate survivors and refuse replacement if any remain alive |
| `verify-app-distro` | Build the complete bundle, run its smoke tests and inspect the package inventory, without ZIP or release verification |
| `zip` | Build the complete bundle, then create its install-based ZIP of the application alone; the services kit staged beside a Windows desktop payload is not archived |
| `release` / `verify-release` | Build the ZIP and run native, extracted-artifact and live documentation verification |
| `setup-native-builder` | Validate the existing development interpreter without installing tools |
| `registry_authority` | Publish a missing or stale authority through `publish-authority --if-stale`, then validate the publication and its source currency |
| `native_contract`, `native_metadata`, `native_interpreter_record` | Generate content-stable C/Rust contracts, resolve the interpreter hosts' build identity, generate executable resources, and open the interpreter hosts' build record before they compile |
| `rust_platform_static`, `rust_platform_shared`, `rust_platform_consumer` | Build one platform library format or its Rust consumer; `rust_platform` groups the libraries |
| `rust_application`, `rust_manager`, `desktop-host-build` | Build each application library, manager executable or desktop executable |
| `python`, `python_d` | Build a runnable standalone interpreter at `stage/<Config>/app`, including `python.zip`, native libraries and site-packages; `python_d` also includes the development executable. Uses the application package layout and assembler without product wheels, application images or user documentation |
| `cadrumo_entrypoint_<name>` | Compile one declared console entrypoint host, such as `cadrumo-runtime.exe` |
| `python_sdk` | Acquire and verify the pinned CPython SDK |
| `python_dependencies` | Install the selected runtime wheel closure and the agent's resolved dependencies, reusing the SDK |
| `python_product` | Build and install the CADRUMO wheel cohort into dependency staging |
| `user_docs` | Build every declared documentation language and stage the shippable subset; a `bundle` prerequisite unless `CADRUMO_PACKAGE_USER_DOCS=OFF` |
| `user_docs_build`, `user_docs_stage` | Compile documentation or prepare its shippable subset independently |
| `user_docs_verify` | Run all live documentation sequences independently of rendering and maintenance selectors; required by release verification |
| `user_docs_sequences_check`, `user_docs_sequences_refresh` | Check committed CLI transcripts or explicitly regenerate them through the documentation owner; select pages with `CADRUMO_DOCS_SEQUENCE_PAGES` |
| `desktop-frontend-install`, `desktop-frontend-chrome`, `desktop-frontend-palette`, `desktop-frontend-build`, `desktop-host-prepare` | Prepare each desktop dependency, generated input, asset bundle or host snapshot independently |
| `verify` | Build bundle/ABI consumers, run CTest including real dependency imports |
| `install` / `cmake --install` | Copy staged package to the chosen prefix |
| `package` | Standard CPack target; use `zip` for content-aware archive reuse |
| `verify-package` | Build ZIP, extract into a Unicode/spaces path, run cohesion and runtime probes |
| `clean` | Generator's standard build-output cleanup |
| `clean-stage` | Remove stage, testing, verification and temporary contents; recreate the temporary directories |
| `clean-timings` | Remove per-action timing records without rebuilding products |
| `clean-packages` | Remove ZIP and CPack staging trees |
| `clean-dependencies` | Remove downloaded SDK/dependencies and product wheel staging |
| `clean-native` | Remove bin, lib, symbols and Cargo outputs; retain configure metadata |
| `clean-desktop` | Remove declared desktop build outputs and test state |
| `clean-docs` | Remove documentation build roots, work state and the staged subset |
| `clean-<target>` | Remove the target's owned outputs; keep shared prerequisites and other configurations |
| `clean-all` | Remove enrolled outputs in every configuration and bounded cleanup groups; retain configuration, builder and installation receipts |

The agent dependency also builds its production JavaScript closure from the selected
project's `package.json`, `package-lock.json` and `.node-version`. The Node version,
archives and SHA-256 digests are pinned by the agent project in its own
`runtime/node.json`; Cadrumo keeps no copy. Construction
uses the configured Node/npm builders with lifecycle scripts, dev dependencies,
optional dependencies and executable links disabled. In particular, the adapter's
optional platform packages containing Claude Code are absent. The user's installed
provider CLI remains the only provider executable source.

Assembly verifies the runtime receipt and stages `node` and `node_modules` beside
`site-packages` under Windows `cadrumo/` or POSIX `lib/cadrumo/`, carrying Node and
dependency license notices. That directory's `agent-runtime.json` records the runtime inputs and file digests; the package
manifest inventories those files as well. The service adds the packaged Node
directory to the declared external binary directories before the user's provider
directories. It never uses the desktop-only capsule setting to select these assets.
The agent-only wheel updater refuses a changed runtime receipt and requires
`app-payload` to rebuild the complete dependency closure.

`bundle.agent` runs `native/tests/agent_smoke.py` using the staged application's own
interpreter. It refuses an interpreter or import outside that package, compares the
installed agent version and dependency versions with the manifest, checks inventoried
agent bytes, and invokes the installed version command. No test runner acquires,
builds or installs the agent.

The agent owns its Python dependency set and its own `uv.lock`; Cadrumo keeps no
copy of it and never re-locks it. `agent_project` resolves the built wheel's declared
requirements with two constraint sets read fresh at build time: Cadrumo's `uv.lock`
for the shipped extras, and the agent's lock exported with
`uv export --frozen --no-dev --no-emit-project`. A distribution only one lock names
keeps that lock's version. For one both locks name at different versions, the newer
version that satisfies both projects' requirements, transitive ones included, is
selected; when neither does, the build fails and names the distribution, both
versions, the requirement each violates and the repositories to change. The
resolution writes a hash-pinned `agent-dependencies.txt` of the distributions the
agent adds or whose version it replaces, and `python_dependencies` installs Cadrumo's
remaining locked wheels and those requirements into the one `site-packages`. Assembly
requires the installed closure to equal Cadrumo's base closure with the resolved
versions and the agent itself. The Python distribution's base closure is unchanged.
Build provenance records both lock identities, the resolved versions and the private
source/wheel hashes. The desktop launcher receives no source-checkout path.

`cadrumo --check-health` opens no window. It uses the same supervision startup
as the GUI: an existing installed manager keeps ownership, otherwise the host
acquires ownership and runs the shared manager core for the packaged runtime.
The canonical sign-in status helper must receive a verified runtime response
within 90 seconds. Supervisor or IPC failure returns nonzero. The check never
installs products or registers login start, and it drains and joins only its
own supervisor before returning. `bundle.health.cadrumo.exe` runs this check
and gates the lifecycle fixture. Installation is optional for this acceptance;
the installation kit is checked separately before the functional check.

Explicit cleanup never removes source files, the installed application or an
arbitrary path. It validates the CMake source owner and each resolved child path.
Shared provisioning and product actions record input fingerprints and output inventories
so switching configurations can reuse them. Selected authority and wheel metadata
inputs participate in the product dependency graph. Do not run independent builds
or cleanup concurrently in the same binary directory.
A subsequent build regenerates removed prerequisites. Run build before
`cmake --install`; that command copies an already assembled tree.

Content checks run on every invocation for the generated contracts/resources,
SDK, wheel closure, frontend, documentation, assembly and ZIP. Receipts bind input
bytes, command selections and complete output inventories. Missing or altered
outputs invalidate reuse. Unchanged generated files retain timestamps, including
when regenerated bytes match. Runtime wheel selection excludes development-only
lock changes; desktop tool changes do not invalidate native provisioning. Native
compilers and Cargo retain their normal source timestamp rules: touching a raw
C/Rust source may rebuild its owning binary. Changes to shared code correctly
rebuild its consumers. Individual Cargo clean targets remove public outputs;
`clean-native` and `clean-desktop` also clear the shared compiler caches.
Native builds publish a missing or stale authority through the canonical
`publish-authority --if-stale` entry point, writing only the gitignored authority
directory, then validate its descriptor, selected database and source currency.
They refuse only when publication fails or leaves the authority stale; no build
target rewrites authored sources. A current publication is left byte for byte
alone. Currency names the legal sources only, so a compiler edit still reaches the
authority through an explicit `just registry-publish-authority`.

`clean-setup-native-builder` and `clean-desktop-frontend-install` retain externally
provisioned dependencies with an ownership message. `desktop-frontend-install`
validates the existing frontend installation without creating a source-tree lock
or running npm. Provision it explicitly with `just setup-desktop-frontend`
before building; it keeps a current tree and serializes with other installs. Tool caches retain each
tool's standard machine configuration; builds do not redirect uv installations
or caches into application storage. Documentation reuse and verification scratch
belong to the selected binary directory.

The root install rule preserves source permissions, including executable bits on
POSIX hosts. Both installation and the ZIP consume the same staged application.

CPack writes each configuration's artifact locator after creating its archive.
The locator records archive and manifest SHA256 hashes and the development-host
presence from that package. Reconfiguring CMake leaves existing locators unchanged.
ZIP verification rejects a replaced archive before clearing previous acceptance
output and records the exact hashes tested. These hashes establish integrity,
not publisher authentication.

### Runtime library and cohesion

`python.zip` contains compiled standard-library modules and runtime resources.
Tests, GUI demos, tkinter/IDLE, ensurepip and SDK development directories do not
ship. The remaining runtime stdlib is retained because application imports can be
dynamic. Only the locked base third-party dependency closure and the three CADRUMO
wheels enter `cadrumo/site-packages/`, widened only by the locked closures of the
native bundle's shipped extra (`browser`); development and every other
optional extra are excluded. Playwright's Node driver ships with `browser`; its
Chromium builds do not, and are provisioned into profile storage on demand.
`Lib`, `Libs`, `Scripts`, headers and import libraries stay in build inputs. Native
extensions and their libraries are relocated under `bin/` with qualified module
names recorded in `data/native-modules.json`.

The platform contract explicitly removes Pillow's unused `ImageTk.py` and
`_imagingtk` extension alongside the excluded Tk standard library. The assembler
requires these exclusions to match and records each removed file, hash and reason
in the package manifest. Every retained native module is imported by the smoke test.

`cadrumo/python.pth` is generated data: only reviewed package-relative directories
are allowed, matching the native manifest. This file is consumed by the package
bootstrap, rather than executed by `site`. Every Cadrumo Python process starts through
the bootstrap, so a start reads only `data/build.json` and refuses a mixed build: it
lists, hashes and parses nothing else. The assembled package is the build's guarantee,
and the installer verifies a version once when it publishes it. `python.exe
--check-package` hashes the whole package, including delegated inventories, and
rejects extra files; only the build's own verification runs it, never the product.
This detects missing, damaged or mixed artifacts; it is not an authenticated
signature or a sandbox for Python code.

The product step takes a stable snapshot through existing source-tree helpers,
stages the selected published authority, and runs the existing wheel build hooks
for all three product distributions. The hook verifies authority currency and
publishes a current snapshot generation when necessary. It then installs all three
matching wheels into dependency staging. This Windows development build is not a
sealed release-cohort promotion; the cross-platform release lane remains separate.
The assembler relocates that authority once to `data/authority`. Neither runtime
startup nor the native assembler compiles it.

The generated extension map retains qualified module names. pywin32's three
path directives become explicit import paths, and its two extension DLLs receive
ordinary extension specs; its executable `.pth` directive is not run. PDFium's
generated ctypes loader receives one checked replacement of its library location.
Playwright's driver loader receives one checked replacement of its default Node
executable location, keeping its `PLAYWRIGHT_NODEJS_PATH` override.
The pywin32 package receives one checked replacement of registry environment setup
with bundled COM extension paths and `U/cache/pywin32/gen_py`. Qualified
`win32com.*` extension aliases follow its public import surface. These patches are
recorded with before/after hashes in `data/package-manifest.json`. The assembler
refuses unreviewed `.pth` files and conflicting DLL basenames. Installed wheel
RECORD locations describe original wheel contents; the package manifest owns the
assembled file inventory and hashes. This foundation does not support pip mutation
of the installed package.

Windows PE import tables identify extensions used as transitive libraries, such as
`axscript.pyd`. Their directories join DLL search and their basenames must be
unambiguous. Ordinary package-qualified extensions load by absolute path and may
share a basename, as SQLAlchemy's two `_util_cy` extensions do. Smoke tests import
both the CPython SDK extensions and every retained third-party extension identity.

### Bundled user documentation

`native/package-layout.json` declares the bundled user documentation under
`user_docs`: its directory beneath `paths.docs`, the manifest name, the entry
address, the search address, the language set and the `media_types` table of
files the documentation scheme serves. Each language must be one of
the product's output languages, and English must be declared. `native/cmake/Docs.cmake`
defines the `user_docs` target for the source build; `app-distro` depends on it. `desktop-host-build` compiles independently.

`dev/packaging/native/docs_build.py` compiles the documentation once for every
declared language (`python -m dev.docs.compile_once --html-root`), as a user-scope
build from a private source copy, and each language's root is composed at
`user-docs/build/html/<lang>/`. The pages are read once however many languages are
declared. Ambient `CADRUMO_DOCS_*` settings are dropped and the compile gets its own
storage root. The site's one search index is then built over every root, under the
`full` Pagefind contract, into the English root. Rendering uses committed CLI
transcripts with strict Sphinx warnings; live sequence execution belongs to
`user_docs_verify`, required by `release` / `verify-release`. The step fingerprints
the contents of `inputs-user-docs.txt`:
documentation sources, documentation tooling, `src/`, the layout and the selected
published authority. Unchanged inputs reuse the previous roots. The documentation
does not depend on the platform or on the build directory, so a build configuration
can reuse its own `user-docs/work/user-docs` site after configuration-only input
changes instead of compiling again. The cache holds one site beneath that binary
directory, checked against its recorded inventory
before it is reused. Authority and source inputs must remain unchanged during
rendering. Live verification checks authority freshness. The previous search index is removed before
the compile, so staging can never accept an older root after a failed build.

For transcript maintenance, configure with
`-DCADRUMO_DOCS_SEQUENCE_PAGES=how-to/filing-spine`, then build
`user_docs_sequences_check`. Use a semicolon-separated
list for multiple pages; CMake schedules them with the build parallelism. An empty
list selects all enrolled sequences. Run `just docs-generate-sequences` separately
to refresh authored transcripts, then review the changed goldens. The CMake
`user_docs_sequences_refresh` target refuses source authoring. The normal
documentation build only checks goldens.
To maintain one sequence, leave the page list empty and set
`-DCADRUMO_DOCS_SEQUENCE_ID=modelo-390-inspect`. Page and sequence selections are
mutually exclusive.

`dev/packaging/native/docs_stage.py` stages the addresses of the published site
layout: English at `P/docs/user/` and every other language at
`P/docs/user/<lang>/`, where the owner's language switcher links. Those are the
addresses the documentation scheme answers, not the layout of the files stored;
the stored layout is below. Sphinx build state (`.doctrees`, `.buildinfo`, `_sources`)
and site-language directories nested in a source root are not copied. Only files
whose name `user_docs.media_types` types are copied, because the documentation
scheme answers every other file with 404; staging prints what it left out.
Staging refuses a language without its entry page or Pagefind module, an entry or
search file the table does not type, a linked source entry and a non-portable
path. In pages and stylesheets it refuses a loaded resource that names an
`http:`, `https:` or protocol-relative URL, a reference inside the package to a
file type the scheme does not serve, an inline event-handler attribute and a
`javascript:` URL. Loaded resources are the `src`, `href`, `srcset`,
`imagesrcset`, `data`, `poster`, `action` and `formaction` URLs of resource and
form elements, a refresh `meta`, and `url()`, `src()`, `image-set()` and
`@import` in stylesheets and `style` content. A followed `a` or `area` link may
leave the package, because the desktop opens `https:` and `mailto:` links
externally and refuses other schemes. Each refusal names the reference, its
location count and the first page and line.

The package holds one documentation structure and each language's text, not one
site per language. `P/docs/user/` therefore carries:

| Stored | Holds |
| --- | --- |
| `structure/<site path>` | A page's structure: its bytes with a slot wherever the languages differ, `U+E000`, the slot number in lowercase base 36, `U+E001`. For a file identical in every language, that file, stored once |
| `text/<language>.json` | A JSON array of that language's strings; element `N` is slot `N` |
| `languages/<language>/<site path>` | The files one language alone has and that are not pages |

`dev/docs/shared_structure.py` writes the structures and the strings and is the
format's definition. The addresses a request asks for are unchanged: the apex
language's site is at the top and every other language under `<language>/`.

`P/docs/user/manifest.json` is the documentation handler's input:

| Field | Meaning |
| --- | --- |
| `schema` | Manifest schema, currently `2` |
| `languages` | Declared languages, in declared order |
| `apex_language` | Language served at the documentation root, `en` |
| `entries` | Entry page address per language, such as `index.html` and `es/index.html` |
| `search` | The one search index address, at the site's apex, such as `pagefind/pagefind.js` |
| `script_hashes` | CSP `sha256-<base64>` values of every executing inline `<script>`, hashed after HTML newline normalization; inert types such as `application/json` are omitted |
| `stored` | Where each stored kind lives relative to `P/docs/user/`: `structure`, `languages`, and `text` per language |
| `pages` | The site paths served by composing a structure with a language's text |
| `files` | Every stored file relative to `P/docs/user/`, with its SHA-256; the manifest does not list itself |

`entries` and `search` are addresses; `stored`, `pages` and `files` describe the
files the package holds. The desktop host serves only what those describe and
derives the documentation origin's CSP from `script_hashes`;
[Desktop shell](#desktop-shell) describes the handler. It reads the manifest
once at startup and does not rehash a file per request; the package checks below
own the digests. The shell CSP does not govern the documentation.

Admission refuses a schema other than `2`, an entry or search address that
resolves to nothing servable, a `stored.text` whose languages are not exactly
`languages`, a text file outside `files`, and a page whose structure is outside
`files`.

The package manifest does not list each documentation file. It lists
`docs/user/manifest.json` with its hash and declares
`delegated_inventories: {"docs/user": "docs/user/manifest.json"}`. `python.exe --check-package`, payload
validation and the Rust package inspection hash the delegated manifest before using
it, merge its entries strictly beneath `docs/user/`, refuse an entry that escapes the
prefix or collides with a listed package file, hash every merged file and reject
unlisted files. Startup files never belong to a delegated inventory. Assembly in a
binary directory configured before this dependency existed stops with a reconfigure
instruction.

The package manifest also states `user_docs: {"directory": "docs/user", "bundled": ...}`.
`CADRUMO_PACKAGE_USER_DOCS` (default `ON`) selects whether `bundle` depends on
`user_docs`, and configure prints the active mode. With `OFF` the package has no
`docs/user/` tree and no documentation inventory, and states `"bundled": false`.
Full checks accept the missing tree only because of that statement and refuse a
statement that disagrees with the inventory or is absent. Payload validation refuses
a desktop executable from a package without bundled documentation. The desktop
project always depends on `user_docs`.

A development stage refresh (`-DCADRUMO_STAGE_REFRESH=ON`, the configure of
`just refresh-native-app`) holds for the configure that passes it: CMake clears the
request when read, and refuses it with a frozen `CADRUMO_BUILD_*` stamp or with
`CADRUMO_CONFIGURE_PAYLOAD=OFF`. In that tree `app-payload` no longer depends on
`user_docs` and stages the documentation an earlier build left in the tree, refusing
at configure time when there is none; `desktop-frontend-build` builds the same
bundle after a type check of the product sources alone and does not depend on
`desktop-window-fixtures`. `bundle`, `app-distro`, `agent-install`, `zip`,
`native-installer`, `verify`, `verify-app-distro`, `verify-native-live`,
`verify-package`, `verify-release` and `release` build nothing and fail. The
package manifest states `user_docs.reused: true` for that documentation and a
`stage_refresh` statement of what was left out; release verification, the package
archive (before CPack writes it) and the distribution configure refuse a manifest
that carries it. The CTest cases that assert the stage, `bundle.*` and
`application.package`, require the fixture of a `stage-refresh.refused` setup test
that fails. The request is read and cleared before any configure check can fail, and
the plain configure of the native recipes passes `-UCADRUMO_STAGE_REFRESH`.

## Desktop shell

`cadrumo.exe` is a Tauri host in `native/desktop/src-tauri/` with a React shell in
`native/desktop/frontend/`. Without arguments on an interactive desktop it opens
one window. With arguments, after `--headless`, or without an interactive desktop
it runs the installed CLI as a passthrough in the caller's directory. `--gui`
forces the window: it exits with 69 and `desktop_unavailable` when no interactive
desktop exists, and with 64 when other arguments follow it. On Windows an
interactive desktop means a visible window station with an input desktop the
process can open; on Linux a non-empty `WAYLAND_DISPLAY` or `DISPLAY`; on macOS a
graphical login session the process belongs to. The macOS window uses the system's
own title bar controls over the page's header. One window runs per user, channel
and storage root; the [Desktop single instance](#desktop-single-instance) section records
that contract.

### Launch projection and storage root

The Windows desktop image uses the GUI subsystem, so Explorer does not allocate
a console window. CLI launches attach to an existing parent console while
preserving inherited file and pipe handles; they never allocate a new console.

The host takes its package root from `CADRUMO_DESKTOP_PACKAGE_ROOT` when that is
set and otherwise from its own directory. It checks the package manifest's
platform and ABI against the generated contract and the interpreter against its
manifest digest. It then defines the environment its children receive with the
platform crate, by applying the `python` launch profile to its own environment,
without starting Python and on every platform. The result carries
`CADRUMO_STORAGE_ROOT` set to the root the package's rule resolved; every
other name is one that profile passes or sets (see Launch profiles). The host
spawns no Python process to learn a location. Profile and pointer validation
stays with the canonical account CLI read after the window opens.

The projection reports the child environment, the storage root, the webview, the
console workspace and the manager log, the log directory, log file, line format
and rotation limits, and the output language. The webview, workspace and manager
log are package component locations that the file declares beneath the pinned root.
The log directory is the declared `logs` location beneath the root. The log file name, line format and rotation limits are
the package's declared copy of the command line's own, which a package-side test
holds equal. The output language is the value the profile passed for
`CADRUMO_OUTPUT_LANGUAGE`, or the declared default. The host refuses a projection
with a relative path, a log file outside the log directory, an empty line format,
an output language that is not lowercase ASCII, or an environment that does not
carry exactly that root under the declared root variable. The host, every terminal kind and the CLI passthrough therefore
share one root whatever their working directory. The host adds no storage, log or
Settings variable of its own.

The webview profile directory is the absolute path the projection resolves for the
package's `webview` component (`U/webview`; no variable relocates it), and the host
refuses a projection without one. The
window state, `window-state.json`, lives in the same directory: the host restores
each window's size, position and maximized state when the window is ready,
shrunk and moved to lie within a current display, and on close writes the
record to a temporary file, flushes it and renames it over the previous record.
A missing or unreadable record means the configured defaults. No webview command
reads or writes it.

A launch that ends before the regular startup log exists records one payload-free
outcome line in the `cadrumo-startup-outcomes.jsonl` file of the declared log
directory beneath the root its environment selects. When that selection cannot be
resolved, the launch records nothing and creates no root: it reports on its standard
error and, where the platform shows one, in its native alert. It never writes into
a root the operator did not select, including the channel's default root.

### Origins and the documentation scheme

Origins are computed at startup from the window's `useHttpsScheme` setting, never
stored:

| Origin | Windows | Linux |
| --- | --- | --- |
| Shell | `http://tauri.localhost`, or `https://` with `useHttpsScheme` | `tauri://localhost` |
| Documentation | `http://cadrumo-docs.localhost`, or `https://` likewise | `cadrumo-docs://localhost` |

A Tauri development build also admits the `devUrl` origin as a shell origin.
`native/desktop/scripts/configuration.mjs` writes the documentation origin of the
target platform into the shell policy at build time, and the host recomputes both
origins at startup. The host refuses to start unless the shell
policy's `frame-src` is exactly the documentation origin.

`src-tauri/src/docs/` serves the read-only `cadrumo-docs` scheme from
`P/docs/user/`, composing a page from its structure and its language's text on
the way out. It reads `manifest.json` once at startup and never walks or
rehashes the tree; the package checks above own the digests. Each request is
answered as follows:

- Methods other than GET and HEAD receive 405 with `Allow: GET, HEAD`.
- A host other than the scheme's own `localhost` receives 404. Wry hands every
  `http(s)://cadrumo-docs.*` host to the handler, so the handler checks it.
- A path with a backslash, a colon, an empty or dot segment, a control
  character, a Windows reserved name or character, or a percent escape of `/`,
  `\`, `.`, `%` or a control receives 400. A path ending in `/` names its
  `index.html`.
- A file name the media-type table does not type receives 404. The address's
  own name decides the type, whatever the address is stored as.
- The address is then resolved against the manifest. Its first segment names
  its language when that segment is a declared language other than
  `apex_language`, and the rest is the site path; otherwise the language is
  `apex_language` and the site path is the whole address. The handler serves
  `<stored.languages>/<language>/<site path>` when `files` lists it, else
  composes `<stored.structure>/<site path>` with that language's text when
  `pages` lists the site path, else serves `<stored.structure>/<site path>`
  when `files` lists it, else answers 404. A stored path is no address of its
  own: a request for `structure/index.html`, `text/en.json` or
  `languages/es/x` asks for a site path nothing answers.
- A link or reparse point and a file resolving outside the canonical root
  receive 404. Structures and text files are read under the same containment.
- A page whose structure is not UTF-8, names a slot its language has no string
  for or is malformed, or whose text cannot be read as a list of strings,
  receives 500. No response carries part of a composed page.
- A served address carries its media type, the `Content-Length` of what it
  answers with, the documentation policy, `X-Content-Type-Options: nosniff` and
  `Cache-Control: no-cache`. Refusals carry the same policy and `nosniff` with
  an empty body.
- A language's text is read once and kept, because one file carries the strings
  of every page of that language.

A response sent before the policy is fixed carries
`default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`.
In a Tauri development build `CADRUMO_DESKTOP_DOCS_ROOT` may name a staged tree
that carries its own `manifest.json`; other builds ignore it and serve only a
tree inside the package.

The media types come from `user_docs.media_types` in `native/package-layout.json`,
which the generated contract carries. `names` matches a whole file name first;
`extensions` then matches the text after the name's last dot. Both comparisons
are exact and case-sensitive, and a name neither section types is not served.
Staging reads the same table, so no file ships that the scheme would refuse.

| Key | Media type |
| --- | --- |
| `pagefind-entry.json` | `application/json` |
| `html` | `text/html; charset=utf-8` |
| `css` | `text/css; charset=utf-8` |
| `js`, `mjs` | `text/javascript; charset=utf-8` |
| `json` | `application/json` |
| `woff2` | `font/woff2` |
| `svg` | `image/svg+xml` |
| `png` | `image/png` |
| `wasm` | `application/wasm` |
| `pf_meta`, `pf_index`, `pf_fragment`, `pf_filter`, `pagefind` | `application/octet-stream` |

### Content security policies

The shell document's policy comes from `src-tauri/tauri.conf.json.in`, whose
template frames nothing; the build replaces `frame-src 'none'` with the
documentation origin:

```text
default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src ipc: http://ipc.localhost; object-src 'none'; frame-src <documentation origin>; base-uri 'self'; form-action 'none'
```

Every documentation response carries this policy, built from the manifest's
`script_hashes` and every shell origin:

```text
default-src 'self'; script-src 'self' 'wasm-unsafe-eval' <script hashes>; worker-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; frame-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors <shell origins>
```

Pagefind instantiates WebAssembly from bytes and runs a same-origin classic
worker, so `'wasm-unsafe-eval'` and `worker-src 'self'` appear on the
documentation origin only. `connect-src 'self'` keeps documentation scripts away
from the IPC fetch transport, and `frame-ancestors` lets only the shell frame the
documentation.

### Launch token and command dispatch

Tauri treats every registered custom scheme as a local origin, and on Windows the
webview runs initialization scripts in every frame, so capabilities cannot keep
the documentation frame from IPC. The refusal is the host's own:

- **Token.** The host mints 32 bytes from the operating system's random source
  per launch and keeps their hexadecimal form in memory only. The type has no
  debug, display or serialized form, so it cannot reach logs or responses.
- **Top-frame gate.** The initialization script `src-tauri/src/shell/token.js`
  returns at once unless `window.top === window` and `location.origin` is a shell
  origin. Otherwise it defines a non-writable, non-configurable
  `window.__CADRUMO_SHELL__` whose `token` getter returns the token once and
  deletes itself.
- **Dispatcher.** `src-tauri/src/app.rs` routes every app command through one
  token check, so no command is registered without it. A JSON-object call
  presents the `token` argument. Any other body presents the `x-cadrumo-token`
  header: a raw body, or the JSON byte array that Tauri's postMessage fallback
  makes of one. The comparison takes constant time for a token of the right
  length. A mismatch is refused with `invalid_arguments` for the `webview`
  operation and recorded in host diagnostics. Command names must be unique
  across modules or the host refuses to start.
- **No plugin commands.** The configuration grants no capability. The clipboard
  plugin is registered for its Rust API only, and the opener is a Rust crate, so
  the webview reaches neither except through token-checked app commands.

### Channel interceptor

`src-tauri/src/shell/channel.rs` delivers every channel frame, terminal frames
and log batches alike, by evaluating
`window.__TAURI_INTERNALS__.runCallback(<callback>, {message, index})` in the
shell document. It consumes every frame. Tauri would otherwise keep larger frames
in a per-webview queue that any frame of the webview could drain with the channel
fetch command, which the access control exempts and which uses sequential ids. A
frame that cannot be evaluated is recorded as a failure and dropped, never
queued.

These barriers do not depend on frame-level capability scoping. No automated
test yet drives the packaged window from inside the documentation frame. If such
a test shows any delivery to that frame, the documentation moves to a separate
webview.

### Terminal sessions

The optional console/Python panel is closed by default. Each terminal is created
only on its first visible selection; a remembered open tab starts that tab alone.
Hiding or switching an activated tab retains its terminal and process.

Before opening xterm, the shell loads every bundled JetBrains Mono subset so
its glyph-width cache never measures a temporary fallback font. A failed font
load selects a system-only fallback for the document's lifetime. The WebGL
renderer positions cells explicitly and draws continuous box/block glyphs at
unit line height. Unsupported graphics or unrecovered context loss falls back
to xterm's DOM renderer without replacing the PTY. Hidden font-size changes
defer fitting until the pane has dimensions again.

The dedicated TUI uses native ANSI color roles, with light and dark Cadrumo
palettes owned by the desktop. Changing appearance recolors existing content
and hidden panes without restarting a process or writing to its input. The
console and Python panes follow appearance unless their explicit always-dark
preference is selected. The TUI pane and its header follow desktop appearance.
The terminal sets no `TERM_PROGRAM` and recognizes no escape sequence of its
own: a pane is a plain terminal, and nothing the TUI prints asks the desktop
to change appearance or open a page.

`src-tauri/src/terminal/` keeps at most one live PTY session per kind:

| Kind | Program | Starts in | Process role |
| --- | --- | --- | --- |
| `console` | Windows: `PowerShell\7\pwsh.exe` under `ProgramW6432` or `ProgramFiles`, else `System32\WindowsPowerShell\v1.0\powershell.exe` under `SystemRoot`, with `-NoLogo`; Linux: the account's login shell from `/etc/passwd` | Console workspace | `console` |
| `python` | `P/python.exe` with no arguments | Console workspace | `repl` |
| `tui` | `P/python.exe -I -m cadrumo.entrypoints.tui` | Console workspace | `tui` |

Every kind receives the same child environment, the one the `python` launch
profile defines for the host, with the package's native entrypoint directory and
bundled interpreter directory ahead of the `PATH` that profile composes. This
also applies to subprocesses launched from the Python REPL or TUI.
The shell program is resolved as an absolute path from fixed system locations,
never through `PATH`. The package-declared console workspace is created under the
canonical storage root for operator scripts and scratch files; it is separate
from encrypted profile custody. Shell startup profiles still run and may apply
the operator's own cwd or search-path customizations. On
Windows the host clears the inherited "ignore Ctrl+C" attribute before starting
any terminal child, so Ctrl+C reaches it.

| Command | Arguments | Result and refusals |
| --- | --- | --- |
| `terminal_open` | `token`, `kind`, `cols`, `rows`, `frames` (a channel) | `{session}`. Ids increase for the host's lifetime. A live session of the kind is refused with `session_unavailable`; an exited one is settled and replaced. |
| `terminal_write` | Raw body of at most 64 KiB, or a JSON byte array of at most 65,536 items; headers `x-cadrumo-token` and `x-cadrumo-session` (decimal id) | Accepted into a queue of 8 writes. A full queue is refused with `queue_full`, which is not recorded as a failure, and the shell retries. |
| `terminal_ack` | `token`, `session`, `offset` | Cumulative data-byte offset. A stale offset changes nothing; an offset past the delivered bytes is `invalid_arguments`; a replaced or closed id is `session_unavailable`. |
| `terminal_resize` | `token`, `session`, `cols`, `rows` | Each dimension 2 to 1000, else `invalid_arguments`. |
| `terminal_close` | `token`, `session` | `{}` once the session has settled. Otherwise the kill failure or `cleanup_failed`, and the session stays owned. |
| `diagnostics_snapshot` | `token`, `after` | Host diagnostics after a cursor. |

One channel per session carries every frame, so `exited` always follows the last
`data` frame. Each frame is one tag byte followed by its payload:

| Tag | Frame | Payload |
| --- | --- | --- |
| 0 | `data` | PTY output, 1 to 8192 bytes |
| 1 | `started` | UTF-8 JSON `{"pid": number}` |
| 2 | `exited` | UTF-8 JSON `{"code": number \| null}` |
| 3 | `failed` | UTF-8 JSON `{"error": {"code", "operation", "message"}}` |

Only `data` payload bytes count toward acknowledgements. The reader reads the
PTY in chunks of at most 8 KiB and stops reading once 512 KiB are
unacknowledged, so the child blocks on its own write and no byte is dropped. It
resumes when fewer than 128 KiB remain unacknowledged; a paused reader rechecks
at least every 50 ms, and a stop request releases it at once.

A finisher thread owns each child. After the child exits it closes the PTY,
joins the reader and writer, sends any `failed` frames and then `exited`. A
session stopped by the host sends no further frames. Settling kills a running
child and waits up to 3 s for the finisher; a session that misses the deadline
stays owned and its failure is returned. A window close request settles every
kind under one shared 3 s deadline and attempts each kind even when another
fails. A failure keeps the window open and is recorded. The start of a
shell-document load settles every session, and host exit settles again. PTY
bytes never enter host diagnostics or the log view.

### Log aggregation

`src-tauri/src/logs/` merges Python and manager file records and in-memory
native events, polled every 100 ms. `source` is an open enumeration:

- `python`: the log file the launch projection reports (`cadrumo.log` in the log
  directory) and its numbered rotations, which Python writes through its
  secret-scrubbing filter. The line format is the package's declared copy of the
  command line's own, which a package-side test holds equal.
  Continuation lines such as tracebacks become the record's `detail`, up to
  64 KiB. A record completes after its file has been quiet for 250 ms. Python
  records carry their raw timestamp and parse canonical UTC timestamps with
  milliseconds into `timestampMs`. Older offset-free timestamps retain a null
  `timestampMs`. The projected `diagnostic_context` suffix on the first physical
  header line supplies a bounded
  JSON object of scrubbed scalar fields, including the writing process role and
  pid and an opaque `diagnostic_id` when an attempt is active. A missing or
  truncated suffix leaves the original message readable without attribution.
  Multiline message continuations and tracebacks remain detail; JSON-looking
  continuation text never replaces the header's context.
- `host`: the host's diagnostics events, logged as `desktop`, with an RFC 3339
  UTC timestamp, a level and the child role and pid, or the host's identity for
  host events. Monotonic event sequences avoid replay after ring rotation. The
  scalar context carries lifecycle stage/outcome, child phase/exit code and
  safe failure code, operation, OS error kind and numeric OS code when known.
  Captured child output is never requested, so terminal bytes cannot appear.
- `manager`: `cadrumo-manager.log` in the log directory and its numbered
  rotations, the diagnostics lines a standalone manager process writes, with
  scrubbed lifecycle facts. A desktop that hosts supervision itself gives the
  supervisor its own diagnostics, so those records arrive as `host` events and
  no manager file exists. The manager state is then absent, not `missing`.

Each record exposes `context` alongside `process`. Parsed instants display in
the viewer's local timezone; offset-free legacy timestamps display unchanged.
Process identity, startup phase, outcome and correlation are visible in the row,
with complete scalar context beside continuation lines in the expanded detail.
Text filtering and copied lines include this context; copied timestamps retain
the original text. Python suffix objects are limited to 32 scalar fields with
strings of at most 512 characters.

The reader identifies a file by its first 1 KiB, not its name, and keeps a read
offset per file, so late, skipped, partial or racing rotations lose and repeat
nothing. It opens a file only for one read with default sharing, so a writer's
rename is never blocked, and it never infers a process exit from a file event.
The first poll reads at most 16 MiB across the existing files, newest first; a
poll reads at most 4 MiB per file. Lines longer than 16 KiB are truncated and
bytes are decoded as lossy UTF-8. Nothing is written, truncated, rotated or
deleted, and no record is persisted.

The source state is `available` when the file or a rotation was read and
`missing` when no log file exists yet. It is `unreadable`, with a failure, when
the log directory cannot be listed, the line format cannot be parsed, or reading
fails in two polls in a row; one failure can be a racing rotation. Its `detail`
names the log file.

`logs_subscribe` (`token`, `records` channel) returns `{subscription, states}`. The
ring holds 10,000 records, and a subscription's first batch carries at most the
newest 5,000.
Each subscription then receives at most one batch per 100 ms and none when
nothing changed. A batch is `{records, dropped, states}`, where `dropped` counts
records the ring overwrote before this subscription saw them. At most 8
subscriptions exist; a ninth evicts the oldest. A shell-document load ends every
subscription. `logs_unsubscribe` (`token`, `subscription`) refuses an unknown id
with `invalid_arguments`.

The host also writes its own diagnostics events to `cadrumo-native.jsonl` in the
log directory, rotated by the same declared limits.

Every native binary installs one panic hook at startup. It records each panic,
on any thread, as a `panic` event before unwinding begins, so a panic that
cannot unwind (inside a WebView2, window or service callback) is on disk before
the process aborts. The record holds the crate-relative source file, line and
column, the thread name and number, and a closed category derived from the
message; the message itself is never written. The hook takes no lock the
panicking code can hold: it joins the event ring only when its lock is free and
appends one line to the configured file without rotation, or to standard error
when no file is configured. Boundaries that contain a panic (app commands,
detached tasks, window procedures, the manager core) add a `failure` event with
the `panic` code for the operation it ended. The desktop configures its file
before creating any window. The SYSTEM service broker has no file; a contained
broker panic stops the service with `ERROR_PROCESS_ABORTED`, which the service
control manager records. Aborts that bypass panicking (stack overflow,
`std::process::abort`, fail-fast) leave no record here.

### Shell commands

| Command | Arguments | Result and refusals |
| --- | --- | --- |
| `desktop_environment` | `token` | `{outputLanguage, docs: {origin, languages: [{code, entry}]}}`, with each entry as a URL on the documentation origin, in manifest language order. |
| `open_external` | `token`, `url` | Opens the URL with the system's registered handler. Only lowercase `https://` with a host and no user information, or `mailto:` with an address, written as printable ASCII without a backslash and at most 8192 bytes; anything else is `invalid_arguments`. |
| `shell_clipboard_read` | `token` | `{text}`. |
| `shell_clipboard_write` | `token`, `text` | At most 1 MiB of UTF-8, else `invalid_arguments`. |

The host shows no native menu: the shell draws every context menu itself.

### WebView2 requirements

The installed WebView2 runtime must expose `ICoreWebView2_22`, which lets iframe
and worker requests reach a custom scheme, and `ICoreWebView2Settings3`, which
can turn off browser accelerator keys. This contract states the interfaces, not
a runtime version. When each webview is ready the host probes both through the
platform crate (`native/platform/src/desktop.rs`). It then turns off the default
context menus and the browser accelerator keys (reload, print, find, zoom and
developer tools) and reads both settings back. A missing interface is refused as
`unsupported_platform` and any other failure as `webview_failed`, both for the
`webview` operation. The host records the failure in its diagnostics and ends
with exit status 1.

### Runtime and sign-in dependency

The desktop holds no runtime connection and no runtime authority, and keeps no
session, receipt or credential. The TUI tab runs the TUI process and shows only
its output, including the reason the TUI writes on standard error and its exit
when no runtime admits it. On Windows, the desktop establishes supervision at
startup and observes runtime availability through the canonical account-status
command. An installed manager keeps ownership; when none owns the session, the
desktop hosts the same supervision core and watches for crashes and hangs.
A launch acknowledgement is not a readiness or authentication claim. Closing
the desktop drains its own supervisor and leaves an external manager untouched.
Development runs
with explicit storage overrides use an explicitly started runtime for that root.

The console starts with the same storage identity as desktop sign-in. Interactive
CLI commands resume the selected profile's keychain-held receipt through verified
native IPC, and the TUI attempts the same receipt for its preselected profile.
No profile identifier, passphrase or receipt is added to the environment. A
missing runtime, expired receipt or incompatible runtime version remains a typed
refusal. Piped/noninteractive commands retain their explicit credential-channel
requirements; they do not borrow a human receipt merely because the console is
signed in.

From the console, `aeat config sign-in-status` observes availability and sign-in,
`python` opens the bundled interpreter, and
`python -I -m cadrumo.entrypoints.tui` opens the runtime-backed workbench. Standalone
CLI and interpreter invocations retain the caller's cwd so relative file arguments
keep their meaning; their storage root remains pinned independently of cwd.
The optional `python_d` is the instrumented packaged interpreter, not a source
checkout. Repository `dev` commands require a checkout; they preserve the inherited
storage pin, but their product version and authority generation must match the
running runtime. Development clients do not start or replace that runtime.

Sign-in and profiles go through the packaged command line
(`src-tauri/src/shell/sign_in/`). Each command below spawns one short-lived
`aeat --format json config …` from the package, with the storage environment
the host pinned; the image is checked against the package manifest once, when
the window starts. One runs at a time: `sign_in_status` and `profile_list` wait
for the one that is running, for as long as the slowest command may take, and
the others are refused with `queue_full`. A child has 30 seconds from its own
start, and the creation of a profile 300, because the product derives a
profile's key from its password slowly on purpose; a child that passes its
deadline is stopped and the command refused with `timed_out`, which says
nothing of whether a creation was made. Output above 64 KiB is refused with
`output_limit`. The host decodes the schema 2 envelope and requires the
command's own name in an answer; a refusal may carry no command name, as one
made before the product has read its command does. Of a refusal only the code
crosses to the window, with
the seconds of a throttle: never a message or other context. Children are
stopped when the window closes.

| Command | Arguments | Command line | Result and refusals |
| --- | --- | --- | --- |
| `sign_in_status` | `token` | `config sign-in-status` | `{supported, state, active_profile, runtimeAvailable, refusal}`. `state` is `present`, `absent` or `unknown`; `active_profile` is the selected profile's label or null. Reading it never resumes or extends a sign-in. |
| `sign_in_submit` | Raw UTF-8 password body, whose JSON encoding must fit the product's 8192-byte read (twice over for a creation); header `x-cadrumo-token`; optional header `x-cadrumo-profile` | `config login --secrets-stdin`, then `-- LABEL` when a profile is named | `{kind: "signed-in"}`, or `{kind: "refused", code, retryAfterSeconds}`. Unnamed, it signs in to the selected profile. One attempt: nothing is retried. |
| `sign_out` | `token` | `config logout` | `{remainingAccess: {automationEnabled, agentAccessRemains, automationRevoked: false}}`. `automationEnabled` is the person's saved automation setting, which a sign-out keeps; it is not access. `agentAccessRemains` is whether a key issued for an external agent can still admit, since keys do not follow the sign-in: `true` or `false`, and `null` when the product could not say, because its automation store was unreadable or it had no sign-in to end. The product writes the field in every result, so a result without it, or with a value that is neither a boolean nor null, fails with `read_failed` rather than reading as no access. A refusal rejects with `{code, retryAfterSeconds}`. |
| `profile_list` | `token` | `config profile list` | `{profiles: [{name, active}], complete}`, in the product's order. It needs no password, session or runtime. `complete` is false when the product reports that it could not read its profiles coherently: the list is then no evidence of which profiles exist. |
| `profile_delete_review` | `token`, `name` | `config profile delete -- LABEL` | `{name, profileId, digest}` from the canonical non-mutating preflight. Only the current OS account's configured storage is addressed; no path or alternate storage root is accepted. |
| `profile_delete` | `token`, `review`, `confirmation`, `acknowledged` | `config profile delete --yes --expected-profile-id ID --expected-digest DIGEST -- LABEL` | Requires the exact reviewed name and an explicit data-loss acknowledgement. Revalidates the identity and fingerprint before the runtime drains sessions and executes the custody journal. Resolves only after the deletion receipt; refusal or lost output is never reported as success or automatically retried. Selected and last profiles are supported. Retention protections remain enforced. |
| `profile_create` | Raw UTF-8 password body, whose JSON encoding must fit the product's 8192-byte read (twice over for a creation); headers `x-cadrumo-token` and `x-cadrumo-profile` | `config profile create --quiet --secrets-stdin -- LABEL` | `{kind: "created", name}`, or `{kind: "refused", code, retryAfterSeconds}`. The new profile is selected and left signed out. A label already in use is refused with the code `profile_already_exists`. One attempt: nothing is retried. |
| `provider_settings_status` | `token` | `config provider status` | `{development, providers: [{id, provider, display_name, transport, auth_kind, consumers, mode, credential_saved, available, source, readiness, reason, base_url, default_base_url, revision, cli_state, cli_state_cause, next_step, sign_out_available}], console_sign_in_command}`, every value a closed set except `console_sign_in_command`. `credential_saved` says whether a key is stored for the lane whatever its mode, so a lane turned off still reports its kept key. `cli_state_cause` says why a command-line lane's state is not established, one of `cli_not_found`, `home_in_git_project`, `home_unavailable`, `probe_start_failed`, `probe_timed_out`, `probe_output_unreadable`, `probe_cleanup_unconfirmed`, `status_read_failed`, `status_unreadable` or `status_context_unavailable`. `next_step` is what a person can do about that cause, one of `retry`, `install_cli`, `move_profile_outside_git`, `close_other_sign_in`, `console_sign_in` or `update_app`, and is never sent without a cause. Both are absent where the service names none, and a web API lane never carries either; a word outside these sets refuses the whole read. `console_sign_in_command` is the console command that signs a provider in by hand, with one `{provider}` slot for the lane's `provider` id: printable ASCII, at most 200 characters, no path separator; one that is not is refused. The window shows the words for a cause and a step, and the command only for `console_sign_in`. No field carries a key or anything derived from one. |
| `provider_sign_in_start`, `provider_sign_in_status`, `provider_sign_in_cancel`, `provider_sign_in_submit_code` | `token` and, by call, `provider`, `revision` and `method`, or `attemptId`; the code goes as a raw body with the header `x-cadrumo-attempt-id` | Agent service administration `connect`, `connect_status`, `connect_cancel`, `connect_submit_code` | The attempt snapshot `{attempt_id, provider, event, reason, cause, next_step, status_cause, url, user_code}`; `provider` is the lane id and `event` is `starting`, `started`, `browser_action`, `authorization_code_required`, `succeeded`, `cancelled` or `failed`. `reason`, `cause`, `next_step` and `status_cause` appear only on `failed` and `cancelled`; a snapshot that carries one on any other event, a word outside its closed set, or a field not named here is refused. `cause` is one of the helper's words (`profile_missing`, `unsupported_method`, `host_input_invalid`, `host_disconnected`, `login_already_running`, `timed_out`, `home_in_git_project`, `home_unavailable`, `cli_not_found`, `browser_relay_unavailable`, `browser_not_offered`, `cli_start_failed`, `cli_exited_early`, `cli_protocol_mismatch`, `cli_reported_error`, `login_not_completed`, `cleanup_unconfirmed`, `internal_error`) or the service's (`helper_start_failed`, `helper_output_invalid`, `helper_ended_without_result`, `helper_exit_nonzero`, `agent_stop_failed`, `status_not_confirmed`); `next_step` is as for `provider_settings_status`; `status_cause` is a `cli_state_cause` word and says why the status read after a sign-in did not confirm it. `url` and `user_code` are sent only while the person can use them. |
| `provider_settings_set` | Raw UTF-8 key body; headers `x-cadrumo-token`, `x-cadrumo-provider`, `x-cadrumo-revision`, and `x-cadrumo-base-url` or `x-cadrumo-clear-base-url: 1` | `config provider set PROVIDER --expected-revision REVISION [--base-url URL \| --clear-base-url] --secrets-stdin`; the key is written once to standard input as `{"secret"}`, which is then closed | The provider's new status entry, or a refusal `{code}`: `not_signed_in`, `profile_locked`, `invalid_key_format`, `base_url_rejected`, `revision_conflict`, `committed_readback_failed`, `person_act_required` or `unknown`. One attempt: nothing is retried. |
| `provider_settings_remove` | `token`, `provider`, `revision` | `config provider remove PROVIDER --expected-revision REVISION` | Turns the lane off: the provider's new status entry, `mode` and `readiness` `disabled` with `reason` `turned_off`, or a refusal as for `provider_settings_set`. A stored key and the lane's sign-in are kept, and the lane leaves the agent's provider catalog. |
| `provider_settings_turn_on` | `token`, `provider`, `revision` | Agent service administration `turn_on` | Turns an off lane back on: a stored key is used directly again, a lane that takes only its provider's sign-in uses that sign-in again, and a lane with nothing kept returns to unset. The provider's new status entry, or a refusal as for `provider_settings_set`; a lane that is not off is refused with `unknown`. |
| `provider_settings_reset` | `token`, `provider`, `revision` | `config provider reset PROVIDER --expected-revision REVISION` | The provider's new status entry, unset, or a refusal as for `provider_settings_set`. |
| `provider_sign_out` | `token`, `provider`, `revision` | Agent service administration `sign_out` | Signs a command-line lane's provider out through the logout the bundled agent declares for that lane; offered only where the entry's required `sign_out_available` is true. The lane's refreshed status entry, or a refusal `{code, cause, log_ref}`: `not_signed_in` (`profile_signed_out`), `revision_conflict` (`settings_refused`), `busy` (`sign_in_in_progress` or `agent_tree_running`), `unsupported_flow` (`lane_not_signable`) when the agent declares no logout for the lane, or `service_failed` (`settings_change_failed`) when the agent's logout fails. The profile's record is left as it is. One attempt: nothing is retried. |
| `agent_access_list` | `token` | `config profile automation list` | `{credentials: [{id, state, issued_at, expires_at, last_used_at, categories, all_operations}]}`, one per grant, ended ones included. `id` is the grant's UUID, `state` is `pending`, `active`, `suspended` or `revoked`, `issued_at` is when the grant became valid, `last_used_at` is the latest use of any of its keys or null, and `categories` are `profile_values`, `operation_metadata` or `tax_values`. A value outside those sets is a protocol failure. No field carries a key or anything derived from one. Refusals reject with `{code}`: `not_signed_in`, `profile_locked`, `person_act_required` or `unknown`. |
| `agent_access_issue` | `token`, `taxValues` | None yet | Refused with `{code: "issue_unavailable"}` and nothing is run. Issuing becomes one act of the person's, with no password and no second approval process, when the product offers it; the answer will then be `{credential_reference}`, the reference of the key put in this computer's secure store, never the key. |
| `agent_access_revoke` | `token`, `grantId` | `config profile automation deny grant GRANT_ID` | `{cleanup_pending}`: access is denied, and the stored key is still to be removed from this computer when it is true. `grantId` must be a UUID. Refusals reject with `{code}` as for `agent_access_list`, and `outcome_unknown` when the host did not hear how the revoke ended, which the window answers by listing again. One attempt: nothing is retried. The product answers the same for a grant it does not hold, so `not_found` is not yet sent. |

`x-cadrumo-profile` carries a profile's label as UTF-8, percent-encoded, since
a header carries no other text. The product prints no profile identity, so the
label, which is unique on a computer, is how a profile is named. The host
passes the label after `--` so that none of it is read as an option. On
Windows the product's command line still rewrites an argument there: it
expands environment variables, file-name patterns and a leading home
directory, so that `%USERNAME% y Cia` or `Taller [2025]` would name another
profile. The host therefore refuses with `invalid_arguments` a label that is
empty, longer than 160 characters, surrounded by white space, holding a
control character or one of `*`, `?`, `[`, `%` and `$`, or beginning with a
hyphen or a tilde. The window names a profile only when it is not the selected
one, so a selected profile under such a label is still signed in to, unnamed.
The password is written once to the child's standard
input as one JSON object, `passphrase` alone or with the same text as
`passphrase_confirmation` for a creation, from a buffer that is wiped when
dropped, and the input is then closed. The copies the webview and its transport
hold cannot be wiped.

These commands are implemented on Windows. Elsewhere `sign_in_status` reports
`supported: false` and the others are refused with `unsupported_platform`.

### Desktop build and test procedure

The desktop is part of the repository build: `native/desktop` is configured only
as its subdirectory, and configuring it on its own is refused. Its targets build
and test in the repository build directory, `build/<preset>` such as
`build/windows-x64`, the same build every frontend development, check, build and
test path reads. `tests/run-packaged.ps1` and `tests/run-backend.ps1` default to
the host preset's directory, never configure it, and refuse a directory that is
not a configured repository build.
The host runs from its Cargo output and finds the package through
`CADRUMO_DESKTOP_PACKAGE_ROOT`. The source build configures the desktop only when
the platform declares a desktop image; a `bundle` then stages `cadrumo.exe` at the
package root as an [application image](#application-images). Without it,
configuring the source build needs neither Node.js nor npm.

In the full source build, an unset `CADRUMO_DESKTOP_PACKAGE_ROOT` resolves to
the configured stage directory's `<Config>/app`. The `desktop-headless-test`
target depends on `bundle`, so it assembles the package before checking the
executable against its bundled interpreter. No manual package path is needed.
`desktop-host-build` compiles the executable independently of the documentation;
`bundle` retains the documentation dependency before package assembly.

Configure with `-DCADRUMO_DOCS_SHARED_CACHE=OFF` to compile documentation in the
selected build directory without waiting for another configuration's shared
cache. Strict compilation, input validation and package validation remain enabled;
live sequence checks run separately through `user_docs_verify`. Shared-cache reuse
defaults to `ON`.

| Target | Operation |
| --- | --- |
| `desktop-frontend-install` | Validate checkout-owned dependencies against the lockfile without installing, deleting or locking the source tree |
| `desktop-window-fixtures` | Seed the generated window projections the frontend imports into this build's `fixtures/window` and record them in its `.window-projections.json`, through `python -m dev.fixture_projections seed --window`; reruns only when a file named in its depfile changes or `desktop-window-inputs` rewrites its listing, and refuses without a published authority or the frontend packages |
| `desktop-window-inputs` | Run on every build and rewrite `desktop/vite-cache/window-inputs.listing` with the window projections' input files only when that set changes, so a file added beside the inputs reruns the seed without a directory dependency |
| `desktop-frontend-check` | Seed the window projections, then type check against them, lint and `prettier --check` the frontend, scripts and tests |
| `desktop-frontend-build`, `desktop-frontend-test` | Regenerate chrome strings and palette and seed the window projections, then build the frontend or run its browser tests |
| `desktop-frontend-generated` | Write the chrome strings and the palette into the binary directory (`desktop/frontend-generated`), never into the source tree: with `npm ci`, all that developing the frontend in a browser needs (`native/desktop/frontend/README.md`) |
| `desktop-frontend-dev` | Regenerate chrome strings and palette, then serve the development display from this build until stopped (`just dev`) |
| `user_docs` | Build and stage the user documentation, as above |
| `desktop-host-build` | Build the frontend and the documentation, then `cadrumo.exe` with `--locked`; refuse a binary other than `CADRUMO_DESKTOP_HOST_EXECUTABLE` and record it in `generated/desktop-<Config>.json` |
| `desktop-host-test` | `cargo test` with the live package tests against `CADRUMO_DESKTOP_PACKAGE_ROOT`, one test thread, storage under `desktop/testing/storage`; with no package root selected it first assembles the configuration's stage (`app-payload`) |
| `desktop-host-clippy` | Clippy on all targets with warnings denied |
| `desktop-headless-test` | Byte-for-byte CLI passthrough parity with the package interpreter, under a hostile Python environment |
| `desktop-paths-test`, `desktop-configuration-test` | Build-path and generated Tauri configuration checks |
| `desktop-run` | Start the built `cadrumo.exe` against `CADRUMO_DESKTOP_PACKAGE_ROOT` |

The host sources are copied into `desktop/host/` in the source tree's own layout
(`desktop/src-tauri`, `application`, `platform`), so manifest path dependencies
resolve inside the declared directory.

`node --test native/desktop/tests/shell-token.test.mjs` checks the top-frame gate
of the token script.

The window cannot be checked without an interactive desktop. A process in
Windows Session 0, where services and service-hosted runners and agents run, has
no visible window station, so the host selects the CLI passthrough and `--gui` exits
with 69. A person therefore runs the window smoke from an interactive logon
session. Set `CADRUMO_STORAGE_ROOT` to a disposable absolute directory first
unless the run should use the default root, build `desktop-run`, and check:

- The window opens on the documentation index in the output language, and a
  documentation search returns results.
- The Console tab shows a PowerShell prompt in the console workspace and the Python
  tab shows `>>>`. The TUI pane shows the TUI, or its refusal line and exit when
  no runtime admits it.
- The Logs tab lists host events and Python records and no terminal text.
- F5, Ctrl+R, Ctrl+P and F12 change nothing, and right-click opens no browser
  menu in either the shell or the documentation.
- An `https:` link in the documentation opens in the system browser.
- Closing the window ends `cadrumo.exe` and every terminal child, and the next
  launch restores the window's size, position and maximized state.
- A second launch brings the open window forward and exits with 0.

## Desktop single instance

The desktop GUI holds one lock per user, channel and storage root, across installed
versions and install paths. The names and the protocol below are a cross-version
contract: a version that changed them would take a separate lock, and two versions
could open windows on one root at once. The headless CLI passthrough (`cadrumo` with
arguments, or `--headless`) never opens these objects.

`<family>` is the application identifier of the generated Tauri configuration: the
identity projection's `application_id` with its channel suffix, such as
`md.neve.cadrumo` or `md.neve.cadrumo.preview`. `<key>` is `<family>.root.<identity>`,
where `<identity>` is the 64-digit lowercase hex storage identity of the root the
launch's environment selects: the digest of the root's physical identity that also
names the runtime serving that root. The launch resolves the root and creates it
owner-only when absent before it claims. Two paths to one directory give one key;
two roots give two keys, so a launch on another root never hands off to an open
window and opens its own. `src/cadrumo/core/connection_transport.py` declares the
`.root.` grammar and the shared vectors; `native/application/src/instance_scope.rs`
consumes them. Neither the version nor the install path enters a name. `native/platform/src/desktop.rs` implements the Windows side and
`native/desktop/src-tauri/src/shell/single_instance/` the Linux side and the
desktop's use of both.

On Windows, `<base>` is `Global\<key>.desktop.<SID>`, where `<SID>` is the string
form of the process token user's SID. Named mutexes and events in `Global\` need no
`SeCreateGlobalPrivilege`.

| Object | Name | Created by |
| --- | --- | --- |
| Lock | `<base>.lock`, a mutex | Every claimant, creating or opening it |
| Activation | `<base>.session.<N>.activate`, an auto-reset event | The holder only; `<N>` is its session ID |
| Acknowledgement | `<base>.session.<N>.acknowledge`, an auto-reset event | The holder only |

- Every object is created with the security descriptor `O:<SID>D:P(A;;GA;;;<SID>)`.
  A claimant refuses an object it cannot open with full access, or whose owner is
  not its token user.
- The holder is the thread whose zero-timeout wait on the lock returned
  `WAIT_OBJECT_0` or `WAIT_ABANDONED`. It then creates its session's two events,
  resets both, and keeps the lock until its window has closed.
- A claimant in session `N` that finds the lock held opens, without creating, its
  own session's two events. When they exist it first consumes an acknowledgement
  already set, with a zero-timeout wait, then sets the activation event and waits
  up to 500 ms for the acknowledgement; an acknowledgement means the window was
  activated, and the claimant exits with 0. Without one it checks the lock again
  and sends a new request.
- When the lock is held and the claimant's session has no activation event for
  500 ms, the holder is in another session. The claimant sets nothing, writes
  `{"outcome":"open_in_other_session"}` as one line on standard error and exits
  with 0.
- The holder acknowledges only a request it accepted. Once its window is closing it
  stops acknowledging, so claimants keep checking until the lock is released. A
  claimant gives up after 10 s with a `timed_out` launch error.
- Events have no content: a request carries nothing from the claimant, and an
  acknowledgement does not name the request it answers. Consuming a set
  acknowledgement before each request keeps a late one, given after its claimant
  stopped waiting, from answering a later claim. An acknowledgement the holder sets
  for a request it took before that point can still answer the later claim; the
  holder was then still accepting requests.

The names are predictable: the family is public, a root's storage identity follows
from directory metadata other accounts can often read, and any local account can look
up another account's SID. Another local account can therefore create any of these
objects first, from any session and without a privilege. A claimant refuses such an
object, since it cannot open it with full access or does not own it, so the GUI
launch exits with 77 and `instance_lock_foreign` while the other account keeps a
handle to the object open. Nothing reaches that account: no request, no
acknowledgement and no handle to the user's own objects. The headless CLI
passthrough is unaffected. Administrators and `SYSTEM` can deny the GUI in other
ways too, so this risk concerns other standard accounts.

A private namespace whose boundary holds the user's SID would prevent this, since
`CreatePrivateNamespace` requires the caller to be within the boundary. It is not
used. Microsoft documents neither whether such a namespace is visible from the
user's other sessions nor a lifetime this lock can rely on. The documentation says
the namespace can no longer be opened once its creator's handle closes. On Windows
11 build 26200 it stays open while any process holds a namespace handle, and once
none does, `CreatePrivateNamespace` makes a separate namespace in which a second
claimant would take a second lock.

On Linux the objects live in `$XDG_RUNTIME_DIR`, which must deny group and other
access, so no other account can create or reach them.

| Object | Name |
| --- | --- |
| Lock | `desktop-<digest>.lock`, held with an exclusive `flock` |
| Activation | `desktop-<digest>-<session>.sock`, a Unix stream socket the holder binds |

- `<digest>` is the first 12 hexadecimal digits of the SHA-256 of
  `cadrumo-desktop-instance-v1`, a NUL byte and the key. The key, a channel family
  scoped to one storage root, is too long to appear in a name within the `sun_path`
  bound, and stable and preview keys differ, so their digests differ. The same
  names apply on every Unix.
- `<session>` is `XDG_SESSION_ID`, or `unnamed` when it is unset. It is letters,
  digits, `-` and `_`.
- A claim refuses with an invalid-input error, before it opens the lock file, a
  socket path that reaches the `sun_path` size (108 bytes on Linux, 104 on macOS).
- On taking the lock, the holder removes every `desktop-<digest>-*.sock` socket,
  then binds its own.
- A claimant connects to its own session's socket and writes nothing. The holder
  reads nothing and writes the byte `0x01` for a request it accepted, on the
  connection that carried it, so a late acknowledgement reaches no later claim.
  Timing, the other-session report and the exit status match Windows; a socket that
  is missing or refuses the connection counts as absent.

On macOS the lock and the activation sockets live in the private transient transport
directory the runtime's sockets use, rechecked against replacement. The names are
those above, and `<session>` is the kernel audit session of the graphical login.
Claiming, activation and the
other-session report match Linux. The window that holds the lock establishes
supervision of the runtime.

## Manager startup and supervision

### Cross-version session records

Every installed version of a channel shares the per-user storage root and these
coordination names. They are not versioned with an immutable package:

- The session mutex is `Local\\<manager-id>.<user-SID>.session.<session>.lock`, where
  `<manager-id>` is the manager component identifier `<application-id>.manager`
  scoped to the managed storage root as `<manager-component-id>.root.<identity>`, in
  the same grammar as the desktop's `<key>`. The macOS session lock and manager socket
  name and the Windows manager pipe use the same `<manager-id>`, so a standalone
  manager and a desktop hosting the manager core on one root share one owner, and
  supervisors of different roots in one session never contend.
  It grants access only to that user, verifies the object's owner, and uses the
  Windows kernel's abandoned-mutex behavior. A claimed mutex remains on its
  claiming thread; an existing foreign or wrong-type object is refused.
- The per-user start claim is `.runtime/manager-start.lock`, a noninheritable,
  kernel-released custody lock. File existence does not prove ownership; only
  the held native lock permits a start. Do not delete a live lock to reclaim it.
- `.runtime/manager-quit.json` is one UTF-8 JSON object, at most 4096 bytes, with
  exactly `schema_version`, `session`, `set_at_ms`, and `user`. Schema is integer
  `1`; time is an integer from 1 through 9007199254740991. User and session are
  nonempty ASCII alphanumeric/`-`/`_` identifiers bounded to 192 and 64 bytes.
  Duplicate/unknown fields, booleans masquerading as integers, malformed JSON,
  links and oversized files are refused. Writers use compact, sorted-key JSON
  and owner-only atomic replacement; readers accept equivalent JSON whitespace
  and member order. An unreadable marker blocks automatic startup. A manual
  start clears local Quit; sign-in clears only a valid marker for the same user.
  Automatic restart cannot clear it, and custody refuses another account's root.

Python canonical JSON and Rust parse the shared vectors in
`manager/tests/session_record_vectors.json`; real-process custody tests verify
the lock and record interchange. Keep this grammar stable across side-by-side
releases, or introduce an explicit migration before either reader changes.
The command line's storage taxonomy enrolls the runtime boot record,
`.runtime/boot.json`, and none of the manager's records; a package-side test holds
this. The manager names its start claim and Quit marker itself, beneath
`.runtime/`. `native/application-environment.toml` declares the failed-version
record, `manager-preferences.json` and `logs/cadrumo-manager.log` as package
component locations, and a package-side test checks their places. Logs rotate
through the generated native log policy.

The failed-version record uses the package-declared `MANAGER_FAILED_VERSIONS`
path, `.runtime/manager-failed-versions.json`. It is one owner-only UTF-8 JSON
object of at most 4096 bytes with exactly `schema` (integer `1`) and `versions`
(at most 32 objects). Each entry has exactly `version` and `previous`, canonical
numeric release triples; `previous` must be lower than `version`. Entries are
strictly ordered by numeric version, with no duplicates. Unknown or duplicate
members, malformed values, links, foreign custody and oversized records refuse
selection. Atomic writes retain the newest bounded failure history. An explicit
Retry replaces the record with an empty list, including malformed owner-custody
content; it never replaces a link or foreign-owned record. A failed successor
records its verified previous version only after cleanup has confirmed the
designated processes ended. Uncertain installation or removal observations do
not change this record and grant no process or package deletion authority.

### Startup lifetime

Windows machine registration owns an automatic SCM lifecycle broker. It runs at
machine boot and launches user manager workers only with genuine logged-in user
tokens; SYSTEM never hosts a taxpayer runtime or profile credentials. User
registration instead starts the manager at that user's login. Installation is
optional: the desktop hosts the same manager core when no verified external
owner responds, and keeps checking ownership and runtime readiness while open.
An adopted runtime without a heartbeat channel must settle and restart before
the desktop reports full supervision. Terminal or prolonged supervision loss
fails the desktop process. Headless package health uses isolated storage and
never activates an installed manager for the user's default storage.

The Windows manager places no launch-context condition on its own start: it does
not refuse a process for its token elevation type, for running in Session 0 or for
lacking an interactive desktop. It escapes a parent job once when permitted, and
retains its session lock while its hidden top-level window runs. The tray is
configured only when a desktop is available. Recovery follows the manager process
lifetime until an explicit stop or session end; it does not consult the session's
connection state. Startup verifies the selected package and queries its installed
interpreter for the canonical physical storage identity and application version.
The query uses the environment the runtime image's launch profile defines, as
runtime launch does, and acquires no runtime endpoint. Ownership supplies either a start permit, direct same-session
adoption, or an observer/wait role; observers never signal another session's runtime.

Supervisor heartbeat messages carry required `in_flight_operations`, an exact
nonnegative operation count or JSON `null` when observation is unavailable. A
hosted profile is not an in-flight operation, and unknown counts never prove idle.
Python and Rust readers share conformance vectors in
`manager/tests/protocol_vectors.json`. Session-end fences admissions before
settling workers; cancellation waits for that supervisor to finish before restart.

Installed Windows manager packages use the version-independent layout projected
from `native/package-layout.json`: `versions/<major.minor.patch>/` contains the
unchanged package, including its root-level manager and desktop images. The prefix
contains a copy of the manager image as the stable entry and a closed
`data/installation.json` marker (schema, application ID, channel, platform and ABI).
Windows installer entry hints use `Software/<application-id>/EntryPoint`.
Discovery reads the 64-bit Windows registry view
in both HKCU and HKLM; archives derive their prefix from this declared layout.
The platform adapter retains the hive origin. The shared catalogue prefers a
verified this-user installation even when an all-users installation has a newer
version. An incomplete or incompatible user installation permits fallback. A
local archive prefix gains no user-scope preference without a matching registration.

`native/application` owns the shared read-only catalogue. It bounds the directory
inventory, refuses redirected paths, checks identity, target and ABI, verifies the
complete package inventory and manager executable, and selects the newest numeric
version. Incomplete or incompatible versions do not win. The stable entry must
match a manager in a complete compatible version. These consistency checks do not
authenticate a publisher or sandbox a concurrent same-user file writer.
The desktop dispatches the verified stable entry. After job escape, that entry (or
an older version's manager) redirects to the selected version before taking the
session lock or runtime ownership. The successor repeats job escape and catalogue
verification and manages the root the entry selected: the strict host environment
carries an operator-selected root variable to it and leaves an installed default for it
to resolve. A cutover successor receives the same environment. Dispatch still acknowledges launch only.

The exact metadata argument `--supports-retry` returns exit code zero without
output, before job escape, package discovery or runtime launch. Combined
arguments are refused. Before explicit Retry redirects to a different verified
manager image, the dispatcher probes this argument with a strict cleared
environment, null streams, the selected package working directory and a retained
package lease. The probe has a two-second exit bound; timeout or inspection failure
terminates only the metadata child with a separate two-second cleanup bound.
Nonzero exit refuses Retry redispatch, including historical managers whose closed
grammar returns usage code two. Historical owners retain their existing tray Retry
action. Neither probe success nor dispatch acknowledgement establishes recovery
completion or runtime readiness; authenticated client handshake remains required.

The Windows manager exposes bounded authenticated reveal/retry IPC and localized
tray actions. Upgrade discovery retains a lease on a complete newer package and
requests an idle stop under the old manager's start claim. Busy or adopted runtimes
are not forced to stop for an automatic upgrade. A designated direct child proves
its native owner, session and exact image on a private nonce-qualified endpoint.
The closed `successor_ready` request carries an optional `report` with ordered
`claim`, `launched`, `ready`, and `acknowledged` phases and a 32-character lowercase
hexadecimal nonce. Claim has PID zero; later phases bind the same held runtime
PID, creation stamp, native admission, package and verified boot record. The final
authenticated acknowledgement proves the child consumed Ready; reconnecting or
successfully writing a pipe response alone never commits cutover. Ordinary IPC
does not grant a designation or claim runtime readiness.

The old manager retains its start claim through readiness or confirmed designated
child/runtime cleanup and rollback. Quit, uninstall and session-end cancel pending
cutover; uncertain cleanup retains the claim. Cancelled shutdown resumes ordinary
ownership only after cleanup and session endpoint reacquisition. A failed candidate
is suppressed until a newer release or explicit Retry; startup may restore its
recorded complete previous version. Uninstall detection requires a completed native
registration-removal record for the admitted prefix and scope, missing registration
hint and missing stable entry. Update gaps and unknown evidence remain observational.

Before private `StopIfIdle` admission, the runtime queues a coalesced
`lifecycle_notice` / `upgrade_pending` E-frame for opted-in connections whose
native login witness remains active, including pre-login connections.
One notice is retained per connection; taking it from the queue does not prove
delivery. The sole connection writer records delivery only after its frame write
succeeds. Waiting shares the existing bounded stop deadline; an unflushed attended
notice defers that stop attempt. This presentation event neither retires a session
nor grants runtime or manager authority. TUI renders the canonical localized notice;
CLI renders it only on attended human stderr, preserving machine output.
Native eligibility reads run in one retained read-only worker, outside the
supervisor command reader. A stalled read refuses retries without accumulating
workers; expired results cannot enqueue notices or authorize stop. A later
attempt requires a fresh observation, within its own existing stop deadline.

Runtime clients and servers use protocol 4 as one package cohort. Protocol 3 peers
are refused; there is no silent capability downgrade. Within protocol 4, callers
may omit the optional ClientHello `lifecycle_notices: "v1"` capability, including
unattended MCP composition, and receive only the event grammar they requested.
Unknown event kinds and mismatched connection/boot identity remain protocol failures.

Human login and installed-service admission can return `ProfileLoginPending` or
`ServiceAdmissionPending`. Their producer completion cues allow the same admitted
connection to claim or cancel the exact attempt without replaying proof or admission.
Pending verification releases shared request slots. Cancellation, connection loss,
profile replacement and process exit wake the owner and prevent stale publication;
a committed result remains committed. Worker readiness is published only after all
authenticated dispatchers, including private proof cancellation, are installed.

Startup progress follows readiness and completion signals. `TimeoutPolicy` supplies
the centralized last-resort timeout, and `TimeoutDeadline` retains one absolute
owner deadline across dependent preparation, credential reads, proof, admission and
cleanup. Timeout does not authorize replay or prove termination when containment
remains unconfirmed. Private proof cancellation can wake queued capacity, OS lock
and child-response waits independently of the occupied proof channel.

Obsolete native-product cleanup and interactive two-release installer acceptance
remain separate completion evidence. Headless notice checks do not prove attended
OS delivery during a real installed upgrade.
GUI-subsystem startup failure is shown only when a desktop is available; without
one it reaches the exit code and diagnostics alone. Tests of the hidden window's own queue do
not constitute real session-1 logoff or desktop package acceptance.

## Native distribution definitions

The source build exposes `native-installer`. For example,
`cmake --build --preset release --target native-installer` builds the exact
configured payload, then configures the matching distribution preset and builds
its `native-package` target. Windows also builds and supplies the installer-only
DLL and maintenance runner. Set `CADRUMO_WIX_EXECUTABLE` on the source configure
when WiX is not on PATH. The channel, builder interpreter, configuration-specific
payload and staged desktop image are passed explicitly. This target creates
artifacts without a publisher signature (a macOS bundle carries its ad-hoc seal);
it does not install them or bypass lifecycle acceptance gates.
The distribution preset owns its own outputs and cleanup targets. A process-held
lock serializes its configure-and-package operation across source build trees.
Standalone distribution configure/build/clean commands must not overlap that
operation. `windows-installers-x64` and `windows-installers-release` provide an
isolated Windows source build; their native distribution output remains shared
and serialized by this lock.

`native/cmake/distribution` packages an already assembled payload. Its shared
identity projection covers Windows x64, Linux x64/ARM64 and macOS ARM64. The
application ID is `md.neve.cadrumo`; the preview channel adds `.preview`.
Legacy combined and earlier scope/role MSI families retain their published
UUIDs. The current scope-aware release MSI has one application/channel and target
family, with one product code per release. Its `VersionFiles` and
`SharedRegistration` features retain separate ownership: version components belong
to one immutable release; shared registration components retain their resource
identities across releases. Native observation qualifies product ownership by the
selected feature and actual user/machine installation scope. WiX generates package
codes for individual MSI builds. Publisher, license, version and names come from
the existing Python product and project metadata owners.

Configure with CMake 4.4.3 or newer, `-S native/cmake/distribution`, the target's preset and
`-DCADRUMO_PAYLOAD=<absolute-payload>`. The presets are `distribution-windows-x64`,
`distribution-linux-x86-64`, `distribution-linux-aarch64` and
`distribution-macos-arm64`; each sets `CADRUMO_TARGET` and the binary directory
`build/<preset name>`. Build `installation_prepare` to validate and stage the
selected payload. Changes to its contents refresh the stage during the build;
unchanged content preserves the existing output. `clean-installation_prepare`
removes generated staging outputs while retaining historical uninstall receipts
under `installation/receipts`.
Set `CADRUMO_DEV_PYTHON` explicitly when the checkout's development interpreter is
not available. `CADRUMO_CHANNEL` selects `stable` or `preview`. An optional
`CADRUMO_DESKTOP_EXECUTABLE` must name an actual file in the hashed payload
inventory, and that file must be the application image the payload manifest's
platform mapping marks `desktop`, such as `cadrumo.exe` on Windows. Only that image
receives desktop registration. macOS requires a root-level desktop executable, the
bundle launcher and its icon. Its WebView containment validation must be completed
before a macOS application release.

CPack's `package` target selects MSI on Windows, DEB and RPM on Linux, and DMG
on macOS. Native format targets validate and refresh the selected payload before
packaging. Run these build presets from `native/cmake/distribution` after configuring
the corresponding distribution preset on the native packaging host:

| Platform | Build command | Output |
| --- | --- | --- |
| Windows x64 | `cmake --build --preset distribution-windows-msi` | Manager payload: `build/distribution-windows-x64/packages/msi/application.msi`; native acceptance remains required |
| Linux x64 | `cmake --build --preset distribution-linux-x86-64-deb` | `.deb` |
| Linux x64 | `cmake --build --preset distribution-linux-x86-64-rpm` | `.rpm` |
| Linux ARM64 | `cmake --build --preset distribution-linux-aarch64-deb` | `.deb` |
| Linux ARM64 | `cmake --build --preset distribution-linux-aarch64-rpm` | `.rpm` |
| macOS ARM64 | `cmake --build --preset distribution-macos-dmg` | `.dmg` |

DEB serves Debian/Ubuntu package tooling; RPM serves distributions using RPM
package tooling. Each Linux format can be built independently. Artifacts go to
the binary directory's CMake-owned `packages` path. The same format targets can
be selected with `cmake --build <build> --config Release --target <format>`, where
`<format>` is `msi`, `deb`, `rpm` or `dmg` on its corresponding host.
Build the CMake `zip` target for the install-defined portable archive. Archives
are explicit auxiliary outputs. For direct CPack invocation, first build
`installation_prepare`, then run
`cpack --config <build>/CPackConfig.cmake -C Release -G <generator>`.
WiX .NET tooling and its matching UI extension are prerequisites
for MSI; current WiX 7 also requires operator acceptance of its OSMF EULA. CPack's
`CPACK_WIX_VERSION=4` selects the WiX XML/tool interface, not a claim that WiX 4
is the latest release. Set `CPACK_WIX_PRODUCT_ICON` to the generated product ICO
when producing the Windows installer. DEB requires dpkg tooling; RPM requires
rpmbuild. Native launch/upgrade tests remain release gates. Publisher signing and
notarization are not: Windows artifacts carry no Authenticode signature, and macOS
artifacts carry the ad-hoc seal and are never notarized.

Linux desktop packages use distribution-managed GTK 3 and WebKitGTK 4.1.
`dev/packaging/native/linux_desktop_runtime.py` owns the provider minimums and
the desktop-only external library declaration. Assembly includes its requirements
in `data/linux-desktop-runtime.json`, covered by the payload inventory; CMake
projects them into DEB/RPM metadata, and native artifact inspection checks them.
Archives carry the same prerequisites. A this-user prefix install does not
install system libraries or grant permission to do so.

The glibc 2.28 limit applies to CADRUMO's distributed ELF files. Desktop hosts must
also satisfy the declared runtime packages, which may require a newer glibc.
The interpreter, manager and Python extensions retain their existing private
dependency closure. Private build SDK paths are removed during relocation.
Dependency declarations and successful compilation do not establish minimum-host
graphical compatibility; the installation and lifecycle gates remain in force.

Windows payloads declaring the manager stage under `versions/<version>` with the
stable entry at the installation prefix. The desktop shortcut targets that
version's root-level desktop image; installer-added notices stay outside its
immutable inventory. Payloads without a manager retain the existing `app` layout.
Manager payloads are refused by the legacy combined CPack MSI route, including
direct CPack invocation. That product's removing major upgrade cannot preserve
older runtime versions. The explicit `zip` target remains available.

Build `msi-author` to validate the stage and emit one source,
`build/distribution-windows-x64/installation/metadata/wix/application.wxs`.
`clean-msi-author` owns the generated authoring directory. The scope-aware package
contains two independently owned features. `VersionFiles` owns the immutable
release subtree. `SharedRegistration` owns the stable manager, marker, notices,
shortcuts and scoped startup registration, including the manager and desktop
anchors. Each component belongs to exactly one feature. The native maintenance
owner authenticates feature changes; a product code alone is not proof that both
features are installed.

The same MSI selects user or machine scope. User registration uses HKCU and
LocalAppData with user-login startup; machine registration uses HKLM and Program
Files with an automatic LocalSystem SCM lifecycle broker. Mutually exclusive
scope conditions select the stable manager component. Machine registration starts
the broker after installing its verified payload. Its user workers supervise
runtimes without using SYSTEM taxpayer credentials. `UpgradeStrategy="none"`
prevents automatic removal of another release. Native maintenance controls shared
registration and version lifetimes, preserving retained versions and anchors.
Explicit upgrade-strategy authoring requires WiX 5 or newer.

For manager payloads, `msi` invokes WiX once for a changed MSI payload, with warnings
treated as errors. Unchanged source, compiler, native adapter, runner and payload
identities reuse the verified artifact without another compiler invocation. The
build decompiles the database and queries Windows Installer tables to check
product identity, complete feature ownership, scope-specific authentication and
admission ordering, and the absence of automatic version-removal upgrades. These
queries do not create an installation session.

Set `CADRUMO_WIX_EXECUTABLE` to the installed WiX 5+ executable when it is not on
configure's PATH. Tool provisioning and term acceptance remain with the operator.
The sole compiled output is
`build/distribution-windows-x64/packages/msi/application.msi`.
`packages/msi/compiled.json` publishes its hash and compiler/source identity only
after verification succeeds. A failed compilation invalidates that receipt;
retained older artifacts do not prove the failed build succeeded. Receipt-owned
obsolete artifacts from the earlier four-product topology retire only after the
new artifact verifies. `clean-msi` owns the artifact directory and preserves the
staged payload.

```text
cmake --build build/distribution-windows-x64 --config Release --target msi-verify
```

`msi-verify` depends on preparation and compilation, then checks the one artifact
against the current payload and receipt. This is build integrity verification;
it does not establish native installation acceptance. Direct CPack and its
`package` target still refuse manager payloads; use `msi` or `msi-verify`.

For Windows desktop delivery, `msi-bootstrap-kit` publishes sibling
`stage/<Config>/services/kit.json` with schema `2`, the authenticated maintenance
runner and one `application.msi`. The kit's `artifacts` map has one `application`
entry, binding that file's path, hash and product code. It does not contain
separate scope or ownership-role MSI files. The root `bundle` stages this
matching services kit beside the application. The ZIP is the portable
application alone: it holds the application at its root and never carries the
kit or an MSI, and an application started from it reports the optional services
installation as unavailable.

The distribution graph also exposes `install-msi`, `remove-msi-version` and
`unregister-msi`. They invoke the native maintenance runner after `msi-verify`
and require explicit `CADRUMO_MSI_SCOPE` and `CADRUMO_MSI_PREFIX` configuration.
Version removal additionally requires `CADRUMO_MSI_REMOVE_VERSION`, the exact
unanchored installed release. Unregistration removes shared registration;
version removal targets one immutable version. Native authentication, scope
admission, transaction rollback, same-version byte checks, retained anchors and
in-use leases still govern these operations.

The compilation descriptor retains `installable: false`: a successful build is
not installation acceptance. Authoring without the native adapter and runner
keeps a literal-false launch condition. With both configured, execution still
requires the authenticated native maintenance owner and its scoped callbacks.
The explicit Windows compiler test lane uses a configured WiX tool on `PATH`:
`uv run --no-sync pytest -q -n 0 -m windows_only dev/packaging/native/tests/test_windows_msi.py`.
It compiles one scope-aware source for each desktop or runtime-only fixture with
warnings treated as errors, verifies the decompiled ownership and actual tables,
and proves an unchanged rebuild invokes no compiler. The adapter test additionally
checks native refusal paths without installing a product. Disposable-host
installation, upgrade, rollback and removal acceptance have not run for this
topology and remain required.

Native installation markers can opt into the canonical `publication` directory,
`data/installation-state`, outside immutable version inventories. The application
library owns its bounded, identity-bound state with pending, ready and removing
phases. Readers never create missing state. Publication checks the actual complete
package and reserved manifest digest; a different product or different bytes
under the same version is refused. Versioned portable prefixes explicitly declare
`launch_policy: "portable"`; native MSI markers declare `launch_policy: "native"`
and the canonical publication path. A missing policy is not portable intent at
the process launch boundary. Portable policy refuses an existing native
publication directory or any publication field naming native state.

Installer operations reserve an exclusive kernel version lease. Catalogue readers
acquire shared leases before full package inspection. Exact-package process
admission uses the same publication owner and the package's manifest digest;
it never substitutes the newest version for the executing image's own package.
Each C interpreter/console host acquires its own shared lease before loading
CPython, so runtime, CLI, MCP and worker processes remain protected independently
of manager lifetime. Desktop acquires the same lease before package projection.
Production hosts retain their guard through OS process cleanup, including native
library unload handlers. The C bridge grants only removal exclusion; existing
package-integrity checks and runtime/peer admission retain their authority.
Structural installed paths refuse missing marker/publication and invalid version
spelling; ordinary standalone assembly packages remain unmanaged. An active lease or
either retained manager/desktop anchor prevents the removal transition. Removing
state fences later catalogue launches and persists after the removal guard closes.
State replacement is serialized and atomic; this does not claim power-loss recovery.

These primitives do not replace native installer admission, transaction rollback,
directory permissions, all-session process checks or native package-manager removal.
The MSI adapter owns those operations and keeps reservation/removal leases alive
through them. The one-MSI topology still requires disposable-host verification of
integrated process lifetime and installer transactions before release acceptance.
The catalogue alone does not implement manager cutover or obsolete-version removal.
Linux installs under `/opt/cadrumo` with desktop/icon registrations
under `/usr/share`. Preview uses separate names. Runtime storage remains owned by
Settings; current packaging adds no services or automatic launch.

macOS packages one `<name>.app` bundle, `<name>` being the channel's product name,
for the Applications folder in a CPack DragNDrop image. The platform mapping's
`application_bundle` declares its placements, which the layout loader validates:
the unchanged payload lies at `Contents/Resources/app`, because a bundle's
executable directory may hold only signed code, and `Contents/MacOS/<desktop>` is
the bundle's main executable. That executable, `bundle-launcher` from the source
build's `cadrumo_bundle_launcher` target, holds the declared package location
relative to itself and replaces itself with the payload's desktop image, keeping
the process, arguments and environment, so the desktop resolves its package from
its own image as everywhere else. `Contents/Info.plist` carries the identity's
application ID, name, version and canonical floor as `LSMinimumSystemVersion`,
`LSUIElement` false for an ordinary windowed application, and
`Contents/Resources/<desktop>.icns`, the `icon.icns` the desktop icon step renders
from `docs/_static/cadrumo-icon.svg`. `native-installer` passes the launcher, the
icon, `CADRUMO_CODESIGN` and `CADRUMO_NATIVE_SIGNING_IDENTITY` to the distribution
preset.

`installation_prepare` seals the bundle inside-out in its candidate stage, after
every other member is written and before the receipt inventory is taken. It first
requires every nested Mach-O image to carry the valid signature package assembly
gave it; those bytes are inventory-bound and are never re-signed. It then signs the
bundle with the hardened runtime, which signs the main executable, binds
`Info.plist` and writes `Contents/_CodeSignature/CodeResources` over every other
member, and verifies the result with `codesign --verify --deep --strict`. The
receipt, outside the bundle, records the sealed bytes; the projection admits the
two members the seal produces by presence and re-verifies the seal whenever an
existing stage is reused. The stage, a `cmake --install` prefix, the ZIP and the
DMG therefore carry the same seal, and nothing writes beneath the bundle after it.
CPack only copies the stage: its pre-build script verifies the seal of its staging
copy, then starts that copy's runtime role against a private temporary storage root,
requiring the ready line and a stop when its input closes, and verifies the seal
again, so no package is built from a bundle that cannot start. Its post-build script
verifies the bundle inside each built package, the
DMG attached read-only and the ZIP extracted with `ditto`. Either refusal fails the
package build. Each check also records `spctl --assess`, which rejects an ad-hoc
seal; that assessment is informational.

A bundle's nested-code directories admit only code, so the flat payload with its
data cannot lie beneath `Contents/Frameworks` or `Contents/MacOS`; its nested
images are sealed as signed resources beneath `Contents/Resources/app`. Splitting
code from data across nested-code and resource directories would require the
package-root containment checks to accept the joining links. Nested images carry
ad-hoc signatures without the hardened runtime. The ad-hoc seal is the
distribution signature, and `codesign --verify --deep --strict` is its gate. With
no Developer ID and no notarization, Gatekeeper refuses a downloaded copy until
the user approves it once; the user documentation's installation page describes
that first run. A locally built bundle carries no quarantine and opens directly.

The bundle carries `Contents/Library/LaunchAgents/<manager_id>.plist`, an Aqua
agent that runs the payload's manager with `--sign-in`. Packaging never registers
it. The manager registers it with `SMAppService` for its own user only when its
bundle lies directly in `/Applications` or `~/Applications`, it runs on the
default storage root, the bundle holds exactly that one agent declaration and the
system provides `SMAppService`; anywhere else the menu's start-at-sign-in row is
disabled. At each start it reconciles registration with the per-user
`manager-preferences.json`: it registers an unregistered agent while start is on,
and removes the agent when the user has turned start off. An agent the user
disabled in the system's login items is left alone while start is on. Turning
start on registers before storing the preference, so a refusal changes nothing;
turning it off stores the opt-out first, and a sign-in start that finds it exits
at once. A refused registration never stops supervision.

For development, `cmake --install <build> --prefix <absolute-test-prefix>` uses
relative installation definitions. Set `CADRUMO_UNINSTALL_PREFIX` to that exact
prefix, then build the `uninstall` target. The external `installation/metadata/installation.json`
receipt binds removal to the installed package manifest and unchanged file hashes.
When staging has advanced, select the retained receipt for the older installation
with `CADRUMO_UNINSTALL_RECEIPT`.
Changed files and unowned content remain. Symlink/junction traversal and filesystem
root removal are refused. Native package managers own uninstall for system packages;
the prefix helper is for isolated development installations. It refuses removal
when multiple version packages share the prefix, preserving their common entry
and marker until the package owner implements version removal.
