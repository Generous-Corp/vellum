# vellum_add_web_editor(<name> SOURCES <file>...
#     [EXPORTED_FUNCTIONS <function>...] [ASSETS <file>...])
#
# An editor as a module for a page: <name>.js, whose default export creates it,
# and <name>.wasm beside it, which it finds wherever the page is. The page calls the EXPORTED_FUNCTIONS, which are
# extern "C", through ccall or as _<function>. Each of the ASSETS is in <name>.data,
# and the editor opens it as /<file name>.
#
# Single-threaded: a source that starts a std::thread aborts when it runs.
function(vellum_add_web_editor name)
    cmake_parse_arguments(PARSE_ARGV 1 _editor "" "" "SOURCES;EXPORTED_FUNCTIONS;ASSETS")
    if(NOT _editor_SOURCES)
        message(FATAL_ERROR "vellum_add_web_editor(${name}): SOURCES is required")
    endif()
    if(_editor_UNPARSED_ARGUMENTS OR _editor_KEYWORDS_MISSING_VALUES)
        message(FATAL_ERROR "vellum_add_web_editor(${name}): unexpected or empty: "
            "${_editor_UNPARSED_ARGUMENTS} ${_editor_KEYWORDS_MISSING_VALUES}")
    endif()

    set(_asset_names "")
    set(_asset_paths "")
    set(_asset_options "")
    foreach(_asset IN LISTS _editor_ASSETS)
        get_filename_component(_path "${_asset}" ABSOLUTE)
        get_filename_component(_asset_name "${_asset}" NAME)
        if(NOT EXISTS "${_path}" OR IS_DIRECTORY "${_path}")
            message(FATAL_ERROR "vellum_add_web_editor(${name}): no asset file ${_path}")
        endif()
        if(_asset_name IN_LIST _asset_names)
            message(FATAL_ERROR "vellum_add_web_editor(${name}): two assets are named ${_asset_name}")
        endif()
        list(APPEND _asset_names "${_asset_name}")
        list(APPEND _asset_paths "${_path}")
        # Emscripten splits at an @ that is not doubled.
        string(REPLACE "@" "@@" _packed "${_path}")
        string(REPLACE "@" "@@" _asset_name "${_asset_name}")
        list(APPEND _asset_options "SHELL:--preload-file \"${_packed}@/${_asset_name}\"")
    endforeach()
    # The page's folder is where Emscripten would look for <name>.data. It also
    # turns the options into the module, so each module gets a copy: a page may
    # use one object for several. This runs before the module exports Module, and
    # a --pre-js too late.
    #
    # A browser that lacks a WebAssembly feature refuses to compile the module,
    # and so does any browser that is served something else in its place. The two
    # errors differ by browser, so one message covers both.
    set(_locate "${CMAKE_CURRENT_BINARY_DIR}/${name}-locate.js")
    file(CONFIGURE OUTPUT "${_locate}" @ONLY CONTENT [[
{
  const create = Module;
  Module = (options = {}) => create({
    ...options,
    locateFile: options.locateFile ?? ((file) => new URL(file, import.meta.url).href),
  }).catch((error) => {
    if (!String(error).includes("CompileError")) throw error;
    throw new Error("This editor cannot run here. The browser may be too old for it, or its files " +
        "did not load completely. Try a current browser, or load the page again.", { cause: error });
  });
}
]])
    list(APPEND _asset_options "SHELL:--extern-pre-js \"${_locate}\"")
    list(APPEND _asset_paths "${_locate}")

    add_executable(${name} ${_editor_SOURCES})
    set_target_properties(${name} PROPERTIES SUFFIX ".js")
    target_link_libraries(${name} PRIVATE Vellum::WebView)
    list(TRANSFORM _editor_EXPORTED_FUNCTIONS PREPEND "_")
    list(JOIN _editor_EXPORTED_FUNCTIONS "," _exported)
    if(_exported)
        string(PREPEND _exported ",")
    endif()
    # Emscripten's 64 KB stack overflows on a JSON document 512 levels deep, which
    # choc's parser accepts. A wasm stack cannot grow.
    target_link_options(${name} PRIVATE "-sSTACK_SIZE=524288"
        "-sENVIRONMENT=web" "-sMODULARIZE=1" "-sEXPORT_ES6=1" "-sALLOW_MEMORY_GROWTH=1" "--no-entry"
        "-sEXPORTED_FUNCTIONS=_malloc,_free${_exported}"
        "-sEXPORTED_RUNTIME_METHODS=ccall,cwrap,UTF8ToString,stringToNewUTF8,HEAPU8,HEAP32,HEAPF32"
        ${_asset_options})
    set_property(TARGET ${name} APPEND PROPERTY LINK_DEPENDS ${_asset_paths})
endfunction()
