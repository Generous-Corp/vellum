from __future__ import annotations

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import struct
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest


REPO = Path(__file__).resolve().parents[2]
BUILDER = REPO / "scripts/build_sdk_artifact.py"
VERIFIER = REPO / "scripts/verify_sdk_artifact.py"
VALIDATOR = REPO / "scripts/validate_installed_sdk.py"
INSTALLER = REPO / "scripts/install.sh"
CONSUMER = REPO / "apps/minimal-scene"


def current_version() -> str:
    """The framework version CMakeLists.txt declares, which a release bump moves."""
    text = (REPO / "CMakeLists.txt").read_text(encoding="utf-8")
    found = re.findall(r"^project\(vellum\s+VERSION\s+([0-9]+\.[0-9]+\.[0-9]+)\b", text, re.MULTILINE | re.IGNORECASE)
    if len(found) != 1:
        raise RuntimeError("CMakeLists.txt must declare exactly one project(vellum VERSION ...)")
    return found[0]


VERSION = current_version()
sys.path.insert(0, str(REPO / "scripts"))
import retired_release_tags  # noqa: E402

RETIRED_RELEASE_VERSIONS = {tag.removeprefix("v") for tag in retired_release_tags.load()}


@unittest.skipUnless(shutil.which("cmake") and (shutil.which("shasum") or shutil.which("sha256sum")), "CMake/checksum tools unavailable")
class SdkArtifactTests(unittest.TestCase):
    def test_runtime_image_manifest_accepts_raw_consumer_definitions(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/install_core.py"))
        images = {
            "provider": "lib/libvellum-skia-dawn-provider-a1b2c3d4.dylib",
            "canvas": "mirror/lib/libvellum-mirror-canvas-a1b2c3d4.dylib",
            "foundation": "mirror/lib/libvellum-mirror-foundation-a1b2c3d4.dylib",
            "state-core": "mirror/lib/libvellum-mirror-state-core-a1b2c3d4.dylib",
            "compile_definitions": ["VELLUM_RUNTIME_LOG_SHARED_STATE=1"],
        }
        self.assertEqual(module["runtime_images"](json.dumps(images).encode(), "darwin-arm64"), {
            name: images[name] for name in ("provider", "canvas", "foundation", "state-core")
        })

    def test_runtime_image_manifest_rejects_split_compile_definition(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/install_core.py"))
        images = {
            "provider": "lib/libvellum-skia-dawn-provider.dylib",
            "canvas": "mirror/lib/libvellum-mirror-canvas.dylib",
            "foundation": "mirror/lib/libvellum-mirror-foundation.dylib",
            "state-core": "mirror/lib/libvellum-mirror-state-core.dylib",
            "compile_definitions": ["ONE=1;TWO=2"],
        }
        with self.assertRaisesRegex(module["InstallError"], "invalid SDK runtime image paths"):
            module["runtime_images"](json.dumps(images).encode(), "darwin-arm64")

    def test_runtime_image_manifest_requires_the_shared_log_definition(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/install_core.py"))
        images = {
            "provider": "lib/libvellum-skia-dawn-provider.dylib",
            "canvas": "mirror/lib/libvellum-mirror-canvas.dylib",
            "foundation": "mirror/lib/libvellum-mirror-foundation.dylib",
            "state-core": "mirror/lib/libvellum-mirror-state-core.dylib",
        }
        # A manifest from before compile_definitions existed is still read.
        self.assertEqual(module["runtime_images"](json.dumps(images).encode(), "darwin-arm64"), images)
        for definitions in ([], ["UNRELATED=1"], ["VELLUM_RUNTIME_LOG_SHARED_STATE=0"],
                            # Anything beside the shared definition must be a
                            # supported literal too: CMake would evaluate these.
                            ["VELLUM_RUNTIME_LOG_SHARED_STATE=1", "$<$<CONFIG:Debug>:EXTRA=1>"],
                            ["VELLUM_RUNTIME_LOG_SHARED_STATE=1", "${CMAKE_COMMAND}"],
                            ["VELLUM_RUNTIME_LOG_SHARED_STATE=1", "OTHER=2"],
                            ["VELLUM_RUNTIME_LOG_SHARED_STATE=1", "VELLUM_RUNTIME_LOG_SHARED_STATE=1"],
                            [" VELLUM_RUNTIME_LOG_SHARED_STATE=1"]):
            with self.subTest(definitions=definitions):
                manifest = {**images, "compile_definitions": definitions}
                with self.assertRaisesRegex(module["InstallError"], "invalid SDK runtime image paths"):
                    module["runtime_images"](json.dumps(manifest).encode(), "darwin-arm64")

    def test_runtime_image_paths_follow_each_targets_layout(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/install_core.py"))
        layouts = {
            "linux-x64": ("lib/libvellum-skia-dawn-provider-a1b2c3d4.so", "mirror/lib/libvellum-mirror-{}-a1b2c3d4.so"),
            "windows-x64": ("bin/vellum-skia-dawn-provider-a1b2c3d4.dll", "mirror/bin/vellum-mirror-{}-a1b2c3d4.dll"),
            "darwin-arm64": ("lib/libvellum-skia-dawn-provider-a1b2c3d4.dylib",
                             "mirror/lib/libvellum-mirror-{}-a1b2c3d4.dylib"),
            "ios-device-arm64": ("lib/libvellum-skia-dawn-provider-a1b2c3d4.a",
                                 "mirror/lib/libvellum-mirror-{}-a1b2c3d4.a"),
        }
        manifests = {
            target: {"provider": provider, **{unit: units.format(unit)
                                              for unit in ("canvas", "foundation", "state-core")},
                     "compile_definitions": ["VELLUM_RUNTIME_LOG_SHARED_STATE=1"]}
            for target, (provider, units) in layouts.items()
        }
        manifests["ios-device-arm64"]["linkage"] = "static"
        for target, manifest in manifests.items():
            with self.subTest(target=target):
                images = {name: path for name, path in manifest.items() if name not in ("compile_definitions", "linkage")}
                self.assertEqual(module["runtime_images"](json.dumps(manifest).encode(), target), images)
            for other, foreign in manifests.items():
                if other != target:
                    with self.subTest(target=target, manifest=other), \
                            self.assertRaisesRegex(module["InstallError"], "invalid SDK runtime image paths"):
                        module["runtime_images"](json.dumps(foreign).encode(), target)
        # A Windows DLL is a RUNTIME artifact: one named under lib/ is where it is not.
        in_lib = {**manifests["windows-x64"], "canvas": "mirror/lib/vellum-mirror-canvas-a1b2c3d4.dll"}
        with self.assertRaisesRegex(module["InstallError"], "invalid SDK runtime image paths"):
            module["runtime_images"](json.dumps(in_lib).encode(), "windows-x64")

    def test_an_ios_manifest_declares_static_archives(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/install_core.py"))
        images = {"provider": "lib/libvellum-skia-dawn-provider-a1b2c3d4.a",
                  **{unit: f"mirror/lib/libvellum-mirror-{unit}-a1b2c3d4.a"
                     for unit in ("canvas", "foundation", "state-core")}}
        manifest = {**images, "linkage": "static",
                    "compile_definitions": ["VELLUM_RUNTIME_LOG_SHARED_STATE=1"]}

        def read(value, target):
            return module["runtime_images"](json.dumps(value).encode(), target)

        self.assertEqual(read(manifest, "ios-simulator-arm64"), images)
        undeclared = {name: value for name, value in manifest.items() if name != "linkage"}
        shared = {**manifest, "canvas": "mirror/lib/libvellum-mirror-canvas-a1b2c3d4.dylib"}
        for value in (undeclared, {**manifest, "linkage": "shared"}, shared):
            with self.assertRaisesRegex(module["InstallError"], "invalid SDK runtime image paths"):
                read(value, "ios-simulator-arm64")
        # Only the static layout has the field.
        darwin = {name: path.replace(".a", ".dylib") if name in images else path
                  for name, path in manifest.items()}
        with self.assertRaisesRegex(module["InstallError"], "invalid SDK runtime image paths"):
            read(darwin, "darwin-arm64")
        del darwin["linkage"]
        read(darwin, "darwin-arm64")

    def test_only_a_macos_sdk_may_omit_its_runtime_image_manifest(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/install_core.py"))
        self.assertEqual(module["runtime_images"](None, "darwin-arm64")["provider"],
                         "lib/libvellum-skia-dawn-provider.dylib")
        for target in ("linux-x64", "windows-x64", "android-arm64-v8a", "android-x86_64", "ios-device-arm64"):
            with self.subTest(target=target), \
                    self.assertRaisesRegex(module["InstallError"], "must carry its runtime image manifest"):
                module["runtime_images"](None, target)
        with self.assertRaisesRegex(module["InstallError"], "no runtime image layout"):
            module["runtime_images"](None, "freebsd-x64")
        # A CLI-only archive of any target declares no runtime images; a
        # manifest it does carry is still held to the target's layout.
        def declared(manifest, target):
            return module["declared_runtime_images"](manifest, target, gpu_renderer=False,
                                                     present=lambda path: True)
        for target in ("linux-x64", "windows-x64", "ios-device-arm64", "test"):
            with self.subTest(target=target):
                self.assertIsNone(declared(None, target))
        self.assertEqual(declared(None, "darwin-arm64")["provider"], "lib/libvellum-skia-dawn-provider.dylib")
        darwin = module["runtime_images"](None, "darwin-arm64")
        with self.assertRaisesRegex(module["InstallError"], "invalid SDK runtime image paths"):
            declared(json.dumps(darwin).encode(), "linux-x64")

    def test_each_target_claims_only_the_capabilities_it_provides(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/install_core.py"))
        refused = module["refused_target_capabilities"]

        def claims(gpu: bool, native: bool) -> dict[str, object]:
            return {"gpu_renderer": gpu, "targets": {"macos": {"commands": {
                name: native for name in ("build", "run", "test", "capture", "package")}}}}

        self.assertEqual(refused("darwin-arm64", claims(True, True)), [])
        for target in ("linux-x64", "linux-arm64", "windows-x64", "windows-arm64"):
            own = claims(True, False)
            own["targets"][target.partition("-")[0]] = claims(True, True)["targets"]["macos"]
            self.assertEqual(refused(target, own), [])
            self.assertEqual(refused("darwin-x64", own), ["native_application"])
        for target in ("darwin-x64", "ios-device-arm64", "ios-simulator-arm64", "android-x86_64"):
            with self.subTest(target=target):
                self.assertEqual(refused(target, claims(True, False)), [])
                self.assertEqual(refused(target, claims(True, True)), ["native_application"])
        self.assertEqual(refused("windows-arm64ec", claims(True, False)), ["gpu_renderer"])
        self.assertEqual(refused("wasm32", claims(True, False)), ["gpu_renderer"])
        self.assertEqual(refused("test", claims(False, False)), [])
        source = (REPO / "scripts/install_core.py").read_text(encoding="utf-8")
        self.assertIn('refused = refused_target_capabilities(metadata["target"], capabilities)', source)
        self.assertNotIn("currently darwin-arm64 only", source)

    def test_every_gpu_target_a_release_produces_may_claim_the_renderer(self) -> None:
        capabilities = runpy.run_path(str(REPO / "scripts/install_core.py"))["TARGET_CAPABILITIES"]
        profile = runpy.run_path(str(REPO / "scripts/sdk_target_profile.py"))
        workflow = (REPO / ".github/workflows/sdk-release.yml").read_text(encoding="utf-8")
        selected = set(re.findall(r'"platform": ?"([a-z0-9_-]+)"', workflow))
        self.assertLessEqual({"darwin-arm64", "darwin-x64", "android-x86_64", "ios-device-arm64"}, selected)
        produced = selected | set(profile["DESKTOP_RELEASE_LEGS"]) | {"darwin-universal"}
        self.assertLessEqual(produced, set(profile["PROFILES"]))
        missing = {target for target in produced if "gpu_renderer" not in capabilities.get(target, ())}
        self.assertEqual(missing, set())

    def test_installed_backend_inspection_does_not_write_bytecode(self) -> None:
        module = runpy.run_path(str(VALIDATOR))
        load_backend = module["load_installed_native_backend"]
        with tempfile.TemporaryDirectory() as temporary:
            library = Path(temporary)
            (library / "vellum_bytecode_probe.py").write_text(
                "VALUE = 'loaded without mutation'\n",
                encoding="utf-8",
            )
            (library / "vellum_native_backend.py").write_text(
                "from vellum_bytecode_probe import VALUE\n",
                encoding="utf-8",
            )
            try:
                backend = load_backend(library)
                self.assertEqual(backend.VALUE, "loaded without mutation")
                self.assertEqual(list(library.rglob("__pycache__")), [])
            finally:
                sys.modules.pop("vellum_bytecode_probe", None)

    def test_installed_browser_scenario_resolves_payload_from_prefix(self) -> None:
        module = runpy.run_path(str(VALIDATOR))
        validate_browser = module["validate_installed_phase3_browser"]
        validation_error = module["ValidationError"]
        calls: list[tuple[list[str], Path | None]] = []

        def fake_run(arguments: list[str], *, cwd: Path | None = None,
                     env: dict[str, str] | None = None) -> SimpleNamespace:
            calls.append((arguments, cwd))
            return SimpleNamespace(
                stdout=(
                    '{"changed":true,"target":"mapped-error"}\n'
                    '{"target":"title-input"}\n'
                )
            )

        original_run = validate_browser.__globals__["run"]
        validate_browser.__globals__["run"] = fake_run
        try:
            prefix = Path("/installed/vellum")
            root = Path("/sterile/work")
            self.assertTrue(validate_browser(prefix, root, {"PATH": "/usr/bin"}))
            arguments, cwd = calls.pop()
            self.assertEqual(cwd, root)
            self.assertIn(
                "/installed/vellum/lib/vellum/web",
                arguments,
            )
            self.assertIn(
                "/installed/vellum/lib/vellum/node/bin/node",
                arguments,
            )
            self.assertIn(
                "/installed/vellum/lib/vellum/ui/scripts/build-project.mjs",
                arguments,
            )

            validate_browser.__globals__["run"] = lambda *args, **kwargs: SimpleNamespace(
                stdout='{"changed":true,"target":"title-input"}\n'
            )
            with self.assertRaisesRegex(validation_error, "evidence is incomplete"):
                validate_browser(prefix, root, {"PATH": "/usr/bin"})
        finally:
            validate_browser.__globals__["run"] = original_run

    def test_payload_inventory_is_in_the_installers_canonical_order(self) -> None:
        module = runpy.run_path(str(BUILDER))
        with tempfile.TemporaryDirectory() as tmp:
            payload = Path(tmp)
            for relative in ("include/pulp/view/x.h", "include/pulp/view-audio/y.h", "include/pulp/viewer.h"):
                (payload / relative).parent.mkdir(parents=True, exist_ok=True)
                (payload / relative).write_text(relative)
            paths = [row["path"] for row in module["payload_files"](payload)]
        self.assertEqual(paths, sorted(paths))
        self.assertEqual(paths[0], "include/pulp/view-audio/y.h")

    def test_artifact_builder_rejects_cli_release_identity_drift(self) -> None:
        module = runpy.run_path(str(BUILDER))
        verify_cli_identity = module["verify_cli_identity"]
        artifact_error = module["ArtifactError"]
        verify_cli_identity(REPO)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shutil.copytree(REPO / "cli", root / "cli")
            cli = root / "cli/vellum_cli.py"
            source = cli.read_text(encoding="utf-8")
            cli.write_text(
                source.replace(
                    "CLI_VERSION = FRAMEWORK_VERSION",
                    'CLI_VERSION = "9.9.9"',
                    1,
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                artifact_error, "authoring CLI identity must be exactly"
            ):
                verify_cli_identity(root)

    def test_web_payload_and_node_are_exact_fail_closed_inputs(self) -> None:
        module = runpy.run_path(str(BUILDER))
        copy_web_payload = module["copy_web_payload"]
        artifact_error = module["ArtifactError"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "web"
            source.mkdir()
            names = (
                "vellum_web_core.js", "vellum_web_core.wasm", "index.html",
                "style.css", "vellum_host.js", "browser_component_adapter.cpp",
                "text_semantics.js",
                "check_wasm_no_engine.py",
            )
            records = {}
            for name in names:
                content = f"fixture:{name}\n".encode()
                if name.endswith(".wasm"):
                    content = b"\0asm\x01\0\0\0" + content
                (source / name).write_bytes(content)
                records[name] = {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
            commit = "a" * 40
            (source / "manifest.json").write_text(json.dumps({
                "schema": "vellum.web-payload.v1", "source_commit": commit,
                "compiler": "fixture", "backend": "fixture", "files": records,
            }), encoding="utf-8")
            destination = root / "copied"
            copy_web_payload(source, destination, commit)
            self.assertEqual((destination / "vellum_web_core.wasm").read_bytes(),
                             (source / "vellum_web_core.wasm").read_bytes())
            with self.assertRaisesRegex(artifact_error, "source commit"):
                copy_web_payload(source, root / "wrong-commit", "b" * 40)
            # A native file whose manifest record is correct is still refused.
            manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
            original = {name: (source / name).read_bytes() for name in names}
            native = {"elf": b"\x7fELF\x02\x01", "pe": b"MZ\x90\0", "library": b"!<arch>\n",
                      "mach-o": b"\xcf\xfa\xed\xfe", "universal": b"\xca\xfe\xba\xbe"}
            for name, kind, content, message in (
                    *(("vellum_web_core.wasm", kind, data, "native binary") for kind, data in native.items()),
                    ("vellum_web_core.js", "library", native["library"], "native binary"),
                    ("vellum_web_core.wasm", "text", b"not wasm", "not a WebAssembly module"),
                    ("vellum_web_core.wasm", "version", b"\0asm\x02\0\0\0", "not a WebAssembly module")):
                with self.subTest(name=name, kind=kind):
                    (source / name).write_bytes(content)
                    record = {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
                    (source / "manifest.json").write_text(json.dumps(
                        {**manifest, "files": {**records, name: record}}), encoding="utf-8")
                    with self.assertRaisesRegex(artifact_error, message):
                        copy_web_payload(source, root / f"native-{kind}-{name}", commit)
                    (source / name).write_bytes(original[name])
            (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (source / "lib").mkdir()
            (source / "lib/libskia.a").write_bytes(native["library"])
            with self.assertRaisesRegex(artifact_error, "more than regular files: lib"):
                copy_web_payload(source, root / "nested", commit)
            (source / "lib/libskia.a").unlink()
            (source / "lib").rmdir()
            (source / "vellum_web_core.wasm").write_bytes(b"tampered")
            with self.assertRaisesRegex(artifact_error, "hash or size mismatch"):
                copy_web_payload(source, root / "tampered", commit)

            missing_node = subprocess.run([
                sys.executable, str(BUILDER), "--output-dir", str(root / "output"),
                "--source-commit", subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=REPO, text=True
                ).strip(),
                "--allow-dirty", "--graphics", "off", "--web-payload", str(source),
            ], text=True, capture_output=True, check=False)
            self.assertNotEqual(missing_node.returncode, 0)
            self.assertIn("require an exact --node-binary", missing_node.stderr)

    def test_macho_uuid_rewrite_is_deterministic_and_fail_closed(self) -> None:
        module = runpy.run_path(str(BUILDER))
        rewrite = module["rewrite_macho_uuid"]
        artifact_error = module["ArtifactError"]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "host"
            command = struct.pack("<II", 0x1B, 24) + b"0123456789abcdef"
            header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0, 0, 0, 1, len(command), 0, 0)
            path.write_bytes(header + command + b"payload")
            identity = bytes(range(16))
            rewrite(path, identity)
            first = path.read_bytes()
            self.assertEqual(first[40:56], identity)
            rewrite(path, identity)
            self.assertEqual(path.read_bytes(), first)
            with self.assertRaises(artifact_error):
                rewrite(path, b"short")

    def test_optional_executables_are_normalized_only_when_installed(self) -> None:
        select = runpy.run_path(str(BUILDER))["executables_to_normalize"]
        with tempfile.TemporaryDirectory() as temporary:
            bin_dir = Path(temporary)
            names = [path.name for path in select(bin_dir)]
            required = ["vellum-app-host", "vellum-source-adapter", "vellum-design-emit", "vellum-design-tool",
                        "vellum-gpu-adapter-probe"]
            self.assertEqual(names, required)
            (bin_dir / "vellum-design-debug").write_bytes(b"")
            names = [path.name for path in select(bin_dir)]
            self.assertEqual(names, required + ["vellum-design-debug"])

    def test_macho_temp_root_normalization_makes_archives_equal(self) -> None:
        module = runpy.run_path(str(BUILDER))
        normalize = module["canonicalize_macho_temp_root"]
        write_archive = module["write_archive"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            first_payload = b"prefix/vellum-sdk-artifact-abc12345/build/path\0"
            second_payload = b"prefix/vellum-sdk-artifact-zyx98765/build/path\0"
            (first / "mirror.dylib").write_bytes(first_payload)
            (second / "mirror.dylib").write_bytes(second_payload)
            normalize(first / "mirror.dylib")
            normalize(second / "mirror.dylib")
            self.assertEqual((first / "mirror.dylib").read_bytes(),
                             (second / "mirror.dylib").read_bytes())
            self.assertEqual((first / "mirror.dylib").stat().st_size, len(first_payload))
            first_archive = root / "first.tar.gz"
            second_archive = root / "second.tar.gz"
            write_archive(first, first_archive)
            write_archive(second, second_archive)
            self.assertEqual(first_archive.read_bytes(), second_archive.read_bytes())

    def test_node_license_and_provenance_match_exact_runtime(self) -> None:
        module = runpy.run_path(str(BUILDER))
        validate = module["validate_node_inputs"]
        artifact_error = module["ArtifactError"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / "node"
            binary.write_bytes(b"exact node executable fixture\n")
            license_path = root / "LICENSE"
            license_path.write_text("Node.js license fixture\n" * 20, encoding="utf-8")
            provenance_path = root / "provenance.json"
            provenance = {
                "schema": "vellum.node-runtime-provenance.v1",
                "name": "Node.js",
                "version": "22.16.0",
                "target": "darwin-arm64",
                "source_url": "https://nodejs.org/dist/v22.16.0/node.tar.gz",
                "distribution_sha256": "a" * 64,
                "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                "license_file": "LICENSE",
                "license_sha256": hashlib.sha256(license_path.read_bytes()).hexdigest(),
            }
            provenance_path.write_text(json.dumps(provenance), encoding="utf-8")
            self.assertEqual(
                validate(binary, license_path, provenance_path,
                         version="v22.16.0", target="darwin-arm64"),
                provenance,
            )
            binary.write_bytes(b"different node executable\n")
            with self.assertRaisesRegex(artifact_error, "binary_sha256"):
                validate(binary, license_path, provenance_path,
                         version="v22.16.0", target="darwin-arm64")

    def test_native_backend_resolves_only_sdk_local_node(self) -> None:
        sys.path.insert(0, str(REPO / "cli"))
        try:
            module = runpy.run_path(str(REPO / "cli/vellum_native_backend.py"))
        finally:
            sys.path.pop(0)
        sdk_node = module["sdk_node"]
        backend_failure = module["BackendFailure"]
        with tempfile.TemporaryDirectory() as temporary:
            sdk = Path(temporary)
            with self.assertRaisesRegex(backend_failure, "exact Node runtime"):
                sdk_node(sdk)
            local_node = sdk / "node/bin/node"
            local_node.parent.mkdir(parents=True)
            local_node.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            local_node.chmod(0o755)
            self.assertEqual(sdk_node(sdk), local_node)

    def run_checked(
        self,
        arguments: list[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        completed = subprocess.run(
            arguments,
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        return completed

    def test_native_command_claims_require_every_composed_payload(self) -> None:
        derive_capabilities = runpy.run_path(str(BUILDER))["derive_capabilities"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = root / "payload"
            install_tree = root / "install"
            required_files = (
                "vellum_cli.py",
                "design-ir/bin/vellum-backend.js",
                "ui/package.json",
                "ui/package-lock.json",
                "ui/src/index.js",
                "ui/node_modules/esbuild/package.json",
                "ui/node_modules/@esbuild/darwin-arm64/package.json",
                "ui/node_modules/@esbuild/darwin-arm64/bin/esbuild",
                "ui/node_modules/typescript/package.json",
                "node/bin/node",
                "node/LICENSE",
                "node/provenance.json",
            )
            for relative in required_files:
                path = payload / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}\n", encoding="utf-8")
            package = install_tree / "lib/cmake/Vellum"
            package.mkdir(parents=True)
            (package / "VellumConfig.cmake").write_text(
                "add_library(Vellum::Gpu SHARED IMPORTED)\n"
                "add_library(Vellum::Authoring SHARED IMPORTED)\n", encoding="utf-8"
            )
            images = {
                "provider": "lib/libvellum-skia-dawn-provider-a1b2c3d4e5f6.dylib",
                "canvas": "mirror/lib/libvellum-mirror-canvas-a1b2c3d4e5f6.dylib",
                "foundation": "mirror/lib/libvellum-mirror-foundation-a1b2c3d4e5f6.dylib",
                "state-core": "mirror/lib/libvellum-mirror-state-core-a1b2c3d4e5f6.dylib",
            }
            manifest = install_tree / "share/vellum/runtime-images.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps(images), encoding="utf-8")
            for relative in (
                "bin/vellum-app-host",
                "lib/libvellum-authoring.dylib",
                "lib/libvellum-gpu.dylib",
                *images.values(),
            ):
                path = install_tree / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fixture\n")
            without_backend = derive_capabilities(payload, install_tree, "darwin-arm64")
            self.assertTrue(without_backend["gpu_renderer"])
            self.assertFalse(any(
                without_backend["commands"][command]
                for command in ("build", "run", "test", "capture", "package")
            ))
            (payload / "vellum_native_backend.py").write_text("# fixture\n", encoding="utf-8")
            without_capture_support = derive_capabilities(payload, install_tree, "darwin-arm64")
            self.assertFalse(any(
                without_capture_support["commands"][command]
                for command in ("build", "run", "test", "capture", "package")
            ))
            (payload / "vellum_png.py").write_text("# fixture\n", encoding="utf-8")
            (payload / "vellum_image_compare.py").write_text("# fixture\n", encoding="utf-8")
            (payload / "vellum_scenario.py").write_text("# fixture\n", encoding="utf-8")
            with_backend = derive_capabilities(payload, install_tree, "darwin-arm64")
            self.assertTrue(all(
                with_backend["commands"][command]
                for command in ("build", "run", "test", "capture", "package")
            ), "native capabilities require the identity-suffixed SDK images")
            authoring = with_backend["authoring"]
            self.assertTrue(authoring["text_input_v1"]["native_direct_text"])
            self.assertTrue(authoring["scenario_v1"]["input"])
            self.assertTrue(authoring["persistence"]["state_v1"])
            self.assertTrue(authoring["text_input_v1"]["ime_composition"])
            self.assertTrue(authoring["text_input_v1"]["caret_and_selection"])
            self.assertTrue(authoring["text_input_v1"]["accessibility_text"])
            self.assertFalse(authoring["text_input_v1"]["clipboard_editing"])
            self.assertFalse(authoring["persistence"]["migration_api"])
            (install_tree / images["state-core"]).unlink()
            without_state_core = derive_capabilities(payload, install_tree, "darwin-arm64")
            self.assertFalse(any(
                without_state_core["commands"][command]
                for command in ("build", "run", "test", "capture", "package")
            ))

    def test_reproducible_archive_installs_into_sterile_consumer(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outputs = [root / "first", root / "second"]
            current_head = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=REPO, text=True
            ).strip()
            wrong_commit = subprocess.run([
                sys.executable, str(BUILDER),
                "--output-dir", str(root / "wrong"),
                "--source-commit", "b" * 40,
                "--allow-dirty",
            ], text=True, capture_output=True, check=False)
            self.assertNotEqual(wrong_commit.returncode, 0)
            self.assertIn("must equal the checked-out Vellum HEAD", wrong_commit.stderr)
            evidence = []
            for output in outputs:
                completed = self.run_checked([
                    sys.executable, str(BUILDER),
                    "--output-dir", str(output),
                    "--source-commit", current_head,
                    "--allow-dirty",
                    "--target", "test-host",
                    "--graphics", "off",
                    "--json",
                ])
                evidence.append(json.loads(completed.stdout))
            self.assertEqual(evidence[0]["artifact_sha256"], evidence[1]["artifact_sha256"])
            first_archive = Path(evidence[0]["artifact_path"])
            first_sums = outputs[0] / "SHA256SUMS"

            verified = self.run_checked([
                sys.executable, str(VERIFIER),
                "--archive", str(first_archive),
                "--checksums", str(first_sums),
                "--json",
            ])
            verification = json.loads(verified.stdout)
            self.assertTrue(verification["ok"])
            self.assertEqual(verification["framework_version"], VERSION)
            self.assertEqual(verification["cli_version"], VERSION)
            self.assertTrue(verification["contamination_free"])
            self.assertEqual(verification["contamination_findings"], [])
            self.assertEqual(verification["claims"]["gpu_renderer"], False)
            self.assertEqual(verification["claims"]["commands"]["import"], True)
            self.assertEqual(verification["claims"]["commands"]["reimport"], True)
            for command in ("build", "run", "test", "capture", "package"):
                self.assertEqual(verification["claims"]["commands"][command], False)

            drifted_archive = root / "vellum-sdk-drifted-cli.tar.gz"
            with tarfile.open(first_archive, "r:gz") as source, tarfile.open(
                drifted_archive, "w:gz"
            ) as output:
                for member in source.getmembers():
                    file_object = source.extractfile(member) if member.isfile() else None
                    if member.name == "metadata.json":
                        drifted_metadata = json.load(file_object)
                        drifted_metadata["cli_version"] = "9.9.9"
                        content = (
                            json.dumps(drifted_metadata, indent=2, sort_keys=True) + "\n"
                        ).encode()
                        replacement = copy.copy(member)
                        replacement.size = len(content)
                        output.addfile(replacement, io.BytesIO(content))
                    else:
                        output.addfile(member, file_object)
            drifted_sums = root / "DRIFTED-SHA256SUMS"
            drifted_sums.write_text(
                f"{hashlib.sha256(drifted_archive.read_bytes()).hexdigest()}  "
                f"{drifted_archive.name}\n",
                encoding="utf-8",
            )
            drifted = subprocess.run([
                sys.executable, str(VERIFIER),
                "--archive", str(drifted_archive),
                "--checksums", str(drifted_sums), "--json",
            ], text=True, capture_output=True, check=False)
            self.assertNotEqual(drifted.returncode, 0)
            self.assertIn("CLI version does not match", drifted.stderr)

            forged_archive = root / "vellum-sdk-forged-claims.tar.gz"
            with tarfile.open(first_archive, "r:gz") as source, tarfile.open(forged_archive, "w:gz") as output:
                for member in source.getmembers():
                    file_object = source.extractfile(member) if member.isfile() else None
                    if member.name == "metadata.json":
                        forged_metadata = json.load(file_object)
                        forged_metadata["capabilities"]["commands"]["build"] = True
                        content = (json.dumps(forged_metadata, indent=2, sort_keys=True) + "\n").encode()
                        replacement = copy.copy(member)
                        replacement.size = len(content)
                        output.addfile(replacement, io.BytesIO(content))
                    else:
                        output.addfile(member, file_object)
            forged_sums = root / "FORGED-SHA256SUMS"
            forged_sums.write_text(
                f"{hashlib.sha256(forged_archive.read_bytes()).hexdigest()}  {forged_archive.name}\n",
                encoding="utf-8",
            )
            forged = subprocess.run([
                sys.executable, str(VERIFIER),
                "--archive", str(forged_archive),
                "--checksums", str(forged_sums), "--json",
            ], text=True, capture_output=True, check=False)
            self.assertNotEqual(forged.returncode, 0)
            self.assertIn("capability claims do not match", forged.stderr)

            validated = self.run_checked([
                sys.executable, str(VALIDATOR),
                "--archive", str(first_archive),
                "--checksums", str(first_sums),
                "--json",
            ])
            validation = json.loads(validated.stdout)
            self.assertTrue(validation["ok"])
            self.assertEqual(validation["cli_version"], VERSION)
            self.assertTrue(all(validation["checks"].values()))

            prefix = root / "prefix"
            installed = self.run_checked([
                "sh", str(INSTALLER), "--archive", str(first_archive),
                "--checksums", str(first_sums), "--install-dir", str(prefix),
            ])
            self.assertIn("Verified SHA-256", installed.stdout)
            install_manifest = json.loads(
                (prefix / "lib/vellum/install-manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(install_manifest["artifact_sha256"], verification["sha256"])
            self.assertEqual(install_manifest["source_commit"], current_head)
            self.assertTrue(install_manifest["verified"])
            if shutil.which("curl") and VERSION not in RETIRED_RELEASE_VERSIONS:
                release_dir = root / f"release/v{VERSION}"
                release_dir.mkdir(parents=True)
                shutil.copy2(first_archive, release_dir / first_archive.name)
                shutil.copy2(INSTALLER, release_dir / "install.sh")
                shutil.copy2(
                    REPO / "scripts/install_core.py",
                    release_dir / "install_core.py",
                )
                release_assets = (
                    release_dir / first_archive.name,
                    release_dir / "install.sh",
                    release_dir / "install_core.py",
                )
                (release_dir / "SHA256SUMS").write_text(
                    "".join(
                        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                        for path in sorted(release_assets, key=lambda item: item.name)
                    ),
                    encoding="utf-8",
                )
                release_prefix = root / "release-prefix"
                release_temporary = root / "release-temporary"
                release_temporary.mkdir()
                release_install = self.run_checked([
                    "sh", str(INSTALLER), "--version", VERSION,
                    "--target", "test-host",
                    "--release-base-url", (root / "release").as_uri(),
                    "--install-dir", str(release_prefix),
                ], env={**os.environ, "TMPDIR": str(release_temporary)})
                self.assertIn("Verified SHA-256", release_install.stdout)
                self.assertTrue((release_prefix / "lib/vellum/sdk/lib/cmake/Vellum/VellumConfig.cmake").is_file())
                self.assertEqual(list(release_temporary.iterdir()), [])
            shutil.copytree(CONSUMER, root / "consumer-source")
            consumer_build = root / "consumer-build"
            self.run_checked([
                "cmake", "-S", str(root / "consumer-source"), "-B", str(consumer_build),
                f"-DCMAKE_PREFIX_PATH={prefix / 'lib/vellum/sdk'}",
                "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE",
                "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE",
                "-DCMAKE_BUILD_TYPE=Release",
            ], cwd=root)
            self.run_checked(["cmake", "--build", str(consumer_build), "--parallel"], cwd=root)
            self.run_checked(["ctest", "--test-dir", str(consumer_build), "--output-on-failure"], cwd=root)

            package_dir = prefix / "lib/vellum/sdk/lib/cmake/Vellum"
            package_text = "\n".join(path.read_text(encoding="utf-8") for path in package_dir.glob("*.cmake"))
            self.assertNotIn(str(REPO), package_text)

            project = root / "project"
            created = self.run_checked([
                str(prefix / "bin/vellum"), "create", "Artifact Consumer",
                "--directory", str(project), "--json",
            ], cwd=root)
            self.assertEqual(json.loads(created.stdout)["status"], "created")
            lock = json.loads((project / "framework.lock").read_text(encoding="utf-8"))
            self.assertEqual(lock["framework"]["version"], VERSION)
            self.assertEqual(lock["framework"]["artifact"], {
                "verified": True,
                "sha256": verification["sha256"],
                "target": "test-host",
                "sourceCommit": current_head,
            })
            doctor = self.run_checked([str(prefix / "bin/vellum"), "doctor", "--json"], cwd=project)
            doctor_payload = json.loads(doctor.stdout)
            sdk_check = next(item for item in doctor_payload["data"]["checks"] if item["name"] == "sdk-artifact")
            compatibility = next(item for item in doctor_payload["data"]["checks"] if item["name"] == "project-sdk-compatibility")
            self.assertTrue(sdk_check["available"])
            self.assertTrue(compatibility["available"])


if __name__ == "__main__":
    unittest.main()
