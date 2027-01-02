from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import plistlib
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[2]
CLI = REPO / "cli/vellum_cli.py"
BACKEND = REPO / "cli/vellum_native_backend.py"
sys.path.insert(0, str(REPO / "cli"))
try:
    import vellum_dev
    import vellum_web_backend as web
    BACKEND_MODULE = runpy.run_path(str(BACKEND))
finally:
    sys.path.pop(0)
capture_matrix = BACKEND_MODULE["capture_matrix"]
scenario_arguments = BACKEND_MODULE["scenario_arguments"]
require_command_proof = BACKEND_MODULE["require_command_proof"]
validate_component_source = BACKEND_MODULE["validate_component_source"]
build_component_modules = BACKEND_MODULE["build_component_modules"]
component_sdk_root = BACKEND_MODULE["component_sdk_root"]
build_app = BACKEND_MODULE["build_app"]
ensure_app = BACKEND_MODULE["ensure_app"]
BackendFailure = BACKEND_MODULE["BackendFailure"]
command_result = BACKEND_MODULE["command_result"]
PACKAGED_FONT_NAMES = BACKEND_MODULE["PACKAGED_FONT_NAMES"]
LEGAL_DOCUMENT_NAMES = BACKEND_MODULE["LEGAL_DOCUMENT_NAMES"]


def run(arguments: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        cwd=REPO,
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, **(env or {})},
    )


def fake_gpu_sdk(root: Path, target: str = "darwin-arm64") -> Path:
    sdk = root / "sdk"
    sdk.mkdir()
    (sdk / "metadata.json").write_text(json.dumps({
        "schema": "vellum.sdk-artifact.v1",
        "target": target,
        "capabilities": {"gpu_renderer": True, "custom_components": True},
    }), encoding="utf-8")
    return sdk


def fake_build_sdk(root: Path) -> Path:
    sdk = fake_gpu_sdk(root)
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("the native backend fixture requires Node")
    sdk_node = sdk / "node/bin/node"
    sdk_node.parent.mkdir(parents=True)
    sdk_node.write_text(
        f"#!/bin/sh\nexec {shlex.quote(node)} \"$@\"\n",
        encoding="utf-8",
    )
    sdk_node.chmod(0o755)
    host = sdk / "sdk/bin/vellum-app-host"
    host.parent.mkdir(parents=True)
    host.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    host.chmod(0o755)
    libraries = sdk / "sdk/lib"
    libraries.mkdir(parents=True)
    for name in (
        "libvellum-authoring.dylib",
        "libvellum-gpu.dylib",
        "libvellum-skia-dawn-provider.dylib",
    ):
        (libraries / name).write_bytes(b"test")
    mirror_libraries = sdk / "sdk/mirror/lib"
    mirror_libraries.mkdir(parents=True)
    for name in ("libvellum-mirror-foundation.dylib", "libvellum-mirror-state-core.dylib"):
        (mirror_libraries / name).write_bytes(b"test")
    fonts = sdk / "sdk/share/vellum/fonts"
    fonts.mkdir(parents=True)
    for name in PACKAGED_FONT_NAMES:
        (fonts / name).write_bytes(f"test font: {name}\n".encode())
    legal = sdk / "sdk/share/doc/Vellum"
    legal.mkdir(parents=True)
    for name in LEGAL_DOCUMENT_NAMES:
        (legal / name).write_text(f"test legal document: {name}\n", encoding="utf-8")
    bundler = sdk / "ui/scripts/build-project.mjs"
    bundler.parent.mkdir(parents=True)
    bundler.write_text(
        "import { copyFileSync, writeFileSync } from 'node:fs';\n"
        "copyFileSync(process.argv[2], process.argv[3]);\n"
        "writeFileSync(process.argv[3] + '.map', "
        "\"{\\\"version\\\":3,\\\"sources\\\":[\\\"vellum://app/src/main.tsx\\\"],"
        "\\\"sourcesContent\\\":[\\\"\\\"],\\\"names\\\":[],\\\"mappings\\\":\\\"\\\"}\\n\");\n",
        encoding="utf-8",
    )
    return sdk


class NativeBackendTests(unittest.TestCase):
    def create_project(self, root: Path) -> Path:
        project = root / "application"
        completed = run([sys.executable, str(CLI), "create", "Native Test", "-d", str(project), "--json"])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return project

    def test_unsupported_target_fails_with_stable_backend_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            completed = run([
                sys.executable, str(BACKEND), "build", "--project", str(project),
                "--json", "--target", "web",
            ], env={"VELLUM_SDK_ROOT": str(fake_gpu_sdk(root))})
            self.assertEqual(completed.returncode, 4)
            payload = json.loads(completed.stdout)
            self.assertEqual(set(payload), {
                "schema", "command", "ok", "status", "message", "data", "diagnostics"
            })
            self.assertEqual(payload["schema"], "vellum.backend.result.v1")
            self.assertEqual(payload["status"], "unsupported_target")
            self.assertFalse(payload["ok"])

    def test_dev_reload_gracefully_quits_then_relaunches_with_honest_continuity(self) -> None:
        app = {"app": Path("/tmp/reload-proof.app")}
        context = {
            "application_id": "dev.vellum.reload-proof",
            "capabilities": {"persistence": "state-v1"},
        }
        args = SimpleNamespace(
            target="macos", no_build=True, self_test=False,
            no_window=False, dev_reload=True,
        )
        completed = subprocess.CompletedProcess(["osascript"], 0, "", "")
        with (
            mock.patch.dict(
                command_result.__globals__,
                {"ensure_app": mock.Mock(return_value=app)},
            ),
            mock.patch.object(
                command_result.__globals__["subprocess"], "run",
                return_value=completed,
            ) as stop,
            mock.patch.dict(
                command_result.__globals__,
                {"run_checked": mock.Mock(return_value=completed)},
            ),
        ):
            payload = command_result("run", args, context, Path("/tmp/sdk"))
        self.assertEqual(payload["status"], "reloaded")
        self.assertEqual(payload["data"]["continuity"], "persisted-state-v1")
        self.assertIn('application id "dev.vellum.reload-proof"', stop.call_args.args[0][2])

    def built_project(self, root: Path) -> tuple[dict, Path, Path]:
        return self.rebuilt(root, self.create_project(root))

    def rebuilt(self, root: Path, project: Path) -> tuple[dict, Path, Path]:
        sdk = fake_build_sdk(root)
        context = BACKEND_MODULE["project_context"](str(project))

        def record_command(arguments: list[str], *, cwd: Path | None = None):
            bundle = Path(arguments[3])
            bundle.write_text("void 0;\n", encoding="utf-8")
            bundle.with_suffix(f"{bundle.suffix}.map").write_text('{"version":3}\n', encoding="utf-8")
            return subprocess.CompletedProcess(arguments, 0, "", "")

        with mock.patch.dict(build_app.__globals__, {"run_checked": record_command}):
            built = build_app(context, sdk)
        return context, sdk, built["app"]

    @unittest.skipUnless(os.name == "posix", "requires POSIX permission bits")
    def test_app_replacement_preserves_normal_bundle_mode_when_packaged(self):
        for mask in (0o022, 0o077):
            with self.subTest(mask=mask), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                previous = os.umask(mask)
                try:
                    normal = root / "normal"
                    normal.mkdir()
                    context, sdk, app = self.built_project(root)
                    with vellum_dev.stage_build(context, Path("macos") / app.name, BackendFailure) as (stage, _):
                        self.assertEqual(stage.parent.stat().st_mode & 0o077, 0)
                    with mock.patch.dict(command_result.__globals__, {"ensure_app": lambda *_: {"app": app}}), \
                            mock.patch.object(shutil, "which", return_value=None):
                        result = command_result("package", SimpleNamespace(output="dist"), context, sdk)
                    packaged = Path(result["data"]["output"])
                    expected = normal.stat().st_mode & 0o777
                    self.assertEqual([item.stat().st_mode & 0o777 for item in (app, packaged)], [expected, expected])
                finally:
                    os.umask(previous)

    def test_app_replacement_failure_preserves_working_app(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            context, sdk, app = self.built_project(Path(temporary))
            bundle = app / "Contents/Resources/app.js"
            original = bundle.read_bytes()
            inode = app.stat().st_ino
            context["entry"].write_text("const replacement = true;\n")
            with mock.patch.object(os, "replace", side_effect=OSError("rename refused")), \
                    mock.patch("ctypes.CDLL", side_effect=OSError("exchange refused")):
                with self.assertRaises(OSError):
                    build_app(context, sdk)
            self.assertTrue(app.is_dir(), "failed publication removed the working app")
            self.assertEqual(app.stat().st_ino, inode)
            self.assertEqual(bundle.read_bytes(), original)
            self.assertEqual(list(app.parent.iterdir()), [app])

    def test_app_replacement_interrupted_before_and_after_exchange(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            context, sdk, app = self.built_project(Path(temporary))
            original = (app / "Contents/Resources/app.js").read_bytes()
            publish = vellum_dev.publish_app
            context["entry"].write_text("const replacement = true;\n")
            for after in (False, True):
                def interrupt(staging, destination, **options):
                    if after:
                        publish(staging, destination, **options)
                    raise KeyboardInterrupt

                with mock.patch.object(vellum_dev, "publish_app", interrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        build_app(context, sdk)
                expected = context["entry"].read_bytes() if after else original
                self.assertEqual((app / "Contents/Resources/app.js").read_bytes(), expected)
                self.assertEqual(list(app.parent.iterdir()), [app])

    def test_app_replacement_refuses_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            context, sdk, app = self.built_project(Path(temporary))
            outside = Path(temporary) / "original"
            app.rename(outside)
            app.symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(BackendFailure, "linked app"):
                build_app(context, sdk)
            self.assertTrue(app.is_symlink())
            self.assertTrue((outside / "Contents/Resources/app.js").is_file())

    def test_app_replacement_exchanges_complete_trees(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            context, sdk, app = self.built_project(Path(temporary))
            previous = app.stat().st_ino
            context["entry"].write_text("const replacement = true;\n")
            updated = build_app(context, sdk)
            self.assertEqual(app, updated["app"])
            self.assertNotEqual(app.stat().st_ino, previous)
            self.assertEqual(updated["bundle"].read_bytes(), context["entry"].read_bytes())
            self.assertTrue(updated["source_map"].is_file())
            self.assertEqual(ensure_app(context, sdk, no_build=True)["app"], app)
            self.assertEqual(list(app.parent.iterdir()), [app])

    def test_app_replacement_refuses_unowned_or_modified_trees(self):
        for change in ("foreign", "restored", "extra", "edited", "link", "other project", "parent"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                context, sdk, app = self.built_project(Path(tmp))
                original = Path(tmp) / "backup"
                if change == "foreign":
                    app.rename(original)
                    app.mkdir()
                    (app / "personal").write_text("mine")
                elif change == "restored":
                    app.rename(original)
                    shutil.copytree(original, app)
                elif change == "extra":
                    (app / "empty").mkdir()
                elif change == "edited":
                    (app / "Contents/Resources/app.js").write_text("keep this")
                elif change == "link":
                    (app / "linked").symlink_to(context["entry"])
                elif change == "other project":
                    lock = context["root"] / "framework.lock"
                    value = json.loads(lock.read_text())
                    value["project"]["id"] = "f" * 24
                    lock.write_text(json.dumps(value))
                    context = BACKEND_MODULE["project_context"](str(context["root"]))
                elif change == "parent":
                    app.parent.rename(original)
                    app.parent.symlink_to(original, target_is_directory=True)

                def state():
                    return (app.stat().st_ino, {p.relative_to(app): p.read_bytes() if p.is_file() else None
                                               for p in app.rglob("*")})

                before = state()
                with self.assertRaises(BackendFailure) as caught:
                    build_app(context, sdk)
                self.assertEqual(caught.exception.status, "unsafe_destination")
                self.assertEqual(state(), before)

    def test_app_replacement_serializes_publishers_and_rechecks_ownership(self):
        with tempfile.TemporaryDirectory() as tmp:
            context, sdk, app = self.built_project(Path(tmp))
            entered, contending, proceed = Event(), Event(), Event()
            original = vellum_dev.publish_app
            import fcntl
            acquire = fcntl.flock

            def observe_lock(fd, mode):
                if entered.is_set():
                    contending.set()
                return acquire(fd, mode)

            def hold(staging, destination, **options):
                if entered.is_set():
                    self.fail("second publisher exchanged an edited app")
                original(staging, destination, **options)
                entered.set()
                self.assertTrue(proceed.wait(10))

            with mock.patch.object(vellum_dev, "publish_app", hold), \
                    mock.patch.object(fcntl, "flock", observe_lock), ThreadPoolExecutor(2) as pool:
                first = pool.submit(build_app, context, sdk)
                try:
                    self.assertTrue(entered.wait(10))
                    second = pool.submit(build_app, context, sdk)
                    self.assertTrue(contending.wait(10))
                    (app / "user.txt").write_text("preserve")
                finally:
                    proceed.set()
                first.result(timeout=10)
                with self.assertRaises(BackendFailure) as refused:
                    second.result(timeout=10)
                self.assertEqual(refused.exception.status, "unsafe_destination")
                self.assertEqual((app / "user.txt").read_text(), "preserve")

    def test_app_replacement_preserves_unexpected_retired_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            context, sdk, app = self.built_project(Path(tmp))
            original = vellum_dev.publish_app
            saved = []
            previous = app.stat()
            context["entry"].write_text("const newer = true;")

            def race(staging, destination, **options):
                (destination / "mine").write_text("important")
                original(staging, destination, **options)
                saved.append(staging / "mine")

            with mock.patch.object(vellum_dev, "publish_app", race), mock.patch("sys.stderr") as log:
                updated = build_app(context, sdk)
            self.assertIn("cleanup incomplete", str(log.write.call_args_list))
            self.assertFalse(os.path.samestat(previous, app.stat()))
            self.assertEqual(updated["bundle"].read_bytes(), context["entry"].read_bytes())
            self.assertTrue(os.path.samestat(previous, saved[0].parent.stat()))
            self.assertEqual(saved[0].read_text(), "important")

    def test_app_replacement_delayed_publisher_cannot_overwrite_new_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            context, sdk, app = self.built_project(Path(tmp))
            original = build_app.__globals__["commit_build"]
            ready, proceed = Event(), Event()

            def delayed(*args):
                if not ready.is_set():
                    ready.set()
                    self.assertTrue(proceed.wait(10))
                original(*args)

            with mock.patch.dict(build_app.__globals__, {"commit_build": delayed}), ThreadPoolExecutor(1) as pool:
                old = pool.submit(build_app, context, sdk)
                try:
                    self.assertTrue(ready.wait(10))
                    context["entry"].write_text("const current = true;")
                    build_app(context, sdk)
                finally:
                    proceed.set()
                with self.assertRaises(BackendFailure) as stale:
                    old.result(timeout=10)
                self.assertEqual(stale.exception.status, "source_changed")
            self.assertEqual((app / "Contents/Resources/app.js").read_bytes(), context["entry"].read_bytes())

    def test_app_replacement_rejects_stale_context_on_both_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = self.create_project(Path(tmp))
            sdk = fake_build_sdk(Path(tmp))
            (project / "src/other.tsx").write_text("export default 2;")
            (project / "native/other.cpp").write_text("int value;")
            manifest = project / "app.toml"
            lock = project / "framework.lock"
            edits = [(manifest, manifest.read_text().replace("src/main.tsx", "src/other.tsx")),
                     (lock, json.dumps({**json.loads(lock.read_text()), "revision": 42})),
                     (project / "native/components.toml", '[manifest]\nschema = "vellum.components.v1"\n'
                      'components = ["other"]\n[component.other]\nnative_source = "native/other.cpp"\nweb = "fallback"\n')]
            for backend in (BACKEND_MODULE, vars(web)):
                context = backend["project_context"](str(project))
                for path, changed in edits:
                    original = path.read_text()
                    path.write_text(changed)
                    with mock.patch.object(web, "validate_web_payload"), mock.patch.object(web, "sdk_node"), \
                            mock.patch.dict(backend["build_app"].__globals__, {"run_checked": mock.Mock(
                                side_effect=AssertionError("stale command ran"))}):
                        with self.assertRaises(backend["BackendFailure"]) as caught:
                            backend["build_app"](context, sdk)
                    self.assertEqual(caught.exception.status, "source_changed")
                    path.write_text(original)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires POSIX FIFOs")
    def test_app_replacement_record_swap_during_open(self):
        for receipt, fifo in ((True, True), (False, True), (True, False), (False, False)):
            with tempfile.TemporaryDirectory() as tmp:
                context, sdk, app = self.built_project(Path(tmp))
                before = app.stat()
                path = (next(app.parent.parent.glob(".*.owner")) if receipt else
                        app / "Contents/Resources/source-digest.json")
                original = os.open

                def swap(file, flags, *args, **kwargs):
                    if Path(file) == path:
                        self.assertTrue(flags & os.O_NONBLOCK)
                        moved = path.with_suffix(".saved")
                        path.rename(moved)
                        if fifo:
                            os.mkfifo(path)
                        else:
                            shutil.copyfile(moved, path)
                    return original(file, flags, *args, **kwargs)

                with mock.patch.object(os, "open", swap), self.assertRaises(BackendFailure) as caught:
                    ensure_app(context, sdk, no_build=not receipt)
                self.assertEqual(path.is_fifo(), fifo)
                self.assertTrue(path.with_suffix(".saved").is_file())
                self.assertEqual(caught.exception.status, "unsafe_destination" if receipt else "build_stale")
                self.assertTrue(os.path.samestat(before, app.stat()))

    def test_no_build_runs_a_fresh_build(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            context, sdk, app = self.built_project(Path(temporary))
            self.assertEqual(ensure_app(context, sdk, no_build=True)["app"], app)

    def test_no_build_refuses_an_edited_source_without_a_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            context, sdk, _ = self.built_project(Path(temporary))
            entry = context["root"] / "src/main.tsx"
            entry.write_text(entry.read_text(encoding="utf-8") + "\n// edited\n", encoding="utf-8")
            with self.assertRaisesRegex(BackendFailure, "stale.*source digest") as caught:
                ensure_app(context, sdk, no_build=True)
            self.assertEqual(caught.exception.status, "build_stale")

    def test_no_build_refuses_an_edited_input_outside_the_watched_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            helper = project / "helper.ts"
            helper.write_text("export const a = 1;\n", encoding="utf-8")
            context, sdk, _ = self.rebuilt(root, project)
            helper.write_text("export const a = 2;\n", encoding="utf-8")
            with self.assertRaisesRegex(BackendFailure, "stale.*source digest") as caught:
                ensure_app(context, sdk, no_build=True)
            self.assertEqual(caught.exception.status, "build_stale")

    def test_a_source_edited_during_the_build_is_not_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            sdk = fake_build_sdk(root)
            context = BACKEND_MODULE["project_context"](str(project))

            def bundle_while_editing(arguments: list[str], *, cwd: Path | None = None):
                bundle = Path(arguments[3])
                bundle.write_text("void 0;\n", encoding="utf-8")
                bundle.with_suffix(f"{bundle.suffix}.map").write_text('{"version":3}\n', encoding="utf-8")
                entry = project / "src/main.tsx"
                entry.write_text(entry.read_text(encoding="utf-8") + "\n// mid-build\n", encoding="utf-8")
                return subprocess.CompletedProcess(arguments, 0, "", "")

            with mock.patch.dict(build_app.__globals__, {"run_checked": bundle_while_editing}):
                with self.assertRaises(BackendFailure) as caught:
                    build_app(context, sdk)
            self.assertEqual(caught.exception.status, "source_changed")
            self.assertFalse((project / ".vellum/build/macos" / f"{context['slug']}.app").exists())

    def test_no_build_refuses_a_build_with_no_recorded_digest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            context, sdk, app = self.built_project(Path(temporary))
            record = app / "Contents/Resources" / "source-digest.json"
            record.unlink()
            with self.assertRaisesRegex(BackendFailure, "records no source digest") as caught:
                ensure_app(context, sdk, no_build=True)
            self.assertEqual(caught.exception.status, "build_stale")
            record.write_text("not json", encoding="utf-8")
            with self.assertRaises(BackendFailure):
                ensure_app(context, sdk, no_build=True)

    def test_entry_cannot_escape_project(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            manifest = (project / "app.toml").read_text(encoding="utf-8")
            manifest = manifest.replace('entry = "src/main.tsx"', 'entry = "../outside.tsx"')
            (project / "app.toml").write_text(manifest, encoding="utf-8")
            completed = run([
                sys.executable, str(BACKEND), "build", "--project", str(project), "--json",
            ], env={"VELLUM_SDK_ROOT": str(fake_gpu_sdk(root))})
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(json.loads(completed.stdout)["status"], "invalid_app_manifest")

    def test_argument_errors_remain_json(self) -> None:
        completed = run([sys.executable, str(BACKEND), "build", "--json"])
        self.assertEqual(completed.returncode, 2)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["schema"], "vellum.backend.result.v1")
        self.assertEqual(payload["status"], "invalid_arguments")

    def test_capture_matrix_is_versioned_bounded_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            parsed = capture_matrix({"root": project}, "tests/capture-matrix.json")
            self.assertEqual(parsed["captures"], [{"name": "home", "scenario": "smoke"}])
            self.assertEqual(parsed["columns"], 1)
            self.assertEqual(parsed["background"], (24, 26, 32, 255))

            matrix_path = project / "tests/capture-matrix.json"
            value = json.loads(matrix_path.read_text(encoding="utf-8"))
            value["captures"].append({"name": "home", "scenario": "smoke"})
            matrix_path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(BackendFailure, "duplicated"):
                capture_matrix({"root": project}, "tests/capture-matrix.json")

    def test_semantic_input_and_key_steps_are_ordered_bounded_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            scenario_path = project / "tests/scenarios/editor.json"
            scenario_path.write_text(json.dumps({
                "schema": "vellum.scenario.v1",
                "name": "editor",
                "viewport": {"width": 640, "height": 400},
                "steps": [
                    {"action": "press", "target": "open-editor"},
                    {"action": "input", "target": "title-input", "text": "Roadmap 🧭"},
                    {"action": "key", "target": "title-input", "key": "Enter"},
                    {"action": "capture", "name": "saved"},
                ],
            }), encoding="utf-8")
            arguments, name = scenario_arguments({"root": project}, "editor")
            self.assertEqual(name, "editor")
            self.assertEqual(arguments, [
                "--expect-width", "640", "--expect-height", "400",
                "--press", "open-editor",
                "--input", "title-input", "Roadmap 🧭",
                "--key", "title-input", "Enter",
            ])

            invalid_steps = [
                {"action": "input", "target": "title-input", "text": "x", "mode": "append"},
                {"action": "input", "target": "title-input", "text": "x" * (64 * 1024 + 1)},
                {"action": "key", "target": "title-input", "key": "Meta+S"},
                {"action": "key", "target": "title-input", "key": ["Enter"]},
            ]
            for step in invalid_steps:
                value = json.loads(scenario_path.read_text(encoding="utf-8"))
                value["steps"] = [step]
                scenario_path.write_text(json.dumps(value), encoding="utf-8")
                with self.subTest(step=step["action"]), self.assertRaises(BackendFailure) as caught:
                    scenario_arguments({"root": project}, "editor")
                self.assertEqual(caught.exception.status, "invalid_scenario")

            for action in ("pointer", "assert-state"):
                value = json.loads(scenario_path.read_text(encoding="utf-8"))
                value["schema"] = "vellum.scenario.v2"
                value["steps"] = [{"action": action, "target": "title-input"}]
                scenario_path.write_text(json.dumps(value), encoding="utf-8")
                with self.subTest(action=action), self.assertRaises(BackendFailure) as caught:
                    scenario_arguments({"root": project}, "editor")
                self.assertEqual(caught.exception.status, "unsupported_scenario_action")

    def test_v2_text_composition_and_accessibility_steps_map_to_native_host(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = self.create_project(Path(temporary))
            scenario_path = project / "tests/scenarios/text-v2.json"
            scenario_path.write_text(json.dumps({
                "schema": "vellum.scenario.v2",
                "name": "text semantics",
                "steps": [
                    {"action": "focus", "target": "title-input"},
                    {"action": "input", "target": "title-input", "value": "GPU Notes"},
                    {"action": "key", "target": "title-input", "value": "ArrowLeft"},
                    {"action": "compose", "target": "title-input", "value": "日本語"},
                    {
                        "action": "assert-accessibility",
                        "target": "title-input",
                        "expect": {
                            "label": "Board title",
                            "role": "text-field",
                            "value": "GPU Notes日本語",
                        },
                    },
                ],
            }), encoding="utf-8")
            arguments, name = scenario_arguments({"root": project}, "text-v2")
            self.assertEqual(name, "text semantics")
            self.assertEqual(arguments, [
                "--focus", "title-input",
                "--input", "title-input", "GPU Notes",
                "--key", "title-input", "ArrowLeft",
                "--compose", "title-input", "日本語",
                "--assert-accessibility", "title-input",
                '{"label":"Board title","role":"text-field","value":"GPU Notes日本語"}',
            ])

    def command_scenario(self, root: Path, *targets: str) -> None:
        (root / "tests/scenarios").mkdir(parents=True)
        (root / "tests/scenarios/smoke.json").write_text(json.dumps({
            "schema": "vellum.scenario.v2", "name": "commands",
            "steps": [{"action": "command", "target": target} for target in targets]
            or [{"action": "wait-for-idle"}],
        }), encoding="utf-8")

    def test_a_command_step_needs_the_hosts_proof_that_it_ran_and_had_an_effect(self) -> None:
        proof = "command={} invoked=1 changed=1\n".format
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self.command_scenario(root, "item.add", "item.rename")
            context = {"root": root}
            banner = "vellum-app-host: renderer=Skia Graphite backend=Metal fallback=false\n"
            require_command_proof(context, None, proof("item.add") + proof("item.rename") + banner)
            refused = {
                "the host found the commands defined and said no more": banner,
                "one command unproven": proof("item.add") + banner,
                "the other command": proof("item.add") + proof("item.archive") + banner,
                "out of order": proof("item.rename") + proof("item.add") + banner,
                "ran without an effect": "command=item.add invoked=1 changed=0\n" + proof("item.rename"),
                "not run": "command=item.add invoked=0 changed=1\n" + proof("item.rename"),
                "proof inside another line": "note: " + proof("item.add") + proof("item.rename"),
                "run twice": proof("item.add") * 2 + proof("item.rename"),
            }
            for label, output in refused.items():
                with self.subTest(label), self.assertRaises(BackendFailure) as raised:
                    require_command_proof(context, None, output)
                self.assertEqual(raised.exception.status, "test_failed")
                self.assertIn("did not prove its command steps", str(raised.exception))

    def test_a_scenario_without_command_steps_needs_no_command_proof(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self.command_scenario(root)
            require_command_proof({"root": root}, None, "renderer=Skia Graphite\n")
            with self.assertRaises(BackendFailure):
                require_command_proof({"root": root}, None, "command=item.add invoked=1 changed=1\n")

    def test_phase3_v2_actions_lower_to_ordered_native_host_contract(self) -> None:
        scenario = REPO / "fixtures/authoring-phase3/scenarios/phase3.json"
        capabilities = {
            "commands": "v1",
            "files": "denied",
            "clipboard": "text-v1",
            "open_url": "external-v1",
            "network": False,
            "persistence": "state-v1",
        }
        arguments, name = scenario_arguments(
            {"root": REPO / "fixtures/authoring-phase3",
             "capabilities": capabilities},
            str(scenario.relative_to(REPO / "fixtures/authoring-phase3")),
        )
        self.assertEqual(name, "unchanged authoring fixture on native and browser")
        self.assertEqual(arguments[:2], [
            "--service-capabilities",
            json.dumps(capabilities, sort_keys=True, separators=(",", ":")),
        ])
        self.assertIn("--assert-text", arguments)
        self.assertIn("--touch", arguments)
        self.assertIn("--command", arguments)
        self.assertEqual(arguments.count("--service-result"), 3)
        self.assertIn("--expected-throw", arguments)
        self.assertLess(arguments.index("--assert-text"), arguments.index("--touch"))
        self.assertLess(arguments.index("--touch"), arguments.index("--command"))
        self.assertLess(arguments.index("--command"), arguments.index("--service-result"))
        self.assertLess(
            max(index for index, value in enumerate(arguments)
                if value == "--service-result"),
            arguments.index("--expected-throw"),
        )

    def test_state_v1_persistence_is_explicit_and_other_values_fail_closed(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node is unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            manifest_path = project / "app.toml"
            original = manifest_path.read_text(encoding="utf-8")
            manifest_path.write_text(
                original.replace('persistence = "denied"', 'persistence = "state-v1"'),
                encoding="utf-8",
            )
            sdk = fake_build_sdk(root)
            accepted = run([
                sys.executable, str(BACKEND), "build", "--project", str(project), "--json",
            ], env={"VELLUM_SDK_ROOT": str(sdk)})
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            payload = json.loads(accepted.stdout)
            self.assertEqual(payload["status"], "built")
            plist_path = Path(payload["data"]["app"]) / "Contents/Info.plist"
            with plist_path.open("rb") as handle:
                self.assertEqual(plistlib.load(handle)["VellumPersistence"], "state-v1")

            manifest_path.write_text(
                original.replace('persistence = "denied"', 'persistence = "arbitrary"'),
                encoding="utf-8",
            )
            rejected = run([
                sys.executable, str(BACKEND), "build", "--project", str(project), "--json",
            ], env={"VELLUM_SDK_ROOT": str(sdk)})
            self.assertEqual(json.loads(rejected.stdout)["status"], "invalid_app_manifest")

    def test_build_bundles_every_installed_mirror_unit_library(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node is unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            sdk = fake_build_sdk(root)
            (sdk / "sdk/mirror/lib/libvellum-mirror-canvas.dylib").write_bytes(b"test")
            (sdk / "sdk/mirror/lib/libvellum-mirror-canvas.a").write_bytes(b"test")
            built = run([
                sys.executable, str(BACKEND), "build", "--project", str(project), "--json",
            ], env={"VELLUM_SDK_ROOT": str(sdk)})
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            app = Path(json.loads(built.stdout)["data"]["app"])
            self.assertEqual(
                sorted(path.name for path in (app / "Contents/Frameworks").iterdir()),
                sorted([
                    "libvellum-authoring.dylib",
                    "libvellum-gpu.dylib",
                    "libvellum-skia-dawn-provider.dylib",
                    "libvellum-mirror-canvas.dylib",
                    "libvellum-mirror-foundation.dylib",
                    "libvellum-mirror-state-core.dylib",
                ]),
            )

    def test_build_rejects_an_sdk_without_the_state_core_unit_library(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node is unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            sdk = fake_build_sdk(root)
            (sdk / "sdk/mirror/lib/libvellum-mirror-state-core.dylib").unlink()
            rejected = run([
                sys.executable, str(BACKEND), "build", "--project", str(project), "--json",
            ], env={"VELLUM_SDK_ROOT": str(sdk)})
            result = json.loads(rejected.stdout)
            self.assertEqual(result["status"], "invalid_sdk")
            self.assertIn("libvellum-mirror-state-core.dylib", rejected.stdout)

    def test_build_bundles_all_packaged_fonts_and_rejects_incomplete_sdk(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node is unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            sdk = fake_build_sdk(root)
            built = run([
                sys.executable, str(BACKEND), "build", "--project", str(project), "--json",
            ], env={"VELLUM_SDK_ROOT": str(sdk)})
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            app = Path(json.loads(built.stdout)["data"]["app"])
            self.assertEqual(
                sorted(path.name for path in (app / "Contents/Frameworks").iterdir()),
                sorted([
                    "libvellum-authoring.dylib",
                    "libvellum-gpu.dylib",
                    "libvellum-skia-dawn-provider.dylib",
                    "libvellum-mirror-foundation.dylib",
                    "libvellum-mirror-state-core.dylib",
                ]),
            )
            bundled_fonts = app / "Contents/Resources/vellum/fonts"
            self.assertEqual(
                sorted(path.name for path in bundled_fonts.iterdir()),
                sorted(PACKAGED_FONT_NAMES),
            )
            bundled_legal = app / "Contents/Resources/vellum/legal"
            self.assertEqual(
                sorted(path.name for path in bundled_legal.iterdir()),
                sorted(LEGAL_DOCUMENT_NAMES),
            )

            (sdk / "sdk/share/vellum/fonts/Inter-Regular.ttf").unlink()
            rejected = run([
                sys.executable, str(BACKEND), "build", "--project", str(project), "--json",
            ], env={"VELLUM_SDK_ROOT": str(sdk)})
            self.assertEqual(rejected.returncode, 1)
            self.assertEqual(json.loads(rejected.stdout)["status"], "invalid_sdk")

    def test_component_manifest_is_declared_and_private_framework_headers_fail(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            source = project / "native/level-meter.cpp"
            source.write_text('#include <vellum/components/abi.h>\n', encoding="utf-8")
            (project / "native/components.toml").write_text(
                '[manifest]\n'
                'schema = "vellum.components.v1"\n'
                'components = ["level-meter"]\n\n'
                '[component.level-meter]\n'
                'native_source = "native/level-meter.cpp"\n'
                'web = "fallback"\n',
                encoding="utf-8",
            )
            context = BACKEND_MODULE["project_context"](str(project))
            self.assertEqual(context["components"], [{
                "id": "level-meter", "native_source": "native/level-meter.cpp",
                "web": "fallback", "wasm_source": None,
            }])
            validate_component_source(source)
            doctor = run([
                sys.executable, str(CLI), "doctor", "--project", str(project), "--json",
            ], env={"VELLUM_SDK_ROOT": ""})
            doctor_payload = json.loads(doctor.stdout)
            component_check = next(
                item for item in doctor_payload["data"]["checks"]
                if item["name"] == "custom-components"
            )
            self.assertTrue(component_check["required"])
            self.assertFalse(component_check["available"])

            source.write_text('#include <vellum/graphics/scene.hpp>\n', encoding="utf-8")
            with self.assertRaisesRegex(BackendFailure, "public vellum/components/abi.h"):
                validate_component_source(source)

            (project / "native/components.toml").write_text(
                '[manifest]\nschema = "vellum.components.v1"\ncomponents = []\n\n'
                '[component.undeclared]\nnative_source = "native/level-meter.cpp"\nweb = "fallback"\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(BackendFailure, "differ.*from the declaration"):
                BACKEND_MODULE["project_context"](str(project))

    def test_component_build_selects_macos_sdk_and_uses_relocatable_install_name(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            source = project / "native/gamut-field.cpp"
            source.write_text('#include <vellum/components/abi.h>\n', encoding="utf-8")
            (project / "native/components.toml").write_text(
                '[manifest]\n'
                'schema = "vellum.components.v1"\n'
                'components = ["gamut-field"]\n\n'
                '[component.gamut-field]\n'
                'native_source = "native/gamut-field.cpp"\n'
                'web = "fallback"\n',
                encoding="utf-8",
            )
            sdk = fake_gpu_sdk(root)
            abi = sdk / "sdk/include/vellum/components/abi.h"
            abi.parent.mkdir(parents=True)
            abi.write_text("/* public ABI */\n", encoding="utf-8")
            context = BACKEND_MODULE["project_context"](str(project))
            selected_sdk = root / "MacOSX.sdk"
            selected_sdk.mkdir()
            legacy = project / ".vellum/build/component-abi/include/vellum/components/abi.h"
            legacy.parent.mkdir(parents=True)
            personal = root / "personal"
            personal.write_text("keep")
            legacy.symlink_to(personal)
            commands: list[tuple[list[str], Path | None]] = []

            def record_command(
                arguments: list[str], *, cwd: Path | None = None,
            ) -> subprocess.CompletedProcess[str]:
                commands.append((arguments, cwd))
                header = Path(arguments[arguments.index("-I") + 1]) / "vellum/components/abi.h"
                self.assertEqual(header.read_bytes(), abi.read_bytes())
                self.assertTrue(header.is_relative_to(Path(arguments[arguments.index("-o") + 1]).parent))
                return subprocess.CompletedProcess(arguments, 0, "", "")

            with mock.patch.dict(build_component_modules.__globals__, {
                "component_compiler": lambda: "/toolchain/usr/bin/clang++",
                "component_sdk_root": lambda: selected_sdk,
                "run_checked": record_command,
            }):
                modules = build_component_modules(
                    context, sdk, root / "VellumComponents",
                )

            self.assertTrue(legacy.is_symlink())
            self.assertEqual(personal.read_text(), "keep")
            self.assertEqual(list((root / "VellumComponents").iterdir()), [])
            self.assertEqual(modules, [{
                "id": "gamut-field",
                "path": str(root / "VellumComponents/gamut-field.dylib"),
            }])
            self.assertEqual(len(commands), 1)
            arguments, cwd = commands[0]
            self.assertEqual(cwd, project.resolve())
            self.assertEqual(
                arguments[arguments.index("-isysroot"):arguments.index("-isysroot") + 2],
                ["-isysroot", str(selected_sdk)],
            )
            self.assertIn("-mmacosx-version-min=15.0", arguments)
            self.assertIn("-Wl,-install_name,@rpath/gamut-field.dylib", arguments)

    def test_native_build_bundles_the_declared_non_main_import_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            (project / "design").mkdir(exist_ok=True)
            (project / "design/import.lock.json").write_text(json.dumps({
                "graphVersion": 1,
                "schema": "vellum.design-import-lock.v1",
                "sources": {
                    "shell": {
                        "activeRevision": "revision-a",
                    },
                },
            }), encoding="utf-8")
            generated = project / "ui/generated"
            generated.mkdir(parents=True, exist_ok=True)
            materialized = generated / "shell.materialized.json"
            materialized.write_text('{"root":{}}\n', encoding="utf-8")
            (generated / "shell.bindings.json").write_text(
                '{"bindings":[]}\n', encoding="utf-8",
            )
            sdk = fake_build_sdk(root)
            context = BACKEND_MODULE["project_context"](str(project))
            commands: list[list[str]] = []

            def record_command(
                arguments: list[str], *, cwd: Path | None = None,
            ) -> subprocess.CompletedProcess[str]:
                commands.append(arguments)
                bundle = Path(arguments[3])
                bundle.write_text("void 0;\n", encoding="utf-8")
                bundle.with_suffix(f"{bundle.suffix}.map").write_text(
                    '{"version":3}\n', encoding="utf-8",
                )
                return subprocess.CompletedProcess(arguments, 0, "", "")

            with mock.patch.dict(build_app.__globals__, {"run_checked": record_command}):
                build_app(context, sdk)

            self.assertEqual(len(commands), 1)
            self.assertEqual(Path(commands[0][-1]), materialized.resolve())

    def test_component_sdk_root_uses_selected_xcode_macos_sdk_not_sdkroot_env(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            selected_sdk = Path(temporary) / "MacOSX.sdk"
            selected_sdk.mkdir()
            commands: list[list[str]] = []

            def fake_run_checked(
                arguments: list[str], *, cwd: Path | None = None,
            ) -> subprocess.CompletedProcess[str]:
                commands.append(arguments)
                return subprocess.CompletedProcess(
                    arguments, 0, f"{selected_sdk}\n", "",
                )

            with (
                mock.patch.dict(component_sdk_root.__globals__, {
                    "run_checked": fake_run_checked,
                }),
                mock.patch("shutil.which", return_value="/usr/bin/xcrun"),
                mock.patch.dict(os.environ, {"SDKROOT": "/caller/must/not/set-this"}),
            ):
                self.assertEqual(component_sdk_root(), selected_sdk.resolve())

            self.assertEqual(commands, [[
                "/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path",
            ]])

    def test_only_the_application_sdks_provide_the_backend(self) -> None:
        for target, provided in (("darwin-arm64", True), ("darwin-universal", True),
                                 ("darwin-x64", False), ("linux-x64", False)):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                sdk = fake_gpu_sdk(Path(temporary), target)
                with mock.patch.dict(os.environ, {"VELLUM_SDK_ROOT": str(sdk)}):
                    if provided:
                        self.assertEqual(BACKEND_MODULE["sdk_root"](), sdk.resolve())
                    else:
                        with self.assertRaises(BACKEND_MODULE["BackendFailure"]) as refused:
                            BACKEND_MODULE["sdk_root"]()
                        self.assertEqual(refused.exception.status, "capability_unavailable")

    @unittest.skipUnless(sys.platform == "darwin", "requires the macOS toolchain")
    def test_component_builds_without_sdkroot_and_has_relocatable_macho_id(self) -> None:
        for target, architectures in (("darwin-arm64", {"arm64"}), ("darwin-universal", {"arm64", "x86_64"})):
            with self.subTest(target=target):
                self.check_component_build(target, architectures)

    def check_component_build(self, target: str, architectures: set[str]) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = self.create_project(root)
            source = project / "native/gamut-field.cpp"
            source.write_text('#include <vellum/components/abi.h>\n', encoding="utf-8")
            (project / "native/components.toml").write_text(
                '[manifest]\n'
                'schema = "vellum.components.v1"\n'
                'components = ["gamut-field"]\n\n'
                '[component.gamut-field]\n'
                'native_source = "native/gamut-field.cpp"\n'
                'web = "fallback"\n',
                encoding="utf-8",
            )
            sdk = fake_gpu_sdk(root, target)
            abi = sdk / "sdk/include/vellum/components/abi.h"
            abi.parent.mkdir(parents=True)
            shutil.copy2(
                REPO / "components/include/vellum/components/abi.h", abi,
            )
            context = BACKEND_MODULE["project_context"](str(project))
            environment = dict(os.environ)
            environment.pop("SDKROOT", None)

            with mock.patch.dict(os.environ, environment, clear=True):
                modules = build_component_modules(
                    context, sdk, root / "VellumComponents",
                )

            output = Path(modules[0]["path"])
            self.assertTrue(output.is_file())
            built = subprocess.run(["lipo", "-archs", str(output)], text=True, capture_output=True, check=True)
            self.assertEqual(set(built.stdout.split()), architectures)
            identity = subprocess.run(
                ["otool", "-D", str(output)],
                text=True, capture_output=True, check=True,
            ).stdout.splitlines()
            self.assertIn("@rpath/gamut-field.dylib", identity)
            load_commands = subprocess.run(
                ["otool", "-l", str(output)],
                text=True, capture_output=True, check=True,
            ).stdout
            self.assertRegex(load_commands, r"(?m)^\s+minos 15\.0$")


if __name__ == "__main__":
    unittest.main()
