include("${CMAKE_CURRENT_LIST_DIR}/PackageInputs.cmake")
# Read the actual wheel projects and build hook from the same declarations the
# product helper consumes; installer/tooling directories are not wheel inputs.
execute_process(COMMAND "${CADRUMO_DEV_PYTHON}" -B -c
  "import pathlib, tomllib; from cadrumo.core.product_identity import PRODUCT_IDENTITY; p=tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8')); roots=[p['tool']['uv']['sources'][name]['path'] for name in PRODUCT_IDENTITY.companion_distributions]; roots.append(str(pathlib.Path(p['tool']['hatch']['build']['targets']['wheel']['hooks']['custom']['path']).parent)); print(';'.join(roots))"
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" OUTPUT_VARIABLE product_directories
  OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
cadrumo_product_inputs(product_inputs "${PROJECT_SOURCE_DIR}" ${product_directories})
include("${CMAKE_CURRENT_LIST_DIR}/Authority.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/CachedCommand.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/StageRefresh.cmake")
list(APPEND product_inputs "${CADRUMO_PATH_RUNTIME}/ready" "${CADRUMO_PATH_AGENT}/ready"
  "${CADRUMO_PATH_AGENT}/agent-dependencies.txt" "${CADRUMO_PATH_AGENT}/agent-dependencies.json")
list(JOIN product_inputs "\n" input_lines)
# Tree lines are not files: the build action expands them, so they never reach DEPENDS.
list(JOIN product_inputs_trees "\n" tree_lines)
file(GENERATE OUTPUT "${PROJECT_BINARY_DIR}/inputs-product.txt" CONTENT "${input_lines}\n${tree_lines}\n")
cadrumo_build_step(step_comment python_product GROUP dependencies
  SUMMARY "build and install the product wheels from this checkout" OUTPUTS "${CADRUMO_PATH_PRODUCT}")
add_custom_target(python_product
  # Native packages must reject stale public operation contracts before either
  # building wheels or reusing cached ones, just like build-distributions.
  COMMAND "${CADRUMO_DEV_PYTHON}" -B -m dev.operation_contract_manifest.generate --check
  # Always run the Python admission check: it loads env/.env or inherited CI
  # credentials and binds cache reuse to their digest without CMake variables.
  COMMAND ${CADRUMO_HELPER} product --build "${PROJECT_BINARY_DIR}" --inputs "${PROJECT_BINARY_DIR}/inputs-product.txt"
  DEPENDS ${product_inputs} "${PROJECT_BINARY_DIR}/inputs-product.txt"
  BYPRODUCTS "${CADRUMO_PATH_PRODUCT}/ready"
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
add_dependencies(python_product python_dependencies registry_authority agent_project)
cadrumo_register_clean(TARGET python_product PATHS "${CADRUMO_PATH_PRODUCT}")
cadrumo_build_step(step_comment agent-install GROUP dependencies
  SUMMARY "install the agent into the custom site-packages and assemble the application")
cadrumo_package_target(agent-install DEPENDS bundle COMMENT "${step_comment}")
cadrumo_build_step(step_comment agent-uninstall GROUP dependencies
  SUMMARY "remove the product and staged bundle containing the agent; the next build restores them")
add_custom_target(agent-uninstall
  COMMAND "${CMAKE_COMMAND}" --build "${PROJECT_BINARY_DIR}" --config "$<CONFIG>" --target clean-python_product clean-bundle
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
if(CADRUMO_INCLUDE_DEVELOPMENT_BINARY)
  set(development_args --development)
  set(development_target cadrumo_python_d)
endif()
include("${PROJECT_SOURCE_DIR}/native/cmake/Docs.cmake")
option(CADRUMO_PACKAGE_USER_DOCS "Bundle the user documentation in the assembled package" ON)
cadrumo_stage_refresh_user_docs(user_docs_dependencies user_docs_args)
# Application images are native executables that are not interpreter hosts, declared by the
# platform mapping. Each names its CMake target and the variable that holds its artifact path,
# defined in this scope or the native directory's. The layout owner only reports the declarations;
# CMake stages every declared image, and user documentation never decides which images ship.
execute_process(COMMAND "${CADRUMO_DEV_PYTHON}" -B -c
  "import json; from dataclasses import asdict; from dev.packaging.native.layout import application_images, load_layout; print(json.dumps([dict(asdict(image), package_path=image.package_path) for image in application_images(load_layout('${CADRUMO_TARGET}'))]))"
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" OUTPUT_VARIABLE application_images
  OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
# The desktop project defines desktop-host-build and the variable naming its host image.
# It needs Node.js and npm, so it is configured only when the platform declares a desktop image.
set(desktop_image_staged FALSE)
string(JSON image_count LENGTH "${application_images}")
if(image_count GREATER 0)
  math(EXPR image_last "${image_count} - 1")
  foreach(index RANGE ${image_last})
    string(JSON image_desktop GET "${application_images}" ${index} desktop)
    if(image_desktop)
      set(desktop_image_staged TRUE)
      string(JSON desktop_package_path GET "${application_images}" ${index} package_path)
    endif()
  endforeach()
endif()
if(desktop_image_staged)
  cadrumo_build_fact("Desktop application" "configured: the platform stages a desktop image")
  add_subdirectory("${PROJECT_SOURCE_DIR}/native/desktop" "${PROJECT_BINARY_DIR}/native/desktop")
else()
  cadrumo_build_fact("Desktop application" "not configured: the platform stages no desktop image")
endif()
set(application_image_args)
set(application_image_dependencies)
set(staged_images)
# The compile-time identity of each component the payload stages, in this configuration;
# components it does not stage (the installer, the test host) never re-run the assembly.
set(staged_identities "${CADRUMO_BUILD_IDENTITY_DIR}/$<CONFIG>/interpreter.json")
string(JSON image_count LENGTH "${application_images}")
if(image_count GREATER 0)
  math(EXPR image_last "${image_count} - 1")
  foreach(index RANGE ${image_last})
    foreach(key file target artifact desktop)
      string(JSON image_${key} GET "${application_images}" ${index} ${key})
    endforeach()
    set(image_path "${${image_artifact}}")
    if(image_path STREQUAL "")
      get_directory_property(image_path DIRECTORY "${PROJECT_SOURCE_DIR}/native" DEFINITION "${image_artifact}")
    endif()
    if(NOT TARGET "${image_target}" OR image_path STREQUAL "")
      message(FATAL_ERROR "Application image ${image_file} needs CMake target ${image_target} and variable ${image_artifact}")
    endif()
    list(APPEND application_image_args --image "${image_file}=${image_path}")
    list(APPEND application_image_dependencies "${image_target}" "${image_path}")
    list(APPEND staged_images "${image_file} from ${image_target}")
    get_filename_component(image_component "${image_file}" NAME_WE)
    string(REGEX REPLACE "^cadrumo-" "" image_component "${image_component}")
    if(image_desktop)
      set(image_component desktop)
    endif()
    list(APPEND staged_identities "${CADRUMO_BUILD_IDENTITY_DIR}/$<CONFIG>/${image_component}.json")
    if(BUILD_TESTING)
      set(image_arguments)
      string(JSON argument_count LENGTH "${application_images}" ${index} version_arguments)
      math(EXPR argument_last "${argument_count} - 1")
      foreach(argument_index RANGE ${argument_last})
        string(JSON argument GET "${application_images}" ${index} version_arguments ${argument_index})
        list(APPEND image_arguments "${argument}")
      endforeach()
      string(JSON image_package_path GET "${application_images}" ${index} package_path)
      add_test(NAME bundle.image.${image_file} COMMAND "${CMAKE_COMMAND}" -E env
        --unset=CADRUMO_DESKTOP_PACKAGE_ROOT
        "${CADRUMO_STORAGE_ROOT_VARIABLE}=${CADRUMO_PATH_TESTING}/$<CONFIG>/storage"
        "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${image_package_path}" ${image_arguments})
      set_tests_properties(bundle.image.${image_file} PROPERTIES RESOURCE_LOCK package_inventory)
      if(WIN32 AND image_desktop)
        add_test(NAME bundle.health.${image_file} COMMAND "${CADRUMO_DEV_PYTHON}" -B -m
          dev.packaging.native.package_launch_smoke --health --build "${PROJECT_BINARY_DIR}"
          "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${image_package_path}" "${CADRUMO_STORAGE_ROOT_VARIABLE}")
        set_tests_properties(bundle.health.${image_file} PROPERTIES RESOURCE_LOCK package_inventory
          FIXTURES_REQUIRED desktop_package_ready FIXTURES_SETUP desktop_runtime_ready TIMEOUT 360
          WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}")
        add_test(NAME bundle.launch.${image_file} COMMAND "${CMAKE_COMMAND}" -E env
          "${CADRUMO_STORAGE_ROOT_VARIABLE}=${CADRUMO_PATH_TESTING}/$<CONFIG>/storage"
          "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.package_launch_smoke --build "${PROJECT_BINARY_DIR}"
          "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${image_package_path}" "${CADRUMO_VERSION}"
          "${CADRUMO_STORAGE_ROOT_VARIABLE}" "${CADRUMO_PATH_TESTING}/$<CONFIG>")
        set_tests_properties(bundle.launch.${image_file} PROPERTIES RESOURCE_LOCK package_inventory TIMEOUT 600
          FIXTURES_SETUP desktop_package_ready WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}")
      endif()
    endif()
  endforeach()
endif()
cadrumo_build_fact("Application images" ${staged_images})
include("${PROJECT_SOURCE_DIR}/native/cmake/PackageInputs.cmake")
cadrumo_package_bootstrap(package_bootstrap "${package_layout}" "${PROJECT_SOURCE_DIR}")
cadrumo_assembly_product_inputs(assembly_product_inputs "${CADRUMO_PATH_PRODUCT}")
set(assembly_inputs "${CADRUMO_PATH_RUNTIME}/runtime-inputs.json" "${CADRUMO_PATH_PYTHON_SDK}" ${assembly_product_inputs}
  "${CADRUMO_PATH_AGENT}/runtime" "${CADRUMO_PATH_LLAMA_SERVER}"
  "${CADRUMO_PATH_GENERATED}/$<CONFIG>/build.json" "${CADRUMO_PATH_GENERATED}/build-toolchain.json"
  ${staged_identities} "${package_bootstrap}" ${contract_inputs})
foreach(target cadrumo_python cadrumo_python_bridge ${CADRUMO_ENTRYPOINT_TARGETS} ${development_target})
  list(APPEND assembly_inputs "$<TARGET_FILE:${target}>")
endforeach()
foreach(argument IN LISTS application_image_args)
  if(argument MATCHES "^[^=]+=(.+)$")
    list(APPEND assembly_inputs "${CMAKE_MATCH_1}")
  endif()
endforeach()
if(CADRUMO_PACKAGE_USER_DOCS)
  list(APPEND assembly_inputs "${CADRUMO_PATH_USER_DOCS_STAGE}")
endif()
# These helpers own assembly; unrelated native build/test helpers are not inputs.
foreach(helper assemble assembly_transaction service_descriptors stdlib package_inventory layout hashing build_paths docs_stage docs_scan docs_errors cmake_build cached_command build_timing agent_runtime agent_runtime_archive agent_runtime_inventory agent_runtime_validation build_stamp build_fingerprint llama_server msvc_redist)
  list(APPEND assembly_inputs "${PROJECT_SOURCE_DIR}/dev/packaging/native/${helper}.py")
endforeach()
cadrumo_assembly_backend_inputs(assembly_backend_inputs "${PROJECT_SOURCE_DIR}" "${CADRUMO_BACKEND}")
list(APPEND assembly_inputs ${assembly_backend_inputs})
# The staged llama-server is checked against its committed pin again at assembly.
list(APPEND assembly_inputs "${PROJECT_SOURCE_DIR}/native/llamacpp-pins.json" "${PROJECT_SOURCE_DIR}/dev/env/llamacpp_pins.py")
# The component engine's pin tables are staged whole beside the authority.
file(GLOB component_pin_inputs CONFIGURE_DEPENDS "${PROJECT_SOURCE_DIR}/native/component-pins/*.toml")
list(APPEND assembly_inputs ${component_pin_inputs})
if(WIN32)
  list(APPEND assembly_inputs "${PROJECT_SOURCE_DIR}/dev/packaging/native/platforms/pe.py")
endif()
list(APPEND assembly_inputs "${PROJECT_SOURCE_DIR}/native/interpreter/bootstrap.py")
list(APPEND assembly_inputs "${CADRUMO_PATH_AGENT}/agent-dependencies.txt" "${CADRUMO_PATH_AGENT}/agent-dependencies.json")
foreach(input uv.lock pyproject.toml dev/packaging/release-python-version
    dev/packaging/native/agent.py
    dev/packaging/runtime_wheel_selection.py dev/packaging/runtime_wheelhouse_contract.py
    dev/packaging/native/action_cache.py dev/packaging/native/build_toolchain.py)
  list(APPEND assembly_inputs "${PROJECT_SOURCE_DIR}/${input}")
endforeach()
# The builder-supplied commit is part of the staged build record, so a new one restages it.
cadrumo_cached_command(assembly_command app-payload INPUTS ${assembly_inputs}
  OUTPUTS "${CADRUMO_PATH_STAGE}/$<CONFIG>/app" "${CADRUMO_PATH_STAGE}/$<CONFIG>/ready"
  ENVIRONMENT CADRUMO_SOURCE_COMMIT)
cadrumo_build_step(step_comment native-process-quiesce GROUP assembly
  SUMMARY "stop Cadrumo processes running from this build before its images are replaced")
add_custom_target(native-process-quiesce
  COMMAND "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.process_quiescence
    --build "${PROJECT_BINARY_DIR}" --target "${CADRUMO_TARGET}"
  DEPENDS native_contract WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
foreach(product_target cadrumo_python cadrumo_python_bridge ${CADRUMO_ENTRYPOINT_TARGETS}
    ${application_image_dependencies} ${development_target})
  if(TARGET "${product_target}")
    add_dependencies("${product_target}" native-process-quiesce)
  endif()
endforeach()
set_property(GLOBAL APPEND PROPERTY CADRUMO_QUIESCENT_CLEAN_TARGETS
  bundle app-payload python python_d cadrumo_python cadrumo_python_bridge
  ${CADRUMO_ENTRYPOINT_TARGETS} ${application_image_dependencies} ${development_target})
if(TARGET agent-rebuild)
  add_dependencies(agent-rebuild native-process-quiesce)
endif()
cadrumo_build_step(step_comment app-payload GROUP assembly
  SUMMARY "assemble the application payload: interpreter, product, native images and documentation"
  OUTPUTS "${CADRUMO_PATH_STAGE}/$<CONFIG>/app")
add_custom_target(app-payload
  COMMAND ${assembly_command} ${CADRUMO_HELPER} assemble --build "${PROJECT_BINARY_DIR}" --config "$<CONFIG>" ${development_args}
    ${user_docs_args} ${application_image_args}
  DEPENDS cadrumo_python cadrumo_python_bridge ${CADRUMO_ENTRYPOINT_TARGETS} ${application_image_dependencies}
    python_product llama_server ${user_docs_dependencies}
    ${development_target} native_metadata "${CADRUMO_PATH_GENERATED}/$<CONFIG>/build.json"
    "${CADRUMO_PATH_PRODUCT}/ready" "${PROJECT_SOURCE_DIR}/native/package-layout.json"
    "${PROJECT_SOURCE_DIR}/native/interpreter/bootstrap.py" "${PROJECT_SOURCE_DIR}/dev/packaging/native/assemble.py"
    "${PROJECT_SOURCE_DIR}/dev/packaging/native/stdlib.py"
    ${contract_inputs}
    "${package_bootstrap}"
  BYPRODUCTS "${CADRUMO_PATH_STAGE}/$<CONFIG>/ready"
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
# Native iteration uses the existing Python payload. It never depends on the
# Python product producer or the destructive full-package assembler.
add_custom_target(app-native
  COMMAND "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.update_images
    --build "${PROJECT_BINARY_DIR}" --config "$<CONFIG>" ${application_image_args}
  DEPENDS cadrumo_python cadrumo_python_bridge ${CADRUMO_ENTRYPOINT_TARGETS} ${application_image_dependencies}
    ${development_target} native_metadata
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" VERBATIM)
add_custom_target(app-recover
  COMMAND "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.update_images
    --build "${PROJECT_BINARY_DIR}" --config "$<CONFIG>" ${application_image_args} --recover
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" VERBATIM)
add_custom_target(app-agent
  COMMAND "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.update_agent
    --build "${PROJECT_BINARY_DIR}" --config "$<CONFIG>"
  DEPENDS agent_project
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" VERBATIM)
set(desktop_delivery_check)
if(WIN32 AND desktop_image_staged)
  # Bootstrap admission is required for delivery even when optional tests are off.
  # Exercise the existing native test against this exact assembled app/kit pair.
  enable_testing()
  set(installer_bootstrap_test
    "runner::bootstrap::tests::assembled_kit_admits_both_scopes_and_refuses_wrong_native_role_without_installing")
  get_directory_property(installer_target_dir DIRECTORY "${PROJECT_SOURCE_DIR}/native"
    DEFINITION CADRUMO_INSTALLER_TARGET_DIR)
  cadrumo_cargo_command(installer_bootstrap_cargo --build-identity installer
    --env "CADRUMO_ID_VERSION=${CADRUMO_ID_VERSION}" --env "CADRUMO_ID_NAME=${CADRUMO_ID_NAME}"
    --env "CADRUMO_BOOTSTRAP_TEST_PACKAGE=${CADRUMO_PATH_STAGE}/$<CONFIG>/app"
    --env "CADRUMO_NATIVE_CONTRACT=${CADRUMO_PATH_GENERATED}/contract.json")
  add_test(NAME bundle.installer-bootstrap
    COMMAND ${installer_bootstrap_cargo} test --locked --lib
      --manifest-path "${PROJECT_SOURCE_DIR}/native/installer/Cargo.toml"
      --target-dir "${installer_target_dir}"
      --target "${CADRUMO_PIN_rust_target}" --profile "$<IF:$<CONFIG:Debug>,dev,release>"
      "${installer_bootstrap_test}" -- --ignored --exact)
  set_tests_properties(bundle.installer-bootstrap PROPERTIES
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" RESOURCE_LOCK package_inventory TIMEOUT 900
    FAIL_REGULAR_EXPRESSION "running 0 tests;test result: FAILED")
  set(desktop_delivery_check COMMAND "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.package_launch_smoke --kit
    "${CADRUMO_PATH_STAGE}/$<CONFIG>/app"
    COMMAND "${CMAKE_CTEST_COMMAND}" --test-dir "${PROJECT_BINARY_DIR}" -C "$<CONFIG>"
      --output-on-failure --no-tests=error -R "^bundle[.]installer-bootstrap$"
    COMMAND "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.package_launch_smoke --health
    --build "${PROJECT_BINARY_DIR}"
    "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${desktop_package_path}" "${CADRUMO_STORAGE_ROOT_VARIABLE}")
endif()
if(desktop_delivery_check)
  set(bundle_summary "the assembled payload, after its desktop delivery checks")
else()
  set(bundle_summary "the assembled payload")
endif()
cadrumo_build_step(step_comment bundle GROUP assembly SUMMARY "${bundle_summary}"
  OUTPUTS "${CADRUMO_PATH_STAGE}/$<CONFIG>/app")
cadrumo_package_target(bundle ALL ${desktop_delivery_check} DEPENDS app-payload
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
cadrumo_build_step(step_comment app-distro GROUP assembly SUMMARY "alias of bundle")
cadrumo_package_target(app-distro DEPENDS bundle COMMENT "${step_comment}")
cadrumo_register_clean(TARGET bundle DEPENDS app-payload)
cadrumo_register_clean(TARGET app-distro DEPENDS bundle)
if(TARGET desktop-headless-test)
  add_dependencies(desktop-headless-test bundle)
endif()
# The host tests' live cases open the configuration's staged package, so a fresh or pruned tree
# assembles it first; an operator-selected existing package is used as it stands.
if(TARGET desktop-host-test AND NOT CADRUMO_DESKTOP_PACKAGE_ROOT)
  add_dependencies(desktop-host-test app-payload)
endif()
if(BUILD_TESTING)
  add_test(NAME bundle.agent COMMAND "${CMAKE_COMMAND}" -E env
    "${CADRUMO_STORAGE_ROOT_VARIABLE}=${CADRUMO_PATH_TESTING}/$<CONFIG>/storage"
    "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${CADRUMO_PACKAGE_EXECUTABLE}"
    "${PROJECT_SOURCE_DIR}/native/tests/agent_smoke.py" "${CADRUMO_PATH_STAGE}/$<CONFIG>/app")
  set_tests_properties(bundle.agent PROPERTIES RESOURCE_LOCK package_inventory)
  if(WIN32)
    add_test(NAME bundle.provider-auth COMMAND "${CMAKE_COMMAND}" -E env
      "${CADRUMO_STORAGE_ROOT_VARIABLE}=${CADRUMO_PATH_TESTING}/$<CONFIG>/storage"
      "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${CADRUMO_PACKAGE_EXECUTABLE}"
      "${PROJECT_SOURCE_DIR}/native/tests/provider_auth_smoke.py" "${CADRUMO_PATH_STAGE}/$<CONFIG>/app")
    set_tests_properties(bundle.provider-auth PROPERTIES RESOURCE_LOCK package_inventory TIMEOUT 120)
  endif()
  add_test(NAME bundle.python COMMAND "${CMAKE_COMMAND}" -E env
    "${CADRUMO_STORAGE_ROOT_VARIABLE}=${CADRUMO_PATH_TESTING}/$<CONFIG>/storage"
    "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${CADRUMO_PACKAGE_EXECUTABLE}" "${PROJECT_SOURCE_DIR}/native/tests/package_smoke.py" "${CADRUMO_PATH_STAGE}/$<CONFIG>/app"
    "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${CADRUMO_PACKAGE_MANIFEST}")
  set_tests_properties(bundle.python PROPERTIES RESOURCE_LOCK package_inventory)
  # A release package carries no development storage rule and no trace of the checkout it was built in.
  add_test(NAME bundle.release-image-scan CONFIGURATIONS Release COMMAND "${CADRUMO_DEV_PYTHON}" -B -m
    dev.packaging.native.release_image_scan --package "${CADRUMO_PATH_STAGE}/$<CONFIG>/app"
    --checkout "${PROJECT_SOURCE_DIR}")
  set_tests_properties(bundle.release-image-scan PROPERTIES RESOURCE_LOCK package_inventory
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" TIMEOUT 900)
  # The package declaration is the reference: ask the assembled package's own interpreter what the installed
  # command line, runtime and bundled agent declare, and fail on any disagreement with it.
  add_test(NAME bundle.environment-conformance COMMAND "${CMAKE_COMMAND}" -E env
    "${CADRUMO_STORAGE_ROOT_VARIABLE}=${CADRUMO_PATH_TESTING}/$<CONFIG>/storage"
    "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.environment_conformance
    --package "${CADRUMO_PATH_STAGE}/$<CONFIG>/app" --manifest "${CADRUMO_PACKAGE_MANIFEST}"
    --build "${PROJECT_BINARY_DIR}")
  set_tests_properties(bundle.environment-conformance PROPERTIES RESOURCE_LOCK package_inventory
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" TIMEOUT 600)
  # Start the bundled agent image as the runtime does, with a hosted environment in a root the probe owns.
  add_test(NAME bundle.environment-launch COMMAND "${CMAKE_COMMAND}" -E env
    "${CADRUMO_STORAGE_ROOT_VARIABLE}=${CADRUMO_PATH_TESTING}/$<CONFIG>/storage"
    "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${CADRUMO_PACKAGE_EXECUTABLE}"
    "${PROJECT_SOURCE_DIR}/native/tests/environment_launch_probe.py" "${CADRUMO_PATH_STAGE}/$<CONFIG>/app"
    "${CADRUMO_PATH_GENERATED}/contract.json")
  set_tests_properties(bundle.environment-launch PROPERTIES RESOURCE_LOCK package_inventory TIMEOUT 900)
  string(JSON entrypoint_directory GET "${package_layout}" paths native)
  foreach(entrypoint IN LISTS CADRUMO_ENTRYPOINTS)
    add_test(NAME bundle.entrypoint.${entrypoint} COMMAND "${CMAKE_COMMAND}" -E env
      "${CADRUMO_STORAGE_ROOT_VARIABLE}=${CADRUMO_PATH_TESTING}/$<CONFIG>/storage"
      "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${entrypoint_directory}/${entrypoint}${CMAKE_EXECUTABLE_SUFFIX}" --help)
    set_tests_properties(bundle.entrypoint.${entrypoint} PROPERTIES RESOURCE_LOCK package_inventory)
  endforeach()
  # The staged aeat launcher must hand an inherited secret descriptor to the CLI it starts.
  add_test(NAME bundle.secret-descriptor COMMAND "${CADRUMO_DEV_PYTHON}" -B -m
    dev.packaging.native.secret_descriptor_smoke
    --launcher "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/${entrypoint_directory}/aeat${CMAKE_EXECUTABLE_SUFFIX}"
    --work "${CADRUMO_PATH_TESTING}/$<CONFIG>/secret-descriptor"
    --storage-variable "${CADRUMO_STORAGE_ROOT_VARIABLE}")
  set_tests_properties(bundle.secret-descriptor PROPERTIES RESOURCE_LOCK package_inventory
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" TIMEOUT 600 LABELS external_tool)
endif()
if(BUILD_TESTING AND WIN32)
  # Exercise the assembled clients and real supervisor through the existing harness.
  add_test(NAME bundle.runtime-lifecycle COMMAND "${CADRUMO_DEV_PYTHON}" -B -m pytest
    -n 0 -m "integration and native_package" "${PROJECT_SOURCE_DIR}/dev/runtime_lifecycle/tests"
    --lifecycle-manager "${CADRUMO_PATH_CARGO}/manager-lifecycle/${CADRUMO_PIN_rust_target}/debug/cadrumo-manager-lifecycle.exe"
    --lifecycle-package "${CADRUMO_PATH_STAGE}/$<CONFIG>/app"
    --junitxml "${CADRUMO_PATH_TESTING}/$<CONFIG>/lifecycle.xml" -o junit_family=legacy)
  set_tests_properties(bundle.runtime-lifecycle PROPERTIES RESOURCE_LOCK package_inventory
    RUN_SERIAL TRUE TIMEOUT 1800 WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" LABELS external_tool
    ENVIRONMENT "CADRUMO_STORAGE_ROOT=${CADRUMO_PATH_TESTING}/$<CONFIG>/lifecycle-storage;CADRUMO_TEST_LOG_ROOT=${CADRUMO_PATH_TESTING}/$<CONFIG>/test-logs;CADRUMO_SCRATCH_BASE=${CADRUMO_PATH_TESTING}/$<CONFIG>/scratch;CADRUMO_DEV_CACHE_ROOT=${CADRUMO_PATH_TESTING}/$<CONFIG>/cache")
  if(desktop_image_staged)
    set_tests_properties(bundle.runtime-lifecycle PROPERTIES FIXTURES_REQUIRED "desktop_package_ready;desktop_runtime_ready")
  endif()
endif()
# The archive is the portable application alone. The services installation kit staged beside a
# Windows desktop payload is the installer's delivery and never enters the archive.
install(DIRECTORY "${CADRUMO_PATH_STAGE}/$<CONFIG>/app/" DESTINATION . USE_SOURCE_PERMISSIONS)
set(CPACK_GENERATOR ZIP)
set(CPACK_VERBATIM_VARIABLES YES)
set(CPACK_PACKAGE_NAME "${CADRUMO_ID_NAME}")
set(CPACK_PACKAGE_VERSION "${CADRUMO_VERSION}")
set(CPACK_PACKAGE_VENDOR "${CADRUMO_ID_PUBLISHER}")
set(CPACK_PACKAGE_CONTACT "${CADRUMO_ID_CONTACT}")
set(CPACK_PACKAGE_DESCRIPTION_SUMMARY "${CADRUMO_ID_DESCRIPTION}")
set(CPACK_PACKAGE_HOMEPAGE_URL "${CADRUMO_ID_HOMEPAGE}")
set(CPACK_RESOURCE_FILE_LICENSE "${PROJECT_SOURCE_DIR}/LICENSE")
set(CPACK_INCLUDE_TOPLEVEL_DIRECTORY ON)
set(CPACK_PACKAGE_DIRECTORY "${CADRUMO_PATH_PACKAGES}")
# Archive names are fixed at configure time: a frozen build number names its build, while an
# allocated one is recorded only inside the package (data/build.json).
if(CADRUMO_BUILD_NUMBER STREQUAL "")
  set(CADRUMO_ARTIFACT_STEM "${CADRUMO_ID_PACKAGE_NAME}-${CADRUMO_VERSION}-${CADRUMO_PLATFORM}")
else()
  set(CADRUMO_ARTIFACT_STEM "${CADRUMO_ID_PACKAGE_NAME}-${CADRUMO_VERSION}-b${CADRUMO_BUILD_NUMBER}-${CADRUMO_PLATFORM}")
endif()
configure_file("${PROJECT_SOURCE_DIR}/native/cmake/CPackProject.cmake.in"
  "${PROJECT_BINARY_DIR}/CPackProject.cmake" @ONLY)
configure_file("${PROJECT_SOURCE_DIR}/native/cmake/Artifact.cmake.in"
  "${PROJECT_BINARY_DIR}/Artifact.cmake" @ONLY)
set(CPACK_POST_BUILD_SCRIPTS "${PROJECT_BINARY_DIR}/Artifact.cmake")
set(CPACK_PROJECT_CONFIG_FILE "${PROJECT_BINARY_DIR}/CPackProject.cmake")
include(CPack)
set(native_verification_targets rust_platform rust_platform_consumer rust_application)
if(BUILD_TESTING AND TARGET cadrumo_python_d)
  list(APPEND native_verification_targets cadrumo_python_d)
endif()
if(BUILD_TESTING AND WIN32)
  list(APPEND native_verification_targets rust_manager_lifecycle)
endif()
foreach(consumer platform_static_consumer platform_dll_consumer)
  if(TARGET ${consumer})
    list(APPEND native_verification_targets ${consumer})
  endif()
endforeach()
cadrumo_build_step(step_comment verify GROUP verification
  SUMMARY "build the bundle and native verification targets, then run ordinary CTest tests")
cadrumo_package_target(verify
  COMMAND "${CMAKE_CTEST_COMMAND}" --test-dir "${PROJECT_BINARY_DIR}" -C "$<CONFIG>" --output-on-failure --no-tests=error -LE external_tool
  DEPENDS bundle ${native_verification_targets}
  COMMENT "${step_comment}" USES_TERMINAL VERBATIM)
cadrumo_build_step(step_comment verify-app-distro GROUP verification
  SUMMARY "run ordinary bundle and application package CTest tests")
cadrumo_package_target(verify-app-distro
  COMMAND "${CMAKE_CTEST_COMMAND}" --test-dir "${PROJECT_BINARY_DIR}" -C "$<CONFIG>"
    --output-on-failure --no-tests=error -R "${CADRUMO_STAGE_TESTS}" -LE external_tool
  DEPENDS bundle COMMENT "${step_comment}" USES_TERMINAL VERBATIM)
if(BUILD_TESTING AND WIN32)
  cadrumo_build_step(step_comment verify-native-live GROUP verification
    SUMMARY "run the opt-in CTest cases that assert the staged native application package")
  cadrumo_package_target(verify-native-live
    COMMAND "${CMAKE_CTEST_COMMAND}" --test-dir "${PROJECT_BINARY_DIR}" -C "$<CONFIG>"
      --output-on-failure --no-tests=error -L external_tool
    DEPENDS bundle ${native_verification_targets}
    COMMENT "${step_comment}" USES_TERMINAL VERBATIM)
endif()
if(BUILD_TESTING AND WIN32)
  cadrumo_package_dependencies(verify-app-distro rust_manager_lifecycle)
endif()
cadrumo_cached_command(zip_command zip
  INPUTS "${CADRUMO_PATH_STAGE}/$<CONFIG>/app" "${PROJECT_BINARY_DIR}/CPackConfig.cmake"
    "${PROJECT_BINARY_DIR}/CPackProject.cmake" "${PROJECT_BINARY_DIR}/Artifact.cmake"
    "${PROJECT_BINARY_DIR}/cmake_install.cmake" "${CADRUMO_PATH_GENERATED}/contract.json"
    "${PROJECT_SOURCE_DIR}/LICENSE" "${CMAKE_CPACK_COMMAND}"
  OUTPUTS "${CADRUMO_PATH_PACKAGES}/$<CONFIG>/${CADRUMO_ARTIFACT_STEM}-$<CONFIG>.zip"
    "${PROJECT_BINARY_DIR}/artifacts-$<CONFIG>.json")
cadrumo_build_step(step_comment zip GROUP package
  SUMMARY "package the bundle as the distributable ZIP"
  OUTPUTS "${CADRUMO_PATH_PACKAGES}/$<CONFIG>/${CADRUMO_ARTIFACT_STEM}-$<CONFIG>.zip")
cadrumo_package_target(zip
  COMMAND ${zip_command} "${CMAKE_CPACK_COMMAND}" --config "${PROJECT_BINARY_DIR}/CPackConfig.cmake" -C "$<CONFIG>"
  DEPENDS bundle COMMENT "${step_comment}" USES_TERMINAL VERBATIM)
add_custom_target(clean-package DEPENDS clean-zip)
cadrumo_build_step(step_comment verify-package GROUP verification
  SUMMARY "extract the ZIP and verify the package it contains"
  OUTPUTS "${CADRUMO_PATH_VERIFICATION}/$<CONFIG>")
cadrumo_package_target(verify-package
  COMMAND ${CADRUMO_HELPER} run --build "${PROJECT_BINARY_DIR}" -- "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.artifact_verify
    --build "${PROJECT_BINARY_DIR}" --config "$<CONFIG>"
    --application-probe-command "${CADRUMO_APPLICATION_ARTIFACT_PROBE_FILE}"
  DEPENDS zip WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" USES_TERMINAL VERBATIM)
# One dependency graph builds the bundle/ZIP once and verifies that exact artifact.
# Separate recipe invocations repeat graph traversal and can observe different inputs.
include("${CMAKE_CURRENT_LIST_DIR}/ReleaseVerification.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/InstallerFlow.cmake")
