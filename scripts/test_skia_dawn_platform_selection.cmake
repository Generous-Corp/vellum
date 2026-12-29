cmake_minimum_required(VERSION 3.25)

include("${CMAKE_CURRENT_LIST_DIR}/../cmake/VellumSkiaDawnPlatform.cmake")

function(assert_platform system processor abi expected)
    vellum_skia_dawn_platform_key("${system}" "${processor}" "${abi}" actual)
    if(NOT actual STREQUAL expected)
        message(FATAL_ERROR
            "platform ${system}/${processor}/${abi} selected ${actual}, expected ${expected}")
    endif()
endfunction()

assert_platform("Darwin" "arm64" "" "macos-arm64")
# The macOS row pins one universal archive, so an Intel host selects it too.
assert_platform("Darwin" "x86_64" "" "macos-arm64")
assert_platform("Linux" "x86_64" "" "linux-x64")
assert_platform("Linux" "aarch64" "" "linux-arm64")
assert_platform("Windows" "AMD64" "" "windows-x64")
assert_platform("Windows" "ARM64" "" "windows-arm64")
assert_platform("Android" "aarch64" "arm64-v8a" "android-arm64-v8a")
assert_platform("Android" "x86_64" "x86_64" "android-x86_64")
set(VELLUM_SKIA_WASM_SIMD OFF)
assert_platform("Emscripten" "wasm32" "" "wasm32")
set(VELLUM_SKIA_WASM_SIMD ON)
assert_platform("Emscripten" "wasm32" "" "wasm32-simd")
unset(VELLUM_SKIA_WASM_SIMD)

set(CMAKE_OSX_SYSROOT iphonesimulator)
set(CMAKE_OSX_ARCHITECTURES arm64)
assert_platform("iOS" "" "" "ios-simulator-arm64")
set(CMAKE_OSX_SYSROOT /SDKs/iPhoneOS18.5.sdk)
unset(CMAKE_OSX_ARCHITECTURES)
assert_platform("iOS" "arm64" "" "ios-device-arm64")
set(CMAKE_OSX_ARCHITECTURES "arm64;x86_64")
vellum_skia_dawn_platform_key("iOS" "arm64" "" _ios_universal QUIET)
if(_ios_universal)
    message(FATAL_ERROR "Selected an arm64 renderer for a universal iOS build")
endif()
unset(CMAKE_OSX_ARCHITECTURES)
unset(CMAKE_OSX_SYSROOT)

# QUIET: an unlisted platform yields an empty key instead of an error, so an
# optional-GPU configure on it still succeeds.
foreach(_quiet_case IN ITEMS "Linux|riscv64|" "Linux|armv7l|" "Windows|x86|" "Darwin|i386|"
        "FreeBSD|amd64|" "iOS|arm64|")
    string(REPLACE "|" ";" _quiet_args "${_quiet_case}")
    list(GET _quiet_args 0 _s)
    list(GET _quiet_args 1 _p)
    vellum_skia_dawn_platform_key("${_s}" "${_p}" "" _quiet_key QUIET)
    if(NOT _quiet_key STREQUAL "")
        message(FATAL_ERROR "QUIET ${_quiet_case} returned ${_quiet_key}")
    endif()
endforeach()

# The lock reader runs on synthetic locks written to the work directory (the
# repository lock has no non-macOS rows yet). Each case below is one rule of the
# release/row contract that scripts/check_renderer_lock.py enforces too, run in
# a child cmake so a FATAL_ERROR does not end this script.
include("${CMAKE_CURRENT_LIST_DIR}/../gpu-runtime/cmake/GpuRuntimeRendererLock.cmake")
if(NOT WORK_DIR)
    set(WORK_DIR "$ENV{TMPDIR}")
endif()
set(_work "${WORK_DIR}/skia-dawn-selection")
# A failed earlier run may have left files behind; every run starts clean.
file(REMOVE_RECURSE "${_work}")
file(MAKE_DIRECTORY "${_work}")

if(CMAKE_HOST_SYSTEM_NAME STREQUAL "Darwin")
    foreach(_arch IN ITEMS arm64 x86_64)
        execute_process(COMMAND "${CMAKE_COMMAND}" -G "Unix Makefiles"
            -S "${CMAKE_CURRENT_LIST_DIR}/framework_test_architecture"
            -B "${_work}/framework-tests-${_arch}"
            -DTEST_SYSTEM=Darwin -DTEST_HOST=arm64
            "-DTEST_ARCH=${_arch}" "-DEXPECTED_ARCH=${_arch}"
            RESULT_VARIABLE result OUTPUT_VARIABLE output ERROR_VARIABLE error)
        if(NOT result STREQUAL "0")
            message(FATAL_ERROR "framework test architecture for ${_arch} failed:\n${output}${error}")
        endif()
    endforeach()
endif()

foreach(_path IN ITEMS CMakeLists.txt apps/gpu-adapter-probe/CMakeLists.txt
        apps/gpu-native/CMakeLists.txt cmake/VellumSkiaDawn.cmake
        graphics/CMakeLists.txt graphics/tests/CMakeLists.txt tools/mirror/VellumMirror.cmake)
    file(STRINGS "${CMAKE_CURRENT_LIST_DIR}/../${_path}" _pins
        REGEX "OSX_ARCHITECTURES[ \t]+(arm64|[$][{]_vellum_mirror_macos_architectures[}])")
    if(_path STREQUAL "cmake/VellumSkiaDawn.cmake")
        # The iOS provider is intentionally fixed to its arm64 renderer row.
        list(FILTER _pins EXCLUDE REGEX "OSX_ARCHITECTURES[ \t]+arm64\\)")
    endif()
    if(_pins)
        message(FATAL_ERROR "${_path} overrides the configured macOS architecture: ${_pins}")
    endif()
endforeach()

# _lock(<out-path> KEY k [RELEASE r|NONE] [MILESTONE m] [SUFFIX .a|.lib]
#       [SHA hex] [ASSET name] [ROOT path] [DAWN hex] [LIBRARY_DIGEST hex])
function(_lock path)
    cmake_parse_arguments(L "" "KEY;CONFIG;RELEASE;MILESTONE;SUFFIX;SHA;ASSET;ROOT;DAWN;REPOSITORY;LIBRARY_DIGEST"
        "" ${ARGN})
    if(NOT DEFINED L_RELEASE)
        set(L_RELEASE "chrome/m158-attested.2")
    endif()
    if(NOT L_MILESTONE)
        set(L_MILESTONE "chrome/m158")
    endif()
    if(NOT L_CONFIG)
        set(L_CONFIG "Release")
    endif()
    if(NOT L_SUFFIX)
        set(L_SUFFIX ".a")
    endif()
    if(NOT L_SHA)
        string(REPEAT "a" 64 L_SHA)
    endif()
    if(NOT L_ASSET)
        set(L_ASSET "skia-build-${L_KEY}-gpu-release.zip")
    endif()
    if(NOT L_ROOT)
        set(L_ROOT "build/${L_KEY}/lib/Release")
    endif()
    if(NOT L_REPOSITORY)
        set(L_REPOSITORY "https://github.com/example/skia-builder")
    endif()
    set(_names skia dawn_combined svg skresources skshaper skparagraph skunicode_core skunicode_icu)
    set(_archives "")
    set(_i 0)
    foreach(_n IN LISTS _names)
        math(EXPR _i "${_i} + 1")
        string(REPEAT "${_i}" 64 _d)
        string(SUBSTRING "${_d}" 0 64 _d)
        if(L_LIBRARY_DIGEST)
            set(_d "${L_LIBRARY_DIGEST}")
        endif()
        if(_n STREQUAL "dawn_combined" AND L_DAWN)
            set(_d "${L_DAWN}")
        endif()
        if(L_SUFFIX STREQUAL ".lib")
            string(APPEND _archives "\"${_n}.lib\": \"${_d}\",")
        else()
            string(APPEND _archives "\"lib${_n}.a\": \"${_d}\",")
        endif()
    endforeach()
    string(REGEX REPLACE ",$" "" _archives "${_archives}")
    set(_release_json "")
    if(L_RELEASE STREQUAL "NULL")
        set(_release_json "\"release\": null,")
    elseif(NOT L_RELEASE STREQUAL "NONE")
        set(_release_json "\"release\": \"${L_RELEASE}\",")
    endif()
    file(WRITE "${path}" "{\"schema\": \"gpu-runtime.renderer-lock.v1\", \"milestone\": \"${L_MILESTONE}\",
        \"builder\": {\"repository\": \"${L_REPOSITORY}\"},
        \"platforms\": {\"${L_KEY}\": {\"asset\": \"${L_ASSET}\", \"sha256\": \"${L_SHA}\",
        \"configuration\": \"${L_CONFIG}\", \"archive_root\": \"${L_ROOT}\", ${_release_json}
        \"builder_commit\": \"${L_KEY}\", \"archives\": {${_archives}}}}}")
endfunction()

# _case(<name> <mode> <platform> <lock> <fatal-regex|OK>)
function(_case name mode platform lock expect)
    # CMake wraps long messages, so a space in the pattern matches any run of
    # whitespace.
    string(REPLACE " " "[ \n]+" expect "${expect}")
    execute_process(
        COMMAND "${CMAKE_COMMAND}" "-DTEST_ROOT=${CMAKE_CURRENT_LIST_DIR}/.."
            "-DMODE=${mode}" "-DPLATFORM=${platform}" "-DLOCK=${lock}"
            -P "${CMAKE_CURRENT_LIST_DIR}/test_skia_dawn_lock_case.cmake"
        RESULT_VARIABLE _result OUTPUT_VARIABLE _out ERROR_VARIABLE _error)
    if(expect STREQUAL "OK")
        if(NOT _result EQUAL 0)
            message(FATAL_ERROR "${name}: expected success, got: ${_error}")
        endif()
    else()
        if(_result EQUAL 0)
            message(FATAL_ERROR "${name}: accepted; expected /${expect}/")
        endif()
        if(NOT _error MATCHES "${expect}")
            message(FATAL_ERROR "${name}: refused for another reason; expected /${expect}/, got: ${_error}")
        endif()
    endif()
endfunction()
function(_lock_case name platform expect)
    set(_p "${_work}/${name}.json")
    _lock("${_p}" KEY "${platform}" ${ARGN})
    _case("${name}" read "${platform}" "${_p}" "${expect}")
endfunction()

string(REPEAT "0" 64 _zero_sha)
# A good attested row reads, and the numeric milestone stays separate from the
# row's release (the release must never reach the int32 GPU_RUNTIME_SKIA_MILESTONE).
_lock("${_work}/good.json" KEY android-x86_64)
gpu_runtime_read_renderer_lock(PLATFORM android-x86_64 PREFIX _t LOCK "${_work}/good.json")
if(NOT _t_MILESTONE STREQUAL "chrome/m158")
    message(FATAL_ERROR "MILESTONE must stay the top-level milestone, got ${_t_MILESTONE}")
endif()
if(NOT _t_RELEASE STREQUAL "chrome/m158-attested.2")
    message(FATAL_ERROR "RELEASE must be the row release, got ${_t_RELEASE}")
endif()
if(NOT _t_URL STREQUAL
        "https://github.com/example/skia-builder/releases/download/chrome/m158-attested.2/skia-build-android-x86_64-gpu-release.zip")
    message(FATAL_ERROR "row release not used in URL: ${_t_URL}")
endif()
if(NOT _t_ARCHIVE_ROOT STREQUAL "build/android-x86_64/lib/Release")
    message(FATAL_ERROR "android-x86_64 archive root is ${_t_ARCHIVE_ROOT}")
endif()

# macOS: no release, or the milestone itself, reads; RELEASE then is the milestone.
_lock("${_work}/mac-none.json" KEY macos-arm64 RELEASE NONE)
gpu_runtime_read_renderer_lock(PLATFORM macos-arm64 PREFIX _m LOCK "${_work}/mac-none.json")
if(NOT _m_RELEASE STREQUAL "chrome/m158" OR NOT _m_MILESTONE STREQUAL "chrome/m158")
    message(FATAL_ERROR "macOS without a release: ${_m_RELEASE} / ${_m_MILESTONE}")
endif()
_lock_case(mac-same macos-arm64 OK RELEASE chrome/m158)
_lock_case(mac-other-milestone macos-arm64 "macos-arm64 release chrome/m999-attested.7 is not of"
    RELEASE chrome/m999-attested.7)
# An attested release of the milestone is the macOS row's release too.
_lock("${_work}/mac-attested.json" KEY macos-arm64)
gpu_runtime_read_renderer_lock(PLATFORM macos-arm64 PREFIX _a LOCK "${_work}/mac-attested.json")
if(NOT _a_RELEASE STREQUAL "chrome/m158-attested.2" OR NOT _a_MILESTONE STREQUAL "chrome/m158")
    message(FATAL_ERROR "macOS attested release: ${_a_RELEASE} / ${_a_MILESTONE}")
endif()
_lock_case(mac-malformed macos-arm64 "release is malformed" RELEASE latest)
_lock_case(mac-null macos-arm64 "macos-arm64 release is malformed" RELEASE NULL)
# Only Release rows are consumed.
_lock_case(mac-debug macos-arm64 "macos-arm64 configuration is Debug, expected Release" RELEASE NONE CONFIG Debug)
_lock_case(row-debug android-x86_64 "android-x86_64 configuration is Debug, expected Release"
    CONFIG Debug)
_lock_case(row-lowercase-release android-x86_64 "configuration is release, expected Release"
    CONFIG release)

# Non-macOS rows: attested, of the lock's milestone, and present.
_lock_case(row-other-milestone android-x86_64 "release chrome/m999-attested.7 is not of milestone chrome/m158"
    RELEASE chrome/m999-attested.7)
_lock_case(row-mutable-tag android-x86_64 "release is not attested: chrome/m158" RELEASE chrome/m158)
_lock_case(row-no-release android-x86_64 "android-x86_64 names no release" RELEASE NONE)
_lock_case(row-malformed-release android-x86_64 "release is malformed: latest" RELEASE latest)
_lock_case(row-malformed-attested android-x86_64 "release is malformed" RELEASE chrome/m158-attested)
# The top-level milestone is the mutable tag; an attested one is refused, as in
# scripts/check_renderer_lock.py.
_lock_case(top-attested android-x86_64 "milestone is not chrome/mNNN" MILESTONE chrome/m158-attested.1)
_lock_case(top-plain-word android-x86_64 "milestone is not chrome/mNNN" MILESTONE main)
# Digests and names.
_lock_case(zero-asset android-x86_64 "all-zero placeholder" SHA "${_zero_sha}")
_lock_case(asset-name android-x86_64 "asset name is malformed" ASSET "evil/../asset.zip")
_lock_case(repository android-x86_64 "builder repository is malformed" REPOSITORY "http://x/y")
# Windows rows lock .lib names: the reader accepts them and lists them.
_lock("${_work}/win.json" KEY windows-x64 SUFFIX .lib)
gpu_runtime_read_renderer_lock(PLATFORM windows-x64 PREFIX _w LOCK "${_work}/win.json")
list(FIND _w_ARCHIVES "skia.lib" _skia_lib)
list(FIND _w_ARCHIVES "dawn_combined.lib" _dawn_lib)
if(_skia_lib LESS 0 OR _dawn_lib LESS 0 OR "${_w_SHA256_skia.lib}" STREQUAL "")
    message(FATAL_ERROR "windows .lib archives not read: ${_w_ARCHIVES}")
endif()

# has_platform: listed, unlisted, empty.
gpu_runtime_renderer_lock_has_platform(android-x86_64 _has LOCK "${_work}/good.json")
gpu_runtime_renderer_lock_has_platform(linux-x64 _has_missing LOCK "${_work}/good.json")
gpu_runtime_renderer_lock_has_platform("" _has_empty LOCK "${_work}/good.json")
if(NOT _has OR _has_missing OR _has_empty)
    message(FATAL_ERROR "has_platform: row=${_has} missing=${_has_missing} empty=${_has_empty}")
endif()
# The repository lock carries a row for every platform cmake selects, and each
# one reads back whole: an attested release URL, an archive root and the library
# digests the Dawn check needs.
foreach(_platform IN ITEMS macos-arm64 linux-x64 linux-arm64 windows-x64 windows-arm64
        android-arm64-v8a android-x86_64)
    gpu_runtime_renderer_lock_has_platform(${_platform} _has_repo)
    if(NOT _has_repo)
        message(FATAL_ERROR "the repository lock has no ${_platform} row")
    endif()
    gpu_runtime_read_renderer_lock(PLATFORM ${_platform} PREFIX _r)
    if(NOT _r_URL MATCHES "^https://github\\.com/danielraffel/skia-builder/releases/download/chrome/m161-attested\\.3/skia-build-[a-z0-9_.-]+-gpu-release\\.zip$")
        message(FATAL_ERROR "${_platform} URL is ${_r_URL}")
    endif()
    if(_platform MATCHES "^windows-")
        set(_dawn "dawn_combined.lib")
    else()
        set(_dawn "libdawn_combined.a")
    endif()
    if(NOT _r_SHA256_${_dawn} MATCHES "^[0-9a-f]+$" OR NOT _r_ARCHIVE_ROOT MATCHES "^build/")
        message(FATAL_ERROR "${_platform} lock is incomplete: ${_r_ARCHIVE_ROOT}")
    endif()
endforeach()
gpu_runtime_renderer_lock_has_platform(plan9-mips _has_unlisted)
if(_has_unlisted)
    message(FATAL_ERROR "an unlisted platform must read as not locked")
endif()
# A broken lock is fatal, never an unlisted platform.
_case(has-missing-lock has linux-x64 "${_work}/absent.json" "renderer lock not found")
file(WRITE "${_work}/not-json.json" "this is not json")
_case(has-not-json has linux-x64 "${_work}/not-json.json" "not a JSON object")
file(WRITE "${_work}/array.json" "[1, 2]")
_case(has-array has linux-x64 "${_work}/array.json" "not a JSON object")
file(WRITE "${_work}/no-platforms.json" "{\"schema\": \"x\"}")
_case(has-no-platforms has linux-x64 "${_work}/no-platforms.json" "has no platforms")
file(WRITE "${_work}/string-row.json" "{\"platforms\": {\"linux-x64\": \"oops\", \"macos-arm64\": {}}}")
_case(has-string-row has linux-x64 "${_work}/string-row.json" "row linux-x64 is not an object")
_case(has-other-row-is-fine has macos-arm64 "${_work}/string-row.json" "OK")

# Dawn library selection by platform: windows rows name dawn_combined.lib. The
# library's digest is locked under that name only, so selecting libdawn_combined.a
# finds no digest and stops configure.
file(WRITE "${_work}/dawn_combined.lib" "locked dawn bytes")
file(SHA256 "${_work}/dawn_combined.lib" _dawn_sha)
_lock("${_work}/win-dawn.json" KEY windows-x64 SUFFIX .lib DAWN "${_dawn_sha}")
_lock("${_work}/linux-dawn.json" KEY linux-x64 DAWN "${_dawn_sha}")
file(WRITE "${_work}/libdawn_combined.a" "locked dawn bytes")
function(_dawn_project name platform lock library expect)
    set(_dir "${_work}/${name}")
    file(MAKE_DIRECTORY "${_dir}")
    file(WRITE "${_dir}/CMakeLists.txt" "cmake_minimum_required(VERSION 3.25)
project(dawn_case NONE)
${ARGN}
include(\"${CMAKE_CURRENT_LIST_DIR}/../gpu-runtime/cmake/GpuRuntimeDawn.cmake\")
gpu_runtime_find_dawn(PLATFORM ${platform} LOCK \"${lock}\" LIBRARY \"${library}\")
if(NOT GPU_RUNTIME_HAS_DAWN OR NOT GPU_RUNTIME_DAWN_LIBRARY STREQUAL \"${library}\")
    message(FATAL_ERROR \"dawn not selected: ${library}\")
endif()
if(NOT GPU_RUNTIME_SKIA_MILESTONE STREQUAL \"158\")
    message(FATAL_ERROR \"GPU_RUNTIME_SKIA_MILESTONE is not the numeric milestone: ${GPU_RUNTIME_SKIA_MILESTONE}\")
endif()
if(NOT GPU_RUNTIME_SKIA_RELEASE MATCHES \"^chrome/m158-attested\\\\.2$\")
    message(FATAL_ERROR \"GPU_RUNTIME_SKIA_RELEASE is ${GPU_RUNTIME_SKIA_RELEASE}\")
endif()
")
    execute_process(
        COMMAND "${CMAKE_COMMAND}" -S "${_dir}" -B "${_dir}/build"
        RESULT_VARIABLE _result OUTPUT_QUIET ERROR_VARIABLE _error)
    if(expect STREQUAL "OK")
        if(NOT _result EQUAL 0)
            message(FATAL_ERROR "${name}: expected success, got: ${_error}")
        endif()
    else()
        string(REPLACE " " "[ \n]+" _pattern "${expect}")
        if(_result EQUAL 0 OR NOT _error MATCHES "${_pattern}")
            message(FATAL_ERROR "${name}: expected /${expect}/, got ${_result}: ${_error}")
        endif()
    endif()
endfunction()
# A Windows Dawn also links gpu-runtime's exception object: the target in its own
# build, the file beside the module in a package. The target has to exist only.
set(_on_windows "set(APPLE FALSE)\nset(WIN32 TRUE)")
_dawn_project(dawn-windows windows-x64 "${_work}/win-dawn.json" "${_work}/dawn_combined.lib" OK
    "${_on_windows}\nadd_custom_target(gpu-runtime-windows-std-exceptions)")
_dawn_project(dawn-windows-no-exception-object windows-x64 "${_work}/win-dawn.json"
    "${_work}/dawn_combined.lib" "the package lacks .*windows_std_exceptions.obj" "${_on_windows}")
_dawn_project(dawn-linux linux-x64 "${_work}/linux-dawn.json" "${_work}/libdawn_combined.a" OK
    "set(APPLE FALSE)\nset(WIN32 FALSE)")
# A row that locks only the other platform's name finds no digest: the windows
# lock holds dawn_combined.lib, never libdawn_combined.a.
_dawn_project(dawn-wrong-digest windows-x64 "${_work}/win.json" "${_work}/dawn_combined.lib"
    "does not match the lock")

# Configure the iOS renderer and Dawn targets with a digest-locked stand-in.
# No compiler or Apple SDK is required to inspect their framework link inputs.
set(_ios "${_work}/ios-provider")
file(MAKE_DIRECTORY "${_ios}/cmake" "${_ios}/gpu-runtime")
file(COPY "${CMAKE_CURRENT_LIST_DIR}/../gpu-runtime/cmake" DESTINATION "${_ios}/gpu-runtime")
file(COPY "${CMAKE_CURRENT_LIST_DIR}/../cmake/VellumSkiaDawn.cmake"
    "${CMAKE_CURRENT_LIST_DIR}/../cmake/VellumIosStaticProvider.cmake"
    "${CMAKE_CURRENT_LIST_DIR}/../cmake/skia_dawn_provider_ios.exports"
    "${CMAKE_CURRENT_LIST_DIR}/../cmake/skia_dawn_provider_ios_anchor.cpp" DESTINATION "${_ios}/cmake")
file(COPY "${CMAKE_CURRENT_LIST_DIR}/../cmake/VellumSkiaDawnPlatform.cmake"
    DESTINATION "${_ios}/cmake")
set(_ios_key ios-simulator-arm64)
set(_ios_root build/ios-gpu/lib/Release/simulator-arm64)
_lock("${_ios}/gpu-runtime/renderer-lock.json" KEY "${_ios_key}" ROOT "${_ios_root}"
    LIBRARY_DIGEST "${_dawn_sha}")
foreach(_lib IN ITEMS skia dawn_combined svg skresources skshaper skparagraph skunicode_core skunicode_icu)
    file(WRITE "${_ios}/asset/${_ios_root}/lib${_lib}.a" "locked dawn bytes")
endforeach()
file(WRITE "${_ios}/asset/build/include/include/core/SkCanvas.h" "")
file(WRITE "${_ios}/asset/build/include/third_party/externals/dawn/include/dawn/native/DawnNative.h" "")
file(WRITE "${_ios}/asset/build/include/dawn/dawn_proc_table.h" "")
file(WRITE "${_ios}/cmake/skia_dawn_provider.cpp" "")
file(WRITE "${_ios}/cmake/CheckLinkerFlag.cmake" [=[
function(check_linker_flag language flag output)
    set(${output} TRUE PARENT_SCOPE)
endfunction()
]=])
file(WRITE "${_ios}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.25)
project(ios_provider NONE)
# NONE avoids compiler and SDK discovery. Supply the static-linker variables
# that language initialization would normally provide to the host generator.
include(CMakeInitializeConfigs)
cmake_initialize_per_config_variable(CMAKE_STATIC_LINKER_FLAGS "Fixture static linker flags")
set(CMAKE_INSTALL_FULL_LIBDIR "${CMAKE_INSTALL_PREFIX}/lib")
set(CMAKE_INSTALL_INCLUDEDIR include)
list(PREPEND CMAKE_MODULE_PATH "${CMAKE_SOURCE_DIR}/cmake")
set(CMAKE_SYSTEM_NAME iOS)
set(CMAKE_SYSTEM_PROCESSOR "")
set(CMAKE_OSX_SYSROOT iphonesimulator)
set(CMAKE_OSX_ARCHITECTURES arm64)
set(APPLE TRUE)
# A Windows host cross-configuring iOS still has WIN32 set; mirror that here so the
# Windows-only provider steps are proven to stay off for a non-Windows target.
set(WIN32 TRUE)
set(VELLUM_REQUIRE_GPU ON)
set(VELLUM_SKIA_DIR "${CMAKE_SOURCE_DIR}/asset")
set(VELLUM_MACOS_DEPLOYMENT_TARGET 13.3)
set(CMAKE_OSX_DEPLOYMENT_TARGET 13.0)
include(cmake/VellumSkiaDawn.cmake)
include(gpu-runtime/cmake/GpuRuntimeDawn.cmake)
gpu_runtime_find_dawn(PLATFORM ios-simulator-arm64 SKIA_DIR "${VELLUM_SKIA_DIR}" REQUIRED)
# A static archive passes its frameworks on to the consumer's link.
get_target_property(_provider vellum-skia-dawn-provider INTERFACE_LINK_LIBRARIES)
get_target_property(_provider_type vellum-skia-dawn-provider TYPE)
if(NOT _provider_type STREQUAL "STATIC_LIBRARY")
    message(FATAL_ERROR "The iOS provider is a ${_provider_type}, not a static archive")
endif()
if(_provider MATCHES "d3d12|fontconfig|vulkan")
    message(FATAL_ERROR "The iOS provider links another platform's libraries: ${_provider}")
endif()
if(_provider MATCHES "[.]a(;|$)")
    message(FATAL_ERROR "A consumer would link the renderer archives twice: ${_provider}")
endif()
get_target_property(_whole vellum-skia-dawn-provider-code VELLUM_IOS_WHOLE_ARCHIVES)
get_target_property(_lazy vellum-skia-dawn-provider-code VELLUM_IOS_ARCHIVES)
if(NOT _whole MATCHES "libskia[.]a" OR NOT _whole MATCHES "libdawn_combined[.]a" OR
   _whole MATCHES "libsvg[.]a" OR NOT _lazy MATCHES "libsvg[.]a")
    message(FATAL_ERROR "The iOS provider object is not built from the locked archives: ${_whole} / ${_lazy}")
endif()
get_target_property(_dawn VellumGpuRuntime::Dawn INTERFACE_LINK_LIBRARIES)
if(NOT VELLUM_HAS_SKIA_DAWN OR NOT GPU_RUNTIME_HAS_DAWN)
    message(FATAL_ERROR "iOS renderer inputs were not selected")
endif()
if(NOT _provider MATCHES "-framework UIKit")
    message(FATAL_ERROR "The iOS provider does not link UIKit")
endif()
foreach(_links IN ITEMS "${_provider}" "${_dawn}")
    if(_links MATCHES "-framework (Cocoa|IOKit)" OR NOT _links MATCHES "-framework Metal")
        message(FATAL_ERROR "Invalid iOS framework link inputs: ${_links}")
    endif()
endforeach()
get_target_property(_deployment vellum-skia-dawn-provider MACOSX_DEPLOYMENT_TARGET)
if(_deployment)
    message(FATAL_ERROR "The iOS provider inherited a macOS deployment target")
endif()
set_target_properties(vellum-skia-dawn-provider-code PROPERTIES LINKER_LANGUAGE CXX)
set(CMAKE_CXX_CREATE_STATIC_LIBRARY "<CMAKE_AR> <TARGET> <OBJECTS>")
# Visual Studio requires these even though this fixture never compiles or links.
foreach(_flag IN ITEMS CMAKE_STATIC_LINKER_FLAGS CMAKE_STATIC_LINKER_FLAGS_DEBUG
        CMAKE_STATIC_LINKER_FLAGS_RELEASE CMAKE_STATIC_LINKER_FLAGS_MINSIZEREL
        CMAKE_STATIC_LINKER_FLAGS_RELWITHDEBINFO)
    if(NOT DEFINED ${_flag})
        message(FATAL_ERROR "Configure-only provider lacks ${_flag}")
    endif()
endforeach()
]=])
execute_process(COMMAND "${CMAKE_COMMAND}" -S "${_ios}" -B "${_ios}/build"
    RESULT_VARIABLE _ios_result OUTPUT_VARIABLE _ios_output ERROR_VARIABLE _ios_error)
if(NOT _ios_result EQUAL 0)
    message(FATAL_ERROR "iOS provider configure failed: ${_ios_error}")
endif()
if(NOT _ios_output MATCHES "locked Skia Graphite [+] Dawn for ios-simulator-arm64")
    message(FATAL_ERROR "iOS renderer status did not name its selected row: ${_ios_output}")
endif()

if(CMAKE_HOST_SYSTEM_NAME STREQUAL "Darwin")
    execute_process(COMMAND xcrun --sdk iphonesimulator --show-sdk-path
        RESULT_VARIABLE _sim_sdk_result OUTPUT_QUIET ERROR_QUIET)
    if(_sim_sdk_result EQUAL 0)
        file(COPY "${CMAKE_CURRENT_LIST_DIR}/../gpu-runtime/"
            DESTINATION "${_ios}/gpu-runtime" PATTERN "renderer-lock.json" EXCLUDE)
        file(WRITE "${_ios}/device/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.25)
project(ios_device_link LANGUAGES CXX OBJCXX)
set(Vellum_VERSION 0.1.0)
set(GPU_RUNTIME_SKIA_DIR "${CMAKE_CURRENT_LIST_DIR}/../asset")
set(GPU_RUNTIME_BUILD_PROVIDER ON)
set(GPU_RUNTIME_REQUIRE_DEVICE ON)
add_subdirectory(../gpu-runtime gpu-runtime)
foreach(target IN ITEMS gpu-runtime-device gpu-runtime-device-provider)
    get_target_property(links "${target}" LINK_LIBRARIES)
    foreach(framework IN ITEMS UIKit Metal QuartzCore)
        if(NOT "-framework ${framework}" IN_LIST links)
            message(FATAL_ERROR "${target} is missing ${framework}: ${links}")
        endif()
    endforeach()
    if("-framework Cocoa" IN_LIST links)
        message(FATAL_ERROR "${target} links Cocoa on iOS")
    endif()
endforeach()
]=])
        execute_process(COMMAND "${CMAKE_COMMAND}" -S "${_ios}/device" -B "${_ios}/device-build"
            -DCMAKE_SYSTEM_NAME=iOS -DCMAKE_OSX_SYSROOT=iphonesimulator
            -DCMAKE_OSX_ARCHITECTURES=arm64 -DCMAKE_OSX_DEPLOYMENT_TARGET=16.3
            -DCMAKE_XCODE_ATTRIBUTE_CODE_SIGNING_ALLOWED=NO
            RESULT_VARIABLE _device_result OUTPUT_VARIABLE _device_output ERROR_VARIABLE _device_error)
        if(NOT _device_result EQUAL 0)
            message(FATAL_ERROR "iOS device target configure failed:
${_device_output}${_device_error}")
        endif()
    endif()
endif()

file(REMOVE_RECURSE "${_work}")

set(_unknown_error "")
execute_process(
    COMMAND "${CMAKE_COMMAND}" "-DTEST_ROOT=${CMAKE_CURRENT_LIST_DIR}/.."
        -P "${CMAKE_CURRENT_LIST_DIR}/test_skia_dawn_platform_unknown.cmake"
    RESULT_VARIABLE _unknown_result
    OUTPUT_VARIABLE _unknown_output
    ERROR_VARIABLE _unknown_error)
if(_unknown_result EQUAL 0 OR NOT _unknown_error MATCHES "unsupported GPU platform")
    message(FATAL_ERROR "unknown platform was accepted: ${_unknown_error}")
endif()

# Installed images name their search directories in the target's own spelling.
# A script has no targets, so record the property the function would set.
function(set_target_properties target)
    set_property(GLOBAL PROPERTY VELLUM_TEST_RPATH "${ARGN}")
endfunction()
foreach(_case IN ITEMS "TRUE|@loader_path;@loader_path/../mirror/lib;@executable_path/../lib"
                       "FALSE|$ORIGIN;$ORIGIN/../mirror/lib;$ORIGIN/../lib")
    string(REPLACE "|" ";" _parts "${_case}")
    list(POP_FRONT _parts APPLE)
    vellum_set_install_rpath(image "@loader_path" "@loader_path/../mirror/lib" "@executable_path/../lib")
    get_property(_actual GLOBAL PROPERTY VELLUM_TEST_RPATH)
    if(NOT _actual STREQUAL "PROPERTIES;INSTALL_RPATH;${_parts}")
        message(FATAL_ERROR "APPLE=${APPLE} install search path: ${_actual}")
    endif()
endforeach()

# In a build from source, VellumGpuRuntime::Dawn carries an object of a target
# built there. A try_compile that requires Dawn must still configure, and a
# program must still link the object. The control appends the direct
# $<TARGET_OBJECTS> entry and must fail.
set(_probe "${_work}/dawn-try-compile")
file(WRITE "${_probe}/object.cpp" "int from_the_object() { return 0; }\n")
file(WRITE "${_probe}/dawn.cpp" "int from_dawn() { return 0; }\n")
file(WRITE "${_probe}/main.cpp" "int from_the_object(); int main() { return from_the_object(); }\n")
file(WRITE "${_probe}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.25)
project(dawn_try_compile LANGUAGES CXX)
include(CheckCXXSourceCompiles)
set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)
try_compile(_built "${CMAKE_BINARY_DIR}/dawn-library" "${CMAKE_SOURCE_DIR}/dawn.cpp"
    COPY_FILE "${CMAKE_BINARY_DIR}/fake-dawn${CMAKE_STATIC_LIBRARY_SUFFIX}")
unset(CMAKE_TRY_COMPILE_TARGET_TYPE)
if(NOT _built)
    message(FATAL_ERROR "The stand-in Dawn library did not build")
endif()
add_library(gpu-runtime-windows-std-exceptions OBJECT object.cpp)
# The Windows system libraries the Dawn target names.
add_library(dxguid INTERFACE IMPORTED GLOBAL)
add_library(onecore INTERFACE IMPORTED GLOBAL)
set(APPLE FALSE)
set(ANDROID FALSE)
set(WIN32 TRUE)
include("${DAWN_MODULE}")
_gpu_runtime_define_dawn(
    "${CMAKE_BINARY_DIR}/fake-dawn${CMAKE_STATIC_LIBRARY_SUFFIX}" "" stand-in)
set(CMAKE_REQUIRED_LIBRARIES VellumGpuRuntime::Dawn)
check_cxx_source_compiles("int main() { return 0; }" DAWN_TRY_COMPILES)
if(NOT DAWN_TRY_COMPILES)
    message(FATAL_ERROR "A try_compile that requires Dawn failed")
endif()
add_executable(program main.cpp)
target_link_libraries(program PRIVATE VellumGpuRuntime::Dawn)
if(CONTROL)
    set_property(TARGET VellumGpuRuntime::Dawn APPEND PROPERTY INTERFACE_LINK_LIBRARIES
        "$<TARGET_OBJECTS:gpu-runtime-windows-std-exceptions>")
    check_cxx_source_compiles("int main() { return 0; }" DAWN_CONTROL_COMPILES)
endif()
]=])
set(_dawn_module "${CMAKE_CURRENT_LIST_DIR}/../gpu-runtime/cmake/GpuRuntimeDawn.cmake")
foreach(_control IN ITEMS OFF ON)
    execute_process(COMMAND "${CMAKE_COMMAND}" -S "${_probe}" -B "${_probe}/control-${_control}"
            "-DDAWN_MODULE=${_dawn_module}" "-DCONTROL=${_control}"
        RESULT_VARIABLE _result OUTPUT_VARIABLE _output ERROR_VARIABLE _error)
    if(_control AND (_result EQUAL 0 OR NOT "${_output}${_error}" MATCHES "TARGET_OBJECTS"))
        message(FATAL_ERROR "The direct TARGET_OBJECTS entry configured: ${_output}${_error}")
    endif()
    if(NOT _control AND NOT _result EQUAL 0)
        message(FATAL_ERROR "A try_compile that requires Dawn: ${_output}${_error}")
    endif()
endforeach()
execute_process(COMMAND "${CMAKE_COMMAND}" --build "${_probe}/control-OFF" --config Debug --target program
    RESULT_VARIABLE _result OUTPUT_VARIABLE _output ERROR_VARIABLE _error)
if(NOT _result EQUAL 0)
    message(FATAL_ERROR "A program that links Dawn lost the object: ${_output}${_error}")
endif()
