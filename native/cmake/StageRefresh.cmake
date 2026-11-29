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

# Read and clear the request, refusing it where a refreshed stage could become a release.
function(cadrumo_stage_refresh_request output)
  set(requested OFF)
  if(DEFINED CACHE{CADRUMO_STAGE_REFRESH})
    set(requested "$CACHE{CADRUMO_STAGE_REFRESH}")
    unset(CADRUMO_STAGE_REFRESH CACHE)
  endif()
  if(NOT requested)
    set(${output} OFF PARENT_SCOPE)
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
  set(${output} ON PARENT_SCOPE)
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
  file(READ "${manifest_path}" manifest)
  string(JSON refresh ERROR_VARIABLE unrefreshed GET "${manifest}" stage_refresh)
  if(NOT unrefreshed)
    message(FATAL_ERROR "${consumer} refuses ${manifest_path}: a development stage refresh assembled that payload. "
      "Configure the source build without CADRUMO_STAGE_REFRESH and build it again.")
  endif()
endfunction()
