set(VELLUM_SKIA_ARCHIVE "" CACHE FILEPATH
    "Path to the pinned Skia/Dawn release archive")
set(VELLUM_SKIA_DIR "" CACHE PATH
    "Development-only path to the extracted pinned Skia/Dawn archive")

# The pin is read from gpu-runtime/renderer-lock.json, the only place the
# milestone and the skia-builder digests are written.
include("${CMAKE_CURRENT_LIST_DIR}/../gpu-runtime/cmake/GpuRuntimeRendererLock.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/VellumSkiaDawnPlatform.cmake")
vellum_skia_dawn_platform_key("${CMAKE_SYSTEM_NAME}" "${CMAKE_SYSTEM_PROCESSOR}"
    "${ANDROID_ABI}" _vellum_platform QUIET)
gpu_runtime_renderer_lock_has_platform("${_vellum_platform}" _vellum_platform_locked)
if(NOT _vellum_platform_locked)
    set(_vellum_platform "")
endif()
if(NOT _vellum_platform)
    # No locked artifact for this target: the GPU is unavailable, which is an
    # error only when it is required.
    set(VELLUM_HAS_SKIA_DAWN OFF)
    if(VELLUM_REQUIRE_GPU)
        message(FATAL_ERROR
            "Vellum: no locked Skia/Dawn artifact for ${CMAKE_SYSTEM_NAME}/"
            "${CMAKE_SYSTEM_PROCESSOR}/${ANDROID_ABI}")
    endif()
    message(STATUS "Vellum: no locked Skia/Dawn artifact for "
        "${CMAKE_SYSTEM_NAME}/${CMAKE_SYSTEM_PROCESSOR}; GPU backend disabled")
    return()
endif()
gpu_runtime_read_renderer_lock(PLATFORM "${_vellum_platform}" PREFIX _vellum_renderer)
if(_vellum_platform MATCHES "^windows-")
    set(_vellum_archive_suffix ".lib")
else()
    set(_vellum_archive_suffix ".a")
endif()
foreach(_vellum_locked IN ITEMS skia dawn_combined svg skresources skshaper skparagraph
        skunicode_core skunicode_icu)
    if(_vellum_archive_suffix STREQUAL ".lib")
        set(_vellum_locked_name "${_vellum_locked}.lib")
    else()
        set(_vellum_locked_name "lib${_vellum_locked}.a")
    endif()
    if(NOT DEFINED "_vellum_renderer_SHA256_${_vellum_locked_name}")
        message(FATAL_ERROR
            "Vellum: renderer lock does not contain ${_vellum_locked_name}")
    endif()
endforeach()
set(_vellum_expected_archive_sha256 "${_vellum_renderer_SHA256}")
set(_vellum_skia_name "skia${_vellum_archive_suffix}")
set(_vellum_dawn_name "dawn_combined${_vellum_archive_suffix}")
set(_vellum_svg_name "svg${_vellum_archive_suffix}")
set(_vellum_skresources_name "skresources${_vellum_archive_suffix}")
set(_vellum_skshaper_name "skshaper${_vellum_archive_suffix}")
set(_vellum_skparagraph_name "skparagraph${_vellum_archive_suffix}")
set(_vellum_skunicode_core_name "skunicode_core${_vellum_archive_suffix}")
set(_vellum_skunicode_icu_name "skunicode_icu${_vellum_archive_suffix}")
if(NOT _vellum_archive_suffix STREQUAL ".lib")
    set(_vellum_skia_name "libskia.a")
    set(_vellum_dawn_name "libdawn_combined.a")
    set(_vellum_svg_name "libsvg.a")
    set(_vellum_skresources_name "libskresources.a")
    set(_vellum_skshaper_name "libskshaper.a")
    set(_vellum_skparagraph_name "libskparagraph.a")
    set(_vellum_skunicode_core_name "libskunicode_core.a")
    set(_vellum_skunicode_icu_name "libskunicode_icu.a")
endif()
set(_vellum_expected_skia_sha256 "${_vellum_renderer_SHA256_${_vellum_skia_name}}")
set(_vellum_expected_dawn_sha256 "${_vellum_renderer_SHA256_${_vellum_dawn_name}}")
set(_vellum_expected_svg_sha256 "${_vellum_renderer_SHA256_${_vellum_svg_name}}")
set(_vellum_expected_skresources_sha256 "${_vellum_renderer_SHA256_${_vellum_skresources_name}}")
set(_vellum_expected_skshaper_sha256 "${_vellum_renderer_SHA256_${_vellum_skshaper_name}}")
set(_vellum_expected_skparagraph_sha256 "${_vellum_renderer_SHA256_${_vellum_skparagraph_name}}")
set(_vellum_expected_skunicode_core_sha256 "${_vellum_renderer_SHA256_${_vellum_skunicode_core_name}}")
set(_vellum_expected_skunicode_icu_sha256 "${_vellum_renderer_SHA256_${_vellum_skunicode_icu_name}}")

if(VELLUM_SKIA_ARCHIVE)
    if(NOT EXISTS "${VELLUM_SKIA_ARCHIVE}")
        message(FATAL_ERROR
            "Vellum: VELLUM_SKIA_ARCHIVE does not exist: ${VELLUM_SKIA_ARCHIVE}")
    endif()
    file(SHA256 "${VELLUM_SKIA_ARCHIVE}" _vellum_archive_sha256)
    if(NOT _vellum_archive_sha256 STREQUAL _vellum_expected_archive_sha256)
        message(FATAL_ERROR
            "Vellum: pinned Skia/Dawn archive digest mismatch; expected "
            "${_vellum_expected_archive_sha256}, got ${_vellum_archive_sha256}")
    endif()
    set(VELLUM_SKIA_DIR "${CMAKE_CURRENT_BINARY_DIR}/_deps/vellum-skia")
    file(REMOVE_RECURSE "${VELLUM_SKIA_DIR}")
    file(MAKE_DIRECTORY "${VELLUM_SKIA_DIR}")
    file(ARCHIVE_EXTRACT
        INPUT "${VELLUM_SKIA_ARCHIVE}"
        DESTINATION "${VELLUM_SKIA_DIR}")
endif()

set(VELLUM_HAS_SKIA_DAWN OFF)
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND CMAKE_OSX_ARCHITECTURES AND
   NOT CMAKE_OSX_ARCHITECTURES MATCHES "^(arm64|x86_64)$")
    message(FATAL_ERROR
        "Vellum: the macOS GPU build requires one architecture, arm64 or x86_64; "
        "requested CMAKE_OSX_ARCHITECTURES=${CMAKE_OSX_ARCHITECTURES}")
endif()
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND CMAKE_OSX_DEPLOYMENT_TARGET AND
   CMAKE_OSX_DEPLOYMENT_TARGET VERSION_LESS VELLUM_MACOS_DEPLOYMENT_TARGET)
    message(FATAL_ERROR
        "Vellum: the GPU artifact requires macOS ${VELLUM_MACOS_DEPLOYMENT_TARGET} or newer")
endif()

if(NOT VELLUM_SKIA_DIR)
    if(VELLUM_REQUIRE_GPU)
        message(FATAL_ERROR
            "Vellum: VELLUM_REQUIRE_GPU=ON requires VELLUM_SKIA_DIR")
    endif()
    return()
endif()

set(_vellum_skia_include "${VELLUM_SKIA_DIR}/build/include")
set(_vellum_skia_release_dir "${VELLUM_SKIA_DIR}/${_vellum_renderer_ARCHIVE_ROOT}")
set(_vellum_skia_libdir "")
foreach(_vellum_candidate IN ITEMS
        "${_vellum_skia_release_dir}"
        "${_vellum_skia_release_dir}/${CMAKE_SYSTEM_PROCESSOR}"
        "${_vellum_skia_release_dir}/arm64"
        "${_vellum_skia_release_dir}/x86_64")
    if(EXISTS "${_vellum_candidate}/${_vellum_skia_name}" AND
       EXISTS "${_vellum_candidate}/${_vellum_dawn_name}")
        set(_vellum_skia_libdir "${_vellum_candidate}")
        break()
    endif()
endforeach()
set(_vellum_skia_core "${_vellum_skia_libdir}/${_vellum_skia_name}")
set(_vellum_dawn_core "${_vellum_skia_libdir}/${_vellum_dawn_name}")
set(_vellum_svg "${_vellum_skia_libdir}/${_vellum_svg_name}")
set(_vellum_skresources "${_vellum_skia_libdir}/${_vellum_skresources_name}")
set(_vellum_skshaper "${_vellum_skia_libdir}/${_vellum_skshaper_name}")
set(_vellum_skparagraph "${_vellum_skia_libdir}/${_vellum_skparagraph_name}")
set(_vellum_skunicode_core "${_vellum_skia_libdir}/${_vellum_skunicode_core_name}")
set(_vellum_skunicode_icu "${_vellum_skia_libdir}/${_vellum_skunicode_icu_name}")

if(NOT _vellum_skia_libdir OR
   NOT EXISTS "${_vellum_skia_core}" OR
   NOT EXISTS "${_vellum_dawn_core}" OR
   NOT EXISTS "${_vellum_svg}" OR
   NOT EXISTS "${_vellum_skresources}" OR
   NOT EXISTS "${_vellum_skshaper}" OR
   NOT EXISTS "${_vellum_skparagraph}" OR
   NOT EXISTS "${_vellum_skunicode_core}" OR
   NOT EXISTS "${_vellum_skunicode_icu}" OR
   NOT EXISTS "${_vellum_skia_include}/include/core/SkCanvas.h" OR
   NOT EXISTS "${_vellum_skia_include}/third_party/externals/dawn/include/dawn/native/DawnNative.h")
    if(VELLUM_REQUIRE_GPU)
        message(FATAL_ERROR
            "Vellum: VELLUM_SKIA_DIR does not contain the required "
            "Skia Graphite + Dawn artifact tuple: ${VELLUM_SKIA_DIR}")
    endif()
    message(WARNING
        "Vellum: GPU backend unavailable; VELLUM_SKIA_DIR does not contain "
        "the required Skia Graphite + Dawn artifact tuple: "
        "${VELLUM_SKIA_DIR}")
    return()
endif()

file(SHA256 "${_vellum_skia_core}" _vellum_skia_sha256)
file(SHA256 "${_vellum_dawn_core}" _vellum_dawn_sha256)
file(SHA256 "${_vellum_svg}" _vellum_svg_sha256)
file(SHA256 "${_vellum_skresources}" _vellum_skresources_sha256)
file(SHA256 "${_vellum_skshaper}" _vellum_skshaper_sha256)
file(SHA256 "${_vellum_skparagraph}" _vellum_skparagraph_sha256)
file(SHA256 "${_vellum_skunicode_core}" _vellum_skunicode_core_sha256)
file(SHA256 "${_vellum_skunicode_icu}" _vellum_skunicode_icu_sha256)
if(NOT _vellum_skia_sha256 STREQUAL _vellum_expected_skia_sha256 OR
   NOT _vellum_dawn_sha256 STREQUAL _vellum_expected_dawn_sha256 OR
   NOT _vellum_svg_sha256 STREQUAL _vellum_expected_svg_sha256 OR
   NOT _vellum_skresources_sha256 STREQUAL _vellum_expected_skresources_sha256 OR
   NOT _vellum_skshaper_sha256 STREQUAL _vellum_expected_skshaper_sha256 OR
   NOT _vellum_skparagraph_sha256 STREQUAL _vellum_expected_skparagraph_sha256 OR
   NOT _vellum_skunicode_core_sha256 STREQUAL _vellum_expected_skunicode_core_sha256 OR
   NOT _vellum_skunicode_icu_sha256 STREQUAL _vellum_expected_skunicode_icu_sha256)
    message(FATAL_ERROR
        "Vellum: extracted Skia/Dawn libraries do not match the locked "
        "${_vellum_renderer_MILESTONE} ${_vellum_platform} tuple")
endif()

# This public headers-only target lets an embedding host compile its Dawn
# bootstrap and compute code. It intentionally supplies declarations only: the
# sole archive definitions live in Vellum::SkiaDawnProvider.
add_library(vellum-dawn-headers INTERFACE)
add_library(Vellum::DawnHeaders ALIAS vellum-dawn-headers)
set_target_properties(vellum-dawn-headers PROPERTIES EXPORT_NAME DawnHeaders)
target_include_directories(vellum-dawn-headers INTERFACE
    $<BUILD_INTERFACE:${_vellum_skia_include}>
    $<BUILD_INTERFACE:${_vellum_skia_include}/third_party/externals/dawn/include>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}/vellum/dawn>)
target_compile_definitions(vellum-dawn-headers INTERFACE SK_GRAPHITE=1 SK_DAWN=1)
install(DIRECTORY "${_vellum_skia_include}/third_party/externals/dawn/include/"
    DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/vellum/dawn")
install(DIRECTORY "${_vellum_skia_include}/dawn/"
    DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/vellum/dawn/dawn")
install(DIRECTORY "${_vellum_skia_include}/webgpu/"
    DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/vellum/dawn/webgpu")

# One installed dylib owns the locked archives for both GPU and mirror users.
# Whole-archive linking keeps implementations available to the provider's
# clients. The Mach-O export list makes every other definition private, so dyld
# cannot coalesce its weak definitions with a host's Skia or Dawn build.
# On iOS the provider is a static archive instead, built from a second target
# (VellumIosStaticProvider.cmake). VELLUM_PROVIDER_CODE names the target that
# compiles the provider's sources: that one on iOS, the provider elsewhere.
if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    set(VELLUM_PROVIDER_CODE vellum-skia-dawn-provider-code)
    include("${CMAKE_CURRENT_LIST_DIR}/VellumIosStaticProvider.cmake")
    vellum_ios_add_static_provider("${CMAKE_CURRENT_LIST_DIR}/skia_dawn_provider.cpp")
else()
    set(VELLUM_PROVIDER_CODE vellum-skia-dawn-provider)
    add_library(vellum-skia-dawn-provider SHARED
        "${CMAKE_CURRENT_LIST_DIR}/skia_dawn_provider.cpp")
endif()
add_library(Vellum::SkiaDawnProvider ALIAS vellum-skia-dawn-provider)
if(APPLE AND NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    target_compile_options(vellum-skia-dawn-provider PRIVATE
        "$<$<CONFIG:Release>:-g>")
    set(_vellum_provider_exports_source "${CMAKE_CURRENT_LIST_DIR}/skia_dawn_provider.exports")
    set(_vellum_provider_export_rules_file "${CMAKE_BINARY_DIR}/vellum-skia-dawn-provider.rules")
    set(_vellum_provider_exports "${CMAKE_BINARY_DIR}/vellum-skia-dawn-provider.exports")
    # The rules the link starts from: the committed list, and in a tracing
    # build the Perfetto names. The provider holds the runtime unit and with it the
    # process's one Perfetto, which a plug-in's own trace macros reach through
    # these exports (the trace-consumer framework test links against them).
    file(READ "${_vellum_provider_exports_source}" _vellum_provider_export_rules)
    if(VELLUM_ENABLE_TRACING)
        string(APPEND _vellum_provider_export_rules
            "\n# Perfetto, for a tracing build.\n"
            "__ZN8perfetto*\n__ZN[KRVO]8perfetto*\n__ZNK[RO]8perfetto*\n__ZZN8perfetto*\n__ZZNK8perfetto*\n"
            "__ZGVZN8perfetto*\n__ZGVZNK8perfetto*\n__ZT[IVS]N8perfetto*\n__ZTh*_N8perfetto*\n"
            "__ZN9protozero*\n__ZN[KRVO]9protozero*\n__ZNK[RO]9protozero*\n__ZT[IVS]N9protozero*\n")
    endif()
    file(CONFIGURE OUTPUT "${_vellum_provider_export_rules_file}" CONTENT "${_vellum_provider_export_rules}" @ONLY)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${_vellum_provider_exports_source}")
    # Dead-strip against the export list: whole-archive linking pulls every
    # object of the locked archives in, and code no exported symbol,
    # initializer or Objective-C class reaches is dropped (about 12 MB of the
    # image). Exports, static initializers and ObjC metadata are the roots, so
    # nothing a client can reach is lost.
    # The link map records every symbol the provider's inputs define, kept or
    # dead-stripped; scripts/provider_exports.py reads it to judge what the
    # export list leaves out. One map per configuration, so configurations
    # sharing a build directory do not overwrite each other's.
    set(_vellum_map_base "${CMAKE_BINARY_DIR}/vellum-skia-dawn-provider$<$<BOOL:$<CONFIG>>:-$<CONFIG>>")
    set(VELLUM_PROVIDER_LINK_MAPS)
    get_target_property(_vellum_archs vellum-skia-dawn-provider OSX_ARCHITECTURES)
    list(LENGTH _vellum_archs _vellum_arch_count)
    if(_vellum_arch_count GREATER 1)
        foreach(_arch IN LISTS _vellum_archs)
            set(_map "${_vellum_map_base}-${_arch}.map")
            list(APPEND VELLUM_PROVIDER_LINK_MAPS "${_map}")
            target_link_options(vellum-skia-dawn-provider PRIVATE "SHELL:-Xarch_${_arch} '-Wl,-map,${_map}'")
        endforeach()
    else()
        set(VELLUM_PROVIDER_LINK_MAPS "${_vellum_map_base}.map")
        target_link_options(vellum-skia-dawn-provider PRIVATE "LINKER:-map,${VELLUM_PROVIDER_LINK_MAPS}")
    endif()
    target_link_options(vellum-skia-dawn-provider PRIVATE
        "LINKER:-exported_symbols_list,${_vellum_provider_exports}"
        "LINKER:-dead_strip"
        "$<$<CONFIG:Release>:LINKER:-x>")
    set_property(TARGET vellum-skia-dawn-provider APPEND PROPERTY LINK_DEPENDS
        "${_vellum_provider_export_rules_file}"
        "${CMAKE_CURRENT_LIST_DIR}/../scripts/provider_exports.py"
        "${CMAKE_CURRENT_LIST_DIR}/../scripts/macho_proof.py")
    # The pre-link step completes the list from the rules: every strong
    # Vellum-owned definition of the provider's own objects and of the static
    # libraries it links is exported, so a function or method a consumer
    # starts calling needs no list edit. Weak definitions stay private: dyld
    # would share one with a plug-in built on another Vellum version
    # (scripts/provider_exports.py check refuses any). Added once every library is linked, at the end of
    # the top-level directory.
    cmake_language(DEFER DIRECTORY "${CMAKE_SOURCE_DIR}" CALL _vellum_provider_add_link_list)
endif()
# The static libraries linked into the provider, followed through their
# interface links, by target.
function(_vellum_provider_link_inputs out_var)
    get_target_property(_pending vellum-skia-dawn-provider LINK_LIBRARIES)
    set(_seen)
    set(_archives)
    while(_pending)
        list(POP_FRONT _pending _item)
        # A $<LINK_LIBRARY:feature,a;b> or $<LINK_ONLY:a> entry arrives split
        # at its list separators: strip the wrapper from each piece.
        string(REGEX REPLACE "^\\$<LINK_LIBRARY:[^,>]*," "" _item "${_item}")
        string(REGEX REPLACE "^\\$<LINK_ONLY:" "" _item "${_item}")
        string(REGEX REPLACE ">+$" "" _item "${_item}")
        if(NOT TARGET "${_item}")
            continue()
        endif()
        get_target_property(_aliased "${_item}" ALIASED_TARGET)
        if(_aliased)
            set(_item "${_aliased}")
        endif()
        if(_item IN_LIST _seen)
            continue()
        endif()
        list(APPEND _seen "${_item}")
        get_target_property(_type "${_item}" TYPE)
        if(_type STREQUAL "STATIC_LIBRARY")
            list(APPEND _archives "${_item}")
        elseif(NOT _type STREQUAL "INTERFACE_LIBRARY")
            continue()
        endif()
        get_target_property(_links "${_item}" INTERFACE_LINK_LIBRARIES)
        if(_links)
            list(APPEND _pending ${_links})
        endif()
    endwhile()
    set(${out_var} "${_archives}" PARENT_SCOPE)
endfunction()

function(_vellum_provider_add_link_list)
    _vellum_provider_link_inputs(_archives)
    set(_files "$<TARGET_OBJECTS:vellum-skia-dawn-provider>")
    foreach(_archive IN LISTS _archives)
        list(APPEND _files "$<TARGET_FILE:${_archive}>")
    endforeach()
    # Service discovery's Bonjour backend imports the DNSService API, which
    # can raise the Local Network prompt. Where it ships in its own library
    # (Vellum::MirrorServiceDiscovery, macOS), its objects stay unexported
    # here and the link strips them; elsewhere the provider exports them.
    set(_skip)
    if(TARGET vellum-mirror-service-discovery)
        set(_skip --skip-member service_discovery.cpp.o --skip-member bonjour_backend.cpp.o)
    endif()
    add_custom_command(TARGET vellum-skia-dawn-provider PRE_LINK
        COMMAND "${Python3_EXECUTABLE}" -I "${PROJECT_SOURCE_DIR}/scripts/provider_exports.py" link-list
            --rules "${CMAKE_BINARY_DIR}/vellum-skia-dawn-provider.rules"
            --out "${CMAKE_BINARY_DIR}/vellum-skia-dawn-provider.exports"
            ${_skip}
            ${_files}
        COMMENT "Completing the provider's export list"
        COMMAND_EXPAND_LISTS
        VERBATIM)
endfunction()

file(RELATIVE_PATH _vellum_provider_to_mirror_lib
    "${CMAKE_INSTALL_FULL_LIBDIR}"
    "${CMAKE_INSTALL_PREFIX}/mirror/lib")
set(_vellum_provider_install_rpath "@loader_path")
if(NOT _vellum_provider_to_mirror_lib STREQUAL ".")
    list(APPEND _vellum_provider_install_rpath
        "@loader_path/${_vellum_provider_to_mirror_lib}")
endif()
if(NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    vellum_set_install_rpath(vellum-skia-dawn-provider ${_vellum_provider_install_rpath})
endif()
set_target_properties(vellum-skia-dawn-provider PROPERTIES
    EXPORT_NAME SkiaDawnProvider
    INTERFACE_VELLUM_SKIA_DAWN_PROVIDER vellum-skia-dawn-provider)
if(APPLE AND NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    set_target_properties(vellum-skia-dawn-provider PROPERTIES
        MACOSX_RPATH ON)
endif()
# Key on the target, not the host: a Windows host configuring another platform
# keeps WIN32 set and does not carry the Windows-only module.
if(CMAKE_SYSTEM_NAME STREQUAL "Windows")
    include("${CMAKE_CURRENT_LIST_DIR}/VellumWindowsIcuData.cmake")
    vellum_windows_icu_data_stage("${VELLUM_SKIA_DIR}" vellum-skia-icu-data vellum-skia-dawn-provider)
endif()
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    set_target_properties(vellum-skia-dawn-provider PROPERTIES
        MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET})
endif()
set_property(TARGET vellum-skia-dawn-provider APPEND PROPERTY
    COMPATIBLE_INTERFACE_STRING VELLUM_SKIA_DAWN_PROVIDER)
target_include_directories(vellum-skia-dawn-provider PUBLIC
    $<BUILD_INTERFACE:${_vellum_skia_include}>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}/vellum/skia>)
target_link_libraries(vellum-skia-dawn-provider PUBLIC Vellum::DawnHeaders)
if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    target_include_directories(vellum-skia-dawn-provider-code PRIVATE "${_vellum_skia_include}")
    target_link_libraries(vellum-skia-dawn-provider-code PRIVATE Vellum::DawnHeaders)
endif()
install(DIRECTORY "${_vellum_skia_include}/include/"
    DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/vellum/skia/include"
    FILES_MATCHING PATTERN "*.h")
install(DIRECTORY "${_vellum_skia_include}/modules/"
    DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/vellum/skia/modules"
    FILES_MATCHING PATTERN "*.h")
set(_vellum_provider_archives
    "${_vellum_skparagraph}"
    "${_vellum_skshaper}"
    "${_vellum_skunicode_icu}"
    "${_vellum_skunicode_core}"
    "${_vellum_skresources}"
    "${_vellum_skia_core}"
    "${_vellum_dawn_core}")
if(CMAKE_SYSTEM_NAME STREQUAL "Windows")
    # Keeps the archives' std::runtime_error out of the image.
    target_link_libraries(vellum-skia-dawn-provider PRIVATE
        "$<TARGET_OBJECTS:gpu-runtime-windows-std-exceptions>")
    # The map records which library each symbol was taken from.
    set(VELLUM_WINDOWS_PROVIDER_MAP
        "${CMAKE_BINARY_DIR}/vellum-skia-dawn-provider$<$<BOOL:$<CONFIG>>:-$<CONFIG>>.map")
    target_link_options(vellum-skia-dawn-provider PRIVATE
        "LINKER:/MAP:${VELLUM_WINDOWS_PROVIDER_MAP}")
endif()
# ${_vellum_svg_name} bundles copies of Skia/resource objects. Its factory anchor
# selects SVG objects normally, resolving dependencies through the owners
# above instead of force-loading the embedded duplicate implementations.
if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    vellum_ios_provider_link_whole(${_vellum_provider_archives})
    vellum_ios_provider_link("${_vellum_svg}")
else()
    target_link_libraries(vellum-skia-dawn-provider PRIVATE
        "$<LINK_LIBRARY:WHOLE_ARCHIVE,${_vellum_provider_archives}>"
        "${_vellum_svg}")
endif()
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    target_link_libraries(vellum-skia-dawn-provider PRIVATE
    "-framework ImageIO"
    "-framework Cocoa"
    "-framework CoreFoundation"
    "-framework CoreGraphics"
    "-framework CoreText"
    "-framework Foundation"
    "-framework IOKit"
    "-framework IOSurface"
    "-framework Metal"
    "-framework MetalKit"
    "-framework QuartzCore"
    objc)
elseif(CMAKE_SYSTEM_NAME STREQUAL "Windows")
    target_link_libraries(vellum-skia-dawn-provider PRIVATE
        d3d12 dxgi dxguid onecore user32 gdi32 shell32 ole32 advapi32 bcrypt)
elseif(ANDROID)
    # Hide SDL's JNI load hook: the runtime would run it for an app library
    # that depends on this one and defines none. Its Java methods go too: they
    # do nothing without that hook, and an app's own SDL must bind its own.
    set(_vellum_provider_version_script "${CMAKE_CURRENT_LIST_DIR}/skia_dawn_provider.android.version")
    target_link_options(vellum-skia-dawn-provider PRIVATE
        "LINKER:--version-script=${_vellum_provider_version_script}")
    set_property(TARGET vellum-skia-dawn-provider APPEND PROPERTY LINK_DEPENDS
        "${_vellum_provider_version_script}")
    target_link_libraries(vellum-skia-dawn-provider PRIVATE vulkan log android)
elseif(NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    # The locked Skia archive's fontconfig font manager and its GLX context
    # lookups are undefined in the archive; the provider supplies them.
    target_link_libraries(vellum-skia-dawn-provider PRIVATE vulkan fontconfig GL dl pthread m)
    # An ELF shared library links with undefined symbols by default, so a
    # source left out of the plan only failed later, in the first executable
    # that linked the provider. Fail at the provider instead.
    target_link_options(vellum-skia-dawn-provider PRIVATE LINKER:--no-undefined)
endif()

# The provider must link to the same bytes every time: the SDK artifact is
# built twice and compared. Some macOS SDKs (the macOS 15 SDK in Xcode 16) give
# the CoreServices umbrella symbol-level re-exports of libm entry points that
# libSystem also exports (_exp2, _log2, _nan, _nanf, _modff, _nextafterf, the
# fenv functions). The provider links CoreServices for FSEvents and
# LaunchServices, so both dylibs offer those names, and Apple's parallel linker
# (ld-prime) picks either owner from one link to the next: identical inputs
# bound them to libSystem in about five links of six and to CoreServices in
# the rest, changing the stubs, fixups and symbol table. The classic linker
# resolves the duplicate by command-line order (libSystem, which -lpthread
# names first), so the binding and the bytes stay fixed. Use it only when the
# SDK carries the duplicate; newer SDKs dropped those re-exports and newer
# linkers ignore -ld_classic.
set(_vellum_sdk_path "${CMAKE_OSX_SYSROOT}")
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND NOT IS_DIRECTORY "${_vellum_sdk_path}")
    execute_process(
        COMMAND xcrun --sdk macosx --show-sdk-path
        OUTPUT_VARIABLE _vellum_sdk_path
        OUTPUT_STRIP_TRAILING_WHITESPACE
        RESULT_VARIABLE _vellum_sdk_path_result)
    if(NOT _vellum_sdk_path_result EQUAL 0)
        set(_vellum_sdk_path "")
    endif()
endif()
set(_vellum_coreservices_tbd
    "${_vellum_sdk_path}/System/Library/Frameworks/CoreServices.framework/Versions/A/CoreServices.tbd")
set(_vellum_coreservices_reexports_libm OFF)
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND _vellum_sdk_path AND EXISTS "${_vellum_coreservices_tbd}")
    file(STRINGS "${_vellum_coreservices_tbd}" _vellum_coreservices_libm
        REGEX "_(feholdexcept|nextafterf)[^A-Za-z0-9_]")
    if(_vellum_coreservices_libm)
        set(_vellum_coreservices_reexports_libm ON)
    endif()
endif()
if(_vellum_coreservices_reexports_libm)
    include(CheckLinkerFlag)
    check_linker_flag(CXX "LINKER:-ld_classic" VELLUM_LINKER_ACCEPTS_LD_CLASSIC)
    if(VELLUM_LINKER_ACCEPTS_LD_CLASSIC)
        target_link_options(vellum-skia-dawn-provider PRIVATE "LINKER:-ld_classic")
        message(STATUS
            "Vellum: the SDK's CoreServices re-exports libm symbols; linking the "
            "Skia/Dawn provider with the classic linker for a deterministic binding")
    else()
        message(WARNING
            "Vellum: ${_vellum_coreservices_tbd} re-exports libm symbols that "
            "libSystem also exports, and the linker does not accept -ld_classic; "
            "the Skia/Dawn provider dylib may not link reproducibly")
    endif()
endif()

# The provider reaches objc_msgSend both through an ordinary stub and through
# the linker-synthesized objc_msgSend$<selector> stubs. With the
# default fast stubs, ld-prime gives the selector stubs their own GOT slot for
# _objc_msgSend beside the ordinary one, and its parallel stub/GOT pass orders
# the two slots differently from one link to the next: identical inputs
# produced two outputs that differ only in which slot __objc_stubs and
# __stubs load (ld-27106, macOS 27.2 SDK; 7 of 24 relinks took the other
# order). Small stubs branch to the one _objc_msgSend stub instead, so the
# image has a single GOT slot for it and links to the same bytes every time.
# The cost is one extra branch per message send through a selector stub.
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    include(CheckLinkerFlag)
    check_linker_flag(CXX "LINKER:-objc_stubs_small" VELLUM_LINKER_ACCEPTS_OBJC_STUBS_SMALL)
    if(VELLUM_LINKER_ACCEPTS_OBJC_STUBS_SMALL)
        target_link_options(vellum-skia-dawn-provider PRIVATE "LINKER:-objc_stubs_small")
    else()
        message(WARNING
            "Vellum: the linker does not accept -objc_stubs_small; the Skia/Dawn "
            "provider dylib may not link reproducibly")
    endif()
endif()

set(VELLUM_HAS_SKIA_DAWN ON)
if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    message(STATUS "Vellum: locked Skia Graphite + Dawn for ${_vellum_platform} found at ${VELLUM_SKIA_DIR}")
elseif(NOT CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    message(STATUS "Vellum: locked Skia Graphite + Dawn for ${_vellum_platform} found at ${VELLUM_SKIA_DIR}")
else()
    message(STATUS
        "Vellum: locked Skia Graphite + Dawn found at ${VELLUM_SKIA_DIR} "
        "(macOS universal GPU host enabled; minimum macOS ${VELLUM_MACOS_DEPLOYMENT_TARGET})")
endif()
