# The source half of the runtime closure identity.
#
# A release identity names exactly one committed revision. A build from a tree
# with uncommitted changes must never carry that name: dyld reuses an image
# that is already loaded under the same install name, so a plug-in built from a
# modified tree would silently run another plug-in's copy, or the other way
# round. A modified tree therefore adds a hash of its changes (tracked edits
# plus untracked files git does not ignore) to the identity.
#
# Configure computes the identity once. A clean configure is checked again at
# build time: if the revision moved or the tree became modified, the build
# stops and the next build reconfigures, so a clean identity is never stamped
# on other code. A configure that is already modified skips that check; its
# identity can never equal a release one.
#
# Included by VellumMirror.cmake, and run as a script for the build-time check:
#   cmake -DVELLUM_SOURCE_DIR=<dir> -DVELLUM_EXPECTED_SOURCE=<identity>
#         -DVELLUM_RECONFIGURE_STAMP=<file> -P VellumRuntimeSource.cmake

# Sets <out_var> to "source=<revision>" for a clean tree, or
# "source=<revision>|modified=<sha256>" for a tree with uncommitted changes.
function(vellum_runtime_source_identity source_dir out_var)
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
    # Untracked files git does not ignore, by name and content.
    execute_process(
        COMMAND git -C "${source_dir}" -c core.quotePath=false
                ls-files --others --exclude-standard
        OUTPUT_VARIABLE names
        OUTPUT_STRIP_TRAILING_WHITESPACE
        RESULT_VARIABLE result)
    if(NOT result EQUAL 0)
        message(FATAL_ERROR "Vellum: runtime identity could not list untracked files")
    endif()
    set(untracked "")
    if(NOT names STREQUAL "")
        string(REPLACE "\n" ";" names "${names}")
        list(SORT names)
        foreach(name IN LISTS names)
            if(EXISTS "${source_dir}/${name}" AND NOT IS_DIRECTORY "${source_dir}/${name}")
                file(SHA256 "${source_dir}/${name}" content)
            else()
                set(content "unreadable")
            endif()
            string(APPEND untracked "${name}=${content}\n")
        endforeach()
    endif()

    if(tracked STREQUAL "" AND untracked STREQUAL "")
        set(${out_var} "source=${revision}" PARENT_SCOPE)
    else()
        string(SHA256 modified "tracked:${tracked}untracked:${untracked}")
        set(${out_var} "source=${revision}|modified=${modified}" PARENT_SCOPE)
    endif()
endfunction()

if(CMAKE_SCRIPT_MODE_FILE STREQUAL CMAKE_CURRENT_LIST_FILE)
    if(NOT DEFINED VELLUM_SOURCE_DIR OR NOT DEFINED VELLUM_EXPECTED_SOURCE)
        message(FATAL_ERROR "VellumRuntimeSource.cmake needs VELLUM_SOURCE_DIR and VELLUM_EXPECTED_SOURCE")
    endif()
    vellum_runtime_source_identity("${VELLUM_SOURCE_DIR}" current)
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
