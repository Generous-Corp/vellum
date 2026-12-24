#!/usr/bin/env python3
"""Audit the ownership and thread boundary of Dawn renderer code."""

from __future__ import annotations

import pathlib
import re
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[2]
ALLOWED = {
    # The provider-owned implementation is the only Vellum native setter.
    ROOT / "graphics" / "src" / "dawn_bootstrap.cpp",
    # gpu-runtime's native bootstrap, the device library's only setter. It runs
    # through the coordinator, and Vellum builds it host-owned, so it installs
    # nothing unless a host registers it.
    ROOT / "gpu-runtime" / "src" / "dawn_native_bootstrap.cpp",
    # Pulp's default installer, mirrored byte for byte. Vellum's mirror build
    # turns on Pulp's host-owned proc-table switch, which compiles no setter
    # into it (tools/mirror/VellumMirror.cmake).
    ROOT / "mirror" / "core" / "render" / "src" / "gpu_proc_installer_native.cpp",
    # The framework port keeps the native default for non-mirror builds.
    ROOT / "framework" / "core" / "render" / "src" / "gpu_proc_installer_native.cpp",
    # A test app outside the SDK. It wraps the table Vellum installed, to find the GPU
    # device that it then loses. test_the_test_app_is_not_packed keeps it outside.
    ROOT / "tools" / "mirror" / "consumer" / "android-installed" / "window_host.cpp",
}

TEST_APP = "tools/mirror/consumer/android-installed"
SDK_PACKERS = ("scripts/build_sdk_artifact.py", "scripts/build_sterile_acceptance_bundle.py")
# An install or a copy of the app's folder or of one that holds it.
PACKS_TEST_APP = re.compile(
    r"android-installed|"
    r"(?:install\s*\(\s*DIRECTORY|copytree\s*\()[^)]*?[\"/\s]tools(?:/mirror(?:/consumer)?)?/?[\"\s]"
)


PRESSURE_REFERENCES = re.compile(
    r"graphite_pressure|GraphitePressure|GraphiteBudgetPool|graphite_budget_pool|"
    r"take_dawn_surface_oom|dawn_surface_device_lost|discard_dawn_surface_frame|"
    r"recreate_dawn_surface_device|present_dawn_surface_frame|dawn_surface_recovery"
)
PRESSURE_OWNERS = {
    "framework/core/render/src/skia_surface.cpp",
    "gpu-runtime/src/gpu_surface_dawn.cpp",
    "gpu-runtime/src/detail/dawn_surface_recovery.hpp",
    "gpu-runtime/src/detail/graphite_pressure.hpp",
    "gpu-runtime/src/detail/graphite_pressure_policy.hpp",
    "graphics/src/skia_dawn_surface.cpp",
}


def pressure_references_outside_renderer(path: str, source: str) -> bool:
    return path not in PRESSURE_OWNERS and PRESSURE_REFERENCES.search(source) is not None


DETAIL_INCLUDE = re.compile(r'#include "([^"]*)"')


def public_gpu_runtime_includes(path: Path) -> list[str]:
    """Which gpu-runtime internals `path` includes that need its public headers.

    Windows and Linux compile Vellum's own device layer without gpu-runtime's
    include directory, so an internal header it shares must not use one.
    """
    found, seen, queue = [], {path.resolve()}, [path.resolve()]
    while queue:
        current = queue.pop()
        source = current.read_text(encoding="utf-8")
        if current != path.resolve() and "#include <gpu_runtime/" in source:
            found.append(current.name)
        for name in DETAIL_INCLUDE.findall(source):
            header = (current.parent / name).resolve()
            if header not in seen and "detail" in header.parts and header.is_file():
                seen.add(header)
                queue.append(header)
    return sorted(found)


HOSTS = (
    "framework/core/view/platform/win/gpu_plugin_editor_host_win.cpp",
    "framework/core/view/platform/linux/gpu_plugin_editor_host_x11.cpp",
)


# A host may hold its surfaces in locals while it paints, so that a view that
# closes the editor does not free them: `skia_->present_frame(*gpu_, ...)` in one
# host is `skia.present_frame(gpu, ...)` in another.
PRESENT = r"\bskia_?(?:->|\.)present_frame\(\*?gpu_?,\s*"
LAST_OUTCOME = r"skia_?(?:->|\.)last_frame_outcome\(\)\)"
DIRECT_PRESENT = r"\bgpu_?(?:\(\))?(?:->|\.)end_frame\(\);"


def retry_contract_errors(source: str) -> list[str]:
    contracts = {
        "bounded scheduler": r"render::FrameRetry retry_;",
        "pending attempts wait": r"if \(retry_\.pending\(\)\) return false;",
        "fresh outcome": r"attempt_outcome_ = render::FrameOutcome::failed;\s*"
                         r"const bool reached_output = paint_once\((?:scope)?\);",
        "actual outcome": r"attempt_outcome_ = outcome;",
        "failed begin outcome": r"if \(!canvas\) \{\s*#if SK_MILESTONE >= 160\s*(?://[^\n]*\s*)*"
                                r"attempt_outcome_ =\s*" + PRESENT + LAST_OUTCOME + ";",
        "delayed service": r"retry_\.take_due\(render::FrameRetry::Clock::now\(\)\)",
        "failed retry stays failed": r"return reached_output;",
        "cancel": r"retry_\.cancel\(\);",
    }
    errors = [name for name, pattern in contracts.items() if not re.search(pattern, source)]
    if "SetTimer" in source:
        if "case WM_TIMER:" not in source or "KillTimer(hwnd_, retry_timer_id)" not in source:
            errors.append("native timer lifetime")
    else:
        # The plug-in's UI timer calls this, and it has to reach the retry.
        pump = re.search(r"void advance_frame\(double\b[^)]*\) override \{\n(.*?)\n    \}\n",
                         source, re.S)
        if not pump or "        retry_failed_frame();" not in pump[1].splitlines():
            errors.append("idle UI pump")
    return errors


IOS_HOSTS = (
    "framework/core/view/platform/ios/ios_editor_surface_host.mm",
    "framework/core/view/platform/ios/ios_window_surface_host.mm",
)
CAPTURE_HOSTS = (
    "framework/core/view/platform/mac/gpu_plugin_editor_host_mac.mm",
    "framework/core/view/platform/win/gpu_plugin_editor_host_win.cpp",
)


def settlement_errors(source: str, field: str, action: str) -> list[str]:
    """The host acts on present_frame()'s result only through settle_frame()."""
    pattern = (r"if \(render::settle_frame\(\w+\)\." + field + r"\)\s*"
               + re.escape(action))
    return [] if re.search(pattern, source) else [f"{action} not gated on {field}"]


def ios_retry_errors(source: str) -> list[str]:
    """Every frame's outcome reaches the bounded retry, which alone asks for a rejected frame again."""
    contracts = {
        "bounded scheduler": r"render::FrameRetry retry_;",
        "requests and due retries draw":
            r"const bool draw = take_frame_request\(needs_repaint_, retry_, now\);",
        "outcome settled by the retry":
            r"if \(draw\)\s*(?:\{\s*)?settle_retry\(retry_, render_frame\(\), now\);",
        "failed begin outcome":
            r"\w+ \? skia_surface_->end_frame\(\) : skia_surface_->last_frame_outcome\(\);",
        "present outcome":
            r"(?:return|const auto (\w+) =) skia_surface_->present_frame\(\*gpu_surface_, submitted\);"
            r"(?(1)[^}]*return \1;)",
    }
    source = re.sub(r"//.*", "", source)
    errors = [name for name, pattern in contracts.items() if not re.search(pattern, source)]
    if source.count("render_frame()") != 2:  # its definition and the one settled call
        errors.append("a frame drawn outside the retry")
    if re.search(r"\brequest_repaint\)\s*(?:\{\s*)?needs_repaint_", source):
        errors.append("a failed frame redrawn on every tick")
    return errors


def capture_errors(source: str) -> list[str]:
    start = source.find("capture_back_buffer_png() override {")
    if start < 0:
        return ["no capture path"]
    body = source[start:source.find("\n    }\n", start)]
    errors = []
    if re.search(DIRECT_PRESENT, body[body.find("read_current_rgba"):]):
        errors.append("presents directly after readback")
    if re.search(DIRECT_PRESENT, body):
        errors.append("presents directly instead of through the surface")
    if "last_frame_outcome()" not in body:
        errors.append("no-drawable outcome not carried into the present")
    if not re.search(PRESENT + r"submitted\)", body):
        errors.append("submission outcome not presented through the surface")
    if not re.search(r"render::settle_frame\(\w+\)\.request_repaint", body):
        errors.append("failed capture present does not ask for a frame")
    return errors


class GraphitePressureBoundary(unittest.TestCase):
    def test_the_framework_device_layer_needs_no_gpu_runtime_include_path(self) -> None:
        render = ROOT / "framework" / "core" / "render" / "src"
        for source in sorted(render.glob("*.cpp")):
            if source.name == "gpu_runtime_hooks.cpp":
                continue  # Compiled only where the device layer is gpu-runtime's.
            with self.subTest(source=source.name):
                self.assertEqual(public_gpu_runtime_includes(source), [])
        # The check sees a header that does need it.
        self.assertEqual(
            public_gpu_runtime_includes(ROOT / "gpu-runtime" / "src" / "gpu_surface_dawn.cpp"),
            ["dawn_errors.hpp", "log.hpp"])

    def test_editor_retries_use_current_status_and_a_delayed_ui_wake(self):
        for name in HOSTS:
            with self.subTest(name=name):
                self.assertEqual(retry_contract_errors((ROOT / name).read_text()), [])

    def test_retry_audit_rejects_stale_status_and_missing_wake(self):
        for name in HOSTS:
            source = (ROOT / name).read_text()
            for text in ("attempt_outcome_ = render::FrameOutcome::failed;",
                         "attempt_outcome_ = outcome;",
                         "retry_.take_due(render::FrameRetry::Clock::now())",
                         "return reached_output;", "retry_.cancel();"):
                with self.subTest(name=name, removed=text):
                    self.assertTrue(retry_contract_errors(source.replace(text, "")))
        source = (ROOT / HOSTS[1]).read_text()
        silent = source.replace("            animating_ = tick.animating;\n        }\n"
                                "        retry_failed_frame();\n",
                                "            animating_ = tick.animating;\n        }\n")
        self.assertNotEqual(silent, source)
        self.assertEqual(retry_contract_errors(silent), ["idle UI pump"])

    def test_retry_deadline_exceeds_device_cooldown_and_has_a_limit(self):
        policy = (ROOT / "framework/core/render/include/vellum/render/skia_surface.hpp").read_text()
        runtime = (ROOT / "gpu-runtime/src/gpu_surface_dawn.cpp").read_text()
        delay = int(re.search(r"delay = std::chrono::milliseconds\((\d+)\)", policy)[1])
        cooldown = int(re.search(r"recovery_after_ = now \+ std::chrono::milliseconds\((\d+)\)", runtime)[1])
        self.assertGreater(delay, cooldown)
        self.assertIn("attempts_ < limit", policy)
        self.assertIn("now < due_", policy)
        self.assertIn("if (frame_reached_output(outcome))", policy)
        self.assertNotIn("std::thread", policy)

    def test_pressure_recovery_counts_only_completed_output(self):
        core = (ROOT / "framework/core/render/src/skia_surface.cpp").read_text()
        self.assertIn("if (presented && ready && count_clean)", core)
        self.assertRegex(core, r"if \(!clean_frame_pending_\)\s*"
                               r"pressure_\.policy.observe")
        scene = (ROOT / "graphics/src/skia_dawn_surface.cpp").read_text()
        draw = scene[scene.index("bool draw_frame_once("):]
        self.assertLess(draw.index("if (!submit_frame(&stats"),
                        draw.index("GraphiteEvent::clean_frame"))
        self.assertLess(draw.index("if (stale())"), draw.index("GraphiteEvent::clean_frame"))

    def test_render_submits_have_one_pressure_poll(self):
        for name in ("graphics/src/skia_dawn_surface.cpp",
                     "framework/core/render/src/skia_surface.cpp"):
            with self.subTest(name=name):
                text = (ROOT / name).read_text(encoding="utf-8")
                self.assertEqual(len(re.findall(r"context_->submit\s*\(", text)), 1)
                self.assertRegex(
                    text, r"(?s)bool submit_graphite\([^{}]+\{[^{}]*context_->submit"
                          r"[^{}]*poll_graphite_pressure\("
                )
                self.assertRegex(
                    text, r"(?s)bool poll_graphite_pressure\([^{}]+\{[^{}]*pressure_\.poll\("
                )
        adapter = (ROOT / "gpu-runtime/src/detail/graphite_pressure.hpp").read_text()
        self.assertRegex(adapter, r"#if SK_MILESTONE >= 160")
        self.assertEqual(adapter.count("context.oomed()"), 1)

    def test_dawn_callbacks_deliver_pressure_to_the_renderers(self):
        gpu = (ROOT / "gpu-runtime/src/gpu_surface_dawn.cpp").read_text()
        scene = (ROOT / "graphics/src/skia_dawn_surface.cpp").read_text()
        self.assertRegex(gpu, r"ErrorType::OutOfMemory\)\s*\{\s*signals->oom.store")
        self.assertRegex(scene, r"ErrorType::OutOfMemory\)\s*\{\s*signals->oom.fetch_add")
        self.assertIn("const bool oom = dawn_epoch != dawn_oom_seen_;", scene)
        self.assertRegex(gpu, r"bool failed_acquire\(\)[^}]*device_lost\(\) \|\| has_oom\(\)")
        self.assertRegex(scene, r"auto fail = \[&\]\(int saved\)[^}]*poll_graphite_pressure")

    def test_native_present_results_reach_the_damage_tracker(self):
        gpu = (ROOT / "gpu-runtime/src/gpu_surface_dawn.cpp").read_text()
        host = (ROOT / "framework/core/view/platform/mac/window_host_mac.mm").read_text()
        self.assertIn("const auto status = surface_.Present();", gpu)
        self.assertIn("status == wgpu::Status::Success", gpu)
        self.assertRegex(host, r"(?s)if \(partial_repaint_enabled_ && tracker_\.is_dirty\(\)"
                               r"[^{}]*!skia_surface_->requires_full_repaint\(\)")
        self.assertRegex(host, r"(?s)outcome = skia_surface_->present_frame\("
                               r".*?frame_reached_output\(outcome\).*?tracker_\.clear\(\)")

    def test_every_host_settles_damage_by_the_shared_rule(self):
        mac = (ROOT / "framework/core/view/platform/mac/gpu_plugin_editor_host_mac.mm").read_text()
        paint = mac[mac.index("    bool paint() {"):mac.index("    void queue_paint() {")]
        self.assertEqual(settlement_errors(paint, "retire_damage", "clear_pending_dirty()"), [])
        self.assertEqual(len(re.findall(r"^\s*clear_pending_dirty\(\);", paint, re.M)), 0)
        for name in IOS_HOSTS:
            with self.subTest(name=name):
                source = (ROOT / name).read_text()
                self.assertEqual(ios_retry_errors(source), [])
                self.assertNotIn("== render::FrameOutcome::recreate", source)

    def test_captures_present_through_the_surface(self):
        for name in CAPTURE_HOSTS:
            with self.subTest(name=name):
                source = (ROOT / name).read_text()
                self.assertEqual(capture_errors(source), [])

    def test_no_drawable_paints_settle_through_the_surface(self):
        hosts = (
            "framework/core/view/platform/mac/gpu_plugin_editor_host_mac.mm",
            "framework/core/view/platform/win/gpu_plugin_editor_host_win.cpp",
            "framework/core/view/platform/linux/gpu_plugin_editor_host_x11.cpp",
        )
        for name in hosts:
            with self.subTest(name=name):
                src = (ROOT / name).read_text()
                self.assertRegex(src, PRESENT + LAST_OUTCOME)
                self.assertNotRegex(src, r"(?s)if \(!(?:canvas|c)\) \{[^}]*?" + DIRECT_PRESENT + r"\s*return")

    def test_failed_frames_get_a_bounded_retry(self):
        header = (ROOT / "framework/core/render/include/vellum/render/skia_surface.hpp").read_text()
        finish = header[header.index("void finish(FrameOutcome outcome"):header.index("void cancel()")]
        self.assertNotIn("FrameOutcome::recreate", finish)
        self.assertIn("attempts_ < limit", finish)

    def test_pressure_fallback_checks_the_canvas_first(self):
        src = (ROOT / "framework/core/canvas/src/skia_canvas_shaders.cpp").read_text()
        body = src[src.index("bool SkiaCanvas::save_layer_with_sksl_post_effect"):]
        self.assertLess(body.index("if (!canvas_) return plain_fallback();"),
                        body.index("omit_optional_effects_"))

    def test_settlement_audit_rejects_the_unguarded_forms(self):
        self.assertNotEqual(
            settlement_errors("        clear_pending_dirty();\n", "retire_damage",
                              "clear_pending_dirty()"), [])
        for skia, gpu in (("skia_->", "gpu_->"), ("skia->", "gpu->"), ("skia.", "gpu."),
                          ("scope.skia().", "scope.gpu().")):
            with self.subTest(gpu=gpu):
                self.assertIn("presents directly after readback", capture_errors(
                    "capture_back_buffer_png() override {\n"
                    f"        {skia}end_frame();\n"
                    f"        const bool ok = {skia}read_current_rgba(px, w, h);\n"
                    f"        {gpu}end_frame();\n"
                    "    }\n"))

    def test_ios_retry_audit_rejects_a_dropped_or_unbounded_retry(self):
        settled = "settle_retry(retry_, render_frame(), now);"
        for name in IOS_HOSTS:
            source = (ROOT / name).read_text()
            self.assertEqual(source.count(settled), 1, name)
            for changed, error in (
                ("(void)render_frame();", "outcome settled by the retry"),
                (settled + " render_frame();", "a frame drawn outside the retry"),
                (settled + " if (render::settle_frame(shown).request_repaint)"
                           " needs_repaint_.store(true);",
                 "a failed frame redrawn on every tick"),
            ):
                with self.subTest(name=name, error=error):
                    self.assertEqual(ios_retry_errors(source.replace(settled, changed)), [error])

    def test_audio_and_worker_sources_do_not_reference_render_recovery(self):
        suffixes = {".h", ".hpp", ".c", ".cc", ".cpp", ".cxx", ".mm"}
        for directory in ("foundation", "runtime", "framework/core", "graphics/src",
                          "gpu-runtime/src", "gpu-runtime/include", "integrations", "bindings"):
            for path in (ROOT / directory).rglob("*"):
                relative = path.relative_to(ROOT).as_posix()
                if path.suffix not in suffixes or not path.is_file() or "tests" in path.parts:
                    continue
                self.assertFalse(
                    pressure_references_outside_renderer(relative, path.read_text(errors="replace")),
                    relative,
                )

    def test_the_test_app_is_not_packed(self):
        self.assertTrue((ROOT / TEST_APP / "window_host.cpp").is_file())
        lists = [ROOT / name for name in SDK_PACKERS]
        for path in ROOT.rglob("*"):
            relative = path.relative_to(ROOT)
            if any(part == ".git" or part.startswith("build") for part in relative.parts):
                continue
            if relative.as_posix().startswith(TEST_APP + "/"):
                continue
            if path.name == "CMakeLists.txt" or path.suffix == ".cmake":
                lists.append(path)
        self.assertIn(ROOT / "CMakeLists.txt", lists)
        self.assertIn(ROOT / "tools/mirror/VellumMirror.cmake", lists)
        for path in lists:
            self.assertIsNone(PACKS_TEST_APP.search(path.read_text(errors="replace")), path)

    def test_the_packing_audit_detects_the_app_and_its_folders(self):
        for source in (
            f'install(FILES {TEST_APP}/window_host.cpp DESTINATION share)',
            'install(DIRECTORY tools/mirror/consumer/ DESTINATION share)',
            'install(DIRECTORY "${PROJECT_SOURCE_DIR}/tools/mirror" DESTINATION share)',
            'shutil.copytree(repo / "tools", payload / "tools")',
        ):
            self.assertIsNotNone(PACKS_TEST_APP.search(source), source)
        self.assertIsNone(PACKS_TEST_APP.search('install(DIRECTORY include/ DESTINATION include)'))

    def test_boundary_detects_an_audio_side_dependency(self):
        source = '#include "detail/graphite_pressure.hpp"'
        self.assertTrue(
            pressure_references_outside_renderer("gpu-runtime/src/gpu_compute.cpp", source)
        )
        self.assertFalse(
            pressure_references_outside_renderer("gpu-runtime/src/gpu_surface_dawn.cpp", source)
        )


def main() -> int:
    offenders: list[pathlib.Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in {".cpp", ".cc", ".cxx", ".mm", ".hpp", ".h"}:
            continue
        if any(part == ".git" or part.startswith("build") for part in path.parts):
            continue
        contents = path.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"\bdawnProcSetProcs\s*\(", contents) and path not in ALLOWED:
            offenders.append(path.relative_to(ROOT))
    if offenders:
        print("unapproved Dawn proc-table setters:", *offenders, sep="\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(GraphitePressureBoundary)
    passed = unittest.TextTestRunner().run(suite).wasSuccessful()
    raise SystemExit(main() or int(not passed))
