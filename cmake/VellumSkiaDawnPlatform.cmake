# Sets <output> to the lock key for the target platform. An unlisted platform is
# a configure error, unless QUIET is given: then <output> is empty, so callers
# that treat the GPU as optional keep their "no device library" path.
function(vellum_skia_dawn_platform_key system processor android_abi output)
    cmake_parse_arguments(PARSE_ARGV 4 ARG "QUIET" "" "")
    set(_ios_sdk "")
    if(system STREQUAL "iOS" AND
       (CMAKE_OSX_ARCHITECTURES STREQUAL "arm64" OR
        (NOT CMAKE_OSX_ARCHITECTURES AND processor STREQUAL "arm64")))
        string(REGEX REPLACE "/+$" "" _sdk "${CMAKE_OSX_SYSROOT}")
        get_filename_component(_sdk "${_sdk}" NAME)
        string(TOLOWER "${_sdk}" _ios_sdk)
    endif()
    if(_ios_sdk MATCHES "^iphoneos([0-9]+([.][0-9]+)*)?([.]sdk)?$")
        set(_key "ios-device-arm64")
    elseif(_ios_sdk MATCHES "^iphonesimulator([0-9]+([.][0-9]+)*)?([.]sdk)?$")
        set(_key "ios-simulator-arm64")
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
    elseif(ARG_QUIET)
        set(_key "")
    else()
        message(FATAL_ERROR
            "Vellum: unsupported GPU platform ${system}/${processor}/${android_abi}")
    endif()
    set(${output} "${_key}" PARENT_SCOPE)
endfunction()

# Resolve an iOS SDK for closure lookup. Renderer selection stays deferred
# until the production lock and evidence include the matching rows.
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
