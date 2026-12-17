# The source half of the runtime closure identity.
#
# A release identity names exactly one committed revision. A build from a tree
# with uncommitted changes must never carry that name: dyld reuses an image
# that is already loaded under the same install name, so a plug-in built from a
# modified tree would silently run another plug-in's copy, or the other way
# round. A modified tree therefore adds a hash of its changes (tracked edits
# plus untracked files git does not ignore) to the identity.
#
# Configure computes the identity once, and every build checks it again before
# anything that carries it compiles. If the revision moved or the tree changed
# in any way since configure, clean or modified, the build stops and the next
# build reconfigures with a fresh identity, so one identity never names two
# different builds.
#
# Included by VellumMirror.cmake, and run as a script for the build-time check:
#   cmake -DVELLUM_SOURCE_DIR=<dir> -DVELLUM_PYTHON=<python3>
#         -DVELLUM_EXPECTED_SOURCE=<identity> -DVELLUM_RECONFIGURE_STAMP=<file>
#         -P VellumRuntimeSource.cmake

# Sets <out_var> to "source=<revision>" for a clean tree, or
# "source=<revision>|modified=<sha256>" for a tree with uncommitted changes.
# <python> is a Python 3 interpreter; it lists untracked files byte-safely.
function(vellum_runtime_source_identity source_dir python out_var)
    # Windows drops an environment variable whose value is empty when it starts
    # a build command, so GIT_CONFIG_COUNT=1 can arrive without its
    # GIT_CONFIG_VALUE_0 and git refuses to run. Git config handed in through the
    # environment cannot change what these read-only commands report.
    # Only a count that is not a number, or one whose KEY_n/VALUE_n entries are
    # not all present, is dropped; a complete set is left alone for git to read.
    if(DEFINED ENV{GIT_CONFIG_COUNT} AND NOT "$ENV{GIT_CONFIG_COUNT}" MATCHES "^[0-9]+$")
        unset(ENV{GIT_CONFIG_COUNT})
    endif()
    if(DEFINED ENV{GIT_CONFIG_COUNT} AND "$ENV{GIT_CONFIG_COUNT}" GREATER 0)
        math(EXPR last "$ENV{GIT_CONFIG_COUNT} - 1")
        foreach(index RANGE 0 ${last})
            if(NOT DEFINED ENV{GIT_CONFIG_KEY_${index}} OR NOT DEFINED ENV{GIT_CONFIG_VALUE_${index}})
                unset(ENV{GIT_CONFIG_COUNT})
                break()
            endif()
        endforeach()
    endif()
    execute_process(
        COMMAND git -C "${source_dir}" rev-parse HEAD
        OUTPUT_VARIABLE revision
        OUTPUT_STRIP_TRAILING_WHITESPACE
        RESULT_VARIABLE result)
    # CMake regular expressions have no {n,m} interval, so the length is checked apart.
    string(LENGTH "${revision}" length)
    if(NOT result EQUAL 0 OR NOT revision MATCHES "^[0-9a-fA-F]+$" OR
       length LESS 7 OR length GREATER 64)
        message(FATAL_ERROR "Vellum: runtime identity needs an authoritative source revision")
    endif()

    # Tracked changes, staged or not, against the revision.
    execute_process(
        COMMAND git -C "${source_dir}" diff HEAD --binary --no-ext-diff --no-color
        OUTPUT_VARIABLE tracked
        RESULT_VARIABLE result)
    if(NOT result EQUAL 0)
        message(FATAL_ERROR "Vellum: runtime identity could not read the source tree's changes")
    endif()
    # Untracked files git does not ignore, by path and content.
    execute_process(
        COMMAND "${python}" -I
                "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/runtime_source_untracked.py" "${source_dir}"
        OUTPUT_VARIABLE untracked
        OUTPUT_STRIP_TRAILING_WHITESPACE
        RESULT_VARIABLE result)
    if(NOT result EQUAL 0)
        message(FATAL_ERROR "Vellum: runtime identity could not list untracked files")
    endif()

    if(tracked STREQUAL "" AND untracked STREQUAL "")
        set(${out_var} "source=${revision}" PARENT_SCOPE)
    else()
        string(SHA256 modified "tracked:${tracked}untracked:${untracked}")
        set(${out_var} "source=${revision}|modified=${modified}" PARENT_SCOPE)
    endif()
endfunction()

# Computes the identity of <source_dir> into <out_var> and arranges for every
# build to check it: a reconfigure stamp that is a configure dependency of the
# calling directory, and the vellum-runtime-source-check target, which fails
# and touches the stamp when the tree no longer matches. Targets that carry
# the identity must be passed to vellum_runtime_source_checked().
function(vellum_runtime_source_track source_dir python out_var)
    vellum_runtime_source_identity("${source_dir}" "${python}" identity)
    set(stamp "${CMAKE_BINARY_DIR}/vellum-runtime-source.reconfigure")
    if(NOT EXISTS "${stamp}")
        file(TOUCH "${stamp}")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${stamp}")
    add_custom_target(vellum-runtime-source-check ALL
        COMMAND "${CMAKE_COMMAND}"
            "-DVELLUM_SOURCE_DIR=${source_dir}"
            "-DVELLUM_PYTHON=${python}"
            "-DVELLUM_EXPECTED_SOURCE=${identity}"
            "-DVELLUM_RECONFIGURE_STAMP=${stamp}"
            -P "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/VellumRuntimeSource.cmake"
        COMMENT "Checking the source tree still matches the runtime identity"
        VERBATIM)
    set(${out_var} "${identity}" PARENT_SCOPE)
endfunction()

# Makes <target> wait for the source check, so nothing that carries the
# identity compiles from a tree the identity no longer names. An alias is
# resolved to its target; an imported target has no build step to order.
function(vellum_runtime_source_checked target)
    if(NOT TARGET vellum-runtime-source-check)
        message(FATAL_ERROR "Vellum: call vellum_runtime_source_track() before checking ${target}")
    endif()
    get_target_property(aliased "${target}" ALIASED_TARGET)
    if(aliased)
        set(target "${aliased}")
    endif()
    get_target_property(imported "${target}" IMPORTED)
    if(imported)
        message(FATAL_ERROR "Vellum: ${target} is imported and cannot wait for the source check")
    endif()
    add_dependencies("${target}" vellum-runtime-source-check)
endfunction()

if(CMAKE_SCRIPT_MODE_FILE STREQUAL CMAKE_CURRENT_LIST_FILE)
    if(NOT DEFINED VELLUM_SOURCE_DIR OR NOT DEFINED VELLUM_EXPECTED_SOURCE OR
       NOT DEFINED VELLUM_PYTHON)
        message(FATAL_ERROR
            "VellumRuntimeSource.cmake needs VELLUM_SOURCE_DIR, VELLUM_PYTHON and VELLUM_EXPECTED_SOURCE")
    endif()
    vellum_runtime_source_identity("${VELLUM_SOURCE_DIR}" "${VELLUM_PYTHON}" current)
    if(DEFINED VELLUM_PRINT_SOURCE)
        message("${current}")
    elseif(NOT current STREQUAL VELLUM_EXPECTED_SOURCE)
        if(DEFINED VELLUM_RECONFIGURE_STAMP)
            file(TOUCH "${VELLUM_RECONFIGURE_STAMP}")
        endif()
        message(FATAL_ERROR
            "Vellum: the source tree changed since configure (configured "
            "${VELLUM_EXPECTED_SOURCE}, now ${current}). The runtime identity "
            "would name other code; build again to reconfigure.")
    endif()
endif()
