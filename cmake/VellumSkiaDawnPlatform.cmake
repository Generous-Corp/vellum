# Sets <output> to the lock key for the target platform. An unlisted platform is
# a configure error, unless QUIET is given: then <output> is empty, so callers
# that treat the GPU as optional keep their "no device library" path.
function(vellum_skia_dawn_platform_key system processor android_abi output)
    cmake_parse_arguments(PARSE_ARGV 4 ARG "QUIET" "" "")
    set(_key "")
    if(system STREQUAL "iOS")
        vellum_skia_dawn_ios_key("${processor}" _key)
    elseif(system STREQUAL "Darwin" AND processor MATCHES "^(arm64|x86_64)$")
        # The macOS lock row pins a universal archive with both slices.
        set(_key "macos-arm64")
    elseif(system STREQUAL "Linux" AND processor MATCHES "^(x86_64|AMD64)$")
        set(_key "linux-x64")
    elseif(system STREQUAL "Linux" AND processor MATCHES "^(aarch64|arm64)$")
        set(_key "linux-arm64")
    elseif(system STREQUAL "Windows" AND processor MATCHES "^(AMD64|x86_64)$")
        set(_key "windows-x64")
    elseif(system STREQUAL "Windows" AND processor MATCHES "^(ARM64|aarch64)$")
        set(_key "windows-arm64")
    elseif(system STREQUAL "Android" AND android_abi STREQUAL "arm64-v8a")
        set(_key "android-arm64-v8a")
    elseif(system STREQUAL "Android" AND android_abi STREQUAL "x86_64")
        set(_key "android-x86_64")
    elseif(system STREQUAL "Emscripten" AND processor STREQUAL "wasm32")
        if(VELLUM_SKIA_WASM_SIMD)
            set(_key "wasm32-simd")
        else()
            set(_key "wasm32")
        endif()
    endif()
    if(NOT _key AND NOT ARG_QUIET)
        message(FATAL_ERROR
            "Vellum: unsupported GPU platform ${system}/${processor}/${android_abi}")
    endif()
    set(${output} "${_key}" PARENT_SCOPE)
endfunction()

# Resolve the device or simulator row for an arm64 iOS build.
function(vellum_skia_dawn_ios_key processor output)
    set(_ios_key "")
    if(CMAKE_OSX_ARCHITECTURES STREQUAL "arm64" OR
       (NOT CMAKE_OSX_ARCHITECTURES AND processor STREQUAL "arm64"))
        string(REGEX REPLACE "/+$" "" _sdk "${CMAKE_OSX_SYSROOT}")
        get_filename_component(_sdk "${_sdk}" NAME)
        string(TOLOWER "${_sdk}" _sdk)
        if(_sdk MATCHES "^iphoneos([0-9]+([.][0-9]+)*)?([.]sdk)?$")
            set(_ios_key "ios-device-arm64")
        elseif(_sdk MATCHES "^iphonesimulator([0-9]+([.][0-9]+)*)?([.]sdk)?$")
            set(_ios_key "ios-simulator-arm64")
        endif()
    endif()
    set(${output} "${_ios_key}" PARENT_SCOPE)
endfunction()

# Install search paths are written in Apple's spelling and translated for ELF.

#   vellum_set_install_rpath(<target> <path>...)
#
# Sets INSTALL_RPATH. Off Apple, @loader_path and @executable_path become
# $ORIGIN. ELF does not search a consumer's own path for a library's
# dependencies, so every installed image must name the directories it needs.
function(vellum_set_install_rpath target)
    set(paths ${ARGN})
    if(NOT APPLE)
        list(TRANSFORM paths REPLACE "^@(loader|executable)_path" "$ORIGIN")
    endif()
    set_target_properties("${target}" PROPERTIES INSTALL_RPATH "${paths}")
endfunction()
