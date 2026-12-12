# Console entrypoints share the interpreter host source and ship in the native directory.
string(JSON entrypoint_suffix GET "${package_layout}" entrypoint_suffix)
if(NOT entrypoint_suffix STREQUAL CMAKE_EXECUTABLE_SUFFIX)
  message(FATAL_ERROR "The platform entrypoint suffix does not match the selected toolchain")
endif()
set(CADRUMO_ENTRYPOINTS)
set(entrypoint_resources)
string(JSON entrypoint_count LENGTH "${package_layout}" entrypoints)
if(entrypoint_count GREATER 0)
  math(EXPR entrypoint_last "${entrypoint_count} - 1")
  foreach(index RANGE ${entrypoint_last})
    string(JSON entrypoint MEMBER "${package_layout}" entrypoints ${index})
    list(APPEND CADRUMO_ENTRYPOINTS "${entrypoint}")
    list(APPEND entrypoint_resources "${CONTRACT_DIR}/$<CONFIG>/entrypoint-${entrypoint}.rc")
  endforeach()
endif()
# Images declared for a bundled distribution share the host source and the native directory.
set(CADRUMO_BUNDLED_IMAGES)
string(JSON bundled_count ERROR_VARIABLE bundled_error LENGTH "${package_layout}" bundled_images)
if(NOT bundled_error AND bundled_count GREATER 0)
  math(EXPR bundled_last "${bundled_count} - 1")
  foreach(index RANGE ${bundled_last})
    string(JSON bundled_image MEMBER "${package_layout}" bundled_images ${index})
    list(APPEND CADRUMO_BUNDLED_IMAGES "${bundled_image}")
  endforeach()
endif()
foreach(bundled_image IN LISTS CADRUMO_BUNDLED_IMAGES)
  list(APPEND entrypoint_resources "${CONTRACT_DIR}/$<CONFIG>/entrypoint-${bundled_image}.rc")
endforeach()
# Application images embed their authored manifest plus the package identity of their build kind.
set(application_manifests "${CONTRACT_DIR}/process-release.manifest" "${CONTRACT_DIR}/process-development.manifest"
  "${CONTRACT_DIR}/desktop-release.manifest" "${CONTRACT_DIR}/desktop-development.manifest")
set(process_manifest "${CONTRACT_DIR}/process-$<IF:$<CONFIG:Debug>,development,release>.manifest")
# The build identity outputs are per configuration (generated/<Config>/), so Debug and Release
# built at once from different sources never compile each other's interpreter identity.
set(metadata_identity "${CADRUMO_BUILD_IDENTITY_DIR}/$<CONFIG>/interpreter.json")
set(metadata_directory "${CONTRACT_DIR}/$<CONFIG>")
cadrumo_cached_command(metadata_command native_metadata
  INPUTS ${metadata_inputs} "${CONTRACT_DIR}/identity.json" "${metadata_identity}"
    "${PROJECT_SOURCE_DIR}/docs/_static/cadrumo-icon.svg" "${CADRUMO_PATH_TOOLS}/ready"
    "${CMAKE_CURRENT_SOURCE_DIR}/interpreter/windows/host.manifest"
    "${CMAKE_CURRENT_SOURCE_DIR}/desktop/src-tauri/windows/desktop.manifest"
  OUTPUTS "${CONTRACT_DIR}/build_layout.h" "${metadata_directory}/build_metadata.h" "${metadata_directory}/build.json"
    "${metadata_directory}/interpreter.rc" "${CONTRACT_DIR}/cadrumo.ico" ${entrypoint_resources} ${application_manifests})
cadrumo_build_step(step_comment native_metadata GROUP contract
  SUMMARY "generate the build metadata the native hosts embed"
  OUTPUTS "${CONTRACT_DIR}/<config>/build.json" "${CONTRACT_DIR}/<config>/build_metadata.h")
# The desktop targets, tests and lints included, need these resources too, so generating them
# publishes the identity without opening the interpreter's build record.
cadrumo_identity_command(interpreter_identity IDENTITY_ONLY interpreter)
add_custom_target(native_metadata
  ${interpreter_identity}
  COMMAND ${metadata_command} ${CADRUMO_HELPER} run --build "${PROJECT_BINARY_DIR}" -- "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.metadata "${CONTRACT_DIR}"
    --identity "${metadata_identity}" --identity-destination "${metadata_directory}" --tools "${CADRUMO_PATH_TOOLS}"
    --channel "${CADRUMO_CHANNEL}" --target "${CADRUMO_TARGET}"
  BYPRODUCTS "${metadata_identity}" "${CONTRACT_DIR}/build_layout.h" "${metadata_directory}/build_metadata.h"
    "${metadata_directory}/build.json" "${metadata_directory}/interpreter.rc" "${CONTRACT_DIR}/cadrumo.ico"
    ${entrypoint_resources} ${application_manifests}
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
# The interpreter fingerprint covers the generated contract the hosts compile in.
add_dependencies(native_metadata native_build_tools native_contract)
# Only the hosts and the bridge, which the stage ships, open the interpreter's build record.
cadrumo_build_step(step_comment native_interpreter_record GROUP contract
  SUMMARY "open the interpreter hosts' build record before they compile")
cadrumo_identity_command(interpreter_record interpreter)
add_custom_target(native_interpreter_record
  ${interpreter_record}
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
add_dependencies(native_interpreter_record native_metadata)

# The root project resolved Rust and the MSVC/SDK versions at or above their floors.
cmake_host_system_information(RESULT sdk_root QUERY WINDOWS_REGISTRY
  "HKLM/SOFTWARE/Microsoft/Windows Kits/Installed Roots" VALUE KitsRoot10 VIEW 64)
set(msvc_root "${CMAKE_GENERATOR_INSTANCE}/VC/Tools/MSVC/${msvc_version}")
message(CHECK_START "Checking the selected MSVC ${msvc_version} and Windows SDK ${windows_sdk_version} libraries")
if(NOT EXISTS "${msvc_root}/lib/x64/libcmt.lib" OR NOT EXISTS "${sdk_root}/Lib/${windows_sdk_version}/um/x64/kernel32.lib")
  message(CHECK_FAIL "missing under ${msvc_root} or ${sdk_root}")
  message(FATAL_ERROR "Selected MSVC/SDK libraries are missing")
endif()
message(CHECK_PASS "found")
set(rust_profile "$<IF:$<CONFIG:Debug>,debug,release>")
set(CADRUMO_RUST_ENVIRONMENT_NAMES RUSTFLAGS CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER LIB INCLUDE
  "CC_${CADRUMO_PIN_rust_target}" "AR_${CADRUMO_PIN_rust_target}" VSTEL_MSBuildProjectFullPath CADRUMO_RC_COMPILER)
# The desktop build script recompiles Tauri's version resource with the selected SDK's compiler.
set(CADRUMO_RUST_ENV_CADRUMO_RC_COMPILER "${sdk_root}/bin/${windows_sdk_version}/x64/rc.exe")
if(NOT EXISTS "${CADRUMO_RUST_ENV_CADRUMO_RC_COMPILER}")
  message(FATAL_ERROR "The selected Windows SDK has no resource compiler at ${CADRUMO_RUST_ENV_CADRUMO_RC_COMPILER}")
endif()
# MSBuild sets VSTEL_MSBuildProjectFullPath to the running .vcxproj, a different value for each CMake
# target. The cc build script of ring tracks it, so without a constant value every switch between
# Cargo targets in one target directory rebuilds ring and every crate above it. cc only tests whether
# the variable is set.
set(CADRUMO_RUST_ENV_VSTEL_MSBuildProjectFullPath "${PROJECT_BINARY_DIR}/ALL_BUILD.vcxproj")
set(CADRUMO_RUST_ENV_RUSTFLAGS "-C target-feature=+crt-static ${CADRUMO_RUST_RELEASE_REMAP}")
set(CADRUMO_RUST_ENV_CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER "${CMAKE_LINKER}")
set(CADRUMO_RUST_ENV_LIB "${msvc_root}/lib/x64;${sdk_root}/Lib/${windows_sdk_version}/um/x64;${sdk_root}/Lib/${windows_sdk_version}/ucrt/x64")
set(CADRUMO_RUST_ENV_INCLUDE "${msvc_root}/include;${sdk_root}/Include/${windows_sdk_version}/ucrt;${sdk_root}/Include/${windows_sdk_version}/shared;${sdk_root}/Include/${windows_sdk_version}/um;${sdk_root}/Include/${windows_sdk_version}/winrt")
set("CADRUMO_RUST_ENV_CC_${CADRUMO_PIN_rust_target}" "${CMAKE_C_COMPILER}")
set("CADRUMO_RUST_ENV_AR_${CADRUMO_PIN_rust_target}" "${CMAKE_AR}")
cadrumo_cargo_command(platform_cargo --env "CADRUMO_CONTRACT_RS=${CONTRACT_DIR}/contract.rs"
  --env "CADRUMO_CONTRACT_VECTORS_RS=${CONTRACT_DIR}/contract_vectors.rs")
set(platform_dir "${CADRUMO_CARGO_COMPONENTS_DIR}/${CADRUMO_PIN_rust_target}/${rust_profile}")
set(platform_static "${platform_dir}/cadrumo_platform.lib")
set(platform_import "${platform_dir}/cadrumo_platform.dll.lib")
# Separate crate types let one native library be rebuilt without linking its sibling.
cadrumo_build_step(step_comment rust_platform_static GROUP native
  SUMMARY "compile the Rust platform library as a static library" OUTPUTS "${platform_static}")
add_custom_target(rust_platform_static
  COMMAND ${platform_cargo} rustc --locked --lib --crate-type staticlib
    --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/platform/Cargo.toml"
    --target "${CADRUMO_PIN_rust_target}" --profile "$<IF:$<CONFIG:Debug>,dev,release>"
  BYPRODUCTS "${platform_static}"
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
cadrumo_build_step(step_comment rust_platform_shared GROUP native
  SUMMARY "compile the Rust platform library as a DLL with its import library"
  OUTPUTS "${platform_dir}/cadrumo_platform.dll" "${platform_import}")
add_custom_target(rust_platform_shared
  COMMAND ${platform_cargo} rustc --locked --lib --crate-type cdylib
    --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/platform/Cargo.toml"
    --target "${CADRUMO_PIN_rust_target}" --profile "$<IF:$<CONFIG:Debug>,dev,release>"
  BYPRODUCTS "${platform_import}" "${platform_dir}/cadrumo_platform.dll"
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
add_dependencies(rust_platform_static native_contract)
add_dependencies(rust_platform_shared native_contract)
cadrumo_build_step(step_comment rust_platform GROUP native
  SUMMARY "both Rust platform library forms")
add_custom_target(rust_platform DEPENDS rust_platform_static rust_platform_shared COMMENT "${step_comment}")
# The consumer and the crate's own tests launch no package, so they never compile the package
# contract. The consumer takes the contract that binds no package-fixed value; the crate's tests
# take the one that binds an obviously fake client, so they prove how package-fixed values reach
# every launch without the publisher's provisioning. Each builds in a target directory of its
# own, so neither replaces the libraries the hosts link.
cadrumo_cargo_command(platform_consumer_cargo
  --env "CADRUMO_CONTRACT_RS=${CADRUMO_UNPROVISIONED_CONTRACT_DIR}/contract.rs"
  --env "CADRUMO_CONTRACT_VECTORS_RS=${CADRUMO_UNPROVISIONED_CONTRACT_DIR}/contract_vectors.rs")
cadrumo_cargo_command(platform_test_cargo
  --env "CADRUMO_CONTRACT_RS=${CADRUMO_SYNTHETIC_CONTRACT_DIR}/contract.rs"
  --env "CADRUMO_CONTRACT_VECTORS_RS=${CADRUMO_SYNTHETIC_CONTRACT_DIR}/contract_vectors.rs")
set(platform_consumer_dir "${CADRUMO_PATH_CARGO}/platform-consumer")
set(platform_consumer
  "${platform_consumer_dir}/${CADRUMO_PIN_rust_target}/${rust_profile}/platform-consumer${CMAKE_EXECUTABLE_SUFFIX}")
cadrumo_build_step(step_comment rust_platform_consumer GROUP verification
  SUMMARY "compile the Rust consumer that exercises the platform library" OUTPUTS "${platform_consumer}")
add_custom_target(rust_platform_consumer
  COMMAND ${platform_consumer_cargo} build --locked --bin platform-consumer
    --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/platform/Cargo.toml" --target-dir "${platform_consumer_dir}"
    --target "${CADRUMO_PIN_rust_target}" --profile "$<IF:$<CONFIG:Debug>,dev,release>"
  BYPRODUCTS "${platform_consumer}"
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
add_dependencies(rust_platform_consumer native_contract_unprovisioned)
if(BUILD_TESTING)
  # Preserve the default test build while keeping either producer individually addressable.
  cadrumo_build_step(step_comment platform_test_binaries GROUP verification
    SUMMARY "the platform test binaries the default build keeps current")
  add_custom_target(platform_test_binaries ALL DEPENDS rust_platform_consumer COMMENT "${step_comment}")
endif()

set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CADRUMO_PATH_BIN}/$<CONFIG>")
set(CMAKE_ARCHIVE_OUTPUT_DIRECTORY "${CADRUMO_PATH_LIB}/$<CONFIG>")
set(CMAKE_PDB_OUTPUT_DIRECTORY "${CADRUMO_PATH_SYMBOLS}/$<CONFIG>")
add_executable(cadrumo_python interpreter/windows/host.c interpreter/windows/host.rc "${metadata_directory}/interpreter.rc")
set_target_properties(cadrumo_python PROPERTIES OUTPUT_NAME "${production_name}")
add_executable(cadrumo_python_d EXCLUDE_FROM_ALL interpreter/windows/host.c interpreter/windows/host.rc
  "${metadata_directory}/interpreter.rc")
set_target_properties(cadrumo_python_d PROPERTIES OUTPUT_NAME "${development_name}")
set(CADRUMO_ENTRYPOINT_TARGETS)
foreach(entrypoint IN LISTS CADRUMO_ENTRYPOINTS)
  string(MAKE_C_IDENTIFIER "cadrumo_entrypoint_${entrypoint}" target)
  add_executable(${target} interpreter/windows/host.c interpreter/windows/host.rc
    "${metadata_directory}/entrypoint-${entrypoint}.rc")
  set_target_properties(${target} PROPERTIES OUTPUT_NAME "${entrypoint}")
  target_compile_definitions(${target} PRIVATE "$<$<COMPILE_LANGUAGE:C>:CADRUMO_ENTRYPOINT=\"${entrypoint}\">")
  if(entrypoint STREQUAL "cadrumo-agent-service")
    target_compile_definitions(${target} PRIVATE "$<$<COMPILE_LANGUAGE:C>:CADRUMO_FIXED_MODULE=\"cadrumo_agent_service.bootstrap\">")
  elseif(entrypoint STREQUAL "cadrumo-mcp-door")
    target_compile_definitions(${target} PRIVATE "$<$<COMPILE_LANGUAGE:C>:CADRUMO_FIXED_MODULE=\"cadrumo_mcp.mcp.main\">")
  endif()
  list(APPEND CADRUMO_ENTRYPOINT_TARGETS ${target})
endforeach()
foreach(bundled_image IN LISTS CADRUMO_BUNDLED_IMAGES)
  string(MAKE_C_IDENTIFIER "cadrumo_bundled_${bundled_image}" target)
  add_executable(${target} interpreter/windows/host.c interpreter/windows/host.rc
    "${metadata_directory}/entrypoint-${bundled_image}.rc")
  set_target_properties(${target} PROPERTIES OUTPUT_NAME "${bundled_image}")
  target_compile_definitions(${target} PRIVATE
    "$<$<COMPILE_LANGUAGE:C>:CADRUMO_BUNDLED_IMAGE=\"${bundled_image}\">")
  cadrumo_describe_target(${target} GROUP native SUMMARY "compile the ${bundled_image} bundled image"
    OUTPUTS "${CADRUMO_PATH_BIN}/$<CONFIG>/${bundled_image}${CMAKE_EXECUTABLE_SUFFIX}")
  list(APPEND CADRUMO_ENTRYPOINT_TARGETS ${target})
endforeach()
set(host_targets cadrumo_python cadrumo_python_d ${CADRUMO_ENTRYPOINT_TARGETS})
cadrumo_describe_target(cadrumo_python GROUP native SUMMARY "compile the production interpreter host"
  OUTPUTS "${CADRUMO_PATH_BIN}/$<CONFIG>/${production_name}${CMAKE_EXECUTABLE_SUFFIX}")
cadrumo_describe_target(cadrumo_python_d GROUP native
  SUMMARY "compile the development interpreter host (CADRUMO_INCLUDE_DEVELOPMENT_BINARY ships it)"
  OUTPUTS "${CADRUMO_PATH_BIN}/$<CONFIG>/${development_name}${CMAKE_EXECUTABLE_SUFFIX}")
foreach(entrypoint IN LISTS CADRUMO_ENTRYPOINTS)
  string(MAKE_C_IDENTIFIER "cadrumo_entrypoint_${entrypoint}" target)
  cadrumo_describe_target(${target} GROUP native SUMMARY "compile the ${entrypoint} console entrypoint"
    OUTPUTS "${CADRUMO_PATH_BIN}/$<CONFIG>/${entrypoint}${CMAKE_EXECUTABLE_SUFFIX}")
endforeach()
set_property(SOURCE interpreter/windows/host.rc APPEND PROPERTY OBJECT_DEPENDS ${application_manifests})
# The Visual Studio generator ignores $<COMPILE_LANGUAGE:RC>; only RC compiles this source.
set_property(SOURCE interpreter/windows/host.rc APPEND PROPERTY COMPILE_DEFINITIONS
  "CADRUMO_DEV_PACKAGE_IDENTITY=$<CONFIG:Debug>")
foreach(target IN LISTS host_targets)
  target_include_directories(${target} PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/interpreter/windows")
  # Entrypoint hosts run from the native directory beside bundled DLLs; resolve their
  # load-time imports from System32 only (LOAD_LIBRARY_SEARCH_SYSTEM32).
  target_link_options(${target} PRIVATE /MANIFEST:NO /DEPENDENTLOADFLAG:0x800)
  add_custom_command(TARGET ${target} POST_BUILD
    COMMAND ${CADRUMO_HELPER} run --build "${PROJECT_BINARY_DIR}" -- "${CADRUMO_DEV_PYTHON}" -B -m dev.packaging.native.platforms.windows_manifest
      "$<TARGET_FILE:${target}>" "${process_manifest}"
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" VERBATIM)
endforeach()
target_compile_definitions(cadrumo_python_d PRIVATE CADRUMO_DEVELOPMENT=1)
target_compile_options(cadrumo_python_d PRIVATE /Od /Zi)
target_link_options(cadrumo_python_d PRIVATE /DEBUG)
add_library(cadrumo_python_bridge SHARED interpreter/windows/python.c)
cadrumo_describe_target(cadrumo_python_bridge GROUP native SUMMARY "compile the CPython ABI bridge DLL"
  OUTPUTS "${CADRUMO_PATH_BIN}/$<CONFIG>/${bridge_name}${CMAKE_SHARED_LIBRARY_SUFFIX}")
set_target_properties(cadrumo_python_bridge PROPERTIES OUTPUT_NAME "${bridge_name}")
# Debug the host against the shipped release CPython ABI and release CRT.
target_compile_options(cadrumo_python_bridge PRIVATE "$<$<CONFIG:Debug>:/U_DEBUG>")
target_include_directories(cadrumo_python_bridge PRIVATE "${CPYTHON_ROOT}/include")
target_link_libraries(cadrumo_python_bridge PRIVATE "${CPYTHON_ROOT}/libs/python313.lib")
add_dependencies(cadrumo_python_bridge python_sdk)
add_executable(platform_static_consumer platform/tests/consumer.c)
add_executable(platform_dll_consumer platform/tests/consumer.c)
cadrumo_describe_target(platform_static_consumer GROUP verification
  SUMMARY "compile the C consumer of the static platform library")
cadrumo_describe_target(platform_dll_consumer GROUP verification
  SUMMARY "compile the C consumer of the platform DLL")
include("${PROJECT_SOURCE_DIR}/native/cmake/CompilePolicy.cmake")
foreach(target ${host_targets} cadrumo_python_bridge platform_static_consumer platform_dll_consumer)
  cadrumo_compile_policy(${target})
  target_include_directories(${target} PRIVATE "${metadata_directory}" "${CONTRACT_DIR}"
    "${CMAKE_CURRENT_SOURCE_DIR}/platform/include")
  add_dependencies(${target} native_contract)
endforeach()
foreach(target ${host_targets} platform_static_consumer)
  target_link_libraries(${target} PRIVATE "${platform_static}" userenv ws2_32 ntdll bcrypt shell32 ole32 advapi32)
  add_dependencies(${target} rust_platform_static)
endforeach()
foreach(target ${host_targets} cadrumo_python_bridge)
  add_dependencies(${target} native_metadata native_interpreter_record)
  # Selects the build type in the shared build_metadata.h and in the version resources (RC too).
  target_compile_definitions(${target} PRIVATE "CADRUMO_BUILD_DEBUG=$<CONFIG:Debug>")
endforeach()
target_link_libraries(platform_dll_consumer PRIVATE "${platform_import}")
add_dependencies(platform_dll_consumer rust_platform_shared)
foreach(target platform_static_consumer platform_dll_consumer)
  target_compile_options(${target} PRIVATE /UNDEBUG)
endforeach()
if(BUILD_TESTING)
  foreach(linkage static dll)
    set(consumer_arguments --build "${PROJECT_BINARY_DIR}" --consumer "$<TARGET_FILE:platform_${linkage}_consumer>")
    if(linkage STREQUAL "dll")
      list(APPEND consumer_arguments --dll "${platform_dir}/cadrumo_platform.dll")
    endif()
    add_test(NAME platform.${linkage} COMMAND ${CADRUMO_HELPER} run --build "${PROJECT_BINARY_DIR}" --
      "${CADRUMO_DEV_PYTHON}" -B -m native.tests.platform_consumer ${consumer_arguments})
    set_tests_properties(platform.${linkage} PROPERTIES WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}")
  endforeach()
  add_test(NAME platform.rust COMMAND "${platform_consumer}")
  # Replays the generated storage-root vectors and probes the live Known Folder.
  add_test(NAME platform.resolver
    COMMAND ${platform_test_cargo} test --locked --lib --target-dir "${CADRUMO_PATH_CARGO}/platform-tests"
      --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/platform/Cargo.toml"
      --target "${CADRUMO_PIN_rust_target}" --profile "$<IF:$<CONFIG:Debug>,dev,release>")
  set_tests_properties(platform.resolver PROPERTIES WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" TIMEOUT 0)
endif()
