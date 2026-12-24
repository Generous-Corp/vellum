# Dawn for the browser build of the device library.
#
# A page has no Dawn library to link: Emscripten's emdawnwebgpu port supplies
# webgpu_cpp.h and binds it to navigator.gpu. The port's interface is not stable
# between releases, so this file pins the port release and names the Emscripten
# versions the device library was built and run in a browser with. Prove a new
# version with gpu-runtime.web-consumer before adding it here.

include_guard(GLOBAL)

set(GPU_RUNTIME_WEB_EMSCRIPTEN_VERSIONS 6.0.2 7.0.0)
set(GPU_RUNTIME_WEB_DAWN_PORT "v20260423.175430")
# Of the port's archive. Emscripten checks the download against its own copy.
set(GPU_RUNTIME_WEB_DAWN_SHA512 "42784f70b67197c614322f9fabb0f1dc64228a0de10e88f99941fa9d29bee9ad6683f4651d4eefd5a7a9fbd1f976eb522b190b683219ed1793e9b531c602ffa6")

# Stops configure unless this Emscripten is a proven one and its port is the
# pinned release. Reads variables and files only, so it also runs in script mode.
function(gpu_runtime_check_web_dawn)
    if(NOT EMSCRIPTEN_VERSION IN_LIST GPU_RUNTIME_WEB_EMSCRIPTEN_VERSIONS)
        list(JOIN GPU_RUNTIME_WEB_EMSCRIPTEN_VERSIONS ", " _proven)
        message(FATAL_ERROR "gpu-runtime: the browser device library is not proven with "
            "Emscripten '${EMSCRIPTEN_VERSION}' (proven: ${_proven})")
    endif()
    if("$ENV{EMCC_LOCAL_PORTS}" MATCHES "emdawnwebgpu")
        message(FATAL_ERROR "gpu-runtime: EMCC_LOCAL_PORTS replaces the pinned emdawnwebgpu port")
    endif()
    set(_port "${EMSCRIPTEN_ROOT_PATH}/tools/ports/emdawnwebgpu.py")
    if(NOT EXISTS "${_port}")
        message(FATAL_ERROR "gpu-runtime: Emscripten has no emdawnwebgpu port at ${_port}")
    endif()
    file(READ "${_port}" _text)
    string(FIND "${_text}" "\n_VERSION = '${GPU_RUNTIME_WEB_DAWN_PORT}'\n" _version)
    string(FIND "${_text}" "\nSHA512 = '${GPU_RUNTIME_WEB_DAWN_SHA512}'\n" _sha512)
    if(_version EQUAL -1 OR _sha512 EQUAL -1)
        message(FATAL_ERROR "gpu-runtime: ${_port} is not the pinned emdawnwebgpu "
            "${GPU_RUNTIME_WEB_DAWN_PORT}")
    endif()
endfunction()

# Defines VellumGpuRuntime::Dawn from the pinned port.
function(gpu_runtime_find_web_dawn)
    gpu_runtime_check_web_dawn()
    if(NOT TARGET VellumGpuRuntime::Dawn)
        add_library(VellumGpuRuntime::Dawn INTERFACE IMPORTED GLOBAL)
        target_compile_options(VellumGpuRuntime::Dawn INTERFACE --use-port=emdawnwebgpu)
        target_link_options(VellumGpuRuntime::Dawn INTERFACE --use-port=emdawnwebgpu)
    endif()
endfunction()
