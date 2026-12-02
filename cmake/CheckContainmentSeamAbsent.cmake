# Fails when the shipped library names the contained reader's test seam at all,
# defined or undefined. Two controls keep a pass meaningful: the library's
# symbol list must show the reader itself, and the seam build's list must show
# the seam, so nm is reading symbols and would see the seam if it were there.
#
#   cmake -DNM=<nm> -DLIBRARY=<shipped library> -DSEAM_BUILD=<seam test> -P <this>

foreach(_input NM LIBRARY SEAM_BUILD)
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

_symbols("${LIBRARY}" _library)
_symbols("${SEAM_BUILD}" _seam_build)
if(NOT _library MATCHES "read_contained_asset")
    message(FATAL_ERROR "control failed: ${LIBRARY} does not list read_contained_asset, "
        "so this check is not reading the library that holds the reader")
endif()
if(NOT _seam_build MATCHES "vellum_contained_read_test_seam")
    message(FATAL_ERROR "control failed: ${SEAM_BUILD} does not list the seam, so nm "
        "would not show it in the library either")
endif()
if(_library MATCHES "test_seam")
    message(FATAL_ERROR "${LIBRARY} names the contained reader's test seam; it must be "
        "compiled only into the seam test")
endif()
message(STATUS "the shipped library carries no contained-read test seam")
