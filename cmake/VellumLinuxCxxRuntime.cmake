# Ubuntu 22.04 has GCC 12's C++ library (GLIBCXX_3.4.30). Vellum needs GCC 13 for
# <format>, and GCC 13's headers name a few functions that only its own library
# has, so a program built with them does not load on an untouched 22.04. This
# archive holds those functions. It stands before the C++ library on every link
# line; the linker takes a function from it only where one is needed and keeps it
# inside that library. Red Hat's gcc-toolset does the same with its
# libstdc++_nonshared.a. On x64 only: the ARM64 SDK is built on Ubuntu 24.04.
if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU" AND CMAKE_SYSTEM_PROCESSOR MATCHES "^(x86_64|AMD64)$" AND
   CMAKE_CXX_COMPILER_VERSION VERSION_GREATER_EQUAL 13)
    set(VELLUM_LINUX_CXX_RUNTIME "${CMAKE_BINARY_DIR}/libvellum-linux-cxx-runtime.a")
    set(_vellum_try_compile_target_type "${CMAKE_TRY_COMPILE_TARGET_TYPE}")
    set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)
    # At configure time, because every later link line needs the finished file.
    try_compile(_vellum_linux_cxx_runtime_built "${CMAKE_BINARY_DIR}/linux-cxx-runtime"
        SOURCES
            "${CMAKE_CURRENT_LIST_DIR}/linux-cxx-runtime/ios_init.cpp"
            "${CMAKE_CURRENT_LIST_DIR}/linux-cxx-runtime/string_replace.cpp"
            "${CMAKE_CURRENT_LIST_DIR}/linux-cxx-runtime/to_chars_float128.cpp"
        CMAKE_FLAGS "-DCMAKE_POSITION_INDEPENDENT_CODE=ON" "-DCMAKE_BUILD_TYPE=Release"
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
endif()
