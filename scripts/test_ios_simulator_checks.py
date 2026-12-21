"""The command line .github/workflows/ios.yml runs, against fixtures that pass and fail."""
from pathlib import Path
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ios_simulator_checks as checks


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = checks.main([str(a) for a in argv])
    return code, out.getvalue()


def inventory(*devices, runtime="com.apple.CoreSimulator.SimRuntime.iOS-18-0"):
    return json.dumps({"devices": {runtime: [
        {"name": name, "isAvailable": available} for name, available in devices]}})


RAN = "progress: Metal device created\nprogress: document loaded x.rml\n"


def junit(cases, output=RAN):
    body = ""
    for name, outcome in cases.items():
        inner = {"pass": "", "skip": "<skipped/>", "fail": "<failure/>"}[outcome]
        body += f'<testcase name="{name}">{inner}<system-out>{output}</system-out></testcase>'
    return f"<testsuite>{body}</testsuite>"


def ctest_names(output):
    return {match.group(1) for match in re.finditer(r"^\s*Test #[0-9]+: (\S+)$",
                                                     output, re.MULTILINE)}


ALL = {name: "pass" for name in checks.REQUIRED_TESTS}
RUNTIME = "vellum.rmlui.metal-ios-runtime"
CONTROL = "vellum.rmlui.metal-ios-runtime-control"
COMPILE = "vellum.rmlui.metal-ios-compile"


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path


class PreflightTests(Fixture):
    def test_an_available_iphone_passes(self):
        path = self.write("d.json", inventory(("iPhone 16", True)))
        self.assertEqual(run("preflight", "--devices-json", path)[0], 0)

    def test_no_iphone_fails(self):
        for text in (inventory(("iPad Pro", True)), inventory(("iPhone 16", False)), inventory(),
                     inventory(("iPhone 16", True), runtime="com.apple.CoreSimulator.SimRuntime.watchOS-11-0")):
            with self.subTest(text=text):
                path = self.write("d.json", text)
                self.assertEqual(run("preflight", "--devices-json", path)[0], 1)


class PlatformTests(Fixture):
    def otool(self, *platforms):
        members = "Archive : libx.a\n"
        for index, platform in enumerate(platforms):
            members += f"libx.a(member{index}.o):\n"
            if platform is not None:
                members += ("Load command 1\n      cmd LC_BUILD_VERSION\n"
                            f"  cmdsize 24\n platform {platform}\n")
        return members

    def otool_member(self, index, platform, archive="libx.a"):
        text = f"{archive}(member{index}.o):\nLoad command 1\n      cmd LC_BUILD_VERSION\n"
        if platform is not None:
            text += f"  cmdsize 24\n platform {platform}\n"
        return text

    def check_archive(self, *platforms, sdk=None, archs="arm64\n"):
        library = self.write("libx.a", "")
        args = ("--sdk", sdk) if sdk else ()
        members = "\n".join(f"member{index}.o" for index in range(len(platforms)))
        with patch.object(checks, "_run", side_effect=[
            archs, members, *(self.otool_member(index, platform, str(library))
                              for index, platform in enumerate(platforms))
        ]) as tool:
            result = run("platform", library, *args)[0]
            self.assertEqual(tool.call_args_list[0].args[0], ["xcrun", "lipo", "-archs", str(library)])
            if archs.split() == ["arm64"]:
                self.assertEqual(tool.call_args_list[1].args[0], ["xcrun", "ar", "-t", str(library)])
                if platforms:
                    self.assertEqual(tool.call_args_list[2].args[0],
                                     ["xcrun", "otool", "-l", f"{library}(member0.o)"])
            return result

    def test_simulator_only_passes(self):
        self.assertEqual(self.check_archive(7, 7), 0)

    def test_device_only_passes(self):
        self.assertEqual(self.check_archive(2, 2, sdk="iphoneos"), 0)

    def test_wrong_or_missing_platform_fails(self):
        for platforms in ((2,), (1,), (), (7, 2), (7, None)):
            with self.subTest(platforms=platforms):
                self.assertEqual(self.check_archive(*platforms), 1)

    def test_unrecognized_member_header_fails_closed(self):
        for malformed in ("libx.a(member0.o)", "member0.o:", "  member0.o:", "  member0.o"):
            with self.subTest(malformed=malformed):
                output = ("Archive : libx.a\n"
                          f"{malformed}\n"
                          "Load command 1\n      cmd LC_BUILD_VERSION\n"
                          "  cmdsize 24\n platform 7\n"
                          "libx.a(member1.o):\n"
                          "Load command 1\n      cmd LC_BUILD_VERSION\n"
                          "  cmdsize 24\n platform 7\n")
                self.assertFalse(checks.archive_members_match(output, "7", ["member0.o", "member1.o"]))

    def test_realistic_section_records_pass(self):
        output = ("Archive : libx.a\nlibx.a(member0.o):\nLoad command 0\n"
                  "      cmd LC_SEGMENT_64\n  cmdsize 232\nSection\n"
                  "  sectname __text\n     align 2^2 (4)\n"
                  "Load command 1\n      cmd LC_BUILD_VERSION\n"
                  "  cmdsize 24\n platform 7\n")
        self.assertTrue(checks.archive_members_match(output, "7", ["member0.o"]))

    def test_complete_macho_object_dump_records_pass(self):
        output = ("Archive : libx.a\nlibx.a(member0.o):\nLoad command 0\n"
                  "      cmd LC_SEGMENT_64\n  cmdsize 472\n  segname __TEXT\n"
                  "  vmaddr 0x0\n  vmsize 0x1000\n  fileoff 0\n  filesize 4096\n"
                  "  maxprot 7\n  initprot 5\n  nsects 1\n  flags 0\nSection\n"
                  "  sectname __text\n  segname __TEXT\n  addr 0x0\n  size 64\n"
                  "  offset 0\n  align 2^2 (4)\n  reloff 0\n  nreloc 0\n"
                  "  flags 0x80000400\n  reserved1 0\n  reserved2 0\n  reserved3 0\n"
                  "Load command 1\n      cmd LC_SYMTAB\n  cmdsize 24\n  symoff 4096\n"
                  "  nsyms 1\n  stroff 4112\n  strsize 32\nLoad command 2\n"
                  "      cmd LC_DYSYMTAB\n  cmdsize 80\n  ilocalsym 0\n  nlocalsym 1\n"
                  "  iextdefsym 1\n  nextdefsym 0\n  iundefsym 1\n  nundefsym 0\n"
                  "  tocoff 0\n  ntoc 0\n  modtaboff 0\n  nmodtab 0\n"
                  "  extrefsymoff 0\n  nextrefsyms 0\n  indirectsymoff 0\n  nindirectsyms 0\n"
                  "  extreloff 0\n  nextrel 0\n  locreloff 0\n  nlocrel 0\nLoad command 3\n"
                  "      cmd LC_BUILD_VERSION\n  cmdsize 32\n platform 7\n  minos 18.0\n"
                  "  sdk 18.0\n  ntools 1\n  tool 3\n  version 1.0\n"
                  "Load command 4\n      cmd LC_SEGMENT_64\n  cmdsize 152\nSection\n"
                  "  sectname __stubs\n  reserved1 0 (index into indirect symbol table)\n"
                  "  reserved2 12 (size of stubs)\n")
        self.assertTrue(checks.archive_members_match(output, "7", ["member0.o"]))

    def test_unrecognized_member_after_valid_member_fails(self):
        output = ("Archive : libx.a\nlibx.a(member0.o):\nLoad command 0\n"
                  "      cmd LC_BUILD_VERSION\n  cmdsize 24\n platform 7\n"
                  "  member1.o\n")
        self.assertFalse(checks.archive_members_match(output, "7", ["member0.o", "member1.o"]))

    def test_archive_parser_rejects_unrecognized_member_record(self):
        for record in ("member1.o", "member1"):
            with self.subTest(record=record):
                output = ("Archive : libx.a\nlibx.a(member0.o):\nLoad command 1\n"
                          "      cmd LC_BUILD_VERSION\n  cmdsize 24\n platform 7\n"
                          f"{record}\n")
                self.assertFalse(checks.archive_members_match(output, "7", ["member0.o"]))

    def test_selected_member_rejects_later_member_with_spaces_in_archive_path(self):
        archive = "/tmp/archive with spaces/libx.a"
        valid = self.otool_member(0, None, archive)
        later = (f"{archive}(member1.o):\nLoad command 1\n      cmd LC_BUILD_VERSION\n"
                 "  cmdsize 24\n platform 7\n")
        self.assertFalse(checks.archive_member_match(valid + later, "7", archive, "member0.o"))

    def test_selected_member_rejects_indented_spaced_later_member_record(self):
        output = ("libx.a(member0.o):\n  other member.o:\nLoad command 1\n"
                  "      cmd LC_BUILD_VERSION\n  cmdsize 24\n platform 7\n")
        self.assertFalse(checks.archive_member_match(output, "7", "libx.a", "member0.o"))

    def test_selected_member_rejects_wrong_archive(self):
        output = self.otool_member(0, 7).replace("libx.a", "other.a", 1)
        self.assertFalse(checks.archive_member_match(output, "7", "libx.a", "member0.o"))

    def test_selected_member_rejects_same_basename_from_another_directory(self):
        output = self.otool_member(0, 7, "/other/archive/libx.a")
        self.assertFalse(checks.archive_member_match(output, "7", "/requested/libx.a", "member0.o"))

    def test_selected_member_rejects_later_member_records(self):
        valid = self.otool_member(0, 7)
        for later in ("libx.a(member1.o):\n", "libx.a(member1.o)\n", "member1.o:\n", "  member1.o\n"):
            with self.subTest(later=later):
                output = valid + later + "Load command 1\n      cmd LC_BUILD_VERSION\n"
                output += "  cmdsize 24\n platform 7\n"
                self.assertFalse(checks.archive_member_match(output, "7", "libx.a", "member0.o"))

    def test_cli_rejects_unstamped_member_before_later_valid_record(self):
        library = self.write("libx.a", "")
        selected = (f"{library}(member0.o):\nmember1.o\nLoad command 1\n"
                    "      cmd LC_BUILD_VERSION\n  cmdsize 24\n platform 7\n")
        with patch.object(checks, "_run", side_effect=["arm64\n", "member0.o\n", selected]):
            self.assertEqual(run("platform", library)[0], 1)

    def test_device_rejects_simulator_and_missing_platform_members(self):
        for platforms in ((7,), (2, 7), (2, None)):
            with self.subTest(platforms=platforms):
                self.assertEqual(self.check_archive(*platforms, sdk="iphoneos"), 1)

    def test_only_arm64_is_accepted(self):
        for archs in ("x86_64", "arm64 x86_64", ""):
            with self.subTest(archs=archs):
                self.assertEqual(self.check_archive(7, archs=archs), 1)

    def test_a_missing_library_fails(self):
        self.assertEqual(run("platform", self.dir / "absent.a")[0], 1)

    def test_duplicate_archive_member_names_fail_closed(self):
        library = self.write("libx.a", "")
        with patch.object(checks, "_run", side_effect=["arm64\n", "member.o\nmember.o\n"]) as tool:
            self.assertEqual(run("platform", library)[0], 1)
            self.assertEqual(len(tool.call_args_list), 2)


class ResultsTests(Fixture):
    def test_every_test_passing_passes(self):
        self.assertEqual(run("results", self.write("j.xml", junit(ALL)))[0], 0)

    def test_a_skipped_test_fails_even_though_ctest_would_exit_zero(self):
        cases = dict(ALL, **{RUNTIME: "skip"})
        code, out = run("results", self.write("j.xml", junit(cases)))
        self.assertEqual(code, 1)
        self.assertIn("metal-ios-runtime: skipped", out)

    def test_a_missing_test_fails(self):
        cases = {k: v for k, v in ALL.items() if k != CONTROL}
        code, out = run("results", self.write("j.xml", junit(cases)))
        self.assertEqual(code, 1)
        self.assertIn("metal-ios-runtime-control: not run", out)

    def test_a_failed_test_fails(self):
        cases = dict(ALL, **{COMPILE: "fail"})
        self.assertEqual(run("results", self.write("j.xml", junit(cases)))[0], 1)


class RuntimeOutputTests(Fixture):
    def test_output_that_shows_the_runtime_ran_passes(self):
        self.assertEqual(run("results", self.write("j.xml", junit(ALL)))[0], 0)

    def test_a_passing_runtime_test_with_no_output_fails(self):
        # CTest exit 0 and not skipped, yet the harness never reached a Metal device.
        self.assertEqual(run("results", self.write("j.xml", junit(ALL, output="")))[0], 1)

    def test_each_marker_is_required_for_each_runtime_test(self):
        for marker in checks.RUNTIME_MARKERS:
            with self.subTest(marker=marker):
                xml = junit(ALL, output=RAN.replace(marker, "other"))
                self.assertEqual(run("results", self.write("j.xml", xml))[0], 1)


class WorkflowConfigureTest(unittest.TestCase):
    def test_ctest_scan_error_fails_closed(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/ios.yml").read_text()
        self.assertIn("source scripts/ios_ctest_selection.sh", workflow)
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "bin"
            fake_bin.mkdir()
            fake_awk = fake_bin / "awk"
            for status in (1, 2):
                with self.subTest(status=status):
                    fake_awk.write_text(f"#!/bin/sh\nexit {status}\n")
                    fake_awk.chmod(0o755)
                    env = os.environ.copy()
                    env["PATH"] = f"{fake_bin}:{env['PATH']}"
                    result = subprocess.run(
                        ["bash", "-c", (
                            "source \"$1\"; "
                            "assert_ctest_selection absent 'Test #1: fixture' "
                            "vellum.rmlui.metal-ios-runtime"
                        ), "ctest-selection-test", str(root / "scripts/ios_ctest_selection.sh")],
                        env=env, capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("invalid CTest selection", result.stdout)

    def test_ctest_scan_validates_structure_and_allows_valid_empty_selection(self):
        root = Path(__file__).resolve().parents[1]

        def run_selection(expectation, selection):
            return subprocess.run(
                ["bash", "-c", (
                    "source \"$1\"; "
                    "assert_ctest_selection \"$2\" \"$3\" runtime"
                ), "ctest-selection-test", str(root / "scripts/ios_ctest_selection.sh"),
                 expectation, selection],
                capture_output=True, text=True, check=False,
            )

        malformed = run_selection(
            "absent", "Test project /tmp\nmalformed\nTotal Tests: 0",
        )
        self.assertNotEqual(malformed.returncode, 0)
        self.assertIn("invalid CTest selection", malformed.stdout)

        out_of_order = run_selection(
            "absent", "Total Tests: 1\n  Test #1: runtime\nTest project /tmp",
        )
        self.assertNotEqual(out_of_order.returncode, 0)
        self.assertIn("invalid CTest selection", out_of_order.stdout)

        empty = "Test project /tmp\nTotal Tests: 0"
        self.assertEqual(run_selection("absent", empty).returncode, 0)
        present = run_selection("present", empty)
        self.assertNotEqual(present.returncode, 0)
        self.assertIn("absent from the unfiltered", present.stdout)

    def test_ctest_helper_changes_trigger_both_workflow_events(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/ios.yml").read_text()
        self.assertEqual(workflow.count("      - 'scripts/ios_ctest_selection.sh'"), 2)

    def test_gui_labels_exclude_both_runtime_tests_locally(self):
        root = Path(__file__).resolve().parents[1]
        consumer = root / "tools/mirror/consumer/ios-auv3"
        cmake = (consumer / "CMakeLists.txt").read_text()
        workflow = (root / ".github/workflows/ios.yml").read_text()
        simulator_run = workflow.split("- name: Run the simulator tests with none skipped", 1)[1]
        simulator_run = simulator_run.split("- name:", 1)[0]
        self.assertIn("--label-exclude gui", simulator_run)
        self.assertIn("vellum.rmlui.metal-ios-runtime-control", simulator_run)
        self.assertIn("--output-junit", simulator_run)
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture"
            fixture.mkdir()
            fixture_cmake = [
                "cmake_minimum_required(VERSION 3.24)",
                "project(ios-label-selection NONE)",
                "enable_testing()",
            ]
            for name in (RUNTIME, CONTROL):
                self.assertRegex(
                    cmake,
                    rf"set_tests_properties\({re.escape(name)} PROPERTIES\s+LABELS gui\b",
                )
                fixture_cmake.append(f"add_test(NAME {name} COMMAND false)")
                fixture_cmake.append(f"set_tests_properties({name} PROPERTIES LABELS gui)")
            (fixture / "CMakeLists.txt").write_text("\n".join(fixture_cmake) + "\n")
            fixture_build = fixture / "build"
            subprocess.run(["cmake", "-S", str(fixture), "-B", str(fixture_build)],
                           check=True, capture_output=True, text=True, timeout=30)
            excluded = subprocess.run(
                ["ctest", "--test-dir", str(fixture_build), "-N", "--label-exclude", "gui"],
                check=True, capture_output=True, text=True).stdout
            unfiltered = subprocess.run(
                ["ctest", "--test-dir", str(fixture_build), "-N"],
                check=True, capture_output=True, text=True).stdout
            selection_check = subprocess.run(
                ["bash", "-c", (
                    "source \"$1\"; assert_ctest_selection present \"$2\" \"$3\""
                ), "ctest-selection-test", str(root / "scripts/ios_ctest_selection.sh"), unfiltered,
                 RUNTIME],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(selection_check.returncode, 0, selection_check.stdout)
            names = ctest_names(unfiltered)
            for name in (RUNTIME, CONTROL):
                self.assertNotIn(name, ctest_names(excluded))
                self.assertIn(name, names)

            only_control = Path(tmp) / "only-control"
            only_control.mkdir()
            (only_control / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.24)\nproject(only-control NONE)\n"
                "enable_testing()\nadd_test(NAME " + CONTROL + " COMMAND false)\n")
            only_build = only_control / "build"
            subprocess.run(["cmake", "-S", str(only_control), "-B", str(only_build)],
                           check=True, capture_output=True, text=True, timeout=30)
            only_output = subprocess.run(
                ["ctest", "--test-dir", str(only_build), "-N"],
                check=True, capture_output=True, text=True).stdout
            only_names = ctest_names(only_output)
            self.assertNotIn(RUNTIME, only_names)
            self.assertIn(CONTROL, only_names)

            if shutil.which("xcrun") is None or shutil.which("ninja") is None:
                return
            sdk = subprocess.run(
                ["xcrun", "--sdk", "iphonesimulator", "--show-sdk-path"],
                capture_output=True, text=True, check=False, timeout=30)
            if sdk.returncode != 0 or not Path(sdk.stdout.strip()).is_dir():
                return
            build = Path(tmp) / "configured-build"
            subprocess.run([
                "cmake", "-S", str(consumer), "-B", str(build), "-G", "Ninja",
                "-DCMAKE_SYSTEM_NAME=iOS", "-DCMAKE_OSX_SYSROOT=iphonesimulator",
                "-DCMAKE_OSX_ARCHITECTURES=arm64",
                "-DVELLUM_RMLUI_IOS_METAL_RUNTIME_TEST=ON",
                "-DVELLUM_RMLUI_IOS_METAL_NEGATIVE_CONTROL=ON",
            ], check=True, capture_output=True, text=True, timeout=180)
            excluded = subprocess.run(
                ["ctest", "--test-dir", str(build), "-N", "--label-exclude", "gui"],
                check=True, capture_output=True, text=True).stdout
            unfiltered = subprocess.run(
                ["ctest", "--test-dir", str(build), "-N"],
                check=True, capture_output=True, text=True).stdout
            configured_names = ctest_names(unfiltered)
            excluded_names = ctest_names(excluded)
            for name in (RUNTIME, CONTROL):
                self.assertNotIn(name, excluded_names)
                self.assertIn(name, configured_names)

    def test_device_compile_checks_device_archives(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/ios.yml").read_text()
        self.assertIn("-DCMAKE_OSX_SYSROOT=iphoneos", workflow)
        self.assertIn("-DVELLUM_RMLUI_IOS_METAL_RUNTIME_TEST=OFF", workflow)
        self.assertIn("ios_simulator_checks.py platform --sdk iphoneos", workflow)
        self.assertIn(
            "build-ios-device/rmlui/Release-iphoneos/libvellum-rmlui-metal.a",
            workflow,
        )

    def test_the_simulator_build_does_not_sign(self):
        # Xcode otherwise fails CodeSign on the unsigned runtime metallib in the bundle root.
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/ios.yml").read_text()
        self.assertIn("-DCMAKE_XCODE_ATTRIBUTE_CODE_SIGNING_ALLOWED=NO", workflow)

    def test_the_deployment_target_is_below_the_runner_runtimes(self):
        # The SDK's own version as a minimum OS can exceed the simulator runtime on the image.
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/ios.yml").read_text()
        self.assertIn("-DCMAKE_OSX_DEPLOYMENT_TARGET=16.0", workflow)


if __name__ == "__main__":
    unittest.main()
