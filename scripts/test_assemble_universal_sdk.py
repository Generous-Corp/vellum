import json
import os
import re
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest import mock
import gzip
import io
import tarfile
import hashlib
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import assemble_universal_sdk as assembler
import sdk_release_matrix as matrix
import validate_installed_sdk as installed_validator
import sdk_target_profile as profiles
import install_core
from test_ci_runner_policy import load_workflow_strict


def archive(path: Path, files: dict[str, bytes]) -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as handle:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            info.uid = info.gid = 0
            handle.addfile(info, io.BytesIO(data))
    with path.open("wb") as output, gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as zipped:
        zipped.write(raw.getvalue())


class UniversalAssemblyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.arm = self.root / "arm"
        self.intel = self.root / "intel"
        self.out = self.root / "out"
        self.arm.mkdir()
        self.intel.mkdir()
        self.fake_lipo = self.root / "lipo"
        self.fake_lipo.write_text("#!/bin/sh\ncat \"$2\" \"$3\" > \"$5\"\n")
        self.fake_lipo.chmod(self.fake_lipo.stat().st_mode | stat.S_IEXEC)
        self.env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}")

    def tearDown(self):
        self.temp.cleanup()

    def write_inputs(self, arm_files=None, intel_files=None):
        arm_files = arm_files or {"include/a.h": b"same", "lib/a.dylib": b"\xcf\xfa\xed\xfe arm"}
        intel_files = intel_files or {"include/a.h": b"same", "lib/a.dylib": b"\xcf\xfa\xed\xfe intel"}
        archive(self.arm / "vellum-sdk-1.2.3-darwin-arm64.tar.gz", arm_files)
        archive(self.intel / "vellum-sdk-1.2.3-darwin-x64.tar.gz", intel_files)

    def test_assembles_published_sdk_and_records_digest_contract(self):
        self.write_inputs()
        with mock.patch.dict(os.environ, self.env):
            result = assembler.assemble(self.arm, self.intel, self.out, "1.2.3")
        self.assertEqual(len(result["source_archives"]), 1)
        self.assertTrue((self.out / "vellum-sdk-1.2.3-darwin-universal.tar.gz").is_file())
        record = json.loads((self.out / "universal-assembly-verification.json").read_text())
        name = "vellum-sdk-1.2.3-darwin-universal.tar.gz"
        self.assertEqual(record["source_digests"]["darwin-arm64"][name],
                         assembler.digest(self.arm / "vellum-sdk-1.2.3-darwin-arm64.tar.gz"))
        self.assertEqual(record["archives"][name]["sha256"], assembler.digest(self.out / name))

    def test_missing_intel_sdk_slice_fails(self):
        self.write_inputs()
        (self.intel / "vellum-sdk-1.2.3-darwin-x64.tar.gz").unlink()
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(ValueError, "requires both verified"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")

    def test_slice_set_mismatch_fails(self):
        self.write_inputs(intel_files={"include/a.h": b"same", "lib/extra.dylib": b"x"})
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(ValueError, "file set differs"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")

    def test_release_matrix_keeps_assembly_receipt_distinct(self):
        root = self.root
        (root / "trusted").mkdir()
        (root / "gpu" / "darwin-universal").mkdir(parents=True)
        rows = matrix.asset_rows(root, "1.2.3", ["darwin-arm64", "darwin-x64"])
        self.assertIn("vellum-sdk-1.2.3-darwin-universal.tar.gz", rows)
        self.assertIn("universal-assembly-verification.json", rows)
        self.assertNotEqual(rows["sdk-verification-darwin-universal.json"],
                            rows["universal-assembly-verification.json"])
        self.assertEqual(rows["sdk-installed-validation-darwin-universal.json"],
                         matrix.trusted_leg(root, "darwin-universal") / "trusted-sdk-installed-validation.json")
        self.assertEqual(len(matrix.archives("1.2.3", "darwin-x64")), 3)
        self.assertTrue(matrix.publication_contract("1.2.3", "darwin-x64")["companions"])
        self.assertTrue(matrix.publication_contract("1.2.3", "darwin-universal")["companions"])
        self.assertIn("vellum-gpu-runtime-1.2.3-darwin-universal.tar.gz", rows)

    def test_windows_gpu_runtime_starts_in_0_2_18(self):
        for target in ("windows-x64", "windows-arm64"):
            for version in ("0.2.15", "0.2.16", "0.2.17", "0.2.18", "0.3.0"):
                with self.subTest(target=target, version=version):
                    supported = version in ("0.2.18", "0.3.0")
                    rows = matrix.asset_rows(self.root, version, [target])
                    for name in (f"gpu-runtime-verification-{target}.json", f"vellum-gpu-runtime-{target}.sha256",
                                 f"vellum-gpu-runtime-{version}-{target}.tar.gz"):
                        self.assertEqual(name in rows, supported)
                    self.assertNotIn(f"rmlui-sdk-verification-{target}.json", rows)

    def test_linux_companions_start_in_0_2_18_and_exclude_rmlui(self):
        for target in ("linux-x64", "linux-arm64"):
            for version in ("0.2.13", "0.2.14", "0.2.16", "0.2.17", "0.2.18", "0.3.0"):
                with self.subTest(target=target, version=version):
                    supported = version in ("0.2.18", "0.3.0")
                    archives = (f"vellum-sdk-{version}-{target}.tar.gz",)
                    if supported:
                        archives += (f"vellum-gpu-runtime-{version}-{target}.tar.gz",)
                    self.assertEqual(matrix.archives(version, target), archives)
                    rows = matrix.asset_rows(self.root, version, [target])
                    self.assertEqual(f"gpu-runtime-verification-{target}.json" in rows, supported)
                    self.assertEqual(f"vellum-gpu-runtime-{target}.sha256" in rows, supported)
                    self.assertNotIn(f"rmlui-sdk-verification-{target}.json", rows)
        with self.assertRaisesRegex(ValueError, "no pinned-Skia SDK profile"):
            matrix.publication_contract("1.2.3", "unknown-cpu")

    def test_a_companion_this_version_requires_is_built_by_the_desktop_producer(self):
        # The finalizer reads a Linux or Windows companion from the desktop
        # producer's artifact, so requiring one that workflow does not build
        # fails the release only after every platform has been built.
        from build_release_companions import vellum_version
        root = Path(matrix.__file__).resolve().parents[1]
        version = vellum_version(root)
        producer = (root / ".github/workflows/sdk-desktop-release.yml").read_text(encoding="utf-8")
        steps = load_workflow_strict(producer)["jobs"]["build"]["steps"]
        commands = {"linux": "scripts/build_release_companions.py",
                    "windows": "scripts/desktop_sdk_producer.py windows-runtime"}
        for target in matrix.COMPANION_TARGETS:
            family = target.split("-")[0]
            if family not in commands or not matrix.gpu_runtime_available(version, target):
                continue
            with self.subTest(target=target):
                condition = f"startsWith(matrix.platform, '{family}-')"
                self.assertTrue(any(step.get("if") == condition and commands[family] in step.get("run", "")
                                    for step in steps),
                                f"Vellum {version} requires a runtime no workflow builds for {target}")

    def test_finalizer_binds_companions_for_each_published_mac(self):
        from test_release_dry_run import release_matrix, step_script
        wrapper = self.root / "python3"
        calls = self.root / "calls.jsonl"
        wrapper.write_text(f"#!{sys.executable}\n" +
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "if any(x.endswith(('verify_gpu_runtime_release.py', 'verify_rmlui_sdk_artifact.py')) for x in args):\n"
            "    with open(os.environ['COMPANION_CALLS'], 'a') as out: out.write(json.dumps(args) + '\\n')\n"
            "else: os.execv(sys.executable, [sys.executable, *args])\n")
        wrapper.chmod(0o755)
        repo = Path(__file__).resolve().parents[1]
        source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        for universal in (False, True):
            temp = self.root / str(universal)
            temp.mkdir()
            if universal:
                (temp / "gpu/darwin-universal").mkdir(parents=True)
            calls.write_text("")
            env = dict(os.environ, PATH=f"{self.root}{os.pathsep}{os.environ['PATH']}",
                       RUNNER_TEMP=str(temp), SOURCE_COMMIT=source, RELEASE_VERSION="0.2.14",
                       RELEASE_MATRIX=release_matrix("darwin-arm64", "darwin-x64"), COMPANION_CALLS=str(calls))
            for title in ("Bind the gpu-runtime archive to its validated record", "Bind the RmlUi SDK archive to its validated record"):
                subprocess.run(["bash", "-c", step_script("sdk-release.yml", title)],
                               cwd=repo, env=env, check=True, capture_output=True)
            commands = [json.loads(line) for line in calls.read_text().splitlines()]
            expected = ["darwin-arm64", "darwin-x64"] + (["darwin-universal"] if universal else [])
            runtime = [row[row.index("--platform") + 1] for row in commands if "--platform" in row]
            rmlui = [row[row.index("--archive") + 1] for row in commands if "--archive" in row]
            self.assertEqual(runtime, expected)
            self.assertEqual(rmlui, [str(temp / "gpu" / target / f"vellum-rmlui-sdk-0.2.14-{target}.tar.gz") for target in expected])

    def test_universal_slice_validation_covers_non_sdk_images(self):
        archive_path = self.root / "universal.tar.gz"
        archive(archive_path, {"lib/provider.dylib": b"\xcf\xfa\xed\xfe universal"})
        completed = mock.Mock(returncode=0, stdout="arm64 x86_64\n")
        with mock.patch.object(installed_validator.shutil, "which", return_value="lipo"), \
             mock.patch.object(installed_validator.subprocess, "run", return_value=completed) as run:
            installed_validator.verify_universal_slices(archive_path, "darwin-universal")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][0], "lipo")

    def test_universal_profile_contract_is_explicit(self):
        self.assertEqual(profiles.PROFILES["darwin-universal"], profiles.NATIVE_APPLICATION)
        self.assertIs(matrix.APPLICATION_PROFILES["darwin-universal"], True)
        self.assertEqual(install_core.TARGET_CAPABILITIES["darwin-universal"],
                         frozenset({"gpu_renderer", "native_application"}))

    def test_universal_checksums_cover_exact_published_sdk_assets(self):
        platforms = ["darwin-arm64", "darwin-x64"]
        trusted = self.root / "trusted"
        trusted.mkdir()
        for name in matrix.INSTALLERS:
            (trusted / name).write_bytes(name.encode())
        for platform in [*platforms, "darwin-universal"]:
            directory = self.root / "gpu" / platform
            directory.mkdir(parents=True)
            for name in matrix.sdk_assets("1.2.3", platform):
                (directory / name).write_bytes(name.encode())
        matrix.write_checksums(self.root, "1.2.3", platforms)
        checksums = (trusted / "SHA256SUMS").read_text()
        for name in matrix.sdk_assets("1.2.3", "darwin-universal"):
            self.assertIn(matrix.checksum_line(self.root / "gpu/darwin-universal" / name), checksums)
        self.assertNotIn("vellum-gpu-runtime-1.2.3-darwin-universal", checksums)

    def test_universal_sdk_assets_include_provider_symbols(self):
        self.assertEqual(matrix.sdk_assets("1.2.3", "darwin-universal"), (
            "vellum-sdk-1.2.3-darwin-universal.tar.gz",
            "vellum-sdk-1.2.3-darwin-universal-provider.dSYM.zip",
        ))

    def native_payload(self, target):
        import build_sdk_artifact as builder
        cpu = target.split("-")[1]
        files = {
            "sdk/lib/libvellum-gpu.dylib": b"\xcf\xfa\xed\xfe" + cpu.encode(),
            "sdk/lib/libconsumer.a": b"!<arch>\n" + cpu.encode(),
            "sdk/include/application.h": b"application API",
            "sdk/lib/cmake/Vellum/VellumConfig.cmake":
                f'set(_vellum_package_architectures "{"arm64" if cpu == "arm64" else "x86_64"}")\n'.encode(),
            "node/bin/node": b"\xcf\xfa\xed\xfe node" + cpu.encode(),
            "node/LICENSE": b"Node license " * 20,
        }
        root = f"ui/node_modules/@esbuild/darwin-{cpu}/"
        package = {"name": "@esbuild/darwin-" + cpu, "cpu": [cpu], "os": ["darwin"],
                   "version": "0.24.0", "description": "The macOS ARM 64-bit binary for esbuild, a JavaScript bundler."
                   if cpu == "arm64" else "The macOS 64-bit binary for esbuild, a JavaScript bundler."}
        files[root + "package.json"] = json.dumps(package).encode()
        files[root + "README.md"] = cpu.encode()
        files[root + "bin/esbuild"] = b"\xcf\xfa\xed\xfe esbuild" + cpu.encode()
        typescript = f"ui/node_modules/@typescript/typescript-darwin-{cpu}/"
        files[typescript + "package.json"] = json.dumps({
            "name": "@typescript/typescript-darwin-" + cpu, "cpu": [cpu], "os": ["darwin"], "version": "7.0.2",
            "description": "TypeScript is a language for application scale JavaScript development"}).encode()
        files[typescript + "README.md"] = cpu.encode()
        files[typescript + "lib/lib.d.ts"] = b"declare const shared: number;"
        files[typescript + "lib/tsc"] = b"\xcf\xfa\xed\xfe tsc" + cpu.encode()
        files["ui/node_modules/.package-lock.json"] = json.dumps({"lockfileVersion": 3, "packages": {
            "node_modules/@esbuild/darwin-" + cpu: {"version": "0.24.0", "cpu": [cpu], "os": ["darwin"]},
            "node_modules/@typescript/typescript-darwin-" + cpu: {"version": "7.0.2", "cpu": [cpu], "os": ["darwin"]},
            "node_modules/esbuild": {"version": "0.24.0"}}}).encode()
        files["node/provenance.json"] = json.dumps({
            "schema": "vellum.node-runtime-provenance.v1", "name": "Node.js", "version": "20.19.0",
            "target": target, "source_url": f"https://nodejs.org/dist/v20.19.0/node-{target}.tar.gz",
            "distribution_sha256": "a" * 64, "binary_sha256": hashlib.sha256(files["node/bin/node"]).hexdigest(),
            "license_file": "LICENSE", "license_sha256": hashlib.sha256(files["node/LICENSE"]).hexdigest(),
        }).encode()
        payload = self.root / target
        payload.mkdir(exist_ok=True)
        for name, data in files.items():
            path = payload / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o644)
        files["metadata.json"] = json.dumps({
            "schema": builder.METADATA_SCHEMA, "target": target, "source_commit": "b" * 40,
            "source_tree_clean": True, "framework_version": "1.2.3", "cli_version": "1.2.3", "cli_api": 1,
            "capabilities": {"gpu_renderer": True, "targets": {"macos": {"commands": {
                name: True for name in matrix.NATIVE_RELEASE_COMMANDS}}}},
            "files": builder.payload_files(payload),
        }).encode()
        return files

    def test_application_legs_reconcile_target_manifests_and_npm_packages(self):
        self.write_inputs(self.native_payload("darwin-arm64"), self.native_payload("darwin-x64"))
        with mock.patch.dict(os.environ, self.env):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")
        files, _ = assembler.read_archive(self.out / "vellum-sdk-1.2.3-darwin-universal.tar.gz")
        metadata = json.loads(files["metadata.json"][0])
        self.assertEqual(metadata["target"], "darwin-universal")
        self.assertEqual(metadata["files"], [assembler.payload_record(name, *files[name])
                         for name in sorted(files) if name != "metadata.json"])
        self.assertTrue(install_core.validate_node_runtime(
            {name: data for name, (data, _) in files.items()},
            {row["path"]: row for row in metadata["files"]}, "darwin-universal"))
        for cpu in ("arm64", "x64"):
            for path in (f"@esbuild/darwin-{cpu}/bin/esbuild", f"@typescript/typescript-darwin-{cpu}/lib/tsc"):
                data = files["ui/node_modules/" + path][0]
                self.assertIn(b"arm64", data)
                self.assertIn(b"x64", data)
            package = json.loads(files[f"ui/node_modules/@typescript/typescript-darwin-{cpu}/package.json"][0])
            self.assertEqual(package["cpu"], [cpu])
        self.assertEqual(files["sdk/lib/cmake/Vellum/VellumConfig.cmake"][0],
                         b'set(_vellum_package_architectures "arm64;x86_64")\n')
        lock = json.loads(files["ui/node_modules/.package-lock.json"][0])["packages"]
        self.assertEqual({name for name in lock if "darwin" in name}, {
            f"node_modules/{stem}{cpu}" for stem in ("@esbuild/darwin-", "@typescript/typescript-darwin-")
            for cpu in ("arm64", "x64")})

    def test_a_package_config_for_the_wrong_architecture_is_refused(self):
        arm, intel = self.native_payload("darwin-arm64"), self.native_payload("darwin-x64")
        name = "sdk/lib/cmake/Vellum/VellumConfig.cmake"
        with self.assertRaisesRegex(ValueError, "does not declare exactly x86_64"):
            assembler.reconcile_package_config({name: (arm[name], 0o644)}, {name: (arm[name], 0o644)})

    def test_an_unexpected_npm_package_difference_is_refused(self):
        root = "ui/node_modules/@typescript/typescript-darwin-x64/"
        package = json.loads(self.native_payload("darwin-x64")[root + "package.json"])
        for name, data, message in (
                ("lib/lib.d.ts", b"declare const other: number;", "file differs between architectures"),
                ("lib/extra.d.ts", b"", "incomplete typescript package"),
                ("package.json", json.dumps({**package, "version": "7.0.3"}).encode(), "versions or metadata differ"),
                ("package.json", json.dumps({**package, "cpu": ["arm64"]}).encode(), "architecture differs")):
            with self.subTest(name=name, message=message):
                arm, intel = [{key: (value, 0o644) for key, value in self.native_payload(target).items()}
                              for target in ("darwin-arm64", "darwin-x64")]
                intel[root + name] = (data, 0o644)
                with self.assertRaisesRegex(ValueError, message):
                    assembler.reconcile_npm_binaries(arm, intel, set(), set())

    def test_profile_differing_payload_is_refused(self):
        arm, intel = self.native_payload("darwin-arm64"), self.native_payload("darwin-x64")
        value = json.loads(intel["metadata.json"])
        for name in value["capabilities"]["targets"]["macos"]["commands"]:
            value["capabilities"]["targets"]["macos"]["commands"][name] = False
        intel["metadata.json"] = json.dumps(value).encode()
        self.write_inputs(arm, intel)
        with self.assertRaisesRegex(ValueError, "matching native-application profiles"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")

    def test_build_legs_select_the_same_application_profile(self):
        import build_sdk_artifact as builder
        for target in ("darwin-arm64", "darwin-x64"):
            self.assertEqual(profiles.universal_leg_profile(target), profiles.NATIVE_APPLICATION)
            args = builder.parser().parse_args(["--universal-application-leg", "--target", target,
                                                "--skia-archive", str(self.root / "skia.tar.gz")])
            with mock.patch.object(builder, "source_identity", return_value=("b" * 40, True)), \
                 mock.patch.object(builder, "verify_cli_identity"), \
                 mock.patch.object(builder, "universal_leg_profile", side_effect=RuntimeError("selected native profile")) as select:
                with self.assertRaisesRegex(RuntimeError, "selected native profile"):
                    builder.build(args)
                select.assert_called_once_with(target)
        with self.assertRaises(profiles.ArtifactError):
            profiles.universal_leg_profile("linux-x64")

    def test_unknown_nonbinary_difference_still_fails(self):
        self.write_inputs({"include/a.h": b"arm"}, {"include/a.h": b"intel"})
        with self.assertRaisesRegex(ValueError, "non-Mach-O file differs"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")

    TARGETS = "sdk/lib/cmake/Vellum/VellumTargets.cmake"

    def join_exports(self, arm: bytes, intel: bytes, name: str = TARGETS) -> bytes:
        self.write_inputs({name: arm}, {name: intel})
        assembler.assemble(self.arm, self.intel, self.out, "1.2.3")
        return assembler.read_archive(self.out / "vellum-sdk-1.2.3-darwin-universal.tar.gz")[0][name][0]

    def test_legs_built_by_different_cmake_versions_keep_the_older_policy_ceiling(self):
        exports = "cmake_policy(PUSH)\ncmake_policy(VERSION {})\nadd_library(Vellum::gpu SHARED IMPORTED)\n"
        # The first two are the lines the fleet's builder (CMake 4.1) and
        # GitHub's Intel runner (4.2) write.
        for arm, intel, kept in (("3.0.0...4.1", "3.0.0...4.2", "3.0.0...4.1"),
                                 ("2.8.12...4.1", "2.8.12...4.2", "2.8.12...4.1"),
                                 ("3.0.0...4.3", "3.0.0...4.2", "3.0.0...4.2"),
                                 ("3.0.0...4.10", "3.0.0...4.9", "3.0.0...4.9"),
                                 ("3.0.0...4.2", "3.0.0...4.2", "3.0.0...4.2")):
            with self.subTest(arm=arm, intel=intel):
                self.assertEqual(self.join_exports(exports.format(arm).encode(), exports.format(intel).encode()),
                                 exports.format(kept).encode())

    def test_any_other_exported_targets_difference_is_refused(self):
        arm_line = b"cmake_policy(VERSION 3.0.0...4.1)\n"
        intel_line = b"cmake_policy(VERSION 3.0.0...4.2)\n"
        for label, arm, intel, name in (
                ("a second line", arm_line + b"set(a 1)\n", intel_line + b"set(a 2)\n", self.TARGETS),
                ("the policy floor", arm_line, b"cmake_policy(VERSION 3.5.0...4.2)\n", self.TARGETS),
                ("two ranges", arm_line * 2, intel_line * 2, self.TARGETS),
                ("no range", arm_line, b"\n", self.TARGETS),
                ("an unparsed range", arm_line, b"cmake_policy(VERSION 3.0.0...4.x)\n", self.TARGETS),
                ("trailing text", arm_line, intel_line.replace(b")\n", b") # note\n"), self.TARGETS),
                ("not a targets file", arm_line, intel_line, "sdk/lib/cmake/Vellum/VellumConfig.cmake"),
                ("outside the SDK", arm_line, intel_line, "ui/VellumTargets.cmake")):
            with self.subTest(label), self.assertRaisesRegex(ValueError, "non-Mach-O file differs between slices"):
                self.join_exports(arm, intel, name)

    @unittest.skipUnless(shutil.which("clang") and shutil.which("lipo") and shutil.which("ar"), "requires Apple object tools")
    def test_real_object_and_static_archive_have_both_slices(self):
        source = self.root / "proof.c"
        source.write_text("int vellum_universal_proof(void) { return 7; }\n")
        payloads = []
        for cpu in ("arm64", "x86_64"):
            obj = self.root / (cpu + ".o")
            lib = self.root / (cpu + ".a")
            subprocess.run(["clang", "-arch", cpu, "-c", str(source), "-o", str(obj)], check=True)
            subprocess.run(["ar", "rcs", str(lib), str(obj)], check=True)
            payloads.append({"sdk/lib/proof.a": lib.read_bytes(), "node/bin/proof.o": obj.read_bytes()})
        self.write_inputs(*payloads)
        assembler.assemble(self.arm, self.intel, self.out, "1.2.3")
        output = self.out / "vellum-sdk-1.2.3-darwin-universal.tar.gz"
        installed_validator.verify_universal_slices(output, "darwin-universal")
        for name, (data, _) in assembler.read_archive(output)[0].items():
            image = self.root / Path(name).name
            image.write_bytes(data)
            self.assertEqual(set(subprocess.check_output(["lipo", "-archs", str(image)], text=True).split()),
                             {"arm64", "x86_64"})
        archive(output, {"sdk/lib/proof.a": payloads[0]["sdk/lib/proof.a"]})
        with self.assertRaisesRegex(installed_validator.ValidationError, "lacks arm64 and x86_64"):
            installed_validator.verify_universal_slices(output, "darwin-universal")

    def test_workflow_builds_and_validates_before_publication(self):
        root = Path(__file__).resolve().parents[1]
        source = load_workflow_strict((root / ".github/workflows/gpu-macos.yml").read_text())["jobs"]
        for name in ("gpu-macos-arm64", "sdk-intel-release"):
            steps = source[name]["steps"]
            build = next(step for step in steps if step.get("name") == "Build matching universal application payload")
            self.assertIn("universal", build["run"])
            self.assertTrue(any("universal-leg/" in str(step.get("with", {}).get("path", "")) for step in steps))
        self.assertIn("--universal-application-leg", next(step["run"] for step in source["gpu-macos-arm64"]["steps"]
                      if step.get("name") == "Build matching universal application payload"))
        release = load_workflow_strict((root / ".github/workflows/sdk-release.yml").read_text())["jobs"]
        job = release["validate-universal-sdk"]
        self.assertIn("macos-15", job["runs-on"])
        run = next(step["run"] for step in job["steps"] if step.get("name") == "Assemble and validate universal SDK")
        for token in ("--release-root", "--source-commit", "--validated", "verify-sdk", "/universal-leg"):
            self.assertIn(token, run)
        self.assertIn("validate-universal-sdk", release["finalize-sdk-release"]["needs"])
        finalize = "\n".join(step.get("run", "") for step in release["finalize-sdk-release"]["steps"])
        self.assertIn('verify_sdk(root, os.environ["RELEASE_VERSION"], "darwin-universal"', finalize)
        self.assertNotIn("assemble_universal_sdk.py", finalize)

    def test_the_universal_payload_bundles_the_node_version_the_notice_names(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/gpu-macos.yml").read_text(encoding="utf-8")
        bundled = re.findall(r"^          version=(20\.\d+\.\d+)$", workflow, re.MULTILINE)
        recorded = re.findall(r"'name': 'Node\.js', 'version': '([^']+)'", workflow)
        notice = (Path(__file__).resolve().parents[1] / "NOTICE.md").read_text(encoding="utf-8")
        section = notice.partition("## Node.js runtime\n")[2].partition("\n## ")[0]
        self.assertEqual(len(bundled), 1)
        self.assertEqual({*bundled, *recorded}, set(re.findall(r"\b20\.\d+\.\d+\b", section)))

    def test_release_validation_produces_independent_receipts_and_checks_them(self):
        import verify_sdk_artifact
        gpu = self.root / "gpu/darwin-universal"
        gpu.mkdir(parents=True)
        trusted = self.root / "trusted"
        trusted.mkdir()
        for name in matrix.INSTALLERS:
            (trusted / name).write_text(name)
        for name in matrix.sdk_assets("1.2.3", "darwin-universal"):
            (gpu / name).write_bytes(b"archive")
        (self.root / "pulp-view-audio-archive.json").write_text("{}")
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if command[1].endswith("build_sterile_acceptance_bundle.py"):
                archive(Path(command[command.index("--output") + 1]), {
                    "vellum-sterile-acceptance/validate_installed_sdk.py": b"validator"})
            else:
                self.assertIn("--require-gpu-claims", command)
                self.assertIn("--forbid-path", command)
                self.assertIn("--runner-search-root", command)
                self.assertIn("--view-audio-archive", command)
                Path(command[command.index("--output") + 1]).write_text('{"installed": true}')

        with mock.patch.object(assembler, "stage_view_audio") as stage, \
             mock.patch.object(verify_sdk_artifact, "verify", return_value={"sha256": "a" * 64}) as verify, \
             mock.patch.object(matrix, "assess_sdk") as assess, \
             mock.patch.object(matrix, "validate_provider_sidecar", return_value={"debug": True}) as debug, \
             mock.patch.object(assembler.subprocess, "run", side_effect=run), \
             mock.patch.object(matrix, "verify_sdk") as final:
            assembler.validate_release(self.root, "1.2.3", "b" * 40)
        verify.assert_called_once_with(gpu / matrix.sdk_assets("1.2.3", "darwin-universal")[0], gpu / "SHA256SUMS")
        stage.assert_called_once_with(self.root)
        assess.assert_called_once()
        debug.assert_called_once()
        final.assert_called_once_with(self.root, "1.2.3", "darwin-universal", "b" * 40)
        self.assertEqual(len(calls), 2)
        receipts = matrix.trusted_leg(self.root, "darwin-universal")
        self.assertEqual(json.loads((receipts / matrix.RECEIPTS[0][0]).read_text()), {"sha256": "a" * 64})
        self.assertEqual(json.loads((receipts / matrix.RECEIPTS[1][0]).read_text()), {"installed": True})
        self.assertEqual(json.loads((receipts / "trusted-provider-debug.json").read_text()), {"debug": True})

    def test_provider_sidecar_merges_dwarf_and_keeps_bundle_layout(self):
        from zipfile import ZipFile, ZipInfo
        dwarf = "Contents/Resources/DWARF/libvellum-skia-dawn-provider.dylib"
        inputs = []
        for target in ("darwin-arm64", "darwin-x64"):
            path = self.root / f"vellum-sdk-1.2.3-{target}-provider.dSYM.zip"
            with ZipFile(path, "w") as bundle:
                for name, data in {"Contents/Info.plist": b"com.apple.xcode.dsym." + path.name.removesuffix(".dSYM.zip").encode(),
                                   dwarf: b"\xcf\xfa\xed\xfe" + target.encode()}.items():
                    info = ZipInfo(path.name.removesuffix(".zip") + "/" + name)
                    info.external_attr = (stat.S_IFREG | 0o644) << 16
                    bundle.writestr(info, data)
            inputs.append(path)
        output = self.root / "vellum-sdk-1.2.3-darwin-universal-provider.dSYM.zip"
        with mock.patch.dict(os.environ, self.env):
            assembler.combine_sidecar(*inputs, output)
        with ZipFile(output) as bundle:
            data = bundle.read(output.name.removesuffix(".zip") + "/" + dwarf)
            self.assertIn(b"darwin-arm64", data)
            self.assertIn(b"darwin-x64", data)
            self.assertEqual(bundle.read(output.name.removesuffix(".zip") + "/Contents/Info.plist"),
                             b"com.apple.xcode.dsym.vellum-sdk-1.2.3-darwin-universal-provider")
            self.assertEqual(len(bundle.namelist()), 2)

    def test_universal_node_rejects_changed_binary_and_source_version(self):
        self.write_inputs(self.native_payload("darwin-arm64"), self.native_payload("darwin-x64"))
        with mock.patch.dict(os.environ, self.env):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")
        files, _ = assembler.read_archive(self.out / "vellum-sdk-1.2.3-darwin-universal.tar.gz")
        contents = {name: data for name, (data, _) in files.items()}
        records = {row["path"]: row for row in json.loads(contents["metadata.json"])["files"]}
        original = json.loads(contents["node/provenance.json"])
        for mutation in ("digest", "version", "target", "source"):
            value = json.loads(json.dumps(original))
            if mutation == "digest":
                value["binary_sha256"] = "0" * 64
            elif mutation == "version":
                value["sources"]["darwin-x64"]["version"] = "20.18.0"
            elif mutation == "target":
                value["sources"]["darwin-x64"]["target"] = "linux-x64"
            else:
                del value["sources"]["darwin-x64"]
            contents["node/provenance.json"] = json.dumps(value).encode()
            with self.subTest(mutation=mutation), self.assertRaises(install_core.InstallError):
                install_core.validate_node_runtime(contents, records, "darwin-universal")

    def test_finalizer_retry_uses_retained_universal_validation(self):
        pages = [{"artifacts": [{"name": f"vellum-universal-sdk-attempt-{attempt}", "expired": expired}
                                for attempt, expired in ((1, False), (2, False), (3, True), (5, False))]}]
        with mock.patch.object(matrix.subprocess, "check_output", return_value=json.dumps(pages).encode()), \
             mock.patch.object(matrix, "download_source") as download:
            matrix.download_universal(self.root, "Generous-Corp/vellum", 123, 4)
            download.assert_called_once_with(self.root, "Generous-Corp/vellum", 123,
                                             "vellum-universal-sdk-attempt-2", "darwin-universal", validated=False)
        with mock.patch.object(matrix.subprocess, "check_output", return_value=b'[{"artifacts": []}]'), \
             self.assertRaisesRegex(ValueError, "no retained universal SDK validation"):
            matrix.download_universal(self.root, "Generous-Corp/vellum", 123, 4)

    def test_view_audio_reuse_checks_the_release_pin_before_copying(self):
        import fetch_view_audio_archive
        source = self.root / "gpu/darwin-arm64/pulp-view-audio/libpulp-view-audio.a"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"pinned audio archive")
        descriptor = {"archive": {"sha256": assembler.digest(source)}}
        with mock.patch.object(fetch_view_audio_archive, "check_descriptor", return_value=(descriptor, "a" * 64)), \
             mock.patch.object(fetch_view_audio_archive, "fetch_receipt", return_value={"verified": True}):
            source.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "bytes differ from the release pin"):
                assembler.stage_view_audio(self.root)
            self.assertFalse((self.root / "pulp-view-audio").exists())
            source.write_bytes(b"pinned audio archive")
            assembler.stage_view_audio(self.root)
        self.assertEqual((self.root / "pulp-view-audio/libpulp-view-audio.a").read_bytes(), source.read_bytes())

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("clang", "lipo", "dsymutil", "dwarfdump")),
                         "requires Apple debug tools")
    def test_real_provider_dsym_matches_both_merged_uuids(self):
        from zipfile import ZipFile, ZipInfo
        source = self.root / "provider.c"
        source.write_text("int vellum_provider_proof(void) { return 9; }\n")
        archives, sidecars = [], []
        for cpu, target in (("arm64", "darwin-arm64"), ("x86_64", "darwin-x64")):
            prefix = self.root / target
            prefix.mkdir()
            obj = prefix / "provider.o"
            provider = prefix / "libvellum-skia-dawn-provider.dylib"
            subprocess.run(["clang", "-g", "-arch", cpu, "-c", str(source), "-o", str(obj)], check=True)
            subprocess.run(["clang", "-arch", cpu, "-dynamiclib", str(obj), "-o", str(provider)], check=True)
            dwarf = prefix / "provider.dwarf"
            subprocess.run(["dsymutil", "--flat", str(provider), "-o", str(dwarf)], check=True)
            sidecar = prefix / f"vellum-sdk-1.2.3-{target}-provider.dSYM.zip"
            with ZipFile(sidecar, "w") as bundle:
                for name, data in {"Contents/Info.plist": b"com.apple.xcode.dsym." + sidecar.name.removesuffix(".dSYM.zip").encode(),
                                   "Contents/Resources/DWARF/" + provider.name: dwarf.read_bytes()}.items():
                    info = ZipInfo(sidecar.name.removesuffix(".zip") + "/" + name)
                    info.external_attr = (stat.S_IFREG | 0o644) << 16
                    bundle.writestr(info, data)
            sidecars.append(sidecar)
            archive_path = prefix / "sdk.tar.gz"
            archive(archive_path, {"sdk/lib/" + provider.name: provider.read_bytes()})
            archives.append(archive_path)
        sdk = self.root / "vellum-sdk-1.2.3-darwin-universal.tar.gz"
        symbols = self.root / "vellum-sdk-1.2.3-darwin-universal-provider.dSYM.zip"
        assembler.combine_archive(*archives, sdk)
        assembler.combine_sidecar(*sidecars, symbols)
        receipt = matrix.validate_provider_sidecar(sdk, symbols)
        self.assertEqual(receipt["sdk_sha256"], assembler.digest(sdk))
        self.assertEqual(receipt["sha256"], assembler.digest(symbols))

    def test_attested_digest_mismatch_fails(self):
        self.write_inputs()
        record = self.root / "verification.json"
        record.write_text(json.dumps({"sha256": "0" * 64}))
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(ValueError, "attested digest mismatch"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3", record, record)


if __name__ == "__main__":
    unittest.main()
