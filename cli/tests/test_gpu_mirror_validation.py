"""A GPU + mirror SDK is validated by its CMake consumer, without the macOS application journey."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
VALIDATOR = REPO / "scripts/validate_installed_sdk.py"
CONSUMER = REPO / "scripts/sdk_installed_consumer.py"
MATRIX = REPO / "scripts/sdk_release_matrix.py"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_install_core_archive_rules import LAYOUTS, gpu_archive, sums  # noqa: E402
sys.path.pop(0)

ORIGIN = "b" * 40
RECEIPT = json.dumps({"pulp_sha": ORIGIN, "export_id": "fixture", "mirror_sha": "c" * 40}).encode()
MIRROR_FILES = {
    "sdk/mirror/share/provenance/export.json": RECEIPT,
    "sdk/mirror/lib/cmake/VellumMirror/VellumMirrorTargets.cmake": b"# Vellum::MirrorView_core\n",
}
PROBE_FILE = {"sdk/bin/vellum-gpu-adapter-probe": b"probe\n"}
DESIGN_FILES = {f"sdk/bin/{name}": b"program\n"
                for name in ("vellum-design-tool", "vellum-source-adapter", "vellum-design-emit")}
DESIGN_FILES["sdk/share/vellum/source-detection.json"] = b"{}\n"
MIRROR_FILES |= PROBE_FILE | DESIGN_FILES


class FakeToolchain:
    """Stands in for CMake, the consumer and the inertness tool, and records every command."""

    # CMake's refusal of the provider-conflict consumer, wrapped as CMake prints it.
    CONFLICT = ('CMake Error: The INTERFACE_VELLUM_SKIA_DAWN_PROVIDER property of "alternate-provider" does\n'
                'not agree with the value of VELLUM_SKIA_DAWN_PROVIDER already determined\n'
                'for "provider-conflict".\n')

    # What the design programs answer: the detected source, the emitted file,
    # and an argument of the one command that fails.
    detected, emitted, failing = "claude", "// view\n", None

    def __init__(self, package_dir: str | None = None, conflict: str = CONFLICT) -> None:
        self.conflict = conflict
        self.commands: list[list[str]] = []
        self.environments: dict[str, dict[str, str] | None] = {}
        # Where configure "resolves" Vellum: the SDK on the prefix path unless named.
        self.package_dir = package_dir

    def run(self, arguments, *, cwd=None, env=None):
        arguments = [str(item) for item in arguments]
        self.commands.append(arguments)
        if "--write-debt-probe" in arguments:
            return SimpleNamespace(stdout='{"includes": []}')
        if arguments[:2] == ["cmake", "-S"]:
            build = Path(arguments[arguments.index("-B") + 1])
            build.mkdir(parents=True, exist_ok=True)
            prefix = next(item.partition("=")[2] for item in arguments if item.startswith("-DCMAKE_PREFIX_PATH="))
            (build / "CMakeCache.txt").write_text(
                f"Vellum_DIR:PATH={self.package_dir or prefix + '/lib/cmake/Vellum'}\n"
                # A project's own directories are not packages it resolved.
                "VellumMinimalScene_BINARY_DIR:STATIC=/elsewhere/build\n", encoding="utf-8")
            (build / "vellum-mirror-consumer.exe").write_bytes(b"")
            return SimpleNamespace(stdout="")
        if Path(arguments[0]).name.startswith("vellum-mirror-consumer"):
            self.environments["consumer"] = env
            return SimpleNamespace(stdout="mirror consumer: ok\n")
        return SimpleNamespace(stdout="")

    def subprocess_run(self, arguments, *, env=None, cwd=None, **_):
        arguments = [str(item) for item in arguments]
        self.commands.append(arguments)
        if "design" in arguments or "import" in arguments:
            status, data = "ok", {}
            if "--detect-only" in arguments:
                status, data = "detected", {"source": self.detected}
            elif "--emit" in arguments:
                status = "emitted"
                (Path(cwd) / "ui.cpp").write_text(self.emitted, encoding="utf-8")
            if self.failing in arguments:
                status = "capability_unavailable"
            return subprocess.CompletedProcess(arguments, 4 if self.failing in arguments else 0,
                                               json.dumps({"ok": True, "status": status, "data": data}), "")
        if "diagnose-gpu" in arguments:
            control = "--simulate-empty-adapter" in arguments
            return subprocess.CompletedProcess(arguments, 5 if control else 0, json.dumps({
                "ok": not control, "status": "gpu_probe_failed" if control else "ok",
                "data": {"probe": env["VELLUM_SDK_ROOT"] + "/sdk/bin/vellum-gpu-adapter-probe",
                         "reason": "empty-adapter" if control else "ok"}}), "")
        if "--output" in arguments:
            Path(arguments[arguments.index("--output") + 1]).write_text('{"inert": true}', encoding="utf-8")
            return subprocess.CompletedProcess(arguments, 0, "", "")
        self.run(arguments)  # configure writes the cache, then generation refuses
        return subprocess.CompletedProcess(arguments, 1, "", self.conflict)

    def install(self, namespace: dict) -> None:
        namespace["run"] = self.run
        namespace["subprocess"] = SimpleNamespace(run=self.subprocess_run, CompletedProcess=subprocess.CompletedProcess)
        # The iOS app and extension need Xcode; test_ios_installed_package.py covers their runner.
        namespace["validate_ios_consumers"] = lambda *arguments: self.commands.append(["ios-consumers", arguments[-1]])
        namespace["shutil"] = SimpleNamespace(which=lambda name: name if name == "ninja" else None, copytree=lambda source, destination: None)

    def mentions(self, text: str) -> bool:
        return any(text in argument for command in self.commands for argument in command)


def verification_of(archive: Path) -> dict:
    install_core = runpy.run_path(str(REPO / "scripts/install_core.py"))
    return install_core["verify_archive_contract"](archive, sums(archive))


class GpuMirrorValidation(unittest.TestCase):
    def test_a_gpu_mirror_sdk_is_judged_by_its_runtime_layout_alone(self):
        for target in LAYOUTS:
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "archive").mkdir()
                archive = gpu_archive(root / "archive", target, files=MIRROR_FILES)
                consumer = runpy.run_path(str(CONSUMER))
                toolchain = FakeToolchain()
                toolchain.install(consumer["validate_installed_mirror"].__globals__)
                (root / "work").mkdir()
                if target.startswith("android-"):
                    # It has no installed consumer yet, so nothing may vouch for it.
                    with self.assertRaisesRegex(consumer["ValidationError"], "no installed-consumer toolchain"):
                        consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")
                    self.assertFalse(toolchain.mentions("--consumer-build"))
                    continue
                evidence = consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")
                self.assertTrue(all(evidence["checks"].values()), evidence["checks"])
                self.assertEqual((evidence["target"], evidence["mirror"]["origin_commit"]), (target, ORIGIN))
                # The Linux SDK carries the GPU adapter probe and the design programs;
                # Windows has none yet. Each design program ran one command.
                linux = target.startswith("linux-")
                for argument in ("diagnose-gpu", "md-lint", "--detect-only", "--emit"):
                    self.assertEqual(toolchain.mentions(argument), linux, argument)
                for check in ("installed_diagnose_gpu", "installed_design_programs"):
                    self.assertEqual(check in evidence["checks"], linux, check)
                # No shell installer, no activation, no macOS image or probe.
                self.assertFalse(toolchain.mentions("install.sh"))
                self.assertFalse(toolchain.mentions(".dylib"))
                self.assertFalse(toolchain.mentions("test_dawn_provider_topology.py"))
                proof = next(command for command in toolchain.commands if "--consumer-build" in command)
                self.assertEqual(proof[proof.index("--target") + 1], target)
                if target == "ios-device-arm64":
                    self.assert_linked_only(evidence, toolchain, target)
                    continue
                self.assertIs(evidence["mirror"]["consumer_ran"], True)
                self.assertFalse(toolchain.mentions("CMAKE_SYSTEM_NAME"))
                # The consumer finds the runtime images where the manifest puts them.
                provider_dir = str(root / "work/extracted/sdk" / Path(LAYOUTS[target][0]).parent)
                self.assertIn(provider_dir, toolchain.environments["consumer"]["PATH"].split(os.pathsep))

    def assert_linked_only(self, evidence: dict, toolchain: FakeToolchain, target: str) -> None:
        """An iOS SDK's consumers are cross-built, never run, and never reported as run."""
        self.assertNotIn("consumer", toolchain.environments)
        self.assertFalse(any(command[0] == "ctest" for command in toolchain.commands))
        self.assertEqual((evidence["mirror"]["consumer_ran"], evidence["mirror"]["consumer_output"]),
                         (False, f"linked for {target}, not run"))
        self.assertFalse({"sterile_consumer_test", "installed_mirror_consumer"} & set(evidence["checks"]))
        configured = [command for command in toolchain.commands if command[:2] == ["cmake", "-S"]]
        self.assertEqual({Path(command[2]).name for command in configured},
                         {"consumer-source", "mirror-consumer-source", "mirror-provider-conflict"})
        for command in configured:
            self.assertIn("-DCMAKE_OSX_SYSROOT=iphoneos", command)
        # The origin a run would report is checked while compiling instead.
        self.assertTrue(toolchain.mentions(f"-DVELLUM_EXPECTED_ORIGIN={ORIGIN}"))
        self.assertIn(["ios-consumers", target], toolchain.commands)

    def test_an_android_sdk_has_no_consumer_toolchain_yet(self):
        consumer = runpy.run_path(str(CONSUMER))
        with self.assertRaisesRegex(consumer["ValidationError"], "no installed-consumer toolchain for android-x86_64"):
            consumer["cross_arguments"]("android-x86_64")

    def test_a_failed_ios_consumer_is_a_validation_failure_that_prints_nothing(self):
        consumer = runpy.run_path(str(CONSUMER))
        runner = consumer["ios_installed_consumer"]
        failed = subprocess.CalledProcessError(65, ["cmake", "--build"], output="ld: failed", stderr="")
        for error, message in ((failed, "ld: failed"), (RuntimeError("a second Skia was not refused"), "second Skia")):
            def validate(*_):
                print("build output")
                raise error
            output = io.StringIO()
            with self.subTest(message=message), mock.patch.object(runner, "stage_consumer"), \
                    mock.patch.object(runner, "validate_sdk", validate), contextlib.redirect_stdout(output), \
                    self.assertRaisesRegex(consumer["ValidationError"], message):
                consumer["validate_ios_consumers"](Path("sdk"), Path("work"), "ios-simulator-arm64")
            self.assertEqual(output.getvalue(), "")

    def test_a_linux_sdk_without_the_gpu_adapter_probe_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "archive").mkdir()
            archive = gpu_archive(root / "archive", "linux-x64",
                                  files={name: data for name, data in MIRROR_FILES.items() if name not in PROBE_FILE})
            consumer = runpy.run_path(str(CONSUMER))
            FakeToolchain().install(consumer["validate_installed_mirror"].__globals__)
            (root / "work").mkdir()
            with self.assertRaisesRegex(consumer["ValidationError"], "no sdk/bin/vellum-gpu-adapter-probe"):
                consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")

    def test_an_sdk_without_a_design_program_is_refused(self):
        for target in (name for name in LAYOUTS if name.startswith("linux-")):
            for missing in ("sdk/bin/vellum-design-tool", "sdk/bin/vellum-source-adapter",
                            "sdk/bin/vellum-design-emit", "sdk/share/vellum/source-detection.json"):
                with self.subTest(target=target, missing=missing), \
                        self.assertRaisesRegex(Exception, f"no {missing}$"):
                    self.validate_with(FakeToolchain(), target, without=missing)

    def test_every_design_program_must_answer(self):
        changes = (({"failing": "md-lint"}, "md-lint DESIGN.md expected ok"),
                   ({"failing": "--detect-only"}, "expected detected"),
                   ({"failing": "--emit"}, "expected emitted"),
                   ({"detected": "stitch"}, "named the wrong source"),
                   ({"emitted": ""}, "wrote no ui.cpp"))
        for change, refusal in changes:
            with self.subTest(change=change), self.assertRaisesRegex(Exception, refusal):
                toolchain = FakeToolchain()
                vars(toolchain).update(change)
                self.validate_with(toolchain, "linux-x64")

    def validate_with(self, toolchain: FakeToolchain, target: str, without: str | None = None) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "archive").mkdir()
            archive = gpu_archive(root / "archive", target, files={
                name: data for name, data in MIRROR_FILES.items() if name != without})
            consumer = runpy.run_path(str(CONSUMER))
            toolchain.install(consumer["validate_installed_mirror"].__globals__)
            (root / "work").mkdir()
            consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")

    @unittest.skipUnless(os.name == "posix", "runs the shell launcher")
    def test_the_installed_probe_must_run_and_answer(self):
        evidence = dict(available=True, native_surface=False, fallback=False, renderer="Skia Graphite",
                        backend="Vulkan", adapter="llvmpipe", texture_format="bgra8unorm")

        def report(verdict: str, reason: str, **changes) -> str:
            return "echo '" + json.dumps({
                "schema": "pulp.gpu-adapter-probe.v1", "verdict": verdict, "reason": reason,
                "evidence": {**evidence, **changes}, "swatches_checked": 3, "swatches_mismatched": 0}) + "'\n"

        control = '[ $# -eq 0 ] || { ' + report("fail", "empty-adapter", adapter="") + "exit 1; }\n"
        cases = {
            "pass": (control + report("pass", "ok"), None),
            "no adapter": (report("unavailable", "gpu-unavailable", available=False) + "exit 2\n", None),
            "cannot load": ("echo 'error while loading shared libraries' >&2\nexit 127\n", "failed on the installed probe"),
            "wrong picture": (report("fail", "oracle-mismatch") + "exit 1\n", "failed on the installed probe"),
            "control passes": (report("pass", "ok"), "negative control did not fail"),
        }
        validate = runpy.run_path(str(CONSUMER))["validate_diagnose_gpu"]
        for name, (body, refusal) in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temporary:
                probe = Path(temporary) / "sdk/bin/vellum-gpu-adapter-probe"
                probe.parent.mkdir(parents=True)
                probe.write_text("#!/bin/sh\n" + body, encoding="utf-8")
                probe.chmod(0o755)
                arguments = (REPO / "cli/vellum", probe, {"PATH": os.environ["PATH"], "VELLUM_SDK_ROOT": temporary})
                if refusal is None:
                    self.assertTrue(validate(*arguments))
                    if name == "no adapter":
                        with self.assertRaisesRegex(RuntimeError, "found no GPU adapter"):
                            validate(*arguments, require_adapter=True)
                    continue
                with self.assertRaisesRegex(RuntimeError, refusal):
                    validate(*arguments)

    def test_a_gpu_mirror_sdk_needs_no_app_host_authoring_ui_or_rmlui(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "archive").mkdir()
            archive = gpu_archive(root / "archive", "linux-x64", files=MIRROR_FILES)
            verification = verification_of(archive)
            consumer = runpy.run_path(str(CONSUMER))
            FakeToolchain().install(consumer["validate_installed_mirror"].__globals__)
            (root / "work").mkdir()
            consumer["validate_gpu_mirror_sdk"](verification, archive, root / "work")
            sdk = root / "work/extracted/sdk"
            for absent in ("bin/vellum-app-host", "lib/libvellum-authoring.dylib", "lib/cmake/VellumRmlUi"):
                self.assertFalse((sdk / absent).exists(), absent)
            self.assertFalse((root / "work/extracted/ui").exists())

    def test_the_minimal_scene_consumer_builds_and_runs_against_the_package(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "archive").mkdir()
            archive = gpu_archive(root / "archive", "windows-x64", files=MIRROR_FILES)
            consumer = runpy.run_path(str(CONSUMER))
            toolchain = FakeToolchain()
            toolchain.install(consumer["validate_installed_mirror"].__globals__)
            (root / "work").mkdir()
            consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")
            self.assertIn(["cmake", "--build", str(root / "work/consumer-build"), "--config", "Release",
                           "--parallel"], toolchain.commands)
            # A run that finds no test fails rather than passing.
            self.assertIn(["ctest", "--no-tests=error", "--output-on-failure", "--test-dir",
                           str(root / "work/consumer-build"), "-C", "Release"], toolchain.commands)

    def test_the_provider_conflict_proof_needs_the_extracted_package_and_its_refusal(self):
        for name, toolchain, message in (
                ("another failure naming the property", FakeToolchain(
                    conflict="CMake Error: VELLUM_SKIA_DAWN_PROVIDER: unknown generator\n"),
                 "installed_mirror_single_skia_provider"),
                ("an ambient package", FakeToolchain(package_dir="/opt/ambient/lib/cmake/Vellum"),
                 "did not resolve its Vellum packages")):
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "archive").mkdir()
                (root / "work").mkdir()
                archive = gpu_archive(root / "archive", "linux-x64", files=MIRROR_FILES)
                consumer = runpy.run_path(str(CONSUMER))
                namespace = consumer["validate_installed_mirror"].__globals__
                toolchain.install(namespace)
                if toolchain.package_dir is not None:
                    # Only the conflict configure resolves the ambient package.
                    namespace["check_resolved_from"] = lambda build, prefix: (
                        consumer["check_resolved_from"](build, prefix)
                        if build.name == "mirror-provider-conflict-build" else None)
                with self.assertRaisesRegex(consumer["ValidationError"], message):
                    consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")

    def test_a_consumer_that_resolves_an_ambient_vellum_package_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "archive").mkdir()
            archive = gpu_archive(root / "archive", "linux-x64", files=MIRROR_FILES)
            consumer = runpy.run_path(str(CONSUMER))
            FakeToolchain(package_dir="/opt/ambient/lib/cmake/Vellum").install(
                consumer["validate_installed_mirror"].__globals__)
            (root / "work").mkdir()
            with self.assertRaisesRegex(consumer["ValidationError"], "did not resolve its Vellum packages"):
                consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")

    def test_a_package_that_names_the_source_checkout_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "archive").mkdir()
            checkout = root / "checkout"
            checkout.mkdir()
            leak = f"# Vellum::Gpu from {checkout.resolve()}/build\n".encode()
            archive = gpu_archive(root / "archive", "linux-x64",
                                  files={**MIRROR_FILES, "sdk/lib/cmake/Vellum/VellumTargets.cmake": leak})
            consumer = runpy.run_path(str(CONSUMER))
            FakeToolchain().install(consumer["validate_installed_mirror"].__globals__)
            (root / "work").mkdir()
            with self.assertRaisesRegex(consumer["ValidationError"], "forbidden source checkout"):
                consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work",
                                                    None, checkout)

    def test_a_gpu_mirror_sdk_claiming_application_commands_is_refused(self):
        consumer = runpy.run_path(str(CONSUMER))
        commands = dict.fromkeys(("build", "run", "test", "capture", "package"), False)
        claims = {"gpu_renderer": True, "targets": {
            "macos": {"commands": {**commands, "build": True}}, "web": {"commands": commands}}}
        with self.assertRaisesRegex(consumer["ValidationError"], "targets.macos.commands.build"):
            consumer["validate_gpu_mirror_sdk"]({"claims": claims}, Path("unused"), Path("unused"))

    def test_the_darwin_topology_probe_keeps_its_gpu_dylib(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdk = root / "sdk"
            for relative, data in MIRROR_FILES.items():
                path = sdk / relative.removeprefix("sdk/")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            consumer = runpy.run_path(str(CONSUMER))
            toolchain = FakeToolchain()
            toolchain.install(consumer["validate_installed_mirror"].__globals__)
            consumer["validate_installed_mirror"](sdk, root, "darwin-arm64")
            probe = next(command for command in toolchain.commands
                         if any(item.endswith("test_dawn_provider_topology.py") for item in command))
            self.assertEqual(probe[3:], [str(sdk / "lib/libvellum-gpu.dylib"),
                                         str(sdk / "lib/libvellum-skia-dawn-provider.dylib"),
                                         str(sdk / "mirror/lib/libvellum-mirror-canvas.dylib")])


@unittest.skipUnless(sys.platform == "darwin" and all(shutil.which(tool) for tool in ("clang", "lipo", "dyld_info")),
                     "requires Apple object tools")
class DarwinTopologyProbe(unittest.TestCase):
    """The probe judges every slice of a universal image, each alone."""

    def image(self, root: Path, name: str, sources: dict[str, str]) -> Path:
        slices = []
        for arch, text in sources.items():
            source = root / f"{name}-{arch}.c"
            source.write_text(text, encoding="utf-8")
            slices.append(root / f"{name}-{arch}.dylib")
            subprocess.run(["clang", "-arch", arch, "-dynamiclib", "-o", str(slices[-1]), str(source)], check=True)
        output = root / f"{name}.dylib"
        subprocess.run(["lipo", "-create", *map(str, slices), "-output", str(output)], check=True)
        return output

    def probe(self, planted: str | None) -> subprocess.CompletedProcess[str]:
        plain = "int plain(void) { return 1; }\n"
        # Binding one import in both slices is not a duplicate within either.
        provider = "int puts(const char*);\nint draw(void) { return puts(\"draw\"); }\n"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            clean = self.image(root, "clean", dict.fromkeys(("arm64", "x86_64"), plain))
            gpu = self.image(root, "gpu", {
                arch: plain + ("int GetProcs(void) { return 2; }\n" if arch == planted else "")
                for arch in ("arm64", "x86_64")})
            owner = self.image(root, "provider", dict.fromkeys(("arm64", "x86_64"), provider))
            return subprocess.run([sys.executable, str(REPO / "graphics/tests/test_dawn_provider_topology.py"),
                                   str(clean), str(gpu), str(owner)], text=True, capture_output=True, check=False)

    def test_a_clean_universal_provider_passes(self):
        result = self.probe(None)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_second_proc_table_in_either_slice_is_refused(self):
        for arch in ("arm64", "x86_64"):
            with self.subTest(arch=arch):
                result = self.probe(arch)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"gpu.dylib ({arch}) has incorrect dawn::native::GetProcs ownership", result.stderr)


class GpuMirrorReleaseReceipt(unittest.TestCase):
    """The receipt a GPU + mirror SDK's release validation writes is the one the release verifier accepts."""

    def produce(self, root: Path, target: str):
        (root / "archive").mkdir()
        archive = gpu_archive(root / "archive", target, files=MIRROR_FILES)
        verification = verification_of(archive)
        consumer = runpy.run_path(str(CONSUMER))
        FakeToolchain().install(consumer["validate_installed_mirror"].__globals__)
        matrix = consumer["assess_sdk"].__globals__
        mirrors = []
        # The fixture archive keeps its own name and the fake toolchain proves no
        # inertness; the darwin release tests cover both. The schema, fields,
        # check set and profile claims here are the producer's and verifier's own.
        with mock.patch.dict(matrix, archives=lambda version, platform: (verification["artifact"],),
                             check_mirror=lambda mirror, _: mirrors.append(mirror)):
            (root / "work").mkdir()
            receipt = consumer["validate_gpu_mirror_sdk"](verification, archive, root / "work",
                                                          require_release_claims=True)
            mirrors.clear()

            def verify(record: dict, platform: str = target, artifact: bool = True,
                       claims: dict | None = None) -> None:
                # As verify_sdk_receipts does: the schema comes from the platform's profile.
                verified = verification if claims is None else {**verification, "claims": claims}
                if artifact:
                    matrix["assess_sdk"](verified, matrix["RECEIPTS"][0][1], verification["sha256"],
                                         verification["framework_version"], platform,
                                         verification["source_commit"])
                matrix["assess_sdk"](record, matrix["installed_receipt_schema"](platform), verification["sha256"],
                                     verification["framework_version"], platform, verification["source_commit"],
                                     verified)
            yield receipt, verify, mirrors

    def test_the_release_verifier_accepts_the_gpu_mirror_receipt(self):
        for target in ("linux-x64", "windows-x64", "windows-arm64", "ios-device-arm64"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                for receipt, verify, mirrors in self.produce(Path(temporary), target):
                    verify(receipt)
                    self.assertEqual(mirrors, [receipt["mirror"]])
                    # The real mirror check passes the receipt's consumer evidence and
                    # stops only at the inertness proof the fake toolchain cannot make.
                    check_mirror = runpy.run_path(str(MATRIX))["check_mirror"]
                    with self.assertRaisesRegex(ValueError, "SDK mirror inertness proof fields differ"):
                        check_mirror(receipt["mirror"], target)

    def test_a_linked_receipt_and_a_run_receipt_are_never_interchangeable(self):
        matrix = runpy.run_path(str(MATRIX))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for target, other in (("ios-device-arm64", "linux-x64"), ("linux-x64", "ios-device-arm64")):
                (root / target).mkdir()
                for receipt, verify, _ in self.produce(root / target, target):
                    with self.subTest(target=target):
                        checks = dict.fromkeys(matrix["gpu_mirror_checks"](other), True)
                        with self.assertRaisesRegex(ValueError, "incomplete installed checks"):
                            verify({**receipt, "checks": checks})
                        with self.assertRaisesRegex(ValueError, "incomplete consumer evidence"):
                            matrix["check_mirror"](receipt["mirror"], other)
        for platform in matrix["ANDROID_PLATFORMS"]:
            self.assertNotIn("installed_mirror_consumer", matrix["gpu_mirror_checks"](platform))
            self.assertIn("installed_mirror_consumer_linked", matrix["gpu_mirror_checks"](platform))

    def test_an_ios_receipt_covers_every_archive_a_consumer_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            export = root / "export.json"
            export.write_text(json.dumps({**json.loads(RECEIPT), "units": [{"name": "view-core"}]}))
            beside = "sdk/lib/libvellum-ios-auv3.a"
            files = {**MIRROR_FILES, beside: b"!<arch>\n",
                     "sdk/mirror/share/provenance/export.json": export.read_bytes()}
            archive = gpu_archive(root, "ios-device-arm64", files=files)
            with tarfile.open(archive) as handle:
                names = {Path(name).name: 1 for name in handle.getnames() if name.endswith(".a")}
                images = {**names, "vellum-mirror-consumer": 1}
                receipt = {"debt_probe_includes": [], "inertness": {
                    **json.loads(RECEIPT), "packaged_units": ["view-core"], "evidence": {"images": images}}}
                check = runpy.run_path(str(MATRIX))["check_mirror_install"]
                check(receipt, handle, export, "ios-device-arm64")
                images.pop(Path(beside).name)
                with self.assertRaisesRegex(ValueError, "inspection images differ"):
                    check(receipt, handle, export, "ios-device-arm64")

    def test_windows_release_receipt_covers_extra_mirror_dlls_and_exe(self):
        for target in ("windows-x64", "windows-arm64"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                self.check_windows_receipt_images(target, Path(temporary))

    def check_windows_receipt_images(self, target, root):
        extra = "sdk/mirror/bin/vellum-mirror-view-core.dll"
        export = root / "export.json"
        export.write_text(json.dumps({**json.loads(RECEIPT), "units": [{"name": "view-core"}]}))
        files = {**MIRROR_FILES, extra: b"fixture",
                 "sdk/mirror/share/provenance/export.json": export.read_bytes()}
        archive = gpu_archive(root, target, files=files)
        provider, unit = LAYOUTS[target]
        runtime = [provider, *(unit.format(name) for name in ("canvas", "foundation", "state-core"))]
        receipt = {"debt_probe_includes": [], "inertness": {
            **json.loads(RECEIPT), "packaged_units": ["view-core"],
            "evidence": {"images": {"vellum-mirror-consumer.exe": 1, Path(extra).name: 1,
                                    **{Path(path).name: 1 for path in runtime}}},
        }}
        check = runpy.run_path(str(MATRIX))["check_mirror_install"]
        with tarfile.open(archive) as handle:
            check(receipt, handle, export, target)
            for missing in (Path(extra).name, "vellum-mirror-consumer.exe"):
                with self.subTest(missing=missing):
                    images = receipt["inertness"]["evidence"]["images"]
                    images.pop(missing)
                    with self.assertRaisesRegex(ValueError, "inspection images differ"):
                        check(receipt, handle, export, target)
                    images[missing] = 1

    def test_the_verifier_reads_each_target_with_its_sdk_profile(self):
        matrix = runpy.run_path(str(MATRIX))
        profiles = runpy.run_path(str(REPO / "scripts/sdk_target_profile.py"))["PROFILES"]
        self.assertEqual(matrix["APPLICATION_PROFILES"],
                         {target: profile.application for target, profile in profiles.items()})
        with self.assertRaisesRegex(ValueError, "no pinned-Skia SDK profile"):
            matrix["installed_receipt_schema"]("freebsd-x64")

    def test_the_release_policy_copy_of_the_desktop_table_equals_the_profile_table(self):
        matrix = runpy.run_path(str(MATRIX))
        profile = runpy.run_path(str(REPO / "scripts/sdk_target_profile.py"))
        legs = profile["DESKTOP_RELEASE_LEGS"]
        self.assertEqual(matrix["DESKTOP_RELEASE_LEGS"], legs)
        self.assertEqual(list(matrix["DESKTOP_RELEASE_LEGS"]), list(legs))
        for platform in legs:
            with self.subTest(platform=platform):
                self.assertFalse(profile["PROFILES"][platform].application)
                self.assertEqual(matrix["publication_contract"](platform), {"companions": False, "web_payload": False})

    def test_the_release_verifier_refuses_a_receipt_outside_the_gpu_mirror_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            for receipt, verify, _ in self.produce(Path(temporary), "linux-x64"):
                checks = dict(receipt["checks"])
                checks.pop("installed_mirror_consumer")
                unprobed = dict(receipt["checks"])
                unprobed.pop("installed_diagnose_gpu")
                undesigned = dict(receipt["checks"])
                undesigned.pop("installed_design_programs")
                for record, platform, message in (
                        ({**receipt, "checks": undesigned}, "linux-x64", "incomplete installed checks"),
                        ({**receipt, "checks": checks}, "linux-x64", "incomplete installed checks"),
                        ({**receipt, "checks": unprobed}, "linux-x64", "incomplete installed checks"),
                        ({**receipt, "rmlui": {"consumer_ran": True}}, "linux-x64", "fields differ"),
                        ({**receipt, "schema": "vellum.installed-sdk-validation.v1"}, "linux-x64", "differs"),
                        # The native application SDK's verifier never takes the GPU + mirror receipt.
                        (receipt, "darwin-arm64", "fields differ from the producer")):
                    with self.subTest(message=message, platform=platform), \
                            self.assertRaisesRegex(ValueError, message):
                        verify(record, platform, artifact=platform == "linux-x64")

    def test_the_release_verifier_refuses_malformed_command_claims(self):
        with tempfile.TemporaryDirectory() as temporary:
            for receipt, verify, _ in self.produce(Path(temporary), "linux-x64"):
                commands = receipt["claims"]["targets"]["web"]["commands"]
                for name, targets in (
                        ("empty commands", {"macos": {"commands": {}}, "web": {"commands": commands}}),
                        ("false-like value", {"macos": {"commands": {**commands, "build": 0}},
                                              "web": {"commands": commands}}),
                        ("missing target", {"macos": {"commands": commands}})):
                    # The artifact and installed receipts carry the same malformed claims.
                    claims = {**receipt["claims"], "targets": targets}
                    with self.subTest(name), self.assertRaisesRegex(ValueError, "every target command"):
                        verify({**receipt, "claims": claims}, claims=claims)


class ValidatorDispatch(unittest.TestCase):
    def run_validator(self, target: str, claims_gpu: bool) -> tuple[list[list[str]], object]:
        validator = runpy.run_path(str(VALIDATOR))
        namespace = validator["validate"].__globals__
        commands: list[list[str]] = []
        commands_claims = {"build": False, "run": False, "test": False, "capture": False, "package": False}
        verification = {"target": target, "sha256": "a" * 64, "claims": {
            "gpu_renderer": claims_gpu, "targets": {"macos": {"commands": commands_claims},
                                                    "web": {"commands": commands_claims}}}}

        class Stop(Exception):
            pass

        def fake_run(arguments, **_):
            commands.append([str(item) for item in arguments])
            if any(str(item).endswith("verify_sdk_artifact.py") for item in arguments):
                return SimpleNamespace(stdout=json.dumps(verification))
            raise Stop(arguments)

        namespace["run"] = fake_run
        namespace["validate_gpu_mirror_sdk"] = lambda *arguments: "gpu-mirror evidence"
        try:
            result = validator["validate"](Path("a.tar.gz"), Path("SHA256SUMS"), None)
        except Stop:
            result = None
        return commands, result

    def test_a_gpu_mirror_sdk_never_reaches_the_shell_installer(self):
        for target in ("linux-x64", "windows-x64", "windows-arm64"):
            with self.subTest(target=target):
                commands, result = self.run_validator(target, claims_gpu=True)
                self.assertEqual(result, "gpu-mirror evidence")
                self.assertFalse(any("install.sh" in item for command in commands for item in command))

    def test_the_macos_sdk_and_cli_only_sdks_keep_the_installer_journey(self):
        for target, gpu in (("darwin-arm64", True), ("linux-x64", False)):
            with self.subTest(target=target):
                commands, result = self.run_validator(target, claims_gpu=gpu)
                self.assertIsNone(result)
                self.assertTrue(commands[-1][1].endswith("install.sh"))

    def test_the_sterile_bundle_carries_every_script_the_validator_imports(self):
        import ast
        bundle = runpy.run_path(str(REPO / "scripts/build_sterile_acceptance_bundle.py"))
        scripts, pending, seen = set(bundle["SCRIPT_FILES"]), ["validate_installed_sdk.py"], set()
        while pending:
            name = pending.pop()
            seen.add(name)
            for node in ast.walk(ast.parse((REPO / "scripts" / name).read_text(encoding="utf-8"))):
                modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import) else
                           [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
                pending += [f"{module}.py" for module in modules
                            if (REPO / "scripts" / f"{module}.py").is_file() and f"{module}.py" not in seen]
        self.assertEqual(sorted(seen - scripts), [])

if __name__ == "__main__":
    unittest.main()
