"""Evaluates VellumMirror.cmake itself for each declared platform.

The probe in platform_targets/ includes the real module under a forced-compiler
toolchain for the target system, with a stand-in planner and V8 resolver, and
reads back the target properties the module generated. Nothing is compiled.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
PROBE = HERE / "platform_targets"
CC = shutil.which("clang") or shutil.which("cc")
CXX = shutil.which("clang++") or shutil.which("c++")


# The platforms the tests below probe. A declared platform missing from this
# set fails test_every_declared_platform_is_probed instead of going unprobed.
PROBED_PLATFORMS = {("Linux", "x86_64"), ("Windows", "AMD64")}


def declared_non_darwin(record_root: Path | None = None) -> set[tuple[str, str]]:
    """The non-Darwin platforms VellumMirrorPlatform.cmake declares."""
    override = f'set(VELLUM_MIRROR_PLATFORM_RECORD_ROOT "{record_root}")\n' if record_root else ""
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "declared.cmake"
        script.write_text(
            'cmake_minimum_required(VERSION 3.24)\n'
            f'include("{HERE / "VellumMirrorPlatform.cmake"}")\n{override}'
            'vellum_mirror_declared_platforms(_p)\nforeach(_x IN LISTS _p)\n'
            '    message(STATUS "DECLARED ${_x}")\nendforeach()\n', encoding="utf-8")
        result = subprocess.run(["cmake", "-P", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    found = set()
    for line in (result.stdout + result.stderr).splitlines():
        if "DECLARED " in line:
            system, processor = line.split("DECLARED ", 1)[1].strip().split("|")
            if system != "Darwin":
                found.add((system, processor))
    return found


def link_tree(source: Path, destination: Path, replace: dict[str, Path]) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for entry in source.iterdir():
        if entry.name in ("__pycache__", ".DS_Store"):
            continue
        if entry.name in replace:
            (destination / entry.name).symlink_to(replace[entry.name])
        else:
            (destination / entry.name).symlink_to(entry)


def make_root(tmp: Path) -> Path:
    """A project root whose mirror module is the real one but whose planner and
    V8 resolver are the probe's stand-ins."""
    root = tmp / "root"
    root.mkdir()
    for name in ("provenance", "gpu-runtime"):
        (root / name).symlink_to(REPO / name)
    link_tree(HERE, root / "tools/mirror", {"mirror_package.py": PROBE / "stub_mirror_package.py"})
    framework = root / "framework"
    link_tree(REPO / "framework", framework, {})
    # The framework's tools directory is rebuilt so one resolver can be replaced.
    (framework / "tools").unlink()
    link_tree(REPO / "framework/tools", framework / "tools", {})
    (framework / "tools/cmake").unlink()
    link_tree(REPO / "framework/tools/cmake", framework / "tools/cmake",
              {"VellumV8Provider.cmake": PROBE / "StubV8Provider.cmake"})
    git = ["git", "-C", str(root), "-c", "user.name=probe", "-c", "user.email=probe@example.com"]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "probe"], check=True)
    return root


def toolchain(system: str, processor: str, path: Path) -> None:
    # Windows-Clang enables RC during configure, even without resource sources.
    # This probe never compiles resources and must not need a Windows SDK.
    resource_compiler = ('set(CMAKE_RC_COMPILER "${CMAKE_COMMAND}")\n'
                         if system == "Windows" else "")
    path.write_text(
        f'set(CMAKE_SYSTEM_NAME {system})\n'
        f'set(CMAKE_SYSTEM_PROCESSOR {processor})\n'
        f'set(CMAKE_C_COMPILER "{CC}")\nset(CMAKE_CXX_COMPILER "{CXX}")\n'
        'set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)\n'
        f'{resource_compiler}', encoding="utf-8")


def probe(tmp: Path, system: str, processor: str, v8: bool) -> dict[tuple[str, str], str]:
    root = make_root(tmp)
    report = tmp / "report.txt"
    command = ["cmake", "-S", str(PROBE), "-B", str(tmp / "build"),
               f"-DPROBE_ROOT={root}", f"-DPROBE_REPORT={report}",
               f"-DPROBE_V8={'ON' if v8 else 'OFF'}", "-DCMAKE_BUILD_TYPE=Release"]
    if system == "Darwin":
        command.append(f"-DCMAKE_OSX_ARCHITECTURES={processor}")
    else:
        toolchain(system, processor, tmp / "toolchain.cmake")
        command.append(f"-DCMAKE_TOOLCHAIN_FILE={tmp / 'toolchain.cmake'}")
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(f"{system} probe configure failed:\n{result.stdout}\n{result.stderr}")
    properties = {}
    for line in report.read_text(encoding="utf-8").splitlines():
        target, prop, value = line.split("|", 2)
        properties[(target, prop)] = value
    return properties


def v8_provider_path(props) -> str:
    """The provider path the module compiles into pulp-view-script."""
    match = re.search(r'PULP_V8_PROVIDER_PATH=\\*"([^"\\]*)',
                      props[("pulp-view-script", "COMPILE_DEFINITIONS")])
    assert match, "pulp-view-script carries no PULP_V8_PROVIDER_PATH"
    return match.group(1)


@unittest.skipIf(os.name == "nt", "the probe root is assembled from symlinks")
@unittest.skipUnless(CC and CXX, "the probe needs a C and C++ compiler to identify")
class MirrorPlatformTargetTests(unittest.TestCase):
    def run_platform(self, system: str, processor: str, v8: bool = True):
        with tempfile.TemporaryDirectory() as tmp:
            return probe(Path(tmp), system, processor, v8)

    def test_every_declared_platform_is_probed(self) -> None:
        self.assertEqual(declared_non_darwin(), PROBED_PLATFORMS)

    def test_a_declared_platform_that_is_not_probed_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "platforms"
            for key in ("linux-x64", "windows-x64"):
                shutil.copytree(REPO / "provenance/framework/platforms" / key, root / key)
            extra = root / "linux-arm64"
            extra.mkdir()
            text = (root / "linux-x64/record.json").read_text(encoding="utf-8")
            text = text.replace('"platform": "linux-x64"', '"platform": "linux-arm64"')
            text = text.replace('"processor": "x86_64"', '"processor": "aarch64"')
            (extra / "record.json").write_text(text, encoding="utf-8")
            index = {"schema": "vellum.framework-platform-index.v1", "platforms": {
                key: f"provenance/framework/platforms/{key}/record.json"
                for key in ("linux-x64", "windows-x64", "linux-arm64")}}
            (root / "index.json").write_text(json.dumps(index), encoding="utf-8")
            declared = declared_non_darwin(root)
        self.assertIn(("Linux", "aarch64"), declared)
        self.assertNotEqual(declared, PROBED_PLATFORMS)

    def test_linux_generates_origin_rpath_x11_host_and_so_provider(self) -> None:
        props = self.run_platform("Linux", "x86_64")
        for unit in ("view-core", "view-script", "canvas"):
            rpath = props[(f"vellum-mirror-{unit}", "INSTALL_RPATH")]
            self.assertIn("$ORIGIN", rpath)
            self.assertNotIn("@loader_path", rpath)
            self.assertEqual(props[(f"vellum-mirror-{unit}", "OSX_ARCHITECTURES")], "")
            self.assertNotIn("exported_symbols_list",
                             props[(f"vellum-mirror-{unit}", "LINK_OPTIONS")])
        self.assertEqual(v8_provider_path(props), "libv8.so")
        sources = props[("pulp-view-core", "SOURCES")]
        self.assertIn("gpu_plugin_editor_host_x11.cpp", sources)
        self.assertIn("plugin_view_host.cpp", sources)
        self.assertNotIn("gpu_plugin_editor_host_win.cpp", sources)
        self.assertIn("X11::X11", props[("pulp-view-core", "LINK_LIBRARIES")])
        self.assertIn("Vellum::SkiaDawnProvider",
                      props[("vellum-mirror-canvas", "INTERFACE_LINK_LIBRARIES")])
        self.assertIn("vellum-v8", props[("vellum-skia-dawn-provider", "LINK_LIBRARIES")])

    def test_windows_generates_win32_host_and_dll_provider(self) -> None:
        props = self.run_platform("Windows", "AMD64")
        for unit in ("view-core", "view-script", "canvas"):
            self.assertEqual(props[(f"vellum-mirror-{unit}", "INSTALL_RPATH")], "")
            self.assertEqual(props[(f"vellum-mirror-{unit}", "OSX_ARCHITECTURES")], "")
        self.assertEqual(v8_provider_path(props), "v8.dll")
        sources = props[("pulp-view-core", "SOURCES")]
        self.assertIn("gpu_plugin_editor_host_win.cpp", sources)
        self.assertNotIn("gpu_plugin_editor_host_x11.cpp", sources)
        self.assertIn("Vellum::SkiaDawnProvider",
                      props[("vellum-mirror-canvas", "INTERFACE_LINK_LIBRARIES")])

    def test_darwin_keeps_loader_path_arm64_and_dylib_provider(self) -> None:
        if os.uname().sysname != "Darwin":
            self.skipTest("the Darwin control needs a macOS host")
        props = self.run_platform("Darwin", "arm64")
        # The units' objects live in the provider: a unit's package target is
        # an interface on it, and its installed file is a forwarding image.
        for unit in ("view-core", "view-script", "canvas"):
            self.assertEqual(props[(f"vellum-mirror-{unit}", "TYPE")], "INTERFACE_LIBRARY")
            self.assertIn("Vellum::SkiaDawnProvider",
                          props[(f"vellum-mirror-{unit}", "INTERFACE_LINK_LIBRARIES")])
            self.assertEqual(props[(f"vellum-mirror-{unit}-image", "TYPE")], "SHARED_LIBRARY")
        self.assertIn("pulp-view-core", props[("vellum-skia-dawn-provider", "LINK_LIBRARIES")])
        self.assertIn("@loader_path", props[("vellum-mirror-view-core-image", "INSTALL_RPATH")])
        self.assertEqual(props[("vellum-mirror-view-core-image", "OSX_ARCHITECTURES")], "arm64")
        self.assertEqual(v8_provider_path(props), "@rpath/libv8.dylib")
        self.assertIn("exported_symbols_list",
                      props[("vellum-mirror-canvas-image", "LINK_OPTIONS")])
        self.assertIn("reexport_library",
                      props[("vellum-mirror-canvas-image", "LINK_OPTIONS")])

    def test_an_undeclared_system_is_refused_by_the_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(AssertionError) as raised:
                probe(Path(tmp), "FreeBSD", "amd64", False)
        self.assertIn("requires a verified platform closure", " ".join(str(raised.exception).split()))

    def test_darwin_mirror_images_use_the_requested_intel_architecture(self) -> None:
        if os.uname().sysname != "Darwin":
            self.skipTest("the probe needs macOS")
        props = self.run_platform("Darwin", "x86_64", v8=False)
        for unit in ("view-core", "view-script", "canvas"):
            self.assertEqual(props[(f"vellum-mirror-{unit}-image", "OSX_ARCHITECTURES")], "x86_64")


SYSTEM_FLAGS = {
    "Windows": {"WIN32": True, "UNIX": False, "APPLE": False},
    "Linux": {"WIN32": False, "UNIX": True, "APPLE": False},
    "Darwin": {"WIN32": False, "UNIX": True, "APPLE": True},
}
TEST_SOURCE_NAME = re.compile(r"[A-Za-z0-9_]+_test\.(?:cpp|mm)")
CMAKE_COMMAND = re.compile(
    r"(?s)\b([A-Za-z_][A-Za-z0-9_]*)\s*\(((?:[^()\"]|\"[^\"]*\"|\((?:[^()]|\([^()]*\))*\))*)\)")


def cmake_commands(text: str) -> list[tuple[str, str]]:
    clean = re.sub(r"(?m)#.*$", "", text)
    return [(m.group(1).lower(), m.group(2)) for m in CMAKE_COMMAND.finditer(clean)]


def _tri_not(value):
    return None if value is None else not value


def _tri_and(left, right):
    if left is False or right is False:
        return False
    return None if left is None or right is None else True


def _tri_or(left, right):
    if left is True or right is True:
        return True
    return None if left is None or right is None else False


def evaluate_condition(condition: str, system: str):
    """A CMake if() condition for one platform: True, False, or None when it depends on something else.

    Platform terms (CMAKE_SYSTEM_NAME STREQUAL "x", WIN32, UNIX, APPLE) are
    exact. TARGET tests and project options are unknown (None), so a branch
    behind one is treated as possibly taken.
    """
    tokens = re.findall(r'"[^"]*"|\(|\)|[^\s()]+', condition)
    position = 0

    def peek():
        return tokens[position] if position < len(tokens) else None

    def take():
        nonlocal position
        position += 1
        return tokens[position - 1]

    def atom():
        token = take()
        if token == "(":
            value = disjunction()
            if peek() == ")":
                take()
            return value
        if token == "NOT":
            return _tri_not(atom())
        if token == "TARGET":
            take()
            return None
        if token == "CMAKE_SYSTEM_NAME" and peek() == "STREQUAL":
            take()
            return system == take().strip('"')
        return SYSTEM_FLAGS[system].get(token)

    def conjunction():
        value = atom()
        while peek() == "AND":
            take()
            value = _tri_and(value, atom())
        return value

    def disjunction():
        value = conjunction()
        while peek() == "OR":
            take()
            value = _tri_or(value, conjunction())
        return value

    return disjunction()


def effective_test_sources(text: str, system: str) -> set[str]:
    """Test sources the framework-tests CMakeLists registers or records on one platform.

    Walks the file as that platform's configure would: platform conditions are
    exact (the other branch is skipped), conditions on targets or options keep
    both branches, and function bodies are skipped. A set() list that is never
    passed to a registration does not count.
    """
    registered: set[str] = set()
    variables: dict[str, list[str]] = {}
    # Frames: [parent_active, branch_taken, current_branch_possible].
    frames: list[list] = []
    function_depth = 0
    loops: list[dict[str, list[str]]] = []

    def active() -> bool:
        return function_depth == 0 and all(f[0] and f[2] for f in frames)

    def expand(args: str) -> str:
        def replace(match):
            name = match.group(1)
            for loop in reversed(loops):
                if name in loop:
                    return " ".join(loop[name])
            return " ".join(variables.get(name, []))
        return re.sub(r"\$\{([A-Za-z0-9_]+)\}", replace, args)

    for command, args in cmake_commands(text):
        if command in ("function", "macro"):
            function_depth += 1
        elif command in ("endfunction", "endmacro"):
            function_depth -= 1
        elif command == "if":
            outer = active() or function_depth > 0
            value = evaluate_condition(args, system) if function_depth == 0 else None
            frames.append([outer and function_depth == 0, value is True, value is not False])
        elif command == "elseif":
            frame = frames[-1]
            value = evaluate_condition(args, system)
            possible = (not frame[1]) and value is not False
            frame[1] = frame[1] or value is True
            frame[2] = possible
        elif command == "else":
            frame = frames[-1]
            frame[2] = not frame[1]
            frame[1] = True
        elif command == "endif":
            frames.pop()
        elif command == "foreach" and function_depth == 0:
            words = args.split()
            loop: dict[str, list[str]] = {}
            if len(words) > 2 and words[1] in ("IN",) and words[2] in ("ITEMS", "LISTS"):
                items = words[3:]
                if words[2] == "LISTS":
                    items = [x for name in items for x in variables.get(name, [])]
                loop[words[0]] = items
            loops.append(loop)
        elif command == "endforeach" and function_depth == 0:
            loops.pop()
        elif not active():
            continue
        elif command == "set":
            words = expand(args).split()
            if words:
                variables[args.split()[0]] = words[1:]
        elif command == "vellum_add_framework_test":
            registered.update(TEST_SOURCE_NAME.findall(expand(args)))
        elif command == "set_property" and "VELLUM_FRAMEWORK_TEST_SOURCES" in args:
            registered.update(TEST_SOURCE_NAME.findall(expand(args)))
        elif command == "add_executable":
            registered.update(TEST_SOURCE_NAME.findall(expand(args)))
    return registered


class FrameworkTestsRegisterOnEveryPlatformTest(unittest.TestCase):
    """Every test source is registered, or recorded, on each platform's configure.

    The registration check at the end of tools/framework-tests/CMakeLists.txt
    fails a configure when a *_test.cpp / *_test.mm is named by no
    vellum_add_framework_test() or VELLUM_FRAMEWORK_TEST_SOURCES write that
    the platform's configure actually runs. A source registered only inside an
    if(APPLE|UNIX|...) block must also be recorded in the else branch.
    """

    TESTS = HERE.parent / "framework-tests"

    def present(self) -> set[str]:
        return {path.name for pattern in ("*_test.cpp", "*_test.mm") for path in self.TESTS.glob(pattern)}

    def text(self) -> str:
        return (self.TESTS / "CMakeLists.txt").read_text(encoding="utf-8")

    def test_every_test_source_is_registered_or_recorded_on_every_platform(self) -> None:
        present = self.present()
        for system in SYSTEM_FLAGS:
            with self.subTest(system):
                self.assertEqual(sorted(present - effective_test_sources(self.text(), system)), [])

    def test_the_containment_seam_source_is_recorded_on_windows(self) -> None:
        self.assertIn("design_asset_containment_seam_test.cpp",
                      effective_test_sources(self.text(), "Windows"))

    SAMPLE = (
        'if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")\n'
        "    vellum_add_framework_test(a SOURCES a_test.cpp)\n"
        "else()\n"
        "    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES a_test.cpp)\n"
        "endif()\n")

    def test_controls_the_walker_reads_each_platforms_branch(self) -> None:
        for system in SYSTEM_FLAGS:
            self.assertEqual(effective_test_sources(self.SAMPLE, system), {"a_test.cpp"}, system)

    def test_controls_a_fallback_moved_into_the_darwin_branch_is_caught(self) -> None:
        moved = self.SAMPLE.replace("else()\n    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES a_test.cpp)\n", "else()\n")
        moved = moved.replace("a_test.cpp)\nelse()", "a_test.cpp)\n    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES b_test.cpp)\nelse()")
        self.assertNotIn("b_test.cpp", effective_test_sources(moved, "Windows"))
        self.assertIn("b_test.cpp", effective_test_sources(moved, "Darwin"))
        self.assertNotIn("a_test.cpp", effective_test_sources(moved, "Windows"))

    def test_controls_a_list_declaration_alone_is_not_registration(self) -> None:
        declared = 'if(UNIX)\nelse()\n    set(_unused a_test.cpp)\nendif()\n'
        self.assertEqual(effective_test_sources(declared, "Windows"), set())
        passed = 'set(_list a_test.cpp)\nvellum_add_framework_test(a SOURCES ${_list})\n'
        self.assertEqual(effective_test_sources(passed, "Linux"), {"a_test.cpp"})

    def test_controls_a_deleted_linux_fallback_is_caught(self) -> None:
        text = ('if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")\n    vellum_add_framework_test(a SOURCES a_test.cpp)\n'
                'elseif(WIN32)\n    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES a_test.cpp)\n'
                'else()\n    set(_linux a_test.cpp)\nendif()\n')
        self.assertIn("a_test.cpp", effective_test_sources(text, "Windows"))
        self.assertNotIn("a_test.cpp", effective_test_sources(text, "Linux"))

    def test_controls_an_empty_else_branch_records_nothing(self) -> None:
        text = ('if(TARGET x AND (APPLE OR UNIX))\n    vellum_add_framework_test(a SOURCES a_test.cpp)\nelse()\nendif()\n')
        self.assertEqual(effective_test_sources(text, "Windows"), set())  # the platform term is exact
        self.assertEqual(effective_test_sources(text, "Linux"), {"a_test.cpp"})
        option = 'if(VELLUM_OPTION)\n    vellum_add_framework_test(a SOURCES a_test.cpp)\nelse()\nendif()\n'
        self.assertEqual(effective_test_sources(option, "Windows"), {"a_test.cpp"})  # an option keeps both branches
        text = ('if(APPLE OR UNIX)\n    vellum_add_framework_test(a SOURCES a_test.cpp)\nelse()\nendif()\n')
        self.assertEqual(effective_test_sources(text, "Windows"), set())


def evaluate_guard(condition: str, system: str) -> bool:
    """A CMake `if()` made only of AND terms: STREQUAL on CMAKE_SYSTEM_NAME, NOT, and TARGET (taken as present).

    Anything else (an OR, parentheses, another variable) is refused, so a guard
    that also enables another platform cannot slip past the check.
    """
    result = True
    for term in condition.split(" AND "):
        words = term.split()
        negate = words[:1] == ["NOT"]
        if negate:
            words = words[1:]
        if len(words) == 3 and words[:2] == ["CMAKE_SYSTEM_NAME", "STREQUAL"] and words[2].startswith('"'):
            value = system == words[2].strip('"')
        elif len(words) == 2 and words[0] == "TARGET":
            value = True
        else:
            raise AssertionError(f"guard term {term!r} is not a plain platform or TARGET test: {condition!r}")
        result = result and (value != negate)
    return result


def display_missing_cases(source: str) -> list[str]:
    """Cases that open an X display without skipping when none opens."""
    bad = []
    for match in re.finditer(r"FRAMEWORK_TEST\((\w+)\) \{(.*?)\n\}\n", source, re.S):
        body = match.group(2)
        if "XOpenDisplay" in body and not re.search(
                r"if \(!display\) \{\s*framework_test::skip_case\(", body):
            bad.append(match.group(1))
    return bad


class GpuRuntimeTestsBuildWhereTheTypesAreOneTest(unittest.TestCase):
    """Tests that use a gpu_runtime type need PULP_GPU_RUNTIME, which only macOS has."""

    def test_every_test_naming_a_gpu_runtime_type_is_registered_on_apple_only(self) -> None:
        tests = HERE.parent / "framework-tests"
        text = (tests / "CMakeLists.txt").read_text(encoding="utf-8")
        # wgsl_validate_test.cpp is a build tool that links the device layer itself.
        names = [path.name for path in sorted(tests.glob("*_test.cpp"))
                 if "gpu_runtime::" in path.read_text(encoding="utf-8") and path.name != "wgsl_validate_test.cpp"]
        self.assertGreaterEqual(len(names), 8)
        unguarded = []
        for name in names:
            at = text.index(f"SOURCES {name}")
            guard = text.rindex("\nif(", 0, at)
            open_guard = text[guard:at]
            condition = re.match(r"\nif\((.*)\)\n", open_guard)
            if (not condition or "\nendif()" in open_guard
                    or not evaluate_guard(condition.group(1), "Darwin")
                    or any(evaluate_guard(condition.group(1), system)
                           for system in ("Linux", "Windows", "iOS", "Android"))):
                unguarded.append(name)
        self.assertEqual(unguarded, [])

    def test_the_x11_host_test_skips_when_no_display_opens(self) -> None:
        tests = HERE.parent / "framework-tests"
        source = (tests / "linux_plugin_view_host_x11_test.cpp").read_text(encoding="utf-8")
        self.assertEqual(display_missing_cases(source), [])
        self.assertIn("FRAMEWORK_TEST(x11_stale_resize_echo_is_not_reported)", source)
        # ctest reports exit 77 as a skip only for a test that says so.
        cmake = (tests / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertRegex(cmake, r"ITEMS linux-atspi-tree[\s\S]*?linux-plugin-view-host-x11\)\s*"
                                r"set_tests_properties\(vellum\.framework\.\$\{_linux_host_test\} PROPERTIES\s*"
                                r"SKIP_RETURN_CODE 77")

    def test_the_skip_check_refuses_a_case_that_fails_without_a_display(self) -> None:
        # Control: the form the hold named, CHECK on a null display, is flagged.
        old = ("FRAMEWORK_TEST(a) {\n    Display* display = XOpenDisplay(nullptr);\n"
               "    CHECK(display != nullptr);\n    if (!display) return;\n}\n")
        self.assertEqual(display_missing_cases(old), ["a"])

    def test_the_guard_check_refuses_a_guard_that_also_enables_linux(self) -> None:
        # Control: an OR branch, or a bare APPLE, is not a Darwin-only guard.
        with self.assertRaises(AssertionError):
            evaluate_guard('CMAKE_SYSTEM_NAME STREQUAL "Darwin" OR UNIX', "Linux")
        with self.assertRaises(AssertionError):
            evaluate_guard("APPLE AND TARGET vellum-gpu", "Linux")
        self.assertTrue(evaluate_guard('CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET a', "Darwin"))
        self.assertFalse(evaluate_guard('CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET a', "Linux"))
        self.assertTrue(evaluate_guard('NOT CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET a', "Linux"))
        self.assertFalse(evaluate_guard('NOT CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET a', "Darwin"))

    def test_no_gpu_runtime_guard_names_bare_apple(self) -> None:
        # APPLE is also true on iOS, where the macOS-only device layer is not built.
        text = (HERE.parent / "framework-tests" / "CMakeLists.txt").read_text(encoding="utf-8")
        guards = [line.strip() for line in text.splitlines()
                  if re.match(r"\s*if\(.*(vellum-dawn-headers|MirrorGpu_device_api)", line)]
        guards.append(text[text.rindex("\nif(", 0, text.index("SOURCES gpu_environment_variables_test.cpp")):].splitlines()[1])
        self.assertGreaterEqual(len(guards), 3)
        conditions = [re.match(r"if\((.*)\)$", g).group(1) for g in guards
                      if "Darwin" in g or "TARGET Vellum::MirrorGpu_device_api" in g]
        # The device-layer link is the exact inverse of the Darwin-only tests.
        link = [c for c in conditions if "MirrorGpu_device_api" in c]
        self.assertEqual(len(link), 1)
        for system in ("Darwin", "Linux", "Windows", "iOS"):
            self.assertEqual(evaluate_guard(link[0], system), system != "Darwin", system)
        self.assertEqual([g for g in guards if re.search(r"\bAPPLE\b", g)], [])

    def test_every_framework_test_that_registers_cases_has_a_main(self) -> None:
        missing = [path.name for path in sorted((HERE.parent / "framework-tests").glob("*_test.cpp"))
                   if "FRAMEWORK_TEST(" in path.read_text(encoding="utf-8")
                   and not re.search(r"\bint main\(", path.read_text(encoding="utf-8"))]
        self.assertEqual(missing, [])

    def test_only_the_wgsl_validate_tool_links_the_gpu_runtime_device_layer(self) -> None:
        text = (HERE.parent / "framework-tests" / "CMakeLists.txt").read_text(encoding="utf-8")
        linkers = re.findall(r"target_link_libraries\(([\w-]+)[^)]*VellumGpuRuntime::", text)
        self.assertEqual(sorted(set(linkers)), ["vellum-wgsl-validate"])


if __name__ == "__main__":
    unittest.main()
