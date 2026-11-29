include_guard(GLOBAL)
include("${CMAKE_CURRENT_LIST_DIR}/BuildLog.cmake")
# A development stage refresh brings stage/<Config>/app up to date from the current
# sources without the package's slow side: it stages the documentation an earlier
# build of this tree left instead of rebuilding it, builds the frontend bundle with a
# type check of the product sources alone instead of seeding the window projections,
# and builds neither the installation kit nor the delivery checks. -DCADRUMO_STAGE_REFRESH=ON
# requests it for the one configure that passes it: the request is removed from the
# cache when it is read, so the next configure without it generates the complete graph
# again. The package manifest of a refreshed stage says so, and every package,
# installer and verification target refuses the tree while it is configured this way.

# Read and clear the request. The root project calls this before its first check that can
# fail, because CMake saves the cache of a failed configure: a request still cached there
# would put the next plain configure in refresh mode.
function(cadrumo_stage_refresh_request output)
  set(requested OFF)
  if(DEFINED CACHE{CADRUMO_STAGE_REFRESH})
    set(requested "$CACHE{CADRUMO_STAGE_REFRESH}")
    unset(CADRUMO_STAGE_REFRESH CACHE)
  endif()
  if(requested)
    set(${output} ON PARENT_SCOPE)
  else()
    set(${output} OFF PARENT_SCOPE)
  endif()
endfunction()

# Refuse a taken request where a refreshed stage could become a release, once the build
# stamp and payload selection are known.
function(cadrumo_stage_refresh_validate)
  if(NOT CADRUMO_STAGE_REFRESH_ACTIVE)
    return()
  endif()
  foreach(field NUMBER ID DATE)
    if(NOT "${CADRUMO_BUILD_${field}}" STREQUAL "")
      message(FATAL_ERROR "A stage refresh cannot carry the frozen release stamp CADRUMO_BUILD_${field}: "
        "a refreshed stage is never a release. Configure without CADRUMO_STAGE_REFRESH to build the release.")
    endif()
  endforeach()
  if(DEFINED CADRUMO_CONFIGURE_PAYLOAD AND NOT CADRUMO_CONFIGURE_PAYLOAD)
    message(FATAL_ERROR "A stage refresh needs the payload targets, which CADRUMO_CONFIGURE_PAYLOAD=OFF leaves out.")
  endif()
  cadrumo_build_fact("Stage refresh" "requested for this configure only; package, installer and verification targets refuse this tree")
endfunction()

# The documentation the payload assembly depends on and the arguments it passes.
# A refresh stages the earlier documentation build of this tree as it stands and
# refuses at configure time when there is none, rather than paying for a new build.
function(cadrumo_stage_refresh_user_docs dependencies arguments)
  set(selected_dependencies)
  set(selected_arguments)
  if(CADRUMO_STAGE_REFRESH_ACTIVE)
    list(APPEND selected_arguments --stage-refresh)
  endif()
  if(CADRUMO_PACKAGE_USER_DOCS AND CADRUMO_STAGE_REFRESH_ACTIVE)
    if(NOT EXISTS "${CADRUMO_PATH_USER_DOCS_STAGE}/ready")
      message(FATAL_ERROR "A stage refresh stages the documentation of an earlier build of this tree, and "
        "${CADRUMO_PATH_USER_DOCS_STAGE} holds none. Build the user_docs target once (just build-native <Configuration> "
        "user_docs), or configure with -DCADRUMO_PACKAGE_USER_DOCS=OFF, then refresh again.")
    endif()
    cadrumo_build_fact("User documentation"
      "staged from the earlier documentation build in this tree, not rebuilt (stage refresh)")
  elseif(CADRUMO_PACKAGE_USER_DOCS)
    set(selected_dependencies user_docs "${CADRUMO_PATH_USER_DOCS_STAGE}/ready")
    cadrumo_build_fact("User documentation" "bundled in the package (CADRUMO_PACKAGE_USER_DOCS=ON)")
  else()
    list(APPEND selected_arguments --without-user-docs)
    cadrumo_build_fact("User documentation"
      "not bundled; the package manifest states it (CADRUMO_PACKAGE_USER_DOCS=OFF)")
  endif()
  set(${dependencies} ${selected_dependencies} PARENT_SCOPE)
  set(${arguments} ${selected_arguments} PARENT_SCOPE)
endfunction()

# A package, installer or verification target: add_custom_target(<name> <arguments>) as
# given, or, in a tree configured for a stage refresh, a target that builds nothing and fails.
function(cadrumo_package_target name)
  if(NOT CADRUMO_STAGE_REFRESH_ACTIVE)
    # Forward each argument as given, empty or holding a semicolon, as one bracket argument.
    set(call "add_custom_target(")
    math(EXPR last "${ARGC} - 1")
    foreach(index RANGE 0 ${last})
      set(argument "${ARGV${index}}")
      set(delimiter "=")
      while("${argument}" MATCHES "]${delimiter}]")
        string(APPEND delimiter "=")
      endwhile()
      string(APPEND call " [${delimiter}[${argument}]${delimiter}]")
    endforeach()
    cmake_language(EVAL CODE "${call})")
    return()
  endif()
  set(all)
  if(ARGC GREATER 1 AND ARGV1 STREQUAL "ALL")
    set(all ALL)
  endif()
  add_custom_target(${name} ${all}
    COMMAND "${CMAKE_COMMAND}" -E echo "${name} refuses this build tree: it is configured for a development stage"
      "refresh, whose stage no package, installer or verification accepts. Configure it again without"
      "CADRUMO_STAGE_REFRESH (every other native recipe does) and build ${name}."
    COMMAND "${CMAKE_COMMAND}" -E false
    VERBATIM)
endfunction()

# add_dependencies for a target defined by cadrumo_package_target: a refusing target waits for nothing.
function(cadrumo_package_dependencies target)
  if(NOT CADRUMO_STAGE_REFRESH_ACTIVE)
    add_dependencies(${target} ${ARGN})
  endif()
endfunction()

# Refuse a payload whose package manifest states that a stage refresh assembled it.
function(cadrumo_refuse_refreshed_payload manifest_path consumer)
  cmake_parse_arguments(PARSE_ARGV 2 REFUSE "" "" "REMOVE")
  file(READ "${manifest_path}" manifest)
  string(JSON refresh ERROR_VARIABLE unrefreshed GET "${manifest}" stage_refresh)
  if(NOT unrefreshed)
    # An output the consumer already wrote from the payload is removed rather than left behind.
    if(REFUSE_REMOVE)
      file(REMOVE ${REFUSE_REMOVE})
    endif()
    message(FATAL_ERROR "${consumer} refuses ${manifest_path}: a development stage refresh assembled that payload. "
      "Configure the source build without CADRUMO_STAGE_REFRESH and build it again.")
  endif()
endfunction()

# The CTest cases that assert the staged package: the bundle checks and the application
# package check, as verify-app-distro selects them.
set(CADRUMO_STAGE_TESTS "^(bundle[.]|application[.]package$)")

# In a refreshed tree, make every stage test require a fixture whose setup fails, so a
# bare or filtered ctest run cannot report a refreshed stage as a passing delivery.
function(cadrumo_stage_refresh_refuse_tests)
  if(NOT CADRUMO_STAGE_REFRESH_ACTIVE)
    return()
  endif()
  set(generated "${PROJECT_BINARY_DIR}/generated")
  if(DEFINED CADRUMO_PATH_GENERATED)
    set(generated "${CADRUMO_PATH_GENERATED}")
  endif()
  set(script "${generated}/stage-refresh-refusal.cmake")
  file(WRITE "${script}" "message(FATAL_ERROR \"This build tree is configured for a development stage refresh, "
    "whose stage no package test accepts. Configure it again without CADRUMO_STAGE_REFRESH, build the bundle, "
    "then run the tests.\")\n")
  add_test(NAME stage-refresh.refused COMMAND "${CMAKE_COMMAND}" -P "${script}")
  set_tests_properties(stage-refresh.refused PROPERTIES FIXTURES_SETUP stage_refresh_refused)
  cmake_language(DEFER DIRECTORY "${CMAKE_SOURCE_DIR}" CALL _cadrumo_stage_refresh_require_refusal "${CMAKE_SOURCE_DIR}")
endfunction()

function(_cadrumo_stage_refresh_require_refusal directory)
  get_property(tests DIRECTORY "${directory}" PROPERTY TESTS)
  foreach(test IN LISTS tests)
    if(test MATCHES "${CADRUMO_STAGE_TESTS}")
      set_property(TEST "${test}" DIRECTORY "${directory}" APPEND PROPERTY FIXTURES_REQUIRED stage_refresh_refused)
    endif()
  endforeach()
  get_property(children DIRECTORY "${directory}" PROPERTY SUBDIRECTORIES)
  foreach(child IN LISTS children)
    _cadrumo_stage_refresh_require_refusal("${child}")
  endforeach()
endfunction()
