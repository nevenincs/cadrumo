# Builds the per-user runtime manager image (native/manager, Cargo package cadrumo-manager).
#
# Include point: native/CMakeLists.txt, after Rust.cmake and the platform adapter
# platforms/${CMAKE_SYSTEM_NAME}.cmake, for example directly after add_subdirectory(application).
# Those supply cadrumo_cargo_command, the pinned Rust environment and CADRUMO_HELPER; the root
# Identity.cmake supplies the CADRUMO_ID_* projection. Package placement, verification and
# signing of the image belong to the including packaging owner, which consumes
# CADRUMO_MANAGER_EXECUTABLE and the rust_manager target.
include_guard(GLOBAL)
if(NOT COMMAND cadrumo_cargo_command)
  message(FATAL_ERROR "Include Rust.cmake and the platform adapter before Manager.cmake")
endif()
foreach(required CADRUMO_PIN_rust_target CADRUMO_PATH_CARGO CADRUMO_CARGO_COMPONENTS_DIR CADRUMO_HELPER CADRUMO_DEV_PYTHON CONTRACT_DIR
    CADRUMO_ID_VERSION CADRUMO_ID_NAME CADRUMO_ID_APPLICATION_ID CADRUMO_ID_MANAGER_ID CADRUMO_ID_MANAGER_NAME)
  if(NOT DEFINED ${required} OR "${${required}}" STREQUAL "")
    message(FATAL_ERROR "Manager.cmake requires ${required}")
  endif()
endforeach()

get_filename_component(manager_source "${CMAKE_CURRENT_LIST_DIR}/../manager" ABSOLUTE)
set(manager_cargo_manifest "${manager_source}/Cargo.toml")
set(manager_profile "$<IF:$<CONFIG:Debug>,dev,release>")
set(CADRUMO_MANAGER_EXECUTABLE
  "${CADRUMO_CARGO_COMPONENTS_DIR}/${CADRUMO_PIN_rust_target}/$<IF:$<CONFIG:Debug>,debug,release>/cadrumo-manager${CMAKE_EXECUTABLE_SUFFIX}")
# The crate reads every name from these variables, and the runtime protocol from the generated
# contract; it authors none of them itself. On Windows it embeds the rendered process manifest
# that carries this build kind's package identity.
set(manager_process_manifest)
if(WIN32)
  if(NOT DEFINED process_manifest)
    message(FATAL_ERROR "Manager.cmake requires the platform adapter's process_manifest")
  endif()
  set(manager_process_manifest --env "CADRUMO_PROCESS_MANIFEST=${process_manifest}")
endif()
cadrumo_cargo_command(manager_cargo --build-identity manager ${manager_process_manifest}
  --env "CADRUMO_TEST_PYTHON=${CADRUMO_DEV_PYTHON}"
  --env "CADRUMO_CONTRACT_RS=${CONTRACT_DIR}/contract.rs"
  --env "CADRUMO_ID_VERSION=${CADRUMO_ID_VERSION}"
  --env "CADRUMO_ID_NAME=${CADRUMO_ID_NAME}"
  --env "CADRUMO_ID_APPLICATION_ID=${CADRUMO_ID_APPLICATION_ID}"
  --env "CADRUMO_ID_MANAGER_ID=${CADRUMO_ID_MANAGER_ID}"
  --env "CADRUMO_ID_MANAGER_NAME=${CADRUMO_ID_MANAGER_NAME}")

set(manager_manifest_check)
if(WIN32)
  # build.rs embeds the rendered process manifest; reject a linked image that diverges.
  set(manager_manifest_check
    COMMAND ${CADRUMO_HELPER} run --build "${PROJECT_BINARY_DIR}" -- "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.platforms.windows_manifest
      "${CADRUMO_MANAGER_EXECUTABLE}" "${process_manifest}")
endif()
# Cargo owns freshness, including build.rs inputs such as the embedded process manifest.
# manager_cargo expands only here and in add_test: copying it into another list would split
# the escaped semicolons of its LIB and INCLUDE values.
cadrumo_build_step(manager_comment rust_manager GROUP native
  SUMMARY "compile the per-user runtime manager image" OUTPUTS "${CADRUMO_MANAGER_EXECUTABLE}")
add_custom_target(rust_manager ALL
  COMMAND ${manager_cargo} build --locked --bins --manifest-path "${manager_cargo_manifest}"
    --target "${CADRUMO_PIN_rust_target}" --profile "${manager_profile}"
  ${manager_manifest_check}
  BYPRODUCTS "${CADRUMO_MANAGER_EXECUTABLE}"
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${manager_comment}" VERBATIM)
add_dependencies(rust_manager native_contract)
if(COMMAND cadrumo_register_clean)
  cadrumo_register_clean(TARGET rust_manager PATHS "${CADRUMO_MANAGER_EXECUTABLE}")
endif()

if(BUILD_TESTING)
  cadrumo_build_step(manager_comment rust_manager_lifecycle GROUP verification
    SUMMARY "compile the fixture-mode manager the lifecycle tests drive"
    OUTPUTS "${CADRUMO_PATH_CARGO}/manager-lifecycle")
  add_custom_target(rust_manager_lifecycle
    COMMAND ${manager_cargo} build --locked --features fixture-test-mode --profile dev
      --bin cadrumo-manager-lifecycle --target-dir "${CADRUMO_PATH_CARGO}/manager-lifecycle"
      --manifest-path "${manager_cargo_manifest}" --target "${CADRUMO_PIN_rust_target}"
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${manager_comment}" VERBATIM)
  add_dependencies(rust_manager_lifecycle native_contract)
  cadrumo_build_step(manager_comment check_manager_lifecycle GROUP verification
    SUMMARY "lint the fixture-mode manager with clippy, warnings denied")
  add_custom_target(check_manager_lifecycle
    COMMAND ${manager_cargo} clippy --locked --features fixture-test-mode --profile dev
      --bin cadrumo-manager-lifecycle --target-dir "${CADRUMO_PATH_CARGO}/manager-lifecycle"
      --manifest-path "${manager_cargo_manifest}" --target "${CADRUMO_PIN_rust_target}" -- -D warnings
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${manager_comment}" VERBATIM)
  add_dependencies(check_manager_lifecycle native_contract)
  # The tests launch no package, so they never compile the package contract: the crate's own
  # tests take the contract that binds no package-fixed value, and the supervision tests the
  # one that binds an obviously fake client, so they prove how package-fixed values reach the
  # runtime without the publisher's provisioning. Each builds in a target directory of its
  # own, so neither replaces the image the package stages; on Windows both embed the process
  # manifest generated beside the unprovisioned contract.
  set(manager_test_manifest)
  if(WIN32)
    set(manager_test_manifest --env
      "CADRUMO_PROCESS_MANIFEST=${CADRUMO_UNPROVISIONED_CONTRACT_DIR}/process-$<IF:$<CONFIG:Debug>,development,release>.manifest")
  endif()
  foreach(variant IN ITEMS unit supervision)
    if(variant STREQUAL "unit")
      set(manager_test_contract "${CADRUMO_UNPROVISIONED_CONTRACT_DIR}/contract.rs")
    else()
      set(manager_test_contract "${CADRUMO_SYNTHETIC_CONTRACT_DIR}/contract.rs")
    endif()
    cadrumo_cargo_command(manager_${variant}_cargo --build-identity manager ${manager_test_manifest}
      --env "CADRUMO_TEST_PYTHON=${CADRUMO_DEV_PYTHON}"
      --env "CADRUMO_CONTRACT_RS=${manager_test_contract}"
      --env "CADRUMO_ID_VERSION=${CADRUMO_ID_VERSION}"
      --env "CADRUMO_ID_NAME=${CADRUMO_ID_NAME}"
      --env "CADRUMO_ID_APPLICATION_ID=${CADRUMO_ID_APPLICATION_ID}"
      --env "CADRUMO_ID_MANAGER_ID=${CADRUMO_ID_MANAGER_ID}"
      --env "CADRUMO_ID_MANAGER_NAME=${CADRUMO_ID_MANAGER_NAME}")
  endforeach()
  # Covers the projected names, --version, and on Windows the GUI subsystem, the
  # System32-only DependentLoadFlags and the version resource of the linked image.
  add_test(NAME manager.rust
    COMMAND ${manager_unit_cargo} test --locked --manifest-path "${manager_cargo_manifest}"
      --target-dir "${CADRUMO_PATH_CARGO}/manager-tests"
      --target "${CADRUMO_PIN_rust_target}" --profile "${manager_profile}")
  set_tests_properties(manager.rust PROPERTIES WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" TIMEOUT 0)
  # Fixture supervision builds with the fixture feature into its own target directory, so it
  # never replaces the image the package stages from CADRUMO_MANAGER_EXECUTABLE.
  # These Windows cases launch real processes against short timing bounds; avoid
  # imposing the fixture suite's own concurrent process load on those bounds.
  add_test(NAME manager.supervision
    COMMAND ${manager_supervision_cargo} test --locked --features fixture-test-mode --profile dev
      --target-dir "${CADRUMO_PATH_CARGO}/manager-fixture" --manifest-path "${manager_cargo_manifest}"
      --target "${CADRUMO_PIN_rust_target}" -- --test-threads=1)
  set_tests_properties(manager.supervision PROPERTIES WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" TIMEOUT 0)
  cadrumo_rust_quality(manager MANIFEST "${manager_cargo_manifest}"
    CLIPPY_CARGO manager_unit_cargo
    CLIPPY_ARGS --target-dir "${CADRUMO_PATH_CARGO}/manager-tests" --profile "${manager_profile}")
  # Fixture mode is refused in release builds, so this lint always runs the dev profile, in the
  # directory the supervision tests build.
  cadrumo_rust_clippy(manager.fixture MANIFEST "${manager_cargo_manifest}" CARGO manager_supervision_cargo
    ARGS --features fixture-test-mode,live-package-tests --profile dev
      --target-dir "${CADRUMO_PATH_CARGO}/manager-fixture")
endif()
