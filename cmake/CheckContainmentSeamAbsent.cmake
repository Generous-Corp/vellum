# Fails when a shipped library names the contained reader's test seam at all,
# defined or undefined. Two controls keep a pass meaningful: each library's
# symbol list must show the reader itself, and the seam build's list must show
# the seam, so nm is reading symbols and would see the seam if it were there.
#
#   cmake -DNM=<nm> "-DLIBRARIES=<lib>;<lib>" -DSEAM_BUILD=<seam test> -P <this>

foreach(_input NM LIBRARIES SEAM_BUILD)
    if(NOT ${_input})
        message(FATAL_ERROR "${_input} is required")
    endif()
endforeach()

function(_symbols file out)
    execute_process(COMMAND "${NM}" -g "${file}"
        OUTPUT_VARIABLE _list ERROR_VARIABLE _error RESULT_VARIABLE _result)
    if(NOT _result EQUAL 0)
        message(FATAL_ERROR "${NM} -g ${file} failed: ${_error}")
    endif()
    set(${out} "${_list}" PARENT_SCOPE)
endfunction()

_symbols("${SEAM_BUILD}" _seam_build)
if(NOT _seam_build MATCHES "vellum_contained_read_test_seam")
    message(FATAL_ERROR "control failed: ${SEAM_BUILD} does not list the seam, so nm "
        "would not show it in the libraries either")
endif()
foreach(_library IN LISTS LIBRARIES)
    _symbols("${_library}" _list)
    if(NOT _list MATCHES "read_contained_asset")
        message(FATAL_ERROR "control failed: ${_library} does not list read_contained_asset, "
            "so this check is not reading a library that holds the reader")
    endif()
    if(_list MATCHES "test_seam")
        message(FATAL_ERROR "${_library} names the contained reader's test seam; it must be "
            "compiled only into the seam test")
    endif()
    message(STATUS "${_library} carries no contained-read test seam")
endforeach()
