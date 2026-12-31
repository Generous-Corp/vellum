"""The native backend's Linux and Windows applications, with a stand-in SDK."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "cli"))
import vellum_native_backend as backend  # noqa: E402
from vellum_manifest import ManifestError, load_app_manifest  # noqa: E402

LIBRARIES = {
    "linux": ("lib/libvellum-gpu.so", "lib/libvellum-skia-dawn-provider-1.so",
              "mirror/lib/libvellum-mirror-canvas-1.so"),
    "windows": ("bin/vellum-gpu.dll", "bin/vellum-skia-dawn-provider-1.dll", "bin/icudtl.dat",
                "mirror/bin/vellum-mirror-canvas-1.dll"),
}


class DesktopBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "application"
        created = subprocess.run(
            [sys.executable, str(REPO / "cli/vellum_cli.py"), "create", "Näive App", "-d",
             str(self.project), "--json"], text=True, capture_output=True, check=False)
        self.assertEqual(created.returncode, 0, created.stderr + created.stdout)

    def sdk(self, target: str, application: bool = True) -> Path:
        sdk = self.root / f"sdk-{target}"
        files = [*LIBRARIES[target], "bin/vellum-app-host" + (".exe" if target == "windows" else ""),
                 "bin/vellum-gpu-adapter-probe", "include/vellum/components/abi.h",
                 *(f"share/vellum/fonts/{name}" for name in backend.PACKAGED_FONT_NAMES),
                 *(f"share/doc/Vellum/{name}" for name in backend.LEGAL_DOCUMENT_NAMES)]
        for name in (*(f"sdk/{name}" for name in files), "node/bin/node", "ui/scripts/build-project.mjs"):
            (sdk / name).parent.mkdir(parents=True, exist_ok=True)
            (sdk / name).write_text(name, encoding="utf-8")
            (sdk / name).chmod(0o755)
        (sdk / "metadata.json").write_text(json.dumps({
            "schema": "vellum.sdk-artifact.v1", "target": f"{target}-x64",
            "capabilities": {"gpu_renderer": True, "custom_components": True,
                             "targets": {target: {"commands": {"build": application}}}},
        }), encoding="utf-8")
        return sdk

    def manifest(self, before: str, after: str) -> None:
        path = self.project / "app.toml"
        text = path.read_text(encoding="utf-8")
        self.assertIn(before, text)
        path.write_text(text.replace(before, after), encoding="utf-8")

    def context(self, target: str) -> dict:
        return backend.project_context(str(self.project), target)

    def build(self, target: str, commands: list | None = None, **options: bool) -> tuple[dict, dict]:
        def run(arguments: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess:
            if commands is not None:
                commands.append(arguments)
            if arguments[1].endswith("build-project.mjs"):
                Path(arguments[3]).write_text("void 0;\n", encoding="utf-8")
                Path(arguments[3] + ".map").write_text("{}\n", encoding="utf-8")
            return subprocess.CompletedProcess(arguments, 0, "", "")

        context = self.context(target)
        with mock.patch.object(backend, "run_checked", run):
            return context, backend.build_app(context, self.sdk(target), **options)

    def test_an_application_folder_holds_everything_the_host_looks_for(self) -> None:
        self.manifest('persistence = "denied"', 'persistence = "state-v1"')
        for target, executable, library, count in (
                ("linux", "naive-app", "lib/libvellum-mirror-canvas-1.so", 3),
                ("windows", "naive-app.exe", "vellum-mirror-canvas-1.dll", 4)):
            with self.subTest(target=target):
                context, app = self.build(target)
                self.assertEqual(app["app"], self.project / f".vellum/build/{target}" / context["slug"])
                self.assertEqual(app["executable"], app["app"] / executable.replace("naive-app", context["slug"]))
                self.assertIn("vellum-app-host", app["executable"].read_text(encoding="utf-8"))
                self.assertTrue((app["app"] / library).is_file())
                self.assertEqual(len(app["libraries"]), count)
                self.assertFalse(list(app["app"].rglob("*probe*")))
                for name in ("resources/app.js", "resources/app.js.map", "share/vellum/fonts/Inter-Regular.ttf",
                             "share/vellum/legal/LICENSE.md"):
                    self.assertTrue((app["app"] / name).is_file(), name)
                description = json.loads((app["app"] / "resources/app.json").read_text(encoding="utf-8"))
                self.assertEqual(description, {
                    "schema": "vellum.packaged-app.v1", "name": "Näive App", "version": "0.1.0",
                    "identifier": context["application_id"], "persistence": "state-v1"})
                self.assertEqual(backend.ensure_app(context, Path(), no_build=True)["app"], app["app"])

    def test_a_rebuild_leaves_nothing_of_the_last_build(self) -> None:
        _, app = self.build("linux")
        (app["app"] / "old").write_text("old", encoding="utf-8")
        self.build("linux")
        self.assertFalse((app["app"] / "old").exists())
        self.assertEqual([path.name for path in app["app"].parent.iterdir()], [app["app"].name])

    def test_a_folder_windows_holds_open_is_reported_and_kept(self) -> None:
        _, app = self.build("windows")
        with mock.patch.object(Path, "rename", side_effect=PermissionError("in use")), \
                self.assertRaisesRegex(backend.BackendFailure, "close the running application") as refused:
            self.build("windows")
        self.assertEqual(refused.exception.status, "app_running")
        self.assertTrue(app["executable"].is_file())

    def test_a_running_windows_application_is_reported_before_its_folder_moves(self) -> None:
        _, app = self.build("windows")
        app["executable"].chmod(0o444)  # As the file of a running program: no writing.
        self.addCleanup(app["executable"].chmod, 0o755)
        with mock.patch.object(Path, "rename", side_effect=AssertionError("moved")), \
                self.assertRaisesRegex(backend.BackendFailure, "close the running application") as refused:
            self.build("windows")
        self.assertEqual(refused.exception.status, "app_running")

    def test_components_are_built_for_the_system(self) -> None:
        source = self.project / "native/dial.cpp"
        source.write_text("#include <vellum/components/abi.h>\n", encoding="utf-8")
        (self.project / "native/components.toml").write_text(
            '[manifest]\nschema = "vellum.components.v1"\ncomponents = ["dial"]\n\n[component.dial]\n'
            'native_source = "native/dial.cpp"\nweb = "fallback"\n', encoding="utf-8")
        for target, name, tool, expected in (
                ("linux", "dial.so", "c++", {"-shared", "-fPIC", "-std=c++20", "-Wl,--no-undefined"}),
                ("windows", "dial.dll", "cl", {"/LD", "/MD", "/utf-8", "/std:c++20"})):
            commands: list[list[str]] = []
            with self.subTest(target=target), mock.patch.object(
                    backend.shutil, "which", lambda name: name if name == tool else None):
                _, app = self.build(target, commands)
                self.assertEqual(app["components"], [{"id": "dial", "path": str(app["app"] / "components" / name)}])
                command = commands[-1]
                self.assertEqual(command[0], tool)
                self.assertLessEqual({*expected, str(source)}, set(command))
                self.assertTrue(any(name in argument for argument in command))
            with self.subTest(target=target, compiler=None), \
                    mock.patch.object(backend.shutil, "which", lambda _: None), \
                    self.assertRaises(backend.BackendFailure) as refused:
                self.build(target)
            self.assertEqual(refused.exception.status, "tool_unavailable")

    def test_the_sdk_decides_the_target(self) -> None:
        for application, target, status in (
                (True, "linux", None), (True, "macos", "unsupported_target"),
                (False, "linux", "capability_unavailable")):
            with self.subTest(application=application, target=target), mock.patch.dict(
                    os.environ, {"VELLUM_SDK_ROOT": str(self.sdk("linux", application))}):
                if status is None:
                    self.assertEqual(backend.sdk_root(target), self.root / "sdk-linux")
                    continue
                with self.assertRaises(backend.BackendFailure) as refused:
                    backend.sdk_root(target)
                self.assertEqual((refused.exception.status, refused.exception.exit_code), (status, 4))

    def test_a_project_names_the_systems_it_is_for(self) -> None:
        self.manifest('desktop = ["macos", "linux", "windows"]', 'desktop = ["linux"]')
        with self.assertRaisesRegex(backend.BackendFailure, "does not enable the windows target"):
            self.context("windows")
        self.manifest('macos_format = "app"\n', "")
        self.assertEqual(self.context("linux")["target"], "linux")
        for desktop in ('["macos"]', "[]", '["linux", "linux"]', '["windows", "linux"]', '["linux", "beos"]', '"linux"'):
            with self.subTest(desktop=desktop):
                self.manifest('desktop = ["linux"]', f"desktop = {desktop}")
                with self.assertRaises(ManifestError):
                    load_app_manifest(self.project)
                self.manifest(f"desktop = {desktop}", 'desktop = ["linux"]')

    def test_a_name_the_folder_needs_itself_is_refused_on_linux(self) -> None:
        lock = self.project / "framework.lock"
        record = json.loads(lock.read_text(encoding="utf-8"))
        record["project"]["slug"] = "resources"
        lock.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(backend.BackendFailure, "cannot be called 'resources'"):
            self.context("linux")
        self.assertEqual(self.context("windows")["slug"], "resources")

    def test_a_scenario_windows_cannot_pass_is_refused(self) -> None:
        for suffix, refused in ((".exe", True), ("", False)):
            app = {"executable": self.root / f"app{suffix}", "components": []}
            with self.subTest(suffix=suffix), mock.patch.object(backend, "run_checked") as run:
                if refused:
                    with self.assertRaisesRegex(backend.BackendFailure, "split it"):
                        backend.execute_host(app, ["--input", "name", "x" * 32_000])
                backend.execute_host(app, ["--input", "name", "x" * (20 if refused else 32_000)])
                self.assertEqual(run.call_count, 1)

    def program(self, body: str) -> dict:
        """An application whose executable is a script."""
        context = {"root": self.root, "target": "linux", "slug": "app", "components": [],
                   "capabilities": {"persistence": "denied"}}
        app = backend.built_app(context)
        app["executable"].parent.mkdir(parents=True, exist_ok=True)
        app["executable"].write_text(f"#!{sys.executable}\n" + textwrap.dedent(body), encoding="utf-8")
        app["executable"].chmod(0o755)
        return context

    @unittest.skipIf(os.name == "nt", "the stand-in application is a script")
    def test_run_waits_for_the_window_and_holds_nothing_open(self) -> None:
        context = self.program("""\
            import sys, time
            print("vellum window=ok backend=Vulkan", flush=True)
            time.sleep(30)
        """)
        # A caller reads this process's output to its end, as the command line does.
        script = ("import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                  "import vellum_native_backend as b; c = json.loads(sys.argv[2]); c['root'] = Path(c['root']); "
                  "b.launch_app(c, b.built_app(c)); print('returned')")
        done = subprocess.run(
            [sys.executable, "-c", script, str(REPO / "cli"), json.dumps({**context, "root": str(self.root)})],
            text=True, capture_output=True, check=False, timeout=20)
        process = json.loads((self.root / ".vellum/build/linux/running.json").read_text(encoding="utf-8"))["process"]
        self.addCleanup(os.kill, process, 9)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "returned\n", ""))
        os.kill(process, 0)

    @unittest.skipIf(os.name == "nt", "the stand-in application is a script")
    def test_run_reports_an_application_that_shows_no_window(self) -> None:
        context = self.program("print('no display'); raise SystemExit(3)\n")
        with self.assertRaisesRegex(backend.BackendFailure, "status 3 .*\nno display"):
            backend.launch_app(context, backend.built_app(context))
        context = self.program("import time; time.sleep(30)\n")
        with mock.patch.object(backend, "LAUNCH_SECONDS", 0.2), \
                self.assertRaisesRegex(backend.BackendFailure, "drew no window"):
            backend.launch_app(context, backend.built_app(context))

    def test_a_reload_asks_only_the_recorded_application_to_close(self) -> None:
        context = self.program("")
        executable = str(backend.built_app(context)["executable"])
        record = self.root / ".vellum/build/linux/running.json"
        for programs, signals, status in (
                (["/usr/bin/other"], 0, None), ([""], 0, None),
                ([executable, executable, ""], 1, None), ([executable] * 99, 1, "reload_stop_failed")):
            record.write_text('{"process": 4711}', encoding="utf-8")
            with self.subTest(programs=programs[:3]), \
                    mock.patch.object(backend, "program_of", side_effect=programs), \
                    mock.patch.object(backend, "CLOSE_SECONDS", 0.2), \
                    mock.patch.object(backend.os, "kill") as kill:
                if status:
                    with self.assertRaises(backend.BackendFailure) as refused:
                        backend.close_running_app(context)
                    self.assertEqual(refused.exception.status, status)
                else:
                    backend.close_running_app(context)
                self.assertEqual(kill.call_args_list, [mock.call(4711, backend.signal.SIGTERM)] * signals)
                self.assertEqual(record.exists(), status is not None)

    def test_a_reload_closes_the_application_before_it_is_replaced(self) -> None:
        _, app = self.build("windows")
        seen = []
        with mock.patch.object(backend, "close_running_app",
                               lambda _: seen.append((app["app"] / "marker").exists())):
            (app["app"] / "marker").write_text("", encoding="utf-8")
            self.build("windows", dev_reload=True)
            self.assertEqual(seen, [True])
            self.build("windows")
        self.assertEqual(seen, [True])

    def test_a_package_is_the_folder(self) -> None:
        context, app = self.build("linux")
        arguments = SimpleNamespace(output=None)
        with mock.patch.object(backend, "ensure_app", return_value=app), \
                mock.patch.object(backend, "run_checked") as run:
            payload = backend.command_result("package", arguments, context, Path())
            with self.assertRaises(backend.BackendFailure) as refused:
                backend.command_result("package", arguments, context, Path())
        self.assertEqual(refused.exception.status, "destination_not_empty")
        self.assertEqual(payload["data"], {
            "target": "linux", "format": "folder", "output": str(self.project / "dist" / context["slug"])})
        self.assertTrue((self.project / "dist" / context["slug"] / context["slug"]).is_file())
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
