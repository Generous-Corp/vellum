# The archive in cmake/linux-cxx-runtime was written against the headers of this
# GCC. Another major version may name other functions. Another 13.x only gets a
# warning: vellum.linux-cxx-floor fails if a library needs a function the archive
# does not have.
set(VELLUM_LINUX_CXX_RUNTIME_GCC "13.4.0")

# The SDK is built on Ubuntu 22.04, so that is where the compiler must match.
function(vellum_check_linux_cxx_runtime_compiler distribution version)
    message(STATUS "Vellum: Linux C++ runtime archive built with GCC ${version} on ${distribution}")
    if(NOT distribution STREQUAL "ubuntu 22.04")
        return()
    endif()
    string(REGEX MATCH "^[0-9]+" _major "${version}")
    if(NOT _major STREQUAL "13")
        message(FATAL_ERROR
            "Vellum: the Linux C++ runtime archive was written for GCC 13, but this build uses GCC "
            "${version}; see cmake/VellumLinuxCxxRuntimeCompiler.cmake")
    elseif(NOT version VERSION_EQUAL VELLUM_LINUX_CXX_RUNTIME_GCC)
        message(WARNING
            "Vellum: the Linux C++ runtime archive was written for GCC ${VELLUM_LINUX_CXX_RUNTIME_GCC}, "
            "and this build uses GCC ${version}")
    endif()
endfunction()

# cmake -DDISTRIBUTION=... -DVERSION=... -P: the check alone, for its tests.
if(CMAKE_SCRIPT_MODE_FILE STREQUAL CMAKE_CURRENT_LIST_FILE)
    vellum_check_linux_cxx_runtime_compiler("${DISTRIBUTION}" "${VERSION}")
endif()
