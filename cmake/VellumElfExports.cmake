# What a Vellum shared library exports on Linux. ELF has no two-level namespace:
# a symbol one image exports can answer another image's reference by name, so two
# plug-ins in one host could share a Dawn proc table, or bind a host's SDL,
# FreeType or mbedTLS. Each library therefore exports only Vellum's own names,
# like the Mach-O export lists, and gives them this build's version. A
# reference recorded against that version does not bind another build's copy.

# The mangled names of everything in a namespace: functions, statics and their
# guards, type metadata, thunks and thread-local wrappers.
function(vellum_elf_namespace_patterns out_var)
    set(_patterns)
    foreach(_namespace IN LISTS ARGN)
        string(LENGTH "${_namespace}" _length)
        set(_scope "${_length}${_namespace}")
        string(APPEND _patterns
            "    _ZN${_scope}*; _ZN[KVRO]${_scope}*; _ZNK[RO]${_scope}*;\n"
            "    _ZZN${_scope}*; _ZZNK${_scope}*;\n"
            "    _ZG[VR]N${_scope}*; _ZG[VR]ZN${_scope}*; _ZG[VR]ZNK${_scope}*;\n"
            "    _ZT[ISVTHWC]N${_scope}*; _ZT[hvc]*_N${_scope}*; _ZT[hvc]*_NK${_scope}*;\n")
    endforeach()
    set(${out_var} "${_patterns}" PARENT_SCOPE)
endfunction()

# The version every export carries: this build's identity.
function(vellum_elf_version_node out_var)
    if(VELLUM_RUNTIME_IDENTITY_TAG)
        set(${out_var} "VELLUM_${VELLUM_RUNTIME_IDENTITY_TAG}" PARENT_SCOPE)
    else()
        set(${out_var} "VELLUM_${PROJECT_VERSION}" PARENT_SCOPE)
    endif()
endfunction()

# Limit `target` to Vellum's C entry points and namespaces, and to the
# namespaces given.
function(vellum_limit_elf_exports target)
    set(_namespaces vellum gpu_runtime ${ARGN})
    if(VELLUM_ENABLE_TRACING)
        # The library that holds the process's one Perfetto exports it.
        list(APPEND _namespaces perfetto protozero)
    endif()
    list(REMOVE_DUPLICATES _namespaces)
    vellum_elf_namespace_patterns(_patterns ${_namespaces})
    vellum_elf_version_node(_version)
    set(_script "${CMAKE_BINARY_DIR}/${target}.version-script")
    file(CONFIGURE OUTPUT "${_script}" CONTENT
"${_version} {
  global:
    vellum_*; wgpu[A-Z]*;
${_patterns}  local:
    *;
};
" @ONLY)
    target_link_options("${target}" PRIVATE "LINKER:--version-script,${_script}")
    set_property(TARGET "${target}" APPEND PROPERTY LINK_DEPENDS "${_script}")
endfunction()
