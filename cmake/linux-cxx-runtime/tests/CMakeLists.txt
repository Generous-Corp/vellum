# The control: a library that does not link the archive must be refused.
set(CMAKE_CXX_STANDARD_LIBRARIES "")
add_library(vellum-cxx-floor-control SHARED control.cpp)
add_test(NAME vellum.linux-cxx-floor-control
    COMMAND "${Python3_EXECUTABLE}" -I "${PROJECT_SOURCE_DIR}/tools/mirror/check_elf_cxx_floor.py"
        --expect-refusal "$<TARGET_FILE:vellum-cxx-floor-control>")
