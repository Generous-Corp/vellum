# Fails when a shipped library names the contained reader's test seam at all,
# in any symbol it lists: global or local, defined or undefined. Two controls
# keep a pass meaningful, and both look only at DEFINED global symbols: each
# library must define the reader itself, and the seam build must define the
# seam, so nm is reading definitions and would show the seam if a library
# carried it.
#
#   cmake -DNM=<nm> "-DLIBRARIES=<lib>;<lib>" -DSEAM_BUILD=<seam test> -P <this>

foreach(_input NM LIBRARIES SEAM_BUILD)
    if(NOT ${_input})
        message(FATAL_ERROR "${_input} is required")
    endif()
endforeach()

# Runs nm with `options` on `file` and returns its listing in `out`.
function(_symbols file out)
    execute_process(COMMAND "${NM}" ${ARGN} "${file}"
        OUTPUT_VARIABLE _list ERROR_VARIABLE _error RESULT_VARIABLE _result)
    if(NOT _result EQUAL 0)
        message(FATAL_ERROR "${NM} ${ARGN} ${file} failed: ${_error}")
    endif()
    set(${out} "${_list}" PARENT_SCOPE)
endfunction()

# True in `out` when `listing` (nm output) has a line that defines a symbol
# matching `name`: its type letter is one of T, D, S or B in either case, not
# U (undefined).
function(_defines listing name out)
    string(REGEX MATCH "(^|\n)[0-9a-fA-F]+ [TtDdSsBb] [^\n]*${name}" _found "${listing}")
    if(_found)
        set(${out} TRUE PARENT_SCOPE)
    else()
        set(${out} FALSE PARENT_SCOPE)
    endif()
endfunction()

_symbols("${SEAM_BUILD}" _seam_build -g --defined-only)
_defines("${_seam_build}" "vellum_contained_read_test_seam" _seam_defined)
if(NOT _seam_defined)
    message(FATAL_ERROR "control failed: ${SEAM_BUILD} does not define the seam, so nm "
        "would not show it in the libraries either")
endif()
foreach(_library IN LISTS LIBRARIES)
    _symbols("${_library}" _defined -g --defined-only)
    _defines("${_defined}" "read_contained_asset" _reader_defined)
    if(NOT _reader_defined)
        message(FATAL_ERROR "control failed: ${_library} does not define read_contained_asset, "
            "so this check is not reading a library that holds the reader")
    endif()
    _symbols("${_library}" _all)
    if(_all MATCHES "test_seam")
        message(FATAL_ERROR "${_library} names the contained reader's test seam; it must be "
            "compiled only into the seam test")
    endif()
    message(STATUS "${_library} carries no contained-read test seam")
endforeach()
