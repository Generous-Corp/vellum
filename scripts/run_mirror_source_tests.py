#!/usr/bin/env python3
"""Run the source-only mirror checks relevant to a committed change.

The complete ``tools/mirror`` discovery is useful as a scheduled backstop, but
it is too large for every local gate.  The small source checks run whenever a
framework or mirror input changes.  A slower module is added only when one of
the source files it reads changed.  Each module is a separate process so the
output records its elapsed time and a failing module cannot be hidden by a
later one.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

# These modules all completed in under three seconds on the gate Mac.  Keep
# them on every relevant change so a new source path cannot avoid the cheap
# structural controls.  The measured discovery is recorded in the handoff.
CHEAP_MODULES = (
    "tools.mirror.test_blob_cache_test_truthfulness",
    "tools.mirror.test_check_libcxx_availability",
    "tools.mirror.test_check_shared_exception_typeinfo",
    "tools.mirror.test_child_process_header",
    "tools.mirror.test_chromium_raw_ptr_port",
    "tools.mirror.test_compare_codemodel",
    "tools.mirror.test_framework_ports",
    "tools.mirror.test_gpu_compute_pool_port",
    "tools.mirror.test_gpu_diagnostics_port",
    "tools.mirror.test_gpu_pass_state_port",
    "tools.mirror.test_gpu_runtime_census",
    "tools.mirror.test_gpu_runtime_include_pin",
    "tools.mirror.test_gpu_surface_dawn_port",
    "tools.mirror.test_gpu_surface_guard",
    "tools.mirror.test_graphics_tests_windows_sources",
    "tools.mirror.test_framework_tests_windows_names",
    "tools.mirror.test_mirror_provider_link",
    "tools.mirror.test_mirror_symbol_intersection",
    "tools.mirror.test_platform_build_info_versions",
    "tools.mirror.test_platform_record_processor",
    "tools.mirror.test_port_respell",
    "tools.mirror.test_python_compatibility",
    "tools.mirror.test_runtime_images_definitions",
    "tools.mirror.test_software_adapter_timing",
    "tools.mirror.test_symbol_census",
    "tools.mirror.test_unexports_relink",
    "tools.mirror.test_v8_symbol_census",
    "tools.mirror.test_win_plugin_editor_host",
    "tools.mirror.test_windows_exports",
    "tools.mirror.test_windows_exports_cross_configure",
    "tools.mirror.test_windows_font_directory_lookup",
    "tools.mirror.test_windows_framework_tests_sources",
    "tools.mirror.test_windows_workflow_ctest_split",
    "tools.mirror.test_windows_workflow_test_names",
    "tools.mirror.test_write_platform_record",
    "tools.mirror.test_definition_respellings",
)

# A module is selected when a file it reads changes.  The cheap list above is
# deliberately separate from this table.  Paths are repository-relative and
# may end in ``/`` for a directory prefix.
MODULE_PATHS = {
    "tools.mirror.test_definition_respellings": ("framework/", "tools/mirror/mirror_package.py",
                                                   "tools/mirror/framework_ports.py",
                                                   "provenance/framework/"),
    "tools.mirror.test_mirror_package": ("tools/mirror/mirror_package.py", "tools/mirror/VellumMirror.cmake",
                                          "framework/tools/", "provenance/framework/"),
    "tools.mirror.test_mirror_platform_targets": ("tools/mirror/platform_closures.py",
                                                   "tools/mirror/VellumMirrorPlatform.cmake",
                                                   "tools/mirror/VellumMirror.cmake",
                                                   "framework/tools/", "provenance/framework/platforms/"),
    "tools.mirror.test_platform_cmake": ("tools/mirror/VellumMirrorPlatform.cmake",
                                          "tools/mirror/VellumMirror.cmake",
                                          "provenance/framework/platforms/"),
    "tools.mirror.test_rename_mirror_namespace": ("tools/mirror/rename_mirror_namespace.py",
                                                   "tools/mirror/rename_literal_exclusions.json"),
    "tools.mirror.test_verify_mirror_inertness": ("tools/mirror/verify_mirror_inertness.py",
                                                   "tools/mirror/nm_symbols.py", "tools/mirror/rtti_ownership.py",
                                                   "tools/mirror/VellumMirror.cmake"),
    "tools.mirror.test_ports_ledger_merge": ("tools/mirror/ports_ledger_merge.py",
                                              "tools/mirror/framework_ports.py", "provenance/framework/"),
    "tools.mirror.test_port_respell": ("tools/mirror/port_respell.py", "framework/"),
    "tools.mirror.test_runtime_source": ("tools/mirror/runtime_source.py", "gpu-runtime/",
                                          "tools/mirror/VellumMirror.cmake"),
    "tools.mirror.test_runtime_images_definitions": ("tools/mirror/RuntimeImagesDefinitions.cmake",
                                                      "gpu-runtime/", "framework/"),
    "tools.mirror.test_gpu_proc_installer_port": ("framework/core/render/", "gpu-runtime/"),
    "tools.mirror.test_gpu_runtime_windows_sources": ("gpu-runtime/",),
    "tools.mirror.test_install_consumer_msvc_runtime": ("tools/mirror/VellumMirror.cmake", "graphics/tests/legacy_install_consumer/",
                                                         "apps/minimal-scene/"),
    "tools.mirror.test_install_consumer_windows_runtime": ("tools/mirror/VellumMirror.cmake", "graphics/tests/legacy_install_consumer/",
                                                            "apps/minimal-scene/", "tools/mirror/js-bytecode-consumer/"),
    "tools.mirror.test_mirror_provider_export_def": ("tools/mirror/VellumMirror.cmake", "graphics/"),
    "tools.mirror.test_mirror_windows_exports": ("tools/mirror/VellumMirror.cmake",
                                                  "tools/mirror/VellumWindowsExports.cmake"),
    "tools.mirror.test_unexports_relink": ("cmake/", "gpu-runtime/", "tools/mirror/VellumMirror.cmake"),
    "tools.mirror.test_windows_icu_data_staging": ("cmake/VellumWindowsRuntimeLayout.cmake",
                                                    "cmake/VellumIcuData.cmake"),
    "tools.mirror.test_windows_msvc_runtime": ("cmake/VellumMsvcRuntime.cmake",),
}


def changed_paths(base: str) -> list[str]:
    result = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", f"{base}...HEAD"],
        cwd=ROOT, check=False, capture_output=True, text=True,
    )
    if result.returncode:
        raise SystemExit(f"mirror-source-tests: cannot compare {base}...HEAD: {result.stderr.strip()}")
    return [line for line in result.stdout.splitlines() if line]


def matches(path: str, pattern: str) -> bool:
    return path == pattern or path.startswith(pattern)


def selected_modules(paths: list[str]) -> list[str]:
    if not any(path.startswith(("framework/", "tools/mirror/")) for path in paths):
        return []
    selected = set(CHEAP_MODULES)
    for module, patterns in MODULE_PATHS.items():
        if any(matches(path, pattern) for path in paths for pattern in patterns):
            selected.add(module)
    # A changed test module must run itself even when its production input is
    # not in the table yet.  This keeps newly added source checks fail-closed.
    for path in paths:
        if path.startswith("tools/mirror/test_") and path.endswith(".py"):
            selected.add("tools.mirror." + Path(path).stem)
    return sorted(selected)


def run(modules: list[str]) -> int:
    failures = 0
    for module in modules:
        started = time.monotonic()
        # Discovery from tools/mirror preserves the import path used by the
        # existing lane.  A few modules intentionally import sibling helpers
        # by their short name, so direct dotted imports would be incorrect.
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tools/mirror",
             "-p", Path(module.replace("tools.mirror.", "") + ".py").name],
            cwd=ROOT,
        )
        elapsed = time.monotonic() - started
        status = "PASS" if result.returncode == 0 else "FAIL"
        print(f"mirror-source-tests: {status} {module} ({elapsed:.3f}s)", flush=True)
        failures |= result.returncode != 0
    return int(failures)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="origin/main", help="base commit used to select changed paths")
    args = parser.parse_args(argv)
    paths = changed_paths(args.base)
    modules = selected_modules(paths)
    if not modules:
        print("mirror-source-tests: PASS no framework/ or tools/mirror/ inputs changed")
        return 0
    print(f"mirror-source-tests: {len(paths)} changed paths, {len(modules)} modules selected")
    return run(modules)


if __name__ == "__main__":
    raise SystemExit(main())
