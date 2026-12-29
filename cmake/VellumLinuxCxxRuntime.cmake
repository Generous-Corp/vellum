# Ubuntu 22.04 has GCC 12's C++ library (GLIBCXX_3.4.30). Vellum needs GCC 13 for
# <format>, and GCC 13's headers name a few functions that only its own library
# has, so a program built with them does not load on an untouched 22.04. This
# archive holds those functions. It stands before the C++ library on every link
# line; the linker takes a function from it only where one is needed and keeps it
# inside that library. Red Hat's gcc-toolset does the same with its
# libstdc++_nonshared.a. On x64 only: the ARM64 SDK is built on Ubuntu 24.04.
#
# The archive is Vellum's own code under Vellum's licence, written from what each
# function has to do; nothing in it is copied from GCC's library sources. What
# GCC's headers add to it is covered by the GCC Runtime Library Exception 3.1, as
# in every Vellum library, so it needs no notice of its own.
#
# The SDK ships the archive, and VellumLinuxCxxRuntimePackage.cmake links it into every program
# that uses Vellum, because GCC 13 puts the same names into that program.
if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU" AND CMAKE_SYSTEM_PROCESSOR MATCHES "^(x86_64|AMD64)$" AND
   CMAKE_CXX_COMPILER_VERSION VERSION_GREATER_EQUAL 13)
    include("${CMAKE_CURRENT_LIST_DIR}/VellumLinuxCxxRuntimeCompiler.cmake")
    cmake_host_system_information(RESULT _vellum_distribution QUERY DISTRIB_ID DISTRIB_VERSION_ID)
    string(REPLACE ";" " " _vellum_distribution "${_vellum_distribution}")
    vellum_check_linux_cxx_runtime_compiler("${_vellum_distribution}" "${CMAKE_CXX_COMPILER_VERSION}")
    set(VELLUM_PACKAGE_LINUX_CXX_RUNTIME ON)
    set(VELLUM_LINUX_CXX_RUNTIME "${CMAKE_BINARY_DIR}/libvellum-linux-cxx-runtime.a")
    set(_vellum_try_compile_target_type "${CMAKE_TRY_COMPILE_TARGET_TYPE}")
    set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)
    # At configure time, because every later link line needs the finished file.
    try_compile(_vellum_linux_cxx_runtime_built "${CMAKE_BINARY_DIR}/linux-cxx-runtime"
        SOURCES
            "${CMAKE_CURRENT_LIST_DIR}/linux-cxx-runtime/ios_init.cpp"
            "${CMAKE_CURRENT_LIST_DIR}/linux-cxx-runtime/string_replace.cpp"
            "${CMAKE_CURRENT_LIST_DIR}/linux-cxx-runtime/to_chars_float128.cpp"
        CMAKE_FLAGS "-DCMAKE_POSITION_INDEPENDENT_CODE=ON"
        COMPILE_DEFINITIONS -O2
        CXX_STANDARD 20
        CXX_EXTENSIONS ON
        OUTPUT_VARIABLE _vellum_linux_cxx_runtime_log
        COPY_FILE "${VELLUM_LINUX_CXX_RUNTIME}")
    set(CMAKE_TRY_COMPILE_TARGET_TYPE "${_vellum_try_compile_target_type}")
    if(NOT _vellum_linux_cxx_runtime_built)
        message(FATAL_ERROR
            "Vellum: could not build the Linux C++ runtime archive:\n${_vellum_linux_cxx_runtime_log}")
    endif()
    string(APPEND CMAKE_CXX_STANDARD_LIBRARIES " \"${VELLUM_LINUX_CXX_RUNTIME}\"")
    install(FILES "${VELLUM_LINUX_CXX_RUNTIME}" DESTINATION "${CMAKE_INSTALL_LIBDIR}")
    install(FILES "${CMAKE_CURRENT_LIST_DIR}/VellumLinuxCxxRuntimePackage.cmake"
        DESTINATION "${CMAKE_INSTALL_LIBDIR}/cmake/Vellum")
endif()

# Reads every shared library of this build back. Call it once all of them exist.
function(vellum_test_linux_cxx_runtime)
    if(NOT VELLUM_PACKAGE_LINUX_CXX_RUNTIME)
        return()
    endif()
    set(_source "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/..")
    # Built on a newer system, the libraries need that system's glibc.
    set(_any_glibc)
    if(NOT _vellum_distribution STREQUAL "ubuntu 22.04")
        set(_any_glibc --any-glibc)
    endif()
    set(_files)
    _vellum_shared_libraries(_libraries "${PROJECT_SOURCE_DIR}")
    foreach(_library IN LISTS _libraries)
        if(NOT _library MATCHES "-control$")
            list(APPEND _files "$<TARGET_FILE:${_library}>")
        endif()
    endforeach()
    add_test(NAME vellum.linux-cxx-floor
        COMMAND "${Python3_EXECUTABLE}" -I "${_source}/tools/mirror/check_elf_cxx_floor.py" ${_any_glibc} ${_files})
    add_executable(vellum-linux-cxx-runtime-test "${_source}/cmake/linux-cxx-runtime/tests/runtime_test.cpp")
    target_compile_features(vellum-linux-cxx-runtime-test PRIVATE cxx_std_20)
    add_library(vellum-linux-cxx-runtime-throws SHARED
        "${_source}/cmake/linux-cxx-runtime/tests/throwing_library.cpp")
    target_link_libraries(vellum-linux-cxx-runtime-test PRIVATE vellum-linux-cxx-runtime-throws)
    add_test(NAME vellum.linux-cxx-runtime COMMAND vellum-linux-cxx-runtime-test)
    add_test(NAME vellum.linux-cxx-runtime-floor
        COMMAND "${Python3_EXECUTABLE}" -I "${_source}/tools/mirror/check_elf_cxx_floor.py" ${_any_glibc}
            "$<TARGET_FILE:vellum-linux-cxx-runtime-test>" "$<TARGET_FILE:vellum-linux-cxx-runtime-throws>")
    set(_compiler_check "${CMAKE_COMMAND}" "-DDISTRIBUTION=ubuntu 22.04")
    set(_compiler_script -P "${_source}/cmake/VellumLinuxCxxRuntimeCompiler.cmake")
    # Another 13.x passes with a warning that names it; another major version stops.
    add_test(NAME vellum.linux-cxx-compiler COMMAND ${_compiler_check} -DVERSION=13.5.0 ${_compiler_script})
    set_tests_properties(vellum.linux-cxx-compiler PROPERTIES
        PASS_REGULAR_EXPRESSION "CMake Warning at"
        FAIL_REGULAR_EXPRESSION "CMake Error")
    add_test(NAME vellum.linux-cxx-compiler-control COMMAND ${_compiler_check} -DVERSION=14.2.0 ${_compiler_script})
    set_tests_properties(vellum.linux-cxx-compiler-control PROPERTIES
        PASS_REGULAR_EXPRESSION "CMake Error at")
    # A project that finds Vellum in several directories.
    add_test(NAME vellum.linux-cxx-package COMMAND "${CMAKE_COMMAND}"
        -S "${_source}/cmake/linux-cxx-runtime/tests/package"
        -B "${CMAKE_BINARY_DIR}/linux-cxx-runtime-package")
    add_subdirectory("${_source}/cmake/linux-cxx-runtime/tests"
        "${CMAKE_BINARY_DIR}/linux-cxx-runtime-tests")
endfunction()
