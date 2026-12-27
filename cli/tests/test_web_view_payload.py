"""The View library a browser payload may carry: one declared folder, nothing beside it."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from typing import Iterable
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
for folder in ("scripts", "cli"):
    sys.path.insert(0, str(REPO / folder))
import build_sdk_artifact as builder  # noqa: E402
import build_web_payload  # noqa: E402
import install_core  # noqa: E402
import validate_installed_sdk  # noqa: E402
import vellum_web_backend as backend  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_install_core_archive_rules import fixture, pack, sums  # noqa: E402

COMMIT = "a" * 40
MODULE = b"\0asm\x01\0\0\0"
TOP = ("vellum_web_core.js", "vellum_web_core.wasm", "index.html", "style.css", "vellum_host.js",
       "browser_component_adapter.cpp", "text_semantics.js", "check_wasm_no_engine.py")
BACKEND = ("vellum_web_backend.py", "vellum_scenario.py", "vellum_cdp.py", "vellum_cdp_client.py",
           "vellum_browser.py", "vellum_interaction.py", "vellum_html_source.py",
           "vellum_cli.py", "vellum_dev.py", "vellum_manifest.py", "vellum_png.py", "vellum_image_compare.py")
HEADERS = ("view/include/vellum/view/view.hpp", "view/include/skia/include/core/SkRefCnt.h",
           "view/include/choc/containers/choc_FIFOReadWritePosition.h")
VALUE_ARCHIVE = "view/lib/libvellum-value.a"


def library(*members: bytes) -> bytes:
    """A static library: the linker's symbol table, then one object per member."""

    data = b"!<arch>\n"
    for name, member in [("/", b"\0\0\0\0"), *((f"{i}.o/", member) for i, member in enumerate(members))]:
        data += f"{name:<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(member):<10}`\n".encode() + member
        data += b"\n" * (len(member) % 2)
    return data


def record(data: bytes) -> dict[str, object]:
    return {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def inventory(names: Iterable[str]) -> bytes:
    """The builder's header list for a payload of these files."""

    folder = "view/include/"
    return "".join(f"{name[len(folder):]}\n" for name in sorted(names)
                   if name.startswith(folder) and name.endswith((".h", ".hpp"))).encode()


class WebViewPayload(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "repo/gpu-runtime").mkdir(parents=True)
        self.top = {name: MODULE if name.endswith(".wasm") else name.encode() for name in TOP}
        self.view = {name: library(MODULE + name.encode()) if name.endswith(".a") else f"// {name}\n".encode()
                     for name in (*install_core.WEB_VIEW_REQUIRED, *HEADERS)}
        self.view[install_core.WEB_VIEW_INVENTORY] = inventory(self.view)
        # A source tree with the Vellum header this payload ships and those the builder leaves out.
        for name in (HEADERS[0].removeprefix("view/include/"), *build_web_payload.EXCLUDED_HEADERS):
            header = self.root / "repo/framework/core/view/include" / name
            header.parent.mkdir(parents=True, exist_ok=True)
            header.write_text("//")
        # Stand-ins for the locked archives, pinned the way the real lock pins them.
        locked = {name: record(self.view[f"view/lib/{name}"])["sha256"]
                  for name in install_core.WEB_VIEW_SKIA_ARCHIVES}
        (self.root / "repo/gpu-runtime/renderer-lock.json").write_text(
            json.dumps({"platforms": {"wasm32": {"archives": locked}}}))
        original, builder.REPO = builder.REPO, self.root / "repo"
        self.addCleanup(setattr, builder, "REPO", original)
        pinned = mock.patch.object(build_web_payload, "THIRD_PARTY_HEADERS_SHA256",
                                   build_web_payload.headers_digest(self.write(self.view) / "view/include"))
        pinned.start()
        self.addCleanup(pinned.stop)

    def write(self, view: dict[str, bytes], listed: dict[str, bytes] | None = None) -> Path:
        """A payload holding `view`, whose manifest lists `listed` (the same files by default)."""

        source = Path(tempfile.mkdtemp(dir=self.root)) / "web"
        for name, data in {**self.top, **view}.items():
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_bytes(data)
        self.manifest = {"schema": "vellum.web-payload.v1", "source_commit": COMMIT,
                         "files": {name: record(data) for name, data in self.top.items()}}
        if listed or view:
            self.manifest["view"] = {name: record(data) for name, data in (view if listed is None else listed).items()}
        (source / "manifest.json").write_text(json.dumps(self.manifest))
        return source

    def build(self, source: Path) -> Path:
        builder.copy_web_payload(source, source.parent / "sdk/web", COMMIT)
        (source.parent / "sdk/metadata.json").write_text(
            json.dumps({"schema": "vellum.sdk-artifact.v1", "source_commit": COMMIT}))
        return source.parent / "sdk"

    def install(self, view: dict[str, bytes], listed: dict[str, bytes] | None = None) -> None:
        """What the installer makes of an archive holding this payload."""

        self.write(view, listed)
        contents = {**dict.fromkeys(BACKEND, b""), "web/manifest.json": json.dumps(self.manifest).encode(),
                    **{f"web/{name}": data for name, data in {**self.top, **view}.items()}}
        install_core.derived_capabilities(
            contents, {name: record(data) for name, data in contents.items()}, "darwin-arm64")

    def without(self, name: str) -> dict[str, bytes]:
        return {key: data for key, data in self.view.items() if key != name}

    def test_a_complete_view_library_passes_every_reader(self) -> None:
        sdk = self.build(self.write(self.view))
        self.assertEqual({path.relative_to(sdk / "web").as_posix() for path in (sdk / "web/view").rglob("*")
                          if path.is_file()}, set(self.view))
        self.assertEqual(backend.validate_web_payload(sdk)["view"].keys(), self.view.keys())
        self.install(self.view)

    def test_a_payload_without_one_still_passes(self) -> None:
        backend.validate_web_payload(self.build(self.write({})))
        self.install({})

    def test_undeclared_files_are_refused_even_when_the_manifest_lists_them(self) -> None:
        for name in ("view/extra.txt", "view/lib/libextra.a", "view/lib/libskia.so", "view/include/libskia.a",
                     "view/include/vellum/view/libskia.a", "view/include/vellum/view/view.cpp",
                     "view/include/vellum/../../escape.hpp", "view/include/pulp/view/view.hpp",
                     "view/include/skia/modules/svg/SkSVGDOM.h", "view/include/choc/javascript/choc_javascript.h",
                     "view/lib/cmake/VellumWebView/Extra.cmake", "view/lib/libskia.a/x.h",
                     "view/include/vellum/view/view.hpp\n"):
            with self.subTest(name=name):
                files = set(self.view) | {name}
                self.assertEqual(install_core.web_view_problem(files, b""), f"undeclared file: {name}")
        extra = {**self.view, "view/extra.txt": b"x"}
        with self.assertRaisesRegex(builder.ArtifactError, "undeclared file: view/extra.txt"):
            self.build(self.write(extra))
        with self.assertRaisesRegex(install_core.InstallError, "undeclared file: view/extra.txt"):
            self.install(extra)

    def test_files_and_manifest_must_agree(self) -> None:
        header = HEADERS[0]
        unlisted = {**self.view, "view/include/vellum/view/unlisted.hpp": b"// x"}
        for view, listed in ((unlisted, self.view), (self.without(header), self.view), (self.view, {})):
            with self.assertRaisesRegex(builder.ArtifactError, "do not match its manifest"):
                self.build(self.write(view, listed))
            with self.assertRaisesRegex(install_core.InstallError, "do not match its manifest"):
                self.install(view, listed)
        changed = {**self.view, header: b"// changed"}
        with self.assertRaisesRegex(builder.ArtifactError, f"hash or size mismatch: {header}"):
            self.build(self.write(changed, self.view))
        with self.assertRaisesRegex(install_core.InstallError, f"content mismatch: {header}"):
            self.install(changed, self.view)

    def test_an_installed_view_library_must_still_match(self) -> None:
        for change in ("add", "edit", "remove"):
            with self.subTest(change=change):
                sdk = self.build(self.write(self.view))
                header = sdk / "web" / HEADERS[0]
                if change == "remove":
                    header.unlink()
                else:
                    (header if change == "edit" else header.with_name("added.hpp")).write_text("// x")
                with self.assertRaisesRegex(backend.BackendFailure, "manifest"):
                    backend.validate_web_payload(sdk)

    def test_an_installed_link_is_refused_even_to_the_same_bytes(self) -> None:
        for name in ("index.html", HEADERS[0], "view/include", "manifest.json", "", "view/linked"):
            with self.subTest(name=name):
                sdk = self.build(self.write(self.view))
                place, outside = sdk / "web" / name, sdk.parent / "outside"
                if place.exists():
                    place.rename(outside)
                place.symlink_to(outside)
                with self.assertRaisesRegex(backend.BackendFailure, "carries a link"):
                    backend.validate_web_payload(sdk)

    def test_an_omitted_header_is_refused_when_the_manifest_agrees(self) -> None:
        widgets = "view/include/vellum/view/widgets.hpp"
        (self.root / "repo/framework/core/view/include/vellum/view/widgets.hpp").write_text("//")
        full = {**self.view, widgets: b"//"}
        full[install_core.WEB_VIEW_INVENTORY] = inventory(full)
        self.build(self.write(full))
        self.install(full)
        for name in (widgets, *HEADERS[1:]):
            short = {key: data for key, data in full.items() if key != name}
            with self.subTest(name=name):
                with self.assertRaisesRegex(builder.ArtifactError, f"missing header: {name}"):
                    self.build(self.write(short))
                with self.assertRaisesRegex(install_core.InstallError, f"missing header: {name}"):
                    self.install(short)
        # A list that omits the header too still differs from the source tree.
        with self.assertRaisesRegex(builder.ArtifactError, "missing: vellum/view/widgets.hpp"):
            self.build(self.write(self.view))
        # So do the Skia and choc headers from the pinned ones, whatever the lists say.
        for name in HEADERS[1:]:
            short = {key: data for key, data in full.items() if key != name}
            for view in (short, {**full, name: b"// changed"}):
                view[install_core.WEB_VIEW_INVENTORY] = inventory(view)
                with self.subTest(name=name, removed=view is short), self.assertRaisesRegex(
                        builder.ArtifactError, "Skia or choc headers other than the pinned ones"):
                    self.build(self.write(view))
        unlisted = {**self.view, widgets: b"//"}
        with self.assertRaisesRegex(install_core.InstallError, f"unlisted header: {widgets}"):
            self.install(unlisted)

    def test_a_partial_view_library_is_refused(self) -> None:
        for name in sorted(install_core.WEB_VIEW_REQUIRED):
            with self.subTest(name=name):
                self.assertEqual(install_core.web_view_problem(set(self.without(name)), b""), f"missing file: {name}")
        with self.assertRaisesRegex(builder.ArtifactError, "missing file: view/lib/libskia.a"):
            self.build(self.write(self.without("view/lib/libskia.a")))
        with self.assertRaisesRegex(install_core.InstallError, "missing file: view/lib/libskia.a"):
            self.install(self.without("view/lib/libskia.a"))
        self.assertEqual(install_core.web_view_problem(set(install_core.WEB_VIEW_REQUIRED), b""),
                         "missing headers: view/include/vellum")

    def test_skia_must_be_the_locked_archive(self) -> None:
        for name in sorted(install_core.WEB_VIEW_SKIA_ARCHIVES):
            with self.subTest(name=name), self.assertRaisesRegex(
                    builder.ArtifactError, f"differs from the renderer lock: {name}"):
                self.build(self.write({**self.view, f"view/lib/{name}": library(MODULE + b"other")}))

    def test_libraries_hold_only_webassembly(self) -> None:
        native = b"\xcf\xfa\xed\xfe" + bytes(8)
        for label, data, message in (
                ("native member", library(MODULE, native), "not WebAssembly"),
                ("no member", library(), "not WebAssembly"),
                ("native file", native, "not an archive"),
                ("module", MODULE, "not an archive"),
                ("truncated", library(MODULE + b"longer")[:-3], "truncated member")):
            with self.subTest(label), self.assertRaisesRegex(builder.ArtifactError, message):
                self.build(self.write({**self.view, VALUE_ARCHIVE: data}))
        # A header that is really a library gains nothing from its folder.
        with self.assertRaisesRegex(builder.ArtifactError, "native binary"):
            self.build(self.write({**self.view, HEADERS[0]: library(MODULE)}))

    def test_symlinks_are_refused_at_any_depth(self) -> None:
        for name in ("view/include/vellum/view/link.hpp", "view/linked"):
            with self.subTest(name=name):
                source = self.write(self.view)
                (source / name).symlink_to(source / HEADERS[0] if name.endswith(".hpp") else self.root)
                with self.assertRaisesRegex(builder.ArtifactError, f"more than regular files: {name}"):
                    self.build(source)

    def test_the_declared_skia_archives_are_the_locked_ones(self) -> None:
        lock = json.loads((REPO / "gpu-runtime/renderer-lock.json").read_text())
        self.assertEqual(set(lock["platforms"]["wasm32"]["archives"]), install_core.WEB_VIEW_SKIA_ARCHIVES)

    def archive(self, changes: dict[str, bytes | None]) -> None:
        """Verify a whole SDK archive that holds the View library and the mirror's headers.

        `changes` replaces or, with None, removes archive members.
        """

        root = Path(tempfile.mkdtemp(dir=self.root))
        payload, archive = fixture(root, "test")
        headers = {f"view/include/{name}": (REPO / "framework/core/view/include" / name).read_bytes()
                   for name in ("vellum/view/view.hpp", "vellum/view/widgets.hpp")}
        view = {**self.view, **headers}
        self.write(view)
        members = {**dict.fromkeys(BACKEND, b"# x"),
                   **{f"web/{name}": data for name, data in {**self.top, **view}.items()}}
        members.update({name.replace("web/view/", "sdk/mirror/"): data for name, data in members.items()
                        if name.startswith("web/view/include/vellum/")})
        members = {name: data for name, data in {**members, **changes}.items() if data is not None}
        members[f"web/{install_core.WEB_VIEW_INVENTORY}"] = inventory(
            name.removeprefix("web/") for name in members if name.startswith("web/view/"))
        listed = {name[4:]: record(data) for name, data in members.items() if name.startswith("web/view/")}
        members["web/manifest.json"] = json.dumps({**self.manifest, "view": listed}).encode()
        pack(payload, archive, {name: data for name, data in members.items() if not (payload / name).exists()})
        install_core.verify_archive_contract(archive, sums(archive))

    def test_a_header_may_name_the_framework_only_as_the_mirrors_own_bytes(self) -> None:
        header = "vellum/view/view.hpp"
        web, mirror = f"web/view/include/{header}", f"sdk/mirror/include/{header}"
        original = (REPO / "framework/core/view/include" / header).read_bytes()
        flipped = original[:-2] + bytes([original[-2] ^ 1]) + original[-1:]
        self.archive({})
        for label, changes in (("web copy", {web: flipped}), ("mirror copy", {mirror: flipped}),
                               ("no mirror copy", {mirror: None})):
            with self.subTest(label), self.assertRaisesRegex(
                    install_core.InstallError, f"contamination: .* in {web}$"):
                self.archive(changes)
        # The same bytes do not carry a name past the mirror's own rules.
        product = original + b"#include <vellum/audio/buffer.hpp>\n"
        with self.assertRaisesRegex(install_core.InstallError, f"mirror-product-include in {mirror}"):
            self.archive({web: product, mirror: product})
        # Every other web/ path keeps the native-name rules.
        with self.assertRaisesRegex(install_core.InstallError, "contamination: .* in web/index.html$"):
            self.archive({"web/index.html": original})

    def test_a_header_the_mirror_lacks_must_pass_the_native_rules(self) -> None:
        self.assertEqual(install_core.web_view_twin("web/view/include/vellum/value/a.hpp"),
                         "sdk/mirror/include/vellum/value/a.hpp")
        for name in ("web/view/include/skia/include/core/a.h", "web/view/lib/a.hpp", "web/a.hpp", "sdk/include/a.hpp"):
            self.assertIsNone(install_core.web_view_twin(name))
        header = "web/view/include/vellum/web/browser_window_host.hpp"
        self.archive({header: b"namespace vellum::web { void install(); }\n"})
        with self.assertRaisesRegex(install_core.InstallError, f"mirror-namespace in {header}$"):
            self.archive({header: b"namespace vellum" + b"::view { void install(); }\n"})

    def test_an_installed_header_is_compared_within_its_own_install(self) -> None:
        header = (REPO / "framework/core/view/include/vellum/view/view.hpp").read_bytes()
        prefix = self.root / "prefix"
        web, mirror = ("web/view/include/vellum/view/view.hpp", "sdk/mirror/include/vellum/view/view.hpp")
        for install in ("one", "two"):
            for name in (web, mirror):
                path = prefix / "lib/vellum-installs" / install / name
                path.parent.mkdir(parents=True)
                path.write_bytes(header)
        scan = validate_installed_sdk.installed_contamination_findings
        self.assertEqual(scan(prefix), [])
        changed = f"lib/vellum-installs/two/{web}"
        (prefix / changed).write_bytes(header + b" ")
        self.assertEqual({finding["path"] for finding in scan(prefix)}, {changed})

    def test_other_files_of_the_folder_are_judged_by_the_native_rules(self) -> None:
        def rules(name: str, content: bytes) -> set[str]:
            return {finding["rule"] for finding in install_core.payload_contamination_findings(name, content)}

        named = (REPO / "framework/core/view/include/vellum/view/view.hpp").read_bytes()
        skia = "web/view/include/skia/include/core/SkRefCnt.h"
        self.assertEqual(rules(skia, b"class SkRefCnt;\n"), set())
        targets = "web/view/lib/cmake/VellumWebView/VellumWebViewTargets.cmake"
        # The names come from the library's own build file.
        cmake = (REPO / "web/host/CMakeLists.txt").read_bytes()
        public, private = re.search(
            rb"target_compile_definitions\(vellum-web-view\s+PUBLIC\s(.*?)\sPRIVATE\s(.*?)\)", cmake, re.S).groups()
        self.assertEqual(cmake.count(b"target_compile_definitions(vellum-web-view"), 1)
        self.assertEqual(set(re.findall(rb"\bPULP_\w+", public)), install_core.WEB_VIEW_DEFINITIONS)
        allowed = b";".join(public.split())
        self.assertEqual(rules(targets, allowed), set())
        self.assertEqual(rules(targets.replace("Targets", "Config"), allowed), {"pulp-package-or-target"})
        for refused in (*private.split(), b"PULP_HAS_SKIA_X=1", b"pulp_has_skia=1", b"pulp-view"):
            with self.subTest(refused=refused):
                self.assertEqual(rules(targets, allowed + b" " + refused), {"pulp-package-or-target"})
        self.assertIn("pulp-public-namespace", rules(targets, b"pulp::audio::X"))
        for name in (skia, "web/view/include/choc/containers/a.h",
                     targets.replace("Targets", "Config"), targets + "/a.hpp"):
            with self.subTest(name=name):
                self.assertIn("renamed-mirror-namespace", rules(name, named))


if __name__ == "__main__":
    unittest.main()
