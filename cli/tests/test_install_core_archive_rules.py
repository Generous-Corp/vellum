"""Archive verification binds its digest, its runtime payload and its paths to the target."""

from __future__ import annotations

import hashlib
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
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_installer import (  # noqa: E402
    INSTALLER_CORE, _artifact_inventory, _build_verified_fixture, _normalize_fixture_member,
)
sys.path.pop(0)

FAT_MAGIC = b"\xca\xfe\xba\xbe"
SHARED_LOG = "VELLUM_RUNTIME_LOG_SHARED_STATE=1"
LAYOUTS = {
    "linux-x64": ("lib/libvellum-skia-dawn-provider-a1b2.so", "mirror/lib/libvellum-mirror-{}-a1b2.so"),
    "android-arm64-v8a": ("lib/libvellum-skia-dawn-provider-a1b2.so", "mirror/lib/libvellum-mirror-{}-a1b2.so"),
    "android-x86_64": ("lib/libvellum-skia-dawn-provider-a1b2.so", "mirror/lib/libvellum-mirror-{}-a1b2.so"),
    "windows-x64": ("bin/vellum-skia-dawn-provider-a1b2.dll", "mirror/bin/vellum-mirror-{}-a1b2.dll"),
    "windows-arm64": ("bin/vellum-skia-dawn-provider-a1b2.dll", "mirror/bin/vellum-mirror-{}-a1b2.dll"),
    "ios-device-arm64": ("lib/libvellum-skia-dawn-provider-a1b2.a", "mirror/lib/libvellum-mirror-{}-a1b2.a"),
}
# A legacy layout, so the manifest rules tested for LAYOUTS do not hold for it.
UNIVERSAL = ("lib/libvellum-skia-dawn-provider-a1b2.dylib", "mirror/lib/libvellum-mirror-{}-a1b2.dylib")


def core() -> dict:
    return runpy.run_path(str(INSTALLER_CORE))


def pack(payload: Path, archive: Path, extra: dict[str, bytes] | None = None) -> str:
    """Write payload, and extra file members that never touch the disk, as the archive.

    The metadata inventory covers both. Returns the archive's SHA-256 and
    writes the checksum manifest beside it.
    """

    extra = extra or {}
    metadata = json.loads((payload / "metadata.json").read_text(encoding="utf-8"))
    rows = _artifact_inventory(payload) + [
        {"path": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "executable": False}
        for name, data in extra.items()
    ]
    metadata["files"] = sorted(rows, key=lambda row: row["path"])
    (payload / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    with tarfile.open(archive, "w:gz") as handle:
        for path in sorted(payload.iterdir()):
            handle.add(path, arcname=path.name, filter=_normalize_fixture_member)
        for name, data in extra.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            handle.addfile(info, io.BytesIO(data))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (archive.parent / f"{archive.name}.sums").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return digest


def fixture(root: Path, target: str, name: str = "fixture") -> tuple[Path, Path]:
    archive, _sums, _digest = _build_verified_fixture(root, fixture_name=name, target=target)
    return root / f"{name}-payload", archive


def sums(archive: Path) -> Path:
    return archive.parent / f"{archive.name}.sums"


def application_files(target: str) -> dict[str, bytes]:
    """The host, backend, UI package and Node.js of a Linux or Windows application SDK."""
    module = core()
    node = "node/bin/node" + (".exe" if target.startswith("windows-") else "")
    versions = {"dependencies": {"esbuild": "1.0.0"}, "devDependencies": {"typescript": "1.0.0"}}
    license_text = b"The complete license text of Node.js, in a fixture.\n" * 3
    provenance = {"schema": module["NODE_PROVENANCE_SCHEMA"], "name": "Node.js", "version": "20.20.2", "target": target,
                  "source_url": "https://nodejs.org/dist/", "distribution_sha256": "a" * 64,
                  "binary_sha256": hashlib.sha256(b"node\n").hexdigest(), "license_file": "LICENSE",
                  "license_sha256": hashlib.sha256(license_text).hexdigest()}
    return {
        **{f"sdk/{name}": b"image\n" for name in module["native_host_files"](target)},
        **dict.fromkeys(("vellum_native_backend.py", "vellum_scenario.py", "ui/src/index.js",
                         *module["esbuild_files"](target)), b"{}\n"),
        "ui/package.json": json.dumps(versions).encode(),
        "ui/package-lock.json": json.dumps({"packages": {"": versions}}).encode(),
        **{f"ui/node_modules/{name}/package.json": b'{"version": "1.0.0"}' for name in ("esbuild", "typescript")},
        node: b"node\n", "node/LICENSE": license_text, "node/provenance.json": json.dumps(provenance).encode(),
    }


def gpu_archive(root: Path, target: str, *, drop: str | None = None, manifest: bytes | None = None,
                with_manifest: bool = True, files: dict[str, bytes] | None = None,
                application: bool = False) -> Path:
    """A GPU + mirror archive of the target: CMake package, runtime manifest and images.

    With application it also holds what a Linux or Windows SDK's commands need.
    """
    payload, archive = fixture(root, target)
    provider, unit = LAYOUTS.get(target, UNIVERSAL)
    images = {"provider": provider, **{name: unit.format(name)
                                       for name in ("canvas", "foundation", "state-core")}}
    cmake = payload / "sdk/lib/cmake/Vellum"
    cmake.mkdir(parents=True)
    (cmake / "VellumConfig.cmake").write_text("# Vellum::Gpu\n", encoding="utf-8")
    if with_manifest:
        text = manifest if manifest is not None else json.dumps(
            {**images, **({"linkage": "static"} if target.startswith("ios-") else {}),
             "compile_definitions": [SHARED_LOG]}).encode()
        (payload / "sdk/share/vellum").mkdir(parents=True)
        (payload / "sdk/share/vellum/runtime-images.json").write_bytes(text)
    for name, relative in images.items():
        if name != drop:
            (payload / "sdk" / relative).parent.mkdir(parents=True, exist_ok=True)
            (payload / "sdk" / relative).write_bytes(b"!<arch>\n" if relative.endswith(".a") else b"image\n")
    metadata = json.loads((payload / "metadata.json").read_text(encoding="utf-8"))
    metadata["capabilities"].update(cmake_sdk=True, gpu_renderer=True)
    files = dict(files or {})
    if application:
        files |= application_files(target)
        contents = {path.relative_to(payload).as_posix(): path.read_bytes()
                    for path in payload.rglob("*") if path.is_file() and path.name != "metadata.json"} | files
        metadata["capabilities"] = core()["derived_capabilities"](
            contents, {name: {"sha256": hashlib.sha256(data).hexdigest()} for name, data in contents.items()}, target)
    (payload / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    for relative, data in files.items():
        (payload / relative).parent.mkdir(parents=True, exist_ok=True)
        (payload / relative).write_bytes(data)
        if relative.startswith("node/bin/"):
            (payload / relative).chmod(0o755)
    pack(payload, archive)
    return archive


class ChecksumAndInspectionReadOneSnapshot(unittest.TestCase):
    def hook_after_first_hash(self, module: dict, change) -> None:
        """Run change once, right after the archive is first hashed."""

        namespace = module["verify_archive_contract"].__globals__
        state = {"changed": False}

        def after(original):
            def hashed(*arguments):
                digest = original(*arguments)
                if not state["changed"]:
                    state["changed"] = True
                    change()
                return digest
            return hashed

        for name in ("sha256_file", "sha256_handle"):
            namespace[name] = after(namespace[name])

    def test_an_archive_replaced_after_its_checksum_is_not_inspected_in_its_place(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            linux_payload, archive = fixture(root, "linux-x64", "original")
            digest = pack(linux_payload, archive)
            _other_payload, replacement = fixture(root, "windows-x64", "replacement")
            module = core()
            self.hook_after_first_hash(module, lambda: os.replace(replacement, archive))
            result = module["verify_release_archive"](archive, sums(archive), expected_target="linux-x64")
            self.assertEqual((result["sha256"], result["target"]), (digest, "linux-x64"))

    def test_an_archive_rewritten_in_place_while_it_is_read_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload, archive = fixture(root, "linux-x64")
            pack(payload, archive)
            _other_payload, other = fixture(root, "windows-x64", "other")
            module = core()

            def rewrite() -> None:
                with archive.open("r+b") as stream:
                    stream.write(other.read_bytes())
                    stream.truncate()

            self.hook_after_first_hash(module, rewrite)
            with self.assertRaisesRegex(module["InstallError"], "changed while it was read"):
                module["verify_archive_contract"](archive, sums(archive))


class GpuMirrorArchivesCarryTheirRuntimePayload(unittest.TestCase):
    def verify(self, archive: Path) -> dict:
        module = core()
        return module["verify_archive_contract"](archive, sums(archive))

    def assert_refused(self, archive: Path, message: str) -> None:
        module = core()
        with self.assertRaisesRegex(module["InstallError"], message):
            module["verify_archive_contract"](archive, sums(archive))

    def test_a_complete_gpu_mirror_archive_verifies(self):
        for target in LAYOUTS:
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                result = self.verify(gpu_archive(Path(temporary), target))
                self.assertTrue(result["claims"]["gpu_renderer"])

    def test_an_ios_runtime_image_must_be_a_static_archive(self):
        _provider, unit = LAYOUTS["ios-device-arm64"]
        for content in (b"", b"\xcf\xfa\xed\xfe", b"!<thin>\n"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as temporary:
                archive = gpu_archive(Path(temporary), "ios-device-arm64",
                                      files={"sdk/" + unit.format("canvas"): content})
                self.assert_refused(archive, "is not a static archive")

    @unittest.skipUnless(shutil.which("lipo"), "lipo and clang for macOS")
    def test_a_universal_macos_sdk_may_hold_fat_archives(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "code.c").write_text("int vellum_gpu_version(void) { return 1; }\n")
            for arch in ("arm64", "x86_64"):
                subprocess.run(["xcrun", "clang", "-c", "-arch", arch, "-o", root / f"{arch}.o", root / "code.c"],
                               check=True)
                subprocess.run(["xcrun", "libtool", "-static", "-o", root / f"{arch}.a", root / f"{arch}.o"],
                               check=True, capture_output=True)
            subprocess.run(["xcrun", "lipo", "-create", root / "arm64.a", root / "x86_64.a",
                            "-output", root / "fat.a"], check=True)
            fat = (root / "fat.a").read_bytes()
            self.assertTrue(fat.startswith(FAT_MAGIC))
            files = {"sdk/lib/libvellum-gpu.a": fat}
            self.verify(gpu_archive(root, "darwin-universal", files=files))
            (root / "ios").mkdir()
            self.assert_refused(gpu_archive(root / "ios", "ios-device-arm64", files=files),
                                "is not a static archive")

    def test_a_gpu_claim_needs_the_runtime_image_manifest(self):
        for target in LAYOUTS:
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                archive = gpu_archive(Path(temporary), target, with_manifest=False)
                self.assert_refused(archive, f"a {target} SDK must carry its runtime image manifest")

    def test_a_gpu_claim_needs_the_provider_and_every_mirror_image(self):
        for target in LAYOUTS:
            for image in ("provider", "canvas", "foundation", "state-core"):
                with self.subTest(target=target, image=image), tempfile.TemporaryDirectory() as temporary:
                    archive = gpu_archive(Path(temporary), target, drop=image)
                    self.assert_refused(archive, "claims the GPU renderer without its runtime images")

    def test_only_the_legacy_layout_may_omit_the_shared_log_definition(self):
        for target, (provider, unit) in LAYOUTS.items():
            images = {"provider": provider, **{name: unit.format(name)
                                               for name in ("canvas", "foundation", "state-core")}}
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                archive = gpu_archive(Path(temporary), target, manifest=json.dumps(images).encode())
                self.assert_refused(archive, "invalid SDK runtime image paths")
        darwin = {"provider": "lib/libvellum-skia-dawn-provider.dylib",
                  **{name: f"mirror/lib/libvellum-mirror-{name}.dylib"
                     for name in ("canvas", "foundation", "state-core")}}
        self.assertEqual(core()["runtime_images"](json.dumps(darwin).encode(), "darwin-arm64"), darwin)

    def test_a_manifest_on_a_target_without_a_layout_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload, archive = fixture(root, "test")
            (payload / "sdk/share/vellum").mkdir(parents=True)
            (payload / "sdk/share/vellum/runtime-images.json").write_text("{}", encoding="utf-8")
            pack(payload, archive)
            self.assert_refused(archive, "target test has no runtime image layout")

    def test_a_manifest_that_repeats_a_key_is_refused(self):
        provider, unit = LAYOUTS["linux-x64"]
        text = ('{"provider": "' + provider + '", "provider": "lib/libvellum-skia-dawn-provider-ffff.so", '
                + ", ".join(f'"{name}": "{unit.format(name)}"' for name in ("canvas", "foundation", "state-core"))
                + f', "compile_definitions": ["{SHARED_LOG}"]}}')
        with tempfile.TemporaryDirectory() as temporary:
            archive = gpu_archive(Path(temporary), "linux-x64", manifest=text.encode())
            self.assert_refused(archive, "repeats the key provider")


class WindowsArchivesFollowWindowsPathRules(unittest.TestCase):
    INVALID = (
        "sdk/include/CON", "sdk/include/con.h", "sdk/include/nul.txt", "sdk/include/COM1.h",
        "sdk/include/lpt9", "sdk/include/COM¹.h", "sdk/include/conin$", "sdk/CON/x.h",
        "sdk/include/a:b.h", "sdk/inc:lude/x.h", "sdk/include/a<b.h", "sdk/include/a|b.h",
        "sdk/include/a?b.h", "sdk/include/a*b.h", 'sdk/include/a"b.h', "sdk/include/a\x01b.h",
        "sdk/include/trailing.", "sdk/include/trailing ", "sdk/dots./x.h", "sdk/space /x.h",
    )

    def verify(self, target: str, extra: dict[str, bytes]) -> dict:
        with tempfile.TemporaryDirectory() as temporary:
            payload, archive = fixture(Path(temporary), target)
            pack(payload, archive, extra)
            module = core()
            try:
                return module["verify_archive_contract"](archive, sums(archive))
            except module["InstallError"] as error:
                raise AssertionError(str(error)) from error

    def test_names_windows_cannot_create_are_refused(self):
        for name in self.INVALID:
            with self.subTest(name=name), \
                    self.assertRaisesRegex(AssertionError, "not a valid Windows path"):
                self.verify("windows-x64", {name: b"x\n"})

    def test_paths_that_are_one_path_on_windows_are_refused(self):
        for names in (("sdk/extra/Dir/a.h", "sdk/extra/dir/b.h"),
                      ("sdk/Include/x.h",),
                      ("sdk/extra/é/a.h", "sdk/extra/é/b.h")):
            with self.subTest(names=names), \
                    self.assertRaisesRegex(AssertionError, "name one Windows path"):
                self.verify("windows-x64", {name: b"x\n" for name in names})

    def test_the_windows_rules_apply_only_to_windows_targets(self):
        names = {"sdk/include/con.h": b"x\n", "sdk/include/trailing.": b"x\n",
                 "sdk/extra/Dir/a.h": b"x\n", "sdk/extra/dir/b.h": b"x\n"}
        self.assertEqual(self.verify("linux-x64", names)["target"], "linux-x64")
        self.assertEqual(self.verify("windows-x64", {"sdk/include/console.h": b"x\n",
                                                     "sdk/include/com10.h": b"x\n"})["target"], "windows-x64")


if __name__ == "__main__":
    unittest.main()
