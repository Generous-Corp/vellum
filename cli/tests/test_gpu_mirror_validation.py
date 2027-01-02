"""A GPU + mirror SDK is validated by its CMake consumer, without the macOS application journey."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import struct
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
PROBE_FILE = {"sdk/bin/vellum-gpu-adapter-probe": b"probe\n",
              "sdk/bin/vellum-gpu-adapter-probe.exe": b"probe\n"}
MIRROR_FILES |= PROBE_FILE
# The SDKs that carry the GPU adapter probe. An iOS SDK has no command-line tools.
PROBED = tuple(target for target in LAYOUTS if target.startswith(("linux-", "windows-")))

DRACO_PASS = "PASS draco_decodes_a_triangle_with_its_gltf_ids_or_is_the_stub\n1 cases, 0 failed, 0 skipped\n"


def android_elf(abi: str) -> bytes:
    header = bytearray(128)
    header[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", header, 18, {"arm64-v8a": 183, "x86_64": 62}[abi])
    struct.pack_into("<Q", header, 0x28, 64)
    struct.pack_into("<HH", header, 0x3A, 64, 1)
    return bytes(header)


def android_archive(root: Path, target: str, abi: str | None = None) -> Path:
    provider, unit = LAYOUTS[target]
    image = android_elf(abi or target.removeprefix("android-"))
    files = {f"sdk/{name}": image for name in (provider, *(unit.format(v) for v in
                                                          ("canvas", "foundation", "state-core")))}
    return gpu_archive(root, target, files={**MIRROR_FILES, **files})


def fake_ndk(root: Path, version: str = "30.0.14904198") -> Path:
    ndk = root / "ndk"
    toolchain = ndk / "build/cmake/android.toolchain.cmake"
    toolchain.parent.mkdir(parents=True, exist_ok=True)
    toolchain.touch()
    llvm_nm = ndk / "toolchains/llvm/prebuilt/fixture/bin/llvm-nm"
    llvm_nm.parent.mkdir(parents=True, exist_ok=True)
    llvm_nm.touch()
    (ndk / "source.properties").write_text(f"Pkg.BaseRevision = {version}\n")
    return ndk


class FakeToolchain:
    """Stands in for CMake, the consumer and the inertness tool, and records every command."""

    # CMake's refusal of the provider-conflict consumer, wrapped as CMake prints it.
    CONFLICT = ('CMake Error: The INTERFACE_VELLUM_SKIA_DAWN_PROVIDER property of "alternate-provider" does\n'
                'not agree with the value of VELLUM_SKIA_DAWN_PROVIDER already determined\n'
                'for "provider-conflict".\n')

    def __init__(self, package_dir: str | None = None, conflict: str = CONFLICT) -> None:
        self.conflict = conflict
        self.has_adapter = True
        self.draco_output = DRACO_PASS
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
            (build / "vellum-draco-consumer.exe").write_bytes(b"")
            return SimpleNamespace(stdout="")
        if Path(arguments[0]).name.startswith("vellum-mirror-consumer"):
            self.environments["consumer"] = env
            return SimpleNamespace(stdout="mirror consumer: ok\n")
        if Path(arguments[0]).name.startswith("vellum-draco-consumer"):
            self.environments["draco"] = env
            return SimpleNamespace(stdout=self.draco_output)
        return SimpleNamespace(stdout="")

    def subprocess_run(self, arguments, *, env=None, cwd=None, **_):
        arguments = [str(item) for item in arguments]
        self.commands.append(arguments)
        if "diagnose-gpu" in arguments:
            self.environments["probe"] = env
            self.probe_directory_was_empty = cwd is not None and not any(Path(cwd).iterdir())
            control = "--simulate-empty-adapter" in arguments
            suffix = ".exe" if arguments[0].endswith(".cmd") else ""
            # The CLI finds the probe beside its launcher.
            probe = str(Path(arguments[0]).with_name("vellum-gpu-adapter-probe" + suffix))
            if not self.has_adapter:
                return subprocess.CompletedProcess(arguments, 4, json.dumps({
                    "ok": False, "status": "capability_unavailable",
                    "data": {"probe": probe,
                             "verdict": "unavailable"}}), "")
            return subprocess.CompletedProcess(arguments, 5 if control else 0, json.dumps({
                "ok": not control, "status": "gpu_probe_failed" if control else "ok",
                "data": {"probe": probe,
                         "reason": "empty-adapter" if control else "ok"}}), "")
        if "--output" in arguments:
            self.environments["inertness"] = env
            Path(arguments[arguments.index("--output") + 1]).write_text('{"inert": true}', encoding="utf-8")
            return subprocess.CompletedProcess(arguments, 0, "", "")
        self.run(arguments)  # configure writes the cache, then generation refuses
        return subprocess.CompletedProcess(arguments, 1, "", self.conflict)

    def install(self, namespace: dict) -> None:
        namespace["run"] = self.run
        namespace["subprocess"] = SimpleNamespace(run=self.subprocess_run, CompletedProcess=subprocess.CompletedProcess)
        # The iOS app and extension need Xcode; test_ios_installed_package.py covers their runner.
        namespace["validate_android_consumer"] = (
            lambda _prefix, _work, target, ndk, _cross: self.commands.append(["android-consumer", target, str(ndk)]))
        namespace["validate_ios_consumers"] = lambda *arguments: self.commands.append(["ios-consumers", arguments[-1]])
        namespace["shutil"] = SimpleNamespace(which=lambda name: name if name == "ninja" else None,
                                               copytree=lambda source, destination: None, copyfile=shutil.copyfile)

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
                android = target.startswith("android-")
                archive = (android_archive(root / "archive", target) if android else
                           gpu_archive(root / "archive", target, files=MIRROR_FILES))
                consumer = runpy.run_path(str(CONSUMER))
                toolchain = FakeToolchain()
                toolchain.install(consumer["validate_installed_mirror"].__globals__)
                (root / "work").mkdir()
                ndk = fake_ndk(root) if android else None
                evidence = consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work",
                                                               android_ndk=ndk)
                self.assertTrue(all(evidence["checks"].values()), evidence["checks"])
                self.assertEqual((evidence["target"], evidence["mirror"]["origin_commit"]), (target, ORIGIN))
                self.assertEqual(toolchain.mentions("diagnose-gpu"), target in PROBED)
                self.assertEqual("installed_diagnose_gpu" in evidence["checks"], target in PROBED)
                if target in PROBED:
                    # It must not find a library through the caller's search path or directory.
                    self.assertTrue(toolchain.probe_directory_was_empty)
                    self.assertNotIn("LD_LIBRARY_PATH", toolchain.environments["probe"])
                    # The launcher in an archive sets no root, so the check must not lend it one.
                    self.assertIsNone(toolchain.environments["probe"].get("VELLUM_SDK_ROOT"))
                    self.assertEqual(toolchain.environments["probe"]["PATH"],
                                     str(Path(sys.executable).parent) if target.startswith("windows-")
                                     else os.environ["PATH"])
                # No shell installer, no activation, no macOS image or probe.
                self.assertFalse(toolchain.mentions("install.sh"))
                self.assertFalse(toolchain.mentions(".dylib"))
                self.assertEqual(toolchain.mentions("test_dawn_provider_topology.py"), target.startswith("linux-"))
                proof = next(command for command in toolchain.commands if "--consumer-build" in command)
                self.assertEqual(proof[proof.index("--target") + 1], target)
                if android:
                    self.assert_linked_only(evidence, toolchain, target)
                    self.assertIn(["android-consumer", target, str(ndk)], toolchain.commands)
                    nm = Path(toolchain.environments["inertness"]["PATH"].split(os.pathsep)[0]) / "nm"
                    self.assertEqual(nm.resolve(), (ndk / "toolchains/llvm/prebuilt/fixture/bin/llvm-nm").resolve())
                    self.assertIn("installed_android_app_linked", evidence["checks"])
                    self.assertIn("installed_android_runtime_dependencies_available", evidence["checks"])
                    continue
                if target == "ios-device-arm64":
                    self.assert_linked_only(evidence, toolchain, target)
                    continue
                self.assertIs(evidence["mirror"]["consumer_ran"], True)
                self.assertFalse(toolchain.mentions("CMAKE_SYSTEM_NAME"))
                # The consumer finds the runtime images where the manifest puts them.
                provider_dir = str(root / "work/extracted/sdk" / Path(LAYOUTS[target][0]).parent)
                self.assertIn(provider_dir, toolchain.environments["consumer"]["PATH"].split(os.pathsep))

    def test_an_sdk_without_the_gpu_adapter_probe_is_refused(self):
        for target in PROBED:
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "archive").mkdir()
                archive = gpu_archive(root / "archive", target, files={
                    name: data for name, data in MIRROR_FILES.items() if name not in PROBE_FILE})
                consumer = runpy.run_path(str(CONSUMER))
                FakeToolchain().install(consumer["validate_installed_mirror"].__globals__)
                (root / "work").mkdir()
                probe = "vellum-gpu-adapter-probe" + (r"\.exe" if target.startswith("windows-") else "$")
                with self.assertRaisesRegex(consumer["ValidationError"], "no sdk/bin/" + probe):
                    consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")

    def test_an_sdk_whose_probe_finds_no_adapter_is_refused(self):
        for target in PROBED:
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "archive").mkdir()
                archive = gpu_archive(root / "archive", target, files=MIRROR_FILES)
                consumer = runpy.run_path(str(CONSUMER))
                toolchain = FakeToolchain()
                toolchain.has_adapter = False
                toolchain.install(consumer["validate_installed_mirror"].__globals__)
                (root / "work").mkdir()
                with self.assertRaisesRegex(consumer["ValidationError"], "found no GPU adapter"):
                    consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")

    def test_a_result_that_its_exit_code_contradicts_is_refused(self):
        consumer = runpy.run_path(str(CONSUMER))
        validate = consumer["validate_diagnose_gpu"]
        with tempfile.TemporaryDirectory() as temporary:
            probe = Path(temporary) / "vellum-gpu-adapter-probe"
            probe.write_bytes(b"probe\n")
            good = (0, True, "ok", probe), (5, False, "gpu_probe_failed", probe)
            other = probe.with_name("other-probe")
            cases = {
                "control: both agree": (good, None),
                "a pass with a failing exit": (((1, True, "ok", probe), good[1]), "contradicts"),
                "a pass that is not ok": (((0, False, "ok", probe), good[1]), "contradicts"),
                "a control that exits zero": ((good[0], (0, False, "gpu_probe_failed", probe)), "contradicts"),
                "a control of another probe": ((good[0], (5, False, "gpu_probe_failed", other)),
                                               "did not run the installed probe"),
            }
            for name, (runs, refusal) in cases.items():
                with self.subTest(case=name):
                    answers = iter(runs)

                    def answer(arguments, **_):
                        code, ok, status, ran = next(answers)
                        return subprocess.CompletedProcess(arguments, code, json.dumps({
                            "ok": ok, "status": status,
                            "data": {"probe": str(ran), "reason": "ok" if ok else "empty-adapter"}}), "")

                    validate.__globals__["subprocess"] = SimpleNamespace(run=answer)
                    if refusal is None:
                        self.assertTrue(validate(Path("vellum"), probe, {}))
                        continue
                    with self.assertRaisesRegex(consumer["ValidationError"], refusal):
                        validate(Path("vellum"), probe, {})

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
    def assert_linked_only(self, evidence: dict, toolchain: FakeToolchain, target: str) -> None:
        """Mobile receipts record linking without a run."""
        self.assertNotIn("consumer", toolchain.environments)
        self.assertFalse(any(command[0] == "ctest" for command in toolchain.commands))
        self.assertEqual((evidence["mirror"]["consumer_ran"], evidence["mirror"]["consumer_output"]),
                         (False, f"linked for {target}, not run"))
        self.assertFalse({"sterile_consumer_test", "installed_mirror_consumer"} & set(evidence["checks"]))
        configured = [command for command in toolchain.commands if command[:2] == ["cmake", "-S"]]
        self.assertEqual({Path(command[2]).name for command in configured},
                         {"consumer-source", "mirror-consumer-source", "mirror-provider-conflict"})
        for command in configured:
            if target.startswith("android-"):
                self.assertIn(f"-DANDROID_ABI={target.removeprefix('android-')}", command)
                self.assertIn("-DANDROID_PLATFORM=android-26", command)
                self.assertTrue(any(item.endswith("/android.toolchain.cmake") for item in command))
            else:
                self.assertIn("-DCMAKE_OSX_SYSROOT=iphoneos", command)
        # The origin a run would report is checked while compiling instead.
        self.assertTrue(toolchain.mentions(f"-DVELLUM_EXPECTED_ORIGIN={ORIGIN}"))
        if target.startswith("ios-"):
            self.assertIn(["ios-consumers", target], toolchain.commands)

    def test_android_requires_the_pinned_ndk(self):
        consumer = runpy.run_path(str(CONSUMER))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for ndk, message in ((None, "requires --android-ndk"),
                                 (root / "missing", "toolchain or source.properties is missing"),
                                 (fake_ndk(root, "0.0.0"), "requires NDK 30.0.14904198")):
                with self.subTest(ndk=ndk), self.assertRaisesRegex(consumer["ValidationError"], message):
                    consumer["cross_arguments"]("android-x86_64", ndk)

    def test_android_refuses_an_archive_holding_the_other_abi(self):
        consumer = runpy.run_path(str(CONSUMER))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = android_archive(root, "android-x86_64", "arm64-v8a")
            work = root / "work"
            work.mkdir()
            toolchain = FakeToolchain()
            toolchain.install(consumer["validate_installed_mirror"].__globals__)
            with self.assertRaisesRegex(consumer["ValidationError"], "not built for android-x86_64"):
                consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, work,
                                                    android_ndk=fake_ndk(root))
            self.assertEqual(toolchain.commands, [])

    def test_android_unpacks_a_private_snapshot_of_the_verified_archive(self):
        consumer = runpy.run_path(str(CONSUMER))
        android = consumer["android_consumer_tools"]()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = android_archive(root, "android-x86_64")
            verification = verification_of(archive)
            work = root / "work"
            work.mkdir()
            FakeToolchain().install(consumer["validate_installed_mirror"].__globals__)
            unpack_original = android.unpack

            def replace_original(snapshot, digest, destination):
                archive.write_bytes(b"changed after verification")
                return unpack_original(snapshot, digest, destination)

            with mock.patch.object(android, "unpack", side_effect=replace_original):
                receipt = consumer["validate_gpu_mirror_sdk"](verification, archive, work,
                                                              android_ndk=fake_ndk(root))
            self.assertEqual(receipt["artifact_sha256"], verification["sha256"])
            self.assertFalse((work / archive.name).exists())

    def test_android_requires_the_provider_conflict_to_be_refused(self):
        consumer = runpy.run_path(str(CONSUMER))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = android_archive(root, "android-x86_64")
            work = root / "work"
            work.mkdir()
            FakeToolchain(conflict="unrelated configure failure").install(
                consumer["validate_installed_mirror"].__globals__)
            with self.assertRaisesRegex(consumer["ValidationError"], "installed_mirror_single_skia_provider"):
                consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, work,
                                                    android_ndk=fake_ndk(root))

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

    def test_only_a_linux_sdk_must_decode_a_draco_mesh(self):
        for target in LAYOUTS:
            if target.startswith("android-"):
                continue  # no consumer toolchain
            linux = target.startswith("linux-")
            for output in (DRACO_PASS, ""):
                with self.subTest(target=target, output=output), tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    (root / "archive").mkdir()
                    (root / "work").mkdir()
                    archive = gpu_archive(root / "archive", target, files=MIRROR_FILES)
                    consumer = runpy.run_path(str(CONSUMER))
                    toolchain = FakeToolchain()
                    toolchain.draco_output = output
                    toolchain.install(consumer["validate_installed_mirror"].__globals__)
                    judge = lambda: consumer["validate_gpu_mirror_sdk"](verification_of(archive), archive, root / "work")
                    if linux and not output:
                        with self.assertRaisesRegex(consumer["ValidationError"], "did not decode a Draco mesh"):
                            judge()
                    else:
                        judge()
                    self.assertEqual("draco" in toolchain.environments, linux)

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

    def test_the_topology_probe_reads_the_images_of_its_system(self):
        for target, images in {
            "darwin-arm64": ("lib/libvellum-gpu.dylib", "lib/libvellum-skia-dawn-provider.dylib",
                             "mirror/lib/libvellum-mirror-canvas.dylib"),
            "linux-x64": ("lib/libvellum-gpu.so", LAYOUTS["linux-x64"][0],
                          LAYOUTS["linux-x64"][1].format("canvas")),
        }.items():
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "archive").mkdir()
                if target == "linux-x64":
                    with tarfile.open(gpu_archive(root / "archive", target, files=MIRROR_FILES)) as archive:
                        archive.extractall(root, filter="data")
                sdk = root / "sdk"
                for relative, data in MIRROR_FILES.items():
                    path = sdk / relative.removeprefix("sdk/")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                consumer = runpy.run_path(str(CONSUMER))
                toolchain = FakeToolchain()
                toolchain.install(consumer["validate_installed_mirror"].__globals__)
                consumer["validate_installed_mirror"](sdk, root, target)
                probe = next(command for command in toolchain.commands
                             if any(item.endswith("test_dawn_provider_topology.py") for item in command))
                self.assertEqual(probe[3:], [str(sdk / image) for image in images])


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


class ElfTopologyProbe(unittest.TestCase):
    """The probe's ELF rules, on made-up symbol tables."""

    def setUp(self):
        path = REPO / "graphics/tests/test_dawn_provider_topology.py"
        spec = importlib.util.spec_from_file_location("dawn_provider_topology", path)
        self.probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.probe)

    def duplicates(self, *slots: tuple[str, str]) -> list[str]:
        rows = "\n".join(f"{number:016x}  0000000100000401 {kind} 0000000000000000 {name} + 0"
                         for number, (kind, name) in enumerate(slots))
        with (
            mock.patch.object(self.probe, "run_text", return_value="Relocation section '.rela.dyn'\n" + rows),
            mock.patch.object(self.probe, "elf_imports", return_value=["cos", "puts"]),
        ):
            return self.probe.elf_duplicate_got_binds(Path("provider.so"))

    def test_an_import_that_is_called_and_has_its_address_taken_is_no_duplicate(self):
        # The real ARM64 provider binds cos@GLIBC_2.17 and 33 other imports this way.
        for arch in ("R_AARCH64_", "R_X86_64_"):
            self.assertEqual(self.duplicates((arch + "GLOB_DAT", "cos@GLIBC_2.17"),
                                             (arch + "JUMP_SLOT", "cos@GLIBC_2.17"),
                                             (arch + "RELATIVE", "0")), [])

    def test_two_slots_of_one_kind_are_a_duplicate(self):
        for kind in ("R_AARCH64_GLOB_DAT", "R_AARCH64_JUMP_SLOT", "R_X86_64_GLOB_DAT", "R_X86_64_JUMP_SLO"):
            self.assertEqual(self.duplicates((kind, "cos@V1"), (kind, "puts"), (kind, "cos@V1")), [f"{kind} cos"])

    def test_stripped_non_provider_is_rejected_before_ownership_checks(self):
        host, gpu, provider = map(Path, ("host.so", "gpu.so", "provider.so"))
        with mock.patch.object(
            self.probe,
            "has_symbol_table",
            side_effect=lambda path: path != host,
        ):
            with self.assertRaisesRegex(SystemExit, "host.so has no full symbol table"):
                self.probe.elf_main(host, gpu, provider, [])

    def test_stripped_provider_still_rejects_exact_symbols_in_other_images(self):
        host, gpu, provider = map(Path, ("host.so", "gpu.so", "provider.so"))
        definitions = {
            host: {"dawnProcSetProcs"},
            gpu: set(),
            provider: set(),
        }
        with (
            mock.patch.object(self.probe, "has_symbol_table", side_effect=lambda path: path != provider),
            mock.patch.object(self.probe, "elf_defined_symbols", side_effect=lambda path, **_: definitions[path]),
            mock.patch.object(self.probe, "elf_imports", return_value=["imported_symbol"]),
            mock.patch.object(self.probe, "elf_duplicate_got_binds", return_value=[]),
        ):
            with self.assertRaisesRegex(SystemExit, "host.so defines a second dawnProcSetProcs"):
                self.probe.elf_main(host, gpu, provider, [])

    def check_stripped_provider(self, exports: set[str], host_symbols: frozenset[str] = frozenset()) -> int:
        """Run the probe on a stripped provider whose ownership, import and GOT checks all pass."""
        host, gpu, provider = map(Path, ("host.so", "gpu.so", "provider.so"))
        definitions = {host: {"main", *host_symbols}, gpu: {"gpu_entry"}, provider: {"public_entry", *exports}}
        with (
            mock.patch.object(self.probe, "has_symbol_table", side_effect=lambda path: path != provider),
            mock.patch.object(self.probe, "elf_defined_symbols", side_effect=lambda path, **_: definitions[path]),
            mock.patch.object(self.probe, "elf_imports", return_value=["cos"]),
            mock.patch.object(self.probe, "elf_duplicate_got_binds", return_value=[]),
        ):
            return self.probe.elf_main(host, gpu, provider, [])

    def test_a_stripped_provider_is_the_one_that_exports_the_bootstrap(self):
        bootstrap = self.probe.ELF_DAWN_BOOTSTRAP
        self.assertEqual(self.check_stripped_provider({bootstrap}), 0)
        similar = bootstrap.replace("23register_dawn_bootstrap", "34register_dawn_bootstrap_for_bundle")
        self.assertNotEqual(similar, bootstrap)
        for exports in (set(), {"register_dawn_bootstrap"}, {similar}):
            with self.subTest(exports=exports), self.assertRaisesRegex(
                    SystemExit, "provider.so has incorrect Dawn bootstrap coordinator ownership"):
                self.check_stripped_provider(exports)
        # A similar name does not make another image an owner. The real one does.
        self.assertEqual(self.check_stripped_provider({bootstrap}, frozenset({similar})), 0)
        with self.assertRaisesRegex(SystemExit, "host.so has incorrect Dawn bootstrap coordinator ownership"):
            self.check_stripped_provider({bootstrap}, frozenset({bootstrap}))

    def test_one_file_in_two_roles_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            names = ("host.so", "gpu.so", "provider.so", "canvas.so")
            host, gpu, provider, canvas = images = [root / name for name in names]
            for image in images:
                image.write_bytes(b"same bytes")
            symlink, hard_link = root / "symlink.so", root / "hard-link.so"
            symlink.symlink_to(provider)
            os.link(gpu, hard_link)

            def check(*arguments: Path) -> list[Path]:
                judged: list[Path] = []
                with (
                    mock.patch.object(sys, "argv", ["probe", *map(str, arguments)]),
                    mock.patch.object(sys, "platform", "linux"),
                    mock.patch.object(self.probe, "elf_main", side_effect=lambda *roles: judged.extend(roles[:3]) or 0),
                ):
                    self.assertEqual(self.probe.main(), 0)
                return judged

            self.assertEqual(check(*images), [host, gpu, provider])
            for arguments in ((provider, gpu, provider), (host, provider, provider), (host, gpu, provider, gpu),
                              (host, symlink, provider), (hard_link, gpu, provider, canvas)):
                with self.subTest(arguments=[path.name for path in arguments]), self.assertRaisesRegex(
                        SystemExit, "one image is given in several roles"):
                    check(*arguments)

    def test_an_import_of_two_versions_is_refused(self):
        host, gpu, provider = map(Path, ("host.so", "gpu.so", "provider.so"))
        definitions = {host: set(), gpu: set(), provider: {self.probe.ELF_DAWN_BOOTSTRAP}}

        def check(imports: str) -> int:
            with (
                mock.patch.object(self.probe, "has_symbol_table", side_effect=lambda path: path != provider),
                mock.patch.object(self.probe, "elf_defined_symbols", side_effect=lambda path, **_: definitions[path]),
                mock.patch.object(self.probe, "run_text", return_value=imports),
                mock.patch.object(self.probe, "elf_duplicate_got_binds", return_value=[]),
            ):
                return self.probe.elf_main(host, gpu, provider, [])

        self.assertEqual(check("                 U cos@GLIBC_2.17\n                 U puts@GLIBC_2.17\n"), 0)
        with self.assertRaisesRegex(SystemExit, "provider.so imports two versions of: cos"):
            check("                 U cos@GLIBC_2.17\n                 U cos@GLIBC_2.38\n")

    def test_unrelated_get_procs_symbol_does_not_prove_dawn_ownership(self):
        host, gpu, provider = map(Path, ("host.so", "gpu.so", "provider.so"))
        definitions = {
            host: set(),
            gpu: set(),
            provider: {
                "dawnProcSetProcs",
                "dawnProcGetVersion",
                "_ZN6SkFont7setSizeEf",
                "SomeOtherGetProcs",
                self.probe.ELF_DAWN_BOOTSTRAP,
            },
        }
        with (
            mock.patch.object(self.probe, "has_symbol_table", return_value=True),
            mock.patch.object(self.probe, "elf_defined_symbols", side_effect=lambda path, **_: definitions[path]),
            mock.patch.object(self.probe, "elf_imports", return_value=["imported_symbol"]),
            mock.patch.object(self.probe, "elf_duplicate_got_binds", return_value=[]),
        ):
            with self.assertRaisesRegex(SystemExit, "provider.so has incorrect dawn::native::GetProcs ownership"):
                self.probe.elf_main(host, gpu, provider, [])


class AndroidAppValidation(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.consumer = runpy.run_path(str(CONSUMER))
        self.namespace = self.consumer["validate_android_consumer"].__globals__
        self.android = self.consumer["android_consumer_tools"]()
        self.prefix = self.root / "sdk"
        self.prefix.mkdir()
        self.ndk = fake_ndk(self.root)
        self.readelf = self.ndk / "toolchains/llvm/prebuilt/fixture/bin/llvm-readelf"
        self.public = self.ndk / "meta/system_libs.json"
        self.public.parent.mkdir()
        self.public.write_text('{"libvulkan.so": "24", "libc.so": "21"}')
        self.linked = self.prefix / "libfixture.so"
        self.linked.write_bytes(android_elf("x86_64"))
        self.work = self.root / "android-consumer"
        self.commands = []

    def dependencies(self, dependency):
        self.readelf.write_text(
            '#!/bin/sh\ncase "$2" in\n'
            f'*/{self.android.LIBRARY}) echo " 0x0000000000000001 (NEEDED) Shared library: [libfixture.so]";;\n'
            f'*/{self.linked.name}) echo " 0x0000000000000001 (NEEDED) Shared library: [{dependency}]";;\n'
            '*) exit 2;;\nesac\n')
        self.readelf.chmod(0o755)

    def write_link(self, build, *, abi="x86_64"):
        build.mkdir(exist_ok=True)
        (build / self.android.LIBRARY).write_bytes(android_elf(abi))
        (build / "CMakeCache.txt").write_text(f"Vellum_DIR:PATH={self.prefix}/lib/cmake/Vellum\n")

    def validate(self, tools=None, *, abi="x86_64"):
        def cmake(command, *, cwd):
            self.assertEqual(cwd, self.work)
            self.commands.append(command)
            if command[1] == "--build":
                self.write_link(Path(command[2]), abi=abi)

        with mock.patch.dict(self.namespace, run=cmake, android_apk_tools=lambda _: tools):
            cross = self.consumer["cross_arguments"]("android-x86_64", self.ndk)
            self.consumer["validate_android_consumer"](self.prefix, self.work, "android-x86_64", self.ndk, cross)

    def test_native_consumer_uses_the_extracted_sdk_and_pinned_ndk(self):
        self.dependencies("libvulkan.so")
        self.validate()
        configure, build = self.commands
        self.assertIn(f"-DVELLUM_SDK_PREFIX={self.prefix}", configure)
        self.assertIn("-DANDROID_ABI=x86_64", configure)
        self.assertIn(f"-DCMAKE_TOOLCHAIN_FILE={self.ndk}/build/cmake/android.toolchain.cmake", configure)
        self.assertEqual(build[:3], ["cmake", "--build", str(self.work / "build")])

    def test_an_app_resolving_another_package_is_refused(self):
        self.dependencies("libvulkan.so")
        write_link = self.write_link

        def wrong_package(build, *, abi):
            write_link(build, abi=abi)
            (build / "CMakeCache.txt").write_text(f"Vellum_DIR:PATH={self.root}/other/lib/cmake/Vellum\n")

        with mock.patch.object(self, "write_link", side_effect=wrong_package):
            with self.assertRaisesRegex(self.consumer["ValidationError"], "did not resolve its Vellum packages"):
                self.validate()

    def test_an_app_with_the_wrong_abi_is_refused(self):
        self.dependencies("libvulkan.so")
        with self.assertRaisesRegex(self.consumer["ValidationError"], "not built for android-x86_64"):
            self.validate(abi="arm64-v8a")

    def test_a_transitive_library_missing_from_the_sdk_is_refused(self):
        self.dependencies("libmissing.so")
        with self.assertRaisesRegex(self.consumer["ValidationError"], "libfixture.so needs libmissing.so"):
            self.validate()

    def test_a_system_library_unavailable_at_the_minimum_api_is_refused(self):
        self.dependencies("libvulkan.so")
        self.public.write_text('{"libvulkan.so": "28"}')
        with self.assertRaisesRegex(self.consumer["ValidationError"], "libvulkan.so, unavailable at Android API 26"):
            self.validate()

    def test_the_ndk_must_provide_readelf(self):
        with self.assertRaisesRegex(self.consumer["ValidationError"], "must carry one llvm-readelf"):
            self.validate()

    def test_the_apk_helper_is_used_when_packaging_tools_are_available(self):
        self.dependencies("libc.so")
        tools = (self.root / "jdk", self.root / "build-tools", self.root / "platform")

        def package(args, prefix, work):
            self.assertEqual((args.java_home, args.build_tools, args.platform), tools)
            self.assertEqual((args.ndk, args.abi, prefix, work), (self.ndk, "x86_64", self.prefix, self.work))
            self.write_link(work / "build")
            apk = work / "test.apk"
            apk.touch()
            return apk

        with mock.patch.object(self.android, "build_apk", side_effect=package) as helper:
            self.validate(tools)
            helper.assert_called_once()
        self.assertEqual(self.commands, [])

    def test_an_apk_build_without_an_apk_is_refused(self):
        self.dependencies("libc.so")

        def package(_args, _prefix, work):
            self.write_link(work / "build")
            return work / "missing.apk"

        with mock.patch.object(self.android, "build_apk", side_effect=package):
            with self.assertRaisesRegex(self.consumer["ValidationError"], "produced no APK"):
                self.validate((self.root, self.root, self.root))

    def test_complete_android_packaging_tools_are_selected(self):
        sdk, jdk = self.root / "sdk-tools", self.root / "jdk"
        platform = sdk / "platforms/android-35"
        tools = sdk / "build-tools/36.0.0"
        for file in (platform / "android.jar", jdk / "bin/javac", jdk / "bin/keytool",
                     tools / "d8", tools / "aapt2", tools / "apksigner", tools / "zipalign"):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        incomplete = sdk / "build-tools/36.1.0"
        incomplete.mkdir()
        with mock.patch.dict(os.environ, ANDROID_HOME=str(sdk), JAVA_HOME=str(jdk)):
            self.assertEqual(self.consumer["android_apk_tools"](self.ndk), (jdk, tools, platform))
            (tools / "zipalign").unlink()
            self.assertIsNone(self.consumer["android_apk_tools"](self.ndk))


class GpuMirrorReleaseReceipt(unittest.TestCase):
    """The receipt a GPU + mirror SDK's release validation writes is the one the release verifier accepts."""

    def produce(self, root: Path, target: str):
        (root / "archive").mkdir()
        android = target.startswith("android-")
        archive = (android_archive(root / "archive", target) if android else
                   gpu_archive(root / "archive", target, files=MIRROR_FILES))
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
                                                          require_release_claims=True,
                                                          android_ndk=fake_ndk(root) if android else None)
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
        for target in ("linux-x64", "windows-x64", "windows-arm64", "ios-device-arm64",
                       "android-arm64-v8a", "android-x86_64"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                for receipt, verify, mirrors in self.produce(Path(temporary), target):
                    verify(receipt)
                    self.assertEqual(mirrors, [receipt["mirror"]])
                    # The real mirror check passes the receipt's consumer evidence and
                    # stops only at the inertness proof the fake toolchain cannot make.
                    check_mirror = runpy.run_path(str(MATRIX))["check_mirror"]
                    with self.assertRaisesRegex(ValueError, "SDK mirror inertness proof fields differ"):
                        check_mirror(receipt["mirror"], target)

    def test_an_ios_archive_in_any_directory_needs_its_inspection_in_the_receipt(self):
        matrix = runpy.run_path(str(MATRIX))
        stems = {"provider": "lib/provider.a", "canvas": "mirror/lib/canvas.a"}
        inspected = {"provider.a": 1, "canvas.a": 1, "vellum-mirror-consumer": 1}

        def check(images: dict, *extra: str, platform: str = "ios-device-arm64") -> None:
            export = json.dumps({"units": [], "export_id": "x", "pulp_sha": "p", "mirror_sha": "m"}).encode()
            files = {"sdk/mirror/share/provenance/export.json": export, "sdk/share/vellum/runtime-images.json": b"{}",
                     **{f"sdk/{name}": b"" for name in (*stems.values(), *extra)}}
            with tempfile.TemporaryDirectory() as temporary:
                archive = Path(temporary) / "sdk.tar"
                with tarfile.open(archive, "w") as stream:
                    for name, data in files.items():
                        entry = tarfile.TarInfo(name)
                        entry.size = len(data)
                        stream.addfile(entry, io.BytesIO(data))
                (Path(temporary) / "export.json").write_bytes(export)
                proof = {"packaged_units": [], "export_id": "x", "pulp_sha": "p", "mirror_sha": "m",
                         "evidence": {"images": images}}
                with tarfile.open(archive) as stream, mock.patch.dict(
                        matrix["check_mirror_install"].__globals__, runtime_images=lambda *_: stems):
                    matrix["check_mirror_install"]({"inertness": proof, "debt_probe_includes": []}, stream,
                                                   Path(temporary) / "export.json", platform)

        check(inspected)
        for nested in ("lib/extra/feature.a", "mirror/lib/extra/feature.a", "share/vellum/feature.a", "lib/feature.dylib"):
            with self.subTest(nested=nested):
                with self.assertRaisesRegex(ValueError, "inspection images differ"):
                    check(inspected, nested)
                check({**inspected, Path(nested).name: 1}, nested)
        with self.assertRaisesRegex(ValueError, "duplicate image basenames"):
            check(inspected, "lib/extra/canvas.a")
        # Elsewhere only mirror/lib is inspected, as before.
        check(inspected, "lib/extra/feature.a", platform="darwin-arm64")

    def test_android_receipt_requires_every_app_and_link_check(self):
        for target in ("android-arm64-v8a", "android-x86_64"):
            with tempfile.TemporaryDirectory() as temporary:
                for receipt, verify, _ in self.produce(Path(temporary), target):
                    checks = receipt["checks"]
                    for name in checks:
                        for invalid in ({k: v for k, v in checks.items() if k != name}, {**checks, name: False}):
                            with self.subTest(target=target, name=name, value=invalid.get(name)):
                                with self.assertRaisesRegex(ValueError, "incomplete installed checks"):
                                    verify({**receipt, "checks": invalid})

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
                for version in ("0.2.13", "0.2.14"):
                    with self.subTest(version=version):
                        self.assertEqual(matrix["publication_contract"](version, platform),
                                         {"companions": False, "web_payload": False})

    def test_the_release_verifier_refuses_a_receipt_outside_the_gpu_mirror_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            for receipt, verify, _ in self.produce(Path(temporary), "linux-x64"):
                checks = dict(receipt["checks"])
                checks.pop("installed_mirror_consumer")
                unprobed = dict(receipt["checks"])
                unprobed.pop("installed_diagnose_gpu")
                for record, platform, message in (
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
    def run_validator(self, target: str, claims_gpu: bool, **options) -> tuple[list[list[str]], object]:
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
        dispatch = mock.Mock(return_value="gpu-mirror evidence")
        namespace["validate_gpu_mirror_sdk"] = dispatch
        try:
            result = validator["validate"](Path("a.tar.gz"), Path("SHA256SUMS"), None, **options)
            if result == "gpu-mirror evidence":
                self.assertEqual(dispatch.call_args.kwargs, {"android_ndk": options.get("android_ndk")})
        except Stop:
            result = None
        return commands, result

    def test_a_gpu_mirror_sdk_never_reaches_the_shell_installer(self):
        for target in ("linux-x64", "windows-x64", "windows-arm64"):
            with self.subTest(target=target):
                commands, result = self.run_validator(target, claims_gpu=True)
                self.assertEqual(result, "gpu-mirror evidence")
                self.assertFalse(any("install.sh" in item for command in commands for item in command))

    def test_android_dispatch_requires_the_requested_abi(self):
        _, result = self.run_validator("android-x86_64", claims_gpu=True,
                                       android_abi="x86_64", android_ndk=Path("ndk"))
        self.assertEqual(result, "gpu-mirror evidence")
        with self.assertRaisesRegex(RuntimeError, "does not match the SDK target"):
            self.run_validator("android-x86_64", claims_gpu=True, android_abi="arm64-v8a")

    def test_the_macos_sdk_and_cli_only_sdks_keep_the_installer_journey(self):
        for target, gpu in (("darwin-arm64", True), ("linux-x64", False)):
            with self.subTest(target=target):
                commands, result = self.run_validator(target, claims_gpu=gpu)
                self.assertIsNone(result)
                self.assertTrue(commands[-1][1].endswith("install.sh"))

    def test_the_sterile_bundle_carries_every_script_the_validator_imports(self):
        import ast
        bundle = runpy.run_path(str(REPO / "scripts/build_sterile_acceptance_bundle.py"))
        scripts = set(bundle["SCRIPT_FILES"]) | {path.removeprefix("scripts/") for path in bundle["SUPPORT_FILES"]
                                                if path.startswith("scripts/")}
        pending, seen = ["validate_installed_sdk.py"], set()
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
