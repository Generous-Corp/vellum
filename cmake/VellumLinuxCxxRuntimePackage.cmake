# Links the archive of VellumLinuxCxxRuntime.cmake into every program that uses
# a library of this package: GCC 13's headers put the same names into that
# program. Each object of the archive is asked for by a name it holds, so the
# archive's place on the link line does not matter.
#
# The targets carry the archive's path, not a target for it. A project may call
# find_package(Vellum) in several directories and may make some of the targets
# global; a further target would then be defined twice, or be missing where the
# program is linked.
function(vellum_link_linux_cxx_runtime archive)
    get_property(_targets DIRECTORY PROPERTY IMPORTED_TARGETS)
    list(FILTER _targets INCLUDE REGEX "^Vellum::")
    foreach(_target IN LISTS _targets)
        get_target_property(_type ${_target} TYPE)
        get_target_property(_libraries ${_target} INTERFACE_LINK_LIBRARIES)
        if(_type STREQUAL "EXECUTABLE" OR "${archive}" IN_LIST _libraries)
            continue()
        endif()
        set_property(TARGET ${_target} APPEND PROPERTY INTERFACE_LINK_LIBRARIES "${archive}")
        set_property(TARGET ${_target} APPEND PROPERTY INTERFACE_LINK_OPTIONS
            "LINKER:--undefined=_ZSt21ios_base_library_initv"
            "LINKER:--undefined=_ZNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEE15_M_replace_coldEPcmPKcmm"
            "LINKER:--undefined=_ZSt8to_charsPcS_DF128_")
    endforeach()
endfunction()
