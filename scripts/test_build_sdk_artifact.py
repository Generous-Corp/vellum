#!/usr/bin/env python3
"""The native SDK build carries the VellumRmlUi package and none of RmlUi's own files."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import inspect
import io
import importlib.util
import json
import os
import shutil
import stat
import struct
import subprocess
import tarfile
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import sdk_native_binaries  # noqa: E402

import build_sdk_artifact as builder  # noqa: E402
import sdk_installed_consumer as consumer  # noqa: E402
import sdk_target_profile as builder_profile  # noqa: E402
from install_core import extract_archive  # noqa: E402
from sdk_installed_consumer import ValidationError, validate_sdk_launcher  # noqa: E402


def touch(root: Path, relative: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(relative, encoding="utf-8")
    return path


class AndroidToolchainTests(unittest.TestCase):
    def test_debug_paths_name_neither_the_ndk_nor_the_temporary_directory(self):
        with tempfile.TemporaryDirectory() as text:
            root = Path(text).resolve()
            (root / "real").mkdir()
            (root / "link").symlink_to("real")
            flags = builder.deterministic_build_flags(
                "android-x86_64", root / "link", "/vellum-sdk-artifact", root / "ndk")["CMAKE_CXX_FLAGS"].split()
        for source, mapped in ((root / "link", "/vellum-sdk-artifact"),
                               (root / "real", "/vellum-sdk-artifact"), (root / "ndk", "/android-ndk")):
            for kind in ("file", "macro", "debug"):
                self.assertIn(f"-f{kind}-prefix-map={source}={mapped}", flags)

    def test_build_uses_the_selected_ndk_and_abi(self):
        class Configured(Exception):
            pass

        with tempfile.TemporaryDirectory() as temporary:
            ndk = Path(temporary) / "ndk"
            toolchain = touch(ndk, "build/cmake/android.toolchain.cmake")
            for abi in ("arm64-v8a", "x86_64"):
                args = builder.parser().parse_args([
                    "--output-dir", temporary, "--graphics", "off",
                    "--target", f"android-{abi}", "--android-ndk", str(ndk)])

                def configure_only(command):
                    self.assertIn(f"-DCMAKE_TOOLCHAIN_FILE={toolchain.resolve()}", command)
                    self.assertIn(f"-DANDROID_ABI={abi}", command)
                    self.assertIn("-DANDROID_PLATFORM=android-26", command)
                    raise Configured

                with mock.patch.object(builder, "source_identity", return_value=("a" * 40, True)), \
                     mock.patch.object(builder, "run", side_effect=configure_only):
                    with self.assertRaises(Configured):
                        builder.build(args)

    def test_missing_toolchain_and_unknown_abi_fail_before_configure(self):
        with tempfile.TemporaryDirectory() as temporary:
            for target, ndk in (("android-arm64-v8a", None),
                                ("android-x86_64", Path(temporary)),
                                ("android-mips", Path(temporary)),
                                ("linux-x64", Path(temporary))):
                with self.subTest(target=target, ndk=ndk):
                    argv = ["--output-dir", temporary, "--graphics", "off", "--target", target]
                    if ndk is not None:
                        argv += ["--android-ndk", str(ndk)]
                    args = builder.parser().parse_args(argv)
                    with mock.patch.object(builder, "source_identity", return_value=("a" * 40, True)), \
                         mock.patch.object(builder, "run") as run:
                        with self.assertRaises(builder.ArtifactError):
                            builder.build(args)
                        run.assert_not_called()


class SdkBuildEntryPointTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "checkout"
        self.run_dir = self.root / "runner temp"
        self.run_dir.mkdir()
        scripts = self.repo / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy2(SCRIPT_DIR / "build-sdk-artifact.sh", scripts)
        shutil.copy2(SCRIPT_DIR / "release_download.py", scripts)
        self.script = scripts / "build-sdk-artifact.sh"
        binary_dir = self.root / "node" / "bin"
        binary_dir.mkdir(parents=True)
        self.license = touch(binary_dir.parent, "LICENSE")
        self.node = binary_dir / "node"
        self.node.write_text("""#!/bin/sh
case "$2" in
  process.versions.node) echo 20.1.0 ;;
  process.platform) echo darwin ;;
  process.arch) echo arm64 ;;
  *process.execPath*) printf '%s\\n' "$NODE_FIXTURE_LICENSE" ;;
  *) exit 2 ;;
esac
""")
        curl = binary_dir / "curl"
        curl.write_text("#!/bin/bash\necho 200\nprintf '%s  node-v20.1.0-darwin-arm64.tar.gz\\n' \"$DIST_SHA\" > \"${@: -3:1}\"\n")
        self.node.chmod(0o755)
        curl.chmod(0o755)
        (scripts / "build_sdk_artifact.py").write_text("""
import json, os, sys
from pathlib import Path

args = dict(zip(sys.argv[1:-1:2], sys.argv[2:-1:2], strict=True))
assert sys.argv[-1] == "--json"
output = Path(args["--output-dir"])
if output.name == os.environ.get("FAILING_OUTPUT"):
    sys.exit(47)
print(json.dumps({
    "args": args,
    "deps": os.environ["VELLUM_MIRROR_DEPS_DIR"],
    "jobs": os.environ["CMAKE_BUILD_PARALLEL_LEVEL"],
    "provenance": json.loads(Path(args["--node-provenance"]).read_text()),
}))
""")
        self.env = {
            **os.environ,
            "PATH": f"{binary_dir}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_TEMP": str(self.run_dir),
            "NODE_FIXTURE_LICENSE": str(self.license),
            "DIST_SHA": "a" * 64,
            "VELLUM_SKIA_ARCHIVE": str(self.root / "skia archive.zip"),
            "VELLUM_MIRROR_DEPS_DIR": str(self.root / "mirror dependencies"),
            "VELLUM_BUILD_JOBS": "6",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "push",
        }

    def run_entry_point(self, single_build):
        return subprocess.run([str(self.script), single_build], cwd=self.root, env=self.env,
                              capture_output=True, text=True, timeout=20)

    def test_release_requires_the_early_node_checksums(self):
        self.env["GITHUB_REF"] = "refs/tags/dry-run/v0.2.18"
        self.assertNotEqual(self.run_entry_point("true").returncode, 0)
        (self.run_dir / "node-20.1.0.sums").write_text("b" * 64 + "  node-v20.1.0-darwin-arm64.tar.gz\n")
        self.assertEqual(self.run_entry_point("true").returncode, 0)
        self.assertEqual(json.loads((self.run_dir / "node-provenance.json").read_text())["distribution_sha256"], "b" * 64)

    def test_ci_entry_point_passes_exact_build_and_provenance_inputs(self):
        result = self.run_entry_point("true")
        self.assertEqual(result.returncode, 0, result.stderr)
        first = json.loads((self.run_dir / "sdk-first.json").read_text())
        self.assertEqual(first["args"], {
            "--skia-archive": self.env["VELLUM_SKIA_ARCHIVE"],
            "--web-payload": str(self.run_dir / "web-payload"),
            "--node-binary": str(self.node),
            "--node-license": str(self.license),
            "--node-provenance": str(self.run_dir / "node-provenance.json"),
            "--output-dir": str(self.run_dir / "sdk-first"),
        })
        self.assertEqual(first["deps"], self.env["VELLUM_MIRROR_DEPS_DIR"])
        self.assertEqual(first["jobs"], "6")
        self.assertEqual(first["provenance"], {
            "schema": "vellum.node-runtime-provenance.v1",
            "name": "Node.js",
            "version": "20.1.0",
            "target": "darwin-arm64",
            "source_url": "https://nodejs.org/dist/v20.1.0/node-v20.1.0-darwin-arm64.tar.gz",
            "distribution_sha256": self.env["DIST_SHA"],
            "binary_sha256": hashlib.sha256(self.node.read_bytes()).hexdigest(),
            "license_file": "LICENSE",
            "license_sha256": hashlib.sha256(self.license.read_bytes()).hexdigest(),
        })
        self.assertFalse((self.run_dir / "sdk-second.json").exists())

    def test_release_build_runs_twice_and_propagates_builder_failure(self):
        result = self.run_entry_point("false")
        self.assertEqual(result.returncode, 0, result.stderr)
        for label in ("first", "second"):
            with self.subTest(label=label):
                result = json.loads((self.run_dir / f"sdk-{label}.json").read_text())
                self.assertEqual(result["args"]["--output-dir"], str(self.run_dir / f"sdk-{label}"))
        self.env["FAILING_OUTPUT"] = "sdk-second"
        self.assertEqual(self.run_entry_point("false").returncode, 47)

    def test_rejects_an_unknown_build_mode(self):
        self.assertEqual(self.run_entry_point("unknown").returncode, 2)
        self.assertFalse((self.run_dir / "sdk-first.json").exists())


class SdkArchiveTests(unittest.TestCase):
    def test_archive_preserves_tree_and_executable_bits_with_normalized_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = root / "payload"
            tool = touch(payload, "bin/tool")
            tool.chmod(0o751)
            data = touch(payload, "lib/data")
            data.chmod(0o600)
            (payload / "empty").mkdir()
            archive = root / "first" / "sdk.tar.gz"
            builder.write_archive(payload, archive)
            for member in (tool, data, payload / "bin", payload / "lib", payload / "empty"):
                os.utime(member, (1_700_000_000, 1_700_000_000))
            other = root / "second" / "different-name.tar.gz"
            builder.write_archive(payload, other)
            self.assertEqual(archive.read_bytes(), other.read_bytes())
            self.assertEqual(int.from_bytes(archive.read_bytes()[4:8], "little"), 0)
            with tarfile.open(archive, "r:gz") as tar:
                members = {member.name: member for member in tar.getmembers()}
                self.assertEqual(list(members), ["bin", "bin/tool", "empty", "lib", "lib/data"])
                self.assertTrue(members["empty"].isdir())
                self.assertEqual(members["bin/tool"].mode, 0o755)
                self.assertEqual(members["lib/data"].mode, 0o644)
                self.assertEqual({(row.mtime, row.uid, row.gid) for row in members.values()}, {(0, 0, 0)})
                self.assertEqual(tar.extractfile(members["lib/data"]).read(), data.read_bytes())


class ConfiguredVersionTests(unittest.TestCase):
    def test_build_requires_one_exact_cmake_project_version(self):
        entry = f"CMAKE_PROJECT_VERSION:STATIC={builder.FRAMEWORK_VERSION}"
        cases = {
            "exact": entry,
            "longer patch": entry + "1",
            "duplicate": f"{entry}\n{entry}",
            "conflicting type": f"{entry}\nCMAKE_PROJECT_VERSION:STRING=1.2.3",
            "comment only": f"// {entry}",
            "missing": "",
        }

        class BuildStarted(Exception):
            pass

        for name, content in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                args = builder.parser().parse_args(["--output-dir", temporary, "--graphics", "off"])

                def configure_only(command):
                    if command[1] == "--build":
                        raise BuildStarted
                    self.assertEqual(command[:2], ["cmake", "-S"])
                    build_dir = Path(command[command.index("-B") + 1])
                    touch(build_dir, "CMakeCache.txt").write_text(content + "\n", encoding="utf-8")

                with mock.patch.object(builder, "source_identity", return_value=("a" * 40, True)), \
                     mock.patch.object(builder, "run", side_effect=configure_only):
                    if name == "exact":
                        with self.assertRaises(BuildStarted):
                            builder.build(args)
                    else:
                        with self.assertRaisesRegex(builder.ArtifactError, "configured CMake project version"):
                            builder.build(args)


@unittest.skipUnless(os.name == "posix", "shell fixture requires POSIX")
class StagedNode(unittest.TestCase):
    def test_rejects_runtime_with_missing_neighbor_after_relocation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            installed = touch(root, "source/bin/node")
            installed.write_text(
                "#!/bin/sh\n"
                'test -f "${0%/*}/runtime-dependency" || exit 1\n'
                "printf 'v26.12.0\\n'\n",
                encoding="utf-8",
            )
            installed.chmod(0o755)
            touch(installed.parent, "runtime-dependency")
            builder.verify_staged_node(installed, "26.12.0")
            relocated = touch(root, "stage/node/bin/node")
            shutil.copy2(installed, relocated)
            with self.assertRaisesRegex(builder.ArtifactError, "staged Node runtime could not run"):
                builder.verify_staged_node(relocated, "26.12.0")


class LinuxCxxFloor(unittest.TestCase):
    def payload(self, root):
        touch(root, "sdk/lib/libvellum-linux-cxx-runtime.a")
        for name, kind in (("sdk/lib/libvellum-a.so", 3), ("sdk/bin/vellum", 2), ("sdk/lib/part.o", 1)):
            path = touch(root, name)
            path.write_bytes(b"\x7fELF" + b"\0" * 12 + bytes((kind, 0)))
        return root

    def test_every_shipped_image_is_checked(self):
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(builder, "run") as run:
            builder.check_linux_cxx_floor(self.payload(Path(temporary)), "linux-x64")
            checked = [Path(name).name for name in run.call_args.args[0][3:]]
            self.assertEqual(checked, ["vellum", "libvellum-a.so"])

    def test_a_refused_image_ends_the_build(self):
        symbols = "DYNAMIC SYMBOL TABLE:\n0000 DF *UND* 0000 (GLIBCXX_3.4.32) _Zneeded\n"
        with tempfile.TemporaryDirectory() as temporary:
            root = self.payload(Path(temporary) / "payload")
            tool = Path(temporary) / "bin" / "objdump"
            tool.parent.mkdir()
            tool.write_text(f"#!/bin/sh\nprintf '%s' '{symbols}'\n", encoding="utf-8")
            tool.chmod(0o755)
            with mock.patch.dict(builder.os.environ, {"PATH": f"{tool.parent}:{builder.os.environ['PATH']}"}):
                with self.assertRaisesRegex(builder.ArtifactError, "_Zneeded needs GLIBCXX_3.4.32"):
                    builder.check_linux_cxx_floor(root, "linux-x64")

    def test_the_floor_holds_glibc_and_both_cxx_libraries(self):
        sys.path.insert(0, str(Path(builder.__file__).resolve().parents[1] / "tools/mirror"))
        import check_elf_cxx_floor as floor

        def symbol(version):
            return f"0000 DF *UND* 0000 ({version}) name\n"

        def reference(version):
            return f"    0x069691b5 0x00 05 {version}\n"
        for fine, late in (("GLIBC_2.35", "GLIBC_2.36"), ("GLIBC_2.2.5", "GLIBC_2.38"),
                           ("GLIBCXX_3.4.30", "GLIBCXX_3.4.31"), ("CXXABI_1.3.13", "CXXABI_1.3.14"),
                           ("GCC_12.0.0", "GCC_13.0.0"), ("GLIBC_2.4", "GLIBC_ABI_DT_RELR")):
            for line in (symbol, reference):
                with self.subTest(late=late, line=line.__name__):
                    self.assertEqual(floor.too_new(line(fine)), [])
                    self.assertEqual(len(floor.too_new(line(late))), 1)
        # A build on a newer system may need that system's glibc, and nothing else newer.
        self.assertEqual(floor.too_new(symbol("GLIBC_2.38"), any_glibc=True), [])
        self.assertEqual(len(floor.too_new(symbol("GLIBCXX_3.4.31"), any_glibc=True)), 1)

    def test_a_missing_archive_ends_the_build(self):
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(builder, "run"):
            root = self.payload(Path(temporary))
            (root / "sdk/lib/libvellum-linux-cxx-runtime.a").unlink()
            with self.assertRaisesRegex(builder.ArtifactError, "lacks its C\\+\\+ runtime archive"):
                builder.check_linux_cxx_floor(root, "linux-x64")
            builder.check_linux_cxx_floor(root, "linux-arm64")


class LinuxCxxRuntimePath(unittest.TestCase):
    """An installed package finds its C++ runtime archive for every CMAKE_INSTALL_LIBDIR."""

    ROOT = Path(builder.__file__).resolve().parents[1]

    def package(self, root, libdir):
        """Install the archive and the shipped config's own runtime block; return the config's directory."""
        source, lists = root / "source", (self.ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
        source.mkdir(parents=True)
        config = (self.ROOT / "cmake/VellumConfig.cmake.in").read_text(encoding="utf-8")
        start = config.index("if(@VELLUM_PACKAGE_LINUX_CXX_RUNTIME@)")
        (source / "cmake").mkdir()
        (source / "cmake/VellumConfig.cmake.in").write_text(
            "@PACKAGE_INIT@\n" + config[start:config.index("endif()", start)] + "endif()\n", encoding="utf-8")
        call = lists[lists.index("configure_package_config_file(\n"):]
        (source / "libvellum-linux-cxx-runtime.a").write_bytes(b"!<arch>\n")
        (source / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.24)\nproject(runtime_path LANGUAGES NONE)\n"
            "include(GNUInstallDirs)\ninclude(CMakePackageConfigHelpers)\n"
            f"set(VELLUM_PACKAGE_LINUX_CXX_RUNTIME ON)\n{call[:call.index(')') + 1]}\n"
            'install(FILES libvellum-linux-cxx-runtime.a DESTINATION "${CMAKE_INSTALL_LIBDIR}")\n'
            'install(FILES "${CMAKE_CURRENT_BINARY_DIR}/VellumConfig.cmake" '
            f'"{self.ROOT}/cmake/VellumLinuxCxxRuntimePackage.cmake" '
            'DESTINATION "${CMAKE_INSTALL_LIBDIR}/cmake/Vellum")\n', encoding="utf-8")
        for command in (["cmake", "-S", source, "-B", root / "build", f"-DCMAKE_INSTALL_LIBDIR={libdir}",
                         f"-DCMAKE_INSTALL_PREFIX={root / 'sdk'}"], ["cmake", "--install", root / "build"]):
            subprocess.run(list(map(str, command)), check=True, capture_output=True, text=True)
        return root / "sdk" / libdir

    def linked(self, root, library_dir):
        consumer = root / "consumer"
        consumer.mkdir()
        (consumer / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.24)\nproject(consumer LANGUAGES NONE)\n"
            "add_library(Vellum::Foundation INTERFACE IMPORTED)\n"
            f'include("{library_dir}/cmake/Vellum/VellumConfig.cmake")\n'
            "get_target_property(archive Vellum::Foundation INTERFACE_LINK_LIBRARIES)\n"
            'file(WRITE "${CMAKE_BINARY_DIR}/archive" "${archive}")\n', encoding="utf-8")
        subprocess.run(["cmake", "-S", str(consumer), "-B", str(root / "use")], check=True, capture_output=True, text=True)
        return Path((root / "use/archive").read_text(encoding="utf-8"))

    def test_relative_moved_and_absolute_library_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name, libdir, moved in (("plain", "lib", False), ("multiarch", "lib/x86_64-linux-gnu", False),
                                        ("moved", "lib", True), ("absolute", str(root / "elsewhere/lib"), False)):
                with self.subTest(name):
                    library_dir = self.package(root / name, libdir)
                    if moved:
                        library_dir = (root / name / "sdk").rename(root / name / "other") / libdir
                    archive = self.linked(root / name, library_dir)
                    self.assertTrue(archive.is_file(), archive)
                    self.assertTrue(archive.samefile(library_dir / "libvellum-linux-cxx-runtime.a"), archive)


class ProviderDebugMap(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.provider = touch(self.root, "libvellum-skia-dawn-provider.dylib")
        self.obj = touch(self.root, "CMakeFiles/vellum-skia-dawn-provider.dir/src/unit.cpp.o")
        self.command = ["cmake", "--build", str(self.root), "--config", "Release", "--parallel", "2"]
        self.link_map = self.root / "vellum-skia-dawn-provider-Release.map"
        self.link_map.write_text(
            f"# Path: {self.provider.name}\n# Arch: x86_64\n# Object files:\n"
            f"[  1] {self.obj.relative_to(self.root)}\n[  2] libother.a(unit.o)\n"
            "# Sections:\n0x1000\t0x0080\t__TEXT\t__text\n# Symbols:\n"
            "0x1000\t0x0010\t[  1] _api\n0x1010\t0x0010\t[  1] _helper\n"
            "0x1020\t0x0010\t[  2] _helper\n0x1030\t0x0010\t[  2] _weak\n"
            "0x2000\t0x0008\t[  1] _data\n# Dead Stripped Symbols:\n"
            "<<dead>>\t0x0010\t[  1] _unused\n", encoding="utf-8")
        self.partial = f"0000 - 00 0001 OSO {self.obj}\n" + self.entry("1000", "_api")
        self.complete = self.partial + self.entry("1010", "_helper")

    @staticmethod
    def entry(address, name):
        return (f"{address} - 01 0000 BNSYM\n{address} - 01 0000   FUN {name}\n"
                f"0010 - 00 0000   FUN \n{address} - 01 0000 ENSYM\n")

    def check_links(self, *maps):
        outputs = iter(maps)

        def inspect(command):
            if command == ["nm", "-m", str(self.obj)]:
                return ("0000 (__TEXT,__text) external _api\n"
                        "0010 (__TEXT,__text) non-external _helper\n"
                        "0020 (__TEXT,__text) non-external _unused\n"
                        "0030 (__TEXT,__text) weak private external _weak\n"
                        "0040 (__DATA,__data) non-external _data\n")
            self.assertEqual(command, ["nm", "-ap", str(self.provider)])
            self.assertTrue(self.provider.is_file())
            return next(outputs)

        def relink(command):
            self.assertEqual(command, self.command + ["--target", "vellum-skia-dawn-provider"])
            self.assertFalse(self.provider.exists())
            self.provider.touch()

        with mock.patch.object(builder, "run_output", side_effect=inspect), \
             mock.patch.object(builder, "run", side_effect=relink) as run:
            try:
                builder.check_provider_link(self.root, "darwin-x64", self.command)
            finally:
                self.assertEqual(run.call_count, len(maps) - 1)
                self.assertIsNone(next(outputs, None))

    def test_unreadable_object_symbols_stop_the_build(self):
        with mock.patch.object(builder, "run_output", return_value="unknown format"):
            with self.assertRaisesRegex(builder.ArtifactError, "no definitions"):
                builder.check_provider_link(self.root, "darwin-x64", self.command)

    def test_complete_map_needs_one_link(self):
        self.check_links(self.complete)

    def test_relink_recovers_a_missing_local_function(self):
        self.check_links(self.partial, self.complete)

    def test_three_incomplete_links_stop_the_build(self):
        with self.assertRaisesRegex(builder.ArtifactError, "link 3 of 3.*unit.cpp.o _helper at 0x1010"):
            self.check_links(self.partial, self.partial, self.partial)

    def test_another_address_or_a_truncated_record_does_not_count(self):
        self.check_links(self.partial + self.entry("1020", "_helper"),
                         self.complete.rsplit("1010 -", 1)[0], self.complete)


class ProviderDsym(unittest.TestCase):
    def test_bundle_entries_are_validated_before_use(self):
        for output_index in (1, 2):
            for kind in ("root-link", "file-link", "directory-link", "relocation-link", "fifo", "root-file"):
                with self.subTest(output=output_index, kind=kind), tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    install = root / "install"
                    provider = touch(install, "lib/libvellum-skia-dawn-provider.dylib")
                    target = touch(root, "target")
                    calls = 0

                    def generate(arguments):
                        nonlocal calls
                        calls += 1
                        bundle = Path(arguments[-1])
                        if calls == output_index and kind == "root-file":
                            bundle.parent.mkdir(parents=True)
                            bundle.write_bytes(b"invalid")
                            return
                        dwarf = touch(bundle, "Contents/Resources/DWARF/" + provider.name)
                        if calls != output_index:
                            return
                        if kind == "root-link":
                            moved = root / "moved"
                            bundle.rename(moved)
                            bundle.symlink_to(moved, target_is_directory=True)
                        elif kind == "file-link":
                            dwarf.unlink()
                            dwarf.symlink_to(target)
                        elif kind in ("directory-link", "relocation-link"):
                            name = "extra" if kind == "directory-link" else "Contents/Resources/Relocations"
                            (bundle / name).symlink_to(root, target_is_directory=True)
                        else:
                            os.mkfifo(bundle / "special")

                    with mock.patch.object(builder.shutil, "which", return_value="dsymutil"), \
                         mock.patch.object(builder, "run", side_effect=generate), \
                         mock.patch("sdk_release_matrix.validate_provider_dwarf"), \
                         mock.patch.object(builder, "canonicalize_macho_temp_root") as normalize, \
                         mock.patch.object(Path, "read_bytes", side_effect=AssertionError("unexpected content read")), \
                         mock.patch.object(builder.shutil, "rmtree", wraps=shutil.rmtree) as remove:
                        with self.assertRaisesRegex(builder.ArtifactError, "symlink|unsupported entry|root must"):
                            builder.emit_provider_dsym(install, root, "0.2.9", "darwin-arm64")
                        self.assertEqual(normalize.call_count, output_index - 1)
                        self.assertFalse(any(Path(call.args[0]).name == "Relocations"
                                             for call in remove.call_args_list))

    def test_repeatability_includes_empty_directories_and_types(self):
        for extra_in in (1, 2, 0):
            for replacement in (False, True):
                with self.subTest(extra_in=extra_in, replacement=replacement), tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    install = root / "install"
                    provider = touch(install, "lib/libvellum-skia-dawn-provider.dylib")
                    calls = 0

                    def generate(arguments):
                        nonlocal calls
                        calls += 1
                        bundle = Path(arguments[-1])
                        touch(bundle, "Contents/Resources/DWARF/" + provider.name)
                        if calls == extra_in or extra_in == 0:
                            (bundle / "empty").mkdir()
                        elif replacement:
                            (bundle / "empty").write_bytes(b"")

                    with mock.patch.object(builder.shutil, "which", return_value="dsymutil"), \
                         mock.patch.object(builder, "run", side_effect=generate), \
                         mock.patch("sdk_release_matrix.validate_provider_dwarf"):
                        if extra_in:
                            with self.assertRaisesRegex(builder.ArtifactError, "non-repeatable provider dSYM"):
                                builder.emit_provider_dsym(install, root, "0.2.9", "darwin-arm64")
                        else:
                            archive = builder.emit_provider_dsym(install, root, "0.2.9", "darwin-arm64")
                            with zipfile.ZipFile(archive) as zipped:
                                self.assertTrue(any(name.endswith("/empty/") for name in zipped.namelist()))

    def test_both_release_comparisons_run_before_failure(self):
        workflow = (SCRIPT_DIR.parent / ".github/workflows/gpu-macos.yml").read_text()
        arm = workflow.split('          if [ "$single_build" != true ]; then', 1)[1]
        arm = arm.split('          (cd scripts', 1)[0]
        arm = 'if [ "$single_build" != true ]; then' + arm
        intel = workflow.split('          test -s "$second/$sidecar"', 1)[1]
        intel = intel.split('          cmp ', 1)[0]
        for job, block in (("arm", arm), ("intel", intel)):
            for sdk_status, dsym_status in ((1, 1), (1, 0), (0, 1), (0, 0)):
                with self.subTest(job=job, sdk=sdk_status, dsym=dsym_status), tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    for directory in ("first", "second"):
                        touch(root / directory, "provider.zip")
                        (root / directory / "SHA256SUMS").write_text("same sdk.tar.gz\n")
                    shell = 'set -euo pipefail\nsingle_build=false\nsidecar_present=true\nfirst="$RUNNER_TEMP/first"\ninput="$first"\nsecond="$RUNNER_TEMP/second"\narchive=sdk.tar.gz\nsidecar=provider.zip\npython3() {\n  case "$*" in\n    *sdk.tar.gz*) echo sdk >> "$RUNNER_TEMP/calls"; return "$SDK_STATUS" ;;\n    *provider.zip*) echo dsym >> "$RUNNER_TEMP/calls"; echo dsym-diagnostic; return "$DSYM_STATUS" ;;\n    *) return 99 ;;\n  esac\n}\n'
                    result = subprocess.run(["bash", "-c", shell + block], capture_output=True, text=True,
                                            env={**os.environ, "RUNNER_TEMP": str(root),
                                                 "SDK_STATUS": str(sdk_status), "DSYM_STATUS": str(dsym_status)})
                    self.assertEqual(result.returncode == 0, not (sdk_status or dsym_status), result.stderr)
                    self.assertEqual((root / "calls").read_text().splitlines(), ["sdk", "dsym"])
                    self.assertIn("dsym-diagnostic", (root / "provider-dsym-difference.txt").read_text())

    def run_universal_comparison(self, *, archive=(b"same", b"same"), dwarf=(b"same", b"same"),
                                 sums=("same\n", "same\n"), sidecars=("first", "second"),
                                 debug_maps=("same", "same")):
        """Run the end of the universal step, after both builds, on two prepared legs."""
        from extract_workflow_step import step_script
        script = step_script((SCRIPT_DIR.parent / ".github/workflows/gpu-macos.yml").read_text(encoding="utf-8"),
                             "gpu-macos-arm64", "Build matching universal application payload")
        tail = "set -euo pipefail\n" + script[script.index("archives=("):]
        name = "vellum-sdk-0.2.9-darwin-x64"
        member = f"{name}-provider.dSYM/Contents/Resources/DWARF/provider.dylib"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for index, (build, leg) in enumerate((("first", "universal-leg"), ("second", "universal-leg-second"))):
                (root / leg).mkdir()
                with tarfile.open(root / leg / f"{name}.tar.gz", "w:gz") as bundle:
                    info = tarfile.TarInfo("sdk/file")
                    info.size = len(archive[index])
                    bundle.addfile(info, io.BytesIO(archive[index]))
                # Two gzip headers may carry different seconds.
                if index and archive[0] == archive[1]:
                    shutil.copy(root / "universal-leg" / f"{name}.tar.gz", root / leg / f"{name}.tar.gz")
                if build in sidecars:
                    with zipfile.ZipFile(root / leg / f"{name}-provider.dSYM.zip", "w") as bundle:
                        bundle.writestr(zipfile.ZipInfo(member), dwarf[index])
                (root / leg / "SHA256SUMS").write_text(sums[index], encoding="utf-8")
                if debug_maps[index] is not None:
                    kept = root / "provider-debug-inputs" / leg
                    kept.mkdir(parents=True)
                    (kept / "debug-map.txt").write_text(debug_maps[index], encoding="utf-8")
                    (kept / "paths.txt").write_text(build, encoding="utf-8")
            result = subprocess.run(["bash", "-c", tail], capture_output=True, text=True, cwd=SCRIPT_DIR.parent,
                                    env={**os.environ, "RUNNER_TEMP": str(root)})
            difference = root / "universal-provider-dsym-difference.txt"
            return result, difference.read_text(encoding="utf-8") if difference.is_file() else None, member

    def test_the_universal_comparison_names_a_changed_debug_symbol_file(self):
        # The checksum files differ too, as in a real build. Both comparisons
        # run, so an SDK difference cannot hide one in the debug symbols.
        for archive in ((b"same", b"same"), (b"one", b"two")):
            with self.subTest(archive=archive):
                result, difference, member = self.run_universal_comparison(
                    archive=archive, dwarf=(b"debug-1", b"debug-2"), sums=("a\n", "b\n"))
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNotNone(difference, result.stdout + result.stderr)
                self.assertIn(f"{member}: Mach-O byte; offset 6", difference)
                self.assertIn(member, result.stdout)
                self.assertEqual("sdk/file: " in result.stderr, archive[0] != archive[1])

    def test_a_changed_debug_symbol_file_reports_what_dsymutil_read(self):
        for debug_maps, expected in ((("same", "same"), []), (("one", "two"), ["debug-map.txt"]),
                                     (("same", None), ["No such file"]), ((None, None), ["No such file"])):
            with self.subTest(debug_maps=debug_maps):
                result, difference, _ = self.run_universal_comparison(
                    dwarf=(b"debug-1", b"debug-2"), debug_maps=debug_maps)
                self.assertNotEqual(result.returncode, 0)
                lines = difference.split("in both builds):\n", 1)[1].splitlines()
                self.assertEqual(len(lines), len(expected), difference)
                for line, text in zip(lines, expected):
                    self.assertIn(text, line)

    def test_the_universal_comparison_stays_as_strict_as_the_checksums(self):
        result, _, _ = self.run_universal_comparison()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, changed in (("checksums alone", {"sums": ("a\n", "b\n")}),
                              ("SDK archive alone", {"archive": (b"one", b"two")}),
                              ("first dSYM missing", {"sidecars": ("second",)}),
                              ("second dSYM missing", {"sidecars": ("first",)})):
            with self.subTest(name):
                result, _, _ = self.run_universal_comparison(**changed)
                self.assertNotEqual(result.returncode, 0)

    def test_refuses_nonrepeatable_dsymutil_output_before_archiving(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            provider = touch(install, "lib/libvellum-skia-dawn-provider.dylib")
            calls = 0

            def fake_dsymutil(arguments):
                nonlocal calls
                calls += 1
                dwarf = Path(arguments[-1]) / "Contents/Resources/DWARF" / provider.name
                dwarf.parent.mkdir(parents=True, exist_ok=True)
                dwarf.write_bytes(f"run-{calls}".encode())

            with mock.patch.object(builder.shutil, "which", return_value="dsymutil"), \
                 mock.patch.object(builder, "run", side_effect=fake_dsymutil), \
                 mock.patch.object(builder, "run_output", side_effect=lambda arguments: (
                     "UUID: 01234567-89AB-CDEF-0123-456789ABCDEF (arm64)\n"
                     if "--uuid" in arguments else "0x00000000: DW_TAG_compile_unit\n")):
                with self.assertRaisesRegex(builder.ArtifactError, "non-repeatable provider dSYM"):
                    builder.emit_provider_dsym(install, root, "0.2.9", "darwin-arm64")
            self.assertEqual(calls, 2)

    def test_refuses_a_dsymutil_warning(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            touch(install, "lib/libvellum-skia-dawn-provider.dylib")
            with mock.patch.object(builder.shutil, "which", return_value="dsymutil"), \
                 mock.patch.object(builder, "run", return_value="warning: skipped object\n"):
                with self.assertRaisesRegex(builder.ArtifactError, "dsymutil emitted a warning"):
                    builder.emit_provider_dsym(install, root, "0.2.9", "darwin-arm64")

    @unittest.skipUnless(sys.platform == "darwin" and all(
        shutil.which(tool) for tool in ("clang", "dsymutil", "dwarfdump")), "needs Apple's debug tools")
    def test_the_real_dsymutil_accepts_the_options(self):
        # Apple's dsymutil ignores a spelling it does not know and still
        # succeeds, so only the real tool can show that the options apply.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, obj = root / "p.c", root / "p.o"
            source.write_text("int provider(void) { return 1; }\n", encoding="utf-8")
            provider = root / "install/lib/libvellum-skia-dawn-provider.dylib"
            provider.parent.mkdir(parents=True)
            subprocess.run(["clang", "-g", "-c", str(source), "-o", str(obj)], check=True)
            subprocess.run(["clang", "-g", "-dynamiclib", str(obj), "-o", str(provider)], check=True)
            archive = builder.emit_provider_dsym(root / "install", root, "0.2.9", "darwin-arm64")
            self.assertTrue(archive.is_file())

    @unittest.skipUnless(sys.platform == "darwin" and all(
        shutil.which(tool) for tool in ("clang", "nm")), "needs Apple's compiler")
    def test_the_kept_debug_inputs_tell_the_compiler_from_the_linker(self):
        # Two builds in directories with different random names, linked by the real tools.
        def build(root, *, body="return 1;", order=("a", "b")):
            tree = Path(tempfile.mkdtemp(prefix="vellum-sdk-artifact-", dir=root))
            for name, text in (("a", body), ("b", "return 2;")):
                (tree / f"{name}.c").write_text(f"int {name}(void) {{ {text} }}\n", encoding="utf-8")
                subprocess.run(["clang", "-g", f"-fdebug-prefix-map={tree}=/x", f"-fdebug-prefix-map={tree.resolve()}=/x",
                                "-c", str(tree / f"{name}.c"), "-o", str(tree / f"{name}.o")], check=True)
            subprocess.run(["ar", "rcs", str(tree / "libb.a"), str(tree / "b.o")], check=True)
            provider = tree / "provider.dylib"
            inputs = {"a": str(tree / "a.o"), "b": f"-Wl,-force_load,{tree / 'libb.a'}"}
            subprocess.run(["clang", "-dynamiclib", *(inputs[name] for name in order), "-o", str(provider)], check=True)
            kept = root / f"kept-{tree.name}"
            builder.keep_provider_debug_inputs(provider, kept)
            # The real name, which a replay needs, stays only here.
            self.assertIn(f"/{tree.name}/a.o", (kept / "paths.txt").read_text(encoding="utf-8"))
            return kept

        def changed(first, second):
            result = subprocess.run(["diff", "-rq", "-x", "paths.txt", str(first), str(second)],
                                    capture_output=True, text=True)
            self.assertIn(result.returncode, (0, 1), result.stderr)
            return {name for name in ("debug-map.txt", "objects.txt", "00-a.o") if name in result.stdout}

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = build(root)
            objects = (first / "objects.txt").read_text(encoding="utf-8")
            self.assertRegex(objects, r"(?m)^[0-9a-f]{64} .*/vellum-sdk-artifact-0+/a\.o$")
            self.assertRegex(objects, r"(?m)^[0-9a-f]{64} .*/vellum-sdk-artifact-0+/libb\.a\(b\.o\)$")
            self.assertEqual([path.name for path in (first / "objects").iterdir()], ["00-a.o"])
            # The library is hashed whole, and its member headers hold a time.
            repeated = build(root)
            self.assertEqual((first / "objects/00-a.o").read_bytes(), (repeated / "objects/00-a.o").read_bytes())
            self.assertNotIn("debug-map.txt", changed(first, repeated))
            self.assertIn("00-a.o", changed(first, build(root, body="return 1 + 2;")))
            self.assertIn("debug-map.txt", changed(first, build(root, order=("b", "a"))))

    def test_dsymutil_is_serialized_for_reproducibility(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            provider = touch(install, "lib/libvellum-skia-dawn-provider.dylib")
            outputs = []
            invocation_count = 0

            def fake_dsymutil(arguments):
                nonlocal invocation_count
                serialized = arguments[1:3] == ["--num-threads", "1"]
                self.assertTrue(serialized, arguments)
                invocation_count += 1
                dwarf = Path(arguments[-1]) / "Contents/Resources/DWARF" / provider.name
                dwarf.parent.mkdir(parents=True, exist_ok=True)
                if serialized:
                    dwarf.write_bytes(b"worker-order-1")
                else:
                    dwarf.write_bytes(f"worker-order-{invocation_count}".encode())

            def fake_tool_output(arguments):
                if "--uuid" in arguments:
                    return "UUID: 01234567-89AB-CDEF-0123-456789ABCDEF (x86_64)\n"
                return "0x00000000: DW_TAG_compile_unit\n"

            with mock.patch.object(builder.shutil, "which", return_value="dsymutil"), \
                 mock.patch.object(builder, "run", side_effect=fake_dsymutil), \
                 mock.patch.object(builder, "run_output", side_effect=fake_tool_output):
                first = builder.emit_provider_dsym(install, root, "0.2.9", "darwin-x64")
                second = builder.emit_provider_dsym(install, root, "0.2.9", "darwin-x64")

            outputs.extend((first.read_bytes(), second.read_bytes()))
            self.assertEqual(outputs[0], outputs[1], "serialized dsymutil output must be reproducible")

    def test_dsym_dwarf_paths_are_canonicalized_before_archiving(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            provider = touch(install, "lib/libvellum-skia-dawn-provider.dylib")
            random_root = b"vellum-sdk-artifact-abcdef12/src/provider.cpp\0"

            def fake_dsymutil(arguments):
                dwarf = Path(arguments[-1]) / "Contents/Resources/DWARF" / provider.name
                dwarf.parent.mkdir(parents=True, exist_ok=True)
                dwarf.write_bytes(random_root)
                relocations = Path(arguments[-1]) / "Contents/Resources/Relocations/aarch64/provider.yml"
                relocations.parent.mkdir(parents=True, exist_ok=True)
                relocations.write_bytes(b"binary-path: '/tmp/vellum-sdk-artifact-abcdef12/install/p.dylib'\n")

            def fake_tool_output(arguments):
                if "--uuid" in arguments:
                    return "UUID: 01234567-89AB-CDEF-0123-456789ABCDEF (arm64)\n"
                return "0x00000000: DW_TAG_compile_unit\n"

            with mock.patch.object(builder.shutil, "which", return_value="dsymutil"), \
                 mock.patch.object(builder, "run", side_effect=fake_dsymutil), \
                 mock.patch.object(builder, "run_output", side_effect=fake_tool_output):
                sidecar = builder.emit_provider_dsym(install, root, "0.2.9", "darwin-arm64")

            with zipfile.ZipFile(sidecar) as archive:
                dwarf_name = "vellum-sdk-0.2.9-darwin-arm64-provider.dSYM/Contents/Resources/DWARF/" + provider.name
                dwarf = archive.read(dwarf_name)
                names = archive.namelist()
            self.assertNotIn(random_root, dwarf)
            self.assertIn(builder.MACHO_TEMP_ROOT + b"/src/provider.cpp\0", dwarf)
            # The release's sidecar check refuses any file but the DWARF and Info.plist.
            self.assertFalse([name for name in names if "Relocations" in name])

    def test_dsym_with_a_symlink_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            provider = touch(install, "lib/libvellum-skia-dawn-provider.dylib")
            outside = touch(root, "outside.txt")

            def fake_dsymutil(arguments):
                touch(Path(arguments[-1]), "Contents/Resources/DWARF/" + provider.name)
                (Path(arguments[-1]) / "Contents/Info.plist").symlink_to(outside)

            def fake_tool_output(arguments):
                return ("UUID: 01234567-89AB-CDEF-0123-456789ABCDEF (arm64)\n" if "--uuid" in arguments
                        else "0x00000000: DW_TAG_compile_unit\n")

            with mock.patch.object(builder.shutil, "which", return_value="dsymutil"), \
                 mock.patch.object(builder, "run", side_effect=fake_dsymutil), \
                 mock.patch.object(builder, "run_output", side_effect=fake_tool_output), \
                 self.assertRaisesRegex(builder.ArtifactError, "contains a symlink"):
                builder.emit_provider_dsym(install, root, "0.2.9", "darwin-arm64")

    def test_archive_ignores_dsym_file_mtimes_and_modes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            touch(install, "lib/libvellum-skia-dawn-provider.dylib")
            members = (
                "Contents/Resources/DWARF/libvellum-skia-dawn-provider.dylib",
                "Contents/Info.plist",
            )

            def archive_for(timestamp, mode):
                def fake_dsymutil(arguments):
                    bundle = Path(arguments[-1])
                    for member in members:
                        touch(bundle, member)
                    for path in (bundle, *bundle.rglob("*")):
                        os.utime(path, (timestamp, timestamp))
                        if path.is_file():
                            path.chmod(mode)

                def fake_tool_output(arguments):
                    if "--uuid" in arguments:
                        return (
                            "UUID: 01234567-89AB-CDEF-0123-456789ABCDEF (arm64)\n"
                            "/tmp/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/provider\n"
                        )
                    return "0x00000000: DW_TAG_compile_unit\n"

                with mock.patch.object(builder.shutil, "which", return_value="dsymutil"):
                    with mock.patch.object(builder, "run", fake_dsymutil):
                        with mock.patch.object(builder, "run_output", fake_tool_output):
                            return builder.emit_provider_dsym(install, root, "0.2.9", "darwin-arm64")

            first = archive_for(1_700_000_000, 0o644)
            second = archive_for(1_700_000_600, 0o600)
            self.assertEqual(first.read_bytes(), second.read_bytes(),
                             "dSYM ZIP bytes changed with filesystem metadata")
            with zipfile.ZipFile(second) as archive:
                entries = archive.infolist()
                self.assertEqual(archive.namelist(), sorted(archive.namelist()))
                prefix = "vellum-sdk-0.2.9-darwin-arm64-provider.dSYM/"
                for member in members:
                    self.assertEqual(archive.read(prefix + member), member.encode())
                for entry in entries:
                    self.assertEqual(entry.date_time, (1980, 1, 1, 0, 0, 0))
                    self.assertEqual(entry.compress_type, zipfile.ZIP_DEFLATED)
                    self.assertEqual(entry.external_attr >> 16 & 0o777,
                                     0o755 if entry.is_dir() else 0o644)

    def test_rejects_dsym_without_compile_units(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            provider = touch(install, "lib/libvellum-skia-dawn-provider.dylib")

            def fake_dsymutil(arguments):
                touch(Path(arguments[-1]), "Contents/Resources/DWARF/" + provider.name)

            def fake_tool_output(arguments):
                if "--uuid" in arguments:
                    return "UUID: 01234567-89AB-CDEF-0123-456789ABCDEF (arm64)\n"
                return "warning: no debug information\n"

            with mock.patch.object(builder.shutil, "which", return_value="dsymutil"):
                with mock.patch.object(builder, "run", fake_dsymutil):
                    with mock.patch.object(builder, "run_output", fake_tool_output):
                        with self.assertRaisesRegex(builder.ArtifactError, "no usable DWARF"):
                            builder.emit_provider_dsym(install, root, "0.2.9", "darwin-arm64")

    def test_failed_sidecar_stage_preserves_existing_release_set(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            existing = {
                "vellum-sdk-0.2.9-darwin-arm64.tar.gz": b"old-sdk",
                "vellum-sdk-0.2.9-darwin-arm64-provider.dSYM.zip": b"old-dsym",
                "SHA256SUMS": b"old-checksum",
                "vellum-sdk-0.2.9-darwin-arm64.tar.gz.evidence.json": b"old-evidence",
            }
            for name, contents in existing.items():
                (root / name).write_bytes(contents)
            install = root / "install"
            provider = touch(install, "lib/libvellum-skia-dawn-provider.dylib")

            def fake_dsymutil(arguments):
                touch(Path(arguments[-1]), "Contents/Resources/DWARF/" + provider.name)

            def fake_tool_output(arguments):
                if "--uuid" in arguments:
                    return "UUID: 01234567-89AB-CDEF-0123-456789ABCDEF (arm64)\n"
                return "0x00000000: DW_TAG_compile_unit\n"

            staging = Path(tempfile.mkdtemp(prefix=".vellum-sdk-publish-", dir=root))
            try:
                with mock.patch.object(builder.shutil, "which", return_value="dsymutil"):
                    with mock.patch.object(builder, "run", fake_dsymutil):
                        with mock.patch.object(builder, "run_output", fake_tool_output):
                            builder.emit_provider_dsym(install, staging, "0.2.9", "darwin-arm64")
                raise builder.ArtifactError("payload validation failed after symbol generation")
            except builder.ArtifactError:
                shutil.rmtree(staging, ignore_errors=True)
            self.assertEqual(
                {name: (root / name).read_bytes() for name in existing},
                existing,
            )

    def test_publication_failure_restores_the_previous_release_set(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            names = ("sdk.tar.gz", "provider.dSYM.zip", "SHA256SUMS", "sdk.evidence.json")
            for name in names:
                (root / name).write_bytes(b"old-" + name.encode())
            staged = Path(tempfile.mkdtemp(prefix=".vellum-sdk-publish-", dir=root))
            artifacts = []
            for name in names:
                source = staged / name
                source.write_bytes(b"new-" + name.encode())
                artifacts.append((source, root / name))
            original_replace = builder.os.replace

            def fail_on_checksums(source, destination):
                if Path(source).parent == staged and Path(source).name == "SHA256SUMS":
                    raise OSError("simulated destination failure")
                original_replace(source, destination)

            with mock.patch.object(builder.os, "replace", side_effect=fail_on_checksums):
                with self.assertRaisesRegex(OSError, "simulated destination failure"):
                    builder.publish_artifacts(artifacts, root)
            self.assertEqual(
                {name: (root / name).read_bytes() for name in names},
                {name: b"old-" + name.encode() for name in names},
            )

    def test_publication_retains_recovery_files_if_restore_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = root / "sdk.tar.gz"
            old.write_bytes(b"old")
            staged = root / "stage"
            staged.mkdir()
            new = staged / old.name
            new.write_bytes(b"new")
            original_replace = builder.os.replace

            def fail_publish_and_restore(source, destination):
                if Path(source) == new:
                    raise OSError("simulated publication failure")
                if ".vellum-sdk-rollback-" in str(source):
                    raise OSError("simulated restore failure")
                original_replace(source, destination)

            with mock.patch.object(builder.os, "replace", side_effect=fail_publish_and_restore):
                with self.assertRaisesRegex(builder.ArtifactError, "recovery files retained"):
                    builder.publish_artifacts([(new, old)], root)
            recovery = list(root.glob(".vellum-sdk-rollback-*"))
            self.assertEqual(len(recovery), 1)
            shutil.rmtree(recovery[0], ignore_errors=True)

    def test_recovery_rejects_a_planted_journal_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "publication"
            root.mkdir()
            outside = root.parent / "vellum-recovery-outside"
            outside.write_bytes(b"keep")
            (root / ".vellum-sdk-transaction.json").write_text(json.dumps({
                "rollback": "../vellum-recovery-outside",
                "destinations": [["sdk.zip", True]],
            }), encoding="utf-8")
            with self.assertRaisesRegex(builder.ArtifactError, "unsafe rollback path"):
                builder.recover_publication(root, {"sdk.zip"})
            self.assertEqual(outside.read_bytes(), b"keep")

    def test_recovery_does_not_follow_a_planted_restore_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "publication"
            root.mkdir()
            rollback = root / ".vellum-sdk-rollback-test"
            rollback.mkdir()
            (rollback / "sdk.zip").write_bytes(b"old")
            outside = root.parent / "vellum-restore-outside"
            outside.write_bytes(b"keep")
            (rollback / "sdk.zip.restore").symlink_to(outside)
            (root / ".vellum-sdk-transaction.json").write_text(json.dumps({
                "rollback": rollback.name,
                "destinations": [["sdk.zip", True]],
            }), encoding="utf-8")
            builder.recover_publication(root, {"sdk.zip"})
            self.assertEqual((root / "sdk.zip").read_bytes(), b"old")
            self.assertEqual(outside.read_bytes(), b"keep")

    def test_publication_interrupt_restores_the_previous_release_set(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            names = ("sdk.tar.gz", "provider.dSYM.zip")
            modes = (0o640, 0o604)
            for name, mode in zip(names, modes):
                path = root / name
                path.write_bytes(b"old-" + name.encode())
                path.chmod(mode)
            staged = Path(tempfile.mkdtemp(prefix=".vellum-sdk-publish-", dir=root))
            artifacts = []
            for name in names:
                source = staged / name
                source.write_bytes(b"new-" + name.encode())
                artifacts.append((source, root / name))
            original_replace = builder.os.replace

            def interrupt_between_replacements(source, destination):
                if Path(source).parent == staged and Path(source).name == names[1]:
                    raise KeyboardInterrupt
                original_replace(source, destination)

            with mock.patch.object(builder.os, "replace", side_effect=interrupt_between_replacements):
                with self.assertRaises(KeyboardInterrupt):
                    builder.publish_artifacts(artifacts, root)
            self.assertEqual(
                {name: (root / name).read_bytes() for name in names},
                {name: b"old-" + name.encode() for name in names},
            )
            self.assertEqual(
                [stat.S_IMODE((root / name).stat().st_mode) for name in names], list(modes)
            )

    def test_publication_removes_an_obsolete_provider_sidecar(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stale = root / "vellum-sdk-0.2.9-darwin-arm64-provider.dSYM.zip"
            stale.write_bytes(b"stale")
            stage_dir = root / "stage"
            stage_dir.mkdir()
            staged = stage_dir / "sdk.tar.gz"
            staged.write_bytes(b"current")
            builder.publish_artifacts([(staged, root / staged.name), (None, stale)], root)
            self.assertFalse(stale.exists())
            self.assertEqual((root / staged.name).read_bytes(), b"current")

    @mock.patch.object(builder, "FRAMEWORK_VERSION", "9.8.7")
    @mock.patch.object(builder, "sdk_profile", return_value=builder.SdkProfile("test-profile", application=False))
    def test_build_failure_after_symbol_generation_preserves_release_set(self, _profile):
        self.check_darwin_sdk_publication("darwin-arm64", fail_archive=True)

    def test_intel_gpu_mirror_build_publishes_the_provider_dsym(self):
        self.check_darwin_sdk_publication("darwin-x64", fail_archive=False)

    def test_a_provider_with_weak_exports_is_not_published(self):
        self.check_darwin_sdk_publication("darwin-x64", fail_archive=True, problems=["injected weak export"])

    def test_debug_inputs_stay_out_of_the_release_set_and_never_stop_it(self):
        def keep(provider, directory):
            directory.mkdir(parents=True)
            (directory / "objects.txt").write_text(provider.name, encoding="utf-8")

        def fail(_provider, directory):
            directory.mkdir(parents=True)
            raise builder.ArtifactError("injected")

        with tempfile.TemporaryDirectory() as temporary:
            for name, collect in (("kept", keep), ("failed", fail)):
                kept = Path(temporary) / name
                with self.subTest(name), mock.patch.object(builder, "keep_provider_debug_inputs", side_effect=collect):
                    self.check_darwin_sdk_publication("darwin-x64", fail_archive=False, debug_inputs=kept)
                    # An incomplete copy is removed, so a later diff reports it as missing.
                    self.assertEqual(kept.is_dir(), name == "kept")

    def check_darwin_sdk_publication(self, target, *, fail_archive, problems=(), debug_inputs=None):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "dist"
            output.mkdir()
            basename = f"vellum-sdk-{builder.FRAMEWORK_VERSION}-{target}"
            sdk_name = f"{basename}.tar.gz"
            sidecar_name = f"{basename}-provider.dSYM.zip"
            old = {
                sdk_name: b"old-sdk",
                sidecar_name: b"old-dsym",
                "SHA256SUMS": b"old-checksum",
                f"{sdk_name}.evidence.json": b"old-evidence",
            }
            for name, contents in old.items():
                (output / name).write_bytes(contents)
            skia = root / "skia.tar.gz"
            skia.write_bytes(b"skia")

            def fake_run(arguments):
                self.assertNotEqual(arguments[0], "cmake", "the build used the CMake on PATH")
                if arguments[:2] == ["/pinned/cmake", "-S"]:
                    build_dir = Path(arguments[arguments.index("-B") + 1])
                    build_dir.mkdir(parents=True, exist_ok=True)
                    (build_dir / "CMakeCache.txt").write_text(
                        f"CMAKE_PROJECT_VERSION:STATIC={builder.FRAMEWORK_VERSION}\n", encoding="utf-8"
                    )
                elif arguments[:2] == ["/pinned/cmake", "--install"]:
                    install_dir = Path(arguments[arguments.index("--prefix") + 1])
                    provider = install_dir / "lib/libvellum-skia-dawn-provider.dylib"
                    provider.parent.mkdir(parents=True, exist_ok=True)
                    provider.write_bytes(b"provider")

            def fake_sidecar(_install, destination, version, sidecar_target):
                sidecar = destination / f"vellum-sdk-{version}-{sidecar_target}-provider.dSYM.zip"
                sidecar.write_bytes(b"new-dsym")
                return sidecar

            def fake_archive(_payload, archive):
                if fail_archive:
                    raise builder.ArtifactError("injected")
                archive.write_bytes(b"new-sdk")

            args = argparse.Namespace(
                repo=root, output_dir=output, source_commit=None, allow_dirty=False,
                target=target, skia_archive=skia, graphics="on", web_payload=None,
                node_binary=None, node_license=None, node_provenance=None, provider_debug_inputs=debug_inputs,
            )
            with mock.patch.object(builder, "verify_cli_identity"), \
                 mock.patch.object(builder, "source_identity", return_value=("commit", True)), \
                 mock.patch.object(builder, "deterministic_build_flags", return_value={}), \
                 mock.patch.object(builder, "generator_options", return_value=[]), \
                 mock.patch.object(builder.pinned_cmake, "provide", return_value=(Path("/pinned/cmake"), "4.3.3")), \
                 mock.patch.object(builder, "run", side_effect=fake_run), \
                 mock.patch.object(builder, "check_provider_link") as check_link, \
                 mock.patch.object(builder, "static_archives", return_value=[]), \
                 mock.patch.object(builder, "normalize_macho_dylibs"), \
                 mock.patch.object(builder, "executables_to_normalize", return_value=[]), \
                 mock.patch.object(builder, "check_profile_install"), \
                 mock.patch.object(builder, "copy_payload", return_value={
                     "capabilities": {"gpu_renderer": True, "targets": {"macos": {"commands": {}}}}
                 }), \
                 mock.patch.object(builder.shutil, "which", return_value="/usr/bin/strip"), \
                 mock.patch.object(builder.provider_exports, "release_problems", return_value=list(problems)), \
                 mock.patch.object(builder, "emit_provider_dsym", side_effect=fake_sidecar) as emit_sidecar, \
                 mock.patch.object(builder, "write_archive", side_effect=fake_archive):
                if fail_archive:
                    with self.assertRaisesRegex(builder.ArtifactError, problems[0] if problems else "injected$"):
                        builder.build(args)
                else:
                    builder.build(args)
            check_link.assert_called_once()
            self.assertEqual(check_link.call_args.args[1], target)
            if fail_archive:
                emit_sidecar.assert_called_once()
                self.assertEqual({name: (output / name).read_bytes() for name in old}, old)
            else:
                self.assertEqual({path.name for path in output.iterdir() if not path.name.startswith(".")}, set(old))
                archive = output / sdk_name
                sidecar = output / sidecar_name
                self.assertEqual(archive.read_bytes(), b"new-sdk")
                self.assertTrue(sidecar.is_file(), "Intel SDK is missing its provider dSYM")
                self.assertEqual(sidecar.read_bytes(), b"new-dsym")
                self.assertEqual((output / "SHA256SUMS").read_text(encoding="utf-8").splitlines(), [
                    f"{builder.sha256(archive)}  {sdk_name}",
                    f"{builder.sha256(sidecar)}  {sidecar_name}",
                ])


class ProviderRepairTests(unittest.TestCase):
    def test_dwarf_requires_matching_architecture_uuids_and_real_compile_units(self):
        import sdk_release_matrix as matrix
        provider, dwarf = Path("provider"), Path("debug")
        good = "UUID: 01234567-89AB-CDEF-0123-456789ABCDEF (arm64)\n"
        for bad in (good.replace("01234567", "11234567"), good.replace("arm64", "x86_64")):
            def output(args):
                return good if args[-1] == "provider" else bad
            with mock.patch.object(matrix.shutil, "which", return_value="dwarfdump"):
                with self.assertRaisesRegex(ValueError, "UUIDs differ"):
                    matrix.validate_provider_dwarf(provider, dwarf, output)
        with mock.patch.object(matrix.shutil, "which", return_value="dwarfdump"):
            for info in ("warning: no Compile Unit found", "warning: DW_TAG_compile_unit", ""):
                with self.assertRaisesRegex(ValueError, "no usable DWARF"):
                    matrix.validate_provider_dwarf(provider, dwarf,
                        lambda args: good if "--uuid" in args else info)
            matrix.validate_provider_dwarf(provider, dwarf,
                lambda args: good if "--uuid" in args else "0x0000000b: DW_TAG_compile_unit\n")

    def test_builder_rejects_diagnostic_compile_unit_marker(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            provider = touch(root / "install", "lib/libvellum-skia-dawn-provider.dylib")
            def dsym(args):
                touch(Path(args[-1]), "Contents/Resources/DWARF/" + provider.name)
            def output(args):
                if "--uuid" in args:
                    return "UUID: 01234567-89AB-CDEF-0123-456789ABCDEF (arm64)\n"
                return "warning: no Compile Unit found\n"
            with mock.patch.object(builder.shutil, "which", return_value="dwarfdump"), \
                 mock.patch.object(builder, "run", side_effect=dsym), \
                 mock.patch.object(builder, "run_output", side_effect=output):
                with self.assertRaisesRegex(builder.ArtifactError, "no usable DWARF"):
                    builder.emit_provider_dsym(root / "install", root, builder.FRAMEWORK_VERSION, "darwin-arm64")

    def test_builder_rejects_mismatched_provider_uuid(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            provider = touch(root / "install", "lib/libvellum-skia-dawn-provider.dylib")
            def dsym(args):
                touch(Path(args[-1]), "Contents/Resources/DWARF/" + provider.name)
            def output(args):
                if "--uuid" in args:
                    first = "01234567" if Path(args[-1]) == provider else "11234567"
                    return f"UUID: {first}-89AB-CDEF-0123-456789ABCDEF (arm64)\n"
                return "0x0000000b: DW_TAG_compile_unit\n"
            with mock.patch.object(builder.shutil, "which", return_value="dwarfdump"), \
                 mock.patch.object(builder, "run", side_effect=dsym), \
                 mock.patch.object(builder, "run_output", side_effect=output):
                with self.assertRaisesRegex(builder.ArtifactError, "UUIDs differ"):
                    builder.emit_provider_dsym(root / "install", root, builder.FRAMEWORK_VERSION, "darwin-arm64")

    def test_darwin_inventory_does_not_depend_on_staged_files(self):
        import sdk_release_matrix as matrix
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for platform in ("darwin-arm64", "darwin-x64"):
                name = f"vellum-sdk-0.2.9-{platform}-provider.dSYM.zip"
                self.assertIn(name, matrix.asset_rows(root, "0.2.9", [platform]))
                for installer in matrix.INSTALLERS:
                    touch(root / "trusted", installer)
                touch(root / "gpu" / platform, matrix.archives("0.2.9", platform)[0])
                with self.assertRaises(FileNotFoundError):
                    matrix.write_checksums(root, "0.2.9", [platform])
                with self.assertRaises(FileNotFoundError):
                    matrix.verify_sdk(root, "0.2.9", platform, "a" * 40)

    def test_sidecar_receipt_binds_both_archives(self):
        import sdk_release_matrix as matrix
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdk, sidecar = touch(root, "sdk.tar.gz"), touch(root, "provider.dSYM.zip")
            record = {"schema": "vellum.provider-debug.v1", "sidecar": sidecar.name,
                      "sdk_sha256": matrix.checksum_line(sdk).split()[0],
                      "sha256": matrix.checksum_line(sidecar).split()[0]}
            (root / "trusted-provider-debug.json").write_text(json.dumps(record))
            matrix.verify_provider_sidecar_receipt(sdk, sidecar, root)
            for path in (sdk, sidecar):
                original = path.read_bytes()
                path.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "receipt differs"):
                    matrix.verify_provider_sidecar_receipt(sdk, sidecar, root)
                path.write_bytes(original)

    def test_sidecar_archive_structure_and_provider_binding(self):
        import io
        import stat
        import tarfile
        import sdk_release_matrix as matrix
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdk = root / "sdk.tar.gz"
            provider_name = "libvellum-skia-dawn-provider.dylib"
            with tarfile.open(sdk, "w:gz") as archive:
                entry = tarfile.TarInfo("sdk/lib/" + provider_name)
                entry.size = 8
                archive.addfile(entry, io.BytesIO(b"provider"))
            sidecar = root / "provider.dSYM.zip"
            dwarf_name = "provider.dSYM/Contents/Resources/DWARF/" + provider_name
            def write(entries):
                with zipfile.ZipFile(sidecar, "w") as archive:
                    for name, mode in entries:
                        entry = zipfile.ZipInfo(name)
                        entry.external_attr = mode << 16
                        archive.writestr(entry, b"debug")
            good = [(dwarf_name, stat.S_IFREG | 0o644),
                    ("provider.dSYM/Contents/Info.plist", stat.S_IFREG | 0o644)]
            with mock.patch.object(matrix, "validate_provider_dwarf") as validate:
                write(good)
                receipt = matrix.validate_provider_sidecar(sdk, sidecar)
                self.assertEqual(receipt["sha256"], matrix.checksum_line(sidecar).split()[0])
                self.assertEqual(validate.call_count, 1)
                for entries in (good[:1], good + [("../outside", stat.S_IFREG)],
                                [(dwarf_name, stat.S_IFLNK)] + good[1:]):
                    write(entries)
                    with self.assertRaises(ValueError):
                        matrix.validate_provider_sidecar(sdk, sidecar)
                write(good)
                validate.side_effect = ValueError("provider and dSYM UUIDs differ")
                with self.assertRaisesRegex(ValueError, "UUIDs differ"):
                    matrix.validate_provider_sidecar(sdk, sidecar)

    def test_interruption_after_new_destination_is_rolled_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = touch(root / "stage", "new.zip")
            destination = root / source.name
            replace = builder.os.replace
            def interrupt(source_path, destination_path):
                replace(source_path, destination_path)
                if Path(destination_path) == destination:
                    raise KeyboardInterrupt
            with mock.patch.object(builder.os, "replace", side_effect=interrupt):
                with self.assertRaises(KeyboardInterrupt):
                    builder.publish_artifacts([(source, destination)], root)
            self.assertFalse(destination.exists())

    def test_next_publication_recovers_process_death(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            touch(root, "old.zip").write_bytes(b"old")
            touch(root / "stage", "old.zip").write_bytes(b"new")
            touch(root / "stage", "new.zip")
            script = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import build_sdk_artifact as builder
root = Path(sys.argv[2])
replace = builder.os.replace
def die(source, destination):
    replace(source, destination)
    if Path(destination) == root / 'new.zip':
        os._exit(23)
builder.os.replace = die
builder.publish_artifacts([(root / 'stage' / name, root / name) for name in ('old.zip', 'new.zip')], root)
"""
            result = subprocess.run([sys.executable, "-c", script, str(SCRIPT_DIR), str(root)])
            self.assertEqual(result.returncode, 23)
            with self.assertRaises(builder.ArtifactError):
                builder.publish_artifacts([
                    (root / "missing", root / "old.zip"),
                    (root / "missing-new", root / "new.zip"),
                ], root)
            self.assertEqual((root / "old.zip").read_bytes(), b"old")
            self.assertFalse((root / "new.zip").exists())

    @staticmethod
    def symbol_module(name):
        import importlib.util
        spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR.parent / "graphics/tests" / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_every_link_map_requires_kept_symbols(self):
        module = self.symbol_module("test_provider_dead_strip")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            good, empty = touch(root, "arm.map"), touch(root, "intel.map")
            good.write_bytes(b"# Arch: arm64\n# Symbols:\n0x1000 0x20 [ 1] _retained\n\xff")
            empty.write_text("# Arch: x86_64\n# Symbols:\nmalformed\n")
            with self.assertRaisesRegex(RuntimeError, "no kept symbols"):
                module.map_kept_text_symbols([good, empty])
            with mock.patch.object(module, "run", return_value="arm64 x86_64"):
                with self.assertRaisesRegex(RuntimeError, "every architecture"):
                    module.check(Path("provider"), [good])

    def test_export_parity_is_per_architecture_and_nonempty(self):
        module = self.symbol_module("test_provider_release_symbols")
        with tempfile.TemporaryDirectory() as temporary:
            provider = touch(Path(temporary), "provider")
            def output(*args):
                if args[0] == "lipo":
                    return "arm64 x86_64"
                if "-mU" in args:
                    return ""
                arch = args[2]
                after = Path(args[-1]) != provider
                symbols = ("_one", "_two") if (arch == "arm64") != after else ("_one",)
                return "".join("00000000 T " + name + "\n" for name in symbols)
            with mock.patch.object(module, "run", side_effect=output), \
                 mock.patch.object(module.subprocess, "run"):
                self.assertTrue(module.check(provider), "union equality hid changed exports")
            with mock.patch.object(module, "run", side_effect=lambda *args: "arm64" if args[0] == "lipo" else ""):
                with self.assertRaisesRegex(RuntimeError, "no usable exports"):
                    module.exports(provider)

    def test_intel_evidence_requires_and_checksums_the_sidecar(self):
        text = (SCRIPT_DIR.parent / ".github/workflows/gpu-macos.yml").read_text()
        intel = text.split("      - name: Build the Intel SDK twice", 1)[1].split("\n  sterile-consumer:", 1)[0]
        for command in ('test -s "$input/$sidecar"', 'test -s "$second/$sidecar"',
                        'shasum -a 256 "$archive" "$sidecar" install.sh install_core.py',
                        '${{ runner.temp }}/vellum-sdk-*-darwin-x64-provider.dSYM.zip'):
            self.assertTrue(command in intel, command)

    def test_workflow_retains_sidecars_and_validates_them_on_trusted_host(self):
        root = SCRIPT_DIR.parent
        workflow = (root / ".github/workflows/gpu-macos.yml").read_text()
        for name in ("sdk-first", "sdk-second"):
            self.assertTrue(f"{name}/*-provider.dSYM.zip" in workflow, "mismatch upload omits provider sidecars")
        self.assertTrue('for file in "$ARCHIVE" "${ARCHIVE%.tar.gz}-provider.dSYM.zip"' in workflow, "package omits provider sidecar")
        release = (root / ".github/workflows/sdk-release.yml").read_text()
        self.assertIn('receipt = validate_provider_sidecar(root / "gpu" / assets[0], root / "gpu" / assets[1])', release)
        self.assertIn('${{ runner.temp }}/trusted-provider-debug.json', release)


class NativeConfigureOptions(unittest.TestCase):
    def test_release_symbol_registration_matches_single_config_build_type(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.20)\n"
                "project(config-test NONE)\n"
                "enable_testing()\n"
                "string(TOUPPER \"${CMAKE_BUILD_TYPE}\" _vellum_build_type_upper)\n"
                "if(CMAKE_CONFIGURATION_TYPES)\n"
                "  add_test(NAME provider-release-symbols CONFIGURATIONS Release COMMAND true)\n"
                "elseif(_vellum_build_type_upper STREQUAL \"RELEASE\")\n"
                "  add_test(NAME provider-release-symbols COMMAND true)\n"
                "endif()\n",
                encoding="utf-8",
            )
            for configuration, expected in (("Release", True), ("release", True),
                                            ("Debug", False), ("RelWithDebInfo", False)):
                build = root / configuration
                result = subprocess.run(
                    ["cmake", "-G", "Unix Makefiles", "-S", str(root), "-B", str(build),
                     f"-DCMAKE_BUILD_TYPE={configuration}"],
                    check=True, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0)
                registered = "provider-release-symbols" in (
                    build / "CTestTestfile.cmake"
                ).read_text(encoding="utf-8")
                self.assertEqual(registered, expected, configuration)
            multi = root / "multi"
            subprocess.run(
                ["cmake", "-G", "Ninja Multi-Config", "-S", str(root), "-B", str(multi)],
                check=True, capture_output=True, text=True,
            )
            release = subprocess.run(
                ["ctest", "--test-dir", str(multi), "-N", "-C", "Release"],
                check=True, capture_output=True, text=True,
            )
            debug = subprocess.run(
                ["ctest", "--test-dir", str(multi), "-N", "-C", "Debug"],
                check=True, capture_output=True, text=True,
            )
            self.assertIn("provider-release-symbols", release.stdout)
            self.assertNotIn("provider-release-symbols", debug.stdout)

    def test_provider_release_build_keeps_debug_information_for_dsym(self):
        cmake = (SCRIPT_DIR.parent / "cmake/VellumSkiaDawn.cmake").read_text(encoding="utf-8")
        self.assertIn(
            'target_compile_options(vellum-skia-dawn-provider PRIVATE\n'
            '        "$<$<CONFIG:Release>:-g>")',
            cmake,
        )
        source = inspect.getsource(builder.build)
        self.assertIn('run([strip_tool, "-S", str(provider_binary)])', source)

    def test_provider_release_symbols_test_is_release_only(self):
        cmake = (SCRIPT_DIR.parent / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn(
            'if(CMAKE_CONFIGURATION_TYPES)\n'
            "                add_test(NAME vellum.provider-release-symbols CONFIGURATIONS Release\n",
            cmake,
        )
        self.assertIn(
            'string(TOUPPER "${CMAKE_BUILD_TYPE}" _vellum_build_type_upper)\n'
            '            if(CMAKE_CONFIGURATION_TYPES)',
            cmake,
        )
        self.assertIn(
            'elseif(_vellum_build_type_upper STREQUAL "RELEASE")\n'
            "                add_test(NAME vellum.provider-release-symbols\n",
            cmake,
        )

    def test_installed_baked_emitter_enters_executable_normalization(self):
        with tempfile.TemporaryDirectory() as temporary:
            bin_dir = Path(temporary) / "bin"
            emitter = touch(bin_dir, "vellum-design-emit")
            self.assertIn(emitter, builder.executables_to_normalize(bin_dir))

    def test_native_build_enables_the_rmlui_package_and_its_vellum_renderer(self):
        options = builder.sdk_profile("darwin-arm64").configure_options(Path("/locked/skia.tar.gz"))
        self.assertIn("-DVELLUM_ENABLE_RMLUI=ON", options)
        self.assertIn("-DVELLUM_RMLUI_VELLUM_RENDERER=ON", options)
        self.assertIn("-DVELLUM_ENABLE_MIRROR=ON", options)
        self.assertIn("-DVELLUM_ENABLE_DRACO=ON", options)
        self.assertIn("-DVELLUM_SKIA_ARCHIVE=/locked/skia.tar.gz", options)

    def test_build_configures_installs_and_checks_through_the_helpers(self):
        source = inspect.getsource(builder.build)
        self.assertIn("profile.configure_options(skia_archive)", source)
        self.assertIn("remove_install_component(", source)
        self.assertIn("check_profile_install(install_tree, profile, target)", source)
        checks = inspect.getsource(builder.check_profile_install)
        self.assertIn("missing_package_files(install_tree, RMLUI_PACKAGE_FILES)", checks)
        self.assertIn("upstream_rmlui_leaks(install_tree)", checks)


class PackageFiles(unittest.TestCase):
    def test_the_package_list_names_both_cmake_packages_entry_points(self):
        self.assertIn("lib/cmake/VellumRmlUi/VellumRmlUiConfig.cmake", builder.RMLUI_PACKAGE_FILES)
        self.assertIn(
            "lib/cmake/VellumRmlUi/VellumRmlUiVellumRendererTargets.cmake",
            builder.RMLUI_PACKAGE_FILES,
        )

    def test_a_complete_tree_is_missing_nothing(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            for relative in builder.RMLUI_PACKAGE_FILES:
                touch(tree, relative)
            self.assertEqual(builder.missing_package_files(tree, builder.RMLUI_PACKAGE_FILES), [])

    def test_a_tree_without_the_rmlui_package_names_every_missing_file(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            touch(tree, "lib/cmake/Vellum/VellumConfig.cmake")
            self.assertEqual(
                builder.missing_package_files(tree, builder.RMLUI_PACKAGE_FILES),
                list(builder.RMLUI_PACKAGE_FILES),
            )


class MirrorTargets(unittest.TestCase):
    def test_a_mirror_package_exporting_mirror_view_core_is_complete(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            targets = tree / builder.MIRROR_CMAKE_PACKAGE / "VellumMirrorTargets.cmake"
            targets.parent.mkdir(parents=True)
            targets.write_text("add_library(Vellum::MirrorView_core SHARED IMPORTED)\n", encoding="utf-8")
            self.assertEqual(builder.missing_mirror_targets(tree), [])

    def test_a_mirror_package_without_mirror_view_core_names_it(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            targets = tree / builder.MIRROR_CMAKE_PACKAGE / "VellumMirrorTargets.cmake"
            targets.parent.mkdir(parents=True)
            targets.write_text("add_library(Vellum::MirrorCanvas SHARED IMPORTED)\n", encoding="utf-8")
            # The target in Vellum's own package does not count: consumers reach
            # it through the mirror's package.
            touch(tree, "lib/cmake/Vellum/VellumTargets.cmake").write_text(
                "add_library(Vellum::MirrorView_core SHARED IMPORTED)\n", encoding="utf-8")
            self.assertEqual(builder.missing_mirror_targets(tree), ["Vellum::MirrorView_core"])

    def test_a_reference_to_mirror_view_core_does_not_export_it(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            targets = tree / builder.MIRROR_CMAKE_PACKAGE / "VellumMirrorTargets.cmake"
            targets.parent.mkdir(parents=True)
            targets.write_text("set(VELLUM_TARGET Vellum::MirrorView_core)\n", encoding="utf-8")
            self.assertEqual(builder.missing_mirror_targets(tree), ["Vellum::MirrorView_core"])

    def test_a_longer_exported_target_name_does_not_match(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            targets = tree / builder.MIRROR_CMAKE_PACKAGE / "VellumMirrorTargets.cmake"
            targets.parent.mkdir(parents=True)
            targets.write_text(
                "add_library(Vellum::MirrorView_core_extra SHARED IMPORTED)\n",
                encoding="utf-8",
            )
            self.assertEqual(builder.missing_mirror_targets(tree), ["Vellum::MirrorView_core"])

    def test_build_refuses_an_archive_without_the_mirror_targets(self):
        self.assertIn("check_profile_install(install_tree, profile, target)", inspect.getsource(builder.build))
        self.assertIn("missing_mirror_targets(install_tree)", inspect.getsource(builder.check_profile_install))
        self.assertIn("MirrorView_core", builder.MIRROR_REQUIRED_TARGETS)


class ShippedTestSettings(unittest.TestCase):
    def check(self, *names: bytes) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            library = Path(temporary) / "lib" / "libexample.a"
            library.parent.mkdir()
            library.write_bytes(b"\x00\xff" + b"\x00".join(names) + b"\x00")
            builder.check_test_settings(Path(temporary))

    def test_the_two_window_settings_may_ship(self) -> None:
        self.check(b"VELLUM_TEST_OFFSCREEN", b"VELLUM_TEST_SHOW_WINDOWS")

    def test_every_other_setting_is_refused(self) -> None:
        for name in (b"VELLUM_TEST_GPU_STARTS_FAIL", b"VELLUM_TEST_OFFSCREEN_2", b"VELLUM_TEST_"):
            with self.subTest(name=name), self.assertRaisesRegex(
                    builder.ArtifactError, f"{name.decode()} in lib/libexample.a"):
                self.check(b"VELLUM_TEST_OFFSCREEN", name)

    def test_the_build_checks_the_payload_before_it_is_archived(self) -> None:
        source = inspect.getsource(builder.build)
        self.assertLess(source.index("copy_payload("), source.index("check_test_settings(payload)"))
        self.assertLess(source.index("check_test_settings(payload)"), source.index("write_archive(payload"))


class UpstreamLeaks(unittest.TestCase):
    def test_rmlui_headers_and_archives_are_leaks(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            touch(tree, "include/RmlUi/Core.h")
            touch(tree, "lib/librmlui.a")
            touch(tree, "lib/cmake/RmlUi/RmlUiConfig.cmake")
            touch(tree, "lib/libvellum-rmlui-core.0.1.dylib")
            self.assertEqual(
                builder.upstream_rmlui_leaks(tree),
                ["include/RmlUi/Core.h", "lib/cmake/RmlUi/RmlUiConfig.cmake", "lib/librmlui.a"],
            )

    def test_lua_archives_are_leaks(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            touch(tree, "lib/liblua.a")
            touch(tree, "lib/libvellum-rmlui-lua.a")
            touch(tree, "include/lua.h")
            self.assertEqual(
                builder.upstream_rmlui_leaks(tree),
                ["include/lua.h", "lib/liblua.a", "lib/libvellum-rmlui-lua.a"],
            )

    def test_upstream_paths_are_recognized_and_vellum_paths_are_not(self):
        for relative in ("include/RmlUi/Core.h", "include/RmlUi/Core/Box.h", "lib/librmlui.a",
                         "lib/librmlui_debugger.a", "lib/cmake/RmlUi/RmlUiConfig.cmake",
                         "lib/cmake/RmlUi/Modules/FindLuaJIT.cmake", "include/freetype2/ft2build.h",
                         "lib/libfreetype.a", "include/luaconf.h", "lib/liblua.a",
                         "lib/libvellum-rmlui-lua.a"):
            self.assertTrue(builder.is_upstream_rmlui_path(relative), relative)
        for relative in ("lib/libvellum-rmlui-core.dylib", "include/vellum/rmlui/backend.hpp",
                         "lib/cmake/VellumRmlUi/VellumRmlUiConfig.cmake",
                         "lib/cmake/Vellum/VellumConfig.cmake", "lib/libvellum-gpu.dylib",
                         "share/doc/VellumRmlUi/RmlUi-LICENSE.txt"):
            self.assertFalse(builder.is_upstream_rmlui_path(relative), relative)

    def test_the_vellum_rmlui_package_is_not_a_leak(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            for relative in builder.RMLUI_PACKAGE_FILES:
                touch(tree, relative)
            touch(tree, "include/vellum/rmlui/session.hpp")
            touch(tree, "lib/libvellum-rmlui-core.0.1.dylib")
            self.assertEqual(builder.upstream_rmlui_leaks(tree), [])


class PackageCMakeTests(unittest.TestCase):
    PROFILE = object()

    def test_both_published_macos_sdks_use_the_cmake_the_source_pins(self):
        for target in ("darwin-arm64", "darwin-x64"):
            with self.subTest(target=target), \
                 mock.patch.object(builder.pinned_cmake, "provide",
                                   return_value=(Path("/pinned/cmake"), "4.3.3")) as provide:
                self.assertEqual(builder.package_cmake(builder.REPO, target, self.PROFILE, Path("/work")), "/pinned/cmake")
                provide.assert_called_once_with(builder.REPO, Path("/work"))

    def test_other_builds_use_the_cmake_on_path_and_fetch_nothing(self):
        for target, profile in (("darwin-arm64", None), ("linux-x64", self.PROFILE),
                                ("windows-x64", self.PROFILE), ("ios-device-arm64", self.PROFILE)):
            with self.subTest(target=target), mock.patch.object(builder.pinned_cmake, "provide") as provide:
                self.assertEqual(builder.package_cmake(builder.REPO, target, profile, Path("/work")), "cmake")
                provide.assert_not_called()

    def test_an_unavailable_pin_stops_the_build_instead_of_using_path(self):
        for error in (builder.pinned_cmake.PinnedCMakeError("digest"), tarfile.ReadError("cut short"), EOFError()):
            with self.subTest(error=error), \
                 mock.patch.object(builder.pinned_cmake, "provide", side_effect=error), \
                 self.assertRaisesRegex(builder.ArtifactError, "pinned CMake is unavailable"):
                builder.package_cmake(builder.REPO, "darwin-x64", self.PROFILE, Path("/work"))

    def test_the_component_install_uses_the_same_cmake(self):
        with tempfile.TemporaryDirectory() as text, mock.patch.object(builder, "run") as run:
            root = Path(text)
            builder.remove_install_component(root / "build", root / "tree", "X", root / "scratch", "/pinned/cmake")
            self.assertEqual(run.call_args.args[0][:2], ["/pinned/cmake", "--install"])


class RemoveInstallComponent(unittest.TestCase):
    def fake_install(self, files):
        def run(arguments, *, cwd=None):
            self.assertEqual(arguments[:2], ["cmake", "--install"])
            self.assertIn("--component", arguments)
            prefix = Path(arguments[arguments.index("--prefix") + 1])
            for relative in files:
                touch(prefix, relative)
        return run

    def test_removes_the_component_files_and_the_directories_they_empty(self):
        with tempfile.TemporaryDirectory() as text:
            root = Path(text)
            tree = root / "install"
            upstream = ["include/RmlUi/Core.h", "include/RmlUi/Core/Box.h", "lib/librmlui.a"]
            for relative in upstream:
                touch(tree, relative)
            touch(tree, "lib/libvellum-gpu.dylib")
            touch(tree, "lib/cmake/Vellum/VellumConfig.cmake")
            with mock.patch.object(builder, "run", self.fake_install(upstream)):
                removed = builder.remove_install_component(
                    root / "build", tree, "VellumRmlUiUpstream", root / "scratch")
            self.assertEqual(removed, sorted(upstream))
            self.assertFalse((tree / "include").exists())
            self.assertTrue((tree / "lib/libvellum-gpu.dylib").is_file())
            self.assertTrue((tree / "lib/cmake/Vellum/VellumConfig.cmake").is_file())
            self.assertFalse((root / "scratch").exists())

    def test_an_empty_component_removes_nothing(self):
        with tempfile.TemporaryDirectory() as text:
            root = Path(text)
            tree = root / "install"
            touch(tree, "lib/libvellum-gpu.dylib")
            with mock.patch.object(builder, "run", self.fake_install([])):
                removed = builder.remove_install_component(
                    root / "build", tree, "VellumRmlUiUpstream", root / "scratch")
            self.assertEqual(removed, [])
            self.assertTrue((tree / "lib/libvellum-gpu.dylib").is_file())

    def test_refuses_a_component_that_installs_anything_but_rmlui_files(self):
        for stray in ("lib/libvellum-rmlui-core.dylib", "include/vellum/rmlui/x.hpp"):
            with self.subTest(stray=stray), tempfile.TemporaryDirectory() as text:
                root = Path(text)
                tree = root / "install"
                touch(tree, "include/RmlUi/Core.h")
                touch(tree, stray)
                files = ["include/RmlUi/Core.h", stray]
                with mock.patch.object(builder, "run", self.fake_install(files)):
                    with self.assertRaisesRegex(builder.ArtifactError, stray):
                        builder.remove_install_component(
                            root / "build", tree, "VellumRmlUiUpstream", root / "scratch")
                # Refused before anything is removed.
                self.assertTrue((tree / stray).is_file())
                self.assertTrue((tree / "include/RmlUi/Core.h").is_file())

    def test_refuses_a_component_that_shares_a_package_file(self):
        with tempfile.TemporaryDirectory() as text:
            root = Path(text)
            tree = root / "install"
            shared = "lib/cmake/VellumRmlUi/VellumRmlUiConfig.cmake"
            touch(tree, shared)
            with mock.patch.object(builder, "run", self.fake_install([shared])):
                with self.assertRaises(builder.ArtifactError):
                    builder.remove_install_component(
                        root / "build", tree, "VellumRmlUiUpstream", root / "scratch")
            self.assertTrue((tree / shared).is_file())


class NormalizeMachoDylibs(unittest.TestCase):
    def test_each_real_dylib_is_normalized_once_and_symlinks_are_skipped(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            real = touch(tree, "lib/libvellum-rmlui-core.0.1.10.dylib")
            (tree / "lib/libvellum-rmlui-core.0.1.dylib").symlink_to(real.name)
            (tree / "lib/libvellum-rmlui-core.dylib").symlink_to("libvellum-rmlui-core.0.1.dylib")
            touch(tree, "lib/libvellum-gpu.dylib")
            normalized, signed = [], []
            with mock.patch.object(builder.shutil, "which", return_value="/usr/bin/codesign"), \
                 mock.patch.object(builder, "canonicalize_macho_temp_root",
                                   side_effect=lambda path: normalized.append(path.name)), \
                 mock.patch.object(builder, "rewrite_macho_uuid"), \
                 mock.patch.object(builder, "clear_macho_signature_padding") as cleared, \
                 mock.patch.object(builder, "run",
                                   side_effect=lambda arguments, **_: signed.append(Path(arguments[-1]).name)):
                builder.normalize_macho_dylibs(tree, "0" * 40, "darwin-arm64")
            self.assertEqual(normalized, ["libvellum-gpu.dylib", "libvellum-rmlui-core.0.1.10.dylib"])
            self.assertEqual(sorted(set(signed)), normalized)
            self.assertEqual([call.args[0].name for call in cleared.call_args_list], normalized)


@unittest.skipUnless(sys.platform == "darwin", "needs the Apple linker, strip and codesign")
class ReproducibleMachO(unittest.TestCase):
    """Two builds of one source under different temporary roots must match."""

    def build(self, root: Path, *flags: str) -> Path:
        source = root / "source.cpp"
        source.write_text("".join(f"int value_{n}() {{ return {n}; }}\n" for n in range(400))
                          + "int main() { return value_7(); }\n")
        built = root / "built"
        for command in (
            ["c++", "-arch", "x86_64", "-g", "-c", str(source), "-o", str(root / "source.o")],
            ["c++", "-arch", "x86_64", *flags, str(root / "source.o"), "-o", str(built),
             f"-Wl,-rpath,{root}/lib"],
        ):
            subprocess.run(command, check=True, capture_output=True)
        return built

    def pair(self, name: str, *flags: str) -> list[Path]:
        paths = []
        for token in ("aaaaaaaa", "bbbbbbbb"):
            root = self.root / f"vellum-sdk-artifact-{token}"
            root.mkdir()
            built = self.build(root, *flags)
            installed = root / "install" / name
            installed.parent.mkdir(parents=True)
            shutil.copy2(built, installed)
            paths.append(installed)
        return paths

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_a_dylib_signed_before_and_after_strip_is_identical(self):
        paths = self.pair("lib/libvellum-skia-dawn-provider-x.dylib", "-dynamiclib")
        self.assertNotEqual(paths[0].read_bytes(), paths[1].read_bytes())
        for path in paths:
            tree = path.parents[1]
            builder.normalize_macho_dylibs(tree, "0" * 40, "darwin-x64", canonicalize_paths=False)
            builder.run(["strip", "-S", str(path)])
            builder.normalize_macho_dylibs(tree, "0" * 40, "darwin-x64")
        self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())

    def test_the_intel_probe_is_identical(self):
        paths = self.pair("bin/vellum-gpu-adapter-probe")
        for path in paths:
            builder.run(["strip", "-S", str(path)])
        self.assertNotEqual(paths[0].read_bytes(), paths[1].read_bytes())
        for path in paths:
            builder.normalize_darwin_binaries(
                path.parents[1], "0" * 40, "darwin-x64", builder.sdk_profile("darwin-x64"))
        self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())

    def test_padding_is_cleared_and_the_signature_still_verifies(self):
        path = self.pair("bin/tool")[0]
        subprocess.run(["codesign", "--force", "--sign", "-", str(path)], check=True, capture_output=True)
        data = bytearray(path.read_bytes())
        offset = 32
        for _ in range(struct.unpack_from("<I", data, 16)[0]):
            command, size = struct.unpack_from("<II", data, offset)
            if command == 0x1D:
                start, reserved = struct.unpack_from("<II", data, offset + 8)
            offset += size
        used = struct.unpack_from(">I", data, start + 4)[0]
        self.assertGreater(reserved, used)
        data[start + used:start + reserved] = b"\xa5" * (reserved - used)
        path.write_bytes(data)
        builder.clear_macho_signature_padding(path)
        cleared = path.read_bytes()
        self.assertEqual(cleared[start + used:start + reserved], bytes(reserved - used))
        self.assertEqual(cleared[:start + used], bytes(data[:start + used]))
        subprocess.run(["codesign", "--verify", "--strict", str(path)], check=True, capture_output=True)

    def test_an_unsigned_binary_is_refused(self):
        path = self.pair("bin/tool")[0]
        with self.assertRaisesRegex(builder.ArtifactError, "exactly one LC_CODE_SIGNATURE"):
            builder.clear_macho_signature_padding(path)



TEMP_A = b"/tmp/vellum-sdk-artifact-abcdef/src/x.cpp\0"
TEMP_B = b"/tmp/vellum-sdk-artifact-zyxw98/src/x.cpp\0"


def make_elf(*, machine=62, build_ids=1, runpath=b"", build_id=b"\xaa" * 20,
             temp=TEMP_A) -> bytes:
    """A minimal little-endian ELF64 shared object: notes, strings, dynamic, section table."""

    notes = b"".join(struct.pack("<III", 4, len(build_id), 3) + b"GNU\0" + build_id
                     for _ in range(build_ids))
    notes += struct.pack("<III", 4, 4, 1) + b"GNU\0" + b"\0" * 4  # an ABI-tag note
    strings = b"\0" + runpath + b"\0" + temp
    strings += b"\0" * (-len(strings) % 8)
    dynamic = (struct.pack("<qQ", 29, 1) if runpath else b"") + struct.pack("<qQ", 0, 0)
    notes_at = 64
    strings_at = notes_at + len(notes) + (-(notes_at + len(notes)) % 8)
    dynamic_at = strings_at + len(strings)
    sections_at = dynamic_at + len(dynamic)
    header = bytearray(64)
    header[:8] = b"\x7fELF\x02\x01\x01\x00"
    struct.pack_into("<HH", header, 16, 3, machine)
    struct.pack_into("<Q", header, 0x28, sections_at)
    struct.pack_into("<HHH", header, 0x3A, 64, 4, 0)

    def section(kind, offset, size, link=0):
        value = bytearray(64)
        struct.pack_into("<I", value, 4, kind)
        struct.pack_into("<QQ", value, 24, offset, size)
        struct.pack_into("<I", value, 40, link)
        return bytes(value)

    body = bytearray(header)
    body += notes + b"\0" * (strings_at - notes_at - len(notes))
    body += strings + dynamic
    body += section(0, 0, 0) + section(7, notes_at, len(notes)) + \
        section(3, strings_at, len(strings)) + section(6, dynamic_at, len(dynamic), 2)
    return bytes(body)


def make_pe(*, machine=0x8664, magic=0x20B, stamp=0x12345678, guid=b"\x11" * 16,
            temp=TEMP_A) -> bytes:
    """A minimal PE32+ DLL: one section holding an export and a CodeView debug directory."""

    data = bytearray(0x400)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x40)
    data[0x40:0x44] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", data, 0x44, machine, 1, stamp, 0, 0, 240, 0x2022)
    optional = 0x58
    struct.pack_into("<H", data, optional, magic)
    struct.pack_into("<I", data, optional + 108, 16)
    struct.pack_into("<II", data, optional + 112, 0x1000, 40)          # export directory
    struct.pack_into("<II", data, optional + 112 + 6 * 8, 0x1040, 28)  # debug directory
    table = optional + 240
    data[table:table + 8] = b".rdata\0\0"
    struct.pack_into("<IIII", data, table + 8, 0x200, 0x1000, 0x200, 0x200)
    struct.pack_into("<I", data, 0x200 + 4, stamp)  # export TimeDateStamp
    record = b"RSDS" + guid + struct.pack("<I", 1) + temp
    struct.pack_into("<IIHHIIII", data, 0x240, 0, stamp, 0, 0, 2, len(record), 0x1080, 0x280)
    data[0x280:0x280 + len(record)] = record
    return bytes(data)


def write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


COMMIT = "0123456789abcdef0123456789abcdef01234567"


class TemporaryRootCanonicalization(unittest.TestCase):
    def test_matches_python_temporary_directory_names(self):
        with tempfile.TemporaryDirectory(prefix="vellum-sdk-artifact-") as temporary:
            path = Path(temporary) / "binary"
            path.write_bytes(Path(temporary).name.encode() + b"/src/x.cpp\0")
            builder.canonicalize_macho_temp_root(path)
            self.assertEqual(path.read_bytes(), builder.MACHO_TEMP_ROOT + b"/src/x.cpp\0")


class NormalizeElf(unittest.TestCase):
    def normalized(self, data: bytes, relative="lib/libvellum-gpu.so", target="linux-x64") -> bytes:
        with tempfile.TemporaryDirectory() as text:
            path = write(Path(text), relative, data)
            builder.normalize_elf_binary(path, relative, COMMIT, target)
            return path.read_bytes()

    def test_two_builds_with_different_build_ids_and_roots_normalize_identically(self):
        first = self.normalized(make_elf(build_id=b"\x01" * 20, temp=TEMP_A))
        second = self.normalized(make_elf(build_id=b"\x02" * 20, temp=TEMP_B))
        self.assertEqual(first, second)
        self.assertNotIn(b"abcdefgh", first)
        self.assertIn(builder.native_identity("vellum-elf", "lib/libvellum-gpu.so", COMMIT,
                                              "linux-x64")[:20], first)

    def test_the_identity_differs_by_install_path_commit_and_target(self):
        base = self.normalized(make_elf())
        self.assertNotEqual(base, self.normalized(make_elf(), relative="lib/other.so"))
        self.assertNotEqual(base, self.normalized(make_elf(machine=183), target="linux-arm64"))

    def test_a_relative_runpath_is_accepted_and_an_absolute_one_refused(self):
        self.normalized(make_elf(runpath=b"$ORIGIN/../lib"))
        with self.assertRaisesRegex(builder.ArtifactError, "absolute library paths"):
            self.normalized(make_elf(runpath=b"$ORIGIN:/home/runner/work/build/lib"))
        for runpath in (b"$ORIGIN_BAD/lib", b"${ORIGIN_BAD}/lib"):
            with self.subTest(runpath=runpath), \
                    self.assertRaisesRegex(builder.ArtifactError, "absolute library paths"):
                self.normalized(make_elf(runpath=runpath))

    def test_empty_runpath_components_are_refused(self):
        for runpath in (b":$ORIGIN", b"$ORIGIN:", b"$ORIGIN::lib"):
            with self.subTest(runpath=runpath), \
                    self.assertRaisesRegex(builder.ArtifactError, "absolute library paths"):
                self.normalized(make_elf(runpath=runpath))

    def test_a_file_without_exactly_one_build_id_is_refused(self):
        for count in (0, 2):
            with self.subTest(count=count), \
                    self.assertRaisesRegex(builder.ArtifactError, "exactly one GNU build-id"):
                self.normalized(make_elf(build_ids=count))

    def test_a_file_for_another_machine_is_refused(self):
        with self.assertRaisesRegex(builder.ArtifactError, "not built for linux-x64"):
            self.normalized(make_elf(machine=183))

    def test_a_32_bit_file_is_refused(self):
        data = bytearray(make_elf())
        data[4] = 1
        with self.assertRaisesRegex(builder.ArtifactError, "ELF64"):
            self.normalized(bytes(data))


def with_load_config(data: bytes, *, chpe: int, size: int = 0x138) -> bytes:
    """make_pe's image with a load configuration in its section."""

    image = bytearray(data) + bytes(0x200)
    struct.pack_into("<IIII", image, 0x58 + 240 + 8, 0x400, 0x1000, 0x400, 0x200)
    struct.pack_into("<II", image, 0x58 + 112 + 10 * 8, 0x1200, size)
    struct.pack_into("<I", image, 0x400, size)
    if size >= 0xD0:
        struct.pack_into("<Q", image, 0x400 + 0xC8, chpe)
    return bytes(image)


def coff_library(*members: tuple[str, bytes]) -> bytes:
    data = b"!<arch>\n"
    for name, body in members:
        data += name.encode().ljust(16) + b"0".ljust(12) + b"0".ljust(6) * 2 + b"644".ljust(8)
        data += str(len(body)).encode().ljust(10) + b"`\n" + body + b"\n" * (len(body) % 2)
    return data


def coff_object(machine: int) -> bytes:
    return struct.pack("<HHIIIHH", machine, 0, 0, 0, 0, 0, 0)


def short_import(machine: int) -> bytes:
    return struct.pack("<HHHHIIHH", 0, 0xFFFF, 0, machine, 0, 5, 0, 0) + b"f\0d.\0"


X64, ARM64, ARM64EC, ARM64X = 0x8664, 0xAA64, 0xA641, 0xA64E


class WindowsArm64Binaries(unittest.TestCase):
    """A windows-arm64 tree holds only ARM64 code; x64 and ARM64EC are other ABIs."""

    def normalize(self, relative: str, data: bytes, target="windows-arm64") -> list[str]:
        with tempfile.TemporaryDirectory() as text:
            write(Path(text), relative, data)
            return builder.normalize_native_binaries(Path(text), COMMIT, target, {})

    def test_an_arm64_image_is_normalized(self):
        for data in (make_pe(machine=ARM64), with_load_config(make_pe(machine=ARM64), chpe=0),
                     # A load configuration too short to have the field.
                     with_load_config(make_pe(machine=ARM64), chpe=0, size=0x70)):
            self.assertEqual(self.normalize("bin/vellum.dll", data), ["bin/vellum.dll"])

    def test_an_image_of_another_machine_is_refused(self):
        for machine in (X64, ARM64EC, ARM64X):
            with self.subTest(machine=hex(machine)), \
                    self.assertRaisesRegex(builder.ArtifactError, "not built for windows-arm64"):
                self.normalize("bin/vellum.dll", make_pe(machine=machine))

    def test_an_image_with_arm64ec_code_is_refused_whatever_machine_it_names(self):
        # A linked ARM64X image names ARM64 and an ARM64EC image names x64.
        for machine, target in ((ARM64, "windows-arm64"), (X64, "windows-x64")):
            data = with_load_config(make_pe(machine=machine), chpe=0x180001000)
            with self.subTest(target=target), \
                    self.assertRaisesRegex(builder.ArtifactError, f"ARM64EC code and is not built for {target}"):
                self.normalize("bin/vellum.dll", data, target)

    def test_a_signed_vendor_image_with_arm64ec_code_is_refused(self):
        data = with_load_config(make_pe(machine=ARM64), chpe=0x180001000)
        listed = {"bin/vendor.dll": hashlib.sha256(data).hexdigest()}
        with tempfile.TemporaryDirectory() as text:
            write(Path(text), "bin/vendor.dll", data)
            with self.assertRaisesRegex(builder.ArtifactError, "ARM64EC code"):
                builder.normalize_native_binaries(Path(text), COMMIT, "windows-arm64", listed)

    def test_an_arm64_library_passes_with_the_linkers_tables(self):
        self.assertEqual(self.normalize("lib/vellum.lib", coff_library(
            ("/", b"\0\0\0\0"), ("//", b"long name.obj\0"), ("/<XFGHASHMAP>/", b"\0\0\0\0"),
            ("a.obj/", coff_object(ARM64)), ("/0", short_import(ARM64)))), [])

    def test_a_library_member_of_another_machine_is_refused(self):
        for machine in (X64, ARM64EC, ARM64X):
            for name, body in (("a.obj/", coff_object(machine)), ("/0", coff_object(machine)),
                               ("d.dll/", short_import(machine))):
                data = coff_library(("/", b"\0\0\0\0"), ("ok.obj/", coff_object(ARM64)), (name, body))
                with self.subTest(machine=hex(machine), name=name), \
                        self.assertRaisesRegex(builder.ArtifactError, "member not built for windows-arm64"):
                    self.normalize("lib/vellum.lib", data)

    def test_a_truncated_library_is_refused(self):
        whole = coff_library(("a.obj/", coff_object(ARM64)))
        for data, message in ((whole[:-1], "truncated member"), (whole[:40], "malformed member header")):
            with self.subTest(message=message), self.assertRaisesRegex(builder.ArtifactError, message):
                self.normalize("lib/vellum.lib", data)


class WebAssemblyHasNoSdkArchive(unittest.TestCase):
    def test_a_build_that_names_a_webassembly_target_is_refused_before_it_configures(self):
        with tempfile.TemporaryDirectory() as text:
            native = write(Path(text), "skia.zip", b"native renderer archive")
            for target in ("wasm32", "wasm32-simd"):
                for skia in ([], ["--skia-archive", str(native)]):
                    args = builder.parser().parse_args(["--target", target, "--output-dir", text, *skia])
                    with self.subTest(target=target, skia=bool(skia)), \
                            mock.patch.object(builder, "verify_cli_identity"), \
                            mock.patch.object(builder, "source_identity", return_value=(COMMIT, True)), \
                            mock.patch.object(builder, "run", side_effect=AssertionError("ran a command")), \
                            self.assertRaisesRegex(builder.ArtifactError, "has no SDK archive: .*--web-payload"):
                        builder.build(args)

    def test_the_locked_webassembly_renderers_carry_no_dawn(self):
        # Both profiles need Vellum::Gpu, which links Dawn. If a WebAssembly row
        # gains it, the refusal above has to be decided again.
        lock = json.loads((Path(builder.__file__).parents[1] / "gpu-runtime/renderer-lock.json").read_text())
        rows = {key: row for key, row in lock["platforms"].items() if key.startswith("wasm")}
        self.assertEqual(set(rows), set(builder.WEBASSEMBLY_RENDERERS))
        for key, row in rows.items():
            self.assertNotIn("libdawn_combined.a", row["archives"], key)


class NormalizePe(unittest.TestCase):
    def normalized(self, data: bytes, relative="bin/vellum-gpu.dll", target="windows-x64") -> bytes:
        with tempfile.TemporaryDirectory() as text:
            path = write(Path(text), relative, data)
            builder.normalize_pe_binary(path, relative, COMMIT, target)
            return path.read_bytes()

    def test_two_builds_with_different_stamps_guids_and_roots_normalize_identically(self):
        first = self.normalized(make_pe(stamp=1, guid=b"\x01" * 16, temp=TEMP_A))
        second = self.normalized(make_pe(stamp=2, guid=b"\x02" * 16, temp=TEMP_B))
        self.assertEqual(first, second)
        identity = builder.native_identity("vellum-pe", "bin/vellum-gpu.dll", COMMIT, "windows-x64")
        self.assertEqual(first[0x48:0x4C], identity[:4])          # COFF TimeDateStamp
        self.assertEqual(first[0x204:0x208], identity[:4])        # export TimeDateStamp
        self.assertEqual(first[0x244:0x248], identity[:4])        # debug TimeDateStamp
        self.assertEqual(first[0x284:0x294], identity[4:20])      # CodeView GUID
        self.assertNotIn(b"abcdefgh", first)

    def test_the_image_checksum_is_recomputed(self):
        data = self.normalized(make_pe())
        checksum_offset = 0x58 + 64
        stored, = struct.unpack_from("<I", data, checksum_offset)
        self.assertNotEqual(stored, 0)
        self.assertEqual(stored, builder.pe_checksum(data, checksum_offset))
        self.assertNotEqual(stored, builder.pe_checksum(data[:-2] + b"\x01\x00", checksum_offset))

    def test_a_file_for_another_machine_is_refused(self):
        with self.assertRaisesRegex(builder.ArtifactError, "not built for windows-x64"):
            self.normalized(make_pe(machine=0xAA64))

    def test_a_pe32_file_is_refused(self):
        with self.assertRaisesRegex(builder.ArtifactError, "PE32\\+"):
            self.normalized(make_pe(magic=0x10B))

    def test_a_signed_file_is_refused(self):
        data = bytearray(make_pe())
        struct.pack_into("<II", data, 0x58 + 112 + 4 * 8, 0x300, 0x100)
        with self.assertRaisesRegex(builder.ArtifactError, "carries a signature"):
            self.normalized(bytes(data))

    def test_a_malformed_codeview_record_is_refused(self):
        data = bytearray(make_pe())
        data[0x280:0x284] = b"NB10"
        with self.assertRaisesRegex(builder.ArtifactError, "CodeView"):
            self.normalized(bytes(data))


class NormalizeNativeBinaries(unittest.TestCase):
    def test_a_linux_tree_normalizes_each_real_elf_file_once(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            write(tree, "lib/libvellum-gpu.so", make_elf())
            (tree / "lib/libvellum-gpu.so.1").symlink_to("libvellum-gpu.so")
            write(tree, "bin/vellum-source-adapter", make_elf())
            touch(tree, "lib/cmake/Vellum/VellumConfig.cmake")
            normalized = builder.normalize_native_binaries(tree, COMMIT, "linux-x64", {})
            self.assertEqual(normalized, ["bin/vellum-source-adapter", "lib/libvellum-gpu.so"])

    def test_a_tree_carrying_another_platforms_format_is_refused(self):
        for target, relative, data in (("linux-x64", "bin/tool.exe", make_pe()),
                                       ("windows-x64", "lib/libx.so", make_elf())):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as text:
                write(Path(text), relative, data)
                with self.assertRaisesRegex(builder.ArtifactError, "carries an? (ELF|PE) file"):
                    builder.normalize_native_binaries(Path(text), COMMIT, target, {})

    def test_a_windows_tree_with_a_program_database_is_refused(self):
        with tempfile.TemporaryDirectory() as text:
            write(Path(text), "bin/vellum-gpu.dll", make_pe())
            touch(Path(text), "bin/vellum-gpu.pdb")
            with self.assertRaisesRegex(builder.ArtifactError, "program databases: bin/vellum-gpu.pdb"):
                builder.normalize_native_binaries(Path(text), COMMIT, "windows-x64", {})

    def test_a_target_without_elf_or_pe_binaries_is_refused(self):
        for target in ("darwin-arm64", "linux-riscv64"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as text, \
                    self.assertRaises(builder.ArtifactError):
                builder.normalize_native_binaries(Path(text), COMMIT, target, {})

    def test_the_build_normalizes_linux_and_windows_install_trees(self):
        source = inspect.getsource(builder.build)
        self.assertIn('if target.startswith(("linux-", "windows-", "android-")):\n'
                      "                normalize_native_binaries(install_tree, commit, target, "
                      "signed_vendor_binaries(target))", source)
        self.assertIn("static_archives(install_tree, target)", source)


class TargetsAndToolchains(unittest.TestCase):
    def test_x86_64_hosts_are_named_x64(self):
        for system, machine, expected in (("Linux", "x86_64", "linux-x64"),
                                          ("Windows", "AMD64", "windows-x64"),
                                          ("Linux", "aarch64", "linux-arm64"),
                                          ("Darwin", "arm64", "darwin-arm64")):
            with self.subTest(system=system, machine=machine), \
                    mock.patch.object(builder.platform, "system", return_value=system), \
                    mock.patch.object(builder.platform, "machine", return_value=machine):
                self.assertEqual(builder.target_name(), expected)

    def test_darwin_keeps_the_prefix_map_flags_for_every_language(self):
        temporary = Path("/nowhere/vellum-sdk-artifact-abcdefgh")
        flags = builder.deterministic_build_flags("darwin-arm64", temporary, "/vellum-sdk-artifact")
        expected = (f"-ffile-prefix-map={temporary}=/vellum-sdk-artifact "
                    f"-fmacro-prefix-map={temporary}=/vellum-sdk-artifact "
                    f"-fdebug-prefix-map={temporary}=/vellum-sdk-artifact")
        self.assertEqual(flags, {f"CMAKE_{language}_FLAGS": expected
                                 for language in ("C", "CXX", "OBJC", "OBJCXX")})

    def test_a_temporary_root_behind_a_link_is_mapped_in_both_spellings(self):
        # A macOS temporary directory is under /var, which links to /private/var.
        with tempfile.TemporaryDirectory() as text:
            real = Path(text).resolve() / "real"
            real.mkdir()
            link = real.with_name("link")
            link.symlink_to(real)
            flags = builder.deterministic_build_flags("darwin-x64", link, "/c")["CMAKE_CXX_FLAGS"].split()
        self.assertEqual(flags, [f"-f{kind}-prefix-map={root}=/c" for root in (link, real)
                                 for kind in ("file", "macro", "debug")])

    def test_linux_always_links_a_build_id(self):
        flags = builder.deterministic_build_flags("linux-x64", Path("/t"), "/c")
        self.assertEqual(flags["CMAKE_SHARED_LINKER_FLAGS"], "-Wl,--build-id=sha1")
        self.assertEqual(flags["CMAKE_EXE_LINKER_FLAGS"], "-Wl,--build-id=sha1")
        self.assertIn("-ffile-prefix-map=/t=/c", flags["CMAKE_CXX_FLAGS"])

    def test_windows_uses_brepro_without_replacing_msvc_defaults(self):
        flags = builder.deterministic_build_flags("windows-x64", Path("/t"), "/c")
        self.assertTrue(all(name.endswith("_INIT") for name in flags))
        self.assertEqual(set(flags.values()), {"/Brepro"})
        self.assertIn("CMAKE_CXX_FLAGS_INIT", flags)
        self.assertIn("CMAKE_SHARED_LINKER_FLAGS_INIT", flags)

    def test_windows_uses_the_visual_studio_generator_for_its_architecture(self):
        with mock.patch.object(builder.shutil, "which", return_value="/usr/bin/ninja"):
            self.assertEqual(builder.generator_options("windows-x64"), ["-A", "x64"])
            self.assertEqual(builder.generator_options("windows-arm64"), ["-A", "ARM64"])
            self.assertEqual(builder.generator_options("linux-x64"), ["-G", "Ninja"])
        with mock.patch.object(builder.shutil, "which", return_value=None):
            self.assertEqual(builder.generator_options("darwin-arm64"), [])

    def test_ios_configures_xcode_without_code_signing(self):
        for target in ("ios-device-arm64", "ios-simulator-arm64"):
            self.assertEqual(builder.generator_options(target),
                             ["-G", "Xcode", "-DCMAKE_XCODE_ATTRIBUTE_CODE_SIGNING_ALLOWED=NO"])

    def test_import_libraries_are_static_archives_only_on_windows(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            touch(tree, "lib/libvellum.a")
            touch(tree, "lib/vellum-gpu.lib")
            self.assertEqual([p.name for p in builder.static_archives(tree, "windows-x64")],
                             ["libvellum.a", "vellum-gpu.lib"])
            self.assertEqual([p.name for p in builder.static_archives(tree, "linux-x64")],
                             ["libvellum.a"])



def signed_pe() -> bytes:
    data = bytearray(make_pe())
    struct.pack_into("<II", data, 0x58 + 112 + 4 * 8, 0x300, 0x100)
    return bytes(data)


def gpu_mirror_tree(tree: Path, suffix: str = ".so", directory: str = "lib", prefix: str = "lib") -> None:
    """An install tree holding what every pinned-Skia profile installs."""
    touch(tree, "lib/cmake/Vellum/VellumTargets.cmake").write_text(
        "add_library(Vellum::Gpu SHARED IMPORTED)\n", encoding="utf-8"
    )
    touch(tree, builder.MIRROR_PACKAGE_FILES[0]).write_text(
        "add_library(Vellum::MirrorView_core SHARED IMPORTED)\n", encoding="utf-8"
    )
    images = {"provider": f"{directory}/{prefix}vellum-skia-dawn-provider-abc123{suffix}",
              **{unit: f"mirror/{directory}/{prefix}vellum-mirror-{unit}-abc123{suffix}"
                 for unit in ("canvas", "foundation", "state-core")}}
    manifest = {**images, "compile_definitions": ["VELLUM_RUNTIME_LOG_SHARED_STATE=1"]}
    touch(tree, builder.RUNTIME_IMAGES_MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    probe = "bin/vellum-gpu-adapter-probe" + (".exe" if suffix == ".dll" else "")
    for relative in (*images.values(), probe):
        touch(tree, relative)


class TargetProfiles(unittest.TestCase):
    def test_the_macos_profile_keeps_its_configure_options(self):
        self.assertEqual(builder.sdk_profile("darwin-arm64").configure_options(Path("/s.tar.gz")), [
            "-DVELLUM_ENABLE_GPU=ON", "-DVELLUM_REQUIRE_GPU=ON", "-DVELLUM_ENABLE_AUTHORING=ON",
            "-DVELLUM_SKIA_ARCHIVE=/s.tar.gz", "-DVELLUM_ENABLE_MIRROR=ON", "-DVELLUM_ENABLE_DRACO=ON",
            "-DVELLUM_ENABLE_RMLUI=ON", "-DVELLUM_RMLUI_VELLUM_RENDERER=ON",
        ])

    def test_gpu_mirror_targets_build_without_authoring(self):
        for target in ("darwin-x64", "windows-x64", "windows-arm64",
                       "ios-device-arm64", "ios-simulator-arm64", "android-arm64-v8a", "android-x86_64"):
            with self.subTest(target=target):
                profile = builder.sdk_profile(target)
                self.assertFalse(profile.application)
                self.assertEqual(profile.configure_options(Path("/s.tar.gz")), [
                    "-DVELLUM_ENABLE_GPU=ON", "-DVELLUM_REQUIRE_GPU=ON",
                    "-DVELLUM_ENABLE_AUTHORING=OFF", "-DVELLUM_SKIA_ARCHIVE=/s.tar.gz",
                    "-DVELLUM_ENABLE_MIRROR=ON",
                ])

    def test_linux_sdk_enables_draco_without_the_application_runtime(self):
        for target in ("linux-x64", "linux-arm64"):
            with self.subTest(target=target):
                profile = builder.sdk_profile(target)
                self.assertFalse(profile.application)
                self.assertEqual(profile.configure_options(Path("/s.tar.gz")), [
                    "-DVELLUM_ENABLE_GPU=ON", "-DVELLUM_REQUIRE_GPU=ON",
                    "-DVELLUM_ENABLE_AUTHORING=OFF", "-DVELLUM_SKIA_ARCHIVE=/s.tar.gz",
                    "-DVELLUM_ENABLE_MIRROR=ON", "-DVELLUM_ENABLE_DRACO=ON",
                ])

    def test_a_target_without_a_profile_is_refused(self):
        for target in ("windows-arm64ec", "test"):
            with self.subTest(target=target), \
                    self.assertRaisesRegex(builder.ArtifactError, "no pinned-Skia SDK profile"):
                builder.sdk_profile(target)

    def test_every_darwin_profile_normalizes_its_mach_o_binaries(self):
        # An Intel Mac SDK is built twice and compared, so its dylibs need the
        # same deterministic UUIDs and signatures as arm64.
        source = inspect.getsource(builder.build)
        self.assertIn('if profile and target.startswith("darwin-"):', source)
        self.assertIn("normalize_darwin_binaries(install_tree, commit, target, profile)", source)
        # The packaged file is judged, so after the last step that rewrites it.
        self.assertLess(source.index("normalize_darwin_binaries("),
                        source.index("provider_exports.release_problems(provider_binary)"))

    def test_a_gpu_mirror_darwin_sdk_normalizes_dylibs_and_the_installed_probe(self):
        with tempfile.TemporaryDirectory() as text, \
                mock.patch.object(builder, "normalize_macho_dylibs") as dylibs, \
                mock.patch.object(builder, "normalize_macho_executable") as executable:
            probe = touch(Path(text), "bin/vellum-gpu-adapter-probe")
            builder.normalize_darwin_binaries(Path(text), COMMIT, "darwin-x64", builder.sdk_profile("darwin-x64"))
        dylibs.assert_called_once_with(Path(text), COMMIT, "darwin-x64")
        executable.assert_called_once_with(probe, COMMIT, "darwin-x64")

    def test_the_application_darwin_sdk_normalizes_dylibs_and_executables(self):
        with tempfile.TemporaryDirectory() as text, \
                mock.patch.object(builder, "normalize_macho_dylibs") as dylibs, \
                mock.patch.object(builder, "normalize_macho_executable") as executable:
            builder.normalize_darwin_binaries(Path(text), COMMIT, "darwin-arm64", builder.sdk_profile("darwin-arm64"))
        dylibs.assert_called_once_with(Path(text), COMMIT, "darwin-arm64")
        self.assertEqual(
            [call.args[0] for call in executable.call_args_list],
            builder.executables_to_normalize(Path(text) / "bin"),
        )
        self.assertTrue(executable.call_args_list)

    def test_only_the_application_profile_needs_node_and_the_ui_payload(self):
        source = inspect.getsource(builder.build)
        self.assertIn("(web_payload is not None or (profile and profile.application)) and node_binary is None",
                      source)
        self.assertIn("include_ui=bool((profile and profile.application) or web_payload)", source)


    def test_authoring_sdk_packages_browser_capture_without_claiming_web_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory) / "install"
            tree.mkdir()
            payload = Path(directory) / "payload"
            payload.mkdir()
            with mock.patch.object(builder, "prepare_ui_payload"):
                metadata = builder.copy_payload(
                    builder.REPO, tree, payload, COMMIT, True, "darwin-arm64", include_ui=True,
                )
            for name in ("vellum_html_source.py", "vellum_web_backend.py"):
                self.assertTrue((payload / name).is_file())
            self.assertFalse((payload / "web").exists())
            self.assertFalse(any(metadata["capabilities"]["targets"]["web"]["commands"].values()))
            from install_core import derived_capabilities

            contents = {entry["path"]: (payload / entry["path"]).read_bytes()
                        for entry in metadata["files"]}
            records = {entry["path"]: entry for entry in metadata["files"]}
            self.assertEqual(derived_capabilities(contents, records, "darwin-arm64"),
                             metadata["capabilities"])
            contents["web/index.html"] = b"<html>"
            with self.assertRaisesRegex(builder.InstallError, "web payload is partial"):
                derived_capabilities(contents, records, "darwin-arm64")


class InstalledMirrorBuildOrigin(unittest.TestCase):
    def test_platform_header_matches_the_sterile_consumer_argument(self):
        repo = SCRIPT_DIR.parent
        spec = importlib.util.spec_from_file_location(
            "mirror_origin_package", repo / "tools/mirror/mirror_package.py")
        package = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(package)
        _, receipt = package.newest_receipt(repo)
        record, units = package.platform_closures.load_record(repo, "macos-arm64")
        self.assertNotEqual(receipt["pulp_sha"], record["pulp_sha"])
        headers = [(name, {**closure, "generated_inputs": [
            row for row in closure.get("generated_inputs", []) if "build_info.hpp" in row["path"]
        ]}) for name, closure in units]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prefix = root / "sdk"
            mirror = prefix / "mirror"
            provenance = mirror / "share/provenance"
            provenance.mkdir(parents=True)
            (provenance / "receipt.json").write_text(json.dumps(receipt))
            (mirror / "lib/cmake/VellumMirror").mkdir(parents=True)
            package.prepare_generated(repo, package.platform_build_receipt(receipt, record),
                                      headers, root / "generated")
            header = next((root / "generated").rglob("build_info.hpp")).read_text()
            self.assertRegex(header, r'kGitSha\s*= "' + record["pulp_sha"] + '"')
            self.assertRegex(header, r"kGitDirty\s*= false;")

            # Exercise the package's install rule without building a GUI or renderer.
            cmake = (repo / "tools/mirror/VellumMirror.cmake").read_text()
            start = cmake.index('install(FILES "${PROJECT_SOURCE_DIR}/${VELLUM_MIRROR_RECEIPT}"')
            end = cmake.index("foreach(_closure IN LISTS VELLUM_MIRROR_CLOSURES)", start)
            source = root / "source"
            source.mkdir()
            (source / "CMakeLists.txt").write_text(
                'cmake_minimum_required(VERSION 3.24)\nproject(origin NONE)\n'
                f'set(PROJECT_SOURCE_DIR "{repo}")\n'
                f'set(VELLUM_MIRROR_RECEIPT "{package.newest_receipt(repo)[0]}")\n'
                'set(VELLUM_MIRROR_PLATFORM_RECORD '
                '"provenance/framework/platforms/macos-arm64/record.json")\n'
                'set(VELLUM_MIRROR_INSTALL_DIR mirror)\n' + cmake[start:end])
            build = root / "install-build"
            subprocess.run(["cmake", "-S", str(source), "-B", str(build),
                            f"-DCMAKE_INSTALL_PREFIX={prefix}"], check=True, capture_output=True)
            subprocess.run(["cmake", "--install", str(build)], check=True, capture_output=True)
            (provenance / "receipt.json").unlink()

            class ConsumerReached(Exception):
                pass

            def run(command, **kwargs):
                if Path(command[0]).name == "vellum-mirror-consumer":
                    self.assertEqual(command[1], record["pulp_sha"])
                    raise ConsumerReached
                return subprocess.CompletedProcess(command, 0, '{"includes": []}', '')

            with mock.patch.object(consumer, "run", side_effect=run), \
                    mock.patch.object(consumer, "runtime_images", return_value={}), \
                    mock.patch.object(consumer, "check_resolved_from"), \
                    mock.patch.object(consumer, "built_executable", return_value=root / "vellum-mirror-consumer"), \
                    self.assertRaises(ConsumerReached):
                consumer.validate_installed_mirror(prefix, root, "darwin-arm64")

    def test_receipt_only_packages_keep_the_receipt_origin(self):
        with tempfile.TemporaryDirectory() as temporary:
            self.assertEqual(consumer.mirror_build_origin(Path(temporary), "darwin-arm64", "a" * 40),
                             "a" * 40)

    def test_every_macos_sdk_names_the_one_macos_export(self):
        record = {"schema": "vellum.framework-platform-closure.v1", "platform": "macos-arm64",
                  "pulp_repository": "Generous-Corp/pulp", "pulp_sha": "b" * 40}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "share/provenance/platform"
            directory.mkdir(parents=True)
            (directory / "record.json").write_text(json.dumps(record))
            for target in ("darwin-arm64", "darwin-x64", "darwin-universal"):
                self.assertEqual(consumer.mirror_build_origin(Path(temporary), target, "a" * 40), "b" * 40)
            with self.assertRaises(ValidationError):
                consumer.mirror_build_origin(Path(temporary), "linux-x64", "a" * 40)
            for platform, target in (("linux-x64", "darwin-x64"), ("ios-device-arm64", "darwin-arm64")):
                (directory / "record.json").write_text(json.dumps({**record, "platform": platform}))
                with self.assertRaises(ValidationError):
                    consumer.mirror_build_origin(Path(temporary), target, "a" * 40)

    def test_invalid_platform_records_do_not_fall_back_to_the_receipt(self):
        record = {"schema": "vellum.framework-platform-closure.v1", "platform": "macos-arm64",
                  "pulp_repository": "Generous-Corp/pulp", "pulp_sha": "b" * 40}
        with tempfile.TemporaryDirectory() as temporary:
            mirror = Path(temporary)
            directory = mirror / "share/provenance/platform"
            directory.mkdir(parents=True)
            for key in record:
                for value in (None, "unknown"):
                    with self.subTest(key=key, value=value):
                        (directory / "record.json").write_text(json.dumps({**record, key: value}))
                        with self.assertRaises(ValidationError):
                            consumer.mirror_build_origin(mirror, "darwin-arm64", "a" * 40)
            (directory / "record.json").write_text("{")
            with self.assertRaises(ValueError):
                consumer.mirror_build_origin(mirror, "darwin-arm64", "a" * 40)
            (directory / "record.json").unlink()
            with self.assertRaises(OSError):
                consumer.mirror_build_origin(mirror, "darwin-arm64", "a" * 40)


class InstalledSdkLauncher(unittest.TestCase):
    def extract_sdk(self, root: Path, target: str) -> Path:
        tree = root / "install"
        (tree / "lib/cmake/Vellum").mkdir(parents=True)
        touch(tree, "lib/cmake/Vellum/VellumConfig.cmake")
        payload = root / "payload"
        payload.mkdir()
        builder.copy_payload(builder.REPO, tree, payload, COMMIT, True, target, include_ui=False)
        archive = root / "vellum-sdk.tar.gz"
        builder.write_archive(payload, archive)
        extracted = root / "extracted sdk"
        extracted.mkdir()
        extract_archive(archive, extracted, builder.sha256(archive))
        return extracted

    def test_extracted_sdk_launcher_and_missing_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = "windows-x64" if os.name == "nt" else "test-host"
            prefix = self.extract_sdk(root, target) / "sdk"
            validate_sdk_launcher(prefix)
            launcher = "vellum.cmd" if os.name == "nt" else "vellum"
            (prefix / "bin" / launcher).unlink()
            with self.assertRaisesRegex(ValidationError, "SDK CLI launcher is missing"):
                validate_sdk_launcher(prefix)

    def test_windows_sdk_contains_the_batch_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            extracted = self.extract_sdk(Path(directory), "windows-x64")
            self.assertTrue((extracted / "sdk/bin/vellum.cmd").is_file())

    @unittest.skipUnless(os.name == "posix", "requires the shell launcher")
    def test_shell_launcher_falls_back_to_python_and_reports_missing_python(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            launcher = self.extract_sdk(root, "test-host") / "sdk/bin/vellum"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            python = bin_dir / "python"
            python.symlink_to(sys.executable)
            invocation = [str(launcher), "--version"]
            env = {"PATH": str(bin_dir)}
            result = subprocess.run(invocation, cwd=root, env=env, capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout.strip(), f"vellum {builder.CLI_VERSION}")

            python.unlink()
            result = subprocess.run(invocation, cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 127)
            self.assertIn("vellum requires Python 3.9 or newer", result.stderr)

    @unittest.skipUnless(os.name == "posix" and shutil.which("node"), "requires the shell launcher and Node.js")
    def test_import_from_an_extracted_sdk(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            launcher = self.extract_sdk(root, "test-host") / "sdk/bin/vellum"
            project = root / "imported project"
            env = {"PATH": os.environ["PATH"]}
            subprocess.run([str(launcher), "create", "Imported Project", "--directory", str(project)],
                           cwd=root, env=env, capture_output=True, text=True, check=True)
            source = builder.REPO / "fixtures/design-ir/revision-a.source.json"
            result = subprocess.run([str(launcher), "--json", "import", str(source), "--source-type", "figma"],
                                    cwd=project, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], "imported")


class IntelInstalledConsumerProbes(unittest.TestCase):
    def test_architecture_and_launcher_failures_refuse_a_receipt(self):
        from sdk_release_matrix import NATIVE_RELEASE_COMMANDS

        for failure in (None, "architecture", "launcher"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                root = Path(directory)
                prefix = root / "extracted/sdk"
                def extract(*args):
                    touch(prefix, "lib/cmake/Vellum/VellumConfig.cmake").write_text("Vellum::Gpu")
                    touch(prefix, consumer.RUNTIME_IMAGES_MANIFEST)
                    touch(prefix, "lib/libgpu.dylib")
                    touch(prefix, "lib/libmirror.a")
                commands = []
                def run(command, **kwargs):
                    commands.append(command)
                    if failure == "architecture" and command[0] == "lipo":
                        raise ValidationError("architecture probe failed")
                stack.enter_context(mock.patch.object(consumer, "extract_archive", side_effect=extract))
                stack.enter_context(mock.patch.object(consumer, "runtime_images", return_value={"gpu": "lib/libgpu.dylib"}))
                stack.enter_context(mock.patch.object(consumer, "run", side_effect=run))
                launcher = stack.enter_context(mock.patch.object(consumer, "validate_sdk_launcher",
                    side_effect=ValidationError("launcher probe failed") if failure == "launcher" else None))
                stack.enter_context(mock.patch.object(consumer.shutil, "copytree"))
                stack.enter_context(mock.patch.object(consumer, "check_resolved_from"))
                stack.enter_context(mock.patch.object(consumer, "runtime_search_environment", return_value={}))
                stack.enter_context(mock.patch.object(consumer, "validate_installed_mirror", return_value={
                    "consumer_ran": True, "inertness": {"inert": True}, "two_providers_refused": True}))
                verification = dict(artifact="sdk.tar.gz", sha256="a" * 64, framework_version="1.2.3",
                    cli_version="1.2.3", source_commit="b" * 40, source_tree_clean=True,
                    target="darwin-x64", contamination_free=True, claims={"gpu_renderer": True,
                    "targets": {target: {"commands": dict.fromkeys(NATIVE_RELEASE_COMMANDS, False)}
                                for target in ("macos", "web")}})
                if failure:
                    with self.assertRaisesRegex(ValidationError, failure + " probe failed"):
                        consumer.validate_gpu_mirror_sdk(verification, root / "sdk.tar.gz", root)
                else:
                    receipt = consumer.validate_gpu_mirror_sdk(verification, root / "sdk.tar.gz", root)
                    self.assertTrue(receipt["checks"]["installed_x64_binaries"])
                    self.assertTrue(receipt["checks"]["installed_cli_identity"])
                    self.assertEqual([command for command in commands if command[0] == "lipo"], [
                        ["lipo", str(prefix / "lib/libgpu.dylib"), "-verify_arch", "x86_64"],
                        ["lipo", str(prefix / "lib/libmirror.a"), "-verify_arch", "x86_64"]])
                    launcher.assert_called_once_with(prefix)

    @unittest.skipUnless(os.name == "posix", "uses a shell script as lipo")
    def test_the_architecture_probe_runs_under_xcode_16_4(self):
        # That lipo takes every word after -verify_arch as an architecture, so
        # it refuses a path there. Later ones accept either order.
        from sdk_release_matrix import NATIVE_RELEASE_COMMANDS

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            tools = root / "tools"
            tools.mkdir()
            lipo = tools / "lipo"
            lipo.write_text("""#!/bin/sh
image=
if [ "$1" != -verify_arch ]; then image=$1; shift; fi
[ "$1" = -verify_arch ] || exit 64
shift
for arch in "$@"; do
    case $arch in
        x86_64|arm64) ;;
        *) echo "lipo: unknown architecture specification flag: $arch" >&2; exit 1 ;;
    esac
    [ -n "$image" ] && [ "$(cat "$image")" = "$arch" ] || exit 1
done
""")
            lipo.chmod(0o755)
            stack.enter_context(mock.patch.dict(os.environ, {"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}))
            stack.enter_context(mock.patch.object(consumer, "runtime_images", return_value={}))
            # The probe is done once the launcher check starts.
            stack.enter_context(mock.patch.object(consumer, "validate_sdk_launcher",
                                                  side_effect=ValidationError("reached the launcher")))
            verification = {"target": "darwin-x64", "sha256": "a" * 64, "claims": {
                "gpu_renderer": True, "targets": {target: {"commands": dict.fromkeys(NATIVE_RELEASE_COMMANDS, False)}
                                                  for target in ("macos", "web")}}}
            for name, arch, expected in (("intel", "x86_64", "reached the launcher"),
                                         ("arm", "arm64", "command failed")):
                def extract(*args):
                    touch(args[1] / "sdk", "lib/cmake/Vellum/VellumConfig.cmake").write_text("Vellum::Gpu")
                    touch(args[1] / "sdk", consumer.RUNTIME_IMAGES_MANIFEST)
                    touch(args[1] / "sdk", "lib/libgpu.dylib").write_text(arch)
                work = root / name
                work.mkdir()
                with self.subTest(image=arch), mock.patch.object(consumer, "extract_archive", side_effect=extract):
                    with self.assertRaisesRegex(ValidationError, expected) as refused:
                        consumer.validate_gpu_mirror_sdk(verification, work / "sdk.tar.gz", work)
                    self.assertNotIn("unknown architecture", str(refused.exception))


class ProfileInstallChecks(unittest.TestCase):
    def test_a_gpu_mirror_tree_is_complete_without_authoring_or_rmlui(self):
        for target, layout in (("linux-x64", (".so", "lib", "lib")),
                               ("linux-arm64", (".so", "lib", "lib")),
                               ("windows-x64", (".dll", "bin", "")),
                               ("windows-arm64", (".dll", "bin", ""))):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as text:
                gpu_mirror_tree(Path(text), *layout)
                provider = Path(text) / layout[1] / f"provider{layout[0]}"
                provider.parent.mkdir(parents=True, exist_ok=True)
                provider.write_bytes(b"\x7fELF __dispatch__")
                if target.startswith("linux-"):
                    license_path = touch(Path(text), builder.DRACO_LICENSE_PATH)
                    with mock.patch.object(
                        builder, "DRACO_LICENSE_SHA256",
                        hashlib.sha256(license_path.read_bytes()).hexdigest(),
                    ):
                        builder.check_profile_install(Path(text), builder.sdk_profile(target), target)
                else:
                    builder.check_profile_install(Path(text), builder.sdk_profile(target), target)
                provider.write_bytes(b"\x7fELF __dispatch__ PULP_SKP_CAPTURE_DIR")
                with self.assertRaisesRegex(builder.ArtifactError, "carries the development hook PULP_SKP"):
                    if target.startswith("linux-"):
                        with mock.patch.object(
                            builder, "DRACO_LICENSE_SHA256",
                            hashlib.sha256(license_path.read_bytes()).hexdigest(),
                        ):
                            builder.check_profile_install(Path(text), builder.sdk_profile(target), target)
                    else:
                        builder.check_profile_install(Path(text), builder.sdk_profile(target), target)

    def test_a_linux_sdk_requires_the_draco_license(self):
        for target in ("linux-x64", "linux-arm64"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as text:
                tree = Path(text)
                gpu_mirror_tree(tree)
                provider = tree / "lib/libvellum-skia-dawn-provider-abc123.so"
                provider.write_bytes(b"\x7fELF __dispatch__")
                notice = "mirror/share/licenses/draco/LICENSE"
                with self.assertRaisesRegex(builder.ArtifactError, notice):
                    builder.check_profile_install(tree, builder.sdk_profile(target), target)
                touch(tree, notice).write_bytes(b"")
                with self.assertRaisesRegex(builder.ArtifactError, "does not match the pinned"):
                    builder.check_profile_install(tree, builder.sdk_profile(target), target)
                (tree / notice).write_text("Apache License", encoding="utf-8")
                with self.assertRaisesRegex(builder.ArtifactError, "does not match the pinned"):
                    builder.check_profile_install(tree, builder.sdk_profile(target), target)
                with mock.patch.object(
                    builder, "DRACO_LICENSE_SHA256",
                    hashlib.sha256(b"Apache License").hexdigest(),
                ):
                    builder.check_profile_install(tree, builder.sdk_profile(target), target)

    def test_a_gpu_mirror_tree_without_a_unit_image_is_refused(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            gpu_mirror_tree(tree)
            (tree / "mirror/lib/libvellum-mirror-canvas-abc123.so").unlink()
            with self.assertRaisesRegex(builder.ArtifactError, "landed mirror's units"):
                builder.check_profile_install(tree, builder.sdk_profile("linux-x64"), "linux-x64")

    def test_a_linux_or_windows_tree_needs_the_gpu_adapter_probe(self):
        for target, layout in (("linux-x64", ()), ("linux-arm64", ()), ("windows-x64", (".dll", "bin", "")),
                               ("windows-arm64", (".dll", "bin", ""))):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as text:
                tree = Path(text)
                gpu_mirror_tree(tree, *layout)
                probe = "bin/vellum-gpu-adapter-probe" + (".exe" if target.startswith("windows-") else "")
                (tree / probe).unlink()
                with self.assertRaisesRegex(builder.ArtifactError, f"did not install {probe}"):
                    builder.check_profile_install(tree, builder.sdk_profile(target), target)

    def test_a_tree_without_the_gpu_renderer_is_refused(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            gpu_mirror_tree(tree)
            (tree / "lib/cmake/Vellum/VellumTargets.cmake").write_text("\n", encoding="utf-8")
            with self.assertRaisesRegex(builder.ArtifactError, "did not install the GPU renderer"):
                builder.check_profile_install(tree, builder.sdk_profile("linux-x64"), "linux-x64")

    def test_the_application_profile_still_requires_its_native_runtime(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            gpu_mirror_tree(tree, ".dylib")
            with self.assertRaisesRegex(builder.ArtifactError, "complete native application runtime"):
                builder.check_profile_install(tree, builder.sdk_profile("darwin-arm64"), "darwin-arm64")


class SignedVendorBinaries(unittest.TestCase):
    def listing(self, rows) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "list.json"
        path.write_text(json.dumps({"schema": "vellum.sdk-signed-vendor-binaries.v1",
                                    "binaries": rows}), encoding="utf-8")
        return path

    def row(self, **overrides):
        return {"target": "windows-x64", "path": "bin/vendor.dll", "sha256": "a" * 64,
                "publisher": "Example Vendor", "source": "https://example.invalid/vendor", **overrides}

    def test_the_repository_list_is_well_formed(self):
        for target in builder_profile.PROFILES:
            builder.signed_vendor_binaries(target)

    def test_rows_are_selected_by_target(self):
        path = self.listing([self.row(), self.row(target="linux-x64", path="lib/libvendor.so")])
        self.assertEqual(builder.signed_vendor_binaries("windows-x64", path), {"bin/vendor.dll": "a" * 64})
        self.assertEqual(builder.signed_vendor_binaries("darwin-arm64", path), {})

    def test_malformed_rows_are_refused(self):
        for bad in (self.row(sha256="A" * 64), self.row(path="../vendor.dll"), self.row(path="/bin/v.dll"),
                    self.row(target="windows-arm64ec"), self.row(publisher=""), {**self.row(), "extra": "x"}):
            with self.subTest(row=bad), self.assertRaisesRegex(builder.ArtifactError, "malformed row"):
                builder.signed_vendor_binaries("windows-x64", self.listing([bad]))
        with self.assertRaisesRegex(builder.ArtifactError, "repeats bin/vendor.dll"):
            builder.signed_vendor_binaries("windows-x64", self.listing([self.row(), self.row()]))

    def test_a_listed_signed_binary_is_kept_verbatim(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            vendor = write(tree, "bin/vendor.dll", signed_pe())
            write(tree, "bin/vellum-gpu.dll", make_pe())
            listed = {"bin/vendor.dll": builder.sha256(vendor)}
            normalized = builder.normalize_native_binaries(tree, COMMIT, "windows-x64", listed)
            self.assertEqual(normalized, ["bin/vellum-gpu.dll"])
            self.assertEqual(vendor.read_bytes(), signed_pe())

    def test_a_signed_binary_that_is_unlisted_or_changed_is_refused(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            write(tree, "bin/vendor.dll", signed_pe())
            with self.assertRaisesRegex(builder.ArtifactError, "carries a signature"):
                builder.normalize_native_binaries(tree, COMMIT, "windows-x64", {})
            with self.assertRaisesRegex(builder.ArtifactError, "differs from its listed digest"):
                builder.normalize_native_binaries(tree, COMMIT, "windows-x64", {"bin/vendor.dll": "0" * 64})

    def test_builder_directories_are_replaced_in_every_spelling_without_moving_bytes(self):
        temp = r"C:\Users\runner\AppData\Local\Temp\vellum-sdk-artifact-windows-build"
        repo = r"D:\a\vellum\vellum"
        content = b"\0".join((
            (temp + r"\build\foundation.dir\Release\status.obj").encode(),
            temp.replace("\\", "/").lower().encode() + b"/_deps/sdl/src/gpu/SDL_gpu.c",
            (repo + r"\framework\core\events\src\child_process_manager.cpp").encode(),
            (repo + r"\wide.cpp").encode("utf-16-le"),
            (repo + "-other\\kept.cpp").encode()))
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary)
            (tree / "a.lib").write_bytes(content)
            replaced = sdk_native_binaries.rewrite_builder_roots(tree, [temp, repo])
            rewritten = (tree / "a.lib").read_bytes()
        self.assertEqual(replaced, {"a.lib": 4})
        self.assertEqual(len(rewritten), len(content))
        self.assertNotIn(b"runner", rewritten.lower())
        self.assertIn(b"SDL_gpu.c", rewritten)
        self.assertIn(rb"V:\vellum-root", rewritten)
        self.assertNotIn((repo + r"\wide").encode("utf-16-le"), rewritten)
        self.assertIn((repo + "-other\\kept.cpp").encode(), rewritten)
        self.assertEqual(rewritten.count((repo + "\\").encode()), 0)

    def test_a_file_that_still_names_a_builder_directory_is_refused(self):
        root = r"D:\a\vellum\vellum"
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary)
            (tree / "vendor.exe").write_bytes(root.encode() + b"\\x.cpp\0")
            # A signed vendor file is not rewritten, so its path stays and is refused.
            with self.assertRaisesRegex(builder.ArtifactError, "still name a builder directory: vendor.exe"):
                sdk_native_binaries.rewrite_builder_roots(tree, [root], ["vendor.exe"])
            sdk_native_binaries.rewrite_builder_roots(tree, [root])

    def test_a_checkout_or_cache_directly_under_a_drive_is_handled(self):
        repo, deps = r"C:\vellum", r"D:\deps"
        content = (repo + "\\core\\a.cpp\0" + deps + "\\sdl\\b.c\0" + repo + "-other\\c.cpp\0").encode()
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary)
            self.assertEqual(sdk_native_binaries.rewrite_builder_roots(tree, [repo, deps]), {})
            (tree / "a.lib").write_bytes(content)
            self.assertEqual(sdk_native_binaries.rewrite_builder_roots(tree, [repo, deps]), {"a.lib": 2})
            rewritten = (tree / "a.lib").read_bytes()
        self.assertEqual(rewritten, content.replace(b"C:\\vellum\\", b"V:\\vellum\\")
                         .replace(b"D:\\deps\\", b"V:\\vell\\"))

    def test_a_builder_directory_too_short_to_find_is_refused_before_the_build(self):
        for root in ("D:\\", r"D:\a", r"D:\ab"):
            with self.subTest(root=root), self.assertRaisesRegex(builder.ArtifactError, "too short to find safely"):
                sdk_native_binaries.check_builder_roots([root])
        sdk_native_binaries.check_builder_roots([r"C:\src"])
        with self.assertRaisesRegex(builder.ArtifactError, "spellings of a builder directory disagree"):
            sdk_native_binaries.builder_root_patterns([r"C:\src\one", r"C:\src"])
        source = inspect.getsource(builder)
        build = source[source.index("with build_root(target) as temporary:"):]
        self.assertLess(build.index("check_builder_roots("), build.index("run(configure)"))

    def test_the_build_checks_its_folder_the_checkout_and_the_dependency_cache(self):
        with mock.patch.dict(os.environ, {"VELLUM_MIRROR_DEPS_DIR": "/deps/cache"}):
            roots = builder.windows_builder_roots(Path("/build"), Path("/checkout"))
        self.assertEqual(roots, [str(Path("/build")), str(Path("/build").resolve()), str(Path("/checkout")),
                                 str(Path("/deps/cache").resolve())])
        with mock.patch.dict(os.environ):
            os.environ.pop("VELLUM_MIRROR_DEPS_DIR", None)
            self.assertEqual(len(builder.windows_builder_roots(Path("/build"), Path("/checkout"))), 3)

    def test_windows_builds_in_one_fixed_directory_and_removes_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch.object(builder.tempfile, "gettempdir", return_value=temporary):
                seen = []
                for _ in range(2):
                    with builder.build_root("windows-x64") as root:
                        seen.append(root)
                        (root / "object").write_bytes(b"x")
                        (root / "object").chmod(0o444)
                        with self.assertRaisesRegex(builder.ArtifactError, "already exists"):
                            with builder.build_root("windows-arm64"):
                                pass
                    self.assertFalse(root.exists())
        self.assertEqual(seen[0], seen[1])
        with builder.build_root("linux-x64") as first, builder.build_root("linux-x64") as second:
            self.assertNotEqual(first, second)

    def test_short_escaped_and_mixed_spellings_are_replaced(self):
        long = r"C:\Users\runneradmin\AppData\Local\Temp\vellum-sdk-artifact-windows-build"
        short = long.replace("runneradmin", "RUNNER~1")
        content = b"\0".join(text.encode() for text in (
            short + r"\a.cpp", long.replace("Local", "LOCAL") + "/b.cpp",
            short.replace("\\", "\\\\") + r"\\c.cpp", long))
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary)
            (tree / "a.dll").write_bytes(content)
            replaced = sdk_native_binaries.rewrite_builder_roots(tree, [long], forms=lambda _: [long, short])
            rewritten = (tree / "a.dll").read_bytes()
        self.assertEqual(replaced, {"a.dll": 4})
        self.assertEqual(len(rewritten), len(content))
        self.assertNotIn(b"runner", rewritten.lower())

    def test_a_prefix_that_does_not_end_a_directory_name_is_not_replaced(self):
        root = r"D:\a\vellum\vellum"
        content = (root + "-other\\x\0" + root + "2\0" + root + ".old\0").encode()
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary)
            (tree / "a.lib").write_bytes(content)
            # ".old" is not replaced by chance, and is refused rather than shipped.
            with self.assertRaisesRegex(builder.ArtifactError, "still name a builder directory: a.lib"):
                sdk_native_binaries.rewrite_builder_roots(tree, [root])
            self.assertEqual((tree / "a.lib").read_bytes(), content)

    def test_a_text_file_naming_a_builder_directory_is_refused_not_rewritten(self):
        root = r"D:\a\vellum\vellum"
        content = b'set(DEP_DIR "D:/a/vellum/vellum/deps")\n'
        with tempfile.TemporaryDirectory() as temporary:
            tree = Path(temporary)
            (tree / "VellumConfig.cmake").write_bytes(content)
            with self.assertRaisesRegex(builder.ArtifactError, "still name a builder directory: VellumConfig"):
                sdk_native_binaries.rewrite_builder_roots(tree, [root])
            self.assertEqual((tree / "VellumConfig.cmake").read_bytes(), content)

    def test_no_program_database_path_is_left_and_the_checksum_holds(self):
        with tempfile.TemporaryDirectory() as temporary:
            image = Path(temporary) / "a.dll"
            image.write_bytes(make_pe())
            builder.normalize_pe_binary(image, "bin/a.dll", COMMIT, "windows-x64")
            data = image.read_bytes()
        record = data.index(b"RSDS")
        self.assertNotIn(b"vellum-sdk-artifact", data[record:record + 200].split(b"\0\0")[0])
        optional = struct.unpack_from("<I", data, 0x3C)[0] + 24
        self.assertEqual(struct.unpack_from("<I", data, optional + 64)[0],
                         builder.pe_checksum(bytearray(data), optional + 64))

    def test_paths_are_replaced_before_anything_is_derived_from_the_bytes(self):
        source = inspect.getsource(builder)
        build = source[source.index("with build_root(target) as temporary:"):]
        order = [build.index(step) for step in (
            "rewrite_builder_roots(", "normalize_static_archive(", "normalize_native_binaries(",
            "copy_payload(")]
        self.assertEqual(order, sorted(order))


if __name__ == "__main__":
    unittest.main()
