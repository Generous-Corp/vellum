# Reads the compile definitions a raw-path consumer applies from the installed
# runtime-images.json. The member must be a JSON array of strings; anything else
# (an object, a number, an array holding a non-string) is a malformed manifest
# and fails here rather than being read as a list by index. Each string must be
# one of the definitions Vellum supports, spelled exactly: the consumer gate
# puts them in INTERFACE_COMPILE_DEFINITIONS, where CMake would evaluate a
# generator expression or split a list. scripts/install_core.py keeps the same
# set (RUNTIME_COMPILE_DEFINITIONS).
#
# vellum_runtime_images_definitions(<json-text> <out-var>)
function(vellum_runtime_images_definitions json out_var)
    string(JSON type ERROR_VARIABLE error TYPE "${json}" compile_definitions)
    if(error)
        message(FATAL_ERROR "runtime-images.json has no compile_definitions: ${error}")
    endif()
    if(NOT type STREQUAL "ARRAY")
        message(FATAL_ERROR "runtime-images.json compile_definitions is ${type}, not an array of strings")
    endif()
    string(JSON count LENGTH "${json}" compile_definitions)
    set(definitions "")
    if(count GREATER 0)
        math(EXPR last "${count} - 1")
        foreach(index RANGE ${last})
            string(JSON entry_type TYPE "${json}" compile_definitions ${index})
            if(NOT entry_type STREQUAL "STRING")
                message(FATAL_ERROR
                    "runtime-images.json compile_definitions[${index}] is ${entry_type}, not a string")
            endif()
            string(JSON entry GET "${json}" compile_definitions ${index})
            if(NOT entry STREQUAL "VELLUM_RUNTIME_LOG_SHARED_STATE=1")
                message(FATAL_ERROR
                    "runtime-images.json compile_definitions[${index}] is not a supported definition: '${entry}'")
            endif()
            list(FIND definitions "${entry}" repeated)
            if(NOT repeated EQUAL -1)
                message(FATAL_ERROR
                    "runtime-images.json compile_definitions[${index}] repeats '${entry}'")
            endif()
            list(APPEND definitions "${entry}")
        endforeach()
    endif()
    set(${out_var} "${definitions}" PARENT_SCOPE)
endfunction()

if(CMAKE_SCRIPT_MODE_FILE STREQUAL CMAKE_CURRENT_LIST_FILE)
    # cmake -DMANIFEST=<runtime-images.json> -P RuntimeImagesDefinitions.cmake
    file(READ "${MANIFEST}" _json)
    vellum_runtime_images_definitions("${_json}" _definitions)
    message("${_definitions}")
endif()
