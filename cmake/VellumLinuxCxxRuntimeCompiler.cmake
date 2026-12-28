# The archive in cmake/linux-cxx-runtime was written against the headers of this
# GCC. Another release may name other functions, so before changing the number,
# run the Linux suite and open a plug-in on an untouched Ubuntu 22.04.
set(VELLUM_LINUX_CXX_RUNTIME_GCC "13.4.0")

# The SDK is built on Ubuntu 22.04, so that is where the compiler must match.
function(vellum_check_linux_cxx_runtime_compiler distribution version)
    if(distribution STREQUAL "ubuntu 22.04" AND NOT version VERSION_EQUAL VELLUM_LINUX_CXX_RUNTIME_GCC)
        message(FATAL_ERROR
            "Vellum: the Linux C++ runtime archive was written for GCC ${VELLUM_LINUX_CXX_RUNTIME_GCC}, "
            "but this build uses GCC ${version}; see cmake/VellumLinuxCxxRuntimeCompiler.cmake")
    endif()
endfunction()

# cmake -DDISTRIBUTION=... -DVERSION=... -P: the check alone, for its tests.
if(CMAKE_SCRIPT_MODE_FILE STREQUAL CMAKE_CURRENT_LIST_FILE)
    vellum_check_linux_cxx_runtime_compiler("${DISTRIBUTION}" "${VERSION}")
endif()
