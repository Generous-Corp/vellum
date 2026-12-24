if(NOT DEFINED VELLUM_SOURCE_DIR OR
   NOT DEFINED VELLUM_BUILD_DIR OR
   NOT DEFINED VELLUM_INSTALL_CONSUMER_SOURCE OR
   NOT DEFINED VELLUM_INSTALL_LIBDIR)
    message(FATAL_ERROR "install-consumer paths were not supplied")
endif()

# A distinct work directory per consumer lets several consumer tests run at
# once without removing each other's prefix.
if(NOT DEFINED VELLUM_INSTALL_CONSUMER_WORK OR VELLUM_INSTALL_CONSUMER_WORK STREQUAL "")
    set(VELLUM_INSTALL_CONSUMER_WORK "install-consumer-test")
endif()
set(_work "${VELLUM_BUILD_DIR}/${VELLUM_INSTALL_CONSUMER_WORK}")
set(_prefix "${_work}/prefix")
set(_consumer_build "${_work}/build")
if(CMAKE_HOST_WIN32)
    # On Windows the libraries are copied beside the program and look for the
    # fonts in the directories above it. Inside the build tree they would find
    # that tree's own fonts and hide a package that does not deliver them.
    string(SHA256 _build_id "${VELLUM_BUILD_DIR}")
    string(SUBSTRING "${_build_id}" 0 12 _build_id)
    file(TO_CMAKE_PATH "$ENV{TEMP}" _temp)
    if(NOT IS_DIRECTORY "${_temp}")
        message(FATAL_ERROR "TEMP does not name a directory: '${_temp}'")
    endif()
    set(_consumer_build "${_temp}/vellum-${_build_id}-${VELLUM_INSTALL_CONSUMER_WORK}")
    cmake_path(GET _consumer_build PARENT_PATH _directory)
    while(TRUE)
        if(EXISTS "${_directory}/share/vellum/fonts")
            message(FATAL_ERROR "the consumer would find fonts that are not its own in ${_directory}")
        endif()
        cmake_path(GET _directory PARENT_PATH _parent)
        if(_parent STREQUAL _directory)
            break()
        endif()
        set(_directory "${_parent}")
    endwhile()
endif()
file(REMOVE_RECURSE "${_work}" "${_consumer_build}")

set(_config_args)
if(DEFINED TEST_CONFIG AND NOT TEST_CONFIG STREQUAL "")
    list(APPEND _config_args --config "${TEST_CONFIG}")
endif()

execute_process(
    COMMAND "${CMAKE_COMMAND}" --install "${VELLUM_BUILD_DIR}"
            --prefix "${_prefix}" ${_config_args}
    RESULT_VARIABLE _install_result
    OUTPUT_VARIABLE _install_stdout
    ERROR_VARIABLE _install_stderr)
if(NOT _install_result EQUAL 0)
    message(FATAL_ERROR
        "Vellum SDK install failed (${_install_result})\n"
        "${_install_stdout}\n${_install_stderr}")
endif()

set(_package_dir "${_prefix}/${VELLUM_INSTALL_LIBDIR}/cmake/Vellum")
file(GLOB _package_files "${_package_dir}/*.cmake")
foreach(_package_file IN LISTS _package_files)
    file(READ "${_package_file}" _package_contents)
    string(FIND "${_package_contents}" "${VELLUM_SOURCE_DIR}" _source_reference)
    if(NOT _source_reference EQUAL -1)
        message(FATAL_ERROR
            "installed CMake package references the Vellum source tree: ${_package_file}")
    endif()
endforeach()

execute_process(
    COMMAND "${CMAKE_COMMAND}"
            -S "${VELLUM_INSTALL_CONSUMER_SOURCE}"
            -B "${_consumer_build}"
            "-DVellum_DIR=${_package_dir}"
            "-DCMAKE_BUILD_TYPE=Release"
    RESULT_VARIABLE _configure_result
    OUTPUT_VARIABLE _configure_stdout
    ERROR_VARIABLE _configure_stderr)
if(NOT _configure_result EQUAL 0)
    message(FATAL_ERROR
        "installed-SDK consumer configure failed (${_configure_result})\n"
        "${_configure_stdout}\n${_configure_stderr}")
endif()

execute_process(
    COMMAND "${CMAKE_COMMAND}" --build "${_consumer_build}" ${_config_args}
    RESULT_VARIABLE _build_result
    OUTPUT_VARIABLE _build_stdout
    ERROR_VARIABLE _build_stderr)
if(NOT _build_result EQUAL 0)
    message(FATAL_ERROR
        "installed-SDK consumer build failed (${_build_result})\n"
        "${_build_stdout}\n${_build_stderr}")
endif()

set(_ctest_args --test-dir "${_consumer_build}" --output-on-failure)
if(DEFINED TEST_CONFIG AND NOT TEST_CONFIG STREQUAL "")
    list(APPEND _ctest_args -C "${TEST_CONFIG}")
endif()
execute_process(
    COMMAND "${CMAKE_CTEST_COMMAND}" ${_ctest_args}
    RESULT_VARIABLE _test_result
    OUTPUT_VARIABLE _test_stdout
    ERROR_VARIABLE _test_stderr)
if(NOT _test_result EQUAL 0)
    message(FATAL_ERROR
        "installed-SDK consumer test failed (${_test_result})\n"
        "${_test_stdout}\n${_test_stderr}")
endif()
if(CMAKE_HOST_WIN32)
    # Control: the program passes only with the fonts copied beside it.
    if(VELLUM_INSTALL_CONSUMER_MEASURES_TEXT)
        file(GLOB _fonts "${_consumer_build}/share/vellum/fonts"
            "${_consumer_build}/*/share/vellum/fonts")
        if(NOT _fonts)
            message(FATAL_ERROR "no fonts were copied beside the consumer")
        endif()
        file(REMOVE_RECURSE ${_fonts})
        execute_process(
            COMMAND "${CMAKE_CTEST_COMMAND}" ${_ctest_args}
            RESULT_VARIABLE _control_result
            OUTPUT_VARIABLE _control_stdout
            ERROR_VARIABLE _control_stderr)
        string(FIND "${_control_stdout}" "text was not measured" _named)
        if(_control_result EQUAL 0 OR _named EQUAL -1)
            message(FATAL_ERROR
                "without its fonts the consumer has to say that text was not measured "
                "(${_control_result})\n${_control_stdout}\n${_control_stderr}")
        endif()
    endif()
    file(REMOVE_RECURSE "${_consumer_build}")
endif()
