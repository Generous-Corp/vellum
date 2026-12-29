"""Exercise the installed CMake package's iOS SDK family guard without a compiler."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import importlib.util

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

    def test_the_broken_app_must_fail_at_its_wrong_corner(self):
        # As XCTest printed it in a run on an iPhone simulator.
        end = ("Test Suite 'All tests' failed at 2026-12-28 03:42:56.456.\r\n"
               "\t Executed 1 test, with 1 failure (0 unexpected) in 16.373 (16.379) seconds\r\n")

        def output(result, corner="0,255,255", name="testWindowDrawsAndAnimates"):
            return (f"ui_tests.m:115: error: -[RuntimeTests {name}] : ((fault) == nil) failed: "
                    f"\"corner 0 of 1206x2622 is {corner}\" - window-portrait: corner 0 of 1206x2622 is {corner}\r\n"
                    f"Test Case '-[RuntimeTests {name}]' {result} (16.373 seconds).\r\n")
        judge = self.runtime.accepted_broken_app
        self.assertIsNone(judge(output("failed") + end, 0))
        self.assertIn("status 1", judge(output("failed") + end, 1))
        for text in ("", output("passed") + end, output("skipped") + end, output("failed", name="testRotation") + end,
                     output("failed") + output("passed", name="testRotation") + end):
            with self.subTest(text=text):
                self.assertIn("not one failure", judge(text, 0))
        for text in (output("failed", "0,0,0"), output("failed", "255,0,0"),
                     output("failed").replace("corner 0", "corner 1")):
            with self.subTest(text=text):
                self.assertIn("another reason", judge(text + end, 0))
        # A runner that crashed after the failure was reported.
        for tail in ("", end.replace("All tests", "RuntimeTests"), end.replace("(0 unexpected)", "(1 unexpected)"),
                     end.replace("failed at", "passed at")):
            with self.subTest(tail=tail):
                self.assertIn("did not finish", judge(output("failed") + tail, 0))

    def test_a_runner_that_never_started_is_not_a_failed_test(self):
        refused = ('Failed to initialize for UI testing: Error Domain=x Code=10300 "Failed to background '
                   'test runner within 30.0s." UserInfo={screenshot-data={length = 1}}\n')
        self.assertEqual(self.runtime.start_failure(refused),
                         'Failed to initialize for UI testing: Error Domain=x Code=10300 "Failed to '
                         'background test runner within 30.0s."')
        self.assertTrue(self.runtime.start_failure(""))
        # Once a test began, a crash is a failure and is never tried again.
        self.assertIsNone(self.runtime.start_failure("Test Case '-[RuntimeTests testA]' started.\n" + refused))

    def test_every_ui_test_is_expected(self):
        source = (self.runtime.SOURCES / "ui_tests.m").read_text()
        names = self.runtime.test_names(source)
        self.assertEqual(len(names), source.count("- (void)test"))
        for name in ("testTouchReachesTheViewUnderTheFinger", "testRotation", "testWrongColourIsRejected"):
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
        collision = ("duplicate symbol 'SkCanvas::~SkCanvas()' in:\n  a/libother-skia.a[2](other_skia.o)\n"
                     "  sdk/lib/libvellum-skia-dawn-provider-ab12.a[2](vellum_skia_dawn_provider.o)\n")
        for status, text, expected in (
            (1, collision, True),
            (0, collision, False),
            (1, collision.replace("SkCanvas", "deflate"), False),
            (1, collision.replace("libother-skia.a", "libthird.a"), False),
            (1, "Undefined symbols for architecture arm64: SkCanvas", False),
        ):
            with self.subTest(status=status, text=text):
                self.assertEqual(consumer.second_skia_refused(
                    subprocess.CompletedProcess([], status, "", text)), expected)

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
