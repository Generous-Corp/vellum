"""Exercise the installed CMake package's iOS SDK family guard without a compiler."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import importlib.util
from unittest import mock

spec = importlib.util.spec_from_file_location("ios_consumer", Path(__file__).with_name("ios_installed_consumer.py"))
consumer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(consumer)

ROOT = Path(__file__).resolve().parents[1]


class RuntimeRunnerTests(unittest.TestCase):
    """ios_installed_runtime.py must not take a crash, a hang or a missing test for a pass."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "scripts"))
        import ios_installed_runtime
        cls.runtime = ios_installed_runtime

    def test_only_a_reported_pass_counts(self):
        output = ("Test Case '-[RuntimeTests testA]' passed (1.0 seconds).\n"
                  "Test Case '-[RuntimeTests testB]' failed (1.0 seconds).\n"
                  "Test Case '-[RuntimeTests testC]' started.\n")
        self.assertEqual(self.runtime.unmet(["testA", "testB", "testC", "testD"], output),
                         ["testB", "testC", "testD"])

    def test_the_whole_suite_must_finish(self):
        # As XCTest printed it in a run on an iPhone simulator.
        passed = "Test Case '-[RuntimeTests testA]' passed (1.0 seconds).\r\n"
        end = ("Test Suite 'All tests' passed at 2026-12-24 20:43:39.085.\r\n"
               "\t Executed 1 test, with 0 failures (0 unexpected) in 419.203 (419.222) seconds\r\n")
        self.assertIsNone(self.runtime.unfinished(passed + end, 0))
        self.assertIn("status 1", self.runtime.unfinished(passed + end, 1))
        for output in (passed, passed + end.replace("All tests", "RuntimeTests"),
                       passed + end.replace("passed", "failed").replace("0 failures", "1 failure")):
            with self.subTest(output=output):
                self.assertEqual(self.runtime.unfinished(output, 0), "the test suite did not finish")

    def test_the_broken_app_must_fail_each_test_at_its_point(self):
        # As XCTest printed it in runs on an iPhone simulator.
        end = ("Test Suite 'All tests' failed at 2026-12-28 03:42:56.456.\r\n"
               "\t Executed 3 tests, with 3 failures (0 unexpected) in 46.373 (46.379) seconds\r\n")
        points = {"testWindowDrawsAndAnimates": '((fault) == nil) failed: "corner 0 of 1206x2622 is 0,255,255" - '
                                                "window-portrait: corner 0 of 1206x2622 is 0,255,255",
                  "testWindowReplacesALostGpu": "failed - lost-replaced-1 is 255,255,255",
                  "testEditorReplacesALostGpu": "failed - lost-editor-replaced-1 is 255,255,255"}

        def output(result="failed", **changed):
            return "".join(f"ui_tests.m:115: error: -[RuntimeTests {name}] : {changed.get(name, point)}\r\n"
                           f"Test Case '-[RuntimeTests {name}]' {result} (16.373 seconds).\r\n"
                           for name, point in points.items())
        judge = self.runtime.accepted_broken_app
        self.assertEqual(set(points), set(self.runtime.BROKEN_APP_FAILURES))
        self.assertIsNone(judge(output() + end, 0))
        self.assertIn("status 1", judge(output() + end, 1))
        whole = output()
        for text in ("", output("passed") + end, output("skipped") + end, whole.replace("testWindowDraws", "testOther") + end,
                     whole + "Test Case '-[RuntimeTests testRotation]' passed (1.0 seconds).\r\n" + end,
                     *(whole.replace(f"{name}]' failed", f"{name}]' passed") + end for name in points)):
            with self.subTest(text=text):
                self.assertIn("not one failure each", judge(text, 0))
        for name, point in points.items():
            # A failure of the right kind in another test does not stand in for this one.
            other = points["testWindowReplacesALostGpu" if name != "testWindowReplacesALostGpu" else "testEditorReplacesALostGpu"]
            for changed in (point.replace("255", "128"), point.replace("corner 0", "corner 1").replace("-1 is", "-2 is"),
                            point.replace("replaced-1", "1"), other):
                if changed == point:
                    continue
                with self.subTest(name=name, changed=changed):
                    self.assertIn(f"{name} failed for another reason", judge(output(**{name: changed}) + end, 0))
        # A runner that crashed after the failures were reported.
        for tail in ("", end.replace("All tests", "RuntimeTests"), end.replace("(0 unexpected)", "(1 unexpected)"),
                     end.replace("failed at", "passed at"), end.replace("3 tests", "1 test")):
            with self.subTest(tail=tail):
                self.assertIn("did not finish", judge(whole + tail, 0))

    def test_the_run_with_the_broken_app_holds_the_tests_that_are_judged(self):
        source = (self.runtime.SOURCES / "ui_tests.m").read_text()
        suite = source[source.index("+ (XCTestSuite *)defaultTestSuite"):source.index("- (void)setUp")]
        self.assertEqual(sorted(re.findall(r'@"(test\w+)"', suite)), sorted(self.runtime.BROKEN_APP_FAILURES))

    def test_a_runner_that_never_started_is_not_a_failed_test(self):
        refused = ('Failed to initialize for UI testing: Error Domain=x Code=10300 "Failed to background '
                   'test runner within 30.0s." UserInfo={screenshot-data={length = 1}}\n')
        self.assertEqual(self.runtime.start_failure(refused),
                         'Failed to initialize for UI testing: Error Domain=x Code=10300 "Failed to '
                         'background test runner within 30.0s."')
        self.assertTrue(self.runtime.start_failure(""))
        # Once a test began, a crash is a failure and is never tried again.
        self.assertIsNone(self.runtime.start_failure("Test Case '-[RuntimeTests testA]' started.\n" + refused))
        # XCTest names the suites before it begins a test.
        suites = "Test Suite 'All tests' started at 2026-12-29 17:06:33.766.\nTest Suite 'RuntimeTests' started at x.\n"
        self.assertTrue(self.runtime.start_failure(suites + refused))

    def test_a_log_with_any_trace_of_a_test_is_never_tried_again(self):
        for trace in ("Test Case '-[RuntimeTests testA]' failed (1.0 seconds).\n",
                      "/x/ui_tests.m:118: error: -[RuntimeTests testA] : ((fault) == nil) failed",
                      "/x/ui_tests.m:118: err", "error: -[RuntimeTests tes", "Test Case '-[Runt",
                      "    t =     0.00s Start Test at 2026-12-29 17:06:33.769\n",
                      "Test Suite 'RuntimeTests' failed at 2026-12-29 17:10:48.790.\n",
                      "\t Executed 1 test, with 1 failure (0 unexpected) in 14.188 (14.190) seconds\n"):
            with self.subTest(trace=trace):
                self.assertIsNone(self.runtime.start_failure(trace))

    def test_every_ui_test_is_expected(self):
        source = (self.runtime.SOURCES / "ui_tests.m").read_text()
        names = self.runtime.test_names(source)
        self.assertEqual(len(names), source.count("- (void)test"))
        for name in ("testTouchReachesTheViewUnderTheFinger", "testRotation", "testWrongColourIsRejected",
                     "testHostedEditorVoiceOverQueries", "testGpuEditorGainFrameTracksViewportAndClear"):
            self.assertIn(name, names)

    def test_the_newest_available_ios_runtime_for_the_model_is_used(self):
        def entry(name, version, available=True, models=("iPhone-17", "iPad-A16")):
            return {"identifier": f"com.apple.CoreSimulator.SimRuntime.{name}", "version": version,
                    "isAvailable": available,
                    "supportedDeviceTypes": [{"identifier": self.runtime.DEVICE_TYPE + model} for model in models]}
        listing = json.dumps({"runtimes": [entry("iOS-9-3", "9.3"), entry("iOS-26-5", "26.5"),
                                           entry("iOS-27-0", "27.0", False), entry("watchOS-28-0", "28.0"),
                                           entry("iOS-27-2-iPhone19-4", "27.2", models=("iPhone-17",))]})
        self.assertTrue(self.runtime.newest_ios_runtime(listing, "iPad-A16").endswith("iOS-26-5"))
        self.assertTrue(self.runtime.newest_ios_runtime(listing, "iPhone-17").endswith("iOS-27-2-iPhone19-4"))
        with self.assertRaisesRegex(RuntimeError, "can run iPad-A16"):
            self.runtime.newest_ios_runtime('{"runtimes": []}', "iPad-A16")


class InstalledIOSPackageTests(unittest.TestCase):
    def configure(self, producer_sdk, consumer_sdk, *, system="iOS", arch="arm64"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "prefix/lib/cmake/Vellum"
            package.mkdir(parents=True)
            for name in ("VellumTargets.cmake", "web-compat/VellumWebCompatPackage.cmake",
                         "js-bytecode/VellumJsBytecode.cmake"):
                path = package / name
                path.parent.mkdir(exist_ok=True)
                path.write_text("")
            script = root / "probe.cmake"
            script.write_text(f'''
cmake_minimum_required(VERSION 3.24)
include("{ROOT}/cmake/VellumSkiaDawnPlatform.cmake")
set(CMAKE_SYSTEM_NAME iOS)
set(CMAKE_SYSTEM_PROCESSOR arm64)
set(CMAKE_OSX_ARCHITECTURES arm64)
set(CMAKE_OSX_SYSROOT "{producer_sdk}")
vellum_skia_dawn_ios_key(arm64 VELLUM_PACKAGE_IOS_PLATFORM)
set(VELLUM_PACKAGE_SYSTEM_NAME iOS)
set(VELLUM_PACKAGE_ARCHITECTURES arm64)
include(CMakePackageConfigHelpers)
set(VELLUM_PACKAGE_HAS_MIRROR OFF)
set(VELLUM_PACKAGE_TRACING OFF)
set(CMAKE_INSTALL_DATADIR share)
configure_package_config_file("{ROOT}/cmake/VellumConfig.cmake.in"
    "{package}/VellumConfig.cmake" INSTALL_DESTINATION lib/cmake/Vellum
    PATH_VARS CMAKE_INSTALL_DATADIR)
file(COPY "{ROOT}/cmake/VellumSkiaDawnPlatform.cmake" DESTINATION "{package}")
set(APPLE TRUE)
set(CMAKE_SYSTEM_NAME "{system}")
set(CMAKE_OSX_ARCHITECTURES "{arch}")
set(CMAKE_OSX_SYSROOT "{consumer_sdk}")
find_package(Vellum CONFIG QUIET PATHS "{package}" NO_DEFAULT_PATH)
message(STATUS "FOUND=${{Vellum_FOUND}}")
message(STATUS "REASON=${{Vellum_NOT_FOUND_MESSAGE}}")
''')
            result = subprocess.run(["cmake", "-P", str(script)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout

    def duplicate_policy(self, *options, system="iOS"):
        """(link options of the provider, configure output) for a consumer of the package config."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            text = (ROOT / "cmake/VellumConfig.cmake.in").read_text()
            start = text.index("option(Vellum_ALLOW_DUPLICATE_SYMBOLS")
            end = text.index('include("${CMAKE_CURRENT_LIST_DIR}/web-compat')
            (root / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.24)\nproject(Probe LANGUAGES NONE)\n"
                f"set(CMAKE_SYSTEM_NAME {system})\n"
                "add_library(Vellum::SkiaDawnProvider STATIC IMPORTED)\n" + text[start:end]
                + "get_target_property(options Vellum::SkiaDawnProvider INTERFACE_LINK_OPTIONS)\n"
                + 'message(STATUS "OPTIONS=${options}")\n')
            result = subprocess.run(["cmake", "-S", str(root), "-B", str(root / "build"), *options],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout, " ".join(result.stderr.split())

    def test_a_duplicate_symbol_is_an_error_unless_the_app_opts_out(self):
        accepts = "-DVELLUM_LINKER_REFUSES_DUPLICATES=ON"
        output, warnings = self.duplicate_policy(accepts)
        self.assertIn("OPTIONS=LINKER:-duplicate_symbols,error", output)
        self.assertNotIn("Skia", warnings)
        output, warnings = self.duplicate_policy(accepts, "-DVellum_ALLOW_DUPLICATE_SYMBOLS=ON")
        self.assertNotIn("-duplicate_symbols", output)
        self.assertIn("a second Skia or Dawn in this app will go unnoticed", warnings)
        output, warnings = self.duplicate_policy("-DVELLUM_LINKER_REFUSES_DUPLICATES=OFF")
        self.assertNotIn("-duplicate_symbols", output)
        self.assertIn("this linker cannot refuse duplicate symbols", warnings)
        output, warnings = self.duplicate_policy(accepts, system="Darwin")
        self.assertNotIn("-duplicate_symbols", output)
        self.assertNotIn("Skia", warnings)

    def test_staged_consumer_has_no_library_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory) / "consumer"
            consumer.stage_consumer(staged)
            self.assertEqual({p.name for p in staged.iterdir()}, {
                *consumer.CONSUMER_FILES, *consumer.FRAMEWORK_SOURCES, "run_ios_sim.sh"})
            cmake = (staged / "CMakeLists.txt").read_text()
            self.assertIn("Vellum::IOSAUv3", cmake)
            for forbidden in ("VELLUM_MIRROR_BUILD", "add_subdirectory", str(ROOT),
                              "ios_au_editor_controller.mm"):
                self.assertNotIn(forbidden, cmake)
            self.assertTrue(all(not p.is_symlink() for p in staged.iterdir()))

    def test_controller_survives_sterile_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory) / "consumer"
            consumer.stage_consumer(staged)
            name = "ios_au_editor_controller_test.mm"
            source = (staged / name).read_text()
            self.assertEqual(source, (ROOT / "tools/framework-tests" / name).read_text())
            self.assertNotIn("ios_touch_view.hpp", source)
            self.assertNotIn("framework/core/", source)
            self.assertIn(consumer.MARKER, source)
            self.assertIn("exercise_factory_queue();", source)
            self.assertIn("exercise_plugin_editor_voiceover();", source)

    def test_staged_runner_works_without_the_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prefixes = [root / "simulator", root / "device"]
            for prefix in prefixes:
                package = prefix / "lib/cmake/Vellum/VellumConfig.cmake"
                package.parent.mkdir(parents=True)
                package.write_text("")
            first = root / "first"
            args = ["--prefix", str(prefixes[0]), "--device-prefix", str(prefixes[1]),
                    "--stage-only", "--work-directory"]
            subprocess.run(["python3", "-I", str(ROOT / "scripts/ios_installed_consumer.py"),
                            *args, str(first)], check=True, capture_output=True)
            second = root / "second"
            subprocess.run(["python3", "-I", str(first / "ios_installed_consumer.py"),
                            *args, str(second)], check=True, capture_output=True)
            self.assertEqual((first / "consumer/CMakeLists.txt").read_bytes(),
                             (second / "consumer/CMakeLists.txt").read_bytes())

    def test_only_family_mismatch_is_a_valid_negative_control(self):
        for status, text, expected in (
            (0, "iOS SDK family mismatch", False),
            (1, "compiler unavailable", False),
            (1, "missing Vellum package", False),
            (1, "iOS SDK family mismatch", True),
        ):
            self.assertEqual(consumer.family_refused(
                subprocess.CompletedProcess([], status, "", text)), expected)

    def test_only_a_skia_collision_with_the_provider_is_a_valid_second_skia_control(self):
        header = "duplicate symbol 'SkCanvas::~SkCanvas()' in:\n"
        other = "    /b/Release/libother-skia.a[2](other_skia.o)\n"
        provider = "    /s/lib/libvellum-skia-dawn-provider-ab12.a[3](vellum_skia_dawn_provider.o)\n"
        third, fourth = "    /b/libthird.a[2](x.o)\n", "    /b/libfourth.a[2](y.o)\n"
        collision = header + other + provider
        unrelated = "clang++: error: no such file or directory: 'libgone.a'\n"
        command = "    clang++ -o App /b/Release/libother-skia.a /s/lib/libvellum-skia-dawn-provider-ab12.a\n"
        for status, stdout, stderr, expected in (
            (1, collision, "", True),
            (1, "", collision, True),
            (1, header + provider + other, "", True),
            (1, header + third + other + provider, "", True),
            # As Xcode 27 prints it.
            (1, command + collision * 3 + "ld: 3 duplicate symbols\nApp.xcodeproj: App: clang++: error: linker command "
                "failed with exit code 1 (use -v to see invocation)\n", "", True),
            (0, collision, "", False),
            # Xcode 16.4 and 26.3 link the app and print "ld: warning: ". No other prefix is known.
            (0, "ld: warning: " + collision, "", False),
            *((1, prefix + collision + unrelated, "", False) for prefix in (
                "ld: warning: ", "ld: warning:  ", "ld: warning:\t", "ld:\twarning: ", "warning: ", "ld: note: ", "ld: ",
                "\t", " ", "    ")),
            (1, unrelated, "", False),
            (1, collision.replace("SkCanvas", "deflate"), "", False),
            (1, collision.replace("SkCanvas", "MySkCanvas"), "", False),
            (1, header + third + provider, "", False),
            (1, header + other + third, "", False),
            # Both archives are in the log, but the duplicate belongs to others.
            (1, command + header + third + fourth + command, "", False),
            # Each archive has a duplicate, but not the same one.
            (1, header + third + provider + header + other + third, "", False),
            # Only another symbol is defined by both.
            (1, header + third + fourth + collision.replace("SkCanvas", "deflate"), "", False),
            # A line that names no owner ends the list, indented or not.
            *((1, header + other + line + provider, "", False) for line in (
                "    ld: warning: duplicate symbol '_x' in:\n", "    duplicate symbol '_x' in:\n",
                "ld: warning: duplicate symbol '_x' in:\n", "    \n", "\n", "    clang++ /b/libthird.a\n",
                "    /b/libthird.a[2](x.o): note\n", "    /b/libthird.a[2](x.o) \n", "     /b/libthird.a[2](x.o)\n")),
            (1, header + other + third + "    ld: warning: duplicate symbol '_x' in:\n" + provider + third, "", False),
            # A line that only mentions the provider is not an owner.
            (1, header + other + "    ld: warning: duplicate symbol '_x' in: " + provider.strip() + "\n", "", False),
            (1, header + other + "    /b/libthird.a[2](x.o) and " + provider.strip() + "\n", "", False),
            # Two streams are two reports.
            (1, header + other, provider, False),
            (1, header, other + provider, False),
            (1, "Undefined symbols for architecture arm64: SkCanvas", "", False),
        ):
            with self.subTest(status=status, stdout=stdout, stderr=stderr):
                self.assertEqual(consumer.second_skia_refused(
                    subprocess.CompletedProcess([], status, stdout, stderr)), expected)

    def test_an_accepted_second_skia_shows_what_the_linker_said(self):
        warning = "ld: warning: duplicate symbol 'SkCanvas::~SkCanvas()' in:\n"
        # Everything up to the control succeeds; then the linker accepts the second Skia.
        accepted = subprocess.CompletedProcess([], 0, "first line\n" + "compiling\n" * 60 + warning, "** BUILD SUCCEEDED **\n")
        nm = subprocess.CompletedProcess([], 0, consumer.CONTROLLER_CLASS, "")
        libraries = subprocess.CompletedProcess([], 0, "App:\n\t/usr/lib/libobjc.A.dylib (compatibility version 1.0.0)\n", "")
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(consumer, "run", return_value=libraries), \
                mock.patch.object(consumer.subprocess, "run",
                                  side_effect=lambda command, **_: nm if "nm" in command else accepted):
            with self.assertRaises(RuntimeError) as caught:
                consumer.link_consumers(Path("s"), Path(directory), Path("p"), "iphoneos")
            self.assertIn("first line", (Path(directory) / "second-skia-first.log").read_text())
        message = str(caught.exception)
        self.assertIn("a second Skia (first on the link line) was not refused as a duplicate; the build exited 0:", message)
        self.assertIn(warning, message)
        self.assertNotIn("first line", message)

    def test_a_consumer_may_load_only_ios_libraries(self):
        system = "/b/App:\n\t/usr/lib/libobjc.A.dylib (compatibility version 1.0.0)\n"
        self.assertTrue(consumer.self_contained(system))
        self.assertFalse(consumer.self_contained(system + "\t@rpath/libvellum-gpu.dylib (compatibility version 0)\n"))
        self.assertFalse(consumer.self_contained("/b/App:\n"))

    def test_the_extension_names_its_controller_only_in_its_plist(self):
        directory = ROOT / "tools/mirror/consumer/ios-installed"
        code = [line for line in (directory / "extension_main.mm").read_text().splitlines()
                if not line.startswith("//")]
        self.assertNotIn("VellumAUv3EditorController", "\n".join(code))
        self.assertIn("<string>VellumAUv3EditorController</string>",
                      (directory / "ExtensionInfo.plist.in").read_text())

    def test_consumers_use_the_sdks_minimum_ios(self):
        minimum = f'set(VELLUM_IOS_DEPLOYMENT_TARGET "{consumer.MINIMUM_IOS}")'
        self.assertIn(minimum, (ROOT / "CMakeLists.txt").read_text())
        self.assertIn(f"-DCMAKE_OSX_DEPLOYMENT_TARGET={consumer.MINIMUM_IOS}",
                      consumer.configure_command(Path("s"), Path("b"), Path("p")))

    def test_matching_families_pass(self):
        for sdk in ("iphoneos", "iphonesimulator"):
            with self.subTest(sdk=sdk):
                self.assertIn("FOUND=1", self.configure(sdk, sdk))

    def test_device_archive_is_refused_by_simulator(self):
        output = self.configure("iphoneos", "iphonesimulator")
        self.assertIn("FOUND=0", output)
        self.assertIn("iOS SDK family", output)

    def test_simulator_archive_is_refused_by_device(self):
        self.assertIn("FOUND=0", self.configure("iphonesimulator", "iphoneos"))

    def test_versioned_absolute_sdk_paths_pass(self):
        self.assertIn("FOUND=1", self.configure(
            "/Xcode/SDKs/iPhoneSimulator18.2.sdk", "iphonesimulator"))
        self.assertIn("FOUND=1", self.configure(
            "iphonesimulator", "/Xcode/SDKs/iPhoneSimulator18.2.sdk/"))

    def test_unknown_families_fail_closed(self):
        for sdk in ("", "macosx", "unknown", "fake-iphonesimulator"):
            with self.subTest(sdk=sdk):
                self.assertIn("FOUND=0", self.configure(sdk, "iphonesimulator"))
                self.assertIn("FOUND=0", self.configure("iphonesimulator", sdk))

    def test_existing_system_and_architecture_refusals_remain(self):
        self.assertIn("FOUND=0", self.configure("iphonesimulator", "iphonesimulator", system="Darwin"))
        self.assertIn("FOUND=0", self.configure("iphonesimulator", "iphonesimulator", arch="x86_64"))


if __name__ == "__main__":
    unittest.main()
