# Gives every registered test exactly one of three class labels, read from
# scripts/ctest_classes.json:
#
#   pr-fast  no GPU adapter, finishes quickly; the pull-request lane runs
#            `ctest -L pr-fast`
#   gpu      needs a GPU adapter (or Dawn) and runs with the GPU proof
#   slow     needs no adapter but takes long enough to run with the GPU proof
#
# A test that is registered and missing from the file, or listed under two
# classes, fails the configure, so a new test cannot silently fall outside
# every lane. With VELLUM_UNLISTED_TEST_POLICY=gpu in the environment (merge
# groups and main) an unlisted test runs as gpu with a warning instead of
# failing, so a test added by another pull request cannot break the queue.
# The class is appended to any label the test already carries.
#
# Without the manifest, or with a manifest that lists no test, the module does
# nothing: no test is labelled and none is enforced. The rule ships before its
# data, and the cheap pull-request lane stays off until a manifest exists.

set(_vellum_test_classes pr-fast gpu slow)

function(_vellum_collect_directories directory out_var)
    set(_all "${directory}")
    get_property(_children DIRECTORY "${directory}" PROPERTY SUBDIRECTORIES)
    foreach(_child IN LISTS _children)
        _vellum_collect_directories("${_child}" _nested)
        list(APPEND _all ${_nested})
    endforeach()
    set(${out_var} "${_all}" PARENT_SCOPE)
endfunction()

# vellum_apply_test_classes(<manifest>)
# Call once, after the last add_subdirectory(), from Vellum's top-level directory.
function(vellum_apply_test_classes manifest)
    # Vellum tests disabled: nothing of ours is registered, so nothing to label.
    if(DEFINED VELLUM_BUILD_TESTS AND NOT VELLUM_BUILD_TESTS)
        return()
    endif()
    # The project still supports CMake 3.24; set_property(TEST ... DIRECTORY)
    # needs 3.28, so older versions skip labelling instead of failing configure.
    # VELLUM_TEST_CLASSES_CMAKE_VERSION overrides the version for the regression test.
    if(NOT DEFINED VELLUM_TEST_CLASSES_CMAKE_VERSION)
        set(VELLUM_TEST_CLASSES_CMAKE_VERSION "${CMAKE_VERSION}")
    endif()
    if(VELLUM_TEST_CLASSES_CMAKE_VERSION VERSION_LESS 3.28)
        message(STATUS
            "Vellum test class labels skipped: CMake ${VELLUM_TEST_CLASSES_CMAKE_VERSION} < 3.28")
        return()
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${manifest}")
    if(NOT EXISTS "${manifest}")
        message(STATUS "Vellum test class labels skipped: no ${manifest}")
        return()
    endif()
    file(READ "${manifest}" _json)
    set(_listed 0)
    foreach(_class IN LISTS _vellum_test_classes)
        string(JSON _count ERROR_VARIABLE _error LENGTH "${_json}" classes "${_class}")
        if(NOT _error AND _count GREATER 0)
            math(EXPR _listed "${_listed} + ${_count}")
        endif()
    endforeach()
    if(_listed EQUAL 0)
        message(STATUS "Vellum test class labels skipped: ${manifest} lists no test")
        return()
    endif()
    foreach(_class IN LISTS _vellum_test_classes)
        string(JSON _count LENGTH "${_json}" classes "${_class}")
        set(_names_${_class} "")
        if(_count GREATER 0)
            math(EXPR _last "${_count} - 1")
            foreach(_index RANGE ${_last})
                string(JSON _name GET "${_json}" classes "${_class}" ${_index})
                list(APPEND _names_${_class} "${_name}")
            endforeach()
        endif()
    endforeach()

    # Only Vellum's own subtree: an embedding project's tests are not ours.
    _vellum_collect_directories("${CMAKE_CURRENT_SOURCE_DIR}" _directories)
    set(_problems "")
    foreach(_directory IN LISTS _directories)
        get_property(_tests DIRECTORY "${_directory}" PROPERTY TESTS)
        foreach(_test IN LISTS _tests)
            set(_found "")
            foreach(_class IN LISTS _vellum_test_classes)
                if(_test IN_LIST _names_${_class})
                    list(APPEND _found "${_class}")
                endif()
            endforeach()
            list(LENGTH _found _found_count)
            if(_found_count EQUAL 1)
                set_property(TEST "${_test}" DIRECTORY "${_directory}"
                    APPEND PROPERTY LABELS "${_found}")
            elseif(_found_count EQUAL 0)
                if("$ENV{VELLUM_UNLISTED_TEST_POLICY}" STREQUAL "gpu")
                    message(WARNING
                        "UNLISTED TEST ${_test} is not in ${manifest}; running it as gpu. "
                        "Add it to scripts/ctest_classes.json.")
                    set_property(TEST "${_test}" DIRECTORY "${_directory}"
                        APPEND PROPERTY LABELS gpu)
                else()
                    list(APPEND _problems "  ${_test}: not in ${manifest}")
                endif()
            else()
                list(JOIN _found "," _joined)
                list(APPEND _problems "  ${_test}: listed under more than one class (${_joined})")
            endif()
        endforeach()
    endforeach()
    if(_problems)
        list(JOIN _problems "\n" _report)
        message(FATAL_ERROR
            "Every test needs exactly one of pr-fast, gpu or slow in "
            "scripts/ctest_classes.json:\n${_report}")
    endif()
endfunction()

# ctest runs every registered test with VELLUM_TEST_OFFSCREEN=1, so window hosts
# and test fixtures that follow platform/test_visibility.hpp never put a window
# on the screen. A person watching a run sets VELLUM_TEST_SHOW_WINDOWS=1, which
# the helpers honour over it.
#
# CMake 3.28 and newer set it as a property of each registered test, appended to
# any ENVIRONMENT the test already has. The project still supports CMake 3.24,
# where set_property(TEST ... DIRECTORY) does not exist, so older versions
# generate an include file that the top directory's CTestTestfile runs when ctest
# loads its tests: it exports the variable into ctest's own environment, which
# every test process inherits, without replacing a test's ENVIRONMENT property.
# VELLUM_TEST_OFFSCREEN_CMAKE_VERSION overrides the version for the regression test.
function(vellum_apply_test_offscreen)
    if(DEFINED VELLUM_BUILD_TESTS AND NOT VELLUM_BUILD_TESTS)
        return()
    endif()
    if(NOT DEFINED VELLUM_TEST_OFFSCREEN_CMAKE_VERSION)
        set(VELLUM_TEST_OFFSCREEN_CMAKE_VERSION "${CMAKE_VERSION}")
    endif()
    if(VELLUM_TEST_OFFSCREEN_CMAKE_VERSION VERSION_GREATER_EQUAL 3.28)
        _vellum_collect_directories("${CMAKE_CURRENT_SOURCE_DIR}" _directories)
        foreach(_directory IN LISTS _directories)
            get_property(_tests DIRECTORY "${_directory}" PROPERTY TESTS)
            foreach(_test IN LISTS _tests)
                set_property(TEST "${_test}" DIRECTORY "${_directory}"
                    APPEND PROPERTY ENVIRONMENT "VELLUM_TEST_OFFSCREEN=1")
            endforeach()
        endforeach()
    else()
        set(_include "${CMAKE_CURRENT_BINARY_DIR}/vellum_test_offscreen.cmake")
        file(WRITE "${_include}"
            "if(NOT DEFINED ENV{VELLUM_TEST_OFFSCREEN})\n"
            "    set(ENV{VELLUM_TEST_OFFSCREEN} 1)\n"
            "endif()\n")
        set_property(DIRECTORY APPEND PROPERTY TEST_INCLUDE_FILES "${_include}")
    endif()
endfunction()
