#!/usr/bin/env python3
"""build_web_payload.py refuses a View library that cannot leave this machine or is not the declared set."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_web_payload  # noqa: E402
from install_core import WEB_VIEW_REQUIRED  # noqa: E402

SKIA_HEADER = "skia/include/core/SkRefCnt.h"


def stand_in_build(output: Path, commit: str, change=lambda view, build: None) -> dict[str, object]:
    """What the payload builder returns, with a stand-in for the compiler and CMake.

    Every line of the builder runs; only the commands it starts are replaced.
    `change` edits the installed web/view/ folder before the builder checks it.
    """

    def run(arguments: list[str], **_: object) -> str:
        if arguments[:2] == ["git", "rev-parse"]:
            return commit
        if "--target" in arguments:
            dist = Path(arguments[2]) / "web-dist"
            dist.mkdir(parents=True)
            for name in ("vellum_web_core.js", "vellum_web_core.wasm"):
                (dist / name).write_bytes(b"\0asm\x01\0\0\0")
        if arguments[1] == "--install":
            view = Path(arguments[-1])
            headers = {f"view/include/{name}" for name in build_web_payload.expected_headers(build_web_payload.REPO)}
            for name in WEB_VIEW_REQUIRED | headers | {f"view/include/{SKIA_HEADER}"}:
                (view.parent / name).parent.mkdir(parents=True, exist_ok=True)
                (view.parent / name).write_bytes(b"x")
            build_web_payload.THIRD_PARTY_HEADERS_SHA256 = build_web_payload.headers_digest(view / "include")
            change(view, Path(arguments[2]))
        return "emcc stand-in"

    with mock.patch.object(build_web_payload, "run", run), \
            mock.patch.object(build_web_payload, "THIRD_PARTY_HEADERS_SHA256", ""), \
            mock.patch.object(build_web_payload.shutil, "which", lambda name: name):
        return build_web_payload.build(build_web_payload.REPO, output, commit, Path("skia.zip"))


class Payload(unittest.TestCase):
    def build(self, change=lambda view, build: None) -> dict[str, object]:
        with tempfile.TemporaryDirectory() as temporary:
            return stand_in_build(Path(temporary).resolve() / "payload", "a" * 40, change)

    def refuse(self, message: str, change) -> None:
        with self.assertRaisesRegex(build_web_payload.WebPayloadError, message):
            self.build(change)

    def test_the_declared_set_is_shipped_and_listed(self) -> None:
        view = self.build()["view"]
        self.assertLess(set(WEB_VIEW_REQUIRED), set(view))
        self.assertIn("view/include/vellum/view/widgets.hpp", view)
        self.assertIn("view/include/HEADERS.txt", view)

    def test_the_notices_name_each_library_in_skias_archives(self) -> None:
        notices = (build_web_payload.REPO / "NOTICE.md").read_text(encoding="utf-8")
        members = [f"{name}.part.o" for name in build_web_payload.SKIA_BUNDLED_NOTICES] + ["libskia.SkCanvas.o", "core.o"]
        text = build_web_payload.view_notice(notices, members)
        for words in ("The FreeType Project LICENSE", "the Brotli Authors", "Mikko Mononen", "Rich Felker",
                      "Independent JPEG Group", "Tracktion Corporation", "Apache License"):
            self.assertIn(words, text)
        self.assertNotIn("RmlUi", text)
        self.assertNotIn("Independent JPEG Group", build_web_payload.view_notice(notices, ["libskia.SkCanvas.o"]))

    def test_a_library_without_a_notice_is_refused(self) -> None:
        notices = (build_web_payload.REPO / "NOTICE.md").read_text(encoding="utf-8")
        with self.assertRaisesRegex(build_web_payload.WebPayloadError, "contain libnew, which has no notice"):
            build_web_payload.view_notice(notices, ["libnew.part.o"])
        for change in (notices.replace("### Yoga\n", "### Other\n"), notices[:notices.index("### Yoga\n") + 9]):
            with self.assertRaisesRegex(build_web_payload.WebPayloadError, "no text for (CHOC|Emscripten|musl|Yoga)"):
                build_web_payload.view_notice(change, [])

    def test_a_build_path_is_refused(self) -> None:
        for name in ("lib/cmake/VellumWebView/VellumWebViewTargets.cmake", "lib/libyogacore.a"):
            with self.subTest(name=name):
                self.refuse(f"names a folder of this build: {name}",
                            lambda view, build: (view / name).write_text(f"include {build}/include"))

    def test_a_cmake_file_the_installer_would_refuse_fails_the_build(self) -> None:
        targets = "lib/cmake/VellumWebView/VellumWebViewTargets.cmake"
        self.refuse(r"refuse VellumWebViewTargets.cmake: .*\(PULP_ENABLE_JS\)",
                    lambda view, _: (view / targets).write_text('"PULP_HAS_SKIA=1;PULP_ENABLE_JS=0"'))

    def test_an_undeclared_file_is_refused(self) -> None:
        self.refuse("undeclared file: view/lib/extra.a", lambda view, _: (view / "lib/extra.a").write_bytes(b"x"))

    def test_the_headers_are_the_source_trees_without_the_named_exclusions(self) -> None:
        for name in ("view/widgets.hpp", "web/browser_window_host.hpp", "value/param_model.hpp"):
            with self.subTest(name=name):
                self.refuse(f"missing: vellum/{name}", lambda view, _: (view / "include/vellum" / name).unlink())
        for name in ("view/js_engine.hpp", "view/invented.hpp"):
            with self.subTest(name=name):
                self.refuse(f"extra: vellum/{name}",
                            lambda view, _: (view / "include/vellum" / name).write_bytes(b"x"))

    def test_the_skia_and_choc_headers_are_the_pinned_ones(self) -> None:
        for change in (Path.unlink, lambda header: header.write_bytes(b"y")):
            self.refuse("Skia or choc headers other than the pinned ones",
                        lambda view, _, change=change: change(view / "include" / SKIA_HEADER))

    def test_an_exclusion_must_name_a_real_header(self) -> None:
        stale = build_web_payload.EXCLUDED_HEADERS | {"vellum/view/gone.hpp"}
        with mock.patch.object(build_web_payload, "EXCLUDED_HEADERS", stale):
            self.refuse("does not exist: vellum/view/gone.hpp", lambda view, _: None)


class EditorHelper(unittest.TestCase):
    """vellum_add_web_editor checks its arguments before it makes a target, which a script cannot."""

    def call(self, arguments: str) -> str:
        helper = build_web_payload.REPO / "web/host/cmake/VellumWebViewEditor.cmake"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "other").mkdir()
            for name in ("a.txt", "b.txt", "other/a.txt"):
                (root / name).write_text("x")
            script = root / "call.cmake"
            script.write_text(f'include("{helper.as_posix()}")\nvellum_add_web_editor(e {arguments})\n')
            result = subprocess.run(["cmake", "-P", str(script)], cwd=root, text=True, capture_output=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            return " ".join(result.stderr.split())

    def test_a_wrong_call_is_refused(self) -> None:
        self.assertIn("add_executable command is not scriptable",
                      self.call("SOURCES a.cpp EXPORTED_FUNCTIONS open ASSETS a.txt b.txt"))
        for arguments, message in (
            ("", "SOURCES is required"),
            ("a.cpp SOURCES a.cpp", "unexpected or empty: a.cpp"),
            ("SOURCES a.cpp ASSETS", "unexpected or empty: ASSETS"),
            ("SOURCES a.cpp ASSETS absent.txt", "no asset file"),
            ("SOURCES a.cpp ASSETS other", "no asset file"),
            ("SOURCES a.cpp ASSETS a.txt other/a.txt", "two assets are named a.txt"),
        ):
            with self.subTest(arguments):
                self.assertIn(message, self.call(arguments))


if __name__ == "__main__":
    unittest.main()
