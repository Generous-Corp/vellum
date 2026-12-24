# The iOS Skia/Dawn provider: one static archive holding one relocatable object.
#
# An iOS app or app extension links Vellum statically. A plain archive would not
# do for the provider: the linker takes archive members one at a time, so an
# object that only registers itself would be dropped, and libsvg.a's embedded
# copies of Skia objects could be chosen over the real ones. Instead the inputs
# are linked once, here, into a single object with `ld -r`. The first symbol a
# consumer uses brings in all of it, and the symbols the export list leaves out
# become local, as they are in the macOS provider.
#
#   vellum-skia-dawn-provider-code  the provider's own compiled sources, and
#                                   the target whose private links name every
#                                   archive the object absorbs
#   vellum-skia-dawn-provider       the installed archive
set(_vellum_ios_provider_dir "${CMAKE_CURRENT_LIST_DIR}")

# The system libraries the provider's code calls. A static archive cannot
# record them, so they are part of its interface.
set(VELLUM_IOS_PROVIDER_SYSTEM_LIBRARIES
    "-framework Accelerate"
    "-framework AVFoundation"
    "-framework CoreBluetooth"
    "-framework CoreFoundation"
    "-framework CoreGraphics"
    "-framework CoreMotion"
    "-framework CoreText"
    "-framework CoreVideo"
    "-framework Foundation"
    "-framework GameController"
    "-framework ImageIO"
    "-framework IOSurface"
    "-framework Metal"
    "-framework OpenGLES"
    "-framework QuartzCore"
    "-framework UIKit"
    "-framework UserNotifications"
    objc)

function(vellum_ios_add_static_provider source)
    add_library(vellum-skia-dawn-provider-code STATIC "${source}")
    set(_object "${CMAKE_BINARY_DIR}/vellum-skia-dawn-provider/vellum_skia_dawn_provider.o")
    set_source_files_properties("${_object}" PROPERTIES EXTERNAL_OBJECT TRUE GENERATED TRUE)
    add_library(vellum-skia-dawn-provider STATIC
        "${_vellum_ios_provider_dir}/skia_dawn_provider_ios_anchor.cpp" "${_object}")
    set_target_properties(vellum-skia-dawn-provider PROPERTIES
        LINKER_LANGUAGE CXX
        VELLUM_IOS_PROVIDER_OBJECT "${_object}")
    target_link_libraries(vellum-skia-dawn-provider INTERFACE
        ${VELLUM_IOS_PROVIDER_SYSTEM_LIBRARIES})
    set_target_properties(vellum-skia-dawn-provider-code vellum-skia-dawn-provider
        PROPERTIES OSX_ARCHITECTURES arm64)
    # Every link into the provider is known only once the whole tree has been read.
    cmake_language(DEFER CALL _vellum_ios_prelink_provider)
endfunction()

# Archives (targets or files) whose every object goes into the provider.
function(vellum_ios_provider_link_whole)
    set_property(TARGET vellum-skia-dawn-provider-code APPEND PROPERTY
        VELLUM_IOS_WHOLE_ARCHIVES ${ARGN})
endfunction()

# Archives (targets or files) that only fill in symbols the rest leaves undefined.
function(vellum_ios_provider_link)
    set_property(TARGET vellum-skia-dawn-provider-code APPEND PROPERTY
        VELLUM_IOS_ARCHIVES ${ARGN})
endfunction()

# The static libraries reachable from a list of link items.
function(_vellum_ios_static_closure out_var)
    set(_pending ${ARGN})
    set(_seen)
    set(_archives)
    while(_pending)
        list(POP_FRONT _pending _item)
        string(REGEX REPLACE "^\\$<(LINK_ONLY|BUILD_INTERFACE):" "" _item "${_item}")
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

function(_vellum_ios_prelink_provider)
    get_target_property(_whole vellum-skia-dawn-provider-code VELLUM_IOS_WHOLE_ARCHIVES)
    get_target_property(_lazy vellum-skia-dawn-provider-code VELLUM_IOS_ARCHIVES)
    get_target_property(_interface vellum-skia-dawn-provider INTERFACE_LINK_LIBRARIES)
    get_target_property(_object vellum-skia-dawn-provider VELLUM_IOS_PROVIDER_OBJECT)
    # Archives a consumer links beside the provider stay out of it.
    _vellum_ios_static_closure(_beside ${_interface})
    _vellum_ios_static_closure(_reached ${_whole} ${_lazy})
    set(_whole_targets vellum-skia-dawn-provider-code)
    set(_whole_files)
    foreach(_item IN LISTS _whole)
        if(TARGET "${_item}")
            get_target_property(_aliased "${_item}" ALIASED_TARGET)
            if(_aliased)
                set(_item "${_aliased}")
            endif()
            list(APPEND _whole_targets "${_item}")
        else()
            list(APPEND _whole_files "${_item}")
        endif()
    endforeach()
    list(REMOVE_DUPLICATES _whole_targets)
    set(_lazy_files)
    foreach(_item IN LISTS _lazy)
        if(NOT TARGET "${_item}")
            list(APPEND _lazy_files "${_item}")
        endif()
    endforeach()
    list(REMOVE_ITEM _reached ${_whole_targets})
    if(_beside)
        list(REMOVE_ITEM _reached ${_beside})
    endif()
    set(_arguments)
    set(_inputs)
    foreach(_target IN LISTS _whole_targets)
        list(APPEND _arguments --whole "$<TARGET_FILE:${_target}>")
        list(APPEND _inputs "${_target}" "$<TARGET_FILE:${_target}>")
    endforeach()
    foreach(_file IN LISTS _whole_files)
        list(APPEND _arguments --whole "${_file}")
        list(APPEND _inputs "${_file}")
    endforeach()
    foreach(_target IN LISTS _reached)
        list(APPEND _arguments --archive "$<TARGET_FILE:${_target}>")
        list(APPEND _inputs "${_target}" "$<TARGET_FILE:${_target}>")
    endforeach()
    foreach(_file IN LISTS _lazy_files)
        list(APPEND _arguments --archive "${_file}")
        list(APPEND _inputs "${_file}")
    endforeach()
    foreach(_target IN LISTS _beside)
        list(APPEND _arguments --beside "$<TARGET_FILE:${_target}>")
        list(APPEND _inputs "${_target}" "$<TARGET_FILE:${_target}>")
    endforeach()
    set(_exports "${_vellum_ios_provider_dir}/skia_dawn_provider_ios.exports")
    set(_script "${PROJECT_SOURCE_DIR}/scripts/ios_static_provider.py")
    add_custom_command(OUTPUT "${_object}"
        COMMAND "${Python3_EXECUTABLE}" -I "${_script}" prelink
            --output "${_object}" --exports "${_exports}"
            --sdk "${CMAKE_OSX_SYSROOT}" --minimum-os "${CMAKE_OSX_DEPLOYMENT_TARGET}"
            ${_arguments}
        DEPENDS "${_script}" "${_exports}" ${_inputs}
        COMMENT "Linking the iOS provider object"
        VERBATIM)
endfunction()
