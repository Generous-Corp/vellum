# Runs a command and passes only when it exits with exactly EXPECT_EXIT and its
# combined output matches every regex in EXPECT_OUTPUT. A different exit code
# (0, the skip code 77, a crash) fails even when the output matches.
#
#   cmake -DCOMMAND=<exe> -DEXPECT_EXIT=<n> [-DEXPECT_OUTPUT="re1;re2"]
#         [-DSET_ENV="A=1;B=2"] [-DUNSET_ENV="C;D"] -P expect_exit.cmake
#
# SET_ENV and UNSET_ENV apply to the child only, so a test can pin the GPU
# policy it exercises instead of inheriting the caller's.

foreach(var COMMAND EXPECT_EXIT)
    if(NOT DEFINED ${var})
        message(FATAL_ERROR "expect_exit: ${var} is required")
    endif()
endforeach()

foreach(name IN LISTS UNSET_ENV)
    unset(ENV{${name}})
endforeach()
foreach(pair IN LISTS SET_ENV)
    string(FIND "${pair}" "=" eq)
    if(eq LESS 1)
        message(FATAL_ERROR "expect_exit: SET_ENV entry '${pair}' is not NAME=VALUE")
    endif()
    string(SUBSTRING "${pair}" 0 ${eq} env_name)
    math(EXPR value_start "${eq} + 1")
    string(SUBSTRING "${pair}" ${value_start} -1 env_value)
    set(ENV{${env_name}} "${env_value}")
endforeach()

execute_process(COMMAND "${COMMAND}"
    RESULT_VARIABLE result
    OUTPUT_VARIABLE out
    ERROR_VARIABLE err)
set(output "${out}\n${err}")

if(NOT "${result}" STREQUAL "${EXPECT_EXIT}")
    message(FATAL_ERROR "expect_exit: exited with '${result}', expected '${EXPECT_EXIT}'\n${output}")
endif()
foreach(re IN LISTS EXPECT_OUTPUT)
    if(NOT output MATCHES "${re}")
        message(FATAL_ERROR "expect_exit: output does not match '${re}'\n${output}")
    endif()
endforeach()
