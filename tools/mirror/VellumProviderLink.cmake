# Link rule for the Skia provider image, which holds the objects of every
# Skia-consuming mirror unit.

#   vellum_mirror_provider_link_whole(<provider> <static-target>...)
#
# Links each archive into <provider> whole. A unit's list repeats the archives
# of the units it depends on, and the unit loop calls this once per unit. GNU ld
# loads a whole archive each time it is named and rejects the repeated
# definitions, so an archive an earlier call linked is left out.
function(vellum_mirror_provider_link_whole provider)
    get_property(linked TARGET "${provider}" PROPERTY VELLUM_MIRROR_WHOLE_LINKED)
    set(new_targets ${ARGN})
    list(REMOVE_DUPLICATES new_targets)
    if(linked)
        list(REMOVE_ITEM new_targets ${linked})
    endif()
    if(NOT new_targets)
        return()
    endif()
    target_link_libraries("${provider}" PRIVATE
        "$<LINK_LIBRARY:WHOLE_ARCHIVE,${new_targets}>")
    set_property(TARGET "${provider}" APPEND PROPERTY VELLUM_MIRROR_WHOLE_LINKED ${new_targets})
endfunction()
