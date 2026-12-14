# Runs a program and checks its exact exit code and a diagnostic in its output.
#   cmake -DTEST_EXECUTABLE=<exe> [-DTEST_ARGUMENT=<arg>]
#         [-DTEST_ENVIRONMENT=<key=value|...>] -DEXPECTED_EXIT=<code>
#         -DEXPECTED_OUTPUT=<regex> -P CheckExitAndOutput.cmake
foreach(_var TEST_EXECUTABLE EXPECTED_EXIT EXPECTED_OUTPUT)
    if(NOT DEFINED ${_var} OR "${${_var}}" STREQUAL "")
        message(FATAL_ERROR "CheckExitAndOutput: ${_var} is required")
    endif()
endforeach()

# Assignments are separated by | because ; would split the -D argument.
set(_command "${CMAKE_COMMAND}" -E env)
string(REPLACE "|" ";" _environment "${TEST_ENVIRONMENT}")
foreach(_assignment IN LISTS _environment)
    list(APPEND _command "${_assignment}")
endforeach()
list(APPEND _command "${TEST_EXECUTABLE}")
if(DEFINED TEST_ARGUMENT AND NOT "${TEST_ARGUMENT}" STREQUAL "")
    list(APPEND _command "${TEST_ARGUMENT}")
endif()

execute_process(
    COMMAND ${_command}
    RESULT_VARIABLE _rc
    OUTPUT_VARIABLE _out
    ERROR_VARIABLE _err)
if(NOT "${_rc}" STREQUAL "${EXPECTED_EXIT}")
    message(FATAL_ERROR "exited ${_rc}, expected ${EXPECTED_EXIT}; output:\n${_out}${_err}")
endif()
if(NOT "${_out}${_err}" MATCHES "${EXPECTED_OUTPUT}")
    message(FATAL_ERROR "output lacked '${EXPECTED_OUTPUT}':\n${_out}${_err}")
endif()
message(STATUS "exited ${_rc} with '${EXPECTED_OUTPUT}'")
