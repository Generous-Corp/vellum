# The installed-package proof for Linux and Windows, the counterpart of
# RunMirrorConsumer.cmake, which reads Mach-O images. Installs this build, builds
# and runs consumers against the installed package alone, and proves that the
# mirror's known leftovers run no code there. A check that reads images runs on ELF; where
# another platform has no reader for it, the run names what it did not check.
# 3.25 is the first version whose `cmake -E env` takes --modify and --.
cmake_minimum_required(VERSION 3.25)

foreach(_required VELLUM_SOURCE_DIR VELLUM_BUILD_DIR VELLUM_MIRROR_DEPS_DIR VELLUM_MIRROR_ORIGIN VELLUM_INSTALL_LIBDIR VELLUM_INSTALL_BINDIR Python3_EXECUTABLE VELLUM_TARGET_SYSTEM_NAME VELLUM_GENERATOR VELLUM_CXX_COMPILER)
    if(NOT DEFINED ${_required})
        message(FATAL_ERROR "mirror consumer test: ${_required} was not supplied")
    endif()
endforeach()
# The build's target system: script mode sees only the host.
if(VELLUM_TARGET_SYSTEM_NAME STREQUAL "Linux")
    set(_elf TRUE)
    set(_exe "")
elseif(VELLUM_TARGET_SYSTEM_NAME STREQUAL "Windows")
    set(_elf FALSE)
    set(_exe ".exe")
else()
    message(FATAL_ERROR "mirror consumer test: ${VELLUM_TARGET_SYSTEM_NAME} has no portable proof")
endif()
set(_view_audio_args)
if(DEFINED VELLUM_VIEW_AUDIO_ARCHIVE AND NOT VELLUM_VIEW_AUDIO_ARCHIVE STREQUAL "")
    if(NOT EXISTS "${VELLUM_VIEW_AUDIO_ARCHIVE}")
        message(FATAL_ERROR "mirror consumer test: VELLUM_VIEW_AUDIO_ARCHIVE does not exist")
    endif()
    set(_view_audio_args --view-audio-archive "${VELLUM_VIEW_AUDIO_ARCHIVE}")
endif()

set(_mirror_tools "${VELLUM_SOURCE_DIR}/tools/mirror")
set(_topology "${VELLUM_SOURCE_DIR}/graphics/tests/test_dawn_provider_topology.py")
set(_work "${VELLUM_BUILD_DIR}/mirror-consumer-test")
set(_prefix "${_work}/prefix")
file(REMOVE_RECURSE "${_work}")

# Runs a command, with the installed DLLs on Windows' search path. An ELF
# consumer finds its libraries through its run path, or not at all.
set(_env)
if(NOT _elf)
    set(_env "${CMAKE_COMMAND}" -E env
        "--modify" "PATH=path_list_prepend:${_prefix}/mirror/bin"
        "--modify" "PATH=path_list_prepend:${_prefix}/${VELLUM_INSTALL_BINDIR}" --)
endif()
function(_run label)
    execute_process(COMMAND ${_env} ${ARGN}
        RESULT_VARIABLE _result OUTPUT_VARIABLE _stdout ERROR_VARIABLE _stderr)
    if(NOT _result STREQUAL "0")
        message(FATAL_ERROR "${label} failed (${_result})\n${_stdout}\n${_stderr}")
    endif()
    message(STATUS "${label}: ok")
    set(_last_stdout "${_stdout}" PARENT_SCOPE)
endfunction()
# Runs a command that must fail, with `pattern` in what it prints.
function(_refused label pattern)
    execute_process(COMMAND ${_env} ${ARGN}
        RESULT_VARIABLE _result OUTPUT_VARIABLE _stdout ERROR_VARIABLE _stderr)
    if(_result STREQUAL "0")
        message(FATAL_ERROR "${label}: accepted\n${_stdout}\n${_stderr}")
    endif()
    if(NOT "${_stdout}${_stderr}" MATCHES "${pattern}")
        message(FATAL_ERROR "${label}: failed for another reason (${_result})\n${_stdout}\n${_stderr}")
    endif()
    message(STATUS "${label}: refused, ok")
endfunction()

# Consumers are built the way this build was: left to itself, CMake can choose a
# compiler that cannot link the libraries (MinGW's, on a Windows host that has
# it). Visual Studio finds its own compiler and takes the architecture instead.
set(_generator -G "${VELLUM_GENERATOR}")
if(NOT "${VELLUM_GENERATOR_PLATFORM}" STREQUAL "")
    list(APPEND _generator -A "${VELLUM_GENERATOR_PLATFORM}")
endif()
if(NOT VELLUM_GENERATOR MATCHES "^Visual Studio")
    list(APPEND _generator "-DCMAKE_CXX_COMPILER=${VELLUM_CXX_COMPILER}")
endif()
# `cmake` arguments that configure `source` against the installed package. An
# executable lands in <build>/bin whatever the generator's configurations.
function(_configure_command out source build)
    set(${out} "${CMAKE_COMMAND}" -S "${source}" -B "${build}" ${_generator}
        -DCMAKE_BUILD_TYPE=Release "-DCMAKE_PREFIX_PATH=${_prefix}"
        "-DCMAKE_RUNTIME_OUTPUT_DIRECTORY=$<1:${build}/bin>"
        -DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE
        -DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE ${ARGN} PARENT_SCOPE)
endfunction()
function(_build_consumer label source build)
    _configure_command(_configure "${source}" "${build}" ${ARGN})
    _run("${label} configure" ${_configure})
    _run("${label} build" "${CMAKE_COMMAND}" --build "${build}" --config Release)
endfunction()

set(_config_args)
if(DEFINED TEST_CONFIG AND NOT TEST_CONFIG STREQUAL "")
    set(_config_args --config "${TEST_CONFIG}")
endif()
_run("install" "${CMAKE_COMMAND}" --install "${VELLUM_BUILD_DIR}" --prefix "${_prefix}" ${_config_args})

# The images the package names, and every image it carries.
file(READ "${_prefix}/share/vellum/runtime-images.json" _runtime_images)
foreach(_image provider canvas foundation)
    string(JSON _relative GET "${_runtime_images}" ${_image})
    set(_${_image} "${_prefix}/${_relative}")
    if(NOT EXISTS "${_${_image}}")
        message(FATAL_ERROR "runtime-images.json names a missing ${_image}: ${_relative}")
    endif()
endforeach()
include("${CMAKE_CURRENT_LIST_DIR}/RuntimeImagesDefinitions.cmake")
vellum_runtime_images_definitions("${_runtime_images}" _raw_definitions)
if(NOT "VELLUM_RUNTIME_LOG_SHARED_STATE=1" IN_LIST _raw_definitions)
    message(FATAL_ERROR "runtime-images.json does not give raw-path consumers the shared log registry")
endif()
if(_elf)
    file(GLOB _mirror_libraries "${_prefix}/mirror/lib/*.so")
    file(GLOB _native_libraries "${_prefix}/${VELLUM_INSTALL_LIBDIR}/*.so")
else()
    file(GLOB _mirror_libraries "${_prefix}/mirror/bin/*.dll")
    file(GLOB _native_libraries "${_prefix}/${VELLUM_INSTALL_BINDIR}/*.dll")
endif()
if(NOT _mirror_libraries OR NOT _native_libraries)
    message(FATAL_ERROR "the install carries no mirror or no native libraries")
endif()
set(_libraries ${_mirror_libraries} ${_native_libraries})

# The package ships to other machines: no build-host path may be inside.
file(GLOB_RECURSE _package_files "${_prefix}/*.cmake")
foreach(_file IN LISTS _package_files)
    file(READ "${_file}" _contents)
    foreach(_forbidden "${VELLUM_SOURCE_DIR}" "${VELLUM_BUILD_DIR}")
        string(FIND "${_contents}" "${_forbidden}" _found)
        if(NOT _found EQUAL -1)
            message(FATAL_ERROR "${_file} names a build-host path: ${_forbidden}")
        endif()
    endforeach()
endforeach()
foreach(_library IN LISTS _libraries)
    foreach(_forbidden "${VELLUM_SOURCE_DIR}" "${VELLUM_BUILD_DIR}" "${VELLUM_MIRROR_DEPS_DIR}")
        file(STRINGS "${_library}" _hits REGEX "${_forbidden}" LIMIT_COUNT 1)
        if(_hits)
            message(FATAL_ERROR "${_library} embeds the build-host path ${_forbidden}: ${_hits}")
        endif()
    endforeach()
endforeach()
message(STATUS "the package carries no build-host path: ok")

if(_elf)
    find_program(_nm nm REQUIRED)
    find_program(_readelf readelf REQUIRED)
    # An empty run path entry is the working directory: whoever chooses that
    # chooses the library.
    foreach(_library IN LISTS _libraries)
        _run("run path of ${_library}" "${_readelf}" -dW "${_library}")
        if(_last_stdout MATCHES "\\((RUNPATH|RPATH)\\)[^[]*\\[([^]]*)\\]")
            string(REPLACE ":" ";" _run_paths "${CMAKE_MATCH_2}:end")
            foreach(_run_path IN LISTS _run_paths)
                if(NOT _run_path MATCHES "^(\\$ORIGIN(/.*)?|end)$")
                    message(FATAL_ERROR "${_library} looks for libraries in '${_run_path}'")
                endif()
            endforeach()
        endif()
    endforeach()
    _run("gpu-runtime census" "${Python3_EXECUTABLE}"
        "${_mirror_tools}/gpu_runtime_census.py" ${_libraries})
    # The entry points a consumer resolves from the provider.
    _run("provider exports" "${_nm}" -D --defined-only "${_provider}")
    foreach(_name register_native_dawn_bootstrap register_native_dawn_bootstrap_for_bundle create_dawn)
        if(NOT _last_stdout MATCHES "${_name}")
            message(FATAL_ERROR "the installed provider does not export ${_name}")
        endif()
    endforeach()
else()
    message(STATUS "NOT CHECKED on Windows: gpu-runtime census and provider entry points (no DLL reader)")
endif()

# GPU device types are not part of the installed surface (gpu_surface_guard.py):
# a consumer that includes a choke header fails with the guard's message.
file(STRINGS "${_prefix}/mirror/share/provenance/gpu-guarded-headers.txt" _guarded)
set(_guard_args)
if(_guarded)
    set(_guard_args --require-guard)
endif()
_run("installed headers match the mirror" "${Python3_EXECUTABLE}"
    "${_mirror_tools}/gpu_surface_guard.py" check
    --include-dir "${_prefix}/mirror/include" --repo "${VELLUM_SOURCE_DIR}" ${_guard_args})
if(_guarded)
    foreach(_case vellum/render/skia_surface.hpp vellum/render/gpu_surface.hpp)
        string(MAKE_C_IDENTIFIER "${_case}" _case_key)
        set(_dir "${_work}/gpu-guard-${_case_key}")
        file(WRITE "${_dir}/consumer.cpp" "#include <${_case}>\nint main() { return 0; }\n")
        file(WRITE "${_dir}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumMirrorGpuGuardConsumer LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(Vellum CONFIG REQUIRED)
add_library(gpu-guard-consumer OBJECT consumer.cpp)
target_link_libraries(gpu-guard-consumer PRIVATE Vellum::MirrorCanvas)
]=])
        _configure_command(_configure "${_dir}" "${_dir}/build")
        _run("GPU guard consumer configure (${_case})" ${_configure})
        _refused("GPU guard on ${_case}" "not part of the installed mirror's supported surface"
            "${CMAKE_COMMAND}" --build "${_dir}/build" --config Release)
    endforeach()
endif()

# A plug-in editor's view of the host: plugin_view_host.hpp reaches the GPU
# device type only through platform/gpu_fwd.hpp, so it builds, links and runs
# against the installed package without VELLUM_MIRROR_BUILD.
set(_pvh "${_work}/plugin-view-host")
file(COPY "${_mirror_tools}/consumer/plugin_view_host_headless_main.cpp" DESTINATION "${_pvh}")
file(WRITE "${_pvh}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumPluginViewHostConsumer LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(Vellum CONFIG REQUIRED)
add_executable(vellum-plugin-view-host-consumer plugin_view_host_headless_main.cpp)
target_link_libraries(vellum-plugin-view-host-consumer PRIVATE Vellum::MirrorView_core)
get_target_property(_defs vellum-plugin-view-host-consumer COMPILE_DEFINITIONS)
if(_defs MATCHES "VELLUM_MIRROR_BUILD")
    message(FATAL_ERROR "the plug-in view host consumer must not define VELLUM_MIRROR_BUILD")
endif()
]=])
_build_consumer("plug-in view host consumer" "${_pvh}" "${_pvh}/build")
set(_pvh_image "${_pvh}/build/bin/vellum-plugin-view-host-consumer${_exe}")
_run("plug-in view host consumer run" "${_pvh_image}")

if(DEFINED VELLUM_GPU_RUNTIME_PREFIX AND
   EXISTS "${VELLUM_GPU_RUNTIME_PREFIX}/lib/cmake/VellumGpuRuntime/VellumGpuRuntimeConfig.cmake")
    _build_consumer("native GPU editor consumer" "${_mirror_tools}/consumer/native-gpu-editor"
        "${_work}/native-gpu-editor"
        "-DVellumGpuRuntime_DIR=${VELLUM_GPU_RUNTIME_PREFIX}/lib/cmake/VellumGpuRuntime")
else()
    message(STATUS "NOT CHECKED: native GPU editor consumer (no VELLUM_GPU_RUNTIME_PREFIX package)")
endif()

if(_elf)
    # The consumer must not carry the Dawn proc-table calls the old inline
    # header emitted into plug-in objects. A planted reference proves that the
    # pattern matches what nm prints.
    set(_proc_ref "dawnProc(Set|Get)|dawn6native8GetProcs")
    set(_control "${_work}/dawn-proc-ref-control")
    file(WRITE "${_control}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumDawnProcRefControl LANGUAGES CXX)
add_library(dawn_proc_ref_control STATIC control.cpp)
]=])
    file(WRITE "${_control}/control.cpp" [=[
namespace dawn::native { const void* GetProcs(); }
const void* vellum_dawn_proc_ref_control() { return dawn::native::GetProcs(); }
]=])
    _build_consumer("Dawn proc-table reference control" "${_control}" "${_control}/build")
    _run("references of the control" "${_nm}" -u "${_control}/build/libdawn_proc_ref_control.a")
    if(NOT _last_stdout MATCHES "${_proc_ref}")
        message(FATAL_ERROR "the Dawn proc-table check does not see a planted reference:\n${_last_stdout}")
    endif()
    _run("references of the plug-in view host consumer" "${_nm}" -u "${_pvh_image}")
    if(_last_stdout MATCHES "${_proc_ref}")
        message(FATAL_ERROR "the installed consumer references Dawn proc-table symbols:\n${_last_stdout}")
    endif()

    # A weak definition in the executable must not reach the provider's own
    # Tint. The provider's build names the function; the consumer defines it.
    _run("provider symbols" "${_nm}" "${_provider}")
    if(NOT _last_stdout MATCHES " [A-Za-z] (_ZN4tint4core9intrinsic19TemplateTypeMatcherILm0EE7matcher[^ \n]*4type4TypeEE_8__invoke[^ \n]*)")
        message(FATAL_ERROR "the provider defines no Tint type matcher to conflict with")
    endif()
    set(_tint "${CMAKE_MATCH_1}")
    set(_weak "${_work}/weak-tint")
    file(COPY "${_mirror_tools}/consumer/weak_tint_main.cpp" DESTINATION "${_weak}")
    file(WRITE "${_weak}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumWeakTintConsumer LANGUAGES CXX)
find_package(Vellum CONFIG REQUIRED)
add_executable(vellum-weak-tint-consumer weak_tint_main.cpp)
target_compile_features(vellum-weak-tint-consumer PRIVATE cxx_std_20)
target_compile_definitions(vellum-weak-tint-consumer PRIVATE "VELLUM_TINT_MATCHER=\"${TINT_MATCHER}\"")
target_link_options(vellum-weak-tint-consumer PRIVATE "LINKER:--export-dynamic")
target_link_libraries(vellum-weak-tint-consumer PRIVATE Vellum::SkiaDawnProvider)
]=])
    _build_consumer("weak Tint consumer" "${_weak}" "${_weak}/build" "-DTINT_MATCHER=${_tint}")
    set(_weak_image "${_weak}/build/bin/vellum-weak-tint-consumer")
    _run("weak Tint consumer exports" "${_nm}" -D --defined-only "${_weak_image}")
    string(FIND "${_last_stdout}" " W ${_tint}" _exported)
    if(_exported EQUAL -1)
        message(FATAL_ERROR "the weak Tint consumer does not export its conflicting definition")
    endif()
    _run("weak Tint consumer using Dawn Null" "${_weak_image}")
else()
    message(STATUS "NOT CHECKED on Windows: Dawn proc-table references and the weak Tint conflict (ELF and Mach-O only)")
endif()

# The inertness check reads how the consumer was compiled and which headers it
# read. Visual Studio's generator records neither, so there Ninja builds it and the
# consumers after it, with the same compiler in its Visual Studio environment.
if(VELLUM_GENERATOR MATCHES "^Visual Studio")
    set(_vcvars vcvars64.bat)
    if(VELLUM_GENERATOR_PLATFORM MATCHES "^[Aa][Rr][Mm]64$")
        set(_vcvars vcvarsarm64.bat)
    endif()
    file(TO_NATIVE_PATH "${VELLUM_GENERATOR_INSTANCE}/VC/Auxiliary/Build/${_vcvars}" _vcvars)
    file(TO_NATIVE_PATH "${_work}/msvc-environment.cmd" _environment)
    file(WRITE "${_work}/msvc-environment.cmd"
        "@call \"${_vcvars}\" >nul || exit /b 1\r\n@set\r\n")
    _run("Visual Studio environment" cmd /d /c "${_environment}")
    foreach(_name "[Pp][Aa][Tt][Hh]" INCLUDE LIB LIBPATH VCToolsInstallDir)
        if(NOT "\n${_last_stdout}" MATCHES "\n(${_name})=([^\r\n]+)")
            message(FATAL_ERROR "mirror consumer test: ${_vcvars} sets no ${_name}")
        endif()
        set(ENV{${CMAKE_MATCH_1}} "${CMAKE_MATCH_2}")
    endforeach()
    set(_generator -G Ninja "-DCMAKE_CXX_COMPILER=${VELLUM_CXX_COMPILER}")
endif()

# The debts of the packaged headers, compiled and linked into the consumer.
_run("debt probe" "${Python3_EXECUTABLE}" "${_mirror_tools}/verify_mirror_inertness.py"
    --prefix "${_prefix}" --install-libdir "${VELLUM_INSTALL_LIBDIR}" ${_view_audio_args}
    --write-debt-probe "${_work}/debt_probe.cpp")
_build_consumer("consumer" "${_mirror_tools}/consumer" "${_work}/consumer"
    "-DVELLUM_MIRROR_DEBT_PROBE=${_work}/debt_probe.cpp")
set(_consumer_image "${_work}/consumer/bin/vellum-mirror-consumer${_exe}")
_run("consumer run" "${_consumer_image}" "${VELLUM_MIRROR_ORIGIN}")
# The proof reads the images of one machine type, x64 unless told otherwise.
set(_target_args)
if(NOT _elf AND VELLUM_GENERATOR_PLATFORM MATCHES "^(ARM64|arm64)$")
    set(_target_args --target windows-arm64)
endif()
_run("mirror inertness" "${Python3_EXECUTABLE}" "${_mirror_tools}/verify_mirror_inertness.py"
    --prefix "${_prefix}" --install-libdir "${VELLUM_INSTALL_LIBDIR}" ${_view_audio_args}
    --consumer-build "${_work}/consumer" --image "${_consumer_image}" ${_target_args}
    --output "${_work}/inertness.json")

if(_elf)
    # A consumer that links the files runtime-images.json names, without the
    # CMake package. ELF has no re-export: it names each library it uses. The
    # provider's log reaches the consumer's sink through the foundation library.
    set(_direct "${_work}/direct")
    file(COPY "${_mirror_tools}/consumer/direct_main.cpp" "${_mirror_tools}/consumer/loaded_images.hpp"
        "${_mirror_tools}/consumer/local_provider_log_probe.cpp" DESTINATION "${_direct}")
    file(WRITE "${_direct}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumMirrorDirectConsumer LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
string(REPLACE "|" ";" _raw_definitions "${RAW_DEFINITIONS}")
add_library(local-provider-control SHARED local_provider_log_probe.cpp)
target_include_directories(local-provider-control PRIVATE "${INCLUDE_DIR}")
add_executable(vellum-mirror-direct-consumer direct_main.cpp)
target_include_directories(vellum-mirror-direct-consumer PRIVATE "${INCLUDE_DIR}")
target_compile_definitions(vellum-mirror-direct-consumer PRIVATE ${_raw_definitions})
target_link_options(vellum-mirror-direct-consumer PRIVATE "LINKER:--no-as-needed")
target_link_libraries(vellum-mirror-direct-consumer PRIVATE "${CANVAS}" "${FOUNDATION}" "${PROVIDER}" ${CMAKE_DL_LIBS})
add_dependencies(vellum-mirror-direct-consumer local-provider-control)
]=])
    string(REPLACE ";" "|" _raw_definitions "${_raw_definitions}")
    _build_consumer("direct consumer" "${_direct}" "${_direct}/build"
        "-DINCLUDE_DIR=${_prefix}/mirror/include" "-DCANVAS=${_canvas}" "-DFOUNDATION=${_foundation}"
        "-DPROVIDER=${_provider}" "-DRAW_DEFINITIONS=${_raw_definitions}")
    get_filename_component(_provider_name "${_provider}" NAME)
    _run("direct consumer run" "${_direct}/build/bin/vellum-mirror-direct-consumer"
        "${_canvas}" "${_provider_name}" "${_direct}/build/liblocal-provider-control.so")

    # Loading both frontends gives one provider image, and the census that
    # proves one owner for Dawn and Skia refuses a real second copy.
    set(_gpu "${_prefix}/${VELLUM_INSTALL_LIBDIR}/libvellum-gpu.so")
    set(_images "${_work}/images")
    file(COPY "${_mirror_tools}/consumer/runtime_image_census_main.cpp"
        "${_mirror_tools}/consumer/cross_image_main.cpp" "${_mirror_tools}/consumer/loaded_images.hpp"
        DESTINATION "${_images}")
    file(WRITE "${_images}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumRuntimeImages LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
link_libraries(${CMAKE_DL_LIBS})
add_executable(vellum-runtime-image-census runtime_image_census_main.cpp)
add_executable(vellum-cross-image-consumer cross_image_main.cpp)
]=])
    _build_consumer("runtime image census" "${_images}" "${_images}/build")
    _run("runtime image census" "${_images}/build/bin/vellum-runtime-image-census"
        "${_provider}" "${_gpu}" "${_canvas}")
    _run("shared provider symbol ownership" "${Python3_EXECUTABLE}" "${_topology}"
        "${_consumer_image}" "${_gpu}" "${_provider}" "${_canvas}")
    get_filename_component(_provider_dir "${_provider}" DIRECTORY)
    set(_duplicate "${_provider_dir}/libduplicate-provider.so")
    file(COPY_FILE "${_provider}" "${_duplicate}")
    _run("cross-image consumer load" "${_images}/build/bin/vellum-cross-image-consumer"
        "${_provider}" "${_duplicate}")
    _refused("a second provider image" "defines a second|incorrect"
        "${Python3_EXECUTABLE}" "${_topology}"
        "${_consumer_image}" "${_gpu}" "${_provider}" "${_canvas}" "${_duplicate}")
    file(REMOVE "${_duplicate}")
else()
    message(STATUS "NOT CHECKED on Windows: raw-path consumer, loaded images and provider ownership (no DLL reader)")
endif()

_configure_command(_configure "${_mirror_tools}/provider-conflict" "${_work}/conflict")
_refused("a consumer linking two Skia/Dawn providers" "VELLUM_SKIA_DAWN_PROVIDER" ${_configure})

if(VELLUM_ENABLE_V8)
    set(_v8 "${_work}/v8-consumer")
    file(COPY "${_mirror_tools}/consumer/v8_main.cpp" DESTINATION "${_v8}")
    file(WRITE "${_v8}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumV8Consumer LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(Vellum CONFIG REQUIRED)
add_executable(vellum-v8-consumer v8_main.cpp)
target_link_libraries(vellum-v8-consumer PRIVATE Vellum::MirrorView_script)
]=])
    _build_consumer("V8 consumer" "${_v8}" "${_v8}/build")
    _run("V8 consumer run" "${_v8}/build/bin/vellum-v8-consumer${_exe}" "${VELLUM_V8_VERSION}")
    message(STATUS "NOT CHECKED: V8 and provider symbol census (Mach-O only)")
endif()
