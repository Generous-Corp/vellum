# The Graphite host qualification checks the Skia library against the renderer
# lock row of the platform being configured. Each case runs in a child script so
# a configure error is observable.
#   cmake -DMODULE=<GpuRuntimeGraphiteHost.cmake> -P graphite_host_platform_test.cmake
cmake_minimum_required(VERSION 3.24)

if(NOT MODULE)
    message(FATAL_ERROR "MODULE is required")
endif()

include("${MODULE}")
vellum_skia_dawn_platform_key(Darwin x86_64 "" intel_row QUIET)
if(NOT intel_row STREQUAL "macos-arm64")
    message(FATAL_ERROR "Darwin/x86_64 must use the universal macOS renderer row")
endif()

if(CASE_SYSTEM)
    gpu_runtime_graphite_lock_platform("${CASE_SYSTEM}" "${CASE_PROCESSOR}" "" picked)
    message(STATUS "picked=${picked}")
    return()
endif()

function(run_case system processor expect_ok expected)
    execute_process(
        COMMAND "${CMAKE_COMMAND}" -DMODULE=${MODULE}
            -DCASE_SYSTEM=${system} -DCASE_PROCESSOR=${processor}
            -P "${CMAKE_CURRENT_LIST_FILE}"
        RESULT_VARIABLE rc OUTPUT_VARIABLE out ERROR_VARIABLE err)
    if(expect_ok)
        if(NOT rc EQUAL 0 OR NOT out MATCHES "picked=${expected}\n")
            message(FATAL_ERROR "${system}/${processor}: expected row ${expected}, got rc=${rc} ${out}${err}")
        endif()
    else()
        if(rc EQUAL 0 OR NOT err MATCHES "no row for ${system}/${processor}")
            message(FATAL_ERROR "${system}/${processor}: expected a configure error naming the platform, got rc=${rc} ${out}${err}")
        endif()
    endif()
endfunction()

run_case(Darwin arm64 TRUE macos-arm64)
run_case(Linux x86_64 TRUE linux-x64)
run_case(Windows AMD64 TRUE windows-x64)
# An Intel Mac links the universal macOS archive, so it uses that row.
run_case(Darwin x86_64 TRUE macos-arm64)
# A platform the lock does not cover is refused, never matched to another row.
run_case(FreeBSD amd64 FALSE "")
message(STATUS "graphite host platform selection ok")

get_filename_component(module_dir "${MODULE}" DIRECTORY)
set(provider "${module_dir}/../../cmake/VellumSkiaDawn.cmake")
function(check_darwin_provider_arch architectures expected)
    execute_process(
        COMMAND "${CMAKE_COMMAND}" -DCMAKE_SYSTEM_NAME=Darwin
            -DCMAKE_SYSTEM_PROCESSOR=x86_64 "-DCMAKE_OSX_ARCHITECTURES=${architectures}"
            -DVELLUM_REQUIRE_GPU=ON -P "${provider}"
        RESULT_VARIABLE rc ERROR_VARIABLE err)
    if(rc EQUAL 0 OR NOT err MATCHES "${expected}")
        message(FATAL_ERROR "Darwin/${architectures}: expected ${expected}, got rc=${rc} ${err}")
    endif()
endfunction()

# Stop before creating targets: a supported architecture reaches the archive check.
check_darwin_provider_arch(x86_64 "VELLUM_REQUIRE_GPU=ON requires VELLUM_SKIA_DIR")
check_darwin_provider_arch("arm64;x86_64" "requires one architecture")
