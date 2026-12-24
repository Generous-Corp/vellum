# What a Vellum shared library exports on Linux. ELF has no two-level namespace:
# a symbol one image exports can answer another image's reference by name, so two
# plug-ins in one host could share a Dawn proc table, or bind a host's SDL,
# FreeType or mbedTLS. Each library therefore exports only Vellum's own names,
# like the Mach-O export lists, and gives them this build's version. A
# reference recorded against that version does not bind another build's copy, if
# that build gives its exports a version too.

# The mangled names of everything in a namespace: functions, statics and their
# guards, type metadata, thunks and thread-local wrappers.
function(vellum_elf_namespace_patterns out_var)
    set(_patterns)
    foreach(_namespace IN LISTS ARGN)
        string(LENGTH "${_namespace}" _length)
        set(_scope "${_length}${_namespace}")
        string(APPEND _patterns
            "    _ZN${_scope}*; _ZN[KVRO]${_scope}*; _ZNK[RO]${_scope}*;\n"
            "    _ZZN${_scope}*; _ZZN[KVRO]${_scope}*; _ZZNK[RO]${_scope}*;\n"
            "    _ZG[VR]N${_scope}*; _ZG[VR]ZN${_scope}*;\n"
            "    _ZG[VR]ZN[KVRO]${_scope}*; _ZG[VR]ZNK[RO]${_scope}*;\n"
            "    _ZT[ISVTHWC]N${_scope}*; _ZT[hvc]*_N${_scope}*; _ZT[hvc]*_NK${_scope}*;\n")
    endforeach()
    set(${out_var} "${_patterns}" PARENT_SCOPE)
endfunction()

function(_vellum_shared_libraries out_var directory)
    set(_found)
    get_property(_targets DIRECTORY "${directory}" PROPERTY BUILDSYSTEM_TARGETS)
    foreach(_target IN LISTS _targets)
        get_target_property(_type "${_target}" TYPE)
        if(_type STREQUAL "SHARED_LIBRARY")
            list(APPEND _found "${_target}")
        endif()
    endforeach()
    get_property(_directories DIRECTORY "${directory}" PROPERTY SUBDIRECTORIES)
    foreach(_directory IN LISTS _directories)
        _vellum_shared_libraries(_nested "${_directory}")
        list(APPEND _found ${_nested})
    endforeach()
    set(${out_var} "${_found}" PARENT_SCOPE)
endfunction()

# Limit every shared library this build defines to Vellum's C entry points and
# namespaces and to its embedded data, and add the test that reads the built
# libraries back. A new library is covered without being named here.
function(vellum_limit_elf_exports)
    # Vellum's own tree, also when another project adds it as a subdirectory.
    get_filename_component(_vellum_source "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/.." ABSOLUTE)
    set(_namespaces vellum gpu_runtime)
    foreach(_binary IN LISTS VELLUM_MIRROR_BINARY_DATA_TARGETS)
        string(MAKE_C_IDENTIFIER "${_binary}" _key)
        string(TOUPPER "${_key}" _key)
        list(APPEND _namespaces "${VELLUM_MIRROR_BINARY_${_key}_NAMESPACE}")
    endforeach()
    if(VELLUM_ENABLE_TRACING)
        # The library that holds the process's one Perfetto exports it.
        list(APPEND _namespaces perfetto protozero)
    endif()
    list(REMOVE_DUPLICATES _namespaces)
    vellum_elf_namespace_patterns(_patterns ${_namespaces})
    # Every export carries this build's identity as its version.
    if(VELLUM_RUNTIME_IDENTITY_TAG)
        set(_version "VELLUM_${VELLUM_RUNTIME_IDENTITY_TAG}")
    else()
        set(_version "VELLUM_${PROJECT_VERSION}")
    endif()
    set(_script "${CMAKE_BINARY_DIR}/vellum-exports.version-script")
    file(CONFIGURE OUTPUT "${_script}" CONTENT
"${_version} {
  global:
    vellum_*; wgpu[A-Z]*;
${_patterns}  local:
    *;
};
" @ONLY)
    _vellum_shared_libraries(_libraries "${_vellum_source}")
    set(_files)
    foreach(_library IN LISTS _libraries)
        target_link_options("${_library}" PRIVATE "LINKER:--version-script,${_script}")
        set_property(TARGET "${_library}" APPEND PROPERTY LINK_DEPENDS "${_script}")
        # A library that needs a name another one no longer exports fails here,
        # not in the first program that loads it.
        if(NOT VELLUM_ENABLE_ADDRESS_SANITIZER)
            target_link_options("${_library}" PRIVATE "LINKER:-z,defs")
        endif()
        list(APPEND _files "$<TARGET_FILE:${_library}>")
    endforeach()
    if(NOT VELLUM_BUILD_TESTS OR NOT _files)
        return()
    endif()
    set(_check "${Python3_EXECUTABLE}" -I
        "${_vellum_source}/tools/mirror/check_elf_exports.py" --version "${_version}")
    foreach(_namespace IN LISTS _namespaces)
        list(APPEND _check --namespace "${_namespace}")
    endforeach()
    add_test(NAME vellum.linux-library-exports COMMAND ${_check} ${_files})
    add_test(NAME vellum.linux-library-exports-control COMMAND ${_check} --plant ${_files})
    set_tests_properties(vellum.linux-library-exports-control PROPERTIES
        PASS_REGULAR_EXPRESSION "dawnProcSetProcs: not a Vellum symbol.*5 refused")

    # The newest system library versions a Vellum library may need. They set the
    # oldest distribution the SDK runs on, so raising one drops a system.
    set(_versions "${Python3_EXECUTABLE}" -I "${_vellum_source}/tools/mirror/check_elf_versions.py"
        --max GLIBC_2.38 --max GLIBCXX_3.4.32 --max CXXABI_1.3.13)
    add_test(NAME vellum.linux-library-versions COMMAND ${_versions} ${_files})
    add_test(NAME vellum.linux-library-versions-control COMMAND ${_versions} --plant ${_files})
    set_tests_properties(vellum.linux-library-versions-control PROPERTIES
        PASS_REGULAR_EXPRESSION "needs GLIBC_999.0, newer than GLIBC_")
endfunction()
