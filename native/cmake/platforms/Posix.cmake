# The shared owner supplies target pins and exact SDK paths; no find_package(Python).
string(JSON sdk_include GET "${package_layout}" sdk include)
string(JSON sdk_library GET "${package_layout}" sdk link_library)
string(JSON entrypoint_suffix GET "${package_layout}" entrypoint_suffix)
if(NOT entrypoint_suffix STREQUAL "")
  message(FATAL_ERROR "POSIX entrypoints must have no executable suffix")
endif()
# The root project resolved a target-capable Rust toolchain at or above its floor.
set(CADRUMO_ENTRYPOINTS)
string(JSON entrypoint_count LENGTH "${package_layout}" entrypoints)
if(entrypoint_count GREATER 0)
  math(EXPR entrypoint_last "${entrypoint_count} - 1")
  foreach(index RANGE ${entrypoint_last})
    string(JSON entrypoint MEMBER "${package_layout}" entrypoints ${index})
    list(APPEND CADRUMO_ENTRYPOINTS "${entrypoint}")
  endforeach()
endif()
# The build identity outputs are per configuration (generated/<Config>/), so configurations
# built at once from different sources never compile each other's interpreter identity.
set(metadata_identity "${CADRUMO_BUILD_IDENTITY_DIR}/$<CONFIG>/interpreter.json")
set(metadata_directory "${CONTRACT_DIR}/$<CONFIG>")
cadrumo_cached_command(metadata_command native_metadata
  INPUTS ${metadata_inputs} "${CONTRACT_DIR}/identity.json" "${metadata_identity}"
  OUTPUTS "${CONTRACT_DIR}/build_layout.h" "${metadata_directory}/build_metadata.h" "${metadata_directory}/build.json")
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
    "${metadata_directory}/build.json"
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
# The interpreter fingerprint covers the generated contract the hosts compile in.
add_dependencies(native_metadata native_contract)
# Only the hosts and the bridge, which the stage ships, open the interpreter's build record.
cadrumo_build_step(step_comment native_interpreter_record GROUP contract
  SUMMARY "open the interpreter hosts' build record before they compile")
cadrumo_identity_command(interpreter_record interpreter)
add_custom_target(native_interpreter_record
  ${interpreter_record}
  WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" COMMENT "${step_comment}" VERBATIM)
add_dependencies(native_interpreter_record native_metadata)

set(rust_profile "$<IF:$<CONFIG:Debug>,debug,release>")
string(TOUPPER "${CADRUMO_PIN_rust_target}" cargo_target)
string(REPLACE "-" "_" cargo_target "${cargo_target}")
set(linker_variable "CARGO_TARGET_${cargo_target}_LINKER")
set(CADRUMO_RUST_ENVIRONMENT_NAMES "${linker_variable}" RUSTFLAGS)
set(CADRUMO_RUST_ENV_RUSTFLAGS "${CADRUMO_RUST_RELEASE_REMAP}")
include("${CMAKE_CURRENT_LIST_DIR}/RustLinker.cmake")
cadrumo_posix_rust_linker(rust_linker)
set("CADRUMO_RUST_ENV_${linker_variable}" "${rust_linker}")
if(APPLE)
  list(APPEND CADRUMO_RUST_ENVIRONMENT_NAMES MACOSX_DEPLOYMENT_TARGET)
  set(CADRUMO_RUST_ENV_MACOSX_DEPLOYMENT_TARGET "${CMAKE_OSX_DEPLOYMENT_TARGET}")
endif()
cadrumo_cargo_command(platform_cargo --env "CADRUMO_CONTRACT_RS=${CONTRACT_DIR}/contract.rs"
  --env "CADRUMO_CONTRACT_VECTORS_RS=${CONTRACT_DIR}/contract_vectors.rs")
set(platform_dir "${CADRUMO_CARGO_COMPONENTS_DIR}/${CADRUMO_PIN_rust_target}/${rust_profile}")
set(platform_static "${platform_dir}/libcadrumo_platform.a")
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
  SUMMARY "compile the Rust platform library as a shared library"
  OUTPUTS "${platform_dir}/${CMAKE_SHARED_LIBRARY_PREFIX}cadrumo_platform${CMAKE_SHARED_LIBRARY_SUFFIX}")
add_custom_target(rust_platform_shared
  COMMAND ${platform_cargo} rustc --locked --lib --crate-type cdylib
    --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/platform/Cargo.toml"
    --target "${CADRUMO_PIN_rust_target}" --profile "$<IF:$<CONFIG:Debug>,dev,release>"
  BYPRODUCTS "${platform_dir}/${CMAKE_SHARED_LIBRARY_PREFIX}cadrumo_platform${CMAKE_SHARED_LIBRARY_SUFFIX}"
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
set(CMAKE_LIBRARY_OUTPUT_DIRECTORY "${CADRUMO_PATH_BIN}/$<CONFIG>")
set(CMAKE_ARCHIVE_OUTPUT_DIRECTORY "${CADRUMO_PATH_LIB}/$<CONFIG>")
add_executable(cadrumo_python interpreter/posix/host.c)
set_target_properties(cadrumo_python PROPERTIES OUTPUT_NAME "${production_name}")
add_executable(cadrumo_python_d EXCLUDE_FROM_ALL interpreter/posix/host.c)
set_target_properties(cadrumo_python_d PROPERTIES OUTPUT_NAME "${development_name}")
target_compile_definitions(cadrumo_python_d PRIVATE CADRUMO_DEVELOPMENT=1)
set(CADRUMO_ENTRYPOINT_TARGETS)
foreach(entrypoint IN LISTS CADRUMO_ENTRYPOINTS)
  string(MAKE_C_IDENTIFIER "cadrumo_entrypoint_${entrypoint}" target)
  add_executable(${target} interpreter/posix/host.c)
  set_target_properties(${target} PROPERTIES OUTPUT_NAME "${entrypoint}")
  target_compile_definitions(${target} PRIVATE "CADRUMO_ENTRYPOINT=\"${entrypoint}\"")
  if(entrypoint STREQUAL "cadrumo-agent-service")
    target_compile_definitions(${target} PRIVATE "CADRUMO_FIXED_MODULE=\"cadrumo_agent_service.bootstrap\"")
  elseif(entrypoint STREQUAL "cadrumo-mcp-door")
    target_compile_definitions(${target} PRIVATE "CADRUMO_FIXED_MODULE=\"cadrumo_mcp.mcp.main\"")
  endif()
  list(APPEND CADRUMO_ENTRYPOINT_TARGETS ${target})
endforeach()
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
  string(MAKE_C_IDENTIFIER "cadrumo_bundled_${bundled_image}" target)
  add_executable(${target} interpreter/posix/host.c)
  set_target_properties(${target} PROPERTIES OUTPUT_NAME "${bundled_image}")
  target_compile_definitions(${target} PRIVATE "CADRUMO_BUNDLED_IMAGE=\"${bundled_image}\"")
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
add_library(cadrumo_python_bridge SHARED interpreter/python.c)
cadrumo_describe_target(cadrumo_python_bridge GROUP native SUMMARY "compile the CPython ABI bridge library"
  OUTPUTS "${CADRUMO_PATH_BIN}/$<CONFIG>/${bridge_name}${CMAKE_SHARED_LIBRARY_SUFFIX}")
set_target_properties(cadrumo_python_bridge PROPERTIES PREFIX "" OUTPUT_NAME "${bridge_name}"
  BUILD_WITH_INSTALL_RPATH YES INSTALL_RPATH "$ORIGIN")
if(APPLE)
  set_target_properties(cadrumo_python_bridge PROPERTIES INSTALL_RPATH "@loader_path")
  target_link_options(cadrumo_python_bridge PRIVATE "LINKER:-headerpad_max_install_names")
endif()
target_include_directories(cadrumo_python_bridge PRIVATE "${CPYTHON_ROOT}/${sdk_include}")
target_link_libraries(cadrumo_python_bridge PRIVATE "${CPYTHON_ROOT}/${sdk_library}")
add_dependencies(cadrumo_python_bridge python_sdk)
include("${PROJECT_SOURCE_DIR}/native/cmake/CompilePolicy.cmake")
foreach(target ${host_targets} cadrumo_python_bridge)
  cadrumo_compile_policy(${target})
  target_include_directories(${target} PRIVATE "${metadata_directory}" "${CONTRACT_DIR}"
    "${CMAKE_CURRENT_SOURCE_DIR}/platform/include")
  add_dependencies(${target} native_contract native_metadata native_interpreter_record)
  # Selects the build type in the shared build_metadata.h.
  target_compile_definitions(${target} PRIVATE "CADRUMO_BUILD_DEBUG=$<CONFIG:Debug>")
endforeach()
foreach(target ${host_targets})
  target_link_libraries(${target} PRIVATE "${platform_static}" ${CMAKE_DL_LIBS} pthread m)
  # Each interpreter entry needs the bridge at runtime. Ninja also emits an alias
  # for OUTPUT_NAME (python), which can take precedence over the aggregate target.
  add_dependencies(${target} rust_platform_static cadrumo_python_bridge)
  if(APPLE)
    target_link_options(${target} PRIVATE "LINKER:-headerpad_max_install_names")
  endif()
endforeach()
if(BUILD_TESTING)
  add_test(NAME platform.linker_contract COMMAND "${CMAKE_COMMAND}"
    "-DTEST_OUTPUT_DIR=${CMAKE_CURRENT_BINARY_DIR}/linker-contract"
    -P "${CMAKE_CURRENT_LIST_DIR}/tests/RustLinker.cmake")
  add_executable(platform_invocation_test interpreter/posix/tests/invocation.c)
  cadrumo_describe_target(platform_invocation_test GROUP verification
    SUMMARY "compile the interpreter host launch-profile test")
  cadrumo_compile_policy(platform_invocation_test)
  target_compile_options(platform_invocation_test PRIVATE -UNDEBUG)
  target_include_directories(platform_invocation_test PRIVATE "${CONTRACT_DIR}" "${CMAKE_CURRENT_SOURCE_DIR}/platform/include")
  target_link_libraries(platform_invocation_test PRIVATE "${platform_static}" ${CMAKE_DL_LIBS} pthread m)
  add_dependencies(platform_invocation_test rust_platform_static native_contract)
  add_test(NAME platform.invocation COMMAND platform_invocation_test)
  add_test(NAME platform.resolver COMMAND ${platform_test_cargo} test --locked --lib
    --target-dir "${CADRUMO_PATH_CARGO}/platform-tests"
    --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/platform/Cargo.toml"
    --target "${CADRUMO_PIN_rust_target}" --profile "$<IF:$<CONFIG:Debug>,dev,release>")
  set_tests_properties(platform.resolver PROPERTIES WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" TIMEOUT 0)
endif()
