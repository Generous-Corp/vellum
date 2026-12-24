# Installs gpu-runtime, builds programs that link the package's Dawn archive
# ahead of code that throws, and requires each to keep its exceptions' messages.
#
#   cmake -DBUILD_DIR=<gpu-runtime build> -DSOURCE_DIR=<gpu-runtime source>
#         -DWORK_DIR=<scratch> -DVERSION=<x.y.z> -DPLATFORM=<x64|ARM64>
#         -DCONFIG=<configuration> -P windows_std_exceptions_test.cmake
cmake_minimum_required(VERSION 3.24)

file(REMOVE_RECURSE "${WORK_DIR}")
set(_consumer "${WORK_DIR}/consumer")
set(_check "${CMAKE_CURRENT_LIST_DIR}/check_windows_std_exceptions.cmake")

function(_run)
    execute_process(COMMAND ${ARGN} RESULT_VARIABLE _result
        OUTPUT_VARIABLE _output ERROR_VARIABLE _output)
    if(NOT _result EQUAL 0)
        message(FATAL_ERROR "failed (${_result}): ${ARGN}\n${_output}")
    endif()
    message(STATUS "${_output}")
endfunction()

_run("${CMAKE_COMMAND}" --install "${BUILD_DIR}" --config "${CONFIG}"
    --prefix "${WORK_DIR}/prefix")
_run("${CMAKE_COMMAND}" -S "${SOURCE_DIR}/tests/windows-std-exceptions" -B "${_consumer}"
    -A "${PLATFORM}" "-DCMAKE_PREFIX_PATH=${WORK_DIR}/prefix" "-DEXPECTED_VERSION=${VERSION}")
_run("${CMAKE_COMMAND}" --build "${_consumer}" --config "${CONFIG}")

# Linking the package itself, only through a static library, and with the thrower
# after the archive, where the archive's copy would win.
foreach(_program IN ITEMS direct through-library thrower-last)
    _run("${_consumer}/${CONFIG}/${_program}.exe")
    _run("${CMAKE_COMMAND}" "-DMAP=${_consumer}/${_program}.map" -P "${_check}")
endforeach()

# Control: thrower-last without the package's object. Exit 3 is a message
# that still points at the caller's string. If the locked archives are ever
# built with exceptions, this control passes instead and the object can go.
execute_process(COMMAND "${_consumer}/${CONFIG}/unprotected.exe"
    RESULT_VARIABLE _result OUTPUT_VARIABLE _output ERROR_VARIABLE _output)
if(_result EQUAL 0)
    message(FATAL_ERROR "the archives' std::runtime_error now copies its message: "
        "windows_std_exceptions.cpp is no longer needed. Remove it and this test.")
elseif(NOT _result EQUAL 3)
    message(FATAL_ERROR "the control ended with ${_result}:\n${_output}")
endif()

# Code built without exceptions calls _Raise where it would throw. That must end
# the process at once: 0xc0000409 is the status of __fastfail.
execute_process(COMMAND "${_consumer}/${CONFIG}/raise.exe" TIMEOUT 60
    RESULT_VARIABLE _result OUTPUT_VARIABLE _output ERROR_VARIABLE _output)
if(NOT _result MATCHES "[cC]0000409" OR NOT _output MATCHES "raising" OR _output MATCHES "ran on")
    message(FATAL_ERROR "_Raise ended with ${_result}:\n${_output}")
endif()
file(STRINGS "${_consumer}/raise.map" _raise REGEX "[?]_Raise@exception@stdext@@")
if(NOT _raise MATCHES "windows_std_exceptions[.]obj")
    message(FATAL_ERROR "raise.exe does not use the package's _Raise:\n${_raise}")
endif()
message(STATUS "_Raise ended the process: ${_result}")
message(STATUS "gpu-runtime Windows exceptions: ok")
