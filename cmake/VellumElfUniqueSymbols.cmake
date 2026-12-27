# GCC marks the static variables of inline functions and templates
# STB_GNU_UNIQUE. The loader then keeps one copy per process, even for libraries
# opened with RTLD_LOCAL: two plug-ins with different Vellum versions in one
# host would share variables, and the first one's libraries would never unload.
# Clang does not use this marking.
if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
    add_compile_options("$<$<COMPILE_LANGUAGE:CXX>:-fno-gnu-unique>")
endif()

function(_vellum_shared_libraries out_var directory)
    set(_found)
    get_property(_targets DIRECTORY "${directory}" PROPERTY BUILDSYSTEM_TARGETS)
    foreach(_target IN LISTS _targets)
        get_target_property(_type "${_target}" TYPE)
        if(_type STREQUAL "SHARED_LIBRARY")
            list(APPEND _found "${_target}")
        endif()
    endforeach()
    get_property(_directories DIRECTORY "${directory}" PROPERTY SUBDIRECTORIES)
    foreach(_directory IN LISTS _directories)
        _vellum_shared_libraries(_nested "${_directory}")
        list(APPEND _found ${_nested})
    endforeach()
    set(${out_var} "${_found}" PARENT_SCOPE)
endfunction()

# Reads every shared library of this build back. Call it once all of them exist.
function(vellum_test_elf_unique_symbols)
    get_filename_component(_source "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/.." ABSOLUTE)
    _vellum_shared_libraries(_libraries "${_source}")
    if(NOT _libraries)
        return()
    endif()
    set(_files)
    foreach(_library IN LISTS _libraries)
        list(APPEND _files "$<TARGET_FILE:${_library}>")
    endforeach()
    set(_check "${Python3_EXECUTABLE}" -I "${_source}/tools/mirror/check_elf_unique.py")
    add_test(NAME vellum.linux-unique-symbols COMMAND ${_check} ${_files})
    if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
        # The control: the same check refuses a library built without the option.
        add_library(vellum-elf-unique-control SHARED
            "${_source}/tools/mirror/fixtures/elf_unique_control.cpp")
        target_compile_options(vellum-elf-unique-control PRIVATE -fgnu-unique)
        add_test(NAME vellum.linux-unique-symbols-control
            COMMAND ${_check} "$<TARGET_FILE:vellum-elf-unique-control>")
        # The checker exits 1 here. CTest ignores the exit status once PASS_REGULAR_EXPRESSION is set;
        # WILL_FAIL would invert the match and fail this test.
        set_tests_properties(vellum.linux-unique-symbols-control PROPERTIES
            PASS_REGULAR_EXPRESSION "planted_unique.*shared across the process")
    endif()
endfunction()
