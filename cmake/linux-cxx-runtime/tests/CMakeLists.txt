# The controls: a library that does not link the archive, and one that exports a
# function of it, must be refused.
set(CMAKE_CXX_STANDARD_LIBRARIES "")
foreach(_control IN ITEMS floor export)
    if(_control STREQUAL "floor")
        set(_file control.cpp)
    else()
        set(_file export_control.cpp)
    endif()
    add_library(vellum-cxx-${_control}-control SHARED ${_file})
    add_test(NAME vellum.linux-cxx-${_control}-control
        COMMAND "${Python3_EXECUTABLE}" -I "${PROJECT_SOURCE_DIR}/tools/mirror/check_elf_cxx_floor.py"
            ${_any_glibc} --expect-refusal "$<TARGET_FILE:vellum-cxx-${_control}-control>")
endforeach()
