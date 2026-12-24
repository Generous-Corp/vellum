# vellum_download_pinned(<url> <file> <sha256>)
#
# Download one pinned file, trying again after an HTTP or network error. CMake's
# file(DOWNLOAD) makes one attempt and leaves an empty file behind when it
# fails, so one bad answer failed the configure, and the next one in the same
# directory too. <file> appears only once its SHA-256 matches the pin. A <file>
# that is already there is kept if it matches and downloaded again if not, so a
# build directory with that empty file recovers.
function(vellum_download_pinned _url _file _sha256)
    set(_attempts 5)
    set(_part "${_file}.part")
    if(EXISTS "${_file}")
        file(SHA256 "${_file}" _actual)
        if(_actual STREQUAL _sha256)
            return()
        endif()
        message(STATUS "${_file} does not match its pinned SHA-256; downloading it again")
        file(REMOVE "${_file}")
    endif()
    foreach(_attempt RANGE 1 ${_attempts})
        file(DOWNLOAD "${_url}" "${_part}" TLS_VERIFY ON TIMEOUT 60 STATUS _status)
        list(GET _status 0 _code)
        if(_code EQUAL 0)
            file(SHA256 "${_part}" _actual)
            if(_actual STREQUAL _sha256)
                file(RENAME "${_part}" "${_file}")
                return()
            endif()
            file(REMOVE "${_part}")
            # The server answered with other bytes. Asking again cannot help.
            message(FATAL_ERROR
                "${_url} does not match its pinned SHA-256 (got ${_actual}, expected ${_sha256})")
        endif()
        file(REMOVE "${_part}")
        message(STATUS "download attempt ${_attempt} of ${_attempts} failed for ${_url}: ${_status}")
        if(_attempt LESS _attempts)
            if(NOT DEFINED VELLUM_DOWNLOAD_RETRY_SECONDS)
                set(VELLUM_DOWNLOAD_RETRY_SECONDS 5)
            endif()
            math(EXPR _wait "${_attempt} * ${VELLUM_DOWNLOAD_RETRY_SECONDS}")
            execute_process(COMMAND "${CMAKE_COMMAND}" -E sleep "${_wait}")
        endif()
    endforeach()
    message(FATAL_ERROR "could not download ${_url} in ${_attempts} attempts: ${_status}")
endfunction()
