add_executable(vellum-web-core
    src/web_runtime.cpp)

target_link_libraries(vellum-web-core PRIVATE Vellum::Graphics)
target_compile_features(vellum-web-core PRIVATE cxx_std_20)
set_target_properties(vellum-web-core PROPERTIES
    OUTPUT_NAME vellum_web_core
    SUFFIX ".js"
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/web-dist")

target_link_options(vellum-web-core PRIVATE
    "-sMODULARIZE=1"
    "-sEXPORT_ES6=1"
    "-sENVIRONMENT=web,node"
    "-sINITIAL_MEMORY=16777216"
    "-sFILESYSTEM=0"
    "-sASSERTIONS=1"
    "-sEXPORTED_FUNCTIONS=['_vellum_web_start','_vellum_web_stop','_vellum_web_begin_frame','_vellum_web_set_scale','_vellum_web_add_rectangle','_vellum_web_add_text','_vellum_web_set_backdrop','_malloc','_free','_vellum_web_begin_vector','_vellum_web_vector_group','_vellum_web_vector_end_group','_vellum_web_vector_path','_vellum_web_vector_dash','_vellum_web_vector_gradient','_vellum_web_vector_stop','_vellum_web_end_vector','_vellum_web_render','_vellum_web_command_count','_vellum_web_lowering_loss_count','_vellum_web_refused','_vellum_web_refusal_reason','_vellum_web_diagnostic_count','_vellum_web_diagnostic_code','_vellum_web_diagnostic_node_id','_vellum_web_diagnostic_message','_vellum_web_command_digest','_vellum_web_backend_name']"
    "-sEXPORTED_RUNTIME_METHODS=['cwrap','HEAPF32']")

file(MAKE_DIRECTORY "${CMAKE_BINARY_DIR}/web-dist/vellum-ui")
foreach(_vellum_web_asset index.html style.css demo.js vector-canvas.js)
    configure_file(
        "${CMAKE_CURRENT_SOURCE_DIR}/shell/${_vellum_web_asset}"
        "${CMAKE_BINARY_DIR}/web-dist/${_vellum_web_asset}"
        COPYONLY)
endforeach()
set(_vellum_ui_runtime_modules
    design.js effects.js feature-versions.generated.js index.js jsx-runtime.js
    limits.generated.js runtime.js services.js utf8.js)
foreach(_vellum_ui_module IN LISTS _vellum_ui_runtime_modules)
    configure_file(
        "${PROJECT_SOURCE_DIR}/packages/vellum-ui/src/${_vellum_ui_module}"
        "${CMAKE_BINARY_DIR}/web-dist/vellum-ui/${_vellum_ui_module}"
        COPYONLY)
endforeach()

add_custom_command(TARGET vellum-web-core POST_BUILD
    COMMAND "${CMAKE_COMMAND}" -E copy_directory
        "${CMAKE_CURRENT_SOURCE_DIR}/shell"
        "$<TARGET_FILE_DIR:vellum-web-core>"
    COMMAND "${CMAKE_COMMAND}" -E make_directory
        "$<TARGET_FILE_DIR:vellum-web-core>/vellum-ui"
    VERBATIM)
foreach(_vellum_ui_module IN LISTS _vellum_ui_runtime_modules)
    add_custom_command(TARGET vellum-web-core POST_BUILD
        COMMAND "${CMAKE_COMMAND}" -E copy_if_different
            "${PROJECT_SOURCE_DIR}/packages/vellum-ui/src/${_vellum_ui_module}"
            "$<TARGET_FILE_DIR:vellum-web-core>/vellum-ui/${_vellum_ui_module}"
        VERBATIM)
endforeach()

if(VELLUM_BUILD_TESTS)
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    add_test(NAME vellum.web.bench-unit
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/bench/test_bench.py")
    add_test(NAME vellum.web.layout-contract
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_layout_contract.py")
    add_test(NAME vellum.web.browser-process-cleanup
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_browser_process_cleanup.py")
    add_test(NAME vellum.web.browser-proof-wait
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_browser_proof_wait.py")
    add_test(NAME vellum.web.make-native-reference
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_make_native_reference.py")
    add_test(NAME vellum.web.superconvolver-negative-control-status
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_superconvolver_negative_control.py")
    add_test(NAME vellum.web.dist-imports
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/check_web_dist_imports.py"
            --root "$<TARGET_FILE_DIR:vellum-web-core>")
    add_test(NAME vellum.web.dist-imports-unit
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_web_dist_imports.py")
    add_test(NAME vellum.web.no-engine
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/check_wasm_no_engine.py"
            "$<TARGET_FILE_DIR:vellum-web-core>/vellum_web_core.wasm")
    add_test(NAME vellum.web.no-engine-negative-control
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/check_wasm_no_engine.py"
            --negative-control)
    add_test(NAME vellum.web.browser-smoke
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/run_browser_smoke.py"
            --root "$<TARGET_FILE_DIR:vellum-web-core>")
    add_test(NAME vellum.web.vector-canvas-core-oracle
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/run_vector_canvas_oracle.py"
            --core-root "$<TARGET_FILE_DIR:vellum-web-core>"
            --shell "${CMAKE_CURRENT_SOURCE_DIR}/shell")
    set_tests_properties(vellum.web.vector-canvas-core-oracle PROPERTIES SKIP_RETURN_CODE 77)
    add_test(NAME vellum.web.editor-session
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/run_editor_session_browser.py"
            --core-root "$<TARGET_FILE_DIR:vellum-web-core>"
            --capture-dir "${CMAKE_BINARY_DIR}/web-captures/editor-session")
    add_test(NAME vellum.web.editor-session-negative-control
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/run_editor_session_browser.py"
            --core-root "$<TARGET_FILE_DIR:vellum-web-core>"
            --capture-dir "${CMAKE_BINARY_DIR}/web-captures/editor-session-negative-control"
            --negative-control)
    set_tests_properties(vellum.web.editor-session vellum.web.editor-session-negative-control
        PROPERTIES SKIP_RETURN_CODE 77)
    add_test(NAME vellum.web.superconvolver-view
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/run_superconvolver_view_browser.py"
            --core-root "$<TARGET_FILE_DIR:vellum-web-core>"
            --capture-dir "${CMAKE_BINARY_DIR}/web-captures/superconvolver-view")
    set(_vellum_superconvolver_controls
        move swap missing-chip missing-label missing-field solid-background placeholder)
    foreach(control IN LISTS _vellum_superconvolver_controls)
        add_test(NAME vellum.web.superconvolver-view-${control}-control
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/tests/run_superconvolver_view_browser.py"
                --core-root "$<TARGET_FILE_DIR:vellum-web-core>"
                --capture-dir "${CMAKE_BINARY_DIR}/web-captures/superconvolver-view-${control}-control"
                --negative-control ${control})
    endforeach()
    set_tests_properties(vellum.web.superconvolver-view PROPERTIES SKIP_RETURN_CODE 77)
    foreach(control IN LISTS _vellum_superconvolver_controls)
        set_tests_properties(vellum.web.superconvolver-view-${control}-control
            PROPERTIES SKIP_RETURN_CODE 77)
    endforeach()
    add_test(NAME vellum.web.text-ime-accessibility
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/run_text_semantics_browser.py"
            --core-root "$<TARGET_FILE_DIR:vellum-web-core>"
            --source-root "${PROJECT_SOURCE_DIR}")
    add_test(NAME vellum.web.phase3-exact-browser
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/run_text_semantics_browser.py"
            --core-root "$<TARGET_FILE_DIR:vellum-web-core>"
            --source-root "${PROJECT_SOURCE_DIR}"
            --fixture phase3)
endif()
