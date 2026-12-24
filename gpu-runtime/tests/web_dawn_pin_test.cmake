# Tests gpu_runtime_check_web_dawn() in script mode, with no Emscripten.
#
#   cmake -DPIN_MODULE=<GpuRuntimeDawnWeb.cmake> -DWORK_DIR=<dir> -P web_dawn_pin_test.cmake
#
# The pinned port on a proven version passes; each other case must stop
# configure with its own message. A case runs in a child cmake, so its
# FATAL_ERROR does not end this script.
cmake_minimum_required(VERSION 3.24)
include("${PIN_MODULE}")
if(CHECK)
    gpu_runtime_check_web_dawn()
    return()
endif()

function(_case name emscripten port sha512 expected)
    set(_root "${WORK_DIR}/${name}")
    file(WRITE "${_root}/tools/ports/emdawnwebgpu.py"
        "import sys\n_VERSION = '${port}'\n\nSHA512 = '${sha512}'\n")
    execute_process(
        COMMAND "${CMAKE_COMMAND}" -E env --unset=EMCC_LOCAL_PORTS ${ARGN}
            "${CMAKE_COMMAND}" -DCHECK=ON "-DPIN_MODULE=${PIN_MODULE}"
            "-DEMSCRIPTEN_VERSION=${emscripten}" "-DEMSCRIPTEN_ROOT_PATH=${_root}"
            -P "${CMAKE_CURRENT_FUNCTION_LIST_FILE}"
        RESULT_VARIABLE _result ERROR_VARIABLE _error OUTPUT_QUIET)
    string(REGEX REPLACE "[ \n]+" " " _error "${_error}")
    if(expected STREQUAL "")
        if(NOT _result EQUAL 0)
            message(FATAL_ERROR "${name}: refused: ${_error}")
        endif()
    elseif(_result EQUAL 0 OR NOT _error MATCHES "${expected}")
        message(FATAL_ERROR "${name}: expected '${expected}', got ${_result}: ${_error}")
    endif()
endfunction()

file(REMOVE_RECURSE "${WORK_DIR}")
set(_port "${GPU_RUNTIME_WEB_DAWN_PORT}")
set(_sha512 "${GPU_RUNTIME_WEB_DAWN_SHA512}")
foreach(_version IN LISTS GPU_RUNTIME_WEB_EMSCRIPTEN_VERSIONS)
    _case("proven-${_version}" ${_version} "${_port}" "${_sha512}" "")
endforeach()
_case(unproven 6.0.3 "${_port}" "${_sha512}" "not proven with Emscripten '6.0.3'")
_case(no-version "" "${_port}" "${_sha512}" "not proven with Emscripten ''")
_case(other-port 7.0.0 "v20270101.000000" "${_sha512}" "not the pinned emdawnwebgpu")
_case(other-archive 7.0.0 "${_port}" "0${_sha512}" "not the pinned emdawnwebgpu")
_case(local-port 7.0.0 "${_port}" "${_sha512}" "EMCC_LOCAL_PORTS replaces"
    "EMCC_LOCAL_PORTS=emdawnwebgpu=/elsewhere")
message(STATUS "web dawn pin: ok")
