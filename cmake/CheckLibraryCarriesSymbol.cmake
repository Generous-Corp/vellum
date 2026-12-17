# Fails unless a shipped library defines a symbol that a consumer test only
# references. The consumer must hold it as undefined, so it gets the code from
# the library at link time; a test that compiled the same source into its own
# executable would define it and pass whatever the library carried.
#
#   cmake -DNM=<nm> -DLIBRARY=<lib> -DCONSUMER=<test> -DSYMBOL=<name> -P <this>

foreach(_input NM LIBRARY CONSUMER SYMBOL)
    if(NOT ${_input})
        message(FATAL_ERROR "${_input} is required")
    endif()
endforeach()

function(_listing file out)
    execute_process(COMMAND "${NM}" -g -C "${file}"
        OUTPUT_VARIABLE _list ERROR_VARIABLE _error RESULT_VARIABLE _result)
    if(NOT _result EQUAL 0)
        message(FATAL_ERROR "${NM} -g -C ${file} failed: ${_error}")
    endif()
    set(${out} "${_list}" PARENT_SCOPE)
endfunction()

_listing("${LIBRARY}" _library)
if(NOT _library MATCHES "(^|\n)[0-9a-fA-F]+ [TtWwDdBbSs] [^\n]*${SYMBOL}")
    message(FATAL_ERROR "${LIBRARY} does not define ${SYMBOL}")
endif()

_listing("${CONSUMER}" _consumer)
if(NOT _consumer MATCHES "(^|\n) +U [^\n]*${SYMBOL}")
    message(FATAL_ERROR "${CONSUMER} does not leave ${SYMBOL} undefined for the library to "
        "supply; it carries its own copy")
endif()
if(_consumer MATCHES "(^|\n)[0-9a-fA-F]+ [TtWwDdBbSs] [^\n]*${SYMBOL}")
    message(FATAL_ERROR "${CONSUMER} defines ${SYMBOL} itself")
endif()
