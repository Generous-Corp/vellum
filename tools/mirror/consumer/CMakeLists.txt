cmake_minimum_required(VERSION 3.24)
project(VellumMirrorConsumer LANGUAGES CXX)

set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
find_package(Vellum CONFIG REQUIRED)

# The translation unit `verify_mirror_inertness.py --write-debt-probe` writes:
# it compiles every Phase-6 debt header the package ships.
set(VELLUM_MIRROR_DEBT_PROBE "" CACHE FILEPATH "Generated debt-header probe source")
if(NOT VELLUM_MIRROR_DEBT_PROBE OR NOT EXISTS "${VELLUM_MIRROR_DEBT_PROBE}")
    message(FATAL_ERROR "VELLUM_MIRROR_DEBT_PROBE must name the generated debt probe")
endif()
add_executable(vellum-mirror-consumer main.cpp "${VELLUM_MIRROR_DEBT_PROBE}")
target_link_libraries(vellum-mirror-consumer PRIVATE Vellum::MirrorCanvas)

# A build whose program cannot run on this host checks the origin commit at compile time.
set(VELLUM_EXPECTED_ORIGIN "" CACHE STRING "Commit the installed build info must name")
if(VELLUM_EXPECTED_ORIGIN)
    target_compile_definitions(vellum-mirror-consumer PRIVATE
        "VELLUM_EXPECTED_ORIGIN=\"${VELLUM_EXPECTED_ORIGIN}\"")
endif()

# The installed usage requirements must name the shared provider directly.
get_target_property(_links Vellum::MirrorCanvas INTERFACE_LINK_LIBRARIES)
if(NOT "Vellum::SkiaDawnProvider" IN_LIST _links)
    message(FATAL_ERROR "Vellum::MirrorCanvas does not expose the shared provider")
endif()
# An iOS SDK links statically; every other SDK shares one provider image.
set(_expected_provider_type SHARED_LIBRARY)
if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    set(_expected_provider_type STATIC_LIBRARY)
endif()
get_target_property(_provider_type Vellum::SkiaDawnProvider TYPE)
if(NOT _provider_type STREQUAL _expected_provider_type)
    message(FATAL_ERROR "SkiaDawnProvider must own the binary definitions")
endif()
